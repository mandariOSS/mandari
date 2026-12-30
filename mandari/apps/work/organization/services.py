# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Schreibende Anwendungsfälle für Organisation, Mitglieder, Team und Profil (Issue #160).

Views parsen die Anfrage, prüfen Berechtigungen und rufen hier hinein. Fachliche
Fehler werden als ``ServiceError`` gemeldet (mit Meldungsstufe für ``django.contrib.messages``);
Erfolgsfälle liefern die Meldung oder das geänderte Objekt zurück. Pfade mit
mehreren Schreibzugriffen laufen in ``transaction.atomic``. E-Mail-Versand läuft
über ``apps.common.email`` (``fail_silently``), Benachrichtigungen über den
NotificationHub.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from typing import TYPE_CHECKING, Any, cast

from django.conf import settings as django_settings
from django.contrib.messages import constants as message_levels
from django.core.exceptions import ValidationError
from django.core.validators import EmailValidator, URLValidator
from django.db import transaction
from django.db.models import Q
from django.urls import reverse
from django.utils import timezone

from apps.accounts.adoption import can_adopt_by_email
from apps.accounts.einstellungen import einstellungen_aendern
from apps.accounts.models import EmailVerificationToken, User
from apps.common.uploads import IMAGES, validate_upload
from apps.tenants import demo, schreiben
from apps.tenants.models import (
    AdministrationContact,
    CouncilParty,
    Membership,
    Organization,
    Permission,
    Role,
    UserInvitation,
)
from apps.work.durchlauf import SCHALTER as DURCHLAUF_SCHALTER

from . import audit, emails, selectors
from . import ereignisse as mitglieder_ereignisse
from .models import DATA_EXPORT_FAILED_MESSAGE, DATA_EXPORT_STALE_AFTER, DataExport, MemberAbsence, MemberChangeRequest

if TYPE_CHECKING:
    from collections.abc import Callable, Iterable, Mapping

    from django.core.files.uploadedfile import UploadedFile

    from apps.work.faction.models import FactionMeetingSchedule, FactionMeetingType
    from apps.work.notifications.models import NotificationPreference

logger = logging.getLogger(__name__)

HEX_COLOR_RE = re.compile(r"^#[0-9a-fA-F]{6}$")
MAX_IMAGE_BYTES = 5 * 1024 * 1024


def _pruefe_bild(datei: UploadedFile[Any], bezeichnung: str) -> None:
    """Bilder, die später eingebettet angezeigt werden: gemeinsame Regel aus apps.common.uploads (#260)."""
    try:
        validate_upload(datei, allowed=IMAGES, max_bytes=MAX_IMAGE_BYTES, bezeichnung=bezeichnung)
    except ValidationError as exc:
        raise ServiceError(" ".join(exc.messages)) from exc


GUEST_SHARE_LEVELS = [("view", "Lesen"), ("comment", "Kommentieren"), ("edit", "Bearbeiten")]
INVITATION_VALID_DAYS = 7


class ServiceError(Exception):
    """Fachlicher Fehler mit Meldung für die Oberfläche (``level`` wie ``messages.ERROR``)."""

    def __init__(self, message: str, level: int = message_levels.ERROR) -> None:
        super().__init__(message)
        self.level = level


def _member_slot_free(organization: Organization, *, count_pending: bool = False) -> tuple[bool, int]:
    """
    Ist unter ``member_limit`` noch ein Platz frei? Liefert zusätzlich die Zahl offener Einladungen.

    Nur innerhalb einer Transaktion aufrufen: Bei gesetztem Limit wird die Organisationszeile vor dem
    Zählen gesperrt, damit gleichzeitige Beitritte das Limit nicht gemeinsam überschreiten. Ohne Limit
    weder Sperre noch Abfrage.
    """
    if organization.member_limit is None:
        return True, 0
    list(Organization.objects.select_for_update().filter(pk=organization.pk).values_list("pk", flat=True))
    pending = selectors.pending_invitations(organization).count() if count_pending else 0
    return organization.has_free_member_slot(reserved=pending), pending


def _ensure_free_member_slot(organization: Organization, *, count_pending: bool = False) -> None:
    """
    Mitglieder-Limit (``member_limit``, leer = unbegrenzt) durchsetzen wie das Gast-Limit (Issue #1132).

    Neue reguläre Mitglieder, Reaktivierungen und Freischaltungen gibt es nur unterhalb des Limits; mit
    ``count_pending`` belegen auch offene Einladungen einen Platz. Bestehende Mitglieder bleiben immer.
    Nur innerhalb einer Transaktion aufrufen (Sperre, siehe :func:`_member_slot_free`).
    """
    free, pending = _member_slot_free(organization, count_pending=count_pending)
    if free:
        return
    if pending:
        raise ServiceError(
            f"Mitglieder-Limit erreicht ({organization.member_limit}): {organization.get_active_member_count()} "
            f"aktive Mitglieder und {pending} offene Einladungen. Ziehen Sie eine offene Einladung zurück, "
            "deaktivieren Sie ein Mitglied oder erhöhen Sie das Limit im Kundenportal."
        )
    raise ServiceError(
        f"Mitglieder-Limit erreicht ({organization.member_limit}). Bestehende Mitglieder bleiben erhalten; "
        "für weitere Mitglieder deaktivieren Sie ein Mitglied oder erhöhen Sie das Limit im Kundenportal."
    )


def _hub() -> Any:
    """NotificationHub spät importieren (Zyklus work.notifications) und untypisiert durchreichen."""
    from apps.work.notifications.services import NotificationHub

    return NotificationHub


def _notification_types() -> Any:
    from apps.work.notifications.models import NotificationType

    return NotificationType


def display_name(user: User) -> str:
    """Anzeigename für Meldungen: voller Name, ersatzweise E-Mail."""
    return user.get_full_name() or user.email


def _site_url(default: str = "") -> str:
    return str(getattr(django_settings, "SITE_URL", default)).rstrip("/")


def _guest_slot_free(organization: Organization) -> bool:
    """
    Ist unter ``guest_limit`` noch ein Gast-Platz frei?

    Nur innerhalb einer Transaktion aufrufen: Wie beim Mitglieder-Limit wird die Organisationszeile vor dem Zählen
    gesperrt, damit gleichzeitige Einladungen und Reaktivierungen das Limit nicht gemeinsam überschreiten. Die Sperre
    lässt Einfügungen mit Fremdschlüssel auf die Organisation zu (``no_key``); nur die Limitprüfungen warten
    aufeinander. Das Limit selbst kommt aus der Sperrabfrage: Das übergebene Objekt stammt vom Beginn der Anfrage
    und kennt eine inzwischen geänderte Grenze nicht.
    """
    gesperrt = Organization.objects.select_for_update(no_key=True).filter(pk=organization.pk)
    for limit in gesperrt.values_list("guest_limit", flat=True):
        organization.guest_limit = limit
    return organization.has_free_guest_slot()


def _save_organization(organization: Organization, *, update_fields: list[str]) -> None:
    """
    Nur die genannten Spalten der Organisation schreiben (``Organization.save`` ist im Modell untypisiert
    überschrieben).

    Die Instanz stammt vom Beginn der Anfrage. Ein vollständiges Speichern schriebe alle Spalten aus diesem Stand
    zurück, auch solche, die inzwischen ein anderer Weg geändert hat (Vertragsstatus, Limits, Zwei-Faktor-Pflicht).
    """
    schreiben.organisation_speichern(organization, felder=update_fields)


# ---------------------------------------------------------------------------
# Rechte-Invariante: Niemand vergibt mehr Rechte, als er selbst hat
# ---------------------------------------------------------------------------
#
# Gilt für alle Wege, auf denen Rollen oder Rechte entstehen: Einladung (auch beim Annehmen),
# Standardrolle der Selbstregistrierung, Rollenverwaltung, Rollenvergabe, Reaktivierung und
# Änderungsanträge. Administrator-Rollen vergeben, entziehen und bearbeiten nur Administratoren.

ADMIN_ONLY_MESSAGE = "Nur Administratoren können die Administrator-Rolle vergeben oder entziehen."


def _is_admin(membership: Membership | None) -> bool:
    return membership is not None and bool(selectors.permission_checker(membership).is_admin())


def _role_codes(role: Role) -> set[str]:
    """Rechte einer Rolle; eine Administrator-Rolle umfasst alle außer dem Stimmrecht (Issue #1166)."""
    if role.is_admin:
        from apps.common.permissions import ADMIN_RECHTE

        return set(ADMIN_RECHTE)
    return selectors.role_permission_codes(role)


def _exceeds_own_rights(actor: Membership, codes: set[str]) -> bool:
    return any(not actor.has_permission(code) for code in codes)


def _grant_problem(actor: Membership | None, roles: list[Role], *, bestand: set[Any] | None = None) -> str | None:
    """
    Grund, warum ``actor`` diese Rollen nicht vergeben darf – oder ``None``.

    Rollen in ``bestand`` (IDs) hat die Person schon; sie gelten nicht als neu vergeben.
    """
    if _is_admin(actor):
        return None
    for role in roles:
        if bestand and role.id in bestand:
            continue
        if role.is_admin:
            return ADMIN_ONLY_MESSAGE
        if actor is None or _exceeds_own_rights(actor, _role_codes(role)):
            return (
                f"Die Rolle „{role.name}“ umfasst Rechte, die Sie selbst nicht haben. "
                "Nur Administratoren können sie vergeben."
            )
    return None


def grantable_roles(actor: Membership, roles: Any) -> list[Role]:
    """Rollen, die ``actor`` vergeben darf (Auswahl im Einladungsformular)."""
    return [role for role in roles if _grant_problem(actor, [role]) is None]


def _ensure_may_restore(actor: Membership | None, member: Membership) -> None:
    """Reaktivieren gibt die bisherigen Rechte zurück – nur im Rahmen der eigenen Rechte."""
    if _is_admin(actor):
        return
    if _grant_problem(actor, list(member.roles.all())) is not None or (
        actor is not None
        and _exceeds_own_rights(actor, set(member.individual_permissions.values_list("codename", flat=True)))
    ):
        raise ServiceError("Mitglieder mit weitergehenden Rechten können nur Administratoren reaktivieren.")


def _has_admin_role(member: Membership) -> bool:
    return member.roles.filter(is_admin=True).exists()


def _other_admins_exist(
    organization: Organization, *, member: Membership | None = None, role: Role | None = None
) -> bool:
    """Gibt es außer ``member`` (bzw. ohne die Admin-Eigenschaft von ``role``) noch aktive Administratoren?"""
    admin_roles = Role.objects.filter(organization=organization, is_admin=True)
    if role is not None:
        admin_roles = admin_roles.exclude(id=role.id)
    admins = Membership.objects.filter(organization=organization, is_active=True, is_guest=False, roles__in=admin_roles)
    if member is not None:
        admins = admins.exclude(id=member.id)
    return admins.exists()


def _active_membership(organization: Organization, user: User | None) -> Membership | None:
    membership = selectors.find_membership(organization, user) if user is not None else None
    if membership is None or not membership.is_active or membership.is_guest:
        return None
    return membership


# ---------------------------------------------------------------------------
# Einladungen
# ---------------------------------------------------------------------------


def send_invitation_email(organization: Organization, invitation: UserInvitation) -> bool:
    """
    Einladungs-Mail mit Annahme-Link über mandari; die Einladung bleibt auch ohne Mail.

    Mit dem Link legt die eingeladene Person ihr Passwort fest, und ihre Adresse gilt danach als
    bestätigt (``RegisterView``). Er läuft deshalb nie über das eigene SMTP der Organisation;
    Antworten erreichen weiterhin deren Kontaktadresse.
    """
    accept_url = emails.absolute_url(reverse("work:accept_invitation", kwargs={"token": invitation.token_for_link()}))
    success = emails.send_organization_mail(
        organization,
        template="invitation.html",
        subject=f"Einladung zu {organization.name}",
        to=invitation.email,
        context={
            "invitation": invitation,
            "inviter_name": display_name(invitation.invited_by) if invitation.invited_by else "",
            "accept_url": accept_url,
        },
        # Links zum Setzen eines Passworts oder Bestätigen einer Adresse laufen nie über fremde Mailserver
        via_organization=False,
    )
    if not success:
        logger.error("Einladungs-Mail der Organisation %s konnte nicht versendet werden", organization.slug)
    return success


def invite_message(email: str, kind: str, mail_sent: bool) -> str:
    """Erfolgsmeldung von „Mitglied einladen“ für das Ergebnis (:class:`InviteResult`)."""
    if kind == "eingeladen":
        return f"Einladung an {email} wurde versendet."
    if mail_sent:
        return f"{email} wurde {kind} und per E-Mail informiert."
    return f"{email} wurde {kind}, die E-Mail konnte aber nicht versendet werden."


@dataclass(frozen=True)
class InviteResult:
    """Ausgang von „Mitglied einladen“: neue Einladung oder wieder aktive Mitgliedschaft, mit der Meldung."""

    #: ``eingeladen``, ``reaktiviert`` oder ``freigeschaltet``
    kind: str
    #: die neue Einladung bzw. die wieder aktive Mitgliedschaft
    target: Any
    #: ob die Mail an die Person rausging
    mail_sent: bool
    message: str


@transaction.atomic
def invite_member(organization: Organization, inviter: User, email: str, role_ids: list[str], message: str) -> str:
    """
    Mitglied einladen: bestehende inaktive Mitgliedschaft reaktivieren, sonst Einladung anlegen und mailen.

    Wirft ``ServiceError`` (Warnung) bei bereits aktivem Mitglied oder offener Einladung.
    Rollen und Reaktivierungen nur im Rahmen der eigenen Rechte (Administrator-Rolle nur
    durch Administratoren). Liefert die Erfolgsmeldung (Einzelheiten: :func:`invite_member_result`).
    """
    return invite_member_result(organization, inviter, email, role_ids, message).message


@transaction.atomic
def invite_member_result(
    organization: Organization, inviter: User, email: str, role_ids: list[str], message: str
) -> InviteResult:
    """:func:`invite_member` mit Ergebnis: was geschah, woran, ob die Mail rausging und die Meldung."""
    actor = _active_membership(organization, inviter)
    existing_user = selectors.find_user_by_email(email)
    if existing_user:
        existing_membership = selectors.find_membership(organization, existing_user)
        if existing_membership:
            if existing_membership.is_active:
                raise ServiceError(f"{email} ist bereits Mitglied dieser Organisation.", message_levels.WARNING)
            variant = _access_variant(existing_membership)
            _restore_membership(organization, existing_membership, actor)
            gemeldet = _beitritt_melden(existing_membership, variant, actor)
            erledigt = "freigeschaltet" if variant == "approved" else "reaktiviert"
            sent = _announce_access(existing_membership, variant, actor, beitritt_gemeldet=gemeldet)
            return InviteResult(erledigt, existing_membership, sent, invite_message(email, erledigt, sent))

    if selectors.find_pending_invitation(organization, email):
        raise ServiceError(f"Eine Einladung für {email} ist bereits ausstehend.", message_levels.WARNING)
    _ensure_free_member_slot(organization, count_pending=True)

    roles = selectors.roles_by_ids(organization, role_ids) if role_ids else None
    problem = _grant_problem(actor, list(roles)) if roles is not None else None
    if problem is not None:
        raise ServiceError(problem)
    try:
        invitation = UserInvitation.create_for_organization(
            organization=organization,
            email=email,
            invited_by=inviter,
            roles=roles,
            message=message,
            valid_days=INVITATION_VALID_DAYS,
        )
        sent = send_invitation_email(organization, invitation)
    except Exception as exc:  # noqa: BLE001 — Fehler verständlich anzeigen, Details nur ins Protokoll
        logger.exception("Einladung für Organisation %s konnte nicht erstellt werden", organization.slug)
        raise ServiceError("Die Einladung konnte nicht erstellt werden. Bitte später erneut versuchen.") from exc
    return InviteResult("eingeladen", invitation, sent, invite_message(email, "eingeladen", sent))


def resend_invitation(organization: Organization, invitation: UserInvitation) -> None:
    """
    Ablauf um sieben Tage verlängern und Einladung mit neuem Link erneut mailen.

    Gespeichert ist nur der Hash des bisherigen Tokens; der Link der ersten Mail wird damit ungültig.
    Eine abgelaufene Einladung belegt danach wieder einen Platz und unterliegt deshalb dem Mitglieder-Limit.
    """
    with transaction.atomic():
        if invitation.expires_at <= timezone.now():
            _ensure_free_member_slot(organization, count_pending=True)
        invitation.expires_at = timezone.now() + timedelta(days=INVITATION_VALID_DAYS)
        invitation.issue_token()
        invitation.save()
    send_invitation_email(organization, invitation)


def cancel_invitation(invitation: UserInvitation) -> str:
    """Offene Einladung löschen; liefert die betroffene E-Mail-Adresse."""
    email = str(invitation.email)  # verschlüsseltes Feld, im Typ Any
    invitation.delete()
    return email


