# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Gemeinsamer Aufbau der Prüfläufe zur Mandantentrennung (Issue #1883): ``smoke_mandantentrennung.py`` (Seiten) und
``smoke_mandantentrennung_befehle.py`` (Befehle der Schnittstelle).

Der Import richtet eine eigene Datenbank ein und legt darin B an, die Demo-Umgebung (Musterfraktion und Musterstadt) mit
Daten in fast jedem Bereich, dazu A, eine leere Fraktion und eine leere Verwaltung in derselben Kommune. Beide haben ein
Konto mit allen Rechten.
"""

from __future__ import annotations

import base64
import io
import os
import re
import secrets
import sys
import tempfile
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import timedelta
from pathlib import Path
from typing import Any

WURZEL = Path(__file__).resolve().parent.parent
PROJECT_DIR = WURZEL / "mandari"
sys.path.insert(0, str(PROJECT_DIR))
sys.path.insert(0, str(Path(__file__).resolve().parent))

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

from _trennung_objekte import Bauer, eltern_von  # noqa: E402
from django.apps import apps  # noqa: E402
from django.core.cache import cache  # noqa: E402
from django.core.files.base import ContentFile  # noqa: E402
from django.core.files.storage import FileSystemStorage, default_storage  # noqa: E402
from django.core.files.uploadedfile import SimpleUploadedFile  # noqa: E402
from django.core.management import call_command  # noqa: E402
from django.db import transaction  # noqa: E402
from django.db.models import Model, QuerySet  # noqa: E402
from django.test import override_settings  # noqa: E402
from django.test.utils import setup_test_environment  # noqa: E402
from django.utils import timezone  # noqa: E402

setup_test_environment()
override_settings(MEDIA_ROOT=str(_db_path.parent / "media")).enable()
# Eine gelöschte Datei käme beim Zurückrollen nicht wieder; die nächste Route fände ihr Objekt dann ohne Datei
setattr(FileSystemStorage, "delete", lambda self, name: None)

from _smoke_db import prepare_database  # noqa: E402

prepare_database(PROJECT_DIR)

from apps.accounts.models import User  # noqa: E402
from apps.common.demo_daten import DEMO_ORG_SLUG, DEMO_SESSION_SLUG  # noqa: E402
from apps.session.models import (  # noqa: E402
    SessionApplication,
    SessionFile,
    SessionGesamtexport,
    SessionPaper,
    SessionRole,
    SessionTenant,
    SessionUser,
)
from apps.session.services import file_version_service  # noqa: E402
from apps.tenants.models import Membership, Organization, Role  # noqa: E402
from apps.work.motions.models import Motion  # noqa: E402
from apps.work.organization.models import DataExport, Gesamtexport  # noqa: E402

#: Bereiche: Präfix der Route, Parameter mit dem Kürzel der Organisation, Modell des Mandanten
BEREICHE = {"work": ("org_slug", Organization), "session": ("tenant_slug", SessionTenant)}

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
    user = User.objects.create_user(email=f"admin-{kuerzel}@pruef.example.org", password=PASSWORT, email_verified=True)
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


_fertige_exporte()
_anlage_in_b()
_antwort_in_b()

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


PFADE = {bereich: _pfade(modell) for bereich, (_, modell) in BEREICHE.items()}


def finder(mandanten: dict[str, Any], konto: User) -> Callable[[type[Model]], Any]:
    """Liefert zu einem Modell ein vorhandenes Objekt dieser Seite (A oder B), sonst nichts."""
    fest = {
        User: konto,
        Membership: Membership.objects.get(user=konto, organization=mandanten["work"]),
        SessionUser: SessionUser.objects.get(user=konto, tenant=mandanten["session"]),
        Organization: mandanten["work"],
        SessionTenant: mandanten["session"],
    }

    def vorhanden(modell: type[Model]) -> Any:
        if modell in fest:
            return fest[modell]
        for bereich, pfade in PFADE.items():
            if modell in pfade:
                return modell._base_manager.filter(**{pfade[modell]: mandanten[bereich]}).first()
        return modell._base_manager.first()

    return vorhanden


def bestand(pfade: dict[type[Model], str], mandant: Model, gemeinsam: list[str]) -> Bestand:
    ergebnis = Bestand()
    for name in gemeinsam:
        modell = apps.get_model(name)
        pks = list(modell._base_manager.order_by("pk").values_list("pk", flat=True)[:30])
        if pks:
            ergebnis.je_modell[modell] = pks
            ergebnis.gemeinsam.add(modell)
    for modell, pfad in pfade.items():
        if modell._meta.pk is None or modell._meta.pk.get_internal_type() != "UUIDField":
            continue
        try:
            pks = list(modell._base_manager.filter(**{pfad: mandant}).values_list("pk", flat=True)[:500])
        except Exception:  # noqa: BLE001 – Pfad über abstrakte oder besondere Beziehungen
            continue
        if not pks:
            continue
        ergebnis.je_modell[modell] = pks
        for pk in pks:
            ergebnis.kennungen[str(pk)] = modell.__name__
            ergebnis.kennungen[pk.hex] = modell.__name__
    return ergebnis


class _ZurueckrollenError(Exception):
    pass


@contextmanager
def zurueckgerollt() -> Iterator[None]:
    """
    Alles darin wird danach zurückgerollt. Die Transaktion ist gekennzeichnet wie die von ``TestCase``: Befehle öffnen
    ihre eigene als äußerste (``durable``, ``apps.events.idempotency``) und bekommen hier einen Sicherungspunkt.
    """
    rahmen = transaction.atomic()
    rahmen._from_testcase = True
    try:
        with rahmen:
            yield
            raise _ZurueckrollenError
    except _ZurueckrollenError:
        pass
    # Rechte und Einstellungen, die sich darin geändert haben und zwischengespeichert sind
    cache.clear()


# =============================================================================
# Objekte zu Kennungen
# =============================================================================
#: ``"tabelle"."spalte" = 'kennung'`` und ``… IN ('kennung', …)``
VERGLEICH = re.compile(r'"(\w+)"\."(\w+)" (?:=|IN) \(?(\'[^)]*?\'(?:, \'[^)]*?\')*)')
TABELLEN = {m._meta.db_table: m for m in apps.get_models()}
#: So viele Objekte je Modell probiert die Gegenprobe
VERSUCHE = 6

EIGENE_MODELLE = {modell for pfade in PFADE.values() for modell in pfade} | {User}
GEMEINSAME_MODELLE = {apps.get_model(name) for namen in GEMEINSAM.values() for name in namen}


def gesuchte_modelle[S](abfragen: list[str], gesucht: dict[str, S]) -> dict[S, type[Model]]:
    """
    Stelle → Modell: In welcher Tabelle sucht die Anwendung eine (zufällige) Kennung? Abgelesen an den Vergleichen mit
    einer Spalte (Primärschlüssel oder Fremdschlüssel); ``gesucht`` nennt zu jeder Kennung ohne Striche ihre Stelle.
    """
    gefunden: dict[S, type[Model]] = {}
    for sql in abfragen:
        for tabelle, spalte, werte in VERGLEICH.findall(sql):
            modell = TABELLEN.get(tabelle)
            if modell is None:
                continue
            for wert in re.findall(r"'([^']*)'", werte):
                stelle = gesucht.get(wert.replace("-", "").lower())
                if stelle is None or stelle in gefunden:
                    continue
                feld = next((f for f in modell._meta.concrete_fields if f.column == spalte), None)
                if feld is None:
                    continue
                ziel = modell if feld.primary_key else getattr(feld, "related_model", None)
                if ziel is not None:
                    gefunden[stelle] = ziel
    return gefunden


def _stand_pfade(modell: type[Model], tiefe: int = 2) -> Iterator[str]:
    """Felder mit einem Stand (Status, Sichtbarkeit), auch die der übergeordneten Objekte: ein TOP in seiner Sitzung."""
    for f in modell._meta.concrete_fields:
        ziel = f.related_model
        if f.name.endswith(("status", "state")) or f.name == "visibility":
            yield f.name
        elif tiefe and isinstance(ziel, type) and ziel in EIGENE_MODELLE and ziel not in (modell, User):
            yield from (f"{f.name}__{pfad}" for pfad in _stand_pfade(ziel, tiefe - 1))


def _auswahl(menge: QuerySet[Any]) -> list[Model]:
    """
    Bis zu ``VERSUCHE`` Objekte mit möglichst verschiedenem Stand (Entwurf, eingeladen, beendet …): Vieles geht nur in
    einem. Sonst in der Reihenfolge des Aufbaus; nach der zufälligen Kennung träfe jeder Lauf andere Objekte.
    """
    angelegt = [f.name for f in menge.model._meta.concrete_fields if getattr(f, "auto_now_add", False)][:1]
    zeilen = list(menge.order_by(*angelegt, "pk").values_list("pk", *_stand_pfade(menge.model))[:300])
    rest = {zeile[0]: set(enumerate(zeile[1:])) for zeile in zeilen}
    gewaehlt: list[Any] = []
    gesehen: set[tuple[int, Any]] = set()
    while rest and len(gewaehlt) < VERSUCHE:
        # max nimmt bei Gleichstand das zuerst angelegte
        naechstes = max(rest, key=lambda pk: len(rest[pk] - gesehen))
        gesehen |= rest.pop(naechstes)
        gewaehlt.append(naechstes)
    objekte = menge.in_bulk(gewaehlt)
    return [objekte[pk] for pk in gewaehlt]


@dataclass
class Seite:
    """Objekte von A oder B je Modell, fehlende baut ``Bauer``."""

    mandanten: dict[str, Any]
    konto: User
    vorgaben: dict[str, Callable[[], dict[str, Any]]] = field(default_factory=dict)
    gebaut: dict[type[Model], Model | None] = field(default_factory=dict)
    fehler: dict[str, str] = field(default_factory=dict)
    auswahl: dict[type[Model], list[Model]] = field(default_factory=dict)

    def __post_init__(self) -> None:
        self.vorhanden = finder(self.mandanten, self.konto)
        self.bauer = Bauer(self.vorhanden, self.vorgaben)

    def objekte(self, modell: type[Model]) -> list[Model]:
        """Objekte für die Gegenprobe; jeder Aufruf wird zurückgerollt, deshalb genügt es, einmal nachzusehen."""
        if modell not in self.auswahl:
            self.auswahl[modell] = self._suchen(modell)
        return self.auswahl[modell]

    def _suchen(self, modell: type[Model]) -> list[Model]:
        if modell in GEMEINSAME_MODELLE:
            return _auswahl(modell._base_manager.all())
        eigenes = self.vorhanden(modell)
        for bereich, pfade in PFADE.items():
            if modell in pfade:
                gefunden = _auswahl(modell._base_manager.filter(**{pfade[modell]: self.mandanten[bereich]}))
                if eigenes in gefunden:
                    # Das eigene Konto zuerst: Manches darf jede Person nur an sich selbst
                    gefunden = [eigenes, *(o for o in gefunden if o != eigenes)]
                # Dazu ein neues, das dem eigenen Konto gehört (eigene Notiz, eigener Kommentar)
                neu = self._bauen(modell, pfade[modell].split("__")[0])
                return [*gefunden, neu] if neu is not None else gefunden
        return [eigenes] if eigenes is not None else []

    def _bauen(self, modell: type[Model], pflicht: str) -> Model | None:
        if modell not in self.gebaut:
            try:
                self.gebaut[modell] = self.bauer.bauen(modell, pflicht=pflicht)
            except Exception as fehler:  # noqa: BLE001 – dann bleibt es bei den vorhandenen Objekten
                self.gebaut[modell] = None
                self.fehler[modell.__name__] = f"{type(fehler).__name__}: {str(fehler)[:160]}"
        return self.gebaut[modell]


def zusammengehoerig[S](seite: Seite, modelle: dict[S, type[Model]]) -> Iterator[dict[S, Model]]:
    """Zusammengehörige Objekte einer Seite: ein Objekt gibt den Ton an, die übrigen folgen seinen Fremdschlüsseln."""
    vorrat = {stelle: seite.objekte(modell) for stelle, modell in modelle.items()}
    if not modelle or any(not objekte for objekte in vorrat.values()):
        return
    fuehrend = max(
        modelle,
        key=lambda p: sum(eltern_von(vorrat[p][0], [m]) is not None for q, m in modelle.items() if q != p),
    )
    for nummer, objekt in enumerate(vorrat[fuehrend]):
        satz = {fuehrend: objekt}
        for stelle, modell in modelle.items():
            if stelle != fuehrend:
                objekte = vorrat[stelle]
                satz[stelle] = eltern_von(objekt, [modell]) or objekte[min(nummer, len(objekte) - 1)]
        yield satz
