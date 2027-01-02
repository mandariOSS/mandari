# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Rollenprüfungen über den Rechtekatalog (Issue #773): ob eine Person zur Administration gehört und welche Personen
eine Rolle mit bestimmten Katalogrechten haben – als Suchbedingung für Empfänger, Schutzregeln (letzter
Administrator-Zugang) und die Pflicht zum zweiten Faktor.

Welche Rolle ein Katalogrecht gewährt, beantwortet :func:`rollen_mit_recht_q` in der Datenbank genauso wie
``katalog.rechte_der_rolle`` für eine geladene Rolle: gespeicherte Rechte, abgeglichen mit den Häkchen (Issue #775);
die Administrator-Vollmacht umfasst alle Rechte außer den Kontrollrechten (``katalog.ADMIN_RECHTE``); deaktivierte
Rollen gewähren nichts. Grundlage sind wie bei ``permissions.role_permissions`` nur die mandantenweiten, unbefristeten
Rollen aus ``SessionUser.roles``. Befristete und begrenzte Zuweisungen gewähren Schreib- und Verwaltungsrechte erst mit den Schreibrechten mit Geltungsbereich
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
        return bool(session_user.roles.filter(is_admin=True, is_active=True).exists())
    return any(rolle.is_admin and rolle.is_active for rolle in session_user.roles.all())


def administration_q() -> Q:
    """Suchbedingung auf ``SessionUser``: Administrator-Rolle."""
    return Q(roles__is_admin=True, roles__is_active=True)


def _gespeichert(recht: str) -> Q:
    """Rolle hat das Recht gespeichert (Textsuche in der JSON-Liste; ``contains`` kennt SQLite für JSON nicht)."""
    return Q(rechte__icontains=f'"{recht}"')


def rollen_mit_recht_q(*rechte: str) -> Q:
    """
    Suchbedingung auf ``SessionRole``: Die aktive Rolle gewährt mindestens eines der Katalogrechte – gespeichert, über
    das Häkchen, aus dem es folgt, oder über die Administrator-Vollmacht (nicht für Kontrollrechte).

    Unbekannte Rechte sind ein Programmierfehler (``ValueError``), damit eine vertippte Kennung nicht still niemanden
    oder alle trifft.
    """
    unbekannt = sorted(recht for recht in rechte if recht not in katalog.KATALOG)
    if not rechte or unbekannt:
        raise ValueError(f"Unbekannte oder keine Rechte: {', '.join(unbekannt) or '–'}")
    teile: list[Q] = []
    if any(recht in katalog.ADMIN_RECHTE for recht in rechte):
        teile.append(Q(is_admin=True))
    for recht in rechte:
        eintrag = katalog.KATALOG[recht]
        if eintrag.herkunft is None:
            teile.append(_gespeichert(recht))
            continue
        haekchen = Q(**{f"can_{eintrag.herkunft}": True})
        if eintrag.leit:
            teile.append(haekchen)
            continue
        # Wie ``katalog.abgeglichen``: Bei einem Widerspruch zwischen Häkchen und Leitrecht gilt das Häkchen
        leit = _gespeichert(katalog.LEITRECHTE[eintrag.herkunft])
        teile.append(haekchen & (Q(rechte__isnull=True) | ~leit))
        teile.append(_gespeichert(recht) & (haekchen | ~leit))
    bedingung = teile[0]
    for teil in teile[1:]:
        bedingung |= teil
    return Q(is_active=True) & bedingung


def rolle_mit_recht_q(*rechte: str) -> Q:
    """
    Suchbedingung auf ``SessionUser``: Eine Rolle der Person gewährt mindestens eines der Katalogrechte
    (:func:`rollen_mit_recht_q`).
    """
    from apps.session.models import SessionRole

    return Q(roles__in=SessionRole._base_manager.filter(rollen_mit_recht_q(*rechte)).values("pk"))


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
