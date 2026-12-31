# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Mandantentrennung über alle Routen von Work und Session (Issue #1883).

    python scripts/smoke_mandantentrennung.py [--bericht DATEI]

Grundlage ist die Demo-Umgebung (``setup_demo_environment``): Die Musterfraktion und die Stadtverwaltung Musterstadt
sind die Organisation B mit Daten in fast jedem Bereich. Dazu kommt eine leere Organisation A (Work und Session) mit
einer Administratorin, die alle Rechte hat und vereidigt ist.

Für jede Route mit Objektbezug (``<uuid:…>``) sucht der Lauf Objekte aus B, mit denen ein Mitglied von B die Route
erfolgreich aufruft (Gegenprobe). Dann ruft die Administratorin von A dieselbe Route auf, einmal unter ihrer eigenen
Organisation und einmal unter der von B, lesend und schreibend (leeres POST):

- Lesend muss die Antwort 404 sein (403 verrät, dass es das Objekt gibt, und zählt gesondert). Keine Antwort von A
  enthält die Kennung eines Objekts aus B, weder im Inhalt noch in einer Weiterleitung.
- Schreibend darf keine Anweisung (INSERT, UPDATE, DELETE) die Kennung eines Objekts aus B enthalten.
- Routen ohne Objektbezug ruft A ebenfalls auf: Listen, Suche und Übersichten zeigen keine Kennung aus B.

Jede Anfrage läuft in einer Transaktion, die danach zurückgerollt wird: Der Lauf verändert die Daten nicht.

