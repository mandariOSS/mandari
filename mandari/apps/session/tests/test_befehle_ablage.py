# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Ablage mit DMS-Schnittstelle als Befehle (Issue #154, ``apps/session/befehle/ablage.py``).

Aktenplan und Zuordnungsregeln, automatische Akten, freie Ordner, Ablegen und Einordnen, Fachregeln der Ablage, der
Schreibschutz übergebener Dokumente (auch über die Befehle der Anlagen), die Sichtbarkeit nach der zentralen Prüfung,
das Änderungsprotokoll für den Feed und die Migration für den Bestand.
"""

from __future__ import annotations

import hashlib
import json
import uuid
from collections.abc import Iterator
from dataclasses import dataclass
from io import BytesIO, StringIO
from pathlib import Path
from typing import Any

import pytest
from django.core.cache import cache
from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.management import call_command
from django.core.management.base import CommandError as BefehlFehler
from django.utils import timezone

from apps.session.ablage import aenderungen, akten, einstellungen, fuehrung
from apps.session.befehle import ablage as ab
from apps.session.befehle import anlagen as an
from apps.session.models import (
    AKTE_GREMIUM,
    AKTE_ORDNER,
    AKTE_SITZUNG,
    AKTE_VORGANG,
    ENDGUELTIG,
    ENTWURF,
    FUEHRT_DMS,
    FUEHRT_MANDARI,
    IN_UEBERGABE,
    SessionAblageAenderung,
    SessionAblageEinstellung,
    SessionAgendaItem,
    SessionAkte,
    SessionAktenplanEintrag,
    SessionAuditLog,
    SessionFile,
    SessionMeeting,
    SessionOrganization,
    SessionPaper,
    SessionTenant,
)
from apps.session.oparl_publication import visible_files
from apps.session.rechte.pruefung import zugriff_fuer
from hub.api.changes import CursorExpiredError
from hub.api.http import BadRequestError
from hub.commands import Command, CommandError, get_dispatcher

from .befehle_hilfen import angemeldet, api, konto, pruefe_ablehnungen, pruefe_freigabe

pytestmark = pytest.mark.django_db

ALLE = [
    (ab.PLAN_ANLEGEN, ab.plan_anlegen),
    (ab.PLAN_AENDERN, ab.plan_aendern),
    (ab.PLAN_LOESCHEN, ab.plan_loeschen),
    (ab.REGEL_ANLEGEN, ab.regel_anlegen),
    (ab.REGEL_LOESCHEN, ab.regel_loeschen),
    (ab.AKTE_ANLEGEN, ab.akte_anlegen),
    (ab.AKTE_AENDERN, ab.akte_aendern),
    (ab.AKTE_LOESCHEN, ab.akte_loeschen),
    (ab.ABLEGEN, ab.ablegen),
    (ab.EINORDNEN, ab.einordnen),
    (ab.ABLAGE_EINSTELLEN, ab.ablage_einstellen),
]
#: Alle Rechte der Verwaltung für die Ablage
VERWALTUNG: dict[str, bool] = {
    "can_manage_settings": True,
    "can_edit_papers": True,
    "can_edit_meetings": True,
    "can_view_non_public_papers": True,
    "can_view_non_public_meetings": True,
}


@pytest.fixture(autouse=True)
def _cache() -> Iterator[None]:
    cache.clear()
    yield
    cache.clear()


@pytest.fixture
def media(settings: Any, tmp_path: Path) -> Path:
    settings.MEDIA_ROOT = str(tmp_path)
    return tmp_path


@dataclass
class Welt:
    tenant: SessionTenant
    fremd: SessionTenant
    gremium: SessionOrganization
    vorlage: SessionPaper
    sitzung: SessionMeeting
    verwaltung: Any

    def befehl(self, name: str, inhalt: dict[str, Any], dateien: dict[str, Any] | None = None, user: Any = None) -> Any:
        """Befehl im selben Prozess (wie die Oberfläche); ``CommandError`` bei Ablehnung."""
        return get_dispatcher().dispatch(
            Command(
                name=name,
                version=1,
                body=inhalt,
                idempotency_key=str(uuid.uuid4()),
                tenant_ref=f"session:{self.tenant.pk}",
                actor_ref=f"user:{(user or self.verwaltung[0]).pk}",
                attachments=dateien or {},
            )
        )

    def akte(self, objekt: Any) -> SessionAkte:
        return SessionAkte.objects.get(**{_FELD[type(objekt)]: objekt})

    def ordner(self, titel: str = "Satzungen") -> SessionAkte:
        return SessionAkte.objects.get(pk=self.befehl(ab.AKTE_ANLEGEN, {"titel": titel}).aggregate_id)

    def ablegen(
        self, akte: SessionAkte, name: str = "Hauptsatzung.txt", inhalt: bytes = b"SATZUNG", **felder: Any
    ) -> SessionFile:
        angabe = _angabe(name, inhalt)
        quittung = self.befehl(
            ab.ABLEGEN, {"record": str(akte.pk), "upload": angabe, **felder}, {angabe["sha256"]: BytesIO(inhalt)}
        )
        return SessionFile.objects.get(pk=quittung.aggregate_id)


_FELD = {SessionPaper: "paper", SessionMeeting: "meeting", SessionOrganization: "organization"}


@pytest.fixture
def welt(media: Path) -> Welt:
    tenant = SessionTenant.objects.create(name="Stadt Musterstadt", slug="musterstadt")
    fremd = SessionTenant.objects.create(name="Stadt Fremdstadt", slug="fremdstadt")
    gremium = SessionOrganization.objects.create(tenant=tenant, name="Bauausschuss")
    vorlage = SessionPaper.objects.create(
        tenant=tenant,
        name="Radweg Hauptstraße",
        reference="V/2026/001",
        paper_type="proposal",
        main_organization=gremium,
        status="approved",
    )
    sitzung = SessionMeeting.objects.create(
        tenant=tenant, name="Bauausschuss", organization=gremium, start=timezone.now(), is_public=True
    )
    return Welt(tenant, fremd, gremium, vorlage, sitzung, konto(tenant, **VERWALTUNG))


def _angabe(name: str, inhalt: bytes) -> dict[str, Any]:
    return {"name": name, "size": len(inhalt), "sha256": hashlib.sha256(inhalt).hexdigest()}


def _anlage(welt: Welt, **felder: Any) -> SessionFile:
    """Anlage an der Vorlage (ohne Inhalt; für Metadaten und Schreibschutz genügt der Datensatz)."""
    return SessionFile.objects.create(
        tenant=welt.tenant, paper=welt.vorlage, name="gutachten.txt", mime_type="text/plain", size=9, **felder
    )


def _fehler(aufruf: Any) -> CommandError:
    with pytest.raises(CommandError) as fehler:
        aufruf()
    return fehler.value


# =============================================================================
# Freigabe und gemeinsame Ablehnungen
# =============================================================================


@pytest.mark.parametrize(("name", "fachfunktion"), ALLE)
def test_handler_ist_die_fachfunktion_und_freigegeben(name: str, fachfunktion: Any) -> None:
    pruefe_freigabe(name, fachfunktion)


@pytest.mark.parametrize("name", [name for name, _ in ALLE])
def test_ablehnungen_jedes_befehls(welt: Welt, name: str) -> None:
    pruefe_ablehnungen(welt.tenant, welt.fremd, name, is_admin=True)


# =============================================================================
# Automatische Akten
# =============================================================================


def test_akten_entstehen_mit_vorlage_sitzung_und_gremium(welt: Welt) -> None:
    assert welt.akte(welt.vorlage).art == AKTE_VORGANG
    assert welt.akte(welt.sitzung).art == AKTE_SITZUNG
    assert welt.akte(welt.gremium).art == AKTE_GREMIUM
    assert {a.tenant_id for a in SessionAkte.objects.all()} == {welt.tenant.pk}
    assert akten.titel(welt.akte(welt.vorlage)) == "V/2026/001 Radweg Hauptstraße"
    assert akten.titel(welt.akte(welt.gremium)) == "Bauausschuss"

    # Bestände an den Signalen vorbei: der Verwaltungsbefehl legt die fehlenden an, einmal
    welt.akte(welt.vorlage).delete()
    ausgabe = StringIO()
    call_command("session_akten_anlegen", "--mandant", welt.tenant.slug, stdout=ausgabe)
    assert ausgabe.getvalue().strip() == "1 Akten angelegt."
    assert akten.fehlende_anlegen() == 0
    neu = welt.akte(welt.vorlage)
    assert neu.art == AKTE_VORGANG
    # … und das angebundene DMS erfährt sie über den Feed
    letzter = SessionAblageAenderung.objects.filter(tenant=welt.tenant).latest("id")
    assert (letzter.art, letzter.objekt, letzter.aktion) == (aenderungen.AKTE, neu.pk, aenderungen.GEAENDERT)
    with pytest.raises(BefehlFehler):
        call_command("session_akten_anlegen", "--mandant", "nirgendwo")


def test_akte_eines_dokuments(welt: Welt) -> None:
    top = SessionAgendaItem.objects.create(meeting=welt.sitzung, number="1", order=1, name="Radweg")
    an_top = SessionFile.objects.create(tenant=welt.tenant, agenda_item=top, name="karte.txt", size=1)
    an_vorlage_und_top = SessionFile.objects.create(
        tenant=welt.tenant, paper=welt.vorlage, agenda_item=top, name="plan.txt", size=1
    )
    ordner = welt.ordner()
    abgelegt = welt.ablegen(ordner)

    assert akten.akte_von(an_top) == welt.akte(welt.sitzung)
    assert akten.akte_von(an_vorlage_und_top) == welt.akte(welt.vorlage)
    assert akten.akte_von(abgelegt) == ordner
    alle = {d.pk for d in akten.alle_dokumente(welt.akte(welt.sitzung))}
    assert alle == {an_top.pk}


# =============================================================================
# Aktenplan und Zuordnungsregeln
# =============================================================================


def test_aktenplan_anlegen_aendern_loeschen_ueber_die_schnittstelle(welt: Welt) -> None:
    user = welt.verwaltung[0]
    antwort = api(user, welt.tenant, ab.PLAN_ANLEGEN, {"kennzeichen": " 022.30 ", "titel": "Ratsangelegenheiten"})
    assert antwort.status_code == 201, antwort.content
    eintrag = SessionAktenplanEintrag.objects.get(pk=antwort.json()["aggregate_id"])
    assert (eintrag.kennzeichen, eintrag.titel, eintrag.aussonderung, eintrag.is_active) == (
        "022.30",
        "Ratsangelegenheiten",
        "bewerten",
        True,
    )
    assert SessionAuditLog.objects.filter(object_id=eintrag.pk, action="create").exists()

    # Kennzeichen je Mandant eindeutig: 422 am Feld
    antwort = api(user, welt.tenant, ab.PLAN_ANLEGEN, {"kennzeichen": "022.30", "titel": "Doppelt"})
    assert antwort.status_code == 422
    assert antwort.json()["errors"] == [{"pointer": "/kennzeichen", "detail": ab.KENNZEICHEN_VERGEBEN}]
    # … in einem anderen Mandanten frei
    anderswo, _ = konto(welt.fremd, can_manage_settings=True)
    assert api(anderswo, welt.fremd, ab.PLAN_ANLEGEN, {"kennzeichen": "022.30", "titel": "X"}).status_code == 201

    # Ändern: nur die genannten Felder
    antwort = api(
        user, welt.tenant, ab.PLAN_AENDERN, {"file_plan": str(eintrag.pk), "aufbewahrung_jahre": 30, "is_active": False}
    )
    assert antwort.status_code == 201, antwort.content
    eintrag.refresh_from_db()
    assert (eintrag.titel, eintrag.aufbewahrung_jahre, eintrag.is_active) == ("Ratsangelegenheiten", 30, False)

    # Einträge eines anderen Mandanten sind unbekannt
    fremder = SessionAktenplanEintrag.objects.get(tenant=welt.fremd)
    antwort = api(user, welt.tenant, ab.PLAN_LOESCHEN, {"file_plan": str(fremder.pk)})
    assert antwort.status_code == 404

    antwort = api(user, welt.tenant, ab.PLAN_LOESCHEN, {"file_plan": str(eintrag.pk)})
    assert antwort.status_code == 201
    assert not SessionAktenplanEintrag.objects.filter(pk=eintrag.pk).exists()


def test_regeln_ordnen_akten_ein_genaueste_regel_gewinnt(welt: Welt) -> None:
    def eintrag(kennzeichen: str, **felder: Any) -> SessionAktenplanEintrag:
        quittung = welt.befehl(ab.PLAN_ANLEGEN, {"kennzeichen": kennzeichen, "titel": kennzeichen, **felder})
        return SessionAktenplanEintrag.objects.get(pk=quittung.aggregate_id)

    def regel(ziel: SessionAktenplanEintrag, aktenart: str, **felder: Any) -> str:
        return str(
            welt.befehl(ab.REGEL_ANLEGEN, {"file_plan": str(ziel.pk), "aktenart": aktenart, **felder}).aggregate_id
        )

    allgemein = eintrag("022.00", aufbewahrung_jahre=30)
    antraege = eintrag("022.10")
    bauausschuss = eintrag("022.20")
    genau = eintrag("022.30")
    sitzungen = eintrag("022.40")
    regel(allgemein, AKTE_VORGANG)
    regel(antraege, AKTE_VORGANG, paper_type="proposal")
    regel(bauausschuss, AKTE_VORGANG, organization=str(welt.gremium.pk))
    genau_regel = regel(genau, AKTE_VORGANG, paper_type="proposal", organization=str(welt.gremium.pk))
    regel(sitzungen, AKTE_SITZUNG)

    vorgang, sitzung, gremium = welt.akte(welt.vorlage), welt.akte(welt.sitzung), welt.akte(welt.gremium)

    def zeichen(akte: SessionAkte) -> str:
        akte.refresh_from_db()
        return akten.Regelwerk.laden(welt.tenant).aktenzeichen(akte)

    assert (zeichen(vorgang), zeichen(sitzung), zeichen(gremium)) == ("022.30", "022.40", "")
    assert zeichen(welt.ordner()) == ""

    # Vorlagenart wiegt mehr als Gremium; Regeln inaktiver Einträge zählen nicht
    welt.befehl(ab.PLAN_AENDERN, {"file_plan": str(genau.pk), "is_active": False})
    assert zeichen(vorgang) == "022.10"
    welt.befehl(ab.REGEL_LOESCHEN, {"file_plan_rule": genau_regel})
    welt.befehl(ab.PLAN_LOESCHEN, {"file_plan": str(antraege.pk)})  # Regeln des Eintrags gehen mit
    assert zeichen(vorgang) == "022.20"

    # Von Hand vor Regel; ``null`` wieder nach Regel; Aufbewahrung des Eintrags gilt für Akte und Dokument
    welt.befehl(ab.AKTE_AENDERN, {"record": str(vorgang.pk), "file_plan": str(allgemein.pk)})
    assert zeichen(vorgang) == "022.00"
    regelwerk = akten.Regelwerk.laden(welt.tenant)
    anlage = _anlage(welt)
    assert (regelwerk.aufbewahrung(vorgang), regelwerk.aufbewahrung(vorgang, anlage)) == (30, 30)
    welt.befehl(ab.AKTE_AENDERN, {"record": str(vorgang.pk), "aufbewahrung_jahre": 10})
    welt.befehl(ab.EINORDNEN, {"file": str(anlage.pk), "aufbewahrung_jahre": 5})
    vorgang.refresh_from_db()
    anlage.refresh_from_db()
    assert (regelwerk.aufbewahrung(vorgang), regelwerk.aufbewahrung(vorgang, anlage)) == (10, 5)
    welt.befehl(ab.AKTE_AENDERN, {"record": str(vorgang.pk), "file_plan": None})
    assert zeichen(vorgang) == "022.20"

    # Gelöschter Eintrag: Akten mit Zuordnung von Hand folgen wieder den Regeln
    welt.befehl(ab.AKTE_AENDERN, {"record": str(vorgang.pk), "file_plan": str(sitzungen.pk)})
    welt.befehl(ab.PLAN_LOESCHEN, {"file_plan": str(sitzungen.pk)})
    vorgang.refresh_from_db()
    assert (vorgang.aktenplan_id, zeichen(vorgang), zeichen(sitzung)) == (None, "022.20", "")


def test_regeln_ablehnungen(welt: Welt) -> None:
    eintrag = SessionAktenplanEintrag.objects.create(tenant=welt.tenant, kennzeichen="1", titel="Eins")
    user = welt.verwaltung[0]

    def regel(**inhalt: Any) -> Any:
        return api(user, welt.tenant, ab.REGEL_ANLEGEN, {"file_plan": str(eintrag.pk), **inhalt})

    antwort = regel(aktenart=AKTE_SITZUNG, paper_type="proposal")
    assert antwort.json()["errors"] == [{"pointer": "/paper_type", "detail": ab.VORLAGENART_NUR_VORGANG}]
    fremdes = SessionOrganization.objects.create(tenant=welt.fremd, name="Rat Fremdstadt")
    antwort = regel(aktenart=AKTE_GREMIUM, organization=str(fremdes.pk))
    assert antwort.json()["errors"] == [{"pointer": "/organization", "detail": ab.GREMIUM_UNBEKANNT}]
    assert regel(aktenart=AKTE_GREMIUM).status_code == 201
    antwort = regel(aktenart=AKTE_GREMIUM)
    assert antwort.json()["errors"] == [{"pointer": "/aktenart", "detail": ab.REGEL_DOPPELT}]
    # Ordner stehen nie unter einer Regel (der Vertrag kennt die Art nicht)
    assert regel(aktenart=AKTE_ORDNER).status_code == 422

    # Nur mit „Einstellungen verwalten“
    sachbearbeitung, _ = konto(welt.tenant, can_edit_papers=True)
    antwort = api(sachbearbeitung, welt.tenant, ab.REGEL_ANLEGEN, {"file_plan": str(eintrag.pk), "aktenart": "vorgang"})
    assert antwort.status_code == 403


# =============================================================================
# Ordner, Ablegen, Einordnen
# =============================================================================


def test_ordner_anlegen_aendern_loeschen(welt: Welt) -> None:
    user = welt.verwaltung[0]
    antwort = api(user, welt.tenant, ab.AKTE_ANLEGEN, {"titel": " Satzungen ", "aufbewahrung_jahre": 30})
    assert antwort.status_code == 201, antwort.content
    ordner = SessionAkte.objects.get(pk=antwort.json()["aggregate_id"])
    assert (ordner.art, ordner.titel, ordner.aufbewahrung_jahre) == (AKTE_ORDNER, "Satzungen", 30)
    assert SessionAuditLog.objects.filter(object_id=ordner.pk, action="create").exists()

    antwort = api(user, welt.tenant, ab.AKTE_AENDERN, {"record": str(ordner.pk), "titel": "Ortsrecht"})
    assert antwort.status_code == 201
    ordner.refresh_from_db()
    assert ordner.titel == "Ortsrecht"

    # Akten mit Bezug heißen wie ihr Objekt und bleiben mit ihm
    vorgang = welt.akte(welt.vorlage)
    antwort = api(user, welt.tenant, ab.AKTE_AENDERN, {"record": str(vorgang.pk), "titel": "Anders"})
    assert antwort.json()["errors"] == [{"pointer": "/titel", "detail": ab.NUR_ORDNER_TITEL}]
    antwort = api(user, welt.tenant, ab.AKTE_LOESCHEN, {"record": str(vorgang.pk)})
    assert (antwort.status_code, antwort.json()["detail"]) == (409, ab.NUR_ORDNER_LOESCHEN)

    # Nur leere Ordner
    dokument = welt.ablegen(ordner)
    antwort = api(user, welt.tenant, ab.AKTE_LOESCHEN, {"record": str(ordner.pk)})
    assert (antwort.status_code, antwort.json()["detail"]) == (409, ab.ORDNER_NICHT_LEER)
    welt.befehl(an.LOESCHEN, {"file": str(dokument.pk)})
    assert api(user, welt.tenant, ab.AKTE_LOESCHEN, {"record": str(ordner.pk)}).status_code == 201
    assert not SessionAkte.objects.filter(pk=ordner.pk).exists()


def test_ablegen_und_einordnen(welt: Welt) -> None:
    ordner = welt.ordner()
    dokument = welt.ablegen(ordner, dokumentart="satzung")
    assert (dokument.akte_id, dokument.is_public, dokument.dokumentart, dokument.version) == (
        ordner.pk,
        False,
        "satzung",
        1,
    )
    assert dokument.created_by_id == welt.verwaltung[1].pk
    with dokument.file.open("rb") as handle:
        assert handle.read() == b"SATZUNG"
    assert (akten.dokumentart(dokument), akten.status(dokument), akten.vertraulichkeit(dokument)) == (
        "satzung",
        ENTWURF,
        "nichtoeffentlich",
    )

    # Nur in Gremienakten und Ordnern
    fehler = _fehler(lambda: welt.ablegen(welt.akte(welt.vorlage)))
    assert fehler.problem.detail == ab.NUR_ABLAGE_AKTEN

    # Einordnen: Akte, Dokumentart, Status, Frist
    gremienakte = welt.akte(welt.gremium)
    quittung = welt.befehl(
        ab.EINORDNEN,
        {"file": str(dokument.pk), "record": str(gremienakte.pk), "dokumentart": "", "ablage_status": ENDGUELTIG},
    )
    assert quittung.data == {"felder": ["akte", "dokumentart", "ablage_status"]}
    dokument.refresh_from_db()
    assert (dokument.akte_id, akten.dokumentart(dokument), akten.status(dokument)) == (
        gremienakte.pk,
        "sonstiges",
        ENDGUELTIG,
    )
    fehler = _fehler(
        lambda: welt.befehl(ab.EINORDNEN, {"file": str(dokument.pk), "record": str(welt.akte(welt.sitzung).pk)})
    )
    assert fehler.problem.detail == ab.NUR_ABLAGE_AKTEN

    # Anlagen gehören zur Akte ihres Bezugs; Metadaten gehen
    anlage = _anlage(welt)
    fehler = _fehler(lambda: welt.befehl(ab.EINORDNEN, {"file": str(anlage.pk), "record": str(ordner.pk)}))
    assert fehler.problem.detail == ab.NICHT_VERSCHIEBBAR
    welt.befehl(ab.EINORDNEN, {"file": str(anlage.pk), "dokumentart": "vorlage"})
    anlage.refresh_from_db()
    # Die Vorlage ist freigegeben: Ihre Anlagen sind endgültig
    assert (anlage.dokumentart, akten.status(anlage)) == ("vorlage", ENDGUELTIG)

    # Abgelegte Dokumente stehen nie in OParl, auch öffentlich
    oeffentlich = welt.ablegen(ordner, name="aushang.txt", inhalt=b"AUSHANG", vertraulichkeit="oeffentlich")
    assert oeffentlich.is_public
    assert oeffentlich.pk not in set(visible_files(welt.tenant).values_list("pk", flat=True))  # type: ignore[no-untyped-call]


def test_ablegen_ueber_die_schnittstelle_mit_datei(welt: Welt) -> None:
    ordner = welt.ordner()
    inhalt = {"record": str(ordner.pk), "upload": _angabe("go.txt", b"GO"), "dokumentart": "geschaeftsordnung"}
    antwort = angemeldet(welt.verwaltung[0]).post(
        f"/api/mandari/v1/session/{welt.tenant.slug}/befehle/{ab.ABLEGEN}/v1",
        data={"body": json.dumps(inhalt), "attachment": SimpleUploadedFile("go.txt", b"GO", content_type="text/plain")},
        headers={"Idempotency-Key": str(uuid.uuid4())},
    )
    assert antwort.status_code == 201, antwort.content
    dokument = SessionFile.objects.get(pk=antwort.json()["aggregate_id"])
    assert (dokument.akte_id, dokument.dokumentart) == (ordner.pk, "geschaeftsordnung")


# =============================================================================
# Schreibschutz im Phasenmodell
# =============================================================================


def test_schreibschutz_waehrend_und_nach_der_uebergabe(welt: Welt) -> None:
    ordner = welt.ordner()
    dokument = welt.ablegen(ordner)
    fuehrung.uebergabe_beginnen(dokument)

    def abgelehnt(befehl: str, inhalt: dict[str, Any], dateien: dict[str, Any] | None = None) -> CommandError:
        return _fehler(lambda: welt.befehl(befehl, {"file": str(dokument.pk), **inhalt}, dateien))

    neu = _angabe("v2.txt", b"FASSUNG 2")
    dateien = {neu["sha256"]: BytesIO(b"FASSUNG 2")}
    assert abgelehnt(ab.EINORDNEN, {"dokumentart": "satzung"}).problem.status == 409
    assert abgelehnt(an.AENDERN, {"name": "anders.txt"}).problem.detail == fuehrung.SCHREIBGESCHUETZT
    assert abgelehnt(an.LOESCHEN, {}).problem.detail == fuehrung.SCHREIBGESCHUETZT
    assert abgelehnt(an.ERSETZEN, {"upload": neu}, dateien).problem.detail == fuehrung.UEBERGABE_LAEUFT
    # Öffentlich oder nicht bleibt umstellbar (betrifft nur die Veröffentlichung in mandari)
    welt.befehl(an.AENDERN, {"file": str(dokument.pk), "is_public": True})

    fuehrung.uebergeben(dokument, kennung="workspace://SpacesStore/4711", adresse="https://dms.example.org/d/4711")
    dokument.refresh_from_db()
    assert (dokument.fuehrung, dokument.dms_kennung, dokument.uebergeben_fassung) == (
        FUEHRT_DMS,
        "workspace://SpacesStore/4711",
        1,
    )
    assert akten.dms_link(dokument) == "https://dms.example.org/d/4711"
    assert akten.status(dokument) == ENDGUELTIG
    assert abgelehnt(an.AENDERN, {"name": "anders.txt"}).problem.status == 409

    # Änderung nur als neue Fassung: danach führt wieder mandari, die Kennung der übergebenen Fassung bleibt
    welt.befehl(an.ERSETZEN, {"file": str(dokument.pk), "upload": neu}, dateien)
    dokument.refresh_from_db()
    assert (dokument.version, dokument.fuehrung, dokument.dms_kennung) == (
        2,
        FUEHRT_MANDARI,
        "workspace://SpacesStore/4711",
    )
    assert fuehrung.wartet_auf_uebergabe(dokument)
    welt.befehl(ab.EINORDNEN, {"file": str(dokument.pk), "dokumentart": "satzung"})


def test_fuehrung_uebergaenge_und_dms_link(welt: Welt) -> None:
    dokument = _anlage(welt)
    with pytest.raises(fuehrung.FuehrungError):
        fuehrung.uebergeben(dokument, kennung="x")
    fuehrung.uebergabe_beginnen(dokument)
    assert dokument.fuehrung == IN_UEBERGABE
    with pytest.raises(fuehrung.FuehrungError):
        fuehrung.uebergeben(dokument, kennung="  ")
    fuehrung.uebergeben(dokument, kennung="4711", adresse="javascript:alert(1)")
    assert akten.dms_link(dokument) == ""
    dokument.dms_adresse = "http://dms.example.org/d/4711"
    assert akten.dms_link(dokument) == ""


# =============================================================================
# Sichtbarkeit und Rechte
# =============================================================================


def test_sichtbarkeit_der_akten(welt: Welt) -> None:
    noe_vorlage = SessionPaper.objects.create(tenant=welt.tenant, name="Grundstück", is_public=False, status="approved")
    entwurf = SessionPaper.objects.create(tenant=welt.tenant, name="Entwurf", status="draft")
    noe_sitzung = SessionMeeting.objects.create(
        tenant=welt.tenant, name="Personal", organization=welt.gremium, start=timezone.now(), is_public=False
    )
    ordner = welt.ordner()
    oeffentlich = welt.ablegen(ordner, name="aushang.txt", inhalt=b"A", vertraulichkeit="oeffentlich")
    intern = welt.ablegen(ordner, name="vermerk.txt", inhalt=b"V")

    def sichtbar(**rechte: Any) -> set[Any]:
        _, session_user = konto(welt.tenant, **rechte)
        return set(akten.sichtbare_akten(welt.tenant, zugriff_fuer(session_user)).values_list("pk", flat=True))

    nur_sitzungen = sichtbar(can_view_papers=False)
    assert nur_sitzungen == {welt.akte(welt.sitzung).pk, welt.akte(welt.gremium).pk, ordner.pk}
    alles_oeffentliche = sichtbar()
    # Wie in der Vorlagenliste: öffentliche Vorlagen auch im Entwurf, Nichtöffentliches nur mit dem NÖ-Recht
    assert {welt.akte(welt.vorlage).pk, welt.akte(entwurf).pk} <= alles_oeffentliche
    assert not {welt.akte(noe_vorlage).pk, welt.akte(noe_sitzung).pk} & alles_oeffentliche
    mit_noe = sichtbar(can_view_non_public_papers=True, can_view_non_public_meetings=True)
    assert {welt.akte(noe_vorlage).pk, welt.akte(noe_sitzung).pk} <= mit_noe
    assert sichtbar(can_view_papers=False, can_view_meetings=False) == set()

    # Abgelegte Dokumente wie Anlagen an einer Vorlage: Nichtöffentliches nur mit dem NÖ-Recht für Vorlagen
    assert set(akten.dokumente(ordner, {"view_papers"})) == {oeffentlich}
    assert set(akten.dokumente(ordner, {"view_papers", "view_non_public_papers"})) == {oeffentlich, intern}
    assert set(akten.dokumente(ordner, {"view_meetings"})) == set()


def test_rechte_je_aktenart(welt: Welt) -> None:
    noe_vorlage = SessionPaper.objects.create(tenant=welt.tenant, name="Grundstück", is_public=False, status="approved")
    nur_sitzungen, _ = konto(welt.tenant, can_edit_meetings=True)
    nur_vorlagen, _ = konto(welt.tenant, can_edit_papers=True)

    # Vorgangsakten nur mit „Vorlagen bearbeiten“, Sitzungsakten nur mit „Sitzungen bearbeiten“
    vorgang = str(welt.akte(welt.vorlage).pk)
    antwort = api(nur_sitzungen, welt.tenant, ab.AKTE_AENDERN, {"record": vorgang, "aufbewahrung_jahre": 3})
    assert (antwort.status_code, antwort.json()["detail"]) == (403, ab.FEHLENDES_RECHT)
    sitzung = str(welt.akte(welt.sitzung).pk)
    assert (
        api(nur_sitzungen, welt.tenant, ab.AKTE_AENDERN, {"record": sitzung, "aufbewahrung_jahre": 3}).status_code
        == 201
    )
    assert (
        api(nur_vorlagen, welt.tenant, ab.AKTE_AENDERN, {"record": sitzung, "aufbewahrung_jahre": 3}).status_code == 403
    )
    # Nichtöffentliche Vorgangsakte ohne NÖ-Recht: unbekannt
    noe = str(welt.akte(noe_vorlage).pk)
    antwort = api(nur_vorlagen, welt.tenant, ab.AKTE_AENDERN, {"record": noe, "aufbewahrung_jahre": 3})
    assert (antwort.status_code, antwort.json()["detail"]) == (404, ab.AKTE_UNBEKANNT)
    # Ordner mit einem der beiden Rechte; Akten anderer Mandanten sind unbekannt
    assert api(nur_sitzungen, welt.tenant, ab.AKTE_ANLEGEN, {"titel": "Schriftverkehr"}).status_code == 201
    fremder = SessionAkte.objects.create(tenant=welt.fremd, art=AKTE_ORDNER, titel="Fremd")
    antwort = api(welt.verwaltung[0], welt.tenant, ab.AKTE_AENDERN, {"record": str(fremder.pk), "titel": "X"})
    assert antwort.status_code == 404


# =============================================================================
# Fachregeln der Ablage
# =============================================================================


def test_fachregeln_der_ablage(welt: Welt) -> None:
    user = welt.verwaltung[0]
    assert not einstellungen.eingerichtet(welt.tenant)
    antwort = api(user, welt.tenant, ab.ABLAGE_EINSTELLEN, {"ziel": "cmis", "zeitpunkt_vorlage": "beschluss"})
    assert antwort.status_code == 201, antwort.content
    einstellung = SessionAblageEinstellung.objects.get(tenant=welt.tenant)
    assert (einstellung.ziel, einstellung.zeitpunkt_vorlage, einstellung.zeitpunkt_niederschrift) == (
        "cmis",
        "beschluss",
        "genehmigung",
    )
    assert einstellung.kopie_loeschen_monate is None
    assert einstellungen.eingerichtet(welt.tenant)
    assert einstellungen.adapter(einstellung) == "dms.cmis"
    protokoll = SessionAuditLog.objects.get(object_id=einstellung.pk, action="update")
    assert set(protokoll.changes) >= {"ziel", "zeitpunkt_vorlage"}

    antwort = api(user, welt.tenant, ab.ABLAGE_EINSTELLEN, {"ziel": "abholen", "kopie_loeschen_monate": 24})
    assert antwort.status_code == 201
    einstellung = SessionAblageEinstellung.objects.get(tenant=welt.tenant)
    assert (einstellung.ziel, einstellung.zeitpunkt_vorlage, einstellung.kopie_loeschen_monate) == (
        "abholen",
        "beschluss",
        24,
    )
    assert einstellungen.adapter(einstellung) is None

    # Der Vertrag begrenzt die Frist und die Werte
    assert api(user, welt.tenant, ab.ABLAGE_EINSTELLEN, {"ziel": "", "kopie_loeschen_monate": 0}).status_code == 422
    assert api(user, welt.tenant, ab.ABLAGE_EINSTELLEN, {"ziel": "ftp"}).status_code == 422
    # Ohne DMS bleibt mandari führend
    assert api(user, welt.tenant, ab.ABLAGE_EINSTELLEN, {"ziel": ""}).status_code == 201
    assert not einstellungen.eingerichtet(welt.tenant)


# =============================================================================
# Änderungsprotokoll für den Feed
# =============================================================================


def test_aenderungsprotokoll_und_cursor(welt: Welt) -> None:
    anfang = aenderungen.lesen(welt.tenant, after=None)
    # Akten der Welt (Gremium, Vorlage, Sitzung) stehen schon drin
    assert {(e.art, e.objekt) for e in anfang.eintraege} >= {
        (aenderungen.AKTE, welt.akte(welt.vorlage).pk),
        (aenderungen.AKTE, welt.akte(welt.sitzung).pk),
        (aenderungen.AKTE, welt.akte(welt.gremium).pk),
    }
    assert not anfang.weitere

    ordner = welt.ordner()
    dokument = welt.ablegen(ordner)
    welt.befehl(an.LOESCHEN, {"file": str(dokument.pk)})
    welt.befehl(ab.AKTE_LOESCHEN, {"record": str(ordner.pk)})
    # Anhänge eingereichter Anträge ohne Vorlage gehören zu keiner Akte und zählen nicht
    SessionFile.objects.create(tenant=welt.tenant, name="ohne.txt", size=1)

    neu = aenderungen.lesen(welt.tenant, after=anfang.cursor)
    schritte = [(e.art, e.objekt, e.aktion) for e in neu.eintraege]
    assert (aenderungen.AKTE, ordner.pk, aenderungen.GEAENDERT) in schritte
    assert (aenderungen.DOKUMENT, dokument.pk, aenderungen.GEAENDERT) in schritte
    assert schritte[-2:] == [
        (aenderungen.DOKUMENT, dokument.pk, aenderungen.GELOESCHT),
        (aenderungen.AKTE, ordner.pk, aenderungen.GELOESCHT),
    ]
    assert aenderungen.lesen(welt.tenant, after=neu.cursor).eintraege == []

    # Seitenweise
    erste = aenderungen.lesen(welt.tenant, after=None, limit=2)
    assert (len(erste.eintraege), erste.weitere) == (2, True)
    # Ein Cursor gilt nur für seinen Mandanten; Unsinn ist ein Fehler der Anfrage
    with pytest.raises(CursorExpiredError):
        aenderungen.lesen(welt.fremd, after=neu.cursor)
    with pytest.raises(BadRequestError):
        aenderungen.lesen(welt.tenant, after="kein-cursor")
    assert SessionAblageAenderung.objects.filter(tenant=welt.fremd).count() == 0


def test_feed_meldet_abgeleitete_angaben(welt: Welt) -> None:
    """Titel, Aktenzeichen, Frist, Status und Vertraulichkeit folgen auch aus Fachobjekten und Aktenplan."""
    vorgang, sitzung, gremium = welt.akte(welt.vorlage), welt.akte(welt.sitzung), welt.akte(welt.gremium)
    anlage = _anlage(welt)
    an_sitzung = SessionFile.objects.create(tenant=welt.tenant, meeting=welt.sitzung, name="einladung.txt", size=1)
    top = SessionAgendaItem.objects.create(meeting=welt.sitzung, number="1", order=1, name="Radweg")
    an_top = SessionFile.objects.create(tenant=welt.tenant, agenda_item=top, name="karte.txt", size=1)
    stand = aenderungen.lesen(welt.tenant, after=None, limit=aenderungen.MAX_LIMIT).cursor

    def neu() -> set[tuple[str, uuid.UUID]]:
        nonlocal stand
        seite = aenderungen.lesen(welt.tenant, after=stand, limit=aenderungen.MAX_LIMIT)
        stand = seite.cursor
        return {(e.art, e.objekt) for e in seite.eintraege}

    AKTE, DOK = aenderungen.AKTE, aenderungen.DOKUMENT
    vorgang_mit_anlage = {(AKTE, vorgang.pk), (DOK, anlage.pk)}

    # Ohne Änderung eines beobachteten Felds: nichts (auch nicht mit dem entschlüsselten Namen)
    welt.vorlage.refresh_from_db()
    welt.vorlage.save()
    welt.sitzung.save(update_fields=["updated_at"])
    assert neu() == set()

    # Vorlage umbenannt, freigegeben: Akte (Titel) und Anlagen (Status)
    welt.vorlage.name = "Radweg Bahnhofstraße"
    welt.vorlage.save()
    assert neu() == vorgang_mit_anlage
    welt.vorlage.status = "draft"
    welt.vorlage.save(update_fields=["status"])
    assert neu() == vorgang_mit_anlage

    # Sitzung nichtöffentlich: Sitzungsakte und die Anlagen der Sitzung und ihrer TOPs
    welt.sitzung.is_public = False
    welt.sitzung.save()
    assert neu() == {(AKTE, sitzung.pk), (DOK, an_sitzung.pk), (DOK, an_top.pk)}
    # TOP nichtöffentlich: nur seine Anlagen
    top.is_public = False
    top.save()
    assert neu() == {(DOK, an_top.pk)}
    # Gremium umbenannt: nur der Titel der Gremienakte
    welt.gremium.name = "Ausschuss für Bauen"
    welt.gremium.save()
    assert neu() == {(AKTE, gremium.pk)}

    # Aktenplan: neue Regel, geänderter Eintrag, gelöschte Regel, gelöschter Eintrag
    quittung = welt.befehl(ab.PLAN_ANLEGEN, {"kennzeichen": "022.10", "titel": "Anträge"})
    eintrag = SessionAktenplanEintrag.objects.get(pk=quittung.aggregate_id)
    assert neu() == set()
    regel = welt.befehl(ab.REGEL_ANLEGEN, {"file_plan": str(eintrag.pk), "aktenart": AKTE_VORGANG})
    assert neu() == vorgang_mit_anlage
    welt.befehl(ab.PLAN_AENDERN, {"file_plan": str(eintrag.pk), "aufbewahrung_jahre": 30})
    assert neu() == vorgang_mit_anlage
    welt.befehl(ab.REGEL_LOESCHEN, {"file_plan_rule": str(regel.aggregate_id)})
    assert neu() == vorgang_mit_anlage
    welt.befehl(ab.AKTE_AENDERN, {"record": str(sitzung.pk), "file_plan": str(eintrag.pk)})
    assert neu() == {(AKTE, sitzung.pk), (DOK, an_sitzung.pk), (DOK, an_top.pk)}
    welt.befehl(ab.PLAN_LOESCHEN, {"file_plan": str(eintrag.pk)})
    assert neu() == {(AKTE, sitzung.pk), (DOK, an_sitzung.pk), (DOK, an_top.pk)}
    # Eine Akte nur mit einer DMS-Kennung: ihre Dokumente bleiben unberührt
    vorgang.refresh_from_db()
    vorgang.dms_kennung = "DMS-1"
    vorgang.save(update_fields=["dms_kennung", "updated_at"])
    assert neu() == {(AKTE, vorgang.pk)}


def test_regeln_eindeutig_auch_ohne_gremium(welt: Welt) -> None:
    from django.db import IntegrityError, transaction

    from apps.session.models import SessionAktenplanRegel

    eintrag = SessionAktenplanEintrag.objects.create(tenant=welt.tenant, kennzeichen="1", titel="Eins")
    anderer = SessionAktenplanEintrag.objects.create(tenant=welt.tenant, kennzeichen="2", titel="Zwei")
    SessionAktenplanRegel.objects.create(tenant=welt.tenant, eintrag=eintrag, aktenart=AKTE_VORGANG)
    with pytest.raises(IntegrityError), transaction.atomic():
        SessionAktenplanRegel.objects.create(tenant=welt.tenant, eintrag=anderer, aktenart=AKTE_VORGANG)
    SessionAktenplanRegel.objects.create(
        tenant=welt.tenant, eintrag=eintrag, aktenart=AKTE_VORGANG, organization=welt.gremium
    )
    with pytest.raises(IntegrityError), transaction.atomic():
        SessionAktenplanRegel.objects.create(
            tenant=welt.tenant, eintrag=anderer, aktenart=AKTE_VORGANG, organization=welt.gremium
        )
    # Die Datenbank entscheidet auch über den Befehl: 422 statt eines Serverfehlers
    fehler = _fehler(lambda: welt.befehl(ab.REGEL_ANLEGEN, {"file_plan": str(anderer.pk), "aktenart": AKTE_VORGANG}))
    assert (fehler.problem.status, fehler.problem.detail) == (422, ab.REGEL_DOPPELT)


def test_akte_aendern_schreibt_nur_die_genannten_felder(welt: Welt) -> None:
    ordner = welt.ordner()
    veraltet = SessionAkte.objects.get(pk=ordner.pk)
    welt.befehl(ab.AKTE_AENDERN, {"record": str(ordner.pk), "titel": "Ortsrecht"})
    # Ein zweiter Befehl, der die Akte vor dem ersten gelesen hätte, setzt den Titel nicht zurück
    veraltet.aufbewahrung_jahre = 30
    veraltet.save(update_fields=["aufbewahrung_jahre", "updated_at"])
    welt.befehl(ab.AKTE_AENDERN, {"record": str(ordner.pk), "aufbewahrung_jahre": 10})
    ordner.refresh_from_db()
    assert (ordner.titel, ordner.aufbewahrung_jahre) == ("Ortsrecht", 10)


def test_akten_nach_migrate_nachholen(welt: Welt) -> None:
    """Objekte, die ein älteres Image während des Deploys ohne Akte angelegt hat, bekommen sie nach ``migrate``."""
    welt.akte(welt.vorlage).delete()
    akten.post_migrate_anlegen(sender=None)
    assert welt.akte(welt.vorlage).art == AKTE_VORGANG
    akten.post_migrate_anlegen(sender=None)
    assert SessionAkte.objects.filter(paper=welt.vorlage).count() == 1
