# SPDX-License-Identifier: AGPL-3.0-or-later
"""Ausgangsadapter: Zustellprotokoll, Idempotenz, Wiederholung, Ablehnung, Probelauf, Anbindungen, Verbindung."""

from __future__ import annotations

import uuid
from datetime import timedelta
from typing import Any

import httpx
import pytest
from django.core.exceptions import ValidationError
from django.db import connection
from django.utils import timezone

from apps.events import registry
from apps.events.models import Event
from apps.events.registry import Delivery
from hub.adapters import anbindungen, ausgang, verbindung
from hub.adapters.ausgang import Nachricht, OutboundAdapter, Quittung, ZustellError
from hub.adapters.models import Anbindung, Zustellstatus, Zustellung


def _ereignis(mandant: str = "session:00000000-0000-0000-0000-000000000001") -> Event:
    return Event(
        event_id=uuid.uuid4(),
        type="test.zahlung.angeordnet",
        version=1,
        aggregate_type="Zahlung",
        aggregate_id=uuid.uuid4(),
        tenant_ref=mandant,
        visibility="intern",
        payload={},
    )


class Probeadapter(OutboundAdapter):
    name = "test.probe"
    types = ("test.zahlung.*",)

    def __init__(self) -> None:
        self.gesendet: list[Nachricht] = []
        self.fehler: list[BaseException] = []
        self.ohne_nachricht = False
        self.zurueck: list[tuple[str, Quittung]] = []
        self.abgewiesen: list[str] = []

    def transform(self, event: Event) -> Nachricht | None:
        if self.ohne_nachricht:
            return None
        return Nachricht(mandant=event.tenant_ref, inhalt={"betrag": "12.50", "iban": "geheim"})

    def deliver(self, nachricht: Nachricht) -> Quittung:
        if self.fehler:
            raise self.fehler.pop(0)
        self.gesendet.append(nachricht)
        return Quittung(referenz=f"BELEG-{len(self.gesendet)}", antwortcode=201)

    def zugestellt(self, event: Event, nachricht: Nachricht, quittung: Quittung) -> None:
        self.zurueck.append((nachricht.schluessel, quittung))

    def abgelehnt(self, event: Event, fehler: ZustellError) -> None:
        self.abgewiesen.append(fehler.code)


LIVE = Delivery(subscription="adapter.test.probe", shadow=False)


@pytest.fixture
def adapter(monkeypatch: pytest.MonkeyPatch) -> Probeadapter:
    monkeypatch.setattr(registry, "_REGISTRY", {})
    monkeypatch.setattr(ausgang, "_ADAPTER", {})
    eintrag = Probeadapter()
    ausgang.anmelden(eintrag)
    return eintrag


def test_anmelden_registriert_abonnement_in_der_warteschlange_adapter(adapter: Probeadapter) -> None:
    abo = registry.get("adapter.test.probe")
    assert abo.queue == "adapter"
    assert abo.transactional is False
    assert abo.types == ("test.zahlung.*",)
    assert ausgang.adapter("test.probe") is adapter


@pytest.mark.django_db
def test_zustellung_mit_protokoll_ohne_inhalte_und_nur_einmal(adapter: Probeadapter) -> None:
    ereignis = _ereignis()
    adapter.verarbeiten([ereignis], LIVE)
    adapter.verarbeiten([ereignis], LIVE)  # Nachspielen: nichts geht ein zweites Mal hinaus

    assert len(adapter.gesendet) == 1
    assert adapter.gesendet[0].schluessel == str(ereignis.event_id)
    zeile = Zustellung.objects.get()
    assert zeile.status == Zustellstatus.ZUGESTELLT
    assert (zeile.versuche, zeile.code, zeile.antwortcode, zeile.referenz) == (1, "ok", 201, "BELEG-1")
    assert zeile.zugestellt_am is not None
    assert adapter.zurueck == [(str(ereignis.event_id), Quittung(referenz="BELEG-1", antwortcode=201))]
    werte = " ".join(str(wert) for wert in Zustellung.objects.values().get().values())
    assert "geheim" not in werte and "12.50" not in werte


