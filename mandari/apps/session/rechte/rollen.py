# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Rollenprüfungen über den Rechtekatalog (Issue #773): ob eine Person zur Administration gehört und welche Personen
eine Rolle mit bestimmten Katalogrechten haben – als Suchbedingung für Empfänger, Schutzregeln (letzter
Administrator-Zugang) und die Pflicht zum zweiten Faktor.

Welches Häkchen ein Katalogrecht gewährt, steht nur im Katalog (Herkunft des Rechts); die Administrator-Vollmacht
umfasst alle Rechte außer den Kontrollrechten (``katalog.ADMIN_RECHTE``). Grundlage sind wie bei
``permissions.role_permissions`` nur die mandantenweiten, unbefristeten Rollen aus ``SessionUser.roles``. Befristete
und begrenzte Zuweisungen gewähren Schreib- und Verwaltungsrechte erst mit den Schreibrechten mit Geltungsbereich
(0.16); dann ändert sich die Antwort an dieser Stelle.
"""

from __future__ import annotations

from typing import Any

from django.db.models import Q

from . import katalog


def ist_administration(session_user: Any, *, frisch: bool = False) -> bool:
    """
    Hat die Person eine Administrator-Rolle? Nutzt vorgeladene Rollen; ``frisch`` fragt immer die Datenbank – für
    Schutzregeln wie den letzten Administrator-Zugang, die nicht an einem älteren Stand hängen dürfen.
    """
    if not session_user:
        return False
    if frisch:
        return bool(session_user.roles.filter(is_admin=True).exists())
    return any(rolle.is_admin for rolle in session_user.roles.all())


def administration_q() -> Q:
    """Suchbedingung auf ``SessionUser``: Administrator-Rolle."""
    return Q(roles__is_admin=True)


def rolle_mit_recht_q(*rechte: str) -> Q:
    """
    Suchbedingung auf ``SessionUser``: Eine Rolle der Person gewährt mindestens eines der Katalogrechte – über das
    Häkchen, aus dem das Recht folgt, oder über die Administrator-Vollmacht (nicht für Kontrollrechte).

    Unbekannte Rechte sind ein Programmierfehler (``ValueError``), damit eine vertippte Kennung nicht still niemanden
    oder alle trifft.
    """
    unbekannt = sorted(recht for recht in rechte if recht not in katalog.KATALOG)
    if not rechte or unbekannt:
        raise ValueError(f"Unbekannte oder keine Rechte: {', '.join(unbekannt) or '–'}")
    teile: list[Q] = []
    if any(recht in katalog.ADMIN_RECHTE for recht in rechte):
        teile.append(administration_q())
    herkuenfte = sorted({herkunft for recht in rechte if (herkunft := katalog.KATALOG[recht].herkunft)})
    teile.extend(Q(**{f"roles__can_{herkunft}": True}) for herkunft in herkuenfte)
    if not teile:
        raise ValueError(f"Kein Häkchen und keine Vollmacht gewähren {', '.join(rechte)}")
    bedingung = teile[0]
    for teil in teile[1:]:
        bedingung |= teil
    return bedingung


def hat_rolle_mit_recht(session_user: Any, recht: str) -> bool:
    """
    Gewährt eine Rolle der Person das Katalogrecht? Dieselbe Frage wie :func:`rolle_mit_recht_q`, für eine schon
    geladene Person (nutzt vorgeladene Rollen) und ohne Vertretungen – etwa für Personen, die jemand vertritt.
    """
    if recht not in katalog.KATALOG:
        raise ValueError(f"Unbekanntes Recht: {recht}")
    if not session_user:
        return False
    return any(recht in katalog.rechte_der_rolle(rolle) for rolle in session_user.roles.all())
