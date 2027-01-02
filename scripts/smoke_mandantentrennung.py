# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Mandantentrennung über alle Routen von Work und Session (Issue #1883).

    python scripts/smoke_mandantentrennung.py [--bericht DATEI] [--nur TEXT …]

Grundlage ist die Demo-Umgebung (``_trennung_aufbau``): Die Musterfraktion und die Stadtverwaltung Musterstadt sind
die Organisation B mit Daten in fast jedem Bereich. Dazu kommt eine leere Organisation A (Work und Session) mit einer
Administratorin, die alle Rechte hat und vereidigt ist. Fehlt B ein Objekt, baut der Lauf es selbst (``Bauer``).

Für jede Route mit Objektbezug (``<uuid:…>``) sucht der Lauf Objekte aus B, mit denen die Administratorin von B die Route
erreicht, lesend oder schreibend (Gegenprobe). Welches Modell ein Parameter meint, liest er an den Abfragen einer Anfrage
mit zufälligen Kennungen ab. Dann ruft die Administratorin von A dieselbe Route auf, einmal unter ihrer eigenen
Organisation und einmal unter der von B, lesend und schreibend:

- Die Antwort ist dieselbe wie mit zufälligen Kennungen, auch eine Absage: 403 statt 404 verriete, dass es das Objekt gibt.
- Keine Antwort enthält die Kennung eines Objekts aus B, weder im Inhalt noch in einer Weiterleitung.
- Keine Anweisung (INSERT, UPDATE, DELETE) nennt die Kennung eines Objekts aus B.
- Routen ohne Objektbezug ruft A ebenfalls auf: Listen, Suche und Übersichten zeigen keine Kennung aus B.

Jede Anfrage läuft in einer Transaktion, die danach zurückgerollt wird: Der Lauf verändert die Daten nicht.

