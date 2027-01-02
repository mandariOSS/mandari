# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Rollen und Rechte-Matrix von Session (Issues #1589 und #775): gemeinsam für die Seiten, den Django-Admin und die Befehle
in ``apps.session.befehle.rollen``.
"""

from __future__ import annotations

import logging
from collections.abc import Collection
from dataclasses import dataclass
from typing import Any, Final

from django.db import transaction

from ..models import SessionUser
from ..rechte import katalog
from ..rechte.rollen import administration_q

logger = logging.getLogger(__name__)

#: Bisherige Rechtenamen, die der Befehl unter ``permissions`` annimmt (alle außer dem wirkungslosen)
SAMMELRECHTE: Final = tuple(
    name for name, leitrecht in katalog.LEITRECHTE.items() if leitrecht not in katalog.OHNE_WIRKUNG
)

#: Ereignis zu einer Rolle (Issue #775): angelegt, geändert, deaktiviert, reaktiviert oder gelöscht
ROLLE_GEAENDERT: Final = "session.role.changed"


@dataclass(frozen=True)
class Matrixrecht:
    """Ein Ankreuzfeld der Rechte-Matrix."""

    kennung: str
    bezeichnung: str
    gesetzt: bool
    #: Ändert die Person dieses Recht? Nur Rechte aus dem eigenen Umfang, sonst ist das Feld gesperrt
    vergebbar: bool


@dataclass(frozen=True)
class Matrixzeile:
    """Eine Objektart der Rechte-Matrix."""

    art: str
    bezeichnung: str
    rechte: tuple[Matrixrecht, ...]
    #: Kontrollrechte (#221): nicht in der Administrator-Vollmacht
    kontrolle: bool


def matrix(gesetzt: Collection[str] = (), vergebbar: Collection[str] | None = None) -> list[Matrixzeile]:
    """
    Rechte-Matrix nach Objektart in der Reihenfolge des Katalogs. Rechte ohne Wirkung und Rechte, deren Funktion es noch
    nicht gibt, stehen nicht darin. ``vergebbar``: Umfang der Person; ``None`` heißt ohne Einschränkung.
    """
    zeilen = []
    for art, bezeichnung in katalog.OBJEKTARTEN.items():
        rechte = [recht for recht in katalog.VERGEBBAR if recht.objektart == art]
        if not rechte:
            continue
        zeilen.append(
            Matrixzeile(
                art=art,
                bezeichnung=bezeichnung,
                rechte=tuple(
                    Matrixrecht(
                        kennung=recht.kennung,
                        bezeichnung=recht.bezeichnung,
                        gesetzt=recht.kennung in gesetzt,
                        vergebbar=vergebbar is None or recht.kennung in vergebbar,
                    )
                    for recht in rechte
                ),
                kontrolle=all(recht.kontrolle for recht in rechte),
            )
        )
    return zeilen


def rolle_melden(
    rolle: Any, aenderung: str, *, erteilt: Collection[str] = (), entzogen: Collection[str] = (), admin: bool = False
) -> None:
    """
    ``session.role.changed`` in der Transaktion des Befehls, nach dem Schalter der Session-Ereignisse des Mandanten (wie
    ``rechte.zuweisungen.melden``): ``aus`` nichts, ``aktiv`` scheitert mit der Änderung, ``schatten`` lässt sie
    bestehen. Wer daraus Zugriffe ableitet, sieht damit auch Änderungen, die keine Zuweisung betreffen.
    """
    from apps.events import CanonicalRef, publish, tenant_ref
    from apps.session import hub_events

    modus = hub_events.mode(rolle.tenant)
    if modus == hub_events.AUS:
        return

    def schreiben() -> None:
        publish(
            ROLLE_GEAENDERT,
            version=1,
            aggregate=CanonicalRef("Role", rolle.pk),
            tenant=tenant_ref("session", rolle.tenant_id),
            visibility="intern",
            payload={
                "role": str(rolle.pk),
                "change": aenderung,
                "admin": admin,
                "granted": sorted(erteilt),
                "revoked": sorted(entzogen),
            },
        )

    if modus == hub_events.AKTIV:
        schreiben()
        return
    try:
        with transaction.atomic():
            schreiben()
    except Exception as exc:  # noqa: BLE001 – Schattenbetrieb: die Rollenänderung geht vor
        logger.warning("Ereignis %s im Schattenbetrieb übersprungen (%s)", ROLLE_GEAENDERT, type(exc).__name__)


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
