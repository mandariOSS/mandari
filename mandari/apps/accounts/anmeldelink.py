# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Anmeldelink per E-Mail (Issue #1923): Der Link ersetzt das Passwort, nie den zweiten Faktor.

Ablauf: Adresse eingeben → Mail mit Link (15 Minuten gültig) → Seite „Als … anmelden“ → Knopf. Erst der Knopf (POST)
löst den Link ein; Link-Prüfer in Mailprogrammen rufen Links vorab auf und lösen so nichts aus. Danach geht es weiter
wie nach dem richtigen Passwort: zweiter Schritt, Pflicht-Einrichtung oder angemeldet (``views.weiter_nach_erster_pruefung``).

Warum ein Link und kein Code: Einen Code tippt die Person ab, auch auf einer gefälschten Seite, die ihn sofort
weiterreicht. Ein Link führt immer zur echten Adresse und meldet den Browser an, der ihn öffnet.

Der Link ist ein signierter Wert ohne Tabelle, gebaut wie Djangos Link zum Zurücksetzen des Passworts: Er hängt am
Passwort-Hash und an der letzten Anmeldung des Kontos. Jede abgeschlossene Anmeldung und jeder Passwortwechsel macht
ältere Links ungültig. Dass ein Link nur einmal eingelöst wird, auch wenn danach noch der zweite Schritt aussteht,
hält der Cache fest.

Einen Link bekommen nur Konten mit bestätigter Adresse (``konto_fuer``), und er bestätigt selbst keine Adresse: Ein
Konto, das jemand mit einer fremden Adresse und eigenem Passwort angelegt hat, öffnet er der Inhaberin des Postfachs
nicht. Sonst arbeitete sie in einem Konto, in das sich die andere Person weiter mit ihrem Passwort anmeldet.

Die Mail trägt nur den Link. Das Ziel nach der Anmeldung (``next``) bleibt in der Sitzung des Browsers, der den Link
angefordert hat: Wer für eine fremde Adresse einen Link anfordert, bestimmt nicht, wo deren Inhaberin landet.

Die Mail verlässt nie die Anfrage: Die Ansicht sucht nach dem Senden der Antwort das Konto (``anfordern``) und legt
den Versand als Auftrag an (``link_senden``).
"""

from __future__ import annotations

import hashlib
from typing import Any, Final

from django.conf import settings
from django.contrib.auth.tokens import PasswordResetTokenGenerator
from django.core.cache import cache
from django.core.exceptions import ValidationError
from django.tasks import task
from django.urls import reverse
from django.utils.encoding import force_bytes
from django.utils.http import base36_to_int, urlsafe_base64_decode, urlsafe_base64_encode

from apps.common import mail
from apps.common.email import render_email

from .forms import anmeldehindernis
from .models import User

GUELTIG_SEKUNDEN: Final = 15 * 60
GUELTIG_MINUTEN: Final = GUELTIG_SEKUNDEN // 60
MAILS_PER_IP_PER_HOUR: Final = 10
MAILS_PER_ADDRESS_PER_HOUR: Final = 3
MAILART: Final = "konto.anmeldelink"
#: Grund der Anmeldung im Sicherheitsprotokoll
GRUND: Final = "Anmeldelink"


class _Generator(PasswordResetTokenGenerator):
    """Eigener Schlüsselraum: Ein Link zum Zurücksetzen des Passworts gilt hier nicht und umgekehrt."""

    key_salt = "apps.accounts.anmeldelink"


_generator = _Generator()


def aktiv() -> bool:
    """Ist die Anmeldung per Link in dieser Installation eingeschaltet (``LOGIN_LINK_ENABLED``)?"""
    return bool(getattr(settings, "LOGIN_LINK_ENABLED", True))


def konto_fuer(email: str) -> Any:
    """
    Konto, das sich mit einem Link anmelden darf, oder ``None``: unbekannt, gesperrt, Adresse nicht bestätigt,
    Anmeldedienst, Demo abgelaufen.
    """
    for user in User.objects.mit_email(email).filter(is_active=True, email_verified=True):
        if anmeldehindernis(user) is None:
            return user
    return None


def pfad(user: Any) -> str:
    """Pfad des Links für ``user``."""
    return reverse(
        "accounts:login_link_confirm",
        kwargs={"uidb64": urlsafe_base64_encode(force_bytes(user.pk)), "token": _generator.make_token(user)},
    )


def _einmalig(user: Any, token: str) -> str:
    return "accounts:anmeldelink:" + hashlib.sha256(f"{user.pk}:{token}".encode()).hexdigest()


def pruefen(uidb64: str, token: str) -> Any:
    """Konto zu einem gültigen, noch nicht eingelösten Link; sonst ``None``. Löst nichts ein."""
    try:
        kennung = urlsafe_base64_decode(uidb64).decode()
        user = User.objects.filter(pk=kennung, is_active=True, email_verified=True).first()
        if user is None or not _generator.check_token(user, token):
            return None
        alter = _generator._num_seconds(_generator._now()) - base36_to_int(token.split("-")[0])
    except (TypeError, ValueError, OverflowError, ValidationError):
        # kaputte Kennung oder kaputter Wert: schlicht ein ungültiger Link
        return None
    if alter > GUELTIG_SEKUNDEN or cache.get(_einmalig(user, token)):
        return None
    return user


def einloesen(user: Any, token: str) -> bool:
    """Link verbrauchen; ``False``, wenn er gerade schon eingelöst wurde."""
    return bool(cache.add(_einmalig(user, token), True, timeout=GUELTIG_SEKUNDEN + 60))


def anfordern(basis: str, email: str) -> bool:
    """
    Link für ``email`` anfordern, wenn es ein Konto dazu gibt, das sich so anmelden darf. ``basis`` ist die Adresse der
    Installation, unter der die Person den Link angefordert hat (``https://…``, ohne Pfad). Läuft nach dem Senden der
    Antwort: Ob es das Konto gibt, verrät so weder die Seite noch ihre Antwortzeit.

    Die Mail baut und versendet der Auftrag :func:`link_senden`. Er bekommt nur die Kennung des Kontos: Im Journal
    der Aufträge steht weder eine Adresse noch der Link.
    """
    user = konto_fuer(email)
    if user is None:
        return False
    link_senden.enqueue(str(user.pk), basis)
    return True


@task(queue_name="mail")
def link_senden(konto: str, basis: str) -> bool:
    """
    Auftrag: Mail mit dem Anmeldelink an das Konto ``konto``. Läuft im Worker, wenn Aufträge über das Journal laufen,
    sonst sofort im Aufruf. Der Link entsteht erst hier: Seine 15 Minuten zählen ab der Übergabe an den Postausgang,
    der die Mail in der Regel binnen Sekunden versendet.

    Scheitert die Übergabe, scheitert der Auftrag: Der Worker wiederholt ihn dann, mit einem neuen Link. ``False``
    heißt nur, dass das Konto inzwischen keinen Link mehr bekommt.
    """
    user = User.objects.filter(pk=konto, is_active=True, email_verified=True).first()
    if user is None or anmeldehindernis(user) is not None:
        return False
    context = {"link": basis.rstrip("/") + pfad(user), "minuten": GUELTIG_MINUTEN}
    html_body, body = render_email(
        "accounts/emails/login_link.html", context, text_template_name="accounts/emails/login_link.txt"
    )
    return bool(
        mail.send(kind=MAILART, subject="Dein Anmeldelink für mandari", body=body, html_body=html_body, to=[user.email])
    )