@pytest.mark.django_db
def test_voruebergehender_fehler_parkt_und_wird_wiederholt(adapter: Probeadapter) -> None:
    ereignis = _ereignis()
    adapter.fehler = [ZustellError("dienstfehler", antwortcode=503)]
    with pytest.raises(ZustellError):
        adapter.verarbeiten([ereignis], LIVE)
    zeile = Zustellung.objects.get()
    assert (zeile.status, zeile.code, zeile.antwortcode) == (Zustellstatus.WIEDERHOLEN, "dienstfehler", 503)

    adapter.verarbeiten([ereignis], Delivery(subscription="adapter.test.probe", shadow=False, retry=True))
    zeile.refresh_from_db()
    assert (zeile.status, zeile.versuche, zeile.referenz) == (Zustellstatus.ZUGESTELLT, 2, "BELEG-1")


@pytest.mark.django_db
def test_unerwarteter_fehler_ohne_meldungstext_im_protokoll(adapter: Probeadapter) -> None:
    adapter.fehler = [RuntimeError("Kennwort xyz im Text")]
    with pytest.raises(RuntimeError):
        adapter.verarbeiten([_ereignis()], LIVE)
    zeile = Zustellung.objects.get()
    assert (zeile.status, zeile.code) == (Zustellstatus.WIEDERHOLEN, "runtimeerror")


@pytest.mark.django_db
def test_laufender_versuch_wird_nicht_parallel_wiederholt(adapter: Probeadapter) -> None:
    """Ein Worker mit verlorener Lease arbeitet weiter: Ein zweiter Prozess stellt denselben Schlüssel nicht zu."""
    ereignis = _ereignis()
    adapter.verarbeiten([ereignis], LIVE)
    Zustellung.objects.update(status=Zustellstatus.LAEUFT, letzter_versuch=timezone.now())
    vorher = Zustellung.objects.values().get()

    adapter.fehler = []
    with pytest.raises(ausgang.ParallelError):
        adapter.verarbeiten([ereignis], LIVE)
    assert Zustellung.objects.values().get() == vorher and len(adapter.gesendet) == 1

    # Abgestürzt (länger als ``LAUFZEIT`` ohne Ergebnis): der nächste Versuch stellt zu
    Zustellung.objects.update(letzter_versuch=timezone.now() - ausgang.LAUFZEIT - timedelta(minutes=1))
    adapter.verarbeiten([ereignis], LIVE)
    zeile = Zustellung.objects.get()
    assert (zeile.status, zeile.versuche, len(adapter.gesendet)) == (Zustellstatus.ZUGESTELLT, 2, 2)


@pytest.mark.django_db
def test_abbruch_des_prozesses_bleibt_nicht_als_laufend_stehen(adapter: Probeadapter) -> None:
    adapter.fehler = [KeyboardInterrupt()]
    with pytest.raises(KeyboardInterrupt):
        adapter.verarbeiten([_ereignis()], LIVE)
    zeile = Zustellung.objects.get()
    assert (zeile.status, zeile.code) == (Zustellstatus.WIEDERHOLEN, "abgebrochen")


@pytest.mark.django_db
def test_dauerhafter_fehler_beendet_die_zustellung(adapter: Probeadapter) -> None:
    ereignis = _ereignis()
    adapter.fehler = [ZustellError("anmeldung", dauerhaft=True, antwortcode=401)]
    adapter.verarbeiten([ereignis], LIVE)  # keine Ausnahme: nichts zu parken
    adapter.verarbeiten([ereignis], LIVE)

    zeile = Zustellung.objects.get()
    assert (zeile.status, zeile.code, zeile.versuche) == (Zustellstatus.ABGELEHNT, "anmeldung", 1)
    assert adapter.abgewiesen == ["anmeldung"]
    assert adapter.gesendet == []


