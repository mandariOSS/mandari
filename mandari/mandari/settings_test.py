# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Test-Settings für pytest-django.

Baut auf den regulären Settings auf und ersetzt alles, was im Test nicht von außen kommen soll:
SQLite statt PostgreSQL (sofern keine DATABASE_URL gesetzt ist, z. B. in der CI), lokaler Cache
statt Redis, E-Mails in den Speicher, keine Suchindexierung, ein zufälliger Master-Schlüssel für
die Feldverschlüsselung und kein Watchdog-Thread des Sync-Dienstes.
"""

import base64
import os
import secrets
import tempfile
from pathlib import Path

os.environ.setdefault("ELASTICSEARCH_AUTO_INDEX", "False")
os.environ.setdefault("ENCRYPTION_MASTER_KEY", base64.b64encode(secrets.token_bytes(32)).decode())
# Ohne DEBUG verlangt settings.py einen eigenen Schlüssel – auch Tests, die die Settings neu laden
os.environ.setdefault("SECRET_KEY", "test-only-" + secrets.token_urlsafe(40))
os.environ.setdefault("ALLOWED_HOSTS", "testserver,localhost")
if not os.environ.get("DATABASE_URL"):
    _db = Path(tempfile.mkdtemp(prefix="mandari_pytest_")) / "test.sqlite3"
    os.environ["DATABASE_URL"] = f"sqlite:///{_db.as_posix()}"
os.environ.setdefault("REDIS_URL", "")

from .settings import *  # noqa: E402, F403

CACHES = {"default": {"BACKEND": "django.core.cache.backends.locmem.LocMemCache"}}
# Kanalschicht im Prozess, auch wenn REDIS_URL gesetzt ist (CI, Issue #1113): Über Redis teilten sich alle
# xdist-Worker die Gruppen gleichen Namens, und eine Nachricht aus einem Test erreichte einen anderen. Jede Nachricht
# geht trotzdem durch msgpack wie im Betrieb (apps/common/tests/kanalschicht.py). Die Schicht mit Redis selbst prüfen
# test_channel_layers.py (Einstellungen) und test_app_processes.py (echte Prozesse).
CHANNEL_LAYERS = {"default": {"BACKEND": "apps.common.tests.kanalschicht.SerialisierendeKanalschicht"}}
SESSION_ENGINE = "django.contrib.sessions.backends.db"
MAIL_BACKEND = "django.core.mail.backends.locmem.EmailBackend"
MAILERS = {"default": {"BACKEND": MAIL_BACKEND, "OPTIONS": {}}}
ELASTICSEARCH_AUTO_INDEX = False
# Drossel je Host aus: Tests sollen nicht sekundenweise warten (eigene Tests in test_drossel_je_host.py)
RIS_REQUEST_INTERVAL = 0.0
# Ebenso der Takt je Host für Live-Übertragung und Geodienste (eigene Tests in test_dienste.py)
DIENSTE_DROSSEL = False
# Kein Netz im Test: Die Prüfung des hybriden Schlüsselaustauschs schalten ihre eigenen Tests ein (test_tls_hybrid.py)
SERVICE_LEVEL_TLS_HYBRID = False
# publish() prüft jedes Ereignis gegen das Vertragsregister (in der CI läuft die Suite mit DEBUG=false)
EVENTS_VALIDATE_CONTRACTS = True
PASSWORD_HASHERS = ["django.contrib.auth.hashers.MD5PasswordHasher"]  # schnelle Hashes nur im Test
# Kleiner Musterstadt-Bestand in setup_demo_environment: dieselben Wege, ein Bruchteil der Daten (eigene Tests mit voll)
DEMO_UMFANG = "klein"
# Tests laufen ohne Worker; die Prüfungen des Bedarfs (apps.events.presence) setzen den Wert selbst
EVENTS_WORKER_REQUIRED = "false"
# Sofort ausführen, wie ohne TASKS_BACKEND in Produktion; JournalBackend testen apps/events/tests
TASKS = {
    "default": {
        **TASKS["default"],  # noqa: F405 – Warteschlangen und Optionen wie in settings.py
        "BACKEND": "django.tasks.backends.immediate.ImmediateBackend",
    }
}

# Tests brauchen kein gebautes Manifest: Dev-URLs erzeugen, ohne Vite-Server zu benötigen.
# E2E-Tests (MANDARI_E2E=1) laden dagegen die gebauten Assets aus static/dist/ über den Live-Server.
DJANGO_VITE = {"default": {**DJANGO_VITE["default"], "dev_mode": os.environ.get("MANDARI_E2E") != "1"}}  # noqa: F405

# E2E: Der Browser stellt parallele Anfragen an den Live-Server (Polling, Nachladen). Mit der
# In-Memory-Testdatenbank teilen sich alle Server-Threads eine SQLite-Verbindung und scheitern mit
# "database table is locked" – Serverfehler im Test wären dann Umgebungsartefakte. Als Datei mit
# Lock-Timeout warten parallele Schreiber; die Tests laufen dafür transaktional (tests_e2e/conftest.py).
#
# Transaktionen beginnen sofort mit der Schreibsperre (BEGIN IMMEDIATE, Issue #730): SQLite kennt keine
# Zeilensperre (select_for_update entfällt), eine Transaktion beginnt sonst lesend. Will sie danach schreiben,
# während eine andere Verbindung schon schreibt (etwa last_access beim Polling-Abruf), meldet SQLite sofort
# "database is locked" – beim Hochstufen einer Lesetransaktion greift das Lock-Timeout nicht (Deadlock-Schutz).
# Mit IMMEDIATE wartet die Transaktion schon bei BEGIN auf die Sperre; Schreiber laufen nacheinander.
if os.environ.get("MANDARI_E2E") == "1" and DATABASES["default"]["ENGINE"].endswith("sqlite3"):  # noqa: F405
    DATABASES["default"]["TEST"] = {  # noqa: F405
        "NAME": str(Path(tempfile.mkdtemp(prefix="mandari_e2e_")) / "e2e.sqlite3"),
    }
    DATABASES["default"].setdefault("OPTIONS", {}).update(  # noqa: F405
        {"timeout": 30, "transaction_mode": "IMMEDIATE"}
    )

# Komponentenvorschau /dev/ui/ auch ohne DEBUG (Rendering- und E2E-Tests)
UI_KIT_PREVIEW = True

# Statische Dateien ohne Manifest: Tests (auch E2E mit DEBUG=false) brauchen kein collectstatic; der
# Live-Server liefert über die Finder. Fehlende Referenzen prüft apps/common/tests/test_static_references.py.
STORAGES = {
    "default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
    **globals().get("STORAGES", {}),  # bei DEBUG=false definiert settings.py WhiteNoise-Storages
    "staticfiles": {"BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage"},
}

# 2FA-Pflicht und Admin-Netze in Tests aus; die Durchsetzung testet apps/accounts/tests/test_two_factor_policy.py
TWO_FACTOR_ENFORCEMENT = False
# Erneute Bestätigung vor heiklen Schritten auch bei DEBUG prüfen (#1885); eine Testanmeldung ist immer frisch
HEIKLE_SCHRITTE_BESTAETIGEN = True
# Leerlauf-Grenze wie in der Produktion (#1885); Abfragen je Sitzung sind fünf Minuten zwischengespeichert
LEERLAUF_ABMELDEN = True
# Wartungsmodus in Tests aus (keine Einstellungsabfrage je Anfrage); geprüft in apps/common/tests/test_wartungsmodus.py
MAINTENANCE_MODE_ENFORCEMENT = False
# Lastgrenze in Tests aus: Alle Tests teilen Adresse und Kontonummern; geprüft in apps/common/tests/test_lastgrenze.py
LASTGRENZE_KONTO_SEKUNDEN = LASTGRENZE_GAST_SEKUNDEN = 0
ADMIN_ALLOWED_NETWORKS = []
# Provisioning-API v2 in Tests aus, unabhängig von einer lokalen .env; die Tests setzen den Schlüssel selbst
PROVISIONING_V2_API_KEY = ""
PROVISIONING_V2_ALLOWED_NETWORKS = []
WEBAUTHN_RP_ID = "testserver"
# OpenID-Connect-Anbieter in Tests aus, unabhängig von einer lokalen .env; die Tests schalten ihn mit Schlüssel selbst
# ein (apps/accounts/tests/oidc_hilfen.py)
OIDC_PROVIDER_ENABLED = False
# Nichtöffentliche Ausgabe (Issue #565) in Tests aus; die Tests schalten sie selbst ein
OPARL_NONPUBLIC_ENABLED = False
