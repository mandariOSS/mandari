# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Vorlage aus einem Dokument (Issue #1600): Aus einem übernommenen PDF, etwa einem gemeinsamen Antrag mit den Logos der
Koalition, entsteht eine Vorlage der Organisation samt Briefpapier.

- **Text:** Der gespeicherte Text des Dokuments wird der vorausgefüllte Inhalt der Vorlage, mit seinen Satzmaßen.
- **Briefpapier:** Ein dokumenteigenes Briefpapier (Hintergrund des Originals: Logos, Kopf, Fuß) wird als Briefpapier
  der Organisation kopiert, mit den Maßen des Satzes. Textzeilen darin, die nur zum Original gehören (Nummer des
  Antrags), lassen sich weglassen. Ein Briefpapier der Organisation nutzt die Vorlage unverändert; Briefpapier anderer
  Organisationen nie.

Aufgerufen vom Befehl ``work.template.create_from_document`` (``apps/work/befehle/dokumente.py``), der Rechte und Zugriff prüft.
"""

from __future__ import annotations

import copy
import re
import uuid
from collections.abc import Iterable
from typing import Any, cast

from django.core.files.base import ContentFile

from . import pdf_treu
from .models import Motion, MotionTemplate, OrganizationLetterhead

#: Größe eines Briefpapiers, das gelesen wird (wie ``pdf_bilder.MAX_EMBEDDED_BYTES``)
MAX_BRIEFPAPIER_BYTES = 30 * 1024 * 1024

#: Vermerke der Verwaltung im Kopf eines Antrags: Bezeichnung mit Nummer („Antrag an den Rat Nr. A-R/0067/2026“,
#: „Vorlagen-Nr.“, „Drucksache“), Aktenzeichen, Eingangsvermerk. Die Verwaltung ergänzt sie beim Eingang; in einer
#: Vorlage stünden sie falsch.
_VERMERK_WORT = re.compile(
    r"\b(?:Antrag|Anfrage|Anregung|Vorlage|Beschlussvorlage|Drucksache|Mitteilung)\b[^\n]{0,40}?\bNr\b\.?"
    r"|\b(?:Vorlagen|Antrags|Drucksachen|Anfrage)-?(?:Nr\b\.?|nummer\b)"
    r"|\bDrucksache\b|\bAz\.|\bAktenzeichen\b|\bEingang\b|\bEingegangen\b",
    re.IGNORECASE,
)
#: Nummer im Stil der Ratsinformationssysteme: „A-R/0067/2026“, „V/0592/2026“, „SV/123/2025“
_VERMERK_NUMMER = re.compile(r"\b[A-Z]{1,4}(?:-[A-Z]{1,4})?/\d{2,5}/\d{2,4}\b")


def verwaltungsvermerk(text: str) -> bool:
    """Ist die Zeile ein Vermerk der Verwaltung (Antragsnummer, Aktenzeichen, Eingang)? Dann gehört sie nicht in eine
    Vorlage; der Dialog wählt sie vorab ab."""
    return bool(_VERMERK_WORT.search(text) or _VERMERK_NUMMER.search(text))


def eigenes_briefpapier(dokument: Motion) -> OrganizationLetterhead | None:
    """Das dokumenteigene Briefpapier des Dokuments, wenn es eines nutzt (#1600)."""
    briefpapier = dokument.letterhead
    if briefpapier is None or briefpapier.dokument_id != dokument.pk or not briefpapier.pdf_file:
        return None
    return briefpapier


def briefpapier_lesen(briefpapier: OrganizationLetterhead) -> bytes:
    """Datei des Briefpapiers; ist sie größer als ``MAX_BRIEFPAPIER_BYTES``, ein Byte mehr (zum Erkennen)."""
    with briefpapier.pdf_file.open("rb") as datei:
        return bytes(datei.read(MAX_BRIEFPAPIER_BYTES + 1))


def briefpapier_texte(dokument: Motion) -> list[str]:
    """Textzeilen im dokumenteigenen Briefpapier (zum Abwählen beim Speichern als Vorlage); leer ohne eines."""
    briefpapier = eigenes_briefpapier(dokument)
    if briefpapier is None:
        return []
    daten = briefpapier_lesen(briefpapier)
    if len(daten) > MAX_BRIEFPAPIER_BYTES:
        return []
    try:
        return pdf_treu.hintergrund_texte(daten)
    except Exception:
        # Ein unlesbares Briefpapier verhindert die Vorlage nicht; dann gibt es nur nichts abzuwählen
        return []


def briefpapier_texte_fuer_dialog(dokument: Motion) -> list[dict[str, object]]:
    """Textzeilen des Briefpapiers für den Dialog „Als Vorlage speichern“, Vermerke der Verwaltung gekennzeichnet."""
    return [{"text": text, "vermerk": verwaltungsvermerk(text)} for text in briefpapier_texte(dokument)]


def briefpapier_uebernehmen(
    quelle: OrganizationLetterhead, *, name: str, weglassen: Iterable[str] = ()
) -> OrganizationLetterhead:
    """Kopie eines dokumenteigenen Briefpapiers als Briefpapier der Organisation, ohne die Textzeilen ``weglassen``."""
    daten = briefpapier_lesen(quelle)
    if len(daten) > MAX_BRIEFPAPIER_BYTES:
        raise ValueError("Briefpapier zu groß")
    texte = {" ".join(text.split()) for text in weglassen if text.strip()}
    if texte:
        daten = pdf_treu.ohne_texte(daten, texte)
    neu = OrganizationLetterhead(
        organization=quelle.organization,
        name=name[:200],
        description="Aus dem Briefpapier eines übernommenen Dokuments.",
        kind="pdf",
        content_margin_top=quelle.content_margin_top,
        content_margin_bottom=quelle.content_margin_bottom,
        content_margin_left=quelle.content_margin_left,
        content_margin_right=quelle.content_margin_right,
        font_family=quelle.font_family,
        font_size=quelle.font_size,
        satz=copy.deepcopy(quelle.satz) if quelle.satz else {},
        is_default=False,
        is_active=True,
    )
    neu.pdf_file.save(f"briefpapier-{uuid.uuid4().hex[:12]}.pdf", ContentFile(daten), save=False)
    neu.save()
    return neu


def aus_dokument(
    dokument: Motion,
    *,
    name: str,
    briefpapier_name: str = "",
    weglassen: Iterable[str] = (),
) -> MotionTemplate:
    """
    Vorlage der Organisation aus dem Dokument: sein gespeicherter Text und sein Briefpapier (siehe Moduldokumentation).

    Läuft in der Transaktion des Befehls; die kopierte Datei des Briefpapiers bleibt bei einem späteren Fehler liegen
    wie jede hochgeladene Datei.
    """
    briefpapier: OrganizationLetterhead | None = dokument.letterhead
    eigenes = eigenes_briefpapier(dokument)
    if eigenes is not None:
        briefpapier = briefpapier_uebernehmen(eigenes, name=briefpapier_name or name, weglassen=weglassen)
    elif briefpapier is not None and (
        briefpapier.organization_id != dokument.organization_id or briefpapier.dokument_id
    ):
        briefpapier = None
    return MotionTemplate.objects.create(
        organization=dokument.organization,
        name=name[:200],
        description="Aus einem Dokument gespeichert.",
        letterhead=briefpapier,
        content_template=cast(Any, dokument).get_content_decrypted() or "",
    )
