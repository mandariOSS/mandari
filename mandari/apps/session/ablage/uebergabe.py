# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Übergabe an das DMS (Issue #154, Paket 5b; ADR 20261209, Teil C, Phasenmodell C).

**Auslöser** ist der Abschluss je Dokumentart, wie ihn die Einstellungen der Ablage festlegen (``einstellungen``):

- Vorlage bei der Freigabe (``vorlage_freigegeben``) oder nach dem Beschluss (``beschlossen``): die Anlagen der Vorlage.
- Beschluss bei der Beschlussfassung (``beschlossen``) oder mit der Genehmigung der Niederschrift: der Beschlussauszug.
- Niederschrift bei ihrer Genehmigung (``niederschrift_genehmigt``).
- Sitzung beim Versand der Ladung (``ladung_versandt``) oder mit der Genehmigung: Einladung und Anlagen der Sitzung.
- Von Hand (``von_hand``, Befehl ``session.record.transfer``): alle Dokumente der Akte, die noch nicht im DMS liegen.
  Das ist auch der Weg nach einer Ablehnung und für Akten, die vor der Anbindung abgeschlossen waren.

**Einfrieren:** Niederschrift, Beschlussauszug und Einladung erzeugt mandari bisher bei jedem Abruf neu. Zum Abschluss
legt es sie als Dokument der Akte ab (``SessionFile.erzeugt_aus`` mit der Kennung der Sitzung oder des TOPs, intern
und nichtöffentlich), mit den bestehenden PDF-Erzeugern und der vollständigen internen Fassung. Ein späterer Abschluss (Nachladung, berichtigtes Ergebnis) ergibt
eine neue Fassung. Der Beschlussauszug liegt in der Vorgangsakte seiner Vorlage, ohne Vorlage in der Sitzungsakte.
Noch nicht dabei: die Sitzungsmappe (entsteht erst im Hintergrund) und der Vorlagentext als PDF (mit dem Editor, #1863).
Scheitert das Erzeugen, bleibt der fachliche Schritt gültig; das Protokoll nennt nur die Art.

**Übergabe:** je Akte eine Übergabe (``SessionAblageUebergabe``) mit den Dokumenten und ihrer Fassung. Ab da sind die
Dokumente schreibgeschützt (``fuehrung.uebergabe_beginnen``). Liefert mandari (CMIS, xdomea, Datei), schreibt die
Übergabe das Ereignis ``session.record.transfer_requested`` für den Ausgangsadapter der Drehscheibe, unabhängig vom
Schalter der Session-Ereignisse: Es ist der Auftrag an den Adapter, nicht die Meldung einer Änderung. Holt das DMS ab,
nennt die Schnittstelle der Ablage die laufende Übergabe an der Akte. Ohne bereite Anbindung entsteht keine Übergabe:
Die Dokumente bleiben bei mandari, bis jemand sie von Hand übergibt.

**Rückweg:** ``bestaetigen`` (Kennungen im DMS, das Original liegt dann dort) und ``ablehnen`` (fester Code, die
Dokumente gehen an mandari zurück), über die Befehle ``session.record.confirm_transfer`` und ``session.record.reject``.

Der Adapter liest Angaben und Inhalte nur über die Abfragen von Session (``angaben``, ``inhalt``), nie über Tabellen.
"""

from __future__ import annotations

import logging
import uuid
from collections.abc import Callable, Collection, Iterable, Mapping
from typing import Any, Final

from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import transaction
from django.db.models import Q, QuerySet
from django.utils import timezone

from apps.session.models import (
    AKTE_SITZUNG,
    AKTE_VORGANG,
    ENDGUELTIG,
    FUEHRT_MANDARI,
    IN_UEBERGABE,
    UEBERGABE_FEHLERCODES,
    SessionAblageEinstellung,
    SessionAblageUebergabe,
    SessionAgendaItem,
    SessionAkte,
    SessionFile,
    SessionFileVersion,
    SessionInvitationDispatch,
    SessionMeeting,
    SessionPaper,
    SessionProtocol,
    SessionTenant,
    SessionUser,
)

from ..rechte.kreis import ALLE
from . import akten, einstellungen, fuehrung

logger = logging.getLogger(__name__)

#: Feste Codes einer Ablehnung (``SessionAblageUebergabe.fehlercode``)
FEHLERCODES: Final = frozenset(code for code, _ in UEBERGABE_FEHLERCODES)

#: Auftrag an den Ausgangsadapter (Vertrag ``hub/contracts/schemas/session.record.transfer_requested``)
EREIGNIS: Final = "session.record.transfer_requested"
PDF: Final = "application/pdf"
#: Abschluss → Wert in den Einstellungen
FREIGABE: Final = "freigabe"
BESCHLUSS: Final = "beschluss"
GENEHMIGUNG: Final = "genehmigung"
LADUNG: Final = "ladung"
VON_HAND: Final = "von_hand"
#: Versandarten, nach denen die Einladung abgeschlossen ist (Ladung und Nachladung)
LADUNGEN: Final = frozenset({"invitation", "supplementary"})
#: Empfänger, die eine Ladung erreicht hat (Mail versandt, Brief bereit oder schon verschickt)
ERREICHT: Final = ("sent", "letter_pending", "letter_sent")
#: Höchstens so viele Dokumente je Übergabe: so viele nimmt ``session.record.confirm_transfer`` (``maxItems``); eine
#: größere Akte geht in mehreren Übergaben
MAX_DOKUMENTE: Final = 1000
#: Ergebnisse eines entschiedenen TOP (wie ``resolution_service.DECIDED_RESULTS``)
ENTSCHIEDEN: Final = ("approved", "rejected", "noted")
#: Höchstzahl der Übergaben in Listen
LISTE: Final = 50

KEIN_DMS: Final = "Für diesen Mandanten ist kein DMS angebunden (Einstellungen › Ablage und DMS)."
NICHT_BEREIT: Final = (
    "Die Anbindung an das DMS ist ausgeschaltet oder unvollständig. Bitte unter Einstellungen › Ablage und DMS "
    "einrichten und prüfen."
)
NICHTS_ZU_UEBERGEBEN: Final = "In dieser Akte liegt nichts, was noch an das DMS zu übergeben ist."
STAND_PASST_NICHT: Final = "Die Übergabe hat schon einen anderen Stand; die Rückmeldung passt nicht dazu."
KENNUNG_FEHLT: Final = "Für jedes Dokument der Übergabe braucht es seine Kennung im DMS."

#: Feste Codes der Adapter (Ablehnung, Prüfung der Verbindung) → Satz für die Oberfläche
GRUENDE: Final = {
    "ok": "Das DMS ist erreichbar und hat die Anmeldung angenommen.",
    "ausgeschaltet": "Die Anbindung war ausgeschaltet.",
    "anmeldung": "Das DMS hat Benutzer oder Kennwort abgelehnt.",
    "abgelehnt": "Das DMS hat die Anfrage abgelehnt; bitte Ablageort und Rechte des Benutzers prüfen.",
    "antwort_unlesbar": "Die Antwort des DMS war nicht lesbar; bitte die Adresse prüfen.",
    "repository_unbekannt": "Das DMS kennt das angegebene Repository nicht.",
    "ordner_fehlt": "Den Zielordner gibt es im DMS nicht.",
    "inhalt_fehlt": "Der Inhalt eines Dokuments ist in mandari nicht mehr gespeichert.",
    "nur_https": "Zugangsdaten gehen nur über https; http ist in dieser Installation nicht freigegeben.",
    "verbindung": "Das DMS war nicht erreichbar.",
    "zeitgrenze": "Das DMS hat nicht rechtzeitig geantwortet.",
    "dienstfehler": "Das DMS hat mit einem Fehler geantwortet.",
    "ueberlastet": "Das DMS war überlastet.",
    "nicht_pruefbar": "Bitte zuerst die Adresse speichern.",
}
SONSTIGER_GRUND: Final = "Das DMS hat die Übergabe nicht angenommen."


class UebergabeError(Exception):
    """Übergabe nicht möglich; ``meldung`` ist ein fester Satz für die Oberfläche, ``status`` der HTTP-Status."""

    def __init__(self, meldung: str, *, status: int = 409, art: str = "uebergabe-nicht-moeglich") -> None:
        super().__init__(meldung)
        self.meldung = meldung
        self.status = status
        self.art = art


def grund(code: str) -> str:
    return GRUENDE.get(code, SONSTIGER_GRUND)


def mandant_ref(tenant_id: Any) -> str:
    """Mandant wie im Journal der Drehscheibe (``session:<uuid>``)."""
    return f"session:{tenant_id}"


def bereit(einstellung: SessionAblageEinstellung | None) -> bool:
    """Ist ein DMS angebunden und, wenn mandari liefert, die Anbindung des Adapters eingeschaltet und vollständig?"""
    if einstellung is None or not einstellung.eingerichtet:
        return False
    if einstellung.ziel == einstellungen.ABHOLEN:
        return True
    name = einstellungen.adapter(einstellung)
    if name is None:
        return False
    from hub.adapters import anbindungen

    anbindung = anbindungen.holen(mandant_ref(einstellung.tenant_id), name)
    return bool(anbindung is not None and anbindung.bereit)


# =============================================================================
# Abschluss
# =============================================================================


def vorlage_freigegeben(paper: SessionPaper, *, von: SessionUser | None = None) -> list[SessionAblageUebergabe]:
    """Vorlage freigegeben: ihre Anlagen gehen an das DMS, wenn die Vorlage bei der Freigabe abgeschlossen ist."""
    einstellung = einstellungen.eingerichtet(paper.tenant)
    if einstellung is None or einstellung.zeitpunkt_vorlage != FREIGABE:
        return []
    sammlung = _Sammlung()
    sammlung.dazu(akten.anlegen_fuer(paper), _anlagen_der_vorlage(paper))
    return sammlung.uebergeben(einstellung, anlass=FREIGABE, von=von)


def beschlossen(item: SessionAgendaItem, *, von: SessionUser | None = None) -> list[SessionAblageUebergabe]:
    """
    Ergebnis eines TOP festgestellt (beschlossen, abgelehnt, zur Kenntnis genommen): Anlagen der Vorlage und
    Beschlussauszug, wenn sie mit dem Beschluss abgeschlossen sind.
    """
    if item.vote_result not in ENTSCHIEDEN:
        return []
    tenant = item.meeting.tenant
    einstellung = einstellungen.eingerichtet(tenant)
    if einstellung is None:
        return []
    sammlung = _Sammlung()
    paper = item.paper
    if paper is not None and einstellung.zeitpunkt_vorlage == BESCHLUSS:
        sammlung.dazu(akten.anlegen_fuer(paper), _anlagen_der_vorlage(paper))
    if einstellung.zeitpunkt_beschluss == BESCHLUSS:
        sammlung.dazu_eingefroren(beschlussauszug(item, von=von))
    return sammlung.uebergeben(einstellung, anlass=BESCHLUSS, von=von)


def niederschrift_genehmigt(
    protocol: SessionProtocol, *, von: SessionUser | None = None
) -> list[SessionAblageUebergabe]:
    """Niederschrift genehmigt: Niederschrift, Beschlussauszüge und Sitzungsunterlagen nach den Zeitpunkten."""
    meeting = protocol.meeting
    einstellung = einstellungen.eingerichtet(meeting.tenant)
    if einstellung is None:
        return []
    sammlung = _Sammlung()
    if einstellung.zeitpunkt_niederschrift == GENEHMIGUNG:
        sammlung.dazu_eingefroren(niederschrift(protocol, von=von))
    if einstellung.zeitpunkt_beschluss == GENEHMIGUNG:
        for item in _entschiedene_tops(meeting):
            sammlung.dazu_eingefroren(beschlussauszug(item, von=von))
    if einstellung.zeitpunkt_sitzung == GENEHMIGUNG:
        _sitzung_dazu(sammlung, meeting, einladung_dazu=bool(meeting.invitation_sent_at), von=von)
    return sammlung.uebergeben(einstellung, anlass=GENEHMIGUNG, von=von)


def ladung_versandt(
    meeting: SessionMeeting, art: str, *, von: SessionUser | None = None
) -> list[SessionAblageUebergabe]:
    """Ladung oder Nachladung versandt: Einladung (neue Fassung bei der Nachladung) und Anlagen der Sitzung."""
    if art not in LADUNGEN:
        return []
    einstellung = einstellungen.eingerichtet(meeting.tenant)
    if einstellung is None or einstellung.zeitpunkt_sitzung != LADUNG:
        return []
    sammlung = _Sammlung()
    _sitzung_dazu(sammlung, meeting, einladung_dazu=True, von=von)
    return sammlung.uebergeben(einstellung, anlass=LADUNG, von=von)


def von_hand(akte: SessionAkte, *, von: SessionUser | None = None) -> SessionAblageUebergabe:
    """
    Alle Dokumente der Akte, die noch nicht im DMS liegen, an das DMS übergeben. Fehlende eingefrorene Dokumente
    (Niederschrift, Einladung, Beschlussauszüge abgeschlossener Schritte) entstehen vorher, schon vorhandene bleiben,
    wie sie sind; nur eine Einladung, nach der noch eine Ladung jemanden erreicht hat, bekommt ihre neue Fassung
    (``einladung_veraltet``). ``UebergabeError`` ohne DMS, ohne bereite Anbindung oder wenn nichts zu übergeben ist.
    """
    einstellung = einstellungen.eingerichtet(akte.tenant)
    if einstellung is None:
        raise UebergabeError(KEIN_DMS, art="kein-dms")
    if not bereit(einstellung):
        raise UebergabeError(NICHT_BEREIT, art="anbindung-nicht-bereit")
    _nachholen(akte, einstellung, von=von)
    sammlung = _Sammlung()
    sammlung.dazu(akte, akten.alle_dokumente(akte))
    uebergaben = sammlung.uebergeben(einstellung, anlass=VON_HAND, von=von)
    if not uebergaben:
        raise UebergabeError(NICHTS_ZU_UEBERGEBEN, art="nichts-zu-uebergeben")
    return uebergaben[0]


class _Sammlung:
    """Dokumente je Akte, die ein Abschluss übergibt (eine Übergabe je Akte)."""

    def __init__(self) -> None:
        self.akten: dict[uuid.UUID, tuple[SessionAkte, dict[uuid.UUID, SessionFile]]] = {}

    def dazu(self, akte: SessionAkte, dateien: Iterable[SessionFile]) -> None:
        _, bisher = self.akten.setdefault(akte.pk, (akte, {}))
        for datei in dateien:
            bisher.setdefault(datei.pk, datei)

    def dazu_eingefroren(self, datei: SessionFile | None) -> None:
        if datei is not None and datei.akte is not None:
            self.dazu(datei.akte, [datei])

    def uebergeben(
        self, einstellung: SessionAblageEinstellung, *, anlass: str, von: SessionUser | None
    ) -> list[SessionAblageUebergabe]:
        if not self.akten or not bereit(einstellung):
            return []
        uebergaben = []
        for akte, dateien in self.akten.values():
            offen = [datei for datei in dateien.values() if _zu_uebergeben(datei)]
            if offen:
                uebergaben += _beginnen(einstellung, akte, offen, anlass=anlass, von=von)
        return uebergaben


def _zu_uebergeben(datei: SessionFile) -> bool:
    """Führt mandari, gibt es einen Inhalt, und liegt diese Fassung noch nicht im DMS?"""
    if datei.fuehrung != FUEHRT_MANDARI or not datei.file.name:
        return False
    return not (datei.dms_kennung and datei.uebergeben_fassung == datei.version)


def _beginnen(
    einstellung: SessionAblageEinstellung,
    akte: SessionAkte,
    dateien: list[SessionFile],
    *,
    anlass: str,
    von: SessionUser | None,
) -> list[SessionAblageUebergabe]:
    """
    Übergaben anlegen: Schreibschutz, Übergaben und Ereignisse in einer Transaktion. Die Dokumente werden gesperrt und
    erneut geprüft, damit zwei gleichzeitige Abschlüsse dieselbe Fassung nicht zweimal übergeben; leer, wenn danach
    nichts mehr offen ist. Je ``MAX_DOKUMENTE`` Dokumente eine Übergabe.
    """
    reihenfolge = {datei.pk: nummer for nummer, datei in enumerate(dateien)}
    uebergaben = []
    with transaction.atomic():
        gesperrt = SessionFile.objects.select_for_update().defer("text_content").filter(pk__in=list(reihenfolge))
        offen = sorted((datei for datei in gesperrt if _zu_uebergeben(datei)), key=lambda d: reihenfolge[d.pk])
        for datei in offen:
            fuehrung.uebergabe_beginnen(datei)
        for anfang in range(0, len(offen), MAX_DOKUMENTE):
            uebergabe = SessionAblageUebergabe.objects.create(
                tenant_id=akte.tenant_id,
                akte=akte,
                ziel=einstellung.ziel,
                anlass=anlass,
                dokumente=[
                    {"file": str(datei.pk), "version": datei.version}
                    for datei in offen[anfang : anfang + MAX_DOKUMENTE]
                ],
                angelegt_von=von,
            )
            if einstellung.ziel != einstellungen.ABHOLEN:
                _ereignis(uebergabe)
            uebergaben.append(uebergabe)
    return uebergaben


def _ereignis(uebergabe: SessionAblageUebergabe) -> None:
    from apps.events import CanonicalRef, publish, tenant_ref

    publish(
        EREIGNIS,
        version=1,
        aggregate=CanonicalRef("RecordTransfer", uebergabe.pk),
        tenant=tenant_ref("session", uebergabe.tenant_id),
        visibility="intern",
        payload={"transfer": str(uebergabe.pk), "record": str(uebergabe.akte_id), "target": uebergabe.ziel},
    )


def _anlagen_der_vorlage(paper: SessionPaper) -> QuerySet[SessionFile]:
    return SessionFile.objects.filter(tenant_id=paper.tenant_id, paper_id=paper.pk).defer("text_content")


def _anlagen_der_sitzung(meeting: SessionMeeting) -> QuerySet[SessionFile]:
    return (
        SessionFile.objects.filter(tenant_id=meeting.tenant_id, paper__isnull=True)
        .filter(Q(meeting_id=meeting.pk) | Q(agenda_item__meeting_id=meeting.pk))
        .defer("text_content")
    )


def _sitzung_dazu(
    sammlung: _Sammlung, meeting: SessionMeeting, *, einladung_dazu: bool, von: SessionUser | None
) -> None:
    """Anlagen der Sitzung, dazu die Einladung, wenn eine Ladung verschickt ist (ohne Ladung keine Einladung)."""
    if einladung_dazu:
        sammlung.dazu_eingefroren(einladung(meeting, von=von))
    sammlung.dazu(akten.anlegen_fuer(meeting), _anlagen_der_sitzung(meeting))


def _entschiedene_tops(meeting: SessionMeeting) -> QuerySet[SessionAgendaItem]:
    return (
        meeting.agenda_items.filter(vote_result__in=ENTSCHIEDEN)
        .exclude(is_withdrawn=True)
        .select_related("meeting__tenant", "paper")
        .order_by("order", "number")
    )


def _nachholen(akte: SessionAkte, einstellung: SessionAblageEinstellung, *, von: SessionUser | None) -> None:
    """Eingefrorene Dokumente abgeschlossener Schritte, die in diese Akte gehören und noch fehlen."""
    aus = "aus"
    if akte.art == AKTE_VORGANG and akte.paper is not None and einstellung.zeitpunkt_beschluss != aus:
        for item in SessionAgendaItem.objects.filter(paper=akte.paper, vote_result__in=ENTSCHIEDEN).exclude(
            is_withdrawn=True
        ):
            beschlussauszug(item, von=von, nur_fehlend=True)
    if akte.art != AKTE_SITZUNG or akte.meeting is None:
        return
    meeting = akte.meeting
    protocol = SessionProtocol.objects.filter(meeting=meeting, status__in=("approved", "published")).first()
    if protocol is not None and einstellung.zeitpunkt_niederschrift != aus:
        niederschrift(protocol, von=von, nur_fehlend=True)
    if meeting.invitation_sent_at and einstellung.zeitpunkt_sitzung != aus:
        einladung(meeting, von=von, nur_fehlend=not einladung_veraltet(meeting))
    if einstellung.zeitpunkt_beschluss != aus:
        for item in _entschiedene_tops(meeting).filter(paper__isnull=True):
            beschlussauszug(item, von=von, nur_fehlend=True)


def einladung_veraltet(meeting: SessionMeeting) -> bool:
    """
    Hat nach der aktuellen Fassung der eingefrorenen Einladung noch eine Ladung jemanden erreicht? Etwa eine
    Nachladung, während die Einladung in einer Übergabe lag (die bleibt dann, wie sie ist), oder eine, deren neue
    Fassung sich nicht erzeugen ließ. Fehlt die Einladung ganz, ``False``: Das Nachholen legt sie ohnehin an.
    """
    from apps.session.services import file_version_service

    datei = SessionFile.objects.filter(
        tenant_id=meeting.tenant_id, dokumentart="einladung", erzeugt_aus=meeting.pk
    ).first()
    if datei is None:
        return False
    fassung = file_version_service.ensure_current_version(datei)
    if fassung is None:
        return True
    return SessionInvitationDispatch.objects.filter(
        meeting=meeting,
        dispatch_type__in=LADUNGEN,
        sent_at__gt=fassung.created_at,
        recipients__status__in=ERREICHT,
    ).exists()


def _nachladung_nachholen(akte: SessionAkte) -> None:
    """
    Nach der Bestätigung einer Sitzungsakte: Hat während der Übergabe eine Nachladung jemanden erreicht, blieb die
    Einladung darin unverändert. Jetzt entsteht ihre neue Fassung und geht wie beim Versand selbst an das DMS. Ein
    Fehler dabei lässt die Bestätigung gelten; „An das DMS übergeben“ holt die Fassung nach.
    """
    if akte.art != AKTE_SITZUNG or akte.meeting is None or not einladung_veraltet(akte.meeting):
        return
    letzte = (
        akte.meeting.invitation_dispatches.filter(dispatch_type__in=LADUNGEN)
        .order_by("-sent_at")
        .values_list("dispatch_type", flat=True)
        .first()
    )
    try:
        with transaction.atomic():
            ladung_versandt(akte.meeting, str(letzte or "supplementary"))
    except Exception as exc:  # noqa: BLE001 – die Bestätigung bleibt gültig
        logger.warning("Ablage: Nachladung ließ sich nicht nachholen (%s).", type(exc).__name__)


# =============================================================================
# Eingefrorene Dokumente
# =============================================================================


def niederschrift(
    protocol: SessionProtocol, *, von: SessionUser | None = None, nur_fehlend: bool = False
) -> SessionFile | None:
    """Interne Fassung der Niederschrift als Dokument der Sitzungsakte."""
    from apps.session.services import protocol_service

    meeting = protocol.meeting
    return _einfrieren(
        akten.anlegen_fuer(meeting),
        meeting.pk,
        f"Niederschrift {_sitzungsname(meeting)}.pdf",
        # Akte vollständig, auch mit Vertraulichem; lesen darf das Dokument nur, wer alles darin sieht (Issue #774)
        lambda: protocol_service.build_protocol_pdf(protocol, internal=True, kreis=ALLE),
        dokumentart="niederschrift",
        von=von,
        nur_fehlend=nur_fehlend,
    )


def einladung(
    meeting: SessionMeeting, *, von: SessionUser | None = None, nur_fehlend: bool = False
) -> SessionFile | None:
    """Einladung mit vollständiger Tagesordnung (ohne Zugangsweg für Zugeschaltete) als Dokument der Sitzungsakte."""
    from apps.session.services import invitation_service

    return _einfrieren(
        akten.anlegen_fuer(meeting),
        meeting.pk,
        f"Einladung {_sitzungsname(meeting)}.pdf",
        lambda: invitation_service.build_agenda_pdf(
            meeting, include_non_public=True, include_remote_access=False, kreis=ALLE
        ),
        dokumentart="einladung",
        von=von,
        nur_fehlend=nur_fehlend,
    )


def beschlussauszug(
    item: SessionAgendaItem, *, von: SessionUser | None = None, nur_fehlend: bool = False
) -> SessionFile | None:
    """Beschlussauszug (interne Ausfertigung) in der Vorgangsakte der Vorlage, ohne Vorlage in der Sitzungsakte."""
    from apps.session.services import resolution_service

    meeting = item.meeting
    akte = akten.anlegen_fuer(item.paper) if item.paper is not None else akten.anlegen_fuer(meeting)
    return _einfrieren(
        akte,
        item.pk,
        f"Beschlussauszug TOP {item.number} {_sitzungsname(meeting)}.pdf",
        lambda: resolution_service.build_extract_pdf([item], internal=True),
        dokumentart="beschlussauszug",
        von=von,
        nur_fehlend=nur_fehlend,
    )


def _sitzungsname(meeting: SessionMeeting) -> str:
    datum = timezone.localtime(meeting.start).strftime("%Y-%m-%d") if meeting.start else ""
    return " ".join(teil for teil in (str(meeting.name or "").replace("/", "-"), datum) if teil)[:200]


def _einfrieren(
    akte: SessionAkte,
    bezug: uuid.UUID,
    name: str,
    erzeugen: Callable[[], bytes],
    *,
    dokumentart: str,
    von: SessionUser | None,
    nur_fehlend: bool,
) -> SessionFile | None:
    """
    Dokument aus der Erzeugung ablegen oder eine neue Fassung anlegen, wenn sich der Inhalt geändert hat. Läuft für das
    Dokument gerade eine Übergabe, bleibt es, wie es ist. ``None``, wenn das Erzeugen scheitert.
    """
    # Nur die Zeile des Dokuments sperren: ``akte`` ist nullbar, und PostgreSQL sperrt keine Seite eines Outer Join
    datei = (
        SessionFile.objects.select_for_update(of=("self",))
        .select_related("akte")
        .filter(tenant_id=akte.tenant_id, dokumentart=dokumentart, erzeugt_aus=bezug)
        .first()
    )
    if datei is not None and (nur_fehlend or fuehrung.uebergabe_laeuft(datei)):
        return datei
    from apps.session.services import file_version_service

    try:
        with transaction.atomic():
            inhalt = SimpleUploadedFile(name, erzeugen(), content_type=PDF)
            if datei is None:
                datei = SessionFile(
                    tenant_id=akte.tenant_id,
                    akte=akte,
                    name=name,
                    mime_type=PDF,
                    is_public=False,
                    dokumentart=dokumentart,
                    ablage_status=ENDGUELTIG,
                    erzeugt_aus=bezug,
                    created_by=von,
                )
                file_version_service.attach_upload(datei, inhalt, user=von)
            elif file_version_service.replace_content(datei, inhalt, user=von, mime_type=PDF, text_content=""):
                fuehrung.neue_fassung(datei)
    except Exception as exc:  # noqa: BLE001 – der fachliche Schritt bleibt gültig, das Einfrieren holt „von Hand“ nach
        logger.warning("Ablage: %s ließ sich nicht einfrieren (%s).", dokumentart, type(exc).__name__)
        return None
    return datei


# =============================================================================
# Rückmeldung des DMS
# =============================================================================


@transaction.atomic
def bestaetigen(
    uebergabe: SessionAblageUebergabe,
    *,
    akte_kennung: str,
    dokumente: Mapping[str, tuple[str, str]],
) -> bool:
    """
    Das DMS hat die Dokumente übernommen: Original im DMS, Kopie schreibgeschützt. ``dokumente``: Kennung des Dokuments
    in mandari → (Kennung im DMS, Adresse „Im DMS öffnen“). Liefert, ob sich etwas geändert hat; wiederholt nichts.
    """
    if uebergabe.status == SessionAblageUebergabe.UEBERGEBEN:
        return False
    if uebergabe.status != SessionAblageUebergabe.LAEUFT:
        raise UebergabeError(STAND_PASST_NICHT, art="stand-passt-nicht")
    dateien = _dateien_in_uebergabe(uebergabe)
    if any(str(datei.pk) not in dokumente for datei in dateien):
        raise UebergabeError(KENNUNG_FEHLT, status=400, art="kennung-fehlt")
    for datei in dateien:
        kennung, adresse = dokumente[str(datei.pk)]
        fuehrung.uebergeben(datei, kennung=kennung, adresse=adresse)
    akte_kennung = (akte_kennung or "").strip()[:300]
    if akte_kennung and uebergabe.akte.dms_kennung != akte_kennung:
        uebergabe.akte.dms_kennung = akte_kennung
        uebergabe.akte.save(update_fields=["dms_kennung", "updated_at"])
    uebergabe.status = SessionAblageUebergabe.UEBERGEBEN
    uebergabe.dms_kennung = akte_kennung
    uebergabe.abgeschlossen_am = timezone.now()
    uebergabe.save(update_fields=["status", "dms_kennung", "abgeschlossen_am"])
    _nachladung_nachholen(uebergabe.akte)
    return True


@transaction.atomic
def ablehnen(uebergabe: SessionAblageUebergabe, code: str) -> bool:
    """Das DMS hat abgelehnt (fester Code): Die Dokumente führt wieder mandari. Liefert, ob sich etwas geändert hat."""
    if uebergabe.status == SessionAblageUebergabe.ABGELEHNT:
        return False
    if uebergabe.status != SessionAblageUebergabe.LAEUFT:
        raise UebergabeError(STAND_PASST_NICHT, art="stand-passt-nicht")
    for datei in _dateien_in_uebergabe(uebergabe):
        fuehrung.neue_fassung(datei)
    uebergabe.status = SessionAblageUebergabe.ABGELEHNT
    uebergabe.fehlercode = code if code in FEHLERCODES else "sonstiges"
    uebergabe.abgeschlossen_am = timezone.now()
    uebergabe.save(update_fields=["status", "fehlercode", "abgeschlossen_am"])
    return True


def _dateien_in_uebergabe(uebergabe: SessionAblageUebergabe) -> list[SessionFile]:
    """Dokumente der Übergabe, die noch übergeben werden (gelöschte fehlen), gesperrt für die Rückmeldung."""
    kennungen = [eintrag["file"] for eintrag in uebergabe.dokumente]
    return list(
        SessionFile.objects.select_for_update()
        .filter(tenant_id=uebergabe.tenant_id, pk__in=kennungen, fuehrung=IN_UEBERGABE)
        .defer("text_content")
    )


def laufende(akten_ids: Iterable[uuid.UUID]) -> dict[uuid.UUID, uuid.UUID]:
    """Laufende Übergabe je Akte (die jüngste), für die Schnittstelle der Ablage beim Abholen."""
    ergebnis: dict[uuid.UUID, uuid.UUID] = {}
    zeilen = (
        SessionAblageUebergabe.objects.filter(akte_id__in=list(akten_ids), status=SessionAblageUebergabe.LAEUFT)
        .order_by("akte_id", "-created_at")
        .values_list("akte_id", "pk")
    )
    for akte_id, kennung in zeilen:
        ergebnis.setdefault(akte_id, kennung)
    return ergebnis


def protokoll(tenant: SessionTenant, *, akte: SessionAkte | None = None) -> QuerySet[SessionAblageUebergabe]:
    """Letzte Übergaben des Mandanten (oder einer Akte), neueste zuerst."""
    auswahl = SessionAblageUebergabe.objects.filter(tenant=tenant)
    if akte is not None:
        auswahl = auswahl.filter(akte=akte)
    return auswahl.select_related("akte__paper", "akte__meeting", "akte__organization", "angelegt_von")[:LISTE]


# =============================================================================
# Angaben für den Adapter (Abfragen ``session.record_transfer.*``) und das Aussonderungspaket
# =============================================================================


def angaben(uebergabe: SessionAblageUebergabe) -> dict[str, Any]:
    """Übergabe mit Akte und Dokumenten (Metadaten und Prüfsummen, keine Inhalte), als JSON-Werte."""
    akte = uebergabe.akte
    regelwerk = akten.Regelwerk.laden(akte.tenant)
    kennungen = [eintrag["file"] for eintrag in uebergabe.dokumente]
    dateien = {
        str(datei.pk): datei
        for datei in SessionFile.objects.filter(tenant_id=uebergabe.tenant_id, pk__in=kennungen)
        .select_related("paper", "meeting", "agenda_item__meeting", "akte")
        .defer("text_content")
    }
    vorhanden = [dateien[kennung] for kennung in kennungen if kennung in dateien]
    pruefsummen = _pruefsummen(vorhanden)
    return {
        "transfer": str(uebergabe.pk),
        "status": uebergabe.status,
        "target": uebergabe.ziel,
        "occasion": uebergabe.anlass,
        "created_at": uebergabe.created_at.isoformat(),
        "tenant": {"id": str(akte.tenant_id), "name": str(akte.tenant.name)},
        "record": akte_angaben(akte, regelwerk),
        "documents": [dokument_angaben(datei, akte, regelwerk, pruefsummen) for datei in vorhanden],
    }


def akte_angaben(akte: SessionAkte, regelwerk: akten.Regelwerk) -> dict[str, Any]:
    eintrag = regelwerk.eintrag(akte)
    return {
        "id": str(akte.pk),
        "kind": akte.art,
        "title": akten.titel(akte),
        "file_plan_mark": eintrag.kennzeichen if eintrag is not None else "",
        "file_plan_title": eintrag.titel if eintrag is not None else "",
        "retention_years": regelwerk.aufbewahrung(akte),
        "disposal": eintrag.aussonderung if eintrag is not None else "",
        "dms_id": akte.dms_kennung,
        "created_at": akte.created_at.isoformat(),
        "updated_at": akte.updated_at.isoformat(),
    }


def dokument_angaben(
    datei: SessionFile, akte: SessionAkte, regelwerk: akten.Regelwerk, pruefsummen: Mapping[uuid.UUID, str]
) -> dict[str, Any]:
    return {
        "file": str(datei.pk),
        "version": datei.version,
        "name": str(datei.name or ""),
        "mime_type": datei.mime_type,
        "size": datei.size,
        "sha256": pruefsummen.get(datei.pk, ""),
        "kind": akten.dokumentart(datei),
        "status": akten.status(datei),
        "confidentiality": akten.vertraulichkeit(datei),
        "retention_years": regelwerk.aufbewahrung(akte, datei),
        "dms_id": datei.dms_kennung,
        "created_at": datei.created_at.isoformat(),
        "updated_at": datei.updated_at.isoformat(),
    }


def _pruefsummen(dateien: list[SessionFile]) -> dict[uuid.UUID, str]:
    if not dateien:
        return {}
    fassungen = {datei.pk: datei.version for datei in dateien}
    zeilen = SessionFileVersion.objects.filter(session_file_id__in=list(fassungen)).values_list(
        "session_file_id", "number", "blob__sha256"
    )
    return {datei_id: str(sha) for datei_id, nummer, sha in zeilen if fassungen.get(datei_id) == nummer and sha}


def inhalt(datei: SessionFile) -> bytes | None:
    """Inhalt der aktuellen Fassung; ``None``, wenn er nicht (mehr) gespeichert ist."""
    from apps.session.services import file_version_service

    return _gelesen(file_version_service.ensure_current_version(datei))


def _gelesen(fassung: Any) -> bytes | None:
    from apps.session.services import file_version_service

    handle = file_version_service.open_blob(fassung.blob) if fassung is not None else None
    if handle is None:
        return None
    with handle:
        return bytes(handle.read())


class AussonderungError(Exception):
    """Ein gespeicherter Inhalt ist nicht lesbar; das Paket wäre unvollständig."""


def aussonderung(
    akte: SessionAkte, *, nur: Collection[Any]
) -> tuple[dict[str, Any], list[tuple[dict[str, Any], bytes]], int]:
    """
    Angaben und Inhalte für das Aussonderungspaket (xdomea 0503) einer Akte in der aktuellen Fassung jedes Dokuments.

    ``nur`` sind die Dokumente, deren Sichtbarkeit der Aufrufer geprüft hat; eins, das erst danach dazukam, fehlt. Ist
    ein Inhalt aus Datenschutzgründen gelöscht, fehlt das Dokument (ihre Zahl ist der dritte Wert, die Oberfläche
    nennt sie). Ist ein gespeicherter Inhalt nicht lesbar, bricht die Paketbildung ab (``AussonderungError``).
    """
    from apps.session.services import file_version_service

    regelwerk = akten.Regelwerk.laden(akte.tenant)
    dateien = list(akten.alle_dokumente(akte).filter(pk__in=list(nur)).order_by("created_at"))
    pruefsummen = _pruefsummen(dateien)
    dokumente = []
    geloescht = 0
    for datei in dateien:
        fassung = file_version_service.ensure_current_version(datei)
        if fassung is None and datei.file.name:
            # Altbestand mit Dateiverweis, dessen Inhalt sich nicht lesen ließ: kein Löschen, sondern ein Fehler
            raise AussonderungError(str(datei.pk))
        if fassung is None or fassung.blob is None or fassung.blob.purged_at is not None:
            geloescht += 1
            continue
        try:
            daten = _gelesen(fassung)
        except (OSError, ValueError):  # etwa ein beschädigter Abschnitt, der erst beim Lesen auffällt
            raise AussonderungError(str(datei.pk)) from None
        if daten is None:
            raise AussonderungError(str(datei.pk))
        dokumente.append((dokument_angaben(datei, akte, regelwerk, pruefsummen), daten))
    kopf = {
        "tenant": {"id": str(akte.tenant_id), "name": str(akte.tenant.name)},
        "record": akte_angaben(akte, regelwerk),
    }
    return kopf, dokumente, geloescht
