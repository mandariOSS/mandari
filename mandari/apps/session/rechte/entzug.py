# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Entzogene Rechte wirken in offenen Seiten sofort (Issue #1883).

Über HTTP rechnet Session die Rechte bei jeder Anfrage neu. Eine offene Seite bekommt daneben Hinweise („Sitzung
geändert“) und Anwesenheit über ``ws/echtzeit/``; ihre Themen prüft der Consumer beim Abonnieren und danach in Abständen.
Damit ein Entzug nicht erst mit der nächsten Prüfung greift, melden Signale hier jede Änderung, die Zugriff nehmen kann,
an die Verbindungen der betroffenen Konten (``echtzeit.rechte_geaendert``):

- Konto im Mandanten deaktiviert oder entfernt, seine Rollen oder Ämter geändert;
- Rolle geändert oder gelöscht: alle Konten mit dieser Rolle, auch über Zuweisungen mit Frist oder Geltungsbereich;
- Zuweisung angelegt, geändert oder gelöscht;
- benannter Kreis eines vertraulichen Objekts geändert, Mandant gesperrt oder Schalter „Rechte mit Geltungsbereich“
  geändert: alle Konten des Mandanten (wer betroffen ist, wäre teurer zu bestimmen als die Nachprüfung);
- Besetzung oder Person eines Mandatskontos geändert.

Änderungen ohne Signal (``queryset.update()``, SQL) fängt die Prüffrist des Consumers auf; Aufrufer solcher Wege melden
selbst (``konten_melden``). Die Meldung geht erst nach dem Commit hinaus und bricht die auslösende Änderung nie ab.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any, Final

from django.db.models import Q
from django.db.models.signals import m2m_changed, post_delete, post_save, pre_delete

from apps.common.echtzeit import rechte_geaendert

_UID: Final = "session_rechte_entzug"
#: Felder, deren alleinige Änderung an einem Konto im Mandanten keine Rechte ändert
_KONTO_OHNE_RECHTE: Final = frozenset({"last_access", "settings"})
#: Felder des Mandanten, an denen Rechte hängen
_MANDANT_RECHTE: Final = frozenset({"is_active", "scoped_permissions_enabled"})


def konten_melden(session_user_ids: Iterable[Any]) -> None:
    """Rechte dieser Konten im Mandanten haben sich geändert (Kennungen von ``SessionUser``)."""
    from apps.session.models import SessionUser

    rechte_geaendert(SessionUser.objects.filter(pk__in=list(session_user_ids)).values_list("user_id", flat=True))


def _alle_im_mandanten(tenant_id: Any) -> None:
    from apps.session.models import SessionUser

    rechte_geaendert(SessionUser.objects.filter(tenant_id=tenant_id).values_list("user_id", flat=True))


def _konto(sender: Any, instance: Any, created: bool = False, raw: bool = False, **kwargs: Any) -> None:
    felder = kwargs.get("update_fields")
    if created or raw or (felder is not None and set(felder) <= _KONTO_OHNE_RECHTE):
        return
    rechte_geaendert([instance.user_id])


def _rollen_und_aemter(sender: Any, instance: Any, action: str, reverse: bool, pk_set: Any, **kwargs: Any) -> None:
    from apps.session.models import SessionRole

    if action == "pre_clear" and reverse:
        # ``rolle.users.clear()``: danach sind die Konten nicht mehr zu ermitteln (gemeldet wird nach dem Commit)
        konten = instance.users if isinstance(instance, SessionRole) else instance.assigned_users
        rechte_geaendert(konten.values_list("user_id", flat=True))
    elif action not in ("post_add", "post_remove", "post_clear"):
        return
    elif not reverse:
        rechte_geaendert([instance.user_id])
    elif pk_set:
        konten_melden(pk_set)


def _rolle(sender: Any, instance: Any, created: bool = False, raw: bool = False, **kwargs: Any) -> None:
    """Rolle gespeichert oder (vor dem Löschen, danach fehlen die Zuordnungen) gelöscht."""
    from apps.session.models import SessionUser

    if created or raw:
        return
    rechte_geaendert(
        SessionUser.objects.filter(Q(roles=instance) | Q(role_assignments__role=instance))
        .values_list("user_id", flat=True)
        .distinct()
    )


def _zuweisung(sender: Any, instance: Any, raw: bool = False, **kwargs: Any) -> None:
    if not raw:
        konten_melden([instance.user_id])


def _kreis(sender: Any, instance: Any, raw: bool = False, **kwargs: Any) -> None:
    if not raw:
        _alle_im_mandanten(instance.tenant_id)


def _mandant(sender: Any, instance: Any, created: bool = False, raw: bool = False, **kwargs: Any) -> None:
    felder = kwargs.get("update_fields")
    if created or raw or (felder is not None and not set(felder) & _MANDANT_RECHTE):
        return
    _alle_im_mandanten(instance.pk)


def _besetzung(sender: Any, instance: Any, raw: bool = False, **kwargs: Any) -> None:
    from apps.session.models import SessionPerson

    if not raw:
        rechte_geaendert(SessionPerson.objects.filter(pk=instance.person_id).values_list("account_id", flat=True))


def _person(sender: Any, instance: Any, created: bool = False, raw: bool = False, **kwargs: Any) -> None:
    if not created and not raw:
        rechte_geaendert([instance.account_id])


def register() -> None:
    """Signale anmelden (aus ``SessionConfig.ready``, nur mit aktivem Session)."""
    from apps.session.models import (
        SessionConfidentialAccess,
        SessionOrganizationMembership,
        SessionPerson,
        SessionRole,
        SessionRoleAssignment,
        SessionTenant,
        SessionUser,
    )

    m2m_changed.connect(_rollen_und_aemter, sender=SessionUser.roles.through, dispatch_uid=f"{_UID}_rollen")
    m2m_changed.connect(_rollen_und_aemter, sender=SessionUser.departments.through, dispatch_uid=f"{_UID}_aemter")
    pre_delete.connect(_rolle, sender=SessionRole, dispatch_uid=f"{_UID}_rolle_loeschen")
    post_save.connect(_rolle, sender=SessionRole, dispatch_uid=f"{_UID}_rolle_speichern")
    post_save.connect(_mandant, sender=SessionTenant, dispatch_uid=f"{_UID}_mandant_speichern")
    empfaenger: tuple[tuple[Any, Any], ...] = (
        (SessionUser, _konto),
        (SessionRoleAssignment, _zuweisung),
        (SessionConfidentialAccess, _kreis),
        (SessionOrganizationMembership, _besetzung),
        (SessionPerson, _person),
    )
    for modell, funktion in empfaenger:
        post_save.connect(funktion, sender=modell, dispatch_uid=f"{_UID}_{modell.__name__}_speichern")
        post_delete.connect(funktion, sender=modell, dispatch_uid=f"{_UID}_{modell.__name__}_loeschen")
