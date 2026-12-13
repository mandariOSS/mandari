# SPDX-License-Identifier: AGPL-3.0-or-later
"""Abschnitte aus Suchdokumenten bauen, abgleichen und einbetten (Issue #1694)."""

from __future__ import annotations

import uuid
from collections.abc import Sequence
from typing import Any

import pytest
from django.test import override_settings

from insight_search.models import Abschnitt
from insight_search.vektor import abschnitte, einbettung, projektion, speicher

VORGANG = uuid.uuid4()
KOMMUNE = uuid.uuid4()
DATEI = uuid.uuid4()


def _datei(text: str = "", **angaben: Any) -> dict[str, Any]:
    return {
        "id": str(DATEI),
        "body_id": str(KOMMUNE),
        "name": "Beschlussvorlage",
        "text_content": text,
        "paper_id": str(VORGANG),
        "paper_name": "Sichere Schulwege für den Fahrradverkehr",
        "paper_reference": "V/0001/2026",
        "meeting_id": None,
        "meeting_date": "2026-03-04T17:00:00+01:00",
        **angaben,
    }


def _langer_text() -> str:
    satz = "Die Verwaltung schlägt vor, die Schulwege mit Tempo 30 und breiteren Radwegen zu sichern."
    return "\n\n".join(" ".join([satz] * 6) for _ in range(12))


class _Dienst(einbettung.Einbettungsdienst):
    """Einbettungsdienst ohne Netz: zählt die Texte, liefert Einheitsvektoren."""

    texte: list[str]

    def einbetten(self, texte: Sequence[str], *, timeout: float | None = None) -> list[list[float]]:
        self.texte.extend(texte)
        return [[1.0, 0.0] for _ in texte]


@pytest.fixture
def dienst() -> _Dienst:
    d = _Dienst(name="test", base_url="http://einbettung.invalid/v1", modell="bge-m3")
    object.__setattr__(d, "texte", [])
    return d


@pytest.fixture
def vektoren(monkeypatch: pytest.MonkeyPatch) -> dict[int, Sequence[float]]:
    """Statt pgvector: Vektoren merken und das Modell setzen wie ``speicher.setze_vektoren``."""
    geschrieben: dict[int, Sequence[float]] = {}

    def setzen(paare: Any, modell: str, *, pruefsummen: dict[int, bytes] | None = None) -> int:
        paare = list(paare)
        if pruefsummen is not None:
            # Wie die Bedingung im UPDATE: nur Abschnitte, die noch den eingebetteten Text haben
            anders = {
                a.pk
                for a in Abschnitt.objects.filter(pk__in=[k for k, _ in paare])
                if bytes(a.pruefsumme) != pruefsummen[a.pk]
            }
            paare = [(k, v) for k, v in paare if k not in anders]
        for kennung, vektor in paare:
            geschrieben[kennung] = vektor
        Abschnitt.objects.filter(pk__in=[k for k, _ in paare]).update(modell=modell)
        return len(paare)

    monkeypatch.setattr(speicher, "setze_vektoren", setzen)
    return geschrieben


def test_vorgang_ein_abschnitt_aus_art_aktenzeichen_titel_und_gremien() -> None:
    dokument = {
        "body_id": str(KOMMUNE),
        "name": "Sichere Schulwege für den Fahrradverkehr",
        "reference": "V/0001/2026",
        "paper_type": "Beschlussvorlage",
        "date": "2026-02-01",
        "organization_names": ["Ausschuss für Verkehr", "Rat"],
    }

    q = projektion.quelle("papers", VORGANG, dokument)

    assert q.art == "vorgang" and q.vorgang_id == VORGANG and q.body_id == KOMMUNE
    assert str(q.datum) == "2026-02-01"
    assert q.teile == [
        (
            0,
            0,
            0,
            "Beschlussvorlage V/0001/2026: Sichere Schulwege für den Fahrradverkehr "
            "Beraten in: Ausschuss für Verkehr, Rat",
        )
    ]


