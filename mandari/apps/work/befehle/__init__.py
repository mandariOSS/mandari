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

Wenige Befehle gelten Personen, die noch nicht Mitglied sind (eine Einladung annehmen): ``@befehl(name,
ohne_mitgliedschaft=True)`` prüft dann nur Organisation und Person mit aktivem Konto; ``Kontext.membership`` ist
``None``, ``Kontext.person`` das Konto. Alles Weitere prüft die Fachfunktion.

Mitgliedschaften im Auslauf „Nur Lesen, Löschung nach 30 Tagen“ (Issue #1237) erreichen nur Befehle mit
``auslauf=True`` (den Export der eigenen Daten), ohne Prüfung der Rechte und wie auf der Auslauf-Seite nur für Eigenes.

Objektbezogene Prüfungen (Zugriff auf ein Dokument, Nichtöffentliches) gehören in die Fachfunktion; Objekte holt sie
mit ``Kontext.hole`` immer in der Organisation (Mandantentrennung), sonst 404. Das Prüfprotokoll ist das
Änderungsprotokoll der Organisation (``apps.work.faction.audit``) mit der handelnden Mitgliedschaft; auch Einträge, die
Dienste ohne ausdrückliche Mitgliedschaft schreiben, nennen sie (``audit.im_befehl``).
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
    InProcessClient,
    TenantArea,
    channel,
    command_handler,
    register_tenant_area,
)
from hub.commands import ausfuehren as _ausfuehren
from hub.commands.channel import OBERFLAECHE, Channel, current_channel
from hub.commands.channel import channel as befehlsweg
from hub.commands.fachfunktion import hole_im_mandanten, person_aus, quittung_fuer, texte_aus

#: Mandantenbereich der Adressen: ``/api/mandari/v1/work/<kurzname>/befehle/…``
BEREICH: Final = "work"
#: Art des Mandanten in ``tenant_ref`` (``org:<uuid>``), wie in den Ereignissen von Work
ART: Final = "org"
#: Freigabe aller Befehle von Work für die gemeinsame Schnittstelle
FREIGABE: Final = Exposure(area=BEREICH, scopes=(catalog.WORK_SCHREIBEN,))
#: Statt eines Rechts: Der Befehl ändert nur Eigenes der Person (eigene Benachrichtigungen, eigene Hinweise). Es
#: genügt die aktive Mitgliedschaft, auch als Gast, wie bei den Seiten dazu (``permission_required = None``).
EIGENES: Final = "eigenes"

#: Feste Meldungen (nie mit Werten aus dem Inhalt)
MANDANT_UNBEKANNT: Final = "Die Organisation ist nicht bekannt oder deaktiviert."
KEIN_ZUGANG: Final = "Diese Anmeldung hat keinen Zugang zu dieser Organisation."
KEIN_RECHT: Final = "Für diese Aktion fehlt das Recht in dieser Organisation."
PROTOKOLL_GESCHEITERT: Final = (
    "Die Änderung ließ sich nicht im Prüfprotokoll aller beteiligten Organisationen festhalten und ist deshalb nicht "
    "gespeichert. Bitte versuchen Sie es erneut."
)


