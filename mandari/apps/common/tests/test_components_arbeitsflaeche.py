# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Ergänzungen der gemeinsamen Bausteine für Arbeitsflächen (Issue #951).

``dicht`` setzt die Maße einer Arbeitsplattform (Felder 36 px, Schrift 14 px), ``modell`` ein Alpine-Modell am
Eingabefeld selbst (weitere Attribute landen am Rahmen), ``maxlength`` die Höchstlänge, ``zeile`` die Beschriftung
neben das Auswahlfeld; die Checkbox kennt ``value``, ``modell`` und ``disabled``, das Textfeld ``id``. Der Reiter
zeigt eine Zahl ohne Pille, ``c-form.datei`` ist ein Dateifeld mit Ablagefläche. Ohne diese Angaben bleibt das Markup
Zeichen für Zeichen wie bisher – andere Seiten (Anmeldung, Session, Insight) ändern sich nicht.
"""

from __future__ import annotations

import re

from django.template import engines
from django_cotton.compiler_regex import CottonCompiler

#: Klassen der bisherigen Felder (vor #951) – ohne neue Angaben müssen sie unverändert bleiben
BISHER_FELD = (
    "w-full px-4 py-3 rounded-lg border bg-white dark:bg-gray-700 text-gray-900 dark:text-white placeholder-gray-400 "
    "transition-colors focus:ring-2 focus:ring-primary-500 focus:border-primary-500 border-gray-300 dark:border-gray-600"
)
BISHER_AUSWAHL = (
    "w-full px-4 py-3 rounded-lg border bg-white dark:bg-gray-700 text-gray-900 dark:text-white transition-colors "
    "focus:ring-2 focus:ring-primary-500 focus:border-primary-500 border-gray-300 dark:border-gray-600"
)
BISHER_LABEL = "block text-sm font-medium text-gray-700 dark:text-gray-300 mb-1"
BISHER_HILFE = "mt-1 text-xs text-gray-500 dark:text-gray-400"


def render(source: str, **context: object) -> str:
    return engines["django"].from_string(CottonCompiler().process(source)).render(context)


def _tag(html: str, name: str) -> str:
    treffer = re.search(rf"<{name}\b[^>]*>", html)
    assert treffer, html
    return treffer.group(0)


def _klasse(tag: str) -> str:
    treffer = re.search(r'class="([^"]*)"', tag)
    assert treffer, tag
    return " ".join(treffer.group(1).split())


def _attribute(tag: str) -> set[str]:
    """Attributnamen eines Tags (ohne Werte), um ungewollte neue Attribute zu finden."""
    ohne_werte = re.sub(r'="[^"]*"', "=", tag)
    return set(re.findall(r"\s([@:\w.-]+)(?==|\s|>)", ohne_werte))


class TestFeld:
    def test_ohne_ergaenzung_wie_bisher(self) -> None:
        html = render('<c-form.field name="titel" label="Titel" help="Kurz" />')
        feld = _tag(html, "input")
        assert _klasse(feld) == BISHER_FELD
        assert _attribute(feld) == {"type", "name", "id", "value", "class", "aria-describedby"}
        assert _klasse(_tag(html, "label")) == BISHER_LABEL
        assert _klasse(re.findall(r"<p\b[^>]*>", html)[-1]) == BISHER_HILFE

    def test_fehler_ohne_ergaenzung_wie_bisher(self) -> None:
        class Feld:
            name = "email"
            id_for_label = "id_email"
            value = ""
            errors = ["Pflichtfeld"]

        klasse = _klasse(_tag(render('<c-form.field :field="f" label="E-Mail" />', f=Feld()), "input"))
        assert klasse.endswith("border-red-400 dark:border-red-600")

    def test_dicht_modell_und_hoechstlaenge_am_feld(self) -> None:
        html = render(
            '<c-form.field name="title" id="title" label="Titel" modell="title" maxlength="500" dicht required '
            '@input="geaendert = true" />'
        )
        feld = _tag(html, "input")
        assert 'x-model="title"' in feld and 'maxlength="500"' in feld and "required" in feld
        assert "h-9" in feld and "text-sm" in feld and "bg-band-hell" in feld and "px-4 py-3" not in feld
        # Weitere Attribute gehen an den Rahmen; Ereignisse des Felds steigen dorthin auf
        assert '@input="geaendert = true"' in _tag(html, "div")

    def test_wert_wird_genau_einmal_maskiert(self) -> None:
        html = render('<c-form.field name="t" :value="v" dicht />', v='A & B "<x>"')
        assert 'value="A &amp; B &quot;&lt;x&gt;&quot;"' in html

    def test_inputmode_am_feld(self) -> None:
        """``inputmode`` (Issue #944) steht am Eingabefeld selbst; ohne Angabe bleibt das Markup Zeichen für Zeichen."""
        for dicht in ("", " dicht"):
            mit = render(f'<c-form.field name="amount" label="Betrag" value="3,50" inputmode="decimal"{dicht} />')
            ohne = render(f'<c-form.field name="amount" label="Betrag" value="3,50"{dicht} />')
            assert 'inputmode="decimal"' in _tag(mit, "input") and "inputmode" not in _tag(mit, "div")
            assert "inputmode" not in ohne
            assert mit.replace(' inputmode="decimal"', "") == ohne


class TestAuswahl:
    def test_ohne_ergaenzung_wie_bisher(self) -> None:
        html = render('<c-form.select name="sort" label="Sortierung"><option>A</option></c-form.select>')
        auswahl = _tag(html, "select")
        assert _klasse(auswahl) == BISHER_AUSWAHL
        assert _attribute(auswahl) == {"name", "id", "class"}
        assert _klasse(_tag(html, "label")) == BISHER_LABEL
        assert _klasse(_tag(html, "div")) == ""

    def test_zeile_setzt_die_beschriftung_neben_das_feld(self) -> None:
        html = render(
            '<c-form.select name="status" id="filter-status" label="Status" dicht zeile @change="x()">'
            '<option value="">Alle</option></c-form.select>'
        )
        rahmen = _tag(html, "div")
        assert "flex items-center" in rahmen and '@change="x()"' in rahmen
        assert "w-40" in _tag(html, "select") and 'id="filter-status"' in _tag(html, "select")
        assert "block" not in _tag(html, "label")

    def test_modell_am_auswahlfeld(self) -> None:
        html = render(
            '<c-form.select name="art" label="Art" modell="documentType" dicht><option>A</option></c-form.select>'
        )
        auswahl = _tag(html, "select")
        assert 'x-model="documentType"' in auswahl and "h-9" in auswahl and "w-full" in auswahl


class TestTextfeld:
    def test_id_modell_und_hoechstlaenge(self) -> None:
        html = render(
            '<c-form.textarea name="message" id="message" label="Anschreiben" rows="5" maxlength="5000" '
            'modell="text" :value="v" dicht />',
            v="Zeile 1 & 2",
        )
        feld = _tag(html, "textarea")
        assert 'id="message"' in feld and 'maxlength="5000"' in feld and 'x-model="text"' in feld
        assert "text-sm" in feld and "px-4 py-3" not in feld
        assert 'for="message"' in html and ">Zeile 1 &amp; 2</textarea>" in html
        # Die ID gehört dem Feld, nicht dem Rahmen
        assert 'id="message"' not in _tag(html, "div")

    def test_ohne_ergaenzung_wie_bisher(self) -> None:
        html = render('<c-form.textarea name="notiz" label="Notiz" />')
        feld = _tag(html, "textarea")
        assert 'name="notiz" id="id_notiz" rows="4"' in feld
        assert _klasse(feld) == BISHER_FELD
        assert _attribute(feld) == {"name", "id", "rows", "class"}


class TestCheckbox:
    def test_wert_modell_und_gesperrt(self) -> None:
        html = render(
            '<c-form.checkbox name="contacts" id="kontakt-1" value="7" modell="auswahl" disabled="1" dicht>'
            "Ratsbüro</c-form.checkbox>"
        )
        feld = _tag(html, "input")
        assert 'value="7"' in feld and 'x-model="auswahl"' in feld and "disabled" in feld
        assert "items-start" in _tag(html, "label") and "Ratsbüro" in html

    def test_leeres_disabled_sperrt_nicht(self) -> None:
        feld = _tag(render('<c-form.checkbox name="confirm" disabled="" dicht />'), "input")
        assert "disabled" not in feld and "value=" not in feld

    def test_ohne_ergaenzung_wie_bisher(self) -> None:
        html = render('<c-form.checkbox name="remember_me" label="Angemeldet bleiben" checked />')
        feld = _tag(html, "input")
        assert _attribute(feld) == {"type", "name", "id", "checked", "class"}
        assert _klasse(feld) == (
            "w-4 h-4 rounded-sm border-gray-300 dark:border-gray-600 text-primary-600 focus:ring-primary-500 dark:bg-gray-700"
        )
        assert _klasse(_tag(html, "label")) == "inline-flex items-center gap-2 cursor-pointer min-h-[24px]"
        assert _klasse(_tag(html, "span")) == "text-sm text-gray-600 dark:text-gray-400"


class TestTabellenkopf:
    def test_dicht_ohne_versalien(self) -> None:
        zelle = _tag(render("<c-ui.th dicht>Status</c-ui.th>"), "th")
        assert "text-[0.8125rem]" in zelle and "uppercase" not in zelle and "px-3 py-2" in zelle

    def test_ohne_ergaenzung_wie_bisher(self) -> None:
        assert _klasse(_tag(render("<c-ui.th>Titel</c-ui.th>"), "th")) == (
            "px-4 py-3 text-xs font-semibold uppercase tracking-wider text-gray-500 dark:text-gray-400 text-left"
        )


class TestReiter:
    def test_zahl_gedimmt_mit_text_fuer_bildschirmleser(self) -> None:
        html = render(
            '<c-rahmen.reiter label="Vorlagen"><c-rahmen.reiter-link href="/z/" aktiv :zahl="n" zahl_text="offen">'
            "Zu prüfen</c-rahmen.reiter-link></c-rahmen.reiter>",
            n=3,
        )
        link = re.search(r"<a\b.*?</a>", html, re.S)
        assert link
        text = re.sub(r"<[^>]+>", "", link.group(0))
        assert " ".join(text.split()) == "Zu prüfen, 3 offen"
        assert "tabular-nums" in link.group(0) and "rounded-full" not in link.group(0)
        assert 'aria-current="page"' in link.group(0)

    def test_null_und_leer_zeigen_keine_zahl(self) -> None:
        for quelle in (':zahl="n"', 'zahl="0"', ""):
            html = render(f'<c-rahmen.reiter-link href="/a/" {quelle}>Alle</c-rahmen.reiter-link>', n=0)
            assert "tabular-nums" not in html

    def test_ohne_zahl_wie_bisher(self) -> None:
        html = render('<c-rahmen.reiter-link href="/a/">Alle</c-rahmen.reiter-link>')
        assert re.search(r">Alle</a>", html)


class TestDateifeld:
    def test_allein_mit_beschriftung_hinweis_und_eigener_anzeige(self) -> None:
        html = render(
            '<c-form.datei name="datei" label="Unterlagen (PDF)" accept=".pdf,application/pdf" '
            'hinweis="Bis 20 MB" required />'
        )
        feld = _tag(html, "input")
        assert 'type="file"' in feld and 'name="datei"' in feld and 'id="id_datei"' in feld
        assert 'accept=".pdf,application/pdf"' in feld and "required" in feld and "multiple" not in feld
        assert 'aria-describedby="id_datei-hinweis"' in feld and 'id="id_datei-hinweis"' in html
        assert 'for="id_datei"' in html and "Datei wählen" in html and "oder hierher ziehen" in html
        # Ohne Komponente der Seite: eigener Zustand für Ziehen und die gewählten Namen
        assert 'x-data="{ ziehen: false, namen: [] }"' in html and "Gewählt:" in html
        assert "x-ref" not in feld

    def test_gesteuert_von_einer_komponente(self) -> None:
        html = render(
            '<c-form.datei name="import_files" id="import_files" accept=".pdf,.docx" multiple ref="fileInput" '
            'ziehen="isDragging" labelledby="dateien-titel" @drop.prevent="handleDrop($event)" '
            '@change="handleFileSelect($event)"><ul id="liste"></ul></c-form.datei>'
        )
        feld = _tag(html, "input")
        assert 'x-ref="fileInput"' in feld and "multiple" in feld and 'aria-labelledby="dateien-titel"' in feld
        assert "Dateien wählen" in html and "x-data" not in html and "Gewählt:" not in html
        assert ':class="(isDragging) ?' in html
        rahmen = _tag(html, "div")
        assert '@drop.prevent="handleDrop($event)"' in rahmen and '@change="handleFileSelect($event)"' in rahmen
        assert '<ul id="liste"></ul>' in html

    def test_fehler_am_feld(self) -> None:
        html = render('<c-form.datei name="datei" label="Datei" hinweis="PDF" fehler="Bitte eine PDF-Datei wählen." />')
        feld = _tag(html, "input")
        assert 'aria-invalid="true"' in feld
        assert 'aria-describedby="id_datei-fehler id_datei-hinweis"' in feld
        assert "Bitte eine PDF-Datei wählen." in html


BISHER_TEXTKNOPF = (
    "text-xs font-medium flex items-center gap-1 text-primary-600 hover:text-primary-700 "
    "dark:text-primary-300 dark:hover:text-primary-200"
)


class TestTextknopf:
    def test_ohne_dicht_wie_bisher(self) -> None:
        html = render('<c-ui.text-button icon="plus" title="Neu">Eintrag</c-ui.text-button>')
        knopf = _tag(html, "button")
        assert _klasse(knopf) == BISHER_TEXTKNOPF
        assert _attribute(knopf) == {"type", "class", "title"}
        assert 'class="w-3 h-3"' in html

    def test_dicht_im_aussehen_eines_textlinks(self) -> None:
        """``dicht`` (Issue #944): 14 px, Kennfarbe 700 bzw. Rot 700, 32 px Zielfläche, inline im Fließtext."""
        for variante, farbe in (
            ("", "text-primary-700"),
            (' variant="danger"', "text-red-700"),
            (' variant="muted"', "text-gray-700"),
        ):
            klasse = _klasse(
                _tag(render(f'<c-ui.text-button dicht type="submit"{variante}>Ok</c-ui.text-button>'), "button")
            )
            assert {"inline-flex", "min-h-8", "text-sm", "hover:underline", farbe} <= set(klasse.split()), klasse
            assert "text-xs" not in klasse and "flex" not in klasse.split()
        html = render(
            '<c-ui.text-button dicht icon="plus" @click="offen = !offen" ::aria-expanded="offen.toString()">'
            "Bearbeiten</c-ui.text-button>"
        )
        knopf = _tag(html, "button")
        assert '@click="offen = !offen"' in knopf and ':aria-expanded="offen.toString()"' in knopf
        assert 'type="button"' in knopf and 'class="w-4 h-4"' in html


def test_hinweis_unter_einem_feld() -> None:
    """c-form.hinweis: 13 px gedimmt wie die Hilfe von c-form.field dicht; Einzug unter Checkboxen, Attribute am Absatz."""
    html = render('<c-form.hinweis id="tage-hilfe">Wie weit zurück</c-form.hinweis>')
    tag = _tag(html, "p")
    assert _klasse(tag) == "mt-1 text-[0.8125rem] text-gray-600 dark:text-gray-400"
    assert 'id="tage-hilfe"' in tag
    assert "Wie weit zurück</p>" in html
    eingerueckt = _tag(render('<c-form.hinweis einzug class="break-all" x-show="offen">Link</c-form.hinweis>'), "p")
    assert _klasse(eingerueckt) == "ml-6 mt-0.5 text-[0.8125rem] text-gray-600 dark:text-gray-400 break-all"
    assert 'x-show="offen"' in eingerueckt
    assert _klasse(_tag(render("<c-form.hinweis neben>Satz</c-form.hinweis>"), "p")).startswith("text-[0.8125rem]")


#: Ausgabe von c-ui.text-button ohne ``dicht``, Zeichen für Zeichen wie vor #944/#951 (dunkle Linkfarbe seit #1967)
BISHER_TEXT_BUTTON = {
    '<c-ui.text-button @click="offen = !offen">Mehr</c-ui.text-button>': (
        '\n\n\n<button type="button"\n    class="text-xs font-medium flex items-center gap-1 text-primary-600 '
        'hover:text-primary-700 dark:text-primary-300 dark:hover:text-primary-200 "'
        '\n    @click="offen = !offen">\n    \n    Mehr\n</button>\n'
    ),
    '<c-ui.text-button type="submit" variant="danger" icon="trash-2">Entfernen</c-ui.text-button>': (
        '\n\n\n<button type="submit"\n    class="text-xs font-medium flex items-center gap-1 text-red-500 '
        'hover:text-red-700 "\n    >\n    <i data-lucide="trash-2" class="w-3 h-3" aria-hidden="true"></i>\n'
        "    Entfernen\n</button>\n"
    ),
    '<c-ui.text-button variant="muted" icon="x" class="mt-1" title="Weg" data-x="1">Entfernen</c-ui.text-button>': (
        '\n\n\n<button type="button"\n    class="text-xs font-medium flex items-center gap-1 text-gray-500 '
        'hover:text-primary-600 mt-1"\n    title="Weg" data-x="1">\n    <i data-lucide="x" class="w-3 h-3" '
        'aria-hidden="true"></i>\n    Entfernen\n</button>\n'
    ),
    '<c-ui.text-button variant="primary" icon="plus">Eintrag</c-ui.text-button>': (
        '\n\n\n<button type="button"\n    class="text-xs font-medium flex items-center gap-1 text-primary-600 '
        'hover:text-primary-700 dark:text-primary-300 dark:hover:text-primary-200 "'
        '\n    >\n    <i data-lucide="plus" class="w-3 h-3" aria-hidden="true"></i>\n'
        "    Eintrag\n</button>\n"
    ),
}


def test_text_button_ohne_neue_angaben_unveraendert() -> None:
    """c-ui.text-button ohne ``dicht`` rendert Zeichen für Zeichen wie bisher (Panels in Work und Session)."""
    for quelle, bisher in BISHER_TEXT_BUTTON.items():
        assert render(quelle) == bisher, quelle


def test_beschriftung_eines_felds() -> None:
    """c-form.beschriftung: Label in den Maßen von c-form.field dicht, Stern bei ``pflicht``, als p oder legend ohne for."""
    html = render('<c-form.beschriftung feld="slug" pflicht>Kurzname</c-form.beschriftung>')
    tag = _tag(html, "label")
    assert 'for="slug"' in tag
    assert _klasse(tag) == "block mb-1 text-sm font-medium text-gray-800 dark:text-gray-200"
    assert '<span class="text-red-500" aria-hidden="true">*</span></label>' in html
    assert _klasse(_tag(render('<c-form.beschriftung als="legend">Art</c-form.beschriftung>'), "legend")) == (
        "text-sm font-medium text-gray-800 dark:text-gray-200"
    )
    assert "<label" not in render('<c-form.beschriftung als="p">Vorschau</c-form.beschriftung>')


class TestFelderInZeilen:
    """Felder in Tabellenzeilen, Listen und Leisten (Ratchet #951 auf 0): Beschriftung nur für Bildschirmleser."""

    def test_feld_mit_versteckter_beschriftung_und_angaben_am_eingabefeld(self) -> None:
        html = render(
            '<c-form.field name="token" id="tok" label="Token" label_versteckt minlength="64" maxlength="64" '
            'pattern="[a-f0-9]*" spellcheck="false" mono dicht required title="Hinweis" />'
        )
        assert _klasse(_tag(html, "label")) == "sr-only"
        feld = _tag(html, "input")
        for angabe in ('minlength="64"', 'maxlength="64"', 'pattern="[a-f0-9]*"', 'spellcheck="false"', "required"):
            assert angabe in feld, angabe
        assert "font-mono" in _klasse(feld) and "h-9" in _klasse(feld)
        # Weitere Attribute bleiben an der umgebenden Fläche
        assert 'title="Hinweis"' in _tag(html, "div") and "title=" not in feld

    def test_zahlenfeld_mit_gleich_breiten_ziffern(self) -> None:
        feld = _tag(render('<c-form.field name="n" type="number" label="Zahl" dicht />'), "input")
        assert "tabular-nums" in _klasse(feld)
        assert "tabular-nums" not in render('<c-form.field name="n" type="number" label="Zahl" />')

    def test_kuerzel_fuer_url(self) -> None:
        """Namensfeld füllt das Kürzelfeld (frontend/js/form-behaviors.ts liest die Angaben am Eingabefeld)."""
        name = _tag(render('<c-form.field name="name" id="name" label="Name" kuerzel_fuer="slug" dicht />'), "input")
        assert 'data-slug-target="slug"' in name
        kuerzel = _tag(render('<c-form.field name="slug" id="slug" label="Kurzname" kuerzel dicht />'), "input")
        assert "data-slug-field" in kuerzel

    def test_ohne_namen_nur_alpine_modell(self) -> None:
        html = render('<c-form.field id="tag" label="Neuer Tag" label_versteckt modell="newTag" dicht />')
        feld = _tag(html, "input")
        assert "name=" not in feld and 'x-model="newTag"' in feld and 'id="tag"' in feld

    def test_auswahl_mit_versteckter_beschriftung_ohne_namen(self) -> None:
        html = render(
            '<c-form.select id="ziel" label="Ziel" label_versteckt modell="ziel" help="Höchstens vier Ebenen." dicht>'
            '<option value="">Oben</option></c-form.select>'
        )
        assert _klasse(_tag(html, "label")) == "sr-only"
        auswahl = _tag(html, "select")
        assert "name=" not in auswahl and 'aria-describedby="ziel-help"' in auswahl and 'x-model="ziel"' in auswahl

    def test_suchfeld_mit_modell(self) -> None:
        feld = _tag(render('<c-form.suche id="s" modell="q" label="Suchen" />'), "input")
        # Nur im Browser filtern: ohne Namen, ein umgebendes Formular sendet den Wert nicht mit
        assert 'x-model="q"' in feld and "name=" not in feld
        ohne = _tag(render('<c-form.suche id="s" label="Suchen" />'), "input")
        assert "x-model" not in ohne and 'name="q"' in ohne


class TestNeueBausteine:
    def test_farbwahl(self) -> None:
        """c-form.farbe ersetzt zwei Nachbauten: colorPicker, Hex-Feld als Ziel der Beschriftung, Wert ohne Skript."""
        html = render(
            '<c-form.farbe name="primary_color" id="org-farbe" label="Primärfarbe" farbe="#123456" vorgabe="#6366f1" '
            'hilfe="Kennfarbe" />'
        )
        assert 'x-data="colorPicker" data-color="#123456" data-fallback-color="#6366f1"' in html
        assert 'for="org-farbe"' in _tag(html, "label")
        hex_feld = re.search(r'<input type="text" id="org-farbe"[^>]*>', html)
        assert hex_feld and 'aria-describedby="org-farbe-hilfe"' in hex_feld.group(0)
        assert 'placeholder="6366f1"' in hex_feld.group(0)
        assert '<input type="hidden" name="primary_color" value="#123456" :value="color">' in html
        assert 'aria-label="Primärfarbe wählen"' in html
        # Standard: Name color, Beschriftung Farbe, Vorgabe grau
        einfach = render('<c-form.farbe id="f" farbe="#6b7280" />')
        assert 'name="color"' in einfach and ">Farbe</label>" in einfach and 'placeholder="6b7280"' in einfach

    def test_kopierfeld(self) -> None:
        html = render('<c-form.kopierfeld id="url" label="Adresse" wert="https://a.example/?x=1&y=2" class="mt-2" />')
        feld = _tag(html, "input")
        assert "readonly" in feld and 'data-action="select"' in feld and 'id="url"' in feld
        assert 'value="https://a.example/?x=1&amp;y=2"' in feld
        assert "font-mono" in _klasse(feld) and "bg-band-grau" in _klasse(feld)
        assert _tag(html, "div") == '<div class="mt-2" >'
        versteckt = render('<c-form.kopierfeld id="pw" label="Passwort" label_versteckt wert="geheim" />')
        assert _klasse(_tag(versteckt, "label")) == "sr-only"

    def test_einmalcode(self) -> None:
        feld = _tag(render('<c-form.code id="code" label="Code aus der App" />'), "input")
        for angabe in (
            'name="code"',
            "required",
            'pattern="[0-9]{6}"',
            'maxlength="6"',
            'inputmode="numeric"',
            'autocomplete="one-time-code"',
        ):
            assert angabe in feld, angabe

    def test_menue_und_papier(self) -> None:
        menue = _tag(
            render('<c-rahmen.menue id="m" x-show="offen" x-cloak role="menu" class="w-56">Eintrag</c-rahmen.menue>'),
            "div",
        )
        assert 'x-show="offen"' in menue and 'role="menu"' in menue and 'id="m"' in menue
        assert "fixed z-50" in menue and "bg-popover" in menue and "w-56" in menue
        papier = _tag(render('<c-rahmen.papier id="vorschau" aria-live="polite">…</c-rahmen.papier>'), "div")
        # Druckvorschau: auch im dunklen Erscheinungsbild weiß mit dunkler Schrift
        assert "bg-white" in papier and "text-gray-900" in papier and "dark:bg" not in papier
        assert 'aria-live="polite"' in papier
