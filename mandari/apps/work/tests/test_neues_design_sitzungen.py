# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Sitzungen, Fraktionssitzungen und Recherche-Reste (Issue #951, Teilpaket 2): Meine Sitzungen, Kalender, Ladungen der
Verwaltung, Sitzungsdetail, Fraktionssitzungen, Änderungshistorie, Nichtöffentliche Unterlage einlesen und übernehmen,
Beschlüsse (mit Detailseite) und Dokumente der Recherche. Geprüft wird:

- Rechte: welche Rolle welche Seite sieht.
- Bausteine statt Handarbeit: Kopfband, keine Kästen, keine Farbchips; der Kalender ohne Inline-Skript und -CSS.
"""

from __future__ import annotations

import io
from dataclasses import dataclass, field
from datetime import date, timedelta
from html.parser import HTMLParser
from pathlib import Path
from typing import Any
from urllib.parse import urlencode

import pytest
from django.conf import settings
from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse
from django.utils import timezone

from apps.common.tests.factories import MembershipFactory, UserFactory
from apps.session.models import (
    SessionAgendaItem,
    SessionAPIToken,
    SessionMeeting,
    SessionOrganization,
    SessionOrganizationMembership,
    SessionPerson,
    SessionTenant,
)
from apps.session.services import invitation_service
from apps.tenants.models import Membership, Organization
from apps.work.faction.models import FactionAuditLog, FactionMeeting
from apps.work.meetings.models import MeetingPreparation
from apps.work.motions.models import Motion
from apps.work.motions.ris_submission import connect_with_token
from insight_core.models import (
    OParlAgendaItem,
    OParlBody,
    OParlConsultation,
    OParlFile,
    OParlMeeting,
    OParlOrganization,
    OParlPaper,
    OParlSource,
)

pytestmark = pytest.mark.django_db

RIS = "https://ris.teil2.example/oparl"
EMAIL_RAT = "rita.rat@example.org"
VORLAGEN = Path(settings.BASE_DIR) / "templates"

# ---------------------------------------------------------------------------
# Was eine Seite anbietet
# ---------------------------------------------------------------------------


def _inhalt(html: str) -> str:
    """Nur der Inhalt der Seite: ``<main …>…</main>``."""
    anfang = html.index("<main")
    return html[anfang : html.index("</main>", anfang)]


class _Skripte(HTMLParser):
    """Zählt Skripte ohne ``src`` (Inline-Skripte) in einer Vorlage."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.inline = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag == "script" and not dict(attrs).get("src"):
            self.inline += 1


def _inline_skripte(vorlage: str) -> int:
    leser = _Skripte()
    leser.feed(vorlage)
    leser.close()
    return leser.inline


# ---------------------------------------------------------------------------
# Bestand
# ---------------------------------------------------------------------------


def _kennung(art: str, nummer: Any) -> str:
    return f"{RIS}/{art}/{nummer}"


@dataclass
class Welt:
    org: Organization
    rollen: dict[str, Membership]
    body: OParlBody
    sitzung: OParlMeeting
    fraktionssitzung: FactionMeeting
    tenant: SessionTenant
    beschluss: SessionAgendaItem
    nicht_oeffentlich: SessionAgendaItem
    extra: dict[str, Any] = field(default_factory=dict)


