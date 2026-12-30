# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Konten für Mandatstragende: Einladung, Verknüpfung von Person und Konto, zweiter Faktor (Issue #1899).

Mandatstragende arbeiten nicht im Sitzungsdienst. Ihr Konto bekommt deshalb keinen Zugang zum Mandanten und keine Rolle
(``SessionUser``), sondern wird mit ihrer Person verknüpft (``SessionPerson.account``). Diese Verknüpfung ist die
Grundlage für alles, was ein Mandat berechtigt.

**Regeln**

- Verknüpft wird nur über die Einladung. Eine gleiche E-Mail-Adresse allein verknüpft nichts.
- Der Link geht an die Adresse der Person; wer ihn annimmt, ist mit einem Konto dieser Adresse angemeldet. Damit ist
  die Adresse bestätigt.
- Der zweite Faktor steht vor der Verknüpfung, nicht danach (``zweiter_faktor_fehlt``). Danach verlangt ihn die
  Richtlinie der Plattform auf Dauer (``konten.zweitfaktor_gruende``).
- Je Mandant ist ein Konto höchstens eine Person; in mehreren Mandanten kann es je eine sein (mehrere Mandate).
- Eine Einladung gilt nicht mehr, wenn sich die Adresse der Person geändert hat, die Person inaktiv ist oder der
  Zugang der einladenden Person nicht mehr besteht.