def _invitation_roles(invitation: UserInvitation) -> list[Role]:
    """
    Rollen, die eine Einladung beim Annehmen verleiht – geprüft gegen die einladende Person.

    So verleihen auch Einladungen, die vor der Rechte-Invariante entstanden sind, nichts über
    deren Rahmen hinaus. Einladungen der Plattform-Einrichtung (Superuser, Provisionierung)
    bleiben unverändert; ohne einladendes Mitglied entfällt die Administrator-Rolle.
    """
    roles = list(invitation.roles.all())
    inviter = invitation.invited_by
    if inviter is not None and inviter.is_superuser:
        return roles
    actor = _active_membership(invitation.organization, inviter)
    if actor is None:
        return [role for role in roles if not role.is_admin]
    return grantable_roles(actor, roles)


#: Meldung, wenn das Konto beim Annehmen schon Mitglied ist (die Seite zeigt sie als Hinweis)
ALREADY_MEMBER_MESSAGE = "Sie sind bereits Mitglied dieser Organisation."


@transaction.atomic
def accept_invitation(invitation: UserInvitation, user: User) -> str:
    """
    Einladung annehmen: Mitgliedschaft anlegen, Rollen übernehmen, ggf. Eigentümer setzen,
    Einladung als angenommen markieren. Liefert die Meldung.

    Nur das Konto mit der eingeladenen Adresse kann annehmen; eine deaktivierte Mitgliedschaft
    wird dabei nicht wieder aktiv (Reaktivieren bleibt der Mitgliederverwaltung vorbehalten).
    """
    organization = invitation.organization
    if (user.email or "").strip().lower() != (invitation.email or "").strip().lower():
        raise ServiceError(
            "Diese Einladung gilt für eine andere E-Mail-Adresse. Bitte melden Sie sich mit dem eingeladenen Konto an."
        )
    existing = selectors.find_membership(organization, user)
    if existing:
        if existing.is_active:
            message = ALREADY_MEMBER_MESSAGE
        else:
            raise ServiceError(
                "Ihr Zugang zu dieser Organisation ist deaktiviert. Bitte wenden Sie sich an ihre Verwaltung."
            )
    else:
        if not _member_slot_free(organization)[0]:
            # Die Einladung bleibt offen und lässt sich annehmen, sobald wieder ein Platz frei ist
            raise ServiceError(
                f"{organization.name} hat das Mitglieder-Limit erreicht. Ihre Einladung bleibt gültig; "
                "bitte wenden Sie sich an die Verwaltung der Organisation."
            )
        membership = schreiben.mitgliedschaft_anlegen(
            organization, user, invited_by=invitation.invited_by, invitation_accepted_at=timezone.now()
        )
        roles = _invitation_roles(invitation)
        if roles:
            membership.roles.set(roles)
            inviter = invitation.invited_by
            audit.log_member_roles(
                membership,
                [],
                audit.role_names(roles),
                actor=membership,
                reason="Einladung angenommen" + (f" (eingeladen von {display_name(inviter)})" if inviter else ""),
            )
        if not organization.owner_id:
            # Nur die Eigentümerspalte und nur, solange sie in der Datenbank leer ist: Die Organisation wurde mit
            # der Einladung geladen, ihr übriger Stand kann überholt sein
            schreiben.eigentuemer_setzen_wenn_leer(organization, user)
        message = f"Willkommen bei {organization.name}!"

    # Demo-Organisation (Issue #1406): Die Laufzeit beginnt mit der ersten angenommenen Einladung, auch wenn das
    # Konto schon Mitglied ist (etwa als Gast); eine laufende Demo bleibt unverändert
    demo.laufzeit_starten(organization)
    invitation.accepted_at = timezone.now()
    invitation.accepted_by = user
    invitation.save()
    return message


# ---------------------------------------------------------------------------
# Gäste
# ---------------------------------------------------------------------------


@dataclass
class GuestInviteResult:
    """Ergebnis einer Gast-Einladung für die Erfolgsmeldung."""

    email: str
    shared_documents: int
    shared_folders: int

    @property
    def message(self) -> str:
        text = f"Gastzugang für {self.email} wurde eingerichtet."
        if self.shared_documents:
            text += f" {self.shared_documents} Dokument(e) freigegeben."
        if self.shared_folders:
            text += f" {self.shared_folders} Ordner freigegeben."
        return text


def send_guest_access_email(
    organization: Organization,
    user: User,
    inviter: User,
    *,
    note: str = "",
    user_created: bool = False,
    shared_docs: Any = (),
    shared_folders: Any = (),
    share_level: str = "view",
) -> bool:
    """
    Gast-Mail: Passwort-Setz-Link (bestehender Reset-Mechanismus) bzw. Direktlink
    zu den freigegebenen Dokumenten — auch zum erneuten Versand (Issue #75).
    """
    from django.contrib.auth.tokens import default_token_generator
    from django.utils.encoding import force_bytes
    from django.utils.http import urlsafe_base64_encode

    sets_password = user_created or not user.has_usable_password()
    if sets_password:
        uidb64 = urlsafe_base64_encode(force_bytes(user.pk))
        token = default_token_generator.make_token(user)
        target_path = reverse("accounts:password_reset_confirm", kwargs={"uidb64": uidb64, "token": token})
        action_hint = "Über den folgenden Link legen Sie Ihr Passwort fest und aktivieren Ihren Zugang."
        action_label = "Passwort festlegen"
    else:
        target_path = reverse("work:guest_documents", kwargs={"org_slug": organization.slug})
        action_hint = "Ihre freigegebenen Dokumente finden Sie hier."
        action_label = "Freigegebene Dokumente öffnen"

    success = emails.send_organization_mail(
        organization,
        template="guest_access.html",
        subject=f"Gastzugang für {organization.name}",
        to=user.email,
        context={
            "inviter_name": display_name(inviter),
            "note": note,
            "shared_docs": list(shared_docs),
            "shared_folders": list(shared_folders),
            "level_label": dict(GUEST_SHARE_LEVELS).get(share_level, share_level),
            "action_hint": action_hint,
            "action_label": action_label,
            "target_url": emails.absolute_url(target_path),
        },
        # Links zum Setzen eines Passworts laufen nie über fremde Mailserver
        via_organization=not sets_password,
    )
    if not success:
        logger.error("Gastzugangs-Mail der Organisation %s konnte nicht versendet werden", organization.slug)
    return success


def _grantable_guest_level(motion: Any, inviter: Membership, wanted: str) -> str:
    """
    Freigabestufe, die ``inviter`` einem Gast an diesem Dokument geben darf.

    Mit Freigaberecht (``Motion.can_share``) die gewünschte Stufe. Ohne Freigaberecht lädt eine Gasteinladung nur
    zum Mitlesen organisationsweiter Dokumente ein: höchstens die eigene Stufe der einladenden Person, damit ein
    Gast an einem fremden Dokument nie mehr darf als sie selbst.
    """
    if motion.can_share(inviter):
        return wanted
    order = [level for level, _label in GUEST_SHARE_LEVELS]
    own = motion.access_level(inviter, status_lock=False)
    cap = "edit" if own == "admin" else own if own in order else "view"
    return min(wanted, cap, key=order.index)


@transaction.atomic
def _create_guest_access(
    organization: Organization,
    inviter: Membership,
    *,
    email: str,
    note: str,
    share_level: str,
    document_ids: list[str],
    folder_ids: list[str],
    allow_download: bool,
) -> tuple[User, bool, list[Any], list[Any]]:
    """
    Schreibender Teil von :func:`invite_guest`: Gast-Limit prüfen, Konto, Mitgliedschaft und Freigaben anlegen.

    Liefert das Konto, ob es neu angelegt wurde, und die freigegebenen Dokumente und Ordner für die Zugangs-Mail.
    """
    from apps.work.motions.models import FolderGuestShare, MotionShare

    if not _guest_slot_free(organization):
        raise ServiceError(f"Gast-Limit erreicht ({organization.guest_limit}). Erweiterung als Addon im Kundenportal.")

    inviter_user = inviter.user
    user = selectors.find_user_by_email(email)
    user_created = False
    if user is None:
        # Neuer Account ohne Passwort — Passwort-Setz-Mail folgt
        user = cast(Any, User.objects).create_user(email=email, password=None)
        user_created = True
    else:
        existing = selectors.find_membership(organization, user)
        if existing:
            if existing.is_active:
                raise ServiceError(f"{email} ist bereits Mitglied dieser Organisation.", message_levels.WARNING)
            raise ServiceError(
                f"{email} hat bereits eine deaktivierte Mitgliedschaft. Reaktivieren Sie diese in der Mitgliederliste.",
                message_levels.WARNING,
            )
        if user.has_usable_password() and not can_adopt_by_email(user):
            # Konto aus einer nie bestätigten Selbstregistrierung: Das gesetzte Passwort stammt nicht
            # nachweislich von der Inhaberin des Postfachs. Es verliert seine Gültigkeit (bestehende
            # Sitzungen enden damit); der Zugang entsteht über den Passwort-Link der Gast-Mail.
            user.set_unusable_password()
            user.save(update_fields=["password"])

    guest_membership = schreiben.mitgliedschaft_anlegen(organization, user, is_guest=True, invited_by=inviter_user)
    hub = _hub()

    shared_docs = []
    if document_ids:
        for motion in selectors.shareable_documents(organization, inviter).filter(id__in=document_ids):
            share, _created = MotionShare.objects.get_or_create(
                motion=motion,
                scope="user",
                user=user,
                defaults={
                    "level": _grantable_guest_level(motion, inviter, share_level),
                    "created_by": inviter_user,
                    "message": note,
                    "allow_download": allow_download,
                },
            )
            shared_docs.append(motion)
            # In-App-Hinweis; die E-Mail bündelt alle Freigaben (keine Mail-Flut)
            hub.notify_document_shared(motion, guest_membership, share.level, inviter, send_email=False)

    shared_folders = []
    if folder_ids:
        shareable = {str(folder.id): folder for folder, _depth in selectors.shareable_folders(organization, inviter)}
        for folder_id in folder_ids:
            folder = shareable.get(str(folder_id))
            if folder is None:
                continue
            FolderGuestShare.objects.update_or_create(
                folder=folder,
                user=user,
                defaults={"level": share_level, "created_by": inviter_user, "allow_download": allow_download},
            )
            shared_folders.append(folder)
            hub.notify_folder_shared(folder, guest_membership, share_level, inviter, send_email=False)

    return user, user_created, shared_docs, shared_folders


def invite_guest(
    organization: Organization,
    inviter: Membership,
    *,
    email: str,
    note: str,
    share_level: str,
    document_ids: list[str],
    folder_ids: list[str],
    allow_download: bool = True,
) -> GuestInviteResult:
    """
    Gast einladen: Konto anlegen (falls nötig), Gast-Mitgliedschaft ohne Rollen, optionale
    Dokument-/Ordner-Freigaben (rekursiv) und Zugangs-Mail. Prüft das Gast-Limit.

    ``allow_download``: Die Freigaben erlauben Export (PDF/DOCX) und Anhänge (Issue #582).

    Die Zugangs-Mail geht erst nach dem Festschreiben hinaus (wie bei :func:`reactivate_member`): Die Sperre der
    Organisationszeile aus der Limitprüfung endet so vor dem Versand, und andere Vorgänge der Organisation warten
    nicht auf den Mailserver.
    """
    if share_level not in dict(GUEST_SHARE_LEVELS):
        share_level = "view"
    user, user_created, shared_docs, shared_folders = _create_guest_access(
        organization,
        inviter,
        email=email,
        note=note,
        share_level=share_level,
        document_ids=document_ids,
        folder_ids=folder_ids,
        allow_download=allow_download,
    )
    inviter_user = inviter.user
    send_guest_access_email(
        organization,
        user,
        inviter_user,
        note=note,
        user_created=user_created,
        shared_docs=shared_docs,
        shared_folders=shared_folders,
        share_level=share_level,
    )
    logger.info(
        f"[Guests] Gastzugang {email} in '{organization.slug}' angelegt "
        f"(von {inviter_user.email}, {len(shared_docs)} Dokument- und {len(shared_folders)} Ordner-Freigaben)"
    )
    return GuestInviteResult(email=email, shared_documents=len(shared_docs), shared_folders=len(shared_folders))


def resend_guest_access(organization: Organization, member: Membership, inviter: User, note: str) -> None:
    """Zugangs-Mail eines Gastes erneut senden (frischer Passwort-Link bzw. Direktlink)."""
    send_guest_access_email(
        organization,
        member.user,
        inviter,
        note=note,
        user_created=not member.user.has_usable_password(),
        shared_docs=selectors.guest_shared_documents(organization, member.user),
        shared_folders=selectors.guest_shared_folders(organization, member.user),
    )
    logger.info(f"[Guests] Zugang erneut gesendet an {member.user.email} in '{organization.slug}'")


# ---------------------------------------------------------------------------
# Mitglieder-Detail
# ---------------------------------------------------------------------------


def update_member_committees(organization: Organization, member: Membership, committee_ids: list[str]) -> None:
    """Gremienzuordnung setzen (nur Gremien der verknüpften Kommune(n))."""
    bodies = selectors.organization_bodies(organization)
    if not bodies.exists():
        raise ServiceError("Keine Kommune verknüpft. Gremien können nicht zugewiesen werden.")
    member.oparl_committees.set(selectors.committees_by_ids(bodies, committee_ids))


def update_member_expertise(organization: Organization, member: Membership, topic_ids: list[str]) -> None:
    """Fachgebiete aus dem Themenkatalog der Organisation setzen."""
    schreiben.fachgebiete_zuordnen(member, selectors.topics_by_ids(organization, topic_ids))


@transaction.atomic
def update_member_roles(organization: Organization, member: Membership, actor: Membership, role_ids: list[str]) -> None:
    """
    Rollen setzen. Rechte-Eskalation verhindern: Nicht-Admins dürfen weder ihre eigenen
    Rollen ändern noch die Administrator-Rolle vergeben oder entziehen, und neu vergebene
    Rollen dürfen nicht über ihre eigenen Rechte hinausgehen. Mindestens ein Administrator bleibt.
    """
    if member.is_guest:
        raise ServiceError("Gast-Zugänge können keine Rollen erhalten.")
    roles = list(selectors.roles_by_ids(organization, role_ids))
    bestand = list(member.roles.all())
    if not _is_admin(actor):
        if member.user == actor.user:
            raise ServiceError("Eigene Rollen können nur Administratoren ändern.")
        if any(role.is_admin for role in bestand):
            raise ServiceError(ADMIN_ONLY_MESSAGE)
        problem = _grant_problem(actor, roles, bestand={role.id for role in bestand})
        if problem is not None:
            raise ServiceError(problem)
    if (
        any(role.is_admin for role in bestand)
        and not any(role.is_admin for role in roles)
        and not _other_admins_exist(organization, member=member)
    ):
        raise ServiceError("Mindestens ein Administrator muss bleiben.")
    member.roles.set(roles)
    audit.log_member_roles(member, audit.role_names(bestand), audit.role_names(roles), actor=actor)


@transaction.atomic
def update_member_permissions(
    member: Membership, actor: Membership, individual_codes: list[str], denied_codes: list[str]
) -> None:
    """
    Individuelle/verweigerte Berechtigungen setzen — administrative Operation
    (kann bis organization.admin gewähren), daher Administratoren vorbehalten.
    """
    if member.is_guest:
        raise ServiceError("Gast-Zugänge haben keine Berechtigungen.")
    if not selectors.permission_checker(actor).is_admin():
        raise ServiceError("Individuelle Berechtigungen können nur Administratoren ändern.")
    old_individual, old_denied = _permission_codes(member)
    member.individual_permissions.set(selectors.permissions_by_codenames(individual_codes))
    member.denied_permissions.set(selectors.permissions_by_codenames(denied_codes))
    new_individual, new_denied = _permission_codes(member)
    audit.log_member_permissions(
        member,
        old_individual=old_individual,
        new_individual=new_individual,
        old_denied=old_denied,
        new_denied=new_denied,
        actor=actor,
    )


def _permission_codes(member: Membership) -> tuple[list[str], list[str]]:
    """Zusätzliche und verweigerte Einzelrechte einer Mitgliedschaft (Kennungen) für die Änderungshistorie."""
    return (
        list(member.individual_permissions.values_list("codename", flat=True)),
        list(member.denied_permissions.values_list("codename", flat=True)),
    )


def _ensure_may_remove(organization: Organization, member: Membership, actor_user: User) -> None:
    """Administratoren deaktivieren oder entfernen nur Administratoren."""
    if _has_admin_role(member) and not _is_admin(_active_membership(organization, actor_user)):
        raise ServiceError("Administratoren können nur von Administratoren deaktiviert oder entfernt werden.")


def _discard_open_invitations(organization: Organization, user: User) -> None:
    """
    Offene Einladungen an die Person und von ihr verfallen, sobald sie die Organisation verlässt –
    einheitlich beim Deaktivieren, Entfernen und bei der Löschung durch die Person selbst.
    """
    schreiben.offene_einladungen_verwerfen(organization, user)


def _lock_membership(member: Membership) -> None:
    """
    Zeile sperren und die Instanz auf den Stand der Datenbank bringen (Issue #1237). Der Lauf
    ``mitgliedschaften_auslaufen`` kann die Mitgliedschaft inzwischen gelöscht oder geändert haben; ein ``save()``
    auf eine gelöschte Zeile legte sie neu an. Nur innerhalb einer Transaktion aufrufen.
    """
    if Membership.objects.select_for_update().filter(pk=member.pk).only("pk").first() is None:
        raise ServiceError("Diese Mitgliedschaft gibt es nicht mehr.")
    member.refresh_from_db()


