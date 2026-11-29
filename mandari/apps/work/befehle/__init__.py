# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Befehle von Work: jede Änderung als Befehl beim Eigentümer (Issue #1590, ``docs/adr/20261128-api-first-ohne-ausnahme.md``).

Wie in Session (``apps/session/befehle``) entsteht ein Befehl aus drei Teilen; Anleitung in ``docs/DATENDREHSCHEIBE.md``,
Abschnitt 6:

1. **Vertrag** ``hub/contracts/schemas/work.<objekt>.<befehl>/v1.json`` (JSON Schema, ``x-owner: apps.work``).
2. **Fachfunktion** in ``apps/work/befehle/<bereich>.py`` mit ``@befehl(name, recht=…)``. Sie bekommt einen
   ``Kontext`` mit geprüfter Organisation, Mitgliedschaft und Rechten und liefert die Quittung::

       @befehl("work.document.set_draft_mark", recht="motions.edit")
       def kennzeichnen(kontext: Kontext) -> HandlerResult:
           dokument = kontext.hole(Motion, kontext.inhalt["document"], meldung=UNBEKANNT, sperren=True)
           ...
           kontext.protokoll("update", dokument, entwurf=True)
           return kontext.quittung(dokument)

3. **View** liest nur das Formular und ruft ``ausfuehren(request, name, inhalt)``; JavaScript der Oberfläche nutzt die
   Operation der Schnittstelle mit der Browser-Sitzung.

``@befehl`` registriert den Handler beim Dispatcher und gibt ihn für die gemeinsame Schnittstelle frei
(``POST /api/mandari/v1/work/<organisation>/befehle/<befehl>/v1``, Scope ``work:schreiben``). Vor der Fachfunktion
prüft es, immer in der Transaktion des Befehls:

- **Mandant** ``org:<uuid>``: aktive Organisation, sonst 404 (``mandant-unbekannt``).
- **Person**: Auslöser ``user:<id>`` mit aktivem Konto und aktiver Mitgliedschaft in der Organisation, sonst 403.
- **Rechte**: alle Rechte aus ``recht`` nach dem Rechtemodell von Work (``Membership.has_permission``, Rollen der
  Mitgliedschaft), sonst 403. Ein Access-Token darf nie mehr als die Person; der Scope öffnet nur den Weg.

