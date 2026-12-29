# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Wege ohne Recht ausblenden (Issue #951, Entscheidung Sven vom 07.12.2026).

In Work zeigen Knöpfe und Links nur Wege, die die Person auch gehen darf. Statt jede Stelle
mit einer eigenen Bedingung zu versehen, lesen die Bausteine (``c-ui.button``, ``c-ui.symbolknopf``,
``c-ui.textlink``, ``c-rahmen.menue-eintrag``, ``c-rahmen.reiter-link``, ``c-rahmen.blatt-link``) ihr Ziel und fragen
:func:`ziel_erlaubt`. Die Funktion löst die Adresse auf und prüft die Rechte der Ziel-View, genau die, mit denen
``PermissionRequiredMixin`` die Anfrage dort abweist (``permission_required``, ``permission_require_all``, bei Gästen
``guest_allowed``). Verweigert die Ziel-View die Person sicher, fehlt der Knopf; in allen anderen Fällen (fremde
Adresse, unbekannte View, Rechte erst am Objekt) bleibt er stehen.

Das Ausblenden ist nur Oberfläche: Jede View und jeder Befehl prüft die Rechte weiter selbst. Wer das Recht hat, sieht
alles. Der Rahmen selbst (Seitenleiste, „Mehr“, Reiter, Brotkrumen) filtert über :func:`pfad_erlaubt`.
"""

from __future__ import annotations

from typing import Any
from urllib.parse import urlsplit

from django.urls import Resolver404, resolve

from apps.common.mixins import PermissionRequiredMixin

#: Zwischenspeicher je Anfrage: Adresse → erlaubt (eine Seite nennt dieselbe Adresse oft mehrfach)
_SPEICHER = "_work_wege"


def _view_klasse(pfad: str) -> tuple[type | None, dict[str, Any]]:
    try:
        treffer = resolve(pfad)
    except Resolver404:
        return None, {}
    if "work" not in treffer.namespaces:
        return None, {}
    return getattr(treffer.func, "view_class", None), dict(treffer.kwargs)


def ziel_erlaubt(request: Any, adresse: Any) -> bool:
    """
    False nur, wenn die Work-View hinter ``adresse`` die Person sicher abweist (403 bzw. Gast-Umleitung). Fremde
    Adressen, Adressen einer anderen Organisation, Views ohne Rechteangabe und Anfragen ohne Mitgliedschaft gelten als
    erlaubt; dort entscheidet wie bisher die View.
    """
    if not adresse:
        return True
    teile = urlsplit(str(adresse))
    if teile.scheme or teile.netloc or not teile.path.startswith("/"):
        return True
    membership = getattr(request, "membership", None)
    organization = getattr(request, "organization", None)
    if membership is None or organization is None:
        return True
    speicher: dict[str, bool] = request.__dict__.setdefault(_SPEICHER, {})
    if teile.path not in speicher:
        speicher[teile.path] = _erlaubt(teile.path, membership, organization)
    return speicher[teile.path]


def pfad_erlaubt(pfad: str, membership: Any, organization: Any) -> bool:
    """
    Wie :func:`ziel_erlaubt`, aber für einen fertigen Pfad und ohne Anfrage: Der Rahmen
    (:func:`apps.work.rahmen.navigation`) zeigt Bereiche, Unterpunkte und Reiter nur, wenn die Person sie öffnen darf.
    """
    if not pfad or membership is None or organization is None:
        return True
    return _erlaubt(pfad, membership, organization)


def _erlaubt(pfad: str, membership: Any, organization: Any) -> bool:
    klasse, kwargs = _view_klasse(pfad)
    if klasse is None or not issubclass(klasse, PermissionRequiredMixin):
        return True
    if kwargs.get("org_slug") != organization.slug:
        return True
    if getattr(membership, "is_guest", False):
        # Gäste erreichen nur freigegebene Views; alle anderen leiten auf die Gast-Übersicht um
        return bool(getattr(klasse, "guest_allowed", False))
    rechte = klasse.permission_required
    if not rechte:
        return True
    liste = [rechte] if isinstance(rechte, str) else list(rechte)
    pruefung = all if klasse.permission_require_all else any
    return pruefung(membership.has_permission(recht) for recht in liste)