def _ris(org: Organization) -> tuple[OParlBody, dict[str, OParlOrganization], OParlMeeting]:
    """Kommune mit drei Gremien, Sitzungen in den nächsten Wochen und einer Sitzung mit Tagesordnung und Vorlagen."""
    source = OParlSource.objects.create(name="Teil-2-RIS", url=f"{RIS}/system")
    body = OParlBody.objects.create(external_id=_kennung("bodies", 1), source=source, name="Musterstadt")
    org.body = body
    org.save(update_fields=["body"])
    gremien = {
        name: OParlOrganization.objects.create(
            external_id=_kennung("org", name), body=body, name=name, classification="Ausschuss"
        )
        for name in ("Rat", "Hauptausschuss", "Bauausschuss")
    }
    jetzt = timezone.now()
    sitzung = None
    for tage, name in enumerate(("Rat", "Hauptausschuss", "Bauausschuss", "Hauptausschuss"), start=2):
        neu = OParlMeeting.objects.create(
            external_id=_kennung("meetings", tage),
            body=body,
            name=f"Sitzung {name}",
            start=jetzt + timedelta(days=tage),
            location_name="Rathaus, Saal 2",
            location_address="Markt 1, 12345 Musterstadt",
        )
        neu.organizations.add(gremien[name])
        sitzung = sitzung or neu
    assert sitzung is not None
    vorlage = OParlPaper.objects.create(
        external_id=_kennung("papers", 1), body=body, name="Radwegekonzept", reference="V/2026/1", date=date.today()
    )
    for nummer, (name, oeffentlich) in enumerate((("Radwege", True), ("Grundstück", False)), start=1):
        top = OParlAgendaItem.objects.create(
            external_id=_kennung("items", nummer),
            meeting=sitzung,
            number=str(nummer),
            order=nummer,
            name=name,
            public=oeffentlich,
            result="beschlossen" if nummer == 1 else "",
        )
        if oeffentlich:
            OParlConsultation.objects.create(
                external_id=_kennung("consultations", nummer),
                body=body,
                paper=vorlage,
                paper_external_id=vorlage.external_id,
                meeting_external_id=sitzung.external_id,
                agenda_item_external_id=top.external_id,
            )
    # Dokumente der Recherche: mehr als eine Seite (30 je Seite)
    OParlFile.objects.bulk_create(
        [
            OParlFile(
                external_id=_kennung("files", n),
                body=body,
                paper=vorlage,
                name=f"Anlage {n}",
                access_url=f"https://ris.teil2.example/datei-{n}.pdf",
                mime_type="application/pdf",
                size=2048,
                file_date=date.today() - timedelta(days=n),
            )
            for n in range(31)
        ]
    )
    return body, gremien, sitzung


def _beschluesse(body: OParlBody, sitzung: OParlMeeting) -> tuple[SessionTenant, SessionAgendaItem, SessionAgendaItem]:
    """Verwaltung der Kommune mit mehr als einer Seite öffentlicher Beschlüsse (50 je Seite) und einem nichtöffentlichen."""
    tenant = SessionTenant.objects.create(name="Stadt Musterstadt", slug="musterstadt-teil2", oparl_body=body)
    rat = SessionOrganization.objects.create(tenant=tenant, name="Rat", organization_type="council")
    ratssitzung = SessionMeeting.objects.create(
        tenant=tenant,
        organization=rat,
        name="Ratssitzung",
        start=timezone.now() - timedelta(days=30),
        is_public=True,
        oparl_meeting=sitzung,
    )
    heute = timezone.localdate()
    staende = ("open", "in_progress", "done", "deferred")
    SessionAgendaItem.objects.bulk_create(
        [
            SessionAgendaItem(
                meeting=ratssitzung,
                number=str(n),
                order=n,
                name=f"Beschluss {n}",
                resolution_text=f"Der Rat beschließt Punkt {n}.\nZweiter Absatz.",
                resolution_number=f"B/2026/{n:04d}",
                vote_result="rejected" if n % 7 == 0 else "approved",
                implementation_status=staende[n % 4],
                implementation_recipient="Bauamt",
                implementation_deadline=heute - timedelta(days=3) if n % 5 == 0 else heute + timedelta(days=30),
                implementation_note=f"Vermerk {n}",
                implementation_updated_at=timezone.now(),
            )
            for n in range(1, 53)
        ]
    )
    beschluss = SessionAgendaItem.objects.get(meeting=ratssitzung, number="1")
    nicht_oeffentlich = SessionAgendaItem.objects.create(
        meeting=ratssitzung, number="99", order=99, name="Personalsache", vote_result="approved", is_public=False
    )
    return tenant, beschluss, nicht_oeffentlich


def _fraktion(org: Organization, vorsitz: Membership) -> FactionMeeting:
    """Mehr als eine Seite anstehender Fraktionssitzungen (15 je Seite) und der Änderungshistorie (50 je Seite)."""
    jetzt = timezone.now()
    erste = None
    for n in range(16):
        sitzung = FactionMeeting.objects.create(
            organization=org,
            title=f"Fraktionssitzung {n + 1}",
            start=jetzt + timedelta(days=n + 1),
            status="planned",
            location="Fraktionsbüro",
            created_by=vorsitz,
        )
        erste = erste or sitzung
    assert erste is not None
    for n in range(51):
        FactionAuditLog.objects.create(
            organization=org,
            membership=vorsitz,
            actor_label="Vera Vorsitz",
            action=("create", "update", "delete", "generated")[n % 4],
            model_name="FactionMeeting",
            object_id=erste.pk,
            object_repr=f"Fraktionssitzung {n}",
            meeting_id_ref=erste.pk,
            changes={"title": {"alt": "Alt", "neu": "Neu"}} if n % 4 == 1 else {},
        )
    return erste


