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

import re
from functools import lru_cache
from typing import Any
from urllib.parse import urlsplit

from django.conf import settings
from django.urls import Resolver404, get_urlconf, resolve

from apps.common.mixins import PermissionRequiredMixin

#: Zwischenspeicher je Anfrage: Adresse → erlaubt (eine Seite nennt dieselbe Adresse oft mehrfach)
_SPEICHER = "_work_wege"

_KENNUNG = re.compile(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}")
_LEERE_KENNUNG = "00000000-0000-0000-0000-000000000000"


def _view_klasse(pfad: str) -> tuple[type | None, str | None]:
    """
    View-Klasse und ``org_slug`` hinter einem Pfad. Welche View zuständig ist, hängt nicht von der Kennung des Objekts
    ab: Mit einer festen Kennung löst Django jede Art von Adresse je Organisation nur einmal auf statt für jede Zeile
    einer Liste (sonst über hundert Muster je Adresse). Der Anfang ``/work/<org_slug>/`` bleibt unverändert, auch ein
    Kurzname der Organisation kann wie eine Kennung aussehen.
    """
    teile = pfad.split("/", 3)
    if len(teile) == 4:
        teile[3] = _KENNUNG.sub(_LEERE_KENNUNG, teile[3])
    return _aufgeloest("/".join(teile), get_urlconf() or settings.ROOT_URLCONF)


@lru_cache(maxsize=4096)
def _aufgeloest(pfad: str, urlconf: Any) -> tuple[type | None, str | None]:
    try:
        treffer = resolve(pfad, urlconf)
    except Resolver404:
        return None, None
    if "work" not in treffer.namespaces:
        return None, None
    return getattr(treffer.func, "view_class", None), treffer.kwargs.get("org_slug")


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
    klasse, org_slug = _view_klasse(pfad)
    if klasse is None or not issubclass(klasse, PermissionRequiredMixin):
        return True
    if org_slug != organization.slug:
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
