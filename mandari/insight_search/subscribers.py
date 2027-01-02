# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Abonnements der Suche (``apps.events.registry.load_subscribers`` importiert dieses Modul).

``suchindex`` (``insight_search.abonnement``) wird nur registriert, wenn
``SEARCH_INDEX_SUBSCRIPTION`` nicht ``aus`` ist. Mit ``schatten`` startet ein neu angelegtes
Abonnement im Schattenbetrieb; danach gilt der Zustand in der Datenbank, der Handler schreibt aber
mit ``schatten`` nie in den Live-Index. Mit ``aktiv`` schreibt er den Live-Index, und die alten Wege
schweigen (Issue #527); steht das Abonnement dann noch auf ``schatten``, hält die Zustellung an, bis es
auf ``aktiv`` steht. Ein neues Abonnement beginnt am Ende des Journals; den Bestand davor liefert der
Vollbau (``manage.py suchindex_schatten aufbauen`` bzw. ``reindex_elasticsearch`` mit ``aktiv``), ältere
Ereignisse holt ``manage.py events_dispatch --replay suchindex --from-seq N`` nach.

``vektorindex`` (``insight_search.vektor.abonnement``, Vektorsuche, Issue #1694) wird nur mit
``VEKTORSUCHE=aktiv`` registriert; den Bestand davor liefert ``manage.py vektorindex aufbauen``.
"""

from __future__ import annotations

from django.conf import settings

from apps.events import subscriber
from insight_search import abonnement


def register() -> bool:
    """Registriert ``suchindex`` je nach Schalter; ``True``, wenn registriert."""
    modus = settings.SEARCH_INDEX_SUBSCRIPTION
    if modus == "aus":
        return False
    subscriber(
        abonnement.NAME,
        types=abonnement.TYPES,
        batch=abonnement.BATCH,
        queue=abonnement.QUEUE,
        transactional=False,
        shadow=modus == "schatten",
    )(abonnement.suchindex)
    return True


def register_vektorindex() -> bool:
    """Registriert ``vektorindex`` (Issue #1694) mit ``VEKTORSUCHE=aktiv``; ``True``, wenn registriert."""
    if settings.VEKTORSUCHE != "aktiv":
        return False
    from insight_search.vektor import abonnement as vektor

    subscriber(
        vektor.NAME,
        types=vektor.TYPES,
        batch=vektor.BATCH,
        queue=vektor.QUEUE,
        # Schreibt Abschnitte und ruft den Einbettungsdienst: keine Transaktion um den ganzen Batch
        transactional=False,
        # Läuft beim nächtlichen Abgleich der Quellen planmäßig nach (Einbettung je Abschnitt); bis dahin findet die
        # Wortsuche neue Dokumente schon. Eine stehende Zustellung fällt trotzdem auf.
        max_lag=2 * 60 * 60,
    )(vektor.vektorindex)
    return True


register()
register_vektorindex()
