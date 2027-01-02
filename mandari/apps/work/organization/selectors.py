# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Lesende Zugriffe für Organisation, Mitglieder, Team und Profil (Issue #160, Service-Layer).

Alle Querysets sind an die Organisation gebunden (bzw. an die Mitgliedschaft oder den
angemeldeten Benutzer, wo es fachlich um Konto-Daten geht). Views reichen nur noch
IDs, Filter und den Request-Kontext durch.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any, cast

from django.db.models import Count, Q, QuerySet
from django.http import Http404
from django.shortcuts import get_object_or_404
from django.utils import timezone
from django.utils.dateparse import parse_datetime

from apps.accounts.models import EmailVerificationToken, TwoFactorDevice, User, UserSession
from apps.accounts.two_factor_policy import WORK_VERWALTUNGSRECHTE
from apps.common.feldverschluesselung import erster_mit, filtern, sortiert, treffer_im_speicher
from apps.tenants.models import (
    AdministrationContact,
    CouncilParty,
    Membership,
    Organization,
    PartyGroup,
    Permission,
    Role,
    Topic,
    UserInvitation,
)
from hub.ris import selectors as ris

from .models import DATA_EXPORT_STALE_AFTER, DataExport, MemberAbsence, MemberChangeRequest

if TYPE_CHECKING:
    from apps.work.faction.models import CalendarFeedToken, FactionMeetingSchedule, FactionMeetingType
    from apps.work.motions.models import (
        DocumentFolder,
        FolderGuestShare,
        Motion,
        MotionShare,
        MotionType,
    )
    from insight_core.models import OParlBody, OParlOrganization, OParlPerson

REVIEW_PERMISSIONS = ("members.edit", "organization.manage_roles")


# ---------------------------------------------------------------------------
# Typisierte Hüllen um untypisierte Helfer
# ---------------------------------------------------------------------------


def verwaltende_rollen(kennungen: list[str]) -> QuerySet[Role]:
    """Die Rollen unter ``kennungen``, mit denen jemand die Organisation verwaltet (``WORK_VERWALTUNGSRECHTE``)."""
    verwaltend = Q(is_admin=True) | Q(permissions__codename__in=WORK_VERWALTUNGSRECHTE)
    return Role.objects.filter(verwaltend, pk__in=kennungen).distinct()


def mitgliedschaft_verwaltet(mandant: str, **auswahl: Any) -> bool:
    """
    Verwaltet die ausgewählte Mitgliedschaft die Organisation ``mandant`` (``org:<uuid>``)? Es zählen die wirksamen
    Rechte, auch an einer deaktivierten Mitgliedschaft.
    """
    from apps.accounts.two_factor_policy import verwaltet_organisation

    mitgliedschaften = Membership.objects.filter(organization_id=mandant.removeprefix("org:"), **auswahl)
    return any(verwaltet_organisation(eine) for eine in mitgliedschaften.select_related("organization"))


def organization_bodies(organization: Organization) -> QuerySet[OParlBody]:
    """Alle verknüpften Körperschaften der Organisation (kann leer sein)."""
    return cast("QuerySet[OParlBody]", cast(Any, organization).get_all_bodies())


def permission_checker(membership: Membership | None) -> Any:
    """PermissionChecker (untypisiert) für Berechtigungsfragen in Views und Services."""
    from apps.common.permissions import PermissionChecker

    return cast(Any, PermissionChecker)(membership)


def can_review_change_requests(membership: Membership | None) -> bool:
    """Darf das Mitglied Änderungsanträge prüfen (members.edit, organization.manage_roles oder Admin)?"""
    checker = permission_checker(membership)
    return bool(any(checker.has_permission(code) for code in REVIEW_PERMISSIONS) or checker.is_admin())


def attach(obj: object, **attrs: Any) -> None:
    """Berechnete Attribute für Templates an ein Modellobjekt hängen."""
    for name, value in attrs.items():
        setattr(obj, name, value)


# ---------------------------------------------------------------------------
# Rollen und Berechtigungen
# ---------------------------------------------------------------------------


def roles_for_organization(organization: Organization) -> list[Role]:
    """Rollen der Organisation alphabetisch (Namen verschlüsselt, #1695: sortiert im Speicher)."""
    return sortiert(Role.objects.filter(organization=organization), "name")


def roles_with_member_count(organization: Organization) -> list[Role]:
    """Rollen mit Berechtigungen und Mitgliederzahl für die Rollenverwaltung, nach Priorität und Name."""
    rollen = (
        Role.objects.filter(organization=organization)
        .prefetch_related("permissions")
        .annotate(member_count=Count("memberships"))
    )
    # Namen verschlüsselt (#1695): sortiert im Speicher
    return sorted(rollen, key=lambda rolle: (-rolle.priority, str(rolle.name).casefold()))


@dataclass(frozen=True)
class RolleZweiterFaktor:
    """Eine Rolle mit ihrer Zwei-Faktor-Pflicht für die Seite „Anmeldesicherheit“ (Issue #1230)."""

    role: Role
    pflicht: bool
    grund: str


def roles_two_factor(organization: Organization) -> list[RolleZweiterFaktor]:
    """
    Alle Rollen der Organisation mit ihrer Zwei-Faktor-Pflicht nach ``apps.accounts.two_factor_policy``: Die
    Administration und Rollen mit Verwaltungsrechten (``WORK_VERWALTUNGSRECHTE``) verlangen ihn immer, sonst die
    Einstellung der Rolle („2FA erforderlich“) oder die Pflicht für die ganze Organisation.
    """
    from apps.accounts.two_factor_policy import WORK_VERWALTUNGSRECHTE

    ergebnis: list[RolleZweiterFaktor] = []
    for role in roles_with_member_count(organization):
        rechte = {permission.codename for permission in role.permissions.all()}
        if role.is_admin:
            eintrag = RolleZweiterFaktor(role, True, "Immer, Administration")
        elif rechte & set(WORK_VERWALTUNGSRECHTE):
            eintrag = RolleZweiterFaktor(role, True, "Immer, die Rolle verwaltet Mitglieder, Rollen oder Einstellungen")
        elif role.require_2fa:
            eintrag = RolleZweiterFaktor(role, True, "Verlangt, in der Rolle eingestellt")
        elif organization.require_2fa:
            eintrag = RolleZweiterFaktor(role, True, "Verlangt, gilt für alle Mitglieder")
        else:
            eintrag = RolleZweiterFaktor(role, False, "Freiwillig")
        ergebnis.append(eintrag)
    return ergebnis


