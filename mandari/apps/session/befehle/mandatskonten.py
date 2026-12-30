# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Konten für Mandatstragende als Befehle (Issue #1899), Recht „Benutzer verwalten“; Regeln in
``services/mandatskonten.py``.

- **Einladen:** ``session.mandate_account.invite`` für eine Person oder viele auf einmal (Sammeleinladung). Wer schon
  eine offene Einladung hat, bekommt einen neuen Link mit neuer Frist („erneut senden“). Wer nicht eingeladen werden
  kann, wird übergangen; die Quittung nennt Person und Grund als Code.
- **Zurückziehen:** ``session.mandate_account.withdraw``, der Link gilt danach nicht mehr.
- **Annehmen:** ``session.mandate_account.accept`` durch die eingeladene Person. Sie ist nicht im Mandanten und braucht
  kein Recht; Nachweis ist das Token aus dem Link, ein Konto mit der Adresse der Einladung und der eingerichtete zweite
  Faktor. Erst dieser Befehl verknüpft.
- **Lösen:** ``session.mandate_account.unlink``, danach berechtigt das Mandat das Konto zu nichts mehr.

**Keine Rechteausweitung:** Ein Mandatskonto liest Nichtöffentliches. Einladen darf deshalb nur, wer es im Mandanten
selbst sehen darf.

