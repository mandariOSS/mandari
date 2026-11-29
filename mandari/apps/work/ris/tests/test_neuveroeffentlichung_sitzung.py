# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Neuveröffentlichung ganzer Sitzungen und Dateien (Issue #868, Fortsetzung von #547).

Veröffentlicht ein RIS eine Sitzung unter neuer Kennung (Löschmarkierung und Neuanlage), folgen Vorbereitung,
Redebeiträge, Aufgaben, Dokumente und Fraktionssitzungen der neuen Sitzung, und die Daten an ihren
Tagesordnungspunkten den Punkten der neuen Sitzung. Dateien folgen nur demselben Inhalt. Im Zweifel bleibt alles am
alten Objekt. Die Tests spielen den Betrieb nach wie ``test_neuveroeffentlichung.py``: Abgleich, Abruf, Abgleich nach
der Ruhezeit.
"""

from __future__ import annotations

from datetime import timedelta
from typing import Any

import pytest
from django.utils import timezone

from apps.common.tests.factories import OrganizationFactory
from apps.work.faction.models import FactionMeeting
from apps.work.meetings.models import (
    AgendaItemNote,
    AgendaItemPosition,
    AgendaSpeechNote,
    AgendaSupplementaryDocument,
    FileAnnotation,
    MeetingPreparation,
)
from apps.work.motions.models import Motion
from apps.work.ris import verknuepfungen
from apps.work.ris.models import RisAnker, RisNeuzuordnung
from apps.work.ris.verknuepfungen import Bericht, abgleichen, hinweise_fuer_tops, uebernahme_der_sitzung
from apps.work.tasks.models import Task
from hub.ris import neuveroeffentlichung as ris_neu
from insight_core.models import (
    OParlAgendaItem,
    OParlBody,
    OParlConsultation,
    OParlFile,
    OParlMeeting,
    OParlOrganization,
    OParlPaper,
    OParlSource,
)

RIS = "https://ris.example.org"
INHALT = "a" * 64

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def eingeschaltet(settings: Any) -> None:
    settings.WORK_RIS_RELINK = "aktiv"


class Uhr:
    """Zeit der Abgleichläufe; jeder Lauf kommt nach der Ruhezeit der letzten Änderung."""

    def __init__(self) -> None:
        self.zeit = timezone.now()

    def lauf(self, modus: str = "aktiv", **kwargs: Any) -> Bericht:
        self.zeit += verknuepfungen.RUHEZEIT + timedelta(minutes=1)
        return abgleichen(modus=modus, jetzt=self.zeit, **kwargs)

    def abruf(self, *objekte: OParlMeeting | OParlFile) -> None:
        """Der Ingestor hat Sitzungen bzw. Dateien abgerufen (``updated_at`` wie bei jedem Upsert)."""
        self.zeit += timedelta(minutes=1)
        for model in (OParlMeeting, OParlFile):
            model.objects.filter(pk__in=[o.pk for o in objekte if isinstance(o, model)]).update(updated_at=self.zeit)


@pytest.fixture
def uhr() -> Uhr:
    return Uhr()


class Ris:
    """Kleiner Nachbau eines RIS-Bestands einer Kommune mit Gremien."""

    def __init__(self, body: OParlBody) -> None:
        self.body = body
        self.beginn = timezone.localtime(timezone.now() + timedelta(days=3)).replace(
            hour=17, minute=0, second=0, microsecond=0
        )

    def gremium(self, name: str) -> OParlOrganization:
        return OParlOrganization.objects.create(external_id=f"{RIS}/organization/{name}", body=self.body, name=name)

    def sitzung(
        self, adresse: str, *gremien: OParlOrganization, name: str = "Sitzung des Rates", stunde: int = 17
    ) -> OParlMeeting:
        sitzung = OParlMeeting.objects.create(
            external_id=f"{RIS}/{adresse}", body=self.body, name=name, start=self.beginn.replace(hour=stunde)
        )
        sitzung.organizations.set(gremien)
        return sitzung

    def top(self, sitzung: OParlMeeting, adresse: str, nummer: str, name: str, vorlage: OParlPaper) -> OParlAgendaItem:
        item = OParlAgendaItem.objects.create(external_id=f"{RIS}/{adresse}", meeting=sitzung, number=nummer, name=name)
        OParlConsultation.objects.create(
            external_id=f"{vorlage.external_id}#consultation/{sitzung.pk}",
            body=self.body,
            paper=vorlage,
            agenda_item_external_id=item.external_id,
            meeting_external_id=sitzung.external_id,
        )
        return item

    def vorlage(self, nummer: str = "V/2026/0001") -> OParlPaper:
        return OParlPaper.objects.create(
            external_id=f"{RIS}/paper/1", body=self.body, name="Haushalt", reference=nummer
        )

    def datei(self, adresse: str, vorlage: OParlPaper, *, inhalt: str | None = INHALT) -> OParlFile:
        return OParlFile.objects.create(
            external_id=f"{RIS}/{adresse}", body=self.body, paper=vorlage, name="Anlage 1", sha256_hash=inhalt
        )


@pytest.fixture
def body(org: Any) -> OParlBody:
    source = OParlSource.objects.create(name="Test-RIS", url=f"{RIS}/system")
    body = OParlBody.objects.create(external_id=f"{RIS}/body/1", source=source, name="Stadt Test")
    org.body = body
    org.save(update_fields=["body"])
    return body


@pytest.fixture
def ris(body: OParlBody) -> Ris:
    return Ris(body)


@pytest.fixture
def mitglied(org: Any, make_member: Any) -> Any:
    return make_member(org, ["meetings.prepare", "meetings.view"], email="vorbereiter@example.org")


def _verschluesselt(model: type[Any], **felder: Any) -> Any:
    objekt = model(**felder)
    objekt.set_content_encrypted("Inhalt der Fraktion")
    objekt.save()
    return objekt


def _sitzungsdaten(org: Any, mitglied: Any, sitzung: OParlMeeting, item: OParlAgendaItem) -> dict[str, Any]:
    """Work-Daten an der Sitzung und an ihrem Tagesordnungspunkt."""
    return {
        "vorbereitung": MeetingPreparation.objects.create(organization=org, meeting=sitzung, is_prepared=True),
        "rede": _verschluesselt(AgendaSpeechNote, organization=org, agenda_item=item, author=mitglied, meeting=sitzung),
        "aufgabe": Task.objects.create(organization=org, title="Nachfragen", related_meeting=sitzung),
        "fraktionssitzung": FactionMeeting.objects.create(
            organization=org,
            title="Rat vorbereiten",
            start=timezone.now() + timedelta(days=1),
            created_by=mitglied,
            related_meeting=sitzung,
        ),
        "dokument": Motion.objects.create(
            organization=org, author=mitglied, title="Antrag zur Sitzung", related_meeting=sitzung
        ),
        "notiz": _verschluesselt(AgendaItemNote, organization=org, agenda_item=item, author=mitglied),
        "position": AgendaItemPosition.objects.create(organization=org, agenda_item=item, position="for"),
        "top_aufgabe": Task.objects.create(organization=org, title="Rede halten", related_agenda_item=item),
    }


#: Feld je Datensatz: an der Sitzung bzw. am Tagesordnungspunkt
_AN_DER_SITZUNG = {
    "vorbereitung": "meeting_id",
    "rede": "meeting_id",
    "aufgabe": "related_meeting_id",
    "fraktionssitzung": "related_meeting_id",
    "dokument": "related_meeting_id",
}
_AM_PUNKT = {
    "rede": "agenda_item_id",
    "notiz": "agenda_item_id",
    "position": "agenda_item_id",
    "top_aufgabe": "related_agenda_item_id",
}


def _haengen_an(daten: dict[str, Any], sitzung: OParlMeeting, item: OParlAgendaItem) -> None:
    for felder, ziel in ((_AN_DER_SITZUNG, sitzung.pk), (_AM_PUNKT, item.pk)):
        for name, feld in felder.items():
            frisch = type(daten[name])._base_manager.get(pk=daten[name].pk)
            assert getattr(frisch, feld) == ziel, name


def _neu_veroeffentlicht(
    ris: Ris, alt: OParlMeeting, *gremien: OParlOrganization, vorlage: OParlPaper, **sitzung: Any
) -> tuple[OParlMeeting, OParlAgendaItem]:
    """Löschmarkierung der Sitzung und Neuanlage unter neuer Adresse samt Tagesordnung."""
    alt.mark_deleted()
    neu = ris.sitzung("meeting/1-neu", *gremien, **sitzung)
    return neu, ris.top(neu, "top/1-neu", "1", "Haushalt 2027", vorlage)


# =============================================================================
# Akzeptanz: Neuveröffentlichung einer Sitzung erhält Vorbereitung, Redebeiträge und Aufgaben
# =============================================================================


def test_neuveroeffentlichte_sitzung_erhaelt_vorbereitung_redebeitraege_und_aufgaben(
    org: Any, ris: Ris, mitglied: Any, uhr: Uhr
) -> None:
    rat = ris.gremium("Rat")
    vorlage = ris.vorlage()
    alt = ris.sitzung("meeting/1", rat)
    alt_top = ris.top(alt, "top/1", "1", "Haushalt 2027", vorlage)
    daten = _sitzungsdaten(org, mitglied, alt, alt_top)
    vorher = bytes(daten["rede"].content_encrypted), daten["rede"].updated_at
    # Eine zweite Organisation bereitet dieselbe Sitzung vor
    andere: Any = OrganizationFactory()  # type: ignore[no-untyped-call]
    fremde = MeetingPreparation.objects.create(organization=andere, meeting=alt, is_prepared=True)
    uhr.lauf()

    neu, neu_top = _neu_veroeffentlicht(ris, alt, rat, vorlage=vorlage)
    uhr.abruf(alt, neu)
    bericht = uhr.lauf()

    _haengen_an(daten, neu, neu_top)
    assert MeetingPreparation.objects.get(pk=fremde.pk).meeting_id == neu.pk
    rede = AgendaSpeechNote.objects.get(pk=daten["rede"].pk)
    assert (bytes(rede.content_encrypted), rede.updated_at) == vorher, "Umhängen ändert keine Inhalte"
    # Protokoll je Organisation: Sitzung und Punkt
    sitzung = RisNeuzuordnung.objects.get(organization=org, art=RisAnker.ART_SITZUNG)
    assert (sitzung.von, sitzung.nach, sitzung.ergebnis) == (alt.pk, neu.pk, "nachfolger")
    assert sitzung.verschoben["work.MeetingPreparation.meeting"] == [str(daten["vorbereitung"].pk)]
    assert sitzung.verschoben["work.Motion.related_meeting"] == [str(daten["dokument"].pk)]
    punkt = RisNeuzuordnung.objects.get(organization=org, art=RisAnker.ART_TOP)
    assert (punkt.von, punkt.nach) == (alt_top.pk, neu_top.pk)
    assert RisNeuzuordnung.objects.filter(organization=andere, art=RisAnker.ART_SITZUNG, nach=neu.pk).exists()
    assert bericht.umgehaengt == 3 and bericht.konflikte == 0
    # Anker beschreiben jetzt die neue Sitzung; die Seite der Sitzung nennt die Übernahme nur der eigenen Organisation
    anker = RisAnker.objects.get(organization=org, art=RisAnker.ART_SITZUNG)
    assert anker.objekt == neu.pk and anker.status == RisAnker.AKTUELL
    assert uebernahme_der_sitzung(org, neu.pk) == sitzung
    assert uebernahme_der_sitzung(org, alt.pk) is None
    assert uebernahme_der_sitzung(andere, neu.pk) != sitzung

    # Ein zweiter Lauf bewegt nichts mehr
    uhr.abruf(neu)
    assert uhr.lauf(alle=True).umgehaengt == 0
    assert RisNeuzuordnung.objects.filter(organization=org).count() == 2


def test_vorbereitung_am_ziel_bleibt_unangetastet(org: Any, ris: Ris, mitglied: Any, uhr: Uhr) -> None:
    """Hat die Organisation die neue Sitzung schon vorbereitet, wird nichts zusammengeführt."""
    rat = ris.gremium("Rat")
    vorlage = ris.vorlage()
    alt = ris.sitzung("meeting/1", rat)
    daten = _sitzungsdaten(org, mitglied, alt, ris.top(alt, "top/1", "1", "Haushalt 2027", vorlage))
    uhr.lauf()
    neu, _ = _neu_veroeffentlicht(ris, alt, rat, vorlage=vorlage)
    schon_da = MeetingPreparation.objects.create(organization=org, meeting=neu)
    uhr.abruf(alt, neu)

    bericht = uhr.lauf()

    assert MeetingPreparation.objects.get(pk=daten["vorbereitung"].pk).meeting_id == alt.pk
    assert MeetingPreparation.objects.get(pk=schon_da.pk).meeting_id == neu.pk
    assert Task.objects.get(pk=daten["aufgabe"].pk).related_meeting_id == neu.pk
    assert bericht.konflikte == 1
    assert RisAnker.objects.get(organization=org, art=RisAnker.ART_SITZUNG, objekt=alt.pk).zurueckgelassen == {
        "work.MeetingPreparation.meeting": [str(daten["vorbereitung"].pk)]
    }


@pytest.mark.parametrize("fall", ["zwei_moegliche", "anderes_gremium", "anderer_tag"])
def test_ohne_eindeutigen_nachfolger_bleibt_alles(org: Any, ris: Ris, mitglied: Any, uhr: Uhr, fall: str) -> None:
    rat, ausschuss = ris.gremium("Rat"), ris.gremium("Hauptausschuss")
    vorlage = ris.vorlage()
    alt = ris.sitzung("meeting/1", rat, stunde=17)
    alt_top = ris.top(alt, "top/1", "1", "Haushalt 2027", vorlage)
    daten = _sitzungsdaten(org, mitglied, alt, alt_top)
    uhr.lauf()

    alt.mark_deleted()
    if fall == "zwei_moegliche":
        neue = [ris.sitzung("meeting/2", rat, stunde=9), ris.sitzung("meeting/3", rat, stunde=19)]
    elif fall == "anderes_gremium":
        neue = [ris.sitzung("meeting/2", ausschuss, stunde=17)]
    else:
        neue = [ris.sitzung("meeting/2", rat, stunde=17)]
        OParlMeeting.objects.filter(pk=neue[0].pk).update(start=ris.beginn + timedelta(days=1))
    for sitzung in neue:
        ris.top(sitzung, f"top/{sitzung.pk}", "1", "Haushalt 2027", vorlage)
    uhr.abruf(alt, *neue)
    bericht = uhr.lauf()

    _haengen_an(daten, alt, alt_top)
    assert bericht.umgehaengt == 0
    anker = RisAnker.objects.get(organization=org, art=RisAnker.ART_SITZUNG)
    erwartet = RisAnker.MEHRDEUTIG if fall == "zwei_moegliche" else RisAnker.ENTFALLEN
    assert anker.status == erwartet
    # Die Punkte der gelöschten Sitzung stehen nicht mehr auf der Tagesordnung
    assert RisAnker.objects.get(organization=org, art=RisAnker.ART_TOP).status == RisAnker.ENTFALLEN
    assert hinweise_fuer_tops(org, [alt_top.pk])[alt_top.pk].titel == "Nicht mehr auf der Tagesordnung"


@pytest.mark.parametrize("in_bewegung", [OParlMeeting, OParlAgendaItem])
def test_neue_sitzung_in_bewegung_wartet(
    org: Any, ris: Ris, mitglied: Any, uhr: Uhr, in_bewegung: type[OParlMeeting | OParlAgendaItem]
) -> None:
    """
    Mitten im Abruf der neuen Sitzung (sie selbst oder einer ihrer Punkte) wird nichts entschieden, weder an der
    Sitzung noch an den Punkten; nach der Ruhezeit zieht alles gemeinsam um.
    """
    rat = ris.gremium("Rat")
    vorlage = ris.vorlage()
    alt = ris.sitzung("meeting/1", rat)
    alt_top = ris.top(alt, "top/1", "1", "Haushalt 2027", vorlage)
    daten = _sitzungsdaten(org, mitglied, alt, alt_top)
    uhr.lauf()
    neu, neu_top = _neu_veroeffentlicht(ris, alt, rat, vorlage=vorlage)
    uhr.abruf(alt)
    # Die neue Sitzung bzw. ihr Punkt kam gerade erst
    gerade = uhr.zeit + verknuepfungen.RUHEZEIT + timedelta(minutes=1)
    in_bewegung.objects.filter(pk=neu.pk if in_bewegung is OParlMeeting else neu_top.pk).update(updated_at=gerade)

    bericht = uhr.lauf()

    _haengen_an(daten, alt, alt_top)
    assert bericht.geprueft == 0
    assert RisAnker.objects.get(organization=org, art=RisAnker.ART_SITZUNG).status == RisAnker.AKTUELL

    uhr.lauf()
    _haengen_an(daten, neu, neu_top)


def test_probe_meldet_nur(org: Any, ris: Ris, mitglied: Any, uhr: Uhr) -> None:
    rat = ris.gremium("Rat")
    vorlage = ris.vorlage()
    alt = ris.sitzung("meeting/1", rat)
    alt_top = ris.top(alt, "top/1", "1", "Haushalt 2027", vorlage)
    daten = _sitzungsdaten(org, mitglied, alt, alt_top)
    uhr.lauf(modus="probe")
    neu, neu_top = _neu_veroeffentlicht(ris, alt, rat, vorlage=vorlage)
    uhr.abruf(alt, neu)

    bericht = uhr.lauf(modus="probe")

    _haengen_an(daten, alt, alt_top)
    assert sorted(bericht.geplant) == [
        (RisAnker.ART_SITZUNG, str(alt.pk), "nachfolger", str(neu.pk)),
        (RisAnker.ART_TOP, str(alt_top.pk), "nachfolger", str(neu_top.pk)),
    ]
    assert not RisNeuzuordnung.objects.exists()


def test_zuruecknehmen_bringt_sitzung_und_punkte_zurueck(org: Any, ris: Ris, mitglied: Any, uhr: Uhr) -> None:
    rat = ris.gremium("Rat")
    vorlage = ris.vorlage()
    alt = ris.sitzung("meeting/1", rat)
    alt_top = ris.top(alt, "top/1", "1", "Haushalt 2027", vorlage)
    daten = _sitzungsdaten(org, mitglied, alt, alt_top)
    uhr.lauf()
    neu, neu_top = _neu_veroeffentlicht(ris, alt, rat, vorlage=vorlage)
    uhr.abruf(alt, neu)
    uhr.lauf()
    _haengen_an(daten, neu, neu_top)

    eintrag = RisNeuzuordnung.objects.get(organization=org, art=RisAnker.ART_SITZUNG)
    bericht = verknuepfungen.zuruecknehmen(eintrag)

    assert bericht.eintraege == 2 and not bericht.offen
    _haengen_an(daten, alt, alt_top)
    assert not RisNeuzuordnung.objects.filter(zurueckgedreht_am__isnull=True, ergebnis="nachfolger").exists()
    assert uebernahme_der_sitzung(org, neu.pk) is None
    # Der Abgleich hängt nichts wieder um
    uhr.abruf(alt, neu)
    assert uhr.lauf(alle=True).umgehaengt == 0
    _haengen_an(daten, alt, alt_top)


# =============================================================================
# Dateien
# =============================================================================


def _dateidaten(org: Any, mitglied: Any, datei: OParlFile, item: OParlAgendaItem) -> dict[str, Any]:
    return {
        "anmerkung": _verschluesselt(FileAnnotation, organization=org, oparl_file=datei, author=mitglied),
        "verweis": AgendaSupplementaryDocument.objects.create(
            organization=org, agenda_item=item, document_type="oparl", title="Anlage", oparl_file=datei
        ),
    }


@pytest.mark.parametrize("inhalt", [INHALT, None])
def test_datei_folgt_nur_demselben_inhalt(org: Any, ris: Ris, mitglied: Any, uhr: Uhr, inhalt: str | None) -> None:
    rat = ris.gremium("Rat")
    vorlage = ris.vorlage()
    item = ris.top(ris.sitzung("meeting/1", rat), "top/1", "1", "Haushalt 2027", vorlage)
    alt = ris.datei("file/1", vorlage, inhalt=inhalt)
    daten = _dateidaten(org, mitglied, alt, item)
    uhr.lauf()

    alt.mark_deleted()
    neu = ris.datei("file/1-neu", vorlage, inhalt=inhalt)
    ris.datei("file/2", vorlage, inhalt="b" * 64)  # andere Datei der Vorlage
    uhr.abruf(alt, neu)
    bericht = uhr.lauf()

    ziel = neu if inhalt else alt
    for objekt in daten.values():
        assert type(objekt)._base_manager.get(pk=objekt.pk).oparl_file_id == ziel.pk
    anker = RisAnker.objects.get(organization=org, art=RisAnker.ART_DATEI)
    if inhalt:
        assert bericht.umgehaengt == 1 and anker.objekt == neu.pk and anker.status == RisAnker.AKTUELL
    else:
        assert bericht.umgehaengt == 0 and anker.status == RisAnker.ENTFALLEN


def test_datei_einer_anderen_kommune_ist_kein_nachfolger(org: Any, ris: Ris, mitglied: Any, uhr: Uhr) -> None:
    vorlage = ris.vorlage()
    item = ris.top(ris.sitzung("meeting/1", ris.gremium("Rat")), "top/1", "1", "Haushalt 2027", vorlage)
    alt = ris.datei("file/1", vorlage)
    daten = _dateidaten(org, mitglied, alt, item)
    uhr.lauf()
    alt.mark_deleted()
    fremde_kommune = OParlBody.objects.create(external_id=f"{RIS}/body/2", source=ris.body.source, name="Nachbarort")
    OParlFile.objects.create(external_id=f"{RIS}/file/x", body=fremde_kommune, name="Anlage 1", sha256_hash=INHALT)
    uhr.abruf(alt)

    uhr.lauf()

    assert FileAnnotation.objects.get(pk=daten["anmerkung"].pk).oparl_file_id == alt.pk
    assert RisAnker.objects.get(organization=org, art=RisAnker.ART_DATEI).status == RisAnker.ENTFALLEN


# =============================================================================
# Regeln der Drehscheibe
# =============================================================================


def test_sitzungskennung_beschreibt_kommune_tag_gremien_und_namen(ris: Ris) -> None:
    rat = ris.gremium("Rat der Stadt")
    sitzung = ris.sitzung("meeting/1", rat, name="12. Sitzung des Rates")
    kennung = ris_neu.sitzungen([sitzung.pk])[sitzung.pk].kennung

    assert kennung.body == str(ris.body.pk)
    assert kennung.day == ris.beginn.date().isoformat() and kennung.start.startswith(kennung.day + "T17:00")
    assert kennung.organizations == ("rat der stadt",) and kennung.name == "12 sitzung des rates"
    assert ris_neu.SitzungsKennung.from_dict(kennung.as_dict()) == kennung
    assert ris_neu.nachfolgende_sitzung(sitzung.pk).ergebnis == ris_neu.BESTAETIGT
    assert ris_neu.nachfolgende_sitzung("keine-kennung").ergebnis == ris_neu.ENTFALLEN
