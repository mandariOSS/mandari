# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Hausvorlagen für Einladung, Niederschrift und Beschlussauszug (Issue #1902).

Die Verwaltung lädt ihr eigenes Word-Dokument mit Platzhaltern hoch, je Körperschaft und Art eines. mandari füllt es
(``apps/common/wordvorlage.py``) und gibt es als Word-Datei und, mit LibreOffice im PDF-Dienst, als PDF aus
(``apps/common/pdf_word.py``). Ohne eigene Vorlage bleibt das PDF im Layout von mandari; die Word-Datei entsteht dann
aus dem Muster (:func:`muster`), mit dem die Verwaltung auch beginnen kann.

**Was in einem Dokument steht, entscheidet nie die Vorlage.** Sie bekommt genau den Kontext, aus dem auch das PDF von
mandari entsteht (``invitation_service.agenda_kontext``, ``protocol_service.protokoll_kontext``,
``resolution_service.auszug_kontext``): Nichtöffentliches und Vertrauliches ist dort schon nach der lesenden Person
ausgewählt. Dieses Modul übersetzt nur in Text.
"""

from __future__ import annotations

import io
import logging
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Final

from django.utils import timezone
from django.utils.formats import date_format

from apps.common import schriften, wordvorlage
from apps.common.wordvorlage import Platzhalter, Teil

from ..visibility import OEFFENTLICH, STUFEN, stufe
from . import body_service

if TYPE_CHECKING:
    from apps.session.models import SessionBody, SessionDocumentTemplate, SessionTenant

logger = logging.getLogger(__name__)

EINLADUNG: Final = "invitation"
NIEDERSCHRIFT: Final = "protocol"
BESCHLUSSAUSZUG: Final = "resolution_extract"

DOCX: Final = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"

_MANDANT = (
    Platzhalter("mandant", "Name der Verwaltung"),
    Platzhalter("koerperschaft", "Name der Körperschaft, deren Gremium tagt"),
    Platzhalter("anschrift", "Anschrift der Verwaltung, eine Zeile je Angabe"),
    Platzhalter("email", "E-Mail-Adresse der Verwaltung"),
    Platzhalter("telefon", "Telefonnummer der Verwaltung"),
    Platzhalter("datum", "Tag, an dem das Dokument entsteht"),
)
_SITZUNG = (
    Platzhalter("titel", "Art des Dokuments, etwa „Einladung“ oder „Nachtrags-Tagesordnung“"),
    Platzhalter("gremium", "Gremium, bei gemeinsamen Sitzungen alle"),
    Platzhalter("sitzung", "Bezeichnung der Sitzung"),
    Platzhalter("wochentag", "Wochentag der Sitzung"),
    Platzhalter("sitzung_datum", "Datum der Sitzung", pflicht=True),
    Platzhalter("beginn", "Uhrzeit des Beginns"),
    Platzhalter("ende", "Uhrzeit des Endes, falls angegeben"),
    Platzhalter("ort", "Ort, Raum und Anschrift"),
)
_PUNKT = (
    Platzhalter(
        "teil",
        "Öffentlicher oder Nichtöffentlicher Teil; steht nur am ersten Punkt jedes Teils",
        je_punkt=True,
        pflicht=True,
    ),
    Platzhalter("top_nummer", "Nummer des Tagesordnungspunkts", je_punkt=True, pflicht=True),
    Platzhalter("top_betreff", "Betreff, mit „Nachtrag“ oder „abgesetzt“", je_punkt=True, pflicht=True),
    Platzhalter("top_vorlage", "Nummer der Vorlage", je_punkt=True),
)


@dataclass(frozen=True)
class Art:
    """Eine Dokumentart mit ihrem Katalog und den Beispielen für Muster, Vorschau und Hilfe."""

    schluessel: str
    titel: str
    #: Teil der Adresse in den Einstellungen
    adresse: str
    katalog: tuple[Platzhalter, ...]
    beispiel: Teil


_BEISPIEL_SITZUNG: Final[dict[str, str]] = {
    "gremium": "Bauausschuss",
    "sitzung": "4. Sitzung des Bauausschusses",
    "wochentag": "Dienstag",
    "sitzung_datum": "12.01.2027",
    "beginn": "18:00",
    "ende": "",
    "ort": "Rathaus, Großer Sitzungssaal, Marktplatz 1, 12345 Musterstadt",
}

ARTEN: Final[dict[str, Art]] = {
    art.schluessel: art
    for art in (
        Art(
            EINLADUNG,
            "Einladung",
            "einladung",
            (
                *_SITZUNG,
                Platzhalter(
                    "sitzungsformat",
                    "Hybride oder digitale Sitzung: Zugang, Rechtsgrundlage und Hinweise",
                    sonst_fehlt="Bei hybriden Sitzungen fehlen dann Zugang und vorgeschriebene Hinweise.",
                    in_kopfzeile=False,
                ),
                Platzhalter("oeffentlichkeit", "Hinweis für Zuhörende, etwa zur Übertragung", in_kopfzeile=False),
                *_PUNKT,
                Platzhalter("top_hinweis", "Hinweis zum Punkt, etwa zur Fragestunde", je_punkt=True),
                Platzhalter(
                    "hinweis",
                    "Warum die Tagesordnung in dieser Fassung leer ist, etwa bei einer nichtöffentlichen Sitzung",
                    in_kopfzeile=False,
                ),
                *_MANDANT,
            ),
            Teil(
                {"titel": "Einladung", **_BEISPIEL_SITZUNG, "sitzungsformat": "", "oeffentlichkeit": "", "hinweis": ""},
                [
                    {
                        "teil": "Öffentlicher Teil",
                        "top_nummer": "1",
                        "top_betreff": "Fragestunde",
                        "top_hinweis": "Für Einwohnerinnen und Einwohner",
                    },
                    {"top_nummer": "2", "top_betreff": "Radweg an der Hafenstraße", "top_vorlage": "V/2027/012"},
                    {"teil": "Nichtöffentlicher Teil", "top_nummer": "3", "top_betreff": "Grundstücksangelegenheit"},
                ],
            ),
        ),
        Art(
            NIEDERSCHRIFT,
            "Niederschrift",
            "niederschrift",
            (
                *_SITZUNG,
                Platzhalter(
                    "fassung", "Öffentliche oder nichtöffentliche Fassung, dazu der Entwurfsstand", pflicht=True
                ),
                Platzhalter("verlauf", "Eröffnung und Schluss der Sitzung"),
                Platzhalter("anwesend", "Anwesende mit Funktion", in_kopfzeile=False, pflicht=True),
                Platzhalter("entschuldigt", "Entschuldigte", in_kopfzeile=False, pflicht=True),
                Platzhalter("abwesend", "Unentschuldigt Abwesende", in_kopfzeile=False, pflicht=True),
                Platzhalter(
                    "allgemeines",
                    "Allgemeiner Text der Niederschrift",
                    in_kopfzeile=False,
                    sonst_fehlt="Der Text unter „Allgemeines“ steht dann nicht im Dokument.",
                ),
                *_PUNKT,
                Platzhalter("top_zeit", "Behandelt von und bis, falls eingeschaltet", je_punkt=True),
                Platzhalter("top_protokoll", "Text zum Punkt", je_punkt=True, pflicht=True),
                Platzhalter("top_beschluss", "Beschlusstext", je_punkt=True, pflicht=True),
                Platzhalter("top_abstimmung", "Ergebnis mit Stimmenzahlen", je_punkt=True, pflicht=True),
                Platzhalter(
                    "top_namentlich",
                    "Namentliche Abstimmung",
                    je_punkt=True,
                    sonst_fehlt="Namentliche Abstimmungen stehen dann ohne die einzelnen Stimmen da.",
                ),
                Platzhalter(
                    "top_mitwirkungsverbot",
                    "Personen, die wegen Befangenheit nicht mitgewirkt haben",
                    je_punkt=True,
                    sonst_fehlt="Mitwirkungsverbote stehen dann nicht in der Niederschrift.",
                ),
                Platzhalter(
                    "berichtigungen",
                    "Berichtigungen nach der Genehmigung",
                    in_kopfzeile=False,
                    sonst_fehlt="Berichtigungen stehen dann nicht im Dokument.",
                ),
                Platzhalter("genehmigungsvermerk", "Genehmigungsvermerk", in_kopfzeile=False),
                Platzhalter("vorsitz", "Name für die Unterschrift des Vorsitzes", in_kopfzeile=False),
                Platzhalter("protokollfuehrung", "Name für die Unterschrift der Protokollführung", in_kopfzeile=False),
                *_MANDANT,
            ),
            Teil(
                {
                    "titel": "Niederschrift",
                    **_BEISPIEL_SITZUNG,
                    "fassung": "Öffentliche Fassung",
                    "verlauf": "eröffnet 18:02 Uhr, geschlossen 19:40 Uhr",
                    "anwesend": "Ada Lovelace (Vorsitzende/r); Alan Turing (Mitglied)",
                    "entschuldigt": "Grace Hopper",
                    "allgemeines": "Die Vorsitzende stellt fest, dass ordnungsgemäß geladen wurde.",
                    "vorsitz": "Ada Lovelace",
                    "protokollfuehrung": "Hedy Lamarr",
                },
                [
                    {
                        "teil": "Öffentlicher Teil",
                        "top_nummer": "1",
                        "top_betreff": "Radweg an der Hafenstraße",
                        "top_vorlage": "V/2027/012",
                        "top_protokoll": "Die Verwaltung stellt die Planung vor.",
                        "top_beschluss": "Der Ausschuss empfiehlt den Bau des Radwegs.",
                        "top_abstimmung": "Mehrheitlich angenommen (Ja: 9, Nein: 2, Enthaltungen: 1)",
                    },
                    {"top_nummer": "2", "top_betreff": "Mitteilungen", "top_protokoll": "Keine."},
                ],
            ),
        ),
        Art(
            BESCHLUSSAUSZUG,
            "Beschlussauszug",
            "beschlussauszug",
            tuple(
                Platzhalter(p.schluessel, p.titel, pflicht=p.pflicht, in_kopfzeile=False)
                for p in (
                    *_SITZUNG,
                    Platzhalter("fassung", "Öffentliche oder interne Ausfertigung", pflicht=True),
                    Platzhalter("stand", "Stand der Niederschrift: genehmigt oder vorläufig", pflicht=True),
                    Platzhalter("beschlussnummer", "Nummer des Beschlusses"),
                    Platzhalter("top_nummer", "Nummer des Tagesordnungspunkts", pflicht=True),
                    Platzhalter("top_betreff", "Betreff des Tagesordnungspunkts", pflicht=True),
                    Platzhalter("vorlage", "Nummer und Betreff der Vorlage"),
                    Platzhalter("beschluss", "Beschlusstext", pflicht=True),
                    Platzhalter("abstimmung", "Ergebnis mit Stimmenzahlen", pflicht=True),
                )
            )
            + (
                Platzhalter(
                    "namentlich",
                    "Namentliche Abstimmung",
                    in_kopfzeile=False,
                    sonst_fehlt="Namentliche Abstimmungen stehen dann ohne die einzelnen Stimmen da.",
                ),
                Platzhalter(
                    "mitwirkungsverbot",
                    "Personen, die wegen Befangenheit nicht mitgewirkt haben",
                    in_kopfzeile=False,
                    sonst_fehlt="Mitwirkungsverbote stehen dann nicht im Auszug.",
                ),
                Platzhalter(
                    "berichtigungen",
                    "Berichtigungen nach der Genehmigung",
                    in_kopfzeile=False,
                    sonst_fehlt="Berichtigungen stehen dann nicht im Auszug.",
                ),
                *_MANDANT,
            ),
            Teil(
                {
                    "titel": "Beschlussauszug",
                    **_BEISPIEL_SITZUNG,
                    "fassung": "Öffentliche Ausfertigung",
                    "stand": "Stand der genehmigten Niederschrift vom 02.02.2027",
                    "beschlussnummer": "B/2027/004",
                    "top_nummer": "1",
                    "top_betreff": "Radweg an der Hafenstraße",
                    "vorlage": "V/2027/012: Radweg an der Hafenstraße",
                    "beschluss": "Der Ausschuss empfiehlt den Bau des Radwegs.",
                    "abstimmung": "Mehrheitlich angenommen (Ja: 9, Nein: 2, Enthaltungen: 1)",
                }
            ),
        ),
    )
}


# --- Vorlage finden --------------------------------------------------------------------------------------------------


def eigene(tenant: SessionTenant, art: str, body_id: Any = None) -> SessionDocumentTemplate | None:
    """Vorlage der Körperschaft (ohne Angabe: der Standardkörperschaft)."""
    from apps.session.models import SessionDocumentTemplate

    vorlagen = SessionDocumentTemplate.objects.filter(tenant=tenant, kind=art)
    if body_id is None:
        return vorlagen.filter(body__is_default=True).first()
    return vorlagen.filter(body_id=body_id).first()


def uebersicht(tenant: SessionTenant) -> list[dict[str, Any]]:
    """Je Dokumentart, welche Körperschaften eine eigene Vorlage haben (Liste in den Einstellungen)."""
    from apps.session.models import SessionDocumentTemplate

    bodies = body_service.rangfolge(body_service.bodies(tenant))
    vorhanden = set(SessionDocumentTemplate.objects.filter(tenant=tenant).values_list("kind", "body_id"))
    return [
        {
            "art": art,
            "eigene": [body.name for body in bodies if (art.schluessel, body.pk) in vorhanden],
            "mehrere": len(bodies) > 1,
        }
        for art in ARTEN.values()
    ]


def lesen(vorlage: SessionDocumentTemplate) -> bytes:
    with vorlage.file.open("rb") as datei:
        inhalt: bytes = datei.read()
    return inhalt


# --- Ausgabe ---------------------------------------------------------------------------------------------------------


def als_word(art: str, kontext: Mapping[str, Any]) -> bytes:
    """Word-Datei aus dem Kontext des PDFs: eigene Vorlage der Körperschaft, sonst das Muster."""
    tenant, body = kontext["tenant"], _koerperschaft(kontext)
    vorlage = _vorlage(kontext, art)
    return _fuellen(art, lesen(vorlage) if vorlage is not None else muster(art), teile(art, kontext, body), tenant)


def als_pdf(art: str, kontext: Mapping[str, Any]) -> bytes | None:
    """
    PDF aus der eigenen Vorlage; ``None`` ohne Vorlage oder wenn der PDF-Dienst sie nicht ausgeben kann. Der Aufrufer
    nimmt dann das Layout von mandari: Eine Ladung geht lieber im anderen Layout hinaus als zu spät.
    """
    from apps.common import pdf_chromium, pdf_word

    if not pdf_chromium.verfuegbar() or _vorlage(kontext, art) is None:
        return None
    try:
        return pdf_word.docx_zu_pdf(als_word(art, kontext))
    except (pdf_word.WordPdfNichtMoeglichError, OSError, ValueError) as fehler:
        logger.warning("Hausvorlage „%s“ nicht als PDF ausgegeben, Layout von mandari: %s", art, type(fehler).__name__)
        return None


def vorschau(art: str, tenant: SessionTenant, body: SessionBody, daten: bytes | None = None) -> bytes:
    """Dokument mit Beispielangaben und dem eigenen Briefkopf; ``daten``: Vorlage, sonst das Muster."""
    beispiel = ARTEN[art].beispiel
    werte = {**beispiel.werte, **_mandant(tenant, body)}
    return _fuellen(art, daten or muster(art), [Teil(werte, beispiel.punkte)], tenant)


def _fuellen(art: str, daten: bytes, inhalt: list[Teil], tenant: Any) -> bytes:
    werte = inhalt[0].werte
    titel = " ".join(filter(None, (werte.get("titel"), werte.get("gremium"), werte.get("sitzung_datum"))))
    return wordvorlage.fuellen(daten, ARTEN[art].katalog, inhalt, titel=titel, verfasser=str(tenant.name))


def _sitzungen(kontext: Mapping[str, Any]) -> list[Any]:
    return [kontext["meeting"]] if "meeting" in kontext else [punkt.meeting for punkt in kontext["items"]]


def _koerperschaft(kontext: Mapping[str, Any]) -> Any:
    """Körperschaft des Gremiums; ``None``, wenn die Auszüge aus mehreren stammen."""
    tenant = kontext["tenant"]
    standard = body_service.default_body(tenant)
    kennungen = {body_service.effective_body_id(sitzung.organization, standard.pk) for sitzung in _sitzungen(kontext)}
    if len(kennungen) != 1:
        return None
    kennung = kennungen.pop()
    return standard if kennung == standard.pk else body_service.bodies(tenant, include_inactive=True).get(pk=kennung)


def _vorlage(kontext: Mapping[str, Any], art: str) -> SessionDocumentTemplate | None:
    body = _koerperschaft(kontext)
    return eigene(kontext["tenant"], art, body.pk) if body is not None else None


# --- Angaben aus dem Kontext -----------------------------------------------------------------------------------------


def teile(art: str, kontext: Mapping[str, Any], body: Any) -> list[Teil]:
    mandant = _mandant(kontext["tenant"], body)
    if art == BESCHLUSSAUSZUG:
        return [Teil({**mandant, **_auszug(punkt, kontext)}) for punkt in kontext["items"]]
    werte = {**mandant, **_sitzung(kontext["meeting"])}
    if art == EINLADUNG:
        return [Teil({**werte, **_einladung(kontext)}, _punkte(kontext, _top_einladung))]
    return [Teil({**werte, **_niederschrift(kontext)}, _punkte(kontext, _top_niederschrift))]


def _zeilen(*zeilen: Any) -> str:
    return "\n".join(str(zeile).strip() for zeile in zeilen if zeile and str(zeile).strip())


def _uhr(zeit: Any) -> str:
    return f"{zeit:%H:%M}" if zeit else ""


def _mandant(tenant: Any, body: Any) -> dict[str, str]:
    return {
        "mandant": str(tenant.name),
        "koerperschaft": str(body.name if body is not None else tenant.name),
        "anschrift": _zeilen(*(tenant.address or "").splitlines()),
        "email": tenant.contact_email or "",
        "telefon": tenant.contact_phone or "",
        "datum": f"{timezone.localdate():%d.%m.%Y}",
    }


def _sitzung(sitzung: Any) -> dict[str, str]:
    beginn, ende = timezone.localtime(sitzung.start), sitzung.end and timezone.localtime(sitzung.end)
    ortsteil = " ".join(filter(None, (sitzung.postal_code, sitzung.locality)))
    return {
        "gremium": str(sitzung.organizations_label),
        "sitzung": str(sitzung.name),
        "wochentag": date_format(beginn, "l"),
        "sitzung_datum": f"{beginn:%d.%m.%Y}",
        "beginn": _uhr(beginn),
        "ende": _uhr(ende),
        "ort": ", ".join(filter(None, (sitzung.location, sitzung.room, sitzung.street_address, ortsteil))),
    }


def _einladung(kontext: Mapping[str, Any]) -> dict[str, str]:
    angaben = kontext["format_info"]
    format_zeilen: list[Any] = []
    if angaben.is_remote:
        format_zeilen = [
            angaben.description,
            angaben.remote_access,
            angaben.legal_basis,
            f"Begründung: {angaben.reason}" if angaben.reason else "",
            *angaben.notices,
        ]
    hinweis = ""
    if not kontext["include_non_public"] and stufe(kontext["meeting"]) != OEFFENTLICH:
        hinweis = "Nichtöffentliche Sitzung: Die Tagesordnung erhalten nur die Mitglieder des Gremiums."
    elif not kontext["agenda_public"] and not kontext["agenda_non_public"]:
        hinweis = "Keine Tagesordnungspunkte."
    return {
        "titel": kontext["title"],
        "sitzungsformat": _zeilen(*format_zeilen),
        "oeffentlichkeit": " ".join(filter(None, (angaben.public_hint, angaben.public_url))),
        "hinweis": hinweis,
    }


def _punkte(kontext: Mapping[str, Any], angaben: Any) -> list[dict[str, str]]:
    """Tagesordnungspunkte beider Teile samt Unterpunkten; ``teil`` nur am ersten jedes Teils."""
    ergebnis: list[dict[str, str]] = []
    for titel, punkte in (
        ("Öffentlicher Teil", kontext["agenda_public"]),
        ("Nichtöffentlicher Teil", kontext["agenda_non_public"]),
    ):
        flach = [eintrag for punkt in punkte for eintrag in (punkt, *punkt.children_list)]
        for nummer, punkt in enumerate(flach):
            ergebnis.append({"teil": "" if nummer else titel, **_top(punkt), **angaben(punkt, kontext)})
    return ergebnis


def _top(punkt: Any) -> dict[str, str]:
    betreff = str(punkt.name)
    if punkt.is_supplementary:
        betreff += " (Nachtrag)"
    if punkt.is_withdrawn:
        betreff += " (abgesetzt)"
    return {
        "top_nummer": str(punkt.number or ""),
        "top_betreff": betreff,
        "top_vorlage": str(punkt.paper.reference or "") if punkt.paper and punkt.paper_visible else "",
    }


def _top_einladung(punkt: Any, kontext: Mapping[str, Any]) -> dict[str, str]:
    return {"top_hinweis": str(getattr(punkt, "residents_questions_note", "") or "")}


def _top_niederschrift(punkt: Any, kontext: Mapping[str, Any]) -> dict[str, str]:
    zeit = ""
    if kontext["protocol"].show_timings and punkt.start_time:
        zeit = f"Behandelt {_uhr(punkt.start_time)}" + (f"–{_uhr(punkt.end_time)}" if punkt.end_time else "") + " Uhr"
    werte = {
        "top_zeit": zeit,
        "top_protokoll": _mit_noe(punkt.protocol_note, punkt.protocol_note_np),
        "top_beschluss": _mit_noe(punkt.resolution_text, punkt.resolution_np),
        "top_abstimmung": _abstimmung(punkt) if punkt.vote_result != "pending" else "",
        "top_namentlich": _namentlich(punkt),
        "top_mitwirkungsverbot": _mitwirkungsverbot(punkt),
    }
    if punkt.is_withdrawn and punkt.withdrawn_reason:
        werte["top_betreff"] = f"{_top(punkt)['top_betreff'].removesuffix(')')}: {punkt.withdrawn_reason})"
    return werte


def _mit_noe(oeffentlich: Any, nichtoeffentlich: Any) -> str:
    """Text beider Teile; der nichtöffentliche steht nur in der internen Fassung im Kontext und ist gekennzeichnet."""
    return _zeilen(oeffentlich, f"[Nichtöffentlich] {nichtoeffentlich}" if nichtoeffentlich else "")


def _abstimmung(punkt: Any) -> str:
    weise = f" ({punkt.get_voting_method_display()})" if punkt.voting_method != "summary" else ""
    zahlen = f"(Ja: {punkt.votes_yes}, Nein: {punkt.votes_no}, Enthaltungen: {punkt.votes_abstain})"
    return f"{punkt.get_vote_result_display()}{weise} {zahlen}"


def _namentlich(punkt: Any) -> str:
    return ", ".join(f"{s.person.display_name} ({s.get_vote_display()})" for s in punkt.roll_call_votes)


def _mitwirkungsverbot(punkt: Any) -> str:
    return ", ".join(str(person.display_name) for person in punkt.excluded_persons)


def _berichtigungen(vermerke: Iterable[Mapping[str, Any]]) -> str:
    return _zeilen(
        *(
            f"Berichtigung vom {v['date']:%d.%m.%Y} ({v['reason']}): {v['subject']}"
            + (f"; {'; '.join(v['changes'])}" if v["changes"] else "")
            for v in vermerke
        )
    )


def _niederschrift(kontext: Mapping[str, Any]) -> dict[str, str]:
    niederschrift, sitzung = kontext["protocol"], kontext["meeting"]
    fassung = kontext["variant_label"]
    if niederschrift.status not in ("published", "approved"):
        fassung += f" · Entwurfsstand: {niederschrift.get_status_display()}"
    verlauf = ""
    if niederschrift.show_timings and sitzung.actual_start:
        verlauf = f"eröffnet {_uhr(timezone.localtime(sitzung.actual_start))} Uhr"
        if sitzung.actual_end:
            verlauf += f", geschlossen {_uhr(timezone.localtime(sitzung.actual_end))} Uhr"
    personen = kontext["participants"]
    return {
        "titel": "Niederschrift",
        "fassung": fassung,
        "verlauf": verlauf,
        "anwesend": "; ".join(
            f"{a.person.display_name} ({', '.join(filter(None, (a.get_role_display(), a.presence_note)))})"
            for a in personen["present"]
        ),
        "entschuldigt": "; ".join(str(a.person.display_name) for a in personen["excused"]),
        "abwesend": "; ".join(str(a.person.display_name) for a in personen["absent"]),
        "allgemeines": _mit_noe(niederschrift.content, kontext["content_np"]),
        "berichtigungen": _berichtigungen(kontext["corrections"]),
        "genehmigungsvermerk": niederschrift.approval_note or "",
        "vorsitz": niederschrift.chair_name or "",
        "protokollfuehrung": niederschrift.recorder_name or "",
    }


def _stufe(punkt: Any) -> str:
    """Zusatz hinter dem Betreff, wenn ein TOP nicht öffentlich ist."""
    return "" if stufe(punkt) == OEFFENTLICH else f" ({STUFEN[stufe(punkt)]})"


def _auszug(punkt: Any, kontext: Mapping[str, Any]) -> dict[str, str]:
    vorlage = punkt.paper if punkt.paper and punkt.paper_visible else None
    return {
        **_sitzung(punkt.meeting),
        "titel": "Beschlussauszug",
        "fassung": kontext["variant_label"],
        "stand": punkt.protocol_state,
        "beschlussnummer": punkt.resolution_number or "",
        "top_nummer": str(punkt.number or ""),
        "top_betreff": f"{punkt.name}{_stufe(punkt)}",
        "vorlage": f"{vorlage.reference}: {vorlage.name}" if vorlage is not None else "",
        "beschluss": _mit_noe(punkt.resolution_text, punkt.resolution_np) or "Kein Beschlusstext erfasst.",
        "abstimmung": _abstimmung(punkt),
        "namentlich": _namentlich(punkt),
        "mitwirkungsverbot": _mitwirkungsverbot(punkt),
        "berichtigungen": _berichtigungen(punkt.correction_notes),
    }


# --- Muster ----------------------------------------------------------------------------------------------------------


def muster(art: str) -> bytes:
    """
    Word-Datei mit allen üblichen Platzhaltern: Ausgangspunkt für eine eigene Vorlage und Layout der Word-Ausgabe ohne
    eigene. Überschriften und Tabellenköpfe sind ausgezeichnet, damit Vorleseprogramme sie erkennen.
    """
    from docx import Document

    doc = Document()
    _muster_seite(doc)
    if art == BESCHLUSSAUSZUG:
        _muster_auszug(doc)
    else:
        doc.add_heading("{titel}", level=1)
        if art == NIEDERSCHRIFT:
            doc.add_paragraph("{fassung}")
        else:
            doc.add_paragraph("{gremium}")
        _muster_angaben(
            doc,
            ("Sitzung", "{sitzung}"),
            *((("Gremium", "{gremium}"),) if art == NIEDERSCHRIFT else ()),
            ("Termin", "{wochentag}, {sitzung_datum}, {beginn} Uhr"),
            *((("Verlauf", "{verlauf}"),) if art == NIEDERSCHRIFT else ()),
            ("Ort", "{ort}"),
            *((("Format", "{sitzungsformat}"), ("Öffentlichkeit", "{oeffentlichkeit}")) if art == EINLADUNG else ()),
        )
        (_muster_niederschrift if art == NIEDERSCHRIFT else _muster_einladung)(doc)
    ausgabe = io.BytesIO()
    doc.save(ausgabe)
    return wordvorlage.bereinigen(ausgabe.getvalue())


def _muster_seite(doc: Any) -> None:
    from docx.enum.text import WD_ALIGN_PARAGRAPH
    from docx.oxml.ns import qn
    from docx.shared import Mm, Pt, RGBColor

    schrift = schriften.aufloesen(None).fuer_office
    for name, groesse in (("Normal", 10.5), ("Heading 1", 14), ("Heading 2", 12), ("Heading 3", 10.5)):
        stil = doc.styles[name]
        stil.font.name, stil.font.size, stil.font.color.rgb = schrift, Pt(groesse), RGBColor(0x11, 0x11, 0x11)
        fonts = stil.element.get_or_add_rPr().find(qn("w:rFonts"))
        for attribut in list(fonts.attrib):
            del fonts.attrib[attribut]
        for attribut in ("w:ascii", "w:hAnsi", "w:cs", "w:eastAsia"):
            fonts.set(qn(attribut), schrift)
    seite = doc.sections[0]
    seite.page_width, seite.page_height = Mm(210), Mm(297)
    seite.top_margin, seite.bottom_margin, seite.left_margin, seite.right_margin = Mm(30), Mm(22), Mm(25), Mm(20)
    kopf = seite.header.paragraphs[0]
    kopf.add_run("{mandant}").bold = True
    zeile = seite.header.add_paragraph("{anschrift}")
    zeile.runs[0].font.size = Pt(8)
    fuss = seite.footer.paragraphs[0]
    fuss.alignment = WD_ALIGN_PARAGRAPH.CENTER
    _feld(fuss, "Seite ", "PAGE")
    _feld(fuss, " von ", "NUMPAGES")
    # Am Absatzformat: LibreOffice nimmt für das Ergebnis eines Feldes nicht die Schriftgröße des Laufs
    doc.styles["Footer"].font.size = Pt(8)


def _feld(absatz: Any, davor: str, befehl: str) -> None:
    from docx.oxml import OxmlElement
    from docx.oxml.ns import qn

    absatz.add_run(davor)
    lauf = absatz.add_run()
    for art, text in (("begin", ""), ("", befehl), ("end", "")):
        element = OxmlElement("w:fldChar" if art else "w:instrText")
        if art:
            element.set(qn("w:fldCharType"), art)
        else:
            element.text = text
        lauf._r.append(element)


def _spalten(tabelle: Any, *breiten_mm: int) -> None:
    from docx.shared import Mm

    tabelle.autofit = False
    for spalte, breite in zip(tabelle.columns, breiten_mm, strict=True):
        spalte.width = Mm(breite)
        for zelle in spalte.cells:
            zelle.width = Mm(breite)


def _dicht(*zellen: Any) -> None:
    from docx.shared import Pt

    for zelle in zellen:
        for absatz in zelle.paragraphs:
            absatz.paragraph_format.space_before = absatz.paragraph_format.space_after = Pt(2)


def _muster_angaben(doc: Any, *angaben: tuple[str, str]) -> None:
    """Angaben als Tabelle ohne Rahmen; die Zeile entfällt, wenn der Platzhalter leer ist."""
    from docx.shared import Pt

    tabelle = doc.add_table(rows=0, cols=2)
    for name, wert in angaben:
        zellen = tabelle.add_row().cells
        zellen[0].paragraphs[0].add_run(name).bold = True
        zellen[1].text = wert
        _dicht(*zellen)
    _spalten(tabelle, 35, 130)
    doc.add_paragraph().paragraph_format.space_after = Pt(0)


def _muster_einladung(doc: Any) -> None:
    from docx.oxml import OxmlElement

    doc.add_heading("Tagesordnung", level=2)
    doc.add_paragraph("{hinweis}")
    tabelle = doc.add_table(rows=3, cols=3)
    tabelle.style = "Table Grid"
    for zelle, text in zip(tabelle.rows[0].cells, ("TOP", "Betreff", "Vorlage"), strict=True):
        zelle.paragraphs[0].add_run(text).bold = True
    tabelle.rows[0]._tr.get_or_add_trPr().append(OxmlElement("w:tblHeader"))
    _spalten(tabelle, 15, 115, 35)
    teil = tabelle.rows[1].cells[0].merge(tabelle.rows[1].cells[2])
    teil.paragraphs[0].add_run("{teil}").bold = True
    nummer, betreff, vorlage = tabelle.rows[2].cells
    nummer.text, betreff.text, vorlage.text = "{top_nummer}", "{top_betreff}", "{top_vorlage}"
    betreff.add_paragraph("{top_hinweis}")
    for zeile in tabelle.rows:
        _dicht(*zeile.cells)
    doc.add_paragraph()
    doc.add_paragraph("{mandant}\nDer Sitzungsdienst")


def _absatz(doc: Any, name: str, platzhalter: str, danach: str = "") -> None:
    absatz = doc.add_paragraph()
    absatz.add_run(f"{name}: ").bold = True
    absatz.add_run(platzhalter + danach)


def _muster_niederschrift(doc: Any) -> None:
    doc.add_heading("Teilnehmerverzeichnis", level=2)
    for name, platzhalter in (
        ("Anwesend", "{anwesend}"),
        ("Entschuldigt", "{entschuldigt}"),
        ("Unentschuldigt abwesend", "{abwesend}"),
    ):
        _absatz(doc, name, platzhalter)
    doc.add_paragraph("{allgemeines}")
    doc.add_heading("Verhandlung der Tagesordnung", level=2)
    doc.add_paragraph("{je_top}")
    doc.add_heading("{teil}", level=2)
    doc.add_heading("TOP {top_nummer}: {top_betreff}", level=3)
    doc.add_paragraph("{top_zeit}")
    _absatz(doc, "Vorlage", "{top_vorlage}")
    doc.add_paragraph("{top_protokoll}")
    _absatz(doc, "Beschluss", "{top_beschluss}")
    _absatz(doc, "Abstimmung", "{top_abstimmung}")
    _absatz(doc, "Namentlich", "{top_namentlich}")
    _absatz(doc, "Mitwirkungsverbot wegen Befangenheit", "{top_mitwirkungsverbot}")
    doc.add_paragraph("{ende_top}")
    doc.add_paragraph("{berichtigungen}")
    _absatz(doc, "Genehmigungsvermerk", "{genehmigungsvermerk}")
    doc.add_paragraph()
    tabelle = doc.add_table(rows=1, cols=2)
    for zelle, platzhalter, funktion in zip(
        tabelle.rows[0].cells, ("{vorsitz}", "{protokollfuehrung}"), ("Vorsitz", "Protokollführung"), strict=True
    ):
        zelle.text = "____________________________"
        zelle.add_paragraph(platzhalter)
        zelle.add_paragraph(funktion)
        _dicht(zelle)


def _muster_auszug(doc: Any) -> None:
    doc.add_heading("{titel}", level=1)
    doc.add_paragraph("{fassung} · {stand}")
    _muster_angaben(
        doc,
        ("Beschluss-Nr.", "{beschlussnummer}"),
        ("Sitzung", "{sitzung} am {sitzung_datum}"),
        ("Gremium", "{gremium}"),
        ("TOP", "{top_nummer} — {top_betreff}"),
        ("Vorlage", "{vorlage}"),
    )
    doc.add_heading("Beschluss", level=2)
    doc.add_paragraph("{beschluss}")
    doc.add_heading("Abstimmungsergebnis", level=2)
    doc.add_paragraph("{abstimmung}")
    _absatz(doc, "Namentlich", "{namentlich}")
    _absatz(doc, "Mitwirkungsverbot wegen Befangenheit", "{mitwirkungsverbot}")
    _absatz(doc, "Berichtigungen", "{berichtigungen}")
    doc.add_heading("Auszugsvermerk", level=2)
    doc.add_paragraph(
        "Auszug aus der Niederschrift über die Sitzung des Gremiums {gremium} am {sitzung_datum}. Für die Richtigkeit "
        "der Ausfertigung:"
    )
    doc.add_paragraph("{mandant}, den {datum}")
    doc.add_paragraph("____________________________\nDer Sitzungsdienst")
