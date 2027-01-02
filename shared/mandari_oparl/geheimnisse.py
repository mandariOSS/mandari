# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Geheimnisse aus Dateien statt aus der Umgebung (Issue #1950).

Zu jedem Namen in :data:`GEHEIMNISSE` gilt neben ``NAME`` auch ``NAME_FILE``: der Pfad einer Datei mit dem Wert. So
kommen Schlüssel und Passwörter aus einem Secret-Store (Docker- und Kubernetes-Secrets, systemd-creds, OpenBao), ohne im
Klartext in der ``.env`` oder in der Konfiguration des Containers zu stehen. ``deploy/geheimnisse`` richtet das für
Docker Compose ein.

:func:`laden` liest die Dateien einmal beim Start, bevor Anwendung und Ingestor ihre Einstellungen lesen, und setzt die
Werte in der Umgebung des eigenen Prozesses. Regeln:

- Die Datei hat Vorrang vor ``NAME``. Ist sie nicht lesbar oder leer, endet der Start mit :class:`GeheimnisError`;
  ohne Geheimnis weiterzulaufen wäre die schlechtere Wahl. Meldungen nennen nur Namen und Pfad, nie einen Wert.
- Zeilenumbrüche am Ende der Datei zählen nicht zum Wert.
- Verbindungsadressen ohne Passwort (``postgresql://mandari:@postgres:5432/mandari``) bekommen das aus
  ``POSTGRES_PASSWORD_FILE`` bzw. ``REDIS_PASSWORD_FILE``, damit die Adresse selbst kein Geheimnis ist.

``OIDC_RSA_PRIVATE_KEY_FILE`` gehört nicht hierher: Den Signaturschlüssel liest ``apps.accounts.oidc.signing_keys`` mit
eigener Prüfung.
"""

from __future__ import annotations

import os
from collections.abc import MutableMapping
from pathlib import Path
from typing import Final
from urllib.parse import quote, urlsplit, urlunsplit

#: Umgebungsvariablen mit Schlüsseln, Passwörtern und Zugangsadressen; ``deploy/geheimnisse/geheimnisse.sh`` führt
#: dieselben Namen (Test: ``apps/common/tests/test_geheimnisse.py``).
GEHEIMNISSE: Final = (
    "SECRET_KEY",
    "ENCRYPTION_MASTER_KEY",
    "ENCRYPTION_MASTER_KEY_PREVIOUS",
    "POSTGRES_PASSWORD",
    "REDIS_PASSWORD",
    "DATABASE_URL",
    "DB_DIRECT_URL",
    "EVENTS_DB_DIRECT_URL",
    "TRESOR_DATABASE_URL",
    "REDIS_URL",
    "EMAIL_HOST_PASSWORD",
    "WORK_ANFRAGEN_IMAP_PASSWORT",
    "MISTRAL_API_KEY",
    "OBJ_KEY",
    "OBJ_SECRET",
    "PROVISIONING_API_KEY",
    "PROVISIONING_V2_API_KEY",
    "METRICS_TOKEN",
    "WORKER_PUSH_TOKEN",
)

#: Welches Passwort in welche Adressen gehört
_ADRESSEN: Final = {
    "POSTGRES_PASSWORD": ("DATABASE_URL", "DB_DIRECT_URL", "EVENTS_DB_DIRECT_URL"),
    "REDIS_PASSWORD": ("REDIS_URL",),
}


class GeheimnisError(RuntimeError):
    """Eine angegebene Datei mit einem Geheimnis fehlt, ist nicht lesbar oder leer (Meldung ohne Inhalt)."""


def _lesen(name: str, pfad: str) -> str:
    try:
        wert = Path(pfad).read_text(encoding="utf-8").rstrip("\r\n")
    except (OSError, UnicodeError) as fehler:
        grund = getattr(fehler, "strerror", None) or "kein lesbarer Text"
        raise GeheimnisError(f"{name}_FILE: {pfad} ist nicht lesbar ({grund}).") from None
    if not wert:
        raise GeheimnisError(f"{name}_FILE: {pfad} ist leer.")
    return wert


def _mit_passwort(adresse: str, passwort: str) -> str:
    """``adresse`` mit ``passwort``, wenn sie einen Host, aber kein Passwort nennt; sonst unverändert."""
    teile = urlsplit(adresse)
    if not teile.hostname or teile.password:
        return adresse
    host = teile.netloc.rpartition("@")[2]
    return urlunsplit(teile._replace(netloc=f"{teile.username or ''}:{quote(passwort, safe='')}@{host}"))


def laden(umgebung: MutableMapping[str, str] | None = None) -> list[str]:
    """
    Dateien zu ``NAME_FILE`` lesen und als ``NAME`` in ``umgebung`` setzen (Vorgabe: die des Prozesses).

    Liefert die Namen der gelesenen Geheimnisse. Ohne ``NAME_FILE`` geschieht nichts.
    """
    ziel = os.environ if umgebung is None else umgebung
    gelesen = [name for name in GEHEIMNISSE if ziel.get(f"{name}_FILE", "").strip()]
    for name in gelesen:
        ziel[name] = _lesen(name, ziel[f"{name}_FILE"].strip())
    for passwort, adressen in _ADRESSEN.items():
        if passwort in gelesen:
            for adresse in adressen:
                if ziel.get(adresse):
                    ziel[adresse] = _mit_passwort(ziel[adresse], ziel[passwort])
    return gelesen
