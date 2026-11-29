# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Einstellungen der Dokumente als Befehle (Issue #1590): Dokumenttypen, Vorlagen und Briefköpfe der Organisation.
Recht in der Organisation: „Organisation bearbeiten“ (``organization.edit``), wie bisher an den Views
(``apps/work/motions/views/settings.py``).

Je Art gibt es höchstens einen Standard (je Dokumenttyp eine Standard-Vorlage); wer einen neuen Standard setzt,
nimmt ihn den bisherigen im selben Befehl. Ein PDF-Briefkopf kommt als Anlage mit (``Command.attachments``, wie bei
``submission.submit``): Der Inhalt nennt Name, Größe und SHA-256 der Datei, die Datei selbst geht nur innerhalb der
Installation mit. Über die Schnittstelle lassen sich deshalb bis auf Weiteres nur generierte Briefköpfe anlegen;
PDF-Briefköpfe entstehen in der Oberfläche.

Themen haben ihre Befehle in ``apps/work/befehle/themen.py`` (Organisation).
"""

from __future__ import annotations

import hashlib
from collections.abc import Mapping
from pathlib import PurePosixPath
from types import SimpleNamespace
from typing import Any, Final, cast

from django.core.exceptions import ValidationError
from django.core.files import File

from apps.common import schriften
from apps.common.uploads import MB, PDF, validate_upload
from hub.commands import CommandError, HandlerResult

from ..motions.models import Motion, MotionTemplate, MotionType, OrganizationLetterhead
from . import Kontext, befehl

TYP_ANLEGEN: Final = "work.documenttype.create"
TYP_AENDERN: Final = "work.documenttype.update"
TYP_LOESCHEN: Final = "work.documenttype.delete"
VORLAGE_ANLEGEN: Final = "work.template.create"
VORLAGE_AENDERN: Final = "work.template.update"
VORLAGE_LOESCHEN: Final = "work.template.delete"
BRIEFKOPF_ANLEGEN: Final = "work.letterhead.create"
BRIEFKOPF_AENDERN: Final = "work.letterhead.update"
BRIEFKOPF_LOESCHEN: Final = "work.letterhead.delete"

RECHT: Final = "organization.edit"
#: Briefköpfe sind einseitige PDFs; 10 MB lassen auch hochauflösende Logos zu (#260).
BRIEFKOPF_MAX_BYTES: Final = 10 * MB
_BLOCK: Final = 1024 * 1024

TYP_UNBEKANNT: Final = "Der Dokumenttyp ist nicht bekannt."
VORLAGE_UNBEKANNT: Final = "Die Vorlage ist nicht bekannt."
BRIEFKOPF_UNBEKANNT: Final = "Der Briefkopf ist nicht bekannt."
NAME_UND_KURZNAME: Final = "Name und Kurzname sind erforderlich."
KURZNAME_VERGEBEN: Final = "Ein Typ mit diesem Kurznamen existiert bereits."
NAME_FEHLT: Final = "Name ist erforderlich."
PDF_FEHLT: Final = "Für einen PDF-Briefkopf ist eine PDF-Datei erforderlich."
DATEI_FEHLT: Final = "Die PDF-Datei fehlt oder passt nicht zur Angabe von Größe und SHA-256."


def _texte(kontext: Kontext, *felder: str) -> dict[str, str]:
    """Textfelder ohne Leerraum am Rand, soweit angegeben; leer ist erlaubt (Beschreibungen)."""
    return {feld: str(kontext.inhalt[feld]).strip() for feld in felder if feld in kontext.inhalt}


# =============================================================================
# Dokumenttypen
# =============================================================================


def _checkliste(werte: Any) -> list[str]:
    return [str(zeile).strip() for zeile in werte or () if str(zeile).strip()]


def _typ_werte(kontext: Kontext) -> dict[str, Any]:
    inhalt = kontext.inhalt
    werte: dict[str, Any] = _texte(kontext, "name", "slug", "description", "icon", "color")
    for feld in ("requires_approval", "is_submittable", "is_default"):
        if feld in inhalt:
            werte[feld] = bool(inhalt[feld])
    if "default_checklist" in inhalt:
        werte["default_checklist"] = _checkliste(inhalt["default_checklist"])
    return werte


def _nur_ein_standardtyp(kontext: Kontext, ausser: Any = None) -> None:
    andere = MotionType.objects.filter(organization=kontext.organization, is_default=True)
    if ausser is not None:
        andere = andere.exclude(pk=ausser.pk)
    andere.update(is_default=False)


@befehl(TYP_ANLEGEN, recht=RECHT)
def typ_anlegen(kontext: Kontext) -> HandlerResult:
    """Dokumenttyp anlegen; der Kurzname ist je Organisation eindeutig."""
    werte = {"icon": "file-text", "color": "blue", **_typ_werte(kontext)}
    if not werte.get("name") or not werte.get("slug"):
        raise CommandError.rule(NAME_UND_KURZNAME, "name" if not werte.get("name") else "slug")
    if MotionType.objects.filter(organization=kontext.organization, slug=werte["slug"]).exists():
        raise CommandError.rule(KURZNAME_VERGEBEN, "slug")
    if werte.get("is_default"):
        _nur_ein_standardtyp(kontext)
    typ = MotionType.objects.create(organization=kontext.organization, **werte)
    kontext.protokoll("create", typ)
    return kontext.quittung(typ)


@befehl(TYP_AENDERN, recht=RECHT)
def typ_aendern(kontext: Kontext) -> HandlerResult:
    """Dokumenttyp ändern; nur die genannten Felder ändern sich."""
    typ: MotionType = kontext.hole(MotionType, kontext.inhalt["document_type"], meldung=TYP_UNBEKANNT, sperren=True)
    werte = _typ_werte(kontext)
    if ("name" in werte and not werte["name"]) or ("slug" in werte and not werte["slug"]):
        raise CommandError.rule(NAME_UND_KURZNAME, "name" if "name" in werte and not werte["name"] else "slug")
    if (
        werte.get("slug")
        and MotionType.objects.filter(organization=kontext.organization, slug=werte["slug"]).exclude(pk=typ.pk).exists()
    ):
        raise CommandError.rule(KURZNAME_VERGEBEN, "slug")
    if werte.get("is_default") and not typ.is_default:
        _nur_ein_standardtyp(kontext, ausser=typ)
    for feld, wert in werte.items():
        setattr(typ, feld, wert)
    typ.save()
    kontext.protokoll("update", typ, felder=sorted(werte))
    return kontext.quittung(typ)


@befehl(TYP_LOESCHEN, recht=RECHT)
def typ_loeschen(kontext: Kontext) -> HandlerResult:
    """Dokumenttyp löschen, wenn ihn kein Dokument nutzt."""
    typ: MotionType = kontext.hole(MotionType, kontext.inhalt["document_type"], meldung=TYP_UNBEKANNT, sperren=True)
    if Motion.objects.filter(document_type=typ).exists():
        raise CommandError.of(
            409, "in-verwendung", f"Dokumenttyp '{typ.name}' wird noch verwendet und kann nicht gelöscht werden."
        )
    quittung = kontext.quittung(typ)
    kontext.protokoll("delete", typ)
    typ.delete()
    return quittung


# =============================================================================
# Vorlagen
# =============================================================================

#: Felder einer Vorlage im Vertrag -> Feld im Formular ``MotionTemplateForm``
_VORLAGE_FELDER: Final = {
    "name": "name",
    "description": "description",
    "document_type": "motion_type",
    "letterhead": "letterhead",
    "content_template": "content_template",
    "structure_hints": "structure_hints",
    "signature_block": "signature_block",
    "is_shared_party": "is_shared_party",
    "is_default": "is_default",
    "is_active": "is_active",
}
#: Felder des Formulars -> Felder des Vertrags (für Fehler am Feld)
_FORMULAR_ZU_VERTRAG: Final = {formular: vertrag for vertrag, formular in _VORLAGE_FELDER.items()}


def _vorlage_speichern(kontext: Kontext, vorlage: MotionTemplate | None) -> MotionTemplate:
    """
    Vorlage über das Formular der Einstellungen prüfen und speichern (Typ und Briefkopf nur aus der Organisation).
    Beim Ändern gelten für nicht genannte Felder die bisherigen Werte.
    """
    from django.forms.models import model_to_dict

    from ..motions.forms import MotionTemplateForm

    daten: dict[str, Any] = {}
    if vorlage is not None:
        daten = {
            feld: wert
            for feld, wert in model_to_dict(vorlage, fields=list(_VORLAGE_FELDER.values())).items()
            if wert is not None and wert is not False
        }
    for vertrag, feld in _VORLAGE_FELDER.items():
        if vertrag not in kontext.inhalt:
            continue
        wert = kontext.inhalt[vertrag]
        if isinstance(wert, bool):
            if wert:
                daten[feld] = "on"
            else:
                daten.pop(feld, None)
        else:
            daten[feld] = "" if wert is None else str(wert)
    formular: Any = cast(Any, MotionTemplateForm)(daten, instance=vorlage, organization=kontext.organization)
    if not formular.is_valid():
        fehler = {
            _FORMULAR_ZU_VERTRAG.get(feld, feld): " ".join(str(m) for m in meldungen).rstrip(".")
            for feld, meldungen in formular.errors.items()
        }
        raise CommandError.invalid("Bitte die Angaben prüfen.", fehler)
    gespeichert: MotionTemplate = formular.save(commit=False)
    gespeichert.organization = kontext.organization
    # Ein Standard je Typ: beim Setzen andere Vorlagen desselben Typs zurücksetzen
    if gespeichert.is_default:
        andere = MotionTemplate.objects.filter(
            organization=kontext.organization, is_default=True, motion_type=gespeichert.motion_type
        )
        if gespeichert.pk is not None:
            andere = andere.exclude(pk=gespeichert.pk)
        andere.update(is_default=False)
    gespeichert.save()
    return gespeichert


@befehl(VORLAGE_ANLEGEN, recht=RECHT)
def vorlage_anlegen(kontext: Kontext) -> HandlerResult:
    """Vorlage für neue Dokumente anlegen (vorausgefüllter Inhalt, Typ, Briefkopf, Hinweise)."""
    vorlage = _vorlage_speichern(kontext, None)
    kontext.protokoll("create", vorlage)
    return kontext.quittung(vorlage)


@befehl(VORLAGE_AENDERN, recht=RECHT)
def vorlage_aendern(kontext: Kontext) -> HandlerResult:
    """Vorlage ändern; nur die genannten Felder ändern sich."""
    vorlage: MotionTemplate = kontext.hole(
        MotionTemplate, kontext.inhalt["template"], meldung=VORLAGE_UNBEKANNT, sperren=True
    )
    vorlage = _vorlage_speichern(kontext, vorlage)
    kontext.protokoll("update", vorlage, felder=sorted(set(kontext.inhalt) - {"template"}))
    return kontext.quittung(vorlage)


@befehl(VORLAGE_LOESCHEN, recht=RECHT)
def vorlage_loeschen(kontext: Kontext) -> HandlerResult:
    """Vorlage löschen, wenn kein Dokument sie nutzt."""
    vorlage: MotionTemplate = kontext.hole(
        MotionTemplate, kontext.inhalt["template"], meldung=VORLAGE_UNBEKANNT, sperren=True
    )
    if Motion.objects.filter(template=vorlage).exists():
        raise CommandError.of(
            409, "in-verwendung", f"Vorlage '{vorlage.name}' wird noch verwendet und kann nicht gelöscht werden."
        )
    quittung = kontext.quittung(vorlage)
    kontext.protokoll("delete", vorlage)
    vorlage.delete()
    return quittung


# =============================================================================
# Briefköpfe
# =============================================================================

#: Zahlenfelder des generierten Briefkopfs
_BRIEFKOPF_ZAHLEN: Final = (
    "content_margin_top",
    "content_margin_left",
    "content_margin_right",
    "content_margin_bottom",
    "font_size",
)


def _messen(datei: Any) -> tuple[int, str]:
    """Größe und SHA-256 einer Datei; liest sie einmal ganz und setzt sie an den Anfang zurück."""
    digest = hashlib.sha256()
    groesse = 0
    datei.seek(0)
    for block in iter(lambda: datei.read(_BLOCK), b""):
        digest.update(block)
        groesse += len(block)
    datei.seek(0)
    return groesse, digest.hexdigest()


def anlage(datei: Any) -> tuple[dict[str, Any], dict[str, Any]]:
    """Angabe im Inhalt (Name, Größe, SHA-256) und Anlage für ``ausfuehren(…, anlagen=…)`` zu einer hochgeladenen Datei."""
    groesse, sha256 = _messen(datei)
    return {"name": str(getattr(datei, "name", "") or "Briefkopf.pdf")[:255], "size": groesse, "sha256": sha256}, {
        sha256: datei
    }


def _pdf(kontext: Kontext) -> File[Any] | None:
    """Die PDF-Datei aus den Anlagen, geprüft gegen die Angabe im Inhalt und das Profil der Briefköpfe."""
    angabe: Mapping[str, Any] | None = kontext.inhalt.get("pdf_file")
    if not angabe:
        return None
    datei = kontext.command.attachments.get(angabe["sha256"])
    if datei is None or _messen(datei) != (angabe["size"], angabe["sha256"]):
        raise CommandError.rule(DATEI_FEHLT, "pdf_file")
    try:
        validate_upload(
            SimpleNamespace(name=angabe["name"], size=angabe["size"]),  # type: ignore[arg-type]
            allowed=PDF,
            max_bytes=BRIEFKOPF_MAX_BYTES,
            bezeichnung="Briefkopf-Datei",
        )
    except ValidationError as fehler:
        raise CommandError.rule(" ".join(fehler.messages), "pdf_file") from fehler
    return File(datei, name=PurePosixPath(str(angabe["name"]).replace("\\", "/")).name or "Briefkopf.pdf")


def _briefkopf_werte(kontext: Kontext) -> dict[str, Any]:
    inhalt = kontext.inhalt
    werte: dict[str, Any] = _texte(kontext, "name", "description", "sender_line", "address_block", "footer_text")
    for feld in ("kind", *_BRIEFKOPF_ZAHLEN):
        if feld in inhalt:
            werte[feld] = inhalt[feld]
    for feld in ("header_logo_enabled", "accent_color_enabled", "is_default"):
        if feld in inhalt:
            werte[feld] = bool(inhalt[feld])
    if "font_family" in inhalt:
        werte["font_family"] = schriften.aufloesen(inhalt["font_family"]).name
    return werte


def _nur_ein_standardbriefkopf(kontext: Kontext) -> None:
    OrganizationLetterhead.objects.filter(organization=kontext.organization, is_default=True).update(is_default=False)


@befehl(BRIEFKOPF_ANLEGEN, recht=RECHT)
def briefkopf_anlegen(kontext: Kontext) -> HandlerResult:
    """Briefkopf anlegen: PDF (Datei als Anlage) oder generiert aus den Angaben und dem Logo der Organisation."""
    werte = {"kind": "pdf", **_briefkopf_werte(kontext)}
    if not werte.get("name"):
        raise CommandError.rule(NAME_FEHLT, "name")
    datei = _pdf(kontext) if werte["kind"] == "pdf" else None
    if werte["kind"] == "pdf" and datei is None:
        raise CommandError.rule(PDF_FEHLT, "pdf_file")
    if werte.get("is_default"):
        _nur_ein_standardbriefkopf(kontext)
    if "font_family" not in werte:
        werte["font_family"] = schriften.aufloesen("").name
    briefkopf = OrganizationLetterhead.objects.create(organization=kontext.organization, pdf_file=datei, **werte)
    kontext.protokoll("create", briefkopf)
    return kontext.quittung(briefkopf)


@befehl(BRIEFKOPF_AENDERN, recht=RECHT)
def briefkopf_aendern(kontext: Kontext) -> HandlerResult:
    """Briefkopf ändern; nur die genannten Felder, eine neue PDF-Datei ersetzt die bisherige."""
    briefkopf: OrganizationLetterhead = kontext.hole(
        OrganizationLetterhead, kontext.inhalt["letterhead"], meldung=BRIEFKOPF_UNBEKANNT, sperren=True
    )
    werte = _briefkopf_werte(kontext)
    if "name" in werte and not werte["name"]:
        raise CommandError.rule(NAME_FEHLT, "name")
    datei = _pdf(kontext)
    if datei is not None:
        briefkopf.pdf_file = datei
    if werte.get("kind", briefkopf.kind) == "pdf" and not briefkopf.pdf_file:
        raise CommandError.rule(PDF_FEHLT, "pdf_file")
    if werte.get("is_default") and not briefkopf.is_default:
        _nur_ein_standardbriefkopf(kontext)
    for feld, wert in werte.items():
        setattr(briefkopf, feld, wert)
    briefkopf.save()
    kontext.protokoll("update", briefkopf, felder=sorted(set(werte) | ({"pdf_file"} if datei else set())))
    return kontext.quittung(briefkopf)


@befehl(BRIEFKOPF_LOESCHEN, recht=RECHT)
def briefkopf_loeschen(kontext: Kontext) -> HandlerResult:
    """Briefkopf löschen, wenn kein Dokument und keine Vorlage ihn nutzt."""
    briefkopf: OrganizationLetterhead = kontext.hole(
        OrganizationLetterhead, kontext.inhalt["letterhead"], meldung=BRIEFKOPF_UNBEKANNT, sperren=True
    )
    if (
        Motion.objects.filter(letterhead=briefkopf).exists()
        or MotionTemplate.objects.filter(letterhead=briefkopf).exists()
    ):
        raise CommandError.of(
            409, "in-verwendung", f"Briefkopf '{briefkopf.name}' wird noch verwendet und kann nicht gelöscht werden."
        )
    quittung = kontext.quittung(briefkopf)
    kontext.protokoll("delete", briefkopf)
    briefkopf.delete()
    return quittung
