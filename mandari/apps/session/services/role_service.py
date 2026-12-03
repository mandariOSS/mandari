# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Rollen und Rechte-Matrix von Session (Issue #1589): gemeinsam für die Seiten und die Befehle in
``apps.session.befehle.rollen``.
"""

from __future__ import annotations

from typing import Any

from ..models import SessionRole, SessionUser
from ..permissions import HIDDEN_ROLE_FLAGS
from ..rechte.rollen import administration_q

# Gruppierung der Rechte für die Matrix; unbekannte can_*-Felder landen
# automatisch unter „Sonstiges" (zukunftssicher bei neuen Rechten).
PERMISSION_GROUPS = [
    (
        "Sitzungen",
        [
            "can_view_meetings",
            "can_create_meetings",
            "can_edit_meetings",
            "can_delete_meetings",
            "can_view_non_public_meetings",
            "can_manage_attendance",
            "can_conduct_meetings",
        ],
    ),
    (
        "Vorlagen",
        [
            "can_view_papers",
            "can_create_papers",
            "can_edit_papers",
            "can_delete_papers",
            "can_approve_papers",
            "can_view_non_public_papers",
        ],
    ),
    (
        "Anträge & Protokolle",
        [
            "can_view_applications",
            "can_process_applications",
            "can_view_protocols",
            "can_create_protocols",
            "can_edit_protocols",
            "can_approve_protocols",
        ],
    ),
    (
        "Finanzen & Endgeräte",
        [
            "can_manage_allowances",
            "can_manage_devices",
        ],
    ),
    (
        "Verwaltung",
        [
            "can_manage_users",
            "can_manage_organizations",
            "can_manage_settings",
        ],
    ),
    (
        # Issue #221: nicht in der Administrator-Vollmacht enthalten (Funktionstrennung)
        "Kontrolle (Revision, Datenschutz)",
        [
            "can_view_audit_log",
            "can_export_audit_log",
        ],
    ),
    (
        "Zugänge",
        [
            "can_view_dashboard",
            # Session-API mit der eigenen Anmeldung (api/v1/auth.py)
            "can_access_api",
        ],
    ),
]


#: Gruppe der Matrix: Name und (Feld, Beschriftung) je Recht
Gruppe = tuple[str, list[tuple[str, Any]]]


def permission_fields() -> list[Gruppe]:
    """Alle wirksamen can_*-Felder der Rolle mit Label, gruppiert für die Matrix."""
    fields: dict[str, Any] = {
        f.name: getattr(f, "verbose_name", f.name)
        for f in SessionRole._meta.get_fields()
        if f.name.startswith("can_") and f.name not in HIDDEN_ROLE_FLAGS
    }
    grouped: list[Gruppe] = []
    seen: set[str] = set()
    for group_name, names in PERMISSION_GROUPS:
        entries = [(n, fields[n]) for n in names if n in fields]
        seen.update(n for n, _ in entries)
        if entries:
            grouped.append((group_name, entries))
    leftover = [(n, label) for n, label in sorted(fields.items()) if n not in seen]
    if leftover:
        grouped.append(("Sonstiges", leftover))
    return grouped


def is_last_admin_role(tenant: Any, role: Any) -> bool:
    """Ist dies die letzte Admin-Rolle, über die aktive Nutzer Admin sind?"""
    if not role.is_admin:
        return False
    has_admins_via_role = SessionUser.objects.filter(tenant=tenant, is_active=True, roles=role).exists()
    if not has_admins_via_role:
        return False
    other_admin_access = (
        SessionUser.objects.filter(administration_q(), tenant=tenant, is_active=True).exclude(roles=role).exists()
    )
    return not other_admin_access
