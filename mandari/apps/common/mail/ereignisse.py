# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Mails aus Ereignissen (Issue #529): gemeinsamer Ablauf der Abonnements ``session.benachrichtigung`` (Session,
``apps.session.services.benachrichtigung``) und ``insight.benachrichtigung`` (Bürgerportal,
``insight_core.services.benachrichtigung``).

Eine Fachfunktion meldet mit :func:`melden`, was eine Mail auslöst. Die Nutzlast nennt nur Kennungen, nie Namen,
Adressen oder Texte; Bürgerdaten liest erst der Auftrag aus dem verschlüsselten Speicher. Das Abonnement des Moduls
reiht je Ereignis einen Auftrag ein (:func:`einreihen`, im Handler); der Auftrag lädt den Bezug frisch und versendet
(:func:`ausfuehren`). Wie, beschreibt je Ereignistyp eine :class:`Regel`.

Schalter je Modul (``SESSION_NOTIFICATION_SUBSCRIPTION``, ``INSIGHT_NOTIFICATION_SUBSCRIPTION``):

- ``aus`` (Standard): kein Ereignis; die Mail geht wie bisher aus der Anfrage.
- ``schatten``: die Mail wie bisher, dazu das Ereignis mit dem Vermerk ``sent_in_request``. Das Abonnement prüft nur,
  ob es den Bezug findet (``mandari_mail_subscription_total{result="gleich"|"fehlt"}``), und versendet nichts.
- ``aktiv``: nur das Ereignis, in derselben Transaktion wie die Änderung; die Mail geht aus dem Auftrag im Worker.
  Lässt sich das Ereignis nicht schreiben, versendet die Anfrage selbst wie mit ``aus``: Ein Ereignis kostet nie
  eine Mail. Mit ``aktiv`` verlangt ``settings.py``, dass ``MAIL_QUEUE`` die Mailarten des Moduls abdeckt.

**Ohne Doppel und ohne Lücke beim Umschalten:**

- Ob die Mail schon aus der Anfrage rausging, steht im Ereignis selbst (``sent_in_request``), nicht im Schalter des
  Workers. Was die Anwendung mit ``aktiv`` meldet, versendet das Abonnement auch dann, wenn der Worker noch
  ``schatten`` liest; was sie mit ``schatten`` meldet, nie. Für Doppel und Verlust spielt die Reihenfolge, in der
  Worker und Anwendung umschalten, deshalb keine Rolle (damit nichts liegen bleibt, zuerst den Worker).
- Ein neues Abonnement beginnt am Ende des Journals. Hat der Worker es noch nicht angelegt (Anwendung schon auf
  ``aktiv``, Worker noch auf ``aus``) oder ist es im Admin pausiert, versendet die Anfrage wie im Schatten selbst;
  sonst gingen die Mails dieser Zeit verloren bzw. kämen erst nach dem Fortsetzen.
- Je Ereignis entsteht höchstens ein Auftrag (``enqueue_once`` mit Typ und Kennung des Ereignisses). Jede Mail trägt
  den Idempotenzschlüssel ``<ereignis>:<teil>``; der Postausgang (``MAIL_QUEUE``, mit ``aktiv`` Pflicht) nimmt sie
  auch bei einer Wiederholung des Auftrags nur einmal an. Der Auftrag läuft in einer Transaktion; ein neu ausgestellter
  Link (Bestätigung einer Ratsfrage) und die Mail im Postausgang entstehen zusammen oder gar nicht.
- Scheitert der Versand im Auftrag (etwa das Anlegen im Postausgang), geben die Versandfunktionen den Fehler weiter,
  statt ihn wie aus der Anfrage nur zu protokollieren: Der Auftrag rollt zurück und wird wiederholt. Erkennbar ist der
  Weg am Idempotenzschlüssel, den nur das Abonnement übergibt. Fehlt nur ein Empfänger, ist das kein Fehler. SMTP-Fehler
  (nur bei Mails über ``MAIL_QUEUE_MAX_BYTES``) gehen als :class:`VersandGescheitertError` ohne Meldungstext weiter,
  weil er Adressen nennt.
- Ist eine Adresse gerade nicht zu entschlüsseln (Tresor nicht erreichbar), wirft der Auftrag
  :class:`AdresseUnlesbarError` und wird später wiederholt, statt die Mail still auszulassen. Im Schatten zählt der
  Vergleich das als ``unlesbar``, statt die Zustellung anzuhalten.

