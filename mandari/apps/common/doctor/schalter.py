# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Widersprüche zwischen den Umschaltern der Datendrehscheibe (Issue #964).

Viele Schalter wirken nur zusammen: Ein Abonnement ohne Ereignisse der Erzeuger bekommt nichts zu tun, eines,
das Aufträge einreiht, braucht das Journal als Backend der Aufträge. Solche Kombinationen starten ohne Fehler und
fallen erst auf, wenn eine Funktion fehlt. ``widersprueche()`` liest nur Einstellungen (kein Netz, keine
Datenbank) und dient zugleich als System-Check für ``manage.py check --deploy`` (``schalter_pruefen``, je
Widerspruch eine Warnung ``mandari.W964``).

Meldungen nennen nur Namen und die festen Werte der Schalter (``aus``, ``schatten``, ``aktiv``), nie andere Werte.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Final

from django.conf import settings
from django.core import checks

from .kern import Befund, Kontext, Status, fehler, ok, pruefung, warnung

#: Abonnements, die Ereignisse der Erzeuger (``INGESTOR_EVENTS_ENABLED``) verarbeiten
_AUS_DEN_ERZEUGERN: Final = ("SEARCH_INDEX_SUBSCRIPTION", "GEOREF_SUBSCRIPTION", "SUMMARY_SUBSCRIPTION")
_JOURNAL: Final = "apps.events.tasks_backend.JournalBackend"
_REIHENFOLGE: Final = (
    "Reihenfolge beim Einschalten: Worker, Erzeuger, Abonnements, Feed (DEPLOYMENT.md, Abschnitt „Worker“)."
)


@dataclass(frozen=True)
class Widerspruch:
    status: Status
    text: str
    hinweis: str


def _stufe(name: str) -> str:
    return str(getattr(settings, name, "aus") or "aus").strip().lower()


def _an(name: str) -> bool:
    return bool(getattr(settings, name, False))


def _journal() -> bool:
    return str(settings.TASKS.get("default", {}).get("BACKEND", "")) == _JOURNAL


def widersprueche() -> list[Widerspruch]:
    """Alle Widersprüche der Schalter, in fester Reihenfolge."""
    funde: list[Widerspruch] = []
    erzeuger = _an("INGESTOR_EVENTS_ENABLED")

    for name in _AUS_DEN_ERZEUGERN:
        stufe = _stufe(name)
        if stufe != "aus" and not erzeuger:
            # Mit "aktiv" schreiben die bisherigen Wege nicht mehr: Der Suchindex veraltete still
            schwer = stufe == "aktiv" and name == "SEARCH_INDEX_SUBSCRIPTION"
            funde.append(
                Widerspruch(
                    Status.FEHLER if schwer else Status.WARNUNG,
                    f"{name}={stufe}, aber INGESTOR_EVENTS_ENABLED ist aus: Das Abonnement bekommt keine Ereignisse",
                    "Erst die Erzeuger einschalten (INGESTOR_EVENTS_ENABLED=true), dann das Abonnement "
                    "(DEPLOYMENT.md, „Worker: Ereignisse, Aufträge und Zeitpläne“).",
                )
            )
    if _an("OPARL_CHANGES_ENABLED") and not erzeuger:
        funde.append(
            Widerspruch(
                Status.WARNUNG,
                "OPARL_CHANGES_ENABLED ist an, aber INGESTOR_EVENTS_ENABLED aus: Der Änderungsfeed bleibt leer",
                "Reihenfolge: Worker, Erzeuger, dann Feed (docs/OPARL_API.md, „Betrieb“).",
            )
        )
    benachrichtigungen = _stufe("WORK_NOTIFICATION_SUBSCRIPTION")
    if benachrichtigungen != "aus" and not _journal():
        funde.append(
            Widerspruch(
                Status.FEHLER,
                f"WORK_NOTIFICATION_SUBSCRIPTION={benachrichtigungen} braucht TASKS_BACKEND=journal",
                "TASKS_BACKEND=journal setzen, sobald der Worker läuft, oder das Abonnement auf aus stellen "
                "(DEPLOYMENT.md, „Benachrichtigungen als Abonnement“).",
            )
        )
    projektor = _stufe("RIS_SESSION_PROJECTOR")
    if projektor != "aus" and _stufe("SESSION_EVENTS") == "aus":
        funde.append(
            Widerspruch(
                Status.WARNUNG,
                f"RIS_SESSION_PROJECTOR={projektor}, aber SESSION_EVENTS ist aus: Er wirkt nur für Mandanten, die "
                "ihre Ereignisse selbst einschalten",
                "SESSION_EVENTS setzen oder das Feld „Ereignisse an die Datendrehscheibe“ am Session-Mandanten.",
            )
        )
    braucht_worker = (
        erzeuger
        or _stufe("SESSION_EVENTS") != "aus"
        or _journal()
        or any(_stufe(name) != "aus" for name in (*_AUS_DEN_ERZEUGERN, "WORK_NOTIFICATION_SUBSCRIPTION"))
    )
    if braucht_worker and str(getattr(settings, "EVENTS_WORKER_REQUIRED", "") or "").strip().lower() == "false":
        funde.append(
            Widerspruch(
                Status.WARNUNG,
                "EVENTS_WORKER_REQUIRED=false, obwohl eingeschaltete Schalter den Worker brauchen: Ein fehlender "
                "Worker fällt in /health/ und in der Prüfung „Worker“ nicht auf",
                "EVENTS_WORKER_REQUIRED leer lassen (die Anwendung leitet den Bedarf selbst ab).",
            )
        )
    return funde


@pruefung("schalter", "Schalter der Datendrehscheibe", rang=62)
def pruefe_schalter(kontext: Kontext) -> Befund:
    funde = widersprueche()
    if not funde:
        return ok("keine Widersprüche zwischen Ereignissen, Abonnements und Aufträgen")
    zeilen = [f"{fund.text}. {fund.hinweis}" for fund in funde]
    anzahl = f"{len(funde)} Widerspr{'uch' if len(funde) == 1 else 'üche'}"
    if any(fund.status is Status.FEHLER for fund in funde):
        return fehler(anzahl, _REIHENFOLGE, zeilen)
    return warnung(anzahl, _REIHENFOLGE, zeilen)


@checks.register(checks.Tags.compatibility, deploy=True)
def schalter_pruefen(app_configs: object = None, **kwargs: object) -> list[checks.CheckMessage]:
    """``manage.py check --deploy``: je Widerspruch eine Warnung (der Start bleibt möglich)."""
    return [checks.Warning(f"{fund.text}.", hint=fund.hinweis, id="mandari.W964") for fund in widersprueche()]