def _clear_deletion(member: Membership) -> None:
    """Geplante Löschung (Auslauf „Nur Lesen“, Issue #1237) an der Instanz leeren; speichern muss der Aufrufer."""
    member.deletion_scheduled_at = None
    member.deletion_reminder_days = None


@transaction.atomic
def deactivate_member(organization: Organization, member: Membership, actor_user: User) -> None:
    """
    Mitglied deaktivieren (Soft-Delete); Eigentümer und man selbst sind ausgenommen. Ein Löschdatum entfällt
    dabei, auch ein altes, das ein Rückfall auf ein älteres Image stehen ließ (Issue #1237).
    """
    if member.user == organization.owner:
        raise ServiceError("Der Eigentümer kann nicht deaktiviert werden.")
    if member.user == actor_user:
        raise ServiceError("Sie können sich nicht selbst deaktivieren.")
    _ensure_may_remove(organization, member, actor_user)
    _lock_membership(member)
    before = _access_text(member)
    member.is_active = False
    _clear_deletion(member)
    member.save()
    _discard_open_invitations(organization, member.user)
    audit.log_member_access(member, before, _access_text(member), actor=_active_membership(organization, actor_user))


def _acting_now(actor: Membership | None) -> Membership | None:
    """
    Die handelnde Mitgliedschaft im jetzigen Stand, unter Sperre neu gelesen; ``None``, wenn es keine gibt oder sie
    nicht mehr aktiv ist.

    Das mitgegebene Objekt stammt aus dem View: Es kann inzwischen deaktiviert sein, und seine Rechte sind dort
    schon geladen (``has_permission`` fragt weder nach ``is_active`` noch liest es geänderte Rechte neu). Prüfungen
    während des Schreibens nutzen deshalb dieses Objekt. Die Sperre hält bis zum Ende der Transaktion.

    Gesperrt wird nur die Mitgliedschaft (``of=("self",)``), nicht das Konto: Die Abfrage verbindet beide, und eine
    Sperre auf der Kontozeile könnte sich mit einer gleichzeitigen Einladung derselben Person gegenseitig blockieren.
    """
    if actor is None:
        return None
    return (
        Membership.objects.select_for_update(of=("self",))
        .filter(pk=actor.pk, is_active=True, is_guest=False, user__is_active=True)
        .first()
    )


NO_LONGER_ACTIVE = "Die handelnde Mitgliedschaft ist nicht mehr aktiv."
APPROVAL_NEEDS_INVITE = "Offene Registrierungsanfragen gibt frei, wer Mitglieder einladen darf."


@transaction.atomic
def _restore_membership(organization: Organization, member: Membership, actor: Membership | None) -> None:
    """
    Deaktivierte Mitgliedschaft wieder aktivieren – einzige Stelle dafür (Mitgliederverwaltung und
    „Mitglied einladen“). Das Gast-Limit gilt auch hier (sonst per Deaktivieren/Reaktivieren
    umgehbar); die bisherigen Rechte kehren nur im Rahmen der Rechte der handelnden Person zurück.
    """
    _lock_membership(member)
    # Eine offene Registrierungsanfrage zu aktivieren ist die Freischaltung (samt Zugangs-Mail): Das darf nur, wer
    # Mitglieder einladen darf, gleich über welchen Weg der Aufruf kommt. Ohne aktive handelnde Mitgliedschaft
    # (etwa zwischen der Prüfung im View und diesem Aufruf deaktiviert) gibt es keine Freischaltung. Der Stand der
    # handelnden Mitgliedschaft und ihre Rechte werden unter Sperre neu gelesen (``_acting_now``); alle Prüfungen
    # hier nutzen dieses Objekt, auch die der zurückkehrenden Rechte.
    acting = _acting_now(actor)
    if actor is not None and acting is None:
        raise ServiceError(NO_LONGER_ACTIVE)
    if member.registration_requested_at is not None and not (
        acting is not None and acting.has_permission("members.invite")
    ):
        raise ServiceError(APPROVAL_NEEDS_INVITE)
    if member.is_guest and not member.is_active and not _guest_slot_free(organization):
        raise ServiceError(f"Gast-Limit erreicht ({organization.guest_limit}). Erweiterung als Addon im Kundenportal.")
    if not member.is_guest and not member.is_active:
        _ensure_free_member_slot(organization)
    _ensure_may_restore(acting, member)
    before = _access_text(member)
    member.is_active = True
    member.registration_requested_at = None
    # Auch aus dem Auslauf „Nur Lesen“ zurück: Die geplante Löschung entfällt (Issue #1237)
    _clear_deletion(member)
    member.save()
    audit.log_member_access(member, before, "aktiv", roles_after=_pending_roles(member, before), actor=actor)


PENDING_TEXT = "Registrierungsanfrage offen"


def _access_text(member: Membership) -> str:
    """Zugang für die Änderungshistorie: aktiv, deaktiviert, im Auslauf oder offene Registrierungsanfrage."""
    if member.is_active:
        return "aktiv"
    if member.deletion_scheduled_at is not None:
        from .auslauf import access_text

        return access_text(member)
    return PENDING_TEXT if member.registration_requested_at else "deaktiviert"


def _pending_roles(member: Membership, before: str) -> list[str]:
    """
    Rollen einer freigeschalteten Registrierungsanfrage: Die Standardrolle hängt schon an der Anfrage, steht aber
    erst mit der Freischaltung in der Historie (offene Anfragen dort ohne Personenbezug).
    """
    return audit.role_names(member.roles.all()) if before == PENDING_TEXT else []


def _access_variant(member: Membership) -> emails.AccessVariant:
    """Wird eine offene Registrierungsanfrage freigeschaltet oder eine deaktivierte Mitgliedschaft reaktiviert?"""
    return "approved" if member.registration_requested_at else "reactivated"


def _beitritt_melden(member: Membership, variant: emails.AccessVariant, actor: Membership | None) -> bool:
    """
    Beitritt einer freigeschalteten Anfrage als Ereignis melden (Issue #529), in der Transaktion, die die Mitgliedschaft
    aktiviert: Mitgliedschaft und Ereignis werden zusammen festgeschrieben oder gar nicht. ``True``, wenn das Abonnement
    ``benachrichtigung`` die Hinweise an die Freigebenden übernimmt (``aktiv``).
    """
    return variant == "approved" and mitglieder_ereignisse.beigetreten(member, actor)


def _announce_access(
    member: Membership, variant: emails.AccessVariant, actor: Membership | None, *, beitritt_gemeldet: bool
) -> bool:
    """
    Benachrichtigen, dass ein Zugang (wieder) aktiv ist – einziger Weg für Freischalten, Reaktivieren
    und „Mitglied einladen“, damit dasselbe Ereignis überall dieselben Nachrichten auslöst.

    Die Person erhält die Zugangs-Mail, unabhängig vom Worker. Ist sie neu dabei (freigeschaltete Anfrage), erfahren es
    auch die übrigen Freigebenden in der App: über das Abonnement, wenn :func:`_beitritt_melden` das übernommen hat
    (``beitritt_gemeldet``), sonst hier. Liefert, ob die Mail rausging.
    """
    if variant == "approved" and not beitritt_gemeldet:
        _hub().notify_member_joined(member.organization, member, inviter=actor)
    return emails.send_access_granted(member, variant)


def reactivate_member(organization: Organization, member: Membership, actor: Membership) -> bool:
    """Mitglied reaktivieren (:func:`_restore_membership`) und benachrichtigen; liefert, ob die Mail rausging."""
    variant = _access_variant(member)
    with transaction.atomic():
        _restore_membership(organization, member, actor)
        gemeldet = _beitritt_melden(member, variant, actor)
    return _announce_access(member, variant, actor, beitritt_gemeldet=gemeldet)


@transaction.atomic
def remove_member(organization: Organization, member: Membership, actor_user: User) -> str:
    """
    Mitglied endgültig entfernen; liefert den Anzeigenamen für die Meldung.

    Inhalte der Organisation (Dokumente, Aufgaben, Sitzungen, Tickets …) bleiben erhalten und zeigen
    danach „Ehemaliges Mitglied“, Protokolle und Anwesenheitslisten weiter den Namen (Issue #591);
    persönliche Daten entfallen (Issue #420, siehe ``member_data``).
    """
    if member.user == organization.owner:
        raise ServiceError("Der Eigentümer kann nicht entfernt werden.")
    if member.user == actor_user:
        raise ServiceError("Sie können sich nicht selbst entfernen.")
    _ensure_may_remove(organization, member, actor_user)
    name = display_name(member.user)
    user = member.user
    # Vor dem Löschen: Der Eintrag nennt Zugang und Rollen bis dahin
    audit.log_member_access(
        member,
        _access_text(member),
        "entfernt",
        action="delete",
        roles_before=audit.role_names(member.roles.all()),
        actor=_active_membership(organization, actor_user),
    )
    member.delete()
    _discard_open_invitations(organization, user)
    return name


def transfer_ownership(organization: Organization, member: Membership, actor_user: User) -> None:
    """Eigentümerschaft übertragen — nur durch den aktuellen Eigentümer."""
    if organization.owner != actor_user:
        raise ServiceError("Nur der aktuelle Eigentümer kann die Eigentümerschaft übertragen.")
    # Nur an aktive Mitglieder: nicht deaktiviert und nicht im Auslauf „Nur Lesen“ (Issue #1237)
    if not member.is_active:
        raise ServiceError("Die Eigentümerschaft lässt sich nur auf aktive Mitglieder übertragen.")
    organization.owner = member.user
    _save_organization(organization, update_fields=["owner", "updated_at"])


def link_oparl_person(organization: Organization, member: Membership, person_id: str | None) -> str:
    """
    RIS-Person (innerhalb der Körperschaften) verknüpfen; liefert deren Anzeigenamen.

    Geschrieben wird nur die Verknüpfung: Zugang und Vereidigung der Mitgliedschaft bleiben, wie sie in der
    Datenbank stehen, auch wenn sie sich seit dem Laden geändert haben.
    """
    bodies = selectors.organization_bodies(organization)
    if not bodies.exists() or not person_id:
        raise ServiceError("Keine Kommune verknüpft oder ungültige Person.")
    oparl_person = selectors.get_oparl_person_or_404(bodies, person_id)
    member.oparl_person = oparl_person
    member.save(update_fields=["oparl_person", "updated_at"])
    return str(oparl_person.display_name)


def unlink_oparl_person(member: Membership) -> None:
    """RIS-Verknüpfung entfernen; wie beim Verknüpfen wird nur diese Spalte geschrieben."""
    member.oparl_person = None
    member.save(update_fields=["oparl_person", "updated_at"])


def apply_committee_suggestions(organization: Organization, member: Membership) -> int:
    """Gremien aus den aktiven RIS-Mitgliedschaften der verknüpften Person übernehmen; liefert die Anzahl."""
    bodies = selectors.organization_bodies(organization)
    if not bodies.exists() or not member.oparl_person:
        raise ServiceError("Keine RIS-Person verknüpft oder keine Kommune zugeordnet.")
    suggested = selectors.suggested_committees(member.oparl_person, bodies, timezone.now().date())
    member.oparl_committees.set(suggested)
    return len(suggested)


@transaction.atomic
def update_sworn_in(member: Membership, actor: Membership, is_sworn_in: bool) -> None:
    """
    Vereidigungsstatus setzen. Selbst-Vereidigung verhindern: der Status schaltet den Zugriff
    auf nicht-öffentliche Inhalte frei und darf von Nicht-Admins nicht am eigenen Konto gesetzt werden.
    """
    if member.user == actor.user and not selectors.permission_checker(actor).is_admin():
        raise ServiceError("Den eigenen Vereidigungsstatus können nur Administratoren setzen.")
    # Unter Sperre neu lesen und nur die Vereidigung schreiben: Das Objekt stammt aus dem View, ein vollständiges
    # Speichern schriebe eine inzwischen erfolgte Deaktivierung zurück. Die Historie nennt so den wirklichen Übergang.
    _lock_membership(member)
    was_sworn_in = bool(member.is_sworn_in)
    member.is_sworn_in = is_sworn_in
    member.save(update_fields=["is_sworn_in", "updated_at"])
    audit.log_sworn_in(member, was_sworn_in, bool(is_sworn_in), actor=actor)


# ---------------------------------------------------------------------------
# Selbstregistrierung
# ---------------------------------------------------------------------------

REGISTRATION_CONFIRM_VALID_HOURS = 48
REJECTION_REASON_MAX_LENGTH = 1000


def _ensure_registration_open(organization: Organization, email: str) -> None:
    if not organization.registration_enabled or not organization.is_email_allowed_for_registration(email):
        raise ServiceError("Eine Registrierung bei dieser Organisation ist mit dieser E-Mail-Adresse nicht möglich.")


def start_self_registration(organization: Organization, user: User) -> bool:
    """
    Selbstregistrierung beginnen: Bestätigungslink an die Adresse des Kontos senden (``True`` bei Versand).

    Die Mitgliedschaft entsteht erst mit :func:`confirm_self_registration`. So beweist die Person, dass
    ihr die Adresse gehört – die Domain-Allowlist lässt sich nicht mit fremden Adressen umgehen.
    """
    _ensure_registration_open(organization, user.email)
    token = EmailVerificationToken.create_for_user(user, valid_hours=REGISTRATION_CONFIRM_VALID_HOURS)
    return emails.send_registration_confirmation(
        organization, user, token.token_for_link(), REGISTRATION_CONFIRM_VALID_HOURS
    )


def join_by_self_registration(organization: Organization, user: User) -> Membership:
    """
    Mitgliedschaft für eine bestätigte Adresse anlegen – sofort aktiv oder als offene Anfrage – und
    Person sowie Freigebende informieren. Eine bestehende Mitgliedschaft bleibt unverändert.
    """
    _ensure_registration_open(organization, user.email)
    with transaction.atomic():
        # Bei erreichtem Mitglieder-Limit (offene Einladungen zählen mit, wie beim Einladen) wird aus dem
        # sofortigen Beitritt eine offene Anfrage; freischalten lässt sie sich erst, wenn wieder ein Platz
        # frei ist (approve_registration)
        auto_approve = organization.registration_auto_approve and _member_slot_free(organization, count_pending=True)[0]
        membership, created = schreiben.mitgliedschaft_holen_oder_anlegen(
            organization,
            user,
            defaults={
                "is_active": auto_approve,
                "registration_requested_at": None if auto_approve else timezone.now(),
            },
        )
        default_role = organization.registration_default_role
        # Nie automatisch Administrator – auch nicht bei einer älteren Einstellung
        if created and default_role is not None and not default_role.is_admin:
            membership.roles.add(default_role)
            if membership.is_active:
                # Offene Anfragen erscheinen erst mit der Freischaltung in der Historie (approve_registration)
                audit.log_member_roles(
                    membership, [], [default_role.name], actor=membership, reason="Selbstregistrierung (Standardrolle)"
                )
        # Sofortiger Zugang: Beitritt als Ereignis in derselben Transaktion (Issue #529)
        gemeldet = created and membership.is_active and mitglieder_ereignisse.beigetreten(membership)
    if created:
        announce_self_registration(membership, beitritt_gemeldet=gemeldet)
    return membership


def confirm_self_registration(organization: Organization, token: EmailVerificationToken, account: User) -> Membership:
    """
    Bestätigungslink einlösen (einmalig), Adresse als bestätigt markieren und beitreten.

    ``account`` ist das angemeldete Konto, das den Link einlöst; es muss das Konto des Links sein. Der
    Link beweist nur die Kontrolle über das Postfach, das Passwort hat gesetzt, wer sich registriert hat.
    Erst beides zusammen zeigt, dass das Konto der Inhaberin des Postfachs gehört.
    """
    if account.pk != token.user_id:
        raise ServiceError("Bitte melden Sie sich mit dem Konto an, zu dem dieser Link gehört.")
    user = token.user
    if user.email.lower() != token.email.lower():
        raise ServiceError("Dieser Link gehört zu einer früheren E-Mail-Adresse. Bitte registrieren Sie sich erneut.")
    _ensure_registration_open(organization, user.email)
    token.verified_at = timezone.now()
    token.save(update_fields=["verified_at"])
    if not user.email_verified:
        user.email_verified = True
        user.save(update_fields=["email_verified"])
    return join_by_self_registration(organization, user)


