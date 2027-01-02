# SPDX-License-Identifier: AGPL-3.0-or-later
"""
SEO Utilities für mandari Insight.

Generiert SEO-relevante Metadaten für alle öffentlichen Seiten.
- Open Graph Tags
- Twitter Cards
- Canonical URLs
- JSON-LD Structured Data (je Seite das Objekt und als zweites Element die Brotkrumen)

Titel und Descriptions der Detailseiten (Issue #914) nennen, wonach Menschen suchen: Betreff bzw. Gremium,
Person oder Beschluss und die Kommune – genau einmal, auch im Bürgerportal einer Körperschaft, dessen
Titelzusatz sonst ebenfalls die Kommune ist. Die Description ergänzt den Titel um Stand, Termin und Umfang.
Alle Angaben kommen aus dem, was die Views ohnehin laden; hier entstehen keine Abfragen außer über die
schon genutzten Beziehungen (``body``, vorgeladene Gremien). Ausnahme ist der Ort einer Sitzung
(``services.sitzungsort``): höchstens je eine kleine Abfrage, wenn die Sitzung ihn nur verweist bzw. keinen nennt.

Der Seitentitel (``<title>``) hat höchstens ``TITEL_MAX`` Zeichen (Issue #939, Bing: „Title too long“). Detail- und
Stadtseiten tragen statt „| mandari Insight“ den kurzen Zusatz „| mandari“, nur wenn er noch passt (Issue #1309,
``templates/partials/titel_marke.html``); die Marke steht außerdem in ``og:site_name``. Wird es eng,
fallen zuerst Zusätze weg (die Art vor der Drucksachennummer), dann wird das Thema gekürzt – ohne Füllwort vor dem
„…“; die Kommune bleibt (``seitentitel``). ``og:title`` und die Namen in den strukturierten Daten bleiben ausführlich.

Die Brotkrumen der strukturierten Daten führen nur über Adressen, die Suchmaschinen direkt erreichen
(Bürgerportal → Kommune → Liste → Objekt, Issue #939). Die Listen der Sitzungen, Vorgänge, Gremien und Personen
sind kanonisch unter ihrer Adresse je Kommune (``/insight/k/<slug>/vorgaenge/``, ``get_list_seo``).
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from datetime import date, datetime
from typing import Any
from urllib.parse import urlencode

from django.core.serializers.json import DjangoJSONEncoder
from django.http import HttpRequest
from django.templatetags.static import static
from django.urls import NoReverseMatch, reverse
from django.utils import timezone
from django.utils.safestring import SafeString, mark_safe

from . import portaldomains
from .navigation import AREA_PAGES
from .services.indexierung import blaetteransicht, liste_der_kommune, stadtseite_url
from .services.paper_status import NONE as STAND_UNBEKANNT
from .services.paper_status import PaperStatus, in_committee
from .services.search_presentation import normalize_paper_type

#: Wie ``django.utils.html.json_script``: Maskiert, kann JSON nie aus einem ``<script>``-Element
#: ausbrechen (``</script>``, ``<!--``) und bleibt gültiges JSON. U+2028/2029 dazu für Alt-Parser.
_SCRIPT_JSON_ESCAPES = {
    ord("<"): "\\u003C",
    ord(">"): "\\u003E",
    ord("&"): "\\u0026",
    0x2028: "\\u2028",
    0x2029: "\\u2029",
}

#: Längster Seitentitel (Zeichen, HTML-entschlüsselt); Bing meldet längere als „Title too long“ (Issue #939)
TITEL_MAX = 70
#: Längster Betreff bzw. Name in ``og:title`` und Brotkrumen (Zeichen, an einer Wortgrenze gekürzt)
TITEL_BETREFF_MAX = 70
#: Ein gekürzter Zusatz im Seitentitel (die Rolle einer Person) erscheint nur ab so viel Platz, sonst fällt er weg
_ZUSATZ_MIN = 15
#: So viel Platz behält das Thema im Seitentitel mindestens, auch neben einem sehr langen Namen der Kommune
_THEMA_MIN = 20
#: Längste Description (Zeichen); mehr zeigen Suchmaschinen nicht
DESCRIPTION_MAX = 160
#: Ein Teil der Description, der nicht mehr ganz passt, erscheint gekürzt nur ab so viel Platz
_DESCRIPTION_REST_MIN = 30
#: Vor der KI-Zusammenfassung in Description und JSON-LD: Suchergebnisse und Vorschaukarten zeigen den Text ohne die
#: Seite, die Kennzeichnung muss deshalb im Text selbst stehen (EU AI Act Art. 50, Issue #938)
KI_ZUSAMMENFASSUNG_PRAEFIX = "KI-Zusammenfassung:"
#: Längste Art eines Vorgangs im Titel („Vorlage“, „Antrag“, „Große Anfrage“); längere Kategorien → „Vorgang“
_ART_MAX = 25
#: Längster Sitzungsort in der Description
_ORT_MAX = 60
#: So viele Gremien nennt die Description einer Person (JSON-LD: so viele Mitgliedschaften)
_GREMIEN_MAX = 4
_MITGLIEDSCHAFTEN_LD_MAX = 10
#: „Fraktion “ vor dem Namen einer Fraktion (in der Description steht schon „Fraktion:“)
_FRAKTION_VORAN = re.compile(r"^Fraktion\s+", re.IGNORECASE)
#: Ein Wort endet am Schnitt, wenn danach höchstens Satzzeichen und dann ein Leerzeichen oder das Ende folgen
_WORTENDE = re.compile(r"[,;:!?]*(?: |$)")
#: Steht nach dem Kürzen nicht vor dem „…“: Satzzeichen …
_SCHNITT_REST = " ,;:-–/&"
#: … und Füllwörter (Artikel, Präpositionen, Konjunktionen; nur klein geschrieben – „DIE LINKE“ bleibt)
_FUELLWOERTER = frozenset(
    {
        *("der", "die", "das", "des", "dem", "den", "ein", "eine", "einer", "eines", "einem"),
        *("in", "im", "ins", "zur", "zum", "zu", "für", "von", "vom", "an", "am", "auf", "aus", "mit", "bei", "über"),
        *("nach", "gegen", "durch", "und", "oder", "sowie"),
    }
)
_WOCHENTAGE = ("Montag", "Dienstag", "Mittwoch", "Donnerstag", "Freitag", "Samstag", "Sonntag")


def script_json(value: Any) -> SafeString:
    """JSON zum Einbetten in ein ``<script>``-Element (JSON-LD, Diagrammdaten).

    Die Werte stammen oft aus fremden Ratsinformationssystemen oder von Bürger:innen.
    """
    text = json.dumps(value, ensure_ascii=False, cls=DjangoJSONEncoder).translate(_SCRIPT_JSON_ESCAPES)
    return mark_safe(text)  # durch die Maskierung oben sicher


#: Standardbild für Vorschauen beim Teilen (``og:image``), 1200 × 630 Pixel wie in den Seitenköpfen angegeben
VORSCHAUBILD = "images/og-default.png"


@dataclass
class SEOContext:
    """
    Container für SEO-Metadaten einer Seite.

    Wird in Templates für Meta-Tags verwendet. ``title`` ist der Seitentitel ohne den Zusatz des
    Rahmens („| mandari Insight“), ``og_title`` der ausführlichere Titel für ``og:title`` und
    ``twitter:title`` (leer: wie ``title``). ``breadcrumbs`` (Name, absolute URL) erscheinen als zweites
    JSON-LD-Element (``BreadcrumbList``).
    """

    title: str
    description: str
    canonical_url: str
    og_type: str = "website"
    og_image: str | None = None
    og_locale: str = "de_DE"
    twitter_card: str = "summary"
    json_ld: dict[str, Any] | None = None
    keywords: list[str] = field(default_factory=list)
    robots: str = "index, follow"
    author: str = "mandari"
    breadcrumbs: list[tuple[str, str]] = field(default_factory=list)
    og_title: str = ""
    #: Blätteransicht mit eigener kanonischer Adresse; sie bleibt im Index (``services.indexierung.listenseite``)
    eigene_ansicht: bool = False

    def to_dict(self) -> dict[str, Any]:
        """Konvertiert zu Dictionary für Template-Rendering."""
        return {
            "title": self.title,
            "og_title": self.og_title or self.title,
            "description": self.description,
            "canonical_url": self.canonical_url,
            "og_type": self.og_type,
            "og_image": self.og_image,
            "og_locale": self.og_locale,
            "twitter_card": self.twitter_card,
            "json_ld": script_json(self.json_ld) if self.json_ld else None,
            "json_ld_brotkrumen": script_json(breadcrumb_json_ld(self.breadcrumbs)) if self.breadcrumbs else None,
            "keywords": ", ".join(k for k in self.keywords if k) if self.keywords else None,
            "robots": self.robots,
            "author": self.author,
            "eigene_ansicht": self.eigene_ansicht,
        }


def get_site_url() -> str:
    """Öffentliche Adresse der Seiten: Domain der Kommune in deren Anfragen, sonst ``SITE_URL`` (``portaldomains``)."""
    return portaldomains.basis()


def build_canonical_url(request: HttpRequest, path: str | None = None, *, body: Any = None) -> str:
    """
    Baut die kanonische URL für eine Seite.

    Args:
        request: Django HttpRequest
        path: Optionaler Pfad (sonst request.path)
        body: Kommune der Seite; hat sie eine eigene Domain, liegt das Original dort

    Returns:
        Vollständige kanonische URL
    """
    return _absolut(path or request.path, body)


# =============================================================================
# Bausteine für Titel, Descriptions und Brotkrumen
# =============================================================================


def kuerzen(wert: Any, limit: int) -> str:
    """Text auf höchstens ``limit`` Zeichen an einer Wortgrenze kürzen, mit „…“ am Ende."""
    text = " ".join(str(wert or "").split())
    if len(text) <= limit:
        return text
    cut = text[: limit - 1]
    # Endet der Schnitt mitten im Wort, fällt das angeschnittene Wort weg; ein ganzes Wort davor bleibt, auch wenn
    # ihm nur ein Satzzeichen folgt („Umwelt, Klimaschutz,“ → „Umwelt, Klimaschutz…“)
    if not _WORTENDE.match(text, limit - 1) and " " in cut:
        cut = cut[: cut.rindex(" ")]
    # Keine offene Klammer vor dem „…“ („Mitglied (sachk.…“ → „Mitglied…“) – aber nur, wenn davor noch mindestens die
    # Hälfte bleibt; sonst bliebe von „Antrag (CDU-Fraktion, SPD-Fraktion, …) zur Sache“ nur „Antrag…“
    if cut.count("(") > cut.count(")"):
        davor = cut[: cut.rindex("(")].rstrip(_SCHNITT_REST)
        if 2 * len(davor) >= limit:
            cut = davor
    # Kein Füllwort und kein übrig gebliebenes Satzzeichen vor dem „…“: „Haushaltsmittel der…“ → „Haushaltsmittel…“
    woerter = cut.rstrip(_SCHNITT_REST).split(" ")
    while len(woerter) > 1 and woerter[-1] in _FUELLWOERTER:
        woerter = " ".join(woerter[:-1]).rstrip(_SCHNITT_REST).split(" ")
    return " ".join(woerter).rstrip(_SCHNITT_REST) + "…"


def beschreibung(*teile: str, limit: int = DESCRIPTION_MAX) -> str:
    """Description aus Sätzen in Rangfolge: ganze Sätze, solange sie passen, dann höchstens ein gekürzter."""
    text = ""
    for teil in teile:
        teil = " ".join(str(teil or "").split())
        if not teil:
            continue
        kandidat = f"{text} {teil}".strip()
        if len(kandidat) <= limit:
            text = kandidat
            continue
        rest = limit - len(text) - (1 if text else 0)
        if rest >= _DESCRIPTION_REST_MIN or not text:
            text = f"{text} {kuerzen(teil, rest)}".strip()
        break
    return text


def _datum(value: date | datetime | None) -> str:
    """Datum als „TT.MM.JJJJ“ in Ortszeit (Sitzungen am späten Abend liegen in UTC schon am Folgetag)."""
    if value is None:
        return ""
    if isinstance(value, datetime) and timezone.is_aware(value):
        value = timezone.localtime(value)
    return value.strftime("%d.%m.%Y")


def _kommune(body: Any) -> str:
    return str(body.get_display_name() or "") if body is not None else ""


def _nennt(text: str, name: str) -> bool:
    """Steht ``name`` als eigenes Wort im Text („Rat der Stadt Münster“ nennt „Münster“)?"""
    return bool(name) and re.search(rf"(?<!\w){re.escape(name)}(?!\w)", text, re.IGNORECASE) is not None


def mit_kommune(haupt: str, kommune: str, trenner: str = ", ") -> str:
    """Kommune an den Titel hängen – nur, wenn er sie nicht schon nennt (nie doppelt)."""
    if not kommune or _nennt(haupt, kommune):
        return haupt
    return f"{haupt}{trenner}{kommune}" if haupt else kommune


def seitentitel(
    varianten: Iterable[str], thema: str, kommune: str = "", *, nach_thema: str = "", trenner: str = ", "
) -> str:
    """Seitentitel mit höchstens ``TITEL_MAX`` Zeichen (Issue #939): Thema, dann Kommune, dann Zusätze.

    ``varianten`` sind Titel ohne Kommune in Rangfolge, die ausführlichste zuerst („Betreff – Vorlage V/1/2030“,
    „Betreff“); es gilt die erste, die mit der Kommune passt. Passt keine, wird ``thema`` an einer Wortgrenze
    gekürzt; ``nach_thema`` (das Datum einer Sitzung) und die Kommune bleiben dahinter stehen. Die Kommune
    erscheint nur einmal (``mit_kommune``) und fällt nie weg, nur ein absurd langer Name wird selbst gekürzt.
    """
    for haupt in varianten:
        titel = mit_kommune(haupt, kommune, trenner)
        if len(titel) <= TITEL_MAX:
            return titel
    gekuerzt = kuerzen(thema, TITEL_MAX - len(nach_thema)) + nach_thema
    if not kommune or _nennt(gekuerzt, kommune):
        return kuerzen(gekuerzt, TITEL_MAX)
    # Die Kommune stand im weggekürzten Teil oder gar nicht im Thema: Platz für sie lassen
    anhang = f"{trenner}{kommune}"
    platz = max(TITEL_MAX - len(nach_thema) - len(anhang), _THEMA_MIN)
    return kuerzen(f"{kuerzen(thema, platz)}{nach_thema}{anhang}", TITEL_MAX)


def _ohne_leere(wert: Any) -> Any:
    """JSON-LD ohne leere Angaben (``None``, „“, leere Listen und Objekte)."""
    if isinstance(wert, dict):
        bereinigt = {k: _ohne_leere(v) for k, v in wert.items()}
        return {k: v for k, v in bereinigt.items() if v not in (None, "", [], {})}
    if isinstance(wert, list):
        return [v for v in (_ohne_leere(v) for v in wert) if v not in (None, "", [], {})]
    return wert


def _gebiet(kommune: str) -> dict[str, str] | None:
    return {"@type": "AdministrativeArea", "name": kommune} if kommune else None


def _verwaltung(kommune: str, url: str = "") -> dict[str, str] | None:
    """Verwaltung der Kommune als Organisation, mit ``url`` (Seite der Kommune), sofern bekannt."""
    if not kommune:
        return None
    verwaltung = {"@type": "GovernmentOrganization", "name": kommune}
    if url:
        verwaltung["url"] = url
    return verwaltung


def _absolut(path: str, body: Any = None) -> str:
    return portaldomains.absolut(path, getattr(body, "pk", None))


def organisation_ld(body: Any = None) -> dict[str, str]:
    """
    Betreiber des Bürgerportals als ``Organization`` mit derselben ``@id`` wie auf der Website (``/#organisation``).

    Suchmaschinen und KI-Suchen verbinden so jede Seite mit einem Anbieter, statt ihn zu raten: Herausgeber der Seite
    ist mandari, Urheber der Ratsinformationen die Kommune (``author``). Liegt die Seite von ``body`` auf der eigenen
    Domain der Kommune, ist sie selbst Anbieter (Epic #2040).
    """
    domain = portaldomains.domain_der_seite(getattr(body, "pk", None))
    if domain is not None:
        return {
            "@type": "GovernmentOrganization",
            "@id": f"{domain.basis}/#kommune",
            "name": domain.kommune,
            "url": f"{domain.basis}/",
        }
    basis = _absolut("/")
    return {"@type": "Organization", "@id": f"{basis}#organisation", "name": "mandari", "url": basis}


def _stadtseite_ld(body: Any) -> dict[str, str] | None:
    """Stadtseite der Kommune als ``CollectionPage`` für ``isPartOf`` der Detailseiten; ``None`` ohne Stadtseite."""
    seite = seite_der_kommune(body) if body is not None else ""
    if not seite:
        return None
    return {"@type": "CollectionPage", "@id": seite, "url": seite, "name": f"Ratsinformationen {_kommune(body)}"}


def vorschaubild(bild: str | None = None) -> str:
    """
    Absolute Adresse des Vorschaubilds für ``og:image`` und ``twitter:image`` (Issue #1259): das Bild der Seite,
    sonst das Standardbild (``VORSCHAUBILD``). Beide Angaben verlangen eine vollständige URL; eine relative wie
    ``/static/images/og-default.png`` ignorieren Dienste beim Teilen. Basis ist ``SITE_URL`` wie bei der kanonischen
    Adresse; ein schon absolutes Bild bleibt, wie es ist.
    """
    return _absolut(bild or static(VORSCHAUBILD))


def seite_der_kommune(body: Any) -> str:
    """Absolute Adresse der Seite einer Kommune (``/insight/k/<slug>/``), leer, wo es keine erreichbare gibt.

    Wie die sichtbaren Brotkrumen über ``stadtseite_url``: nur gelistete, nicht gelöschte Kommunen mit Slug.
    Der Einstieg einer nicht gelisteten Kommune (z. B. einer ausgeblendeten Pilotquelle) antwortet mit 404,
    obwohl ihre Detailseiten direkt erreichbar bleiben.
    """
    try:
        seite = stadtseite_url(body)
    except NoReverseMatch:  # Slug aus Altbestand, der nicht mehr zum Muster passt
        return ""
    return _absolut(seite, body) if seite else ""


#: URL-Name einer Liste → ihr Name in den Brotkrumen („Vorgänge“)
_LISTEN_NAMEN = {list_name: label for label, list_name in AREA_PAGES.values()}


def brotkrumen(body: Any, name: str, url: str, liste: str = "") -> list[tuple[str, str]]:
    """Brotkrumen für die strukturierten Daten: Bürgerportal → Kommune → Liste → Objekt.

    Die Kommune erscheint mit ihrer Seite (``/insight/k/<slug>/``), sofern sie eine erreichbare hat
    (``seite_der_kommune``: gelistet, mit Slug). Mit ``liste`` (URL-Name, etwa ``paper_list``) folgt die Liste des
    Bereichs unter ihrer Adresse je Kommune (``/insight/k/<slug>/vorgaenge/``, Issue #939) – nur, wenn es die gibt;
    wie in den sichtbaren Brotkrumen der Kopfzeile.
    """
    krumen: list[tuple[str, str]] = []
    # Auf ihrer eigenen Domain ist die Kommune selbst der Anfang
    if portaldomains.domain_der_seite(getattr(body, "pk", None)) is None:
        krumen.append(("mandari Insight", _absolut(reverse("insight_core:insight:portal_home"))))
    seite = seite_der_kommune(body)
    if seite:
        krumen.append((_kommune(body), seite))
        eigene = liste_der_kommune(body, liste) if liste else ""
        if eigene and _absolut(eigene, body) != url:
            krumen.append((_LISTEN_NAMEN.get(liste, ""), _absolut(eigene, body)))
    krumen.append((name, url))
    return krumen


def breadcrumb_json_ld(krumen: Sequence[tuple[str, str]]) -> dict[str, Any]:
    """``BreadcrumbList`` nach schema.org aus (Name, absolute URL)."""
    return {
        "@context": "https://schema.org",
        "@type": "BreadcrumbList",
        "itemListElement": [
            {"@type": "ListItem", "position": nummer, "name": name, "item": url}
            for nummer, (name, url) in enumerate(krumen, start=1)
        ],
    }


# =============================================================================
# Entitäts-spezifische SEO-Generatoren
# =============================================================================


def art_kurz(paper_type: str | None, body_slug: str = "") -> str:
    """Art eines Vorgangs für den Titel: „Vorlage“, „Antrag“, „Anfrage“ …; Sammelkategorien → „Vorgang“."""
    art = normalize_paper_type(paper_type, body_slug)
    if art.lower() == "anträge":  # Kategorie im Plural („Vorlagen“ fasst normalize_paper_type schon)
        art = "Antrag"
    if not art or len(art) > _ART_MAX or len(art.split()) > 2:
        return "Vorgang"
    return art


def betreff(paper: Any) -> str:
    """
    Betreff eines Vorgangs ohne vorangestellte Drucksachennummer („V/0881/2011 Radweg …“ → „Radweg …“); bei Eingaben
    aus der Einwohnerschaft und Bauanträgen ohne Hausnummer (``OParlPaper.titel_oeffentlich``, Issue #1269).
    """
    name = " ".join(str(getattr(paper, "titel_oeffentlich", None) or paper.name or "").split())
    nummer = (paper.reference or "").strip()
    if nummer and name.lower().startswith(nummer.lower()):
        name = name[len(nummer) :].lstrip(" :–-,")
    return name


def _nummer(paper: Any) -> str:
    return " ".join(str(paper.reference or "").split())


def _kennung(paper: Any) -> str:
    """Art und Drucksachennummer: „Vorlage V/0881/2011“.

    Beginnt die Nummer schon mit dem letzten Wort der Art, steht es nur einmal da: „Sitzungsvorlage RR“ und
    „RR 50/2021“ ergeben „Sitzungsvorlage RR 50/2021“, „Antrag“ und „Antrag 12/2026“ nur „Antrag 12/2026“.
    """
    art = art_kurz(paper.paper_type, paper.body.slug or "")
    nummer = _nummer(paper)
    woerter = art.split()
    if woerter and nummer and re.match(rf"{re.escape(woerter[-1])}(?!\w)", nummer, re.IGNORECASE):
        art = " ".join(woerter[:-1])
    return " ".join(t for t in (art, nummer) if t)


def paper_title(paper: Any) -> str:
    """``og:title``: „{Betreff} – {Art} {Nr.}, {Kommune}“, ohne Betreff „{Art} {Nr.}, {Kommune}“."""
    kennung = _kennung(paper)
    text = betreff(paper)
    haupt = f"{kuerzen(text, TITEL_BETREFF_MAX)} – {kennung}" if text else kennung
    return mit_kommune(haupt, _kommune(paper.body))


def paper_seitentitel(paper: Any) -> str:
    """Seitentitel wie ``paper_title``; zu lang: erst ohne Art, dann ohne Drucksachennummer, dann gekürzter Betreff.

    Nach der Nummer wird gesucht („v0810 antrag“), sie bleibt deshalb, solange sie mit Betreff und Kommune passt.
    """
    kennung = _kennung(paper)
    nummer = _nummer(paper)
    text = betreff(paper)
    kommune = _kommune(paper.body)
    if not text:
        return seitentitel([v for v in (kennung, nummer) if v], kennung, kommune)
    mit_nummer = [f"{text} – {nummer}"] if nummer else []
    return seitentitel([f"{text} – {kennung}", *mit_nummer, text], text, kommune)


def _ki_zusammenfassung(text: str | None, davor: str) -> str:
    """„KI-Zusammenfassung: …“ als letzter Teil der Description nach ``davor`` – oder nichts.

    Der Präfix steht nur, wenn danach noch mindestens ``_DESCRIPTION_REST_MIN`` Zeichen Text passen (oder die ganze,
    kürzere Zusammenfassung). Sonst bliebe vom KI-Text kaum mehr als die Kennzeichnung (Issue #938).
    """
    text = " ".join(str(text or "").split())
    if not text:
        return ""
    frei = DESCRIPTION_MAX - len(davor) - (1 if davor else 0) - len(KI_ZUSAMMENFASSUNG_PRAEFIX) - 1
    if frei < min(len(text), _DESCRIPTION_REST_MIN):
        return ""
    return f"{KI_ZUSAMMENFASSUNG_PRAEFIX} {text}"


def _ortsschutz(paper: Any) -> str:
    """Grund für den Datenschutz bei Orten (Issue #1269): von der Seite ermittelt (``_ortsschutz``) oder nach Art."""
    from .services.ortsschutz import grund_nach_art

    schutz = getattr(paper, "_ortsschutz", None)
    return schutz if schutz is not None else grund_nach_art(paper.paper_type, paper.name)


def get_paper_seo(
    paper: Any,
    request: HttpRequest,
    stand: PaperStatus | None = None,
    *,
    mit_zusammenfassung: bool = True,
    original: str = "",
    finanzen: str = "",
) -> SEOContext:
    """
    SEO-Kontext einer Vorgangsseite.

    ``stand`` ist der Stand-Satz der Seite (``paper_status``, aus dem schon geladenen Beratungsverlauf). Die
    Description nennt Kommune, Art, Nummer und Datum, dann den Stand und, wenn Platz bleibt, den Anfang der
    gespeicherten Zusammenfassung – als KI-Text gekennzeichnet (``KI_ZUSAMMENFASSUNG_PRAEFIX``). Ohne
    ``mit_zusammenfassung`` (sie ist älter als der Beratungsstand, Issue #1257) fehlt sie, damit die Description dem
    Stand nicht widerspricht. ``original`` ist die Seite des Vorgangs im Ratsinformationssystem (``hub.ris.original``,
    Issue #1259); sie steht als ``isBasedOn`` im JSON-LD. ``finanzen`` ist der Kosten-Satz des Finanzchecks (Issue
    #1513, „Kosten laut Vorlage: …“); er steht in der Description direkt nach der Kennung, vor Stand und
    Zusammenfassung. Die Zusammenfassung steht außerdem vollständig als ``abstract`` im JSON-LD.
    """
    body = paper.body
    kommune = _kommune(body)
    datum = _datum(paper.date)
    kopf = f"{_kennung(paper)} vom {datum}" if datum else _kennung(paper)
    stand_satz = stand.text if stand is not None and stand.kind != STAND_UNBEKANNT else ""
    kopf_satz = f"{kommune}: {kopf}." if kommune else f"{kopf}."
    text = paper.summary if mit_zusammenfassung else None
    if text and _ortsschutz(paper):
        # Wie Titel und Zusammenfassung der Seite ohne Hausnummern bei Privatanschriften (Issue #1269)
        from .services.ortsschutz import hausnummern_auslassen

        text = hausnummern_auslassen(text)
    zusammenfassung = _ki_zusammenfassung(text, beschreibung(kopf_satz, finanzen, stand_satz))
    description = beschreibung(kopf_satz, finanzen, stand_satz, zusammenfassung)
    abstract = f"{KI_ZUSAMMENFASSUNG_PRAEFIX} {' '.join(text.split())}" if text else None
    canonical = build_canonical_url(request, body=body)
    ort = _gebiet(kommune)

    json_ld = _ohne_leere(
        {
            "@context": "https://schema.org",
            "@type": "CreativeWork",
            "name": getattr(paper, "titel_oeffentlich", None) or paper.name or "Vorgang",
            "identifier": paper.reference,
            "genre": paper.paper_type,
            "description": description,
            "abstract": abstract,
            "url": canonical,
            "inLanguage": "de",
            "dateCreated": paper.date.isoformat() if paper.date else None,
            "spatialCoverage": ort,
            "about": ort,
            "author": _verwaltung(kommune) or {"@type": "Organization", "name": "Kommune"},
            "publisher": organisation_ld(body),
            "isPartOf": _stadtseite_ld(body),
            "isBasedOn": original or None,
        }
    )

    return SEOContext(
        title=paper_seitentitel(paper),
        og_title=paper_title(paper),
        description=description,
        canonical_url=canonical,
        og_type="article",
        json_ld=json_ld,
        keywords=[kommune, paper.paper_type or "Vorgang", "Kommunalpolitik"],
        # Letzte Brotkrume wie in der Kopfzeile: Drucksachennummer, sonst der gekürzte Betreff
        breadcrumbs=brotkrumen(
            body, (paper.reference or "").strip() or kuerzen(betreff(paper) or "Vorgang", 50), canonical, "paper_list"
        ),
    )


def _uhrzeit(start: datetime) -> str:
    lokal = timezone.localtime(start) if timezone.is_aware(start) else start
    return f"{_WOCHENTAGE[lokal.weekday()]}, {lokal:%d.%m.%Y}, {lokal:%H:%M} Uhr"


def _zeitpunkt(value: datetime) -> str:
    """ISO 8601 mit dem Versatz der Ortszeit („2030-11-05T17:00:00+01:00“)."""
    return (timezone.localtime(value) if timezone.is_aware(value) else value).isoformat()


def _webseite(body: Any) -> str:
    website = str(getattr(body, "website", "") or "") if body is not None else ""
    return website if website.startswith(("https://", "http://")) else ""


def _bild_der_kommune(body: Any) -> str:
    """Bild einer Veranstaltung der Kommune (absolut): ihr Logo bzw. Wappen, sonst das Standardbild der Seiten.

    Das Logo im Original: Die Vorschaubilder (``logo_vorschau``, 64 und 128 Pixel) sind für Suchmaschinen zu
    klein. Das Bild der Portalseite (``hero_image``) bleibt außen vor – es trägt oft einen Bildnachweis, den
    Suchergebnisse nicht zeigen.
    """
    logo = getattr(body, "logo", None) if body is not None else None
    return _absolut(logo.url) if logo else vorschaubild()


def _gremien_der_sitzung(meeting: Any) -> list[dict[str, str]]:
    """Gremien einer Sitzung als Mitwirkende mit der Adresse ihrer Seite (aus den vorgeladenen Gremien)."""
    gremien = []
    for org in meeting.organizations.all():
        if org.name and not org.withdrawn_by_publisher:
            seite = reverse("insight_core:insight:organization_detail", kwargs={"pk": org.pk})
            gremien.append({"@type": "Organization", "name": org.name, "url": _absolut(seite, meeting.body)})
    return gremien


def _ausdruecklich_nichtoeffentlich(punkt: Any) -> bool:
    """Gibt die Quelle den Tagesordnungspunkt ausdrücklich als nichtöffentlich an?

    Die Spalte ``public`` steht ohne Angabe der Quelle auf ihrem Standardwert ``True``; ``False`` ist deshalb immer
    eine Angabe der Quelle, ebenso OParl ``AgendaItem.public: false`` in den Rohdaten.
    """
    rohdaten = getattr(punkt, "raw_json", None)
    return getattr(punkt, "public", True) is False or (isinstance(rohdaten, dict) and rohdaten.get("public") is False)


def ist_nichtoeffentlich(tagesordnung: Iterable[Any]) -> bool:
    """Ist die Sitzung laut Quelle ganz nichtöffentlich?

    Sitzungen der Räte, Kreistage und ihrer Ausschüsse sind nach den Kommunalverfassungen grundsätzlich öffentlich
    (etwa § 48 Abs. 2 GO NRW, § 64 NKomVG); ausgeschlossen wird die Öffentlichkeit nur für einzelne Punkte. An der
    Sitzung selbst kennt OParl keine Angabe dazu. Nichtöffentlich ist eine Sitzung hier deshalb nur, wenn die Seite
    Tagesordnungspunkte zeigt und die Quelle jeden davon ausdrücklich als nichtöffentlich angibt. Ohne Tagesordnung
    (noch nicht veröffentlicht) oder ohne Angabe gilt der Grundsatz (Search Console „Feld offers fehlt“, 18.11.2026).
    """
    punkte = list(tagesordnung)
    return bool(punkte) and all(_ausdruecklich_nichtoeffentlich(punkt) for punkt in punkte)


def _gueltig_ab(meeting: Any) -> str | None:
    """
    ``offers.validFrom``: seit wann die Sitzung bekannt ist – ``created`` der Quelle, sonst unser erster Abgleich.

    Unglaubhafte Zeitpunkte (vor 2000, in der Zukunft; z. B. Ersatzwerte der Quelle) zählen nicht, wie bei
    ``lastmod`` der Sitemaps. Nie später als der Beginn der Sitzung.
    """
    from .services.sitemaps import FRUEHESTE_AENDERUNG, ZUKUNFT_SPIELRAUM

    grenze = timezone.now() + ZUKUNFT_SPIELRAUM
    for wert in (getattr(meeting, "oparl_created", None), getattr(meeting, "created_at", None)):
        if isinstance(wert, datetime) and timezone.is_aware(wert) and FRUEHESTE_AENDERUNG <= wert <= grenze:
            wert = wert.replace(microsecond=0)
            return _zeitpunkt(min(wert, meeting.start) if meeting.start else wert)
    return None


def get_meeting_seo(
    meeting: Any,
    request: HttpRequest,
    agenda_count: int | None = None,
    tagesordnung: Iterable[Any] = (),
    original: str = "",
) -> SEOContext:
    """
    SEO-Kontext einer Sitzungsseite: „{Gremium} am {Datum} – {Kommune}“.

    ``agenda_count`` ist die Zahl der Tagesordnungspunkte, die die Seite zeigt, ``tagesordnung`` sind diese
    Punkte (schon geladen, für den Hinweis auf eine öffentliche Sitzung). ``original`` ist die Seite der Sitzung im
    Ratsinformationssystem (Issue #1259), im JSON-LD der Veranstaltung als ``sameAs``.

    Die Veranstaltung (``Event``) erscheint nur mit Beginn und einem verlässlichen Ort samt Postanschrift
    (``services.sitzungsort``, Issue #939) – Google wertet sie sonst als ungültig. Ohne beides trägt die Seite nur
    die Brotkrumen, ebenso bei einer laut Quelle ganz nichtöffentlichen Sitzung (``ist_nichtoeffentlich``): Zu ihr
    kann niemand kommen. Veranstalter ist die Verwaltung der Kommune (mit der Seite der Kommune, ohne erreichbare
    Seite mit ihrer Webseite), Mitwirkende sind die Gremien (mit ihren Seiten). Der Eintritt ist frei (``offers`` mit
    Preis 0, ``isAccessibleForFree``), auch bei einer abgesagten Sitzung: Google erwartet dort dieselben Angaben mit
    ``EventCancelled``.
    """
    from .services.sitzungsort import ist_platzhalter, sitzungsort

    gremium = meeting.get_display_name()
    body = meeting.body
    kommune = _kommune(body)
    am = f" am {_datum(meeting.start)}" if meeting.start else ""
    haupt = f"{kuerzen(gremium, TITEL_BETREFF_MAX)}{am}"
    # Das Datum bleibt im Seitentitel: Es unterscheidet die Sitzungen desselben Gremiums
    title = seitentitel([f"{gremium}{am}"], gremium, kommune, nach_thema=am, trenner=" – ")

    # Zahl der Gremien aus den vorgeladenen Gremien (Namen mit Komma sind sonst mehrere)
    anzahl = len([org for org in meeting.organizations.all() if org.name]) or None
    wo = in_committee(gremium, anzahl)
    satz = " ".join(t for t in ("Sitzung", wo, f"am {_uhrzeit(meeting.start)}" if meeting.start else "") if t)
    if not ist_platzhalter(meeting.location_name):
        satz += f", {kuerzen(meeting.location_name, _ORT_MAX)}"
    teile = [f"{kommune}: {satz}." if kommune else f"{satz}."]
    if meeting.cancelled:
        teile.append("Die Sitzung ist abgesagt.")
    if agenda_count:
        teile.append(
            "Tagesordnung mit einem Punkt." if agenda_count == 1 else f"Tagesordnung mit {agenda_count} Punkten."
        )
    # Nie leer: Der erste Satz nennt mindestens „Sitzung“; der Titel ist nur die Rückfallebene
    description = beschreibung(*teile) or haupt
    canonical = build_canonical_url(request, body=body)

    ort = sitzungsort(meeting, body) if meeting.start and not ist_nichtoeffentlich(tagesordnung) else None
    json_ld = None
    if ort is not None:
        json_ld = _ohne_leere(
            {
                "@context": "https://schema.org",
                "@type": "Event",
                "name": haupt,
                "description": description,
                "url": canonical,
                "inLanguage": "de",
                "startDate": _zeitpunkt(meeting.start),
                "endDate": _zeitpunkt(meeting.end) if meeting.end else None,
                "eventAttendanceMode": "https://schema.org/OfflineEventAttendanceMode",
                "eventStatus": "https://schema.org/EventCancelled"
                if meeting.cancelled
                else "https://schema.org/EventScheduled",
                # Ohne Raumangabe heißt der Ort wie die Gemeinde (Google erwartet location.name)
                "location": {"@type": "Place", "name": ort.name or ort.ort, "address": ort.postanschrift()},
                "image": _bild_der_kommune(body),
                "organizer": _verwaltung(kommune, seite_der_kommune(body) or _webseite(body))
                or {"@type": "Organization", "name": "Kommune"},
                "performer": _gremien_der_sitzung(meeting),
                "sameAs": original or None,
                "isAccessibleForFree": True,
                "offers": {
                    "@type": "Offer",
                    "price": "0",
                    "priceCurrency": "EUR",
                    "availability": "https://schema.org/InStock",
                    "url": canonical,
                    "validFrom": _gueltig_ab(meeting),
                },
            }
        )

    return SEOContext(
        title=title,
        og_title=mit_kommune(haupt, kommune, " – "),
        description=description,
        canonical_url=canonical,
        og_type="event",
        json_ld=json_ld,
        keywords=["Sitzung", gremium, kommune],
        breadcrumbs=brotkrumen(body, haupt, canonical, "meeting_list"),
    )


def _art_des_gremiums(organization: Any) -> str:
    return " ".join(str(organization.classification or organization.organization_type or "").split())


def get_organization_seo(
    organization: Any,
    request: HttpRequest,
    mitglieder: int | None = None,
    naechste_sitzung: Any = None,
) -> SEOContext:
    """
    SEO-Kontext einer Gremienseite: „{Gremium} – {Kommune}“.

    Die Description nennt die Art (Rat, Ausschuss, Fraktion …), sofern der Name sie nicht schon trägt, die Zahl
    der laufenden Mitglieder und die nächste Sitzung – beides lädt die Seite ohnehin.
    """
    name = organization.name or organization.short_name or "Gremium"
    kommune = _kommune(organization.body)
    art = _art_des_gremiums(organization)

    kopf = name if not art or art.lower() in name.lower() else f"{name} ({art})"
    teile = [f"{mit_kommune(kopf, kommune)}."]
    if mitglieder:
        mitglied = "1 aktuelles Mitglied" if mitglieder == 1 else f"{mitglieder} aktuelle Mitglieder"
        teile.append(f"{mitglied}, Sitzungstermine und Tagesordnungen.")
    else:
        teile.append("Mitglieder, Sitzungstermine und Tagesordnungen.")
    if naechste_sitzung is not None and getattr(naechste_sitzung, "start", None):
        teile.append(f"Nächste Sitzung am {_datum(naechste_sitzung.start)}.")
    description = beschreibung(*teile)
    canonical = build_canonical_url(request, body=organization.body)

    json_ld = _ohne_leere(
        {
            "@context": "https://schema.org",
            "@type": "Organization",
            "name": organization.name,
            "alternateName": organization.short_name if organization.short_name != organization.name else None,
            "description": description,
            "url": canonical,
            "areaServed": _gebiet(kommune),
            "parentOrganization": _verwaltung(kommune),
        }
    )

    return SEOContext(
        title=seitentitel([name], name, kommune, trenner=" – "),
        og_title=mit_kommune(kuerzen(name, TITEL_BETREFF_MAX), kommune, " – "),
        description=description,
        canonical_url=canonical,
        og_type="website",
        json_ld=json_ld,
        keywords=[name, art or "Gremium", kommune],
        breadcrumbs=brotkrumen(organization.body, kuerzen(name, TITEL_BETREFF_MAX), canonical, "organization_list"),
    )


def get_district_list_seo(request: HttpRequest, body: Any) -> SEOContext:
    """SEO der Übersicht aller Stadtteile einer Kommune (Issue #2030)."""
    titel = f"Stadtteile {body.ortsangabe}"
    canonical = build_canonical_url(request, body=body)
    return SEOContext(
        title=seitentitel([f"{titel}: Vorhaben und Beschlüsse", titel], titel),
        description=beschreibung(
            f"Was wird in Ihrem Stadtteil beraten? Alle Stadtteile {body.ortsangabe} mit angesetzten Beratungen, "
            "Beschlüssen und Karte."
        ),
        canonical_url=canonical,
        breadcrumbs=brotkrumen(body, "Stadtteile", canonical),
    )


def get_topic_list_seo(request: HttpRequest, body: Any) -> SEOContext:
    """SEO der Übersicht aller Themen einer Kommune (Issue #2032)."""
    kommune = _kommune(body)
    titel = f"Themen {body.ortsangabe}"
    canonical = build_canonical_url(request, body=body)
    return SEOContext(
        title=seitentitel([f"{titel}: Vorhaben und Beschlüsse", titel], titel),
        description=beschreibung(
            f"Worüber berät {kommune}? Vorgänge und Beschlüsse nach Themen, von Kita und Schule bis Radverkehr."
        ),
        canonical_url=canonical,
        breadcrumbs=brotkrumen(body, "Themen", canonical),
    )


def get_participation_seo(request: HttpRequest, body: Any, *, fragestunden: bool, anregung: bool) -> SEOContext:
    """SEO der Seite „Mitreden“ einer Kommune (Issue #2034): „Einwohnerfragestunde und Anregungen, Münster“."""
    canonical = build_canonical_url(request, body=body)
    betreff = "Einwohnerfragestunde" if fragestunden else "Anregungen und Beschwerden"
    varianten = [f"{betreff} und Anregungen", betreff] if fragestunden and anregung else [betreff]
    wege = [
        *(["wo Sie in einer Sitzung Fragen stellen"] if fragestunden else []),
        *(["wie Sie eine Anregung oder Beschwerde einreichen"] if anregung else []),
    ]
    return SEOContext(
        title=seitentitel(varianten, betreff, _kommune(body)),
        description=beschreibung(f"Mitreden {body.ortsangabe}: {' und '.join(wege)} können."),
        canonical_url=canonical,
        breadcrumbs=brotkrumen(body, "Mitreden", canonical),
    )


def get_inquiries_seo(request: HttpRequest, body: Any, titel: str, *, index: bool) -> SEOContext:
    """SEO der Seite „Anfragen in Zahlen“ (Issue #1769): „Anfragen an die Verwaltung in Zahlen, Münster“."""
    canonical = build_canonical_url(request, body=body)
    return SEOContext(
        title=seitentitel([f"{titel} in Zahlen", titel], titel, _kommune(body)),
        description=beschreibung(
            f"{titel} {body.ortsangabe}: wie viele es je Monat sind, wie viele beantwortet sind und wie lange das dauert."
        ),
        canonical_url=canonical,
        robots="index, follow" if index else "noindex, follow",
        breadcrumbs=brotkrumen(body, "Anfragen in Zahlen", canonical),
    )


def get_topic_seo(request: HttpRequest, body: Any, name: str, satz: str, anzahl: int) -> SEOContext:
    """SEO der Seite eines Themas (Issue #2032): „Kita und Schule: Vorhaben und Beschlüsse, Münster“."""
    kommune = _kommune(body)
    canonical = build_canonical_url(request, body=body)
    krumen = brotkrumen(body, name, canonical)
    uebersicht = reverse("insight_core:insight:portal_topic_list", kwargs={"slug": body.slug})
    krumen.insert(-1, ("Themen", _absolut(uebersicht, body)))
    return SEOContext(
        title=seitentitel([f"{name}: Vorhaben und Beschlüsse", name], name, kommune),
        description=beschreibung(
            f"{name} {body.ortsangabe}: {satz}.",
            f"{anzahl} Vorgänge aus den letzten zwei Jahren mit Terminen und Ergebnissen.",
        ),
        canonical_url=canonical,
        breadcrumbs=krumen,
    )


def get_district_seo(request: HttpRequest, body: Any, name: str, anzahl: int) -> SEOContext:
    """SEO der Seite eines Stadtteils (Issue #2030): „Hiltrup: Vorhaben und Beschlüsse, Münster“."""
    kommune = _kommune(body)
    canonical = build_canonical_url(request, body=body)
    krumen = brotkrumen(body, name, canonical)
    uebersicht = reverse("insight_core:insight:portal_district_list", kwargs={"slug": body.slug})
    krumen.insert(-1, ("Stadtteile", _absolut(uebersicht, body)))
    vorgaenge = "1 Vorgang" if anzahl == 1 else f"{anzahl} Vorgänge"
    return SEOContext(
        title=seitentitel([f"{name}: Vorhaben und Beschlüsse", name], name, kommune),
        description=beschreibung(
            f"Was steht in {mit_kommune(name, kommune)} an, was wurde beschlossen?",
            f"{vorgaenge} aus den letzten zwei Jahren mit Karte und Sitzungsterminen.",
        ),
        canonical_url=canonical,
        breadcrumbs=krumen,
    )


def _gremien_der_person(mitgliedschaften: Iterable[Any]) -> list[str]:
    """Namen der laufenden Gremien einer Person, Hauptorgan zuerst, ohne Fraktion und ohne Dopplungen."""
    from .services.personen_liste import ist_fraktion, ist_hauptorgan

    namen: dict[str, bool] = {}
    for mitgliedschaft in mitgliedschaften:
        org = mitgliedschaft.organization
        name = " ".join(str(org.name or org.short_name or "").split())
        if name and not ist_fraktion(org):
            namen[name] = namen.get(name, False) or ist_hauptorgan(org)
    return sorted(namen, key=lambda n: not namen[n])


def person_seitentitel(name: str, funktion: str, kommune: str) -> str:
    """Seitentitel einer Person: Name und Kommune zuerst; die Rolle ganz, an einer Wortgrenze gekürzt oder gar nicht."""
    if not funktion:
        return seitentitel([name], name, kommune)
    anhang = 0 if not kommune or _nennt(name, kommune) else len(f", {kommune}")
    platz = TITEL_MAX - len(f"{name} – ") - anhang
    gekuerzt = [f"{name} – {kuerzen(funktion, platz)}"] if platz >= _ZUSATZ_MIN else []
    return seitentitel([f"{name} – {funktion}", *gekuerzt, name], name, kommune)


def get_person_seo(
    person: Any,
    request: HttpRequest,
    funktion: str = "",
    fraktion: Any = None,
    mitgliedschaften: Iterable[Any] = (),
) -> SEOContext:
    """
    SEO-Kontext einer Personenseite: „{Name} – {Funktion}, {Kommune}“, ohne Funktion „{Name}, {Kommune}“.

    ``funktion`` ist die wichtigste laufende Rolle (``personen_liste.funktion_aus``, wie der Kopf der Seite),
    ``fraktion`` die Fraktion und ``mitgliedschaften`` die laufenden Mitgliedschaften der Seite. Niemand heißt
    hier pauschal „Ratsmitglied“.
    """
    name = person.display_name or str(person)
    kommune = _kommune(person.body)
    funktion = " ".join(str(funktion or "").split())
    haupt = f"{name} – {kuerzen(funktion, TITEL_BETREFF_MAX)}" if funktion else name

    gremien = _gremien_der_person(mitgliedschaften)
    fraktion_name = " ".join(str(fraktion.short_name or fraktion.name or "").split()) if fraktion is not None else ""
    kopf = f"{name}, {funktion}" if funktion else name
    teile = [f"{mit_kommune(kopf, kommune)}."]
    if fraktion_name:
        # „Fraktion: GRÜNE“, nicht „Fraktion: Fraktion Bunte Liste“
        teile.append(f"Fraktion: {_FRAKTION_VORAN.sub('', fraktion_name) or fraktion_name}.")
    if gremien:
        weitere = len(gremien) - _GREMIEN_MAX
        liste = ", ".join(gremien[:_GREMIEN_MAX]) + (f" und {weitere} weitere" if weitere > 0 else "")
        teile.append(f"Mitglied in: {liste}.")
    else:
        teile.append("Mitgliedschaften in Gremien und Fraktionen.")
    description = beschreibung(*teile)
    canonical = build_canonical_url(request, body=person.body)

    zugehoerig = [_verwaltung(kommune)]
    if fraktion_name:
        zugehoerig.append({"@type": "Organization", "name": fraktion.name or fraktion_name})
    json_ld = _ohne_leere(
        {
            "@context": "https://schema.org",
            "@type": "Person",
            "name": name,
            "givenName": person.given_name,
            "familyName": person.family_name,
            "honorificPrefix": person.title,
            "jobTitle": funktion or None,
            "description": description,
            "url": canonical,
            "affiliation": zugehoerig,
            "memberOf": [{"@type": "Organization", "name": g} for g in gremien[:_MITGLIEDSCHAFTEN_LD_MAX]],
        }
    )

    return SEOContext(
        title=person_seitentitel(name, funktion, kommune),
        og_title=mit_kommune(haupt, kommune),
        description=description,
        canonical_url=canonical,
        og_type="profile",
        json_ld=json_ld,
        keywords=[name, funktion or "Kommunalpolitik", kommune],
        breadcrumbs=brotkrumen(person.body, name, canonical, "person_list"),
    )


def get_decision_seo(
    item: Any, body: Any, status_label: str, request: HttpRequest, *, gremium: str | None = None
) -> SEOContext:
    """
    SEO-Kontext eines öffentlichen Beschlusses (Umsetzungsstand, Issue #48): „{Beschluss} – Umsetzungsstand,
    {Kommune}“; die Description nennt Gremium, Datum, Stand der Umsetzung und den Anfang des Beschlusstexts.
    ``gremium`` nennt das Gremium, wenn der Beschluss aus dem RIS-Bestand kommt (Issue #538); sonst das der Sitzung.
    """
    kommune = _kommune(body)
    # Ohne Hausnummer bei Eingaben aus der Einwohnerschaft und Bauanträgen (Issue #1269)
    from .services.decision_tracking import oeffentlicher_name

    oeffentlich = oeffentlicher_name(item)
    titel = kuerzen(oeffentlich, TITEL_BETREFF_MAX) or "Beschluss"
    name = " ".join(oeffentlich.split()) or "Beschluss"
    title = seitentitel([f"{name} – Umsetzungsstand", name], name, kommune)
    meeting = item.meeting
    if gremium is None:
        gremium = getattr(getattr(meeting, "organization", None), "name", "") or ""
    datum = _datum(meeting.start) if meeting.start else ""
    satz = " ".join(t for t in ("Beschluss", in_committee(gremium), f"vom {datum}" if datum else "") if t)
    teile = [f"{kommune}: {satz}." if kommune else f"{satz}."]
    if status_label:
        teile.append(f"Stand der Umsetzung: {status_label}.")
    teile.append(item.resolution_text or "")
    description = beschreibung(*teile)
    canonical = build_canonical_url(request, body=body)

    json_ld = _ohne_leere(
        {
            "@context": "https://schema.org",
            "@type": "CreativeWork",
            "name": name,
            "identifier": getattr(item, "resolution_number", "") or None,
            "description": description,
            "url": canonical,
            "inLanguage": "de",
            "dateCreated": meeting.start.isoformat() if meeting.start else None,
            "creativeWorkStatus": status_label,
            "spatialCoverage": _gebiet(kommune),
            "author": _verwaltung(kommune),
            "publisher": organisation_ld(body),
            "isPartOf": _stadtseite_ld(body),
        }
    )

    return SEOContext(
        title=title,
        og_title=mit_kommune(f"{titel} – Umsetzungsstand", kommune),
        description=description,
        canonical_url=canonical,
        og_type="article",
        json_ld=json_ld,
        keywords=["Beschluss", "Umsetzung", kommune],
        breadcrumbs=brotkrumen(body, titel, canonical),
    )


def get_question_seo(question: Any, request: HttpRequest) -> SEOContext:
    """SEO-Kontext einer öffentlichen Ratsfrage (schema.org QAPage): „{Betreff} – Frage an {Name}, {Kommune}“."""
    person = question.recipient
    body_name = _kommune(question.body)
    betreff_der_frage = " ".join(str(question.subject or "").split())
    frage_an = f" – Frage an {person.display_name}"
    title = seitentitel([f"{betreff_der_frage}{frage_an}", betreff_der_frage], betreff_der_frage, body_name)
    og_title = mit_kommune(f"{kuerzen(question.subject, TITEL_BETREFF_MAX)}{frage_an}", body_name)
    description = question.question_text[:157].rstrip() + ("…" if len(question.question_text) > 157 else "")

    question_ld = {
        "@type": "Question",
        "name": question.subject,
        "text": question.question_text,
        "dateCreated": (question.published_at or question.created_at).isoformat(),
        "author": {"@type": "Person", "name": question.questioner_name},
        "answerCount": 1 if question.is_answered else 0,
    }
    if question.is_answered:
        question_ld["acceptedAnswer"] = {
            "@type": "Answer",
            "text": question.answer_text,
            "dateCreated": question.answered_at.isoformat() if question.answered_at else None,
            "author": {"@type": "Person", "name": person.display_name},
        }
    json_ld = {"@context": "https://schema.org", "@type": "QAPage", "mainEntity": question_ld}

    return SEOContext(
        title=title,
        og_title=og_title,
        description=description[:160],
        canonical_url=build_canonical_url(request, body=question.body),
        og_type="article",
        json_ld=json_ld,
        keywords=["Ratsfrage", person.display_name, body_name, question.get_topic_display()],
    )


def get_page_seo(
    request: HttpRequest,
    title: str,
    description: str,
    body: Any = None,
    robots: str = "index, follow",
    keywords: list[str] | None = None,
) -> SEOContext:
    """Generischer SEO-Kontext für Listen- und Funktionsseiten.

    Ergänzt den Kommune-Namen im Titel, setzt Canonical/OG/Twitter und
    erlaubt noindex für personalisierte Seiten (z.B. Merkliste).
    """
    if body:
        title = f"{title} - {body.get_display_name()}"

    return SEOContext(
        title=title[:60],
        description=description[:160],
        canonical_url=build_canonical_url(request),
        og_type="website",
        robots=robots,
        keywords=keywords or ["Kommunalpolitik", "Ratsinformationen", "Transparenz"],
    )


def get_list_seo(request: HttpRequest, liste: str, title: str, description: str, body: Any = None) -> SEOContext:
    """
    SEO der Listen mit eigener Adresse je Kommune (Sitzungen, Vorgänge, Gremien, Personen; Issue #939).

    Kanonisch ist die Adresse je Kommune (``/insight/k/<slug>/vorgaenge/``) – auch für die Liste im gemeinsamen
    Portal mit gewählter Kommune (``/insight/vorgaenge/``), die Suchmaschinen ohne Sitzung nur als Weiterleitung
    sehen. Filter tragen ``noindex, follow`` (``services.indexierung.listenseite``) und dann keinen Canonical: Die
    Vorlage lässt ihn neben ``noindex`` weg, beides zusammen widerspricht sich.
    Weitere Seiten und vergangene Sitzungen unter der Adresse je Kommune sind eigene Seiten mit eigener kanonischer
    Adresse (Issue #1145): Google rät davon ab, Folgeseiten auf die erste zu kanonisieren, und folgt deren Links dann
    nicht mehr. Ohne eigene Adresse (Kommune ohne Slug) bleibt alles wie bei ``get_page_seo``.
    """
    seo = get_page_seo(request, title=title, description=description, body=body)
    eigene = liste_der_kommune(body, liste)
    if eigene:
        seo.canonical_url = _absolut(eigene, body)
        seo.breadcrumbs = brotkrumen(body, _LISTEN_NAMEN.get(liste, title), seo.canonical_url)
        # Nur unter der Adresse je Kommune, im gemeinsamen Portal bleibt jeder Parameter ``noindex``. Auf der eigenen
        # Domain einer Kommune ist „/insight/vorgaenge/“ schon diese Adresse
        ansicht = blaetteransicht(request, liste) if _absolut(request.path) == _absolut(eigene) else None
        seo.eigene_ansicht = ansicht is not None
        if ansicht:
            seo.canonical_url = f"{seo.canonical_url}?{urlencode(ansicht)}"
    return seo


def _insight_ld(body: Any = None) -> dict[str, Any]:
    """
    Das Bürgerportal als ``WebSite`` mit mandari als Herausgeber (Startseite und ``isPartOf`` der Stadtseiten); mit
    ``body`` das der Kommune, wenn sie eine eigene Domain hat.
    """
    adresse = _absolut(reverse("insight_core:insight:portal_home"), body)
    domain = portaldomains.domain_der_seite(getattr(body, "pk", None))
    return {
        "@type": "WebSite",
        "@id": f"{adresse}#website",
        "name": f"Ratsinformationen {domain.kommune}" if domain is not None else "mandari Insight",
        "url": adresse,
        "inLanguage": "de",
        "publisher": organisation_ld(body),
    }


def _kommune_ld(body: Any) -> dict[str, Any] | None:
    """
    Die Kommune einer Stadtseite als ``GovernmentOrganization``: Name, eigene Website (``url``), Gemeindeschlüssel.

    Die Website der Kommune trennt sie eindeutig vom Herausgeber der Seite: Die Ratsinformationen stammen von ihr,
    das Bürgerportal betreibt mandari.
    """
    kommune = _kommune(body)
    verwaltung: dict[str, Any] | None = _verwaltung(kommune, _webseite(body))
    if verwaltung is None:
        return None
    ags = str(getattr(body, "ags", "") or "").strip()
    if ags:
        verwaltung["identifier"] = {"@type": "PropertyValue", "propertyID": "AGS", "value": ags}
    verwaltung["areaServed"] = _gebiet(kommune)
    return verwaltung


def get_portal_home_seo(request: HttpRequest, body: Any = None) -> SEOContext:
    """
    SEO für die Portal-Startseite: Übersicht einer Kommune (``/insight/k/<slug>/``) bzw. Kommunenauswahl.

    Die Stadtseite ist der Einstieg für Suchen wie „Ratsinformationen <Kommune>“. Ihr JSON-LD (``CollectionPage``)
    nennt, worum es geht (die Kommune mit ihrer Website), wer die Seite herausgibt (mandari) und wozu sie gehört
    (mandari Insight); die Kommunenauswahl beschreibt das Bürgerportal selbst (``WebSite``).
    """
    og_title = ""
    canonical = build_canonical_url(request, body=body)
    breadcrumbs: list[tuple[str, str]] = []
    if body:
        name = _kommune(body)
        og_title = f"Ratsinformationen {name} – Sitzungen, Vorlagen, Beschlüsse"
        # Ohne Zusatz „| mandari Insight“; bei einem langen Namen fällt erst die Aufzählung weg
        title = seitentitel([og_title, f"Ratsinformationen {name}"], f"Ratsinformationen {name}")
        description = beschreibung(
            f"Ratsinformationen {name}: Sitzungen mit Tagesordnung, Vorlagen, Anträge und Beschlüsse aus Rat und "
            "Ausschüssen – verständlich aufbereitet und durchsuchbar."
        )
        json_ld = _ohne_leere(
            {
                "@context": "https://schema.org",
                "@type": "CollectionPage",
                "@id": canonical,
                "url": canonical,
                "name": og_title,
                "description": description,
                "inLanguage": "de",
                "about": _kommune_ld(body),
                "spatialCoverage": _gebiet(name),
                "isPartOf": _insight_ld(body),
                "publisher": organisation_ld(body),
            }
        )
        seite = seite_der_kommune(body)
        if seite and portaldomains.domain_der_seite(body.pk) is None:
            breadcrumbs = [("mandari Insight", _insight_ld()["url"]), (name, seite)]
    else:
        title = "Kommune wählen – mandari Insight"
        description = (
            "Lokalpolitik, die alle verstehen: Wählen Sie Ihre Kommune und sehen Sie "
            "Sitzungen, Vorgänge, Gremien und die Menschen hinter den Entscheidungen."
        )
        json_ld = {
            "@context": "https://schema.org",
            **_insight_ld(),
            "description": "Kostenloses Bürgerportal von mandari mit den öffentlichen Ratsinformationen der Kommunen.",
        }

    return SEOContext(
        title=title,
        og_title=og_title,
        description=description[:160],
        canonical_url=canonical,
        og_type="website",
        json_ld=json_ld,
        keywords=["Ratsinformationen", _kommune(body), "Sitzungen", "Vorlagen", "Beschlüsse"] if body else [],
        breadcrumbs=breadcrumbs,
    )
