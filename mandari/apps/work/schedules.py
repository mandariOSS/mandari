# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Zeitpläne der Fraktionssitzungen (``apps.events.schedule``, Issue #515).

Bis Issue #515 liefen diese Läufe in einem Faden im Webprozess (``insight_sync/daemon.py``). Jeder ist
idempotent und durch eine Cache-Sperre gegen parallele Läufe geschützt:

- ``fraktionserinnerungen_senden``: alle ``FACTION_REMINDER_INTERVAL_MINUTES`` (Standard 15) Minuten
  Erinnerungen 48 Stunden vor Sitzungsbeginn (Issue #59).
- ``fraktionseinladungen_senden``: alle ``FACTION_INVITATION_INTERVAL_MINUTES`` (Standard 15) Minuten
  automatische Einladungen und Freigabe-Hinweise (Issue #62).
- ``fraktionssitzungen_erzeugen``: alle ``FACTION_SCHEDULE_INTERVAL_MINUTES`` (Standard 60) Minuten
  Sitzungen aus Sitzungsreihen (Issue #61), danach Vorschläge aus dem RIS für kommende Sitzungen (Issue #1826):
  was die Ereignisse der Datendrehscheibe nicht auslösen, etwa eine verschobene Fraktionssitzung.
- ``ris_verknuepfungen_abgleichen``: alle ``WORK_RIS_RELINK_INTERVAL_MINUTES`` (Standard 15) Minuten Work-Daten
  nach einer Neuveröffentlichung im RIS an den Nachfolger des Tagesordnungspunkts bzw. der Vorlage hängen
  (Issue #547); tut nichts, solange ``WORK_RIS_RELINK`` auf ``aus`` (Standard) steht.
- ``fraktionsprotokolle_versenden``: alle ``FACTION_PROTOCOL_INTERVAL_MINUTES`` (Standard 15) Minuten
  automatischer Protokollversand, falls die Organisation ihn eingeschaltet hat (Issue #871).
- ``terminumfragen_erinnern``: alle ``WORK_POLL_REMINDER_INTERVAL_MINUTES`` (Standard 60) Minuten Erinnerung an
  die Gefragten ohne Antwort, wenn die Antwortfrist einer Terminumfrage morgen oder heute endet (Issue #1489).
- ``mitgliedschaften_auslaufen``: alle ``WORK_MEMBER_EXPIRY_INTERVAL_MINUTES`` (Standard 60) Minuten Erinnerungen
  7 und 3 Tage vor der Löschung und Löschung fälliger Mitgliedschaften im Auslauf „Nur Lesen“ (Issue #1237).
- ``verwaltung_rueckmeldungen_abrufen``: alle ``WORK_VERWALTUNG_RUECKMELDUNG_INTERVAL_MINUTES`` (Standard 15) Minuten
  den Rückmeldestand von Einreichungen bei einer Verwaltung in einer anderen mandari-Installation (Issue #542);
  ohne solche Einreichungen eine Abfrage, sonst je fälliger Einreichung ein Abruf.
- ``e2e_fruehere_sicherungen_loeschen``: alle ``WORK_E2E_CLEANUP_INTERVAL_MINUTES`` (Standard 360) Minuten frühere
  Schlüsselsicherungen und Tresore der Ende-zu-Ende-Verschlüsselung nach Ablauf ihrer Frist löschen (Issue #1697).
- ``suchindex_aufraeumen``: täglich alte Grabsteine im Suchindex der eigenen Inhalte löschen (Issue #1698); tut
  nichts, solange ``WORK_SUCHE`` auf ``aus`` (Standard) steht.
- ``papierkorb_leeren``: alle ``WORK_TRASH_INTERVAL_MINUTES`` (Standard 60) Minuten Dokumente endgültig löschen, die
  länger im Papierkorb liegen, als ihre Organisation es eingestellt hat (Issue #1820, ``motions/papierkorb.py``).
- ``benachrichtigungen_buendeln``: jede Minute fällige Benachrichtigungen je Person zu einer Mail zusammenfassen
  (gesammelt nach der ersten, nach der Ruhezeit, täglich oder wöchentlich; Issue #1987, ``notifications/zustellung.py``).
- ``push_geraete_aufraeumen``: täglich Geräte für Push-Mitteilungen löschen, deren Anmeldung abgelaufen oder beendet ist
  (Issue #1987, ``notifications/push.py``).

Die Erinnerung zum Eintragen von TOPs und die automatische Einladung zum festen Zeitpunkt einer Reihe
(Issue #871) laufen im Einladungslauf mit.
"""

from __future__ import annotations

from django.conf import settings
from django.tasks import task

from apps.events.schedule import every

from .durchlauf.abgleich import alle_abgleichen as durchlauf_abgleichen
from .faction.generation import run_faction_schedule_pass
from .faction.invitations import run_faction_invitation_pass
from .faction.protocol_dispatch import run_faction_protocol_pass
from .faction.ris_vorschlaege import alle_abgleichen
from .faction.services import run_faction_reminder_pass
from .organization.auslauf import run_membership_expiry_pass
from .ris.verknuepfungen import abgleichen
from .termine.umfrage import erinnern


def _minuten(name: str, standard: int) -> int:
    return max(1, int(getattr(settings, name, standard)))


@every(minutes=_minuten("FACTION_REMINDER_INTERVAL_MINUTES", 15))
@task
def fraktionserinnerungen_senden() -> None:
    """Erinnert an Fraktionssitzungen (einmal je Sitzung)."""
    run_faction_reminder_pass()


@every(minutes=_minuten("FACTION_INVITATION_INTERVAL_MINUTES", 15))
@task
def fraktionseinladungen_senden() -> None:
    """Versendet fällige Einladungen und Freigabe-Hinweise zu Fraktionssitzungen."""
    run_faction_invitation_pass()


@every(minutes=_minuten("FACTION_SCHEDULE_INTERVAL_MINUTES", 60))
@task
def fraktionssitzungen_erzeugen() -> None:
    """
    Erzeugt Fraktionssitzungen aus Sitzungsreihen, führt die Vorlagen durch die Gremien weiter (Ergebnis, mitwandernde
    Position, Issue #1839) und schlägt den Sitzungen Vorlagen aus dem RIS vor (Issue #1826).
    """
    run_faction_schedule_pass()
    durchlauf_abgleichen()
    alle_abgleichen()


@every(minutes=_minuten("WORK_RIS_RELINK_INTERVAL_MINUTES", 15))
@task
def ris_verknuepfungen_abgleichen() -> dict[str, object]:
    """Hängt Work-Daten nach einer Neuveröffentlichung im RIS um (``WORK_RIS_RELINK``)."""
    return abgleichen().as_dict()


@every(minutes=_minuten("FACTION_PROTOCOL_INTERVAL_MINUTES", 15))
@task
def fraktionsprotokolle_versenden() -> None:
    """Versendet fällige Protokolle von Fraktionssitzungen (nur wenn die Organisation es eingeschaltet hat)."""
    run_faction_protocol_pass()


@every(minutes=_minuten("WORK_POLL_REMINDER_INTERVAL_MINUTES", 60))
@task
def terminumfragen_erinnern() -> dict[str, int]:
    """Erinnert vor der Antwortfrist einer Terminumfrage (einmal je Umfrage, Issue #1489)."""
    return erinnern()


@every(minutes=_minuten("WORK_VERWALTUNG_RUECKMELDUNG_INTERVAL_MINUTES", 15))
@task
def verwaltung_rueckmeldungen_abrufen() -> int:
    """Rückmeldestand von Einreichungen bei anderen Installationen abrufen (Issue #542); Zahl der Abrufe."""
    from .motions.administration_feedback import sync_remote_due

    return sync_remote_due()


@every(minutes=_minuten("WORK_MEMBER_EXPIRY_INTERVAL_MINUTES", 60))
@task
def mitgliedschaften_auslaufen() -> dict[str, object]:
    """Erinnert vor der Löschung und löscht fällige Mitgliedschaften im Auslauf „Nur Lesen“ (Issue #1237)."""
    return run_membership_expiry_pass()


@every(minutes=_minuten("WORK_E2E_CLEANUP_INTERVAL_MINUTES", 360))
@task
def e2e_fruehere_sicherungen_loeschen() -> dict[str, int]:
    """
    Ende-zu-Ende-Verschlüsselung: löscht frühere Schlüsselsicherungen und Tresore nach Ablauf der Frist und
    Nachrichten an Geräte, die seit 30 Tagen niemand abgeholt hat.
    """
    from .e2e.dienste import abgelaufene_vorherige_loeschen, verfallene_nachrichten_loeschen

    return {"personen": abgelaufene_vorherige_loeschen(), "nachrichten": verfallene_nachrichten_loeschen()}


@every(days=1)
@task
def suchindex_aufraeumen() -> dict[str, int]:
    """Grabsteine im Suchindex der eigenen Inhalte löschen, die älter als zwei Tage und als der Schnappschuss ihrer
    Organisation sind (Issue #1698); ohne ``WORK_SUCHE=aktiv`` nichts."""
    if str(getattr(settings, "WORK_SUCHE", "aus")) != "aktiv":
        return {"geloescht": 0}
    from .suche.ablage import grabsteine_aufraeumen

    return {"geloescht": grabsteine_aufraeumen()}


@every(minutes=_minuten("WORK_TRASH_INTERVAL_MINUTES", 60))
@task
def papierkorb_leeren() -> dict[str, object]:
    """Löscht Dokumente nach Ablauf der Frist des Papierkorbs ihrer Organisation endgültig (Issue #1820)."""
    from .motions.papierkorb import automatisch_leeren

    return automatisch_leeren()


@every(minutes=1)
@task
def benachrichtigungen_buendeln() -> dict[str, int]:
    """Fällige Benachrichtigungen je Mitgliedschaft zu einer Mail zusammenfassen und einreihen (Issue #1987)."""
    from .notifications.zustellung import buendeln

    return buendeln()


@every(days=1)
@task
def push_geraete_aufraeumen() -> dict[str, int]:
    """Geräte für Push-Mitteilungen löschen, deren Anmeldung abgelaufen oder beendet ist (Issue #1987)."""
    from .notifications.push import aufraeumen

    return {"geloescht": aufraeumen()}