def letterhead_overview(organization: Organization) -> dict[str, Any]:
    """Wichtigster aktiver Briefkopf und seine Art (generiert, PDF oder keiner) für die Dokument-Übersicht."""
    from apps.work.motions.models import OrganizationLetterhead

    primary_letterhead = (
        OrganizationLetterhead.objects.filter(organization=organization, is_active=True)
        .order_by("-is_default", "created_at")
        .first()
    )
    if primary_letterhead is None:
        letterhead_status = "keiner"
    elif primary_letterhead.is_generated:
        letterhead_status = "generiert"
    else:
        letterhead_status = "PDF"
    return {"primary_letterhead": primary_letterhead, "letterhead_status": letterhead_status}


def get_role_or_404(organization: Organization, role_id: Any) -> Role:
    """Rolle der Organisation oder 404."""
    return get_object_or_404(Role, id=role_id, organization=organization)


def role_name_exists(organization: Organization, name: str, *, exclude_id: Any = None) -> bool:
    """Gibt es bereits eine Rolle mit diesem Namen (optional ohne eine bestimmte Rolle)?"""
    queryset = Role.objects.filter(organization=organization)
    if exclude_id is not None:
        queryset = queryset.exclude(id=exclude_id)
    # Namen verschlüsselt (#1695): Vergleich nach dem Laden
    return erster_mit(queryset, "name", name) is not None


def roles_by_ids(organization: Organization, role_ids: list[str]) -> QuerySet[Role]:
    """Rollen der Organisation zu einer ID-Liste (fremde IDs fallen weg)."""
    return Role.objects.filter(id__in=role_ids, organization=organization)


def roles_by_id_order(organization: Organization, role_ids: list[str]) -> list[Role]:
    """Rollen der Organisation in der Reihenfolge der IDs (etwa aus der Quittung eines Befehls)."""
    rollen = {str(role.pk): role for role in roles_by_ids(organization, role_ids)}
    return [rollen[kennung] for kennung in map(str, role_ids) if kennung in rollen]


def contains_admin_role(roles: QuerySet[Role]) -> bool:
    """Enthält die Auswahl eine Administrator-Rolle?"""
    return roles.filter(is_admin=True).exists()


def role_permission_codes(role: Role) -> set[str]:
    """Codenames der Berechtigungen einer Rolle."""
    return set(role.permissions.values_list("codename", flat=True))


def permissions_by_codenames(codenames: list[str]) -> QuerySet[Permission]:
    """Berechtigungen aus dem Katalog zu Codenames."""
    return Permission.objects.filter(codename__in=codenames)


def all_permissions() -> QuerySet[Permission]:
    """Gesamter Berechtigungskatalog (für Antragsformulare)."""
    return Permission.objects.all().order_by("category", "codename")


def permission_matrix(member: Membership) -> dict[str, Any]:
    """
    Effektive Berechtigungen eines Mitglieds mit Herkunft.

    Drei Zustände je Berechtigung: aus Rollen (mit Rollennamen), individuell
    hinzugefügt, explizit verweigert (schlägt Rollen). Eine Administrator-Rolle gibt alle Rechte außer dem
    Stimmrecht (``ADMIN_RECHTE``, Issue #1166).
    """
    from apps.common.permissions import ADMIN_RECHTE

    role_permission_sources: dict[str, list[str]] = {}
    for role in member.roles.all():
        if role.is_admin:
            for code in ADMIN_RECHTE:
                role_permission_sources.setdefault(code, []).append(f"{role.name} (Administrator)")
        else:
            for perm in role.permissions.all():
                role_permission_sources.setdefault(perm.codename, []).append(role.name)

    individual_codes = set(member.individual_permissions.values_list("codename", flat=True))
    denied_codes = set(member.denied_permissions.values_list("codename", flat=True))
    return {
        "role_permission_sources": role_permission_sources,
        "individual_permission_codes": individual_codes,
        "denied_permission_codes": denied_codes,
        "effective_permission_codes": (set(role_permission_sources) | individual_codes) - denied_codes,
    }


# ---------------------------------------------------------------------------
# Mitglieder
# ---------------------------------------------------------------------------


def active_members(organization: Organization) -> QuerySet[Membership]:
    """Aktive Mitglieder ohne Gäste (die haben eine eigene Sektion)."""
    return (
        Membership.objects.filter(organization=organization, is_active=True, is_guest=False)
        .select_related("user")
        .prefetch_related("roles")
        .order_by("user__date_joined")  # Namen sind verschlüsselt (#1696): Anzeigen sortieren nach dem Laden
    )


def may_see_two_factor_status(membership: Membership | None) -> bool:
    """Darf das Mitglied in der Mitgliederliste sehen, wer einen zweiten Faktor hat?

    Nur die Administration und wer die Organisationseinstellungen bearbeitet (``organization.edit``), nicht schon
    ``members.view_details``: Eine Liste der Konten ohne zweiten Faktor taugt sonst als Zielliste.
    """
    checker = permission_checker(membership)
    return bool(checker.is_admin() or checker.has_permission("organization.edit"))


def two_factor_user_ids(organization: Organization) -> set[Any]:
    """Konten der aktiven Mitglieder (ohne Gäste), die einen bestätigten, aktiven zweiten Faktor haben."""
    return set(
        TwoFactorDevice.objects.filter(
            is_confirmed=True,
            is_active=True,
            user__memberships__organization=organization,
            user__memberships__is_active=True,
            user__memberships__is_guest=False,
        ).values_list("user_id", flat=True)
    )


def guests_with_share_counts(organization: Organization) -> list[Membership]:
    """Aktive Gäste mit Anzahl freigegebener Dokumente und Ordner (``shared_document_count`` u. a.)."""
    from apps.work.motions.models import FolderGuestShare, MotionShare

    guests = sortiert(
        Membership.objects.filter(organization=organization, is_active=True, is_guest=True).select_related("user"),
        "user__first_name",
        "user__last_name",
    )
    user_ids = [g.user_id for g in guests]
    doc_counts = dict(
        MotionShare.objects.filter(motion__organization=organization, scope="user", user__in=user_ids)
        .exclude(motion__status="deleted")
        .values_list("user_id")
        .annotate(n=Count("id"))
        .values_list("user_id", "n")
    )
    folder_counts = dict(
        FolderGuestShare.objects.filter(folder__organization=organization, user__in=user_ids)
        .values_list("user_id")
        .annotate(n=Count("id"))
        .values_list("user_id", "n")
    )
    for guest in guests:
        attach(
            guest,
            shared_document_count=doc_counts.get(guest.user_id, 0),
            shared_folder_count=folder_counts.get(guest.user_id, 0),
        )
    return guests