def announce_self_registration(membership: Membership, *, beitritt_gemeldet: bool) -> None:
    """
    Nach dem Beitritt per Selbstregistrierung: Mail an die Person, bei offener Anfrage auch an die Freigebenden.

    ``beitritt_gemeldet``: Das Ereignis des Beitritts (sofortiger Zugang) steht schon mit der Mitgliedschaft fest, und
    das Abonnement ``benachrichtigung`` benachrichtigt die Freigebenden (Issue #529); sonst geschieht das hier.
    """
    organization = membership.organization
    if membership.is_active:
        emails.send_access_granted(membership, "welcome")
        if not beitritt_gemeldet:
            _hub().notify_member_joined(organization, membership)
        return

    emails.send_registration_received(membership)
    reviewers = selectors.registration_reviewers(organization)
    recipients = [reviewer.user for reviewer in reviewers]
    if not recipients and organization.owner is not None and organization.owner.is_active:
        # Niemand darf freischalten: wenigstens der Eigentümer erfährt von der Anfrage
        recipients = [organization.owner]
    emails.send_registration_request(membership, recipients)
    if reviewers:
        _hub().send_bulk(
            recipients=reviewers,
            notification_type=_notification_types().REGISTRATION_REQUEST,
            title="Neue Registrierungsanfrage",
            message=f"{display_name(membership.user)} möchte {organization.name} beitreten und wartet auf Freischaltung.",
            link=reverse("work:members", kwargs={"org_slug": organization.slug}),
            metadata={"member_id": str(membership.id)},
            send_email=False,
        )


def approve_registration(membership: Membership, actor: Membership | None = None) -> bool:
    """
    Offene Registrierungsanfrage freischalten und benachrichtigen (:func:`_announce_access`, wie beim
    Reaktivieren); liefert, ob die Mail rausging. Unterliegt dem Mitglieder-Limit.

    Freischalten darf nur eine jetzt aktive Mitgliedschaft mit ``members.invite``: Der View hat das Recht geprüft,
    die handelnde Mitgliedschaft kann aber seither deaktiviert oder das Recht entzogen worden sein. Stand und Rechte
    werden deshalb unter Sperre neu gelesen, wie beim Reaktivieren (:func:`_restore_membership`).
    """
    with transaction.atomic():
        # Erst die Anfrage, dann die handelnde Mitgliedschaft sperren: dieselbe Reihenfolge wie beim Reaktivieren,
        # damit sich beide Wege zur selben Anfrage nicht gegenseitig blockieren
        _lock_membership(membership)
        acting = _acting_now(actor)
        if acting is None or not acting.has_permission("members.invite"):
            raise ServiceError(APPROVAL_NEEDS_INVITE)
        if not membership.is_guest and not membership.is_active:
            _ensure_free_member_slot(membership.organization)
        before = _access_text(membership)
        roles = _pending_roles(membership, before)
        membership.is_active = True
        membership.registration_requested_at = None
        membership.save(update_fields=["is_active", "registration_requested_at", "updated_at"])
        audit.log_member_access(
            membership, before, "aktiv", roles_after=roles, actor=actor, reason="Registrierungsanfrage freigeschaltet"
        )
        gemeldet = _beitritt_melden(membership, "approved", actor)
    return _announce_access(membership, "approved", actor, beitritt_gemeldet=gemeldet)


def reject_registration(membership: Membership, reason: str = "") -> tuple[str, bool]:
    """
    Offene Registrierungsanfrage ablehnen (Mitgliedschaft löschen) und die Person informieren,
    optional mit Begründung. Liefert Anzeigenamen und ob die Mail versendet wurde.
    """
    user = membership.user
    organization = membership.organization
    name = user.get_display_name()
    # Ohne Personenbezug: Das Konto wird danach automatisch gelöscht (Issue #238), die Historie ist unveränderbar
    audit.log_member_access(membership, PENDING_TEXT, "abgelehnt", action="delete", neutral=True)
    membership.delete()
    # Stempel für die automatische Löschung verwaister Konten (Issue #238)
    user.registration_rejected_at = timezone.now()
    user.save(update_fields=["registration_rejected_at"])
    sent = emails.send_registration_rejected(organization, user, reason.strip()[:REJECTION_REASON_MAX_LENGTH])
    return name, sent


# ---------------------------------------------------------------------------
# Änderungsanträge
# ---------------------------------------------------------------------------


REQUEST_DATA_KEYS = {
    "role_change": "requested_roles",
    "committee_change": "requested_committees",
    "permission_request": "requested_permissions",
}


def _requests_link(organization: Organization) -> str:
    return f"/work/{organization.slug}/profile/requests/"


@transaction.atomic
def submit_change_request(
    organization: Organization, membership: Membership, request_type: str | None, reason: str, requested: list[str]
) -> MemberChangeRequest:
    """Änderungsantrag einreichen und Administratoren benachrichtigen."""
    if not request_type or not reason:
        raise ServiceError("Antragstyp und Begründung sind erforderlich.")
    data_key = REQUEST_DATA_KEYS.get(request_type)
    if data_key is None:
        raise ServiceError("Ungültiger Antragstyp.")

    change_request = MemberChangeRequest.objects.create(
        organization=organization,
        requester=membership,
        request_type=request_type,
        request_data={data_key: requested},
        reason=reason,
    )
    _hub().send_bulk(
        recipients=selectors.admin_members(organization, exclude=membership),
        notification_type=_notification_types().CHANGE_REQUEST_NEW,
        title="Neuer Änderungsantrag",
        message=f"{display_name(membership.user)} hat einen {change_request.get_request_type_display()} eingereicht.",
        link=_requests_link(organization),
        actor=membership,
    )
    return change_request


def withdraw_change_request(organization: Organization, membership: Membership, request_id: Any) -> None:
    """Eigenen offenen Antrag zurückziehen."""
    change_request = selectors.get_pending_change_request_or_404(organization, request_id, requester=membership)
    change_request.status = "withdrawn"
    change_request.save()


def approver_may_apply(organization: Organization, change_request: MemberChangeRequest, approver: Membership) -> bool:
    """
    Darf ein Nicht-Admin diesen Antrag genehmigen?

    Nein bei eigenem Antrag, bei Vergabe direkter Berechtigungen, bei role_change, der eine
    Administrator-Rolle enthält oder einem Administrator Rollen ändert, und bei Rollen, die
    über die eigenen Rechte der genehmigenden Person hinausgehen.
    """
    if change_request.requester == approver:
        return False
    if change_request.request_type == "permission_request":
        return False
    if change_request.request_type == "role_change":
        role_ids = change_request.request_data.get("requested_roles", [])
        requester = change_request.requester
        if _has_admin_role(requester):
            return False
        bestand = set(requester.roles.values_list("id", flat=True))
        if _grant_problem(approver, list(selectors.roles_by_ids(organization, role_ids)), bestand=bestand):
            return False
    return True


def _apply_change(organization: Organization, change_request: MemberChangeRequest) -> None:
    """Genehmigten Antrag anwenden (Rollen, Gremien oder Einzelberechtigungen)."""
    requester = change_request.requester
    data = change_request.request_data

    if change_request.request_type == "role_change":
        role_ids = data.get("requested_roles", [])
        if role_ids:
            roles = list(selectors.roles_by_ids(organization, role_ids))
            if (
                _has_admin_role(requester)
                and not any(role.is_admin for role in roles)
                and not _other_admins_exist(organization, member=requester)
            ):
                raise ServiceError("Mindestens ein Administrator muss bleiben.")
            old_roles = audit.role_names(requester.roles.all())
            schreiben.rollen_setzen(requester, roles)
            audit.log_member_roles(requester, old_roles, audit.role_names(roles), reason="Änderungsantrag genehmigt")
    elif change_request.request_type == "committee_change":
        bodies = selectors.organization_bodies(organization)
        if bodies.exists():
            committees = selectors.committees_by_ids(bodies, data.get("requested_committees", []))
            schreiben.ris_gremien_der_mitgliedschaft_setzen(requester, committees)
    elif change_request.request_type == "permission_request":
        perm_codes = data.get("requested_permissions", [])
        if perm_codes:
            old_individual, denied = _permission_codes(requester)
            schreiben.einzelrechte_ergaenzen(requester, list(selectors.permissions_by_codenames(perm_codes)))
            audit.log_member_permissions(
                requester,
                old_individual=old_individual,
                new_individual=_permission_codes(requester)[0],
                old_denied=denied,
                new_denied=denied,
                reason="Änderungsantrag genehmigt",
            )


def _ensure_reviewer(membership: Membership) -> Any:
    checker = selectors.permission_checker(membership)
    if not selectors.can_review_change_requests(membership):
        raise ServiceError("Keine Berechtigung.")
    return checker


@transaction.atomic
def approve_change_request(organization: Organization, decider: Membership, request_id: Any) -> MemberChangeRequest:
    """
    Antrag genehmigen und anwenden. Rechte-Eskalation über den Antragsweg verhindern
    (gleiche Invariante wie im Mitglieder-Detail); Antragsteller wird benachrichtigt.
    """
    checker = _ensure_reviewer(decider)
    change_request = selectors.get_pending_change_request_or_404(organization, request_id)
    if not checker.is_admin() and not approver_may_apply(organization, change_request, decider):
        raise ServiceError(
            "Diese Genehmigung ist Administratoren vorbehalten (eigener Antrag oder Vergabe administrativer Rechte)."
        )

    _apply_change(organization, change_request)
    change_request.status = "approved"
    change_request.decided_by = decider
    change_request.decided_at = timezone.now()
    change_request.save()

    _hub().send(
        recipient=change_request.requester,
        notification_type=_notification_types().CHANGE_REQUEST_DECIDED,
        title="Antrag genehmigt",
        message=(f"Ihr {change_request.get_request_type_display()} wurde von {display_name(decider.user)} genehmigt."),
        link=_requests_link(organization),
        actor=decider,
    )
    return change_request


@transaction.atomic
def reject_change_request(
    organization: Organization, decider: Membership, request_id: Any, comment: str
) -> MemberChangeRequest:
    """Antrag ablehnen (mit optionalem Kommentar); Antragsteller wird benachrichtigt."""
    _ensure_reviewer(decider)
    change_request = selectors.get_pending_change_request_or_404(organization, request_id)
    change_request.status = "rejected"
    change_request.decided_by = decider
    change_request.decided_at = timezone.now()
    change_request.decision_comment = comment
    change_request.save()

    msg = f"Ihr {change_request.get_request_type_display()} wurde von {display_name(decider.user)} abgelehnt."
    if comment:
        msg += f" Kommentar: {comment}"
    _hub().send(
        recipient=change_request.requester,
        notification_type=_notification_types().CHANGE_REQUEST_DECIDED,
        title="Antrag abgelehnt",
        message=msg,
        link=_requests_link(organization),
        actor=decider,
    )
    return change_request


# ---------------------------------------------------------------------------
# Ratsfraktionen und Verwaltungskontakte
# ---------------------------------------------------------------------------


@dataclass
class PartyInput:
    """Formulardaten einer Ratsfraktion."""

    name: str
    short_name: str
    email: str = ""
    contact_name: str = ""
    contact_phone: str = ""
    color: str = "#6b7280"
    is_coalition_member: bool = False
    coalition_order: int = 0
    is_active: bool = True


def update_coalition_name(organization: Organization, coalition_name: str) -> None:
    """Koalitionsname speichern."""
    organization.coalition_name = coalition_name
    _save_organization(organization, update_fields=["coalition_name"])


def add_admin_contact(organization: Organization, label: str, email: str) -> AdministrationContact:
    """Verwaltungskontakt anlegen."""
    if not label or not email:
        raise ServiceError("Bezeichnung und E-Mail sind erforderlich.")
    return schreiben.verwaltungskontakt_anlegen(organization, label=label, email=email)


def delete_admin_contact(organization: Organization, contact_id: Any) -> bool:
    """Verwaltungskontakt entfernen; ``False``, wenn keiner gelöscht wurde."""
    return schreiben.verwaltungskontakt_loeschen(organization, contact_id)


def add_party(organization: Organization, data: PartyInput) -> CouncilParty:
    """Ratsfraktion anlegen (Kurzname je Organisation eindeutig)."""
    if not data.name or not data.short_name:
        raise ServiceError("Name und Kurzname sind erforderlich.")
    if selectors.party_short_name_exists(organization, data.short_name):
        raise ServiceError(f"Kurzname '{data.short_name}' existiert bereits.")
    return schreiben.ratsfraktion_anlegen(
        organization,
        name=data.name,
        short_name=data.short_name,
        email=data.email,
        contact_name=data.contact_name,
        contact_phone=data.contact_phone,
        color=_color(data.color, "#6b7280"),
        is_coalition_member=data.is_coalition_member,
        coalition_order=data.coalition_order,
    )


def update_party(organization: Organization, party: CouncilParty, data: PartyInput) -> None:
    """Ratsfraktion aktualisieren (Kurzname je Organisation eindeutig)."""
    if not data.name or not data.short_name:
        raise ServiceError("Name und Kurzname sind erforderlich.")
    if selectors.party_short_name_exists(organization, data.short_name, exclude_id=party.id):
        raise ServiceError(f"Kurzname '{data.short_name}' existiert bereits.")
    schreiben.ratsfraktion_speichern(
        party,
        name=data.name,
        short_name=data.short_name,
        email=data.email,
        contact_name=data.contact_name,
        contact_phone=data.contact_phone,
        color=_color(data.color, party.color),
        is_coalition_member=data.is_coalition_member,
        coalition_order=data.coalition_order,
        is_active=data.is_active,
    )


def delete_party(party: CouncilParty) -> str:
    """Ratsfraktion löschen; liefert den Namen für die Meldung."""
    name = str(party.name)  # verschlüsseltes Feld, im Typ Any
    schreiben.ratsfraktion_loeschen(party)
    return name


# ---------------------------------------------------------------------------
# E-Mail-, API- und Registrierungs-Einstellungen
# ---------------------------------------------------------------------------


@dataclass
class EmailSettingsInput:
    """Formulardaten der Absender-/SMTP-Einstellungen (Issue #65)."""

    mail_sender_mode: str
    smtp_fallback_to_mandari: bool
    smtp_host: str
    smtp_port_raw: str
    smtp_username: str
    smtp_use_tls: bool
    smtp_from_email: str
    smtp_from_name: str
    smtp_password: str
    smtp_password_clear: bool


def save_email_settings(organization: Organization, data: EmailSettingsInput) -> bool:
    """
    E-Mail-Einstellungen speichern. Passwort nur überschreiben, wenn ein neues eingegeben wurde —
    Ablage ausschließlich über den verschlüsselnden Accessor. Ändern sich Server, Port oder Benutzer
    ohne neues Passwort, verfällt das gespeicherte: Zugangsdaten gehen nur an den Server, für den
    sie eingegeben wurden. Server in internen Netzen, andere als Mail-Ports und der Versand ohne TLS sind nicht
    möglich: Ohne TLS gingen Zugangsdaten und Inhalte im Klartext durchs Netz (Issue #1950).
    Liefert ``True``, wenn eigenes SMTP aktiv ist, aber kein Server hinterlegt wurde (Hinweis für die Oberfläche).
    """
    from apps.common.org_email import SMTP_PORTS, OrgMailError, check_smtp_server

    mode = data.mail_sender_mode if data.mail_sender_mode in dict(organization.MAIL_SENDER_MODE_CHOICES) else "mandari"
    if data.smtp_from_email:
        try:
            EmailValidator()(data.smtp_from_email)
        except ValidationError as exc:
            raise ServiceError("Ungültige Absender-Adresse.") from exc
    try:
        port = int(data.smtp_port_raw or 587)
    except (TypeError, ValueError):
        port = 587
    if data.smtp_host and not data.smtp_use_tls:
        raise ServiceError("Bitte TLS einschalten: Ohne TLS gingen Passwort und E-Mails unverschlüsselt durchs Netz.")
    try:
        check_smtp_server(data.smtp_host, port)
    except OrgMailError as exc:
        ports = ", ".join(str(p) for p in SMTP_PORTS)
        raise ServiceError(
            f"Dieser SMTP-Server ist nicht möglich: Er muss öffentlich erreichbar sein und einen Mail-Port nutzen ({ports})."
        ) from exc
    verbindung_geaendert = (data.smtp_host, port, data.smtp_username) != (
        organization.smtp_host,
        organization.smtp_port,
        organization.smtp_username,
    )

    organization.mail_sender_mode = mode
    organization.smtp_fallback_to_mandari = data.smtp_fallback_to_mandari
    organization.smtp_host = data.smtp_host
    organization.smtp_port = port
    organization.smtp_username = data.smtp_username
    organization.smtp_use_tls = data.smtp_use_tls
    organization.smtp_from_email = data.smtp_from_email
    organization.smtp_from_name = data.smtp_from_name
    if data.smtp_password:
        organization.set_smtp_password(data.smtp_password)
    elif data.smtp_password_clear or verbindung_geaendert:
        organization.set_smtp_password("")
    _save_organization(
        organization,
        update_fields=[
            "mail_sender_mode",
            "smtp_fallback_to_mandari",
            "smtp_host",
            "smtp_port",
            "smtp_username",
            "smtp_use_tls",
            "smtp_from_email",
            "smtp_from_name",
            "smtp_password_encrypted",
            "updated_at",
        ],
    )
    # Geänderte Einstellungen gelten sofort: eine Pause des bisherigen Servers aufheben
    from apps.common.mail.delivery import pause_aufheben

    pause_aufheben(str(organization.slug))
    return mode == "smtp" and not organization.smtp_host


