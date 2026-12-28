# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Gespeicherte KI-Zusammenfassungen der Vorgänge (``OParlPaper.summary``) beim Eigentümer des RIS-Bestands.

Erzeugt werden Zusammenfassungen auf Abruf (``insight_ai.services.summarizer``) und, mit der Claude API, vorab im
Message Batch (``insight_ai.services.zusammenfassung_batch``: Auswahl ``fuer_tagesbatch`` und ``tagesbatch_wartet``,
Übernahme ``speichern``); verworfen werden sie, wenn sich ihre Grundlage ändert: bei Rücknahme einer Anlage
(``SourceDeletionModel._forget_summaries``), im Löschabgleich (``file_reconcile``) und nach neuem Text einer Anlage
(Abonnement ``insight.zusammenfassung``, Issue #919). Abonnement und Batch liegen bei den KI-Funktionen und
schreiben über diese Funktionen, nicht selbst in den Bestand (``scripts/check_ris_access_ratchet.py``).

Mit der Zusammenfassung steht der Beratungsstand, den sie kannte (``OParlPaper.summary_stand``, Prüfsumme aus
``beratungsstand``, Issue #1257). Kommt danach ein Ergebnis hinzu (beschlossen, abgelehnt, vertagt …) oder ändert es
sich, ist sie veraltet (``veraltet``): Die Vorgangsseite sagt das, und der Batch erzeugt sie neu (Auswahl
``veraltete``, Übernahme mit ``speichern(..., ersetzt=...)``). Zusammenfassungen von vor #1257 haben keinen Stand;
sie gelten als veraltet, sobald der Vorgang ein Ergebnis hat.

Zusammenfassungen vor Prompt-Fassung 3 nennen oft den offenen Stand („am 25.11.2026 angesetzt“, „noch nicht beraten“).
Fand die Sitzung statt und blieb ihr Ergebnis aus, ändert sich die Prüfsumme nicht, der Satz ist aber falsch
(``ueberholt``, Issue #2028). Seite und Listen behandeln sie wie veraltete. Der Tagesbatch erzeugt sie nicht von selbst
neu, das macht ``manage.py zusammenfassungen_nachziehen --ueberholt`` (Auswahl ``ueberholte``).
"""

from __future__ import annotations

import hashlib
import re
import uuid
from collections.abc import Callable, Iterable, Mapping
from datetime import date, datetime
from typing import Any

from django.db import transaction
from django.db.models import Exists, OuterRef, Q, QuerySet
from django.utils import timezone

from hub.ris import anreicherung

from ..models import OParlAgendaItem, OParlConsultation, OParlFile, OParlPaper

#: Länge des gespeicherten Anbieterhinweises (``OParlPaper.summary_hinweis``)
HINWEIS_LAENGE = 300
#: Länge der Prüfsumme des Beratungsstands (``OParlPaper.summary_stand``)
STAND_LAENGE = 32
#: So viele Vorgänge prüft ``veraltete`` je Abfrage des Beratungsverlaufs
STAND_BLOCK = 500
#: Ab dieser Prompt-Fassung nennt eine Zusammenfassung den offenen Stand nicht mehr (``ueberholt``, Issue #2028)
OHNE_OFFENEN_STAND_AB_FASSUNG = 3

#: Satzende: Punkt, Ausrufe- oder Fragezeichen, Leerraum, Großbuchstabe
_SATZGRENZE = re.compile(r"(?<=[.!?])\s+(?=[A-ZÄÖÜ„])")
#: Teilsätze: In „Die Finanzierung der beschlossenen Sanierung steht aus“ ist nicht die Beratung offen
_TEILSATZ = re.compile(r"[,;:]\s")
#: Wort zum Gang der Beratung, nur ganz („beschlossen“, nicht „beschlossenen“) …
_BERATUNG = re.compile(
    r"\b(?:berät|beraten|(?:Beratungs|Sitzungs)?termine?|(?:Vor)?beratung(?:en)?|Beratungsergebnis(?:se)?"
    r"|Sitzung(?:en)?|Gremi\w*|Entscheidung(?:en)?|entschieden|(?:Rats)?beschluss|Beschlussfassung|beschlossen|Wahl(?:en)?|Abstimmung(?:en)?"
    r"|abgestimmt)\b",
    re.IGNORECASE,
)
_ANGESETZT = re.compile(r"\bangesetzt\b", re.IGNORECASE)
#: … und ein Wort, das ihn im selben Teilsatz als offen beschreibt
_OFFEN = re.compile(r"\bnoch nicht\b|\bnoch kein|\b(?:steht|stehen)\b.{0,60}\baus\b", re.IGNORECASE)
#: „Ein Ergebnis ist noch nicht veröffentlicht“: stimmt, solange keine weitere Beratung stattfand
_ERGEBNIS_OFFEN = re.compile(r"\bErgebnis\w*\b.{0,60}\bnoch nicht\b|\bnoch kein\w* Ergebnis", re.IGNORECASE)
#: „Der Rat entscheidet am 09.12.2026“, „soll in der Sitzung am …“: falsch, sobald an diesem Tag beraten wurde. Nicht
#: „Die Satzung soll am … in Kraft treten“
_KUENFTIG = re.compile(
    r"\b(?:entscheidet|(?<!zu )entscheiden|berät|beschließt|befasst sich)\b"
    r"|\bsoll(?:en)?\b.*\b(?:(?:beraten|beschließen|abstimmen|befassen|\w*sitzung am)\b"
    r"|(?:entschieden|beschlossen|abgestimmt) werden\b|\w*beschluss\b.*\bfassen\b)"
    r"|\b(?:entschieden|beschlossen|abgestimmt) werden soll|\b\w*sitzung am\b.*\bsoll(?:en)?\b",
    re.IGNORECASE,
)
#: Datum, das die Zusammenfassung nennt; nicht „der Beschluss vom 01.12.2026“
_DATUM = re.compile(r"(?<!\d)(?<!\bvom )(\d{1,2})\.(\d{1,2})\.(\d{4})(?!\d)")


def discard_for_files(file_ids: Iterable[uuid.UUID], *, dry_run: bool = False) -> int:
    """
    Verwirft die Zusammenfassungen der Vorgänge dieser Dateien; Rückgabe: ihre Zahl (mit ``dry_run`` nur gezählt).

    Dateien ohne Vorgang (Sitzungsdokumente), unbekannte Kennungen und Vorgänge ohne Zusammenfassung zählen nicht.
    Ein ``UPDATE`` je Aufruf; idempotent.
    """
    kennungen = list(file_ids)
    if not kennungen:
        return 0
    vorgaenge = OParlFile.objects.filter(pk__in=kennungen, paper_id__isnull=False).values("paper_id")
    # Mit der Zusammenfassung verfällt der Finanzcheck (Issue #1513): Er liest denselben Text
    betroffen = OParlPaper.objects.filter(pk__in=vorgaenge).filter(
        Q(summary__isnull=False) | Q(finanzcheck__isnull=False)
    )
    if dry_run:
        return betroffen.count()
    with transaction.atomic():
        mit_zusammenfassung = list(
            betroffen.select_for_update().filter(summary__isnull=False).values_list("pk", flat=True)
        )
        anzahl = betroffen.update(
            summary=None,
            summary_hinweis="",
            summary_einfach=None,
            summary_stand="",
            summary_prompt_fassung=0,
            finanzcheck=None,
        )
        # ``mandari:summary`` entfällt in der Ausgabe (Issue #1229); der Finanzcheck steht nicht darin
        anreicherung.papers(mit_zusammenfassung, anreicherung.SUMMARY_FIELDS)
    return anzahl


# =============================================================================
# Beratungsstand der Zusammenfassung (Issue #1257)
# =============================================================================


def _tag(zeitpunkt: datetime | None) -> str:
    if zeitpunkt is None:
        return ""
    return (timezone.localtime(zeitpunkt) if timezone.is_aware(zeitpunkt) else zeitpunkt).date().isoformat()


def beratungsstand(schritte: Iterable[Any], *, now: datetime | None = None) -> str:
    """
    Prüfsumme des öffentlich bekannten Beratungsstands eines Vorgangs; leer, solange kein Ergebnis bekannt ist.

    ``schritte``: Beratungsverlauf nur mit öffentlichen Angaben (``hub.ris.selectors.public_consultation_history``).
    Es zählen die Ergebnisse öffentlicher Tagesordnungspunkte mit Sitzungstag und vergangene nichtöffentliche
    Beratungen (ohne Ergebnis, das ist nicht öffentlich). Termine, Gremiennamen, Reihenfolge und Leerraum zählen
    nicht: Ein neuer Termin macht eine Zusammenfassung nicht falsch, ein Ergebnis schon. Abgesagte Sitzungen zählen
    nicht (wie im Stand-Satz, ``paper_status``).
    """
    jetzt = now or timezone.now()
    zeilen: set[str] = set()
    for schritt in schritte:
        if schritt.cancelled:
            continue
        if schritt.public:
            ergebnis = " ".join(str(schritt.result or "").split()).casefold()
            if ergebnis:
                zeilen.add(f"{_tag(schritt.date)}|{ergebnis}")
        elif schritt.date is not None and schritt.date <= jetzt:
            zeilen.add(f"{_tag(schritt.date)}|nichtöffentlich beraten")
    if not zeilen:
        return ""
    return hashlib.sha256("\n".join(sorted(zeilen)).encode()).hexdigest()[:STAND_LAENGE]


def beratungsstaende(vorgang_ids: Iterable[Any], *, now: datetime | None = None) -> dict[Any, str]:
    """Beratungsstand je Vorgang (``beratungsstand``) in einer Abfrage; Vorgänge ohne Beratung fehlen (Stand leer)."""
    from hub.ris.selectors import public_consultation_history

    return {
        kennung: beratungsstand(schritte, now=now)
        for kennung, schritte in public_consultation_history(vorgang_ids).items()
    }


def _tage(text: str) -> set[str]:
    """Tage (ISO), die der Text nennt."""
    return {f"{jahr}-{int(monat):02d}-{int(tag):02d}" for tag, monat, jahr in _DATUM.findall(text)}


def _offener_stand(text: str) -> list[tuple[str, set[str]]]:
    """
    Aussagen der Zusammenfassung, die den Gang der Beratung als offen beschreiben, mit den Tagen, die sie nennen:
    Art ``angesetzt`` („noch nicht beraten“, „am … angesetzt“), ``ergebnis`` („Ergebnis noch nicht veröffentlicht“)
    oder ``termin`` („entscheidet am …“).
    """
    aussagen = []
    for satz in _SATZGRENZE.split(text or ""):
        tage = _tage(satz)
        if _ERGEBNIS_OFFEN.search(satz):
            aussagen.append(("ergebnis", tage))
            continue
        offen = []
        for teil in _TEILSATZ.split(satz):
            if _ANGESETZT.search(teil) and _BERATUNG.search(satz):
                offen.append(("angesetzt", _tage(teil) or tage))
            elif _OFFEN.search(teil) and _BERATUNG.search(teil):
                offen.append(("angesetzt", _tage(teil)))
        if not offen and tage and _KUENFTIG.search(satz):
            offen.append(("termin", tage))
        aussagen.extend(offen)
    return aussagen


def ueberholt(vorgang: OParlPaper, schritte: Iterable[Any], *, now: datetime | None = None) -> bool:
    """
    Beschreibt eine Zusammenfassung vor Prompt-Fassung 3 eine Beratung als offen, die inzwischen stattfand (#2028)?

    ``schritte``: Beratungsverlauf nur mit öffentlichen Angaben. Es zählen vergangene, nicht abgesagte Beratungen.
    „Noch nicht beraten“ und „angesetzt“ ohne Tag sind dann falsch, „am … angesetzt“, wenn an diesem Tag oder danach
    beraten wurde, „entscheidet am …“, wenn an diesem Tag beraten wurde, und „Ergebnis noch nicht veröffentlicht“,
    wenn der Satz die jüngste Beratung nicht nennt.
    """
    if int(vorgang.summary_prompt_fassung or 0) >= OHNE_OFFENEN_STAND_AB_FASSUNG:
        return False
    aussagen = _offener_stand(vorgang.summary or "")
    if not aussagen:
        return False
    jetzt = now or timezone.now()
    beraten = sorted(
        _tag(schritt.date) for schritt in schritte if schritt.date and schritt.date <= jetzt and not schritt.cancelled
    )
    if not beraten:
        return False
    return any(
        (art == "ergebnis" and beraten[-1] not in tage)
        or (art != "ergebnis" and not tage.isdisjoint(beraten))
        or (art == "angesetzt" and (not tage or max(tage) <= beraten[-1]))
        for art, tage in aussagen
    )


def nicht_aktuell(vorgaenge: Iterable[OParlPaper], *, now: datetime | None = None) -> set[Any]:
    """
    Kennungen der Vorgänge, deren gespeicherte Zusammenfassung nicht zum Beratungsstand passt: Sie kennt ein Ergebnis
    nicht (Prüfsumme) oder beschreibt eine vergangene Beratung als offen (``ueberholt``). Eine Abfrage für alle.
    """
    from hub.ris.selectors import public_consultation_history

    mit_text = [vorgang for vorgang in vorgaenge if vorgang.summary]
    if not mit_text:
        return set()
    jetzt = now or timezone.now()
    verlaeufe = public_consultation_history([vorgang.pk for vorgang in mit_text])
    return {
        vorgang.pk
        for vorgang in mit_text
        if (vorgang.summary_stand or "") != beratungsstand(verlaeufe.get(vorgang.pk, []), now=jetzt)
        or ueberholt(vorgang, verlaeufe.get(vorgang.pk, []), now=jetzt)
    }


def veraltet(vorgang: OParlPaper, *, now: datetime | None = None) -> bool:
    """Passt die gespeicherte Zusammenfassung nicht zum Beratungsstand (``nicht_aktuell``)? Ohne: ``False``."""
    return bool(nicht_aktuell([vorgang], now=now))


def _mit_moeglichem_stand() -> Q:
    """
    Vorfilter in der Datenbank für ``veraltete``: Vorgänge, die einen Beratungsstand haben können (Beratung mit
    Tagesordnungspunkt mit Ergebnis oder nichtöffentlich) oder einen gespeicherten haben (er kann wegfallen).
    """
    punkte = OParlAgendaItem.objects.filter(
        external_id=OuterRef("agenda_item_external_id"), deleted=False, meeting__deleted=False
    ).filter(Q(public=False) | (Q(result__isnull=False) & ~Q(result="")))
    beratungen = OParlConsultation.objects.filter(paper_id=OuterRef("pk"), deleted=False).filter(Exists(punkte))
    return Q(Exists(beratungen)) | ~Q(summary_stand="")


def _bestand(kommunen: Mapping[Any, date | None] | None, ab: date | None, ohne: Any) -> QuerySet[OParlPaper]:
    """
    Vorgänge mit Zusammenfassung, die neu erstellt werden dürfen, neueste zuerst (``veraltete``, ``ueberholte``).

    ``kommunen``: Kennung der Kommune → Stichtag (``None``: ohne Stichtag); ohne Angabe alle Kommunen. ``ab``: nur
    Vorgänge ab diesem Datum. Wie ``fuer_tagesbatch`` nur nicht gelöschte Vorgänge gelisteter Kommunen, deren
    Veröffentlichung weder pausiert noch zurückgenommen ist, und nur mit aktueller Anlage mit Text. ``ohne``:
    Kennungen von Vorgängen, die nicht in Frage kommen (Unterabfrage, etwa mit derselben Prompt-Fassung schon
    verworfene, #1271).
    """
    from insight_core import publication

    gesperrt = [
        uuid.UUID(kennung) for kennung, stand in publication.states().items() if stand.paused or stand.withdrawn
    ]
    auswahl = OParlPaper.objects.filter(
        summary__isnull=False, deleted=False, body__deleted=False, body__is_listed=True
    ).exclude(body_id__in=gesperrt)
    if kommunen is not None:
        bedingung = Q()
        for kommune, stichtag in kommunen.items():
            bedingung |= Q(body_id=kommune, date__gte=stichtag) if stichtag else Q(body_id=kommune)
        auswahl = auswahl.filter(bedingung)
    if ab is not None:
        auswahl = auswahl.filter(date__gte=ab)
    if ohne is not None:
        auswahl = auswahl.exclude(pk__in=ohne)
    mit_text = _aktuelle_dateien_mit_text().filter(paper_id=OuterRef("pk"))
    return (
        auswahl.filter(Exists(mit_text))
        .select_related("body", "body__source")
        .defer("raw_json", "summary_einfach")
        .order_by("-date", "-pk")
    )


def veraltete(
    kommunen: Mapping[Any, date | None] | None = None,
    *,
    limit: int,
    ab: date | None = None,
    now: datetime | None = None,
    ohne: Any = None,
) -> list[OParlPaper]:
    """
    Vorgänge, deren Zusammenfassung ein anderes Ergebnis kennt als das aktuelle, neueste zuerst, höchstens ``limit``:
    Tagesbatch und ``manage.py zusammenfassungen_nachziehen`` (Issue #1257). Auswahl wie ``_bestand``; der Stand wird
    blockweise berechnet (``STAND_BLOCK`` Vorgänge je Abfrage des Beratungsverlaufs).
    """
    if kommunen is not None and not kommunen:
        return []

    def pruefen(block: list[OParlPaper], jetzt: datetime) -> list[OParlPaper]:
        staende = beratungsstaende([vorgang.pk for vorgang in block], now=jetzt)
        return [vorgang for vorgang in block if (vorgang.summary_stand or "") != staende.get(vorgang.pk, "")]

    return _blockweise(_bestand(kommunen, ab, ohne).filter(_mit_moeglichem_stand()), pruefen, limit=limit, now=now)


def ueberholte(
    kommunen: Mapping[Any, date | None] | None = None,
    *,
    limit: int,
    ab: date | None = None,
    now: datetime | None = None,
    ohne: Any = None,
) -> list[OParlPaper]:
    """
    Vorgänge, deren Zusammenfassung eine vergangene Beratung als offen beschreibt (``ueberholt``, Issue #2028), neueste
    zuerst, höchstens ``limit``; nur für ``manage.py zusammenfassungen_nachziehen --ueberholt``. Auswahl wie
    ``_bestand``.
    """
    from hub.ris.selectors import public_consultation_history

    if kommunen is not None and not kommunen:
        return []

    def pruefen(block: list[OParlPaper], jetzt: datetime) -> list[OParlPaper]:
        mit_satz = [vorgang for vorgang in block if _offener_stand(vorgang.summary or "")]
        verlaeufe = public_consultation_history([vorgang.pk for vorgang in mit_satz]) if mit_satz else {}
        return [vorgang for vorgang in mit_satz if ueberholt(vorgang, verlaeufe.get(vorgang.pk, []), now=jetzt)]

    auswahl = _bestand(kommunen, ab, ohne).filter(summary_prompt_fassung__lt=OHNE_OFFENEN_STAND_AB_FASSUNG)
    return _blockweise(auswahl, pruefen, limit=limit, now=now)


def _blockweise(
    auswahl: QuerySet[OParlPaper],
    pruefen: Callable[[list[OParlPaper], datetime], list[OParlPaper]],
    *,
    limit: int,
    now: datetime | None,
) -> list[OParlPaper]:
    """Vorgänge der Auswahl, die ``pruefen`` behält, in ihrer Reihenfolge, höchstens ``limit``."""
    if limit <= 0:
        return []
    jetzt = now or timezone.now()
    treffer: list[OParlPaper] = []
    block: list[OParlPaper] = []
    for vorgang in auswahl.iterator(chunk_size=STAND_BLOCK):
        block.append(vorgang)
        if len(block) >= STAND_BLOCK:
            treffer.extend(pruefen(block, jetzt))
            block = []
            if len(treffer) >= limit:
                break
    if block:
        treffer.extend(pruefen(block, jetzt))
    return treffer[:limit]


def _aktuelle_dateien_mit_text() -> QuerySet[OParlFile]:
    """Anlagen, deren gespeicherter Text in eine Zusammenfassung einfließen darf (wie ``SummaryService``)."""
    return OParlFile.objects.filter(
        deleted=False, source_missing_since__isnull=True, text_content__isnull=False
    ).exclude(text_content="")


def kommune_finden(schluessel: str) -> Any:
    """
    Kommune zu Kennung (UUID) oder eindeutigem Teil des Namens (für ``manage.py tagesbatch``); ``LookupError``,
    wenn keine oder mehrere passen.
    """
    from ..models import OParlBody

    try:
        return OParlBody.objects.get(pk=uuid.UUID(schluessel), deleted=False)
    except (ValueError, OParlBody.DoesNotExist):
        pass
    treffer = list(OParlBody.objects.filter(name__icontains=schluessel, deleted=False)[:5])
    genau = [kommune for kommune in treffer if (kommune.name or "").casefold() == schluessel.casefold()]
    if len(genau) == 1:
        return genau[0]
    if len(treffer) != 1:
        namen = ", ".join(kommune.name or str(kommune.pk) for kommune in treffer) or "keine"
        raise LookupError(f"„{schluessel}“ passt nicht eindeutig: {namen}")
    return treffer[0]


def fuer_tagesbatch(kommunen: Mapping[Any, date], *, limit: int, ohne: Any = None) -> list[OParlPaper]:
    """
    Vorgänge ausgewählter Kommunen für den Tagesbatch (Issue #1220): neueste zuerst, höchstens ``limit``; nur ohne
    Zusammenfassung, nicht gelöscht, aus einer gelisteten Kommune, je Kommune ab ihrem Stichtag (``kommunen``: Kennung
    der Kommune → Datum) und mit mindestens einer aktuellen Anlage mit gespeichertem Text. Kommunen, deren
    Veröffentlichung pausiert oder zurückgenommen ist (``publication``), fallen heraus: Ihre Seiten antworten mit 503
    bzw. 410, also geht auch nichts an einen KI-Anbieter. Ohne Kommunen keine Vorgänge. Ob der Text aller
    Anlagen schon vorliegt, prüft ``tagesbatch_wartet`` je Vorgang. ``ohne``: Kennungen von Vorgängen, die nicht in
    Frage kommen (Unterabfrage, etwa mit derselben Prompt-Fassung schon verworfene, Issue #1271).
    """
    from insight_core import publication

    if not kommunen:
        return []
    gesperrt = [
        uuid.UUID(kennung) for kennung, stand in publication.states().items() if stand.paused or stand.withdrawn
    ]
    auswahl_kommunen = Q()
    for kommune, ab in kommunen.items():
        auswahl_kommunen |= Q(body_id=kommune, date__gte=ab)
    mit_text = _aktuelle_dateien_mit_text().filter(paper_id=OuterRef("pk"))
    auswahl = (
        OParlPaper.objects.filter(auswahl_kommunen)
        .filter(summary__isnull=True, deleted=False, body__deleted=False, body__is_listed=True)
        .filter(Exists(mit_text))
        .exclude(body_id__in=gesperrt)
        .select_related("body", "body__source")
        .order_by("-date", "-pk")
    )
    if ohne is not None:
        auswahl = auswahl.exclude(pk__in=ohne)
    return list(auswahl[: max(0, limit)])


#: Stände der Texterkennung, in denen der Text noch kommt
_TEXT_AUSSTEHEND = ("pending", "processing")
#: Inhalt abgelegt: Es fehlt nur noch die Erkennung (``hub.ris.abruf.OK``)
_ABGELEGT = "ok"
#: Von der Obergrenze des Dokument-Caches verdrängt: der Text kommt nicht von selbst (wie ``SummaryService``)
_VERDRAENGT = "evicted"
#: Fehlertexte eines gescheiterten Abrufs (``hub.ris.erkennung.DOWNLOAD_ERROR_PREFIX``): wird nachgearbeitet
_ABRUFFEHLER = "Download"

#: Gründe, aus denen ein Vorgang vor dem Tagesbatch wartet (``tagesbatch_wartet``)
WARTET_TEXTERKENNUNG = "texterkennung"
WARTET_ABRUF = "abruf"
WARTET_ABRUF_AUF_ANFORDERUNG = "abruf_auf_anforderung"
WARTET_VERORTUNG = "verortung"


def _abruf_wird_nachgearbeitet(paper: OParlPaper) -> bool:
    """Reiht die tägliche Nacharbeit gescheiterte Abrufe dieses Vorgangs noch neu ein (Alter des Vorgangs)?"""
    from datetime import timedelta

    from django.utils import timezone

    from hub.ris.erkennung import NACHARBEIT_TAGE

    tag = paper.date.date() if isinstance(paper.date, datetime) else paper.date
    if tag is None:
        return False
    return tag >= timezone.localdate() - timedelta(days=NACHARBEIT_TAGE)


def _nur_auf_anforderung(paper: OParlPaper) -> bool:
    """Holt die Quelle Anlagen nur, wenn eine Person sie öffnet (``file_downloads = "bei_bedarf"``, #1582)?"""
    from .file_cache import FILE_DOWNLOADS_KEY, FILE_DOWNLOADS_ON_DEMAND

    source = getattr(paper.body, "source", None) if paper.body_id else None
    config = getattr(source, "sync_config", None)
    return isinstance(config, dict) and config.get(FILE_DOWNLOADS_KEY) == FILE_DOWNLOADS_ON_DEMAND


def tagesbatch_wartet(paper: OParlPaper, *, verortung: bool) -> str:
    """
    Worauf ein Vorgang vor dem Tagesbatch noch wartet; leer: bereit (Texterkennung ist Pflicht, Issue #1220).

    - ``texterkennung``: Der Inhalt einer aktuellen Anlage ist abgelegt, ihre Erkennung steht aus oder läuft. Erkennt
      der OCR-Worker des Ingestors den Text (``TEXT_EXTRACTION_RUNNER=ingestor``), gilt das für jede Anlage mit
      ausstehender Erkennung: Er lädt sie selbst.
    - ``abruf``: Der Inhalt einer Anlage fehlt noch und kommt von selbst (``hub.ris.erkennung.abruf_wartet``): Der
      Abruf steht aus, läuft oder wird wiederholt, oder er ist gescheitert und die tägliche Nacharbeit versucht ihn
      noch (``missing``/``error`` höchstens 30 Tage nach der Erfassung, ``abrufe_nacharbeiten``), oder er wartet in
      derselben Frist auf eine Freigabe (``refused``). Dazu alte Erkennungsfehler „Download …“, solange der Vorgang
      höchstens ``hub.ris.erkennung.NACHARBEIT_TAGE`` alt ist.
    - ``abruf_auf_anforderung``: Die Quelle holt Anlagen nur, wenn eine Person sie öffnet (``file_downloads =
      "bei_bedarf"``, #1582); von selbst kommt der Text nicht. Hält auf, solange der Vorgang höchstens
      ``NACHARBEIT_TAGE`` alt ist.
    - ``verortung``: Mit ``verortung`` muss der automatische Verortungslauf nach dem letzten Text gelaufen sein, damit
      Claude die gefundenen Orte prüft und nicht einen alten Stand. Ist er älter, wird der Vorgang dafür wieder auf
      ``pending`` gesetzt (der Zeitplan ``verortung_automatisch`` holt ihn ab), außer die Orte stammen von der KI
      oder die KI fand keine (``no_locations``): Die ersetzte der automatische Lauf nicht, sie gelten als aktuell.

    Anlagen, die dauerhaft keinen Text liefern (zu groß, nicht unterstützt, unlesbar, von der Obergrenze verdrängt,
    in der Quelle gelöscht oder gesperrt, nicht abzulegen, aufgegebener Abruf), halten nichts auf.
    """
    from django.db.models import Max

    from hub.ris.erkennung import abruf_wartet

    from .text_extraction_job import runner_is_worker

    dateien = OParlFile.objects.filter(paper=paper, deleted=False, source_missing_since__isnull=True)
    offen = dateien.filter(text_extraction_status__in=_TEXT_AUSSTEHEND).exclude(local_status=_VERDRAENGT)
    if offen.filter(local_status=_ABGELEGT).exists() or (not runner_is_worker() and offen.exists()):
        return WARTET_TEXTERKENNUNG
    nachgearbeitet = _abruf_wird_nachgearbeitet(paper)
    if nachgearbeitet and _nur_auf_anforderung(paper) and offen.exists():
        return WARTET_ABRUF_AUF_ANFORDERUNG
    if abruf_wartet(offen) or (
        nachgearbeitet
        and dateien.filter(text_extraction_status="failed", text_extraction_error__startswith=_ABRUFFEHLER).exists()
    ):
        return WARTET_ABRUF
    if not verortung or paper.georef_status == "no_locations" or "ai" in (paper.georef_method or ""):
        return ""
    if paper.georef_status == "pending":
        return WARTET_VERORTUNG
    letzter_text = dateien.aggregate(letzter=Max("text_extracted_at"))["letzter"]
    if paper.georef_extracted_at is None or (letzter_text is not None and paper.georef_extracted_at < letzter_text):
        OParlPaper.objects.filter(pk=paper.pk).exclude(georef_status="pending").update(georef_status="pending")
        return WARTET_VERORTUNG
    return ""


def abrufe_nacharbeiten(kommunen: Mapping[Any, date]) -> int:
    """
    Am Abruf gescheiterte Anlagen der Kommunen im Tagesbatch zurück in die Dokumentkette
    (``hub.ris.erkennung.nacharbeiten`` mit Auswahl): alte Erkennungsfehler „Download …“ zurücksetzen, im Abrufweg
    gescheiterte (``missing``, ``error``) wieder fällig machen. Rückgabe: Zahl der Anlagen. Die KI-Funktionen laden
    selbst nichts (``insight_ai/tests/test_keine_dateien.py``), deshalb liegt der Aufruf hier.
    """
    from hub.ris.erkennung import NACH_ABRUF, NACH_ERKENNUNG, NACH_WARTET, nacharbeiten

    if not kommunen:
        return 0
    stand = nacharbeiten(ausfuehren=True, kommunen=kommunen)
    gesamt = stand.gesamt()
    return sum(gesamt.get(art, 0) for art in (NACH_ERKENNUNG, NACH_ABRUF, NACH_WARTET)) + stand.abruf_faellig.gesamt


def texterkennung_ausstehend(kommunen: Mapping[Any, date], *, limit: int, ocr: int) -> list[Any]:
    """
    Abgelegte Anlagen von Vorgängen der Kommunen im Tagesbatch, deren Erkennung aussteht, neueste zuerst: höchstens
    ``limit`` für die Textebene und ``ocr`` für die Erkennung aus dem Bild (``hub.ris.erkennung.tagesbatch_ausstehend``).
    Kandidaten für die Erkennung mit Vorrang (Issue #1220).
    """
    from hub.ris.erkennung import tagesbatch_ausstehend

    return tagesbatch_ausstehend(kommunen, limit=limit, ocr=ocr)


def gescheiterte_abrufe(kommune_id: Any, ab: date) -> dict[str, int]:
    """
    Anlagen von Vorgängen einer Kommune im Tagesbatch, deren Abruf gescheitert ist und deren Text deshalb fehlt, je
    Zustand (``missing``, ``error``, ``refused``), im Zeitraum der Nacharbeit (Ausgabe von ``manage.py tagesbatch
    liste``).
    """
    from hub.ris.erkennung import gescheiterte_abrufe as zaehlen

    return zaehlen({kommune_id: ab})


def vorgaenge(kennungen: Iterable[Any]) -> QuerySet[OParlPaper]:
    """Vorgänge zu diesen Kennungen (etwa aus einem Batch), mit Kommune und Quelle."""
    return OParlPaper.objects.filter(pk__in=list(kennungen)).select_related("body", "body__source")


def stichprobe(kommune_id: Any, *, anzahl: int, startwert: str, bis: date | None = None) -> list[OParlPaper]:
    """
    Feste Stichprobe zur Bewertung einer Prompt-Fassung (Issue #1271, ``manage.py zusammenfassung_stichprobe``):
    ``anzahl`` nicht gelöschte Vorgänge der Kommune mit aktueller Anlage mit Text, mit ``bis`` nur bis zu diesem Datum.

    Gewählt wird nach einer Prüfsumme aus ``startwert`` und Kennung: Dieselben Angaben ergeben dieselbe Stichprobe in
    derselben Reihenfolge. Ein neuer Vorgang kommt nur hinein, wenn seine Prüfsumme kleiner ist; mit ``bis`` nie.
    """
    if anzahl <= 0:
        return []
    mit_text = _aktuelle_dateien_mit_text().filter(paper_id=OuterRef("pk"))
    auswahl = OParlPaper.objects.filter(body_id=kommune_id, deleted=False).filter(Exists(mit_text))
    if bis is not None:
        auswahl = auswahl.filter(date__lte=bis)
    kennungen = sorted(
        auswahl.values_list("pk", flat=True),
        key=lambda kennung: hashlib.sha256(f"{startwert}:{kennung}".encode()).hexdigest(),
    )[:anzahl]
    gefunden = {vorgang.pk: vorgang for vorgang in vorgaenge(kennungen)}
    return [gefunden[kennung] for kennung in kennungen if kennung in gefunden]


def sperren(vorgang_id: Any) -> bool:
    """
    Sperrt die Zeile des Vorgangs bis zum Ende der laufenden Transaktion; ``False``, wenn es ihn nicht mehr gibt.

    Wer eine Zusammenfassung speichert, prüft unter dieser Sperre, ob der Vorgang und die verwendeten Anlagen noch
    gelten (Erstellung auf Abruf, ``insight_ai.services.summarizer``). Eine Rücknahme schreibt dieselbe Zeile, auch
    wenn noch keine Zusammenfassung da ist (``SourceDeletionModel._forget_summaries``): Ist sie abgeschlossen, sieht
    die Prüfung sie; läuft sie noch, wartet eine der beiden Seiten, und die Rücknahme verwirft am Ende auch eine
    eben gespeicherte Zusammenfassung. Nur innerhalb von ``transaction.atomic()`` aufrufen.

    ``FOR NO KEY UPDATE`` wie bei der Rücknahme (``hub.ris.retraction``): Das Schreiben der Rücknahme wartet darauf,
    das Einfügen einer Anlage oder Beratung zu diesem Vorgang nicht.
    """
    return (
        OParlPaper.objects.select_for_update(no_key=True).filter(pk=vorgang_id).values_list("pk", flat=True).first()
        is not None
    )


def speichern(
    vorgang_id: Any,
    zusammenfassung: str,
    hinweis: str,
    *,
    seit: datetime,
    dateien: Iterable[Any] = (),
    einfach: str = "",
    stand: str = "",
    ersetzt: str | None = None,
    prompt_fassung: int = 0,
) -> bool:
    """
    Speichert eine vorab erstellte Zusammenfassung, wenn sie noch passt; Rückgabe: gespeichert?

    Nicht gespeichert wird, wenn der Vorgang gelöscht ist oder schon eine Zusammenfassung hat, wenn eine der
    verwendeten Anlagen (``dateien``) inzwischen gelöscht oder in der Quelle verschwunden ist oder wenn seit ``seit``
    (Beginn der Erstellung) neuer Text zu einer Anlage vorliegt. Der Vorgang ist dabei gesperrt: Eine gleichzeitige
    Rücknahme wartet und verwirft die Zusammenfassung danach (``_forget_summaries``).

    ``stand``: Beratungsstand, den die neue Zusammenfassung kennt (``beratungsstand``). ``ersetzt``: Sie ersetzt eine
    veraltete Zusammenfassung mit diesem Stand (Issue #1257). Gespeichert wird dann nur, wenn die vorhandene noch
    diesen Stand hat (sonst hat sie inzwischen jemand neu erstellt) oder keine mehr da ist. ``prompt_fassung``:
    Fassung des Prompts, mit der sie entstand (Issue #1271).
    """
    datei_ids = [kennung for kennung in dateien if kennung]
    with transaction.atomic():
        vorgang = (
            OParlPaper.objects.select_for_update()
            .filter(pk=vorgang_id)
            .only("pk", "deleted", "summary", "summary_stand")
            .first()
        )
        if vorgang is None or vorgang.deleted:
            return False
        if vorgang.summary is not None and (ersetzt is None or (vorgang.summary_stand or "") != ersetzt):
            return False
        if (
            datei_ids
            and OParlFile.objects.filter(pk__in=datei_ids)
            .filter(Q(deleted=True) | Q(source_missing_since__isnull=False))
            .exists()
        ):
            return False
        if OParlFile.objects.filter(
            paper_id=vorgang_id, text_extraction_status="completed", text_extracted_at__gt=seit
        ).exists():
            return False
        OParlPaper.objects.filter(pk=vorgang_id).update(
            summary=zusammenfassung,
            summary_hinweis=(hinweis or "")[:HINWEIS_LAENGE],
            summary_einfach=einfach or None,
            summary_stand=(stand or "")[:STAND_LAENGE],
            summary_prompt_fassung=max(0, int(prompt_fassung or 0)),
        )
        if vorgang.summary != zusammenfassung:
            # ``mandari:summary`` der Schnittstelle ändert sich (Issue #1229)
            anreicherung.papers([vorgang_id], anreicherung.SUMMARY_FIELDS)
    return True