def inactive_members(organization: Organization) -> QuerySet[Membership]:
    """Deaktivierte Mitgliedschaften (ohne offene Registrierungsanfragen)."""
    return (
        Membership.objects.filter(organization=organization, is_active=False, registration_requested_at__isnull=True)
        .select_related("user")
        .prefetch_related("roles")
    )


def pending_registrations(organization: Organization) -> QuerySet[Membership]:
    """Offene Selbstregistrierungen: E-Mail bestätigt, Freischaltung steht aus."""
    return (
        Membership.objects.filter(organization=organization, is_active=False, registration_requested_at__isnull=False)
        .select_related("user")
        .order_by("-registration_requested_at")
    )


def get_pending_registration_or_404(organization: Organization, membership_id: Any) -> Membership:
    """Offene Registrierungsanfrage der Organisation oder 404 – nie eine deaktivierte Mitgliedschaft."""
    return get_object_or_404(
        Membership.objects.select_related("user", "organization"),
        id=membership_id,
        organization=organization,
        is_active=False,
        registration_requested_at__isnull=False,
    )


def registration_reviewers(organization: Organization) -> list[Membership]:
    """Aktive Mitglieder, die Zugänge freischalten dürfen (Berechtigung members.invite)."""
    candidates = (
        Membership.objects.filter(organization=organization, is_active=True, is_guest=False, user__is_active=True)
        .select_related("user")
        .prefetch_related("roles__permissions", "individual_permissions", "denied_permissions")
    )
    return [membership for membership in candidates if permission_checker(membership).has_permission("members.invite")]


def find_registration_token(token: str) -> EmailVerificationToken | None:
    """Gültiger, noch nicht eingelöster Bestätigungslink einer Selbstregistrierung."""
    candidate = EmailVerificationToken.find_by_token(token, EmailVerificationToken.objects.select_related("user"))
    if candidate is None or not candidate.is_valid:
        return None
    return candidate


def get_member_or_404(organization: Organization, member_id: Any, **filters: Any) -> Membership:
    """Mitgliedschaft der Organisation oder 404."""
    return get_object_or_404(Membership, id=member_id, organization=organization, **filters)


def get_team_member_or_404(organization: Organization, member_id: Any) -> Membership:
    """Aktives Mitglied mit Rollen und Gremien für das Teamprofil, sonst 404."""
    return get_object_or_404(
        Membership.objects.select_related("user").prefetch_related("roles", "oparl_committees"),
        id=member_id,
        organization=organization,
        is_active=True,
    )


def find_active_member(organization: Organization, member_id: Any) -> Membership | None:
    """
    Aktives Mitglied per ID oder ``None`` (Stellvertretung bei Abwesenheit). Gastzugänge zählen nicht: An sie wird
    nichts weitergeleitet, eine solche Vertretung bliebe stumm.
    """
    return Membership.objects.filter(id=member_id, organization=organization, is_active=True, is_guest=False).first()


def find_membership(organization: Organization, user: User) -> Membership | None:
    """Mitgliedschaft eines Benutzers in der Organisation (aktiv oder inaktiv)."""
    return Membership.objects.filter(user=user, organization=organization).first()


def find_user_by_email(email: str) -> User | None:
    """
    Benutzerkonto zu einer E-Mail-Adresse (Einladungsfluss), ohne Beachtung der Groß-/Kleinschreibung.

    So findet eine Einladung an ``otto.gross@…`` auch das Konto ``Otto.Gross@…`` und legt kein zweites
    an. Gibt es (aus der Zeit vor dieser Regel) mehrere Schreibweisen, gilt die exakte, sonst die älteste.
    """
    # Über den Blind-Index der Adresse (#1696); Schreibvarianten ohne Index wie bei der Anmeldung
    return cast(User | None, User.objects.find_by_email(email))


def admin_members(organization: Organization, *, exclude: Membership) -> list[Membership]:
    """Aktive Administratoren der Organisation (für Benachrichtigungen), ohne ein bestimmtes Mitglied."""
    return list(organization.memberships.filter(is_active=True, roles__is_admin=True).distinct().exclude(id=exclude.id))


def available_deputies(organization: Organization, membership: Membership) -> QuerySet[Membership]:
    """Andere aktive Mitglieder als mögliche Stellvertretung, ohne Gastzugänge (an sie wird nichts weitergeleitet)."""
    return (
        Membership.objects.filter(organization=organization, is_active=True, is_guest=False)
        .exclude(id=membership.id)
        .select_related("user")
        .order_by("user__date_joined")  # Namen sind verschlüsselt (#1696)
    )


def team_members(organization: Organization, search_query: str) -> QuerySet[Membership]:
    """
    Aktive Mitglieder für das Teamverzeichnis, optional nach Name oder E-Mail gefiltert.

    Über die Adresse findet die Suche nur Personen, die sie im Team zeigen (``profile.show_email``, Standard ja):
    Sonst ließe sich eine verborgene Adresse Zeichen für Zeichen erfragen.
    """
    members = (
        Membership.objects.filter(organization=organization, is_active=True)
        .select_related("user")
        .prefetch_related("roles", "oparl_committees")
        .order_by("user__date_joined")
    )
    if search_query:
        # Namen und Adresse sind verschlüsselt (#1696): im Speicher suchen. Ohne gespeicherte Angabe gilt der Standard
        # „zeigen“; ein verneinter Vergleich träfe diese Konten nicht
        shows_email = Q(user__settings__profile__show_email__isnull=True) | Q(user__settings__profile__show_email=True)
        nach_namen = treffer_im_speicher(members, search_query, "user__first_name", "user__last_name")
        nach_adresse = treffer_im_speicher(members.filter(shows_email), search_query, "user__email")
        members = members.filter(pk__in=[*nach_namen, *nach_adresse])
    return members


# ---------------------------------------------------------------------------
# Gremien, RIS-Personen, Fachgebiete
# ---------------------------------------------------------------------------


def active_committees(bodies: QuerySet[OParlBody], today: date) -> QuerySet[OParlOrganization]:
    """Gremien ohne Enddatum oder mit Enddatum in der Zukunft; von mandari Session zurückgenommene gibt es nicht."""
    return ris.active_committees(bodies, on=today)