def _ladungen(org: Organization, rat: Membership, sitzung_name: str = "Sitzung des Hauptausschusses") -> None:
    """Verbindung zur Verwaltung, das Konto ``rat`` ist einer Person zugeordnet und hat eine offene Ladung."""
    tenant = SessionTenant.objects.create(name="Verwaltung Musterstadt", slug="verwaltung-teil2")
    gremium = SessionOrganization.objects.create(tenant=tenant, name="Hauptausschuss")
    person = SessionPerson.objects.create(tenant=tenant, given_name="Rita", family_name="Rat", email=EMAIL_RAT)
    SessionOrganizationMembership.objects.create(organization=gremium, person=person, role="member")
    sitzung = SessionMeeting.objects.create(
        tenant=tenant,
        name=sitzung_name,
        organization=gremium,
        start=timezone.now() + timedelta(days=10),
        meeting_state="scheduled",
        location="Rathaus",
        room="Saal 1",
    )
    rat.user.email_verified = True
    rat.user.save(update_fields=["email_verified"])
    _token, roh = SessionAPIToken.create_token(tenant, org.name, can_submit_applications=True)
    connect_with_token(org, roh, rat)
    invitation_service.send_invitations(sitzung, sent_by=None)


@pytest.fixture(autouse=True)
def _medien(settings: Any, tmp_path: Any) -> None:
    settings.MEDIA_ROOT = tmp_path


@pytest.fixture
def welt(org: Organization, make_member: Any) -> Welt:
    vorsitz = make_member(org, [], email="vera.vorsitz@example.org", is_admin=True)
    vorsitz.is_sworn_in = True
    vorsitz.save(update_fields=["is_sworn_in"])
    leser = make_member(
        org,
        ["meetings.view", "faction.view_public", "ris.view", "dashboard.view", "motions.view"],
        email="lea.leser@example.org",
    )
    ohne = make_member(org, [], email="otto.ohne@example.org")
    konto = UserFactory(email="gabi.gast@example.org")  # type: ignore[no-untyped-call]
    gast = MembershipFactory(user=konto, organization=org, is_guest=True)  # type: ignore[no-untyped-call]
    rat = make_member(org, ["meetings.view", "dashboard.view"], email=EMAIL_RAT)
    body, gremien, sitzung = _ris(org)
    vorsitz.followed_organizations.add(gremien["Hauptausschuss"])
    MeetingPreparation.objects.create(organization=org, meeting=sitzung, is_prepared=True, prepared_at=timezone.now())
    tenant, beschluss, nicht_oeffentlich = _beschluesse(body, sitzung)
    fraktionssitzung = _fraktion(org, vorsitz)
    _ladungen(org, rat)
    rollen = {"vorsitz": vorsitz, "leser": leser, "ohne": ohne, "gast": gast, "rat": rat}
    return Welt(org, rollen, body, sitzung, fraktionssitzung, tenant, beschluss, nicht_oeffentlich)


def _text_pdf() -> bytes:
    """PDF mit Textebene und zwei nichtöffentlichen Punkten (wie test_nichtoeffentliche_unterlagen)."""
    from reportlab.lib.pagesizes import A4
    from reportlab.pdfgen import canvas

    puffer = io.BytesIO()
    leinwand = canvas.Canvas(puffer, pagesize=A4)
    for y, zeile in zip(
        range(780, 600, -24),
        ["Tagesordnung", "Nichtöffentlicher Teil", "N 1 Grundstücksangelegenheit", "N 2 Personalangelegenheit"],
        strict=False,
    ):
        leinwand.drawString(72, y, zeile)
    leinwand.showPage()
    leinwand.save()
    return puffer.getvalue()


def _unterlage(welt: Welt, client_for: Any) -> Motion:
    """Eingelesene nichtöffentliche Unterlage (Schritt 1) für die Seite „Übernehmen“."""
    vorsitz = welt.rollen["vorsitz"]
    adresse = reverse(
        "work:faction_internal_import",
        kwargs={"org_slug": welt.org.slug, "meeting_id": welt.fraktionssitzung.pk},
    )
    datei = SimpleUploadedFile("noe.pdf", _text_pdf(), content_type="application/pdf")
    assert client_for(vorsitz.user).post(adresse, {"datei": datei}).status_code == 200
    return Motion.objects.get(organization=welt.org)