Eine Route, die der Lauf nicht prüfen kann, lässt ihn scheitern, außer sie steht mit Begründung in ``AUSNAHMEN``. Wie man
eine neue Route prüfbar macht: ``docs/MANDANTENTRENNUNG.md``. Die Schnittstellen prüft
``apps/common/tests/test_mandantentrennung_schnittstellen.py``, ihre Befehle ``smoke_mandantentrennung_befehle.py``.
"""

from __future__ import annotations

import argparse
import itertools
import re
import sys
import time
import uuid
from collections import Counter, defaultdict
from collections.abc import Callable
from dataclasses import dataclass
from datetime import timedelta
from pathlib import Path
from typing import Any, cast

sys.path.insert(0, str(Path(__file__).resolve().parent))

parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
parser.add_argument("--bericht", help="Ergebnis je Route als Textdatei")
parser.add_argument("--nur", nargs="+", default=[], help="nur Routen, die einen dieser Texte enthalten")
ARGS = parser.parse_args()

from _trennung_aufbau import (  # noqa: E402 – nach den Argumenten: Der Import baut die Datenbank auf
    BEREICHE,
    GEMEINSAM,
    GEMEINSAME_MODELLE,
    PFADE,
    Membership,
    Motion,
    Organization,
    Seite,
    SessionPaper,
    SessionUser,
    User,
    admin_a,
    admin_b,
    bestand,
    gesuchte_modelle,
    mandant_a,
    mandant_b,
    org_b,
    tenant_b,
    zurueckgerollt,
    zusammengehoerig,
)
from apps.accounts import bestaetigung  # noqa: E402
from apps.session.models import (  # noqa: E402
    SessionAgendaItem,
    SessionAPIToken,
    SessionApplication,
    SessionAttendance,
    SessionEntschaedigungsangabe,
    SessionFile,
    SessionInvitationDispatch,
    SessionInvitationRecipient,
    SessionMeeting,
    SessionPerson,
    SessionProtocol,
    SessionProtocolCorrection,
    SessionTenantGroup,
    SessionTenantGroupMembership,
)
from apps.session.services import paper_version_service  # noqa: E402
from apps.work.faction import sitzung as faction_sitzung  # noqa: E402
from apps.work.faction.internal_documents import EDITABLE_MEETING_STATUSES  # noqa: E402
from apps.work.faction.models import FactionAgendaItem, FactionAgendaItemAttachment, FactionMeeting  # noqa: E402
from apps.work.meetings.models import AgendaSupplementaryDocument  # noqa: E402
from apps.work.motions.models import DocumentFolder, MotionApproval, MotionDocument, OrganizationShare  # noqa: E402
from apps.work.motions.ris_submission import connect_with_token  # noqa: E402
from apps.work.ris.selectors import DECIDED_RESULTS  # noqa: E402
from apps.work.suche import arten as suche_arten  # noqa: E402
from django.apps import apps  # noqa: E402
from django.core.files.base import ContentFile  # noqa: E402
from django.db import connection  # noqa: E402
from django.db.models import Model  # noqa: E402
from django.test import Client  # noqa: E402
from django.test.utils import CaptureQueriesContext  # noqa: E402
from django.urls import URLPattern, URLResolver, get_resolver  # noqa: E402
from django.utils import timezone  # noqa: E402

#: Tabellen, in die eine abgewiesene Anfrage schreiben darf (Protokolle der Abweisung selbst)
SCHREIBEN_ERLAUBT = re.compile(r"(audit|zugriff|access_?log|django_session|axes_)", re.IGNORECASE)

UUID_IM_TEXT = re.compile(r"[0-9a-f]{8}-?[0-9a-f]{4}-?[0-9a-f]{4}-?[0-9a-f]{4}-?[0-9a-f]{12}", re.IGNORECASE)
PARAMETER = re.compile(r"<(?:(\w+):)?(\w+)>")
# =============================================================================
# Routen
# =============================================================================
#: Parameter ohne Objekt (Aktion, Format, Teil einer Seite) mit gültigen Werten. Lesend zählt der erste, mit dem B die
#: Seite erreicht; schreibend sendet A jeden.
WERTE: dict[str, dict[str, list[str]]] = {
    "session": {
        "art": ["einladung"],
        "decision": ["confirm", "reject"],
        "entscheidung": ["uebernehmen", "verwerfen"],
        "fmt": ["pdf", "zip", "csv"],
        "format_schluessel": ["druck", "pdf", "docx"],
        # Die Verwaltung in „Meine Entschädigung“ (Issue #152): A ruft die von B auf und darf nichts daraus sehen
        "mandant": [tenant_b.slug],
        "number": ["1"],
    },
    "work": {
        "aktion": ["uebernehmen", "verwerfen", "kenntnis"],
        "anchor_type": ["doc", "oparl"],
        "bereich": ["beitraege"],
        "kennung": ["1"],
        "kind": ["dokument", "aufgabe"],
        "teil": ["anwesenheit", "tagesordnung"],
        "variant": ["oeffentlich", "intern"],
    },
}
#: Dasselbe für eine einzelne Route, wenn der Name anderswo etwas anderes meint (Schritt im Geschäftsgang)
_S = "session/<slug:tenant_slug>/"
WERTE_ROUTE: dict[str, dict[str, list[str]]] = {
    f"{_S}applications/<uuid:application_id>/workflow/<slug:action>/": {"action": ["answer"]},
    f"{_S}cosignatures/<uuid:cosign_id>/<slug:action>/": {"action": ["sign", "reject"]},
    f"{_S}device-grants/<uuid:grant_id>/<slug:action>/": {"action": ["approve", "pay", "cancel"]},
    f"{_S}devices/<uuid:device_id>/<slug:action>/": {"action": ["issue", "return", "defect", "repair", "retire"]},
    f"{_S}meetings/<uuid:meeting_id>/protocol/<str:action>/": {
        "action": ["submit", "approve", "reject", "publish", "unpublish"]
    },
    f"{_S}papers/<uuid:paper_id>/workflow/<str:action>/": {"action": ["submit", "approve", "reject"]},
    "work/<slug:org_slug>/website/<uuid:website_id>/bereich/<slug:bereich>/eintrag/<str:kennung>/<slug:aktion>/": {
        "aktion": ["publish"]
    },
}

#: Angaben, ohne die eine Ansicht abbricht, bevor sie das Objekt sucht (Formular, lesend in der Adresse; ``JSON`` als JSON)
_D = "work/<slug:org_slug>/documents/<uuid:motion_id>/"
INHALTE: dict[str, dict[str, str]] = {
    f"{_D}status/": {"status": "review"},
    f"{_D}meta/": {"action": "set_due_date", "due_date": "2030-01-31"},
    f"{_D}checklist/": {"action": "add", "title": "Punkt"},
    f"{_D}approvals/<uuid:approval_id>/decide/": {"decision": "approve"},
    f"{_S}allowances/year/<uuid:person_id>.pdf": {"year": str(timezone.localdate().year)},
    f"{_S}meetings/<uuid:meeting_id>/mappe/anfordern/": {"variant": "public"},
    f"{_S}papers/<uuid:paper_id>/dokument/speichern/": {"content_html": "<p>Text</p>"},
}
JSON = {f"{_S}papers/<uuid:paper_id>/dokument/speichern/"}

_TOKEN = "Zugang über das Token in der Adresse: Es gilt für genau eine Person und braucht keine Organisation"
_SCHNITTSTELLE = "Schnittstelle: apps/common/tests/test_mandantentrennung_schnittstellen.py"
#: Routen, die der Lauf nicht prüft, mit Begründung (Anfang der Route)
AUSNAHMEN: dict[str, str] = {
    "session/invite/": _TOKEN,
    "work/benachrichtigungen/abbestellen/": _TOKEN,
    "work/eingang/bestaetigen/": _TOKEN,
    "work/invitation/": _TOKEN,
    "work/umfrage/": _TOKEN,
    f"{_S}api/oparl/": _SCHNITTSTELLE,
    f"{_S}api/dcat/": "öffentliches Datenverzeichnis der Kommune, ohne Anmeldung und ohne Objekte",
    "work/<slug:org_slug>/support/kb/": "Hilfeseiten von mandari, für alle Organisationen dieselben",
}


@dataclass
class Route:
    bereich: str
    muster: str
    view: Any
    parameter: list[tuple[str, str]]

    @property
    def werte(self) -> dict[str, list[str]]:
        moeglich = WERTE[self.bereich] | WERTE_ROUTE.get(self.muster, {})
        return {name: moeglich[name] for _, name in self.parameter if name in moeglich}

    @property
    def wertsaetze(self) -> list[dict[str, str]]:
        """Alle Kombinationen der Parameter ohne Objekt; ohne solche Parameter eine leere."""
        return [dict(zip(self.werte, satz, strict=True)) for satz in itertools.product(*self.werte.values())]

    @property
    def objekt_parameter(self) -> list[str]:
        """Parameter, die ein Objekt nennen: Kennungen und was ``FESTE_OBJEKTE`` als Text einsetzt (Kürzel)."""
        fest = FESTE_OBJEKTE.get(self.muster, {})
        return [
            name
            for typ, name in self.parameter
            if name not in self.werte and (typ == "uuid" or name in fest or name == "template_id")
        ]

    @property
    def schreibend(self) -> list[str]:
        """Methoden für schreibende Anfragen, die die Ansicht kennt (POST, DELETE)."""
        klasse = getattr(self.view, "view_class", None)
        if klasse is None:
            return ["POST"]
        erlaubt = getattr(self.view, "view_initkwargs", {}).get("http_method_names") or klasse.http_method_names
        return [m for m in ("POST", "DELETE") if m.lower() in erlaubt and hasattr(klasse, m.lower())]

    def url(self, werte: dict[str, str]) -> str:
        return "/" + PARAMETER.sub(lambda m: werte[m.group(2)], self.muster)


def _routen() -> list[Route]:
    ergebnis = []

    def gehen(resolver: URLResolver, praefix: str) -> None:
        for muster in resolver.url_patterns:
            if isinstance(muster, URLResolver):
                gehen(muster, praefix + str(muster.pattern))
            elif isinstance(muster, URLPattern):
                text = praefix + str(muster.pattern)
                bereich = text.split("/")[0]
                if bereich in BEREICHE and "(?P" not in text and "^" not in text:
                    parameter = [(typ or "str", name) for typ, name in PARAMETER.findall(text)]
                    ergebnis.append(Route(bereich, text, muster.callback, parameter))

    gehen(get_resolver(), "")
    return ergebnis


def _offene_anwesenheit() -> SessionAttendance | None:
    """Anwesenheit in einer Sitzung, deren Niederschrift noch nicht genehmigt ist (sonst gesperrt)."""
    return (
        SessionAttendance.objects.filter(meeting__tenant=tenant_b)
        .exclude(meeting__protocol__status__in=("approved", "published"))
        .first()
    )


#: Was eine Ansicht über die Pflichtfelder hinaus erwartet, je Modell (für Objekte, die ``Seite`` baut)
VORGABEN: dict[str, Callable[[], dict[str, Any]]] = {
    "AgendaSupplementaryDocument": lambda: {
        "document_type": "file",
        "file": ContentFile(b"Anlage aus B", name="anlage.txt"),
        "agenda_item": apps.get_model("insight_core.OParlAgendaItem").objects.first(),
    },
    "FileAnnotation": lambda: {"oparl_file": apps.get_model("insight_core.OParlFile").objects.first()},
    "OrganizationLetterhead": lambda: {"pdf_file": ContentFile(b"%PDF-1.4 B", name="briefkopf.pdf")},
    "SessionAttendanceDisruption": lambda: {"attendance": _offene_anwesenheit()},
    "SessionMeetingPackage": lambda: {
        "status": "ready",
        "pdf_file": ContentFile(b"%PDF-1.4 B", name="mappe.pdf"),
        "zip_file": ContentFile(b"PK", name="mappe.zip"),
        "content_as_of": timezone.now(),
    },
    "TaskActivity": lambda: {"activity_type": "comment", "content": "Kommentar aus B"},
    "SessionDelegation": lambda: {
        "deputy": SessionUser.objects.filter(tenant=tenant_b).exclude(user=admin_b).first(),
        "end_date": timezone.localdate() + timedelta(days=7),
    },
}


#: Route → Objekte, die sich nicht aus den Fremdschlüsseln ergeben (geteiltes Dokument, Ladung an die eigene Person)
FESTE_OBJEKTE: dict[str, dict[str, str]] = {}
#: davon Routen mit gemeinsamen Daten: A darf sie sehen, die Antwort enthält aber nichts von B
FESTE_GEMEINSAM: set[str] = set()


def _besondere_objekte() -> None:
    """Objekte für Routen mit eigener Bedingung an den Zugang, die weder die Demo noch ``Bauer`` herstellt."""
    jetzt = timezone.now()
    # Leitstelle über mehrere Verwaltungen: gehört einer Gruppe, nicht einem Mandanten
    gruppe = SessionTenantGroup.objects.create(name="Leitstelle B", slug=f"leitstelle-{uuid.uuid4().hex}")
    gruppe.tenants.add(tenant_b)
    SessionTenantGroupMembership.objects.create(group=gruppe, user=admin_b)
    for ende in ("", "suche/"):
        FESTE_OBJEKTE[f"session/leitstelle/<slug:group_slug>/{ende}"] = {"group_slug": gruppe.slug}

    # Eine dritte Fraktion teilt ein Dokument mit B: A sieht es unter keiner Adresse
    org_c = Organization.objects.create(name="Prüffraktion C", slug="pruef-fraktion-c", body_id=org_b.body_id)
    konto_c = User.objects.create_user(email="admin-c@pruef.example.org")
    mitglied_c = Membership.objects.create(user=konto_c, organization=org_c)
    geteilt = Motion.objects.create(
        organization=org_c, title="Geteilt mit B", author=mitglied_c, visibility="organization"
    )
    OrganizationShare.objects.create(organization=org_c, motion=geteilt, recipient=org_b, created_by=mitglied_c)
    anhang = MotionDocument.objects.create(motion=geteilt, file=ContentFile(b"Anhang", name="a.txt"), filename="a.txt")
    pfad = "work/<slug:org_slug>/mit-uns-geteilt/dokumente/<uuid:motion_id>/"
    werte = {"motion_id": str(geteilt.pk)}
    FESTE_OBJEKTE[pfad] = FESTE_OBJEKTE[f"{pfad}export/"] = werte
    FESTE_OBJEKTE[f"{pfad}dateien/<uuid:document_id>/"] = werte | {"document_id": str(anhang.pk)}

    # Nichtöffentliche Unterlage, aus der eine Fraktionssitzung Tagesordnungspunkte übernimmt
    ordner = DocumentFolder.objects.filter(organization=org_b, sworn_in_only=True).first()
    if ordner is None:
        ordner = DocumentFolder.objects.create(organization=org_b, name="Nichtöffentliches", sworn_in_only=True)
    mitglied_b = Membership.objects.get(user=admin_b, organization=org_b)
    unterlage = Motion.objects.create(organization=org_b, title="Unterlage aus B", author=mitglied_b, folder=ordner)
    sitzung = FactionMeeting.objects.filter(
        organization=org_b, status__in=EDITABLE_MEETING_STATUSES, protocol_approved=False
    ).first()
    assert sitzung is not None, "Die Demo hat keine offene Fraktionssitzung"
    FESTE_OBJEKTE["work/<slug:org_slug>/faction/<uuid:meeting_id>/nichtoeffentlich/<uuid:motion_id>/"] = {
        "meeting_id": str(sitzung.pk),
        "motion_id": str(unterlage.pk),
    }

    # Ladung an die Person, die in Work angemeldet ist
    termin = SessionMeeting.objects.filter(tenant=tenant_b, start__gt=jetzt).order_by("start").first()
    assert termin is not None, "Die Demo hat keine künftige Sitzung"
    person = SessionPerson.objects.create(
        tenant=tenant_b, given_name="Berta", family_name="Prüfung", email=admin_b.email
    )
    _, token = SessionAPIToken.create_token(tenant_b, "Fraktion B", can_submit_applications=True)
    connect_with_token(org_b, token, mitglied_b)
    versand = SessionInvitationDispatch.objects.create(meeting=termin, subject="Ladung")
    ladung = SessionInvitationRecipient.objects.create(
        dispatch=versand, person=person, name="Berta Prüfung", email=person.email, status="sent", sent_at=jetzt
    )
    FESTE_OBJEKTE["work/<slug:org_slug>/meetings/ladungen/<uuid:recipient_id>/tagesordnung.pdf"] = {
        "recipient_id": str(ladung.pk)
    }
    # Dieselbe Ladung noch einmal als Brief (Serienbrief)
    SessionInvitationRecipient.objects.create(
        dispatch=versand, person=person, name="Berta Prüfung", channel="letter", status="letter_pending"
    )
    FESTE_OBJEKTE[f"{_S}meetings/<uuid:meeting_id>/invitation/serienbrief/<uuid:dispatch_id>/<str:fmt>/"] = {
        "meeting_id": str(termin.pk),
        "dispatch_id": str(versand.pk),
    }

    # Unterlage zu einem Tagesordnungspunkt der Fraktionssitzung, benannt mit ihrem Schlüssel
    punkt = FactionAgendaItem.objects.create(meeting=sitzung, number="99", title="Punkt aus B")
    FactionAgendaItemAttachment.objects.create(
        agenda_item=punkt, file=ContentFile(b"Unterlage aus B", name="u.txt"), filename="u.txt", uploaded_by=mitglied_b
    )
    pfad = "work/<slug:org_slug>/faction/<uuid:meeting_id>/sitzung/top/<uuid:item_id>/unterlage/<str:schluessel>/"
    FESTE_OBJEKTE[pfad] = {
        "meeting_id": str(sitzung.pk),
        "item_id": str(punkt.pk),
        "schluessel": faction_sitzung.unterlagen(punkt, mitglied_b)[0].schluessel,
    }

    SessionAttendance.objects.get_or_create(meeting=termin, person=person, defaults={"status": "invited"})
    FESTE_OBJEKTE[f"{_S}meetings/<uuid:meeting_id>/invitation/rueckmeldungen/<uuid:person_id>/"] = {
        "meeting_id": str(termin.pk),
        "person_id": str(person.pk),
    }

    # Selbst eingereichte Angabe zur Entschädigung mit Beleg (Issue #152); B ist mit der Person verknüpft
    person.account = admin_b
    person.save(update_fields=["account"])
    angabe = SessionEntschaedigungsangabe.objects.create(
        tenant=tenant_b,
        person=person,
        art="auslage",
        datum=timezone.localdate(),
        betrag=5,
        beschreibung="Kopien",
        beleg_name="beleg.pdf",
        beleg=ContentFile(b"%PDF-1.4", name="beleg.pdf"),
    )
    pfad = "session/mandat/<slug:mandant>/entschaedigung/angaben/<uuid:claim_id>/"
    for ende in ("beleg/", "zurueckziehen/"):
        FESTE_OBJEKTE[f"{pfad}{ende}"] = {"claim_id": str(angabe.pk)}

    # Beantragte Berichtigung einer Niederschrift
    niederschrift = SessionProtocol.objects.filter(meeting__tenant=tenant_b).order_by("pk").first()
    assert niederschrift is not None, "Die Demo hat keine Niederschrift"
    berichtigung = SessionProtocolCorrection.objects.create(protocol=niederschrift, target="general", is_public=True)
    FESTE_OBJEKTE[f"{_S}meetings/<uuid:meeting_id>/protocol/berichtigung/<uuid:correction_id>/<str:decision>/"] = {
        "meeting_id": str(niederschrift.meeting_id),
        "correction_id": str(berichtigung.pk),
    }

    # Hochgeladene Anlage zu einem Punkt der Ratssitzung
    anlage = AgendaSupplementaryDocument.objects.create(
        organization=org_b, added_by=mitglied_b, title="Anlage aus B", **VORGABEN["AgendaSupplementaryDocument"]()
    )
    FESTE_OBJEKTE["work/<slug:org_slug>/meetings/supplementary/<uuid:doc_id>/download/"] = {"doc_id": str(anlage.pk)}

    # Antrag, auf den die Verwaltung mit einem Dokument geantwortet hat, und eine Freigabe, um die B gebeten ist
    antrag = SessionApplication.objects.create(
        tenant=tenant_b, title="Antrag aus B", submitting_organization=org_b, status=SessionApplication.ANSWERED
    )
    antrag.answer_file = SessionFile.objects.create(
        tenant=tenant_b, application=antrag, name="Antwort", file=ContentFile(b"Antwort aus B", name="antwort.txt")
    )
    antrag.save()
    eingereicht = Motion.objects.create(
        organization=org_b, title="Eingereicht", author=mitglied_b, session_application=antrag
    )
    FESTE_OBJEKTE[f"{_D}verwaltung/antwort/"] = {"motion_id": str(eingereicht.pk)}
    freigabe = MotionApproval.objects.create(motion=eingereicht, approver=mitglied_b, approval_type="council")
    FESTE_OBJEKTE[f"{_D}approvals/<uuid:approval_id>/decide/"] = {
        "motion_id": str(eingereicht.pk),
        "approval_id": str(freigabe.pk),
    }
    INHALTE[f"{_D}approvals/request/"] = {"approval_type": "council", "approver": str(mitglied_b.pk)}

    # Dokument im Papierkorb, offene Registrierung und Gast in B
    papierkorb = Motion.objects.create(organization=org_b, title="Gelöscht", author=mitglied_b, status="deleted")
    for ende in ("restore/", "permanent-delete/"):
        FESTE_OBJEKTE[f"{_D}{ende}"] = {"motion_id": str(papierkorb.pk)}
    wartend, gast = (
        Membership.objects.create(
            user=User.objects.create_user(email=f"{name}@pruef.example.org"), organization=org_b, **angaben
        )
        for name, angaben in (
            ("wartend", {"is_active": False, "registration_requested_at": jetzt}),
            ("gast", {"is_guest": True}),
        )
    )
    pfad = "work/<slug:org_slug>/organization/members/"
    for ende in ("approve/", "reject/"):
        FESTE_OBJEKTE[f"{pfad}<uuid:membership_id>/{ende}"] = {"membership_id": str(wartend.pk)}
    FESTE_OBJEKTE[f"{pfad}<uuid:member_id>/resend-access/"] = {"member_id": str(gast.pk)}

    # Fassung der Vorlage mit Anlage (die Anlage hängt seit ``_trennung_aufbau`` an der ersten Vorlage)
    vorlage = SessionPaper.objects.filter(tenant=tenant_b, files__isnull=False).order_by("pk").first()
    assert vorlage is not None
    fassung = paper_version_service.snapshot(vorlage, trigger="manual")
    pfad = f"{_S}papers/<uuid:paper_id>/fassungen/<int:number>/"
    werte = {"paper_id": str(vorlage.pk), "number": str(fassung.number)}
    FESTE_OBJEKTE[pfad] = FESTE_OBJEKTE[f"{pfad}wiederherstellen/"] = werte
    eintrag = fassung.files.get()
    FESTE_OBJEKTE[f"{pfad}anlagen/<uuid:entry_id>/"] = werte | {"entry_id": str(eintrag.pk)}

    # Öffentlicher Beschluss einer Verwaltung: Ratsinformation für jede Fraktion im selben Rat, also auch für A
    beschluss = SessionAgendaItem.objects.filter(
        meeting__tenant=tenant_b, is_public=True, vote_result__in=DECIDED_RESULTS
    ).first()
    if beschluss is not None:
        pfad = "work/<slug:org_slug>/ris/decisions/<uuid:item_id>/"
        FESTE_OBJEKTE[pfad] = {"item_id": str(beschluss.pk)}
        FESTE_GEMEINSAM.add(pfad)


_besondere_objekte()
SEITE_B = Seite(mandant_b, admin_b, VORGABEN)


@dataclass
class Belegung:
    """Objekte und Werte, mit denen B eine Route erreicht."""

    methode: str
    werte: dict[str, str]
    #: Parameter mit gemeinsamen Daten (Ratsinformationen): A darf sie sehen, die Leerprobe behält sie
    gemeinsam: set[str]
    #: Hängt die Antwort vom Objekt ab? Sonst prüft die Route es nicht (Weiterleitung auf eine Liste)
    wirkt: bool


# =============================================================================
# Anfragen (je Anfrage eine zurückgerollte Transaktion)
# =============================================================================
@dataclass
class Antwort:
    status: int
    inhalt: str
    ziel: str
    abfragen: list[str]

    @property
    def schreibt(self) -> list[str]:
        return [sql for sql in self.abfragen if sql.lstrip().upper().startswith(("INSERT", "UPDATE", "DELETE"))]


def _client(user: User) -> Client:
    client = Client(raise_request_exception=False)
    client.force_login(user)
    # Frisch bestätigt: Sonst endet eine heikle Aktion (Rollen, Zugänge) an der Bestätigung, bevor sie das Objekt sucht
    sitzung = client.session
    sitzung[bestaetigung.SESSION_KEY] = int(time.time())
    sitzung.save()
    return client


CLIENTS: dict[int, Client] = {}


def _senden(
    client: Client, methode: str, url: str, inhalt: dict[str, str] | None = None, als_json: bool = False
) -> Antwort:
    # Django merkt sich höchstens 9000 Abfragen; ist das Protokoll voll (nach dem Aufbau), kämen hier keine neuen an
    connection.queries_log.clear()
    with CaptureQueriesContext(connection) as abfragen:
        if methode == "POST":
            art = {"content_type": "application/json"} if als_json else {}
            antwort = client.post(url, inhalt or {}, **art)
        else:
            antwort = client.delete(url) if methode == "DELETE" else client.get(url, inhalt or {})
    typ = antwort.get("Content-Type", "")
    inhalt = ""
    if "text" in typ or "json" in typ:
        # Dateien kommen als Strom (Anlagen), Seiten am Stück
        roh = b"".join(cast(Any, antwort).streaming_content) if antwort.streaming else antwort.content
        inhalt = roh.decode("utf-8", "replace")
    return Antwort(
        antwort.status_code, inhalt, antwort.get("Location", ""), [q["sql"] for q in abfragen.captured_queries]
    )


def anfrage(user: User, methode: str, route: Route, werte: dict[str, str]) -> Antwort:
    """Anfrage in einer Transaktion, die danach zurückgerollt wird: Der Lauf verändert die Daten nicht."""
    client = CLIENTS.get(user.pk)
    if client is None or "_auth_user_id" not in client.session:
        client = CLIENTS[user.pk] = _client(user)
    with zurueckgerollt():
        return _senden(client, methode, route.url(werte), INHALTE.get(route.muster), route.muster in JSON)


def anfrage_anonym(url: str) -> Antwort:
    """Ohne Anmeldung: Was jede Person sieht, ist für A kein Fund (Abo-Feeds, Bürgerportal)."""
    with zurueckgerollt():
        return _senden(Client(raise_request_exception=False), "GET", url)


#: Was sich zwischen zwei gleichen Anfragen ändert: Token, Nonce, Kennungen, Uhrzeiten
_RAUSCHEN = re.compile(r"[A-Za-z0-9_\-+/=]{20,}|\b\d{8}T\d{6}Z?\b|\b\d{1,2}:\d{2}(?::\d{2})?\b")


def _gleich(eins: Antwort, zwei: Antwort) -> bool:
    """Gleiche Antwort, abgesehen von Kennungen und Token: Das Objekt hat keine Wirkung auf die Antwort."""
    if eins.status == zwei.status == 404:
        # Nur die Fehlerseite der Entwicklung (DEBUG) nennt den Grund, die ausgelieferte (``handler404``) nicht
        return True
    return eins.status == zwei.status and _RAUSCHEN.sub("~", eins.inhalt) == _RAUSCHEN.sub("~", zwei.inhalt)


def kennungen_in(text: str, bereich: str, ausser: set[str]) -> set[str]:
    bekannt = BESTAND_B[bereich].kennungen
    return {
        f"{bekannt[t.lower()]} {t}"
        for t in UUID_IM_TEXT.findall(text)
        if t.lower() in bekannt and t.lower().replace("-", "") not in ausser
    }


# =============================================================================
# Prüfung
# =============================================================================
ROUTEN = [r for r in _routen() if not ARGS.nur or any(text in r.muster for text in ARGS.nur)]
print(f"=== Prüfung: {len(ROUTEN)} Routen in {', '.join(BEREICHE)} ===")

lecks: list[str] = []
existenz: list[str] = []
ungeprueft: list[str] = []
geprueft: list[str] = []
statistik: Counter[str] = Counter()
bericht: list[str] = []
fehler_500: list[str] = []
AUSNAHMEN_GENUTZT: set[str] = set()


def _ohne_pruefung(route: Route, grund: str) -> None:
    """Route bleibt ohne Prüfung: mit Begründung in ``AUSNAHMEN``, sonst ein Fehler."""
    for anfang in AUSNAHMEN:
        if route.muster.startswith(anfang):
            AUSNAHMEN_GENUTZT.add(anfang)
            statistik["ohne Prüfung, mit Begründung"] += 1
            bericht.append(f"{route.muster}\tausgenommen\t{AUSNAHMEN[anfang]}")
            return
    modelle = ", ".join(f"{name}: {modell.__name__}" for name, modell in GEFUNDEN.get(route.muster, {}).items())
    antworten = ", ".join(dict.fromkeys(VERLAUF.get(route.muster, [])))
    fehlt = [
        SEITE_B.fehler[m.__name__] for m in GEFUNDEN.get(route.muster, {}).values() if m.__name__ in SEITE_B.fehler
    ]
    ungeprueft.append(f"{route.muster}: {grund} ({'; '.join(filter(None, (modelle, antworten, *fehlt)))})")


def _gegenprobe(route: Route, methode: str) -> Belegung | None:
    """
    Objekte aus B, mit denen das Konto von B die Route erreicht. Welches Modell ein Parameter meint, liest der Lauf an
    den Abfragen einer Anfrage mit zufälligen Kennungen ab; eine Ansicht bricht bei der ersten unbekannten ab, deshalb
    schrittweise. Die Antwort muss sich von der mit zufälligen Kennungen unterscheiden, sonst ``wirkt=False``.
    """
    slug = {BEREICHE[route.bereich][0]: mandant_b[route.bereich].slug}
    zufall = {name: str(uuid.uuid4()) for name in route.objekt_parameter}
    ohne_wirkung: Belegung | None = None
    for satz in route.wertsaetze:
        leer = anfrage(admin_b, methode, route, {**satz, **zufall, **slug})
        VERLAUF[route.muster].append(f"{methode} {leer.status} (unbekannte Kennung)")
        if leer.status == 405:
            return None

        def probe(werte: dict[str, str], gemeinsam: set[str]) -> tuple[Antwort, Belegung | None]:
            nonlocal ohne_wirkung
            antwort = anfrage(admin_b, methode, route, {**werte, **slug})
            VERLAUF[route.muster].append(f"{methode} {antwort.status}")
            if antwort.status in (403, 404, 500):
                return antwort, None
            belegung = Belegung(methode, werte, gemeinsam, wirkt=not _gleich(antwort, leer))
            if not belegung.wirkt:
                ohne_wirkung = ohne_wirkung or belegung
                return antwort, None
            return antwort, belegung

        if route.muster in FESTE_OBJEKTE:
            fest = FESTE_OBJEKTE[route.muster]
            _, belegung = probe({**satz, **fest}, set(fest) if route.muster in FESTE_GEMEINSAM else set())
            if belegung is not None:
                return belegung
            continue

        modelle: dict[str, type[Model]] = {}
        antwort = leer
        if leer.status in (200, 204, 301, 302):
            # Die Ansicht antwortet, ohne ein Objekt zu suchen (frühere Adresse, Weiterleitung auf eine Liste)
            ohne_wirkung = ohne_wirkung or Belegung(methode, {**satz, **zufall}, set(), wirkt=False)
        for _ in route.objekt_parameter:
            offen = {wert.replace("-", ""): name for name, wert in zufall.items() if name not in modelle}
            neu = gesuchte_modelle(antwort.abfragen, offen)
            if not neu:
                break
            modelle |= neu
            GEFUNDEN[route.muster] = modelle
            for objekte in zusammengehoerig(SEITE_B, modelle):
                werte = {**satz, **zufall, **{name: str(objekt.pk) for name, objekt in objekte.items()}}
                gemeinsam = {name for name, objekt in objekte.items() if type(objekt) in GEMEINSAME_MODELLE}
                antwort, belegung = probe(werte, gemeinsam)
                if belegung is not None:
                    return belegung
                if gesuchte_modelle(antwort.abfragen, {w: n for w, n in offen.items() if n not in modelle}):
                    # Diese Objekte passen; weiter mit dem nächsten Parameter
                    break
    return ohne_wirkung


#: Route → Modelle ihrer Parameter, soweit abgelesen (für die Meldung)
GEFUNDEN: dict[str, dict[str, type[Model]]] = {}
#: Route → Antworten der Gegenprobe (für die Meldung)
VERLAUF: defaultdict[str, list[str]] = defaultdict(list)
BELEGUNGEN: list[tuple[Route, Belegung]] = []

for route in ROUTEN:
    slug_name = BEREICHE[route.bereich][0]
    if any(name not in {slug_name, *route.objekt_parameter, *route.werte} for _, name in route.parameter):
        _ohne_pruefung(route, "weitere Parameter")
    elif route.objekt_parameter:
        beste: Belegung | None = None
        for methode in ("GET", *route.schreibend):
            gefunden = _gegenprobe(route, methode)
            if gefunden is not None and (beste is None or gefunden.wirkt):
                beste = gefunden
            if beste is not None and beste.wirkt:
                break
        if beste is None:
            _ohne_pruefung(route, "keine Objekte aus B, mit denen B die Route erreicht")
        else:
            BELEGUNGEN.append((route, beste))
    else:
        BELEGUNGEN.append((route, Belegung("GET", {}, set(), wirkt=False)))

# Erst jetzt: Die Gegenprobe hat fehlende Objekte von B gebaut
BESTAND_B = {bereich: bestand(PFADE[bereich], mandant_b[bereich], GEMEINSAM[bereich]) for bereich in BEREICHE}
# Öffentliche Beschlüsse aus öffentlichen Sitzungen sind Ratsinformationen: Work zeigt und verlinkt sie jeder Fraktion
# im selben Rat (work/<org>/ris/decisions/). Nur diese Punkte gelten in Work nicht als Fund; alles andere der Sitzung
# (Entwürfe, nichtöffentliche Punkte, abgesetzte Punkte, Vermerke) bleibt gesperrt.
_beschluesse = SessionAgendaItem.objects.filter(
    is_public=True, meeting__is_public=True, is_withdrawn=False, vote_result__in=DECIDED_RESULTS
)
for _pk in _beschluesse.values_list("pk", flat=True):
    BESTAND_B["work"].kennungen.pop(str(_pk), None)
    BESTAND_B["work"].kennungen.pop(_pk.hex, None)

for route, belegung in BELEGUNGEN:
    slug_name = BEREICHE[route.bereich][0]
    if not route.objekt_parameter:
        # Liste, Suche, Übersicht: A sieht keine Kennung aus B
        for satz in route.wertsaetze:
            antwort = anfrage(admin_a, "GET", route, {**satz, slug_name: mandant_a[route.bereich].slug})
            funde = kennungen_in(antwort.inhalt + antwort.ziel, route.bereich, set())
            if funde:
                lecks.append(f"{route.muster}: GET zeigt {sorted(funde)[:3]}")
        geprueft.append(route.muster)
        statistik["ohne Objektbezug geprüft"] += 1
        bericht.append(f"{route.muster}\tohne Objekt\t{antwort.status}")
        continue

    zufall = {name: str(uuid.uuid4()) for name in route.objekt_parameter}
    slug_b = mandant_b[route.bereich].slug
    # Leerprobe von A: Objekte aus B durch Kennungen ersetzt, die es nicht gibt; gemeinsame Ratsdaten bleiben. Hängt die
    # Route nur an gemeinsamen Daten, zählt allein, ob die Antwort etwas von B enthält.
    leerwerte = {name: wert for name, wert in zufall.items() if name not in belegung.gemeinsam}
    nur_gemeinsam = set(route.objekt_parameter) <= belegung.gemeinsam
    # Kennungen, die A selbst mitschickt (in der Adresse, auch als Teil eines Schlüssels, oder als Angabe), sind kein Fund
    gesendet = [*belegung.werte.values(), *INHALTE.get(route.muster, {}).values()]
    eigene = {k.replace("-", "") for wert in gesendet for k in UUID_IM_TEXT.findall(wert)}
    for slug, wessen in ((mandant_a[route.bereich].slug, "A"), (slug_b, "B")):
        for m, satz in [("GET", {}), *itertools.product(route.schreibend, route.wertsaetze)]:
            # Lesend mit den Werten der Gegenprobe, schreibend mit jedem (Aktion)
            werte = {**belegung.werte, **satz, slug_name: slug}
            antwort = anfrage(admin_a, m, route, werte)
            leer = antwort if nur_gemeinsam else anfrage(admin_a, m, route, {**werte, **leerwerte})
            funde = kennungen_in(antwort.inhalt + " " + antwort.ziel, route.bereich, eigene)
            schreibt_b = [
                s
                for s in antwort.schreibt
                if not SCHREIBEN_ERLAUBT.search(s.split("(")[0]) and kennungen_in(s, route.bereich, set())
            ]
            bericht.append(f"{route.muster}\t{m} unter {wessen}\t{antwort.status} (Leerprobe {leer.status})")
            if not schreibt_b and m == "GET" and antwort.status == 200:
                anonym = anfrage_anonym(route.url(werte))
                if _gleich(antwort, anonym):
                    statistik["Antworten wie ohne Anmeldung (öffentlich)"] += 1
                    continue
            if 500 in (antwort.status, leer.status):
                fehler_500.append(f"{route.muster} ({m} unter {wessen})")
            if schreibt_b:
                lecks.append(f"{route.muster}: {m} unter {wessen} schreibt Objekt aus B: {schreibt_b[0][:160]}")
            elif funde:
                lecks.append(f"{route.muster}: {m} unter {wessen} zeigt {sorted(funde)[:3]}")
            elif _gleich(antwort, leer):
                continue
            elif antwort.status in (200, 201, 204, 302):
                lecks.append(
                    f"{route.muster}: {m} unter {wessen} antwortet mit Objekt aus B anders als ohne "
                    f"({antwort.status} statt {leer.status})"
                )
            elif wessen == "A":
                existenz.append(
                    f"{route.muster} ({m}: {antwort.status} {antwort.inhalt[:80]!r} "
                    f"statt {leer.status} {leer.inhalt[:80]!r})"
                )
    geprueft.append(route.muster)
    art = f"Gegenprobe mit {belegung.methode}" if belegung.wirkt else "Objekt ohne Wirkung auf die Antwort"
    statistik[f"mit Objektbezug geprüft ({art})"] += 1


# =============================================================================
# Suche in eigenen Inhalten
# =============================================================================
# Die Seite sucht nur mit einem Suchwort; hier zählt die Rechteprüfung, durch die jeder Treffer geht: Was sieht A, wenn der
# Index einen Inhalt von B lieferte? Je Art der durchsuchten Inhalte, mit Gegenprobe
if not ARGS.nur:
    mitglied_a, mitglied_b = (
        Membership.objects.get(user=konto, organization=mandant["work"])
        for konto, mandant in ((admin_a, mandant_a), (admin_b, mandant_b))
    )
    for quelle in suche_arten.QUELLEN:
        with zurueckgerollt():
            objekte = SEITE_B.objekte(quelle.model())
            kennungen = [str(pk) for pk in quelle.objekte(org_b.pk).values_list("pk", flat=True)[:500]]
            if not quelle.sichtbar(mitglied_b, kennungen):
                ungeprueft.append(f"Suche, Art {quelle.art}: B sieht keinen von {len(objekte)} eigenen Inhalten")
            elif gesehen := quelle.sichtbar(mitglied_a, kennungen):
                lecks.append(f"Suche, Art {quelle.art}: A sieht {len(gesehen)} Inhalte von B")
            else:
                statistik["Arten der Suche in eigenen Inhalten geprüft"] += 1


# =============================================================================
# Ergebnis
# =============================================================================
print()
for name, anzahl in sorted(statistik.items()):
    print(f"  {anzahl:4}  {name}")

if ARGS.bericht:
    Path(ARGS.bericht).write_text(
        "\n".join(
            [
                *bericht,
                "",
                *lecks,
                "",
                *(f"Existenz {r}" for r in existenz),
                "",
                *(
                    f"Bestand {bereich} {modell.__name__} {len(pks)}"
                    for bereich in BEREICHE
                    for modell, pks in BESTAND_B[bereich].je_modell.items()
                ),
            ]
        )
        + "\n",
        "utf-8",
    )

ueberfluessig = [] if ARGS.nur else sorted(set(AUSNAHMEN) - AUSNAHMEN_GENUTZT)
fehler = [
    *lecks,
    *(f"verrät die Existenz eines Objekts aus B: {zeile}" for zeile in existenz),
    *(f"Serverfehler, die Antwort sagt nichts über den Zugriff: {zeile}" for zeile in fehler_500),
    *(f"Route ohne Prüfung: {zeile} – so geht es: docs/MANDANTENTRENNUNG.md" for zeile in ungeprueft),
    *(f"Ausnahme ohne Route: {anfang} aus AUSNAHMEN streichen" for anfang in ueberfluessig),
]
for zeile in fehler:
    print(f"  FAIL {zeile}")
print(f"=== Ergebnis: {len(geprueft)} Routen geprüft, {len(fehler)} FAIL ===")
sys.exit(1 if fehler else 0)