def inactive_committees(bodies: QuerySet[OParlBody], today: date) -> QuerySet[OParlOrganization]:
    """Gremien, deren Enddatum überschritten ist; von mandari Session zurückgenommene gibt es nicht."""
    return ris.inactive_committees(bodies, on=today)


def committees_by_ids(bodies: QuerySet[OParlBody], committee_ids: list[str]) -> QuerySet[OParlOrganization]:
    """Gremien der Körperschaften zu einer ID-Liste (fremde und ungültige IDs fallen weg)."""
    return ris.organizations_in_bodies_by_ids(bodies, committee_ids)


def all_ris_organizations(organization: Organization) -> QuerySet[OParlOrganization]:
    """Alle OParl-Gremien der verknüpften Kommune(n)."""
    return ris.organizations_by_name(organization_bodies(organization))


def find_matching_persons(user: User, bodies: QuerySet[OParlBody]) -> list[OParlPerson]:
    """
    Findet OParl-Personen anhand des Benutzernamens (max. 5 Vorschläge), ohne Personen, die mandari Session aus der
    Veröffentlichung zurückgenommen hat (wie die RIS-Ansicht).
    """
    return ris.persons_named(bodies, given_name=user.first_name or "", family_name=user.last_name or "", limit=5)


def suggested_committees(
    oparl_person: OParlPerson, bodies: QuerySet[OParlBody], today: date
) -> list[OParlOrganization]:
    """
    Aktive Gremienmitgliedschaften einer OParl-Person innerhalb der Körperschaften; zurückgenommene Mitgliedschaften
    und Gremien schlägt die Mitgliederverwaltung nicht vor.
    """
    return [
        gremium for gremium in ris.current_committees_of_person(oparl_person, bodies, on=today) if gremium.is_active
    ]


def get_oparl_person_or_404(bodies: QuerySet[OParlBody], person_id: Any) -> OParlPerson:
    """RIS-Person innerhalb der Körperschaften oder 404; von mandari Session zurückgenommene gibt es hier nicht."""
    person = ris.not_withdrawn_person(bodies, person_id)
    if person is None:
        raise Http404
    return person


def committee_context(organization: Organization, member: Membership) -> dict[str, Any]:
    """Gremienzuordnung und RIS-Personen-Vorschläge für das Mitglieder-Detail."""
    bodies = organization_bodies(organization)
    if not bodies.exists():
        return {
            "has_body": False,
            "active_committees": [],
            "inactive_committees": [],
            "member_committees": [],
            "oparl_person": None,
            "suggested_committee_ids": [],
            "potential_oparl_persons": [],
        }
    today = timezone.localdate()
    context: dict[str, Any] = {
        "has_body": True,
        "active_committees": active_committees(bodies, today),
        "inactive_committees": inactive_committees(bodies, today),
        "member_committees": list(member.oparl_committees.values_list("id", flat=True)),
        "oparl_person": member.oparl_person,
        "suggested_committee_ids": [],
    }
    if member.oparl_person:
        context["suggested_committee_ids"] = [c.id for c in suggested_committees(member.oparl_person, bodies, today)]
    else:
        context["potential_oparl_persons"] = find_matching_persons(member.user, bodies)
    return context


def org_topics(organization: Organization) -> QuerySet[Topic]:
    """Themenkatalog (Fachgebiete) der Organisation."""
    return Topic.objects.filter(organization=organization)


def topics_by_ids(organization: Organization, topic_ids: list[str]) -> QuerySet[Topic]:
    """Fachgebiete der Organisation zu einer ID-Liste."""
    return Topic.objects.filter(id__in=topic_ids, organization=organization)


def expertise_ids(member: Membership) -> set[Any]:
    """IDs der Fachgebiete eines Mitglieds."""
    return set(member.expertise_topics.values_list("id", flat=True))


def profile_committee_context(organization: Organization, membership: Membership) -> dict[str, Any]:
    """Verfügbare, gefolgte und zugewiesene Gremien für „Meine Gremien“."""
    bodies = organization_bodies(organization)
    if bodies.exists():
        available = active_committees(bodies, timezone.localdate()).select_related("body")
    else:
        available = ris.organizations(bodies).none()
    return {
        "available_committees": available,
        "followed_ids": set(membership.followed_organizations.values_list("id", flat=True)),
        "assigned_committees": membership.oparl_committees.all().order_by("name"),
        "show_body_names": organization.has_multiple_bodies,
    }


#: Herkunft von „Meine Gremien“: selbst gewählt (gefolgt) oder von der Organisation zugewiesen
MY_COMMITTEES_FOLLOWED = "followed"
MY_COMMITTEES_ASSIGNED = "assigned"


@dataclass(frozen=True)
class MyCommittees:
    """„Meine Gremien“ eines Mitglieds und ihre Herkunft (leer, wenn es weder gefolgte noch zugewiesene gibt)."""

    committees: tuple[OParlOrganization, ...] = ()
    source: str = ""

    def __bool__(self) -> bool:
        return bool(self.committees)

    @property
    def ids(self) -> set[Any]:
        return {committee.pk for committee in self.committees}

    @property
    def followed(self) -> bool:
        return self.source == MY_COMMITTEES_FOLLOWED

    def within(self, bodies: QuerySet[OParlBody]) -> MyCommittees:
        """Nur die Gremien der angegebenen Körperschaften (Herkunft bleibt, auch wenn keines übrig bleibt)."""
        body_ids = set(bodies.values_list("pk", flat=True))
        return MyCommittees(tuple(c for c in self.committees if c.body_id in body_ids), self.source)


def my_committees(membership: Membership | None) -> MyCommittees:
    """
    „Meine Gremien“ eines Mitglieds – eine Regel für Dashboard und Sitzungsliste (Issue #647).

    Bevorzugt die selbst gewählten (gefolgten) Gremien, ersatzweise die von der Organisation
    zugewiesenen. Folgt das Mitglied keinem Gremium und hat keine zugewiesenen, ist das Ergebnis leer.
    """
    if membership is None:
        return MyCommittees()
    followed = tuple(membership.followed_organizations.order_by("name", "pk"))
    if followed:
        return MyCommittees(followed, MY_COMMITTEES_FOLLOWED)
    assigned = tuple(membership.oparl_committees.order_by("name", "pk"))
    return MyCommittees(assigned, MY_COMMITTEES_ASSIGNED if assigned else "")


# ---------------------------------------------------------------------------
# Gast-Freigaben und Einladungen
# ---------------------------------------------------------------------------