# ---------------------------------------------------------------------------
# Seiten: Adresse, Anfrage, Vorlagen und begründete Ausnahmen
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Seite:
    name: str
    vorlage: str
    kwargs: tuple[tuple[str, str], ...] = ()
    anfrage: tuple[tuple[str, str], ...] = ()

    @property
    def schluessel(self) -> str:
        return f"{self.name}{'?' + urlencode(self.anfrage) if self.anfrage else ''}"


SEITEN = [
    Seite("work:meetings", "work/meetings/neu/sitzungen.html"),
    Seite(
        "work:meetings",
        "work/meetings/neu/sitzungen.html",
        anfrage=(("view", "all"), ("time", "all")),
    ),
    Seite("work:meetings_calendar", "work/meetings/neu/kalender.html"),
    Seite(
        "work:meeting_detail",
        "work/meetings/neu/sitzung.html",
        kwargs=(("meeting_id", "sitzung"),),
    ),
    Seite("work:session_invitations", "work/meetings/neu/ladungen.html"),
    Seite("work:faction", "work/faction/neu/sitzungen.html", anfrage=(("time", "upcoming"),)),
    Seite("work:faction_audit", "work/faction/neu/historie.html"),
    Seite(
        "work:faction_internal_import",
        "work/faction/neu/unterlage_einlesen.html",
        kwargs=(("meeting_id", "fraktionssitzung"),),
    ),
    Seite(
        "work:faction_internal_import_confirm",
        "work/faction/neu/unterlage_uebernehmen.html",
        kwargs=(("meeting_id", "fraktionssitzung"), ("motion_id", "unterlage")),
    ),
    Seite("work:ris_decisions", "work/ris/neu/beschluesse.html"),
    Seite("work:ris_files", "work/ris/neu/dokumente.html"),
]


#: Rollen, die eine Seite sehen; ohne Eintrag: Vorsitz, Leserecht und Ratsmitglied
ROLLEN_JE_SEITE: dict[str, set[str]] = {
    "work:faction": {"vorsitz", "leser"},
    "work:faction_audit": {"vorsitz"},
    "work:faction_internal_import": {"vorsitz"},
    "work:faction_internal_import_confirm": {"vorsitz"},
    "work:ris_decisions": {"vorsitz", "leser"},
    "work:ris_files": {"vorsitz", "leser"},
}


def _adresse(welt: Welt, seite: Seite) -> str:
    werte = {schluessel: getattr(welt, wert, None) or welt.extra[wert] for schluessel, wert in seite.kwargs}
    return reverse(seite.name, kwargs={"org_slug": welt.org.slug, **{k: v.pk for k, v in werte.items()}})


@pytest.mark.parametrize("seite", SEITEN, ids=[s.schluessel for s in SEITEN])
def test_seite_je_rolle(welt: Welt, client_for: Any, seite: Seite) -> None:
    """Wer die Seite sehen darf (Vorsitz mit allen Rechten, Leserecht, ohne Rechte, Gast, Ratsmitglied mit Ladung)."""
    if ("motion_id", "unterlage") in seite.kwargs:
        welt.extra["unterlage"] = _unterlage(welt, client_for)
    adresse = _adresse(welt, seite)
    offen = set()
    for rolle, mitglied in welt.rollen.items():
        antwort = client_for(mitglied.user).get(adresse, dict(seite.anfrage))
        if antwort.status_code == 200:
            offen.add(rolle)
            assert seite.vorlage in [t.name for t in antwort.templates], rolle
    assert offen == ROLLEN_JE_SEITE.get(seite.name, {"vorsitz", "leser", "rat"}), seite.schluessel


# ---------------------------------------------------------------------------
# Schalter und Rückweg
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# Inhalte der neuen Seiten
# ---------------------------------------------------------------------------


def _neu(welt: Welt, client_for: Any, rolle: str, name: str, anfrage: dict[str, str] | None = None, **kw: Any) -> str:
    antwort = client_for(welt.rollen[rolle].user).get(
        reverse(name, kwargs={"org_slug": welt.org.slug, **kw}), anfrage or {}
    )
    assert antwort.status_code == 200
    return str(antwort.content.decode())


