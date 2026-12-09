# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Hausvorlagen für Vorlagen (Issues #150 und #1774): Briefkopf, Infoblock, Gliederung und Platzhalter.

Eine Vorlage im Editor sieht aus wie ein Word-Dokument im Hauslayout: Seite 1 trägt den Briefkopf (Logo, Kopfzeile,
Absenderzeile), darunter den Infoblock mit echten Werten (Vorlagennummer, Datum, Federführung …), den Betreff und die
Beratungsfolge als Tabelle. Der Text besteht aus festen Abschnitten der Gliederung mit gesperrter Überschrift.
Editor, Druckansicht und PDF lesen dieselbe Satz-Konfiguration (``frontend/satz/vertrag.ts``, ``SatzKonfig``).

Ohne eigene Hausvorlage gilt ``standard()``: Damit funktioniert der Editor bei jedem Mandanten ohne Einrichtung.
"""

from __future__ import annotations

import base64
import re
from collections.abc import Collection
from dataclasses import dataclass, field, replace
from typing import TYPE_CHECKING, Any

from django.template.loader import render_to_string
from django.utils import timezone
from django.utils.html import escape

from apps.common import schriften
from apps.common.editor_html import bildart

from .. import visibility

if TYPE_CHECKING:
    from apps.session.models import SessionHouseTemplate, SessionPaper, SessionPaperKind, SessionTenant

    from .vorlagenart_service import Regeln

SEITE_MM = {"breite_mm": 210, "hoehe_mm": 297}
ZEILENABSTAND = 1.4
#: Oberer Rand ab Seite 2 (dort steht kein Briefkopf)
FOLGE_OBEN_MM = 20
#: Grenzen der Eingaben (Befehle und Formular)
RAND_MIN_MM, RAND_MAX_MM = 5, 60
GROESSE_MIN_PT, GROESSE_MAX_PT = 8, 16
MAX_ABSCHNITTE = 20
MAX_MUSTERTEXT = 5000
#: Größte Logodatei, die der Briefkopf einbettet
MAX_LOGO_BYTES = 2 * 1024 * 1024
#: Kennung eines Abschnitts: Kleinbuchstaben und Unterstrich (auch im HTML, ``data-abschnitt``)
KENNUNG_RE = re.compile(r"[a-z][a-z_]{0,39}")
_PLATZHALTER_IM_TEXT_RE = re.compile(r"\{([a-z_]{1,40})\}")


@dataclass(frozen=True)
class Abschnitt:
    """Abschnitt der Gliederung: Kennung, Überschrift, Pflicht und Mustertext (mit ``{platzhalter}``)."""

    key: str
    title: str
    required: bool = False
    template_text: str = ""

    def als_dict(self) -> dict[str, Any]:
        return {"key": self.key, "title": self.title, "required": self.required, "template_text": self.template_text}


#: Standardgliederung; die Vorlagenart wählt daraus ihre Abschnitte (``vorlagenart_service.VORGABEN``)
STANDARD_ABSCHNITTE: tuple[Abschnitt, ...] = (
    Abschnitt("beschlussvorschlag", "Beschlussvorschlag", True),
    Abschnitt("sachverhalt", "Sachverhalt", True),
    Abschnitt("begruendung", "Begründung"),
    Abschnitt("fragen", "Fragen", True),
    Abschnitt("antwort", "Antwort", True),
    Abschnitt("finanzen", "Finanzielle Auswirkungen"),
    Abschnitt("klima", "Auswirkungen auf den Klimaschutz"),
)

#: Abschnitte mit fester Bedeutung: aus ihnen leitet mandari Beschlussvorschlag und Finanzen ab
BESCHLUSS = "beschlussvorschlag"
FINANZEN = "finanzen"

#: Angaben im Infoblock (Schlüssel → Bezeichnung); ``beratungsfolge`` ist die Tabelle unter dem Betreff
INFOFELDER: dict[str, str] = {
    "vorlagenart": "Vorlagenart",
    "vorlagennummer": "Vorlagennummer",
    "datum": "Datum",
    "federfuehrung": "Federführung",
    "gremium": "Federführendes Gremium",
    "einreicher": "Eingereicht von",
    "frist": "Frist",
    "oeffentlichkeit": "Öffentlichkeit",
    "beratungsfolge": "Beratungsfolge",
}
STANDARD_INFOFELDER: tuple[str, ...] = ("vorlagenart", "vorlagennummer", "datum", "federfuehrung", "beratungsfolge")

#: Platzhalter im Text (Schlüssel → Bezeichnung im Menü); der Editor zeigt den echten Wert
PLATZHALTER: dict[str, str] = {
    "vorlagennummer": "Vorlagennummer",
    "vorlagenart": "Vorlagenart",
    "betreff": "Betreff",
    "datum": "Datum",
    "frist": "Frist",
    "federfuehrung": "Federführung",
    "gremium": "Federführendes Gremium",
    "einreicher": "Eingereicht von",
    "mandant": "Name der Kommune",
}


@dataclass(frozen=True)
class Hausvorlage:
    """Aufgelöste Hausvorlage (gespeichert oder Standard)."""

    pk: str | None
    name: str
    show_logo: bool = True
    sender_line: str = ""
    header_text: str = ""
    footer_text: str = ""
    font: str = ""
    font_size: int = 11
    #: Ränder in mm: oben, rechts, unten, links
    raender: tuple[int, int, int, int] = (25, 20, 20, 25)
    info_fields: tuple[str, ...] = STANDARD_INFOFELDER
    abschnitte: tuple[Abschnitt, ...] = field(default=STANDARD_ABSCHNITTE)

    def abschnitt(self, key: str) -> Abschnitt | None:
        return next((a for a in self.abschnitte if a.key == key), None)

    @property
    def schrift(self) -> schriften.Schrift:
        return schriften.schrift(self.font) or schriften.aufloesen(None)


def abschnitte_aus(roh: Any) -> tuple[Abschnitt, ...] | None:
    """Gliederung aus gespeicherten Daten; ``None`` bei leerem oder unbrauchbarem Wert."""
    if not isinstance(roh, list):
        return None
    ergebnis: list[Abschnitt] = []
    for eintrag in roh[:MAX_ABSCHNITTE]:
        if not isinstance(eintrag, dict):
            continue
        key, titel = str(eintrag.get("key") or ""), str(eintrag.get("title") or "").strip()
        if not KENNUNG_RE.fullmatch(key) or not titel or any(a.key == key for a in ergebnis):
            continue
        ergebnis.append(
            Abschnitt(
                key=key,
                title=titel[:200],
                required=bool(eintrag.get("required")),
                template_text=str(eintrag.get("template_text") or "")[:MAX_MUSTERTEXT],
            )
        )
    return tuple(ergebnis) or None


def infofelder_aus(roh: Any) -> tuple[str, ...] | None:
    if not isinstance(roh, list):
        return None
    return tuple(dict.fromkeys(f for f in roh if isinstance(f, str) and f in INFOFELDER))


def standard(tenant: SessionTenant | None) -> Hausvorlage:
    """Eingebaute Standard-Hausvorlage: Name der Kommune als Absender, Standardgliederung."""
    return Hausvorlage(pk=None, name="Standard", sender_line=str(tenant.name) if tenant is not None else "")


def aus_modell(modell: SessionHouseTemplate) -> Hausvorlage:
    infofelder = infofelder_aus(modell.info_fields)
    return Hausvorlage(
        pk=str(modell.pk),
        name=str(modell.name),
        show_logo=modell.show_logo,
        sender_line=str(modell.sender_line or ""),
        header_text=str(modell.header_text or ""),
        footer_text=str(modell.footer_text or ""),
        font=str(modell.font or ""),
        font_size=modell.font_size,
        raender=(modell.margin_top, modell.margin_right, modell.margin_bottom, modell.margin_left),
        info_fields=STANDARD_INFOFELDER if infofelder is None else infofelder,
        abschnitte=abschnitte_aus(modell.sections) or STANDARD_ABSCHNITTE,
    )


def fuer_mandant(tenant: SessionTenant) -> Hausvorlage:
    """Standard-Hausvorlage des Mandanten: gespeichert oder eingebaut."""
    from apps.session.models import SessionHouseTemplate

    modell = SessionHouseTemplate.objects.filter(tenant=tenant, is_default=True).first()
    return aus_modell(modell) if modell is not None else standard(tenant)


def fuer_art(art: SessionPaperKind | None, tenant: SessionTenant) -> Hausvorlage:
    if art is not None and art.house_template_id is not None and art.house_template is not None:
        return aus_modell(art.house_template)
    return fuer_mandant(tenant)


def gliederung(hausvorlage: Hausvorlage, regeln: Regeln) -> tuple[Abschnitt, ...]:
    """
    Abschnitte des Dokuments in der Reihenfolge der Art. Pflicht ist ein Abschnitt, wenn die Hausvorlage oder die Art
    ihn dazu macht. Ein Abschnitt der Art, den die Hausvorlage nicht kennt, kommt aus der Standardgliederung.
    """
    ergebnis: list[Abschnitt] = []
    for key in regeln.abschnitte:
        abschnitt = hausvorlage.abschnitt(key) or next((a for a in STANDARD_ABSCHNITTE if a.key == key), None)
        if abschnitt is None:
            continue
        ergebnis.append(replace(abschnitt, required=abschnitt.required or key in regeln.pflichtabschnitte))
    return tuple(ergebnis) or (STANDARD_ABSCHNITTE[1],)


# --- Werte ---------------------------------------------------------------------------------------------------------


def _datum(wert: Any) -> str:
    return wert.strftime("%d.%m.%Y") if wert else ""


def _name(objekt: Any) -> str:
    return str(objekt.name) if objekt is not None else ""


def platzhalter_werte(paper: SessionPaper, art_name: str = "") -> dict[str, str]:
    """Werte der Platzhalter und des Infoblocks für eine Vorlage (Anzeige; leer, was fehlt)."""
    federfuehrung = paper.lead_department or paper.main_organization
    einreicher = paper.originator_organization or paper.originator_person
    return {
        "vorlagennummer": paper.display_reference,
        "vorlagenart": art_name or str(paper.get_paper_type_display()),
        "betreff": str(paper.name or ""),
        "datum": _datum(paper.date),
        "frist": _datum(paper.deadline),
        "federfuehrung": _name(federfuehrung),
        "gremium": _name(paper.main_organization),
        "einreicher": str(einreicher) if einreicher is not None else "",
        "mandant": str(paper.tenant.name),
        "oeffentlichkeit": visibility.oeffentlichkeit(paper),
    }


def beispielwerte(tenant: SessionTenant) -> dict[str, str]:
    """Werte für die Vorschau einer Hausvorlage ohne Vorlage."""
    return {
        "vorlagennummer": "V/0001/2027",
        "vorlagenart": "Beschlussvorlage",
        "betreff": "Beispiel: Sanierung der Grundschule am Markt",
        "datum": "15.01.2027",
        "frist": "29.01.2027",
        "federfuehrung": "Amt für Schule und Bildung",
        "gremium": "Schulausschuss",
        "einreicher": "Amt für Schule und Bildung",
        "mandant": str(tenant.name),
        "oeffentlichkeit": "öffentlich",
    }


def beratungsfolge(paper: SessionPaper, rechte: Collection[str] = ()) -> list[dict[str, str]]:
    """
    Beratungsfolge für den Infoblock: Gremium, Sitzungstermin und Zuständigkeit. Eine Station, die die Person nicht
    sehen darf (nichtöffentliche Sitzung ohne NÖ-Sichtrecht), steht nur als „Nichtöffentliche Beratung“ darin, wie in
    der Beratungsfolge der Vorlagenseite und in OParl.
    """
    zeilen = []
    stationen = paper.consultations.select_related("organization", "meeting", "agenda_item__meeting")
    for station in stationen.order_by("order", "created_at"):
        if visibility.consultation_hidden(rechte, station):
            zeilen.append({"gremium": "Nichtöffentliche Beratung", "termin": "", "rolle": ""})
            continue
        beginn = station.meeting.start if station.meeting is not None else None
        if beginn is not None and timezone.is_aware(beginn):
            beginn = timezone.localtime(beginn)
        zeilen.append(
            {
                "gremium": _name(station.organization),
                "termin": _datum(beginn),
                "rolle": str(station.get_role_display()),
            }
        )
    return zeilen


def text_mit_werten(text: str, werte: dict[str, str]) -> str:
    """``{platzhalter}`` in einem Text durch Werte ersetzen (Kopf- und Fußzeile); Unbekanntes bleibt stehen."""
    return _PLATZHALTER_IM_TEXT_RE.sub(lambda t: werte.get(t.group(1), t.group(0)), text)


def mustertext_html(text: str, werte: dict[str, str]) -> str:
    """
    Mustertext eines Abschnitts als Absätze; ``{platzhalter}`` wird zum Platzhalter-Knoten mit dem aktuellen Wert.
    Ohne Mustertext ein leerer Absatz, in den die Person gleich schreibt.
    """
    absaetze = [a for a in re.split(r"\n\s*\n", text.strip()) if a.strip()] if text.strip() else []
    if not absaetze:
        return "<p></p>"
    teile = []
    for absatz in absaetze:
        html_teile: list[str] = []
        letzte = 0
        for treffer in _PLATZHALTER_IM_TEXT_RE.finditer(absatz):
            html_teile.append(escape(absatz[letzte : treffer.start()]).replace("\n", "<br>"))
            key = treffer.group(1)
            if key in PLATZHALTER:
                html_teile.append(f'<span data-platzhalter="{key}">{escape(werte.get(key, ""))}</span>')
            else:
                html_teile.append(escape(treffer.group(0)))
            letzte = treffer.end()
        html_teile.append(escape(absatz[letzte:]).replace("\n", "<br>"))
        teile.append(f"<p>{''.join(html_teile)}</p>")
    return "".join(teile)


# --- Briefkopf und Satz ----------------------------------------------------------------------------------------------


def logo_data_uri(tenant: SessionTenant) -> str:
    """Logo des Mandanten als ``data:``-Adresse für den Briefkopf; leer ohne Logo oder bei einer ungeeigneten Datei."""
    datei = tenant.logo
    if not datei:
        return ""
    try:
        with datei.open("rb") as handle:
            daten = handle.read(MAX_LOGO_BYTES + 1)
    except (OSError, ValueError):
        return ""
    art = bildart(daten) if len(daten) <= MAX_LOGO_BYTES else ""
    return f"data:{art};base64,{base64.b64encode(daten).decode('ascii')}" if art else ""


def kopf_html(
    hausvorlage: Hausvorlage,
    tenant: SessionTenant,
    werte: dict[str, str],
    stationen: list[dict[str, str]],
) -> str:
    """Kopf der ersten Seite: Briefkopf, Infoblock, Betreff und Beratungsfolge (``session/vorlage/_kopf.html``)."""
    info = [
        (INFOFELDER[key], werte.get(key, ""))
        for key in hausvorlage.info_fields
        if key != "beratungsfolge" and werte.get(key)
    ]
    kontext = {
        "logo_src": logo_data_uri(tenant) if hausvorlage.show_logo else "",
        # Ohne eigene Kopfzeilen steht rechts der Name des Mandanten
        "kopfzeilen": [z.strip() for z in text_mit_werten(hausvorlage.header_text, werte).splitlines() if z.strip()]
        or [str(tenant.name)],
        "absender": text_mit_werten(hausvorlage.sender_line, werte),
        "info": info,
        "betreff": werte.get("betreff", ""),
        "stationen": stationen if "beratungsfolge" in hausvorlage.info_fields else [],
    }
    return render_to_string("session/vorlage/_kopf.html", kontext).strip()


def satz_konfig(hausvorlage: Hausvorlage, *, kopf: str, werte: dict[str, str]) -> dict[str, Any]:
    """Konfiguration der Satz-Kette für eine Vorlage in dieser Hausvorlage (wie ``SatzKonfig``)."""
    schrift = hausvorlage.schrift
    oben, rechts, unten, links = hausvorlage.raender
    fuss = [z.strip() for z in text_mit_werten(hausvorlage.footer_text, werte).splitlines() if z.strip()]
    return {
        "seite": dict(SEITE_MM),
        "raender": {
            "oben": oben,
            "unten": unten,
            "links": links,
            "rechts": rechts,
            "oben_folge": min(oben, FOLGE_OBEN_MM),
            "unten_folge": unten,
        },
        "schrift": {
            "schluessel": schrift.schluessel,
            "stapel": schrift.css_stapel,
            "groesse_pt": float(max(GROESSE_MIN_PT, min(hausvorlage.font_size, GROESSE_MAX_PT))),
            "zeilenabstand": ZEILENABSTAND,
        },
        "briefpapier": {
            "art": "generiert",
            "pdf_url": "",
            "kopf_html": kopf,
            "akzent": "",
            "fuss_zeilen": fuss,
            "seitenzahlen": True,
        },
        "schriften": [{"schluessel": schrift.schluessel, "name": schrift.name}],
        # Abschnitte und Platzhalter (frontend/editor/vorlage.ts) im Editor und im Druck
        "vorlage": True,
    }
