# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Prüfung des Suchindex für ``manage.py doctor`` (Issue #964): Ist Elasticsearch erreichbar und wie ist sein Zustand?

Nur lesend: ``GET /_cluster/health``. Die Adresse (``ELASTICSEARCH_URL``) erscheint in keiner Meldung, sie kann
Zugangsdaten tragen.
"""

from __future__ import annotations

import base64
import json
import urllib.error
import urllib.request
from typing import Final
from urllib.parse import unquote, urlsplit, urlunsplit

from django.conf import settings

from apps.common.doctor import Befund, Kontext, fehler, ok, pruefung, uebersprungen, warnung
from apps.common.health import optional_checks

_WO: Final = (
    "Läuft der Dienst elasticsearch (docker compose ps elasticsearch)? ELASTICSEARCH_URL setzt docker-compose.yml."
)


@pruefung("suchindex", "Suchindex (Elasticsearch)", rang=55)
def pruefe_suchindex(kontext: Kontext) -> Befund:
    url = str(getattr(settings, "ELASTICSEARCH_URL", "") or "").strip().rstrip("/")
    if not url:
        return uebersprungen("nicht eingestellt (ELASTICSEARCH_URL leer): Die Suche läuft über die Datenbank")
    # Zugangsdaten in der Adresse (http://nutzer:passwort@host) nimmt urllib nicht an: als Basic-Auth senden
    teile = urlsplit(url)
    kopf: dict[str, str] = {}
    if teile.username is not None:
        zugang = f"{unquote(teile.username)}:{unquote(teile.password or '')}".encode()
        kopf["Authorization"] = "Basic " + base64.b64encode(zugang).decode()
        url = urlunsplit(teile._replace(netloc=teile.netloc.rsplit("@", 1)[1]))
    try:
        # Feste Adresse aus den Einstellungen, kein Wert aus einer Anfrage
        anfrage = urllib.request.Request(f"{url}/_cluster/health", headers=kopf)  # noqa: S310
        with urllib.request.urlopen(anfrage, timeout=kontext.zeitgrenze) as antwort:  # noqa: S310
            daten = json.loads(antwort.read(65536).decode("utf-8"))
    except urllib.error.HTTPError as exc:
        hinweis = "Zugang zum Suchindex prüfen." if exc.code in (401, 403) else _WO
        return fehler(f"antwortet mit HTTP {int(exc.code)}", hinweis)
    except Exception as exc:  # noqa: BLE001 - der Text der Ausnahme kann die Adresse samt Zugang enthalten
        if "elasticsearch" in optional_checks():
            # Installation ohne Suchindex (Kubernetes mit elasticsearch.enabled=false, HEALTH_READY_OPTIONAL)
            return warnung(
                f"nicht erreichbar ({type(exc).__name__}), als optional erklärt: Die Suche läuft über die Datenbank",
                "Gewollt (HEALTH_READY_OPTIONAL=elasticsearch)? Sonst den Dienst elasticsearch prüfen.",
            )
        return fehler(f"nicht erreichbar ({type(exc).__name__})", _WO)
    zustand = str(daten.get("status", "")) if isinstance(daten, dict) else ""
    knoten = daten.get("number_of_nodes") if isinstance(daten, dict) else None
    anzahl = f", {int(knoten)} Knoten" if isinstance(knoten, int) else ""
    if zustand == "green":
        return ok(f"erreichbar, Zustand grün{anzahl}")
    if zustand == "yellow":
        # Auf einem einzelnen Knoten bleiben Replikate unverteilt; die Suche arbeitet vollständig
        return ok(f"erreichbar, Zustand gelb{anzahl} (Replikate nicht verteilt, auf einem Knoten üblich)")
    if zustand == "red":
        return fehler(
            f"erreichbar, Zustand rot{anzahl}: Teile des Index fehlen",
            "Protokoll des Dienstes elasticsearch prüfen (Speicherplatz, Arbeitsspeicher); danach "
            "manage.py setup_elasticsearch bzw. reindex_elasticsearch.",
        )
    return warnung("erreichbar, Zustand unbekannt", _WO)