def test_datei_vollstaendig_mit_kopfzeile_und_lage_im_text() -> None:
    text = _langer_text()

    q = projektion.quelle("files", DATEI, _datei(text), text)

    assert len(q.teile) > 3
    assert q.vorgang_id == VORGANG and q.datum is not None and str(q.datum) == "2026-03-04"
    nummer, anfang, ende, eingebettet = q.teile[0]
    assert nummer == 0 and anfang == 0 and ende > anfang
    assert eingebettet.startswith("V/0001/2026: Sichere Schulwege für den Fahrradverkehr – Beschlussvorlage\n\n")
    assert q.teile[-1][2] == len(text)


@pytest.mark.parametrize(
    ("dokument", "rohtext"),
    [
        (None, None),
        # Angaben zu Privatpersonen im Vorgang: Das Suchdokument trägt keinen Text, dann keine Abschnitte (Issue #1560)
        (_datei(""), "Text der Datei"),
        (_datei("Text"), None),
    ],
)
def test_datei_ohne_text_im_suchdokument_ohne_abschnitte(dokument: dict[str, Any] | None, rohtext: str | None) -> None:
    assert projektion.quelle("files", DATEI, dokument, rohtext).teile == []


@pytest.mark.django_db
def test_abgleich_neu_unveraendert_geaendert_geloescht(dienst: _Dienst, vektoren: dict[int, Any]) -> None:
    text = _langer_text()

    erste = projektion.aktualisieren("files", [(DATEI, _datei(text), text)], dienst)

    anzahl = Abschnitt.objects.filter(objekt_id=DATEI).count()
    assert anzahl == erste.geschrieben == erste.eingebettet == len(dienst.texte) > 3
    assert not Abschnitt.objects.filter(modell="").exists()

    # Unverändert: nichts neu eingebettet
    dienst.texte.clear()
    zweite = projektion.aktualisieren("files", [(DATEI, _datei(text), text)], dienst)
    assert dienst.texte == [] and zweite.unveraendert == anzahl and zweite.eingebettet == 0

    # Am Ende gekürzt und der letzte verbleibende Satz geändert: nur geänderte neu, überzählige gelöscht
    kuerzer = text[: len(text) // 2] + " Neu: Fahrradstraße vor der Schule."
    dritte = projektion.aktualisieren("files", [(DATEI, _datei(kuerzer), kuerzer)], dienst)
    assert dritte.geloescht > 0
    assert 0 < len(dienst.texte) < anzahl
    assert Abschnitt.objects.filter(objekt_id=DATEI).count() == anzahl - dritte.geloescht

    # Nicht mehr im Index (gelöscht, zurückgenommen, nicht mehr öffentlich): alles weg
    vierte = projektion.aktualisieren("files", [(DATEI, None, None)], dienst)
    assert vierte.geloescht == anzahl - dritte.geloescht
    assert not Abschnitt.objects.filter(objekt_id=DATEI).exists()


@pytest.mark.django_db
def test_kein_vektor_zum_alten_text_wenn_ein_anderer_lauf_neu_abgeglichen_hat(
    dienst: _Dienst, vektoren: dict[int, Any]
) -> None:
    """Während des Aufrufs (mit Wartezeiten Minuten) gleicht das Abonnement den Abschnitt mit neuem Text ab."""
    text = "Sichere Schulwege für den Fahrradverkehr vor der Grundschule am Markt."
    offen = projektion.abgleichen("files", [(DATEI, _datei(text), text)], projektion.Bilanz())
    assert offen
    kennung = offen[0][0]

    class _Langsam(_Dienst):
        def einbetten(self, texte: Sequence[str], *, timeout: float | None = None) -> list[list[float]]:
            # Der andere Lauf schreibt die Prüfsumme des neuen Textes (und bettet ihn selbst ein)
            Abschnitt.objects.filter(pk=kennung).update(pruefsumme=abschnitte.pruefsumme("bge-m3", "neuer Text"))
            return super().einbetten(texte, timeout=timeout)

    langsam = _Langsam(name="test", base_url="http://einbettung.invalid/v1", modell="bge-m3")
    object.__setattr__(langsam, "texte", [])
    bilanz = projektion.Bilanz()

    projektion.einbetten(offen, langsam, bilanz)

    assert kennung not in vektoren
    assert Abschnitt.objects.get(pk=kennung).modell == ""
    assert bilanz.eingebettet == len(offen) - 1


@pytest.mark.django_db
def test_einbetten_in_stapeln_mit_lebenszeichen(dienst: _Dienst, vektoren: dict[int, Any]) -> None:
    """Eine große Datei hat Tausende Abschnitte: je Stapel ein Aufruf des Dienstes und ein Lebenszeichen."""
    offen = [(kennung, f"Abschnitt {kennung}") for kennung in range(1, 2 * projektion.EINBETTEN_AB + 6)]
    zeichen: list[int] = []
    bilanz = projektion.Bilanz()

    projektion.einbetten(offen, dienst, bilanz, lambda: zeichen.append(1))

    assert len(zeichen) == 3
    assert len(dienst.texte) == len(offen) == len(vektoren)


@pytest.mark.django_db
def test_ohne_dienst_bleiben_abschnitte_ausstehend_und_folgen_neuen_angaben(vektoren: dict[int, Any]) -> None:
    text = _langer_text()
    projektion.aktualisieren("files", [(DATEI, _datei(text), text)], None)

    assert Abschnitt.objects.filter(objekt_id=DATEI, modell="").count() > 3
    assert vektoren == {}

    # Datei an eine andere Sitzung: Angaben folgen, Prüfsumme (Text) bleibt
    neu = projektion.aktualisieren("files", [(DATEI, _datei(text, meeting_date="2026-05-06"), text)], None)
    assert neu.geschrieben == Abschnitt.objects.filter(objekt_id=DATEI).count()
    assert {str(a.datum) for a in Abschnitt.objects.filter(objekt_id=DATEI)} == {"2026-05-06"}


@pytest.mark.django_db
@override_settings(VEKTOR_MODELL="anderes-modell")
def test_neues_modell_bettet_alles_neu_ein(dienst: _Dienst, vektoren: dict[int, Any]) -> None:
    text = _langer_text()
    with override_settings(VEKTOR_MODELL="bge-m3"):
        projektion.aktualisieren("files", [(DATEI, _datei(text), text)], dienst)
    dienst.texte.clear()

    projektion.aktualisieren("files", [(DATEI, _datei(text), text)], dienst)

    assert len(dienst.texte) == Abschnitt.objects.filter(objekt_id=DATEI).count()
    assert set(Abschnitt.objects.filter(objekt_id=DATEI).values_list("modell", flat=True)) == {"anderes-modell"}


# --- Lage im Text und Ausschnitte aus dem Bestand -------------------------------------------------------


def _vorgang_mit_datei(kommune: Any, text: str, **vorgang: Any) -> tuple[Any, Any]:
    from insight_core.models import OParlFile, OParlPaper

    body = kommune("Beispielstadt")
    paper = OParlPaper.objects.create(
        external_id=f"https://ris.example/paper/{uuid.uuid4()}",
        body=body,
        name=vorgang.pop("name", "Sichere Schulwege"),
        **vorgang,
    )
    datei = OParlFile.objects.create(
        external_id=f"https://ris.example/file/{uuid.uuid4()}",
        body=body,
        paper=paper,
        name="Begründung",
        text_content=text,
        text_extraction_status="completed",
    )
    return paper, datei


@pytest.mark.django_db
def test_abschnitte_aus_dem_bestand_und_ausschnitte_an_ihrer_lage(kommune: Any) -> None:
    from insight_core.services.search_projection import file_text_spans

    text = "Kopf\x0c\n\n" + _langer_text()
    _paper, datei = _vorgang_mit_datei(kommune, text)

    [(kennung, dokument, rohtext)] = list(projektion.quellen("files", [datei.pk]))
    q = projektion.quelle("files", kennung, dokument, rohtext)
    spannen = [(datei.pk, anfang, ende) for _, anfang, ende, _ in q.teile]
    ausschnitte = file_text_spans(spannen)

    assert len(ausschnitte) == len(q.teile) > 3
    for (_, anfang, ende), (_, _, _, eingebettet) in zip(spannen, q.teile, strict=True):
        roh = ausschnitte[(datei.pk, anfang, ende)]
        assert roh == text[anfang:ende]
        assert eingebettet.endswith(abschnitte.bereinige(roh))


@pytest.mark.django_db
def test_keine_ausschnitte_aus_zurueckgenommenen_oder_mit_angaben_zu_personen(kommune: Any) -> None:
    from insight_core.models import REASON_WITHDRAWN
    from insight_core.services.search_projection import file_text_spans

    paper, datei = _vorgang_mit_datei(kommune, "Antrag. Herr Beispiel, wohnhaft in der Musterstraße, beantragt …")
    normal, offen = _vorgang_mit_datei(kommune, "Die Verwaltung prüft den Ausbau des Radwegs.")

    ergebnis = file_text_spans([(datei.pk, 0, 40), (offen.pk, 0, 20)])

    assert (datei.pk, 0, 40) not in ergebnis  # Angaben zu Privatpersonen im Ausschnitt
    assert ergebnis[(offen.pk, 0, 20)] == "Die Verwaltung prüft"
    normal.deleted = True
    normal.deletion_reason = REASON_WITHDRAWN
    normal.save()
    assert file_text_spans([(offen.pk, 0, 20)]) == {}


def test_sitzung_ein_abschnitt_aus_name_datum_gremien_und_ort() -> None:
    sitzung = uuid.uuid4()
    dokument = {
        "body_id": str(KOMMUNE),
        "name": "Rat",
        "start": "2026-03-04T17:00:00+01:00",
        "organization_names": ["Rat"],
        "location_name": "Rathaus",
    }

    q = projektion.quelle("meetings", sitzung, dokument)

    assert q.art == "sitzung" and q.sitzung_id == sitzung and q.vorgang_id is None
    assert q.teile == [(0, 0, 0, "Sitzung: Rat am 04.03.2026 (Rat) Ort: Rathaus")]


def test_tagesordnungspunkt_ein_abschnitt_mit_sitzung_und_vorlagen() -> None:
    punkt, sitzung, erste, zweite = uuid.uuid4(), uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    dokument = {
        "id": str(punkt),
        "body_id": str(KOMMUNE),
        "meeting_id": str(sitzung),
        "meeting_name": "Ausschuss für Verkehr",
        "start": "2026-03-04T17:00:00+01:00",
        "organization_names": ["Ausschuss für Verkehr"],
        "number": "5.1",
        "name": "Radweg an der Grundschule",
        "papers": [
            {"id": str(erste), "reference": "V/0001/2026", "name": "Sichere Schulwege", "paper_type": "Vorlage"},
            {"id": str(zweite), "reference": "A/0002/2026", "name": "Antrag Tempo 30", "paper_type": "Antrag"},
        ],
    }

    q = projektion.quelle("tops", punkt, dokument)

    assert q.art == "top" and q.objekt_id == punkt and q.body_id == KOMMUNE
    assert q.sitzung_id == sitzung and q.vorgang_id == erste and str(q.datum) == "2026-03-04"
    assert q.teile == [
        (
            0,
            0,
            0,
            "Sitzung: Ausschuss für Verkehr am 04.03.2026 (Ausschuss für Verkehr)\n\n"
            "TOP 5.1 Radweg an der Grundschule · Vorlage V/0001/2026: Sichere Schulwege · "
            "Vorlage A/0002/2026: Antrag Tempo 30",
        )
    ]
    # Ohne Vorlage und ohne Nummer: nur der Name; ein überlanger Name bleibt ein Abschnitt
    ohne = projektion.quelle("tops", punkt, {**dokument, "number": "", "name": "Bericht " * 400, "papers": []})
    assert ohne.vorgang_id is None and len(ohne.teile) == 1
    assert len(ohne.teile[0][3]) <= len("Sitzung: Ausschuss für Verkehr am 04.03.2026 (Ausschuss für Verkehr)\n\n") + (
        abschnitte.HOECHSTENS
    )


@pytest.mark.django_db
def test_nur_oeffentliche_tagesordnungspunkte_mit_vorlagen(kommune: Any) -> None:
    from insight_core.models import OParlAgendaItem, OParlConsultation, OParlMeeting, OParlPaper
    from insight_core.services.search_projection import (
        agenda_item_ids,
        full_build_agenda_item_ids,
        iter_agenda_items,
    )

    body = kommune("Beispielstadt")
    sitzung = OParlMeeting.objects.create(
        external_id=f"https://ris.example/meeting/{uuid.uuid4()}", body=body, name="Rat"
    )

    def punkt(nummer: str, name: str, **angaben: Any) -> Any:
        return OParlAgendaItem.objects.create(
            external_id=f"https://ris.example/item/{uuid.uuid4()}",
            meeting=angaben.pop("meeting", sitzung),
            number=nummer,
            order=int(nummer),
            name=name,
            **angaben,
        )

    radweg = punkt("2", "Radweg")
    geheim = punkt("3", "Personalie", public=False)
    geloescht = punkt("4", "Abgesetzt", deleted=True)
    ohne_namen = punkt("5", "")
    vorlage = OParlPaper.objects.create(
        external_id=f"https://ris.example/paper/{uuid.uuid4()}", body=body, name="Sichere Schulwege", reference="V/1"
    )
    weg = OParlPaper.objects.create(
        external_id=f"https://ris.example/paper/{uuid.uuid4()}", body=body, name="Alt", reference="V/2", deleted=True
    )
    for papier in (vorlage, weg):
        OParlConsultation.objects.create(
            external_id=f"https://ris.example/consultation/{uuid.uuid4()}",
            body=body,
            paper=papier,
            agenda_item_external_id=radweg.external_id,
        )
    abgesagt = OParlMeeting.objects.create(
        external_id=f"https://ris.example/meeting/{uuid.uuid4()}", body=body, deleted=True
    )
    in_geloeschter_sitzung = punkt("1", "Eröffnung", meeting=abgesagt)

    dokumente = dict(iter_agenda_items([radweg.pk, geheim.pk, geloescht.pk, ohne_namen.pk, in_geloeschter_sitzung.pk]))

    assert {k for k, d in dokumente.items() if d is None} == {
        geheim.pk,
        geloescht.pk,
        ohne_namen.pk,
        in_geloeschter_sitzung.pk,
    }
    dokument = dokumente[radweg.pk]
    assert dokument is not None
    assert (dokument["number"], dokument["name"], dokument["meeting_id"]) == ("2", "Radweg", str(sitzung.pk))
    assert dokument["body_id"] == str(body.pk)
    assert [v["reference"] for v in dokument["papers"]] == ["V/1"]  # gelöschte Vorlage fehlt
    q = projektion.quelle("tops", radweg.pk, dokument)
    assert q.vorgang_id == vorlage.pk and q.sitzung_id == sitzung.pk
    # Aufbau: nur Punkte mit eigenem Abschnitt; Abhängigkeiten: alle Punkte der Sitzung, die Punkte der Vorlage
    assert set(full_build_agenda_item_ids([body.pk])) == {radweg.pk, ohne_namen.pk}
    assert agenda_item_ids(meetings=[sitzung.pk]) == {radweg.pk, geheim.pk, geloescht.pk, ohne_namen.pk}
    assert agenda_item_ids(papers=[vorlage.pk]) == {radweg.pk}
    assert agenda_item_ids() == set()

    # Ein Punkt, der ohne Ereignis nichtöffentlich wurde, hat noch einen Abschnitt: Der Aufbau nimmt ihn mit und
    # entfernt ihn; der gespeicherte Abschnitt nennt seine Vorlage
    Abschnitt.objects.create(
        art="top", objekt_id=geheim.pk, nummer=0, body_id=body.pk, vorgang_id=vorlage.pk, pruefsumme=b"0" * 16
    )
    assert projektion.objekte_mit_vorgang("tops", [vorlage.pk, uuid.uuid4()]) == {geheim.pk}
    aufbau = list(projektion.kennungen_fuer_aufbau("tops", [body.pk]))
    assert aufbau == sorted({radweg.pk, ohne_namen.pk, geheim.pk})
    assert list(projektion.kennungen_fuer_aufbau("tops", [uuid.uuid4()])) == []
    projektion.aktualisieren("tops", projektion.quellen("tops", aufbau), None)
    assert set(Abschnitt.objects.filter(art="top").values_list("objekt_id", flat=True)) == {radweg.pk}