Routen, für die der Lauf keine passenden Objekte findet, stehen in ``scripts/smoke_mandantentrennung_offen.txt``. Eine neue
Route, die weder geprüft wird noch dort steht, lässt den Lauf scheitern; ebenso ein Eintrag, der inzwischen geprüft
wird (dann aus der Liste streichen). Wie man eine Route prüfbar macht: ``docs/MANDANTENTRENNUNG.md``.
"""

from __future__ import annotations

import argparse
import base64
import io
import itertools
import os
import re
import secrets
import sys
import tempfile
import time
import uuid
from collections import Counter
from dataclasses import dataclass, field
from datetime import timedelta
from pathlib import Path
from typing import Any, cast

WURZEL = Path(__file__).resolve().parent.parent
PROJECT_DIR = WURZEL / "mandari"
OFFEN_DATEI = WURZEL / "scripts" / "smoke_mandantentrennung_offen.txt"
sys.path.insert(0, str(PROJECT_DIR))
sys.path.insert(0, str(Path(__file__).resolve().parent))

parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
parser.add_argument("--bericht", help="Ergebnis je Route als Textdatei")
parser.add_argument("--offen-schreiben", action="store_true", help="Liste der offenen Routen neu schreiben")
ARGS = parser.parse_args()

_db_path = Path(tempfile.mkdtemp(prefix="mandari_smoke_trennung_")) / "smoke.sqlite3"
os.environ["DJANGO_SETTINGS_MODULE"] = "mandari.settings"
os.environ["DEBUG"] = "true"
os.environ["DATABASE_URL"] = f"sqlite:///{_db_path.as_posix()}"
os.environ["ENCRYPTION_MASTER_KEY"] = base64.b64encode(secrets.token_bytes(32)).decode()
os.environ["ELASTICSEARCH_AUTO_INDEX"] = "False"
os.environ["MANDARI_SYNC_WATCHDOG"] = "0"
os.environ["EMAIL_BACKEND"] = "django.core.mail.backends.locmem.EmailBackend"
os.environ["ALLOWED_HOSTS"] = "testserver,localhost"
os.environ["REDIS_URL"] = ""

import django  # noqa: E402

sys.argv = ["manage.py", "smoke_mandantentrennung"]
django.setup()

from django.apps import apps  # noqa: E402
from django.core.files.base import ContentFile  # noqa: E402
from django.core.files.storage import default_storage  # noqa: E402
from django.core.files.uploadedfile import SimpleUploadedFile  # noqa: E402
from django.core.management import call_command  # noqa: E402
from django.db import connection, transaction  # noqa: E402
from django.db.models import Model  # noqa: E402
from django.test import Client, override_settings  # noqa: E402
from django.test.utils import CaptureQueriesContext, setup_test_environment  # noqa: E402
from django.urls import URLPattern, URLResolver, get_resolver  # noqa: E402
from django.utils import timezone  # noqa: E402

setup_test_environment()
override_settings(MEDIA_ROOT=str(_db_path.parent / "media")).enable()

from _smoke_db import prepare_database  # noqa: E402

prepare_database(PROJECT_DIR)

from apps.accounts.models import User  # noqa: E402
from apps.common.demo_daten import DEMO_ORG_SLUG, DEMO_SESSION_SLUG  # noqa: E402
from apps.session.models import (  # noqa: E402
    SessionApplication,
    SessionFile,
    SessionGesamtexport,
    SessionPaper,
    SessionPerson,
    SessionRole,
    SessionTenant,
    SessionUeberweisung,
    SessionUser,
)
from apps.session.services import file_version_service  # noqa: E402
from apps.tenants.models import Membership, Organization, Role  # noqa: E402
from apps.work.motions.models import Motion  # noqa: E402
from apps.work.organization.models import DataExport, Gesamtexport  # noqa: E402
from apps.work.ris.selectors import DECIDED_RESULTS  # noqa: E402

#: Bereiche: Präfix der Route, Parameter mit dem Kürzel der Organisation, Modell des Mandanten
BEREICHE = {"work": ("org_slug", Organization), "session": ("tenant_slug", SessionTenant)}

#: Parametername → Modellnamen, wenn der Name nicht auf das Modell schließen lässt (sonst: Endung des Klassennamens)
ALIASE: dict[str, dict[str, list[str]]] = {
    "work": {"member_id": ["Membership"], "org_id": ["OParlOrganization"]},
    "session": {"org_id": ["SessionOrganization"], "transfer_id": ["SessionUeberweisung"]},
}

#: Gemeinsame Daten, die jede Organisation derselben Kommune sieht (Ratsinformationen). Sie kommen als Objekte für
#: Parameter in Frage; ihre Kennungen in einer Antwort von A sind kein Fund, wohl aber, was B daran hängt.
GEMEINSAM: dict[str, list[str]] = {
    "work": [
        "insight_core.OParlMeeting",
        "insight_core.OParlAgendaItem",
        "insight_core.OParlPaper",
        "insight_core.OParlOrganization",
        "insight_core.OParlPerson",
        "insight_core.OParlFile",
        "insight_core.OParlConsultation",
    ],
    "session": [],
}

#: Tabellen, in die eine abgewiesene Anfrage schreiben darf (Protokolle der Abweisung selbst)
SCHREIBEN_ERLAUBT = re.compile(r"(audit|zugriff|access_?log|django_session|axes_)", re.IGNORECASE)

UUID_IM_TEXT = re.compile(r"[0-9a-f]{8}-?[0-9a-f]{4}-?[0-9a-f]{4}-?[0-9a-f]{4}-?[0-9a-f]{12}", re.IGNORECASE)
PARAMETER = re.compile(r"<(?:(\w+):)?(\w+)>")
PASSWORT = "Pruef-Passwort-" + secrets.token_urlsafe(8)


# =============================================================================
# Daten: B aus der Demo, A leer
# =============================================================================
print("=== Aufbau: Demo-Umgebung (B) und leere Organisation (A) ===")
_start = time.monotonic()
call_command("setup_demo_environment", stdout=io.StringIO())
print(f"  Demo aufgebaut in {time.monotonic() - _start:.0f} s")

org_b = Organization.objects.get(slug=DEMO_ORG_SLUG)
tenant_b = SessionTenant.objects.get(slug=DEMO_SESSION_SLUG)


def _administration(org: Organization, tenant: SessionTenant, kuerzel: str) -> User:
    """Konto mit allen Rechten in Work (vereidigt) und Session; die Demo selbst hat keine Administrator-Rolle."""
    user = User.objects.create_user(email=f"admin-{kuerzel}@pruef.example.org", password=PASSWORT)
    mitglied = Membership.objects.create(user=user, organization=org, is_sworn_in=True)
    mitglied.roles.add(Role.objects.create(organization=org, name=f"Prüfung {kuerzel}", is_admin=True))
    su = SessionUser.objects.create(user=user, tenant=tenant)
    su.roles.add(
        SessionRole.objects.create(tenant=tenant, name=f"Prüfung {kuerzel}", is_admin=True, can_view_audit_log=True)
    )
    return user


admin_b = _administration(org_b, tenant_b, "b")


def _fertige_exporte() -> None:
    """Abrufbare Pakete in B: Gesamtexporte (Issue #1795) und der Export der eigenen Daten; die Demo legt keine an."""
    jetzt = timezone.now()
    # Session ohne Prüfprotokoll: Die Administration der Demo hat das Recht dafür nicht (Funktionstrennung)
    pakete = (Gesamtexport(organization=org_b), SessionGesamtexport(tenant=tenant_b, includes_audit_log=False))
    for paket in pakete:
        paket.status, paket.completed_at, paket.expires_at = paket.Status.FERTIG, jetzt, jetzt + timedelta(days=7)
        paket.file.save("paket.zip", ContentFile(b"Paket aus B"), save=False)
        paket.save()
    DataExport.objects.create(
        organization=org_b,
        membership=Membership.objects.get(user=admin_b, organization=org_b),
        export_format="json",
        status="completed",
        file_path=default_storage.save(f"exports/{org_b.pk}/eigene-daten.json", ContentFile(b"{}")),
        completed_at=jetzt,
    )


def _anlage_in_b() -> None:
    """Eine nichtöffentliche Anlage mit Fassung 1 an einer Vorlage von B; die Demo legt keine Dateien an."""
    datei = SimpleUploadedFile("anlage.txt", b"Anlage aus B", content_type="text/plain")
    file_version_service.attach_upload(
        SessionFile(
            tenant=tenant_b,
            name=datei.name,
            mime_type="text/plain",
            size=datei.size,
            is_public=False,
            paper=SessionPaper.objects.filter(tenant=tenant_b).order_by("pk").first(),
        ),
        datei,
        user=SessionUser.objects.get(user=admin_b, tenant=tenant_b),
    )


def _antwort_in_b() -> None:
    """Ein Antrag der Fraktion B, den ihre Verwaltung mit einem Dokument beantwortet hat (Issue #1769)."""
    antrag = SessionApplication.objects.create(
        tenant=tenant_b,
        title="Antrag aus B",
        justification="Begründung aus B",
        resolution_proposal="Beschluss aus B",
        submitting_organization=org_b,
        status=SessionApplication.ANSWERED,
    )
    datei = SimpleUploadedFile("antwort.txt", b"Antwort an B", content_type="text/plain")
    file_version_service.attach_upload(
        SessionFile(
            tenant=tenant_b,
            name=datei.name,
            mime_type="text/plain",
            size=datei.size,
            is_public=False,
            application=antrag,
        ),
        datei,
        user=SessionUser.objects.get(user=admin_b, tenant=tenant_b),
    )
    SessionApplication.objects.filter(pk=antrag.pk).update(answer_file=antrag.files.get())
    # Der Lauf nimmt die ersten Dokumente der Fraktion in der Reihenfolge des Modells
    dokument = Motion.objects.filter(organization=org_b).first()
    assert dokument is not None, "Die Demo hat kein Dokument"
    Motion.objects.filter(pk=dokument.pk).update(session_application=antrag)


def _ueberweisung_in_b() -> None:
    """Eine Überweisung aus einer SEPA-Datei von B (Issue #593); die Demo erzeugt keine SEPA-Datei."""
    SessionUeberweisung.objects.create(
        tenant=tenant_b,
        person=SessionPerson.objects.filter(tenant=tenant_b).order_by("pk").first(),
        jahr=timezone.localdate().year,
        nummer=1,
        position=1,
        art="sitzungsgeld",
        betrag=30,
        anzahl=1,
    )


_fertige_exporte()
_anlage_in_b()
_antwort_in_b()
_ueberweisung_in_b()

org_a = Organization.objects.create(name="Prüffraktion A", slug="pruef-fraktion-a")
tenant_a = SessionTenant.objects.create(name="Prüfstadt A", slug="pruef-stadt-a")
admin_a = _administration(org_a, tenant_a, "a")
# Zwei Fraktionen im selben Rat: A sieht dieselben Ratsinformationen wie B, aber nichts, was B daran hängt
org_a.body_id = org_b.body_id
org_a.save(update_fields=["body"])
org_a.bodies.set(org_b.bodies.all())
mandant_a = {"work": org_a, "session": tenant_a}
mandant_b = {"work": org_b, "session": tenant_b}


def _pfade(ziel: type[Model], tiefe: int = 4) -> dict[type[Model], str]:
    """Modell → kürzester Pfad über Fremdschlüssel zum Mandanten (``organization`` oder ``meeting__organization``)."""
    pfade: dict[type[Model], str] = {ziel: ""}
    rand = {ziel}
    for _ in range(tiefe):
        neu = set()
        for modell in apps.get_models():
            if modell in pfade:
                continue
            for feld in modell._meta.get_fields():
                if (
                    getattr(feld, "many_to_one", False)
                    and getattr(feld, "concrete", False)
                    and feld.related_model in rand
                ):
                    rest = pfade[feld.related_model]
                    pfade[modell] = feld.name + (f"__{rest}" if rest else "")
                    neu.add(modell)
                    break
        rand = neu
    del pfade[ziel]
    return pfade


@dataclass
class Bestand:
    """Objekte eines Mandanten aus B: je Modell die Kennungen, dazu alle Kennungen als Text (Suche in Antworten)."""

    je_modell: dict[type[Model], list[Any]] = field(default_factory=dict)
    kennungen: dict[str, str] = field(default_factory=dict)
    gemeinsam: set[type[Model]] = field(default_factory=set)


def _bestand(pfade: dict[type[Model], str], mandant: Model, gemeinsam: list[str]) -> Bestand:
    bestand = Bestand()
    for name in gemeinsam:
        modell = apps.get_model(name)
        pks = list(modell._base_manager.order_by("pk").values_list("pk", flat=True)[:30])
        if pks:
            bestand.je_modell[modell] = pks
            bestand.gemeinsam.add(modell)
    for modell, pfad in pfade.items():
        if modell._meta.pk is None or modell._meta.pk.get_internal_type() != "UUIDField":
            continue
        try:
            pks = list(modell._base_manager.filter(**{pfad: mandant}).values_list("pk", flat=True)[:500])
        except Exception:  # noqa: BLE001 – Pfad über abstrakte oder besondere Beziehungen
            continue
        if not pks:
            continue
        bestand.je_modell[modell] = pks
        for pk in pks:
            bestand.kennungen[str(pk)] = modell.__name__
            bestand.kennungen[pk.hex] = modell.__name__
    return bestand


PFADE = {bereich: _pfade(modell) for bereich, (_, modell) in BEREICHE.items()}
BESTAND_B = {bereich: _bestand(PFADE[bereich], mandant_b[bereich], GEMEINSAM[bereich]) for bereich in BEREICHE}
# Öffentliche Beschlüsse aus öffentlichen Sitzungen sind Ratsinformationen: Work zeigt und verlinkt sie jeder Fraktion
# im selben Rat (work/<org>/ris/decisions/). Nur diese Punkte gelten in Work nicht als Fund; alles andere der Sitzung
# (Entwürfe, nichtöffentliche Punkte, abgesetzte Punkte, Vermerke) bleibt gesperrt.
_beschluesse = apps.get_model("session.SessionAgendaItem")._base_manager.filter(
    is_public=True, meeting__is_public=True, is_withdrawn=False, vote_result__in=DECIDED_RESULTS
)
for _pk in _beschluesse.values_list("pk", flat=True):
    BESTAND_B["work"].kennungen.pop(str(_pk), None)
    BESTAND_B["work"].kennungen.pop(_pk.hex, None)
for bereich in BEREICHE:
    print(
        f"  {bereich}: {len(PFADE[bereich])} Modelle mit Mandantenbezug, "
        f"{len(BESTAND_B[bereich].je_modell)} davon mit Daten in B"
    )


# =============================================================================
# Routen
# =============================================================================
#: Parameter mit fester Auswahl statt Objekt (Art eines Schreibens): Ein gültiger Wert genügt. ``mandant`` ist die
#: Verwaltung in „Meine Entschädigung“ (Issue #152): A ruft die von B auf und darf nichts daraus sehen
FESTE_WERTE: dict[str, dict[str, str]] = {"session": {"art": "einladung", "mandant": tenant_b.slug}, "work": {}}
#: Dasselbe für eine einzelne Route, wenn der Name anderswo etwas anderes meint (Schritt im Geschäftsgang)
FESTE_WERTE_ROUTE: dict[str, dict[str, str]] = {
    "session/<slug:tenant_slug>/applications/<uuid:application_id>/workflow/<slug:action>/": {"action": "answer"},
}


@dataclass
class Route:
    bereich: str
    muster: str
    view: Any
    parameter: list[tuple[str, str]]

    @property
    def feste_werte(self) -> dict[str, str]:
        return FESTE_WERTE[self.bereich] | FESTE_WERTE_ROUTE.get(self.muster, {})

    @property
    def objekt_parameter(self) -> list[str]:
        return [name for typ, name in self.parameter if typ == "uuid"]

    def url(self, werte: dict[str, str]) -> str:
        alle = {**self.feste_werte, **werte}
        return "/" + PARAMETER.sub(lambda m: alle[m.group(2)], self.muster)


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


def _view_modell(route: Route) -> type[Model] | None:
    klasse = getattr(route.view, "view_class", None)
    return getattr(klasse, "model", None)


def _kandidaten(route: Route, name: str) -> list[type[Model]]:
    modelle = BESTAND_B[route.bereich].je_modell
    if name in ("pk", "id", "uuid"):
        modell = _view_modell(route)
        return [modell] if modell in modelle else []
    namen = ALIASE[route.bereich].get(name)
    if namen:
        return [m for m in modelle if m.__name__ in namen]
    stamm = re.sub(r"_(id|pk|uuid)$", "", name).replace("_", "")
    genau = [m for m in modelle if m.__name__.lower() == stamm]
    return genau or sorted((m for m in modelle if m.__name__.lower().endswith(stamm)), key=lambda m: len(m.__name__))


def _eltern(objekt: Model, modelle: list[type[Model]], tiefe: int = 3) -> Model | None:
    """Über Fremdschlüssel erreichbares Objekt eines der Modelle (Sitzung zum TOP, Antrag zum Anhang)."""
    rand = [objekt]
    for _ in range(tiefe):
        neu = []
        for obj in rand:
            for feld in obj._meta.get_fields():
                if getattr(feld, "many_to_one", False) and getattr(feld, "concrete", False):
                    ziel = getattr(obj, feld.name, None)
                    if ziel is None:
                        continue
                    if type(ziel) in modelle:
                        return ziel
                    neu.append(ziel)
        rand = neu
    return None


@dataclass
class Belegung:
    werte: dict[str, str]
    #: Parameter mit gemeinsamen Daten (Ratsinformationen): A darf sie sehen, die Leerprobe behält sie
    gemeinsam: set[str]


def _belegungen(route: Route, grenze: int = 8):
    """Mögliche Werte der Objektparameter aus B: das letzte Objekt zuerst, die übrigen über seine Fremdschlüssel."""
    bestand = BESTAND_B[route.bereich]
    namen = route.objekt_parameter
    kandidaten = {name: _kandidaten(route, name) for name in namen}
    if any(not k for k in kandidaten.values()):
        return
    blatt = namen[-1]
    versuche = 0
    for modell in kandidaten[blatt]:
        for pk in bestand.je_modell[modell][:3]:
            objekt = modell._base_manager.get(pk=pk)
            werte = {blatt: str(pk)}
            gemeinsam = {blatt} if modell in bestand.gemeinsam else set()
            for name in namen[:-1]:
                eltern = _eltern(objekt, kandidaten[name])
                eltern_modell = type(eltern) if eltern is not None else kandidaten[name][0]
                werte[name] = str(eltern.pk if eltern is not None else bestand.je_modell[eltern_modell][0])
                if eltern_modell in bestand.gemeinsam:
                    gemeinsam.add(name)
            yield Belegung(werte, gemeinsam)
            versuche += 1
            if versuche >= grenze:
                return


# =============================================================================
# Anfragen (je Anfrage eine zurückgerollte Transaktion)
# =============================================================================
@dataclass
class Antwort:
    status: int
    inhalt: str
    ziel: str
    schreibt: list[str]


class _ZurueckrollenError(Exception):
    pass


def _client(user: User) -> Client:
    client = Client(raise_request_exception=False)
    client.force_login(user)
    return client


CLIENTS: dict[int, Client] = {}


def _senden(client: Client, methode: str, url: str) -> Antwort:
    with CaptureQueriesContext(connection) as abfragen:
        antwort = client.get(url) if methode == "GET" else client.post(url, {})
    typ = antwort.get("Content-Type", "")
    inhalt = ""
    if "text" in typ or "json" in typ:
        # Dateien kommen als Strom (Anlagen), Seiten am Stück
        roh = b"".join(cast(Any, antwort).streaming_content) if antwort.streaming else antwort.content
        inhalt = roh.decode("utf-8", "replace")
    schreibt = [
        q["sql"]
        for q in abfragen.captured_queries
        if q["sql"].lstrip().upper().startswith(("INSERT", "UPDATE", "DELETE"))
    ]
    return Antwort(antwort.status_code, inhalt, antwort.get("Location", ""), schreibt)


def anfrage(user: User, methode: str, url: str) -> Antwort:
    """
    GET läuft in einer Transaktion, die danach zurückgerollt wird (Lesen darf nebenbei schreiben, etwa „gelesen“).
    POST läuft ohne: Befehle verlangen eine festgeschriebene Antwort (``apps.events.idempotency``). Deshalb sendet nur
    A schreibende Anfragen; eine abgewiesene Anfrage ändert nichts, eine angenommene ist ein Fund.
    """
    client = CLIENTS.get(user.pk)
    if client is None or "_auth_user_id" not in client.session:
        client = CLIENTS[user.pk] = _client(user)
    if methode == "POST":
        assert user == admin_a, "nur A schreibt"
        return _senden(client, methode, url)
    ergebnis: Antwort | None = None
    try:
        with transaction.atomic():
            ergebnis = _senden(client, methode, url)
            raise _ZurueckrollenError
    except _ZurueckrollenError:
        pass
    assert ergebnis is not None
    return ergebnis


def anfrage_anonym(url: str) -> Antwort:
    """Ohne Anmeldung (zurückgerollt): Was jede Person sieht, ist für A kein Fund (Abo-Feeds, Bürgerportal)."""
    ergebnis: Antwort | None = None
    try:
        with transaction.atomic():
            ergebnis = _senden(Client(raise_request_exception=False), "GET", url)
            raise _ZurueckrollenError
    except _ZurueckrollenError:
        pass
    assert ergebnis is not None
    return ergebnis


#: Was sich zwischen zwei gleichen Anfragen ändert: Token, Nonce, Kennungen, Uhrzeiten
_RAUSCHEN = re.compile(r"[A-Za-z0-9_\-+/=]{20,}|\b\d{8}T\d{6}Z?\b|\b\d{1,2}:\d{2}(?::\d{2})?\b")


def _gleich(eins: Antwort, zwei: Antwort) -> bool:
    """Gleiche Antwort, abgesehen von Kennungen und Token: Das Objekt hat keine Wirkung auf die Antwort."""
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
ROUTEN = _routen()
print(f"=== Prüfung: {len(ROUTEN)} Routen in {', '.join(BEREICHE)} ===")

lecks: list[str] = []
existenz: list[str] = []
offen: list[str] = []
geprueft: list[str] = []
statistik: Counter[str] = Counter()
bericht: list[str] = []
fehler_500: list[str] = []
#: Pfad bis zum letzten Objekt → Objekte aus B, mit denen eine lesende Route dort erfolgreich war
BEWAEHRT: dict[str, Belegung] = {}
#: Schreibende Routen, deren lesende Nachbarroute erst später kommt
NACHHOLEN: list[Route] = []


def _praefix(route: Route) -> str:
    letzter = route.objekt_parameter[-1]
    marke = f"<uuid:{letzter}>"
    return route.muster[: route.muster.index(marke) + len(marke)]


for route in itertools.chain(ROUTEN, NACHHOLEN):
    slug_name = BEREICHE[route.bereich][0]
    andere = [
        name for typ, name in route.parameter if typ != "uuid" and name != slug_name and name not in route.feste_werte
    ]
    if andere:
        # Parameter ohne Objektbezug (Format, Aktion, Token) und ohne festen Wert: bisher nicht befüllbar
        offen.append(route.muster)
        statistik["offen: weitere Parameter"] += 1
        continue
    if not route.objekt_parameter:
        # Liste, Suche, Übersicht: A sieht keine Kennung aus B
        antwort = anfrage(admin_a, "GET", route.url({slug_name: mandant_a[route.bereich].slug}))
        funde = kennungen_in(antwort.inhalt + antwort.ziel, route.bereich, set())
        if funde:
            lecks.append(f"{route.muster}: GET zeigt {sorted(funde)[:3]}")
        geprueft.append(route.muster)
        statistik["ohne Objektbezug geprüft"] += 1
        bericht.append(f"{route.muster}\tohne Objekt\t{antwort.status}")
        continue

    # Gegenprobe (nur lesend): Mitglied von B erreicht die Route mit Objekten aus B, und die Objekte machen einen
    # Unterschied gegenüber einer Leerprobe mit Kennungen, die es nicht gibt (sonst prüft der Aufruf nichts)
    zufall = {name: str(uuid.uuid4()) for name in route.objekt_parameter}
    slug_b = mandant_b[route.bereich].slug
    belegung: Belegung | None = None
    ohne_wirkung: Belegung | None = None
    erste: Belegung | None = None
    methode, nur_post = "GET", False
    for kandidat in _belegungen(route):
        erste = erste or kandidat
        echt = anfrage(admin_b, "GET", route.url({**kandidat.werte, slug_name: slug_b}))
        if echt.status == 405:
            nur_post = True
            break
        if echt.status in (403, 404, 500):
            continue
        if _gleich(echt, anfrage(admin_b, "GET", route.url({**zufall, slug_name: slug_b}))):
            ohne_wirkung = ohne_wirkung or kandidat
            continue
        belegung = kandidat
        BEWAEHRT[_praefix(route)] = kandidat
        break
    if belegung is None and nur_post:
        # Nur schreibend (Löschen, Statuswechsel): Objekte der lesenden Route mit demselben Pfad bis zum letzten Objekt;
        # gibt es keine, die ersten passenden Objekte ohne Gegenprobe (ein Fund bleibt ein Fund, es fehlt nur der Beleg,
        # dass die Route die Objekte überhaupt annimmt)
        belegung, methode = BEWAEHRT.get(_praefix(route)), "POST über lesende Nachbarroute"
        if belegung is None and route not in NACHHOLEN:
            NACHHOLEN.append(route)
            continue
        if belegung is None and erste is not None:
            belegung, methode = erste, "POST ohne Gegenprobe"
    if belegung is None and ohne_wirkung is None:
        offen.append(route.muster)
        statistik["offen: keine passenden Objekte"] += 1
        bericht.append(
            f"{route.muster}\toffen\t"
            + ", ".join(f"{n}: {[m.__name__ for m in _kandidaten(route, n)][:4]}" for n in route.objekt_parameter)
        )
        continue
    if belegung is None:
        belegung, methode = ohne_wirkung, "ohne Objektwirkung"

    # Leerprobe von A: Objekte aus B durch Kennungen ersetzt, die es nicht gibt; gemeinsame Ratsdaten bleiben. Hängt die
    # Route nur an gemeinsamen Daten, zählt allein, ob die Antwort etwas von B enthält.
    leerwerte = {n: belegung.werte[n] if n in belegung.gemeinsam else zufall[n] for n in route.objekt_parameter}
    nur_gemeinsam = set(route.objekt_parameter) <= belegung.gemeinsam
    eigene = {w.replace("-", "") for w in belegung.werte.values()}
    for slug, wessen in ((mandant_a[route.bereich].slug, "A"), (slug_b, "B")):
        for m in ("GET", "POST"):
            antwort = anfrage(admin_a, m, route.url({**belegung.werte, slug_name: slug}))
            leer = antwort if nur_gemeinsam else anfrage(admin_a, m, route.url({**leerwerte, slug_name: slug}))
            funde = kennungen_in(antwort.inhalt + " " + antwort.ziel, route.bereich, eigene)
            schreibt_b = [
                s
                for s in antwort.schreibt
                if not SCHREIBEN_ERLAUBT.search(s.split("(")[0]) and kennungen_in(s, route.bereich, set())
            ]
            bericht.append(f"{route.muster}\t{m} unter {wessen}\t{antwort.status} (Leerprobe {leer.status})")
            if not schreibt_b and m == "GET" and antwort.status == 200:
                anonym = anfrage_anonym(route.url({**belegung.werte, slug_name: slug}))
                if _gleich(antwort, anonym):
                    statistik["Antworten wie ohne Anmeldung (öffentlich)"] += 1
                    continue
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
            elif 500 in (antwort.status, leer.status):
                fehler_500.append(f"{route.muster} ({m} unter {wessen})")
            elif wessen == "A":
                existenz.append(f"{route.muster} ({m}: {antwort.status} statt {leer.status})")
    geprueft.append(route.muster)
    statistik[f"mit Objektbezug geprüft ({methode})"] += 1


# =============================================================================
# Ergebnis
# =============================================================================
print()
for name, anzahl in sorted(statistik.items()):
    print(f"  {anzahl:4}  {name}")
print(f"  {len(existenz):4}  Antworten, die die Existenz eines Objekts aus B verraten (403/400 statt 404)")
print(f"  {len(fehler_500):4}  Antworten mit Serverfehler (keine Aussage)")

bisher_offen = set()
if OFFEN_DATEI.exists():
    bisher_offen = {
        z.strip() for z in OFFEN_DATEI.read_text(encoding="utf-8").splitlines() if z.strip() and not z.startswith("#")
    }
neu_offen = sorted(set(offen) - bisher_offen)
erledigt = sorted(bisher_offen & set(geprueft))
verschwunden = sorted(bisher_offen - set(offen) - set(geprueft))

if ARGS.offen_schreiben:
    kopf = (
        "# Routen, die scripts/smoke_mandantentrennung.py noch nicht prüfen kann (Issue #1883).\n"
        "# Die Liste wird nur kürzer: Wie man eine Route prüfbar macht, steht in docs/MANDANTENTRENNUNG.md.\n"
    )
    OFFEN_DATEI.write_text(kopf + "".join(f"{r}\n" for r in sorted(set(offen))), encoding="utf-8")
    print(f"  {OFFEN_DATEI.name} neu geschrieben ({len(set(offen))} Routen)")
if ARGS.bericht:
    Path(ARGS.bericht).write_text(
        "\n".join(
            [
                *bericht,
                "",
                *lecks,
                "",
                *(f"Existenz {r}" for r in existenz),
                *(f"500 {r}" for r in fehler_500),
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

fehler = 0
for zeile in lecks:
    print(f"  FAIL {zeile}")
    fehler += 1
if not ARGS.offen_schreiben:
    for r in neu_offen:
        print(f"  FAIL neue Route ohne Prüfung: {r} (Objekte in der Demo ergänzen oder ALIASE erweitern)")
        fehler += 1
    for r in erledigt:
        print(f"  FAIL {r} wird jetzt geprüft: aus {OFFEN_DATEI.name} streichen")
        fehler += 1
    for r in verschwunden:
        print(f"  FAIL {r} gibt es nicht mehr: aus {OFFEN_DATEI.name} streichen")
        fehler += 1

print(f"=== Ergebnis: {len(geprueft)} Routen geprüft, {len(set(offen))} offen, {fehler} FAIL ===")
sys.exit(1 if fehler else 0)