def send_test_email(organization: Organization, recipient: str) -> str:
    """Testmail über den konfigurierten Versandweg senden (Issue #65); liefert die Erfolgsmeldung."""
    from apps.common import mail
    from apps.common.org_email import OrgMailError

    if not recipient:
        raise ServiceError("Ihr Benutzerkonto hat keine E-Mail-Adresse.")
    route = TEST_MAIL_ROUTES[test_mail_route(organization)]
    body = "\n".join(
        [
            "Hallo,",
            "",
            f"dies ist eine Testmail von {organization.name} über den Versandweg: {route}.",
            "Wenn diese Nachricht ankommt, funktioniert der konfigurierte Versand.",
            "",
            "Viele Grüße,",
            "mandari",
        ]
    )
    try:
        # Sofort: Die Oberfläche meldet, ob der konfigurierte Weg funktioniert
        ok = mail.send(
            kind="work.testmail",
            subject=f"Testmail: E-Mail-Versand von {organization.name}",
            body=body,
            to=[recipient],
            organization=organization,
            fail_silently=False,
            sofort=True,
        )
    except OrgMailError as exc:
        logger.warning("Testmail über Organisations-SMTP fehlgeschlagen (org=%s): %s", organization.slug, exc)
        raise ServiceError(
            "Testmail fehlgeschlagen: Der Versand über das eigene SMTP war nicht möglich "
            "(kein Fallback konfiguriert). Bitte Zugangsdaten prüfen."
        ) from exc
    except Exception as exc:  # noqa: BLE001 — Fehler verständlich anzeigen
        logger.warning("Testmail fehlgeschlagen (org=%s): %s", organization.slug, exc)
        raise ServiceError("Testmail fehlgeschlagen. Bitte Konfiguration prüfen.") from exc
    if not ok:
        raise ServiceError("Testmail konnte nicht versendet werden. Bitte Konfiguration prüfen.")
    return test_mail_message(recipient, test_mail_route(organization))


#: Versandwege der Testmail: Code -> Name für Meldungen
TEST_MAIL_ROUTES: dict[str, str] = {"smtp": "eigenes SMTP", "mandari": "mandari-Standard"}


def test_mail_route(organization: Organization) -> str:
    """Code des Versandwegs, über den Mails der Organisation jetzt gehen (``TEST_MAIL_ROUTES``)."""
    return "smtp" if organization.mail_sender_mode == "smtp" and organization.smtp_host else "mandari"


def test_mail_message(recipient: str, route: str) -> str:
    """Meldung nach dem Versand der Testmail."""
    return f"Testmail an {recipient} versendet (Versandweg: {TEST_MAIL_ROUTES.get(route, route)})."


@dataclass
class ApiSettingsInput:
    """Formulardaten der öffentlichen Fraktions-API."""

    is_enabled: bool
    show_location: bool
    show_agenda: bool
    past_days: str | None
    future_days: str | None
    cache_seconds: str | None
    allowed_origins_raw: str


def _bounded_int(raw: str | None, current: int, lo: int, hi: int) -> int:
    try:
        return max(lo, min(int(raw if raw is not None else current), hi))
    except (TypeError, ValueError):
        return current


def _log_api_event(organization: Organization, membership: Membership, access: Any, changes: dict[str, Any]) -> None:
    from apps.work.faction.audit import log_event

    cast(Any, log_event)(
        "api_settings_changed",
        access,
        organization=organization,
        membership=membership,
        is_internal=False,
        changes=changes,
    )


def save_api_settings(organization: Organization, membership: Membership, data: ApiSettingsInput) -> bool:
    """Alle API-Optionen speichern (auditiert); liefert, ob die API danach aktiv ist."""
    from apps.work.faction.models import FactionPublicApiAccess

    access = FactionPublicApiAccess.for_organization(organization)
    access.is_enabled = data.is_enabled
    access.show_location = data.show_location
    access.show_agenda = data.show_agenda
    access.past_days = _bounded_int(data.past_days, access.past_days, 0, 3650)
    access.future_days = _bounded_int(data.future_days, access.future_days, 1, 3650)
    access.cache_seconds = _bounded_int(data.cache_seconds, access.cache_seconds, 0, 86400)

    # CORS-Origins: nur http(s)-Ursprünge übernehmen
    origins = []
    for candidate in data.allowed_origins_raw.replace("\n", ",").split(","):
        candidate = candidate.strip().rstrip("/")
        if candidate.startswith(("https://", "http://")) and " " not in candidate:
            origins.append(candidate)
    access.allowed_origins = ", ".join(dict.fromkeys(origins))

    access.save(
        update_fields=[
            "is_enabled",
            "past_days",
            "future_days",
            "show_location",
            "show_agenda",
            "cache_seconds",
            "allowed_origins",
            "updated_at",
        ]
    )
    _log_api_event(
        organization,
        membership,
        access,
        {
            "is_enabled": access.is_enabled,
            "past_days": access.past_days,
            "future_days": access.future_days,
            "show_location": access.show_location,
            "show_agenda": access.show_agenda,
            "cache_seconds": access.cache_seconds,
            "allowed_origins": access.allowed_origins,
        },
    )
    return bool(access.is_enabled)


def regenerate_api_token(organization: Organization, membership: Membership) -> None:
    """API-Token erneuern — bisherige URLs werden sofort ungültig (auditiert)."""
    from apps.work.faction.models import FactionPublicApiAccess

    access = FactionPublicApiAccess.for_organization(organization)
    cast(Any, access).regenerate()
    _log_api_event(organization, membership, access, {"token": "erneuert"})


def save_registration_settings(
    organization: Organization,
    *,
    actor: Membership,
    enabled: bool,
    auto_approve: bool,
    domains_text: str,
    default_role_id: str,
) -> None:
    """
    Selbstregistrierungs-Einstellungen speichern (Domains eine pro Zeile, bereinigt).

    Die Standardrolle ist nie eine Administrator-Rolle und geht nicht über die Rechte der
    handelnden Person hinaus – sonst verliehe die Registrierung Rechte, die diese nicht vergeben darf.
    """
    default_role = selectors.find_role(organization, default_role_id) if default_role_id else None
    if default_role is not None:
        if default_role.is_admin:
            raise ServiceError("Die Administrator-Rolle kann nicht Standardrolle der Registrierung sein.")
        problem = _grant_problem(actor, [default_role])
        if problem is not None:
            raise ServiceError(problem)
    organization.registration_enabled = enabled
    organization.registration_auto_approve = auto_approve
    organization.registration_email_domains = [
        d.strip().lower().lstrip("@") for d in domains_text.splitlines() if d.strip()
    ]
    organization.registration_default_role = default_role
    _save_organization(
        organization,
        update_fields=[
            "registration_enabled",
            "registration_email_domains",
            "registration_auto_approve",
            "registration_default_role",
        ],
    )


def update_sign_in_security(organization: Organization, *, required: bool, idle_minutes: int | None = None) -> None:
    """Zwei-Faktor-Pflicht für alle Mitglieder ein- oder ausschalten und Leerlauf-Grenze der Verwaltung setzen.

    Die Administration, Mitglieder mit Verwaltungsrechten (Mitglieder, Rollen, Einstellungen, API-Zugänge) und
    Rollen mit „2FA erforderlich" sind unabhängig davon immer verpflichtet (apps/accounts/two_factor_policy.py).
    ``idle_minutes``: So lange ohne Eingabe bleiben Mitglieder mit Verwaltungsrechten angemeldet
    (apps/accounts/leerlauf.py); ``None`` lässt die Einstellung stehen.
    """
    fields = []
    if organization.require_2fa != required:
        organization.require_2fa = required
        fields.append("require_2fa")
    if idle_minutes is not None and organization.admin_idle_minutes != idle_minutes:
        organization.admin_idle_minutes = idle_minutes
        fields.append("admin_idle_minutes")
    if fields:
        _save_organization(organization, update_fields=fields)


def update_party_search(organization: Organization, *, listed: bool) -> None:
    """
    In der Suche der eigenen Partei auffindbar sein oder nicht (Teilen mit anderen Organisationen, Issue #582).

    Liegt in ``Organization.settings``; gelesen und geschrieben unter Sperre, damit andere Schlüssel der Einstellungen
    nicht aus einem älteren Stand zurückgeschrieben werden.
    """
    from apps.work.motions.organisationsfreigaben import IN_PARTEISUCHE

    with transaction.atomic():
        frisch = Organization.objects.select_for_update().get(pk=organization.pk)
        einstellungen = dict(frisch.settings or {})
        einstellungen[IN_PARTEISUCHE] = bool(listed)
        frisch.settings = einstellungen
        _save_organization(frisch, update_fields=["settings"])
    organization.settings = einstellungen


def update_trash_retention(organization: Organization, *, days: int | None) -> tuple[bool, int | None]:
    """
    Frist des Papierkorbs (Issue #1820): 30 oder 90 Tage, ``None`` = nie. Unter Sperre gelesen und geschrieben; eine
    kürzere Frist gilt ab jetzt (``Organization.papierkorb_frist_setzen``). Ergebnis: geändert (``False``, wenn sie
    schon galt) und die unter der Sperre gelesene bisherige Frist (fürs Protokoll).
    """
    with transaction.atomic():
        frisch = Organization.objects.select_for_update().get(pk=organization.pk)
        bisher = frisch.papierkorb_tage
        geaendert = frisch.papierkorb_frist_setzen(days, timezone.now())
        if geaendert:
            _save_organization(frisch, update_fields=["papierkorb_tage", "papierkorb_frist_seit"])
    organization.papierkorb_tage = frisch.papierkorb_tage
    organization.papierkorb_frist_seit = frisch.papierkorb_frist_seit
    return geaendert, bisher


def disconnect_ris(organization: Organization) -> bool:
    """Verbindung zur Verwaltung trennen; ``False``, wenn keine besteht."""
    from apps.work.motions import ris_submission

    connection = cast(Any, ris_submission).get_connection(organization)
    if connection is None:
        return False
    connection.is_active = False
    # Der Token einer anderen Installation (Issue #542) wird nicht mehr gebraucht und nicht aufbewahrt
    connection.token_encrypted = None
    connection.save(update_fields=["is_active", "token_encrypted"])
    return True


# ---------------------------------------------------------------------------
# Datenschutz, Profil, Konto
# ---------------------------------------------------------------------------


def start_data_export(organization: Organization, membership: Membership, export_format: str) -> DataExport:
    """DSGVO-Export asynchron anstoßen (kein Doppel-Export während eines laufenden)."""
    from apps.work.background_tasks import generate_dsgvo_export_task

    # Abgebrochene Exporte (Absturz, alle Versuche gescheitert) als fehlgeschlagen abschließen
    jetzt = timezone.now()
    DataExport.objects.filter(organization=organization, membership=membership, status="processing").exclude(
        started_at__gte=jetzt - DATA_EXPORT_STALE_AFTER
    ).update(status="failed", error_message=DATA_EXPORT_FAILED_MESSAGE, completed_at=jetzt)
    if selectors.has_active_export(organization, membership):
        raise ServiceError(
            "Es läuft bereits ein Export. Bitte warten Sie, bis dieser abgeschlossen ist.", message_levels.INFO
        )
    if export_format not in ("json", "pdf"):
        export_format = "json"
    export = DataExport.objects.create(organization=organization, membership=membership, export_format=export_format)
    cast(Any, generate_dsgvo_export_task).enqueue(str(export.id))
    return export


@transaction.atomic
def request_account_deletion(organization: Organization, membership: Membership, password: str) -> None:
    """
    Mitgliedschaft deaktivieren (Soft-Delete) nach Passwortprüfung; Eigentümer müssen zuvor übertragen.

    Offene Einladungen an die Person und von ihr verfallen wie beim Deaktivieren durch die Verwaltung.
    """
    user = membership.user
    if organization.owner == user:
        raise ServiceError(
            "Als Eigentümer müssen Sie zuerst die Eigentümerschaft übertragen, bevor Sie Ihr Konto löschen können."
        )
    if not user.check_password(password):
        raise ServiceError("Falsches Passwort.")
    # Unter Sperre neu lesen und nur den Zugang schreiben: Die Mitgliedschaft stammt vom Beginn der Anfrage, ihre
    # übrigen Spalten (etwa die Vereidigung) bleiben, wie sie in der Datenbank stehen
    _lock_membership(membership)
    membership.is_active = False
    # Ein altes Löschdatum (Rückfall auf ein älteres Image) darf hier nicht wieder scharf werden (Issue #1237)
    _clear_deletion(membership)
    schreiben.mitgliedschaft_speichern(
        membership, felder=["is_active", "deletion_scheduled_at", "deletion_reminder_days", "updated_at"]
    )
    _discard_open_invitations(organization, user)


def delete_export(export: DataExport) -> None:
    """Export samt Datei löschen."""
    cast(Any, export).delete_file()
    export.delete()


def update_profile(
    user: User, *, first_name: str, last_name: str, phone: str, avatar: UploadedFile[Any] | None
) -> None:
    """
    Profildaten und optional das Profilbild (JPG/PNG/WebP, max. 5 MB) speichern.

    Geschrieben werden nur diese Spalten. Das Konto stammt vom Beginn der Anfrage; ein vollständiges Speichern
    schriebe seinen übrigen Stand zurück (Passwort, Sperre, Plattformrechte), auch wenn er sich inzwischen geändert
    hat.
    """
    user.first_name = first_name
    user.last_name = last_name
    user.phone = phone
    felder = ["first_name", "last_name", "phone"]
    if avatar is not None:
        _pruefe_bild(avatar, "Profilbild")
        if user.avatar:
            user.avatar.delete(save=False)
        user.avatar = avatar
        felder.append("avatar")
    user.save(update_fields=felder)


def remove_avatar(user: User) -> bool:
    """Profilbild entfernen; ``False``, wenn keines vorhanden war. Geschrieben wird nur diese Spalte."""
    if not user.avatar:
        return False
    user.avatar.delete(save=False)
    user.avatar = None
    user.save(update_fields=["avatar"])
    return True


def regenerate_calendar_feed(user: User, token: str | None = None) -> str:
    """
    Neue persönliche iCal-Feed-URL (Issue #70); die bisherige wird sofort ungültig.

    Liefert die neue URL. Gespeichert ist nur der Hash des Tokens, die URL gibt es also nur jetzt. ``token`` erzeugt
    der Aufrufer, wenn er die URL selbst bilden will (Befehl ``work.calendar_feed.regenerate``), sonst ein neues.
    """
    from apps.work.faction.models import CalendarFeedToken

    feed = CalendarFeedToken.issue_for_user(user, token=token)
    return calendar_feed_url(str(feed.plain_token))


def calendar_feed_url(token: str) -> str:
    """Adresse des persönlichen iCal-Feeds zum Token (Issue #70)."""
    path = reverse("personal_calendar_feed", kwargs={"token": token})
    return f"{str(getattr(django_settings, 'SITE_URL', '')).rstrip('/')}{path}"


def save_profile_visibility(
    user: User, *, bio: str, show_email: bool, show_phone: bool, preferred_contact: str, contact_signal: str
) -> None:
    """Sichtbarkeits- und Kontaktangaben in ``User.settings["profile"]`` speichern (unter Sperre, Issue #1472)."""

    def profil_setzen(einstellungen: dict[str, Any]) -> None:
        profile = einstellungen.get("profile")
        profile = dict(profile) if isinstance(profile, dict) else {}
        profile["bio"] = bio[:500]
        profile["show_email"] = show_email
        profile["show_phone"] = show_phone
        profile["preferred_contact"] = preferred_contact
        profile["contact_signal"] = contact_signal[:100]
        einstellungen["profile"] = profile

    einstellungen_aendern(user, profil_setzen)


def save_followed_committees(organization: Organization, membership: Membership, committee_ids: list[str]) -> None:
    """„Meine Gremien“ setzen (nur Gremien der verknüpften Kommune(n))."""
    bodies = selectors.organization_bodies(organization)
    schreiben.gefolgte_gremien_zuordnen(membership, selectors.committees_by_ids(bodies, committee_ids))


# ---------------------------------------------------------------------------
# Benachrichtigungen
# ---------------------------------------------------------------------------


def ensure_notification_preferences(membership: Membership) -> NotificationPreference:
    """Benachrichtigungseinstellungen des Mitglieds holen oder anlegen."""
    from apps.work.notifications.models import NotificationPreference

    prefs, _ = NotificationPreference.objects.get_or_create(membership=membership)
    return prefs


def notification_preferences_from_form(form: Mapping[str, str]) -> dict[str, Any]:
    """
    Angaben des Formulars „Benachrichtigungen“ in der Form von :func:`update_notification_preferences`: alle
    angezeigten Arten (Issue #423); eine nicht angekreuzte Checkbox fehlt im POST und heißt „aus“.
    """
    from apps.work.notifications.models import CONFIGURABLE_TYPES

    if form.get("fassung") == "2":
        return _notification_preferences_from_matrix(form)
    angaben: dict[str, Any] = {
        "email_enabled": form.get("email_enabled") == "on",
        "email_digest": form.get("email_digest", "instant"),
        "quiet_hours_enabled": form.get("quiet_hours_enabled") == "on",
        "types": {
            ntype: {
                "in_app": form.get(f"type_{ntype}_in_app") == "on",
                "email": form.get(f"type_{ntype}_email") == "on",
            }
            for ntype in CONFIGURABLE_TYPES
        },
    }
    for feld in ("quiet_hours_start", "quiet_hours_end"):
        if form.get(feld):
            angaben[feld] = form.get(feld)
    return angaben