def guest_document_shares(
    organization: Organization, user: User, viewer: Membership | None = None
) -> list[MotionShare]:
    """
    Persönliche Dokument-Freigaben eines Gastes (ohne gelöschte Dokumente).

    Mit ``viewer`` nur die Freigaben, deren Dokument die betrachtende Person sehen darf (``Motion.visible_to``)
    oder deren Freigabe sie verwalten darf (``may_manage_document_share``, zum Entziehen nötig). Titel anderer
    Dokumente nennt die Gastseite nicht.
    """
    from apps.work.motions.freigaben import may_manage_document_share
    from apps.work.motions.models import Motion, MotionShare

    shares = list(
        MotionShare.objects.filter(motion__organization=organization, scope="user", user=user)
        .exclude(motion__status="deleted")
        .select_related("motion", "created_by")
        .order_by("-created_at")
    )
    if viewer is None:
        return shares
    visible = set(
        Motion.visible_to(viewer)  # type: ignore[no-untyped-call]
        .filter(pk__in=[share.motion_id for share in shares])
        .values_list("pk", flat=True)
    )
    return [share for share in shares if share.motion_id in visible or may_manage_document_share(viewer, share)]


def guest_folder_shares(organization: Organization, user: User) -> list[FolderGuestShare]:
    """
    Ordner-Freigaben eines Gastes mit ``subfolder_count`` und ``document_count`` (rekursiv).

    Gezählt werden die Dokumente, die die Freigabe erfasst: organisationsweite und geteilte Dokumente der
    freigebenden Person, keine privaten (Motion._folder_share_applies, Issue #582).
    """
    from apps.work.motions.models import FolderGuestShare, Motion

    shares = list(
        FolderGuestShare.objects.filter(folder__organization=organization, user=user)
        .select_related("folder", "created_by")
        .order_by("-created_at")
    )
    for share in shares:
        descendants = share.folder.get_descendants()
        applies = Q(visibility="organization")
        if share.created_by_id is not None:
            applies |= Q(visibility="shared", author__user_id=share.created_by_id)
        document_count = (
            Motion.objects.filter(organization=organization, folder__in=[share.folder, *descendants])
            .filter(applies)
            .exclude(status="deleted")
            .count()
        )
        attach(share, subfolder_count=len(descendants), document_count=document_count)
    return shares


def guest_shared_documents(organization: Organization, user: User) -> list[Motion]:
    """Alle einem Gast persönlich freigegebenen Dokumente."""
    from apps.work.motions.models import MotionShare

    return [
        share.motion
        for share in MotionShare.objects.filter(
            motion__organization=organization, scope="user", user=user
        ).select_related("motion")
    ]


def guest_shared_folders(organization: Organization, user: User) -> list[DocumentFolder]:
    """Alle einem Gast freigegebenen Ordner."""
    from apps.work.motions.models import FolderGuestShare

    return [
        share.folder
        for share in FolderGuestShare.objects.filter(folder__organization=organization, user=user).select_related(
            "folder"
        )
    ]


def shareable_documents(organization: Organization, membership: Membership) -> QuerySet[Motion]:
    """
    Dokumente, die der Einladende freigeben darf: eigene und org-sichtbare, die er selbst sieht (visible_to) –
    nie aus „Nichtöffentliche Vorgänge“ (Issue #873).
    """
    from apps.work.motions.models import Motion, exclude_sworn_in_only

    visible = cast("QuerySet[Motion]", exclude_sworn_in_only(cast(Any, Motion).visible_to(membership)))
    return visible.filter(Q(visibility="organization") | Q(author=membership)).order_by("-updated_at")


def shareable_folders(organization: Organization, membership: Membership) -> list[tuple[DocumentFolder, int]]:
    """
    Ordner, die der Einladende freigeben darf, als [(folder, depth)].

    Eine Ordner-Freigabe öffnet rekursiv (auch künftig hinzukommende) die organisationsweiten und die geteilten
    Dokumente der freigebenden Person, nie private (Motion._folder_share_applies, Issue #582) — daher nur Ordner,
    die der Einladende auch verwalten darf.
    """
    from apps.work.motions.views import _can_manage_folder, _flatten_folder_tree

    tree = cast("list[tuple[DocumentFolder, int]]", cast(Any, _flatten_folder_tree)(organization))
    return [(folder, depth) for folder, depth in tree if _can_manage_folder(membership, folder)]


def pending_invitations(organization: Organization) -> QuerySet[UserInvitation]:
    """Offene, nicht abgelaufene Einladungen."""
    return UserInvitation.objects.filter(
        organization=organization, accepted_at__isnull=True, expires_at__gt=timezone.now()
    ).order_by("-created_at")


def find_pending_invitation(organization: Organization, email: str) -> UserInvitation | None:
    """Offene, nicht abgelaufene Einladung für eine E-Mail-Adresse."""
    # Adresse verschlüsselt (#1695): Vergleich nach dem Laden
    return filtern(
        UserInvitation.objects.filter(
            organization=organization, accepted_at__isnull=True, expires_at__gt=timezone.now()
        ),
        email=email,
    ).first()


def get_open_invitation_or_404(organization: Organization, invitation_id: Any) -> UserInvitation:
    """Noch nicht angenommene Einladung der Organisation oder 404."""
    return get_object_or_404(UserInvitation, id=invitation_id, organization=organization, accepted_at__isnull=True)


def find_invitation_by_token(token: str | None) -> UserInvitation | None:
    """Einladung per Token (öffentlicher Annahme-Fluss) inkl. Organisation, Einladendem und Rollen."""
    return UserInvitation.find_by_token(
        token, UserInvitation.objects.select_related("organization", "invited_by").prefetch_related("roles")
    )


# ---------------------------------------------------------------------------
# Änderungsanträge
# ---------------------------------------------------------------------------


def my_change_requests(organization: Organization, membership: Membership) -> QuerySet[MemberChangeRequest]:
    """Eigene Änderungsanträge (neueste zuerst, max. 20)."""
    return (
        MemberChangeRequest.objects.filter(requester=membership, organization=organization)
        .select_related("decided_by__user")
        .order_by("-created_at")[:20]
    )


def pending_change_requests(organization: Organization, *, exclude: Membership) -> QuerySet[MemberChangeRequest]:
    """Offene Anträge anderer Mitglieder (für Prüfende)."""
    return (
        MemberChangeRequest.objects.filter(organization=organization, status="pending")
        .exclude(requester=exclude)
        .select_related("requester__user")
        .order_by("created_at")
    )


