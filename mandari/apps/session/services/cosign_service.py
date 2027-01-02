# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Mitzeichnungslauf für Vorlagen (Issue #81).

Beim Vorlegen einer Vorlage zur Freigabe wird aus den Mitzeichnungsregeln
des Mandanten die Stationskette erzeugt. Die Stationen zeichnen der Reihe
nach mit; erst wenn alle mitgezeichnet haben, darf die Vorlage freigegeben
werden. Eine Zurückweisung wirft die Vorlage zurück in den Entwurf.
"""

from typing import Final

from django.db.models import Q

from ..models import SessionCosignature, SessionCosignatureRule, SessionPaper, SessionUser
from ..rechte.aemter import aemter_abfrage, ist_zustaendig
from ..rechte.pruefung import Zugriff
from ..rechte.rollen import ist_administration
from ..visibility import paper_q

#: Recht zum Mitzeichnen; die Zuständigkeit für die Station kommt dazu
RECHT: Final = "vorlage.mitzeichnen"


def build_chain(paper: SessionPaper) -> int:
    """
    Mitzeichnungskette für eine Vorlage (neu) aufbauen.

    Bestehende Stationen werden verworfen — nach einer inhaltlichen
    Überarbeitung muss erneut mitgezeichnet werden (Historie bleibt im
    Audit-Log erhalten). Regeln mit „nur bei finanziellen Auswirkungen"
    greifen nur, wenn die Vorlage finanzielle Auswirkungen hat.
    """
    paper.cosignatures.all().delete()

    created = 0
    for rule in vorgesehen(paper):
        SessionCosignature.objects.create(
            paper=paper,
            department=rule.department,
            order=rule.order,
        )
        created += 1
    return created


def vorgesehen(paper: SessionPaper) -> list[SessionCosignatureRule]:
    """Regeln, nach denen beim Vorlegen mitgezeichnet wird: je Amt eine, in der Reihenfolge der Kette."""
    rules = (
        SessionCosignatureRule.objects.filter(tenant=paper.tenant)
        .filter(Q(paper_type="") | Q(paper_type=paper.paper_type))
        .filter(department__is_active=True)
        .select_related("department")
        .order_by("order", "created_at")
    )
    stationen = []
    seen_departments = set()
    for rule in rules:
        if rule.only_financial and paper.has_financial_impact is not True:
            continue
        if rule.department_id in seen_departments:
            continue
        seen_departments.add(rule.department_id)
        stationen.append(rule)
    return stationen


def pending_blockers(paper: SessionPaper):
    """Offene bzw. zurückgewiesene Stationen, die die Freigabe blockieren."""
    return paper.cosignatures.exclude(status="signed")


def is_actionable(cosignature: SessionCosignature) -> bool:
    """
    Stationen zeichnen der Reihe nach: Eine Station ist erst dran, wenn
    alle Stationen mit kleinerer Reihenfolge mitgezeichnet haben.
    """
    if cosignature.status != "pending":
        return False
    return not cosignature.paper.cosignatures.filter(order__lt=cosignature.order).exclude(status="signed").exists()


def _is_admin(session_user: SessionUser) -> bool:
    """Aktive Admin-Rolle (nutzt vorgeladene Rollen)."""
    return any(role.is_admin and role.is_active for role in session_user.roles.all())


def _decides_own(session_user: SessionUser, department_id) -> bool:
    """Eigene Zuständigkeit (Amts-Zuordnung oder Admin) – ohne Vertretungen."""
    if _is_admin(session_user):
        return True
    return ist_zustaendig(session_user, department_id)


def acting_for(session_user: SessionUser, cosignature: SessionCosignature) -> SessionUser | None:
    """
    Vertretene Person, für die hier mitgezeichnet wird (Issue #222, Umfang „Arbeitsvorrat“).

    None, wenn die Person selbst zuständig ist oder keine passende Vertretung wirkt. Zählt
    nur die eigene Zuständigkeit der vertretenen Person – keine Kettenvertretung.
    """
    if _decides_own(session_user, cosignature.department_id):
        return None
    from .delegation_service import SCOPE_WORKLIST, principals

    for principal in principals(session_user, SCOPE_WORKLIST):
        if _decides_own(principal, cosignature.department_id) and _principal_darf(principal, cosignature.paper):
            return principal
    return None


def _principal_darf(principal: SessionUser, paper: SessionPaper) -> bool:
    """
    Dürfte die vertretene Person hier selbst mitzeichnen?

    Eine Vertretung entscheidet nie mehr als die vertretene Person: Eine Station, die diese ohne „Vorlagen
    mitzeichnen“ oder mangels Sichtrecht nicht selbst entscheiden könnte, entscheidet auch niemand in ihrem Namen
    (wie bei der Freigabe).
    """
    from .four_eyes_service import PROCESS_PAPER, visible_to

    return RECHT in _eigener_zugriff(principal) and visible_to(PROCESS_PAPER, paper, principal)


def _eigener_zugriff(principal: SessionUser) -> Zugriff:
    """Zugriff nur aus den eigenen Rollen der vertretenen Person (keine Kettenvertretung)."""
    from ..permissions import role_permissions

    return Zugriff(role_permissions(principal), session_user=principal)


def can_decide(session_user: SessionUser, cosignature: SessionCosignature) -> bool:
    """Darf diese Person für die Station entscheiden? (Amts-Zuordnung, Admin oder Vertretung)"""
    if _decides_own(session_user, cosignature.department_id):
        return True
    return acting_for(session_user, cosignature) is not None


def visible_cosignatures(session_user: SessionUser, permissions=None):
    """
    Mitzeichnungsstationen des Mandanten, deren Vorlage diese Person sehen darf – nichtöffentliche
    Vorlagen nur mit dem NÖ-Sichtrecht, auch nicht über Amts-Zuordnung oder Vertretung.
    """
    if permissions is None:
        from ..permissions import SessionPermissionChecker

        permissions = SessionPermissionChecker(session_user).permissions
    return SessionCosignature.objects.filter(paper_q(permissions, "paper__"), paper__tenant=session_user.tenant)


def my_pending_cosignatures(session_user: SessionUser, permissions=None):
    """
    Arbeitsvorrat „Meine Mitzeichnungen": offene Stationen der Ämter
    dieser Person für Vorlagen, die gerade in Prüfung sind – dazu die Ämter
    der Personen, die sie im Umfang „Arbeitsvorrat“ vertritt (Issue #222).
    Nichtöffentliche Vorlagen nur mit dem eigenen NÖ-Sichtrecht.
    """
    qs = visible_cosignatures(session_user, permissions).filter(
        paper__status="review",
        status="pending",
    )
    if not ist_administration(session_user, frisch=True):
        from .delegation_service import SCOPE_WORKLIST, principals

        represented = principals(session_user, SCOPE_WORKLIST)
        if not any(_is_admin(principal) for principal in represented):
            departments = Q(department__in=aemter_abfrage(session_user))
            for principal in represented:
                # Ämter der vertretenen Person nur, wenn sie selbst mitzeichnen darf und die Vorlage sieht – sonst
                # stünde die Station im Arbeitsvorrat, obwohl sie sich in Vertretung nicht entscheiden lässt
                zugriff = _eigener_zugriff(principal)
                if not {RECHT, "view_papers"} <= zugriff:
                    continue
                sicht = paper_q(zugriff, "paper__")
                departments |= Q(department__in=aemter_abfrage(principal)) & sicht
            qs = qs.filter(departments)
    return qs.select_related("paper__main_organization", "department").order_by("paper__created_at", "order")
