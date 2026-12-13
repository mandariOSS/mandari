# SPDX-License-Identifier: AGPL-3.0-or-later
"""
E-Mail-Adresse nachträglich bestätigen (Issue #1923).

Ein Konto ohne bestätigte Adresse bekommt keinen Anmeldelink und kann keinen Passkey hinzufügen. Bestätigt wurde die
Adresse bisher nur nebenbei: beim Annehmen einer Einladung, bei der Selbstregistrierung oder über „Passwort
vergessen“. Hier kann die Person es selbst anstoßen.

Ablauf: Nach der Anmeldung weist mandari einmal auf die unbestätigte Adresse hin (``hinweis_merken``) → die Person
fordert auf der Seite „E-Mail-Adresse bestätigen“ die Mail an → Mail mit Link (48 Stunden gültig) → Seite hinter dem
Link → Knopf. Erst der Knopf (POST) bestätigt; Link-Prüfer in Mailprogrammen rufen Links vorab auf und lösen so nichts
aus.

Bestätigt wird nur das Konto, mit dem die Person angemeldet ist, und nur wenn der Link zu diesem Konto gehört: Der
Link beweist die Kontrolle über das Postfach, die Anmeldung die über das Konto. Erst beides zusammen zeigt, dass das
Konto der Inhaberin des Postfachs gehört. Ein Konto, das jemand mit einer fremden Adresse angelegt hat, bestätigt der
Link deshalb nie: Die Inhaberin des Postfachs kann sich dort nicht anmelden, und wer sich anmelden kann, kommt nicht
an den Link. Die Mail geht nur auf Anforderung des angemeldeten Kontos an dessen eigene Adresse. Eine offene Sitzung
allein genügt zum Bestätigen nicht (gemeinsam genutzter Rechner): Die Seiten verlangen eine frische Anmeldung
(``views_adresse.py``).

Der Beleg ist vom selben Typ wie bei der Selbstregistrierung (``EmailVerificationToken``, gespeichert nur als Hash),
aber an seinen Zweck gebunden (``ZWECK``): Die Seite der Selbstregistrierung löst ihn nicht ein, und deren Links
gelten hier nicht. Den Versand übernimmt ein Auftrag, der den Link erst selbst erzeugt: Im Journal der Aufträge steht
weder eine Adresse noch der Link. Ein eingelöster Beleg wird gelöscht, abgelaufene räumt die nächste Anforderung weg:
Der Beleg nennt die Adresse und nützt danach niemandem mehr.
"""

from __future__ import annotations

import logging
from typing import Any, Final

from django.db import transaction
from django.db.models import Q
from django.tasks import TaskResultStatus, task
from django.urls import reverse
from django.utils import timezone

from apps.common import mail
from apps.common.email import render_email
from apps.common.tokens import new_token

from .models import EmailVerificationToken, User
from .services import confirm_email

logger = logging.getLogger(__name__)

GUELTIG_STUNDEN: Final = 48
#: Angefordert wird nur angemeldet und nur an die eigene Adresse: Die Grenze je Adresse und je Konto trägt. Die je
#: IP-Adresse liegt hoch, weil ein Büro oder Rathaus oft hinter einer einzigen Adresse sitzt.
MAILS_PER_IP_PER_HOUR: Final = 30
MAILS_PER_ADDRESS_PER_HOUR: Final = 3
MAILS_PER_ACCOUNT_PER_DAY: Final = 5
MAILART: Final = "konto.adresse"
#: Zweckbindung des Belegs: Gespeichert ist der Hash aus diesem Vorsatz und dem Token im Link. Die Selbstregistrierung
#: nutzt denselben Typ, prüft aber keine frische Anmeldung und tritt einer Organisation bei. Sie hasht das Token ohne
#: Vorsatz und findet diese Belege deshalb nicht.
ZWECK: Final = "adresse-bestaetigen:"
#: Sitzung: Nach dieser Anmeldung steht der Hinweis auf die unbestätigte Adresse noch aus
HINWEIS_SESSION_KEY: Final = "adresse_hinweis"


def offen(user: Any) -> bool:
    """Hat dieses Konto seine Adresse noch nicht bestätigt (und kann es das hier tun)?"""
    return bool(getattr(user, "is_authenticated", False) and user.is_active and not user.email_verified)


def hinweis_merken(request: Any, user: Any) -> None:
    """Nach der Anmeldung: Der nächste Seitenaufruf weist einmal auf die unbestätigte Adresse hin."""
    if offen(user):
        request.session[HINWEIS_SESSION_KEY] = True


