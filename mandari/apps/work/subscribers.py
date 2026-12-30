# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Abonnements des Work-Moduls (``apps.events.registry.load_subscribers`` importiert dieses Modul).

``work.suche`` (``apps.work.suche.abonnement``, Issue #1698) hält den verschlüsselten Suchindex der eigenen Inhalte
aktuell; registriert nur mit ``WORK_SUCHE=aktiv``.

``benachrichtigung`` (``apps.work.notifications.abonnement``) wird nur registriert, wenn
``WORK_NOTIFICATION_SUBSCRIPTION`` nicht ``aus`` ist. Mit ``schatten`` startet ein neu angelegtes
Abonnement im Schattenbetrieb und vergleicht nur; danach gilt der Zustand in der Datenbank, der Handler
legt aber mit ``schatten`` nie Benachrichtigungen an. Ein neues Abonnement beginnt am Ende des Journals.

``work.echtzeit`` (``apps.work.echtzeit.ris_hinweise``, Issue #1821) meldet offenen Startseiten, dass sich Sitzungen oder
Tagesordnungen einer Kommune im Ratsinformationssystem geändert haben. Es schreibt nichts (keine Transaktion), liest
keinen Bestand und beginnt am Ende des Journals: Verpasste Hinweise holt keine Seite nach, sie lädt beim nächsten
Öffnen ohnehin neu.

``work.vorschlaege`` (``apps.work.faction.ris_vorschlaege``, Issue #1826) gleicht bei neuen Sitzungen, Tagesordnungen
und Beratungen einer Kommune die Vorschläge der Fraktionssitzungen ihrer Organisationen ab. Der Abgleich stellt jedes
Mal denselben Sollzustand her; er beginnt am Ende des Journals, den Bestand holt der stündliche Lauf.

``work.durchlauf`` (``apps.work.durchlauf.abgleich``, Issue #1839) führt beratene Vorlagen weiter: Ergebnis an die Position,
Position als Vorschlag ins nächste Gremium, Aufgaben zu Reden mit der Sitzung. Beginn und Wiederholung wie oben.
"""

from __future__ import annotations

from django.conf import settings

from apps.events import subscriber
from apps.work.notifications import abonnement
from apps.work.suche import abonnement as suche_abonnement


def register() -> bool:
    """Registriert ``benachrichtigung`` je nach Schalter; ``True``, wenn registriert."""
    modus = settings.WORK_NOTIFICATION_SUBSCRIPTION
    if modus == "aus":
        return False
    subscriber(
        abonnement.NAME,
        types=abonnement.TYPES,
        batch=abonnement.BATCH,
        queue=abonnement.QUEUE,
        transactional=True,
        shadow=modus == "schatten",
    )(abonnement.benachrichtigung)
    return True


def register_suche() -> bool:
    """Registriert ``work.suche`` (Issue #1698), nur mit ``WORK_SUCHE=aktiv``."""
    if settings.WORK_SUCHE != "aktiv":
        return False
    subscriber(
        suche_abonnement.NAME,
        types=suche_abonnement.TYPES,
        batch=suche_abonnement.BATCH,
        queue=suche_abonnement.QUEUE,
        transactional=False,
    )(suche_abonnement.suchindex)
    return True


def register_echtzeit() -> None:
    """Registriert ``work.echtzeit`` (Issue #1821): Hinweise der Startseite zu Sitzungen aus dem RIS."""
    from apps.work import echtzeit

    subscriber(
        echtzeit.ABONNEMENT,
        types=echtzeit.RIS_TYPEN,
        batch=echtzeit.ABONNEMENT_BATCH,
        transactional=False,
    )(echtzeit.ris_hinweise)


def register_vorschlaege() -> None:
    """Registriert ``work.vorschlaege`` (Issue #1826): Vorlagen aus dem RIS als Vorschläge in die Fraktionssitzung."""
    from apps.work.faction import ris_vorschlaege

    subscriber(
        ris_vorschlaege.ABONNEMENT,
        types=ris_vorschlaege.RIS_TYPEN,
        batch=ris_vorschlaege.ABONNEMENT_BATCH,
        transactional=False,
    )(ris_vorschlaege.aus_dem_ris)


def register_durchlauf() -> None:
    """Registriert ``work.durchlauf`` (Issue #1839): Ergebnis und Position einer Vorlage durch die Gremien."""
    from apps.work.durchlauf import abgleich

    subscriber(
        abgleich.ABONNEMENT,
        types=abgleich.RIS_TYPEN,
        batch=abgleich.ABONNEMENT_BATCH,
        transactional=False,
    )(abgleich.aus_dem_ris)


register()
register_suche()
register_echtzeit()
register_vorschlaege()
register_durchlauf()