def test_meine_sitzungen_satz_statt_hinweiskasten_und_vorbereitungsstand(welt: Welt, client_for: Any) -> None:
    html = _neu(welt, client_for, "vorsitz", "work:meetings")
    slug = welt.org.slug
    ausschuss = OParlMeeting.objects.get(external_id=_kennung("meetings", 3))

    assert "2 anstehende Sitzungen der Gremien, denen Sie folgen: Hauptausschuss." in html
    assert "Alle Gremien einbeziehen" in html and "Gremien wählen" in html
    assert 'data-testid="sitzungsliste"' in html
    # Vorbereiten mit meetings.prepare (Vorsitz), Ziel der Zeile ist das Sitzungsdetail der Vorbereitung
    assert reverse("work:meeting_prepare", kwargs={"org_slug": slug, "meeting_id": ausschuss.pk}) in html
    assert reverse("work:meeting_detail", kwargs={"org_slug": slug, "meeting_id": ausschuss.pk}) in html
    # Die Reiter „Für mich · Alle Gremien“ trägt der Rahmen; eigene Reiter „Meine Gremien“ gibt es nicht mehr
    assert 'aria-label="Sitzungen"' in html and "Meine Gremien" not in _inhalt(html)

    ohne_gremien = _neu(welt, client_for, "leser", "work:meetings")
    assert "Sie folgen noch keinen Gremien" in ohne_gremien
    assert "/prepare/" not in _inhalt(ohne_gremien)


def test_kalender_ohne_inline_skript_und_feste_farbe(welt: Welt, client_for: Any) -> None:
    html = _neu(welt, client_for, "leser", "work:meetings_calendar")
    ereignisse = reverse("work:meetings_calendar_events", kwargs={"org_slug": welt.org.slug})

    assert f'x-data="sitzungsKalender" data-ereignisse="{ereignisse}"' in html
    vorlage = (VORLAGEN / "work/meetings/neu/kalender.html").read_text(encoding="utf-8")
    assert "<style" not in vorlage and "#6366f1" not in vorlage
    assert _inline_skripte(vorlage) == 0


