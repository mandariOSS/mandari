# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Hybrider Schlüsselaustausch X25519MLKEM768 (Issue #1924): Aufbau des ClientHello, Auswertung der Antwort,
Prüfung im Betriebsmonitor und der Befehl ``tls_hybrid_pruefen``. Ohne Netz: Die Gegenstelle ist ein Socket im Test.
"""

from __future__ import annotations

import socket
import ssl
import struct
import threading
from io import StringIO
from typing import Any

import pytest
from django.core.cache import cache
from django.core.management import call_command
from django.core.management.base import CommandError

from apps.common import service_levels as sl
from apps.common import tls_hybrid
from apps.common.management.commands.tls_hybrid_pruefen import ziel_lesen

HRR = bytes.fromhex("CF21AD74E59A6111BE1D8C021E65B891C2A211167ABB8C5E079E09E2C8A8339C")


def server_hello(gruppe: int | None, *, zufall: bytes = HRR) -> bytes:
    """ServerHello bzw. HelloRetryRequest (ohne Record-Kopf) mit ``key_share`` für ``gruppe``."""
    erweiterungen = b"\x00\x2b\x00\x02\x03\x04"
    if gruppe is not None:
        erweiterungen += struct.pack("!HHH", 51, 2, gruppe)
    rumpf = b"\x03\x03" + zufall + b"\x00" + b"\x13\x01" + b"\x00" + struct.pack("!H", len(erweiterungen))
    rumpf += erweiterungen
    return b"\x02" + struct.pack("!I", len(rumpf))[1:] + rumpf


def record(art: int, inhalt: bytes) -> bytes:
    return bytes([art]) + b"\x03\x03" + struct.pack("!H", len(inhalt)) + inhalt


class Gegenstelle:
    """Lauscht auf der eigenen Maschine, merkt sich das ClientHello und antwortet mit ``antwort``."""

    def __init__(self, antwort: bytes, vorab: tuple[bytes, ...] = ()) -> None:
        self.antwort, self.vorab = antwort, vorab
        self.empfangen = b""
        self._socket = socket.socket()
        self._socket.bind(("127.0.0.1", 0))
        self._socket.listen(1)
        self.port = self._socket.getsockname()[1]
        self._faden = threading.Thread(target=self._bedienen, daemon=True)
        self._faden.start()

    def _bedienen(self) -> None:
        verbindung, _ = self._socket.accept()
        with verbindung:
            verbindung.settimeout(5)
            for zeile in self.vorab:  # SMTP: Begrüßung, Antwort auf EHLO, Antwort auf STARTTLS
                verbindung.sendall(zeile)
                if zeile is not self.vorab[-1]:
                    verbindung.recv(4096)
            if self.vorab:
                verbindung.recv(4096)  # STARTTLS
                verbindung.sendall(b"220 2.0.0 Ready to start TLS\r\n")
            self.empfangen = verbindung.recv(65536)
            verbindung.sendall(self.antwort)

    def schliessen(self) -> None:
        self._faden.join(5)
        self._socket.close()


def test_client_hello_nennt_nur_die_hybride_gruppe_ohne_schluesselanteil() -> None:
    angebot = tls_hybrid.client_hello_lesen(tls_hybrid.client_hello("mandari.example"))

    assert angebot.gruppen == (tls_hybrid.X25519MLKEM768,)
    assert angebot.schluesselanteile == ()
    assert b"mandari.example" in tls_hybrid.client_hello("mandari.example")


@pytest.mark.parametrize(
    ("art", "inhalt", "angeboten", "wort"),
    [
        (22, server_hello(tls_hybrid.X25519MLKEM768), True, "X25519MLKEM768"),
        (22, server_hello(0x001D), False, "X25519"),
        (22, server_hello(tls_hybrid.X25519MLKEM768, zufall=b"\x01" * 32), False, "ohne"),
        (22, server_hello(None), False, "keine"),
        (21, b"\x02\x28", False, "handshake_failure"),
        (21, b"\x02\x2f", False, "illegal_parameter"),
        (23, b"irgendwas", False, "unerwartete"),
        (22, b"\x02\x00", False, "unlesbar"),
    ],
)
def test_antwort_auswerten(art: int, inhalt: bytes, angeboten: bool, wort: str) -> None:
    ergebnis, erlaeuterung = tls_hybrid.antwort_auswerten(art, inhalt)

    assert ergebnis is angeboten
    assert wort in erlaeuterung


def test_pruefung_gegen_einen_server_der_die_gruppe_kann() -> None:
    gegenstelle = Gegenstelle(record(22, server_hello(tls_hybrid.X25519MLKEM768)))

    ergebnis = tls_hybrid.pruefe_server("127.0.0.1", gegenstelle.port)
    gegenstelle.schliessen()

    assert ergebnis == (True, "X25519MLKEM768")
    assert tls_hybrid.client_hello_lesen(gegenstelle.empfangen).gruppen == (tls_hybrid.X25519MLKEM768,)


def test_pruefung_gegen_einen_server_der_ablehnt() -> None:
    gegenstelle = Gegenstelle(record(21, b"\x02\x28"))

    angeboten, erlaeuterung = tls_hybrid.pruefe_server("127.0.0.1", gegenstelle.port)
    gegenstelle.schliessen()

    assert not angeboten
    assert "handshake_failure" in erlaeuterung


def test_pruefung_gegen_einen_server_der_nur_auflegt() -> None:
    gegenstelle = Gegenstelle(b"")

    angeboten, erlaeuterung = tls_hybrid.pruefe_server("127.0.0.1", gegenstelle.port)
    gegenstelle.schliessen()

    assert not angeboten
    assert "keine Antwort" in erlaeuterung


def test_pruefung_gegen_einen_server_mit_ueberlangem_record() -> None:
    gegenstelle = Gegenstelle(b"\x16\x03\x03\xff\xff" + b"\x00" * 64)

    ergebnis = tls_hybrid.pruefe_server("127.0.0.1", gegenstelle.port)
    gegenstelle.schliessen()

    assert ergebnis == (False, "unlesbare Antwort")


def test_pruefung_ohne_verbindung_ist_kein_befund() -> None:
    with socket.socket() as frei:
        frei.bind(("127.0.0.1", 0))
        port = frei.getsockname()[1]

    with pytest.raises(OSError):
        tls_hybrid.pruefe_server("127.0.0.1", port, timeout=2)


def test_pruefung_ueber_starttls() -> None:
    gegenstelle = Gegenstelle(
        record(22, server_hello(tls_hybrid.X25519MLKEM768)),
        vorab=(b"220 mail.example ESMTP\r\n", b"250-mail.example\r\n250 STARTTLS\r\n"),
    )

    ergebnis = tls_hybrid.pruefe_server("127.0.0.1", gegenstelle.port, starttls="smtp")
    gegenstelle.schliessen()

    assert ergebnis[0]


def test_eigenes_angebot_liest_das_client_hello_von_python() -> None:
    angebot = tls_hybrid.eigenes_angebot()

    assert angebot.gruppen, "ssl nennt immer Gruppen"
    assert angebot.schluesselanteile
    if ssl.OPENSSL_VERSION_INFO >= (3, 5):
        # Wie im Image (python:3.14-slim): OpenSSL ab 3.5 schickt den hybriden Schlüsselanteil von sich aus mit
        assert angebot.hybrid


# ---------------------------------------------------------------- Betriebsmonitor


@pytest.fixture
def eingeschaltet(settings: Any) -> None:
    settings.SERVICE_LEVEL_TLS_HYBRID = True
    cache.clear()


def test_monitor_meldet_wegfall(eingeschaltet: None, monkeypatch: pytest.MonkeyPatch) -> None:
    antworten = {"gut.example": (True, "X25519MLKEM768"), "alt.example": (False, "abgelehnt (handshake_failure)")}
    monkeypatch.setattr(tls_hybrid, "pruefe_server", lambda host: antworten[host])

    gut, alt = sl.pruefe_tls_hybrid(["gut.example", "alt.example"])

    assert gut.ok and gut.key == "tls-hybrid:gut.example"
    assert not alt.ok and "handshake_failure" in alt.detail and "KRYPTOKONZEPT" in alt.detail


def test_monitor_fragt_bei_einem_nein_einmal_nach(eingeschaltet: None, monkeypatch: pytest.MonkeyPatch) -> None:
    antworten = [(False, "keine Antwort auf das ClientHello (Verbindung geschlossen)"), (True, "X25519MLKEM768")]
    monkeypatch.setattr(tls_hybrid, "pruefe_server", lambda host: antworten.pop(0))

    (befund,) = sl.pruefe_tls_hybrid(["wacklig.example"])

    assert befund.ok and not antworten


def test_monitor_ohne_doppelten_alarm_bei_unerreichbarem_host(
    eingeschaltet: None, monkeypatch: pytest.MonkeyPatch
) -> None:
    def weg(host: str) -> tuple[bool, str]:
        raise OSError("Verbindung abgelehnt")

    monkeypatch.setattr(tls_hybrid, "pruefe_server", weg)

    assert sl.pruefe_tls_hybrid(["weg.example"]) == [], "das meldet schon die Prüfung des Zertifikats"


def test_monitor_abschaltbar(settings: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    settings.SERVICE_LEVEL_TLS_HYBRID = False
    monkeypatch.setattr(tls_hybrid, "pruefe_server", lambda host: (False, "nie gefragt"))

    assert sl.pruefe_tls_hybrid(["alt.example"]) == []


def test_monitor_im_gesamtlauf(eingeschaltet: None, settings: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    settings.SITE_URL = "https://portal.example"
    monkeypatch.setattr(sl, "zertifikat_restlaufzeit_tage", lambda host: 60.0)
    monkeypatch.setattr(sl, "pruefe_fehlerquote", lambda: [])
    monkeypatch.setattr(sl, "pruefe_speicherkontingente", lambda: [])
    monkeypatch.setattr(tls_hybrid, "pruefe_server", lambda host: (False, "abgelehnt (handshake_failure)"))

    schluessel = [befund.key for befund in sl.alle_pruefungen() if not befund.ok]

    assert "tls-hybrid:portal.example" in schluessel


# ---------------------------------------------------------------- Befehl


def test_ziel_lesen() -> None:
    assert ziel_lesen("mandari.example") == ("mandari.example", 443, "")
    assert ziel_lesen("mail.example:465") == ("mail.example", 465, "")
    assert ziel_lesen("mail.example:25+smtp") == ("mail.example", 25, "smtp")
    with pytest.raises(CommandError):
        ziel_lesen("mail.example:smtp")


def test_befehl_meldet_fehlende_hosts(monkeypatch: pytest.MonkeyPatch) -> None:
    antworten = {"gut.example": (True, "X25519MLKEM768"), "alt.example": (False, "abgelehnt (handshake_failure)")}
    monkeypatch.setattr(tls_hybrid, "pruefe_server", lambda host, port, starttls="": antworten[host])
    ausgabe = StringIO()

    call_command("tls_hybrid_pruefen", "gut.example", stdout=ausgabe)
    assert "[JA  ] gut.example" in ausgabe.getvalue()

    with pytest.raises(CommandError, match="1 von 2"):
        call_command("tls_hybrid_pruefen", "gut.example", "alt.example", stdout=ausgabe)
    assert "[NEIN] alt.example" in ausgabe.getvalue()


def test_befehl_ohne_ziel(settings: Any) -> None:
    settings.SITE_URL = "http://localhost:8000"
    settings.MONITOR_TLS_HOSTS = []

    with pytest.raises(CommandError, match="Kein Ziel"):
        call_command("tls_hybrid_pruefen")


def test_befehl_ausgehend(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(tls_hybrid, "eigenes_angebot", lambda: tls_hybrid.Angebot((0x11EC, 0x001D), (0x11EC, 0x001D)))
    ausgabe = StringIO()

    call_command("tls_hybrid_pruefen", "--ausgehend", stdout=ausgabe)

    assert "X25519MLKEM768, X25519" in ausgabe.getvalue()
    assert "Ausgehend hybrid" in ausgabe.getvalue()

    monkeypatch.setattr(tls_hybrid, "eigenes_angebot", lambda: tls_hybrid.Angebot((0x001D,), (0x001D,)))
    with pytest.raises(CommandError, match="OpenSSL ab 3.5"):
        call_command("tls_hybrid_pruefen", "--ausgehend", stdout=ausgabe)
