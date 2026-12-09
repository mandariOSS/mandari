# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Ausgangsadapter der Drehscheibe (``docs/adr/20260929-adapter-rahmen.md``, Abschnitt „Ausgang“).

Ein Ausgangsadapter stellt Ereignisse an ein Fremdsystem zu (Finanzverfahren, DMS/E-Akte). Er übersetzt nur, ohne
Geschäftsregeln: Ob gezahlt oder abgelegt wird, entscheidet das Fachmodul, bevor es das Ereignis schreibt.

- ``types``: abonnierte Ereignismuster. Jeder Adapter ist ein Abonnement ``adapter.<name>`` in der Warteschlange
  ``adapter`` (``apps.events``); Wiederholung mit wachsender Wartezeit, Parken je Objekt, tote Ereignisse mit Alarm
  und Nachspielen kommen von dort.
- ``transform(event)``: baut die Nachricht. Inhalte liest der Adapter über eine Fassade des Eigentümers (die Nutzlast
  der Ereignisse trägt nur Kennungen). ``None`` heißt „nichts zuzustellen“, etwa weil der Mandant keine Verbindung
  eingerichtet hat; dann entsteht keine Zeile im Protokoll.
- ``deliver(nachricht)``: stellt zu und gibt eine ``Quittung`` mit der Kennung im Fremdsystem zurück. Scheitert die
  Zustellung, wirft der Adapter ``ZustellError`` mit festem Code: ``dauerhaft=True`` (Anmeldung, Ablehnung) beendet
  die Zustellung, sonst wird das Ereignis geparkt und wiederholt.
- ``idempotency_key(event)``: Schlüssel je Zustellung. Ist er schon zugestellt oder abgelehnt, stellt der Adapter
  nichts mehr zu, auch nicht beim Nachspielen. Weil die Zustellung mindestens einmal geschieht (ein Prozess kann
  nach dem Senden und vor dem Protokoll ausfallen), prüft ``deliver`` den Schlüssel zusätzlich beim Fremdsystem,
  wo es das kann (Referenzfeld eines Buchungsbelegs, Kennung eines Dokuments). Gleichzeitig läuft je Schlüssel nur ein
  Versuch: Ist einer als laufend vermerkt, wartet ein zweiter Prozess (``ParallelError``, bis ``LAUFZEIT``), auch
  wenn der erste seine Lease verloren hat.

Das Zustellprotokoll (``hub_delivery``) hält Status, Versuche, Code, HTTP-Status und Kennung im Fremdsystem fest,
nie Inhalte. Die Haken ``zugestellt`` und ``abgelehnt`` geben das Ergebnis an das Fachmodul zurück (über dessen
Befehle, nicht über seine Tabellen).

