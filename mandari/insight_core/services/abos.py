# SPDX-License-Identifier: AGPL-3.0-or-later
"""
E-Mail-Benachrichtigungen des Bürgerportals: eintragen, ändern, bestätigen, beenden (``views/subscriptions.py``).

Abos kommen ohne Anmeldung, bestätigt über einen Link aus dem Postfach (Double-Opt-in), und gehören dem Bürgerportal,
nicht einem Mandanten von Session oder Work; sie laufen deshalb nicht über die Befehlsschicht. Geschrieben wird nur
hier, nie in den Views (Kennzahl K9). Die Views lesen das Formular und entscheiden über Drosselung und Antwort.
"""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from typing import Any

from django.utils import timezone

from ..models import InsightSubscriber

TAKTE = ("weekly", "biweekly")
RADIUS_STANDARD = 500


@dataclass(frozen=True)
class Wunsch:
    """Was ein Abo beobachten soll: Umgebung eines Orts und/oder ein Suchbegriff, dazu der Takt der Sammelmail."""

    lat: Decimal | None = None
    lon: Decimal | None = None
    ortsname: str = ""
    radius: int = RADIUS_STANDARD
    stichwort: str = ""
    takt: str = "weekly"

    @property
    def nachbarschaft(self) -> bool:
        return self.lat is not None and self.lon is not None

    @property
    def leer(self) -> bool:
        return not self.nachbarschaft and not self.stichwort


def eintragen(email: str, body: Any, wunsch: Wunsch) -> tuple[InsightSubscriber, bool]:
    """
    Abo anlegen oder auffrischen; ``True``, wenn es schon bestätigt und aktiv war (dann bleibt es unverändert).

    Ein abgemeldetes Abo gilt erst wieder mit der Bestätigung aus dem Postfach: Sonst könnte jede Person, die die
    Adresse kennt, es wieder einschalten.
    """
    subscriber, created = InsightSubscriber.objects.get_or_create(
        email=email, body=body, defaults={"digest_frequency": _takt(wunsch.takt)}
    )
    if not created and subscriber.confirmed and subscriber.unsubscribed_at is None:
        return subscriber, True
    _uebernehmen(subscriber, wunsch)
    if subscriber.unsubscribed_at is not None:
        subscriber.confirmed = False
    subscriber.unsubscribed_at = None
    subscriber.save()
    return subscriber, False


def aendern(subscriber: InsightSubscriber, wunsch: Wunsch) -> None:
    """Abo über den Verwaltungslink aus der Mail ändern."""
    _uebernehmen(subscriber, wunsch)
    subscriber.save()


def bestaetigen(subscriber: InsightSubscriber) -> None:
    """Bestätigung aus dem Postfach."""
    subscriber.confirmed = True
    subscriber.confirmed_at = timezone.now()
    subscriber.save(update_fields=["confirmed", "confirmed_at", "updated_at"])


def beenden(subscriber: InsightSubscriber) -> None:
    """Abmelden (bleibt immer möglich); ein schon beendetes Abo bleibt, wie es ist."""
    if subscriber.unsubscribed_at is None:
        subscriber.unsubscribed_at = timezone.now()
        subscriber.save(update_fields=["unsubscribed_at", "updated_at"])


def _uebernehmen(subscriber: InsightSubscriber, wunsch: Wunsch) -> None:
    subscriber.neighborhood_active = wunsch.nachbarschaft
    if wunsch.nachbarschaft:
        subscriber.neighborhood_lat = wunsch.lat
        subscriber.neighborhood_lon = wunsch.lon
        subscriber.neighborhood_name = wunsch.ortsname or None
        subscriber.neighborhood_radius = wunsch.radius
    else:
        subscriber.neighborhood_lat = None
        subscriber.neighborhood_lon = None
        subscriber.neighborhood_name = None
    subscriber.keyword_active = bool(wunsch.stichwort)
    subscriber.keyword = wunsch.stichwort or None
    subscriber.digest_frequency = _takt(wunsch.takt)


def _takt(takt: str) -> str:
    return takt if takt in TAKTE else "weekly"