@dataclass(frozen=True)
class Kontext:
    """Was eine Fachfunktion über ihren Befehl weiß: geprüfte Organisation, Mitgliedschaft und Rechte."""

    command: Command
    organization: Any
    membership: Any
    #: Konto der handelnden Person (bei Befehlen mit Mitgliedschaft deren Konto)
    person: Any = None

    @property
    def inhalt(self) -> Mapping[str, Any]:
        """Inhalt des Befehls, schon gegen den Vertrag geprüft."""
        return self.command.body

    def darf(self, recht: str) -> bool:
        """Hat die Mitgliedschaft dieses Recht (Rechtemodell von Work)? Ohne Mitgliedschaft nie."""
        return self.membership is not None and bool(self.membership.has_permission(recht))

    def hole(
        self,
        modell: type[models.Model] | models.QuerySet[Any],
        kennung: Any,
        *,
        meldung: str,
        sperren: bool = False,
        **bezug: Any,
    ) -> Any:
        """Objekt der Organisation (``hole_im_mandanten``); Bezug etwa ``motion__organization=kontext.organization``."""
        return hole_im_mandanten(
            modell,
            kennung,
            feld="organization",
            mandant=self.organization,
            meldung=meldung,
            sperren=sperren,
            bezug=bezug,
        )

    def texte(self, *felder: str) -> dict[str, str]:
        """Textfelder des Inhalts ohne Leerraum am Rand (``texte_aus``)."""
        return texte_aus(self.inhalt, felder)

    def protokoll(self, aktion: str, objekt: Any, *, beschreibung: str | None = None, **angaben: Any) -> None:
        """
        Eintrag im Änderungsprotokoll der Organisation (``apps.work.faction.audit``), in der Transaktion des Befehls.

        Nennt die Mitgliedschaft, den Weg (Oberfläche oder Schnittstelle, dann mit Anwendung) und ``angaben``, nie
        Inhalte von Dokumenten. ``beschreibung`` ersetzt die Beschreibung des Objekts (etwa ohne Titel).
        """
        self._eintrag(aktion, objekt, beschreibung, angaben, pflicht=False)

    def pflichteintrag(self, aktion: str, objekt: Any, *, beschreibung: str | None = None, **angaben: Any) -> None:
        """
        Wie ``protokoll``, aber scheitert der Eintrag, schreibt der Befehl nichts fest (409,
        ``ProtokollGescheitertError``): für Befehle, die auch in die Protokolle anderer Organisationen schreiben oder dort
        einen Vermerk über die eigene hinterlassen (Freigaben an Organisationen, Koalitionen), sonst fehlte gerade der
        eigene Eintrag still.
        """
        self._eintrag(aktion, objekt, beschreibung, angaben, pflicht=True)

    def _eintrag(
        self, aktion: str, objekt: Any, beschreibung: str | None, angaben: dict[str, Any], *, pflicht: bool
    ) -> None:
        from apps.work.faction import audit

        audit.log_event(
            aktion,
            objekt,
            organization=self.organization,
            membership=self.membership,
            changes={**angaben, **current_channel().audit_details()},
            object_repr=beschreibung,
            pflicht=pflicht,
        )

    def quittung(self, objekt: Any, **daten: Any) -> HandlerResult:
        """Quittung mit der Kennung des Objekts (``quittung_fuer``)."""
        return quittung_fuer(objekt, **daten)


Fachfunktion = Callable[[Kontext], HandlerResult]


def befehl(
    name: str,
    *,
    recht: str | Sequence[str] = (),
    version: int = 1,
    ohne_mitgliedschaft: bool = False,
    alle: bool = True,
    gaeste: bool = False,
    auslauf: bool = False,
    nur_person: bool | str = False,
    bestaetigung: channel.Bestaetigungsregel = False,
) -> Callable[[Fachfunktion], Fachfunktion]:
    """
    Registriert eine Fachfunktion als Befehl von Work und gibt ihn für die Schnittstelle frei.

    ``recht``: ein Recht oder mehrere (alle nötig) aus ``apps.common.permissions.PERMISSIONS``. Ohne Recht gibt es keinen
    Befehl; was darüber hinaus objektbezogen gilt (Zugriff auf ein Dokument), prüft die Fachfunktion. Nur Befehle
    ``ohne_mitgliedschaft`` (siehe Moduldokumentation) haben kein Recht. ``EIGENES`` statt eines Rechts nur für
    Befehle, die allein Eigenes der Person ändern (aktive Mitgliedschaft genügt).

    ``alle``: mit der Vorgabe sind alle Rechte nötig, sonst genügt eines (wie ``permission_require_all = False`` an
    den Views, etwa Ordner verwalten).

    ``gaeste``: Auch Gastzugänge dürfen den Befehl senden. Gäste haben keine Rechte in der Organisation; die
    Fachfunktion prüft ihren Zugriff über die Freigabe des Objekts (wie die Views mit ``guest_allowed``).

    ``auslauf``: Auch eine Mitgliedschaft im Auslauf darf den Befehl senden, ohne Rechte (wie die Views mit
    ``expiry_allowed``); die Fachfunktion ändert dann nur Eigenes der Person.

    ``nur_person``: Nur die Person selbst sendet den Befehl, nie eine Anwendung mit Access-Token in ihrem Namen
    (eigene Meldung als Text statt ``True``; Zugänge, Rollen, Einladungen, Sicherheit; ``hub.commands.channel.NUR_PERSON``).

    ``bestaetigung``: Heikler Schritt, der mit Browser-Sitzung eine frische Anmeldung oder Bestätigung der Person
    braucht (``apps.accounts.bestaetigung``, Issue #1885); eine Funktion statt ``True`` entscheidet am Inhalt.
    """
    noetig = (recht,) if isinstance(recht, str) else tuple(recht)
    if ohne_mitgliedschaft:
        if noetig:
            raise ImproperlyConfigured(f"Befehl {name}: ohne Mitgliedschaft gibt es keine Rechte in der Organisation")
    else:
        _pruefe_rechte(name, noetig)

    if nur_person:
        channel.nur_person(name)
    if bestaetigung:
        channel.bestaetigung(name, bestaetigung)

    def decorate(fachfunktion: Fachfunktion) -> Fachfunktion:
        @functools.wraps(fachfunktion)
        def handler(command: Command) -> HandlerResult:
            from apps.work.faction import audit

            if nur_person and channel.von_anwendung():
                meldung = nur_person if isinstance(nur_person, str) else channel.NUR_PERSON_MELDUNG
                raise CommandError.of(403, "keine-berechtigung", meldung)
            kontext = kontext_fuer(
                command, noetig, ohne_mitgliedschaft=ohne_mitgliedschaft, alle=alle, gaeste=gaeste, auslauf=auslauf
            )
            # Auch Einträge, die Dienste ohne ausdrückliche Mitgliedschaft schreiben, nennen die Person des Befehls
            with audit.im_befehl(kontext.membership):
                try:
                    return fachfunktion(kontext)
                except audit.ProtokollGescheitertError:
                    # Ein Spiegel im Prüfprotokoll einer anderen Organisation fehlt: nichts festschreiben (die
                    # Transaktion des Befehls rollt zurück), statt ihn still zu verlieren (Issue #582)
                    raise CommandError.of(409, "konflikt", PROTOKOLL_GESCHEITERT) from None

        command_handler(name, version, exposure=FREIGABE)(handler)
        return fachfunktion

    return decorate


