# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Personenschlüssel vergeben, lesen und vernichten (Issue #1696).

- **Vorrat:** Schlüssel entstehen im Voraus. Nach jeder erfolgreichen Sicherung des Tresors markiert
  ``tresor_sicherung_bestaetigen`` die darin enthaltenen als ``gesichert``; vergeben werden zuerst gesicherte. Geht der
  Tresor verloren, steckt so auch der Schlüssel einer Person, die nach der letzten Sicherung angelegt wurde, in dieser
  Sicherung. Ist kein gesicherter mehr da, wird trotzdem vergeben (Verfügbarkeit vor Strenge) und gewarnt.
- **Lesen:** Ein Prozess hält einen entpackten Schlüssel höchstens ``CACHE_SEKUNDEN``; danach liest er ihn neu, damit
  eine Vernichtung schnell überall wirkt. Nie im gemeinsamen Zwischenspeicher, nie im Protokoll.
- **Vernichten:** Zeile löschen, Kennung ins Vernichtungsprotokoll. Ab dann ist jeder Geheimtext mit diesem Schlüssel
  unlesbar – auch in jeder Sicherung der Hauptdatenbank.
"""

from __future__ import annotations

import logging
import threading
import time
import uuid
from datetime import datetime, timedelta
from typing import Any

from cryptography.exceptions import InvalidTag
from django.db import transaction
from django.utils import timezone

from apps.common.encryption import decrypt_key, encrypt_key, generate_key
from apps.common.feldverschluesselung import Transaktionsspeicher
from apps.tresor.models import Personenschluessel, Vernichtung
from apps.tresor.router import tresor_datenbank

logger = logging.getLogger(__name__)

#: Ziel und Untergrenze des Vorrats unvergebener Schlüssel
VORRAT_ZIEL = 200
VORRAT_MINDESTENS = 50
#: So lange hält ein Prozess einen entpackten Personenschlüssel
CACHE_SEKUNDEN = 60
#: Sicherheitsabstand: als gesichert gilt nur, was so lange vor dem Beginn des Dumps erzeugt wurde (Commit-Verzug)
SICHERUNG_ABSTAND = timedelta(minutes=5)

#: Inhaber eines Personenschlüssels in der Hauptdatenbank (Spalte ``personenschluessel``) → Anlass der Vernichtung,
#: wenn er gelöscht wird (``signals.py``). Wer hier fehlt, dessen Schlüssel würde beim Löschen nicht vernichtet, und
#: nach einer Wiederherstellung des Tresors erkennten weder ``schluessel_vergeben`` noch ``tresor_abgleich`` ihn als
#: vergeben (er ginge ein zweites Mal hinaus). Der Test ``test_jeder_inhaber_eines_personenschluessels_ist_dem_tresor_bekannt``
#: prüft alle Modelle mit ``PersonenschluesselFeld``.
INHABER: dict[str, str] = {
    "accounts.User": Vernichtung.Anlass.KONTO_GELOESCHT,
    "session.SessionPerson": Vernichtung.Anlass.PERSON_GELOESCHT,
    # Bürgerdaten in Insight: Schlüssel je Anfrage bzw. Abo (Issue #1696)
    "insight_core.ContactRequest": Vernichtung.Anlass.BUERGERDATEN_GELOESCHT,
    "insight_core.DecisionSubscription": Vernichtung.Anlass.BUERGERDATEN_GELOESCHT,
    "insight_core.VorgangAbo": Vernichtung.Anlass.BUERGERDATEN_GELOESCHT,
}
INHABER_MODELLE: tuple[str, ...] = tuple(INHABER)

_cache: dict[uuid.UUID, tuple[float, bytes | None]] = {}
_sperre = threading.Lock()


def _neu(*, vergeben: bool) -> Personenschluessel:
    return Personenschluessel(
        eingepackt=encrypt_key(generate_key()),
        vergeben_am=timezone.now() if vergeben else None,
    )


def vorrat_auffuellen(ziel: int = VORRAT_ZIEL) -> int:
    """Unvergebene Schlüssel bis ``ziel`` erzeugen; liefert die Zahl der neuen."""
    db = tresor_datenbank()
    fehlen = ziel - Personenschluessel.objects.using(db).filter(vergeben_am__isnull=True).count()
    if fehlen <= 0:
        return 0
    Personenschluessel.objects.using(db).bulk_create([_neu(vergeben=False) for _ in range(fehlen)])
    return fehlen


def genannt_in_hauptdatenbank(kennungen: Any) -> set[uuid.UUID]:
    """Welche dieser Kennungen ein Inhaber in der Hauptdatenbank trägt."""
    from django.apps import apps

    liste = list(kennungen)
    gefunden: set[uuid.UUID] = set()
    for label in INHABER_MODELLE:
        modell = apps.get_model(label)
        gefunden.update(
            modell._base_manager.filter(personenschluessel__in=liste).values_list("personenschluessel", flat=True)
        )
    return gefunden


def schluessel_vergeben() -> uuid.UUID:
    """
    Einen Schlüssel aus dem Vorrat (bevorzugt gesichert) einer neuen Person zuordnen; liefert seine Kennung.

    Nie einen, den ein Inhaber schon trägt: Nach dem Zurückspielen einer älteren Tresor-Sicherung stehen vergebene
    Schlüssel dort wieder als Vorrat. Sie werden hier als vergeben nachgetragen und übersprungen.
    """
    db = tresor_datenbank()
    for _versuch in range(20):
        with transaction.atomic(using=db):
            kandidaten = list(
                Personenschluessel.objects.using(db)
                .select_for_update(skip_locked=True)
                .filter(vergeben_am__isnull=True)
                .order_by("-gesichert", "erzeugt_am")[:10]
            )
            belegt = genannt_in_hauptdatenbank(z.pk for z in kandidaten)
            if belegt:
                Personenschluessel.objects.using(db).filter(pk__in=belegt).update(vergeben_am=timezone.now())
                logger.error("Vergebene Personenschlüssel standen im Vorrat (Tresor aus älterer Sicherung?)")
            frei = [z for z in kandidaten if z.pk not in belegt]
            if not frei and kandidaten:
                continue
            if frei:
                zeile = frei[0]
                zeile.vergeben_am = timezone.now()
                zeile.save(using=db, update_fields=["vergeben_am"])
            else:
                zeile = _neu(vergeben=True)
                zeile.save(using=db)
            if not zeile.gesichert:
                logger.warning("Personenschlüssel ohne Sicherung vergeben: Vorrat gesicherter Schlüssel leer")
            break
    else:
        zeile = _neu(vergeben=True)
        zeile.save(using=db)
    if Personenschluessel.objects.using(db).filter(vergeben_am__isnull=True).count() < VORRAT_MINDESTENS:
        vorrat_auffuellen()
    return zeile.id


def schluessel(kennung: uuid.UUID, *, neu_laden: bool = False) -> bytes | None:
    """Entpackter Personenschlüssel oder ``None`` (vernichtet, fehlt oder nicht lesbar)."""
    jetzt = time.monotonic()
    with _sperre:
        for alt in [k for k, (zeit, _wert) in _cache.items() if jetzt - zeit >= CACHE_SEKUNDEN]:
            del _cache[alt]  # abgelaufene Schlüssel nicht im Speicher liegen lassen
        eintrag = _cache.get(kennung)
    if eintrag is not None and not neu_laden:
        return eintrag[1]
    if not neu_laden and transaction.get_connection(tresor_datenbank()).in_atomic_block:
        lokal = Transaktionsspeicher(tresor_datenbank()).holen(("person", kennung))
        if lokal is not None:
            return lokal  # type: ignore[no-any-return]
    eingepackt = (
        Personenschluessel.objects.using(tresor_datenbank())
        .filter(pk=kennung)
        .values_list("eingepackt", flat=True)
        .first()
    )
    wert: bytes | None = None
    if eingepackt:
        try:
            wert = decrypt_key(bytes(eingepackt))
        except InvalidTag:
            logger.error("Personenschlüssel nicht lesbar", extra={"schluessel": str(kennung)})
    if transaction.get_connection(tresor_datenbank()).in_atomic_block:
        # In einer offenen Transaktion kann der Schlüssel gerade erst entstanden sein (Rollback möglich): nur solange
        # diese Transaktion läuft, nie im Prozessspeicher
        Transaktionsspeicher(tresor_datenbank()).ablegen(("person", kennung), wert)
    else:
        with _sperre:
            _cache[kennung] = (jetzt, wert)
    return wert


def ist_vernichtet(kennung: uuid.UUID) -> bool:
    return Vernichtung.objects.using(tresor_datenbank()).filter(pk=kennung).exists()


def vernichten(kennung: uuid.UUID, anlass: str) -> bool:
    """Schlüssel im Tresor vernichten (Zeile löschen, Vernichtungsprotokoll). ``True``, wenn er noch da war."""
    db = tresor_datenbank()
    with transaction.atomic(using=db):
        geloescht, _ = Personenschluessel.objects.using(db).filter(pk=kennung).delete()
        Vernichtung.objects.using(db).get_or_create(pk=kennung, defaults={"anlass": anlass})
    with _sperre:
        _cache.pop(kennung, None)
    Transaktionsspeicher(db).verwerfen(("person", kennung))
    logger.info("Personenschlüssel vernichtet", extra={"schluessel": str(kennung), "anlass": anlass})
    return bool(geloescht)


#: Aktion im Sicherheitsprotokoll der Hauptdatenbank (``accounts.SecurityAuditLog``, Ereignis ``betrieb``)
AKTION_VERNICHTET = "personenschluessel_vernichtet"


def vernichtung_vormerken(kennung: uuid.UUID | None, anlass: str, *, using: str = "default") -> None:
    """
    Vernichtung beauftragen, **in** der Transaktion der Löschung: Erst ein Eintrag im Sicherheitsprotokoll der
    Hauptdatenbank (Kennung und Anlass, keine Personendaten), dann nach dem Commit die Vernichtung im Tresor.

    Rollt die Löschung zurück, verschwinden Eintrag und Auftrag. Scheitert die Vernichtung nach dem Commit (Tresor
    kurz nicht erreichbar), steht der Auftrag im Protokoll; ``tresor_abgleich --nur-vernichten --apply`` (regelmäßig)
    holt sie nach. Dasselbe gilt, wenn der Tresor aus einer älteren Sicherung zurückkommt.
    """
    if kennung is None:
        return
    from apps.accounts.models import SecurityAuditLog

    SecurityAuditLog.objects.using(using).create(
        event="betrieb",
        details={"aktion": AKTION_VERNICHTET, "schluessel": str(kennung), "anlass": str(anlass)},
    )
    transaction.on_commit(lambda: vernichten(kennung, anlass), using=using, robust=True)


def vernichtungen_laut_hauptdatenbank() -> dict[uuid.UUID, str]:
    """Kennung → Anlass aller Vernichtungen, die das Sicherheitsprotokoll der Hauptdatenbank nennt."""
    from apps.accounts.models import SecurityAuditLog

    kennungen: dict[uuid.UUID, str] = {}
    for details in SecurityAuditLog.objects.filter(event="betrieb", details__aktion=AKTION_VERNICHTET).values_list(
        "details", flat=True
    ):
        try:
            kennungen[uuid.UUID(str(details.get("schluessel")))] = str(details.get("anlass") or "")
        except (ValueError, AttributeError):
            continue
    return kennungen


def sicherung_bestaetigen(bis: datetime) -> int:
    """
    Schlüssel, die sicher in der Sicherung stecken, als gesichert markieren: erzeugt bis ``SICHERUNG_ABSTAND`` vor
    ``bis`` (Beginn des Dumps). Was kurz davor erzeugt, aber erst danach festgeschrieben wurde, fehlt im Dump.
    """
    return (
        Personenschluessel.objects.using(tresor_datenbank())
        .filter(erzeugt_am__lte=bis - SICHERUNG_ABSTAND, gesichert=False)
        .update(gesichert=True)
    )


def cache_leeren() -> None:
    with _sperre:
        _cache.clear()
    Transaktionsspeicher(tresor_datenbank()).leeren()


def stand() -> dict[str, Any]:
    """Zahlen für ``doctor`` und Überwachung, ohne Schlüssel."""
    db = tresor_datenbank()
    alle = Personenschluessel.objects.using(db)
    return {
        "datenbank": db,
        "vergeben": alle.filter(vergeben_am__isnull=False).count(),
        "vorrat": alle.filter(vergeben_am__isnull=True).count(),
        "vorrat_gesichert": alle.filter(vergeben_am__isnull=True, gesichert=True).count(),
        "vernichtet": Vernichtung.objects.using(db).count(),
    }