def get_pending_change_request_or_404(
    organization: Organization, request_id: Any, **filters: Any
) -> MemberChangeRequest:
    """Offener Antrag der Organisation oder 404."""
    return get_object_or_404(MemberChangeRequest, id=request_id, organization=organization, status="pending", **filters)


def change_request_form_context(organization: Organization, membership: Membership) -> dict[str, Any]:
    """Auswahllisten (Rollen, Gremien, Berechtigungen) für neue Änderungsanträge."""
    context: dict[str, Any] = {
        "available_roles": roles_for_organization(organization),
        "current_role_ids": list(membership.roles.values_list("id", flat=True)),
        "available_permissions": all_permissions(),
    }
    bodies = organization_bodies(organization)
    if bodies.exists():
        context["available_committees"] = active_committees(bodies, timezone.localdate())
        context["current_committee_ids"] = list(membership.oparl_committees.values_list("id", flat=True))
    else:
        context["available_committees"] = []
        context["current_committee_ids"] = []
    return context


# ---------------------------------------------------------------------------
# Ratsfraktionen und Verwaltungskontakte
# ---------------------------------------------------------------------------


def council_parties(organization: Organization) -> list[CouncilParty]:
    """Ratsfraktionen der Organisation in Koalitionsreihenfolge, dann nach Name (verschlüsselt, #1695: im Speicher)."""
    parteien = CouncilParty.objects.filter(organization=organization)
    return sorted(parteien, key=lambda partei: (partei.coalition_order, str(partei.name).casefold()))


def admin_contacts(organization: Organization) -> QuerySet[AdministrationContact]:
    """Verwaltungskontakte der Organisation."""
    return AdministrationContact.objects.filter(organization=organization)


def find_party(organization: Organization, party_id: Any) -> CouncilParty | None:
    """Ratsfraktion der Organisation oder ``None``."""
    return CouncilParty.objects.filter(id=party_id, organization=organization).first()


def party_short_name_exists(organization: Organization, short_name: str, *, exclude_id: Any = None) -> bool:
    """Ist der Kurzname in der Organisation bereits vergeben?"""
    queryset = CouncilParty.objects.filter(organization=organization)
    if exclude_id is not None:
        queryset = queryset.exclude(id=exclude_id)
    # Kurznamen verschlüsselt (#1695): Vergleich nach dem Laden
    return erster_mit(queryset, "short_name", short_name) is not None


# ---------------------------------------------------------------------------
# Profil, Konto, Datenschutz
# ---------------------------------------------------------------------------


def recent_sessions(user: User) -> QuerySet[UserSession]:
    """Letzte Sitzungen des Benutzers (Sicherheitsereignisse)."""
    return UserSession.objects.filter(user=user).order_by("-created_at")[:10]


def calendar_feed(user: User) -> CalendarFeedToken | None:
    """Eingerichteter persönlicher iCal-Feed der Person oder ``None``."""
    from apps.work.faction.models import CalendarFeedToken

    return CalendarFeedToken.objects.filter(user=user).first()


def recent_exports(organization: Organization, membership: Membership) -> QuerySet[DataExport]:
    """Export-Historie des Mitglieds (max. 10)."""
    return DataExport.objects.filter(membership=membership, organization=organization).order_by("-created_at")[:10]


def has_active_export(organization: Organization, membership: Membership) -> bool:
    """Läuft bereits ein Export (ausstehend oder in Arbeit)?

    Ein Export, der seit ``DATA_EXPORT_STALE_AFTER`` in Arbeit ist, gilt als abgebrochen und sperrt keinen
    neuen – sonst bliebe das Auskunftsrecht nach einem Absturz des Auftrags dauerhaft gesperrt.
    """
    return (
        DataExport.objects.filter(membership=membership, organization=organization)
        .filter(Q(status="pending") | Q(status="processing", started_at__gte=timezone.now() - DATA_EXPORT_STALE_AFTER))
        .exists()
    )


def get_export_or_404(organization: Organization, membership: Membership, export_id: Any, **filters: Any) -> DataExport:
    """Datenexport des Mitglieds oder 404."""
    return get_object_or_404(DataExport, id=export_id, membership=membership, organization=organization, **filters)


def profile_settings(user: User) -> dict[str, Any]:
    """Sichtbarkeits- und Kontaktangaben aus ``User.settings["profile"]`` mit Standardwerten."""
    user_settings = user.settings or {}
    profile = user_settings.get("profile", {})
    return {
        "bio": profile.get("bio", ""),
        "show_email": profile.get("show_email", True),
        "show_phone": profile.get("show_phone", False),
        "preferred_contact": profile.get("preferred_contact", "email"),
        "contact_signal": profile.get("contact_signal", ""),
    }


# ---------------------------------------------------------------------------
# Abwesenheiten
# ---------------------------------------------------------------------------


def absence_context(organization: Organization, membership: Membership, today: date) -> dict[str, Any]:
    """Eigene Abwesenheiten (aktuell, aktiv, vergangen) und Stellvertretungen für andere."""
    my_absences = MemberAbsence.objects.filter(membership=membership, organization=organization)
    return {
        "current_absence": my_absences.filter(is_active=True, start_date__lte=today, end_date__gte=today).first(),
        "active_absences": my_absences.filter(is_active=True, end_date__gte=today)
        .select_related("deputy__user")
        .order_by("start_date"),
        "past_absences": my_absences.filter(end_date__lt=today)
        .select_related("deputy__user")
        .order_by("-start_date")[:10],
        "deputy_for": MemberAbsence.objects.filter(
            deputy=membership, organization=organization, is_active=True, end_date__gte=today
        )
        .select_related("membership__user")
        .order_by("start_date"),
    }


def current_absences_by_member(organization: Organization, today: date) -> dict[Any, MemberAbsence]:
    """Aktuelle Abwesenheiten aller Mitglieder, nach Mitgliedschafts-ID."""
    absences = MemberAbsence.objects.filter(
        organization=organization, is_active=True, start_date__lte=today, end_date__gte=today
    ).select_related("deputy__user")
    return {a.membership_id: a for a in absences}


def current_absence_for(organization: Organization, member: Membership, today: date) -> MemberAbsence | None:
    """Aktuelle Abwesenheit eines Mitglieds oder ``None``."""
    return (
        MemberAbsence.objects.filter(
            membership=member, organization=organization, is_active=True, start_date__lte=today, end_date__gte=today
        )
        .select_related("deputy__user")
        .first()
    )


