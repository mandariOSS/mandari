# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Konto zur Adresse einer Einladung anlegen, gemeinsam für den Zugang zum Sitzungsdienst (Issue #27) und das Mandatskonto
(Issue #1899).

Der Link der Einladung kam per E-Mail: Die Adresse ist damit bestätigt, und die Seite darf sagen, dass es zu ihr schon
ein Konto gibt. Geprüft wird die Einladung vorher von der Seite, die diese Funktion ruft.
"""

from __future__ import annotations

from django.contrib.auth import login
from django.contrib.auth.password_validation import validate_password
from django.core.exceptions import ValidationError
from django.http import HttpRequest

from apps.accounts import nutzungsbedingungen
from apps.accounts.models import User
from apps.accounts.services import SessionService

KONTO_VORHANDEN = "Für diese E-Mail existiert bereits ein Konto. Bitte zuerst anmelden."


def konto_vorhanden(email: str) -> bool:
    """Gibt es zur Adresse schon ein Konto (Groß- und Kleinschreibung zählt nicht)?"""
    return bool(User.objects.mit_email(email).exists())


def konto_anlegen(request: HttpRequest, email: str) -> list[str]:
    """Konto mit den Angaben des Formulars anlegen und anmelden; leere Liste bei Erfolg, sonst die Meldungen."""
    if nutzungsbedingungen.fassung() is not None and not request.POST.get(nutzungsbedingungen.FELD):
        return [nutzungsbedingungen.FEHLT]
    password = request.POST.get("password", "")
    if password != request.POST.get("password_confirm", ""):
        return ["Die Passwörter stimmen nicht überein."]
    try:
        validate_password(password)
    except ValidationError as exc:
        return list(exc.messages)
    user = User.objects.create_user(  # type: ignore[no-untyped-call]
        email=email,
        password=password,
        first_name=request.POST.get("first_name", "").strip()[:150],
        last_name=request.POST.get("last_name", "").strip()[:150],
        email_verified=True,
        **nutzungsbedingungen.angaben(),
    )
    nutzungsbedingungen.festhalten(user, request)
    login(request, user)
    # In die Geräteliste wie jede Anmeldung: Dort lässt sich die Sitzung sehen und beenden
    if request.session.session_key:
        SessionService.create_session(user, request, request.session.session_key)
    return []
