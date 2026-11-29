# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Motion/Antrag views for the Work module.
"""

import logging
import uuid

from django.shortcuts import get_object_or_404

logger = logging.getLogger("apps.work.motions")


from ..models import (
    DocumentFolder,
)


def _flatten_folder_tree(organization, membership=None):
    """
    Alle Ordner der Organisation als Vorordnungs-Liste [(folder, depth)].

    Grundlage für die Ordner-Spalte in der Dokumentliste und die
    "Verschieben nach"-Dropdowns (Einrückung über depth). Mit ``membership``
    fehlt „Nichtöffentliche Vorgänge“ samt Inhalt für alle, die ihn nicht öffnen dürfen (Issue #873).
    """
    folders = list(DocumentFolder.visible_to(organization, membership))
    children_map = {}
    for folder in folders:
        children_map.setdefault(folder.parent_id, []).append(folder)
    for siblings in children_map.values():
        siblings.sort(key=lambda f: (f.position, f.name.lower()))

    result = []

    def walk(parent_id, depth):
        for folder in children_map.get(parent_id, []):
            result.append((folder, depth))
            walk(folder.id, depth + 1)

    walk(None, 1)
    return result


def _get_org_folder_or_404(organization, folder_id, membership=None):
    """
    Ordner org-gebunden laden; ungültige IDs und fremde Ordner → 404.

    Mit ``membership``: „Nichtöffentliche Vorgänge“ (und darunter) nur für vereidigte Mitglieder, sonst 404
    wie ein fremder Ordner (Issue #873).
    """
    from django.http import Http404

    try:
        folder_uuid = uuid.UUID(str(folder_id))
    except (ValueError, AttributeError):
        raise Http404("Ordner nicht gefunden") from None
    return get_object_or_404(DocumentFolder.visible_to(organization, membership), id=folder_uuid)


def _broadcast_doc_reload(motion, version=None, ausser_fenster=""):
    """Offene Editoren neu laden lassen (``apps.work.motions.neuladen``); Befehle tun es nach dem Festschreiben."""
    from ..neuladen import editoren_neu_laden

    editoren_neu_laden(motion, version=version, ausser_fenster=ausser_fenster)


def _can_manage_folder(membership, folder) -> bool:
    """Ordner verwalten (umbenennen, verschieben, löschen, freigeben); Regel beim Befehl (``antrag_freigaben``)."""
    from apps.work.befehle.antrag_freigaben import ordner_verwalten_erlaubt

    return ordner_verwalten_erlaubt(membership, folder)


def _share_download_response(request, organization, allowed: bool):
    """
    Antwort nach dem Umschalten von „Herunterladen erlauben“ (Issue #582): zurück zur aufrufenden Work-Seite
    (``next``) oder 204 mit Neuladen für HTMX.
    """
    from django.contrib import messages
    from django.http import HttpResponse
    from django.shortcuts import redirect
    from django.utils.http import url_has_allowed_host_and_scheme

    next_url = request.POST.get("next", "")
    if next_url.startswith(f"/work/{organization.slug}/") and url_has_allowed_host_and_scheme(
        next_url, allowed_hosts=None
    ):
        messages.success(request, "Herunterladen erlaubt." if allowed else "Herunterladen abgeschaltet.")
        return redirect(next_url)
    return HttpResponse(status=204, headers={"HX-Refresh": "true"})


def befehl_fehler(ergebnis, *, ungueltig: int = 400):
    """
    JSON-Antwort der Endpunkte auf einen abgelehnten Befehl: ``{"error": Meldung}`` mit dem Status des Problems.

    Fehler im Inhalt (422) antworten wie bisher mit 400 (``ungueltig``), Fehler des Servers mit 500.
    """
    from django.http import JsonResponse

    status = ergebnis.problem.status if ergebnis.problem is not None else 500
    return JsonResponse({"error": ergebnis.meldung}, status=ungueltig if status == 422 else status)


def kennungen(werte) -> list[str]:
    """Gültige UUIDs aus einer Formularliste, ohne Wiederholungen (ungültige Angaben bleiben unbeachtet)."""
    gefunden: list[str] = []
    for wert in werte:
        try:
            kennung = str(uuid.UUID(str(wert).strip()))
        except (ValueError, AttributeError):
            continue
        if kennung not in gefunden:
            gefunden.append(kennung)
    return gefunden