def get_absence_or_404(organization: Organization, membership: Membership, absence_id: Any) -> MemberAbsence:
    """Eigene Abwesenheit oder 404."""
    return get_object_or_404(MemberAbsence, id=absence_id, membership=membership, organization=organization)


# ---------------------------------------------------------------------------
# Aktivitätsübersicht
# ---------------------------------------------------------------------------


def activity_statistics(organization: Organization, membership: Membership) -> dict[str, int]:
    """Kennzahlen des Mitglieds: Aufgaben, Anträge, Kommentare, Fraktionssitzungen, Vorbereitungen."""
    from apps.work.faction.models import FactionAttendance, FactionMeeting
    from apps.work.faction.sitzungsarten import sichtbar_fuer
    from apps.work.meetings.models import AgendaItemNote, MeetingPreparation
    from apps.work.motions.models import Motion, MotionComment
    from apps.work.tasks.models import Task
    from apps.work.tasks.selectors import ohne_gesperrte_tops, zustaendig_q

    # Ohne Aufgaben aus nichtöffentlichen TOPs, die das Mitglied nicht öffnen darf: Die Zahlen passen zur Liste
    my_tasks = ohne_gesperrte_tops(
        Task.objects.filter(organization=organization).filter(Q(created_by=membership) | zustaendig_q(membership)),
        membership,
    )
    attendance = FactionAttendance.objects.filter(membership=membership, meeting__organization=organization)
    return {
        "tasks_total": my_tasks.count(),
        "tasks_completed": my_tasks.filter(is_completed=True).count(),
        "tasks_open": my_tasks.filter(is_completed=False).count(),
        "motions_authored": Motion.objects.filter(organization=organization, author=membership).count(),
        "motion_comments": MotionComment.objects.filter(motion__organization=organization, author=membership).count(),
        "meetings_present": attendance.filter(status="present").count(),
        "meetings_excused": attendance.filter(status="excused").count(),
        "meetings_absent": attendance.filter(status="absent").count(),
        # Nur Sitzungen, die das Mitglied sieht (Sitzungsarten, Issue #1239)
        "meetings_total": sichtbar_fuer(
            membership, FactionMeeting.objects.filter(organization=organization, status="completed")
        ).count(),
        "preparations": MeetingPreparation.objects.filter(organization=organization, membership=membership).count(),
        "agenda_notes": AgendaItemNote.objects.filter(organization=organization, author=membership).count(),
    }


def activity_timeline(organization: Organization, membership: Membership, *, limit: int = 20) -> list[dict[str, Any]]:
    """Letzte Aktivitäten (Aufgaben, Anträge, Anwesenheiten, Vorbereitungen) nach Datum absteigend."""
    from apps.work.faction.models import FactionAttendance
    from apps.work.meetings.models import MeetingPreparation
    from apps.work.motions.models import Motion, exclude_sworn_in_only
    from apps.work.tasks.models import Task
    from apps.work.tasks.selectors import ohne_gesperrte_tops, zustaendig_q

    timeline: list[dict[str, Any]] = []
    # Aufgaben aus nichtöffentlichen TOPs nennt die Übersicht nur Vereidigten, wie das Aufgabenboard
    my_tasks = ohne_gesperrte_tops(
        Task.objects.filter(organization=organization).filter(Q(created_by=membership) | zustaendig_q(membership)),
        membership,
    )
    for t in my_tasks.order_by("-updated_at")[:5]:
        timeline.append(
            {
                "date": t.updated_at,
                "icon": "check-square",
                "color": "green" if t.is_completed else "blue",
                "title": f"Aufgabe: {t.title}",
                "detail": "Erledigt" if t.is_completed else f"Status: {t.get_status_display()}",
            }
        )
    # Nichtöffentliche Unterlagen nur, solange die Person vereidigt ist (Issue #873)
    own_motions = exclude_sworn_in_only(Motion.objects.filter(organization=organization, author=membership), membership)
    for m in own_motions.order_by("-updated_at")[:5]:
        timeline.append(
            {
                "date": m.updated_at,
                "icon": "file-text",
                "color": "indigo",
                "title": f"Antrag: {m.title}",
                "detail": m.get_status_display(),
            }
        )
    recent_attendance = (
        FactionAttendance.objects.filter(membership=membership, meeting__organization=organization)
        .select_related("meeting")
        .order_by("-meeting__start")[:5]
    )
    for a in recent_attendance:
        timeline.append(
            {
                "date": a.meeting.start if a.meeting.start else a.meeting.created_at,
                "icon": "users",
                "color": "purple",
                "title": f"Sitzung: {a.meeting.title}",
                "detail": a.get_status_display(),
            }
        )
    recent_preps = MeetingPreparation.objects.filter(organization=organization, membership=membership).order_by(
        "-updated_at"
    )[:5]
    for p in recent_preps:
        timeline.append(
            {
                "date": p.updated_at,
                "icon": "clipboard-check",
                "color": "amber",
                "title": "Sitzungsvorbereitung",
                "detail": f"Aktualisiert am {timezone.localtime(p.updated_at).strftime('%d.%m.%Y')}",
            }
        )

    now = timezone.now()
    timeline.sort(key=lambda x: x["date"] if x["date"] else now, reverse=True)
    return timeline[:limit]


# ---------------------------------------------------------------------------
# Organisationseinstellungen
# ---------------------------------------------------------------------------


def linked_bodies(organization: Organization) -> QuerySet[OParlBody]:
    """Weitere Kommunen neben der Heimat-Kommune (read-only)."""
    bodies = organization_bodies(organization)
    if organization.body_id:
        bodies = bodies.exclude(pk=organization.body_id)
    return bodies.order_by("name")


def linked_parties(organization: Organization) -> QuerySet[PartyGroup]:
    """
    Weitere Parteien neben der Partei der Organisation, nur zum Anzeigen.

    Work zeigt nie die übrigen Parteien der Plattform und ändert die Zuordnung nicht: Sie pflegt allein die Plattform
    (mandari-Admin, Bereitstellung aus dem ERP), denn über die Parteien tauschen Organisationen Dokumente aus.
    """
    parties = cast("QuerySet[PartyGroup]", cast(Any, organization).parties.all())
    if organization.party_group_id:
        parties = parties.exclude(pk=organization.party_group_id)
    return parties.order_by("name")


