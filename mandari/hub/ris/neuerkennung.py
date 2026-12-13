# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Neuerkennung kaputter Texte aus dem Bestand (Issue #940, Suche Stufe 2): Befehl ``texte_pruefen`` und Zeitplan
``texte_pruefen``.

Ein Teil der erkannten Texte ist erkennbar kaputt (``mandari_dokumente.textpruefung``: fast leer, falsche Kodierung,
Zeichensalat), und die Suche findet darin nichts. ``pruefen`` liest erledigte Texte abgelegter Dateien schrittweise
(aufsteigend nach Kennung, weiter beim Stand des letzten Laufs, ``Textpruefstand``) und fordert für betroffene die
Neuerkennung an, auf demselben Weg wie ``extract_texts --reprocess``: Version ``0`` (``erkennung.VERSION_REQUESTED``),
der bisherige Text bleibt stehen, bis der neue gespeichert ist.

**Außerhalb der Hauptlast:**

- Der Zeitplan ``texterkennung_einplanen`` plant angeforderte Dateien je Quelle erst nach den wartenden ein, in den
  Grenzen der Warteschlangen (``TEXT_LAYER_QUEUE_DEPTH``, ``TEXT_EXTRACTION_QUEUE_DEPTH``).
- Obergrenze: Höchstens ``offen`` von dieser Prüfung angeforderte Neuerkennungen stehen aus (Version ``0``, auch
  während die Erkennung läuft). Ein Lauf fordert nur so viele an, wie darunter frei sind, und prüft höchstens
  ``max_pruefen`` Dateien. Zählen und Anfordern laufen unter einer gemeinsamen Sperre (``pg_advisory_xact_lock``):
  Zwei gleichzeitige Läufe, auch für verschiedene Kommunen, teilen sich das freie Kontingent.
- Gelesen wird je Datei nur der Anfang des Texts (``textpruefung.MAX_PRUEFZEICHEN``) und seine Länge, in Abschnitten.

**Nur, was die Kette ändern kann:** Falsche Kodierung und Zeichensalat nur mit ``TEXT_EXTRACTION_BEREINIGEN`` (sonst
lieferte die Erkennung denselben Text) und nicht für Texte, die schon aus dem Bild erkannt sind; „fast leer“ nur bei
PDFs mit Seitenzahl, deren Text nicht schon aus dem Bild stammt. Je Datei und Inhalt (SHA-256) genau einmal
(``TextNeuerkennung``): Auch wenn die neue Erkennung nicht besser ist, entsteht keine Schleife.