def _notification_preferences_from_matrix(form: Mapping[str, str]) -> dict[str, Any]:
    """
    Dasselbe für die Seite der Einstellungen (Issue #1987): E-Mail als eine Auswahl (``email_digest``, „never“
    schaltet sie aus und behält die Häufigkeit) und je Art die Wege „In mandari“, E-Mail und Push.

    Gesperrte Kästchen schickt der Browser nicht mit. Was gerade nicht wählbar ist, behält deshalb seinen Stand: E-Mail
    und Push einer Art ohne „In mandari“, alle E-Mail-Kästchen bei ausgeschalteten E-Mails, Push ohne Angebot
    (``mit_push``) oder solange es ganz ausgeschaltet ist (``push_enabled``).
    """
    from apps.work.notifications.models import CONFIGURABLE_TYPES, EIGENER_MAILWEG

    angaben: dict[str, Any] = {"quiet_hours_enabled": form.get("quiet_hours_enabled") == "on", "types": {}}
    wahl = form.get("email_digest", "")
    if wahl:
        angaben["email_enabled"] = wahl != "never"
        if wahl != "never":
            angaben["email_digest"] = wahl
    # Nur einschalten: Steht das Kästchen nicht auf der Seite, ist Push an
    push_einschalten = form.get("push_enabled") == "on"
    if push_einschalten:
        angaben["push_enabled"] = True
    mit_push = form.get("mit_push") == "1" or push_einschalten
    for feld in ("quiet_hours_start", "quiet_hours_end"):
        if form.get(feld):
            angaben[feld] = form[feld]
    for ntype in CONFIGURABLE_TYPES:
        wege = {"in_app": form.get(f"type_{ntype}_in_app") == "on"}
        if (wege["in_app"] or ntype in EIGENER_MAILWEG) and wahl != "never":
            wege["email"] = form.get(f"type_{ntype}_email") == "on"
        if wege["in_app"] and mit_push:
            wege["push"] = form.get(f"type_{ntype}_push") == "on"
        angaben["types"][ntype] = wege
    return angaben


def update_notification_preferences(membership: Membership, **angaben: Any) -> NotificationPreference:
    """
    Kanal-, Ruhezeit- und Typ-Einstellungen übernehmen; nur die genannten Angaben ändern sich. Beginn und Ende der
    Ruhezeit gelten nur bei eingeschalteter Ruhezeit. ``types`` nennt je Art ``in_app``, ``email`` und ``push``; Arten
    und Wege, die es nicht nennt, behalten ihren Stand (Issue #423).
    """
    from apps.work.notifications.models import KANAELE

    prefs = ensure_notification_preferences(membership)
    for feld in ("email_enabled", "email_digest", "push_enabled", "quiet_hours_enabled"):
        if feld in angaben:
            setattr(prefs, feld, angaben[feld])
    if prefs.quiet_hours_enabled:
        for feld in ("quiet_hours_start", "quiet_hours_end"):
            if angaben.get(feld):
                setattr(prefs, feld, angaben[feld])
    type_settings = dict(prefs.type_settings or {})
    for ntype, kanaele in dict(angaben.get("types") or {}).items():
        bisher = type_settings.get(ntype)
        neu = dict(bisher) if isinstance(bisher, dict) else {}
        neu.update({kanal: bool(wert) for kanal, wert in dict(kanaele).items() if kanal in KANAELE})
        type_settings[ntype] = neu
    prefs.type_settings = type_settings
    prefs.save()
    # Schon Vorgemerktes folgt der neuen Einstellung (Issue #1987)
    from apps.work.notifications.zustellung import neu_planen

    neu_planen(membership)
    return prefs


def save_notification_preferences(membership: Membership, form: Mapping[str, str]) -> NotificationPreference:
    """Kanal-, Ruhezeit- und Typ-Einstellungen aus dem Formular übernehmen."""
    return update_notification_preferences(membership, **notification_preferences_from_form(form))


# ---------------------------------------------------------------------------
# Abwesenheiten
# ---------------------------------------------------------------------------


@dataclass
class AbsenceInput:
    """Formulardaten einer Abwesenheit."""

    start_date: str | None
    end_date: str | None
    reason: str = ""
    deputy_id: str | None = None
    auto_decline_meetings: bool = False
    notify_deputy: bool = False


def _parse_absence_dates(data: AbsenceInput) -> tuple[date, date]:
    if not data.start_date or not data.end_date:
        raise ServiceError("Von- und Bis-Datum sind erforderlich.")
    try:
        start = datetime.strptime(data.start_date, "%Y-%m-%d").date()
        end = datetime.strptime(data.end_date, "%Y-%m-%d").date()
    except ValueError as exc:
        raise ServiceError("Ungültiges Datumsformat.") from exc
    if end < start:
        raise ServiceError("Das Enddatum muss nach dem Startdatum liegen.")
    return start, end


def _auto_decline_meetings(organization: Organization, membership: Membership, start: date, end: date) -> None:
    """
    Fraktionssitzungen im Abwesenheitszeitraum als entschuldigt eintragen: Sitzungen der Arten, zu deren Teilnehmenden
    das Mitglied gehört, und Sitzungen, zu denen es eingeladen ist (Sitzungsarten, Issue #1239). Eine neue Anwesenheit
    machte sonst eine Sitzung „nur für Teilnehmende“ für das Mitglied sichtbar.
    """
    try:
        from apps.work.faction.models import FactionAttendance, FactionMeeting
        from apps.work.faction.sitzungsarten import arten_mit_teilnahme

        meetings = FactionMeeting.objects.filter(
            Q(meeting_type__in=arten_mit_teilnahme(membership).values("pk")) | Q(attendances__membership=membership),
            organization=organization,
            start__date__range=(start, end),
            status__in=["draft", "planned", "invited"],
        ).distinct()
        for meeting in meetings:
            FactionAttendance.objects.update_or_create(
                meeting=meeting, membership=membership, defaults={"status": "excused"}
            )
    except Exception as exc:  # noqa: BLE001 — Abwesenheit bleibt auch ohne Absagen gespeichert
        logger.error(f"Failed to auto-decline meetings: {exc}")


@transaction.atomic
def create_absence(organization: Organization, membership: Membership, data: AbsenceInput) -> MemberAbsence:
    """Abwesenheit eintragen, optional Sitzungen absagen und Stellvertretung benachrichtigen."""
    start, end = _parse_absence_dates(data)
    deputy = selectors.find_active_member(organization, data.deputy_id) if data.deputy_id else None
    if data.deputy_id and deputy is None:
        # Die gewählte Person steht nicht (mehr) zur Wahl, etwa inzwischen deaktiviert oder nur noch Gastzugang: nicht
        # still ohne Vertretung speichern, sonst verlässt sich die abwesende Person auf eine Weiterleitung, die es nicht gibt
        raise ServiceError(
            "Die gewählte Stellvertretung steht nicht mehr zur Wahl. Bitte wählen Sie eine andere Person."
        )

    absence = MemberAbsence.objects.create(
        organization=organization,
        membership=membership,
        start_date=start,
        end_date=end,
        reason=data.reason,
        deputy=deputy,
        auto_decline_meetings=data.auto_decline_meetings,
        notify_deputy=data.notify_deputy,
    )
    if data.auto_decline_meetings:
        _auto_decline_meetings(organization, membership, start, end)

    if deputy and data.notify_deputy:
        _hub().send(
            recipient=deputy,
            notification_type=_notification_types().ABSENCE_DEPUTY,
            title="Stellvertretung zugewiesen",
            message=(
                f"{display_name(membership.user)} hat Sie als Stellvertreter eingetragen "
                f"({start.strftime('%d.%m.')} – {end.strftime('%d.%m.%Y')})."
            ),
            link=f"/work/{organization.slug}/profile/absence/",
            actor=membership,
        )
    return absence


def cancel_absence(organization: Organization, membership: Membership, absence_id: Any) -> None:
    """Eigene Abwesenheit stornieren."""
    absence = selectors.get_absence_or_404(organization, membership, absence_id)
    absence.is_active = False
    absence.save()


# ---------------------------------------------------------------------------
# Rollen
# ---------------------------------------------------------------------------


@dataclass
class RoleInput:
    """Formulardaten einer Rolle."""

    name: str
    description: str = ""
    color: str = ""
    priority_raw: str = ""
    is_admin: bool = False
    require_2fa: bool = False
    permission_codes: list[str] = field(default_factory=list)


def _known_codes(codes: list[str]) -> set[str]:
    """Nur Codenames, die es als Berechtigung gibt (unbekannte vergibt ``permissions_by_codenames`` nicht)."""
    return set(selectors.permissions_by_codenames(codes).values_list("codename", flat=True))


def _priority(raw: str, fallback: int) -> int:
    return min(max(int(raw or fallback), 0), 100)


def _color(raw: str, fallback: str) -> str:
    return raw if HEX_COLOR_RE.match(raw) else fallback


def _ensure_role_change_allowed(actor: Membership, *, role: Role | None, is_admin: bool, added_codes: set[str]) -> None:
    """
    Rollenverwaltung ohne Administrator-Rolle: keine Administrator-Rollen anlegen oder
    bearbeiten, nicht die eigene Rolle ändern, keine Rechte über die eigenen hinaus vergeben.
    """
    if _is_admin(actor):
        return
    if is_admin or (role is not None and role.is_admin):
        raise ServiceError("Administrator-Rollen können nur Administratoren anlegen oder bearbeiten.")
    if role is not None and actor.roles.filter(id=role.id).exists():
        raise ServiceError("Die eigene Rolle können nur Administratoren ändern.")
    if _exceeds_own_rights(actor, added_codes):
        raise ServiceError("Sie können einer Rolle keine Rechte geben, die Sie selbst nicht haben.")


@transaction.atomic
def create_role(organization: Organization, data: RoleInput, actor: Membership) -> Role:
    """Rolle anlegen (Name je Organisation eindeutig); Berechtigungen nur für Nicht-Admin-Rollen."""
    if not data.name:
        raise ServiceError("Der Name ist erforderlich.")
    if selectors.role_name_exists(organization, data.name):
        raise ServiceError(f"Eine Rolle mit dem Namen '{data.name}' existiert bereits.")
    _ensure_role_change_allowed(
        actor, role=None, is_admin=data.is_admin, added_codes=_known_codes(data.permission_codes)
    )
    role = schreiben.rolle_anlegen(
        organization,
        name=data.name,
        description=data.description,
        color=_color(data.color, "#6b7280"),
        priority=_priority(data.priority_raw, 50),
        is_admin=data.is_admin,
        require_2fa=data.require_2fa,
        is_system_role=False,
    )
    if data.permission_codes and not role.is_admin:
        role.permissions.set(selectors.permissions_by_codenames(data.permission_codes))
    audit.log_role("create", role, None, audit.role_state(role), actor=actor)
    return role


@transaction.atomic
def update_role(organization: Organization, role: Role, data: RoleInput, actor: Membership) -> None:
    """Rolle aktualisieren; bei Systemrollen bleiben is_admin und Priorität unverändert."""
    if not data.name:
        raise ServiceError("Der Name ist erforderlich.")
    if selectors.role_name_exists(organization, data.name, exclude_id=role.id):
        raise ServiceError(f"Eine Rolle mit dem Namen '{data.name}' existiert bereits.")
    _ensure_role_change_allowed(
        actor,
        role=role,
        is_admin=data.is_admin and not role.is_system_role,
        added_codes=_known_codes(data.permission_codes) - selectors.role_permission_codes(role),
    )
    if (
        role.is_admin
        and not role.is_system_role
        and not data.is_admin
        and not _other_admins_exist(organization, role=role)
    ):
        raise ServiceError("Mindestens ein Administrator muss bleiben.")
    before = audit.role_state(role)
    role.name = data.name
    role.description = data.description
    role.color = _color(data.color, role.color)
    role.require_2fa = data.require_2fa
    if not role.is_system_role:
        role.is_admin = data.is_admin
        role.priority = _priority(data.priority_raw, role.priority)
    role.save()
    if role.is_admin:
        role.permissions.clear()
    else:
        role.permissions.set(selectors.permissions_by_codenames(data.permission_codes))
    audit.log_role("update", role, before, audit.role_state(role), actor=actor)


@transaction.atomic
def delete_role(role: Role) -> str:
    """Rolle löschen — keine Systemrollen, keine zugewiesenen Rollen; liefert den Namen."""
    if role.is_system_role:
        raise ServiceError("Systemrollen können nicht gelöscht werden.")
    member_count = role.memberships.count()
    if member_count > 0:
        raise ServiceError(
            f"Die Rolle '{role.name}' ist noch {member_count} Mitglied(ern) zugewiesen. "
            "Entfernen Sie zuerst die Zuweisungen."
        )
    name = str(role.name)  # verschlüsseltes Feld, im Typ Any
    audit.log_role("delete", role, audit.role_state(role), None)
    role.delete()
    return name


@transaction.atomic
def reset_role(role: Role, actor: Membership) -> bool:
    """Standard-Rolle auf ihre Definition aus setup_roles zurücksetzen (Rechte-Invariante wie beim Bearbeiten)."""
    definition = cast(Any, Role).get_default_definition(role.name)
    if definition is None:
        return False
    _ensure_role_change_allowed(
        actor,
        role=role,
        is_admin=bool(definition.get("is_admin")),
        added_codes=set(definition.get("permissions", [])) - selectors.role_permission_codes(role),
    )
    before = audit.role_state(role)
    reset = bool(role.reset_to_default())
    if reset:
        audit.log_role("update", role, before, audit.role_state(role), actor=actor, reason="auf Standard zurückgesetzt")
    return reset


def restore_default_roles(organization: Organization) -> list[Role]:
    """Fehlende Standard-Rollen anlegen (Berechtigungskatalog vorher synchronisieren)."""
    cast(Any, Permission).sync_permissions()
    created = cast("list[Role]", Role.restore_missing_default_roles(organization))
    for role in created:
        audit.log_role("create", role, None, audit.role_state(role), reason="Standardrolle ergänzt")
    return created


# ---------------------------------------------------------------------------
# Organisationseinstellungen
# ---------------------------------------------------------------------------


def update_general_settings(
    organization: Organization,
    *,
    name: str,
    description: str,
    primary_color: str,
    logo: UploadedFile[Any] | None,
    remove_logo: bool,
    secondary_color: str = "",
) -> None:
    """
    Name, Beschreibung, Farben und Logo (JPG/PNG/WebP, max. 5 MB) speichern. Leere oder ungültige Farben lassen die
    bisherige stehen (die Zweitfarbe ist seit Issue #1230 in Work bearbeitbar).
    """
    if not name:
        raise ServiceError("Der Name darf nicht leer sein.")
    organization.name = name
    organization.description = description
    # Farben und Logo stehen nur in der Feldliste, wenn dieser Aufruf sie ändert: Sonst schriebe er den Stand vom
    # Beginn der Anfrage zurück, etwa den Pfad eines Logos, das eine zweite Person gerade ersetzt hat.
    felder = ["name", "description", "updated_at"]
    if primary_color and HEX_COLOR_RE.match(primary_color):
        organization.primary_color = primary_color
        felder.append("primary_color")
    if secondary_color and HEX_COLOR_RE.match(secondary_color):
        organization.secondary_color = secondary_color
        felder.append("secondary_color")
    altes_logo = str(organization.logo.name or "")
    speicher = organization.logo.storage
    if logo is not None:
        _pruefe_bild(logo, "Logo")
        organization.logo = logo
        felder += ["logo", "logo_schluessel"]  # das Logo liegt verschlüsselt, sein Datenschlüssel gehört dazu
    if remove_logo and organization.logo:
        organization.logo = None  # leert beim Speichern auch den Datenschlüssel
        felder += ["logo", "logo_schluessel"]
    _save_organization(organization, update_fields=felder)
    if altes_logo and altes_logo != str(organization.logo.name or ""):
        # Erst wenn das neue Logo samt Schlüssel gespeichert ist: Scheitert das Verschlüsseln oder die Datenbank,
        # zeigt die Organisation weiter auf ihr bisheriges Logo
        transaction.on_commit(lambda: speicher.delete(altes_logo))


def update_contact_settings(
    organization: Organization, *, contact_email: str, contact_phone: str, website: str, address: str
) -> None:
    """Kontaktdaten speichern (E-Mail und Website werden validiert)."""
    if contact_email:
        try:
            EmailValidator()(contact_email)
        except ValidationError as exc:
            raise ServiceError("Ungueltige E-Mail-Adresse.") from exc
    if website:
        try:
            URLValidator()(website)
        except ValidationError as exc:
            raise ServiceError("Ungueltige Website-URL.") from exc
    organization.contact_email = contact_email
    organization.contact_phone = contact_phone
    organization.website = website
    organization.address = address
    _save_organization(
        organization, update_fields=["contact_email", "contact_phone", "website", "address", "updated_at"]
    )


