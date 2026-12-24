# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Tests der Komponentenbibliothek (django-cotton, ``templates/cotton/``).

Prüft das erzeugte Markup der Basiskomponenten, rendert die UI-Kit-Vorschau
und die auf Komponenten umgestellten Konto-Seiten (Pilot, Issue #167).
"""

from __future__ import annotations

import re
import uuid
from types import SimpleNamespace
from typing import Any

import pytest
from django.template import engines
from django.template.loader import render_to_string
from django.test import Client
from django.urls import reverse
from django_cotton.compiler_regex import CottonCompiler

from apps.common.views_dev import UiKitDemoForm, build_demo_form, ui_kit_context


def render(source: str, **context: object) -> str:
    """Rendert einen Template-String inklusive Cotton-Kompilierung (wie der Loader)."""
    compiled = CottonCompiler().process(source)
    return engines["django"].from_string(compiled).render(context)


class TestButton:
    def test_default_is_primary_button(self) -> None:
        html = render("<c-ui.button>Speichern</c-ui.button>")
        assert '<button type="button"' in html
        assert "bg-primary text-primary-foreground" in html
        assert "Speichern" in html

    def test_submit_variant_size_and_full_width(self) -> None:
        html = render('<c-ui.button type="submit" variant="danger" size="lg" full>Löschen</c-ui.button>')
        assert 'type="submit"' in html
        assert "bg-red-600" in html
        assert "min-h-10" in html
        assert "w-full" in html

    def test_href_renders_link_with_icon(self) -> None:
        html = render('<c-ui.button href="/x/" icon="plus">Neu</c-ui.button>')
        assert html.strip().startswith('<a href="/x/"')
        assert html.strip().endswith("</a>")
        assert 'data-lucide="plus"' in html
        assert 'aria-hidden="true"' in html

    def test_extra_attributes_are_passed_through(self) -> None:
        html = render('<c-ui.button hx-post="/save/" disabled>Ok</c-ui.button>')
        assert 'hx-post="/save/"' in html
        assert "disabled" in html


class TestFormField:
    def test_bound_field_with_error_is_marked_accessible(self) -> None:
        form = build_demo_form()
        html = render('<c-form.field :field="form.email" label="E-Mail" type="email" required />', form=form)
        assert '<label for="id_email"' in html
        assert 'name="email"' in html
        assert 'id="id_email"' in html
        assert 'value="keine-adresse"' in html
        assert 'aria-invalid="true"' in html
        assert 'aria-describedby="id_email-error"' in html
        assert 'id="id_email-error"' in html
        assert "border-red-400" in html

    def test_unbound_field_uses_help_text(self) -> None:
        form = UiKitDemoForm()
        html = render('<c-form.field :field="form.email" label="E-Mail" help="Hilfe" />', form=form)
        assert 'aria-describedby="id_email-help"' in html
        assert 'id="id_email-help"' in html
        assert "aria-invalid" not in html
        assert 'value=""' in html

    def test_free_field_without_django_form(self) -> None:
        html = render('<c-form.field name="suche" label="Suche" value="abc" />')
        assert 'name="suche"' in html
        assert 'id="id_suche"' in html
        assert 'for="id_suche"' in html
        assert 'value="abc"' in html

    def test_password_field_has_toggle(self) -> None:
        form = UiKitDemoForm()
        html = render('<c-form.password :field="form.password" label="Passwort" />', form=form)
        assert 'name="password"' in html
        assert 'type="password"' in html
        assert 'aria-label="Passwort anzeigen"' in html
        assert 'autocomplete="current-password"' in html

    def test_checkbox_and_form_errors(self) -> None:
        form = build_demo_form()
        html = render(
            '<c-form.checkbox name="remember_me" label="Bleiben" checked /><c-form.errors :form="form" />',
            form=form,
        )
        assert 'type="checkbox" name="remember_me" id="id_remember_me" checked' in html
        assert 'role="alert"' in html
        assert "formularweiten Fehler" in html

    def test_select_from_bound_field_marks_current_choice(self) -> None:
        form = build_demo_form()
        html = render('<c-form.select :field="form.role" label="Rolle" placeholder="Bitte wählen" />', form=form)
        assert '<select name="role" id="id_role"' in html
        assert '<option value="">Bitte wählen</option>' in html
        assert '<option value="chair" selected>Fraktionsvorsitz</option>' in html
        assert '<option value="member">Fraktionsmitglied</option>' in html

    def test_select_with_slot_options(self) -> None:
        html = render('<c-form.select name="sort" label="Sortierung"><option value="d">Datum</option></c-form.select>')
        assert 'name="sort" id="id_sort"' in html
        assert '<option value="d">Datum</option>' in html

    def test_textarea_bound_and_free(self) -> None:
        form = build_demo_form()
        html = render('<c-form.textarea :field="form.message" label="Nachricht" rows="3" />', form=form)
        assert '<textarea name="message" id="id_message" rows="3"' in html
        assert ">Beispieltext</textarea>" in html
        free = render('<c-form.textarea name="notiz" value="abc" />')
        assert 'name="notiz" id="id_notiz" rows="4"' in free
        assert ">abc</textarea>" in free

    def test_errors_component_is_silent_without_errors(self) -> None:
        html = render('<c-form.errors :form="form" />', form=UiKitDemoForm())
        assert html.strip() == ""

    def test_explicit_id_for_repeated_names(self) -> None:
        # Derselbe Name mehrfach auf einer Seite (z. B. je Sitzungsreihe): eigene ID, Label bleibt zugeordnet
        html = render(
            '<c-form.checkbox name="aktiv" id="aktiv_1" label="Aktiv" />'
            '<c-form.select name="tag" id="tag_1" label="Tag"><option value="0">Montag</option></c-form.select>'
            '<c-form.field name="zeit" id="zeit_1" type="time" label="Zeit" />'
        )
        for name, fid in (("aktiv", "aktiv_1"), ("tag", "tag_1"), ("zeit", "zeit_1")):
            assert f'name="{name}" id="{fid}"' in html
            assert f'for="{fid}"' in html
            assert f'id="id_{name}"' not in html
        # Ohne Angabe bleibt die ID aus dem Namen
        assert 'name="aktiv" id="id_aktiv"' in render('<c-form.checkbox name="aktiv" label="Aktiv" />')


class TestOtherComponents:
    def test_alert_roles(self) -> None:
        assert 'role="status"' in render("<c-ui.alert>Hi</c-ui.alert>")
        assert 'role="alert"' in render('<c-ui.alert variant="error">Hi</c-ui.alert>')

    def test_card_slots(self) -> None:
        html = render(
            '<c-ui.card title="Titel" subtitle="Unter"><c-slot name="actions">A</c-slot>Inhalt'
            '<c-slot name="footer">F</c-slot></c-ui.card>'
        )
        assert "<header" in html
        assert "Titel" in html
        assert "Unter" in html
        assert "<footer" in html
        assert "Inhalt" in html

    def test_card_without_title_has_no_header(self) -> None:
        html = render("<c-ui.card>Inhalt</c-ui.card>")
        assert "<header" not in html
        assert "<footer" not in html

    def test_badge_color(self) -> None:
        assert "bg-green-100" in render('<c-ui.badge color="green">Ok</c-ui.badge>')

    def test_modal_uses_native_dialog(self) -> None:
        html = render('<c-ui.modal id="m" title="T">Body</c-ui.modal>')
        assert '<dialog id="m" aria-labelledby="m-title"' in html
        assert 'id="m-title"' in html
        assert 'aria-label="Schließen"' in html

    def test_icon_accessibility(self) -> None:
        assert 'aria-hidden="true"' in render('<c-ui.icon name="check" />')
        html = render('<c-ui.icon name="check" label="Erledigt" />')
        assert 'role="img" aria-label="Erledigt"' in html
        assert "aria-hidden" not in html

    def test_tabs_are_wai_aria_conform(self) -> None:
        html = render(
            '<c-ui.tabs default="a" label="Test"><c-slot name="list"><c-ui.tab name="a">A</c-ui.tab>'
            '<c-ui.tab name="b">B</c-ui.tab></c-slot><c-ui.tab-panel name="a">PA</c-ui.tab-panel>'
            '<c-ui.tab-panel name="b">PB</c-ui.tab-panel></c-ui.tabs>'
        )
        assert 'role="tablist" aria-label="Test"' in html
        assert 'role="tab" id="tab-a" aria-controls="panel-a"' in html
        assert 'role="tabpanel" id="panel-b" aria-labelledby="tab-b"' in html
        assert "x-data=\"{ tab: 'a' }\"" in html
        assert "@keydown.right.prevent" in html

    def test_empty_state_and_th(self) -> None:
        assert "<h3" in render('<c-ui.empty-state title="Leer">x</c-ui.empty-state>')
        assert 'scope="col"' in render("<c-ui.th>Spalte</c-ui.th>")

    def test_th_plain_ohne_versalien(self) -> None:
        """Spaltenköpfe stehen überall in normaler Schreibung (Issue #851, seit #1967 auch in Session)."""
        for quelle in ("<c-ui.th>Spalte</c-ui.th>", "<c-ui.th plain>Spalte</c-ui.th>"):
            assert "uppercase" not in render(quelle) and "tracking-wider" not in render(quelle)
        html = render('<c-ui.th plain class="max-sm:hidden">Spalte</c-ui.th>')
        assert 'scope="col"' in html and "max-sm:hidden" in html


class TestRahmen:
    """Gemeinsame Bausteine der Navigation von Insight und Work (Issue #852)."""

    def test_nav_link_aktiv_ueber_bereich_oder_schalter(self) -> None:
        aktiv = render(
            '<c-rahmen.nav-link href="/a/" icon="map" area="karte" aktuell="karte">Karte</c-rahmen.nav-link>'
        )
        assert 'aria-current="page"' in aktiv and "bg-sidebar-accent" in aktiv
        inaktiv = render('<c-rahmen.nav-link href="/a/" icon="map" area="karte" aktuell="">Karte</c-rahmen.nav-link>')
        assert "aria-current" not in inaktiv
        dicht = render('<c-rahmen.nav-link href="/a/" icon="map" :aktiv="an" dicht>Karte</c-rahmen.nav-link>', an=True)
        assert 'aria-current="page"' in dicht and "h-8" in dicht and "rahmen-label" in dicht

    def test_insight_nutzt_die_gemeinsamen_bausteine(self) -> None:
        html = render(
            '<c-insight.nav-link href="/k/" icon="map" area="karte">Karte</c-insight.nav-link>', insight_area="karte"
        )
        assert 'aria-current="page"' in html and "rahmen-eintrag" in html
        # Beschriftung wie vor #852: die Navigationstests von Insight lesen sie über genau diese Klassen
        assert '<span class="flex-1 min-w-0 truncate">Karte</span>' in html and "rahmen-label" not in html
        tab = render('<c-insight.tab href="/k/" icon="map" area="karte">Karte</c-insight.tab>', insight_area="karte")
        assert 'aria-current="page"' in tab and "text-primary-700" in tab, "aktiver Punkt in der Kennfarbe"
        blatt = render(
            '<c-insight.blatt-link href="/k/" icon="map" area="karte">Karte</c-insight.blatt-link>', insight_area="x"
        )
        assert "aria-current" not in blatt


class _Ziele:
    """Ziele der gemeinsamen Listen wie in Work (insight_core.ris_links): eigene Adressen statt Insight."""

    def url(self, art: str, kennung: object) -> str:
        return f"/ziel/{art}/{kennung}/"


def _sitzung(**felder: Any) -> SimpleNamespace:
    werte: dict[str, Any] = {
        "id": uuid.uuid4(),
        "get_display_name": "Rat",
        "cancelled": False,
        "start": None,
        "location_name": "",
        "anzahl_tops": 0,
    }
    return SimpleNamespace(**(werte | felder))


@pytest.mark.django_db
class TestGemeinsameBausteine:
    """Listen, Seitenwahl, Kopfband und Band teilen sich Insight und Work (Issue #853)."""

    def test_liste_fuehrt_ohne_ziele_nach_insight_und_mit_zielen_dorthin(self) -> None:
        sitzung = _sitzung()
        insight = render('<c-liste.sitzungen :sitzungen="s" />', s=[sitzung])
        assert f'data-href="/insight/termine/{sitzung.id}/"' in insight
        assert "py-3.5" in insight and '<span class="sr-only">Merken</span>' in insight

        work = render(
            '<c-liste.sitzungen :sitzungen="s" :links="ziele" dicht ohne_merken />', s=[sitzung], ziele=_Ziele()
        )
        assert f'data-href="/ziel/sitzung/{sitzung.id}/"' in work and f'href="/ziel/sitzung/{sitzung.id}/"' in work
        assert "/insight/" not in work and "py-3.5" not in work and "py-2" in work
        assert '<span class="sr-only">Öffnen</span>' in work and "bookmarks" not in work

    def test_zusatzspalte_je_zeile(self) -> None:
        html = render(
            '<c-liste.vorgaenge :vorgaenge="v" :links="ziele" dicht ohne_merken '
            'zusatz="work/ris/neu/_person_fraktion.html" zusatz_titel="Für die Fraktion" />',
            v=[SimpleNamespace(id=uuid.uuid4(), name="Radweg", reference="", paper_type="", date=None, konto="x")],
            ziele=_Ziele(),
        )
        # Spalte ab md, darunter unter dem Titel: je Zeile mit ``eintrag``
        assert "Für die Fraktion</th>" in html and html.count("Ihre Organisation") == 2 and "/ziel/vorgang/" in html

    def test_vorgang_mit_vorlage_und_anlagen_unter_dem_titel(self) -> None:
        """Issue #1103: Hauptdokument als Link mit Typ und Größe, Anlagen zum Aufklappen; ohne Zeile nichts."""
        from insight_core.services.vorgang_dokumente import Dokumentzeile

        def datei(name: str, groesse: str) -> SimpleNamespace:
            return SimpleNamespace(
                pk=uuid.uuid4(), name=name, file_name="", mime_type="application/pdf", size=1, size_human=groesse
            )

        haupt, anlage = datei("Vorlage", "240.0 KB"), datei("Anlage 1 Lageplan", "80.0 KB")
        mit = SimpleNamespace(
            id=uuid.uuid4(),
            name="Radweg",
            reference="V/0591/2026",
            paper_type="",
            date=None,
            dokumentzeile=Dokumentzeile(haupt, [anlage]),
        )
        ohne = SimpleNamespace(id=uuid.uuid4(), name="Gehweg", reference="", paper_type="", date=None)
        html = render(
            '<c-liste.vorgaenge :vorgaenge="v" :links="ziele" dicht ohne_merken />', v=[mit, ohne], ziele=_Ziele()
        )

        assert html.count('data-testid="vorgang-dokumente"') == 1 and "text-[0.8125rem]" in html
        assert f'href="/insight/dokumente/{haupt.pk}/preview/" rel="nofollow"' in html
        assert 'Vorlage<span class="sr-only"> V/0591/2026 öffnen,</span>' in html and "PDF, 240.0 KB" in html
        assert '1 Anlage<span class="sr-only"> zu V/0591/2026</span>' in html
        assert f'href="/insight/dokumente/{anlage.pk}/preview/"' in html and "Anlage 1 Lageplan" in html
        assert "#dokumente-titel" not in html

    def test_seitenwahl_im_buergerportal_und_dicht(self) -> None:
        from django.core.paginator import Paginator

        seite = Paginator(list(range(60)), 25).get_page(2)
        insight = render('<c-liste.seiten :seite="seite" />', seite=seite)
        assert (
            'aria-label="Vorherige Seite"' in insight
            and "min-w-9 h-9 pointer-coarse:min-w-11" in insight
            and "?page=3" in insight
        )
        dicht = render('<c-liste.seiten :seite="seite" dicht />', seite=seite)
        assert "min-w-8 h-8" in dicht and "min-w-11" not in dicht and 'aria-current="page"' in dicht
        assert render('<c-liste.seiten :seite="seite" />', seite=Paginator([1], 25).get_page(1)).strip() == ""

    def test_kopfband_wie_insight_und_dicht(self) -> None:
        insight = render(
            '<c-insight.kopfband titel="Vorgänge" text="Alle Vorlagen" data-testid="k">Filter</c-insight.kopfband>'
        )
        assert "text-[1.75rem]" in insight and "pt-6 sm:pt-8" in insight and 'data-testid="k"' in insight
        assert '<div class="mt-6">Filter</div>' in insight
        dicht = render(
            '<c-rahmen.kopfband titel="Vorgang" text="Satz" dicht><c-slot name="oben">Zurück</c-slot>'
            '<c-slot name="aktionen"><a href="/v/">Vorbereiten</a></c-slot>Angaben</c-rahmen.kopfband>'
        )
        assert "text-2xl" in dicht and "bg-muted" not in dicht and "text-[1.75rem]" not in dicht
        assert dicht.index("Zurück") < dicht.index("<h1") < dicht.index("Angaben") < dicht.index("Vorbereiten")

    def test_band_wie_insight_und_dicht_mit_titel(self) -> None:
        insight = render('<c-insight.band ton="grau" aria-labelledby="x">Inhalt</c-insight.band>')
        assert "max-w-insight" in insight and "bg-band-grau" in insight and 'aria-labelledby="x"' in insight
        dicht = render('<c-rahmen.band ton="grau" dicht titel="Für die Fraktion" titel_id="f">Inhalt</c-rahmen.band>')
        assert "max-w-insight" not in dicht and "rounded-xl border px-6 py-5" in dicht
        assert 'aria-labelledby="f"' in dicht and '<h2 id="f"' in dicht and "Für die Fraktion" in dicht

    def test_abschnitt_textlink_und_angaben(self) -> None:
        html = render(
            '<c-rahmen.abschnitt titel="Tagesordnung" titel_id="t" zusatz="3 Punkte">'
            '<c-slot name="link"><c-ui.textlink href="/a/">Alle</c-ui.textlink></c-slot>Inhalt</c-rahmen.abschnitt>'
        )
        assert 'aria-labelledby="t"' in html and '<h2 id="t"' in html and "· 3 Punkte" in html and 'href="/a/"' in html
        extern = render('<c-ui.textlink href="https://ris.example/" extern class="text-sm">RIS</c-ui.textlink>')
        assert 'target="_blank" rel="noopener noreferrer"' in extern and "(öffnet in neuem Fenster)" in extern
        assert "text-sm" in extern
        assert "<dl" in render("<c-ui.angaben><dt>Datum</dt><dd>1.1.</dd></c-ui.angaben>")

    def test_textlink_im_satz_ohne_leerzeichen_vor_satzzeichen(self) -> None:
        """Mitten im Satz folgt das Satzzeichen direkt auf den Link, nicht „Anträge .“."""
        satz = render('Beantragen unter <c-ui.textlink href="/a/">Anträge</c-ui.textlink>.')
        assert satz.rstrip().endswith("</a>."), satz[-40:]
        extern = render('Unter <c-ui.textlink href="/b/" extern>/api/</c-ui.textlink>, dann')
        assert "</span></a>, dann" in extern

    def test_satz_im_abschnitt(self) -> None:
        leer = render('<c-rahmen.satz data-testid="leer">Noch keine Vorlagen.</c-rahmen.satz>').strip()
        assert leer.startswith('<p class="mt-3 text-sm') and 'data-testid="leer"' in leer
        assert leer.endswith("Noch keine Vorlagen.</p>")
        assert render("<c-rahmen.satz eng>Erläuterung</c-rahmen.satz>").strip().startswith('<p class="mt-1 text-sm')

    def test_liste_mit_linien(self) -> None:
        """c-rahmen.liste (Issue #944): Linien und Rand kommen aus ``.liste`` (Issue #1967), ``geordnet`` als <ol>."""
        liste = render('<c-rahmen.liste class="mt-2" data-testid="l"><li class="py-2">A</li></c-rahmen.liste>').strip()
        assert liste.startswith("<ul ") and liste.endswith("</ul>") and 'data-testid="l"' in liste
        assert 'class="liste mt-2"' in liste and '<li class="py-2">A</li>' in liste
        geordnet = render("<c-rahmen.liste geordnet><li>1</li></c-rahmen.liste>").strip()
        assert geordnet.startswith("<ol ") and geordnet.endswith("</ol>")

    def test_symbolknopf(self) -> None:
        """c-ui.symbolknopf (Issue #944): 32 px, Tooltip und Name für Bildschirmleser, Link oder Knopf, Ton beim Zeigen."""
        knopf = render(
            '<c-ui.symbolknopf type="submit" icon="trash-2" titel="Löschen" label="Anlage löschen" ton="gefahr" />'
        )
        assert (
            '<button type="submit"' in knopf and 'title="Löschen"' in knopf and 'aria-label="Anlage löschen"' in knopf
        )
        assert "w-8 h-8" in knopf and "hover:text-red-700" in knopf and 'data-lucide="trash-2"' in knopf
        assert 'aria-hidden="true"' in knopf
        link = render('<c-ui.symbolknopf href="/pdf/" icon="file-down" titel="PDF" data-testid="p" />')
        assert '<a href="/pdf/"' in link and 'aria-label="PDF"' in link and 'data-testid="p"' in link
        assert "hover:text-foreground" in link and "<button" not in link
        alpine = render(
            '<c-ui.symbolknopf icon="pencil" titel="Bearbeiten" @click="a = !a" ::aria-expanded="a.toString()" />'
        )
        assert '@click="a = !a"' in alpine and ':aria-expanded="a.toString()"' in alpine


class TestUiKitPreview:
    def test_preview_template_renders_all_components(self) -> None:
        html = render_to_string("dev/ui_kit.html", ui_kit_context())
        assert "UI-Kit" in html
        markers = ("<dialog", "<header", "<footer", 'scope="col"', 'role="alert"', 'aria-invalid="true"')
        for marker in (*markers, "Herunterladen", 'aria-current="step"'):
            assert marker in html, marker
        # Keine unaufgelösten Cotton-Tags im Ergebnis
        assert not re.search(r"<c-[a-z]", html)
        # Vorschaudaten vollständig: keine Links ohne Ziel (z. B. Filterspalte der Suche ab 2xl, #867)
        assert 'href=""' not in html and 'hx-get=""' not in html

    # Die Seite über den Test-Client braucht die Datenbank wie jede andere Seite (Issue #907): Der
    # Kontextprozessor active_body fragt ohne gewählte Kommune ab, ob es gelistete Kommunen gibt, und
    # ReleaseDatabaseConnectionsMiddleware prüft am Ende die offenen Verbindungen des Threads. Ohne
    # Freigabe schluckte der Kontextprozessor den Fehler still; die Middleware dagegen scheiterte,
    # sobald ein früherer Test eine Verbindung offen gelassen hatte (unter SQLite bleibt die
    # Testdatenbank im Speicher immer offen). Die Vorlage selbst rendert der Test oben ohne Datenbank.

    @pytest.mark.django_db
    def test_preview_url_is_hidden_without_debug(self, client: Client, settings: Any) -> None:
        # Vor dem Umschalten auflösen: Lädt erst dieser Test die URL-Konfiguration, fehlt die Route
        url = reverse("dev_ui_kit")
        settings.DEBUG = False
        settings.UI_KIT_PREVIEW = False
        assert client.get(url).status_code == 404

    @pytest.mark.django_db
    def test_preview_url_renders_with_preview_flag(self, client: Client, settings: Any) -> None:
        settings.UI_KIT_PREVIEW = True
        response = client.get(reverse("dev_ui_kit"))
        assert response.status_code == 200
        assert "UI-Kit" in response.content.decode()


@pytest.mark.django_db
class TestAccountsPilot:
    """Die Konto-Seiten nutzen ausschließlich Komponenten (Issue #167)."""

    def test_login_page(self, client: Client) -> None:
        response = client.get(reverse("accounts:login"))
        assert response.status_code == 200
        html = response.content.decode()
        assert 'name="email"' in html
        assert 'name="password"' in html
        assert 'name="remember_me"' in html
        assert 'type="submit"' in html
        assert not re.search(r"<c-[a-z]", html)

    def test_login_error_is_rendered(self, client: Client) -> None:
        response = client.post(reverse("accounts:login"), {"email": "nobody@example.org", "password": "falsch"})
        assert response.status_code == 200
        html = response.content.decode()
        assert 'role="alert"' in html or 'aria-invalid="true"' in html

    def test_password_reset_pages(self, client: Client) -> None:
        assert client.get(reverse("accounts:password_reset")).status_code == 200
        response = client.get(
            reverse("accounts:password_reset_confirm", kwargs={"uidb64": "abc", "token": "ungueltig-token"})
        )
        assert response.status_code == 200
        assert "Link ungültig" in response.content.decode()


class TestKpiTile:
    """Kennzahl-Kachel (c-ui.kpi-tile, Hotspot-Zerlegung #174)."""

    def test_default_tone_and_label(self) -> None:
        html = render('<c-ui.kpi-tile label="Gesamt" value="12" />')
        assert "Gesamt" in html
        assert ">12<" in html
        assert "text-gray-900 dark:text-white" in html
        assert "rounded-xl border" in html

    def test_tone_colors_value_and_passes_attributes(self) -> None:
        html = render('<c-ui.kpi-tile label="Überfällig" value="3" tone="red" class="mb-2" data-test="x" />')
        assert "text-red-600 dark:text-red-400" in html
        assert "mb-2" in html
        assert 'data-test="x"' in html


class TestLinkTile:
    """Verlinkte Kachel (c-ui.link-tile, Einstellungsübersicht Session, Issue #138)."""

    def test_link_icon_tone_title_and_slot(self) -> None:
        html = render(
            '<c-ui.link-tile href="/einstellungen/" icon="video" title="Sitzungsformate & mehr" '
            'tone="bg-sky-100 text-sky-600" data-test="x">Landesprofil</c-ui.link-tile>'
        )
        assert html.strip().startswith('<a href="/einstellungen/"')
        assert 'data-lucide="video"' in html
        assert 'aria-hidden="true"' in html
        assert "bg-sky-100 text-sky-600" in html
        assert "Sitzungsformate &amp; mehr" in html
        assert "Landesprofil" in html
        assert 'data-test="x"' in html


class TestPanelComponents:
    """Alpine-Modal, Panel-Abschnitt und Textbutton (Hotspot-Zerlegung #174, Satz B)."""

    def test_alpine_modal_binds_show_variable_and_sizes(self) -> None:
        html = render(
            '<c-ui.alpine-modal show="showItemModal" size="lg" panel_class="max-h-[90vh]" class="py-8">Body</c-ui.alpine-modal>'
        )
        assert 'x-show="showItemModal"' in html
        assert '@click="showItemModal = false"' in html
        assert "max-w-2xl" in html
        assert "max-h-[90vh]" in html
        assert "py-8" in html
        assert "Body" in html

    def test_alpine_modal_default_size_is_small(self) -> None:
        html = render('<c-ui.alpine-modal show="open">x</c-ui.alpine-modal>')
        assert "max-w-md" in html
        assert "x-cloak" in html
        assert "aria-labelledby" not in html

    def test_alpine_modal_labelledby_am_dialog(self) -> None:
        html = render('<c-ui.alpine-modal show="open" labelledby="t">x</c-ui.alpine-modal>')
        assert 'role="dialog" aria-modal="true" aria-labelledby="t"' in html
        assert html.count("aria-labelledby") == 1

    def test_alpine_modal_fuer_eigene_logik(self) -> None:
        """Bestätigungsdialog (Issue #951): eigener Ausdruck zum Schließen, Ebene, Rolle, Beschreibung, ohne Falle."""
        html = render(
            '<c-ui.alpine-modal show="open" schliessen="dismiss()" ebene="z-60" size="xs" rolle="alertdialog" falle=""'
            ' labelledby="t" describedby="b" data-ueberlagerung>x</c-ui.alpine-modal>'
        )
        assert '@keydown.escape.window="dismiss()"' in html and '@click="dismiss()"' in html
        assert "open = false" not in html and "x-trap" not in html
        assert "fixed inset-0 z-60 overflow-y-auto" in html and "max-w-sm" in html
        # Ohne Fokusfalle auch ohne aria-modal: Tab erreicht die Seite dahinter
        assert 'role="alertdialog" aria-labelledby="t" aria-describedby="b"' in html and "aria-modal" not in html
        assert "data-ueberlagerung" in html
        # Ohne die neuen Angaben wie bisher
        bisher = render('<c-ui.alpine-modal show="open">x</c-ui.alpine-modal>')
        assert "fixed inset-0 z-50 overflow-y-auto" in bisher and 'x-trap.inert.noscroll="open"' in bisher
        assert '@keydown.escape.window="open = false"' in bisher and 'role="dialog"' in bisher

    def test_rahmen_blatt_als_dialog_und_von_unten(self) -> None:
        """Blatt des Rahmens (Issue #951): modaler Dialog mit Titel, Schließen, Fokusfalle; ``unten`` am Handy."""
        html = render(
            '<c-rahmen.blatt show="raumOffen" schliessen="raumSchliessen()" id="raum-dialog" titel="Raum wechseln">'
            "<ul>Räume</ul></c-rahmen.blatt>"
        )
        assert 'class="fixed inset-0 z-70"' in html
        assert '@keydown.escape.window="raumOffen && raumSchliessen()"' in html
        assert '<div id="raum-dialog" role="dialog" aria-modal="true" aria-labelledby="raum-dialog-titel"' in html
        assert 'x-trap.noscroll="raumOffen"' in html and "sm:top-[12vh]" in html
        assert '<h2 id="raum-dialog-titel"' in html and "Raum wechseln</h2>" in html
        assert html.count('@click="raumSchliessen()"') == 2 and "<ul>Räume</ul>" in html
        unten = render(
            '<c-rahmen.blatt art="unten" show="mehrOffen" schliessen="closeMehr()" id="work-mehr" titel="Mehr"'
            ' ebene="z-60" class="lg:hidden print:hidden!">x</c-rahmen.blatt>'
        )
        assert 'class="lg:hidden print:hidden! fixed inset-0 z-60"' in unten
        assert 'x-transition:enter-start="translate-y-full"' in unten and "w-11 h-11" in unten

    def test_panel_section_renders_count_and_action_slot(self) -> None:
        html = render(
            '<c-ui.panel-section title="Aufgaben" :count="n"><c-slot name="action">'
            '<c-ui.text-button icon="plus">Aufgabe</c-ui.text-button></c-slot>Inhalt</c-ui.panel-section>',
            n=3,
        )
        assert "Aufgaben" in html
        assert "(3)" in html
        assert "Inhalt" in html
        assert 'data-lucide="plus"' in html
        # Überschrift in normaler Schreibung statt Versalien (Issue #851)
        assert "uppercase" not in html

    def test_panel_section_hides_zero_count(self) -> None:
        html = render('<c-ui.panel-section title="Anhänge" :count="n">x</c-ui.panel-section>', n=0)
        assert "(0)" not in html

    def test_text_button_variants_and_attributes(self) -> None:
        assert "text-primary-600" in render("<c-ui.text-button>Ok</c-ui.text-button>")
        html = render(
            '<c-ui.text-button variant="danger" type="submit" icon="trash-2" title="Löschen">Entfernen</c-ui.text-button>'
        )
        assert 'type="submit"' in html
        assert "text-red-500" in html
        assert 'title="Löschen"' in html
        assert "text-gray-500" in render('<c-ui.text-button variant="muted">x</c-ui.text-button>')
