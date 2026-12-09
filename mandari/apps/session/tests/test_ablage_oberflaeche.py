# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Oberfläche der Ablage (Issue #154, ``apps/session/views/ablage.py``): Ablage und Akte im Bereich Verwaltung, Aktenplan
und Fachregeln der Ablage in den Einstellungen. Die Formulare rufen die Befehle auf (``ausfuehren``); was die Befehle
prüfen, prüft ``test_befehle_ablage.py``.
"""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from django.core.cache import cache
from django.core.files.uploadedfile import SimpleUploadedFile
from django.utils import timezone

from apps.session.befehle import ablage as ab
from apps.session.models import (
    SessionAblageEinstellung,
    SessionAkte,
    SessionAktenplanEintrag,
    SessionAktenplanRegel,
    SessionFile,
    SessionMeeting,
    SessionOrganization,
    SessionPaper,
    SessionTenant,
)

from .befehle_hilfen import angemeldet, formular, konto

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def _umgebung(settings: Any, tmp_path: Path) -> Iterator[None]:
    settings.MEDIA_ROOT = str(tmp_path)
    cache.clear()
    yield
    cache.clear()


class Welt:
    def __init__(self) -> None:
        # Die Ablage gibt es nur im neuen Rahmen (alle Produktionsmandanten, Issue #1773)
        self.tenant = SessionTenant.objects.create(
            name="Stadt Musterstadt", slug="musterstadt", session_new_design=True
        )
        self.gremium = SessionOrganization.objects.create(tenant=self.tenant, name="Bauausschuss")
        self.vorlage = SessionPaper.objects.create(
            tenant=self.tenant, name="Radweg Hauptstraße", reference="V/2026/001", status="approved"
        )
        self.noe_vorlage = SessionPaper.objects.create(
            tenant=self.tenant, name="Grundstück", is_public=False, status="approved"
        )
        self.sitzung = SessionMeeting.objects.create(
            tenant=self.tenant, name="Bauausschuss", organization=self.gremium, start=timezone.now(), is_public=True
        )
        self.verwaltung = konto(
            self.tenant,
            can_manage_settings=True,
            can_edit_papers=True,
            can_edit_meetings=True,
            can_view_non_public_papers=True,
        )[0]
        self.lesend = konto(self.tenant)[0]

    def url(self, pfad: str) -> str:
        return f"/session/{self.tenant.slug}{pfad}"


@pytest.fixture
def welt() -> Welt:
    return Welt()


def test_ablage_zeigt_die_sichtbaren_akten(welt: Welt) -> None:
    antwort = angemeldet(welt.lesend).get(welt.url("/ablage/"))
    assert antwort.status_code == 200
    inhalt = antwort.content.decode()
    assert "V/2026/001 Radweg Hauptstraße" in inhalt
    assert "Grundstück" not in inhalt
    assert "Kein DMS angebunden: mandari führt die Akten." in inhalt
    # Ordner anlegen nur mit einem Bearbeitungsrecht
    assert 'data-testid="ordner-anlegen"' not in inhalt
    # In der Navigation unter Verwaltung
    assert f'href="{welt.url("/ablage/")}"' in inhalt

    gefiltert = angemeldet(welt.verwaltung).get(welt.url("/ablage/?art=gremium")).content.decode()
    assert "Bauausschuss" in gefiltert and "Radweg" not in gefiltert
    assert 'data-testid="ordner-anlegen"' in gefiltert

    ohne = konto(welt.tenant, can_view_papers=False, can_view_meetings=False)[0]
    assert angemeldet(ohne).get(welt.url("/ablage/")).status_code == 403


def test_ordner_anlegen_ablegen_einordnen_loeschen(welt: Welt) -> None:
    antwort, meldungen = formular(welt.verwaltung, welt.url("/ablage/"), {"titel": "Satzungen"})
    ordner = SessionAkte.objects.get(art="ordner")
    assert antwort["Location"] == welt.url(f"/ablage/{ordner.pk}/")
    assert meldungen == ["Ordner „Satzungen“ angelegt."]

    seite = angemeldet(welt.verwaltung).get(welt.url(f"/ablage/{ordner.pk}/"))
    assert seite.status_code == 200
    assert "Dokument ablegen" in seite.content.decode()

    datei = SimpleUploadedFile("Hauptsatzung.txt", b"SATZUNG", content_type="text/plain")
    _, meldungen = formular(
        welt.verwaltung,
        welt.url(f"/ablage/{ordner.pk}/"),
        {"aktion": "ablegen", "dokumentart": "satzung", "datei": datei},
    )
    assert meldungen == ["„Hauptsatzung.txt“ abgelegt."]
    dokument = SessionFile.objects.get(akte=ordner)
    assert (dokument.dokumentart, dokument.is_public) == ("satzung", False)
    _, meldungen = formular(welt.verwaltung, welt.url(f"/ablage/{ordner.pk}/"), {"aktion": "ablegen"})
    assert meldungen == ["Bitte eine Datei wählen."]

    html = angemeldet(welt.verwaltung).get(welt.url(f"/ablage/{ordner.pk}/")).content.decode()
    assert "Hauptsatzung.txt" in html
    # Formular „Einordnen“ je Dokument, mit der Adresse der Akte
    assert f'action="{welt.url(f"/ablage/{ordner.pk}/")}"' in html and 'data-testid="einordnen"' in html

    # Mit Häkchen „Öffentlich“ öffentlich
    datei = SimpleUploadedFile("Aushang.txt", b"AUSHANG", content_type="text/plain")
    formular(
        welt.verwaltung, welt.url(f"/ablage/{ordner.pk}/"), {"aktion": "ablegen", "oeffentlich": "on", "datei": datei}
    )
    aushang = SessionFile.objects.filter(akte=ordner).exclude(pk=dokument.pk).get()
    assert aushang.is_public
    aushang.delete()

    gremienakte = SessionAkte.objects.get(organization=welt.gremium)
    _, meldungen = formular(
        welt.verwaltung,
        welt.url(f"/ablage/{ordner.pk}/"),
        {
            "aktion": "einordnen",
            "file": str(dokument.pk),
            "record": str(gremienakte.pk),
            "dokumentart": "geschaeftsordnung",
            "ablage_status": "endgueltig",
            "aufbewahrung_jahre": "10",
        },
    )
    assert meldungen == ["Dokument eingeordnet."]
    dokument.refresh_from_db()
    assert (dokument.akte_id, dokument.dokumentart, dokument.ablage_status, dokument.aufbewahrung_jahre) == (
        gremienakte.pk,
        "geschaeftsordnung",
        "endgueltig",
        10,
    )

    _, meldungen = formular(
        welt.verwaltung,
        welt.url(f"/ablage/{ordner.pk}/"),
        {"aktion": "akte", "titel": "Ortsrecht", "aufbewahrung_jahre": "30"},
    )
    assert meldungen == ["Angaben zur Akte gespeichert."]
    ordner.refresh_from_db()
    assert (ordner.titel, ordner.aufbewahrung_jahre) == ("Ortsrecht", 30)

    antwort, meldungen = formular(welt.verwaltung, welt.url(f"/ablage/{ordner.pk}/"), {"aktion": "loeschen"})
    assert antwort["Location"] == welt.url("/ablage/")
    assert meldungen == ["Ordner gelöscht."]

    # Fehler des Befehls erscheinen als Meldung: Vorgangsakten lassen sich nicht löschen
    vorgang = SessionAkte.objects.get(paper=welt.vorlage)
    _, meldungen = formular(welt.verwaltung, welt.url(f"/ablage/{vorgang.pk}/"), {"aktion": "loeschen"})
    assert meldungen == [ab.NUR_ORDNER_LOESCHEN]


def test_akte_nach_der_sichtregel(welt: Welt) -> None:
    noe = SessionAkte.objects.get(paper=welt.noe_vorlage)
    assert angemeldet(welt.lesend).get(welt.url(f"/ablage/{noe.pk}/")).status_code == 404
    seite = angemeldet(welt.verwaltung).get(welt.url(f"/ablage/{noe.pk}/"))
    assert seite.status_code == 200
    assert "Zur Vorlage" in seite.content.decode()


def test_aktenplan_in_den_einstellungen(welt: Welt) -> None:
    url = welt.url("/settings/aktenplan/")
    assert angemeldet(welt.lesend).get(url).status_code == 403
    assert angemeldet(welt.verwaltung).get(url).status_code == 200

    daten = {"aktion": "anlegen", "kennzeichen": "022.30", "titel": "Ratsangelegenheiten", "aufbewahrung_jahre": "30"}
    _, meldungen = formular(welt.verwaltung, url, daten)
    assert len(meldungen) == 1
    eintrag = SessionAktenplanEintrag.objects.get(tenant=welt.tenant)
    assert (eintrag.kennzeichen, eintrag.aufbewahrung_jahre, eintrag.is_active) == ("022.30", 30, True)
    _, meldungen = formular(welt.verwaltung, url, daten)
    assert meldungen == [ab.KENNZEICHEN_VERGEBEN]

    _, meldungen = formular(
        welt.verwaltung, url, {"aktion": "regel", "file_plan": str(eintrag.pk), "aktenart": "sitzung"}
    )
    assert meldungen == ["Regel angelegt."]
    regel = SessionAktenplanRegel.objects.get(eintrag=eintrag)
    seite = angemeldet(welt.verwaltung).get(url).content.decode()
    assert "022.30" in seite and "Ratsangelegenheiten" in seite

    # Ohne Haken „Aktiv“ beim Ändern: inaktiv
    _, meldungen = formular(
        welt.verwaltung,
        url,
        {"aktion": "aendern", "file_plan": str(eintrag.pk), "kennzeichen": "022.30", "titel": "Rat"},
    )
    eintrag.refresh_from_db()
    assert (eintrag.titel, eintrag.is_active, eintrag.aufbewahrung_jahre) == ("Rat", False, None)

    formular(welt.verwaltung, url, {"aktion": "regel_loeschen", "file_plan_rule": str(regel.pk)})
    assert not SessionAktenplanRegel.objects.exists()
    formular(welt.verwaltung, url, {"aktion": "loeschen", "file_plan": str(eintrag.pk)})
    assert not SessionAktenplanEintrag.objects.exists()


def test_fachregeln_der_ablage_in_den_einstellungen(welt: Welt) -> None:
    url = welt.url("/settings/dms/")
    assert angemeldet(welt.lesend).get(url).status_code == 403
    seite = angemeldet(welt.verwaltung).get(url).content.decode()
    assert "Ablage und DMS" in seite

    _, meldungen = formular(
        welt.verwaltung,
        url,
        {"ziel": "abholen", "zeitpunkt_vorlage": "beschluss", "kopie_loeschen_monate": "24"},
    )
    assert meldungen == ["Einstellungen der Ablage gespeichert."]
    einstellung = SessionAblageEinstellung.objects.get(tenant=welt.tenant)
    assert (einstellung.ziel, einstellung.zeitpunkt_vorlage, einstellung.kopie_loeschen_monate) == (
        "abholen",
        "beschluss",
        24,
    )
    seite = angemeldet(welt.verwaltung).get(url).content.decode()
    assert "ablage:lesen" in seite
    assert "/api/mandari/v1/ablage/musterstadt/" in seite

    _, meldungen = formular(welt.verwaltung, url, {"ziel": "", "kopie_loeschen_monate": "nie"})
    assert len(meldungen) == 1 and meldungen[0] != "Einstellungen der Ablage gespeichert."


def test_inaktiver_eintrag_von_hand_bleibt_waehlbar(welt: Welt) -> None:
    """Ein inaktiver, von Hand zugeordneter Eintrag steht weiter in der Auswahl, sonst ginge er beim Speichern verloren."""
    vorgang = SessionAkte.objects.get(paper=welt.vorlage)
    alt = SessionAktenplanEintrag.objects.create(tenant=welt.tenant, kennzeichen="022.90", titel="Altbestand")
    SessionAktenplanEintrag.objects.create(tenant=welt.tenant, kennzeichen="022.91", titel="Ruht", is_active=False)
    vorgang.aktenplan = alt
    vorgang.save(update_fields=["aktenplan", "updated_at"])
    alt.is_active = False
    alt.save()

    html = angemeldet(welt.verwaltung).get(welt.url(f"/ablage/{vorgang.pk}/")).content.decode()
    assert f'<option value="{alt.pk}" selected>022.90 Altbestand (inaktiv)</option>' in html
    assert "022.91 Ruht" not in html
    # Speichern einer Frist behält die Zuordnung
    formular(
        welt.verwaltung,
        welt.url(f"/ablage/{vorgang.pk}/"),
        {"aktion": "akte", "file_plan": str(alt.pk), "aufbewahrung_jahre": "10"},
    )
    vorgang.refresh_from_db()
    assert (vorgang.aktenplan_id, vorgang.aufbewahrung_jahre) == (alt.pk, 10)
