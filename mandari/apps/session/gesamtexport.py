# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Was Session über die Datensätze hinaus zum Gesamtexport eines Mandanten beiträgt (Issue #1795):

- ``ratsdaten``: der ganze Bestand nach OParl 1.1 und kommParl, auch das Nichtöffentliche (``api.nichtoeffentlich``)
- ``niederschriften`` und ``beschluesse``: PDF/A für das Archiv
- ``tabellen``: die wichtigsten Listen als CSV

Wer den Export anstoßen darf, steht in ``services.gesamtexport_service``.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import datetime
from functools import partial
from itertools import groupby
from typing import Any, Final

from django.utils import timezone

from apps.common.pdfa import html_to_pdfa
from hub.api import snapshot
from hub.export.lauf import Lauf, beitrag
from hub.export.regeln import MANDANT
from hub.export.tabelle import Spalte, dokument, einzeln, tabelle

from .models import (
    SessionAgendaItem,
    SessionAttendance,
    SessionMeeting,
    SessionOrganization,
    SessionOrganizationMembership,
    SessionPaper,
    SessionPerson,
    SessionProtocol,
    SessionUser,
)
from .rechte.kreis import ALLE
from .visibility import oeffentlichkeit

_KENNUNG: Final[Spalte] = ("Kennung", lambda o: o.pk)


def _tag(zeitpunkt: datetime) -> str:
    return f"{timezone.localtime(zeitpunkt):%Y-%m-%d}"


def _person(person: SessionPerson | None) -> str:
    return person.display_name if person is not None else ""


def _name(objekt: Any) -> str:
    return str(objekt.name) if objekt is not None else ""


def _beschlusstext(top: Any) -> str:
    return str(top.resolution_text or top.get_resolution_text_decrypted() or "")


@beitrag(
    MANDANT,
    "ratsdaten",
    "Ratsdaten nach OParl und kommParl",
    "Der ganze Bestand in dem Format, das auch die offene Schnittstelle ausgibt, einschließlich des Nichtöffentlichen.",
)
def ratsdaten(lauf: Lauf, ordner: str) -> Iterator[bytes]:
    from .api import nichtoeffentlich

    koerperschaft, arten = nichtoeffentlich.bestand(lauf.mandant)
    # Der Export hat keinen Änderungsfeed; das Profil verlangt trotzdem einen Cursor. Es ist der Stand beim Export
    stand = snapshot.Position(cursor=f"export-{lauf.zeitpunkt:%Y%m%dT%H%M%S}", seq=0, created=lauf.zeitpunkt)
    yield from lauf.paket.nutzdatei(f"{ordner}/ratsdaten.ndjson", snapshot.kommparl_lines(koerperschaft, arten, stand))


@beitrag(
    MANDANT, "niederschriften", "Niederschriften als PDF/A", "Je Sitzung die vollständige und die öffentliche Fassung."
)
def niederschriften(lauf: Lauf, ordner: str) -> Iterator[bytes]:
    from .services.protocol_service import build_protocol_pdf

    protokolle = (
        SessionProtocol.objects.filter(meeting__tenant=lauf.mandant)
        .select_related("meeting__tenant", "meeting__organization")
        .order_by("meeting__start", "pk")
    )
    for protokoll in einzeln(protokolle):
        titel = f"Niederschrift {_tag(protokoll.meeting.start)} {protokoll.meeting.name}"
        # Eine öffentliche Fassung gibt es erst mit der Genehmigung
        fassungen = [(True, "vollständig"), (False, "öffentliche Fassung")]
        for intern, fassung in fassungen if protokoll.is_locked else [(True, "Entwurf")]:
            name = f"{titel} ({fassung})"
            yield from dokument(
                lauf,
                ordner,
                f"{name}.pdf",
                protokoll,
                partial(
                    build_protocol_pdf,
                    protokoll,
                    internal=intern,
                    kreis=ALLE,
                    umwandler=partial(html_to_pdfa, titel=name, zeitpunkt=lauf.zeitpunkt),
                ),
            )


