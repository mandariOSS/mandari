# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Vertrauliches über Befehle und Seiten (Issue #774): Kreis festlegen, Zugang wiederherstellen, Auswahl „Sichtbarkeit“ in
den Formularen, „Wer darf das sehen?“ mit Vorschlägen und die Übersicht der Administration ohne Titel.
"""

from __future__ import annotations

import json
import uuid
from dataclasses import dataclass
from datetime import timedelta
from typing import Any

import pytest
from django.contrib.messages import get_messages
from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse
from django.utils import timezone

from apps.session.befehle import vertraulichkeit as befehle
from apps.session.models import (
    SessionAgendaItem,
    SessionAuditLog,
    SessionConsultation,
    SessionCosignatureRule,
    SessionFile,
    SessionMeeting,
    SessionOrganization,
    SessionPaper,
    SessionTenant,
    SessionUser,
)
from apps.session.services import vertraulichkeit
from apps.session.tests._niederschrift import client, nutzer
from hub.commands import Command, CommandError, get_dispatcher

pytestmark = pytest.mark.django_db

SACHBEARBEITUNG = (
    "view_meetings",
    "view_papers",
    "create_papers",
    "edit_papers",
    "edit_meetings",
    "view_non_public_meetings",
    "view_non_public_papers",
)
TITEL = "Verkauf der Alten Molkerei"


@dataclass
class Welt:
    tenant: SessionTenant
    rat: SessionOrganization
    amt: SessionOrganization
    sitzung: SessionMeeting
    vorlage: SessionPaper
    top: SessionAgendaItem
    #: im Kreis
    sachbearbeitung: SessionUser
    #: gleiche Rechte, nicht benannt
    kollegium: SessionUser
    administration: SessionUser

    def weg(self, name: str, **werte: Any) -> str:
        return reverse(f"session:{name}", kwargs={"tenant_slug": self.tenant.slug, **werte})

    def sieht(self, konto: SessionUser, vorlage: SessionPaper | None = None) -> bool:
        antwort = client(konto).get(self.weg("paper_detail", paper_id=(vorlage or self.vorlage).pk))
        return bool(antwort.status_code == 200)


@pytest.fixture
def welt(settings: Any, tmp_path: Any) -> Welt:
    settings.MEDIA_ROOT = str(tmp_path)
    tenant = SessionTenant.objects.create(name="Stadt Musterstadt", slug="musterstadt")
    rat = SessionOrganization.objects.create(tenant=tenant, name="Rat")
    amt = SessionOrganization.objects.create(tenant=tenant, name="Liegenschaftsamt", organization_type="department")
    sachbearbeitung = nutzer(tenant, "sachbearbeitung", *SACHBEARBEITUNG)
    sitzung = SessionMeeting.objects.create(
        tenant=tenant, name="Ratssitzung", organization=rat, start=timezone.now() + timedelta(days=9), is_public=True
    )
    vorlage = SessionPaper.objects.create(
        tenant=tenant,
        reference="V/2026/7",
        name=TITEL,
        status="approved",
        is_public=False,
        is_confidential=True,
        lead_department=amt,
        main_organization=rat,
    )
    vertraulichkeit.gespeichert(vorlage, vorher=False, von=sachbearbeitung)
    top = SessionAgendaItem.objects.create(
        meeting=sitzung, number="N1", order=1, name=TITEL, is_public=False, is_confidential=True, paper=vorlage
    )
    return Welt(
        tenant,
        rat,
        amt,
        sitzung,
        vorlage,
        top,
        sachbearbeitung,
        nutzer(tenant, "kollegium", *SACHBEARBEITUNG),
        nutzer(tenant, "administration", *SACHBEARBEITUNG, "manage_settings", "manage_users"),
    )


def _senden(welt: Welt, von: SessionUser, name: str, **inhalt: Any) -> Any:
    return get_dispatcher().dispatch(
        Command(
            name=name,
            version=1,
            body=inhalt,
            idempotency_key=str(uuid.uuid4()),
            tenant_ref=f"session:{welt.tenant.pk}",
            actor_ref=f"user:{von.user_id}",
        )
    )


def _kreis(welt: Welt, von: SessionUser, objekt: Any, **wer: list[Any]) -> Any:
    listen = {feld: [str(o.pk) for o in wer.get(feld, [])] for feld in ("users", "roles", "organizations")}
    return _senden(
        welt, von, befehle.KREIS_SPEICHERN, target_type=vertraulichkeit.bezug(objekt), target=str(objekt.pk), **listen
    )


def _abgelehnt(status: int, sende: Any) -> CommandError:
    with pytest.raises(CommandError) as fehler:
        sende()
    assert fehler.value.problem.status == status, fehler.value.problem
    return fehler.value


def _meldungen(antwort: Any) -> list[str]:
    """Letzte Meldung der Antwort (frühere derselben Browser-Sitzung stehen davor, solange keine Seite sie zeigt)."""
    return [str(meldung) for meldung in get_messages(antwort.wsgi_request)][-1:]


# =============================================================================
# Kreis festlegen
# =============================================================================


def test_kreis_festlegen_und_wieder_entziehen(welt: Welt) -> None:
    welt.kollegium.departments.add(welt.amt)
    assert not welt.sieht(welt.kollegium)
    _kreis(welt, welt.sachbearbeitung, welt.vorlage, users=[welt.sachbearbeitung], organizations=[welt.amt])
    assert welt.sieht(welt.kollegium)
    _kreis(welt, welt.sachbearbeitung, welt.vorlage, users=[welt.sachbearbeitung])
    assert not welt.sieht(welt.kollegium)
    eintraege = SessionAuditLog.objects.filter(tenant=welt.tenant, object_id=str(welt.vorlage.pk)).order_by(
        "created_at"
    )
    angaben = [e.changes["vertraulicher_kreis"] for e in eintraege if "vertraulicher_kreis" in (e.changes or {})]
    assert angaben == [{"dazu": ["Liegenschaftsamt"], "entfernt": []}, {"dazu": [], "entfernt": ["Liegenschaftsamt"]}]
    assert TITEL not in json.dumps([[e.changes, e.object_repr] for e in eintraege], ensure_ascii=False)


def test_nur_wer_die_unterlage_sieht_und_bearbeiten_darf(welt: Welt) -> None:
    for fremd in (welt.kollegium, welt.administration):
        _abgelehnt(404, lambda fremd=fremd: _kreis(welt, fremd, welt.vorlage, users=[fremd]))
    lesend = nutzer(welt.tenant, "lesend", "view_papers", "edit_meetings")
    _kreis(welt, welt.sachbearbeitung, welt.vorlage, users=[welt.sachbearbeitung, lesend])
    _abgelehnt(403, lambda: _kreis(welt, lesend, welt.vorlage, users=[lesend]))


def test_regeln_des_kreises(welt: Welt) -> None:
    fehler = _abgelehnt(422, lambda: _kreis(welt, welt.sachbearbeitung, welt.vorlage))
    assert fehler.problem.detail == vertraulichkeit.KREIS_LEER
    # Am TOP, der seiner Vorlage folgt, darf der eigene Kreis leer sein
    _kreis(welt, welt.sachbearbeitung, welt.top)
    # Konto eines anderen Mandanten, gesperrtes Konto
    fremd = nutzer(SessionTenant.objects.create(name="Stadt Fremd", slug="fremd"), "fremd", "view_papers")
    gesperrt = nutzer(welt.tenant, "gesperrt", "view_papers")
    SessionUser.objects.filter(pk=gesperrt.pk).update(is_active=False)
    for konto in (fremd, gesperrt):
        fehler = _abgelehnt(
            422,
            lambda konto=konto: _kreis(welt, welt.sachbearbeitung, welt.vorlage, users=[welt.sachbearbeitung, konto]),
        )
        assert [e["pointer"] for e in fehler.problem.errors] == ["/users"]
    offen = SessionPaper.objects.create(tenant=welt.tenant, reference="V/2026/8", name="Radweg", is_public=False)
    _abgelehnt(409, lambda: _kreis(welt, welt.sachbearbeitung, offen, users=[welt.sachbearbeitung]))


# =============================================================================
# Zugang wiederherstellen
# =============================================================================


def _wiederherstellen(welt: Welt, von: SessionUser, wen: SessionUser, grund: str = "Ausgeschieden") -> Any:
    return _senden(
        welt,
        von,
        befehle.WIEDERHERSTELLEN,
        target_type="paper",
        target=str(welt.vorlage.pk),
        user=str(wen.pk),
        reason=grund,
    )


def test_administration_stellt_den_zugang_fuer_andere_wieder_her(welt: Welt) -> None:
    fehler = _abgelehnt(422, lambda: _wiederherstellen(welt, welt.administration, welt.administration))
    assert fehler.problem.detail == befehle.NICHT_SELBST
    _abgelehnt(403, lambda: _wiederherstellen(welt, welt.kollegium, welt.administration))
    quittung = _wiederherstellen(welt, welt.administration, welt.kollegium)
    assert TITEL not in json.dumps(quittung.data)
    assert welt.sieht(welt.kollegium)
    assert welt.sieht(welt.sachbearbeitung)  # der bisherige Kreis bleibt
    assert not welt.sieht(welt.administration)
    eintraege = SessionAuditLog.objects.filter(object_id=str(welt.vorlage.pk), action="update")
    assert [e.changes["grund"] for e in eintraege if "grund" in e.changes] == ["Ausgeschieden"]
    fehler = _abgelehnt(422, lambda: _wiederherstellen(welt, welt.administration, welt.kollegium))
    assert fehler.problem.detail == befehle.SCHON_BENANNT


def test_uebersicht_ohne_titel_mit_verwaisten_zuerst(welt: Welt) -> None:
    adresse = welt.weg("privacy_confidential")
    assert client(welt.kollegium).get(adresse).status_code == 403
    zweite = SessionPaper.objects.create(
        tenant=welt.tenant, reference="A/2026/1", name="Personalsache", is_public=False, is_confidential=True
    )
    vertraulichkeit.gespeichert(zweite, vorher=False, von=welt.sachbearbeitung)
    browser = client(welt.administration)
    seite = browser.get(adresse).content.decode()
    assert TITEL not in seite and "Personalsache" not in seite
    assert seite.index("A/2026/1") < seite.index("V/2026/7")
    assert "Niemand mit Zugang" not in seite
    # Der TOP folgt seiner Vorlage und braucht keine eigene Zeile
    assert "TOP N1" not in seite

    SessionUser.objects.filter(pk=welt.sachbearbeitung.pk).update(is_active=False)
    vertraulichkeit.kreis_setzen(
        zweite, vertraulichkeit.Empfaenger(personen=frozenset({str(welt.kollegium.pk)})), von=None
    )
    seite = browser.get(adresse).content.decode()
    assert seite.index("V/2026/7") < seite.index("A/2026/1")
    assert "An eine Unterlage kommt niemand mehr." in seite
    # Sich selbst bietet die Auswahl nicht an
    assert f'value="{welt.administration.pk}"' not in seite

    daten = {"target_type": "paper", "target": str(welt.vorlage.pk), "user": str(welt.kollegium.pk)}
    assert _meldungen(browser.post(adresse, daten)) == [befehle.GRUND_FEHLT]
    antwort = browser.post(adresse, {**daten, "reason": "Sachbearbeitung ausgeschieden"})
    assert _meldungen(antwort) == ["Die Person gehört jetzt zum Kreis. Der Grund steht im Prüfprotokoll."]
    assert welt.sieht(welt.kollegium)


def test_uebersicht_leer(welt: Welt) -> None:
    SessionAgendaItem.objects.all().delete()
    SessionPaper.objects.all().delete()
    seite = client(welt.administration).get(welt.weg("privacy_confidential")).content.decode()
    assert "Bisher ist keine Unterlage vertraulich." in seite


# =============================================================================
# Seite „Wer darf das sehen?“
# =============================================================================


def test_seite_mit_vorschlaegen_aus_dem_ablauf(welt: Welt) -> None:
    kaemmerei = SessionOrganization.objects.create(tenant=welt.tenant, name="Kämmerei", organization_type="department")
    SessionCosignatureRule.objects.create(tenant=welt.tenant, department=kaemmerei, order=1)
    ausschuss = SessionOrganization.objects.create(tenant=welt.tenant, name="Hauptausschuss")
    SessionConsultation.objects.create(paper=welt.vorlage, organization=ausschuss, role="preliminary", order=1)
    vorschlaege = [(v.name, v.grund) for v in vertraulichkeit.vorschlaege(welt.vorlage)]
    assert vorschlaege == [
        ("Liegenschaftsamt", "Federführendes Amt"),
        ("Kämmerei", "Zeichnet mit"),
        ("Hauptausschuss", "Berät darüber"),
    ]
    assert ("Rat", "Berät darüber") in [(v.name, v.grund) for v in vertraulichkeit.vorschlaege(welt.top)]

    adresse = welt.weg("paper_confidential", paper_id=welt.vorlage.pk)
    for fremd in (welt.kollegium, welt.administration):
        assert client(fremd).get(adresse).status_code == 404
    browser = client(welt.sachbearbeitung)
    seite = browser.get(adresse).content.decode()
    assert TITEL in seite and "Federführendes Amt" in seite

    antwort = browser.post(adresse, {"aufnehmen": f"gremien:{kaemmerei.pk}"})
    assert (antwort["Location"], _meldungen(antwort)) == (adresse, ["Der Kreis ist ergänzt."])
    assert vertraulichkeit.benannt(welt.vorlage).gremien == {str(kaemmerei.pk)}
    assert "Kämmerei" not in [v.name for v in vertraulichkeit.vorschlaege(welt.vorlage)]
    browser.post(adresse, {"entfernen": f"gremien:{kaemmerei.pk}"})
    assert not vertraulichkeit.benannt(welt.vorlage).gremien
    # Den letzten Eintrag gibt es nicht her; Unsinn ändert nichts
    antwort = browser.post(adresse, {"entfernen": f"personen:{welt.sachbearbeitung.pk}"})
    assert _meldungen(antwort) == [vertraulichkeit.KREIS_LEER]
    assert _meldungen(browser.post(adresse, {"aufnehmen": "planeten:1"})) == [
        "Bitte eine Person, eine Rolle, ein Amt oder ein Gremium auswählen."
    ]


def test_wer_sich_selbst_entfernt_landet_auf_dem_start(welt: Welt) -> None:
    _kreis(welt, welt.sachbearbeitung, welt.vorlage, users=[welt.sachbearbeitung, welt.kollegium])
    antwort = client(welt.sachbearbeitung).post(
        welt.weg("paper_confidential", paper_id=welt.vorlage.pk), {"entfernen": f"personen:{welt.sachbearbeitung.pk}"}
    )
    assert antwort["Location"] == welt.weg("dashboard")
    assert not welt.sieht(welt.sachbearbeitung) and welt.sieht(welt.kollegium)


def test_hinweis_wenn_niemand_im_kreis_freigeben_darf(welt: Welt) -> None:
    adresse = welt.weg("paper_confidential", paper_id=welt.vorlage.pk)
    browser = client(welt.sachbearbeitung)
    assert "kreis-freigabe-fehlt" not in browser.get(adresse).content.decode()  # schon freigegeben
    SessionPaper.objects.filter(pk=welt.vorlage.pk).update(status="draft")
    freigabe = nutzer(welt.tenant, "freigabe", "view_papers", "approve_papers", "view_non_public_papers")
    assert "kreis-freigabe-fehlt" in browser.get(adresse).content.decode()
    _kreis(welt, welt.sachbearbeitung, welt.vorlage, users=[welt.sachbearbeitung, freigabe])
    assert "kreis-freigabe-fehlt" not in browser.get(adresse).content.decode()


# =============================================================================
# Auswahl „Sichtbarkeit“
# =============================================================================


def _angaben(**werte: str) -> dict[str, str]:
    return {"name": "Grundstückstausch", "paper_type": "proposal", "main_text": "", "resolution_text": "", **werte}


def test_neue_vorlage_vertraulich_fragt_nach_dem_kreis(welt: Welt) -> None:
    browser = client(welt.sachbearbeitung)
    formular = browser.get(welt.weg("paper_create")).content.decode()
    assert '<option value="oeffentlich" selected>' in formular
    antwort = browser.post(welt.weg("paper_create"), _angaben(stufe="vertraulich"))
    neu = SessionPaper.objects.exclude(pk=welt.vorlage.pk).get()
    assert (neu.is_public, neu.is_confidential) == (False, True)
    assert antwort["Location"] == welt.weg("paper_confidential", paper_id=neu.pk)
    assert vertraulichkeit.benannt(neu).personen == {str(welt.sachbearbeitung.pk)}
    # Aufheben über dieselbe Auswahl; danach zur Vorlage
    formular = browser.get(welt.weg("paper_edit", paper_id=neu.pk)).content.decode()
    assert '<option value="vertraulich" selected>' in formular
    antwort = browser.post(
        welt.weg("paper_edit", paper_id=neu.pk), _angaben(stufe="nichtoeffentlich", status=neu.status)
    )
    neu.refresh_from_db()
    assert (neu.is_public, neu.is_confidential) == (False, False)
    assert antwort["Location"] == welt.weg("paper_detail", paper_id=neu.pk)


def test_vor_dem_update_geoeffnetes_formular_laesst_die_stufe(welt: Welt) -> None:
    """Ein altes Formular kennt nur das Häkchen „Öffentlich“."""
    SessionPaper.objects.filter(pk=welt.vorlage.pk).update(status="draft")
    browser = client(welt.sachbearbeitung)
    adresse = welt.weg("paper_edit", paper_id=welt.vorlage.pk)
    browser.post(adresse, _angaben(name="Neuer Betreff", status="draft"))
    welt.vorlage.refresh_from_db()
    assert (welt.vorlage.name, welt.vorlage.is_confidential) == ("Neuer Betreff", True)
    antwort = browser.post(adresse, _angaben(name="Neuer Betreff", status="draft", is_public="on"))
    assert vertraulichkeit.NIE_OEFFENTLICH in antwort.content.decode()


def test_top_vertraulich_anlegen_und_aus_der_vorlage(welt: Welt) -> None:
    browser = client(welt.sachbearbeitung)
    adresse = welt.weg("agenda_item_create", meeting_id=welt.sitzung.pk)
    antwort = browser.post(adresse, {"name": "Personalie", "stufe": "vertraulich"}, headers={"HX-Request": "true"})
    top = SessionAgendaItem.objects.get(meeting=welt.sitzung, paper=None)
    assert top.is_confidential
    assert antwort.headers["HX-Redirect"] == welt.weg("agenda_item_confidential", item_id=top.pk)
    # Mit vertraulicher Vorlage folgt der TOP ihr von selbst und sagt das
    antwort = browser.post(adresse, {"name": "Molkerei", "stufe": "nichtoeffentlich", "paper": str(welt.vorlage.pk)})
    folgend = SessionAgendaItem.objects.filter(paper=welt.vorlage).exclude(pk=welt.top.pk).get()
    assert folgend.is_confidential
    assert vertraulichkeit.TOP_FOLGT in _meldungen(antwort)
    seite = browser.get(welt.weg("agenda_item_confidential", item_id=folgend.pk)).content.decode()
    assert "Der TOP folgt seiner Vorlage oder seinem Oberpunkt" in seite
    # Außerhalb des Kreises steht nur die Nummer da
    tagesordnung = client(welt.kollegium).get(welt.weg("meeting_detail", meeting_id=welt.sitzung.pk)).content.decode()
    assert "Personalie" not in tagesordnung and TITEL not in tagesordnung
    assert tagesordnung.count('data-testid="top-verdeckt"') == 3


def test_anlage_vertraulich_hochladen_und_umstellen(welt: Welt) -> None:
    offen = SessionPaper.objects.create(tenant=welt.tenant, reference="V/2026/8", name="Radweg", status="draft")
    browser = client(welt.sachbearbeitung)
    browser.post(
        welt.weg("file_upload"),
        {
            "target_type": "paper",
            "target_id": str(offen.pk),
            "stufe": "vertraulich",
            "files": SimpleUploadedFile("Gutachten.pdf", b"%PDF-1.4\n%%EOF\n", content_type="application/pdf"),
        },
    )
    datei = SessionFile.objects.get(paper=offen)
    assert (datei.is_public, datei.is_confidential) == (False, True)
    seite = welt.weg("paper_detail", paper_id=offen.pk)
    assert "Gutachten.pdf" not in client(welt.kollegium).get(seite).content.decode()
    im_kreis = browser.get(seite).content.decode()
    assert "Gutachten.pdf" in im_kreis and welt.weg("file_confidential", file_id=datei.pk) in im_kreis
    assert browser.get(welt.weg("file_confidential", file_id=datei.pk)).status_code == 200
    browser.post(welt.weg("file_update", file_id=datei.pk), {"stufe": "nichtoeffentlich"})
    datei.refresh_from_db()
    assert (datei.is_public, datei.is_confidential) == (False, False)
    # Ohne Stufe „vertraulich“ gibt es keinen Kreis: zurück zur Vorlage
    assert browser.get(welt.weg("file_confidential", file_id=datei.pk))["Location"] == seite
    assert "Gutachten.pdf" in client(welt.kollegium).get(seite).content.decode()
