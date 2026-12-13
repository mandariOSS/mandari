# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Hybrider Schlüsselaustausch in TLS 1.3 (Post-Quanten-Kryptografie, Issue #1924): prüfen, ob ein Server
**X25519MLKEM768** anbietet und was dieses System selbst ausgehend anbietet.

Warum: Wer heute verschlüsselten Verkehr mitschneidet, kann ihn entschlüsseln, sobald ein Quantenrechner den
klassischen Schlüsselaustausch (X25519, ECDH) bricht. X25519MLKEM768 verbindet X25519 mit ML-KEM-768 (FIPS 203);
die Verbindung bleibt sicher, solange eines der beiden Verfahren hält. Bewertung und Fahrplan:
``docs/KRYPTOKONZEPT.md``, Abschnitt „Post-Quanten-Kryptografie“.

Die Prüfung eines Servers (:func:`pruefe_server`) schickt genau ein ClientHello, das als einzige Gruppe
X25519MLKEM768 nennt und keinen Schlüsselanteil mitschickt. Ein Server, der die Gruppe kann, muss nach RFC 8446
mit einem HelloRetryRequest für genau diese Gruppe antworten; sonst bricht er mit einem Alert ab. Es entsteht
keine Verbindung, es wird kein Schlüssel ausgetauscht und nichts übertragen. Das Modul kommt ohne Django und ohne
``ssl`` aus: Pythons ``ssl`` nennt die ausgehandelte Gruppe erst ab 3.15.
"""

from __future__ import annotations

import os
import socket
import ssl
import struct
import threading
from dataclasses import dataclass
from typing import Final

#: Codepunkt der Gruppe (IANA „TLS Supported Groups“)
X25519MLKEM768: Final = 0x11EC
NAME: Final = "X25519MLKEM768"
#: Fester Zufallswert, an dem TLS 1.3 einen HelloRetryRequest erkennt (RFC 8446, 4.1.3)
_HRR_ZUFALL: Final = bytes.fromhex("CF21AD74E59A6111BE1D8C021E65B891C2A211167ABB8C5E079E09E2C8A8339C")
_GRUPPEN: Final = {
    X25519MLKEM768: NAME,
    0x11EB: "SecP256r1MLKEM768",
    0x11ED: "SecP384r1MLKEM1024",
    0x001D: "X25519",
    0x001E: "X448",
    0x0017: "secp256r1",
    0x0018: "secp384r1",
    0x0019: "secp521r1",
    0x0100: "ffdhe2048",
    0x0101: "ffdhe3072",
}
_ALERTS: Final = {
    40: "handshake_failure",
    47: "illegal_parameter",
    70: "protocol_version",
    71: "insufficient_security",
    80: "internal_error",
    109: "missing_extension",
    112: "unrecognized_name",
}
_RECORD_ALERT: Final = 21
_RECORD_HANDSHAKE: Final = 22
_SERVER_HELLO: Final = 2
_EXT_GRUPPEN: Final = 10
_EXT_SCHLUESSELANTEIL: Final = 51
#: Mehr liest die Prüfung nie von einer Gegenstelle (ein TLS-Record ist höchstens 16 KiB plus Kopf)
_HOECHSTENS: Final = 20_000


def gruppenname(codepunkt: int | None) -> str:
    """Lesbarer Name einer Gruppe, sonst der Codepunkt als Hexzahl."""
    if codepunkt is None:
        return "keine"
    return _GRUPPEN.get(codepunkt, f"0x{codepunkt:04X}")


def _erweiterung(nummer: int, inhalt: bytes) -> bytes:
    return struct.pack("!HH", nummer, len(inhalt)) + inhalt


def client_hello(name: str, gruppen: tuple[int, ...] = (X25519MLKEM768,)) -> bytes:
    """ClientHello für TLS 1.3, das nur ``gruppen`` nennt und keinen Schlüsselanteil mitschickt."""
    host = name.encode("idna")
    sni = struct.pack("!H", len(host) + 3) + b"\x00" + struct.pack("!H", len(host)) + host
    gruppenliste = b"".join(struct.pack("!H", gruppe) for gruppe in gruppen)
    signaturen = b"".join(
        struct.pack("!H", verfahren)
        for verfahren in (0x0403, 0x0804, 0x0401, 0x0503, 0x0805, 0x0501, 0x0806, 0x0601, 0x0807)
    )
    erweiterungen = b"".join(
        [
            _erweiterung(0, sni),
            _erweiterung(43, b"\x02\x03\x04"),  # supported_versions: TLS 1.3
            _erweiterung(_EXT_GRUPPEN, struct.pack("!H", len(gruppenliste)) + gruppenliste),
            _erweiterung(13, struct.pack("!H", len(signaturen)) + signaturen),
            _erweiterung(_EXT_SCHLUESSELANTEIL, b"\x00\x00"),  # leer: Der Server muss die Gruppe selbst nennen
        ]
    )
    rumpf = (
        b"\x03\x03"
        + os.urandom(32)
        + b"\x20"
        + os.urandom(32)
        + b"\x00\x06\x13\x01\x13\x02\x13\x03"  # die drei Cipher-Suites von TLS 1.3
        + b"\x01\x00"
        + struct.pack("!H", len(erweiterungen))
        + erweiterungen
    )
    handshake = b"\x01" + struct.pack("!I", len(rumpf))[1:] + rumpf
    return b"\x16\x03\x01" + struct.pack("!H", len(handshake)) + handshake


def _lies(sock: socket.socket, anzahl: int) -> bytes:
    if anzahl > _HOECHSTENS:
        raise ValueError("Antwort zu lang")
    daten = b""
    while len(daten) < anzahl:
        teil = sock.recv(anzahl - len(daten))
        if not teil:
            raise ConnectionError("Verbindung vom Server geschlossen")
        daten += teil
    return daten


def antwort_auswerten(art: int, inhalt: bytes) -> tuple[bool, str]:
    """Erster Record der Antwort auf :func:`client_hello`: ``(angeboten, Erläuterung)``."""
    if art == _RECORD_ALERT:
        code = inhalt[1] if len(inhalt) > 1 else -1
        return False, f"abgelehnt ({_ALERTS.get(code, f'Alert {code}')})"
    if art != _RECORD_HANDSHAKE or not inhalt or inhalt[0] != _SERVER_HELLO:
        return False, f"unerwartete Antwort (Record {art})"
    try:
        zufall = inhalt[6:38]
        pos = 38
        pos += 1 + inhalt[pos]  # Session-ID
        pos += 3  # Cipher-Suite, Kompression
        ende = pos + 2 + struct.unpack("!H", inhalt[pos : pos + 2])[0]
        pos += 2
        gruppe: int | None = None
        while pos < ende:
            nummer, laenge = struct.unpack("!HH", inhalt[pos : pos + 4])
            if nummer == _EXT_SCHLUESSELANTEIL:
                gruppe = struct.unpack("!H", inhalt[pos + 4 : pos + 6])[0]
            pos += 4 + laenge
    except (IndexError, struct.error):
        return False, "unlesbare Antwort"
    if zufall == _HRR_ZUFALL and gruppe == X25519MLKEM768:
        return True, NAME
    return False, f"Antwort ohne {NAME} (Gruppe: {gruppenname(gruppe)})"


def _starttls_smtp(sock: socket.socket) -> None:
    """SMTP bis zum Beginn von TLS führen (Port 25 und 587)."""
    for befehl in (b"", b"EHLO pruefung.invalid\r\n", b"STARTTLS\r\n"):
        if befehl:
            sock.sendall(befehl)
        antwort = sock.recv(4096)
        # Mehrzeilige Antworten enden mit „250 …“ statt „250-…“
        while antwort and antwort.splitlines()[-1][3:4] == b"-":
            antwort = sock.recv(4096)
    if not antwort.startswith(b"220"):
        raise ConnectionError("STARTTLS vom Server abgelehnt")


def pruefe_server(host: str, port: int = 443, *, timeout: float = 5.0, starttls: str = "") -> tuple[bool, str]:
    """
    Bietet der Server den hybriden Schlüsselaustausch an? ``(angeboten, Erläuterung)``.

    ``starttls="smtp"`` führt vorher den SMTP-Dialog bis STARTTLS. Scheitert schon der Verbindungsaufbau (oder
    STARTTLS), fliegt ``OSError``: Das ist kein Befund über das Verfahren. Steht die Verbindung und der Server
    antwortet auf das ClientHello nicht oder unlesbar, bietet er das Verfahren nicht an; nach RFC 8446 müsste er mit
    einem Alert ablehnen, manche schließen nur die Verbindung.
    """
    with socket.create_connection((host, port), timeout=timeout) as sock:
        sock.settimeout(timeout)
        if starttls == "smtp":
            _starttls_smtp(sock)
        try:
            sock.sendall(client_hello(host))
            kopf = _lies(sock, 5)
            inhalt = _lies(sock, struct.unpack("!H", kopf[3:5])[0])
        except TimeoutError:
            return False, "keine Antwort auf das ClientHello (Zeitüberschreitung)"
        except OSError:
            return False, "keine Antwort auf das ClientHello (Verbindung geschlossen)"
        except ValueError:
            return False, "unlesbare Antwort"
    return antwort_auswerten(kopf[0], inhalt)


# ---------------------------------------------------------------------------
# Ausgehend: Was bietet dieses System selbst an?
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class Angebot:
    """Gruppen im ClientHello dieses Systems: genannte Gruppen und die, für die es gleich einen Schlüssel mitschickt."""

    gruppen: tuple[int, ...]
    schluesselanteile: tuple[int, ...]

    @property
    def hybrid(self) -> bool:
        """Schickt das System den hybriden Schlüsselanteil gleich mit? Dann wählt ihn ein Server, der ihn kann."""
        return X25519MLKEM768 in self.schluesselanteile


def client_hello_lesen(daten: bytes) -> Angebot:
    """Gruppen und Schlüsselanteile aus einem ClientHello (TLS-Record samt Kopf)."""
    rumpf = daten[5:]
    try:
        pos = 4 + 2 + 32  # Handshake-Kopf, Version, Zufall
        pos += 1 + rumpf[pos]  # Session-ID
        pos += 2 + struct.unpack("!H", rumpf[pos : pos + 2])[0]  # Cipher-Suites
        pos += 1 + rumpf[pos]  # Kompression
        ende = pos + 2 + struct.unpack("!H", rumpf[pos : pos + 2])[0]
        pos += 2
        gruppen: list[int] = []
        anteile: list[int] = []
        while pos < ende:
            nummer, laenge = struct.unpack("!HH", rumpf[pos : pos + 4])
            inhalt = rumpf[pos + 4 : pos + 4 + laenge]
            pos += 4 + laenge
            if nummer == _EXT_GRUPPEN:
                gruppen = [struct.unpack("!H", inhalt[i : i + 2])[0] for i in range(2, len(inhalt) - 1, 2)]
            elif nummer == _EXT_SCHLUESSELANTEIL:
                stelle = 2
                while stelle + 4 <= len(inhalt):
                    gruppe, lang = struct.unpack("!HH", inhalt[stelle : stelle + 4])
                    anteile.append(gruppe)
                    stelle += 4 + lang
    except (IndexError, struct.error):
        return Angebot((), ())
    return Angebot(tuple(gruppen), tuple(anteile))


def eigenes_angebot(timeout: float = 5.0) -> Angebot:
    """
    Was bietet Python auf diesem System beim Aufbau einer TLS-Verbindung an (Mailversand, Abrufe, Schnittstellen)?

    Die Funktion öffnet einen Port nur auf der eigenen Maschine, lässt ``ssl`` mit den Vorgaben dorthin verbinden und
    liest das ClientHello mit. Nach außen geht nichts.
    """
    mitschnitt: list[bytes] = []
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as lauscher:
        lauscher.bind(("127.0.0.1", 0))
        lauscher.listen(1)
        lauscher.settimeout(timeout)
        port = lauscher.getsockname()[1]

        def lauschen() -> None:
            try:
                verbindung, _ = lauscher.accept()
            except OSError:
                return
            with verbindung:
                verbindung.settimeout(timeout)
                daten = b""
                try:
                    while len(daten) < 5 or len(daten) < 5 + struct.unpack("!H", daten[3:5])[0]:
                        teil = verbindung.recv(65536)
                        if not teil:
                            break
                        daten += teil
                except OSError:
                    pass
                mitschnitt.append(daten)

        faden = threading.Thread(target=lauschen, daemon=True)
        faden.start()
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=timeout) as sock:
                # Der Lauscher antwortet nie mit TLS: Der Handschlag endet, sobald er die Verbindung schließt
                ssl.create_default_context().wrap_socket(sock, server_hostname="pruefung.invalid")
        except (OSError, ssl.SSLError):
            pass
        faden.join(timeout)
    return client_hello_lesen(mitschnitt[0]) if mitschnitt else Angebot((), ())