def test_rueckmelden_als_befehl_des_eigentuemers(adapter: Probeadapter, monkeypatch: pytest.MonkeyPatch) -> None:
    from hub.commands import clients

    gesendet: list[Any] = []
    quittung = object()

    def senden(self: Any, befehl: Any) -> Any:
        gesendet.append(befehl)
        return quittung

    monkeypatch.setattr(clients.InProcessClient, "send", senden)
    mandant = "session:00000000-0000-0000-0000-000000000001"

    ergebnis: Any = adapter.rueckmelden("session.payment.transferred", mandant, {"beleg": "4711"}, "zahlung-1")
    assert ergebnis is quittung
    (befehl,) = gesendet
    assert (befehl.name, befehl.body, befehl.idempotency_key, befehl.tenant_ref, befehl.actor_ref) == (
        "session.payment.transferred",
        {"beleg": "4711"},
        "zahlung-1",
        mandant,
        "system:adapter.test.probe",
    )


@pytest.mark.django_db
def test_ohne_nachricht_kein_protokoll(adapter: Probeadapter) -> None:
    adapter.ohne_nachricht = True
    adapter.verarbeiten([_ereignis()], LIVE)
    assert not Zustellung.objects.exists()


@pytest.mark.django_db
def test_schattenbetrieb_baut_die_nachricht_ohne_zuzustellen(adapter: Probeadapter) -> None:
    ereignis = _ereignis()
    adapter.verarbeiten([ereignis], Delivery(subscription="adapter.test.probe", shadow=True))
    assert adapter.gesendet == []
    assert Zustellung.objects.get().status == Zustellstatus.PROBE

    adapter.verarbeiten([ereignis], LIVE)  # nach dem Umschalten geht es hinaus
    assert len(adapter.gesendet) == 1


# --- Anbindungen ---


@pytest.fixture
def mandant() -> str:
    from apps.session.models import SessionTenant

    tenant = SessionTenant.objects.create(name="Stadt Musterstadt", slug="musterstadt-adapter")
    return f"session:{tenant.pk}"


@pytest.mark.django_db
def test_anbindung_verschluesselt_und_zeigt_keine_geheimnisse(adapter: Probeadapter, mandant: str) -> None:
    anbindungen.speichern(
        mandant,
        "test.probe",
        aktiv=True,
        adresse="https://sap.example.org/",
        einstellungen={"buchungskreis": "1000"},
        zugang={"benutzer": "KOMM_USER", "kennwort": "streng-geheim"},
    )
    with connection.cursor() as cursor:
        cursor.execute("SELECT daten_verschluesselt FROM hub_adapter_anbindung")
        roh = bytes(cursor.fetchone()[0])
    assert b"streng-geheim" not in roh and b"sap.example.org" not in roh and b"buchungskreis" not in roh

    anbindung = Anbindung.objects.get()
    assert anbindung.adresse == "https://sap.example.org"
    assert anbindung.zugang == {"benutzer": "KOMM_USER", "kennwort": "streng-geheim"}
    assert adapter.anbindung(mandant) == anbindung

    # Leeres Kennwort im Formular lässt das gespeicherte stehen
    anbindungen.speichern(mandant, "test.probe", aktiv=True, adresse="https://sap.example.org", zugang={"kennwort": ""})
    anbindung.refresh_from_db()
    assert anbindung.zugang["kennwort"] == "streng-geheim"
    assert anbindung.einstellungen == {"buchungskreis": "1000"}  # ohne Angabe bleiben die Einstellungen

    ansicht = anbindungen.ansicht(anbindung)
    assert ansicht["zugang_belegt"] == ["benutzer", "kennwort"]
    assert "streng-geheim" not in str(ansicht)

    assert anbindungen.mandant_entfernen(mandant) == 1
    assert not Anbindung.objects.exists()


@pytest.mark.django_db
def test_anbindung_prueft_adresse_und_adapter(adapter: Probeadapter, mandant: str) -> None:
    with pytest.raises(anbindungen.AnbindungError) as fehler:
        anbindungen.speichern(mandant, "test.probe", aktiv=True, adresse="https://10.0.0.5")
    assert fehler.value.feld == "adresse"
    with pytest.raises(anbindungen.AnbindungError):
        anbindungen.speichern(mandant, "test.probe", aktiv=True, adresse="")
    with pytest.raises(anbindungen.AnbindungError) as fehler:
        anbindungen.speichern(mandant, "unbekannt", aktiv=False, adresse="")
    assert fehler.value.feld == "adapter"
    aus = anbindungen.speichern(mandant, "test.probe", aktiv=False, adresse="")
    assert adapter.anbindung(mandant) is None and not aus.bereit


