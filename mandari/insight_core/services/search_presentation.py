# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Verständliche Suchtreffer (Konzept Insight-Suche, P0.6/P0.7): Kontextzeile, Stand-Satz, saubere Ausschnitte.

Der Suchdienst liefert Gruppen (``ElasticsearchService.search_grouped``): einen Vorgang mit seinen Dokumenten,
eine Sitzung mit ihren Unterlagen oder einen einzelnen Treffer. Hier wird daraus, was die Trefferliste zeigt:

* **Kontextzeile** – Art (normalisiert: „Vorlagen“ → „Vorlage“, „Antrag an die BV …“ → „Antrag“),
  Aktenzeichen, Gremium, Datum der letzten Aktivität.
* **Stand-Satz** aus dem Beratungsverlauf (``paper_status``), für alle Vorgänge einer Seite in **einer**
  Datenbankabfrage.
* **Ausschnitt** ohne Steuer- und Symbolschriftzeichen und ohne offene Silbentrennung; gesäubert wird der
  Rohtext **vor** ``_safe_highlight``, denn das nutzt ``\\x00`` als Platzhalter für die Markierung.
* **Dokumentname** statt technischem Dateinamen („V-0169-2016-Anlage-2-Begruendung“ → „Anlage 2 – Begründung“).
* **Ohne Hausnummer** im Bürgerportal: Titel, Ausschnitt und Dokumentnamen von Eingaben aus der Einwohnerschaft und
  Bauanträgen (``ortsschutz``, Issue #1269), in der Trefferliste und in der Kopfzeilen-Vorschau
  (``vorschau_ohne_hausnummer``); der Ausschnitt verliert dabei seine Markierung.
"""

from __future__ import annotations

import re
import uuid
from collections import defaultdict
from collections.abc import Callable, Iterable, Mapping
from datetime import datetime
from types import SimpleNamespace
from typing import Any, Final

from django.utils import timezone
from django.utils.html import escape
from django.utils.safestring import SafeString

#: Symbolschrift-Zeichen im Privatbereich von Unicode, wie pypdf sie aus Symbol/Wingdings übernimmt
_PRIVATE_USE_MAP: Final = {
    "\uf0b7": "•",
    "\uf0a7": "•",
    "\uf0a0": "•",
    "\uf09f": "•",
    "\uf06c": "•",
    "\uf02d": "–",
    "\uf0be": "–",
    "\uf0e8": "→",
    "\uf0d8": "→",
}
_PRIVATE_USE: Final = re.compile(r"[\ue000-\uf8ff]")
#: C0-Steuerzeichen (ohne Tab/Zeilenumbruch, die zu Leerraum werden), DEL und das Ersatzzeichen U+FFFD
_CONTROL: Final = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f\ufffd]")
#: Offene Silbentrennung „fol- gender“; nicht vor Bindewörtern („Geh- und Radweg“, „Ein- oder Ausfahrt“)
_HYPHENATION: Final = re.compile(r"(?<=[a-zäöüß])-\s+(?!(?:und|oder|bzw|sowie|bis|als|noch)\b)(?=[a-zäöüß])")
_SPACE: Final = re.compile(r"\s+")


def clean_snippet(text: str | None) -> str:
    """Ausschnitt aus PDF-Text für die Anzeige säubern (vor der Hervorhebung, auf dem Rohtext).

    ``\\x00`` fällt zuerst weg: ``_safe_highlight`` nutzt es als Platzhalter für ``<mark>``, Rohtext darf
    keinen vortäuschen.
    """
    if not text:
        return ""
    value = str(text).replace("\x00", "")
    value = "".join(_PRIVATE_USE_MAP.get(char, char) for char in value)
    value = _PRIVATE_USE.sub("", value)
    value = _CONTROL.sub(" ", value)
    value = _HYPHENATION.sub("", value)
    return _SPACE.sub(" ", value).strip()


# --- Art des Vorgangs ---------------------------------------------------------------------------------

#: Regeln in dieser Reihenfolge (Wortanfang, klein): erste passende gewinnt
_PAPER_TYPE_RULES: Final = (
    ("einwohnerfrage", "Einwohnerfrage"),
    ("einwohneranfrage", "Einwohnerfrage"),
    ("bürgerantrag", "Bürgerantrag"),
    ("anregung", "Anregung"),
    ("anfrage", "Anfrage"),
    ("dringlichkeitsantrag", "Antrag"),
    ("änderungsantrag", "Antrag"),
    ("antrag", "Antrag"),
    ("mitteilung", "Mitteilung"),
    ("informationsvorlage", "Mitteilung"),
    ("bericht", "Bericht"),
    ("stellungnahme", "Stellungnahme"),
    ("beschlussvorlage", "Vorlage"),
    ("vorlage", "Vorlage"),
    ("drucksache", "Vorlage"),
    ("niederschrift", "Niederschrift"),
)
#: Abweichungen je Kommune (Kurzname → Originalwert → Art); leer heißt: allgemeine Regeln
PAPER_TYPE_OVERRIDES: Final[dict[str, dict[str, str]]] = {}


def normalize_paper_type(raw: str | None, body_slug: str = "") -> str:
    """Art eines Vorgangs als kurzer, einheitlicher Begriff; Rückfall auf den Originalwert."""
    value = " ".join(str(raw or "").split())
    if not value:
        return ""
    override = PAPER_TYPE_OVERRIDES.get(body_slug, {}).get(value)
    if override:
        return override
    lowered = value.lower()
    for prefix, label in _PAPER_TYPE_RULES:
        if lowered.startswith(prefix):
            return label
    return value


# --- Dokumentname -------------------------------------------------------------------------------------

_EXTENSION: Final = re.compile(r"\.(pdf|docx?|xlsx?|pptx?|odt|rtf|txt|zip)$", re.IGNORECASE)
#: Aktenzeichen am Anfang eines technischen Dateinamens („V-0169-2016-“, „A-R_0055_2026_“)
_REFERENCE_PREFIX: Final = re.compile(r"^[A-Za-z]{1,6}(?:[-_][A-Za-z]{1,3})?[-_/]\d{2,5}[-_/]\d{2,4}[-_ ]*")
_ATTACHMENT: Final = re.compile(r"^(Anlage|Anhang)\s*(\d+[a-z]?)\s*(.*)$", re.IGNORECASE)
#: Häufige Wörter in ASCII-Dateinamen; nur ganze Wörter, damit „Feuerwehr“ nicht zu „Feürwehr“ wird
_ASCII_WORDS: Final = {
    "Begruendung": "Begründung",
    "Uebersicht": "Übersicht",
    "Erlaeuterung": "Erläuterung",
    "Erlaeuterungen": "Erläuterungen",
    "Massnahmen": "Maßnahmen",
    "Massnahme": "Maßnahme",
    "Strasse": "Straße",
    "Aenderung": "Änderung",
    "Ergaenzung": "Ergänzung",
    "Stellungnahmen": "Stellungnahmen",
    "Gutachten": "Gutachten",
    "Plaene": "Pläne",
    "Plaen": "Plän",
    "oeffentlich": "öffentlich",
    "nichtoeffentlich": "nichtöffentlich",
}


def document_label(name: str | None, file_name: str | None = None) -> str:
    """Lesbarer Name eines Dokuments: OParl-Name, sonst bereinigter Dateiname."""
    label = " ".join(str(name or "").split()) or " ".join(str(file_name or "").split())
    if not label:
        return "Dokument"
    label = _EXTENSION.sub("", label)
    technical = " " not in label and ("-" in label or "_" in label)
    if technical:
        label = _REFERENCE_PREFIX.sub("", label)
        label = " ".join(_ASCII_WORDS.get(word, word) for word in re.split(r"[-_]+", label) if word)
    match = _ATTACHMENT.match(label)
    if match and match.group(3).strip(" -–:"):
        label = f"{match.group(1).capitalize()} {match.group(2)} – {match.group(3).strip(' -–:')}"
    return label or "Dokument"


# --- Datum, Gremium, Stand ----------------------------------------------------------------------------


def _date(value: Any) -> datetime | None:
    if not value:
        return None
    if isinstance(value, datetime):
        return value
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if timezone.is_aware(parsed) else timezone.make_aware(parsed)


def german_date(value: Any) -> str:
    """„28.09.2016“ (Ortszeit) oder leer."""
    parsed = _date(value)
    if parsed is None:
        return ""
    return timezone.localtime(parsed).strftime("%d.%m.%Y")


def statuses_for_papers(paper_ids: Iterable[str]) -> dict[str, Any]:
    """Stand je Vorgang (``PaperStatus``) aus dem Beratungsverlauf, für alle Vorgänge in einer Abfrage.

    Wie die Vorgangsseite (``PaperDetailView``), aber ohne Zeitstrahl: Sitzung (Beginn, abgesagt,
    Gremium) und Tagesordnungspunkt (Ergebnis, öffentlich) kommen als Unterabfragen derselben Abfrage.
    """
    from django.db.models import OuterRef, Subquery

    from hub.ris.selectors import agenda_item_in_consultation_source, meeting_in_consultation_source

    from ..models import OParlAgendaItem, OParlConsultation, OParlMeeting, withdrawn_q
    from .paper_status import paper_status

    ids = [uuid.UUID(str(pk)) for pk in paper_ids if _is_uuid(pk)]
    if not ids:
        return {}
    # Sitzung und Punkt nur aus der Quelle der Beratung
    meetings = OParlMeeting.objects.filter(
        meeting_in_consultation_source(), external_id=OuterRef("meeting_external_id")
    ).exclude(withdrawn_q())
    items = (
        OParlAgendaItem.objects.filter(
            agenda_item_in_consultation_source(), external_id=OuterRef("agenda_item_external_id")
        )
        .exclude(withdrawn_q())
        .exclude(withdrawn_q("meeting"))
    )
    rows = (
        OParlConsultation.objects.filter(paper_id__in=ids)
        .exclude(withdrawn_q())
        .annotate(
            sitzung_beginn=Subquery(meetings.values("start")[:1]),
            sitzung_abgesagt=Subquery(meetings.values("cancelled")[:1]),
            sitzung_name=Subquery(meetings.values("name")[:1]),
            gremium=Subquery(meetings.filter(organizations__name__gt="").values("organizations__name")[:1]),
            ergebnis=Subquery(items.values("result")[:1]),
            oeffentlich=Subquery(items.values("public")[:1]),
        )
        .values("paper_id", "sitzung_beginn", "sitzung_abgesagt", "sitzung_name", "gremium", "ergebnis", "oeffentlich")
    )
    entries: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for row in rows:
        name = row["gremium"] or (row["sitzung_name"] if (row["sitzung_name"] or "").lower() != "sitzung" else None)
        entries[str(row["paper_id"])].append(
            {
                "meeting": SimpleNamespace(cancelled=bool(row["sitzung_abgesagt"])),
                "date": row["sitzung_beginn"],
                "organization_name": name,
                "result": row["ergebnis"],
                "public": row["oeffentlich"] is not False,
            }
        )
    now = timezone.now()
    return {paper_id: paper_status(paper_entries, now) for paper_id, paper_entries in entries.items()}


def _is_uuid(value: Any) -> bool:
    try:
        uuid.UUID(str(value))
    except ValueError:
        return False
    return True


# --- Treffer der Liste --------------------------------------------------------------------------------


def _first(values: Any) -> str:
    if isinstance(values, list):
        return next((str(v) for v in values if v), "")
    return str(values or "")


def _snippet(doc: Mapping[str, Any] | None, field: str) -> SafeString | None:
    """Hervorgehobener Ausschnitt eines Felds, gesäubert und maskiert (nur ``<mark>`` bleibt HTML)."""
    from .search_service import _safe_highlight

    if not doc:
        return None
    fragment = (doc.get("_formatted") or {}).get(field)
    if not fragment:
        return None
    if fragment == doc.get(field):  # keine Hervorhebung, nur der Rohwert
        return None
    cleaned = clean_snippet(fragment)
    return _safe_highlight(cleaned) if cleaned else None


def _bedeutung_auszug(group: Mapping[str, Any]) -> SafeString | None:
    """Ausschnitt des Abschnitts, den die Suche nach Bedeutung gefunden hat, gesäubert und maskiert."""
    auszug = clean_snippet(str(group.get("bedeutung_auszug") or ""))
    return escape(auszug) if auszug else None


def _title(doc: Mapping[str, Any], fallback: str) -> SafeString:
    from .search_service import _safe_highlight

    formatted = (doc.get("_formatted") or {}).get("name")
    if formatted:
        return _safe_highlight(clean_snippet(formatted))
    return escape(clean_snippet(str(doc.get("name") or "")) or fallback)


def _document(doc: Mapping[str, Any]) -> dict[str, Any]:
    from .search_service import _preview_url

    return {"label": document_label(doc.get("name"), doc.get("file_name")), "url": _preview_url(doc.get("id"))}


#: Adresse eines Treffers: Art („vorgang“, „sitzung“, „person“, „gremium“) und Kennung → Adresse
Links = Callable[[str, Any], str]

_INSIGHT_PFADE: Final = {
    "vorgang": "/insight/vorgaenge/{}/",
    "sitzung": "/insight/termine/{}/",
    "person": "/insight/personen/{}/",
    "gremium": "/insight/gremien/{}/",
}


def insight_link(kind: str, pk: Any) -> str:
    """Adresse eines Treffers im Bürgerportal (Standard von ``present_groups``)."""
    return _INSIGHT_PFADE[kind].format(pk)


def present_groups(
    groups: list[dict[str, Any]], body_slug: str = "", links: Links | None = None, *, oeffentlich: bool = True
) -> list[dict[str, Any]]:
    """Gruppen des Suchdienstes als Treffer der Liste; ein Datenbankzugriff für alle Stand-Sätze.

    ``links`` bildet Art und Kennung auf die Adresse ab; ohne Angabe die Seiten des Bürgerportals, Work übergibt seine
    eigenen (Issue #853). Jeder Treffer nennt zusätzlich ``pk`` (Kennung des Vorgangs, der Sitzung …) und ``gremien``
    (Gremien laut Index), damit Aufrufer ihn zuordnen können. ``oeffentlich`` (Bürgerportal) lässt Hausnummern bei
    Eingaben aus der Einwohnerschaft und Bauanträgen aus (Issue #1269); Work zeigt den vollen Titel.
    """
    paper_ids = [str(g["paper"]["id"]) for g in groups if g.get("paper")]
    statuses = statuses_for_papers(paper_ids)
    eintraege = [_present(group, statuses, body_slug, links or insight_link) for group in groups]
    if oeffentlich:
        for group, entry in zip(groups, eintraege, strict=True):
            _ohne_hausnummer(group, entry)
    return eintraege


def _ohne_nr(text: Any) -> str:
    """Klartext ohne Hausnummer: Markierung und Maskierung weg, Hausnummern aus; beim Ausgeben wieder maskieren."""
    from html import unescape

    from django.utils.html import strip_tags

    from .ortsschutz import hausnummern_auslassen

    return hausnummern_auslassen(clean_snippet(unescape(strip_tags(str(text or "")))))


def _ohne_hausnummer(group: dict[str, Any], entry: dict[str, Any]) -> None:
    """
    Treffer eines Vorgangs aus der Einwohnerschaft oder der Bauordnung ohne Hausnummer (Issue #1269); ebenso der
    Ausschnitt einer Sitzung, die ein solcher Tagesordnungspunkt gefunden hat (``bedeutung_ortsschutz``).
    """
    from .ortsschutz import grund_nach_art, hausnummern_auslassen

    if group.get("bedeutung_ortsschutz") and entry.get("snippet"):
        entry["snippet"] = escape(_ohne_nr(entry["snippet"]))
    paper = group.get("paper")
    if not paper or not grund_nach_art(paper.get("paper_type"), paper.get("name")):
        return
    entry["title"] = escape(_ohne_nr(paper.get("name")) or str(paper.get("reference") or "Vorgang"))
    if entry.get("snippet"):
        entry["snippet"] = escape(_ohne_nr(entry["snippet"]))
    for dokument in [entry.get("fundstelle"), *entry.get("others", [])]:
        if dokument:
            dokument["label"] = hausnummern_auslassen(dokument["label"])


def vorschau_ohne_hausnummer(hits: list[dict[str, Any]], results: list[dict[str, Any]]) -> None:
    """
    Kopfzeilen-Vorschau der Suche (``format_search_result``) ohne Hausnummer, wie ``present_groups`` (Issue #1269).

    Vorgänge entscheiden nach Art und Titel aus dem Index. Dokumente tragen dort nur den Titel ihres Vorgangs; dessen
    Art kommt aus einer Abfrage für alle Dokument-Treffer der Vorschau, dazu zählt der eigene Name. Titel, Ausschnitt,
    Vorschautext und Unterzeile verlieren die Hausnummer, der Ausschnitt dabei seine Markierung.
    """
    from ..models import OParlPaper
    from .ortsschutz import grund_nach_art, hausnummern_auslassen

    kennungen = {
        str(hit.get("paper_id")) for hit in hits if hit.get("type") == "file" and _is_uuid(hit.get("paper_id"))
    }
    vorgaenge: dict[str, tuple[str | None, str | None]] = {}
    if kennungen:
        vorgaenge = {
            str(pk): (art, name)
            for pk, art, name in OParlPaper.objects.filter(pk__in=[uuid.UUID(k) for k in kennungen]).values_list(
                "pk", "paper_type", "name"
            )
        }
    for hit, result in zip(hits, results, strict=True):
        if hit.get("type") == "paper":
            schutz = grund_nach_art(hit.get("paper_type"), hit.get("name"))
            name, ersatz = hit.get("name") or hit.get("reference"), "Vorgang"
        elif hit.get("type") == "file":
            art, vorgang = vorgaenge.get(str(hit.get("paper_id")), (None, hit.get("paper_name")))
            name, ersatz = hit.get("name") or hit.get("file_name"), "Datei"
            schutz = grund_nach_art(art, vorgang) or grund_nach_art(None, name)
        else:
            continue
        if not schutz:
            continue
        result["title"] = escape(_ohne_nr(name) or ersatz)
        for feld in ("highlight", "text_preview"):
            if result.get(feld):
                result[feld] = escape(_ohne_nr(result[feld]))
        if result.get("subtitle"):
            result["subtitle"] = hausnummern_auslassen(str(result["subtitle"]))


def _present(group: dict[str, Any], statuses: Mapping[str, Any], body_slug: str, links: Links) -> dict[str, Any]:
    entry = _present_entry(group, statuses, body_slug, links)
    entry.setdefault("pk", "")
    entry.setdefault("gremien", [])
    return entry


def _gremien(*docs: Mapping[str, Any] | None) -> list[str]:
    names: list[str] = []
    for doc in docs:
        values = (doc or {}).get("organization_names") or []
        for name in values if isinstance(values, list) else [values]:
            if name and str(name) not in names:
                names.append(str(name))
    return names


def _present_entry(group: dict[str, Any], statuses: Mapping[str, Any], body_slug: str, links: Links) -> dict[str, Any]:
    paper, meeting, main_file = group.get("paper"), group.get("meeting"), group.get("file")
    others = [_document(doc) for doc in group.get("others", [])]
    fundstelle = _document(main_file) if main_file else None
    # Ohne hervorgehobene Wörter: der Abschnitt, den die Suche nach Bedeutung gefunden hat (Issue #1694)
    snippet = _snippet(main_file, "text_content") or _bedeutung_auszug(group)

    if paper:
        status = statuses.get(str(paper.get("id")))
        last = getattr(status, "last", None)
        datum = german_date(last["date"] if last else paper.get("date"))
        if not datum and main_file:
            datum = german_date(main_file.get("meeting_date"))
        context = [
            normalize_paper_type(paper.get("paper_type"), body_slug),
            str(paper.get("reference") or ""),
            _first(paper.get("organization_names"))
            or (_first(main_file.get("organization_names")) if main_file else ""),
            datum,
        ]
        return {
            "kind": "vorgang",
            "pk": str(paper.get("id") or ""),
            "gremien": _gremien(paper, main_file),
            "url": links("vorgang", paper.get("id")),
            "title": _title(paper, str(paper.get("reference") or "Vorgang")),
            # Titel und Art laut Index für den Titel ohne Absender im Bürgerportal (fraktionskuerzel, Issue #1272)
            "titel_roh": clean_snippet(str(paper.get("name") or "")),
            "art_roh": str(paper.get("paper_type") or ""),
            "context": [part for part in context if part],
            "status": getattr(status, "text", "") or "Noch keine Beratung bekannt.",
            "status_kind": getattr(status, "kind", ""),
            # Ergebnis-Etikett zum Stand-Satz (Issue #1260), nur Begriffe des festen Vokabulars
            "ergebnis": getattr(status, "etikett", None),
            "snippet": snippet or _snippet(paper, "file_contents_preview"),
            "fundstelle": fundstelle,
            "others": others,
        }

    if meeting or group.get("meeting_id"):
        meeting = meeting or {}
        gremium = _first(meeting.get("organization_names")) or (
            _first(main_file.get("organization_names")) if main_file else ""
        )
        datum = german_date(meeting.get("start") or (main_file or {}).get("meeting_date"))
        name = str(meeting.get("name") or (main_file or {}).get("meeting_name") or "Sitzung")
        title = _title(meeting, name) if meeting.get("_formatted") else escape(f"{name} am {datum}" if datum else name)
        # Gefunden über einen Tagesordnungspunkt (Suche nach Bedeutung): zu ihm springen
        sprung = f"#top-{group['bedeutung_top']}" if group.get("bedeutung_top") else ""
        return {
            "kind": "sitzung",
            "pk": str(meeting.get("id") or group.get("meeting_id") or ""),
            "gremien": _gremien(meeting, main_file),
            "url": links("sitzung", meeting.get("id") or group.get("meeting_id")) + sprung,
            "title": title,
            "context": [
                part for part in ("Sitzung" if not main_file else "Sitzungsunterlagen", gremium, datum) if part
            ],
            "status": "",
            "status_kind": "",
            "snippet": snippet,
            "fundstelle": fundstelle,
            "others": others,
        }

    if main_file:
        label = document_label(main_file.get("name"), main_file.get("file_name"))
        return {
            "kind": "dokument",
            "url": fundstelle["url"] if fundstelle else "#",
            "title": escape(label),
            "context": [p for p in ("Dokument", german_date(main_file.get("meeting_date"))) if p],
            "status": "",
            "status_kind": "",
            "snippet": snippet,
            "fundstelle": None,
            "others": others,
        }

    doc = group.get("person") or group.get("organization") or {}
    if group.get("person"):
        return {
            "kind": "person",
            "pk": str(doc.get("id") or ""),
            "url": links("person", doc.get("id")),
            "title": _title(doc, "Person"),
            "context": ["Person"],
            "status": "",
            "status_kind": "",
            "snippet": None,
            "fundstelle": None,
            "others": [],
        }
    return {
        "kind": "gremium",
        "pk": str(doc.get("id") or ""),
        "url": links("gremium", doc.get("id")),
        "title": _title(doc, "Gremium"),
        "context": [p for p in ("Gremium", str(doc.get("organization_type") or "")) if p],
        "status": "",
        "status_kind": "",
        "snippet": None,
        "fundstelle": None,
        "others": [],
    }


def count_sentence(counts: Mapping[str, Any]) -> str:
    """Ehrliche Zahl: „79 Vorgänge und 15 Sitzungsunterlagen“ statt „206 Ergebnisse“."""
    teile: list[str] = []
    rund = "rund " if counts.get("approx") else ""
    for key, one, many in (
        ("vorgaenge", "Vorgang", "Vorgänge"),
        ("unterlagen", "Sitzungsunterlage", "Sitzungsunterlagen"),
        ("meetings", "Sitzung", "Sitzungen"),
    ):
        n = int(counts.get(key) or 0)
        if n:
            teile.append(f"{rund if key != 'meetings' else ''}{n:,} {one if n == 1 else many}".replace(",", "."))
    if not teile:
        return ""
    if len(teile) == 1:
        return teile[0]
    return ", ".join(teile[:-1]) + " und " + teile[-1]
