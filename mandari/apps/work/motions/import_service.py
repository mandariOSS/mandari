# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Import von PDF- und DOCX-Dateien als Dokumente.

Der Text wird mit Gliederung (Absätze, Listen, Tabellen) in den Editor übernommen
(``import_text``), die Originaldatei bleibt als Anhang am Dokument. Gescannte PDFs ohne
Textebene gehen durch die Texterkennung – im laufenden Seitenaufruf höchstens
``IMPORT_OCR_MAX_PAGES`` Seiten, damit Laufzeit und Arbeitsspeicher begrenzt bleiben (#620).
"""

from __future__ import annotations

import logging
from collections.abc import Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.files.uploadedfile import UploadedFile
from django.db import transaction

from apps.common.speicher import SpeicherVollError
from apps.common.uploads import IMPORTABLE_DOCUMENTS, MB, validate_upload
from apps.work.sanitize import sanitize_editor_html
from insight_core.services.document_extraction import extract_text_from_file

from . import import_text

if TYPE_CHECKING:
    from apps.tenants.models import Membership, Organization

    from .models import Motion, MotionDocument, MotionType


logger = logging.getLogger(__name__)

#: Meldung bei unerwarteten Fehlern; die Ausnahme selbst steht im Protokoll
IMPORT_FAILED_MESSAGE = "Die Datei konnte nicht gelesen werden. Bitte prüfen Sie, ob sie beschädigt ist."
DOCX_UNAVAILABLE_MESSAGE = "DOCX-Import nicht verfügbar (python-docx fehlt)"

#: Textübernahme nur aus PDF und DOCX; 25 MB reichen für gescannte Vorlagen (#260).
IMPORT_MAX_BYTES = 25 * MB

#: Codes für Fehler und Hinweise je Datei in der Quittung von ``work.document.import`` (nie Texte aus der Datei)
FEHLER_UNLESBAR = "unlesbar"
FEHLER_DOCX = "docx_nicht_verfuegbar"
FEHLER_TEXTE = {FEHLER_UNLESBAR: IMPORT_FAILED_MESSAGE, FEHLER_DOCX: DOCX_UNAVAILABLE_MESSAGE}
HINWEIS_TEILTEXT = "teiltext"
HINWEIS_TEILERKENNUNG = "teilerkennung"
HINWEIS_SCHRIFTEN = "schriften_ersetzt"
_ANHANG_VOLLSTAENDIG = "Die vollständige Datei liegt als Anhang am Dokument."

#: Texterkennung im Seitenaufruf: rund 5 s je Seite, darum begrenzt (Rest bleibt im Anhang)
IMPORT_OCR_MAX_PAGES = 10

DOCX_MIME = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"

#: Länge des Suchtexts am Anhang
_SEARCH_TEXT_LIMIT = 50000


@dataclass
class ImportResult:
    """Result of a file import operation (PDF or DOCX)."""

    success: bool
    motion: Motion | None = None
    document: MotionDocument | None = None
    error: str | None = None
    extracted_text_length: int = 0
    ocr_performed: bool = False
    #: Hinweis für die Nutzerin (z. B. Texterkennung nur für die ersten Seiten)
    notice: str | None = None
    #: Fehler als Code (``FEHLER_TEXTE``) und Hinweis als Code mit Seitenzahlen (``hinweis_text``) für die Quittung
    error_code: str | None = None
    notice_code: dict[str, Any] | None = None


def hinweis_text(hinweis: Mapping[str, Any]) -> str:
    """Hinweis zu einem Import für die Nutzerin aus Code und Seitenzahlen (Quittung von ``work.document.import``)."""
    code, seiten, gesamt = hinweis.get("code"), hinweis.get("pages"), hinweis.get("of")
    if code == HINWEIS_TEILTEXT:
        return f"Text der ersten {seiten} von {gesamt} Seiten übernommen. {_ANHANG_VOLLSTAENDIG}"
    if code == HINWEIS_TEILERKENNUNG:
        return f"Texterkennung für die ersten {seiten} von {gesamt} Seiten. {_ANHANG_VOLLSTAENDIG}"
    return "Nicht enthaltene Schriften wurden durch Arimo ersetzt."


def ablehnungsgrund(upload: Any) -> str | None:
    """
    Warum eine Datei nicht importiert werden kann (Dateityp, Größe; mit Hinweis bei DOC, ODT und RTF), sonst ``None``.
    Prüft nur Name und Größe; Seite und Befehl ``work.document.import`` nutzen dieselbe Prüfung.
    """
    try:
        validate_upload(upload, allowed=IMPORTABLE_DOCUMENTS, max_bytes=IMPORT_MAX_BYTES, bezeichnung="Datei")
    except ValidationError as exc:
        hinweis = ""
        if (getattr(upload, "name", "") or "").lower().rsplit(".", 1)[-1] in ("doc", "odt", "rtf"):
            hinweis = " Bitte in Word oder LibreOffice als DOCX oder PDF speichern."
        return f"{' '.join(exc.messages)}{hinweis}"
    return None


def _fehlgeschlagen(code: str) -> ImportResult:
    """Gescheiterter Import mit fester Meldung zum Code (``FEHLER_TEXTE``)."""
    return ImportResult(success=False, error=FEHLER_TEXTE[code], error_code=code)


def import_ocr_max_pages() -> int:
    return int(getattr(settings, "WORK_IMPORT_OCR_MAX_PAGES", IMPORT_OCR_MAX_PAGES))


def title_from_filename(name: str, extensions: tuple[str, ...]) -> str:
    """Titel aus dem Dateinamen: ohne Endung, Unter-/Bindestriche als Leerzeichen, einfacher Abstand."""
    title = name or ""
    lowered = title.lower()
    for ext in extensions:
        if lowered.endswith(ext):
            title = title[: -len(ext)]
            break
    title = " ".join(title.replace("_", " ").replace("-", " ").split())
    return (title[0].upper() + title[1:])[:500] if title else "Importiertes Dokument"


class MotionImportService:
    """Importiert Dateien (PDF/DOCX) als neue Dokumente mit Anhang."""

    @classmethod
    def _create(
        cls,
        *,
        uploaded_file: UploadedFile,
        organization: Organization,
        author: Membership,
        motion_type: MotionType | None,
        title: str,
        visibility: str,
        html: str,
        search_text: str,
        mime_type: str,
        file_size: int,
    ) -> tuple[Motion, MotionDocument]:
        """Dokument und Anhang gemeinsam anlegen – scheitert der Anhang, entsteht kein halbes Dokument."""
        from .models import Motion, MotionDocument

        with transaction.atomic():
            motion = Motion(
                organization=organization,
                author=author,
                title=title,
                status="draft",
                visibility="private",
                responsible=author,
            )
            # Wie beim Anlegen (references.apply_to_new_document): eine andere Sichtbarkeit als „privat“ nur mit
            # dem Recht, die Sichtbarkeit des neuen Dokuments zu ändern
            if visibility != "private" and motion.can_share(author):
                motion.visibility = visibility
            if motion_type:
                motion.document_type = motion_type
            motion.set_content_encrypted(html)
            motion.save()
            motion.apply_default_checklist()

            document = MotionDocument(
                motion=motion,
                file=uploaded_file,
                filename=(uploaded_file.name or "")[:255],
                mime_type=mime_type,
                file_size=file_size,
                text_content=search_text[:_SEARCH_TEXT_LIMIT],
                uploaded_by=author,
            )
            document.save()
        return motion, document

    @classmethod
    def import_pdf(
        cls,
        pdf_file: UploadedFile,
        organization: Organization,
        author: Membership,
        motion_type: MotionType | None = None,
        title: str | None = None,
        visibility: str = "private",
    ) -> ImportResult:
        """
        PDF als neues Dokument. Zuerst die treue Übernahme (Issue #1600, ``pdf_treu``): Text mit Rändern, Schriften,
        Abständen und Einzügen, Logos und Briefkopf als dokumenteigenes Briefpapier; Editor und Export sehen dann aus
        wie das Original. Eignet sich das PDF dafür nicht (Scan, sehr lang), nur der Text mit Absätzen; ohne Textebene
        per Texterkennung.
        """
        try:
            file_content = pdf_file.read()
            pdf_file.seek(0)  # für das Speichern als Anhang

            treu = cls._treu_importieren(
                file_content,
                pdf_file=pdf_file,
                organization=organization,
                author=author,
                motion_type=motion_type,
                title=title,
                visibility=visibility,
            )
            if treu is not None:
                return treu

            ocr_performed = False
            notice = None
            notice_code: dict[str, Any] | None = None
            parsed = import_text.pdf_page_lines(file_content)
            paragraphs = import_text.paragraphs_from_lines(parsed[0]) if parsed else []
            page_count = parsed[1] if parsed else None
            if parsed and paragraphs and len(parsed[0]) < parsed[1]:
                # Seiten- oder Zeitgrenze des Imports (import_text.MAX_PDF_IMPORT_*)
                notice_code = {"code": HINWEIS_TEILTEXT, "pages": len(parsed[0]), "of": parsed[1]}
                notice = hinweis_text(notice_code)

            if not paragraphs:
                # Keine Textebene (Scan) oder pypdf kann die Datei nicht öffnen: Texterkennung
                limit = import_ocr_max_pages()
                text, ocr_performed, ocr_page_count, _method = extract_text_from_file(
                    data=file_content,
                    mime_type="application/pdf",
                    file_name=pdf_file.name or "",
                    ocr_max_pages=limit,
                    # Eigene Unterlagen der Organisation: nur Erkennung im eigenen Betrieb (Issue #950)
                    allow_external=False,
                )
                page_count = page_count or ocr_page_count
                # Weder Text noch Seiten: keine lesbare PDF (beschädigt oder nur dem Namen nach PDF).
                # Gescannte PDFs ohne verfügbare Texterkennung haben Seiten und werden mit Hinweis übernommen.
                if not text and page_count is None:
                    logger.warning("PDF '%s' ist nicht lesbar, Import abgebrochen", pdf_file.name)
                    return _fehlgeschlagen(FEHLER_UNLESBAR)
                paragraphs = import_text.text_paragraphs(text) if text else []
                if ocr_performed and page_count and page_count > limit:
                    notice_code = {"code": HINWEIS_TEILERKENNUNG, "pages": limit, "of": page_count}
                    notice = hinweis_text(notice_code)

            if paragraphs:
                html = import_text.paragraphs_to_html(paragraphs)
            else:
                html = "<p><em>Text konnte nicht extrahiert werden. Bitte überprüfen Sie das Original-PDF.</em></p>"
            search_text = "\n\n".join(paragraphs)

            motion, document = cls._create(
                uploaded_file=pdf_file,
                organization=organization,
                author=author,
                motion_type=motion_type,
                title=title or title_from_filename(pdf_file.name or "", (".pdf",)),
                visibility=visibility,
                html=sanitize_editor_html(html),
                search_text=search_text,
                mime_type="application/pdf",
                file_size=len(file_content),
            )
            logger.info(
                "PDF-Import: Dokument %s angelegt (%s Seiten, %s Absätze, Texterkennung: %s)",
                motion.id,
                page_count,
                len(paragraphs),
                ocr_performed,
            )
            return ImportResult(
                success=True,
                motion=motion,
                document=document,
                extracted_text_length=len(search_text),
                ocr_performed=ocr_performed,
                notice=notice,
                notice_code=notice_code,
            )

        except SpeicherVollError:
            raise  # Kontingent der Organisation erreicht: Der Befehl lehnt mit dieser Meldung ab
        except Exception:
            logger.exception("PDF-Import fehlgeschlagen: %s", pdf_file.name)
            # Feste Meldung: Texte aus Bibliotheken bleiben im Protokoll
            return _fehlgeschlagen(FEHLER_UNLESBAR)

    @classmethod
    def _treu_importieren(
        cls,
        file_content: bytes,
        *,
        pdf_file: UploadedFile,
        organization: Organization,
        author: Membership,
        motion_type: MotionType | None,
        title: str | None,
        visibility: str,
    ) -> ImportResult | None:
        """Treue Übernahme (``pdf_treu``) samt dokumenteigenem Briefpapier; ``None``, wenn das PDF sich nicht eignet."""
        from django.core.files.base import ContentFile

        from . import pdf_treu
        from .models import OrganizationLetterhead

        if not getattr(settings, "PDF_TREU_IMPORT", True):
            return None
        try:
            ergebnis = pdf_treu.uebernehmen(file_content)
        except SpeicherVollError:
            raise
        except pdf_treu.NichtGeeignetError as grund:
            logger.info("PDF-Import: treue Übernahme nicht möglich (%s), nur Text", grund)
            return None
        except Exception:
            # Eine unerwartete Datei darf den Import nicht scheitern lassen: dann wie bisher nur der Text
            logger.exception("PDF-Import: treue Übernahme fehlgeschlagen, nur Text")
            return None

        html = sanitize_editor_html(ergebnis.html)
        search_text = import_text.html_to_text(html)
        if not search_text.strip():
            return None
        titel = title or title_from_filename(pdf_file.name or "", (".pdf",))
        with transaction.atomic():
            motion, document = cls._create(
                uploaded_file=pdf_file,
                organization=organization,
                author=author,
                motion_type=motion_type,
                title=titel,
                visibility=visibility,
                html=html,
                search_text=search_text,
                mime_type="application/pdf",
                file_size=len(file_content),
            )
            raender = ergebnis.raender
            briefpapier = OrganizationLetterhead(
                organization=organization,
                dokument=motion,
                name=f"Originallayout: {titel}"[:200],
                kind="pdf",
                content_margin_top=max(0, round(raender["oben"])),
                content_margin_bottom=max(0, round(raender["unten"])),
                content_margin_left=max(0, round(raender["links"])),
                content_margin_right=max(0, round(raender["rechts"])),
                font_family=ergebnis.schrift,
                font_size=max(1, round(ergebnis.groesse_pt)),
                is_default=False,
                is_active=True,
                satz={
                    "seite": {"breite_mm": ergebnis.seitenbreite_mm, "hoehe_mm": ergebnis.seitenhoehe_mm},
                    "raender": raender,
                    "schrift": ergebnis.schrift,
                    "groesse_pt": ergebnis.groesse_pt,
                    "hintergrund_seiten": ergebnis.hintergrund_seiten,
                    "seitenzahl": ergebnis.seitenzahl,
                    "unterschneidung": ergebnis.unterschneidung,
                    "einzelzeilen": ergebnis.einzelzeilen,
                },
            )
            briefpapier.pdf_file.save("hintergrund.pdf", ContentFile(ergebnis.hintergrund_pdf), save=False)
            briefpapier.save()
            motion.letterhead = briefpapier
            motion.save(update_fields=["letterhead"])
        logger.info(
            "PDF-Import: Dokument %s treu übernommen (%s Seiten, %s Zeichen)",
            motion.id,
            ergebnis.seiten,
            len(search_text),
        )
        return ImportResult(
            success=True,
            motion=motion,
            document=document,
            extracted_text_length=len(search_text),
            notice=" ".join(ergebnis.hinweise) or None,
            # Die Quittung nennt nur den Code, nie die Namen der Schriften aus der Datei
            notice_code={"code": HINWEIS_SCHRIFTEN} if ergebnis.hinweise else None,
        )

    @classmethod
    def import_docx(
        cls,
        docx_file: UploadedFile,
        organization: Organization,
        author: Membership,
        motion_type: MotionType | None = None,
        title: str | None = None,
        visibility: str = "private",
    ) -> ImportResult:
        """DOCX als neues Dokument: Absätze, Überschriften, Listen, Tabellen und Formatierung."""
        try:
            file_content = docx_file.read()
            docx_file.seek(0)

            html_content = import_text.docx_to_html(file_content)
            search_text = import_text.html_to_text(html_content)
            html = (
                sanitize_editor_html(html_content) if search_text else "<p><em>Kein Text im Dokument gefunden.</em></p>"
            )

            motion, document = cls._create(
                uploaded_file=docx_file,
                organization=organization,
                author=author,
                motion_type=motion_type,
                title=title or title_from_filename(docx_file.name or "", (".docx",)),
                visibility=visibility,
                html=html,
                search_text=search_text,
                mime_type=DOCX_MIME,
                file_size=len(file_content),
            )
            logger.info("DOCX-Import: Dokument %s angelegt (%s Zeichen Text)", motion.id, len(search_text))
            return ImportResult(
                success=True,
                motion=motion,
                document=document,
                extracted_text_length=len(search_text),
            )

        except ImportError:
            logger.error("python-docx is not installed. Install with: pip install python-docx")
            return _fehlgeschlagen(FEHLER_DOCX)
        except SpeicherVollError:
            raise
        except Exception:
            logger.exception("DOCX-Import fehlgeschlagen: %s", docx_file.name)
            return _fehlgeschlagen(FEHLER_UNLESBAR)

    @classmethod
    def import_file(
        cls,
        uploaded_file: UploadedFile,
        organization: Organization,
        author: Membership,
        motion_type: MotionType | None = None,
        title: str | None = None,
        visibility: str = "private",
    ) -> ImportResult:
        """Importiert eine Datei (PDF oder DOCX) je nach Endung."""
        name = (uploaded_file.name or "").lower()
        if name.endswith(".docx"):
            return cls.import_docx(
                docx_file=uploaded_file,
                organization=organization,
                author=author,
                motion_type=motion_type,
                title=title,
                visibility=visibility,
            )
        return cls.import_pdf(
            pdf_file=uploaded_file,
            organization=organization,
            author=author,
            motion_type=motion_type,
            title=title,
            visibility=visibility,
        )

    @classmethod
    def import_multiple_files(
        cls,
        files: list[UploadedFile],
        organization: Organization,
        author: Membership,
        motion_type: MotionType | None = None,
        visibility: str = "private",
    ) -> list[ImportResult]:
        """Import multiple files (PDF/DOCX) as Motion documents."""
        return [
            cls.import_file(
                uploaded_file=f,
                organization=organization,
                author=author,
                motion_type=motion_type,
                visibility=visibility,
            )
            for f in files
        ]

    @classmethod
    def import_multiple_pdfs(
        cls,
        pdf_files: list[UploadedFile],
        organization: Organization,
        author: Membership,
        motion_type: MotionType | None = None,
        visibility: str = "private",
    ) -> list[ImportResult]:
        """Import multiple PDF files as Motion documents."""
        return [
            cls.import_pdf(
                pdf_file=pdf_file,
                organization=organization,
                author=author,
                motion_type=motion_type,
                visibility=visibility,
            )
            for pdf_file in pdf_files
        ]


# Singleton instance for convenience
motion_import_service = MotionImportService()
