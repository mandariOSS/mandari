# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Konten zum Anmeldedienst (Issue #95): finden, beim ersten Login anlegen oder verknüpfen, Rollen aus Gruppen.

Ablauf von :func:`anmelden` in einer Transaktion; scheitert ein Schritt, bleibt nichts zurück:

1. **Verknüpfung** (``SessionSsoKonto``: Mandant, Aussteller, Kennung) vorhanden: deren Konto, wenn es aktiv ist.
2. Sonst **erster Login**: Die E-Mail-Adresse muss eine erlaubte Domain haben und darf nicht als unbestätigt
   gemeldet sein (``email_verified`` falsch). Gibt es noch kein Konto mit der Adresse, entsteht eines (wenn der Mandant
   es erlaubt), ohne Passwort. Gibt es eines, wird es nur verknüpft, wenn es nirgends sonst Zugang hat
   (:func:`verknuepfbar`); dann verliert es sein Passwort, und seine übrigen Sitzungen enden (die Ansicht).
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
    "Zu Ihrer E-Mail-Adresse gibt es schon ein Konto mit weiteren Zugängen oder Verwaltungsrechten. Es lässt sich "
    "nicht automatisch mit dem Anmeldedienst verbinden; bitte melden Sie sich wie bisher an oder wenden Sie sich an "
    "die Verwaltung."
)
DEAKTIVIERT: Final = "Ihr Zugang zu diesem Mandanten ist deaktiviert. Bitte wenden Sie sich an die Verwaltung."
KEINE_ROLLE: Final = "Ihnen ist im Anmeldedienst keine Gruppe mit Zugang zu diesem Mandanten zugeordnet."

#: Rechte einer Rolle, mit denen ein vorhandenes Konto nie automatisch verknüpft wird (Notzugang der Verwaltung)
VERWALTUNG: Final = (
    "is_admin",
    "can_manage_users",
    "can_manage_settings",
    "can_view_audit_log",
    "can_export_audit_log",
)


@dataclass
class Ergebnis:
    user: Any
    session_user: SessionUser
    #: Konto beim ersten Login angelegt
    neu: bool = False
    #: Vorhandenes Konto erstmals verknüpft (Passwort und übrige Sitzungen enden)
    verknuepft: bool = False
    #: Der zweite Faktor gilt für diesen Mandanten als erfüllt (Einstellung und Nachweis des Anmeldedienstes)
    mfa: bool = False
    rollen: list[str] = field(default_factory=list)


def domain_erlaubt(dienst: SessionAnmeldedienst, email: str) -> bool:
    domains = {str(domain).strip().lower().lstrip("@") for domain in dienst.allowed_domains if str(domain).strip()}
    return bool(domains) and email.rpartition("@")[2].lower() in domains


def rollen_aus_gruppen(dienst: SessionAnmeldedienst, gruppen: tuple[str, ...]) -> list[SessionRole]:
    """Rollen des Mandanten zu den Gruppen (genauer Vergleich), sonst die Standardrolle."""
    genannt = set(gruppen)
    kennungen = {
        str(eintrag.get("rolle", ""))
        for eintrag in dienst.group_roles
        if isinstance(eintrag, dict) and str(eintrag.get("gruppe", "")) in genannt
    }
    rollen = list(SessionRole.objects.filter(tenant=dienst.tenant, pk__in=[k for k in kennungen if k]))
    standard = dienst.default_role
    if not rollen and standard is not None and standard.tenant_id == dienst.tenant_id:
        rollen = [standard]
    return rollen


def verknuepfbar(user: Any, dienst: SessionAnmeldedienst) -> bool:
    """
    Darf ein vorhandenes Konto beim ersten Login automatisch verknüpft werden? Nur, wenn ein fremder Anmeldedienst
    darüber nichts außerhalb dieses Mandanten erreicht: aktiv, keine Plattform-Administration, kein Zugang zu einem
    anderen Mandanten, einer Leitstelle oder einem anderen Modul, keine andere Verknüpfung und keine Verwaltungsrolle
    hier (die behält ihre Anmeldung mit Passwort).
    """
    from apps.accounts import anbindungen

    from ..models import SessionTenantGroupMembership

    if not user.is_active or user.is_staff or user.is_superuser:
        return False
    if SessionUser.objects.filter(user=user).exclude(tenant=dienst.tenant).exists():
        return False
    if SessionTenantGroupMembership.objects.filter(user=user).exists():
        return False
    if SessionSsoKonto.objects.filter(user=user).exists():
        return False
    # Work (Organisationen, auch Gastzugänge und deaktivierte Mitgliedschaften) meldet keine Anbindung an
    from apps.tenants.models import Membership

    if Membership.objects.filter(user=user).exists():
        return False
    if any(a.zugang(user) for a in anbindungen.angemeldet() if a.name != "session" and a.zugang is not None):
        return False
    hier = SessionUser.objects.filter(user=user, tenant=dienst.tenant).first()
    if hier is None:
        return True
    return not any(getattr(rolle, recht, False) for rolle in hier.roles.all() for recht in VERWALTUNG)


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
        neu = verknuepft = False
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
            vorhanden = User.objects.filter(email__iexact=email).first()
            if vorhanden is not None:
                if not verknuepfbar(vorhanden, dienst):
                    raise AnmeldeError(KONTO_VORHANDEN, protokoll="vorhandenes Konto nicht verknüpfbar")
                user, verknuepft = vorhanden, True
            else:
                if not dienst.create_accounts:
                    raise AnmeldeError(KEIN_KONTO, protokoll="Konten anlegen ausgeschaltet")
                user = User.objects.create_user(  # type: ignore[no-untyped-call]
                    email, None, first_name=angaben.vorname, last_name=angaben.nachname, email_verified=True
                )
                neu = True
            konto = SessionSsoKonto.objects.create(
                tenant=dienst.tenant, issuer=angaben.issuer, subject=angaben.subject, user=user
            )
        session_user, rollen = _zugang(dienst, konto, angaben, neu_angelegt=neu)
        konto.last_login_at = timezone.now()
        konto.save(update_fields=["roles", "last_login_at"])
        if verknuepft:
            # Ab jetzt nur noch über den Anmeldedienst: Wer dort gesperrt wird, kommt nicht mehr hinein
            user.set_unusable_password()
            user.save(update_fields=["password"])
    return Ergebnis(
        user=user,
        session_user=session_user,
        neu=neu,
        verknuepft=verknuepft,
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
