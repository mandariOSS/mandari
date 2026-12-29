# SPDX-License-Identifier: AGPL-3.0-or-later
"""Kommunenportal im Admin einrichten (Epic #2040): Formular, Dateien, Vorschau und Vorschlag aus der Website."""

from __future__ import annotations

from pathlib import Path
from typing import Any, cast

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from django.forms.models import model_to_dict
from django.test import Client
from django.urls import reverse

from apps.common.admin_mixins import confirm_before_change
from apps.common.tests.factories import UserFactory
from insight_core.admin_portal import KommunenportalForm
from insight_core.models import Kommunenportal, OParlBody, OParlSource

pytestmark = pytest.mark.django_db
LOGO = b'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 10 10"><path d="M0 0h10v10z"/></svg>'


@pytest.fixture
def portal(db: Any, settings: Any, tmp_path: Path) -> Kommunenportal:
    settings.MEDIA_ROOT = tmp_path
    source = OParlSource.objects.create(name="RIS", url="https://ris.example.org/system")
    body = OParlBody.objects.create(
        external_id="https://ris.example.org/body/1",
        source=source,
        name="Beispielstadt",
        slug="beispielstadt",
        website="https://www.beispielstadt.example/",
    )
    return Kommunenportal.objects.create(body=body)


@pytest.fixture
def verwaltung(client: Client) -> Client:
    client.force_login(cast(Any, UserFactory)(is_staff=True, is_superuser=True))
    return client


def _url(name: str, portal: Kommunenportal) -> str:
    return reverse(f"admin:insight_core_kommunenportal_{name}", args=[portal.pk])


def _formular(portal: Kommunenportal, dateien: dict[str, Any] | None = None, **angaben: Any) -> KommunenportalForm:
    daten = {name: wert for name, wert in model_to_dict(portal).items() if wert is not None}
    werte = {**daten, "body": str(portal.body_id), **angaben}
    return KommunenportalForm(werte, cast(Any, dateien or {}), instance=portal)


def test_formular_speichert_auswahl_und_farben(portal: Kommunenportal) -> None:
    formular = _formular(portal, farbe="#a3195b", bereiche_aus=["karte"], startseite_aus=["naehe"])
    assert formular.is_valid(), formular.errors
    gespeichert = formular.save()
    assert gespeichert.bereiche_aus == ["karte"] and gespeichert.startseite_aus == ["naehe"]
    assert not _formular(portal, farbe="rot").is_valid()
    assert not _formular(portal, bereiche_aus=["sitzungen"]).is_valid(), "Sitzungen bleiben immer"


def test_dateien_werden_geprueft(portal: Kommunenportal) -> None:
    def mit(feld: str, name: str, inhalt: bytes) -> KommunenportalForm:
        return _formular(portal, {feld: SimpleUploadedFile(name, inhalt)})

    gut = mit("logo", "logo.svg", LOGO)
    assert gut.is_valid(), gut.errors
    for feld, name, inhalt in (
        ("logo", "logo.svg", b"<svg><script>alert(1)</script></svg>"),
        ("logo", "logo.png", b"<html>kein Bild</html>"),
        ("logo", "logo.exe", b"MZ"),
        ("schrift_datei", "schrift.woff2", b"kein WOFF2"),
        ("favicon", "symbol.svg", b'<svg onload="x()"/>'),
    ):
        formular = mit(feld, name, inhalt)
        assert not formular.is_valid() and feld in formular.errors, (feld, name)


def test_seite_zeigt_vorschlag_farbprobe_und_vorschau_link(verwaltung: Client, portal: Kommunenportal) -> None:
    portal.farbe, portal.kopf_farbe = "#ffcc00", "#003366"
    portal.vorschlag = {"felder": {"farbe": "#a3195b"}, "hinweise": ["Kein Logo <b>gefunden</b>."]}
    portal.save()
    html = verwaltung.get(_url("change", portal)).content.decode()
    assert "/insight/k/beispielstadt/vorschau/" in html
    assert "#a3195b" in html and "&lt;b&gt;gefunden" in html
    assert "aus #ffcc00 abgedunkelt" in html
    assert verwaltung.get(reverse("admin:insight_core_kommunenportal_changelist")).status_code == 200
    assert verwaltung.get(reverse("admin:insight_core_kommunenportal_add")).status_code == 200


def test_vorschau_oeffnen_fuehrt_ins_portal(verwaltung: Client, portal: Kommunenportal) -> None:
    antwort = verwaltung.get(_url("vorschau_oeffnen", portal), follow=True)
    assert "noch nicht freigeschaltet" in antwort.content.decode()


def test_vorschlag_holen_erst_nach_bestaetigung(
    verwaltung: Client, portal: Kommunenportal, monkeypatch: pytest.MonkeyPatch
) -> None:
    eingereiht: list[list[str]] = []

    class Backend:
        def enqueue(self, task: Any, args: list[str], kwargs: dict[str, Any]) -> None:
            eingereiht.append(args)

    monkeypatch.setattr("apps.events.tasks_backend.journal_backend", Backend)
    url = _url("vorschlag_holen", portal)
    assert "mandari ruft https://www.beispielstadt.example/ mit" in verwaltung.get(url).content.decode()
    assert eingereiht == []
    assert verwaltung.post(url).status_code == 302
    assert eingereiht == [[str(portal.pk)]]


def test_vorschlag_uebernehmen_nur_vor_der_freischaltung(verwaltung: Client, portal: Kommunenportal) -> None:
    portal.vorschlag = {"felder": {"farbe": "#a3195b"}, "hinweise": []}
    portal.aktiv = True
    portal.save()
    url = _url("vorschlag_uebernehmen", portal)
    verwaltung.post(url)
    portal.refresh_from_db()
    assert portal.farbe == ""
    portal.aktiv = False
    portal.save()
    verwaltung.get(url)
    portal.refresh_from_db()
    assert portal.farbe == "", "der Aufruf allein ändert nichts"
    verwaltung.post(url)
    portal.refresh_from_db()
    assert portal.farbe == "#a3195b"


def test_inzwischen_freigeschaltetes_portal_meldet_sich(
    verwaltung: Client, portal: Kommunenportal, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Zwischen Prüfung und Übernahme schaltet jemand frei: eine Meldung, kein Serverfehler."""
    portal.vorschlag = {"felder": {"farbe": "#a3195b"}, "hinweise": []}
    portal.save()

    def dazwischen_freischalten(*args: Any, **kwargs: Any) -> Any:
        Kommunenportal.objects.filter(pk=portal.pk).update(aktiv=True)
        return confirm_before_change(*args, **kwargs)

    monkeypatch.setattr("insight_core.admin_portal.confirm_before_change", dazwischen_freischalten)
    antwort = verwaltung.post(_url("vorschlag_uebernehmen", portal), follow=True)
    assert "Das Portal ist inzwischen freigeschaltet" in antwort.content.decode()
    portal.refresh_from_db()
    assert portal.farbe == ""
