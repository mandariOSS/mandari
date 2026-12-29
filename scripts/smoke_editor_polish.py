# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Smoke-Test: Editor-Feinschliff Richtung Word/Google Docs (Etappe 3).

Läuft gegen eine frische SQLite-Instanz mit django.test.Client:
    python scripts/smoke_editor_polish.py

Prüft:
- Editor-Seite 200 + neue Toolbar (Formatvorlagen, S/Highlight, Ausrichtung,
  Einfügen-Gruppe mit Seitenumbruch, Suchen&Ersetzen, Überlauf-Menü)
- Statusleiste (Wörter/Zeichen/Seite/Speicherstatus)
- Suchen&Ersetzen-Panel, Tabellen-Kontextleiste, Link-Dialog/-Popover
- WYSIWYG: Ränder und Schrift des Briefkopfs in den Satz-Daten der Seitenansicht (inkl. Fallback)
- Editor-Bundle enthält die neuen Funktionen
- Manueller Seitenumbruch im PDF-Export (2 Seiten) und DOCX-Export (w:br page)
- Menüs und Panels (Kommentare, Details, Aufgaben, KI, Verlauf, Teilen, Status)
"""

import base64
import io
import json
import os
import re
import secrets
import sys
import tempfile
from pathlib import Path

# --- Umgebung VOR django.setup() konfigurieren -------------------------------
PROJECT_DIR = Path(__file__).resolve().parent.parent / "mandari"
sys.path.insert(0, str(PROJECT_DIR))
sys.path.insert(0, str(Path(__file__).resolve().parent))

_tmp_dir = Path(tempfile.mkdtemp(prefix="mandari_smoke_editor_"))
_db_path = _tmp_dir / "smoke.sqlite3"
os.environ["DJANGO_SETTINGS_MODULE"] = "mandari.settings"
os.environ["DEBUG"] = "true"
os.environ["DATABASE_URL"] = f"sqlite:///{_db_path.as_posix()}"
os.environ["ENCRYPTION_MASTER_KEY"] = base64.b64encode(secrets.token_bytes(32)).decode()
os.environ["ELASTICSEARCH_AUTO_INDEX"] = "False"
os.environ["MANDARI_SYNC_WATCHDOG"] = "0"  # DB-Schreiber-Thread stoert SQLite-Migrationen
os.environ["EMAIL_BACKEND"] = "django.core.mail.backends.locmem.EmailBackend"
os.environ["ALLOWED_HOSTS"] = "testserver,localhost"

# Sync-Watchdog (insight_sync.apps) nicht starten: er greift parallel auf die
# SQLite zu und blockiert die Migrationen ("database is locked"). Die App
# erkennt Management-Commands an sys.argv — entsprechend tarnen.
sys.argv = ["manage.py", "smoke_editor_polish"]

import django  # noqa: E402

django.setup()

from django.conf import settings  # noqa: E402

settings.MEDIA_ROOT = str(_tmp_dir / "media")

from django.test import Client  # noqa: E402
from django.test.utils import setup_test_environment  # noqa: E402

setup_test_environment()
from _smoke_assets import editor_quelltext  # noqa: E402
from _smoke_db import prepare_database  # noqa: E402

prepare_database(PROJECT_DIR)

# Quelltext statt gebautes Modul: Das Ergebnis ist minifiziert, dort sind
# Bezeichner umbenannt (Issue #249).
bundle = editor_quelltext(PROJECT_DIR)

from apps.accounts.models import User  # noqa: E402
from apps.tenants.models import Membership, Organization, Role  # noqa: E402
from apps.work.motions.models import Motion, OrganizationLetterhead  # noqa: E402

PASS = 0
FAIL = 0


def check(name, condition, detail=""):
    global PASS, FAIL
    if condition:
        PASS += 1
        print(f"  OK   {name}")
    else:
        FAIL += 1
        print(f"  FAIL {name} {detail}")


print("=== Setup ===")
org = Organization.objects.create(name="Fraktion A", slug="fraktion-a")
role = Role.objects.filter(organization=org, is_admin=True).first()
if role is None:
    role = Role.objects.create(organization=org, name="Administrator", is_admin=True)
user = User.objects.create_user(email="autor@example.org", password="test1234!")
membership = Membership.objects.create(user=user, organization=org)
membership.roles.add(role)

client = Client()
client.force_login(user)

DOCS = f"/work/{org.slug}/documents"

motion = Motion.objects.create(
    organization=org,
    author=membership,
    title="Editor-Feinschliff",
    responsible=membership,
)
motion.set_content_encrypted("<p>Erster Absatz</p>")
motion.save()

# --- 1. Editor-Seite: neue Toolbar ---------------------------------------------
print("=== 1. Toolbar-Neuordnung ===")
resp = client.get(f"{DOCS}/{motion.id}/")
check("Editor-Seite 200", resp.status_code == 200, f"got {resp.status_code}")
html = resp.content.decode()

check("Absatzformat-Menü", all(f"absatzformat('{art}')" in html for art in ("p", "h1", "h2", "h3")))
check("Durchgestrichen", "befehl('strike')" in html)
check("Hervorheben", "befehl('highlight')" in html)
check(
    "Ausrichtungs-Buttons (4x)",
    all(f"befehl('align', 0, '{v}')" in html for v in ("left", "center", "right", "justify")),
)
check("Seitenumbruch-Button", "befehl('pageBreak')" in html)
check("Link-Dialog erreichbar", "openLinkDialog" in html)
check("Suchen und Ersetzen im Menü", "ausMenue('openSearch')" in html)
check("Überlauf-Menü (…)", "wzVerborgen.includes(" in html and 'data-lucide="ellipsis"' in html)
check("Tooltips mit Kürzeln (Strg+B)", 'data-tipp="Fett" data-kuerzel="Strg+B"' in html)
check("Tooltip Seitenumbruch (Strg+Enter)", 'data-tipp="Seitenumbruch" data-kuerzel="Strg+Enter"' in html)

# --- 2. Suchen & Ersetzen Panel --------------------------------------------------
print("=== 2. Suchen & Ersetzen ===")
check("Suchfeld", 'placeholder="Suchen..."' in html)
check("Ersetzen-Feld", 'placeholder="Ersetzen durch..."' in html)
check("Alle ersetzen", "Alle ersetzen" in html)
check("Groß-/Kleinschreibung-Toggle", "searchMatchCase" in html)
check("Treffer x/y", "searchCurrent + '/' + searchTotal" in html)
check("Strg+F-Handler", "openSearch()" in bundle and "_globalKeydownHandler" in bundle)

# --- 3. Umfang, Seite und Speicherstand -------------------------------------------
print("=== 3. Umfang, Seite und Speicherstand ===")
check("Wörter", 'x-text="wordCount"' in html)
check("Zeichen", 'x-text="charCount"' in html)
check("Seite x von y", 'x-text="currentPage"' in html and 'x-text="pageCount"' in html)
check("Zu einer Seite springen", "ausMenue('zurSeite', nr)" in html)
check("Speicherstatus (Speichert …)", "Speichert …" in html)
check("Speicherstatus (Gespeichert)", "'Gespeichert ' + lastSaved" in html)
check("Online-Teilnehmer angebunden", "collabUsers.length + ' online'" in html)

# --- 4. Tabellen-Kontextleiste + Link-Popover -------------------------------------
print("=== 4. Tabellen-Kontextleiste + Link-Popover ===")
check("Tabellen-Kontextleiste (x-show formats.table)", 'x-show="formats.table"' in html)
check("Kontextleiste: Zeile davor/danach", "Zeile davor" in html and "Zeile danach" in html)
check("Kontextleiste: Spalte löschen", "Spalte löschen" in html)
check("Link-Popover", "linkPopupVisible" in html and "linkPopupHref" in html)
check("Link-Popover: bearbeiten/entfernen", "editLinkFromPopup()" in html and "removeLinkFromPopup()" in html)
check("Link-Dialog", "showLinkModal" in html and "insertLink()" in html)

# --- 5. Editor-Init + Strg+S -------------------------------------------------------
print("=== 5. Editor-Init ===")
check("Editor-Init vorhanden", "MandariEditor" in bundle and "createEditor" in bundle)
check("onSearchUpdate angebunden", "onSearchUpdate" in bundle)
check("Strg+S-Handler", "toLowerCase() === 's'" in bundle)

# --- 6. WYSIWYG: Ränder/Schrift aus dem Briefkopf ----------------------------------
print("=== 6. WYSIWYG-Ränder ===")


def konfiguration(seite: str) -> dict:
    treffer = re.search(r'id="document-editor-config" type="application/json">(.*?)</script>', seite, re.S)
    return json.loads(treffer[1]) if treffer else {}


def raender(satz: dict) -> tuple:
    return tuple(satz.get("raender", {}).get(seite) for seite in ("oben", "rechts", "unten", "links"))


# Ohne Briefkopf: Fallback-Werte
ohne = konfiguration(html).get("satzOhne", {})
check("Fallback-Ränder (30/25/25/25)", raender(ohne) == (30, 25, 25, 25), str(raender(ohne)))
check("Fallback-Schrift (11pt)", ohne.get("schrift", {}).get("groesse_pt") == 11)

lh = OrganizationLetterhead.objects.create(
    organization=org,
    name="CD-Briefkopf",
    kind="generated",
    content_margin_top=45,
    content_margin_right=20,
    content_margin_bottom=30,
    content_margin_left=25,
    font_family="Georgia",
    font_size=12,
)
motion.letterhead = lh
motion.save(update_fields=["letterhead"])

resp = client.get(f"{DOCS}/{motion.id}/")
check("Editor mit Briefkopf 200", resp.status_code == 200, f"got {resp.status_code}")
html_lh = resp.content.decode()
satz = next((e["satz"] for e in konfiguration(html_lh).get("letterheads", []) if e["id"] == str(lh.id)), {})
check("Ränder des Briefkopfs", raender(satz) == (45, 20, 30, 25), str(raender(satz)))
check("Schriftgröße des Briefkopfs", satz.get("schrift", {}).get("groesse_pt") == 12)
ohne_schrift = ohne.get("schrift", {}).get("schluessel")
check(
    "Schriftart des Briefkopfs",
    satz.get("schrift", {}).get("schluessel") not in (None, ohne_schrift),
    str(satz.get("schrift")),
)

# --- 7. Bundle enthält neue Funktionen ----------------------------------------------
print("=== 7. Editor-Bundle ===")
for symbol in ("setSearchTerm", "replaceAll", "findReplace", "cleanPastedHtml", "setPageBreak", "data-page-break"):
    check(f"Bundle enthält {symbol}", symbol in bundle)

# --- 8. Manueller Seitenumbruch im Export --------------------------------------------
print("=== 8. Seitenumbruch im Export ===")
motion.set_content_encrypted('<p>Seite eins</p><div data-page-break="true" class="page-break"></div><p>Seite zwei</p>')
motion.save()

resp = client.get(f"{DOCS}/{motion.id}/export/", {"format": "pdf"})
check("PDF-Export 200", resp.status_code == 200, f"got {resp.status_code}")
check("PDF-Magic", resp.content.startswith(b"%PDF"))

from pypdf import PdfReader  # noqa: E402

reader = PdfReader(io.BytesIO(resp.content))
check("PDF hat 2 Seiten (manueller Umbruch)", len(reader.pages) == 2, f"got {len(reader.pages)}")
page1 = reader.pages[0].extract_text() or ""
page2 = reader.pages[1].extract_text() or ""
check("Seite 1: Inhalt vor Umbruch", "Seite eins" in page1, page1[:80])
check("Seite 2: Inhalt nach Umbruch", "Seite zwei" in page2, page2[:80])

resp = client.get(f"{DOCS}/{motion.id}/export/", {"format": "docx"})
check("DOCX-Export 200", resp.status_code == 200, f"got {resp.status_code}")

from docx import Document  # noqa: E402

doc = Document(io.BytesIO(resp.content))
body_xml = doc.element.body.xml
check("DOCX enthält Seitenumbruch (w:br page)", 'w:type="page"' in body_xml)
body_text = "\n".join(p.text for p in doc.paragraphs)
check("DOCX enthält beide Absätze", "Seite eins" in body_text and "Seite zwei" in body_text)

# --- 9. Menüs und Panels ---------------------------------------------------------------
print("=== 9. Menüs und Panels ===")
for panel in ("kommentare", "details", "aufgaben", "ki", "verlauf"):
    check(f"Panel {panel}", f"panelOeffnen('{panel}')" in html_lh)
check("Share-Modal", "showShareModal" in html_lh)
check("Statuswechsel", "ausMenue('ablaufStatus', 'internal_review')" in html_lh and "changeStatus(" in bundle)
check("KI-Aktionen", "aiAction(" in bundle)
check("Versionen laden", "loadRevisions()" in bundle)
check("Kommentar-Marks-Handler", "_handleMarkClick" in bundle)
check("Bild-Modal", "showImageModal" in html_lh)
check("Tabellen-Dropdown (Toolbar)", "editor-table-cmd" in html_lh)

for cmd in ("bold", "italic", "underline", "bulletList", "orderedList", "taskList", "undo", "redo", "horizontalRule"):
    check(f"Kommando {cmd}", f"befehl('{cmd}')" in html_lh)

# --- Ergebnis ---------------------------------------------------------------------------
print()
print(f"=== Ergebnis: {PASS} OK, {FAIL} FAIL ===")
sys.exit(1 if FAIL else 0)