#: Schalter der Fraktionssitzungen: fehlt das Feld im Formular, ist der Schalter aus
FACTION_SETTINGS_SWITCHES = (
    "auto_create_approval_item",
    "link_previous_meeting",
    "protocol_revision_safe",
    "auto_lock_protocol_on_complete",
    "require_protocol_approval",
)
#: Vorlagen aus dem RIS vorschlagen und durch die Gremien weiterführen (Issues #1826, #1839): Standard an, für alle Arten
FACTION_RIS_SWITCHES = ("ris_proposals", *DURCHLAUF_SCHALTER)
#: Felder, die die Einstellungsseite einzeln speichert (Issue #1071, sofort speichern); ``publish_protocols`` nur mit
#: ``protocols.publish``
FACTION_SETTINGS_FIELDS = frozenset(
    {
        *FACTION_SETTINGS_SWITCHES,
        "invitation_mode",
        "invitation_dispatch",
        "invitation_lead_hours",
        "agenda_reminder_enabled",
        "agenda_reminder_hours",
        "meeting_reminder_enabled",
        "meeting_reminder_hours",
        "protocol_dispatch",
        "protocol_dispatch_delay_hours",
        "quorum_rule",
        "first_agenda_title_with_previous",
        "first_agenda_title_no_previous",
        "first_agenda_description",
        "publish_protocols",
        *FACTION_RIS_SWITCHES,
    }
)


def _hours(form: Mapping[str, str], key: str, lowest: int, highest: int, label: str, strict: bool) -> int | None:
    """
    Stundenfeld lesen. Wie bisher (Formular als Ganzes): ungültige Werte bleiben unbeachtet, Werte außerhalb der
    Grenzen werden begrenzt. Beim Speichern einzelner Felder (``strict``) meldet die Seite beides als Fehler, sonst
    stünde im Feld etwas anderes als gespeichert.
    """
    try:
        value = int(form.get(key, ""))
    except (TypeError, ValueError):
        if strict:
            raise ServiceError(f"{label}: bitte eine ganze Zahl von {lowest} bis {highest} eingeben.") from None
        return None
    if strict and not lowest <= value <= highest:
        raise ServiceError(f"{label}: bitte eine ganze Zahl von {lowest} bis {highest} eingeben.")
    return max(lowest, min(value, highest))


def _choice(form: Mapping[str, str], key: str, choices: Any, strict: bool) -> str | None:
    value = form.get(key, "")
    if value in choices:
        return value
    if strict:
        raise ServiceError("Ungültige Auswahl.")
    return None


def _apply_faction_settings(
    organization: Organization,
    membership: Membership,
    form: Mapping[str, str],
    wanted: set[str] | None,
    strict: bool,
) -> None:
    """Felder aus ``wanted`` (alle bei ``None``) in die Einstellungen der Organisation übernehmen, ohne zu speichern."""

    def want(key: str) -> bool:
        return wanted is None or key in wanted

    settings = organization.settings or {}
    faction_settings = settings.get("faction", {})
    # Erinnerung an die Sitzung (Issue #1071): Fehlt das Stundenfeld im Formular, bleibt sie, wie
    # sie ist.
    meeting_reminder_in_form = wanted is not None or "meeting_reminder_hours" in form
    _apply_faction_fields(
        faction_settings, form, want, strict, before=faction_settings, meeting_reminder_in_form=meeting_reminder_in_form
    )

    # Vorlagen aus dem RIS (Issues #1826, #1839): Standard an, gilt für die ganze Organisation. Ein Formular ohne das Feld
    # (Schnittstelle, Stand vor 0.16) ändert es nicht.
    for schalter in FACTION_RIS_SWITCHES:
        if (wanted is not None and schalter in wanted) or (wanted is None and schalter in form):
            faction_settings[schalter] = form.get(schalter) == "on"

    settings["faction"] = faction_settings
    organization.settings = settings
    # Öffentliche Protokolle (Opt-in): nur mit protocols.publish änderbar
    if want("publish_protocols") and membership.has_permission("protocols.publish"):
        organization.publish_protocols = form.get("publish_protocols") == "on"


def _apply_faction_fields(
    faction_settings: dict[str, Any],
    form: Mapping[str, str],
    want: Callable[[str], bool],
    strict: bool,
    *,
    before: Mapping[str, Any],
    meeting_reminder_in_form: bool,
) -> None:
    """
    Gewünschte Felder (``want``) aus dem Formular in ``faction_settings`` schreiben: die Einstellungen der Organisation
    oder die Übersteuerung einer Sitzungsart (Issue #1240). ``before`` sind die bis dahin wirksamen Einstellungen; an
    ihnen misst sich, ob der Protokollversand gerade eingeschaltet wird.
    """
    from apps.common.quorum import QUORUM_RULES
    from apps.work.faction.invitations import (
        AGENDA_REMINDER_MAX_HOURS,
        INVITATION_DISPATCH_MODES,
        INVITATION_MODES,
        MEETING_REMINDER_MAX_HOURS,
    )
    from apps.work.faction.protocol_dispatch import PROTOCOL_DISPATCH_MAX_DELAY_HOURS, PROTOCOL_DISPATCH_MODES

    for key in FACTION_SETTINGS_SWITCHES:
        if want(key):
            faction_settings[key] = form.get(key) == "on"

    # Einladungslogik je Organisation (Issue #62)
    if want("invitation_mode"):
        invitation_mode = _choice(form, "invitation_mode", INVITATION_MODES, strict)
        if invitation_mode is not None:
            faction_settings["invitation_mode"] = invitation_mode
    if want("invitation_dispatch"):
        invitation_dispatch = _choice(form, "invitation_dispatch", INVITATION_DISPATCH_MODES, strict)
        if invitation_dispatch is not None:
            faction_settings["invitation_dispatch"] = invitation_dispatch
    if want("invitation_lead_hours"):
        lead_hours = _hours(form, "invitation_lead_hours", 1, 24 * 60, "Einladungsvorlauf", strict)
        if lead_hours is not None:
            faction_settings["invitation_lead_hours"] = lead_hours

    # Erinnerung zum Eintragen von TOPs (Issue #871): Standard aus
    if want("agenda_reminder_enabled"):
        faction_settings["agenda_reminder_enabled"] = form.get("agenda_reminder_enabled") == "on"
    if want("agenda_reminder_hours"):
        reminder_hours = _hours(
            form, "agenda_reminder_hours", 1, AGENDA_REMINDER_MAX_HOURS, "Erinnerung zum Eintragen von TOPs", strict
        )
        if reminder_hours is not None:
            faction_settings["agenda_reminder_hours"] = reminder_hours

    # Erinnerung an die Sitzung (Issue #1071): Standard an, 48 Stunden vor Beginn
    if want("meeting_reminder_enabled") and meeting_reminder_in_form:
        faction_settings["meeting_reminder_enabled"] = form.get("meeting_reminder_enabled") == "on"
    if want("meeting_reminder_hours") and meeting_reminder_in_form:
        meeting_hours = _hours(
            form, "meeting_reminder_hours", 1, MEETING_REMINDER_MAX_HOURS, "Erinnerung an die Sitzung", strict
        )
        if meeting_hours is not None:
            faction_settings["meeting_reminder_hours"] = meeting_hours

    # Automatischer Protokollversand (Issue #871): Standard aus. Beim Einschalten zählt erst, was danach
    # fällig wird – ältere Protokolle gehen nicht nachträglich raus.
    if want("protocol_dispatch"):
        protocol_dispatch = _choice(form, "protocol_dispatch", PROTOCOL_DISPATCH_MODES, strict)
        if protocol_dispatch is not None:
            was_off = before.get("protocol_dispatch", "off") not in ("after_completion", "after_approval")
            faction_settings["protocol_dispatch"] = protocol_dispatch
            if protocol_dispatch != "off" and (was_off or not before.get("protocol_dispatch_since")):
                faction_settings["protocol_dispatch_since"] = timezone.now().isoformat()
    if want("protocol_dispatch_delay_hours"):
        delay_hours = _hours(
            form, "protocol_dispatch_delay_hours", 0, PROTOCOL_DISPATCH_MAX_DELAY_HOURS, "Protokollversand", strict
        )
        if delay_hours is not None:
            faction_settings["protocol_dispatch_delay_hours"] = delay_hours

    # Beschlussfähigkeit (Issue #69): nur Datenfeld/Erweiterungspunkt
    if want("quorum_rule"):
        quorum_rule = _choice(form, "quorum_rule", QUORUM_RULES, strict)
        if quorum_rule is not None:
            faction_settings["quorum_rule"] = quorum_rule

    for key in ("first_agenda_title_with_previous", "first_agenda_title_no_previous", "first_agenda_description"):
        if want(key):
            faction_settings[key] = form.get(key, "").strip()


def save_faction_settings(
    organization: Organization,
    membership: Membership,
    form: Mapping[str, str],
    fields: Iterable[str] | None = None,
) -> None:
    """
    Workflow-, Einladungs-, Beschlussfähigkeits- und Titel-Einstellungen der Fraktionssitzungen speichern.

    Ohne ``fields`` wie bisher das ganze Formular (fehlende Schalter sind aus). Mit ``fields`` nur diese Felder
    (Issue #1071: die Einstellungsseite speichert jede Änderung sofort); alle anderen Einstellungen bleiben, wie sie
    in der Datenbank stehen, auch wenn eine zweite Person gleichzeitig etwas anderes ändert. Ungültige Werte melden
    dann einen ``ServiceError``, statt still übergangen oder begrenzt zu werden.

    Beide Wege lesen die Organisation unter Sperre neu und schreiben nur die Einstellungen der Fraktionssitzungen:
    Alle übrigen Spalten der Organisation bleiben, wie sie in der Datenbank stehen.
    """
    wanted: set[str] | None = None
    if fields is not None:
        wanted = {f for f in fields if f}
        if not wanted or wanted - FACTION_SETTINGS_FIELDS:
            raise ServiceError("Unbekannte Einstellung.")
        if "publish_protocols" in wanted and not membership.has_permission("protocols.publish"):
            raise ServiceError("Öffentliche Protokolle ändern nur Personen mit dem Recht „Protokolle veröffentlichen“.")
    with transaction.atomic():
        locked = Organization.objects.select_for_update().get(pk=organization.pk)
        _apply_faction_settings(locked, membership, form, wanted, strict=wanted is not None)
        _save_organization(locked, update_fields=["settings", "publish_protocols", "updated_at"])
    organization.settings = locked.settings
    organization.publish_protocols = locked.publish_protocols
    if wanted is None or "link_previous_meeting" in wanted:
        _protokollkette_ordnen(organization)


def _protokollkette_ordnen(organization: Organization, meeting_type: FactionMeetingType | None = None) -> None:
    """
    „Sitzungen automatisch verketten“ gilt sofort für alle Sitzungen, die noch nicht begonnen haben (Issue #1297):
    alle Arten der Organisation oder nur die angegebene. Die Einstellung ist dann schon gespeichert; scheitert das
    Ordnen, holt der stündliche Erzeugungslauf es nach (``kette.alle_ordnen``).
    """
    from apps.work.faction import kette

    try:
        if meeting_type is None:
            kette.organisation_ordnen(organization.pk)
        else:
            kette.ordnen(organization.pk, meeting_type.pk)
    except Exception:
        logger.exception("Protokollkette nach geänderter Einstellung nicht geordnet (organization=%s)", organization.pk)


#: Felder, die eine Sitzungsart übersteuern kann (Issue #1240): alle der Einstellungsseite außer den öffentlichen
#: Protokollen und den Vorschlägen aus dem RIS, die für die ganze Organisation gelten
MEETING_TYPE_SETTINGS_FIELDS = FACTION_SETTINGS_FIELDS - {"publish_protocols", *FACTION_RIS_SWITCHES}


def save_meeting_type_settings(
    meeting_type: FactionMeetingType,
    form: Mapping[str, str],
    fields: Iterable[str] = (),
    *,
    inherit: Iterable[str] = (),
) -> None:
    """
    Regeln einer Sitzungsart speichern (Issue #1240): Die Felder aus ``fields`` übersteuern mit den Werten aus ``form``
    die Einstellungen der Organisation, die Felder aus ``inherit`` gelten wieder „wie die Organisation“.

    Geprüft und gespeichert wird feldweise wie auf der Einstellungsseite der Organisation (ungültige Werte melden einen
    ``ServiceError``); alle anderen Felder der Art bleiben, wie sie in der Datenbank stehen. Schaltet die Art den
    Protokollversand ein, zählt wie bei der Organisation erst, was danach fällig wird. Rechte prüft der Aufrufer.
    """
    from apps.work.faction.models import FactionMeetingType
    from apps.work.faction.regeln import einstellungen

    wanted = {f for f in fields if f}
    erben = {f for f in inherit if f}
    if not (wanted or erben) or (wanted | erben) - MEETING_TYPE_SETTINGS_FIELDS:
        raise ServiceError("Unbekannte Einstellung.")
    if wanted & erben:
        raise ServiceError("Eine Einstellung kann nicht zugleich übersteuert und übernommen werden.")
    with transaction.atomic():
        locked = FactionMeetingType.objects.select_for_update().select_related("organization").get(pk=meeting_type.pk)
        overrides: dict[str, Any] = dict(locked.settings) if isinstance(locked.settings, dict) else {}
        _apply_faction_fields(
            overrides, form, wanted.__contains__, True, before=einstellungen(locked), meeting_reminder_in_form=True
        )
        for key in erben:
            overrides.pop(key, None)
            if key == "protocol_dispatch":
                # Wie die Organisation: dann auch ab ihrem Einschaltzeitpunkt
                overrides.pop("protocol_dispatch_since", None)
        locked.settings = overrides
        locked.save(update_fields=["settings"])
    meeting_type.settings = locked.settings
    if "link_previous_meeting" in wanted | erben:
        _protokollkette_ordnen(locked.organization, locked)


def faction_settings_with_defaults(
    organization: Organization, meeting_type: FactionMeetingType | None = None
) -> dict[str, Any]:
    """
    Aktuelle Einstellungen der Sitzungen, fehlende Schlüssel mit Standardwerten ergänzt: die der Organisation, mit
    ``meeting_type`` die wirksamen dieser Sitzungsart (Standardwerte, Organisation, Art; Issue #1240).
    """
    from apps.work.faction.regeln import wirksame_einstellungen

    return wirksame_einstellungen(meeting_type if meeting_type is not None else organization)


# -- Sitzungsreihen + Ausfallregeln (Issue #61) -------------------------------


@dataclass
class ScheduleInput:
    """Formulardaten einer Sitzungsreihe."""

    name: str
    time: str
    weekday_raw: str = "0"
    duration_raw: str = "120"
    recurrence: str = "weekly"
    default_location: str = ""
    default_video_link: str = ""
    automation: ScheduleAutomationInput | None = None


@dataclass
class ScheduleAutomationInput:
    """Automatik einer Sitzungsreihe (Issue #871): Zu- und Absagen, automatische Einladung."""

    rsvp_enabled: bool = False
    auto_invite: bool = False
    invite_weekday_raw: str = ""
    invite_time_raw: str = ""


def schedule_automation_from_form(form: Mapping[str, str]) -> ScheduleAutomationInput:
    """Automatik der Reihe aus dem Formular (Issue #871); fehlende Checkboxen bedeuten „aus“."""
    return ScheduleAutomationInput(
        rsvp_enabled=form.get("rsvp_enabled") == "on",
        auto_invite=form.get("auto_invite") == "on",
        invite_weekday_raw=(form.get("auto_invite_weekday") or "").strip(),
        invite_time_raw=(form.get("auto_invite_time") or "").strip(),
    )


def _parse_automation(data: ScheduleAutomationInput) -> dict[str, Any]:
    """Automatik-Felder prüfen; automatische Einladung braucht Wochentag und Uhrzeit."""
    from datetime import time as _time

    from apps.work.faction.models import FactionMeetingSchedule

    weekday: int | None = None
    at_time: _time | None = None
    if data.invite_weekday_raw:
        try:
            weekday = int(data.invite_weekday_raw)
        except ValueError as exc:
            raise ServiceError("Ungültiger Wochentag für die Einladung.") from exc
        if weekday not in dict(FactionMeetingSchedule.WEEKDAY_CHOICES):
            raise ServiceError("Ungültiger Wochentag für die Einladung.")
    if data.invite_time_raw:
        try:
            at_time = _time.fromisoformat(data.invite_time_raw)
        except ValueError as exc:
            raise ServiceError("Ungültige Uhrzeit für die Einladung.") from exc
    if data.auto_invite and (weekday is None or at_time is None):
        raise ServiceError("Für die automatische Einladung bitte Wochentag und Uhrzeit angeben.")
    return {
        "rsvp_enabled": data.rsvp_enabled,
        "auto_invite": data.auto_invite,
        "auto_invite_weekday": weekday,
        "auto_invite_time": at_time,
    }