@beitrag(MANDANT, "beschluesse", "Beschlüsse als PDF/A", "Je Sitzung ein Dokument mit allen gefassten Beschlüssen.")
def beschluesse(lauf: Lauf, ordner: str) -> Iterator[bytes]:
    from .services.resolution_service import build_extract_pdf, decided_items

    tops = (
        decided_items(lauf.mandant)
        .select_related("meeting__tenant", "meeting__organization", "paper")
        .order_by("meeting__start", "meeting_id", "order", "number", "pk")
    )
    for _, gruppe in groupby(einzeln(tops), key=lambda top: top.meeting_id):
        eine_sitzung = list(gruppe)
        sitzung = eine_sitzung[0].meeting
        name = f"Beschlüsse {_tag(sitzung.start)} {sitzung.name}"
        yield from dokument(
            lauf,
            ordner,
            f"{name}.pdf",
            sitzung,
            partial(
                build_extract_pdf,
                eine_sitzung,
                internal=True,
                umwandler=partial(html_to_pdfa, titel=name, zeitpunkt=lauf.zeitpunkt),
            ),
        )


_PERSONEN: Final[tuple[Spalte, ...]] = (
    _KENNUNG,
    ("Anrede", lambda p: p.form_of_address),
    ("Titel", lambda p: p.title),
    ("Vorname", lambda p: p.given_name),
    ("Nachname", lambda p: p.family_name),
    ("E-Mail", lambda p: p.email),
    ("Telefon", lambda p: p.get_phone_decrypted()),
    ("Anschrift", lambda p: p.get_address_decrypted()),
    ("Aktiv", lambda p: p.is_active),
    ("Von", lambda p: p.start_date),
    ("Bis", lambda p: p.end_date),
)
_GREMIEN: Final[tuple[Spalte, ...]] = (
    _KENNUNG,
    ("Name", lambda g: g.name),
    ("Kurzname", lambda g: g.short_name),
    ("Art", lambda g: g.get_organization_type_display()),
    ("Aktiv", lambda g: g.is_active),
    ("Von", lambda g: g.start_date),
    ("Bis", lambda g: g.end_date),
)
_MITGLIEDSCHAFTEN: Final[tuple[Spalte, ...]] = (
    _KENNUNG,
    ("Person", lambda m: _person(m.person)),
    ("Gremium", lambda m: _name(m.organization)),
    ("Funktion", lambda m: m.get_role_display()),
    ("Stimmrecht", lambda m: m.has_voting_rights),
    ("Vertritt", lambda m: _person(m.substitute_for)),
    ("Von", lambda m: m.start_date),
    ("Bis", lambda m: m.end_date),
)
_SITZUNGEN: Final[tuple[Spalte, ...]] = (
    _KENNUNG,
    ("Name", lambda s: s.name),
    ("Gremium", lambda s: _name(s.organization)),
    ("Beginn", lambda s: s.start),
    ("Ende", lambda s: s.end),
    ("Ort", lambda s: s.location),
    ("Raum", lambda s: s.room),
    ("Status", lambda s: s.get_meeting_state_display()),
    ("Abgesagt", lambda s: s.is_cancelled),
    ("Sichtbarkeit", oeffentlichkeit),
    ("Eingeladen am", lambda s: s.invitation_sent_at),
)
_TAGESORDNUNG: Final[tuple[Spalte, ...]] = (
    _KENNUNG,
    ("Sitzung", lambda t: _name(t.meeting)),
    ("Beginn der Sitzung", lambda t: t.meeting.start),
    ("Nummer", lambda t: t.number),
    ("Betreff", lambda t: t.name),
    ("Sichtbarkeit", oeffentlichkeit),
    ("Vorlage", lambda t: t.paper.display_reference if t.paper else ""),
    ("Abgesetzt", lambda t: t.is_withdrawn),
    ("Ergebnis", lambda t: t.get_vote_result_display()),
    ("Ja", lambda t: t.votes_yes),
    ("Nein", lambda t: t.votes_no),
    ("Enthaltungen", lambda t: t.votes_abstain),
    ("Beschlussnummer", lambda t: t.resolution_number),
    ("Beschlusstext", _beschlusstext),
)
_VORLAGEN: Final[tuple[Spalte, ...]] = (
    _KENNUNG,
    ("Nummer", lambda v: v.display_reference),
    ("Betreff", lambda v: v.name),
    ("Art", lambda v: _name(v.kind) or v.get_paper_type_display()),
    ("Status", lambda v: v.get_status_display()),
    ("Datum", lambda v: v.date),
    ("Sichtbarkeit", oeffentlichkeit),
    ("Federführend", lambda v: _name(v.lead_department)),
)
_ANWESENHEIT: Final[tuple[Spalte, ...]] = (
    _KENNUNG,
    ("Sitzung", lambda a: _name(a.meeting)),
    ("Beginn der Sitzung", lambda a: a.meeting.start),
    ("Person", lambda a: _person(a.person)),
    ("Status", lambda a: a.get_status_display()),
    ("Teilnahme", lambda a: a.get_participation_mode_display()),
    ("Gekommen", lambda a: a.arrival_time),
    ("Gegangen", lambda a: a.departure_time),
)
_BENUTZER: Final[tuple[Spalte, ...]] = (
    _KENNUNG,
    ("Name", lambda b: b.user.get_full_name()),
    ("E-Mail", lambda b: b.user.email),
    ("Rollen", lambda b: [rolle.name for rolle in b.roles.all()]),
    ("Ämter", lambda b: [amt.name for amt in b.departments.all()]),
    ("Aktiv", lambda b: b.is_active),
    ("Seit", lambda b: b.joined_at),
    ("Zuletzt genutzt", lambda b: b.last_access),
)