Alle vier sendet nur die Person selbst, nie eine Anwendung in ihrem Namen. Jeder Schritt steht im Prüfprotokoll der
Person; die Quittung trägt nur Kennungen und Codes.
"""

from __future__ import annotations

import uuid
from collections.abc import Collection
from typing import Any, Final

from django.utils import timezone

from hub.commands import Command, CommandError, HandlerResult, channel, command_handler
from hub.commands.channel import current_channel

from ..models import SessionPerson, SessionUser
from ..rechte.pruefung import als_zugriff
from ..services import mandatskonten
from . import FREIGABE, Kontext, _mandant_des_befehls, _user_id, befehl
from .benutzer import ANDERE_ADRESSE, ANMELDUNG_NOETIG, EINLADUNG_UNGUELTIG

EINLADEN: Final = "session.mandate_account.invite"
ZURUECKZIEHEN: Final = "session.mandate_account.withdraw"
ANNEHMEN: Final = "session.mandate_account.accept"
LOESEN: Final = "session.mandate_account.unlink"
RECHT: Final = "manage_users"

PERSON_UNBEKANNT: Final = "Die Person ist nicht bekannt."
OHNE_NOE: Final = (
    "Mandatskonten lesen Nichtöffentliches. Einladen darf nur, wer nichtöffentliche Sitzungen und Vorlagen selbst "
    "sehen darf."
)
NIEMAND: Final = "Keine der ausgewählten Personen lässt sich einladen."
KEINE_EINLADUNG: Final = "Für diese Person ist keine Einladung offen."
NICHT_VERKNUEPFT: Final = "Mit dieser Person ist kein Konto verknüpft."
ZWEITER_FAKTOR: Final = "Bitte zuerst den zweiten Faktor einrichten. Danach lässt sich das Konto verknüpfen."
SCHON_VERKNUEPFT: Final = (
    "Dieses Konto gehört in diesem Sitzungsdienst schon zu einer anderen Person. Bitte wenden Sie sich an Ihre "
    "Verwaltung."
)


def darf_einladen(rechte: Collection[str]) -> bool:
    """
    Benutzer verwalten und Nichtöffentliches im ganzen Mandanten selbst sehen: Wer Mandatskonten einlädt, gibt keine
    Einsicht weiter, die er nicht hat (keine Rechteausweitung).
    """
    zugriff = als_zugriff(rechte)
    return RECHT in zugriff and zugriff.alle_noe_sitzungen and zugriff.alle_noe_vorlagen


@befehl(EINLADEN, recht=RECHT, nur_person=True, bestaetigung=True)
def einladen(kontext: Kontext) -> HandlerResult:
    """Personen zu ihrem Mandatskonto einladen oder die Einladung mit neuem Link erneut senden."""
    if not darf_einladen(kontext.rechte):
        raise CommandError.of(403, "keine-berechtigung", OHNE_NOE)
    kennungen = {uuid.UUID(str(kennung)) for kennung in kontext.inhalt["persons"]}
    # Immer in derselben Reihenfolge gesperrt: zwei gleichzeitige Sammeleinladungen warten, statt sich zu verklemmen
    personen = list(
        SessionPerson.objects.select_for_update(of=("self",))
        .select_related("tenant")
        .filter(tenant=kontext.tenant, pk__in=kennungen)
        .order_by("pk")
    )
    if len(personen) != len(kennungen):
        raise CommandError.of(404, "nicht-gefunden", PERSON_UNBEKANNT)
    offene = mandatskonten.offene_einladungen(person.pk for person in personen)
    mehrfach = mandatskonten.adressen_mehrfach(kontext.tenant)
    eingeladen: list[str] = []
    gescheitert: list[str] = []
    uebergangen: list[dict[str, str]] = []
    for person in personen:
        bisher = offene.get(person.pk)
        stand = mandatskonten.stand(person, bisher, mehrfach)
        if stand not in mandatskonten.EINLADBAR:
            uebergangen.append({"person": str(person.pk), "reason": stand})
            continue
        einladung = mandatskonten.ausstellen(person, kontext.session_user, bisher)
        kontext.protokoll(
            "update",
            person,
            mandatskonto="erneut eingeladen" if bisher is not None else "eingeladen",
            einladung=einladung.email,
            gueltig_bis=einladung.expires_at.isoformat(),
        )
        eingeladen.append(str(person.pk))
        if not mandatskonten.versenden(einladung):
            gescheitert.append(str(person.pk))
    if not eingeladen:
        meldung = mandatskonten.HINDERNISSE[uebergangen[0]["reason"]] if len(uebergangen) == 1 else NIEMAND
        raise CommandError.rule(meldung, "persons")
    return HandlerResult(
        reference=eingeladen[0],
        aggregate_id=uuid.UUID(eingeladen[0]) if len(eingeladen) == 1 else None,
        data={"invited": eingeladen, "not_sent": gescheitert, "skipped": uebergangen},
    )


@befehl(ZURUECKZIEHEN, recht=RECHT, nur_person=True)
def zurueckziehen(kontext: Kontext) -> HandlerResult:
    """Offene Einladung einer Person zurückziehen; der Link gilt danach nicht mehr."""
    person = _person(kontext)
    einladung = mandatskonten.offene_einladungen([person.pk]).get(person.pk)
    if einladung is None:
        raise CommandError.of(409, "keine-einladung", KEINE_EINLADUNG)
    kontext.protokoll("update", person, mandatskonto="Einladung zurückgezogen", einladung=einladung.email)
    einladung.delete()
    return kontext.quittung(person)


@befehl(LOESEN, recht=RECHT, nur_person=True)
def loesen(kontext: Kontext) -> HandlerResult:
    """Verknüpfung von Person und Konto lösen; das Konto selbst bleibt."""
    person = _person(kontext)
    if person.account_id is None:
        raise CommandError.of(409, "nicht-verknuepft", NICHT_VERKNUEPFT)
    konto = str(person.account_id)
    kontext.protokoll("update", person, mandatskonto="Verknüpfung gelöst", konto=konto, adresse=person.account.email)
    person.account = None
    person.account_linked_at = None
    person.save(update_fields=["account", "account_linked_at", "updated_at"])
    return kontext.quittung(person)


@command_handler(ANNEHMEN, 1, exposure=FREIGABE)
def annehmen(command: Command) -> HandlerResult:
    """
    Einladung annehmen: das angemeldete Konto mit genau der eingeladenen Person verknüpfen.

    Kein ``@befehl``: Die Person ist nicht im Mandanten. Geprüft werden unter Sperre das Token, die Regeln der
    Einladung, die Adresse des Kontos und der zweite Faktor. Ein Zugang zum Sitzungsdienst entsteht nicht.
    """
    from apps.accounts.models import User

    from .. import audit

    if channel.von_anwendung():
        raise CommandError.of(403, "keine-berechtigung", channel.NUR_PERSON_MELDUNG)
    tenant = _mandant_des_befehls(command)
    user_id = _user_id(command.actor_ref)
    user = User.objects.filter(pk=user_id, is_active=True).first() if user_id is not None else None
    if user is None:
        raise CommandError.of(403, "keine-berechtigung", ANMELDUNG_NOETIG)
    einladung = mandatskonten.einladung_zum_token(command.body["token"], sperren=True)
    if einladung is None or einladung.tenant_id != tenant.pk:
        raise CommandError.of(404, "nicht-gefunden", EINLADUNG_UNGUELTIG)
    if user.email.strip().casefold() != einladung.email:
        raise CommandError.of(403, "andere-adresse", ANDERE_ADRESSE)
    if mandatskonten.zweiter_faktor_fehlt(user, tenant):
        raise CommandError.of(409, "zweiter-faktor-fehlt", ZWEITER_FAKTOR)
    if SessionPerson.objects.filter(tenant=tenant, account=user).exists():
        raise CommandError.of(409, "konto-schon-verknuepft", SCHON_VERKNUEPFT)

    if not user.email_verified:
        # Der Link kam per E-Mail, die Adresse ist damit bestätigt
        user.email_verified = True
        user.save(update_fields=["email_verified"])
    jetzt = timezone.now()
    person = einladung.person
    person.account = user
    person.account_linked_at = jetzt
    person.save(update_fields=["account", "account_linked_at", "updated_at"])
    einladung.accepted_at = jetzt
    einladung.accepted_by = user
    einladung.save(update_fields=["accepted_at", "accepted_by"])
    einladende = einladung.invited_by
    audit.log_event(
        "update",
        person,
        tenant=tenant,
        # Hat die Person daneben einen Zugang zum Sitzungsdienst, nennt der Eintrag ihn
        user=SessionUser.objects.filter(tenant=tenant, user=user, is_active=True).first(),
        changes={
            "mandatskonto": "verknüpft",
            "konto": str(user.pk),
            "adresse": user.email,
            "eingeladen_von": einladende.user.email if einladende is not None else None,
            **current_channel().audit_details(),
        },
    )
    return HandlerResult(reference=str(person.pk), aggregate_id=person.pk)


channel.nur_person(ANNEHMEN)


def _person(kontext: Kontext) -> Any:
    return kontext.hole(
        SessionPerson.objects.select_related("account"),
        kontext.inhalt["person"],
        meldung=PERSON_UNBEKANNT,
        sperren=True,
        tenant=kontext.tenant,
    )
