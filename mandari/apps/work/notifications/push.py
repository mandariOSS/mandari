# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Push-Mitteilungen auf Geräten der Person (Issue #1987): was wann auf welchem Gerät erscheint. Das Protokoll steht in
``webpush.py``.

- **Ein Gerät** ist ein Browser oder die auf dem Startbildschirm abgelegte App. Die Person schaltet jedes selbst ein; es
  gilt für alle ihre Organisationen und hängt an ihrer Anmeldung (``PushGeraet``). Endet die, kommt nichts mehr.
- **Was kommt**, regeln die Benachrichtigungseinstellungen je Organisation und Art; ohne eigene Einstellung nur, was die
  Person selbst betrifft oder eilt (``PUSH_VORGABE``).
- **Sperrbildschirm:** Ohne ausdrückliche Wahl nennt die Mitteilung nur Art und Organisation, nie Titel oder Text.
- **Ruhezeit:** Währenddessen bleibt das Gerät still. Danach kommt eine Mitteilung über alles noch Ungelesene
  (braucht den Worker; ohne ihn steht es in der Glocke).
- **Gelesen heißt erledigt**, und nach ``GILT`` lohnt sich eine Mitteilung nicht mehr.

Vor jedem Versand gelten dieselben Prüfungen wie bei der E-Mail (``background_tasks._empfaenger_hindernis``): Eine
Mitteilung lässt sich nicht zurückholen.
"""

from __future__ import annotations

import base64
import hashlib
import json
import logging
import uuid
from collections.abc import Sequence
from datetime import datetime, timedelta
from importlib import import_module
from typing import Any, Final, cast

from django.conf import settings
from django.contrib.auth import HASH_SESSION_KEY, SESSION_KEY
from django.contrib.sessions.models import Session
from django.db import IntegrityError, transaction
from django.db.models import Exists, OuterRef, Q
from django.urls import reverse
from django.utils import timezone
from django.utils.crypto import constant_time_compare

from apps.common.feldverschluesselung import UnlesbarJSON, blind_index_plattform

from . import webpush
from .models import (
    ANNOUNCEMENT_WITHDRAWN_KEY,
    PUSH_VORGABE,
    Notification,
    NotificationPreference,
    NotificationType,
    PushGeraet,
)
from .zustellung import bezug, link_mit_kennung, ruhezeit, ruhezeit_ende, zeitplan_laeuft

logger = logging.getLogger(__name__)

ZWECK_ZIEL: Final = "push.ziel"
#: Danach geht eine Mitteilung nicht mehr hinaus, und der Pushdienst verwirft eine noch nicht zugestellte
GILT: Final = timedelta(hours=12)
#: Mehr Geräte hält ein Konto nicht; ein weiteres löst das älteste ab
HOECHSTENS_GERAETE: Final = 20
TEXT_HOECHSTENS: Final = 240
#: So weit vor der ersten Benachrichtigung in einer Ruhezeit sucht die Sammelmitteilung noch: Zwei gleichzeitig entstandene
#: merken ihren Auftrag nicht in der Reihenfolge ihrer Zeitpunkte vor
VORLAUF: Final = timedelta(minutes=5)

#: Diese Arten weckt der Pushdienst auch im Stromsparmodus sofort zu
EILIG: Final = frozenset(
    {
        NotificationType.MEETING_REMINDER.value,
        NotificationType.MEETING_CANCELLED.value,
        NotificationType.FACTION_MEETING_REMINDER.value,
    }
)

ANMELDUNG_UNBEKANNT: Final = "Diese Anmeldung gilt nicht mehr. Bitte die Seite neu laden."


def aktiv() -> bool:
    """
    Bietet diese Installation Push-Mitteilungen an? Nur wenn der Betreiber sie einschaltet (``WEB_PUSH``). In der
    öffentlichen Demo teilen sich viele ein Konto: nein.
    """
    return bool(getattr(settings, "WEB_PUSH", False)) and not getattr(settings, "DEMO_INSTANCE", False)


# ---------------------------------------------------------------------------
# Geräte
# ---------------------------------------------------------------------------


def geraete(user: Any) -> list[PushGeraet]:
    """Eingerichtete Geräte der Person, das neueste zuerst."""
    return list(PushGeraet.objects.filter(user=user).select_related("sitzung"))


def kennung(ziel: str) -> uuid.UUID:
    """
    Kennung des Geräts mit dieser Adresse beim Pushdienst: die ersten 128 Bit ihres Prüfwerts mit einem geheimen
    Schlüssel. Dieselbe Adresse ergibt dasselbe Gerät; auf die Adresse schließen lässt die Kennung nicht.
    """
    return uuid.UUID(hex=blind_index_plattform(ziel, zweck=ZWECK_ZIEL)[:32])


def einrichten(
    user: Any, sitzung: Any, abo: webpush.Abo, *, name: str = "", inhalt_zeigen: bool | None = None
) -> tuple[PushGeraet, bool]:
    """
    Gerät für diese Anmeldung einrichten oder sein Abonnement erneuern; dazu, ob es neu ist. Ohne ``name`` und
    ``inhalt_zeigen`` behält ein bekanntes Gerät seine Angaben (etwa nach einer neuen Anmeldung im selben Browser).

    Dieselbe Adresse gehört immer nur einem Gerät: Meldet sich im selben Browser eine andere Person an und schaltet
    Mitteilungen ein, bekommt nur noch sie welche.
    """
    try:
        return _einrichten(user, sitzung, abo, name, inhalt_zeigen)
    except IntegrityError:
        # Zwei Tabs zugleich: Das andere hat das Gerät eben angelegt
        return _einrichten(user, sitzung, abo, name, inhalt_zeigen)


def _einrichten(
    user: Any, sitzung: Any, abo: webpush.Abo, name: str, inhalt_zeigen: bool | None
) -> tuple[PushGeraet, bool]:
    ziel = kennung(abo.ziel)
    with transaction.atomic():
        gleiche = PushGeraet.objects.select_for_update().filter(Q(pk=ziel) | Q(sitzung=sitzung))
        eigene = sorted((g for g in gleiche if g.user_id == user.pk), key=lambda g: g.pk != ziel)
        bisher = eigene[0] if eigene else None
        # Vergibt der Browser eine neue Adresse, löst ein neuer Eintrag den alten ab
        weiter = bisher is not None and bisher.pk == ziel
        PushGeraet.objects.filter(pk__in=[g.pk for g in gleiche if not (weiter and g is bisher)]).delete()
        geraet = bisher if bisher is not None and weiter else PushGeraet(pk=ziel, user=user)
        geraet.sitzung = sitzung
        geraet.abo = abo.als_ablage()
        geraet.name = name[:120] or (bisher.name if bisher is not None else "") or "Unbekanntes Gerät"
        if inhalt_zeigen is not None:
            geraet.inhalt_zeigen = inhalt_zeigen
        elif bisher is not None:
            geraet.inhalt_zeigen = bisher.inhalt_zeigen
        geraet.save(force_insert=not weiter)
        ueberzaehlig = PushGeraet.objects.filter(user=user).order_by("-eingerichtet_am")
        PushGeraet.objects.filter(pk__in=list(ueberzaehlig.values_list("pk", flat=True)[HOECHSTENS_GERAETE:])).delete()
    return geraet, bisher is None


def anmeldung_gilt(sitzung: Any, user: Any) -> bool:
    """
    Gilt die Anmeldung noch, an der ein Gerät hängt? Dieselben Fragen wie bei jeder Anfrage: Sitzung vorhanden und nicht
    abgelaufen, dasselbe Konto, Passwort seither nicht geändert.
    """
    speicher = import_module(settings.SESSION_ENGINE).SessionStore(sitzung.session_key)
    if not user.is_active or speicher.get(SESSION_KEY) != str(user.pk):
        return False
    pruefwert = str(speicher.get(HASH_SESSION_KEY) or "")
    gueltig = [user.get_session_auth_hash(), *user.get_session_auth_fallback_hash()]
    return any(constant_time_compare(pruefwert, wert) for wert in gueltig)


def aufraeumen() -> int:
    """
    Geräte löschen, deren Anmeldung abgelaufen oder beendet ist; liefert ihre Zahl. Vor einem Versand prüft
    ``anmeldung_gilt`` das ohnehin. Ohne neue Benachrichtigung bliebe das Abonnement sonst liegen.
    """
    gueltig = Session.objects.filter(session_key=OuterRef("sitzung__session_key"), expire_date__gt=timezone.now())
    return PushGeraet.objects.filter(~Exists(gueltig)).delete()[0]


# ---------------------------------------------------------------------------
# Wann
# ---------------------------------------------------------------------------


def erwuenscht(prefs: NotificationPreference | None, notification_type: str) -> bool:
    """Will die Person zu dieser Art Push-Mitteilungen? Ohne Einstellung: nur bei Persönlichem und Eiligem."""
    if prefs is None:
        return notification_type in PUSH_VORGABE
    return bool(cast(Any, prefs).is_type_enabled(notification_type, "push"))


def planen(notification: Notification) -> None:
    """Zu einer neuen Benachrichtigung je Gerät einen Auftrag einreihen; in der Ruhezeit einen für danach."""
    if not aktiv():
        return
    recipient = cast(Any, notification.recipient)
    ziele = list(PushGeraet.objects.filter(user_id=recipient.user_id).values_list("pk", flat=True))
    if not ziele:
        return
    prefs = NotificationPreference.objects.filter(membership=recipient).first()
    if not erwuenscht(prefs, notification.notification_type):
        return
    jetzt = timezone.now()
    ruhe = ruhezeit(prefs, jetzt) if prefs is not None else None
    if ruhe is None:
        _einreihen(ziele, [notification.pk], schluessel=str(notification.pk), bis=jetzt + GILT)
    elif zeitplan_laeuft():
        from apps.events.tasks_backend import journal_backend
        from apps.work.background_tasks import push_nach_ruhezeit

        beginn, ende = ruhe
        # Was vor der Ruhezeit kam, hat das Gerät schon gezeigt
        seit = max(beginn, notification.created_at - VORLAUF)
        journal_backend().enqueue_once(
            cast(Any, push_nach_ruhezeit),
            f"{recipient.pk}:{ende.isoformat()}",
            [str(recipient.pk), seit.isoformat(), ende.isoformat()],
            {},
            run_after=ende,
        )


def _einreihen(ziele: Sequence[Any], kennungen: Sequence[Any], *, schluessel: str, bis: datetime) -> None:
    from apps.events.tasks_backend import enqueue_once
    from apps.work.background_tasks import push_an_geraet

    for ziel in ziele:
        enqueue_once(
            cast(Any, push_an_geraet),
            f"{schluessel}:{ziel}",
            str(ziel),
            [str(kennung) for kennung in kennungen],
            bis.isoformat(),
        )


def nach_ruhezeit(membership_id: str, seit: datetime, ende: datetime) -> int:
    """Auftrag am Ende der Ruhezeit: alles noch Ungelesene daraus in einer Mitteilung je Gerät; liefert die Anzahl."""
    offen = list(
        Notification.objects.filter(
            recipient_id=uuid.UUID(membership_id), is_read=False, created_at__gte=seit, created_at__lt=ende
        ).select_related("recipient__user", "recipient__organization")
    )
    prefs = NotificationPreference.objects.filter(membership_id=membership_id).first()
    offen = [zeile for zeile in offen if _hindernis(zeile, prefs) is None]
    if not offen:
        return 0
    recipient = cast(Any, offen[0].recipient)
    ziele = list(PushGeraet.objects.filter(user_id=recipient.user_id).values_list("pk", flat=True))
    schluessel = f"{membership_id}:{ende.isoformat()}"
    _einreihen(ziele, [zeile.pk for zeile in offen], schluessel=schluessel, bis=timezone.now() + GILT)
    return len(offen)


def _hindernis(notification: Notification, prefs: NotificationPreference | None) -> str | None:
    """Grund, warum eine Mitteilung doch nicht (mehr) hinausgeht, sonst ``None``."""
    from apps.work.background_tasks import _empfaenger_hindernis

    if notification.is_read:
        return "already read in mandari"
    if isinstance(notification.metadata, dict) and notification.metadata.get(ANNOUNCEMENT_WITHDRAWN_KEY):
        return "announcement withdrawn"
    if not erwuenscht(prefs, notification.notification_type):
        return "push disabled for this type"
    return _empfaenger_hindernis(notification)


# ---------------------------------------------------------------------------
# Was
# ---------------------------------------------------------------------------


def _thema(*teile: object) -> str:
    """Kurzer Schlüssel, unter dem eine spätere Mitteilung eine frühere ersetzt; verrät dem Pushdienst nichts."""
    summe = hashlib.sha256(":".join(str(teil) for teil in teile).encode("utf-8")).digest()
    return base64.urlsafe_b64encode(summe[:24]).decode("ascii")


def _gekuerzt(text: str) -> str:
    einzeilig = " ".join(text.split())
    return einzeilig if len(einzeilig) <= TEXT_HOECHSTENS else f"{einzeilig[: TEXT_HOECHSTENS - 1].rstrip()}…"


def nutzlast(offen: Sequence[Notification], geraet: PushGeraet) -> dict[str, Any]:
    """Was der Service Worker (``templates/pwa/sw.js``) anzeigt: eine Benachrichtigung oder eine Zusammenfassung."""
    from .services import NotificationHub

    neueste = max(offen, key=lambda zeile: zeile.created_at)
    recipient = cast(Any, neueste.recipient)
    organisation = recipient.organization
    if len(offen) > 1:
        titel, text = f"{len(offen)} neue Benachrichtigungen", organisation.name
        ziel = reverse("work:notifications", kwargs={"org_slug": organisation.slug})
        thema = _thema(geraet.pk, "sammlung", organisation.pk)
    else:
        titel, text = str(cast(Any, neueste).get_notification_type_display()), organisation.name
        if geraet.inhalt_zeigen:
            titel, text = _gekuerzt(neueste.title), _gekuerzt(neueste.message)
        ziel = link_mit_kennung(neueste)
        thema = _thema(geraet.pk, bezug(neueste) or neueste.pk)
    return {
        "titel": titel,
        "text": text,
        "ziel": ziel,
        "thema": thema,
        "organisation": organisation.slug,
        "zeit": int(neueste.created_at.timestamp() * 1000),
        "ungelesen": cast(Any, NotificationHub).get_unread_count(recipient),
    }


# ---------------------------------------------------------------------------
# Versand
# ---------------------------------------------------------------------------


def _unveraendert(geraet: PushGeraet) -> Any:
    """
    Das Gerät, wie es geladen und geprüft wurde. Hat inzwischen eine andere Anmeldung in diesem Browser Mitteilungen
    eingeschaltet, trägt ihr Eintrag dieselbe Kennung; er ist hier nicht gemeint.
    """
    return PushGeraet.objects.filter(pk=geraet.pk, sitzung_id=geraet.sitzung_id)


def _abgeben(geraet: PushGeraet, daten: dict[str, Any], *, eilig: bool, ttl: int) -> bool:
    """An den Pushdienst geben; ``False``, wenn das Gerät nichts mehr bekommt. Ein erloschenes Gerät wird entfernt."""
    if isinstance(geraet.abo, UnlesbarJSON):
        raise webpush.PushFehlgeschlagenError("Personenschlüssel gerade nicht zu haben")
    if not geraet.abo or not anmeldung_gilt(geraet.sitzung, geraet.user):
        _unveraendert(geraet).delete()
        return False
    # Unmittelbar vor dem Versand: Gehört der Browser jetzt einer anderen Person, bekäme sie eine Mitteilung der vorigen
    if not _unveraendert(geraet).exists():
        return False
    try:
        webpush.senden(
            webpush.Abo.aus_ablage(geraet.abo),
            json.dumps(daten, ensure_ascii=False, separators=(",", ":")).encode("utf-8"),
            ttl=ttl,
            dringlichkeit="high" if eilig else "normal",
            thema=str(daten["thema"]),
        )
    except webpush.AboErloschenError as exc:
        logger.info("Push-Gerät %s entfernt, Abonnement erloschen (%s)", geraet.pk, exc)
        _unveraendert(geraet).delete()
        return False
    except webpush.AboUngueltigError:
        # Der Pushdienst steht nicht (mehr) auf der Liste dieser Installation
        logger.warning("Push-Gerät %s: Pushdienst nicht zugelassen", geraet.pk)
        return False
    _unveraendert(geraet).update(zuletzt_am=timezone.now())
    return True


def _nach_der_ruhe(geraet: PushGeraet, kennungen: Sequence[str], ende: datetime) -> None:
    """Begann die Ruhezeit nach dem Einreihen (der Pushdienst antwortete nicht), versucht es der Auftrag danach erneut."""
    if not zeitplan_laeuft():
        return
    from apps.events.tasks_backend import journal_backend
    from apps.work.background_tasks import push_an_geraet

    journal_backend().enqueue_once(
        cast(Any, push_an_geraet),
        f"{_thema(*kennungen)}:{ende.isoformat()}:{geraet.pk}",
        [str(geraet.pk), list(kennungen), (ende + GILT).isoformat()],
        {},
        run_after=ende,
    )


def an_geraet(geraet_id: str, kennungen: Sequence[str], bis: datetime) -> bool:
    """Auftrag je Gerät: eine oder mehrere Benachrichtigungen zeigen, soweit sie noch offen sind."""
    rest = int((bis - timezone.now()).total_seconds())
    geraet = PushGeraet.objects.select_related("user", "sitzung").filter(pk=geraet_id).first()
    if geraet is None or rest <= 0 or not aktiv():
        return False
    zeilen = list(
        Notification.objects.filter(
            pk__in=[uuid.UUID(kennung) for kennung in kennungen], recipient__user_id=geraet.user_id
        ).select_related("recipient__user", "recipient__organization", "actor__user")
    )
    if not zeilen:
        return False
    prefs = NotificationPreference.objects.filter(membership=zeilen[0].recipient).first()
    offen = [zeile for zeile in zeilen if _hindernis(zeile, prefs) is None]
    if not offen:
        return False
    ende = ruhezeit_ende(prefs)
    if ende is not None:
        _nach_der_ruhe(geraet, [str(zeile.pk) for zeile in offen], ende)
        return False
    eilig = any(zeile.notification_type in EILIG for zeile in offen)
    return _abgeben(geraet, nutzlast(offen, geraet), eilig=eilig, ttl=rest)


def probe(geraet_id: str, user_id: str) -> bool:
    """Auftrag: eine Probemitteilung an ein Gerät der Person, damit sie sieht, dass es klappt."""
    geraet = PushGeraet.objects.select_related("user", "sitzung").filter(pk=geraet_id, user_id=user_id).first()
    if geraet is None or not aktiv():
        return False
    daten = {
        "titel": "Mitteilungen sind eingerichtet",
        "text": "So meldet sich mandari auf diesem Gerät.",
        "ziel": "",
        "thema": _thema(geraet.pk, "probe"),
        "organisation": "",
        "zeit": int(timezone.now().timestamp() * 1000),
        "probe": True,
    }
    return _abgeben(geraet, daten, eilig=True, ttl=120)
