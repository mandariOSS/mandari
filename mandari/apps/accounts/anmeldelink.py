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

Der Link gilt nur in dem Browser, der ihn angefordert hat (``browser_merken``): Die Sitzung dieses Browsers merkt
sich eine zufällige Kennung, der Link nennt sie, und seine Signatur schließt sie ein. Ein Link, der abfließt
(weitergeleitete Mail, Protokoll eines Proxys, Vorschau eines fremden Dienstes), meldet auf einem anderen Gerät
niemanden an; die Seite bietet dort an, einen neuen Link an dieselbe Adresse zu schicken (``erneut_anfordern``).
Wer das Postfach selbst mitliest, fordert im eigenen Browser einen Link an: Davor schützt die Bindung nicht,
sondern der zweite Faktor. Ans Netz (IP-Adresse) ist der Link nicht gebunden: Die wechselt zwischen WLAN und
Mobilfunk, und hinter einer Adresse sitzt oft ein ganzes Büro.

Die Mail trägt nur den Link. Das Ziel nach der Anmeldung (``next``) bleibt in der Sitzung des Browsers, der den Link
angefordert hat: Wer für eine fremde Adresse einen Link anfordert, bestimmt nicht, wo deren Inhaberin landet.

Die Mail verlässt nie die Anfrage: Die Ansicht sucht nach dem Senden der Antwort das Konto (``anfordern``) und legt
den Versand als Auftrag an (``link_senden``).
"""

from __future__ import annotations

import hashlib
import secrets
from typing import Any, Final

from django.conf import settings
from django.contrib.auth.tokens import PasswordResetTokenGenerator
from django.core.cache import cache
from django.core.exceptions import ValidationError
from django.tasks import TaskResultStatus, task
from django.urls import reverse
from django.utils.crypto import constant_time_compare
from django.utils.encoding import force_bytes
from django.utils.http import base36_to_int, urlsafe_base64_decode, urlsafe_base64_encode

from apps.common import mail
from apps.common.cache_ausfall import lesen_streng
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
#: Sitzung: Kennungen der Links, die dieser Browser angefordert hat (die jüngsten ``BROWSER_HOECHSTENS``)
BROWSER_SESSION_KEY: Final = "anmeldelink_browser"
BROWSER_HOECHSTENS: Final = 3


class _Generator(PasswordResetTokenGenerator):
    """
    Eigener Schlüsselraum: Ein Link zum Zurücksetzen des Passworts gilt hier nicht und umgekehrt. Die Signatur
    schließt die Kennung des anfordernden Browsers ein (``bindung``): Mit einer anderen Kennung gilt der Wert nicht.
    """

    key_salt = "apps.accounts.anmeldelink"

    def __init__(self, bindung: str) -> None:
        super().__init__()
        self.bindung = bindung

    def _make_hash_value(self, user: Any, timestamp: int) -> str:
        return f"{super()._make_hash_value(user, timestamp)}:{self.bindung}"


def aktiv() -> bool:
    """Ist die Anmeldung per Link in dieser Installation eingeschaltet (``LOGIN_LINK_ENABLED``, Standard aus)?"""
    return bool(getattr(settings, "LOGIN_LINK_ENABLED", False))


def browser_merken(request: Any) -> str:
    """
    Neue Kennung für einen Link, den dieser Browser gerade anfordert; die Sitzung merkt sie sich. Die Kennung steht
    später im Link. Sie allein nützt niemandem: Geprüft wird, ob die Sitzung des öffnenden Browsers sie kennt.
    """
    bindung = secrets.token_urlsafe(16)
    bisher = [wert for wert in request.session.get(BROWSER_SESSION_KEY, []) if isinstance(wert, str)]
    request.session[BROWSER_SESSION_KEY] = [*bisher, bindung][-BROWSER_HOECHSTENS:]
    return bindung


def vom_selben_browser(request: Any, bindung: str) -> bool:
    """Hat der Browser dieser Anfrage den Link mit der Kennung ``bindung`` angefordert?"""
    bekannt = request.session.get(BROWSER_SESSION_KEY, [])
    return any(isinstance(wert, str) and constant_time_compare(wert, bindung) for wert in bekannt)


def browser_vergessen(request: Any, bindung: str) -> None:
    """Die Kennung eines eingelösten Links aus der Sitzung nehmen."""
    bleibt = [wert for wert in request.session.get(BROWSER_SESSION_KEY, []) if wert != bindung]
    if bleibt:
        request.session[BROWSER_SESSION_KEY] = bleibt
    else:
        request.session.pop(BROWSER_SESSION_KEY, None)


def konto_fuer(email: str) -> Any:
    """
    Konto, das sich mit einem Link anmelden darf, oder ``None``: unbekannt, gesperrt, Adresse nicht bestätigt,
    Anmeldedienst, Demo abgelaufen.
    """
    for user in User.objects.mit_email(email).filter(is_active=True, email_verified=True):
        if anmeldehindernis(user) is None:
            return user
    return None


def pfad(user: Any, bindung: str) -> str:
    """Pfad des Links für ``user``, gültig im Browser mit der Kennung ``bindung``."""
    return reverse(
        "accounts:login_link_confirm",
        kwargs={
            "uidb64": urlsafe_base64_encode(force_bytes(user.pk)),
            "bindung": bindung,
            "token": _Generator(bindung).make_token(user),
        },
    )


def _einmalig(user: Any, token: str) -> str:
    return "accounts:anmeldelink:" + hashlib.sha256(f"{user.pk}:{token}".encode()).hexdigest()


def pruefen(uidb64: str, bindung: str, token: str) -> Any:
    """
    Konto zu einem gültigen, noch nicht eingelösten Link; sonst ``None``. Löst nichts ein. Ob der Browser der Anfrage
    ihn angefordert hat, prüft der Aufrufer (``vom_selben_browser``).
    """
    generator = _Generator(bindung)
    try:
        kennung = urlsafe_base64_decode(uidb64).decode()
        user = User.objects.filter(pk=kennung, is_active=True, email_verified=True).first()
        if user is None or not generator.check_token(user, token):
            return None
        alter = generator._num_seconds(generator._now()) - base36_to_int(token.split("-")[0])
    except (TypeError, ValueError, OverflowError, ValidationError):
        # kaputte Kennung oder kaputter Wert: schlicht ein ungültiger Link
        return None
    if alter > GUELTIG_SEKUNDEN or lesen_streng(_einmalig(user, token)):
        return None
    return user


def einloesen(user: Any, token: str) -> bool:
    """Link verbrauchen; ``False``, wenn er gerade schon eingelöst wurde."""
    return bool(cache.add(_einmalig(user, token), True, timeout=GUELTIG_SEKUNDEN + 60))


def anfordern(basis: str, email: str, bindung: str) -> bool:
    """
    Link für ``email`` anfordern, wenn es ein Konto dazu gibt, das sich so anmelden darf. ``basis`` ist die Adresse der
    Installation (``https://…``, ohne Pfad; ``views.mail_basis``), ``bindung`` die Kennung des anfordernden Browsers
    (``browser_merken``). Läuft nach dem Senden der Antwort: Ob es das Konto gibt, verrät so weder die Seite noch ihre
    Antwortzeit.

    Die Mail baut und versendet der Auftrag :func:`link_senden`. Er bekommt nur die Kennung des Kontos: Im Journal
    der Aufträge steht weder eine Adresse noch der Link. Die Kennung des Browsers steht dort; ohne dessen Sitzung
    nützt sie niemandem.
    """
    user = konto_fuer(email)
    if user is None:
        return False
    link_senden.enqueue(str(user.pk), basis, bindung)
    return True


def _ersatz(user: Any, token: str) -> str:
    return _einmalig(user, token) + ":neu"


def ersatz_vormerken(user: Any, token: str) -> bool:
    """
    Neuen Link vormerken, angefordert mit dem gültigen Link ``token`` aus einem anderen Browser (Seite „Link gilt in
    diesem Browser nicht“). Der vorgelegte Link belegt den Zugang zum Postfach. Darum zählt die Anforderung nicht ins
    Kontingent je Adresse, sondern einmal je vorgelegtem Link: Wer für eine fremde Adresse Links anfordert, sperrt
    deren Inhaberin so nicht aus. Mit jeder dieser Mails holt sie sich einen, der in ihrem Browser gilt.

    ``True`` nur für die erste Anforderung. Erst dann bekommt der Browser eine neue Kennung (``browser_merken``):
    Wiederholte Klicks verdrängten sonst die Kennung des schon verschickten Links aus der Sitzung.
    """
    return bool(cache.add(_ersatz(user, token), True, timeout=GUELTIG_SEKUNDEN + 60))


def erneut_anfordern(user: Any, token: str, basis: str, bindung: str) -> None:
    """
    Den vorgemerkten Link (``ersatz_vormerken``) für den Browser ``bindung`` in Auftrag geben. Kommt der Auftrag nicht
    zustande oder scheitert er sofort (ohne Worker läuft er im Aufruf), gibt das die Vormerkung zurück: Sonst sendete
    kein weiterer Versuch mit diesem Link mehr eine Mail.
    """
    try:
        ergebnis = link_senden.enqueue(str(user.pk), basis, bindung)
    except Exception:
        cache.delete(_ersatz(user, token))
        raise
    if ergebnis.status == TaskResultStatus.FAILED:
        cache.delete(_ersatz(user, token))


@task(queue_name="mail")
def link_senden(konto: str, basis: str, bindung: str) -> bool:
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
    context = {"link": basis.rstrip("/") + pfad(user, bindung), "minuten": GUELTIG_MINUTEN}
    html_body, body = render_email(
        "accounts/emails/login_link.html", context, text_template_name="accounts/emails/login_link.txt"
    )
    return bool(
        mail.send(kind=MAILART, subject="Dein Anmeldelink für mandari", body=body, html_body=html_body, to=[user.email])
    )