def add_schedule(organization: Organization, data: ScheduleInput) -> FactionMeetingSchedule:
    """Sitzungsreihe anlegen; Termine werden automatisch erzeugt."""
    from apps.work.faction.models import FactionMeetingSchedule

    if not data.name or not data.time:
        raise ServiceError("Name und Uhrzeit sind erforderlich.")
    try:
        weekday = int(data.weekday_raw)
        duration = max(15, int(data.duration_raw or 120))
    except ValueError as exc:
        raise ServiceError("Ungültige Eingaben.") from exc
    recurrence = data.recurrence if data.recurrence in dict(FactionMeetingSchedule.RECURRENCE_CHOICES) else "weekly"
    if weekday not in dict(FactionMeetingSchedule.WEEKDAY_CHOICES):
        weekday = 0
    automation = _parse_automation(data.automation or ScheduleAutomationInput())
    from apps.work.faction.services import safe_link_url

    if data.default_video_link and not safe_link_url(data.default_video_link):
        raise ServiceError("Bitte den Videolink als vollständige Adresse mit https:// angeben.")
    schedule = FactionMeetingSchedule.objects.create(
        organization=organization,
        name=data.name,
        recurrence=recurrence,
        weekday=weekday,
        time=data.time,
        duration_minutes=duration,
        default_location=data.default_location,
        default_video_link=data.default_video_link,
        **automation,
    )
    _generate_schedule_now(schedule)
    return schedule


@transaction.atomic
def update_schedule_automation(
    organization: Organization, schedule_id: Any, data: ScheduleAutomationInput
) -> tuple[FactionMeetingSchedule, int]:
    """
    Automatik einer Sitzungsreihe speichern (Issue #871).

    Zu- und Absagen gelten auch für die schon angelegten, noch nicht eingeladenen Termine der Reihe;
    die automatische Einladung rechnet ohnehin je Sitzung aus der Reihe. Liefert die Reihe und die Zahl
    der angepassten Termine.
    """
    from apps.work.faction.models import FactionMeeting

    schedule = _schedule(organization, schedule_id)
    automation = _parse_automation(data)
    for name, value in automation.items():
        setattr(schedule, name, value)
    # Nur die Automatik-Felder schreiben: Ein gleichzeitiger Erzeugungslauf rückt generated_until vor;
    # ein volles save() schriebe den alten Stand zurück und gelöschte Termine kämen wieder
    schedule.save(update_fields=list(automation))
    updated = 0
    for meeting in FactionMeeting.objects.filter(
        schedule=schedule,
        start__gt=timezone.now(),
        status__in=["draft", "planned"],
        invitation_sent=False,
    ).exclude(rsvp_enabled=schedule.rsvp_enabled):
        meeting.rsvp_enabled = schedule.rsvp_enabled
        meeting.save(update_fields=["rsvp_enabled", "updated_at"])
        updated += 1
    return schedule, updated


def _generate_schedule_now(schedule: FactionMeetingSchedule) -> None:
    """
    Termine der Reihe sofort erzeugen (Issue #896), nicht erst beim stündlichen Zeitplanlauf.

    Erst nach dem Speichern der Änderung: Die Sperre je Reihe schützt vor doppeltem Anlegen nur, wenn der
    Zeitplanlauf die schon gespeicherten Termine und den Wasserstand sieht.
    """
    from apps.work.faction.generation import generate_meetings_now

    transaction.on_commit(lambda: generate_meetings_now(schedule))


def _schedule(organization: Organization, schedule_id: Any) -> FactionMeetingSchedule:
    schedule = selectors.find_schedule(organization, schedule_id)
    if schedule is None:
        raise ServiceError("Sitzungsreihe nicht gefunden.")
    return schedule


def _schedule_or_error(organization: Organization, schedule_id: Any) -> FactionMeetingSchedule:
    """Wie ``_schedule``, ungültige Kennungen inbegriffen."""
    try:
        return _schedule(organization, schedule_id)
    except (ValidationError, ValueError) as exc:
        raise ServiceError("Sitzungsreihe nicht gefunden.") from exc


def plan_schedule_change(organization: Organization, form: Mapping[str, str]) -> Any:
    """
    Vorschau „Sitzungsreihe bearbeiten“ (Issue #1071): was die Änderung mit den kommenden Terminen macht
    (``apps.work.faction.reihe.Plan``), ohne zu speichern; mit Häkchen ``eingeladene`` auch eingeladene Sitzungen
    (Issue #1227).
    """
    from apps.work.faction import reihe

    schedule = _schedule_or_error(organization, form.get("schedule_id"))
    try:
        return reihe.plan(schedule, reihe.werte_aus(form), eingeladene=reihe.mit_eingeladenen(form))
    except reihe.ReiheError as exc:
        raise ServiceError(str(exc)) from exc


def update_schedule(organization: Organization, membership: Membership, form: Mapping[str, str]) -> tuple[Any, Any]:
    """
    Bestehende Sitzungsreihe bearbeiten (Issue #1071): Name, Wiederholung, Wochentag, Beginn, Dauer, Ort, Videolink.
    Wirkt auf künftige, noch nicht eingeladene Termine (``apps.work.faction.reihe``); mit Häkchen ``eingeladene`` auch
    auf eingeladene, deren Eingeladene Work informiert (Issue #1227). Liefert Reihe und Plan.
    """
    from apps.work.faction import reihe

    schedule = _schedule_or_error(organization, form.get("schedule_id"))
    try:
        werte = reihe.werte_aus(form)
        return schedule, reihe.apply(schedule, werte, membership, eingeladene=reihe.mit_eingeladenen(form))
    except reihe.ReiheError as exc:
        raise ServiceError(str(exc)) from exc


def restore_deleted_date(organization: Organization, form: Mapping[str, str]) -> tuple[Any, bool]:
    """
    Gelöschten Termin wiederherstellen (Issue #1071, Formularfeld ``exception_id``): Ausnahme „Gelöscht“ entfernen
    und, wenn er noch bevorsteht und die Reihe aktiv ist, den Termin wieder anlegen. Liefert das Datum und ob er wieder
    angelegt wurde.
    """
    from apps.work.faction.generation import restore_occurrence
    from apps.work.faction.models import FactionMeetingException

    exception_id = form.get("exception_id") or ""

    try:
        exception = (
            FactionMeetingException.objects.filter(
                id=exception_id, schedule__organization=organization, exception_type="deleted"
            )
            .select_related("schedule__organization")
            .first()
        )
    except (ValidationError, ValueError):
        exception = None
    if exception is None:
        raise ServiceError("Gelöschter Termin nicht gefunden.")
    from apps.work.faction.generation import renumber_upcoming

    schedule, datum = exception.schedule, exception.original_date
    exception.delete()
    angelegt = cast(Any, restore_occurrence)(schedule, datum) is not None
    if angelegt:
        # Der wiederhergestellte Termin bekommt die nächste freie Nummer; danach nach Datum ordnen (Issue #1071)
        cast(Any, renumber_upcoming)(organization)
    return datum, angelegt


def toggle_schedule(organization: Organization, schedule_id: Any) -> FactionMeetingSchedule:
    """Sitzungsreihe pausieren/aktivieren."""
    schedule = _schedule(organization, schedule_id)
    schedule.is_active = not schedule.is_active
    # Nur den Schalter schreiben (generated_until gehört dem Erzeugungslauf, siehe update_schedule_automation)
    schedule.save(update_fields=["is_active"])
    if schedule.is_active:
        # Wiederaufnahme: Termine ab heute sofort, ohne Nachholen der Pause (Issue #896)
        _generate_schedule_now(schedule)
    return schedule


def delete_schedule(organization: Organization, membership: Membership, form: Mapping[str, str]) -> str:
    """
    Sitzungsreihe endgültig löschen (bereits erzeugte Sitzungen bleiben); liefert den Namen.

    Nur mit dem Recht ``faction.delete`` und dem Namen der Reihe als ausdrücklicher Eingabe (Formularfelder
    ``schedule_id`` und ``confirmation``, Issue #897).
    """
    from django.core.exceptions import PermissionDenied

    from apps.work.faction import deletion

    if not deletion.can_delete(membership):
        raise PermissionDenied(deletion.NOT_ALLOWED)
    schedule = _schedule(organization, form.get("schedule_id"))
    name = str(schedule.name)
    try:
        deletion.delete_schedule(schedule, membership, form.get("confirmation", ""))
    except deletion.DeletionNotConfirmedError as exc:
        raise ServiceError(deletion.NOT_CONFIRMED_SCHEDULE) from exc
    except deletion.DeletionBlockedError as exc:
        raise ServiceError(deletion.BLOCKED) from exc
    return name


@transaction.atomic
def add_schedule_exception(
    organization: Organization, schedule_id: Any, *, original_date: str, end_date: str, reason: str
) -> int:
    """
    Ausnahmezeitraum speichern — Termine im Zeitraum entfallen ersatzlos.

    Auch schon angelegte, noch nicht eingeladene Termine der Reihe im Zeitraum entfallen (Issue #871).
    Liefert deren Anzahl.
    """
    from apps.work.faction.generation import cancel_meetings_in_exception
    from apps.work.faction.models import FactionMeetingException

    schedule = _schedule(organization, schedule_id)
    if not original_date:
        raise ServiceError("Bitte ein Datum angeben.")
    try:
        exception, _created = FactionMeetingException.objects.update_or_create(
            schedule=schedule,
            original_date=original_date,
            defaults={"end_date": end_date or None, "exception_type": "cancelled", "reason": reason},
        )
    except ValidationError as exc:
        raise ServiceError("Bitte gültige Daten angeben.") from exc
    exception.refresh_from_db()
    cancelled = cancel_meetings_in_exception(exception)
    # Termine hinter dem Wasserstand legt die Reihe gleich mit, die im Zeitraum als „Entfällt“ (Issue #896)
    _generate_schedule_now(schedule)
    return cancelled


def delete_schedule_exception(organization: Organization, exception_id: Any) -> None:
    """Ausnahme entfernen (nur innerhalb der Organisation); schon entfallene Termine bleiben abgesagt."""
    from apps.work.faction.models import FactionMeetingException

    exception = (
        FactionMeetingException.objects.filter(id=exception_id, schedule__organization=organization)
        .select_related("schedule__organization")
        .first()
    )
    if exception is None:
        return
    schedule = exception.schedule
    exception.delete()
    _generate_schedule_now(schedule)


@transaction.atomic
def add_suspension_rule(organization: Organization, schedule_id: Any, ris_organization_id: Any) -> tuple[str, int]:
    """
    Ausfallregel anlegen (Gremium nur aus den OParl-Organizations der verknüpften Kommune(n)).

    Schon angelegte, noch nicht eingeladene Termine der Reihe, die nach der Regel entfallen, entfallen sofort
    (Issue #896, wie bei Pausen). Liefert den Gremiennamen und deren Anzahl.
    """
    from apps.work.faction.generation import cancel_meetings_by_ris_rules
    from apps.work.faction.models import FactionSuspensionRule

    schedule = _schedule(organization, schedule_id)
    ris_org = selectors.find_ris_organization(organization, ris_organization_id)
    if ris_org is None:
        raise ServiceError("Gremium nicht gefunden.")
    FactionSuspensionRule.objects.get_or_create(schedule=schedule, ris_organization=ris_org)
    return str(ris_org.name), cancel_meetings_by_ris_rules(schedule)


def delete_suspension_rule(organization: Organization, rule_id: Any) -> None:
    """Ausfallregel entfernen (nur innerhalb der Organisation)."""
    from apps.work.faction.models import FactionSuspensionRule

    FactionSuspensionRule.objects.filter(id=rule_id, schedule__organization=organization).delete()


# -- Standard-Tagesordnung (Issue #872) -----------------------------------------

#: Übliche Grundstruktur, mit einem Klick übernehmbar (TOP 1 legt der Genehmigungsablauf an)
STANDARD_AGENDA_SUGGESTION = ("Beschlüsse", "Politische Arbeit", "Termine", "Presse und Social Media", "Sonstiges")
STANDARD_AGENDA_TITLE_MAX = 500


def _standard_agenda_item(organization: Organization, item_id: Any, *, may_view_internal: bool) -> Any:
    """Standard-TOP der Organisation; nicht-öffentliche nur für Vereidigte (NÖ strikt, Issue #64)."""
    import uuid

    from apps.work.faction.models import FactionStandardAgendaItem

    try:
        pk = uuid.UUID(str(item_id))
    except (TypeError, ValueError, AttributeError):
        pk = None
    item = FactionStandardAgendaItem.objects.filter(id=pk, organization=organization).first() if pk else None
    if item is None or (item.visibility == "internal" and not may_view_internal):
        raise ServiceError("Standard-TOP nicht gefunden.")
    return item


def _standard_agenda_type(organization: Organization, meeting_type: FactionMeetingType | None) -> FactionMeetingType:
    """Sitzungsart der Standard-Tagesordnung (Issue #1240): die angegebene der Organisation, sonst die Standardart."""
    from apps.work.faction.models import FactionMeetingType

    if meeting_type is None:
        return FactionMeetingType.default_for(organization)
    if meeting_type.organization_id != organization.pk:
        raise ServiceError("Sitzungsart nicht gefunden.")
    return meeting_type


def _next_standard_agenda_order(organization: Organization, meeting_type: FactionMeetingType) -> int:
    from django.db.models import Max

    from apps.work.faction.models import FactionStandardAgendaItem

    highest = FactionStandardAgendaItem.objects.filter(organization=organization, meeting_type=meeting_type).aggregate(
        highest=Max("order")
    )
    return (highest["highest"] or 0) + 1


def add_standard_agenda_item(
    organization: Organization,
    form: Mapping[str, str],
    *,
    may_view_internal: bool,
    meeting_type: FactionMeetingType | None = None,
) -> str:
    """
    Punkt (Formular: ``title``, ``visibility``) am Ende der Standard-Tagesordnung einer Sitzungsart (ohne Angabe der
    Standardart, Issue #1240) anlegen; liefert den Titel.
    """
    from apps.work.faction.models import FactionStandardAgendaItem
    from apps.work.faction.regeln import nichtoeffentlich_erlaubt

    art = _standard_agenda_type(organization, meeting_type)
    title = (form.get("title") or "").strip()
    visibility = form.get("visibility") or "public"
    if not title:
        raise ServiceError("Bitte einen Titel angeben.")
    if len(title) > STANDARD_AGENDA_TITLE_MAX:
        raise ServiceError(f"Der Titel darf höchstens {STANDARD_AGENDA_TITLE_MAX} Zeichen lang sein.")
    if visibility not in ("public", "internal"):
        visibility = "public"
    if visibility == "internal" and not may_view_internal:
        raise ServiceError("Nicht-öffentliche Standard-TOPs können nur vereidigte Mitglieder anlegen.")
    if visibility == "internal" and not nichtoeffentlich_erlaubt(art):
        raise ServiceError("Diese Sitzungsart hat keinen nichtöffentlichen Teil.")
    FactionStandardAgendaItem.objects.create(
        organization=organization,
        meeting_type=art,
        title=title,
        visibility=visibility,
        order=_next_standard_agenda_order(organization, art),
    )
    return title


@transaction.atomic
def add_standard_agenda_suggestion(organization: Organization, meeting_type: FactionMeetingType | None = None) -> int:
    """
    Übliche Grundstruktur übernehmen, nur solange die Standard-Tagesordnung der Sitzungsart (ohne Angabe der
    Standardart, Issue #1240) leer ist; liefert die Anzahl.
    """
    from apps.work.faction.models import FactionStandardAgendaItem

    art = _standard_agenda_type(organization, meeting_type)
    if FactionStandardAgendaItem.objects.filter(organization=organization, meeting_type=art).exists():
        raise ServiceError("Die Standard-Tagesordnung enthält bereits Punkte.")
    # Einzeln anlegen, damit jede Anlage in der Änderungshistorie steht
    for position, title in enumerate(STANDARD_AGENDA_SUGGESTION, start=1):
        FactionStandardAgendaItem.objects.create(
            organization=organization, meeting_type=art, title=title, visibility="public", order=position
        )
    return len(STANDARD_AGENDA_SUGGESTION)


def delete_standard_agenda_item(organization: Organization, form: Mapping[str, str], *, may_view_internal: bool) -> str:
    """Punkt (Formular: ``item_id``) entfernen; TOPs bestehender Sitzungen bleiben. Liefert den Titel."""
    item = _standard_agenda_item(organization, form.get("item_id"), may_view_internal=may_view_internal)
    title = str(item.title)
    item.delete()
    return title


@transaction.atomic
def move_standard_agenda_item(organization: Organization, form: Mapping[str, str], *, may_view_internal: bool) -> None:
    """
    Punkt (Formular: ``item_id``, ``direction`` up/down) innerhalb seines Teils um eine Position verschieben, in der
    Standard-Tagesordnung seiner Sitzungsart (Issue #1240).
    """
    from apps.work.faction.agenda import standard_items

    item = _standard_agenda_item(organization, form.get("item_id"), may_view_internal=may_view_internal)
    direction = form.get("direction")
    if direction not in ("up", "down"):
        raise ServiceError("Ungültige Richtung.")
    items = list(standard_items(organization, item.meeting_type).select_for_update())
    # Reihenfolge lückenlos machen, damit der Tausch auch bei gleichen Werten wirkt
    for position, entry in enumerate(items, start=1):
        if entry.order != position:
            entry.order = position
            entry.save(update_fields=["order", "updated_at"])
    same_part = [entry for entry in items if entry.visibility == item.visibility]
    index = next(i for i, entry in enumerate(same_part) if entry.pk == item.pk)
    target = index - 1 if direction == "up" else index + 1
    if not 0 <= target < len(same_part):
        return
    first, second = same_part[index], same_part[target]
    first.order, second.order = second.order, first.order
    first.save(update_fields=["order", "updated_at"])
    second.save(update_fields=["order", "updated_at"])