def test_kalender_zeigt_alle_arten_nach_recht_und_auswahl(welt: Welt, client_for: Any, make_member: Any) -> None:
    """Issue #1489: Sitzungen, Fraktionssitzungen, Fristen und Aufgaben in einem Kalender, je nach Recht und Auswahl."""
    from apps.work.tasks.models import Task

    org, vorsitz = welt.org, welt.rollen["vorsitz"]
    in_drei_tagen = timezone.localdate() + timedelta(days=3)
    dokument = Motion.objects.create(
        organization=org, author=vorsitz, title="Antrag Radweg", visibility="organization", due_date=in_drei_tagen
    )
    Motion.objects.create(
        organization=org,
        author=vorsitz,
        title="Erledigtes Dokument",
        visibility="organization",
        status="completed",
        due_date=in_drei_tagen,
    )
    aufgabe = Task.objects.create(
        organization=org, title="Stellungnahme", visibility="organization", created_by=vorsitz, due_date=in_drei_tagen
    )
    Task.objects.create(
        organization=org,
        title="Fertige Aufgabe",
        visibility="organization",
        created_by=vorsitz,
        status="done",
        due_date=in_drei_tagen,
    )
    adresse = reverse("work:meetings_calendar_events", kwargs={"org_slug": org.slug})
    jetzt = timezone.now()
    fenster = {"start": (jetzt - timedelta(days=45)).isoformat(), "end": (jetzt + timedelta(days=45)).isoformat()}
    client = client_for(vorsitz.user)

    alle = client.get(adresse, fenster).json()
    je_id = {eintrag["id"]: eintrag for eintrag in alle}
    # Der Vorsitz folgt dem Hauptausschuss: dessen Sitzungen sind eigene, die übrigen weitere Gremien (Issue #1548)
    assert {eintrag["extendedProps"]["art"] for eintrag in alle} == {
        "sitzung",
        "gremium",
        "fraktion",
        "dokument",
        "aufgabe",
    }
    assert {e["title"] for e in alle if e["extendedProps"]["art"] == "sitzung"} == {"Sitzung Hauptausschuss"}
    frist = je_id[f"dokument-{dokument.pk}"]
    assert frist["title"] == "Frist: Antrag Radweg" and frist["allDay"] is True
    assert frist["start"] == in_drei_tagen.isoformat() and frist["classNames"] == ["termin-dokument"]
    assert je_id[f"aufgabe-{aufgabe.pk}"]["url"].endswith(f"?open={aufgabe.pk}")
    assert f"fraktion-{welt.fraktionssitzung.pk}" in je_id
    # Abgeschlossenes hat keine Frist mehr
    assert not any("Erledigtes" in eintrag["title"] or "Fertige" in eintrag["title"] for eintrag in alle)

    # Auswahl über die Kästchen: nur die gewählten Arten, ohne Auswahl nichts
    nur = client.get(adresse, {**fenster, "arten": "fraktion,aufgabe"}).json()
    assert {eintrag["extendedProps"]["art"] for eintrag in nur} == {"fraktion", "aufgabe"}
    assert client.get(adresse, {**fenster, "arten": ""}).json() == []

    # Jede Art nur mit dem Recht ihres Bereichs, auch wenn die Adresse mehr verlangt; ohne eigene Gremien gehören alle
    # Sitzungen der Gremien zu einer Art
    nur_sitzungen = make_member(org, ["meetings.view"])
    verlangt = client_for(nur_sitzungen.user).get(adresse, {**fenster, "arten": "sitzung,fraktion,dokument,aufgabe"})
    assert {eintrag["extendedProps"]["art"] for eintrag in verlangt.json()} == {"sitzung"}

    # Ohne lesbares Zeitfenster kommt nichts
    assert client.get(adresse, {"start": "2026-11-01T00:00:00", "end": fenster["end"]}).json() == []
    assert client.get(adresse, {"start": "x", "end": "y"}).json() == []

    # Eine Sitzung über Mitternacht erscheint auch im Fenster des Folgetags
    nachts = FactionMeeting.objects.create(
        organization=org,
        meeting_type=welt.fraktionssitzung.meeting_type,
        title="Klausur bis in die Nacht",
        start=jetzt + timedelta(days=60, hours=-2),
        end=jetzt + timedelta(days=60, hours=2),
        created_by=vorsitz,
    )
    # Was das Fenster nur berührt, gehört nicht hinein: Ende genau zu seinem Beginn, Beginn genau an seinem Ende
    for titel, von, bis in (
        ("Endet am Rand", timedelta(days=59, hours=20), timedelta(days=60)),
        ("Beginnt am Rand", timedelta(days=61), timedelta(days=61, hours=2)),
    ):
        FactionMeeting.objects.create(
            organization=org,
            meeting_type=welt.fraktionssitzung.meeting_type,
            title=titel,
            start=jetzt + von,
            end=jetzt + bis,
            created_by=vorsitz,
        )
    folgetag = {
        "start": (jetzt + timedelta(days=60)).isoformat(),
        "end": (jetzt + timedelta(days=61)).isoformat(),
        "arten": "fraktion",
    }
    assert [eintrag["id"] for eintrag in client.get(adresse, folgetag).json()] == [f"fraktion-{nachts.pk}"]

    # Die Seite bietet je Art ein Kästchen an, auch bei nur einer Art (eine gemerkte Abwahl bleibt korrigierbar)
    html = _neu(welt, client_for, "vorsitz", "work:meetings_calendar")
    assert 'data-arten="sitzung,gremium,fraktion,termin,umfrage,dokument,aufgabe"' in html
    assert html.count('x-model="arten"') == 7
    eine_art = client_for(nur_sitzungen.user).get(reverse("work:meetings_calendar", kwargs={"org_slug": org.slug}))
    # Mit meetings.view allein: Sitzungen der Gremien und eigene Termine
    assert eine_art.content.decode().count('x-model="arten"') == 3


def test_sitzungsdetail_eine_hauptaktion_und_vorlagen_je_punkt(welt: Welt, client_for: Any) -> None:
    html = _neu(welt, client_for, "vorsitz", "work:meeting_detail", meeting_id=welt.sitzung.pk)
    slug = welt.org.slug

    assert html.count(reverse("work:meeting_prepare", kwargs={"org_slug": slug, "meeting_id": welt.sitzung.pk})) == 1
    vorlage = OParlPaper.objects.get(reference="V/2026/1")
    assert reverse("work:ris_paper_detail", kwargs={"org_slug": slug, "paper_id": vorlage.pk}) in html
    assert "Nichtöffentlich" in html and "Abgeschlossen am" in html
    assert "Markt 1, 12345 Musterstadt" in html