@beitrag(
    MANDANT,
    "tabellen",
    "Tabellen",
    "Personen, Gremien, Sitzungen, Tagesordnungen, Vorlagen, Anwesenheit und Benutzer als CSV, etwa für Excel.",
)
def tabellen(lauf: Lauf, ordner: str) -> Iterator[bytes]:
    mandant = lauf.mandant
    for name, abfrage, spalten in (
        ("personen", SessionPerson.objects.filter(tenant=mandant).select_related("tenant"), _PERSONEN),
        ("gremien", SessionOrganization.objects.filter(tenant=mandant), _GREMIEN),
        (
            "mitgliedschaften",
            SessionOrganizationMembership.objects.filter(organization__tenant=mandant)
            .select_related("person", "organization", "substitute_for")
            .order_by("organization_id", "start_date", "pk"),
            _MITGLIEDSCHAFTEN,
        ),
        (
            "sitzungen",
            SessionMeeting.objects.filter(tenant=mandant).select_related("organization").order_by("start", "pk"),
            _SITZUNGEN,
        ),
        (
            "tagesordnungen",
            SessionAgendaItem.objects.filter(meeting__tenant=mandant)
            .select_related("meeting__tenant", "paper")
            .order_by("meeting__start", "meeting_id", "order", "number", "pk"),
            _TAGESORDNUNG,
        ),
        (
            "vorlagen",
            SessionPaper.objects.filter(tenant=mandant)
            .select_related("kind", "lead_department")
            .order_by("date", "pk"),
            _VORLAGEN,
        ),
        (
            "anwesenheit",
            SessionAttendance.objects.filter(meeting__tenant=mandant)
            .select_related("meeting", "person")
            .order_by("meeting__start", "meeting_id", "pk"),
            _ANWESENHEIT,
        ),
        (
            "benutzer",
            SessionUser.objects.filter(tenant=mandant).select_related("user").prefetch_related("roles", "departments"),
            _BENUTZER,
        ),
    ):
        yield from tabelle(lauf, f"{ordner}/{name}.csv", abfrage, spalten)