def _pruefe_rechte(name: str, noetig: tuple[str, ...]) -> None:
    from apps.common.permissions import PERMISSIONS

    if noetig == (EIGENES,):
        return
    unbekannt = sorted(set(noetig) - set(PERMISSIONS))
    if not noetig or unbekannt:
        raise ImproperlyConfigured(f"Befehl {name}: Recht fehlt oder ist unbekannt ({', '.join(unbekannt) or '–'})")


def kontext_fuer(
    command: Command,
    noetig: Sequence[str] = (),
    *,
    ohne_mitgliedschaft: bool = False,
    alle: bool = True,
    gaeste: bool = False,
    auslauf: bool = False,
) -> Kontext:
    """Organisation, Mitgliedschaft und Rechte des Befehls prüfen (siehe Moduldokumentation und ``befehl``)."""
    from apps.accounts.models import User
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

    user_id = person_aus(command.actor_ref)
    if ohne_mitgliedschaft:
        person = User.objects.filter(pk=user_id, is_active=True).first() if user_id is not None else None
        if person is None:
            raise CommandError.of(403, "keine-berechtigung", KEIN_ZUGANG)
        return Kontext(command=command, organization=organization, membership=None, person=person)
    membership = (
        Membership.objects.select_related("organization", "user")
        .filter(user_id=user_id, user__is_active=True, organization=organization, is_active=True)
        .first()
        if user_id is not None
        else None
    )
    if membership is None and auslauf and user_id is not None:
        # Auslauf „Nur Lesen“ (Issue #1237): wie die Auslauf-Seite ohne Rechte, nur für Eigenes
        membership = (
            Membership.objects.select_related("organization", "user")
            .filter(
                user_id=user_id,
                user__is_active=True,
                organization=organization,
                is_active=False,
                is_guest=False,
                deletion_scheduled_at__isnull=False,
            )
            .first()
        )
        if membership is not None:
            return Kontext(command=command, organization=organization, membership=membership, person=membership.user)
    if membership is None:
        raise CommandError.of(403, "keine-berechtigung", KEIN_ZUGANG)
    if not (gaeste and membership.is_guest) and not _rechte_erfuellt(membership, noetig, alle=alle):
        raise CommandError.of(403, "keine-berechtigung", KEIN_RECHT)
    return Kontext(command=command, organization=organization, membership=membership, person=membership.user)


