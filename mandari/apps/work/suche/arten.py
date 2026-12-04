# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Welche Inhalte die Suche über die eigenen Inhalte kennt (Issue #1698): je Quelle der Text, der Bestand für den
Aufbau, die Rechteprüfung und die Adresse eines Treffers.

**Rechte zur Suchzeit, nie beim Indexieren.** Wer etwas sehen darf, hängt an Rollen, Freigaben, Vereidigung,
Teilnehmenden einer Sitzungsart und am Papierkorb – also an Daten außerhalb der Inhaltszeile. ``sichtbar`` fragt
deshalb für die Kandidaten einer Suche jedes Mal die Datenbank, mit genau den Abfragen der jeweiligen Ansicht:

* Dokumente, Dateien und ihre Kommentare: ``Motion.visible_to`` (Liste und Editor); Dokumente im Ordner
  „Nichtöffentliche Vorgänge“ erscheinen mit Sichtschutz und **ohne Ausschnitt**: Jedes Lesen ihres Inhalts wird
  protokolliert (``motions/non_public.py``), der Ausschnitt wäre ein Lesen ohne Protokoll.
* Aufgaben und ihre Kommentare: ``tasks.selectors.visible_tasks`` mit ``tasks.view``.
* Sitzungsvorbereitung (Notizen, private Notizen, Redebeiträge, Positionen): ``meetings.prepare``, Notizen nach
  ``readable_notes_q``, private nur für die eigene Person, Redebeiträge eigene oder geteilte.
* Kommentare zu Vorlagen: nur die der eigenen Organisation, ``PaperComment.is_visible_to``.
* Fraktionssitzungen: ``faction.view_public`` und ``sitzungsarten.sichtbar_fuer``; Tagesordnungspunkte und
  Beschlüsse zusätzlich ``can_view_item_with_parents`` (Nichtöffentliches nur für Vereidigte), Protokolleinträge
  ``sitzung.lesbare_eintraege``.
* Termine und Terminumfragen: ``meetings.view`` und ``termine.sichtbare`` bzw. ``umfrage.sichtbare``.

