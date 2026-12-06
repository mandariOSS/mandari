# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Dispatcher für Befehle: ``dispatch(command) -> Receipt`` (``docs/adr/20260929-befehle-synchron.md``).

Ablauf je Befehl:

1. Idempotenzschlüssel vorhanden und gültig (sonst 400), Inhalt als kanonisches JSON darstellbar
   (sonst 422), Vertrag im Register (sonst 404), Handler beim Eigentümer registriert (sonst 501),
   Inhalt passt zum Schema (sonst 422 mit ``errors``).
2. In einer eigenen Transaktion: Schlüssel belegen (``apps.events.idempotency``), Handler
   ausführen, Quittung speichern. Der Handler schreibt die Fachdaten und veröffentlicht Ereignisse
   in dieser Transaktion; ``publish()`` übernimmt dabei ``correlation_id`` und ``actor_ref`` des
   Befehls (``apps.events.event_context``). Scheitert er, rollt alles zurück, auch der Schlüssel. Wer eine Quittung
   erhält, kann sich darauf verlassen, dass sie festgeschrieben ist, wie über HTTP. ``dispatch()``
   darf deshalb nicht in einer offenen Transaktion des Aufrufers stehen (``NestedTransactionError``).
3. Wiederholung mit gleichem Schlüssel und gleichem Befehl: dieselbe Quittung, ohne den Handler
   erneut auszuführen; gleicher Schlüssel mit anderem Befehl oder Inhalt: 422.