def faction_schedules(organization: Organization) -> QuerySet[FactionMeetingSchedule]:
    """Sitzungsreihen mit Ausnahmen und Ausfallregeln."""
    from apps.work.faction.models import FactionMeetingSchedule

    return (
        FactionMeetingSchedule.objects.filter(organization=organization)
        .prefetch_related("exceptions", "suspension_rules__ris_organization")
        .order_by("weekday", "time")
    )


def standard_agenda_context(
    organization: Organization,
    *,
    may_view_internal: bool,
    approval_item: bool,
    meeting_type: FactionMeetingType | None = None,
) -> dict[str, Any]:
    """
    Standard-Tagesordnung für die Einstellungen (Issue #872) einer Sitzungsart, ohne Angabe der Standardart
    (Issue #1240): Zeilen mit der Nummer, die der Punkt in einer neuen Sitzung erhält. Nicht-öffentliche Punkte nur
    für Vereidigte (NÖ strikt, Issue #64), sonst nur ihre Anzahl; neue nur, wenn die Art einen nichtöffentlichen Teil
    hat. Der Titel des Genehmigungs-TOPs erscheint ohne rohe Platzhalter, ohne Art mit den Einstellungen der
    Organisation (die Seite, auf der sie stehen); ohne Kette (Issue #1297) der Titel ohne vorherige Sitzung.
    """
    from apps.work.faction.agenda import approval_title_preview, format_number, standard_items
    from apps.work.faction.kette import verkettet
    from apps.work.faction.models import FactionMeetingType
    from apps.work.faction.regeln import einstellungen, nichtoeffentlich_erlaubt

    art = meeting_type if meeting_type is not None else FactionMeetingType.default_for(organization)
    items = list(standard_items(organization, art))
    public = [item for item in items if item.visibility == "public"]
    internal = [item for item in items if item.visibility == "internal"]
    first = 2 if approval_item else 1
    rows = [(format_number("public", position), item) for position, item in enumerate(public, start=first)]
    if may_view_internal:
        rows += [(format_number("internal", position), item) for position, item in enumerate(internal, start=1)]
    return {
        "standard_agenda_approval_title": approval_title_preview(
            einstellungen(meeting_type if meeting_type is not None else organization),
            has_previous=verkettet(meeting_type if meeting_type is not None else organization),
        ),
        "standard_agenda_rows": rows,
        "standard_agenda_empty": not items,
        "standard_agenda_locked": 0 if may_view_internal else len(internal),
        "standard_agenda_may_internal": may_view_internal and nichtoeffentlich_erlaubt(art),
    }


def find_schedule(organization: Organization, schedule_id: Any) -> FactionMeetingSchedule | None:
    """Sitzungsreihe der Organisation oder ``None``."""
    from apps.work.faction.models import FactionMeetingSchedule

    return FactionMeetingSchedule.objects.filter(id=schedule_id, organization=organization).first()


def standard_agenda_item(organization: Organization, item_id: Any) -> Any:
    """Punkt der Standard-Tagesordnung der Organisation oder ``None`` (Titel für die Meldung nach dem Entfernen)."""
    from apps.work.faction.models import FactionStandardAgendaItem

    if not item_id:
        return None
    return FactionStandardAgendaItem.objects.filter(id=item_id, organization=organization).first()


def find_ris_organization(organization: Organization, ris_organization_id: Any) -> OParlOrganization | None:
    """OParl-Gremium der verknüpften Kommune(n) oder ``None``."""
    return ris.organization(organization_bodies(organization), ris_organization_id)


def document_settings_context(organization: Organization) -> dict[str, Any]:
    """Dokumenttypen, Vorlagen und Briefköpfe inkl. Zähler."""
    from apps.work.motions.models import MotionTemplate, MotionType, OrganizationLetterhead

    motion_types: QuerySet[MotionType] = MotionType.objects.filter(organization=organization).order_by(
        "sort_order", "created_at"
    )
    # Namen sind verschlüsselt (#1695): sortiert wird nach dem Laden
    templates = sortiert(MotionTemplate.objects.filter(organization=organization).select_related("motion_type"), "name")
    letterheads = sortiert(OrganizationLetterhead.objects.filter(organization=organization), "name")
    return {
        "motion_types": motion_types,
        "templates": templates,
        "letterheads": letterheads,
        "type_count": motion_types.count(),
        "template_count": len(templates),
        "letterhead_count": len(letterheads),
    }


def submitted_applications(organization: Organization) -> list[SimpleNamespace]:
    """
    An Verwaltungen dieser Installation eingereichte Anträge (neueste zuerst, max. 20), mit dem Dokument in Work.

    Die Anträge nennt Session (``session.application.submitted_list``, Issue #1590); die Einträge tragen die Namen,
    die die Seiten lesen (wie die Einreichungen bei einer anderen Installation).
    """
    from apps.work.motions.models import Motion
    from apps.work.motions.verwaltung_lokal import einreichungen

    antraege = einreichungen(organization.pk)
    dokumente = {
        str(motion.session_application_id): motion
        for motion in Motion.objects.filter(session_application_id__in=[antrag["id"] for antrag in antraege])
    }
    return [
        SimpleNamespace(
            title=antrag["title"],
            work_motion=dokumente.get(str(antrag["id"])),
            reference=antrag["reference"],
            tenant=SimpleNamespace(name=antrag["tenant_name"]),
            submitted_at=parse_datetime(antrag["submitted_at"]) if antrag["submitted_at"] else None,
            get_status_display=antrag["status_label"],
        )
        for antrag in antraege
    ]


def remote_submissions(organization: Organization) -> QuerySet[Any]:
    """Einreichungen bei einer Verwaltung in einer anderen Installation (Issue #542), neueste zuerst, max. 20."""
    from apps.work.motions.models import RemoteSubmission

    return (
        RemoteSubmission.objects.filter(motion__organization=organization)
        .select_related("motion__organization")
        .order_by("-submitted_at")[:20]
    )


def registration_roles(organization: Organization) -> list[Role]:
    """Rollen für das Standardrollen-Dropdown der Selbstregistrierung (nie Administrator-Rollen)."""
    rollen = organization.roles.exclude(is_admin=True)
    # Namen verschlüsselt (#1695): sortiert im Speicher
    return sorted(rollen, key=lambda rolle: (rolle.priority, str(rolle.name).casefold()))


def find_role(organization: Organization, role_id: Any) -> Role | None:
    """Rolle der Organisation oder ``None``."""
    return Role.objects.filter(id=role_id, organization=organization).first()