def test_fraktionssitzungen_hauptaktion_textlinks_und_weiteres(welt: Welt, client_for: Any) -> None:
    html = _neu(welt, client_for, "vorsitz", "work:faction")
    slug = welt.org.slug

    # Satz zur nächsten Sitzung statt der Zahlen (Muster, Issue #1071)
    assert "Die nächste interne Sitzung ist am " in html
    assert "$dispatch(&#x27;open-create-modal&#x27;)" in html or "$dispatch('open-create-modal')" in html
    assert 'x-show="showCreateModal"' in html and 'aria-labelledby="neue-sitzung-titel"' in html
    assert reverse("work:faction_audit", kwargs={"org_slug": slug}) in html
    liste, weiteres = html.index("Fraktionssitzung 1<"), html.index('data-testid="fraktion-weiteres"')
    assert liste < weiteres
    for feld in ("nachweis-von", "nachweis-bis", "sammel-von", "sammel-bis", "sammel-format"):
        assert f'for="{feld}"' in html and f'id="{feld}"' in html

    # Ohne Rechte zum Anlegen kein Dialog und keine Hauptaktion, ohne Historienrecht kein Link
    leser = _neu(welt, client_for, "leser", "work:faction")
    assert "open-create-modal')" not in _inhalt(leser).replace("&#x27;", "'")
    assert 'x-show="showCreateModal"' not in leser
    assert reverse("work:faction_audit", kwargs={"org_slug": slug}) not in leser


def test_historie_ohne_farbchips_mit_gesperrten_eintraegen(welt: Welt, client_for: Any, make_member: Any) -> None:
    FactionAuditLog.objects.create(
        organization=welt.org,
        action="update",
        model_name="FactionAgendaItem",
        object_id=welt.fraktionssitzung.pk,
        object_repr="Geheimer Punkt",
        is_internal=True,
        changes={"title": {"alt": "Geheim alt", "neu": "Geheim neu"}},
    )
    # Nicht vereidigt: nichtöffentliche Einträge nur als Platzhalter (Issue #64)
    welt.rollen["historie"] = make_member(
        welt.org, ["faction.view_public", "faction.view_audit"], email="h@example.org"
    )

    html = _neu(welt, client_for, "historie", "work:faction_audit")
    assert "Geheimer Punkt" not in html and "Geheim neu" not in html and "Gesperrte Information" in html
    assert "rounded-full text-[10px]" not in html and 'data-testid="historie"' in html
    anzahl = FactionAuditLog.objects.filter(organization=welt.org).count()
    assert "Vera Vorsitz" in html and f"{anzahl} Einträge, neueste zuerst" in html


def test_beschluesse_ampel_als_filter_im_satz_und_detailseite(welt: Welt, client_for: Any) -> None:
    html = _neu(welt, client_for, "leser", "work:ris_decisions")
    slug = welt.org.slug

    stand = html[html.index('data-testid="beschluss-stand"') :]
    stand = stand[: stand.index("</p>")]
    for ziel in ("?status=open", "?status=in_progress", "?overdue=1", "?status=done"):
        assert f'href="{ziel}"' in stand
    assert "52 Beschlüsse" in stand
    detail = reverse("work:ris_decision_detail", kwargs={"org_slug": slug, "item_id": welt.beschluss.pk})
    assert detail in html

    gefiltert = _neu(welt, client_for, "leser", "work:ris_decisions", {"status": "done"})
    assert 'aria-current="true"' in gefiltert

    seite = _neu(welt, client_for, "leser", "work:ris_decision_detail", item_id=welt.beschluss.pk)
    assert "Der Rat beschließt Punkt 1." in seite and "Zweiter Absatz." in seite and "Vermerk 1" in seite
    assert "B/2026/0001" in seite and "Bauamt" in seite
    # Brotkrumen: Recherche › Beschlüsse › Beschluss
    krumen = seite.split('aria-label="Brotkrumen"', 1)[1].split("</nav>", 1)[0]
    assert reverse("work:ris_decisions", kwargs={"org_slug": slug}) in krumen


