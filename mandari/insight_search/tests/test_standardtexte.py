# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Standardtexte je Kommune (Issue #1824): Formularzeilen, die in vielen Dokumenten einer Kommune gleich stehen, fallen
vor dem Suchindex, den Abschnitten der Vektorsuche und den Fundstellen der KI aus dem Text.

Geprüft werden die Regeln (``mandari_dokumente.standardtexte``: Vergleichsform, Schwellen, geschützte Zeilen mit
Antragstellern und Werten, Zeilentrennung, Entfernen und Maskieren), die Anwendung im Suchdokument (einzeln und im
Aufbau gleich, Personenbezug auf dem ungekürzten Text), in den Abschnitten der Vektorsuche (Lage im Text bleibt
gültig) und der Befehl ``standardtexte``. Andere Kommunen bleiben unberührt. Die Fundstellen der KI prüft
``insight_ai/tests/test_chat_werkzeuge.py``.
"""

from __future__ import annotations

import uuid
from collections.abc import Callable, Iterator
from io import StringIO
from types import SimpleNamespace

import pytest
from django.core.management import call_command
from mandari_dokumente import standardtexte as regeln

from insight_core.models import OParlBody, OParlFile, OParlPaper
from insight_core.services.search_documents import file_to_doc, paper_to_doc
from insight_core.services.search_projection import iter_documents
from insight_search import standardtexte
from insight_search.models import Standardtext
from insight_search.vektor import projektion

#: Formular einer Beschlussvorlage, wie es in Münster in vielen Dokumenten steht (gekürzt)
FORMULAR = (
    "Öffentliche Beschlussvorlage\n"
    "Vorlagen-Nr.: V/{nummer}/2026\n"
    "Betrifft\n"
    "{titel}\n"
    "Unmittelbare grundsätzliche Relevanz für Querschnittsthemen:\n"
    "Demographie, Gleichstellung, Inklusion, Klimaschutz, Migration\n"
    "Beschlussvorschlag:\n"
    "{inhalt}\n"
    "Antragstellerin: SPD-Fraktion im Rat der Stadt\n"
    "Der Oberbürgermeister\n"
    "In Vertretung\n"
)


def _wort(n: int) -> str:
    """Ein Wort je Zahl aus Buchstaben (Zahlen gleichen sich in der Vergleichsform: „Thema 7“ wie „Thema 8“)."""
    return "".join(chr(ord("a") + int(ziffer)) for ziffer in str(n)) + "wort"


def _dokument(nummer: int, titel: str = "Neue Bänke im Park", inhalt: str = "Die Verwaltung stellt Bänke auf.") -> str:
    return FORMULAR.format(nummer=f"{nummer:04d}", titel=titel, inhalt=inhalt)


@pytest.fixture(autouse=True)
def _frischer_zwischenspeicher() -> Iterator[None]:
    standardtexte.zwischenspeicher_leeren()
    yield
    standardtexte.zwischenspeicher_leeren()


# ---- Regeln ----------------------------------------------------------------------------------------------------


def test_vergleichsform_ohne_zahlen_und_satzzeichen() -> None:
    assert regeln.normalisiere("Vorlagen-Nr.: V/0123/2026") == regeln.normalisiere("Vorlagen-Nr.: V/0456/2027")
    assert regeln.normalisiere("  Demographie,  Gleichstellung ") == "demographie gleichstellung"


def test_lernen_mit_anteil_mindestzahl_und_geschuetzten_zeilen() -> None:
    texte = [_dokument(n, titel=f"Thema {_wort(n)}", inhalt=f"Inhalt {_wort(n)} ganz eigen") for n in range(40)]
    texte += ["Ganz anderes Dokument ohne Formular.\nNoch eine Zeile."] * 10
    gelernt, dokumente = regeln.lernen(texte, mindestanteil=0.5, mindestens=30)

    zeilen = {eintrag.zeile for eintrag in gelernt}
    assert dokumente == 50
    assert "demographie gleichstellung inklusion klimaschutz migration" in zeilen
    assert "vorlagen nr v # #" in zeilen and "der oberbürgermeister" in zeilen
    # Wer einen Antrag stellt, bleibt auffindbar; eigene Titel und Inhalte sind kein Standard
    assert not any("spd" in zeile for zeile in zeilen)
    assert not any(zeile.startswith(("thema ", "inhalt ")) for zeile in zeilen)
    # Unter der Mindestzahl kein Standard, auch wenn der Anteil reicht
    assert regeln.lernen(texte[:20], mindestanteil=0.5, mindestens=30)[0] == []


def test_zustaendige_aemter_bleiben_inhalt() -> None:
    """Standard 5 %: Ein Amt in 3,1 % der Dokumente (Münster: „Tiefbauamt“) ist Inhalt, ein Formular in 6 % nicht."""
    texte = [f"Eigener Text Nummer {_wort(n)}" for n in range(1000)]
    for n in range(31):
        texte[n] += "\nFederführung: Tiefbauamt"
    for n in range(100, 160):
        texte[n] += "\nAuskunft erteilt die Geschäftsstelle"

    zeilen = {eintrag.zeile for eintrag in regeln.lernen(texte)[0]}
    assert zeilen == {"auskunft erteilt die geschäftsstelle"}


def test_entfernen_und_maskieren() -> None:
    standard = frozenset({"der oberbürgermeister", "demographie gleichstellung inklusion klimaschutz migration"})
    text = (
        "Radweg an der Promenade\nDemographie, Gleichstellung, Inklusion, Klimaschutz, Migration\nDer Oberbürgermeister"
    )

    assert regeln.entfernen(text, standard) == "Radweg an der Promenade\n"
    maskiert = regeln.maskieren(text, standard)
    assert len(maskiert) == len(text) and maskiert.startswith("Radweg an der Promenade\n")
    assert "Klimaschutz" not in maskiert and "Oberbürgermeister" not in maskiert
    assert regeln.entfernen(text, frozenset()) == text and regeln.maskieren(text, frozenset()) == text


@pytest.mark.parametrize(
    "zeile",
    [
        "Abstimmungsergebnis: 35 Ja, 20 Nein, 3 Enthaltungen",
        "Bezug: V/0456/2025",
        "Gesamtkosten: 1.250.000 €",
        "Kosten 2027: 40.000",
        "Einstimmig angenommen",
        "Mehrheitlich abgelehnt",
        "Antrag der Ratsfraktion",
        "Gemeinsamer Antrag der Koalitionsfraktionen",
        "Unabhängige Wählergruppe Musterstadt",
        "Bürgerliste im Rat der Stadt",
    ],
)
def test_werte_und_antragsteller_werden_nie_gelernt(zeile: str) -> None:
    assert not regeln.lernbar(regeln.normalisiere(zeile))
    # Auch nicht, wenn die Zeile in jedem Dokument steht
    texte = [f"{zeile}\nInhalt {_wort(n)} ganz eigen" for n in range(40)]
    assert regeln.lernen(texte, mindestanteil=0.5, mindestens=30)[0] == []


@pytest.mark.parametrize(
    "zeile",
    [
        "Vorlagen-Nr.: V/0123/2026",
        "Auskunft erteilt",
        "Auswirkungen auf den Finanzplan ja x nein",
        "II. Kosten und Folgekosten",
        "Anlage A zur V/0123/2026",
        "Der Oberbürgermeister",
    ],
)
def test_formularzeilen_bleiben_lernbar(zeile: str) -> None:
    assert regeln.lernbar(regeln.normalisiere(zeile))


def test_zeilen_trennt_nur_der_zeilenwechsel() -> None:
    # Seitenwechsel und Wagenrücklauf trennen keine Zeile, beim Lernen wie beim Anwenden
    text = "Seite 1\fDer Oberbürgermeister\r\nIn Vertretung"
    assert regeln.zeilen(text) == ["Seite 1\fDer Oberbürgermeister\r\n", "In Vertretung"]
    assert regeln.zeilen_eines_dokuments(text) == {"seite # der oberbürgermeister", "in vertretung"}

    standard = frozenset({regeln.normalisiere("Der Oberbürgermeister\r\n")})
    assert standard == {"der oberbürgermeister"}
    assert regeln.entfernen(text, standard) == text
    assert regeln.entfernen("Der Oberbürgermeister\r\nIn Vertretung", standard) == "In Vertretung"
    assert regeln.maskieren(text, standard) == text


# ---- Anwendung -------------------------------------------------------------------------------------------------


@pytest.fixture
def gelernt(kommune: Callable[[str], OParlBody]) -> OParlBody:
    """Eine Kommune mit gelernten Standardzeilen (aus 40 Formularen)."""
    body = kommune("Formularstadt")
    formulare = [_dokument(n, titel=f"Thema {_wort(n)}", inhalt=f"Inhalt {_wort(n)} ganz eigen") for n in range(40)]
    eintraege, _ = regeln.lernen(formulare, mindestanteil=0.5, mindestens=30)
    standardtexte.speichern(body.pk, eintraege)
    return body


def _vorgang_mit_datei(body: OParlBody, text: str) -> tuple[OParlPaper, OParlFile]:
    kennung = uuid.uuid4()
    vorgang = OParlPaper.objects.create(external_id=f"https://ris.example/paper/{kennung}", body=body, name="Bänke")
    datei = OParlFile.objects.create(
        external_id=f"https://ris.example/file/{kennung}",
        body=body,
        paper=vorgang,
        name="Vorlage",
        file_name="vorlage.pdf",
        mime_type="application/pdf",
        text_content=text,
        text_extraction_status="completed",
    )
    return vorgang, datei


@pytest.mark.django_db
def test_suchdokument_ohne_formular_nur_in_der_eigenen_kommune(
    gelernt: OParlBody, kommune: Callable[[str], OParlBody]
) -> None:
    text = _dokument(7, inhalt="Die Verwaltung stellt zwölf Bänke im Südpark auf.")
    vorgang, datei = _vorgang_mit_datei(gelernt, text)

    doc = file_to_doc(OParlFile.objects.get(pk=datei.pk))
    assert "zwölf Bänke im Südpark" in doc["text_content"] and "Neue Bänke im Park" in doc["text_content"]
    assert "Klimaschutz" not in doc["text_content"] and "Oberbürgermeister" not in doc["text_content"]
    assert "Klimaschutz" not in doc["text_preview"] and doc["text_preview"].startswith("Neue Bänke")
    # Der Antragsteller bleibt im Text
    assert "SPD-Fraktion" in doc["text_content"]
    # Vorschau des Vorgangs: einzeln und im Aufbau des Index gleich, beide ohne Formular
    einzeln = paper_to_doc(OParlPaper.objects.get(pk=vorgang.pk))
    vollbau = dict(iter_documents("papers", [vorgang.pk]))[vorgang.pk]
    assert vollbau is not None and einzeln["file_contents_preview"] == vollbau["file_contents_preview"]
    assert "Klimaschutz" not in einzeln["file_contents_preview"] and "Südpark" in einzeln["file_contents_preview"]

    # Eine andere Kommune ohne gelernte Zeilen: unverändert
    _, fremd = _vorgang_mit_datei(kommune("Andere Stadt"), text)
    assert "Klimaschutz" in file_to_doc(OParlFile.objects.get(pk=fremd.pk))["text_content"]


@pytest.mark.django_db
def test_personenbezug_wird_vor_dem_entfernen_geprueft(kommune: Callable[[str], OParlBody]) -> None:
    # Auch eine gelernte Formularzeile kann Angaben zu Privatpersonen ankündigen (Issue #1560): Geprüft wird der
    # ungekürzte Text, sonst stünde der Wert der nächsten Zeile im Index
    body = kommune("Formularstadt")
    standardtexte.speichern(body.pk, [regeln.Gelernt(zeile="geburtsdatum", dokumente=40, anteil=0.5)])
    text = "Anmeldung zum Sportfest am Kanal\nGeburtsdatum:\n01.02.1980\n"
    assert "Geburtsdatum" not in standardtexte.entfernen(body.pk, text)

    # Datei einer Sitzung (ohne Vorgang): Es entscheidet nur ihr eigener Text
    datei = OParlFile.objects.create(
        external_id=f"https://ris.example/file/{uuid.uuid4()}",
        body=body,
        name="Anmeldung",
        file_name="anmeldung.pdf",
        mime_type="application/pdf",
        text_content=text,
        text_extraction_status="completed",
    )
    doc = file_to_doc(OParlFile.objects.get(pk=datei.pk))
    assert doc["text_content"] == "" and doc["text_preview"] == "" and doc["file_name"] == ""

    # Vorschau eines Vorgangs ebenso, auch wenn die Prüfung aller Dokumente nichts gefunden hat
    vorgang = OParlPaper.objects.create(
        external_id=f"https://ris.example/paper/{uuid.uuid4()}", body=body, name="Sportfest am Kanal"
    )
    anlage = SimpleNamespace(file_name="anmeldung.pdf", text_content=text)
    doc = paper_to_doc(vorgang, files=[anlage], dokumente_mit_angaben=False)
    assert doc["file_contents_preview"] == "" and doc["file_names"] == []


@pytest.mark.django_db
def test_abschnitte_der_vektorsuche_ohne_formular_lage_bleibt(gelernt: OParlBody) -> None:
    inhalt = " ".join(["Die Verwaltung stellt zwölf Bänke im Südpark auf und pflanzt Bäume."] * 8)
    text = _dokument(9, inhalt=inhalt)
    dokument = {"body_id": str(gelernt.pk), "name": "Vorlage", "text_content": text, "paper_name": "Bänke"}

    q = projektion.quelle("files", uuid.uuid4(), dokument, text)
    assert q.teile and all("Klimaschutz" not in eingebettet for *_lage, eingebettet in q.teile)
    # ``anfang``/``ende`` zeigen weiter in den unveränderten Text der Datei
    _nummer, anfang, ende, _text = q.teile[0]
    assert "Südpark" in text[anfang:ende]


@pytest.mark.django_db
def test_befehl_lernen_zeigen_vergessen(kommune: Callable[[str], OParlBody]) -> None:
    body = kommune("Formularstadt")
    for n in range(35):
        _vorgang_mit_datei(body, _dokument(n, titel=f"Thema {_wort(n)}"))

    ausgabe = StringIO()
    call_command("standardtexte", "lernen", "--kommune", str(body.pk), "--trocken", stdout=ausgabe)
    assert "35 Dokumente mit Text" in ausgabe.getvalue() and "Trocken" in ausgabe.getvalue()
    assert not Standardtext.objects.filter(body_id=body.pk).exists()

    ausgabe = StringIO()
    call_command("standardtexte", "lernen", "--kommune", str(body.pk), stdout=ausgabe)
    assert "reindex_elasticsearch --body" in ausgabe.getvalue()
    zeilen = set(Standardtext.objects.filter(body_id=body.pk).values_list("zeile", flat=True))
    assert "demographie gleichstellung inklusion klimaschutz migration" in zeilen
    assert standardtexte.fuer(body.pk) == frozenset(zeilen)

    ausgabe = StringIO()
    call_command("standardtexte", "zeigen", stdout=ausgabe)
    assert f"{body.pk}  {len(zeilen)} Standardzeilen" in ausgabe.getvalue()

    call_command("standardtexte", "vergessen", "--kommune", str(body.pk), stdout=StringIO())
    assert standardtexte.fuer(body.pk) == frozenset()