**Suchindex:** Die Kette speichert bedingt und meldet in derselben Transaktion ``ris.file.text_extracted`` und, wenn
sich der Text ändert, ``ris.file.changed`` mit ``enriched`` (``hub.ris.anreicherung``). Das Abonnement ``suchindex``
baut daraufhin Datei und Vorgang neu, wie bei jeder anderen Texterkennung.
"""

from __future__ import annotations

import uuid
from collections import Counter
from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import Any, Final

from django.conf import settings
from django.db import connection, transaction
from django.db.models import Q
from django.db.models.functions import Length, Substr
from mandari_dokumente import OCR_METHODS, PDF_MIME_TYPES, textpruefung

from insight_core.models import OParlFile, TextNeuerkennung, Textpruefstand
from insight_core.services.text_extraction_job import runner_is_worker

from . import abruf, erkennung

#: Name des Stands für den ganzen Bestand (``Textpruefstand``); je Kommune ``kommune:<uuid>``
BESTAND: Final = "bestand"
#: Dateien je Abfrage
ABSCHNITT: Final = 500
#: Gemeinsame Sperre für Zählen und Anfordern (``pg_advisory_xact_lock``)
SPERRE: Final = "hub.ris.neuerkennung.kontingent"

#: Ergebnis je Grund ohne Anforderung
OHNE_SCHALTER: Final = "ohne_schalter"
SCHON_AUS_DEM_BILD: Final = "schon_aus_dem_bild"
KEIN_PDF: Final = "kein_pdf"


@dataclass
class Pruefung:
    """Ergebnis eines Laufs (``pruefen``); nur Zahlen."""

    geprueft: int = 0
    #: Befunde je Grund (``textpruefung.GRUENDE``)
    befunde: Counter[str] = field(default_factory=Counter)
    #: angeforderte (bzw. im Probelauf anzufordernde) Neuerkennungen je Grund
    angefordert: Counter[str] = field(default_factory=Counter)
    #: Befunde ohne Anforderung je Ursache (``OHNE_SCHALTER``, ``SCHON_AUS_DEM_BILD``, ``KEIN_PDF``)
    ohne_wirkung: Counter[str] = field(default_factory=Counter)
    #: Befunde, deren Inhalt schon einmal angefordert war
    schon_angefordert: int = 0
    #: Befunde, für die unter der Obergrenze kein Platz mehr war (ein späterer Lauf prüft sie wieder)
    ueber_grenze: int = 0
    #: ausstehende Neuerkennungen vor dem Lauf und die Obergrenze
    offen: int = 0
    grenze: int = 0
    #: geprüft bis zu dieser Kennung; ``durchlauf_beendet``: danach geht es von vorn los
    bis: uuid.UUID | None = None
    durchlauf_beendet: bool = False


def offen_grenze() -> int:
    """Obergrenze ausstehender Neuerkennungen (``TEXT_NEUERKENNUNG_OFFEN``; 0 = der Zeitplan läuft nicht)."""
    return max(0, int(getattr(settings, "TEXT_NEUERKENNUNG_OFFEN", 0)))


def pruefen_je_lauf() -> int:
    """So viele Dateien prüft ein Lauf des Zeitplans höchstens (``TEXT_NEUERKENNUNG_PRUEFEN``)."""
    return max(1, int(getattr(settings, "TEXT_NEUERKENNUNG_PRUEFEN", 20000)))


def ausstehend() -> int:
    """
    Von dieser Prüfung angeforderte Neuerkennungen, die noch nicht abgeschlossen sind: Version ``0``, wartend
    (``completed``) oder gerade in der Erkennung (``processing``). Gezählt über das Protokoll ``TextNeuerkennung``,
    nicht über alle Dateien (die Spalte der Version hat keinen Index).
    """
    angefordert = TextNeuerkennung.objects.filter(file__isnull=False).values("file_id")
    return OParlFile.objects.filter(
        pk__in=angefordert,
        text_extraction_status__in=(erkennung.COMPLETED, erkennung.PROCESSING),
        text_extraction_version=erkennung.VERSION_REQUESTED,
    ).count()


def _kontingent_sperren() -> None:
    """Zählen und Anfordern aller Läufe nacheinander, bis die Transaktion endet (nur PostgreSQL)."""
    if connection.vendor == "postgresql":
        with connection.cursor() as cursor:
            cursor.execute("SELECT pg_advisory_xact_lock(hashtextextended(%s, 0))", [SPERRE])


def _ist_pdf(mime_type: str | None, file_name: str | None) -> bool:
    mime = (mime_type or "").split(";")[0].strip().lower()
    return mime in PDF_MIME_TYPES or (file_name or "").lower().endswith(".pdf")


def _ohne_wirkung(grund: str, methode: str, ist_pdf: bool, bereinigt: bool) -> str | None:
    """Warum eine Neuerkennung bei diesem Befund nichts änderte; ``None``, wenn sie etwas ändern kann."""
    if grund == textpruefung.FAST_LEER:
        if not ist_pdf:
            return KEIN_PDF
        return SCHON_AUS_DEM_BILD if methode in OCR_METHODS else None
    if not bereinigt:
        return OHNE_SCHALTER
    return SCHON_AUS_DEM_BILD if methode in OCR_METHODS else None


def _bestand(body_id: Any) -> Any:
    """Erledigte Texte abgelegter Dateien, deren Neuerkennung nicht schon angefordert ist."""
    basis = OParlFile.objects.filter(
        abruf.not_excluded_q(), local_status=abruf.OK, text_extraction_status=erkennung.COMPLETED
    ).exclude(erkennung.outdated_q())
    return basis.filter(body_id=body_id) if body_id is not None else basis


def _stand_name(body_id: Any) -> str:
    return f"kommune:{body_id}" if body_id is not None else BESTAND


def pruefen(
    *,
    max_pruefen: int,
    grenze: int,
    body_id: Any = None,
    gruende: Iterable[str] = textpruefung.GRUENDE,
    ausfuehren: bool = True,
    von_vorn: bool = False,
) -> Pruefung:
    """
    Höchstens ``max_pruefen`` erledigte Texte ab dem gespeicherten Stand prüfen und für Befunde aus ``gruende`` die
    Neuerkennung anfordern, solange weniger als ``grenze`` ausstehen. Im Probelauf (``ausfuehren=False``) ändert sich
    nichts, auch der Stand nicht.
    """
    gewaehlt = frozenset(gruende)
    bereinigt = erkennung.bereinigen()
    name = _stand_name(body_id)
    stand = None if von_vorn else Textpruefstand.objects.filter(name=name).first()
    ergebnis = Pruefung(offen=ausstehend(), grenze=max(0, grenze))
    frei = max(0, ergebnis.grenze - ergebnis.offen)
    cursor: uuid.UUID | None = stand.bis if stand is not None else None
    bestand = _bestand(body_id)

    while ergebnis.geprueft < max_pruefen:
        menge = min(ABSCHNITT, max_pruefen - ergebnis.geprueft)
        abschnitt = bestand.filter(pk__gt=cursor) if cursor is not None else bestand
        zeilen = list(
            abschnitt.order_by("pk")
            .annotate(probe=Substr("text_content", 1, textpruefung.MAX_PRUEFZEICHEN), laenge=Length("text_content"))
            .values_list(
                "pk", "sha256_hash", "page_count", "mime_type", "file_name", "text_extraction_method", "probe", "laenge"
            )[:menge]
        )
        if not zeilen:
            ergebnis.durchlauf_beendet = True
            cursor = None
            break
        cursor = zeilen[-1][0]
        ergebnis.geprueft += len(zeilen)
        kandidaten: list[tuple[Any, str, textpruefung.Befund]] = []
        for pk, sha256, seiten, mime, dateiname, methode, probe, laenge in zeilen:
            ist_pdf = _ist_pdf(mime, dateiname)
            befund = textpruefung.befund(
                probe or "", seiten=seiten if ist_pdf else None, zeichen_gesamt=int(laenge or 0)
            )
            if befund is None or befund.grund not in gewaehlt:
                continue
            ergebnis.befunde[befund.grund] += 1
            ursache = _ohne_wirkung(befund.grund, str(methode or ""), ist_pdf, bereinigt)
            if ursache is not None:
                ergebnis.ohne_wirkung[ursache] += 1
                continue
            kandidaten.append((pk, sha256 or "", befund))
        if kandidaten:
            frei -= _anfordern(kandidaten, frei, ergebnis, ausfuehren=ausfuehren)
        if len(zeilen) < menge:
            ergebnis.durchlauf_beendet = True
            cursor = None
            break

    ergebnis.bis = cursor
    if ausfuehren:
        neu, _ = Textpruefstand.objects.get_or_create(name=name)
        neu.bis = cursor
        if ergebnis.durchlauf_beendet:
            neu.durchlaeufe += 1
        neu.save()
    return ergebnis


def _anfordern(
    kandidaten: list[tuple[Any, str, textpruefung.Befund]], frei: int, ergebnis: Pruefung, *, ausfuehren: bool
) -> int:
    """
    Neuerkennung für Kandidaten anfordern, deren Inhalt noch nicht angefordert war; Rückgabe: Zahl der Anforderungen.

    ``frei`` gilt nur im Probelauf. Beim Anfordern zählt ``ausstehend`` unter der gemeinsamen Sperre neu, die Grenze ist
    ``ergebnis.grenze``.
    """
    bekannt = {
        (datei, sha256)
        for datei, sha256 in TextNeuerkennung.objects.filter(file_id__in=[pk for pk, _s, _b in kandidaten]).values_list(
            "file_id", "sha256"
        )
    }
    neue = []
    for pk, sha256, befund in kandidaten:
        if (pk, sha256) in bekannt:
            ergebnis.schon_angefordert += 1
        else:
            neue.append((pk, sha256, befund))
    if not neue:
        return 0
    if not ausfuehren:
        auswahl = neue[: max(0, frei)]
        ergebnis.ueber_grenze += len(neue) - len(auswahl)
        for _pk, _sha256, befund in auswahl:
            ergebnis.angefordert[befund.grund] += 1
        return len(auswahl)
    angefordert = 0
    with transaction.atomic():
        _kontingent_sperren()
        frei = max(0, ergebnis.grenze - ausstehend())
        for nummer, (pk, sha256, befund) in enumerate(neue):
            if angefordert >= frei:
                ergebnis.ueber_grenze += len(neue) - nummer
                break
            # Bedingt: nur, solange Inhalt und Stand noch die geprüften sind
            bedingung = Q(pk=pk, text_extraction_status=erkennung.COMPLETED) & (
                Q(sha256_hash=sha256) if sha256 else Q(sha256_hash__isnull=True) | Q(sha256_hash="")
            )
            if (
                not OParlFile.objects.filter(bedingung)
                .exclude(erkennung.outdated_q())
                .update(text_extraction_version=erkennung.VERSION_REQUESTED)
            ):
                continue
            TextNeuerkennung.objects.create(file_id=pk, sha256=sha256, grund=befund.grund, wert=befund.wert)
            ergebnis.angefordert[befund.grund] += 1
            angefordert += 1
    return angefordert


def zeitplan() -> int:
    """
    Zeitplan ``texte_pruefen`` (nur mit ``TEXT_EXTRACTION_RUNNER=worker`` und ``TEXT_NEUERKENNUNG_OFFEN`` > 0):
    ein Lauf über ``TEXT_NEUERKENNUNG_PRUEFEN`` Dateien. Rückgabe: Zahl der Anforderungen.
    """
    grenze = offen_grenze()
    if grenze <= 0 or not runner_is_worker():
        return 0
    return sum(pruefen(max_pruefen=pruefen_je_lauf(), grenze=grenze).angefordert.values())