**Personenbezogene Befehle** (``x-visibility: personenbezogen``, etwa ``attendance.respond``): Hash der Anfrage
und Inhalts-Hash der Quittung sind ein HMAC mit einem Schlüssel der Installation (``keyed_content_hash``). Sie
bestätigen Gleichheit, lassen sich aber nicht aus bekannten Kennungen und einem kurzen Grund erraten; der
Idempotenzspeicher hält so auch bei wenig Inhalt nichts Lesbares fest (Nachtrag #1228 zu A6).

Handler registriert der Eigentümer, meist in ``<modul>/commands.py`` und geladen aus
``AppConfig.ready``:

    from hub.commands import HandlerResult, command_handler

    @command_handler("submission.submit")
    def submit(command: Command) -> HandlerResult:
        ...
        return HandlerResult(reference=antrag.reference, aggregate_id=antrag.id)

Der Handler muss im Paket liegen, das der Vertrag als ``x-owner`` nennt. Fachliche Ablehnungen meldet
er mit ``CommandError`` (z. B. 409); jede andere Ausnahme wird zu einem 500 mit festem Text. ``hub.commands``
enthält keine Fachregeln, nur Dispatcher, Quittung, Fehlerformat und Clients.

**Freigabe für die Schnittstelle** (``exposure``, ``docs/adr/20261128-api-first-ohne-ausnahme.md``): Ein Handler mit
``Exposure`` ist ohne weiteren Code eine Operation der gemeinsamen Schnittstelle (``hub.api.befehle``). Die Module
registrieren ihre Befehle dafür über einen eigenen Helfer, der Rechte und Mandant prüft (``apps.session.befehle``).

**Nach einer Ablehnung** (``bei_ablehnung``): Was ein Handler schreibt, rollt mit einer Ablehnung zurück. Zähler gegen
Ausforschen (etwa wie oft jemand nach einer Person gesucht hat) müssen aber gerade abgelehnte Befehle zählen. Ein Handler
meldet solche Schritte mit ``bei_ablehnung``; scheitert der Befehl, laufen sie nach dem Zurückrollen in einer eigenen
Transaktion. Ein festgeschriebener Befehl braucht sie nicht, sein Handler hat schon geschrieben.

**Protokoll ohne Inhalte:** Das Log nennt Name, Version, Mandant, Korrelation und Ergebnis. Scheitert
ein Befehl unerwartet, kommen der Typ der Ausnahme (samt Ursachen und SQLSTATE) und die Aufrufstellen
dazu, nie ihre Meldung: Meldungen zitieren Werte, etwa ein Handler mit dem Titel im Text oder die
Datenbank mit „Key (email)=(…) already exists“.
"""

from __future__ import annotations

import logging
import re
import traceback
from collections.abc import Callable, Mapping
from contextvars import ContextVar
from typing import Any, Final, TypeVar

from django.core.exceptions import ImproperlyConfigured
from django.db import transaction
from django.utils import timezone

from apps.common.api.idempotency import KEY_MISSING, KEY_MISSING_KIND, valid_idempotency_key
from apps.events.idempotency import IdempotencyConflictError, NestedTransactionError, run_once
from apps.events.publishing import event_context
from hub.contracts import COMMAND, ContractViolationError, Registry, UnknownContractError, get_registry

from .canonical import content_hash, keyed_content_hash
from .exposure import Exposure, check_scopes
from .problems import CommandError, Problem, validation_problem
from .types import Command, HandlerResult, Receipt

logger = logging.getLogger("hub.commands")

Handler = Callable[[Command], HandlerResult]
H = TypeVar("H", bound=Handler)

#: Feste Meldungen (nie aus Ausnahmen, nie mit Werten aus dem Inhalt); ``KEY_MISSING`` und die Prüfung des
#: Schlüssels (``valid_idempotency_key``) sind gemeinsame Bausteine aller Schnittstellen.
UNKNOWN_COMMAND: Final = "Diesen Befehl in dieser Version gibt es nicht."
NOT_AVAILABLE: Final = "Diese Installation führt den Befehl nicht aus."
KEY_REUSED: Final = "Der Idempotenzschlüssel wurde schon für einen anderen Befehl oder Inhalt verwendet."
INTERNAL: Final = (
    "Der Befehl konnte nicht ausgeführt werden. Bitte später mit demselben Idempotenzschlüssel wiederholen."
)
#: Sichtbarkeitsklasse personenbezogener Befehle: Hashes mit Schlüssel der Installation (``keyed_content_hash``)
PERSONAL: Final = "personenbezogen"
#: Verstoß in der Schreibweise der Vertragsprüfung (``$.pfad: regel``); ``$`` ist der ganze Inhalt.
UNREPRESENTABLE: Final = (
    "$: nicht als JSON darstellbar (einzelnes Surrogat, Ganzzahl außerhalb von ±(2^53 − 1) oder kein JSON-Wert)"
)

_SQLSTATE = re.compile(r"[0-9A-Z]{5}")
#: So viele Ursachen einer Ausnahme nennt das Log höchstens.
_MAX_CAUSES: Final = 5

#: Schritte für den Fall, dass der laufende Befehl scheitert (``bei_ablehnung``); ``None`` außerhalb eines Befehls
_bei_ablehnung: ContextVar[list[Callable[[], Any]] | None] = ContextVar("hub_commands_bei_ablehnung", default=None)


def bei_ablehnung(schritt: Callable[[], Any]) -> None:
    """
    ``schritt`` ausführen, falls der laufende Befehl scheitert: nach dem Zurückrollen seiner Transaktion, in einer
    eigenen (siehe Moduldokumentation). Für Zähler, die auch abgelehnte Befehle zählen müssen. Außerhalb eines Befehls
    (etwa ein Dienst, den ein Test direkt aufruft) geschieht nichts.
    """
    schritte = _bei_ablehnung.get()
    if schritte is not None:
        schritte.append(schritt)


def _nach_ablehnung(schritte: list[Callable[[], Any]]) -> None:
    """Die Schritte eines gescheiterten Befehls je in eigener Transaktion; ein Fehler darin bleibt im Log."""
    for schritt in schritte:
        try:
            with transaction.atomic():
                schritt()
        except Exception as exc:
            logger.error("Schritt nach einem abgelehnten Befehl gescheitert: %s\n%s", error_types(exc), call_sites(exc))


def checked_content_hash(body: Mapping[str, Any]) -> str:
    """Inhalts-Hash des Befehls; 422 (``validierung``), wenn sich der Inhalt nicht kanonisch darstellen lässt."""
    try:
        return content_hash(body)
    except (ValueError, RecursionError):
        # Die Meldung der Ausnahme bleibt draußen; RecursionError: zu tief verschachtelt.
        raise CommandError(validation_problem((UNREPRESENTABLE,))) from None


def error_types(exc: BaseException) -> str:
    """
    Typen einer Ausnahme und ihrer Ursachen, ohne Meldungen, z. B. ``IntegrityError <- UniqueViolation[23505]``.

    Der SQLSTATE eines Datenbankfehlers ist ein fester Code der Datenbank und enthält keine Werte.
    """
    names: list[str] = []
    seen: set[int] = set()
    current: BaseException | None = exc
    while current is not None and id(current) not in seen and len(names) <= _MAX_CAUSES:
        seen.add(id(current))
        name = type(current).__qualname__
        sqlstate = getattr(current, "sqlstate", None)
        if isinstance(sqlstate, str) and _SQLSTATE.fullmatch(sqlstate):
            name += f"[{sqlstate}]"
        names.append(name)
        current = current.__cause__ or (None if current.__suppress_context__ else current.__context__)
    return " <- ".join(names)


def call_sites(exc: BaseException) -> str:
    """Aufrufstellen einer Ausnahme (Datei, Zeile, Funktion), ohne Quelltext, ohne Meldung, ohne Werte."""
    frames = traceback.StackSummary.extract(traceback.walk_tb(exc.__traceback__), lookup_lines=False)
    return "\n".join(f'  File "{frame.filename}", line {frame.lineno}, in {frame.name}' for frame in frames)


class Dispatcher:
    """Handler je (Befehl, Version) und das Register, gegen das Befehle geprüft werden."""

    def __init__(self, registry: Registry | Callable[[], Registry] = get_registry) -> None:
        self._registry = registry
        self._handlers: dict[tuple[str, int], Handler] = {}
        self._exposures: dict[tuple[str, int], Exposure] = {}

    @property
    def registry(self) -> Registry:
        return self._registry if isinstance(self._registry, Registry) else self._registry()

    # --- Registrierung ------------------------------------------------------------------------

    def register(self, name: str, version: int, handler: Handler, *, exposure: Exposure | None = None) -> None:
        """
        Handler eintragen; ``ImproperlyConfigured``, wenn Vertrag oder Eigentümer nicht passen.

        ``exposure`` gibt den Befehl für die gemeinsame Schnittstelle frei (siehe Moduldokumentation).
        """
        try:
            contract = self.registry.get(name, version)
        except UnknownContractError:
            raise ImproperlyConfigured(f"Handler für {name} v{version}: kein Vertrag im Register") from None
        if contract.kind != COMMAND:
            raise ImproperlyConfigured(f"Handler für {name} v{version}: der Vertrag ist ein Ereignis")
        module = str(getattr(handler, "__module__", ""))
        if not (module == contract.owner or module.startswith(contract.owner + ".")):
            raise ImproperlyConfigured(
                f"Handler für {name} v{version} liegt in {module}, Eigentümer ist {contract.owner}"
            )
        existing = self._handlers.get((name, version))
        if existing is not None and existing is not handler:
            raise ImproperlyConfigured(f"Für {name} v{version} ist schon ein Handler registriert")
        if exposure is not None:
            check_scopes(name, exposure)
            self._exposures[(name, version)] = exposure
        self._handlers[(name, version)] = handler

    def handler(self, name: str, version: int = 1, *, exposure: Exposure | None = None) -> Callable[[H], H]:
        """Dekorator für ``register``."""

        def decorate(function: H) -> H:
            self.register(name, version, function, exposure=exposure)
            return function

        return decorate

    def has_handler(self, name: str, version: int) -> bool:
        return (name, version) in self._handlers

    @property
    def handlers(self) -> Mapping[tuple[str, int], Handler]:
        """Registrierte Handler je (Befehl, Version), als Kopie."""
        return dict(self._handlers)

    def exposure(self, name: str, version: int) -> Exposure | None:
        """Freigabe des Befehls für die gemeinsame Schnittstelle, sonst ``None``."""
        return self._exposures.get((name, version))

    @property
    def exposures(self) -> Mapping[tuple[str, int], Exposure]:
        """Freigegebene Befehle je (Befehl, Version), sortiert, als Kopie."""
        return dict(sorted(self._exposures.items()))

    # --- Ausführen -----------------------------------------------------------------------------

    def dispatch(self, command: Command) -> Receipt:
        """Führt den Befehl beim Eigentümer aus; ``CommandError`` mit Problem nach RFC 9457."""
        try:
            receipt, replayed = self._dispatch(command)
        except CommandError as exc:
            self._log(command, "abgelehnt", status=exc.problem.status, kind=exc.problem.kind)
            raise
        except NestedTransactionError:
            # Programmierfehler des Aufrufers, kein Problem des Befehls: unverändert weiterreichen.
            raise
        except Exception as exc:
            # Der Aufrufer bekommt einen festen Text. Ins Log gehen nur Typ und Aufrufstellen, bewusst
            # ohne logger.exception: Meldung und Traceback-Text einer Ausnahme können Inhalt zitieren.
            logger.error(
                "Befehl %s v%s gescheitert: %s (correlation_id=%s)\n%s",
                command.name,
                command.version,
                error_types(exc),
                command.correlation_id,
                call_sites(exc),
                extra={**self._context(command), "error_type": type(exc).__qualname__},
            )
            raise CommandError(Problem(status=500, kind="interner-fehler", detail=INTERNAL)) from None
        self._log(command, "wiederholt" if replayed else "ausgeführt")
        return receipt

    def _dispatch(self, command: Command) -> tuple[Receipt, bool]:
        if not valid_idempotency_key(command.idempotency_key):
            raise CommandError.of(400, KEY_MISSING_KIND, KEY_MISSING)
        # Vor allem anderen, wie im HttpClient: Ein Inhalt ohne kanonische Darstellung hat keinen
        # Hash; ohne diese Prüfung endete er nach der Schemaprüfung als 500.
        body_hash = checked_content_hash(command.body)
        name, version = command.name, command.version
        registry = self.registry
        try:
            contract = registry.get(name, version)
        except UnknownContractError:
            raise CommandError.of(404, "befehl-unbekannt", UNKNOWN_COMMAND) from None
        if contract.kind != COMMAND:
            raise CommandError.of(404, "befehl-unbekannt", UNKNOWN_COMMAND)
        handler = self._handlers.get((name, version))
        if handler is None:
            raise CommandError.of(501, "befehl-nicht-verfuegbar", NOT_AVAILABLE)
        try:
            registry.validate_command(name, version, command.body)
        except ContractViolationError as exc:
            raise CommandError(validation_problem(exc.problems)) from None

        digest = content_hash
        if PERSONAL in contract.visibility:
            # Wenig Entropie (Kennungen, ein kurzer Grund): ungesalzene Hashes ließen den Inhalt erraten
            digest = keyed_content_hash
            body_hash = keyed_content_hash(command.body)
        request_hash = digest({"command": name, "version": version, "content_hash": body_hash})
        received_at = timezone.now()

        def execute() -> dict[str, Any]:
            # Ereignisse, die der Handler veröffentlicht, tragen Korrelation und Auslöser des Befehls.
            with event_context(correlation_id=command.correlation_id, actor_ref=command.actor_ref):
                result = handler(command)
            if not isinstance(result, HandlerResult):
                raise TypeError("Handler müssen ein HandlerResult liefern")
            return Receipt(
                command=name,
                version=version,
                reference=result.reference,
                received_at=result.received_at or received_at,
                content_hash=body_hash,
                aggregate_id=result.aggregate_id,
                data=result.data,
            ).to_dict()

        schritte: list[Callable[[], Any]] = []
        token = _bei_ablehnung.set(schritte)
        abgelehnt = False
        try:
            stored, replayed = run_once(scope(command), command.idempotency_key, request_hash, execute, label=name)
        except IdempotencyConflictError:
            raise CommandError.of(422, "idempotenzschluessel-wiederverwendet", KEY_REUSED) from None
        except BaseException:
            abgelehnt = True
            raise
        finally:
            _bei_ablehnung.reset(token)
            if abgelehnt:
                # Die Transaktion ist zurückgerollt: jetzt die Schritte für diesen Fall (``bei_ablehnung``)
                _nach_ablehnung(schritte)
        return Receipt.from_dict(stored), replayed

    def _log(self, command: Command, outcome: str, **extra: Any) -> None:
        # Nie den Inhalt loggen: nur Name, Version, Mandant und Kennungen.
        logger.info(
            "Befehl %s v%s %s",
            command.name,
            command.version,
            outcome,
            extra={**self._context(command), **extra},
        )

    @staticmethod
    def _context(command: Command) -> dict[str, Any]:
        """Felder jeder Protokollzeile: Name, Version, Mandant und Korrelation, nie der Inhalt."""
        return {
            "command": command.name,
            "command_version": command.version,
            "tenant_ref": command.tenant_ref,
            "correlation_id": str(command.correlation_id),
        }


def scope(command: Command) -> str:
    """Bereich des Idempotenzschlüssels: Mandant und Auslöser (Schlüssel fremder Auslöser kollidieren nie)."""
    return f"{command.tenant_ref} {command.actor_ref or '-'}"


#: Dispatcher der Installation; Eigentümer registrieren ihre Handler hier.
_DEFAULT = Dispatcher()


def get_dispatcher() -> Dispatcher:
    return _DEFAULT


def command_handler(name: str, version: int = 1, *, exposure: Exposure | None = None) -> Callable[[H], H]:
    """Registriert einen Handler beim Dispatcher der Installation (siehe Moduldokumentation)."""
    return get_dispatcher().handler(name, version, exposure=exposure)


def dispatch(command: Command) -> Receipt:
    """Führt einen Befehl über den Dispatcher der Installation aus."""
    return get_dispatcher().dispatch(command)