Zurück auf ``aus`` erst, wenn das Abonnement alles zugestellt hat, auch die zuletzt gemeldeten und die geparkten
Ereignisse (``DEPLOYMENT.md``): Ohne Schalter ist es nicht registriert, offene Ereignisse blieben bis zum nächsten
Einschalten liegen.
"""

from __future__ import annotations

import logging
import smtplib
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Final, cast

from django.db import transaction
from prometheus_client import Counter

from .delivery import fehlercode

if TYPE_CHECKING:
    from django.tasks import Task

    from apps.events.models import Event

logger = logging.getLogger(__name__)

#: Version der Schemas aller Ereignisse dieses Ablaufs
VERSION: Final = 1
#: Feld der Nutzlast: Die Anfrage hat die Mail selbst versendet (Schatten), das Abonnement vergleicht nur
IM_AUFRUF: Final = "sent_in_request"
MODI: Final = ("aus", "schatten", "aktiv")

ERGEBNIS = Counter(
    "mandari_mail_subscription_total",
    "Mails aus Ereignissen je Abonnement, Ereignistyp und Ergebnis",
    ["subscription", "type", "result"],
)


class AdresseUnlesbarError(RuntimeError):
    """Eine Empfängeradresse ist gerade nicht zu entschlüsseln; der Auftrag wird wiederholt."""


class VersandGescheitertError(RuntimeError):
    """Der Versand im Auftrag ist gescheitert (Meldung ohne Adressen und Fehlertext); der Auftrag wird wiederholt."""


@dataclass(frozen=True)
class Regel:
    """Wie ein Ereignistyp zur Mail wird.

    ``laden`` holt den Bezug frisch über die Kennungen der Nutzlast und den Auslöser (``actor_ref`` der Hülle,
    ``user:<uuid>`` oder leer); ``None`` heißt: nichts (mehr) zu versenden, etwa weil der Bezug gelöscht ist oder
    sein Stand die Mail nicht mehr trägt. ``senden`` versendet zum Bezug; das dritte Argument ist der
    Idempotenzschlüssel des Ereignisses (seine Kennung), an den jede Mail einen eigenen Teil hängt. Einen Fehler beim
    Versand gibt ``senden`` weiter, damit der Auftrag wiederholt wird.
    """

    laden: Callable[[Mapping[str, Any], str], Any]
    senden: Callable[[Any, Mapping[str, Any], str], object]


def modus(wert: object) -> str:
    """Stand eines Schalters; Unbekanntes gilt als ``aus`` (``settings.py`` lässt es nicht zu)."""
    text = str(wert or "aus").strip().lower()
    return text if text in MODI else "aus"


def _text(wert: Any) -> Any:
    """Kennungen als Text, Wahrheitswerte unverändert (JSON-Schema ``format: uuid`` bzw. ``boolean``)."""
    return wert if isinstance(wert, bool) else str(wert)


def angelegt(name: str) -> bool:
    """Hat der Worker das Abonnement angelegt, und ist es nicht pausiert? Erst dann versendet es neue Ereignisse."""
    from apps.events.models import Subscription, SubscriptionState

    return Subscription.objects.filter(name=name).exclude(state=SubscriptionState.PAUSIERT).exists()


def melden(
    name: str,
    schalter: object,
    typ: str,
    *,
    aggregate: tuple[str, Any],
    tenant: str,
    payload: Mapping[str, Any],
    body_id: Any = None,
    actor_ref: str | None = None,
) -> bool:
    """Ereignis ``typ`` für das Abonnement ``name`` schreiben; ``True``, wenn die Anfrage die Mail nicht versendet.

    ``schalter`` ist der Stand des Moduls (``aus``, ``schatten``, ``aktiv``). Die Nutzlast enthält nur Kennungen und
    Wahrheitswerte, ``None`` lässt ein Feld weg. ``actor_ref`` (``user:<uuid>``) nennt die handelnde Person in der
    Hülle, wenn sie nicht die der Anfrage ist; ohne gilt die der Anfrage. Mit ``aktiv`` ist das Ereignis Teil der laufenden Transaktion (ein
    Rollback nimmt es mit). Das Ereignis verhindert nie die Änderung und kostet nie eine Mail: Lässt es sich nicht
    schreiben, oder fehlt das Abonnement, versendet die Anfrage selbst.
    """
    from apps.events import publish

    stand = modus(schalter)
    if stand == "aus":
        return False
    werte = {feld: _text(wert) for feld, wert in payload.items() if wert is not None}
    art, kennung = aggregate
    angaben: dict[str, Any] = {
        "version": VERSION,
        "aggregate": (art, kennung),
        "tenant": tenant,
        "visibility": "intern",
        "body_id": body_id,
        "actor_ref": actor_ref,
    }
    if stand == "aktiv":
        # Prüfung des Abonnements und Ereignis in einem Sicherungspunkt: Scheitert eines davon (etwa eine Sperre mit
        # Zeitüberschreitung), bleibt die Transaktion der Änderung nutzbar, und die Anfrage versendet selbst
        try:
            with transaction.atomic():
                vorhanden = angelegt(name)
                if vorhanden:
                    publish(typ, payload=werte, **angaben)
        except Exception:  # noqa: BLE001 – ohne Ereignis versendet die Anfrage selbst, wie mit aus
            logger.exception(
                "%s: Ereignis %s zu %s %s nicht geschrieben, Versand aus der Anfrage", name, typ, art, kennung
            )
            return False
        if vorhanden:
            return True
    try:
        with transaction.atomic():
            publish(typ, payload={**werte, IM_AUFRUF: True}, **angaben)
    except Exception:  # noqa: BLE001 – im Schatten darf das Ereignis die Änderung nicht verhindern
        logger.exception("Schatten %s: Ereignis %s zu %s %s nicht geschrieben", name, typ, art, kennung)
    return False


def einreihen(name: str, events: list[Event], regeln: Mapping[str, Regel], auftrag: Task[Any, Any]) -> None:
    """Kern des Handlers: je Ereignis einen Auftrag einreihen, im Schatten nur den Bezug prüfen (idempotent)."""
    from apps.events.tasks_backend import enqueue_once

    for event in events:
        regel = regeln.get(event.type)
        if regel is None:
            continue
        nutzlast = {feld: wert for feld, wert in event.payload.items() if feld != IM_AUFRUF}
        ausloeser = event.actor_ref or ""
        if event.payload.get(IM_AUFRUF) is True:
            # Die Anfrage hat schon versendet: Findet die Regel denselben Bezug?
            try:
                ergebnis = "gleich" if regel.laden(nutzlast, ausloeser) is not None else "fehlt"
            except AdresseUnlesbarError:  # nur ein Vergleich: die Zustellung nicht anhalten
                ergebnis = "unlesbar"
            ERGEBNIS.labels(subscription=name, type=event.type, result=ergebnis).inc()
            if ergebnis != "gleich":
                logger.info("Schatten %s: Ereignis %s, Vergleich %s", name, event.event_id, ergebnis)
            continue
        einreihen_ = cast(Any, enqueue_once)  # Argumente je Auftrag
        einreihen_(auftrag, f"{event.type}:{event.event_id}", event.type, str(event.event_id), nutzlast, ausloeser)
        ERGEBNIS.labels(subscription=name, type=event.type, result="eingereiht").inc()


def ausfuehren(
    name: str, regeln: Mapping[str, Regel], typ: str, ereignis: str, nutzlast: Mapping[str, Any], ausloeser: str
) -> bool:
    """Kern des Auftrags: Bezug frisch laden und versenden; ``False``, wenn nichts (mehr) zu versenden war."""
    regel = regeln.get(typ)
    if regel is None:
        logger.warning("%s: keine Regel für %s", name, typ)
        return False
    with transaction.atomic():
        bezug = regel.laden(nutzlast, ausloeser)
        if bezug is None:
            ERGEBNIS.labels(subscription=name, type=typ, result="entfallen").inc()
            return False
        try:
            regel.senden(bezug, nutzlast, ereignis)
        except smtplib.SMTPException as exc:
            # Nur große Mails gehen am Postausgang vorbei; SMTP-Fehler nennen Empfängeradressen, der Runner protokolliert
            # den Fehler samt Text: ohne ihn weitergeben (der Auftrag wird wiederholt)
            ERGEBNIS.labels(subscription=name, type=typ, result="gescheitert").inc()
            raise VersandGescheitertError(f"Versand gescheitert ({fehlercode(exc)})") from None
        except Exception:
            ERGEBNIS.labels(subscription=name, type=typ, result="gescheitert").inc()
            raise
    ERGEBNIS.labels(subscription=name, type=typ, result="versendet").inc()
    return True


def lesbar(*adressen: object) -> None:
    """Wirft :class:`AdresseUnlesbarError`, wenn eine Adresse gerade nicht zu entschlüsseln ist (Auftrag wiederholen)."""
    from apps.common.feldverschluesselung import Unlesbar

    if any(isinstance(adresse, Unlesbar) for adresse in adressen):
        raise AdresseUnlesbarError("Adresse gerade nicht lesbar (Tresor)")