Gelöschtes und Entzogenes verschwindet so sofort aus den Treffern, auch bevor das Abonnement den Index nachgezogen
hat. Ende-zu-Ende verschlüsselte Kommentare, Notizen und Diskussionsbeiträge (#1697, ``ist_verschluesselt``) gelangen
nie in den Index: Ihren Inhalt kennt nur der Browser. Gäste durchsuchen nichts (die Suche ist für sie wie bisher ausgeblendet).

**Nichtöffentliches** (TOP einer Fraktionssitzung, Aufgabe daraus, Dokument im Ordner für Vereidigte) trägt
``noe``: Die Seite zeigt es mit Sichtschutz (``sichtschutz.py``), wie überall in Work.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from typing import Any, Final, cast

from django.db.models import Model, Q, QuerySet
from django.urls import NoReverseMatch, reverse

from apps.work.motions.import_text import html_to_text


@dataclass(frozen=True)
class Inhalt:
    """Was von einem Objekt in den Index geht: Titel, Text und Angaben für Anzeige und Adresse."""

    titel: str
    text: str
    meta: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class Sicht:
    """Ergebnis der Rechteprüfung für einen Treffer: Sichtschutz und ob ein Ausschnitt gezeigt werden darf."""

    noe: bool = False
    ausschnitt: bool = True


Sichtbar = Callable[[Any, list[str]], dict[str, Sicht]]


@dataclass(frozen=True)
class Quelle:
    """Eine Art durchsuchbarer Inhalte."""

    art: str
    #: Bezeichnung eines Treffers dieser Art (Einzahl)
    label: str
    gruppe: str
    #: ``app_label.Model`` des Quellmodells
    modell: str
    #: Weg vom Objekt zur Organisation (für den Aufbau)
    org_pfad: str
    #: Text und Angaben eines Objekts, ``None``: gehört nicht in den Index (gelöscht, kein Kommentar …)
    inhalt: Callable[[Any], Inhalt | None]
    #: Kennungen, die die Person sehen darf, mit Sichtschutz und Ausschnitt
    sichtbar: Sichtbar
    #: Adresse eines Treffers aus Kennung und Angaben
    adresse: Callable[[str, str, dict[str, Any]], str]
    #: ``select_related``/``prefetch_related`` für Aufbau und Abonnement
    laden: Callable[[QuerySet[Any]], QuerySet[Any]] = lambda qs: qs

    def model(self) -> type[Model]:
        from django.apps import apps

        return apps.get_model(self.modell)

    def objekte(self, organization_id: Any, kennungen: Iterable[str] | None = None) -> QuerySet[Any]:
        """Objekte der Organisation (alle oder die genannten), geladen wie für ``inhalt`` nötig."""
        qs = self.model()._default_manager.filter(**{f"{self.org_pfad}_id": organization_id})
        if kennungen is not None:
            qs = qs.filter(pk__in=list(kennungen))
        return self.laden(qs)


@dataclass(frozen=True)
class Gruppe:
    key: str
    label: str


#: Gruppen der Treffer in der Reihenfolge der Seite (die Ratsdaten zeigt die Seite gesondert)
GRUPPEN: Final[tuple[Gruppe, ...]] = (
    Gruppe("dokumente", "Dokumente und Dateien"),
    Gruppe("aufgaben", "Aufgaben"),
    Gruppe("fraktion", "Interne Sitzungen und Protokolle"),
    Gruppe("vorbereitung", "Notizen und Positionen"),
    Gruppe("kommentare", "Kommentare"),
    Gruppe("termine", "Termine"),
)


# --- Hilfen ---------------------------------------------------------------------------------------------------


def _text(*teile: str | None) -> str:
    return "\n".join(t.strip() for t in teile if t and t.strip())


def _html(wert: str | None) -> str:
    return html_to_text(wert) if wert else ""


def _datum(wert: Any) -> str:
    return wert.isoformat() if wert is not None else ""


def _kennungen(werte: Iterable[Any]) -> set[str]:
    return {str(w) for w in werte}


def _url(name: str, slug: str, **kwargs: Any) -> str:
    try:
        return reverse(f"work:{name}", kwargs={"org_slug": slug, **kwargs})
    except NoReverseMatch:
        return ""


def _darf(membership: Any, *rechte: str) -> bool:
    return membership is not None and all(membership.has_permission(r) for r in rechte)


def _top_angaben(agenda_item: Any) -> dict[str, Any]:
    """Sitzung, TOP und Bezug (Nummer, Name) eines RIS-Tagesordnungspunkts für Anzeige und Adresse."""
    if agenda_item is None:
        return {}
    nummer = (getattr(agenda_item, "number", "") or "").strip()
    name = (getattr(agenda_item, "name", "") or "").strip()
    bezug = " ".join(t for t in (f"TOP {nummer}" if nummer else "", name) if t)
    return {
        "sitzung": str(agenda_item.meeting_id) if agenda_item.meeting_id else "",
        "top": str(agenda_item.pk),
        "bezug": bezug,
    }


def _vorbereitung_url(slug: str, _objekt: str, meta: dict[str, Any]) -> str:
    if not meta.get("sitzung"):
        return ""
    url = _url("meeting_prepare", slug, meeting_id=meta["sitzung"])
    return f"{url}#top-{meta['top']}" if url and meta.get("top") else url


def _fraktion_url(slug: str, _objekt: str, meta: dict[str, Any]) -> str:
    if not meta.get("sitzung"):
        return ""
    url = _url("faction_detail", slug, meeting_id=meta["sitzung"])
    return f"{url}?top={meta['top']}" if url and meta.get("top") else url


def _aufgabe_url(slug: str, objekt: str, meta: dict[str, Any]) -> str:
    url = _url("tasks", slug)
    return f"{url}?open={meta.get('aufgabe') or objekt}" if url else ""


def _dokument_url(slug: str, objekt: str, meta: dict[str, Any]) -> str:
    return _url("document_editor", slug, motion_id=meta.get("dokument") or objekt)


# --- Dokumente, Dateien, Kommentare -----------------------------------------------------------------------------


def _dokument(m: Any) -> Inhalt | None:
    if m.status == "deleted":
        return None
    typ = m.document_type.name if m.document_type_id else ""
    return Inhalt(
        m.title or "Ohne Titel",
        _text(m.summary, _html(m.content)),
        {"datum": _datum(m.updated_at), "typ": typ},
    )


def _sichtbare_dokumente(membership: Any) -> QuerySet[Any]:
    from apps.work.motions.models import Motion

    return cast("QuerySet[Any]", cast(Any, Motion).visible_to(membership))


def _nichtoeffentlich(qs: QuerySet[Any], prefix: str) -> set[str]:
    from apps.work.motions.models import sworn_in_only_q

    return _kennungen(qs.filter(sworn_in_only_q(prefix)).values_list("pk", flat=True))


def _dokumente_sichtbar(membership: Any, kennungen: list[str]) -> dict[str, Sicht]:
    qs = _sichtbare_dokumente(membership).filter(pk__in=kennungen)
    noe = _nichtoeffentlich(qs, "folder")
    return {k: Sicht(noe=k in noe, ausschnitt=k not in noe) for k in _kennungen(qs.values_list("pk", flat=True))}


def _an_dokument_sichtbar(modell: str) -> Sichtbar:
    """Rechte von Objekten an einem Dokument (Datei, Kommentar): wie das Dokument."""

    def sichtbar(membership: Any, kennungen: list[str]) -> dict[str, Sicht]:
        from django.apps import apps

        qs = apps.get_model(modell)._default_manager.filter(
            pk__in=kennungen, motion__in=_sichtbare_dokumente(membership)
        )
        noe = _nichtoeffentlich(qs, "motion__folder")
        return {k: Sicht(noe=k in noe, ausschnitt=k not in noe) for k in _kennungen(qs.values_list("pk", flat=True))}

    return sichtbar


def _datei(d: Any) -> Inhalt | None:
    """Datei an einem Dokument: der Name. Den Text der Texterkennung ergänzt ``ablage`` nur im Auftrag
    ``suchindex_dateien`` (Warteschlange ``ocr``), nie im Abonnement oder in einer Anfrage (``dateitext``)."""
    if d.motion.status == "deleted":
        return None
    return Inhalt(
        d.filename or "Datei",
        "",
        {"datum": _datum(d.uploaded_at), "dokument": str(d.motion_id), "bezug": d.motion.title or ""},
    )


def _ende_zu_ende(objekt: Any) -> bool:
    """Ende-zu-Ende verschlüsselt (#1697): den Inhalt liest nur der Browser, der Server indexiert ihn nie."""
    return bool(getattr(objekt, "ist_verschluesselt", False) or getattr(objekt, "e2e_inhalt", None))


def _dokument_kommentar(c: Any) -> Inhalt | None:
    if c.motion.status == "deleted" or _ende_zu_ende(c):
        return None
    return Inhalt(
        "",
        _text(c.content, c.vorschlag, f"„{c.selected_text.strip()}“" if c.selected_text else ""),
        {"datum": _datum(c.created_at), "dokument": str(c.motion_id), "bezug": c.motion.title or ""},
    )


# --- Aufgaben ---------------------------------------------------------------------------------------------------


def _aufgabe(t: Any) -> Inhalt | None:
    punkte = [p.title for p in t.checklist_items.all()]
    return Inhalt(
        t.title or "Aufgabe",
        _text(t.description, *punkte),
        {"datum": _datum(t.due_date or t.updated_at), "erledigt": bool(t.is_completed)},
    )


def _sichtbare_aufgaben(membership: Any) -> QuerySet[Any]:
    from apps.work.tasks.models import Task
    from apps.work.tasks.selectors import visible_tasks

    base = Task.objects.filter(organization=membership.organization)
    return visible_tasks(membership.organization, membership, base=base)


def _aufgaben_sichtbar(membership: Any, kennungen: list[str]) -> dict[str, Sicht]:
    from apps.work.tasks.selectors import noe_top_q

    if not _darf(membership, "tasks.view"):
        return {}
    qs = _sichtbare_aufgaben(membership).filter(pk__in=kennungen)
    noe = _kennungen(qs.filter(noe_top_q()).values_list("pk", flat=True))
    return {k: Sicht(noe=k in noe) for k in _kennungen(qs.values_list("pk", flat=True))}


def _aufgabe_kommentar(a: Any) -> Inhalt | None:
    if a.activity_type != "comment" or _ende_zu_ende(a) or not (a.content or "").strip():
        return None
    return Inhalt(
        "",
        a.content,
        {"datum": _datum(a.created_at), "aufgabe": str(a.task_id), "bezug": a.task.title or ""},
    )


def _aufgabe_kommentar_sichtbar(membership: Any, kennungen: list[str]) -> dict[str, Sicht]:
    from apps.work.tasks.models import TaskActivity
    from apps.work.tasks.selectors import noe_top_q

    if not _darf(membership, "tasks.view"):
        return {}
    aufgaben = _sichtbare_aufgaben(membership)
    qs = TaskActivity.objects.filter(pk__in=kennungen, activity_type="comment", task__in=aufgaben)
    noe = _kennungen(
        TaskActivity.objects.filter(pk__in=kennungen, task__in=aufgaben.filter(noe_top_q())).values_list(
            "pk", flat=True
        )
    )
    return {k: Sicht(noe=k in noe) for k in _kennungen(qs.values_list("pk", flat=True))}


# --- Sitzungsvorbereitung ---------------------------------------------------------------------------------------


def _vorbereitung(p: Any) -> Inhalt | None:
    notizen = p.get_notes_decrypted()
    if not notizen.strip():
        return None
    meeting = p.meeting
    name = (getattr(meeting, "name", "") or "").strip() if meeting is not None else ""
    return Inhalt(
        "",
        notizen,
        {"datum": _datum(p.updated_at), "sitzung": str(p.meeting_id), "bezug": name},
    )


def _top_notiz(n: Any) -> Inhalt | None:
    if n.migrated_to_paper_comment_id is not None or _ende_zu_ende(n):
        return None
    return Inhalt("", n.content, {"datum": _datum(n.updated_at), **_top_angaben(n.agenda_item)})


def _private_notiz(n: Any) -> Inhalt | None:
    return Inhalt("", n.get_content_decrypted(), {"datum": _datum(n.updated_at), **_top_angaben(n.agenda_item)})


def _redebeitrag(r: Any) -> Inhalt | None:
    # Mit verknüpftem Dokument steht der Text im Dokument (und wird dort gefunden, mit dessen Rechten)
    if r.linked_document_id is not None:
        return None
    text = _html(r.get_content_decrypted()) or _text(r.content)
    meta = {"datum": _datum(r.updated_at), **_top_angaben(r.agenda_item)}
    if not meta.get("sitzung") and r.meeting_id:
        meta["sitzung"] = str(r.meeting_id)
    return Inhalt(r.title or "", text, meta)


def _position(p: Any) -> Inhalt | None:
    if p.organization_id is None:
        return None
    anzeige = getattr(p, "position_anzeige", "") or p.get_position_display()
    return Inhalt(
        f"Position: {anzeige}" if anzeige else "Position",
        _text(p.reasoning),
        {"datum": _datum(p.updated_at), **_top_angaben(p.agenda_item)},
    )


def _vorbereitung_sichtbar(modell: str, bedingung: Callable[[Any], Q]) -> Sichtbar:
    def sichtbar(membership: Any, kennungen: list[str]) -> dict[str, Sicht]:
        from django.apps import apps

        if not _darf(membership, "meetings.prepare"):
            return {}
        qs = apps.get_model(modell)._default_manager.filter(
            bedingung(membership), pk__in=kennungen, organization=membership.organization
        )
        return {k: Sicht() for k in _kennungen(qs.values_list("pk", flat=True))}

    return sichtbar


def _notizen_bedingung(membership: Any) -> Q:
    from apps.work.meetings.selectors import readable_notes_q

    return readable_notes_q(membership) & Q(migrated_to_paper_comment__isnull=True)


def _vorlagen_kommentar(c: Any) -> Inhalt | None:
    if _ende_zu_ende(c):
        return None
    paper = c.paper
    bezug = " ".join(t for t in ((paper.reference or "").strip(), (paper.name or "").strip()) if t)
    return Inhalt("", c.content, {"datum": _datum(c.updated_at), "vorlage": str(c.paper_id), "bezug": bezug})


def _vorlagen_kommentar_sichtbar(membership: Any, kennungen: list[str]) -> dict[str, Sicht]:
    from apps.work.meetings.models import PaperComment

    if not _darf(membership, "meetings.prepare", "ris.view"):
        return {}
    qs = PaperComment.objects.filter(pk__in=kennungen, organization=membership.organization).select_related("author")
    return {str(c.pk): Sicht() for c in qs if c.is_visible_to(membership)}


# --- Fraktionssitzungen -----------------------------------------------------------------------------------------


def _fraktionssitzung(s: Any) -> Inhalt | None:
    return Inhalt(
        s.title or "Fraktionssitzung",
        _text(s.description, s.location, s.cancellation_reason),
        {"datum": _datum(s.start or s.scheduled_date)},
    )


def _sichtbare_sitzungen(membership: Any, kennungen: Iterable[str]) -> QuerySet[Any]:
    from apps.work.faction.models import FactionMeeting
    from apps.work.faction.sitzungsarten import sichtbar_fuer

    return sichtbar_fuer(
        membership, FactionMeeting.objects.filter(organization=membership.organization, pk__in=list(kennungen))
    )


def _fraktionssitzungen_sichtbar(membership: Any, kennungen: list[str]) -> dict[str, Sicht]:
    if not _darf(membership, "faction.view_public"):
        return {}
    return {k: Sicht() for k in _kennungen(_sichtbare_sitzungen(membership, kennungen).values_list("pk", flat=True))}


def _sitzungsangaben(meeting: Any, item: Any) -> dict[str, Any]:
    nummer = (getattr(item, "number", "") or "").strip() if item is not None else ""
    titel = (getattr(item, "title", "") or "").strip() if item is not None else ""
    bezug = " · ".join(
        t
        for t in (
            meeting.title or "Fraktionssitzung",
            " ".join(x for x in (f"TOP {nummer}" if nummer else "", titel) if x),
        )
        if t
    )
    return {
        "datum": _datum(meeting.start or meeting.scheduled_date),
        "sitzung": str(meeting.pk),
        "top": str(item.pk) if item is not None else "",
        "bezug": bezug,
    }


def _fraktions_top(i: Any) -> Inhalt | None:
    if i.proposal_status != "active":
        return None
    meta = _sitzungsangaben(i.meeting, None)
    meta["top"] = str(i.pk)
    nummer = (i.number or "").strip()
    return Inhalt(
        " ".join(t for t in (f"TOP {nummer}" if nummer else "", i.title or "") if t),
        _text(i.get_description_decrypted(), _html(i.get_notes_decrypted())),
        meta,
    )


def _tops_sichtbar(membership: Any, items: Iterable[Any]) -> dict[str, Sicht]:
    """TOPs, die die Person sieht: aktive Punkte einer sichtbaren Sitzung, Nichtöffentliches nur für Vereidigte."""
    from apps.work.faction.visibility import can_view_item_with_parents, is_item_internal

    items = list(items)
    if not items or not _darf(membership, "faction.view_public"):
        return {}
    sitzungen = _kennungen(
        _sichtbare_sitzungen(membership, {str(i.meeting_id) for i in items}).values_list("pk", flat=True)
    )
    return {
        str(i.pk): Sicht(noe=is_item_internal(i))
        for i in items
        if str(i.meeting_id) in sitzungen
        and i.proposal_status == "active"
        and can_view_item_with_parents(i, membership)
    }


def _fraktions_tops_sichtbar(membership: Any, kennungen: list[str]) -> dict[str, Sicht]:
    from apps.work.faction.models import FactionAgendaItem

    items = FactionAgendaItem.objects.filter(
        pk__in=kennungen, meeting__organization=membership.organization
    ).select_related("parent__parent__parent")
    return _tops_sichtbar(membership, items)


def _protokoll(e: Any) -> Inhalt | None:
    text = e.get_content_decrypted()
    if not text.strip():
        return None
    return Inhalt(e.get_entry_type_display(), text, _sitzungsangaben(e.meeting, e.agenda_item))


def _protokoll_sichtbar(membership: Any, kennungen: list[str]) -> dict[str, Sicht]:
    from apps.work.faction.models import FactionProtocolEntry
    from apps.work.faction.sitzung import lesbare_eintraege
    from apps.work.faction.visibility import can_view_item_with_parents, is_item_internal

    if not _darf(membership, "faction.view_public"):
        return {}
    eintraege = list(
        FactionProtocolEntry.objects.filter(
            pk__in=kennungen, meeting__organization=membership.organization
        ).select_related("meeting", "agenda_item__parent__parent")
    )
    sitzungen = {str(s.pk): s for s in _sichtbare_sitzungen(membership, {str(e.meeting_id) for e in eintraege})}
    ergebnis: dict[str, Sicht] = {}
    for meeting_id, meeting in sitzungen.items():
        lesbar = _kennungen(
            lesbare_eintraege(membership, meeting).filter(pk__in=kennungen).values_list("pk", flat=True)
        )
        for e in eintraege:
            if str(e.meeting_id) != meeting_id or str(e.pk) not in lesbar:
                continue
            item = e.agenda_item
            if item is not None and not can_view_item_with_parents(item, membership):
                continue
            ergebnis[str(e.pk)] = Sicht(noe=item is None or is_item_internal(item))
    return ergebnis


def _beschluss(b: Any) -> Inhalt | None:
    text = _text(b.decision_text, b.notes)
    if not text:
        return None
    item = b.agenda_item
    return Inhalt(b.get_result_display() if b.result else "Beschluss", text, _sitzungsangaben(item.meeting, item))


def _beschluesse_sichtbar(membership: Any, kennungen: list[str]) -> dict[str, Sicht]:
    from apps.work.faction.models import FactionDecision

    beschluesse = list(
        FactionDecision.objects.filter(
            pk__in=kennungen, agenda_item__meeting__organization=membership.organization
        ).select_related("agenda_item__parent__parent__parent")
    )
    tops = _tops_sichtbar(membership, [b.agenda_item for b in beschluesse])
    return {str(b.pk): tops[str(b.agenda_item_id)] for b in beschluesse if str(b.agenda_item_id) in tops}


# --- Termine ----------------------------------------------------------------------------------------------------


def _termin(t: Any) -> Inhalt | None:
    return Inhalt(t.title or "Termin", _text(t.location, t.get_description_decrypted()), {"datum": _datum(t.start)})


def _terminumfrage(u: Any) -> Inhalt | None:
    return Inhalt(
        u.title or "Terminumfrage",
        _text(u.location, u.get_description_decrypted()),
        {"datum": _datum(u.antwort_bis or u.created_at)},
    )


def _termine_sichtbar(modul: str) -> Sichtbar:
    def sichtbar(membership: Any, kennungen: list[str]) -> dict[str, Sicht]:
        import importlib

        if not _darf(membership, "meetings.view"):
            return {}
        qs = importlib.import_module(modul).sichtbare(membership).filter(pk__in=kennungen)
        return {k: Sicht() for k in _kennungen(qs.values_list("pk", flat=True))}

    return sichtbar


# --- Verzeichnis ------------------------------------------------------------------------------------------------

QUELLEN: Final[tuple[Quelle, ...]] = (
    Quelle(
        "dokument",
        "Dokument",
        "dokumente",
        "work.Motion",
        "organization",
        _dokument,
        _dokumente_sichtbar,
        _dokument_url,
        lambda qs: qs.select_related("document_type"),
    ),
    Quelle(
        "datei",
        "Datei",
        "dokumente",
        "work.MotionDocument",
        "motion__organization",
        _datei,
        _an_dokument_sichtbar("work.MotionDocument"),
        _dokument_url,
        lambda qs: qs.select_related("motion"),
    ),
    Quelle(
        "aufgabe",
        "Aufgabe",
        "aufgaben",
        "work.Task",
        "organization",
        _aufgabe,
        _aufgaben_sichtbar,
        _aufgabe_url,
        lambda qs: qs.prefetch_related("checklist_items"),
    ),
    Quelle(
        "fraktionssitzung",
        "Interne Sitzung",
        "fraktion",
        "work.FactionMeeting",
        "organization",
        _fraktionssitzung,
        _fraktionssitzungen_sichtbar,
        lambda slug, objekt, _meta: _url("faction_detail", slug, meeting_id=objekt),
    ),
    Quelle(
        "fraktions_top",
        "Tagesordnungspunkt",
        "fraktion",
        "work.FactionAgendaItem",
        "meeting__organization",
        _fraktions_top,
        _fraktions_tops_sichtbar,
        _fraktion_url,
        lambda qs: qs.select_related("meeting"),
    ),
    Quelle(
        "protokoll",
        "Protokolleintrag",
        "fraktion",
        "work.FactionProtocolEntry",
        "meeting__organization",
        _protokoll,
        _protokoll_sichtbar,
        _fraktion_url,
        lambda qs: qs.select_related("meeting", "agenda_item"),
    ),
    Quelle(
        "beschluss",
        "Beschluss",
        "fraktion",
        "work.FactionDecision",
        "agenda_item__meeting__organization",
        _beschluss,
        _beschluesse_sichtbar,
        _fraktion_url,
        lambda qs: qs.select_related("agenda_item__meeting"),
    ),
    Quelle(
        "vorbereitung",
        "Notiz zur Sitzung",
        "vorbereitung",
        "work.MeetingPreparation",
        "organization",
        _vorbereitung,
        _vorbereitung_sichtbar("work.MeetingPreparation", lambda _m: Q()),
        _vorbereitung_url,
        lambda qs: qs.select_related("meeting"),
    ),
    Quelle(
        "top_notiz",
        "Notiz",
        "vorbereitung",
        "work.AgendaItemNote",
        "organization",
        _top_notiz,
        _vorbereitung_sichtbar("work.AgendaItemNote", _notizen_bedingung),
        _vorbereitung_url,
        lambda qs: qs.select_related("agenda_item"),
    ),
    Quelle(
        "private_notiz",
        "Private Notiz",
        "vorbereitung",
        "work.AgendaPrivateNote",
        "organization",
        _private_notiz,
        _vorbereitung_sichtbar("work.AgendaPrivateNote", lambda m: Q(author=m)),
        _vorbereitung_url,
        lambda qs: qs.select_related("agenda_item"),
    ),
    Quelle(
        "redebeitrag",
        "Redebeitrag",
        "vorbereitung",
        "work.AgendaSpeechNote",
        "organization",
        _redebeitrag,
        _vorbereitung_sichtbar(
            "work.AgendaSpeechNote", lambda m: (Q(author=m) | Q(is_shared=True)) & Q(linked_document__isnull=True)
        ),
        _vorbereitung_url,
        lambda qs: qs.select_related("agenda_item"),
    ),
    Quelle(
        "position",
        "Position",
        "vorbereitung",
        "work.AgendaItemPosition",
        "organization",
        _position,
        _vorbereitung_sichtbar("work.AgendaItemPosition", lambda _m: Q()),
        _vorbereitung_url,
        lambda qs: qs.select_related("agenda_item", "organization"),
    ),
    Quelle(
        "dokument_kommentar",
        "Kommentar zu einem Dokument",
        "kommentare",
        "work.MotionComment",
        "motion__organization",
        _dokument_kommentar,
        _an_dokument_sichtbar("work.MotionComment"),
        _dokument_url,
        lambda qs: qs.select_related("motion"),
    ),
    Quelle(
        "aufgabe_kommentar",
        "Kommentar zu einer Aufgabe",
        "kommentare",
        "work.TaskActivity",
        "task__organization",
        _aufgabe_kommentar,
        _aufgabe_kommentar_sichtbar,
        _aufgabe_url,
        lambda qs: qs.select_related("task"),
    ),
    Quelle(
        "vorlagen_kommentar",
        "Kommentar zu einer Vorlage",
        "kommentare",
        "work.PaperComment",
        "organization",
        _vorlagen_kommentar,
        _vorlagen_kommentar_sichtbar,
        lambda slug, _objekt, meta: _url("ris_paper_detail", slug, paper_id=meta["vorlage"])
        if meta.get("vorlage")
        else "",
        lambda qs: qs.select_related("paper"),
    ),
    Quelle(
        "termin",
        "Termin",
        "termine",
        "work.Termin",
        "organization",
        _termin,
        _termine_sichtbar("apps.work.termine.termine"),
        lambda slug, objekt, _meta: _url("termin", slug, termin_id=objekt),
    ),
    Quelle(
        "terminumfrage",
        "Terminumfrage",
        "termine",
        "work.Terminumfrage",
        "organization",
        _terminumfrage,
        _termine_sichtbar("apps.work.termine.umfrage"),
        lambda slug, objekt, _meta: _url("terminumfrage", slug, umfrage_id=objekt),
    ),
)

NACH_ART: Final[dict[str, Quelle]] = {q.art: q for q in QUELLEN}
NACH_MODELL: Final[dict[str, Quelle]] = {q.modell.lower(): q for q in QUELLEN}
NACH_GRUPPE: Final[dict[str, Gruppe]] = {g.key: g for g in GRUPPEN}


def quelle_fuer(instance: Model) -> Quelle | None:
    """Quelle eines Modells (``None``: nicht durchsuchbar)."""
    return NACH_MODELL.get(instance._meta.label_lower)