def hinweis_abholen(request: Any) -> bool:
    """
    Steht der Hinweis dieser Anmeldung noch aus? Er wird damit verbraucht. Hat die Person ihre Adresse inzwischen
    bestätigt, entfällt er.
    """
    sitzung = getattr(request, "session", None)
    if sitzung is None or not sitzung.pop(HINWEIS_SESSION_KEY, False):
        return False
    return offen(getattr(request, "user", None))


def anfordern(user: Any, basis: str) -> bool:
    """
    Bestätigungsmail für das angemeldete Konto ``user`` anfordern. ``basis`` ist die Adresse der Installation
    (``https://…``, ohne Pfad; ``views.mail_basis``). ``False``: Die Adresse ist schon bestätigt, oder der Versand ist
    gleich gescheitert (ohne Worker läuft der Auftrag im Aufruf). Über das Journal übernimmt der Worker; scheitert er,
    wiederholt er den Auftrag.
    """
    if not offen(user):
        return False
    ergebnis = link_senden.enqueue(str(user.pk), basis)
    if ergebnis.status == TaskResultStatus.FAILED:
        return False
    return not (ergebnis.status == TaskResultStatus.SUCCESSFUL and ergebnis.return_value is False)


@task(queue_name="mail")
def link_senden(konto: str, basis: str) -> bool:
    """
    Auftrag: Mail mit dem Bestätigungslink an das Konto ``konto``. Der Link entsteht erst hier. Scheitert die Übergabe
    an den Mail-Dienst, scheitert der Auftrag: Der Worker wiederholt ihn dann, mit einem neuen Link.
    """
    user = User.objects.filter(pk=konto, is_active=True, email_verified=False).first()
    if user is None:
        return False
    # Verbrauchte und abgelaufene Belege des Kontos gehen (auch die einer früheren Selbstregistrierung)
    EmailVerificationToken.objects.filter(user=user).filter(
        Q(verified_at__isnull=False) | Q(expires_at__lt=timezone.now())
    ).delete()
    token = new_token()
    EmailVerificationToken.create_for_user(user, valid_hours=GUELTIG_STUNDEN, raw=ZWECK + token)
    pfad = reverse("accounts:adresse_bestaetigen_link", kwargs={"token": token})
    context = {"link": basis.rstrip("/") + pfad, "stunden": GUELTIG_STUNDEN}
    html_body, body = render_email(
        "accounts/emails/adresse_bestaetigen.html",
        context,
        text_template_name="accounts/emails/adresse_bestaetigen.txt",
    )
    return bool(
        mail.send(
            kind=MAILART,
            subject="Bitte bestätige deine E-Mail-Adresse für mandari",
            body=body,
            html_body=html_body,
            to=[user.email],
        )
    )


def finden(token: str) -> EmailVerificationToken | None:
    """Gültiger, noch nicht eingelöster Bestätigungslink für die heutige Adresse eines aktiven Kontos; sonst ``None``."""
    beleg = EmailVerificationToken.find_by_token(ZWECK + token, EmailVerificationToken.objects.select_related("user"))
    if beleg is None or not beleg.is_valid:
        return None
    user = beleg.user
    if not user.is_active or user.email.lower() != beleg.email.lower():
        return None
    return beleg


def bestaetigen(beleg: EmailVerificationToken, account: Any) -> bool:
    """
    Link einlösen (einmalig) und die Adresse des Kontos als bestätigt vermerken. ``account`` ist das angemeldete
    Konto; es muss das Konto des Links sein. ``False``: fremdes Konto, der Link wurde gerade schon eingelöst, oder
    die Adresse des Kontos ist inzwischen eine andere.

    Der eingelöste Beleg wird gelöscht. Ein zweiter, noch offener Link aus einer früheren Mail bleibt bis zu seinem
    Ablauf bestehen (er kann zu einer Selbstregistrierung gehören); an der bestätigten Adresse ändert er nichts.
    """
    if account.pk != beleg.user_id:
        return False
    with transaction.atomic():
        # Das Konto neu und gesperrt lesen: Ändert die Administration die Adresse zwischen dem Prüfen des Links und
        # hier, bestätigt der Beleg für die alte Adresse die neue nicht.
        konto = User.objects.select_for_update().filter(pk=beleg.user_id, is_active=True).first()
        if konto is None or konto.email.lower() != beleg.email.lower():
            return False
        eingeloest, _ = EmailVerificationToken.objects.filter(pk=beleg.pk, verified_at__isnull=True).delete()
        if not eingeloest:
            return False
        confirm_email(konto)
    logger.info("E-Mail-Adresse nachträglich bestätigt: Konto %s", beleg.user_id)
    return True