def test_beschluss_detailseite_nur_oeffentlich_und_mit_leserecht(welt: Welt, client_for: Any) -> None:
    slug = welt.org.slug

    def status(rolle: str, item: SessionAgendaItem) -> int:
        adresse = reverse("work:ris_decision_detail", kwargs={"org_slug": slug, "item_id": item.pk})
        return int(client_for(welt.rollen[rolle].user).get(adresse).status_code)

    assert status("leser", welt.beschluss) == 200
    assert status("leser", welt.nicht_oeffentlich) == 404
    liste = reverse("work:ris_decisions", kwargs={"org_slug": slug})
    for rolle in ("ohne", "gast"):
        # Dieselbe Antwort wie die Liste der Beschlüsse (Rechte wie dort)
        assert status(rolle, welt.beschluss) == client_for(welt.rollen[rolle].user).get(liste).status_code

    fremd = SessionTenant.objects.create(name="Andere Stadt", slug="andere-stadt-teil2")
    gremium = SessionOrganization.objects.create(tenant=fremd, name="Rat", organization_type="council")
    sitzung = SessionMeeting.objects.create(
        tenant=fremd, organization=gremium, name="Fremd", start=timezone.now(), is_public=True
    )
    fremder = SessionAgendaItem.objects.create(meeting=sitzung, number="1", name="Fremd", vote_result="approved")
    assert status("leser", fremder) == 404


def test_dokumente_ansehen_per_tastatur_und_original(welt: Welt, client_for: Any) -> None:
    html = _neu(welt, client_for, "leser", "work:ris_files")

    assert "31 Dokumente aus Musterstadt" in html
    assert html.count('data-doc-url="/') == 30 and "Ansehen<span" in html
    assert 'href="https://ris.teil2.example/datei-0.pdf" target="_blank"' in html


def test_ladungen_ohne_karten_mit_rueckmeldung(welt: Welt, client_for: Any) -> None:
    html = _neu(welt, client_for, "rat", "work:session_invitations")

    assert "Sitzung des Hauptausschusses" in html and "Empfang nicht bestätigt" in html
    assert 'name="action" value="decline"' in html and 'name="substitute"' in html and 'value="1"' in html
    assert "Verwaltung Musterstadt: Empfang bestätigen und Teilnahme melden." in html
    ohne = _neu(welt, client_for, "leser", "work:session_invitations")
    assert "Keine Zuordnung zum Sitzungsdienst" in ohne


def test_unterlage_einlesen_mit_dateifeld_und_uebernehmen(welt: Welt, client_for: Any) -> None:
    slug, sitzung = welt.org.slug, welt.fraktionssitzung
    html = _neu(welt, client_for, "vorsitz", "work:faction_internal_import", meeting_id=sitzung.pk)
    assert 'type="file" name="datei"' in html and "oder hierher ziehen" in html

    unterlage = _unterlage(welt, client_for)
    seite = _neu(
        welt,
        client_for,
        "vorsitz",
        "work:faction_internal_import_confirm",
        meeting_id=sitzung.pk,
        motion_id=unterlage.pk,
    )
    assert "Grundstücksangelegenheit" in seite and "Als nichtöffentliche TOPs übernehmen" in seite
    assert reverse("work:document_editor", kwargs={"org_slug": slug, "motion_id": unterlage.pk}) in seite


NEUE_VORLAGEN = sorted({s.vorlage for s in SEITEN} | {"work/ris/neu/beschluss.html"})


@pytest.mark.parametrize("name", NEUE_VORLAGEN)
def test_neue_vorlagen_mit_bausteinen_statt_handarbeit(name: str) -> None:
    """Kopfband; keine Kartenkästen, keine Farbchips, keine Inline-Skripte oder -Stile."""
    text = (VORLAGEN / name).read_text(encoding="utf-8")
    assert "<c-rahmen.kopfband" in text
    for handarbeit in ("rounded-xl border", "rounded-full text-[10px]", "<style", "c-ui.card", "c-ui.badge"):
        assert handarbeit not in text, f"{name}: {handarbeit}"
    assert _inline_skripte(text) == 0, name


def test_gremienfilter_nennt_gremien_ungekuerzt(welt: Welt, client_for: Any) -> None:
    """Issue #1018: Bei 40 Zeichen abgeschnittene Namen ließen sich in der Auswahl nicht unterscheiden."""
    lang = "Ausschuss für Umwelt, Klimaschutz, Mobilität und Stadtentwicklung"
    OParlOrganization.objects.create(
        external_id=_kennung("org", "lang"), body=welt.body, name=lang, classification="Ausschuss"
    )
    html = _neu(welt, client_for, "vorsitz", "work:meetings", {"view": "all", "time": "all"})
    assert f"{lang}</option>" in html
