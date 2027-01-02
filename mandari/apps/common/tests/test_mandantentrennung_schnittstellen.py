# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Mandantentrennung in den Schnittstellen (Issue #1883): Kein Zugang einer Organisation erreicht Daten einer anderen.

Zwei gleiche Welten A und B, je eine Fraktion mit ihrer Verwaltung, mit Daten in jedem Bereich und je Schnittstelle dem
Zugang, den sie verlangt (Anmeldung im Namen einer Person, Dienstkonto, API-Token, Gerätepasswort). Für jede Route:

- Gegenprobe: Der Zugang von B erreicht die Route mit den Objekten von B (sonst prüfte der Fall nichts).
- Der Zugang von A unter der eigenen Organisation mit dem Objekt von B: 404, wie bei einer unbekannten Kennung.
- Der Zugang von A unter der Organisation von B: 401, 403 oder 404. Der Kurzname einer Organisation ist kein Geheimnis,
  deshalb darf die Schnittstelle dort sagen, dass die Anmeldung nicht passt.
- Listen von A nennen nichts aus B. Keine Antwort an A enthält eine Kennung aus B, die nicht schon in der Adresse stand.

Eine neue Route der Schnittstellen ohne Fall in ``FAELLE`` und ohne Begründung in ``AUSNAHMEN`` lässt
``test_jede_route_hat_einen_fall`` scheitern. Die Oberfläche prüft ``scripts/smoke_mandantentrennung.py``, siehe
``docs/MANDANTENTRENNUNG.md``.
"""

from __future__ import annotations

import base64
import json
import re
import uuid
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from datetime import timedelta
from typing import Any, Final, cast

import pytest
from django.core.cache import cache
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import Client
from django.urls import URLPattern, URLResolver, get_resolver
from django.utils import timezone

from apps.accounts.oidc import bindings, catalog
from apps.accounts.oidc.models import OAuthApplication
from apps.accounts.tests import oidc_hilfen as h
from apps.accounts.tests.test_login_2fa import enable_2fa
from apps.common.tests import factories
from apps.session.ablage import akten
from apps.session.ablage import einstellungen as ablage_einstellungen
from apps.session.models import (
    SessionAgendaItem,
    SessionAPIToken,
    SessionApplication,
    SessionFile,
    SessionInvitationDispatch,
    SessionInvitationRecipient,
    SessionMeeting,
    SessionOrganization,
    SessionOrganizationMembership,
    SessionPaper,
    SessionPerson,
    SessionRole,
    SessionSubmissionUpload,
    SessionTenant,
    SessionUser,
)
from apps.session.protokolldienst import einstellungen as protokolldienst_einstellungen
from apps.session.services import file_version_service
from apps.work.faction.models import CalendarFeedToken, FactionMeeting
from apps.work.motions.models import Motion
from apps.work.motions.ris_submission import connect_with_token
from apps.work.tasks.models import Task
from apps.work.termine import caldav_zugang
from apps.work.termine.models import KalenderGeraet, Termin
from insight_core.models import OParlBody, OParlPaper, OParlSource

pytestmark = pytest.mark.django_db

RECHTE_WORK: Final = [
    "tasks.view",
    "motions.view",
    "motions.submit_to_ris",
    "faction.view_public",
    "meetings.view",
    "meetings.prepare",
    "members.view",
    "calendar.create",
]
RECHTE_SESSION: Final = [
    "view_meetings",
    "view_non_public_meetings",
    "view_papers",
    "view_non_public_papers",
    "view_applications",
    "access_api",
]
WORK: Final = "api/mandari/v1/work/<organisation>/"
SESSION: Final = "api/v1/session/<tenant_slug>/"
ABLAGE: Final = "api/mandari/v1/ablage/<tenant_slug>/"
PROTOKOLL: Final = "api/mandari/v1/protokolldienst/<tenant_slug>/"
OPARL: Final = "session/<slug:tenant_slug>/api/oparl/"
EINREICHUNG: Final = f"{OPARL}body/kommparl/"
NOE: Final = f"{OPARL}nichtoeffentlich/"
CALDAV: Final = "caldav/<uuid:mitglied>/"

UUID: Final = re.compile(r"[0-9a-f]{8}-?[0-9a-f]{4}-?[0-9a-f]{4}-?[0-9a-f]{4}-?[0-9a-f]{12}")


class Welt:
    """Eine Fraktion (Work) und ihre Verwaltung (Session) mit je einem Objekt jeder Art und allen Zugängen."""

    def __init__(self, kuerzel: str) -> None:
        self.kuerzel = kuerzel
        self._zugaenge: dict[str, dict[str, str]] = {}
        jetzt = timezone.now()
        # Verwaltung
        self.tenant = SessionTenant.objects.create(name=f"Stadt {kuerzel}", slug=f"stadt-{kuerzel}")
        SessionTenant.objects.filter(pk=self.tenant.pk).update(oparl_public_since=jetzt)
        self.tenant.refresh_from_db()
        gremium = SessionOrganization.objects.create(tenant=self.tenant, name=f"Rat {kuerzel}")
        self.sitzung = SessionMeeting.objects.create(
            tenant=self.tenant,
            name=f"Ratssitzung {kuerzel}",
            organization=gremium,
            start=jetzt + timedelta(days=14),
            is_public=True,
            meeting_state="scheduled",
        )
        self.top = SessionAgendaItem.objects.create(meeting=self.sitzung, number="1", name="Haushalt", order=1)
        self.noe_sitzung = SessionMeeting.objects.create(
            tenant=self.tenant,
            name=f"Vergabeausschuss {kuerzel}",
            organization=gremium,
            start=jetzt + timedelta(days=15),
            is_public=False,
            meeting_state="scheduled",
        )
        self.vorlage = SessionPaper.objects.create(
            tenant=self.tenant, name=f"Radweg {kuerzel}", reference="V/1", is_public=True, status="approved"
        )
        self.noe_vorlage = SessionPaper.objects.create(
            tenant=self.tenant, name=f"Grundstück {kuerzel}", reference="V/2", is_public=False, status="approved"
        )
        self.anlage = SessionFile(tenant=self.tenant, name="plan.pdf", mime_type="application/pdf", is_public=True)
        self.anlage.paper = self.vorlage
        file_version_service.attach_upload(
            self.anlage, SimpleUploadedFile("plan.pdf", b"%PDF-1.4 PLAN", content_type="application/pdf"), user=None
        )
        # Fraktion
        self.org = cast(Any, factories).OrganizationFactory(name=f"Fraktion {kuerzel}", slug=f"fraktion-{kuerzel}")
        quelle = OParlSource.objects.create(name=f"Quelle {kuerzel}", url=f"https://{kuerzel}.example.org/system")
        body = OParlBody.objects.create(
            source=quelle, external_id=f"https://{kuerzel}.example.org/body", name=f"Stadt {kuerzel}"
        )
        self.org.body = body
        self.org.save(update_fields=["body"])
        self.org.bodies.add(body)
        self.ris_vorlage = OParlPaper.objects.create(
            body=body, external_id=f"https://{kuerzel}.example.org/paper/1", name=f"Vorlage {kuerzel}"
        )
        rolle = cast(Any, factories).RoleFactory(organization=self.org, permissions=RECHTE_WORK)
        self.konto = cast(Any, factories).UserFactory(email=f"person@{kuerzel}.example.org", first_name="Erika")
        self.konto.email_verified = True
        self.konto.save()
        enable_2fa(self.konto)
        self.mitglied = cast(Any, factories).MembershipFactory(organization=self.org, user=self.konto, roles=[rolle])
        zugang = SessionUser.objects.create(user=self.konto, tenant=self.tenant)
        zugang.roles.add(
            SessionRole.objects.create(
                tenant=self.tenant, name="Alle Leserechte", **{f"can_{recht}": True for recht in RECHTE_SESSION}
            )
        )
        self.aufgabe = Task.objects.create(organization=self.org, title="Antrag lesen", created_by=self.mitglied)
        self.antrag = Motion.objects.create(
            organization=self.org, title="Mehr Bänke", author=self.mitglied, visibility="organization"
        )
        self.fraktionssitzung = FactionMeeting.objects.create(
            organization=self.org,
            title="Fraktionssitzung",
            start=jetzt + timedelta(days=3),
            created_by=self.mitglied,
            status="planned",
        )
        self.termin = Termin.objects.create(
            organization=self.org,
            title=f"Infostand {kuerzel}",
            start=jetzt + timedelta(days=3),
            end=jetzt + timedelta(days=3, hours=1),
            created_by=self.mitglied,
        )
        kalender = CalendarFeedToken(user=self.konto)
        self.kalenderzugang = kalender.issue_token()
        kalender.save()
        # Zwischen Fraktion und Verwaltung
        token, self.einreichungszugang = SessionAPIToken.create_token(
            self.tenant, f"Fraktion {kuerzel}", can_submit_applications=True
        )
        SessionAPIToken.objects.filter(pk=token.pk).update(can_read_meetings=True, can_read_papers=True)
        connect_with_token(self.org, self.einreichungszugang, self.mitglied)
        self.einreichung = SessionApplication.objects.create(
            tenant=self.tenant,
            title="Sichere Schulwege",
            justification="Weil.",
            resolution_proposal="Bauen.",
            submitting_organization=self.org,
            submitted_by_user=self.konto,
            status=SessionApplication.ANSWERED,
        )
        antwort = SessionFile(tenant=self.tenant, name="antwort.txt", mime_type="text/plain", is_public=False)
        antwort.application = self.einreichung
        file_version_service.attach_upload(
            antwort, SimpleUploadedFile("antwort.txt", b"Antwort", content_type="text/plain"), user=None
        )
        SessionApplication.objects.filter(pk=self.einreichung.pk).update(answer_file=antwort)
        self.datei = SessionSubmissionUpload.objects.create(
            tenant=self.tenant,
            user=self.konto,
            name="lageplan.pdf",
            mime_type="application/pdf",
            size=4,
            sha256="0" * 64,
            file=SimpleUploadedFile("lageplan.pdf", b"%PDF"),
            expires_at=jetzt + timedelta(days=1),
        )
        person = SessionPerson.objects.create(
            tenant=self.tenant, given_name="Erika", family_name="Muster", email=self.konto.email
        )
        SessionOrganizationMembership.objects.create(organization=gremium, person=person, role="member")
        versand = SessionInvitationDispatch.objects.create(meeting=self.sitzung, subject="Ladung")
        SessionInvitationRecipient.objects.create(
            dispatch=versand, person=person, name="Erika Muster", email=person.email, status="sent", sent_at=jetzt
        )
        # Dienste der Verwaltung
        ablage_einstellungen.speichern(self.tenant, {"ziel": "abholen"})
        self.akte = akten.anlegen_fuer(self.vorlage)
        protokolldienst_einstellungen.speichern(
            self.tenant, enabled=True, base_url="https://protokoll.example.org", api_key="mvk_x"
        )

    def zugang(self, art: str) -> dict[str, str]:
        """Kopfzeilen für die Schnittstelle ``art`` (einmal je Welt ausgestellt); ``anmeldung`` ist das Cookie."""
        if art == "anmeldung":
            return {}
        if art not in self._zugaenge:
            self._zugaenge[art] = {"Authorization": self._ausstellen(art)}
        return self._zugaenge[art]

    def _ausstellen(self, art: str) -> str:
        if art == "geraet":
            geraet = KalenderGeraet(membership=self.mitglied)
            cast(Any, geraet).set_name_encrypted("iPhone")
            geraet.save()
            paar = f"{self.konto.email}:{caldav_zugang.passwort(geraet)}"
            return "Basic " + base64.b64encode(paar.encode()).decode()
        if art == "api-token":
            return f"Bearer {self.einreichungszugang}"
        if art in DIENSTE:
            app = OAuthApplication(
                name=f"Dienst {art} {self.kuerzel}",
                client_type=OAuthApplication.CLIENT_CONFIDENTIAL,
                authorization_grant_type=OAuthApplication.GRANT_CLIENT_CREDENTIALS,
                algorithm=OAuthApplication.NO_ALGORITHM,
                allowed_scopes=[art],
                binding=bindings.compose(bindings.TENANT, str(self.tenant.pk)),
                client_secret="s" * 40,
            )
            app.save()
            return f"Bearer {h.access_token(app, None, scope=art)}"
        app = h.anwendung(name=f"App {art} {self.kuerzel}", scopes=[catalog.OPENID, art])[0]
        return f"Bearer {h.access_token(app, self.konto, scope=art)}"

    def kennungen(self) -> set[str]:
        """Alles, woran eine Antwort Daten dieser Welt verriete (ohne die Kommune: Der Kurzname ist kein Geheimnis)."""
        objekte = (
            self.sitzung,
            self.top,
            self.noe_sitzung,
            self.vorlage,
            self.noe_vorlage,
            self.anlage,
            self.ris_vorlage,
            self.mitglied,
            self.aufgabe,
            self.antrag,
            self.fraktionssitzung,
            self.termin,
            self.einreichung,
            self.datei,
            self.akte,
        )
        return {objekt.pk.hex for objekt in objekte}


#: Schnittstellen, die nur Dienstkonten eines Mandanten nutzen (Scope als Art des Zugangs)
DIENSTE: Final = frozenset({catalog.ABLAGE_LESEN, catalog.NIEDERSCHRIFT_VORSCHLAGEN, catalog.SITZUNGSEREIGNISSE_LESEN})

Wert = Callable[[Welt], Any]


@dataclass(frozen=True)
class Fall:
    """
    Ein Aufruf einer Route: ``objekte`` nennt zu jedem Objektparameter das Objekt einer Welt. ``erreicht``: Status der
    Gegenprobe (B unter B). Wo sie nicht 200 ist, nennt der Fall eine Antwort, die erst nach der Prüfung des Zugangs und
    des Objekts kommt (409: Stand erlaubt es nicht, 415 und 422: Inhalt passt nicht). Nennt der Inhalt selbst Objekte,
    baut ihn eine Funktion aus der Welt, deren Objekte er nennen soll.
    """

    muster: str
    zugang: str
    objekte: dict[str, Wert] | None = None
    werte: dict[str, str] | None = None
    methode: str = "GET"
    inhalt: dict[str, Any] | Wert | None = None
    erreicht: tuple[int, ...] = (200,)
    #: Status für den Zugang von A unter der Organisation von B
    fremd: tuple[int, ...] = (401, 403, 404)
    #: Öffentliche Ausgabe: Unter der Adresse von B darf jede Person die Objekte von B lesen
    oeffentlich: bool = False
    #: Dieses Objekt nennt die Antwort der Gegenprobe; eine leere Liste bewiese nichts
    zeigt: str = ""
    #: Diese Objekte von B sind öffentlich, A darf sie unter der Adresse von B sehen
    offen: tuple[str, ...] = ()

    @property
    def nennt_objekt(self) -> bool:
        return bool(self.objekte) or callable(self.inhalt)

    def adresse(self, unter: Welt, mit: Welt) -> str:
        werte = {
            "organisation": unter.org.slug,
            "tenant_slug": unter.tenant.slug,
            "mitglied": str(unter.mitglied.pk),
            "token": unter.kalenderzugang,
            **(self.werte or {}),
            **{name: str(wert(mit)) for name, wert in (self.objekte or {}).items()},
        }
        return "/" + re.sub(r"<(?:\w+:)?(\w+)>", lambda treffer: werte[treffer.group(1)], self.muster)


def _pk(name: str) -> Wert:
    return lambda welt: getattr(welt, name).pk


ANTRAG: Final = {
    "title": "Radweg",
    "justification": "Weil.",
    "resolution_proposal": "Bauen.",
    "submitter_name": "Erika Muster",
    "submitter_email": "erika@example.org",
}


def _vorschlag(welt: Welt, top: Welt | None = None) -> dict[str, Any]:
    """Vorschlag des Protokolldienstes für die Sitzung einer Welt, auf Wunsch zusätzlich mit dem TOP einer anderen."""
    tops = [welt.top] if top is None else [welt.top, top.top]
    return {
        "meeting": str(welt.sitzung.pk),
        "source_document": str(uuid.uuid4()),
        "revision": 1,
        "items": [{"agenda_item": str(eintrag.pk), "draft_text": "Der Rat berät."} for eintrag in tops],
    }


FAELLE: Final[list[Fall]] = [
    # Work im Namen einer Person
    Fall("api/mandari/v1/work/", catalog.WORK_LESEN),
    Fall(f"{WORK}aufgaben/", catalog.WORK_LESEN, zeigt="aufgabe"),
    Fall(f"{WORK}aufgaben/<aufgabe>/", catalog.WORK_LESEN, {"aufgabe": _pk("aufgabe")}),
    Fall(f"{WORK}antraege/", catalog.WORK_LESEN, zeigt="antrag"),
    Fall(f"{WORK}antraege/<antrag>/", catalog.WORK_LESEN, {"antrag": _pk("antrag")}),
    Fall(f"{WORK}fraktionssitzungen/", catalog.WORK_LESEN, zeigt="fraktionssitzung"),
    Fall(f"{WORK}fraktionssitzungen/<sitzung>/", catalog.WORK_LESEN, {"sitzung": _pk("fraktionssitzung")}),
    Fall(f"{WORK}mitglieder/", catalog.WORK_LESEN, zeigt="mitglied"),
    Fall(f"{WORK}termine/", catalog.WORK_LESEN, zeigt="termin"),
    Fall(f"{WORK}termine/<termin>/", catalog.WORK_LESEN, {"termin": _pk("termin")}),
    Fall(f"{WORK}vorlagen/<vorlage>/beratungsverlauf/", catalog.WORK_LESEN, {"vorlage": _pk("ris_vorlage")}),
    # Session-Schnittstelle v1 mit API-Token des Mandanten, die Listen mit Anmeldung in Session. Sitzungen und Vorlagen
    # stehen auch ohne Anmeldung offen: Unter der Adresse von B sieht A die öffentlichen, nicht die nichtöffentlichen
    Fall(f"{SESSION}meetings/", "anmeldung", zeigt="noe_sitzung", offen=("sitzung",), fremd=(200,)),
    Fall(f"{SESSION}papers/", "anmeldung", zeigt="noe_vorlage", offen=("vorlage",), fremd=(200,)),
    Fall(f"{SESSION}applications/", "anmeldung", zeigt="einreichung"),
    Fall(f"{SESSION}applications/submit/", "api-token", methode="POST", inhalt=ANTRAG, erreicht=(200, 201)),
    Fall(f"{SESSION}applications/<application_id>/feedback/", "api-token", {"application_id": _pk("einreichung")}),
    Fall(f"{SESSION}applications/<application_id>/answer/", "api-token", {"application_id": _pk("einreichung")}),
    # Ablage und Protokolldienst mit Dienstkonto
    Fall(ABLAGE, catalog.ABLAGE_LESEN),
    Fall(f"{ABLAGE}akten/", catalog.ABLAGE_LESEN, zeigt="akte"),
    Fall(f"{ABLAGE}akten/<akte_id>/", catalog.ABLAGE_LESEN, {"akte_id": _pk("akte")}),
    Fall(f"{ABLAGE}akten/<akte_id>/dokumente/", catalog.ABLAGE_LESEN, {"akte_id": _pk("akte")}),
    Fall(f"{ABLAGE}dokumente/<dokument_id>/", catalog.ABLAGE_LESEN, {"dokument_id": _pk("anlage")}),
    Fall(f"{ABLAGE}dokumente/<dokument_id>/inhalt/", catalog.ABLAGE_LESEN, {"dokument_id": _pk("anlage")}),
    Fall(f"{ABLAGE}aenderungen/", catalog.ABLAGE_LESEN),
    Fall(PROTOKOLL, catalog.NIEDERSCHRIFT_VORSCHLAGEN),
    Fall(f"{PROTOKOLL}ereignisse/", catalog.SITZUNGSEREIGNISSE_LESEN),
    Fall(
        f"{PROTOKOLL}niederschrift/vorschlaege/",
        catalog.NIEDERSCHRIFT_VORSCHLAGEN,
        methode="POST",
        inhalt=_vorschlag,
        erreicht=(201,),
    ),
    # Öffentliche Ausgabe je Mandant
    Fall(f"{OPARL}<str:kind>/<uuid:pk>/", "api-token", {"pk": _pk("vorlage")}, {"kind": "paper"}, oeffentlich=True),
    Fall(f"{OPARL}file/<uuid:pk>/download/", "api-token", {"pk": _pk("anlage")}, oeffentlich=True),
    # Profil Einreichung im Namen einer Person: Einreichen darf jede Person bei jeder Kommune, sie sieht nur Eigenes
    Fall(f"{EINREICHUNG}submissions/", catalog.EINREICHUNG_SCHREIBEN, fremd=(200,), zeigt="einreichung"),
    Fall(f"{EINREICHUNG}submissions/<uuid:pk>/", catalog.EINREICHUNG_SCHREIBEN, {"pk": _pk("einreichung")}),
    Fall(f"{EINREICHUNG}submissions/<uuid:pk>/answer/", catalog.EINREICHUNG_SCHREIBEN, {"pk": _pk("einreichung")}),
    Fall(
        f"{EINREICHUNG}submissions/<uuid:pk>/withdraw/",
        catalog.EINREICHUNG_SCHREIBEN,
        {"pk": _pk("einreichung")},
        methode="POST",
        inhalt={},
        erreicht=(409,),
    ),
    Fall(f"{EINREICHUNG}submission-rules/", catalog.EINREICHUNG_SCHREIBEN, fremd=(200,)),
    Fall(
        f"{EINREICHUNG}uploads/",
        catalog.EINREICHUNG_SCHREIBEN,
        methode="POST",
        inhalt={},
        erreicht=(415, 422),
        fremd=(401, 403, 404, 415, 422),
    ),
    Fall(f"{EINREICHUNG}uploads/<uuid:pk>/", catalog.EINREICHUNG_SCHREIBEN, {"pk": _pk("datei")}),
    Fall(
        f"{OPARL}meeting/<uuid:pk>/kommparl/attendance/",
        catalog.EINREICHUNG_SCHREIBEN,
        {"pk": _pk("sitzung")},
        methode="POST",
        inhalt={"response": "attending"},
    ),
    Fall(
        f"{OPARL}meeting/<uuid:pk>/kommparl/invitation-receipt/",
        catalog.EINREICHUNG_SCHREIBEN,
        {"pk": _pk("sitzung")},
        methode="POST",
        inhalt={},
    ),
    # Profil Nichtöffentliches im Namen einer Person
    Fall(NOE, catalog.RATSDATEN_NICHTOEFFENTLICH),
    Fall(f"{NOE}bodies/", catalog.RATSDATEN_NICHTOEFFENTLICH),
    Fall(f"{NOE}body/", catalog.RATSDATEN_NICHTOEFFENTLICH),
    Fall(f"{NOE}<str:segment>/", catalog.RATSDATEN_NICHTOEFFENTLICH, werte={"segment": "papers"}, zeigt="noe_vorlage"),
    Fall(
        f"{NOE}<str:kind>/<uuid:pk>/",
        catalog.RATSDATEN_NICHTOEFFENTLICH,
        {"pk": _pk("vorlage")},
        {"kind": "paper"},
    ),
    Fall(f"{NOE}file/<uuid:pk>/download/", catalog.RATSDATEN_NICHTOEFFENTLICH, {"pk": _pk("anlage")}),
    # Kalender-Abgleich mit Gerätepasswort
    Fall("caldav/", "geraet", methode="PROPFIND", erreicht=(207,)),
    Fall(CALDAV, "geraet", methode="PROPFIND", erreicht=(207,)),
    Fall(f"{CALDAV}termine/", "geraet", methode="PROPFIND", erreicht=(207,)),
    Fall(f"{CALDAV}termine/<str:datei>", "geraet", {"datei": lambda welt: f"{welt.termin.pk}.ics"}),
    # Persönlicher Kalender: Die Adresse mit dem Token ist der Zugang, sie zeigt nur Termine des eigenen Kontos
    Fall("kalender/feed/<slug:token>.ics", "anmeldung", zeigt="fraktionssitzung"),
]

_OEFFENTLICH = "gibt nur Öffentliches aus, für alle gleich und ohne Anmeldung"
_BESCHREIBUNG = "beschreibt die Schnittstelle, enthält keine Daten"
_BEFEHLE = "prüft scripts/smoke_mandantentrennung_befehle.py mit allen Befehlen"
#: Routen ohne Fall, mit Begründung (Muster als Anfang der Route)
AUSNAHMEN: Final[dict[str, str]] = {
    "api/mandari/v1/fraktionen/": "Freigabe einer Fraktion für alle: Wer die Adresse kennt, darf lesen (#1591)",
    f"{SESSION}": _OEFFENTLICH,
    f"{EINREICHUNG}changes/": _OEFFENTLICH,
    f"{EINREICHUNG}snapshot/": _OEFFENTLICH,
    ".well-known/caldav": "leitet nur zum Kalender-Abgleich weiter",
    "api/v1/session/openapi.json": _BESCHREIBUNG,
    "api/v1/session/docs": _BESCHREIBUNG,
    "api/v1/session/": _BESCHREIBUNG,
    "api/mandari/v1/ablage/openapi.json": _BESCHREIBUNG,
    "api/mandari/v1/ablage/docs": _BESCHREIBUNG,
    "api/mandari/v1/ablage/": _BESCHREIBUNG,
    "api/mandari/v1/protokolldienst/openapi.json": _BESCHREIBUNG,
    "api/mandari/v1/protokolldienst/docs": _BESCHREIBUNG,
    "api/mandari/v1/protokolldienst/": _BESCHREIBUNG,
    "api/mandari/v1/<slug:area>/<slug:tenant>/befehle/<str:name>/v<int:version>": _BEFEHLE,
}


@pytest.fixture(autouse=True)
def _umgebung() -> Iterator[None]:
    cache.clear()
    with h.eingeschaltet(
        OPARL_NONPUBLIC_ENABLED=True, OPARL_API_RATE_LIMIT=0, OIDC_TOKEN_RATE_LIMIT=0, SESSION_EVENTS="aktiv"
    ):
        yield
    cache.clear()


@pytest.fixture
def a() -> Welt:
    return Welt("a")


@pytest.fixture
def b() -> Welt:
    return Welt("b")


def _aufruf(fall: Fall, als: Welt, unter: Welt, mit: Welt) -> tuple[int, str, str]:
    adresse = fall.adresse(unter, mit)
    kopf = als.zugang(fall.zugang) | {"Idempotency-Key": uuid.uuid4().hex}
    daten = fall.inhalt(mit) if callable(fall.inhalt) else fall.inhalt
    inhalt = b"" if daten is None else json.dumps(daten).encode()
    client = Client()
    if fall.zugang == "anmeldung":
        client.force_login(als.konto)
    antwort = client.generic(fall.methode, adresse, inhalt, content_type="application/json", headers=kopf)
    roh = b"".join(cast(Any, antwort).streaming_content) if antwort.streaming else antwort.content
    return antwort.status_code, roh.decode("utf-8", "replace"), adresse


def _genannt(text: str) -> set[str]:
    return {treffer.replace("-", "") for treffer in UUID.findall(text)}


def _verraten(text: str, adresse: str, welt: Welt, offen: tuple[str, ...] = ()) -> set[str]:
    bekannt = _genannt(adresse) | {getattr(welt, name).pk.hex for name in offen}
    return _genannt(text) & (welt.kennungen() - bekannt)


def _name(fall: Fall) -> str:
    return f"{fall.methode} {fall.muster}"


@pytest.mark.parametrize("fall", FAELLE, ids=_name)
def test_zugang_von_a_erreicht_nichts_von_b(fall: Fall, a: Welt, b: Welt) -> None:
    status, text, adresse = _aufruf(fall, als=b, unter=b, mit=b)
    assert status in fall.erreicht, f"Gegenprobe {adresse}: {status} {text[:300]}"
    if fall.zeigt:
        assert getattr(b, fall.zeigt).pk.hex in _genannt(text), f"Gegenprobe {adresse} nennt {fall.zeigt} nicht"

    # Unter der eigenen Organisation: mit einem Objekt von B wie unbekannt, eine Liste ohne Einträge aus B
    status, text, adresse = _aufruf(fall, als=a, unter=a, mit=b)
    assert status in ((404,) if fall.nennt_objekt else fall.erreicht), f"{adresse}: {status} {text[:300]}"
    assert not _verraten(text, adresse, b), adresse

    if fall.oeffentlich or not re.search(r"<(\w+:)?(organisation|tenant_slug|mitglied)>", fall.muster):
        return
    # Unter der Organisation von B
    status, text, adresse = _aufruf(fall, als=a, unter=b, mit=b)
    assert status in fall.fremd, f"{adresse}: {status} {text[:300]}"
    assert not _verraten(text, adresse, b, fall.offen), adresse


def test_protokolldienst_ordnet_keinen_top_eines_anderen_mandanten_zu(a: Welt, b: Welt) -> None:
    """Ein TOP von B in einem sonst gültigen Vorschlag für die Sitzung von A bleibt ohne Zuordnung."""
    fall = Fall(
        f"{PROTOKOLL}niederschrift/vorschlaege/",
        catalog.NIEDERSCHRIFT_VORSCHLAGEN,
        methode="POST",
        inhalt=lambda welt: _vorschlag(welt, top=b),
    )
    status, text, adresse = _aufruf(fall, als=a, unter=a, mit=a)
    assert status == 201, f"{adresse}: {status} {text[:300]}"
    quittung = json.loads(text)
    assert (quittung["accepted"], quittung["unassigned"]) == (1, [1])
    assert not _verraten(text, adresse, b)


def _routen() -> set[str]:
    gefunden: set[str] = set()

    def gehen(resolver: URLResolver, praefix: str) -> None:
        for muster in resolver.url_patterns:
            text = praefix + str(muster.pattern)
            if isinstance(muster, URLResolver):
                gehen(muster, text)
            elif isinstance(muster, URLPattern):
                gefunden.add(text)

    gehen(get_resolver(), "")
    return gefunden


def test_jede_route_hat_einen_fall() -> None:
    """Neue Route der Schnittstellen: Fall ergänzen, oder mit Begründung in ``AUSNAHMEN``."""
    bereiche = ("api/mandari/v1/", "api/v1/session/", EINREICHUNG, NOE, "caldav/", "kalender/", ".well-known/caldav")
    routen = {r for r in _routen() if r.startswith(bereiche) or (r.startswith(OPARL) and "<uuid:pk>" in r)}
    assert len(routen) > 50
    faelle = {fall.muster for fall in FAELLE}

    def ausgenommen(route: str) -> bool:
        return route in AUSNAHMEN or route.startswith("api/mandari/v1/fraktionen/")

    fehlen = sorted(r for r in routen - faelle if not ausgenommen(r))
    assert not fehlen, "Routen ohne Fall in FAELLE und ohne Begründung in AUSNAHMEN: " + ", ".join(fehlen)
    ueberfluessig = sorted((faelle | set(AUSNAHMEN)) - _routen() - {"api/mandari/v1/fraktionen/"})
    assert not ueberfluessig, "Diese Routen gibt es nicht mehr: " + ", ".join(ueberfluessig)
