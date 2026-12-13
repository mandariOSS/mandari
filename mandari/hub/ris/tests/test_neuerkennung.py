# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Bereinigte Texterkennung und Neuerkennung kaputter Texte (Issue #940, Suche Stufe 2).

- Prüfung: Zeichensalat (Ersatzzeichen, verschobene Buchstaben, gesperrter Text), falsche Kodierung und „fast leer“
  werden erkannt; Fließtext, Tabellen, Namenslisten und englische Texte nicht.
- Bereinigung: Kodierung, Ligaturen, unsichtbare Zeichen; nur gültige Folgen mit erwartetem Ergebnis.
- Kette: Mit ``clean_text`` geht eine Textebene aus Zeichensalat an die Erkennung aus dem Bild, die nur gilt, wenn sie
  besser ist; ohne bleibt alles wie bisher.
- Bestand: ``texte_pruefen`` fordert gedrosselt an (Obergrenze, Stand, einmal je Inhalt), die Kette erkennt neu und
  meldet ``ris.file.text_extracted`` und ``ris.file.changed`` für den Suchindex.
"""

from __future__ import annotations

import hashlib
from io import StringIO
from pathlib import Path
from typing import Any

import pytest
from django.core.management import CommandError, call_command
from django.test import override_settings
from mandari_dokumente import ExtractionConfig, OcrMemoryLimitError, extract_text, read_text_layer, textpruefung
from mandari_dokumente import texterkennung as bibliothek

from apps.events.models import Event, Task
from hub.ris import erkennung, neuerkennung
from hub.ris.tests.test_texterkennung_zweistufig import _datei, _ocr_liefert, _quelle, pdf
from insight_core.models import OParlFile, TextNeuerkennung, Textpruefstand

FLIESSTEXT = (
    "Der Rat der Stadt beschliesst den Radweg an der Promenade zu verbreitern und die Verwaltung wird beauftragt "
    "bis zum Sommer eine Planung vorzulegen. "
) * 20
UMLAUTE = ("Der Rat beschließt, den Radweg an der Straße zu verbreitern; die Begründung „überzeugt“. ") * 10


def _verschoben(text: str, um: int = 3) -> str:
    """Buchstaben verschoben wie bei einer Schrift ohne gültige Zuordnung („Gdv Udw“)."""
    aus: list[str] = []
    for zeichen in text:
        if "a" <= zeichen <= "z":
            aus.append(chr((ord(zeichen) - 97 + um) % 26 + 97))
        elif "A" <= zeichen <= "Z":
            aus.append(chr((ord(zeichen) - 65 + um) % 26 + 65))
        else:
            aus.append(zeichen)
    return "".join(aus)


SALAT = _verschoben(FLIESSTEXT)
SALAT_PDF = pdf([(SALAT, False)])
BEREINIGT = ExtractionConfig(clean_text=True)


# =============================================================================
# Prüfung und Bereinigung
# =============================================================================


@pytest.mark.parametrize(
    ("text", "grund"),
    [
        (SALAT, textpruefung.ZEICHENSALAT),
        (("#$%& '()* +,-./ \x01\x02 \ue000\ue001 ") * 60, textpruefung.ZEICHENSALAT),
        (" ".join("Der Rat der Stadt beschliesst den Radweg") * 30, textpruefung.ZEICHENSALAT),
        (UMLAUTE.encode("utf-8").decode("cp1252", errors="replace"), textpruefung.KODIERUNG),
    ],
    ids=["verschoben", "ersatzzeichen", "gesperrt", "kodierung"],
)
def test_kaputte_texte_werden_erkannt(text: str, grund: str) -> None:
    befund = textpruefung.befund(text)
    assert befund is not None and befund.grund == grund


@pytest.mark.parametrize(
    "text",
    [
        FLIESSTEXT,
        UMLAUTE,
        ("Erträge aus Steuern und Abgaben 1.234.567,89 -12.345,00 Aufwendungen für Sach- und Dienstleistungen ") * 40,
        " ".join(["Müller", "Schmidt", "Meier", "Schulze", "Wagner", "Becker", "Hoffmann", "Koch"] * 40),
        ("The council decides to widen the cycle path and the administration is asked to present a plan. ") * 30,
        "Kurzer Antrag",
    ],
    ids=["fliesstext", "umlaute", "tabelle", "namensliste", "englisch", "kurz"],
)
def test_brauchbare_texte_bleiben_ohne_befund(text: str) -> None:
    assert textpruefung.befund(text) is None
    assert not textpruefung.textebene_unlesbar(text)


def test_fast_leer_nur_mit_seitenzahl() -> None:
    befund = textpruefung.befund("Anlage 1", seiten=30)
    assert befund == textpruefung.Befund(textpruefung.FAST_LEER, 0.2)
    assert textpruefung.befund("", seiten=2) is not None
    assert textpruefung.befund("Anlage 1") is None, "ohne Seitenzahl (kein PDF) nie fast leer"
    # Ein Ausschnitt vom Anfang zählt mit der Länge des ganzen Texts
    assert textpruefung.befund("Anlage", seiten=10, zeichen_gesamt=50_000) is None
    # Leerraum zählt nie mit, auch nicht in der Länge des ganzen Texts: 1.000 Seiten mit je „Anlage“ und viel Leerraum
    seite = "Anlage" + " " * 295
    probe = (seite * 1000)[: textpruefung.MAX_PRUEFZEICHEN]
    lang = textpruefung.befund(probe, seiten=1000, zeichen_gesamt=len(seite) * 1000)
    assert lang is not None and lang.grund == textpruefung.FAST_LEER


def test_textebene_nur_aus_steuerzeichen_ist_unlesbar() -> None:
    assert textpruefung.textebene_unlesbar("\x01\x02\x03 \x04\x05")
    assert not textpruefung.textebene_unlesbar("   ")
    assert not textpruefung.textebene_unlesbar("Der Rat beschließt die Haushaltssatzung für das Jahr 2026.")


def test_bereinigen_repariert_nur_eindeutige_folgen() -> None:
    kaputt = UMLAUTE.encode("utf-8").decode("cp1252", errors="replace")
    assert textpruefung.bereinigen(kaputt) == UMLAUTE
    # Einzelne Zeichen in echtem Text bleiben (unter der Mindestzahl, und „ß–“ ergäbe kein erwartetes Zeichen)
    assert textpruefung.bereinigen("Hauptstraße–Nordring") == "Hauptstraße–Nordring"
    assert (
        textpruefung.bereinigen("\ufb01nanzielle Rad\u00adwege u\u0308ber\u200b alles\x07")
        == "finanzielle Radwege über alles"
    )
    assert textpruefung.bereinigen("Seite 1\n\fSeite 2\tEnde") == "Seite 1\n\fSeite 2\tEnde"


def test_bereinigen_zerreisst_keine_folge_mit_steuerzeichen() -> None:
    """Unter der Mindestzahl bleibt eine Folge mit C1-Steuerzeichen nicht halb stehen („StraÃ\x9fe“ → „Straße“)."""
    assert textpruefung.bereinigen("Stra\u00c3\x9fe") == "Straße"
    for text in ("Stra\u00c3\x9fe", UMLAUTE.encode("utf-8").decode("cp1252", errors="replace"), "Ã¤ Ã¤ Ã¤", "ä ä ä"):
        einmal = textpruefung.bereinigen(text)
        assert textpruefung.bereinigen(einmal) == einmal, "zweimal bereinigt wie einmal"


def test_besser_verlangt_einen_vorsprung() -> None:
    assert textpruefung.besser(FLIESSTEXT, SALAT)
    assert not textpruefung.besser(SALAT, FLIESSTEXT)
    assert not textpruefung.besser("", SALAT)
    assert textpruefung.besser("Antrag", "")


# =============================================================================
# Kette (Bibliothek)
# =============================================================================


def test_ohne_bereinigung_bleibt_die_kette_wie_bisher(monkeypatch: pytest.MonkeyPatch) -> None:
    aufrufe = _ocr_liefert(monkeypatch, FLIESSTEXT)
    ergebnis = extract_text(SALAT_PDF, "application/pdf", "anlage.pdf")
    assert (ergebnis.method, aufrufe) == ("pypdf", [])
    assert ergebnis.text == SALAT.strip()


def test_unlesbare_textebene_geht_an_die_erkennung_aus_dem_bild(monkeypatch: pytest.MonkeyPatch) -> None:
    assert read_text_layer(SALAT_PDF, max_pages=10).sufficient(mixed_pages=True), "pypdf hält sie für ausreichend"
    assert bibliothek.extract_text_layer(SALAT_PDF, "application/pdf", "anlage.pdf", BEREINIGT) is None
    _ocr_liefert(monkeypatch, FLIESSTEXT)
    ergebnis = extract_text(SALAT_PDF, "application/pdf", "anlage.pdf", BEREINIGT)
    assert ergebnis.method == "tesseract" and "Radweg an der Promenade" in ergebnis.text


def test_schwaechere_erkennung_ersetzt_die_textebene_nicht(monkeypatch: pytest.MonkeyPatch) -> None:
    _ocr_liefert(monkeypatch, "#$%& \ue000\ue001 ()*+")
    ergebnis = extract_text(SALAT_PDF, "application/pdf", "anlage.pdf", BEREINIGT)
    assert ergebnis.method == "pypdf" and ergebnis.text == SALAT.strip()
    assert bibliothek.NICHT_BESSER_NOTE in ergebnis.notes


def test_speichergrenze_bei_unlesbarer_textebene_behaelt_sie(monkeypatch: pytest.MonkeyPatch) -> None:
    def zu_gross(*_a: Any, **_k: Any) -> Any:
        raise OcrMemoryLimitError("Speichergrenze: 1 von 1")

    monkeypatch.setattr(bibliothek, "ocr_pdf", zu_gross)
    ergebnis = extract_text(SALAT_PDF, "application/pdf", "anlage.pdf", BEREINIGT)
    assert ergebnis.method == "pypdf" and ergebnis.notes and "Speichergrenze" in ergebnis.notes[0]


def test_bereinigung_von_textdateien_und_im_eigenen_prozess(tmp_path: Path) -> None:
    kaputt = UMLAUTE.encode("utf-8").decode("cp1252", errors="replace").encode("utf-8")
    assert extract_text(kaputt, "text/plain", "a.txt", BEREINIGT).text == UMLAUTE.strip()
    assert extract_text(kaputt, "text/plain", "a.txt").text != UMLAUTE.strip()
    pfad = tmp_path / "anlage.pdf"
    pfad.write_bytes(SALAT_PDF)
    ausgang = bibliothek.extract_text_layer_isolated(pfad, "application/pdf", "anlage.pdf", BEREINIGT)
    assert ausgang.result is None and ausgang.reason == bibliothek.LAYER_NEEDS_OCR
    assert ausgang.layer is not None and ausgang.layer.has_text


# =============================================================================
# Bestand: texte_pruefen und Neuerkennung
# =============================================================================


@pytest.fixture(autouse=True)
def _ablage(tmp_path: Path, settings: Any) -> None:
    settings.OPARL_FILES_ROOT = str(tmp_path / "ablage")
    settings.FILE_STORE_LAYOUT = "sha256"
    settings.FILE_CACHE_MIN_FREE_GB = 0
    settings.OBJ_ENABLED = False
    settings.TEXT_EXTRACTION_RUNNER = "worker"


def _erledigt(text: str, inhalt: bytes = SALAT_PDF, *, methode: str = "pypdf", seiten: int = 1) -> OParlFile:
    datei = _datei(_quelle(), inhalt)
    OParlFile.objects.filter(pk=datei.pk).update(
        text_content=text,
        text_extraction_status="completed",
        text_extraction_method=methode,
        text_extraction_version="1",
        text_source_sha256=datei.sha256_hash,
        page_count=seiten,
    )
    datei.refresh_from_db()
    return datei


@pytest.mark.django_db
@override_settings(TEXT_EXTRACTION_BEREINIGEN=True, INGESTOR_EVENTS_ENABLED=True)
def test_neuerkennung_ende_zu_ende(monkeypatch: pytest.MonkeyPatch) -> None:
    datei = _erledigt(SALAT)
    gut = _erledigt(FLIESSTEXT, pdf([(FLIESSTEXT, False)]))

    ergebnis = neuerkennung.pruefen(max_pruefen=100, grenze=10)
    assert ergebnis.geprueft == 2 and ergebnis.angefordert == {textpruefung.ZEICHENSALAT: 1}
    datei.refresh_from_db()
    gut.refresh_from_db()
    assert datei.text_extraction_version == erkennung.VERSION_REQUESTED and datei.text_content == SALAT
    assert gut.text_extraction_version == "1"
    (protokoll,) = TextNeuerkennung.objects.all()
    assert (protokoll.file_id, protokoll.sha256, protokoll.grund) == (
        datei.pk,
        hashlib.sha256(SALAT_PDF).hexdigest(),
        textpruefung.ZEICHENSALAT,
    )

    # Die Kette: erste Stufe sieht Zeichensalat und übergibt an ocr, die zweite erkennt aus dem Bild
    geaendert = Event.objects.filter(type="ris.file.changed", aggregate_id=datei.pk)
    vorher = geaendert.count()
    assert erkennung.einplanen() == 1
    assert erkennung.textebene_lesen(str(datei.pk)) == erkennung.ZUR_TEXTERKENNUNG
    _ocr_liefert(monkeypatch, FLIESSTEXT)
    assert erkennung.erkennen(str(datei.pk)) == erkennung.ERLEDIGT
    datei.refresh_from_db()
    assert datei.text_extraction_method == "tesseract" and "Radweg an der Promenade" in (datei.text_content or "")
    assert datei.text_extraction_version == str(erkennung.current_version())
    # Ereignisse für den Suchindex wie bei jeder Texterkennung
    assert Event.objects.filter(type="ris.file.text_extracted", aggregate_id=datei.pk).exists()
    assert geaendert.count() == vorher + 1
    assert geaendert.order_by("-id")[0].payload["change"] == "enriched"

    # Danach kein Befund mehr; derselbe Inhalt würde ohnehin nie zweimal angefordert
    nochmal = neuerkennung.pruefen(max_pruefen=100, grenze=10, von_vorn=True)
    assert nochmal.befunde == {} and sum(nochmal.angefordert.values()) == 0


@pytest.mark.django_db
@override_settings(TEXT_EXTRACTION_BEREINIGEN=True)
def test_einmal_je_inhalt_auch_ohne_besseres_ergebnis() -> None:
    datei = _erledigt(SALAT)
    assert sum(neuerkennung.pruefen(max_pruefen=10, grenze=10).angefordert.values()) == 1
    # Die Neuerkennung lieferte wieder Zeichensalat (Version aktuell, Text gleich)
    OParlFile.objects.filter(pk=datei.pk).update(text_extraction_version="1")
    zweiter = neuerkennung.pruefen(max_pruefen=10, grenze=10, von_vorn=True)
    assert zweiter.befunde == {textpruefung.ZEICHENSALAT: 1}
    assert zweiter.schon_angefordert == 1 and sum(zweiter.angefordert.values()) == 0
    datei.refresh_from_db()
    assert datei.text_extraction_version == "1"


@pytest.mark.django_db
@override_settings(TEXT_EXTRACTION_BEREINIGEN=True)
def test_obergrenze_ausstehender_neuerkennungen() -> None:
    erste, zweite, dritte = (_erledigt(SALAT) for _ in range(3))
    ergebnis = neuerkennung.pruefen(max_pruefen=10, grenze=2)
    assert sum(ergebnis.angefordert.values()) == 2 and ergebnis.ueber_grenze == 1
    # Zwei stehen aus: kein Platz für die dritte, bis sie neu erkannt sind
    voll = neuerkennung.pruefen(max_pruefen=10, grenze=2, von_vorn=True)
    assert voll.offen == 2 and sum(voll.angefordert.values()) == 0 and voll.ueber_grenze == 1
    assert {erste.pk, zweite.pk, dritte.pk} >= set(TextNeuerkennung.objects.values_list("file_id", flat=True))


@pytest.mark.django_db
@override_settings(TEXT_EXTRACTION_BEREINIGEN=True)
def test_laufende_neuerkennung_zaehlt_weiter_mit() -> None:
    """Holt der Worker eine angeforderte Datei ab (``processing``, Version bleibt ``0``), steht sie weiter aus."""
    for _ in range(2):
        _erledigt(SALAT)
    assert sum(neuerkennung.pruefen(max_pruefen=10, grenze=1).angefordert.values()) == 1
    angefordert = TextNeuerkennung.objects.get().file_id
    assert angefordert is not None
    OParlFile.objects.filter(pk=angefordert).update(text_extraction_status=erkennung.PROCESSING)
    assert neuerkennung.ausstehend() == 1
    weiter = neuerkennung.pruefen(max_pruefen=10, grenze=1, von_vorn=True)
    assert sum(weiter.angefordert.values()) == 0 and weiter.ueber_grenze == 1
    # Abgeschlossen (neue Version): Platz für die nächste
    OParlFile.objects.filter(pk=angefordert).update(
        text_extraction_status=erkennung.COMPLETED, text_extraction_version=str(erkennung.current_version())
    )
    assert neuerkennung.ausstehend() == 0


@pytest.mark.django_db
def test_ohne_bereinigung_nur_fast_leere_pdfs() -> None:
    salat = _erledigt(SALAT)
    leer = _erledigt("Anlage 1", pdf([("Anlage 1", True)] * 5), seiten=5)
    schon_ocr = _erledigt("", pdf([("", True)] * 3), methode="tesseract", seiten=3)

    ergebnis = neuerkennung.pruefen(max_pruefen=10, grenze=10)
    assert ergebnis.befunde == {textpruefung.ZEICHENSALAT: 1, textpruefung.FAST_LEER: 2}
    assert ergebnis.angefordert == {textpruefung.FAST_LEER: 1}
    assert ergebnis.ohne_wirkung == {neuerkennung.OHNE_SCHALTER: 1, neuerkennung.SCHON_AUS_DEM_BILD: 1}
    versionen = dict(OParlFile.objects.values_list("pk", "text_extraction_version"))
    assert versionen == {salat.pk: "1", leer.pk: erkennung.VERSION_REQUESTED, schon_ocr.pk: "1"}


@pytest.mark.django_db
@override_settings(TEXT_EXTRACTION_BEREINIGEN=True)
def test_stand_wandert_und_beginnt_nach_dem_ende_von_vorn() -> None:
    dateien = sorted((_erledigt(FLIESSTEXT, pdf([(FLIESSTEXT, False)])) for _ in range(3)), key=lambda d: d.pk)
    erster = neuerkennung.pruefen(max_pruefen=2, grenze=10)
    assert (erster.geprueft, erster.bis, erster.durchlauf_beendet) == (2, dateien[1].pk, False)
    assert Textpruefstand.objects.get(name=neuerkennung.BESTAND).bis == dateien[1].pk
    zweiter = neuerkennung.pruefen(max_pruefen=2, grenze=10)
    assert (zweiter.geprueft, zweiter.durchlauf_beendet) == (1, True)
    stand = Textpruefstand.objects.get(name=neuerkennung.BESTAND)
    assert (stand.bis, stand.durchlaeufe) == (None, 1)
    # Probelauf ändert den Stand nicht
    neuerkennung.pruefen(max_pruefen=1, grenze=10, ausfuehren=False)
    assert Textpruefstand.objects.get(name=neuerkennung.BESTAND).bis is None


@pytest.mark.django_db
@override_settings(TEXT_EXTRACTION_BEREINIGEN=True)
def test_befehl_probelauf_und_ausfuehren(settings: Any) -> None:
    datei = _erledigt(SALAT)
    ausgabe = StringIO()
    call_command("texte_pruefen", stdout=ausgabe)
    assert "zeichensalat: 1 Befunde, 1 angefordert" in ausgabe.getvalue() and "Probelauf" in ausgabe.getvalue()
    datei.refresh_from_db()
    assert datei.text_extraction_version == "1" and not TextNeuerkennung.objects.exists()

    call_command("texte_pruefen", "--ausfuehren", "--offen", "5", stdout=StringIO())
    datei.refresh_from_db()
    assert datei.text_extraction_version == erkennung.VERSION_REQUESTED
    assert not Task.objects.exists(), "der Befehl reiht nichts ein; das macht der Zeitplan"

    settings.TEXT_EXTRACTION_RUNNER = "ingestor"
    with pytest.raises(CommandError, match="TEXT_EXTRACTION_RUNNER=worker"):
        call_command("texte_pruefen", "--ausfuehren", stdout=StringIO())


@pytest.mark.django_db
def test_zeitplan_nur_mit_obergrenze(settings: Any) -> None:
    _erledigt("Anlage 1", pdf([("Anlage 1", True)] * 5), seiten=5)
    settings.TEXT_NEUERKENNUNG_OFFEN = 0
    assert neuerkennung.zeitplan() == 0
    settings.TEXT_NEUERKENNUNG_OFFEN = 3
    assert neuerkennung.zeitplan() == 1
