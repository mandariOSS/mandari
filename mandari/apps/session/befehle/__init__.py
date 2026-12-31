# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Befehle von Session: jede Änderung als Befehl beim Eigentümer (Issue #1588, ``docs/adr/20261128-api-first-ohne-ausnahme.md``).

Ein Befehl entsteht aus drei Teilen; Anleitung mit allen Schritten in ``docs/DATENDREHSCHEIBE.md``, Abschnitt 6:

1. **Vertrag** ``hub/contracts/schemas/session.<objekt>.<befehl>/v1.json`` (JSON Schema, ``x-owner: apps.session``).
2. **Fachfunktion** in ``apps/session/befehle/<bereich>.py`` mit ``@befehl(name, recht=…)``. Sie bekommt einen
   ``Kontext`` mit geprüftem Mandanten, Person und Rechten und liefert die Quittung::

       @befehl("session.textblock.create", recht="manage_settings")
       def anlegen(kontext: Kontext) -> HandlerResult:
           werte = kontext.texte("title", "content")
           baustein = SessionTextBlock.objects.create(tenant=kontext.tenant, **werte)
           kontext.protokoll("create", baustein, titel=baustein.title)
           return kontext.quittung(baustein)

3. **View** liest nur das Formular und ruft ``ausfuehren(request, name, inhalt)``; Quittung oder Fehler kommen als
   ``hub.commands.Ergebnis`` zurück.

``@befehl`` registriert den Handler beim Dispatcher und gibt ihn für die gemeinsame Schnittstelle frei
(``POST /api/mandari/v1/session/<mandant>/befehle/<befehl>/v1``, Scope ``sitzung:schreiben``). Vor der Fachfunktion
prüft es, immer in der Transaktion des Befehls:

- **Mandant** aktiv, sonst 404 (``mandant-unbekannt``).
- **Person**: Auslöser ``user:<id>`` mit aktivem Konto und aktivem Zugang zum Mandanten, sonst 403.
- **Rechte**: alle Rechte aus ``recht`` nach dem Rechtemodell von Session (``SessionPermissionChecker``, mit
  Vertretungen), sonst 403. Anwendungen mit Access-Token brauchen zusätzlich „API-Zugang“ (``access_api``): Der
  Mandant entscheidet, ob seine Leute über Anwendungen arbeiten, wie beim Lesen über die Schnittstelle.