Im Schattenbetrieb (``events_subscription.state = schatten``) baut der Adapter die Nachricht, stellt aber nicht zu
und vermerkt einen Probelauf. So lässt sich eine neue Übersetzung mit echten Ereignissen prüfen.
"""

from __future__ import annotations

import dataclasses
import logging
from abc import ABC, abstractmethod
from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import timedelta
from typing import TYPE_CHECKING, Any, ClassVar, Final

from django.db import IntegrityError, transaction
from django.utils import timezone

from apps.events.registry import Delivery, subscriber

from .models import ABGESCHLOSSEN, Anbindung, Zustellstatus, Zustellung

if TYPE_CHECKING:
    from apps.events.models import Event
    from hub.commands.types import Receipt

logger = logging.getLogger(__name__)

#: Warteschlange aller Ausgangsadapter (``TASK_QUEUES``)
WARTESCHLANGE: Final = "adapter"
#: Ereignisse je Batch: Zustellungen an Fremdsysteme sind langsam, der Batch bleibt klein
STANDARD_BATCH: Final = 50
#: Höchstlänge eines Codes (Feld ``code``)
MAX_CODE: Final = 40
#: So lange gilt ein als laufend vermerkter Versuch als noch in Arbeit (länger als jede Zustellung mit allen ihren
#: Aufrufen). Erst danach versucht ein anderer Prozess denselben Schlüssel: Ein Worker, der seine Lease verloren hat,
#: arbeitet weiter, und zwei gleichzeitige Versuche könnten im Fremdsystem doppelt anlegen. Ein abgestürzter Versuch
#: wird so spätestens nach dieser Zeit wiederholt.
LAUFZEIT: Final = timedelta(hours=1)


class ZustellError(Exception):
    """Zustellung gescheitert. ``code`` ist ein fester Code ohne Inhalte; ``dauerhaft``: Wiederholen hilft nicht."""

    def __init__(self, code: str, *, dauerhaft: bool = False, antwortcode: int | None = None) -> None:
        super().__init__(code)
        self.code = code[:MAX_CODE]
        self.dauerhaft = dauerhaft
        self.antwortcode = antwortcode


class ParallelError(ZustellError):
    """Für diesen Schlüssel läuft gerade ein Versuch in einem anderen Prozess; das Ereignis wird später wiederholt."""

    def __init__(self) -> None:
        super().__init__("laeuft_parallel")


@dataclass(frozen=True)
class Nachricht:
    """Was der Adapter an das Fremdsystem schickt. ``inhalt`` erscheint nie in Protokoll oder Log."""

    #: Mandant wie im Journal (``session:<uuid>``)
    mandant: str
    inhalt: Any = field(repr=False)
    #: Idempotenzschlüssel; leer heißt: der Rahmen setzt ``idempotency_key(event)`` ein
    schluessel: str = ""


@dataclass(frozen=True)
class Quittung:
    """Antwort des Fremdsystems auf eine gelungene Zustellung."""

    #: Kennung im Fremdsystem (Belegnummer, Dokumentkennung); leer, wenn es keine gibt
    referenz: str = ""
    antwortcode: int | None = None


class OutboundAdapter(ABC):
    """Basisklasse der Ausgangsadapter; Unterklassen setzen ``name`` und ``types`` und registrieren mit ``anmelden``."""

    #: Name des Adapters, klein mit Punkt (``finanzverfahren.sap_s4``); das Abonnement heißt ``adapter.<name>``
    name: ClassVar[str]
    #: Abonnierte Ereignismuster (``session.payment.ordered`` oder ``session.payment.*``)
    types: ClassVar[tuple[str, ...]]
    batch: ClassVar[int] = STANDARD_BATCH

    @property
    def abonnement(self) -> str:
        return f"adapter.{self.name}"

    def idempotency_key(self, event: Event) -> str:
        """Schlüssel der Zustellung; Vorgabe: die Ereignis-ID (jedes Ereignis genau eine Zustellung)."""
        return str(event.event_id)

    @abstractmethod
    def transform(self, event: Event) -> Nachricht | None:
        """Nachricht zum Ereignis oder ``None``, wenn nichts zuzustellen ist."""

    @abstractmethod
    def deliver(self, nachricht: Nachricht) -> Quittung:
        """Zustellen; wirft ``ZustellError`` (oder eine andere Ausnahme, dann wird wiederholt)."""

    def zugestellt(self, event: Event, nachricht: Nachricht, quittung: Quittung) -> None:  # noqa: B027 (Haken)
        """Haken nach gelungener Zustellung, z. B. Belegnummer an das Fachmodul (über dessen Befehl)."""

    def abgelehnt(self, event: Event, fehler: ZustellError) -> None:  # noqa: B027 (Haken)
        """Haken nach dauerhaft gescheiterter Zustellung, z. B. Rückläufer im Fachmodul vermerken."""

    def verbindung_pruefen(self, anbindung: Anbindung) -> None:
        """Erreichbarkeit und Anmeldung prüfen, ohne etwas zu schreiben; wirft ``ZustellError``."""
        raise ZustellError("nicht_pruefbar", dauerhaft=True)

    def ziel(self, adresse: str, einstellungen: Mapping[str, str]) -> str:
        """
        Bereich im Fremdsystem, in den nur ein Mandant zustellen darf (etwa ein Buchungskreis, wenn die Referenzen je
        Mandant zählen); leer: beliebig teilbar. ``anbindungen.speichern`` lehnt eine Anbindung ab, wenn ein anderer
        Mandant eine mit demselben Ziel hat, auch eine ausgeschaltete, oder eins, das dieser Mandant früher benutzt hat.
        """
        return ""

    #: Meldung, wenn ``anbindungen.speichern`` einen Wechsel ablehnt, solange etwas ungeklärt ist (leer: die allgemeine)
    ungeklaert_meldung: ClassVar[str] = ""

    def ablageort(self, adresse: str, einstellungen: Mapping[str, str]) -> str:
        """
        Ort im Fremdsystem, an dem der Adapter erkennt, was schon angekommen ist (etwa ein Ordner, in dem er seine
        Marken sucht), unabhängig davon, ob ihn ein Mandant allein nutzt (``ziel``). Wechselt er, solange etwas
        ungeklärt ist, lehnt ``anbindungen.speichern`` ab: Der nächste Versuch fände dort nicht, was der vorige schon
        abgelegt hat. Leer: nur ``ziel`` zählt.
        """
        return ""

    def ungeklaert(self, mandant: str) -> bool:
        """
        Hat der Mandant Zustellungen mit offenem Ausgang (laufen oder werden wiederholt)? Solange lehnt
        ``anbindungen.speichern`` einen Wechsel des Ziels ab, auch zu einem leeren: Ein Versuch kann im bisherigen Ziel
        angekommen sein, und der nächste fände ihn im neuen nicht. Adapter mit eigener Sicht auf den Stand (etwa ein von
        Hand geklärter Auftrag oder ein Beleg, dessen Zahlung der Abgleich im bisherigen Ziel noch sucht) überschreiben
        das.
        """
        return Zustellung.objects.filter(
            adapter=self.name, tenant_ref=mandant, status__in=(Zustellstatus.LAEUFT, Zustellstatus.WIEDERHOLEN)
        ).exists()

    def anbindung(self, mandant: str) -> Anbindung | None:
        """Anbindung des Mandanten an diesen Adapter, wenn sie eingeschaltet und vollständig ist."""
        anbindung = Anbindung.objects.filter(tenant_ref=mandant, adapter=self.name).first()
        return anbindung if anbindung is not None and anbindung.bereit else None

    def rueckmelden(self, befehl: str, mandant: str, inhalt: dict[str, Any], schluessel: str) -> Receipt:
        """
        Ergebnis an den Eigentümer der Daten zurückgeben: als dessen Befehl (``hub.commands``), nie über seine
        Tabellen. Auslöser ist ``system:adapter.<name>``; derselbe Schlüssel ergibt bei Wiederholung dieselbe
        Quittung. Läuft der Eigentümer in einer anderen Installation, geht derselbe Befehl über HTTP.
        """
        from hub.commands.clients import InProcessClient
        from hub.commands.types import Command

        return InProcessClient().send(
            Command(
                name=befehl,
                body=inhalt,
                idempotency_key=schluessel,
                tenant_ref=mandant,
                actor_ref=f"system:{self.abonnement}"[:71],
            )
        )

    def verarbeiten(self, ereignisse: list[Event], delivery: Delivery) -> None:
        """Handler des Abonnements: Ereignisse in Folgenummer-Reihenfolge einzeln zustellen."""
        for ereignis in ereignisse:
            delivery.alive()
            self._zustellen(ereignis, probe=delivery.shadow)

    def _zustellen(self, ereignis: Event, *, probe: bool) -> None:
        schluessel = self.idempotency_key(ereignis)
        if Zustellung.objects.filter(adapter=self.name, schluessel=schluessel, status__in=ABGESCHLOSSEN).exists():
            return
        nachricht = self.transform(ereignis)
        if nachricht is None:
            return
        if not nachricht.schluessel:
            nachricht = dataclasses.replace(nachricht, schluessel=schluessel)
        zeile = _versuch_beginnen(self.name, schluessel, ereignis, nachricht.mandant)
        if probe:
            _abschliessen(zeile, Zustellstatus.PROBE, "probe")
            return
        try:
            quittung = self.deliver(nachricht)
        except ZustellError as fehler:
            if fehler.dauerhaft:
                _abschliessen(zeile, Zustellstatus.ABGELEHNT, fehler.code, antwortcode=fehler.antwortcode)
                logger.warning("Zustellung %s an %s abgelehnt: %s", schluessel, self.name, fehler.code)
                self.abgelehnt(ereignis, fehler)
                return
            _abschliessen(zeile, Zustellstatus.WIEDERHOLEN, fehler.code, antwortcode=fehler.antwortcode)
            raise
        except Exception as exc:
            _abschliessen(zeile, Zustellstatus.WIEDERHOLEN, _code_aus(exc))
            raise
        except BaseException:
            # Prozess bricht ab (etwa beim Neustart): nicht als laufend stehen lassen, sonst wartet der nächste Versuch
            # bis ``LAUFZEIT``
            _abschliessen(zeile, Zustellstatus.WIEDERHOLEN, "abgebrochen")
            raise
        _abschliessen(
            zeile, Zustellstatus.ZUGESTELLT, "ok", antwortcode=quittung.antwortcode, referenz=quittung.referenz
        )
        self.zugestellt(ereignis, nachricht, quittung)


def _code_aus(exc: BaseException) -> str:
    """Fester Code aus dem Typ einer unerwarteten Ausnahme (nie aus ihrer Meldung, die Inhalte tragen kann)."""
    return type(exc).__name__.lower()[:MAX_CODE] or "fehler"


def _versuch_beginnen(adapter: str, schluessel: str, ereignis: Event, mandant: str) -> Zustellung:
    """
    Zeile anlegen oder den nächsten Versuch zählen (Status „wird zugestellt“). Läuft für den Schlüssel schon ein Versuch
    (seit weniger als ``LAUFZEIT``), ``ParallelError``: Die Zeilensperre macht das zwischen Prozessen eindeutig.
    """
    jetzt = timezone.now()
    werte = {
        "tenant_ref": mandant,
        "event_id": ereignis.event_id,
        "event_type": ereignis.type,
        "aggregate_id": ereignis.aggregate_id,
    }
    with transaction.atomic():
        zeile = Zustellung.objects.select_for_update().filter(adapter=adapter, schluessel=schluessel).first()
        if zeile is None:
            try:
                with transaction.atomic():
                    return Zustellung.objects.create(
                        adapter=adapter,
                        schluessel=schluessel,
                        status=Zustellstatus.LAEUFT,
                        versuche=1,
                        letzter_versuch=jetzt,
                        **werte,
                    )
            except IntegrityError:
                # Ein anderer Prozess hat die Zeile eben angelegt
                zeile = Zustellung.objects.select_for_update().get(adapter=adapter, schluessel=schluessel)
        if zeile.status == Zustellstatus.LAEUFT and zeile.letzter_versuch and zeile.letzter_versuch > jetzt - LAUFZEIT:
            raise ParallelError
        for feld, wert in werte.items():
            setattr(zeile, feld, wert)
        zeile.status = Zustellstatus.LAEUFT
        zeile.versuche += 1
        zeile.letzter_versuch = jetzt
        zeile.save(update_fields=[*werte, "status", "versuche", "letzter_versuch"])
        return zeile


def _abschliessen(
    zeile: Zustellung, status: str, code: str, *, antwortcode: int | None = None, referenz: str = ""
) -> None:
    zeile.status = status
    zeile.code = code[:MAX_CODE]
    zeile.antwortcode = antwortcode
    felder = ["status", "code", "antwortcode"]
    if referenz:
        zeile.referenz = referenz[:200]
        felder.append("referenz")
    if status == Zustellstatus.ZUGESTELLT:
        zeile.zugestellt_am = timezone.now()
        felder.append("zugestellt_am")
    zeile.save(update_fields=felder)


_ADAPTER: dict[str, OutboundAdapter] = {}


def adapter(name: str) -> OutboundAdapter | None:
    """Registrierter Adapter zum Namen (für ``Verbindung prüfen`` und das Admin)."""
    return _ADAPTER.get(name)


def angemeldet() -> list[OutboundAdapter]:
    return sorted(_ADAPTER.values(), key=lambda eintrag: eintrag.name)


def anmelden(adapter: OutboundAdapter) -> OutboundAdapter:
    """
    Registriert den Adapter als Abonnement ``adapter.<name>`` (außerhalb einer Transaktion, Warteschlange
    ``adapter``). Aufruf im Modul ``subscribers`` der App, die den Adapter mitbringt.
    """
    subscriber(
        adapter.abonnement,
        types=adapter.types,
        batch=adapter.batch,
        queue=WARTESCHLANGE,
        transactional=False,
    )(adapter.verarbeiten)
    _ADAPTER[adapter.name] = adapter
    return adapter
