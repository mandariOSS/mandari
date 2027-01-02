# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Was Work über die Datensätze hinaus zum Gesamtexport einer Organisation beiträgt (Issue #1795): Dokumente als HTML,
Niederschriften als PDF/A und die wichtigsten Listen als CSV.

Private Dokumente, Aufgaben und Termine fehlen hier wie in den Datensätzen (``hub.export.regeln.PERSOENLICH``). Wer den
Export anstoßen darf, steht in ``organization.gesamtexport``.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import datetime
from functools import partial
from typing import Any, Final

from django.db.models import Exists, OuterRef, Q, QuerySet
from django.template.loader import render_to_string
from django.utils import timezone

from apps.common.pdfa import html_to_pdfa
from apps.tenants.models import Membership
from hub.export.lauf import Lauf, beitrag
from hub.export.regeln import ORGANISATION, PERSOENLICH
from hub.export.tabelle import Spalte, dokument, einzeln, tabelle

from .faction.models import FactionAgendaItem, FactionMeeting, FactionProtocolEntry
from .motions.models import Motion
from .tasks.models import Task
from .termine.models import Termin

_KENNUNG: Final[Spalte] = ("Kennung", lambda o: o.pk)


def _nicht_privat(abfrage: QuerySet[Any]) -> QuerySet[Any]:
    return abfrage.exclude(PERSOENLICH[abfrage.model._meta.label])


def _tag(zeitpunkt: datetime) -> str:
    return f"{timezone.localtime(zeitpunkt):%Y-%m-%d}"


def _mitglied(mitgliedschaft: Membership | None) -> str:
    return str(mitgliedschaft.user.get_full_name() or mitgliedschaft.user.email) if mitgliedschaft is not None else ""


def _antraege(lauf: Lauf) -> QuerySet[Motion]:
    """Dokumente außer den privaten und denen im Papierkorb (beide stehen bei den Datensätzen)."""
    return (
        _nicht_privat(Motion.objects.filter(organization=lauf.mandant, deleted_at__isnull=True))
        .select_related("organization", "document_type", "author__user", "responsible__user")
        .order_by("created_at", "pk")
    )


@beitrag(
    ORGANISATION, "dokumente", "Dokumente", "Anträge, Anfragen und andere Dokumente zum Öffnen im Browser oder in Word."
)
def dokumente(lauf: Lauf, ordner: str) -> Iterator[bytes]:
    from .motions.export_service import clean_editor_html

    def html(antrag: Motion) -> bytes:
        return render_to_string(
            "export/dokument.html",
            {
                "titel": antrag.title,
                "art": antrag.document_type.name if antrag.document_type else antrag.get_motion_type_display(),
                "status": antrag.get_status_display(),
                "verfasst_von": _mitglied(antrag.author),
                "geaendert": antrag.updated_at,
                "zusammenfassung": antrag.summary,
                "inhalt": clean_editor_html(antrag.content or ""),
            },
        ).encode("utf-8")

    for antrag in einzeln(_antraege(lauf)):
        yield from dokument(
            lauf, ordner, f"{_tag(antrag.created_at)} {antrag.title}.html", antrag, partial(html, antrag)
        )


@beitrag(ORGANISATION, "niederschriften", "Niederschriften als PDF/A", "Je Sitzung die vollständige interne Fassung.")
def niederschriften(lauf: Lauf, ordner: str) -> Iterator[bytes]:
    from .faction.services import build_faction_protocol_pdf

    sitzungen = (
        FactionMeeting.objects.filter(organization=lauf.mandant)
        .filter(
            Q(status="completed")
            | Q(protocol_status__in=("pending", "approved"))
            | Exists(FactionProtocolEntry.objects.filter(meeting=OuterRef("pk")))
        )
        .select_related("organization", "chaired_by__user", "minute_taker__user")
        .order_by("start", "pk")
    )
    for sitzung in einzeln(sitzungen):
        name = f"Niederschrift {_tag(sitzung.start)} {sitzung.title}"
        if sitzung.protocol_status != "approved":
            name += " (Entwurf)"
        yield from dokument(
            lauf,
            ordner,
            f"{name}.pdf",
            sitzung,
            partial(
                build_faction_protocol_pdf,
                sitzung,
                internal=True,
                umwandler=partial(html_to_pdfa, titel=name, zeitpunkt=lauf.zeitpunkt),
            ),
        )


_MITGLIEDER: Final[tuple[Spalte, ...]] = (
    _KENNUNG,
    ("Name", lambda m: m.user.get_full_name()),
    ("E-Mail", lambda m: m.user.email),
    ("Rollen", lambda m: [rolle.name for rolle in m.roles.all()]),
    ("Aktiv", lambda m: m.is_active),
    ("Gast", lambda m: m.is_guest),
    ("Zur Verschwiegenheit verpflichtet", lambda m: m.is_sworn_in),
    ("Beigetreten", lambda m: m.joined_at),
)
_SITZUNGEN: Final[tuple[Spalte, ...]] = (
    _KENNUNG,
    ("Nummer", lambda s: s.meeting_number),
    ("Titel", lambda s: s.title),
    ("Art", lambda s: s.meeting_type.name if s.meeting_type else ""),
    ("Beginn", lambda s: s.start),
    ("Ende", lambda s: s.end),
    ("Ort", lambda s: s.location),
    ("Status", lambda s: s.get_status_display()),
    ("Leitung", lambda s: s.chaired_by_name),
    ("Protokoll", lambda s: s.minute_taker_name),
    ("Protokollstand", lambda s: s.get_protocol_status_display()),
)