Objektbezogene Prüfungen (Sichtbarkeit von Nichtöffentlichem, Geltungsbereich) gehören in die Fachfunktion; Objekte
holt sie mit ``Kontext.hole`` immer im Mandanten (Mandantentrennung), sonst 404.
"""

from __future__ import annotations

import functools
import uuid
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, Final, NamedTuple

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
    channel,
    command_handler,
    register_tenant_area,
)
from hub.commands import ausfuehren as _ausfuehren
from hub.commands.channel import INTERN, SCHNITTSTELLE, current_channel

#: Mandantenbereich der Adressen: ``/api/mandari/v1/session/<kurzname>/befehle/…``
BEREICH: Final = "session"
#: Freigabe aller Befehle von Session für die gemeinsame Schnittstelle
FREIGABE: Final = Exposure(area=BEREICH, scopes=(catalog.SITZUNG_SCHREIBEN,))
#: Recht, ohne das Anwendungen (Access-Token) im Mandanten nichts ändern
API_ZUGANG: Final = "access_api"
USER_PREFIX: Final = "user:"
SYSTEM_PREFIX: Final = "system:"

#: Feste Meldungen (nie mit Werten aus dem Inhalt)
MANDANT_UNBEKANNT: Final = "Der Mandant ist nicht bekannt oder deaktiviert."
KEIN_ZUGANG: Final = "Diese Anmeldung hat keinen Zugang zu diesem Mandanten."
KEIN_RECHT: Final = "Für diese Aktion fehlt das Recht in diesem Mandanten."
AUSSERHALB: Final = "Ihr Recht gilt nur in Ihrem Geltungsbereich; dieser Vorgang liegt außerhalb."
HINAUS: Final = (
    "Damit läge der Vorgang außerhalb Ihres Geltungsbereichs. Das macht, wer das Recht auch dort oder im ganzen "
    "Mandanten hat."
)
NUR_GANZER_MANDANT: Final = "Für diese Aktion braucht es das Recht im ganzen Mandanten."
KEIN_API_ZUGANG: Final = "Für Änderungen über Anwendungen fehlt das Recht „API-Zugang“ in diesem Mandanten."
NUR_LEERZEICHEN: Final = "darf nicht nur aus Leerzeichen bestehen"
LEERE_ANGABE: Final = "Bitte die Angaben prüfen."


@dataclass
class Kontext:
    """
    Was eine Fachfunktion über ihren Befehl weiß: geprüfter Mandant, Person und ihre Rechte.

    Hat die Person ein nötiges Recht nur mit Geltungsbereich (``befehl(im_bereich=True)``, Issue #773), gilt es erst an
    einem Objekt: :meth:`hole` und :meth:`quittung` prüfen jedes Objekt (:meth:`bezug`), und am Ende des Befehls prüft
    :meth:`abschliessen` alle noch einmal nach ihrem gespeicherten Stand. So verlässt kein Objekt den Geltungsbereich,
    und ein Befehl, der gar kein Objekt geprüft hat, wird abgelehnt.
    """

    command: Command
    tenant: Any
    session_user: Any
    #: Zugriff der Person (``apps.session.rechte.pruefung``): Katalogrechte, bisherige Namen und Geltungsbereiche
    #: samt der Rechte, die an den schon geholten Objekten über einen Geltungsbereich gelten
    rechte: frozenset[str] = field(default_factory=frozenset)
    #: Nötige Rechte, die die Person nur mit Geltungsbereich hat (alle nötig bzw. eines von ihnen)
    nur_im_bereich: frozenset[str] = frozenset()
    eines_im_bereich: frozenset[str] = frozenset()
    _beruehrt: list[Any] = field(default_factory=list, repr=False)

    def irgendwo(self, recht: str) -> bool:
        """Gilt das Recht mandantenweit oder in einem Geltungsbereich? Vor dem Laden eines Objekts; nie als Freigabe."""
        from apps.session.rechte.pruefung import Zugriff

        return recht in (self.rechte.irgendwo_menge if isinstance(self.rechte, Zugriff) else self.rechte)

    def nur_eigene(self, recht: str, art: str, kennungen: Iterable[Any], satz: str) -> None:
        """
        403, wenn ein Recht mit Geltungsbereich für eine dieser Kennungen (Gremien, Ämter) nicht gilt: für neue
        Verweise, über die ein Vorgang sonst in einen fremden Bereich hineinwirkte.
        """
        from apps.session.rechte import katalog
        from apps.session.rechte.bereiche import bereich
        from apps.session.rechte.pruefung import Zugriff

        kennung = katalog.LEITRECHTE.get(recht, recht)
        if not isinstance(self.rechte, Zugriff) or self.rechte.mandantenweit(kennung):
            return
        if not all(self.rechte.kontext.gilt_in(kennung, [bereich(art, eine)]) for eine in kennungen):
            raise CommandError.of(403, "keine-berechtigung", satz)

    def bezug(self, objekt: Any) -> None:
        """
        Rechte am Objekt gelten lassen; 403, wenn ein nur mit Geltungsbereich vorhandenes nötiges Recht hier nicht gilt.

        ``hole`` und ``quittung`` rufen das selbst auf. Fachfunktionen brauchen es nur für Objekte, die sie anders laden
        und ändern.
        """
        from apps.session.rechte.pruefung import BEZUGSARTEN, Zugriff, bezugsobjekt

        if not isinstance(self.rechte, Zugriff) or not self.rechte.kontext.bereiche:
            return
        ziel = bezugsobjekt(objekt)
        if ziel is None:
            return
        self.rechte = self.rechte.an(ziel)
        geprueft = any(type(bisher) is type(ziel) and bisher.pk == ziel.pk for bisher in self._beruehrt)
        self._beruehrt.append(ziel)
        arten = BEZUGSARTEN[type(ziel).__name__]
        if any(recht not in self.rechte for recht in self.nur_im_bereich if recht.split(".", 1)[0] in arten):
            # Beim Laden lag das Objekt noch im Bereich: Die Änderung hat es hinausgeführt
            raise CommandError.of(403, "keine-berechtigung", HINAUS if geprueft else AUSSERHALB)

    def abschliessen(self) -> None:
        """Nach der Fachfunktion: Jedes nur mit Geltungsbereich vorhandene Recht galt an einem Objekt und gilt dort noch."""
        if not self.nur_im_bereich and not self.eines_im_bereich:
            return
        from apps.session.rechte.pruefung import BEZUGSARTEN, Zugriff

        assert isinstance(self.rechte, Zugriff)
        zugriff = self.rechte
        staende = [
            stand
            for ziel in {(type(ziel), ziel.pk): ziel for ziel in self._beruehrt}.values()
            if (stand := type(ziel)._base_manager.filter(pk=ziel.pk).first()) is not None
        ]

        def geprueft(recht: str) -> bool:
            art = recht.split(".", 1)[0]
            if not any(art in BEZUGSARTEN[type(ziel).__name__] for ziel in self._beruehrt):
                raise CommandError.of(403, "keine-berechtigung", NUR_GANZER_MANDANT)
            return all(zugriff.gilt_fuer(recht, stand) for stand in staende if art in BEZUGSARTEN[type(stand).__name__])

        if not all(geprueft(recht) for recht in self.nur_im_bereich):
            raise CommandError.of(403, "keine-berechtigung", HINAUS)
        if self.eines_im_bereich and not self._eines_gilt(zugriff, staende):
            raise CommandError.of(403, "keine-berechtigung", AUSSERHALB)

    def _eines_gilt(self, zugriff: Any, staende: Sequence[Any]) -> bool:
        """Gilt an jedem berührten Objekt mindestens eines der Rechte aus ``eines_von``?"""
        from apps.session.rechte.pruefung import BEZUGSARTEN

        if not self._beruehrt:
            raise CommandError.of(403, "keine-berechtigung", NUR_GANZER_MANDANT)
        return all(
            any(
                recht.split(".", 1)[0] in BEZUGSARTEN[type(stand).__name__] and zugriff.gilt_fuer(recht, stand)
                for recht in self.eines_im_bereich
            )
            for stand in staende
        )

    @property
    def inhalt(self) -> Mapping[str, Any]:
        """Inhalt des Befehls, schon gegen den Vertrag geprüft."""
        return self.command.body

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
        Objekt dieses Mandanten mit der Kennung, sonst 404 mit ``meldung``.

        Ohne ``bezug`` filtert es über das Feld ``tenant`` des Modells; Modelle ohne dieses Feld nennen den Weg zum
        Mandanten selbst (``meeting__tenant=kontext.tenant``). ``sperren`` sperrt die Zeile bis zum Ende des Befehls.
        """
        queryset = modell.all() if isinstance(modell, models.QuerySet) else modell._default_manager.all()
        if not bezug:
            if not any(f.name == "tenant" for f in queryset.model._meta.get_fields()):
                raise ImproperlyConfigured(
                    f"{queryset.model.__name__} hat kein Feld tenant: Bezug zum Mandanten angeben, "
                    "z. B. meeting__tenant=kontext.tenant"
                )
            bezug = {"tenant": self.tenant}
        if sperren:
            queryset = queryset.select_for_update(of=("self",))
        objekt = queryset.filter(pk=kennung, **bezug).first()
        if objekt is None:
            raise CommandError.of(404, "nicht-gefunden", meldung)
        self.bezug(objekt)
        return objekt

    def verlange(self, recht: str, meldung: str) -> None:
        """403 mit ``meldung``, wenn der Person das Recht fehlt (für Schritte, die erst der Inhalt zeigt)."""
        if recht not in self.rechte:
            raise CommandError.of(403, "keine-berechtigung", meldung)

    def verlange_danach(self, recht: str, objekt: Any) -> None:
        """
        403, wenn ein Recht am geänderten Objekt nicht gilt: für Rechte, die erst der Inhalt verlangt (:meth:`verlange`)
        und deren Änderung den Geltungsbereich verschiebt. Nötige Rechte prüft :meth:`abschliessen` von selbst.
        """
        from apps.session.rechte.pruefung import Zugriff

        if isinstance(self.rechte, Zugriff) and not self.rechte.gilt_fuer(recht, objekt):
            raise CommandError.of(403, "keine-berechtigung", HINAUS)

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

    def protokoll(self, aktion: str, objekt: Any, /, **angaben: Any) -> None:
        """
        Eintrag im Prüfprotokoll des Mandanten (``apps.session.audit``), in der Transaktion des Befehls.

        Nennt die Person, den Weg (Oberfläche oder Schnittstelle, dann mit Anwendung) und ``angaben``, nie Inhalte von
        Vorlagen, Niederschriften oder Anträgen.
        """
        from apps.session import audit

        changes = {**angaben, **current_channel().audit_details()}
        audit.log_event(aktion, objekt, tenant=self.tenant, user=self.session_user, changes=changes)

    def quittung(self, objekt: Any, **daten: Any) -> HandlerResult:
        """Quittung mit der Kennung des Objekts; ``daten`` nur Kennungen und Codes, nie Inhalte."""
        self.bezug(objekt)
        kennung = objekt.pk
        return HandlerResult(
            reference=str(kennung),
            aggregate_id=kennung if isinstance(kennung, uuid.UUID) else None,
            data=daten,
        )


Fachfunktion = Callable[[Kontext], HandlerResult]


class Befehlsrechte(NamedTuple):
    """Rechte eines Befehls und ob ein Geltungsbereich genügt (``befehl(im_bereich=True)``)."""

    rechte: tuple[str, ...]
    im_bereich: bool


#: Alle Befehle von Session mit ihren Rechten, für die Prüfung auf Vollständigkeit (Issue #773)
BEFEHLSRECHTE: dict[str, Befehlsrechte] = {}


def befehl(
    name: str,
    *,
    recht: str | Sequence[str] = (),
    eines_von: Sequence[str] = (),
    version: int = 1,
    im_bereich: bool = False,
    nur_person: bool | str = False,
    bestaetigung: channel.Bestaetigungsregel = False,
    systemauftrag: str | Sequence[str] = "",
) -> Callable[[Fachfunktion], Fachfunktion]:
    """
    Registriert eine Fachfunktion als Befehl von Session und gibt ihn für die Schnittstelle frei.

    ``recht``: ein Recht oder mehrere (alle nötig) aus dem Rechtekatalog von Session (``tagesordnung.bearbeiten``; ein
    bisheriger Name wie ``edit_papers`` steht für sein Leitrecht). ``eines_von``: Rechte, von denen
    mindestens eines nötig ist, wenn das genaue Recht vom Objekt abhängt (eine Anlage an einer Vorlage braucht
    „Vorlagen bearbeiten“, an einer Sitzung „Sitzungen bearbeiten“); die Fachfunktion prüft dann das genaue. Ohne
    Recht gibt es keinen Befehl; was darüber hinaus objektbezogen gilt, prüft die Fachfunktion.

    ``im_bereich``: Ein Recht mit Geltungsbereich (Zuweisung für eine Körperschaft, ein Gremium oder ein Amt, Issue #773)
    genügt, wenn es an allen Objekten gilt, die der Befehl ändert. Nur setzen, wenn die Fachfunktion jedes davon über
    ``kontext.hole`` lädt, mit ``kontext.quittung`` meldet oder mit ``kontext.bezug`` prüft (siehe :class:`Kontext`).

    ``nur_person``: Nur die Person selbst sendet den Befehl, nie eine Anwendung mit Access-Token in ihrem Namen
    (eigene Meldung als Text statt ``True``; Zugänge, Rollen, Sicherheit, Löschläufe; ``hub.commands.channel.NUR_PERSON``).

    ``bestaetigung``: Heikler Schritt, der mit Browser-Sitzung eine frische Anmeldung oder Bestätigung der Person
    braucht (``apps.accounts.bestaetigung``, Issue #1885); eine Funktion statt ``True`` entscheidet am Inhalt.

    ``systemauftrag``: Auch dieser technische Auslöser sendet den Befehl (genau ``system:<systemauftrag>``, nur im
    Prozess, nie über die Schnittstelle), etwa ein Ausgangsadapter der Drehscheibe mit seiner Rückmeldung
    (``hub.adapters.ausgang.OutboundAdapter.rueckmelden``). Er hat dann genau die nötigen Rechte und keine Person.
    Mehrere Auslöser als Folge, etwa die Ausgangsadapter aller Zielsysteme eines Fachmoduls.
    """
    noetig = (recht,) if isinstance(recht, str) else tuple(recht)
    auftraege = frozenset(
        f"{SYSTEM_PREFIX}{auftrag}"
        for auftrag in ((systemauftrag,) if isinstance(systemauftrag, str) else tuple(systemauftrag))
        if auftrag
    )
    eines = tuple(eines_von)
    _pruefe_rechte(name, noetig + eines)

    BEFEHLSRECHTE[name] = Befehlsrechte(noetig + eines, im_bereich)

    if nur_person:
        channel.nur_person(name)
    if bestaetigung:
        channel.bestaetigung(name, bestaetigung)

    def decorate(fachfunktion: Fachfunktion) -> Fachfunktion:
        @functools.wraps(fachfunktion)
        def handler(command: Command) -> HandlerResult:
            from apps.session import audit

            if nur_person and channel.von_anwendung():
                meldung = nur_person if isinstance(nur_person, str) else channel.NUR_PERSON_MELDUNG
                raise CommandError.of(403, "keine-berechtigung", meldung)
            kontext = _systemkontext(command, noetig + eines, auftraege) or kontext_fuer(
                command, noetig, eines, im_bereich=im_bereich
            )
            # Auch Einträge aus Model-Signalen nennen die Person, die den Befehl gesendet hat
            with audit.im_befehl(kontext.session_user):
                ergebnis = fachfunktion(kontext)
                kontext.abschliessen()
                return ergebnis

        command_handler(name, version, exposure=FREIGABE)(handler)
        return fachfunktion

    return decorate


def _pruefe_rechte(name: str, noetig: tuple[str, ...]) -> None:
    from apps.session.rechte import katalog

    # Kennungen des Katalogs; ein bisheriger Rechtename steht für sein Leitrecht
    unbekannt = sorted(name for name in noetig if name not in katalog.KATALOG and name not in katalog.LEITRECHTE)
    if not noetig or unbekannt:
        raise ImproperlyConfigured(f"Befehl {name}: Recht fehlt oder ist unbekannt ({', '.join(unbekannt) or '–'})")


def _mandant_des_befehls(command: Command) -> Any:
    from apps.session.models import SessionTenant

    art, _, kennung = command.tenant_ref.partition(":")
    tenant = SessionTenant.objects.filter(pk=kennung, is_active=True).first() if art == BEREICH else None
    if tenant is None:
        raise CommandError.of(404, "mandant-unbekannt", MANDANT_UNBEKANNT)
    return tenant


def _systemkontext(command: Command, noetig: Sequence[str], auftraege: frozenset[str]) -> Kontext | None:
    """Kontext für einen freigegebenen technischen Auslöser, nur im Prozess; sonst ``None`` (dann gilt die Person)."""
    if command.actor_ref not in auftraege:
        return None
    if current_channel().kind != INTERN:
        return None
    return Kontext(command=command, tenant=_mandant_des_befehls(command), session_user=None, rechte=frozenset(noetig))


def kontext_fuer(
    command: Command, noetig: Sequence[str] = (), eines: Sequence[str] = (), *, im_bereich: bool = False
) -> Kontext:
    """Mandant, Person und Rechte des Befehls prüfen (siehe Moduldokumentation)."""
    from apps.session.models import SessionUser
    from apps.session.rechte import katalog
    from apps.session.rechte.pruefung import zugriff_fuer
    from apps.session.services.delegation_service import annotate_active

    tenant = _mandant_des_befehls(command)
    user_id = _user_id(command.actor_ref)
    session_user = (
        annotate_active(SessionUser.objects.select_related("tenant", "user").prefetch_related("roles"))
        .filter(user_id=user_id, user__is_active=True, tenant=tenant, is_active=True)
        .first()
        if user_id is not None
        else None
    )
    if session_user is None:
        raise CommandError.of(403, "keine-berechtigung", KEIN_ZUGANG)
    rechte = zugriff_fuer(session_user)
    # Was mandantenweit fehlt, genügt mit Geltungsbereich, wenn der Befehl dafür vorbereitet ist
    offen = frozenset(katalog.LEITRECHTE.get(recht, recht) for recht in noetig if recht not in rechte)
    offen_eines = frozenset(katalog.LEITRECHTE.get(recht, recht) for recht in eines if not set(eines) & rechte)
    if im_bereich:
        offen_eines = frozenset(recht for recht in offen_eines if rechte.irgendwo(recht))
        erlaubt = all(rechte.irgendwo(recht) for recht in offen) and (
            bool(offen_eines) or not eines or bool(set(eines) & rechte)
        )
    else:
        erlaubt = not offen and not offen_eines
    if not erlaubt:
        raise CommandError.of(403, "keine-berechtigung", KEIN_RECHT)
    if current_channel().kind == SCHNITTSTELLE and API_ZUGANG not in rechte:
        raise CommandError.of(403, "keine-berechtigung", KEIN_API_ZUGANG)
    return Kontext(
        command=command,
        tenant=tenant,
        session_user=session_user,
        rechte=rechte,
        nur_im_bereich=offen,
        eines_im_bereich=offen_eines,
    )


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
    Befehl aus einer Session-View für den Mandanten der Anfrage (``SessionMixin``) und die angemeldete Person.

    ``anlagen``: Dateien je SHA-256 (``hub.commands.types.Command``); sie gehen nur im selben Prozess mit.
    """
    tenant = getattr(request, "session_tenant", None)
    if tenant is None:
        raise ImproperlyConfigured("ausfuehren() braucht request.session_tenant (Session-View mit SessionMixin)")
    return _ausfuehren(request, name, inhalt, mandant=f"{BEREICH}:{tenant.pk}", version=version, anlagen=anlagen)


def _mandant(kurzname: str) -> uuid.UUID | None:
    from apps.session.models import SessionTenant

    kennung = SessionTenant.objects.filter(slug=kurzname, is_active=True).values_list("pk", flat=True).first()
    return kennung if isinstance(kennung, uuid.UUID) else None


MANDANTEN: Final = TenantArea(
    key=BEREICH,
    kind=BEREICH,
    resolve=_mandant,
    description="Kurzname des Session-Mandanten, wie in /session/<kurzname>/",
)


def register() -> None:
    """Mandantenbereich anmelden und die Befehle registrieren (aus ``SessionConfig.ready``)."""
    register_tenant_area(MANDANTEN)
    from . import (  # noqa: F401 – der Import registriert die Befehle
        ablage,
        abrechnung,
        abstimmungen,
        angaben,
        anlagen,
        anmeldedienst,
        antraege,
        auszahlung,
        benutzer,
        beratungsfolge,
        beschluesse,
        cockpit,
        dms,
        dokumentvorlagen,
        einstellungen,
        entschaedigung,
        finanzverfahren,
        freigaben,
        gesamtexport,
        geschaeftsgang,
        gremien,
        koerperschaften,
        ladung,
        mandatskonten,
        mandatsrechte,
        mitzeichnung,
        niederschriften,
        nummernkreise,
        personen,
        protokolldienst,
        rollen,
        sitzungen,
        sitzungsgeld,
        sitzungsmappe,
        tagesordnung,
        textbausteine,
        vertraulichkeit,
        vorlagen,
        vorlagenarten,
        zuweisungen,
    )