@pytest.mark.django_db
def test_verbindung_pruefen_haelt_ergebnis_fest(adapter: Probeadapter, mandant: str) -> None:
    anbindung = anbindungen.speichern(mandant, "test.probe", aktiv=True, adresse="https://sap.example.org")
    assert anbindungen.pruefen(anbindung) == "nicht_pruefbar"

    def pruefung(_: Anbindung) -> None:
        raise ZustellError("anmeldung", dauerhaft=True)

    adapter.verbindung_pruefen = pruefung  # type: ignore[method-assign,assignment]
    assert anbindungen.pruefen(anbindung) == "anmeldung"
    anbindung.refresh_from_db()
    assert anbindung.pruefergebnis == "anmeldung" and anbindung.geprueft_am is not None


# --- Verbindung ---


@pytest.mark.parametrize(
    "adresse",
    [
        "http://sap.example.org",
        "https://127.0.0.1",
        "https://intranet",
        "https://user:pw@sap.example.org",
        "https://sap.example.org/?a=1",
        "ftp://sap.example.org",
    ],
)
def test_adresse_abgewiesen(adresse: str) -> None:
    with pytest.raises(ValidationError):
        verbindung.adresse_pruefen(adresse)


def test_freigegebene_hosts_auch_im_eigenen_netz(settings: Any) -> None:
    settings.ADAPTER_ERLAUBTE_HOSTS = ["sap.stadt.intern"]
    assert verbindung.adresse_pruefen("https://sap.stadt.intern/sap/") == "https://sap.stadt.intern/sap"
    with pytest.raises(ValidationError):
        verbindung.adresse_pruefen("https://sap.example.org")
    with pytest.raises(ValidationError):
        verbindung.adresse_pruefen("http://sap.stadt.intern")
    settings.ADAPTER_HTTP_ERLAUBT = True
    assert verbindung.adresse_pruefen("http://sap.stadt.intern") == "http://sap.stadt.intern"


def test_client_nur_ueber_https() -> None:
    with pytest.raises(ZustellError) as fehler:
        verbindung.client("http://sap.example.org")
    assert fehler.value.code == "nur_https" and fehler.value.dauerhaft


@pytest.mark.parametrize(
    ("status", "code", "dauerhaft"),
    [(401, "anmeldung", True), (403, "anmeldung", True), (422, "abgelehnt", True), (429, "ueberlastet", False)]
    + [(503, "dienstfehler", False)],
)
def test_aufrufen_fehler_mit_festem_code(status: int, code: str, dauerhaft: bool) -> None:
    http = httpx.Client(transport=httpx.MockTransport(lambda _: httpx.Response(status, text="Geheimer Fehlertext")))
    with pytest.raises(ZustellError) as fehler:
        verbindung.aufrufen(http, "GET", "https://sap.example.org/x")
    assert (fehler.value.code, fehler.value.dauerhaft, fehler.value.antwortcode) == (code, dauerhaft, status)
    assert "Geheimer" not in str(fehler.value)


def test_aufrufen_begrenzt_die_antwort(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(verbindung, "MAX_ANTWORT", 10)
    http = httpx.Client(transport=httpx.MockTransport(lambda _: httpx.Response(200, content=b"x" * 50)))
    with pytest.raises(ZustellError) as fehler:
        verbindung.aufrufen(http, "GET", "https://sap.example.org/x")
    assert fehler.value.code == "abgelehnt"

    http = httpx.Client(transport=httpx.MockTransport(lambda _: httpx.Response(200, content=b"ok")))
    antwort, inhalt = verbindung.aufrufen(http, "GET", "https://sap.example.org/x")
    assert (antwort.status_code, inhalt) == (200, b"ok")


def test_aufrufen_zeitgrenze_und_verbindung() -> None:
    def zeit(_: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("langsam")

    def weg(_: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("weg")

    for handler, code in ((zeit, "zeitgrenze"), (weg, "verbindung")):
        with pytest.raises(ZustellError) as fehler:
            verbindung.aufrufen(httpx.Client(transport=httpx.MockTransport(handler)), "GET", "https://a.example.org")
        assert fehler.value.code == code and not fehler.value.dauerhaft