def _rechte_erfuellt(membership: Any, noetig: Sequence[str], *, alle: bool) -> bool:
    pruefung = all if alle else any
    return pruefung(recht == EIGENES or membership.has_permission(recht) for recht in noetig)


def ausfuehren(
    request: HttpRequest, name: str, inhalt: Mapping[str, Any], *, organisation: Any = None, **optionen: Any
) -> Ergebnis:
    """
    Befehl aus einer Work-View für die Organisation der Anfrage (``WorkViewMixin``) und die angemeldete Person.

    ``organisation``: für Seiten außerhalb einer Organisation (Einladung annehmen), sonst die der Anfrage.
    ``optionen`` wie bei ``hub.commands.ausfuehren`` (``version``, ``anlagen``).
    """
    organization = organisation if organisation is not None else getattr(request, "organization", None)
    if organization is None:
        raise ImproperlyConfigured("ausfuehren() braucht request.organization (Work-View mit WorkViewMixin)")
    return _ausfuehren(request, name, inhalt, mandant=f"{ART}:{organization.pk}", **optionen)


def ausfuehren_fuer(
    person: Any, organisation: Any, name: str, inhalt: Mapping[str, Any], *, version: int = 1
) -> Ergebnis:
    """
    Befehl der eigenen Oberfläche ohne HTTP-Anfrage, etwa aus der WebSocket-Verbindung des Live-Mitschreibens
    (:mod:`apps.work.faction.live`): für ``person`` in ``organisation`` (Organisation oder ihre Kennung), mit eigenem
    Idempotenzschlüssel je Aufruf.
    Rechte, Protokoll und Wirkung wie bei :func:`ausfuehren`.
    """
    command = Command(
        name=name,
        version=version,
        body=inhalt,
        idempotency_key=str(uuid.uuid4()),
        tenant_ref=f"{ART}:{getattr(organisation, 'pk', organisation)}",
        actor_ref=f"user:{person.pk}",
        correlation_id=uuid.uuid4(),
    )
    try:
        with befehlsweg(Channel(OBERFLAECHE)):
            quittung = InProcessClient().send(command)
    except CommandError as exc:
        return Ergebnis(befehl=name, version=version, problem=exc.problem)
    return Ergebnis(befehl=name, version=version, quittung=quittung)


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
    # Der Import registriert die Befehle (Organisation: einladungen, mitglieder, rollen, themen;
    # Fraktionssitzungen: fraktionssitzungen, laufende_sitzung, nichtoeffentliche_unterlagen, protokoll, tagesordnung;
    # Aufgaben, Termine, Support und Eigenes der Person: aufgaben, termine, support, persoenlich; Dokumente: antraege,
    # antrag_dateien, antrag_details, antrag_freigaben, dokument_einstellungen, dokumente, einreichung, Live-Bearbeitung dokument_live;
    # Sitzungsvorbereitung: vorbereitung; Einstellungen der Fraktionssitzungen: fraktion_einstellungen; übrige Seiten
    # der Organisation und das Profil: stammdaten, rat_verwaltung, email_versand, schnittstelle, profil, datenschutz,
    # aenderungsantraege; Issue #1590); Geräte für Push-Mitteilungen: push (Issue #1987); Schlüsseldienst der Ende-zu-
    # Ende-Verschlüsselung: e2e (Issue #1697); Verbindung zur Website der Organisation: website (Issue #1961);
    # Gesamtexport der Organisation: gesamtexport (Issue #1795)
    from . import (  # noqa: F401
        aenderungsantraege,
        antraege,
        antrag_dateien,
        antrag_details,
        antrag_freigaben,
        aufgaben,
        datenschutz,
        dokument_einstellungen,
        dokument_live,
        dokumente,
        e2e,
        einladungen,
        einreichung,
        email_versand,
        fraktion_einstellungen,
        fraktionssitzungen,
        gesamtexport,
        koalitionen,
        laufende_sitzung,
        mitglieder,
        nichtoeffentliche_unterlagen,
        organisationsfreigaben,
        persoenlich,
        profil,
        protokoll,
        push,
        rat_verwaltung,
        ris,
        rollen,
        schnittstelle,
        stammdaten,
        support,
        tagesordnung,
        termine,
        themen,
        vorbereitung,
        website,
    )
