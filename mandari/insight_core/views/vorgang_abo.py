# SPDX-License-Identifier: AGPL-3.0-or-later
"""E-Mail bei Neuem zu einem Vorgang (Issue #2025): Formular der Vorgangsseite und die Links aus den Mails."""

from __future__ import annotations

import uuid

from django.core.exceptions import ValidationError
from django.core.validators import validate_email
from django.http import Http404, HttpRequest, HttpResponse
from django.shortcuts import render
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_http_methods, require_POST

from hub.ris import selectors as ris_selectors

from .. import throttle
from ..models import OParlPaper, VorgangAbo
from ..services import vorgang_abo
from ..services.feed_eintraege import betreff
from ._helpers import link_confirmation


def _status(
    request: HttpRequest, titel: str, text: str, paper: OParlPaper | None = None, status: int = 200
) -> HttpResponse:
    """Statusseite eines Links aus der Mail; nicht speicherbar, die Adresse trägt das Token."""
    kontext = {"titel": titel, "text": text, "paper": paper, "betreff": betreff(paper) if paper else ""}
    antwort = render(request, "pages/papers/abo_status.html", kontext, status=status)
    antwort["Cache-Control"] = "no-store"
    antwort["X-Robots-Tag"] = "noindex"
    return antwort


def _nicht_eingetragen(request: HttpRequest, text: str, paper: OParlPaper, status: int = 400) -> HttpResponse:
    return _status(request, "Nicht eingetragen", text, paper, status)


def _abo(token: uuid.UUID) -> tuple[VorgangAbo | None, OParlPaper | None]:
    """Abo und sein Vorgang; der Vorgang fehlt, wenn er nicht mehr gezeigt werden darf."""
    abo = VorgangAbo.objects.filter(token=token).first()
    paper = ris_selectors.paper_by_id(abo.paper_id) if abo is not None else None
    return abo, paper if paper is not None and not paper.withdrawn_by_publisher else None


@require_POST
def vorgang_abo_eintragen(request: HttpRequest, pk: uuid.UUID) -> HttpResponse:
    """Adresse eintragen (Double-Opt-in); die Antwort verrät nicht, ob sie schon eingetragen war."""
    paper = ris_selectors.paper_by_id(pk)
    if not vorgang_abo.eingeschaltet() or paper is None or not vorgang_abo.abonnierbar(paper):
        raise Http404("Zu diesem Vorgang gibt es keine E-Mails")
    email = (request.POST.get("email") or "").strip().lower()
    try:
        validate_email(email)
    except ValidationError:
        return _nicht_eingetragen(request, "Bitte eine gültige E-Mail-Adresse angeben.", paper)
    if request.POST.get("privacy") != "on":
        return _nicht_eingetragen(request, "Ohne Ihr Einverständnis dürfen wir die Adresse nicht speichern.", paper)
    if throttle.mail_ip_exceeded(request):
        text = "Es wurden gerade zu viele E-Mails angefragt. Bitte versuchen Sie es später noch einmal."
        return _nicht_eingetragen(request, text, paper, status=429)
    abo, aktiv = vorgang_abo.eintragen(paper, email)
    if not aktiv and not throttle.mail_address_exceeded(email):
        vorgang_abo.bestaetigung_anfordern(abo, paper)
    return _status(
        request,
        "Bitte noch bestätigen",
        "Ist die Adresse für diesen Vorgang noch nicht eingetragen, bekommen Sie gleich eine E-Mail mit einem Link. Erst "
        "nach dem Klick darauf schreiben wir Ihnen. Nichts angekommen? Dann sehen Sie bitte im Spam-Ordner nach oder "
        "tragen Sie sich später noch einmal ein.",
        paper,
    )


@require_http_methods(["GET", "POST"])
def vorgang_abo_bestaetigen(request: HttpRequest, token: uuid.UUID) -> HttpResponse:
    """GET zeigt die Bestätigungsseite, erst der Klick darauf (POST) schaltet die E-Mails ein."""
    abo, paper = _abo(token)
    if abo is None:
        return _status(
            request,
            "Link nicht mehr gültig",
            f"Eine Anmeldung ohne Bestätigung löschen wir nach {vorgang_abo.UNBESTAETIGT_TAGE} Tagen. Sie können sich "
            "auf der Seite des Vorgangs neu eintragen.",
            status=404,
        )
    if paper is None or not vorgang_abo.eingeschaltet() or not vorgang_abo.abonnierbar(paper):
        return _status(request, "Nicht eingeschaltet", "Zu diesem Vorgang gibt es derzeit keine E-Mails.", paper)
    if abo.confirmed:
        return _status(request, "Schon bestätigt", "Sie bekommen eine E-Mail, wenn es Neues gibt.", paper)
    if request.method == "GET":
        return link_confirmation(
            request,
            title="E-Mail bei Neuem",
            message=f"Möchten Sie eine E-Mail bekommen, wenn es Neues zum Vorgang „{betreff(paper)}“ gibt?",
            button="Ja, E-Mails schicken",
        )
    vorgang_abo.bestaetigen(abo, paper)
    return _status(
        request, "Eingeschaltet", "Sie bekommen eine E-Mail, wenn es Neues gibt, höchstens eine am Tag.", paper
    )


def _abmelden_fragen(request: HttpRequest, frage: str) -> HttpResponse:
    return link_confirmation(request, title="E-Mails abbestellen", message=frage, button="Abbestellen", icon="bell-off")


# Ohne CSRF-Prüfung: Mailprogramme melden mit einem Klick ab (RFC 8058), ohne Cookies. Token und Kennung stehen
# nur in der Mail und erlauben nichts anderes.
@csrf_exempt
@require_http_methods(["GET", "POST"])
def vorgang_abo_abmelden(request: HttpRequest, token: uuid.UUID) -> HttpResponse:
    """GET fragt nach, POST beendet das Abo. Geht auch ohne den Schalter."""
    abo, paper = _abo(token)
    if abo is None:
        return _status(request, "Schon abgemeldet", "Diese Benachrichtigung gibt es nicht mehr.")
    if request.method == "GET":
        vorgang = f"zum Vorgang „{betreff(paper)}“" if paper is not None else "zu diesem Vorgang"
        return _abmelden_fragen(request, f"Möchten Sie {vorgang} keine E-Mails mehr bekommen?")
    vorgang_abo.beenden(abo)
    text = "Zu diesem Vorgang bekommen Sie keine E-Mails mehr. Ihre Adresse haben wir hier gelöscht."
    return _status(request, "Abbestellt", text, paper)


@csrf_exempt
@require_http_methods(["GET", "POST"])
def vorgang_abo_alle_abmelden(request: HttpRequest, kennung: str) -> HttpResponse:
    """Wie :func:`vorgang_abo_abmelden`, für jedes Abo der Adresse; ``kennung`` ist signiert und steht nur in der Mail."""
    abos = vorgang_abo.alle_der_adresse(kennung)
    if not abos.exists():
        return _status(request, "Schon abgemeldet", "Zu dieser Adresse gibt es keine Benachrichtigungen mehr.")
    if request.method == "GET":
        return _abmelden_fragen(request, "Möchten Sie zu keinem Vorgang mehr E-Mails bekommen?")
    vorgang_abo.alle_beenden(abos)
    return _status(request, "Abbestellt", "Sie bekommen keine E-Mails mehr. Ihre Adresse haben wir gelöscht.")