Geschrieben wird nur über die Befehle ``session.mandate_account.*`` (``befehle/mandatskonten.py``).
"""

from __future__ import annotations

import logging
import uuid
from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import UTC, timedelta
from typing import Any, Final

from django.conf import settings as django_settings
from django.core import signing
from django.db.models import QuerySet
from django.urls import reverse
from django.utils import timezone
from django.utils.crypto import constant_time_compare

from apps.common import mail
from apps.common.feldverschluesselung import Unlesbar, sortiert
from apps.common.tokens import MAX_TOKEN_LENGTH
from apps.session.models import (
    SessionMandateInvitation,
    SessionOrganizationMembership,
    SessionPerson,
    SessionTenant,
    SessionUser,
)

from .membership_service import active_q
from .user_invitations import sender_for

logger = logging.getLogger(__name__)

#: So lange gilt der Link. Länger als bei Verwaltungskonten: Mandatstragende lesen ihre Post nicht jeden Tag
GUELTIG_TAGE: Final = 14
MAILVORLAGE: Final = "emails/session/mandate_invitation"
#: Das Token taugt nur für diese Einladung, nicht für andere signierte Werte
SALZ: Final = "mandari.session.mandatskonto.einladung"
#: Aufbau des Tokens: Kennung (hexadezimal), Zeitpunkt des Versands (20 Ziffern), Signatur
_KENNUNG_LAENGE: Final = 32
_INHALT_LAENGE: Final = _KENNUNG_LAENGE + 20

# Stand je Person
VERKNUEPFT: Final = "verknuepft"
EINGELADEN: Final = "eingeladen"
ABGELAUFEN: Final = "abgelaufen"
OFFEN: Final = "offen"
OHNE_ADRESSE: Final = "ohne_adresse"
ADRESSE_MEHRFACH: Final = "adresse_mehrfach"
NICHT_LESBAR: Final = "nicht_lesbar"
INAKTIV: Final = "inaktiv"

#: Stände, in denen die Verwaltung (erneut) einladen kann
EINLADBAR: Final = frozenset({OFFEN, ABGELAUFEN, EINGELADEN})

#: Warum eine Person nicht eingeladen wird, als Satz für Seite und Befehl
HINDERNISSE: Final[dict[str, str]] = {
    VERKNUEPFT: "Die Person hat schon ein verknüpftes Konto.",
    OHNE_ADRESSE: "Für die Person ist keine E-Mail-Adresse hinterlegt.",
    ADRESSE_MEHRFACH: "Diese E-Mail-Adresse ist bei mehreren Personen hinterlegt. Jede Person braucht eine eigene.",
    NICHT_LESBAR: "Die E-Mail-Adresse der Person ist gerade nicht lesbar (Schlüsseltresor). Bitte später erneut.",
    INAKTIV: "Die Person ist inaktiv.",
}


@dataclass
class Zeile:
    """Eine Person mit dem Stand ihres Mandatskontos."""

    person: SessionPerson
    stand: str
    einladung: SessionMandateInvitation | None = None
    gremien: list[str] = field(default_factory=list)

    @property
    def einladbar(self) -> bool:
        return self.stand in EINLADBAR

    @property
    def hindernis(self) -> str:
        return HINDERNISSE.get(self.stand, "")


@dataclass
class Uebersicht:
    """Alle Mandatstragenden eines Mandanten, nach Stand gruppiert und nach Nachnamen sortiert."""

    zeilen: list[Zeile]

    def mit(self, *staende: str) -> list[Zeile]:
        return [zeile for zeile in self.zeilen if zeile.stand in staende]

    @property
    def ohne_konto(self) -> list[Zeile]:
        return self.mit(OFFEN)

    @property
    def eingeladen(self) -> list[Zeile]:
        return self.mit(EINGELADEN, ABGELAUFEN)

    @property
    def verknuepft(self) -> list[Zeile]:
        return self.mit(VERKNUEPFT)

    @property
    def nicht_einladbar(self) -> list[Zeile]:
        return self.mit(OHNE_ADRESSE, ADRESSE_MEHRFACH, NICHT_LESBAR)


def _adresse(wert: Any) -> str:
    return str(wert or "").strip().casefold()


def adressen_mehrfach(tenant: SessionTenant) -> set[str]:
    """Adressen, die mehrere aktive Personen des Mandanten tragen (verglichen nach dem Entschlüsseln, #1696)."""
    werte = SessionPerson.objects.filter(tenant=tenant, is_active=True).order_by().values_list("email", flat=True)
    anzahl = Counter(_adresse(wert) for wert in werte if not isinstance(wert, Unlesbar))
    return {adresse for adresse, zahl in anzahl.items() if adresse and zahl > 1}


def einladung_gilt(einladung: SessionMandateInvitation) -> bool:
    """Lässt sich die Einladung noch annehmen? (Regeln der Moduldokumentation)"""
    person, einladende = einladung.person, einladung.invited_by
    return bool(
        einladung.accepted_at is None
        and timezone.now() < einladung.expires_at
        and person.is_active
        and person.account_id is None
        and not isinstance(person.email, Unlesbar)
        and _adresse(person.email) == _adresse(einladung.email)
        and einladende is not None
        and einladende.is_active
        and einladende.user.is_active
    )


def stand(person: SessionPerson, einladung: SessionMandateInvitation | None, mehrfach: set[str]) -> str:
    """Stand des Mandatskontos einer Person; ``mehrfach`` aus :func:`adressen_mehrfach`."""
    if person.account_id is not None:
        return VERKNUEPFT
    if not person.is_active:
        return INAKTIV
    if isinstance(person.email, Unlesbar):
        return NICHT_LESBAR
    adresse = _adresse(person.email)
    if not adresse:
        return OHNE_ADRESSE
    if adresse in mehrfach:
        return ADRESSE_MEHRFACH
    if einladung is None:
        return OFFEN
    return EINGELADEN if einladung_gilt(einladung) else ABGELAUFEN


def offene_einladungen(personen: Iterable[Any]) -> dict[Any, SessionMandateInvitation]:
    """Nicht angenommene Einladung je Person (höchstens eine), auch eine abgelaufene."""
    return {
        einladung.person_id: einladung
        for einladung in SessionMandateInvitation.objects.filter(
            person_id__in=list(personen), accepted_at__isnull=True
        ).select_related("person", "invited_by__user")
    }


def zeile(person: SessionPerson) -> Zeile:
    """Stand einer einzelnen Person (Seite der Person)."""
    einladung = offene_einladungen([person.pk]).get(person.pk)
    mehrfach = adressen_mehrfach(person.tenant) if person.account_id is None and person.is_active else set()
    return Zeile(person=person, stand=stand(person, einladung, mehrfach), einladung=einladung)


def uebersicht(tenant: SessionTenant) -> Uebersicht:
    """
    Mandatstragende des Mandanten mit dem Stand ihres Kontos: aktive Personen mit laufender Mitgliedschaft in einem
    Gremium (Gäste nicht) und jede Person, die schon ein Konto oder eine Einladung hat.
    """
    gremien: dict[Any, list[str]] = {}
    mitgliedschaften = (
        SessionOrganizationMembership.objects.filter(
            active_q(timezone.localdate()), person__tenant=tenant, organization__is_active=True
        )
        .exclude(role="guest")
        .select_related("organization")
    )
    for mitgliedschaft in mitgliedschaften:
        namen = gremien.setdefault(mitgliedschaft.person_id, [])
        if mitgliedschaft.organization.name not in namen:
            namen.append(mitgliedschaft.organization.name)
    personen = SessionPerson.objects.filter(tenant=tenant, is_active=True).select_related("account")
    alle = list(personen)
    einladungen = offene_einladungen(person.pk for person in alle)
    mehrfach = adressen_mehrfach(tenant)
    return Uebersicht(
        [
            Zeile(
                person=person,
                stand=stand(person, einladungen.get(person.pk), mehrfach),
                einladung=einladungen.get(person.pk),
                gremien=sorted(gremien.get(person.pk, []), key=str.casefold),
            )
            for person in sortiert(alle, "family_name", "given_name")
            if person.pk in gremien or person.account_id is not None or person.pk in einladungen
        ]
    )


# =============================================================================
# Einladung
# =============================================================================


def _stempel(einladung: SessionMandateInvitation) -> str:
    """Zeitpunkt des letzten Versands auf die Mikrosekunde: Erneutes Senden macht ältere Links ungültig."""
    return einladung.sent_at.astimezone(UTC).strftime("%Y%m%d%H%M%S%f")


def token(einladung: SessionMandateInvitation) -> str:
    """
    Signiertes Token für den Link (HMAC-SHA256 über ``SECRET_KEY``, wie beim Rückmeldelink zur Ladung): Kennung der
    Einladung und Zeitpunkt des Versands, dahinter die Signatur ohne Trennzeichen. Gespeichert wird davon nichts; der
    ``SECRET_KEY`` allein genügt nicht für einen Link, weil beide Angaben nur in der Datenbank stehen.
    """
    inhalt = f"{einladung.pk.hex}{_stempel(einladung)}"
    return inhalt + signing.Signer(salt=SALZ).signature(inhalt)


def _zum_token(roh: object, einladungen: QuerySet[SessionMandateInvitation]) -> SessionMandateInvitation | None:
    """Einladung zum Token aus ``einladungen``; ``None`` bei falscher Signatur, gelöschter oder erneuerter Einladung."""
    if not isinstance(roh, str) or len(roh) > MAX_TOKEN_LENGTH:
        return None
    try:
        inhalt = signing.Signer(salt=SALZ).unsign(f"{roh[:_INHALT_LAENGE]}:{roh[_INHALT_LAENGE:]}")
        einladung = einladungen.filter(pk=uuid.UUID(hex=inhalt[:_KENNUNG_LAENGE])).first()
    except (signing.BadSignature, ValueError):
        return None
    if einladung is None or not constant_time_compare(_stempel(einladung), inhalt[_KENNUNG_LAENGE:]):
        return None
    return einladung


def annahme_url(einladung: SessionMandateInvitation) -> str:
    """Link der Mail."""
    basis = str(getattr(django_settings, "SITE_URL", "https://mandari.de")).rstrip("/")
    return f"{basis}{reverse('session:mandate_accept', kwargs={'token': token(einladung)})}"


def hilfe_url() -> str:
    basis = str(getattr(django_settings, "SITE_URL", "https://mandari.de")).rstrip("/")
    return f"{basis}{reverse('session:mandate_help')}"


def ausstellen(
    person: SessionPerson, einladende: SessionUser, bisher: SessionMandateInvitation | None
) -> SessionMandateInvitation:
    """Einladung anlegen oder die offene erneuern: neuer Link, heutige Adresse, neue Frist, neue einladende Person."""
    jetzt = timezone.now()
    einladung = bisher or SessionMandateInvitation(tenant=person.tenant, person=person)
    einladung.email = _adresse(person.email)
    einladung.invited_by = einladende
    einladung.sent_at = jetzt
    einladung.expires_at = jetzt + timedelta(days=GUELTIG_TAGE)
    einladung.save()
    return einladung


def versenden(einladung: SessionMandateInvitation) -> bool:
    """Einladungsmail mit Anleitung für den zweiten Faktor; ``False`` bei Versandfehler (wird protokolliert)."""
    tenant = einladung.tenant
    try:
        return mail.send_template(
            kind="session.mandatskonto",
            subject=f"Ihr Konto für das Mandat: {tenant.name}",
            template_name=MAILVORLAGE,
            context={
                "tenant": tenant,
                "person": einladung.person,
                "invitation": einladung,
                "accept_url": annahme_url(einladung),
                "help_url": hilfe_url(),
            },
            to=[einladung.email],
            from_email=sender_for(tenant.name),
        )
    except Exception:
        # Ohne Adresse: Sie steht verschlüsselt an der Einladung
        logger.exception("Einladung zum Mandatskonto %s nicht versendet", einladung.pk)
        return False


def einladung_zum_token(roh: object, *, sperren: bool = False) -> SessionMandateInvitation | None:
    """
    Gültige Einladung zum Token oder ``None``. ``sperren`` (nur in einer Transaktion, für die Annahme): Person und
    Einladung unter Zeilensperre, in derselben Reihenfolge wie beim Einladen (erst die Person).
    """
    einladung = _zum_token(roh, SessionMandateInvitation.objects.select_related("tenant", "person", "invited_by__user"))
    if einladung is None or not einladung.tenant.is_active:
        return None
    if sperren:
        person = SessionPerson.objects.select_for_update(of=("self",)).filter(pk=einladung.person_id).first()
        aktuell = _zum_token(
            roh,
            SessionMandateInvitation.objects.select_related("tenant", "invited_by__user").select_for_update(
                of=("self",)
            ),
        )
        if person is None or aktuell is None or aktuell.pk != einladung.pk:
            # Inzwischen zurückgezogen oder mit neuem Link erneut gesendet
            return None
        aktuell.person = person
        einladung = aktuell
    return einladung if einladung_gilt(einladung) else None


def angenommen_von(roh: object, user: Any) -> SessionMandateInvitation | None:
    """Einladung, die dieses Konto angenommen hat und deren Verknüpfung noch besteht (Seite nach der Annahme)."""
    if not getattr(user, "is_authenticated", False):
        return None
    einladung = _zum_token(
        roh, SessionMandateInvitation.objects.select_related("tenant", "person").filter(accepted_by=user)
    )
    return einladung if einladung is not None and einladung.person.account_id == user.pk else None


# =============================================================================
# Zweiter Faktor
# =============================================================================


def zweiter_faktor_fehlt(user: Any, tenant: SessionTenant) -> bool:
    """
    Muss das Konto vor der Verknüpfung noch einen zweiten Faktor einrichten?

    Nicht, wo die Plattform ihn nicht durchsetzt (Entwicklung, gemeinsame Demo-Zugänge), und nicht für Konten des
    Anmeldedienstes dieses Mandanten, wenn er dessen Mehr-Faktor-Anmeldung anerkennt (Issue #95). Ob eine solche
    Anmeldung ihn wirklich belegt, prüft die Richtlinie bei jeder Anfrage.
    """
    from apps.accounts.services import TwoFactorService
    from apps.accounts.two_factor_policy import durchgesetzt
    from apps.session.models import SessionSsoKonto

    if not durchgesetzt(user) or TwoFactorService().is_2fa_enabled(user):
        return False
    return not SessionSsoKonto.objects.filter(
        user=user, tenant=tenant, tenant__anmeldedienst__enabled=True, tenant__anmeldedienst__mfa_from_idp=True
    ).exists()


def mandate(user: Any) -> Any:
    """Aktive Personen aktiver Mandanten, mit denen das Konto verknüpft ist."""
    return SessionPerson.objects.filter(account=user, is_active=True, tenant__is_active=True).select_related("tenant")
