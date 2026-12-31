# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Konten zum Anmeldedienst (Issue #95): finden, beim ersten Login anlegen oder verknüpfen, Rollen aus Gruppen.

Ablauf von :func:`anmelden` in einer Transaktion; scheitert ein Schritt, bleibt nichts zurück:

1. **Verknüpfung** (``SessionSsoKonto``: Mandant, Aussteller, Kennung) vorhanden: deren Konto, wenn es aktiv ist.
2. Sonst **erster Login**: Die E-Mail-Adresse muss eine Domain haben, die der Mandant erlaubt **und** der Betrieb
   bestätigt hat (:func:`domain_erlaubt`), und darf nicht als unbestätigt gemeldet sein. Gibt es noch kein Konto mit
   der Adresse, entsteht eines (wenn der Mandant es erlaubt), ohne Passwort; als bestätigt gilt die Adresse nur, wenn
   der Anmeldedienst ``email_verified`` mit ``true`` nennt. Ein **vorhandenes Konto wird nie verknüpft**: Sein Zugang
   hinge sonst an einem Identitätsdienst, den der Mandant steuert (Sicherheitsprüfung #95). Es meldet sich weiter mit
   Passwort und zweitem Faktor an.
3. **Rollen:** Rollen des Mandanten zu den genannten Gruppen, ohne passende Gruppe die Standardrolle. Rollen, die der
   Anmeldedienst beim letzten Mal vergeben hat und die jetzt nicht mehr passen, nimmt er weg; von Hand vergebene
   bleiben. Ohne Rolle gibt es keinen Zugang. Ein Zugang, den die Verwaltung in mandari deaktiviert hat, bleibt zu.

Jede Änderung an Rollen und jedes neu angelegte Konto steht im Prüfprotokoll des Mandanten.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Final

from django.db import transaction
from django.utils import timezone

from ..models import SessionAnmeldedienst, SessionRole, SessionSsoKonto, SessionUser
from . import Angaben, AnmeldeError

GESPERRT: Final = "Ihr Konto ist gesperrt. Bitte wenden Sie sich an die Verwaltung."
OHNE_EMAIL: Final = "Der Anmeldedienst nennt keine E-Mail-Adresse. Bitte die Einrichtung prüfen."
UNBESTAETIGT: Final = "Der Anmeldedienst nennt Ihre E-Mail-Adresse als nicht bestätigt."
DOMAIN: Final = "Mit dieser E-Mail-Adresse ist die Anmeldung über den Anmeldedienst hier nicht vorgesehen."
KEIN_KONTO: Final = "Für Sie gibt es hier noch keinen Zugang. Bitte wenden Sie sich an die Verwaltung."
KONTO_VORHANDEN: Final = (
    "Zu Ihrer E-Mail-Adresse gibt es schon ein Konto bei mandari. Bitte melden Sie sich wie bisher mit E-Mail-Adresse "
    "und Passwort an."
)
DEAKTIVIERT: Final = "Ihr Zugang zu diesem Mandanten ist deaktiviert. Bitte wenden Sie sich an die Verwaltung."
KEINE_ROLLE: Final = "Ihnen ist im Anmeldedienst keine Gruppe mit Zugang zu diesem Mandanten zugeordnet."


@dataclass
class Ergebnis:
    user: Any
    session_user: SessionUser
    #: Konto beim ersten Login angelegt
    neu: bool = False
    #: Der zweite Faktor gilt für diesen Mandanten als erfüllt (Einstellung und Nachweis des Anmeldedienstes)
    mfa: bool = False
    rollen: list[str] = field(default_factory=list)


def domains_aus(werte: Any) -> set[str]:
    return {str(domain).strip().lower().lstrip("@") for domain in (werte or []) if str(domain).strip()}


def wirksame_domains(dienst: SessionAnmeldedienst) -> set[str]:
    """Domains, die der Mandant erlaubt und der Betrieb bestätigt hat."""
    return domains_aus(dienst.allowed_domains) & domains_aus(dienst.confirmed_domains)


def domain_erlaubt(dienst: SessionAnmeldedienst, email: str) -> bool:
    return email.rpartition("@")[2].lower() in wirksame_domains(dienst)


def rollen_aus_gruppen(dienst: SessionAnmeldedienst, gruppen: tuple[str, ...]) -> list[SessionRole]:
    """Rollen des Mandanten zu den Gruppen (genauer Vergleich), sonst die Standardrolle."""
    genannt = set(gruppen)
    kennungen = {
        str(eintrag.get("rolle", ""))
        for eintrag in dienst.group_roles
        if isinstance(eintrag, dict) and str(eintrag.get("gruppe", "")) in genannt
    }
    rollen = list(SessionRole.objects.filter(tenant=dienst.tenant, is_active=True, pk__in=[k for k in kennungen if k]))
    standard = dienst.default_role
    if not rollen and standard is not None and standard.is_active and standard.tenant_id == dienst.tenant_id:
        rollen = [standard]
    return rollen


def anmelden(dienst: SessionAnmeldedienst, angaben: Angaben) -> Ergebnis:
    """Konto und Zugang zu den Angaben des Anmeldedienstes (siehe Moduldokumentation)."""
    from apps.accounts.models import User

    with transaction.atomic():
        konto = (
            SessionSsoKonto.objects.select_for_update()
            .select_related("user")
            .filter(tenant=dienst.tenant, issuer=angaben.issuer, subject=angaben.subject)
            .first()
        )
        neu = False
        if konto is not None:
            user = konto.user
            if not user.is_active:
                raise AnmeldeError(GESPERRT, protokoll="Konto gesperrt")
        else:
            email = User.objects.normalize_email(angaben.email).strip()
            if "@" not in email:
                raise AnmeldeError(OHNE_EMAIL, protokoll="ohne E-Mail-Adresse")
            if angaben.email_verified is False:
                raise AnmeldeError(UNBESTAETIGT, protokoll="E-Mail-Adresse unbestätigt")
            if not domain_erlaubt(dienst, email):
                raise AnmeldeError(DOMAIN, protokoll="Domain nicht erlaubt")
            # Gleiche Adresse, auch in anderer Schreibweise: über den Blind-Index der klein geschriebenen Adresse, die
            # Adresse selbst ist mit dem Personenschlüssel verschlüsselt (#1696); ``email__iexact`` fände nichts
            if User.objects.mit_email(email).exists():
                raise AnmeldeError(KONTO_VORHANDEN, protokoll="Konto mit dieser Adresse vorhanden")
            if not dienst.create_accounts:
                raise AnmeldeError(KEIN_KONTO, protokoll="Konten anlegen ausgeschaltet")
            user = User.objects.create_user(  # type: ignore[no-untyped-call]
                email,
                None,
                first_name=angaben.vorname,
                last_name=angaben.nachname,
                email_verified=angaben.email_verified is True,
            )
            neu = True
            konto = SessionSsoKonto.objects.create(
                tenant=dienst.tenant, issuer=angaben.issuer, subject=angaben.subject, user=user
            )
        session_user, rollen = _zugang(dienst, konto, angaben, neu_angelegt=neu)
        konto.last_login_at = timezone.now()
        konto.save(update_fields=["roles", "last_login_at"])
    return Ergebnis(
        user=user,
        session_user=session_user,
        neu=neu,
        mfa=bool(dienst.mfa_from_idp and angaben.mfa),
        rollen=[rolle.name for rolle in rollen],
    )


def _zugang(
    dienst: SessionAnmeldedienst, konto: SessionSsoKonto, angaben: Angaben, *, neu_angelegt: bool
) -> tuple[SessionUser, list[SessionRole]]:
    """Zugang im Mandanten und Rollen nach den Gruppen; ohne Rolle oder bei deaktiviertem Zugang ``AnmeldeError``."""
    from .. import audit

    vom_dienst = rollen_aus_gruppen(dienst, angaben.gruppen)
    session_user, angelegt = SessionUser.objects.get_or_create(user=konto.user, tenant=dienst.tenant)
    if not angelegt and not session_user.is_active:
        raise AnmeldeError(DEAKTIVIERT, protokoll="Zugang deaktiviert")
    vorher = set(session_user.roles.all())
    bisher_vom_dienst = {str(kennung) for kennung in konto.roles}
    behalten = {rolle for rolle in vorher if str(rolle.pk) not in bisher_vom_dienst}
    nachher = behalten | set(vom_dienst)
    if not nachher:
        raise AnmeldeError(KEINE_ROLLE, protokoll="keine Rolle aus den Gruppen")
    if nachher != vorher:
        session_user.roles.set(nachher)
    konto.roles = sorted(str(rolle.pk) for rolle in vom_dienst)
    if angelegt:
        audit.log_event(
            "create",
            session_user,
            tenant=dienst.tenant,
            user=session_user,
            changes={"durch": "Anmeldedienst", "konto_neu": neu_angelegt, "rollen": sorted(r.name for r in nachher)},
        )
    elif nachher != vorher:
        audit.log_event(
            "update",
            session_user,
            tenant=dienst.tenant,
            user=session_user,
            changes={
                "durch": "Anmeldedienst",
                "rollen": {"vorher": sorted(r.name for r in vorher), "nachher": sorted(r.name for r in nachher)},
            },
        )
    return session_user, sorted(nachher, key=lambda rolle: rolle.name)
