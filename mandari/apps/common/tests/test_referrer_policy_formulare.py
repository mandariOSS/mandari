# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Formularseiten mit Token in der Adresse (Rückmeldung zur Ladung, Bestätigung einer Einreichung per E-Mail,
Anmeldelink, Bestätigung der eigenen E-Mail-Adresse) dürfen nicht
``Referrer-Policy: no-referrer`` senden: Browser schicken beim Absenden eines Formulars von einer solchen Seite den
Kopf ``Origin: null`` (Fetch-Standard), und die CSRF-Prüfung von Django lehnt das als fremde Herkunft ab. Die Seiten
nutzen ``same-origin``: Die Adresse mit dem Token geht weiter nie an fremde Seiten.
"""

from __future__ import annotations

from typing import Any

import pytest
from django.http import HttpRequest, HttpResponse
from django.middleware.csrf import CsrfViewMiddleware, get_token
from django.test import Client, RequestFactory
from django.urls import reverse

pytestmark = pytest.mark.django_db

SEITEN = [
    ("session_invitation_response", {"token": "ungueltig"}),
    ("work:submission_confirm", {"token": "ungueltig"}),
    ("accounts:adresse_bestaetigen_link", {"token": "ungueltig"}),
    ("accounts:login_link_confirm", {"uidb64": "MQ", "bindung": "x", "token": "ungueltig"}),
]


@pytest.mark.parametrize(("name", "angaben"), SEITEN)
def test_formularseite_sendet_keinen_null_origin_ausloeser(name: str, angaben: dict[str, str], settings: Any) -> None:
    settings.LOGIN_LINK_ENABLED = True
    antwort = Client().get(reverse(name, kwargs=angaben))
    assert antwort["Referrer-Policy"] == "same-origin"


def test_django_lehnt_origin_null_ab() -> None:
    """Der Grund für die Regel: Mit ``Origin: null`` scheitert ein Formular trotz gültigem CSRF-Token."""
    anfrage = RequestFactory().post("/", HTTP_ORIGIN="null", secure=True, HTTP_HOST="testserver")
    token = get_token(anfrage)
    anfrage.COOKIES["csrftoken"] = token
    anfrage.META["HTTP_X_CSRFTOKEN"] = token

    def ansicht(_anfrage: HttpRequest) -> HttpResponse:
        return HttpResponse()

    antwort = CsrfViewMiddleware(ansicht).process_view(anfrage, ansicht, (), {})
    assert antwort is not None and antwort.status_code == 403