def _beschluss(top: FactionAgendaItem) -> Any:
    return getattr(top, "decision", None)


_TAGESORDNUNG: Final[tuple[Spalte, ...]] = (
    _KENNUNG,
    ("Sitzung", lambda t: t.meeting.title),
    ("Beginn der Sitzung", lambda t: t.meeting.start),
    ("Nummer", lambda t: t.number),
    ("Betreff", lambda t: t.title),
    ("Sichtbarkeit", lambda t: t.get_visibility_display()),
    ("Stand", lambda t: t.get_proposal_status_display()),
    ("Ergebnis", lambda t: _beschluss(t).get_result_display() if _beschluss(t) else ""),
    ("Ja", lambda t: _beschluss(t).votes_yes if _beschluss(t) else ""),
    ("Nein", lambda t: _beschluss(t).votes_no if _beschluss(t) else ""),
    ("Enthaltungen", lambda t: _beschluss(t).votes_abstain if _beschluss(t) else ""),
    ("Beschlusstext", lambda t: _beschluss(t).decision_text if _beschluss(t) else ""),
)
_ANTRAEGE: Final[tuple[Spalte, ...]] = (
    _KENNUNG,
    ("Titel", lambda a: a.title),
    ("Art", lambda a: a.document_type.name if a.document_type else a.get_motion_type_display()),
    ("Status", lambda a: a.get_status_display()),
    ("Sichtbarkeit", lambda a: a.get_visibility_display()),
    ("Verfasst von", lambda a: _mitglied(a.author)),
    ("Zuständig", lambda a: _mitglied(a.responsible)),
    ("Frist", lambda a: a.due_date),
    ("Angelegt", lambda a: a.created_at),
    ("Geändert", lambda a: a.updated_at),
    ("Eingereicht", lambda a: a.submitted_at),
    ("Zusammenfassung", lambda a: a.summary),
)
_AUFGABEN: Final[tuple[Spalte, ...]] = (
    _KENNUNG,
    ("Titel", lambda a: a.title),
    ("Status", lambda a: a.get_status_display()),
    ("Priorität", lambda a: a.get_priority_display()),
    ("Fällig", lambda a: a.due_date),
    ("Zuständig", lambda a: _mitglied(a.assigned_to)),
    ("Angelegt von", lambda a: _mitglied(a.created_by)),
    ("Angelegt", lambda a: a.created_at),
    ("Erledigt", lambda a: a.completed_at),
    ("Beschreibung", lambda a: a.description),
)
_TERMINE: Final[tuple[Spalte, ...]] = (
    _KENNUNG,
    ("Titel", lambda t: t.title),
    ("Beginn", lambda t: t.start),
    ("Ende", lambda t: t.end),
    ("Ganztägig", lambda t: t.all_day),
    ("Ort", lambda t: t.location),
    ("Sichtbarkeit", lambda t: t.get_visibility_display()),
    ("Beschreibung", lambda t: t.get_description_decrypted()),
    ("Angelegt von", lambda t: _mitglied(t.created_by)),
)


@beitrag(
    ORGANISATION,
    "tabellen",
    "Tabellen",
    "Mitglieder, Sitzungen, Tagesordnungen, Dokumente, Aufgaben und Termine als CSV, etwa für Excel.",
)
def tabellen(lauf: Lauf, ordner: str) -> Iterator[bytes]:
    organisation = lauf.mandant
    abfragen: tuple[tuple[str, QuerySet[Any], tuple[Spalte, ...]], ...] = (
        (
            "mitglieder",
            Membership.objects.filter(organization=organisation)
            .select_related("user")
            .prefetch_related("roles")
            .order_by("joined_at", "pk"),
            _MITGLIEDER,
        ),
        (
            "sitzungen",
            FactionMeeting.objects.filter(organization=organisation)
            .select_related("meeting_type", "chaired_by__user", "minute_taker__user")
            .order_by("start", "pk"),
            _SITZUNGEN,
        ),
        (
            "tagesordnungen",
            FactionAgendaItem.objects.filter(meeting__organization=organisation)
            .select_related("meeting", "decision")
            .order_by("meeting__start", "meeting_id", "order", "number", "pk"),
            _TAGESORDNUNG,
        ),
        ("dokumente", _antraege(lauf), _ANTRAEGE),
        (
            "aufgaben",
            _nicht_privat(Task.objects.filter(organization=organisation))
            .select_related("assigned_to__user", "created_by__user")
            .order_by("created_at", "pk"),
            _AUFGABEN,
        ),
        (
            "termine",
            _nicht_privat(Termin.objects.filter(organization=organisation))
            .select_related("organization", "created_by__user")
            .order_by("start", "pk"),
            _TERMINE,
        ),
    )
    for name, abfrage, spalten in abfragen:
        yield from tabelle(lauf, f"{ordner}/{name}.csv", abfrage, spalten)