Objektbezogene Prüfungen (Zugriff auf ein Dokument, Nichtöffentliches) gehören in die Fachfunktion; Objekte holt sie
mit ``Kontext.hole`` immer in der Organisation (Mandantentrennung), sonst 404. Das Prüfprotokoll ist das
Änderungsprotokoll der Organisation (``apps.work.faction.audit``) mit der handelnden Mitgliedschaft.
"""

from __future__ import annotations

import functools
import uuid
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Final

from django.core.exceptions import ImproperlyConfigured
from django.db import models
from django.http import HttpRequest

from apps.accounts.oidc import catalog
from hub.commands import (
    Command,
    CommandError,
    Ergebnis,
    Exposure,
    HandlerResult,
    TenantArea,
    command_handler,
    register_tenant_area,
)
from hub.commands import ausfuehren as _ausfuehren
from hub.commands.channel import current_channel

#: Mandantenbereich der Adressen: ``/api/mandari/v1/work/<kurzname>/befehle/…``
BEREICH: Final = "work"
#: Art des Mandanten in ``tenant_ref`` (``org:<uuid>``), wie in den Ereignissen von Work
ART: Final = "org"
#: Freigabe aller Befehle von Work für die gemeinsame Schnittstelle
FREIGABE: Final = Exposure(area=BEREICH, scopes=(catalog.WORK_SCHREIBEN,))

USER_PREFIX: Final = "user:"

#: Feste Meldungen (nie mit Werten aus dem Inhalt)
MANDANT_UNBEKANNT: Final = "Die Organisation ist nicht bekannt oder deaktiviert."
KEIN_ZUGANG: Final = "Diese Anmeldung hat keinen Zugang zu dieser Organisation."
KEIN_RECHT: Final = "Für diese Aktion fehlt das Recht in dieser Organisation."
NUR_LEERZEICHEN: Final = "darf nicht nur aus Leerzeichen bestehen"
LEERE_ANGABE: Final = "Bitte die Angaben prüfen."


@dataclass(frozen=True)
class Kontext:
    """Was eine Fachfunktion über ihren Befehl weiß: geprüfte Organisation, Mitgliedschaft und Rechte."""

    command: Command
    organization: Any
    membership: Any

    @property
    def inhalt(self) -> Mapping[str, Any]:
        """Inhalt des Befehls, schon gegen den Vertrag geprüft."""
        return self.command.body

    def darf(self, recht: str) -> bool:
        """Hat die Mitgliedschaft dieses Recht (Rechtemodell von Work)?"""
        return bool(self.membership.has_permission(recht))

    def hole(
        self,
        modell: type[models.Model] | models.QuerySet[Any],
        kennung: Any,
        *,
        meldung: str,
        sperren: bool = False,
        **bezug: Any,
    ) -> Any:
        """
        Objekt dieser Organisation mit der Kennung, sonst 404 mit ``meldung``.

        Ohne ``bezug`` filtert es über das Feld ``organization`` des Modells; Modelle ohne dieses Feld nennen den Weg
        zur Organisation selbst (``motion__organization=kontext.organization``). ``sperren`` sperrt die Zeile bis zum
        Ende des Befehls.
        """
        queryset = modell.all() if isinstance(modell, models.QuerySet) else modell._default_manager.all()
        if not bezug:
            if not any(f.name == "organization" for f in queryset.model._meta.get_fields()):
                raise ImproperlyConfigured(
                    f"{queryset.model.__name__} hat kein Feld organization: Bezug zur Organisation angeben, "
                    "z. B. motion__organization=kontext.organization"
                )
            bezug = {"organization": self.organization}
        if sperren:
            queryset = queryset.select_for_update(of=("self",))
        objekt = queryset.filter(pk=kennung, **bezug).first()
        if objekt is None:
            raise CommandError.of(404, "nicht-gefunden", meldung)
        return objekt

    def texte(self, *felder: str) -> dict[str, str]:
        """
        Die genannten Textfelder des Inhalts ohne Leerraum am Rand, soweit vorhanden.

        Ein Feld, das nur aus Leerraum besteht, ergibt 422 mit dem Feld (der Vertrag prüft nur die Länge).
        """
        werte = {name: str(self.inhalt[name]).strip() for name in felder if name in self.inhalt}
        leer = {name: NUR_LEERZEICHEN for name, wert in werte.items() if not wert}
        if leer:
            raise CommandError.invalid(LEERE_ANGABE, leer)
        return werte

    def protokoll(self, aktion: str, objekt: Any, *, beschreibung: str | None = None, **angaben: Any) -> None:
        """
        Eintrag im Änderungsprotokoll der Organisation (``apps.work.faction.audit``), in der Transaktion des Befehls.

        Nennt die Mitgliedschaft, den Weg (Oberfläche oder Schnittstelle, dann mit Anwendung) und ``angaben``, nie
        Inhalte von Dokumenten. ``beschreibung`` ersetzt die Beschreibung des Objekts (etwa ohne Titel).
        """
        from apps.work.faction import audit

        audit.log_event(
            aktion,
            objekt,
            organization=self.organization,
            membership=self.membership,
            changes={**angaben, **current_channel().audit_details()},
            object_repr=beschreibung,
        )

    def quittung(self, objekt: Any, **daten: Any) -> HandlerResult:
        """Quittung mit der Kennung des Objekts; ``daten`` nur Kennungen und Codes, nie Inhalte."""
        kennung = objekt.pk
        return HandlerResult(
            reference=str(kennung),
            aggregate_id=kennung if isinstance(kennung, uuid.UUID) else None,
            data=daten,
        )


Fachfunktion = Callable[[Kontext], HandlerResult]


def befehl(name: str, *, recht: str | Sequence[str], version: int = 1) -> Callable[[Fachfunktion], Fachfunktion]:
    """
    Registriert eine Fachfunktion als Befehl von Work und gibt ihn für die Schnittstelle frei.

    ``recht``: ein Recht oder mehrere (alle nötig) aus ``apps.common.permissions.PERMISSIONS``. Ohne Recht gibt es keinen
    Befehl; was darüber hinaus objektbezogen gilt (Zugriff auf ein Dokument), prüft die Fachfunktion.
    """
    noetig = (recht,) if isinstance(recht, str) else tuple(recht)
    _pruefe_rechte(name, noetig)

    def decorate(fachfunktion: Fachfunktion) -> Fachfunktion:
        @functools.wraps(fachfunktion)
        def handler(command: Command) -> HandlerResult:
            return fachfunktion(kontext_fuer(command, noetig))

        command_handler(name, version, exposure=FREIGABE)(handler)
        return fachfunktion

    return decorate


def _pruefe_rechte(name: str, noetig: tuple[str, ...]) -> None:
    from apps.common.permissions import PERMISSIONS

    unbekannt = sorted(set(noetig) - set(PERMISSIONS))
    if not noetig or unbekannt:
        raise ImproperlyConfigured(f"Befehl {name}: Recht fehlt oder ist unbekannt ({', '.join(unbekannt) or '–'})")


def kontext_fuer(command: Command, noetig: Sequence[str] = ()) -> Kontext:
    """Organisation, Mitgliedschaft und Rechte des Befehls prüfen (siehe Moduldokumentation)."""
    from apps.tenants.models import Membership, Organization

    art, _, kennung = command.tenant_ref.partition(":")
    organization = None
    if art == ART:
        try:
            organization = Organization.objects.filter(pk=uuid.UUID(kennung), is_active=True).first()
        except ValueError:
            organization = None
    if organization is None:
        raise CommandError.of(404, "mandant-unbekannt", MANDANT_UNBEKANNT)

    user_id = _user_id(command.actor_ref)
    membership = (
        Membership.objects.select_related("organization", "user")
        .filter(user_id=user_id, user__is_active=True, organization=organization, is_active=True)
        .first()
        if user_id is not None
        else None
    )
    if membership is None:
        raise CommandError.of(403, "keine-berechtigung", KEIN_ZUGANG)
    if not all(membership.has_permission(recht) for recht in noetig):
        raise CommandError.of(403, "keine-berechtigung", KEIN_RECHT)
    return Kontext(command=command, organization=organization, membership=membership)


def _user_id(actor_ref: str | None) -> uuid.UUID | None:
    if not actor_ref or not actor_ref.startswith(USER_PREFIX):
        return None
    try:
        return uuid.UUID(actor_ref.removeprefix(USER_PREFIX))
    except ValueError:
        return None


def ausfuehren(
    request: HttpRequest,
    name: str,
    inhalt: Mapping[str, Any],
    *,
    version: int = 1,
    anlagen: Mapping[str, Any] | None = None,
) -> Ergebnis:
    """
    Befehl aus einer Work-View für die Organisation der Anfrage (``WorkViewMixin``) und die angemeldete Person.

    ``anlagen``: Dateien je SHA-256 (``hub.commands.types.Command``); sie gehen nur im selben Prozess mit.
    """
    organization = getattr(request, "organization", None)
    if organization is None:
        raise ImproperlyConfigured("ausfuehren() braucht request.organization (Work-View mit WorkViewMixin)")
    return _ausfuehren(request, name, inhalt, mandant=f"{ART}:{organization.pk}", version=version, anlagen=anlagen)


def _mandant(kurzname: str) -> uuid.UUID | None:
    from apps.tenants.models import Organization

    kennung = Organization.objects.filter(slug=kurzname, is_active=True).values_list("pk", flat=True).first()
    return kennung if isinstance(kennung, uuid.UUID) else None


MANDANTEN: Final = TenantArea(
    key=BEREICH,
    kind=ART,
    resolve=_mandant,
    description="Kurzname der Organisation, wie in /work/<kurzname>/",
)


def register() -> None:
    """Mandantenbereich anmelden und die Befehle registrieren (aus ``WorkConfig.ready``)."""
    register_tenant_area(MANDANTEN)
    from . import dokumente  # noqa: F401 – der Import registriert die Befehle
