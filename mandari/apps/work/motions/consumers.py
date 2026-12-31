# SPDX-License-Identifier: AGPL-3.0-or-later
"""
WebSocket Consumer for real-time document collaboration.

Handles Yjs synchronization, awareness (cursor positions), and
presence tracking for the document editor.

Protocol: JSON messages with base64-encoded binary Yjs data.
"""

import base64
import binascii
import hashlib
import logging
import re
import time
from typing import Any
from urllib.parse import parse_qs

from channels.db import database_sync_to_async
from channels.generic.websocket import AsyncJsonWebsocketConsumer

logger = logging.getLogger(__name__)

# Gesichert wird über den Befehl work.document.save_live (Issue #1590): Fassungen im Kollaborationsmodus höchstens alle
# zehn Minuten und beim Disconnect des letzten Teilnehmers (apps.work.befehle.dokument_live.LIVE_FASSUNG_ABSTAND).

# Jede Verbindung prüft ihren Zugriff spätestens nach dieser Zeit neu, sobald sie etwas sendet oder eine Änderung
# weitergeleitet bekommt – falls die Nachricht über einen Entzug sie nicht erreicht hat (Änderung ohne Signal,
# Kanal-Layer gestört; Issue #582, apps/work/motions/freigaben.py).
ACCESS_RECHECK_INTERVAL_SECONDS = 30
#: In diesem Abstand entsteht je Person und Dokument höchstens ein Eintrag „zur Live-Bearbeitung verbunden“ im
#: Zugriffsprotokoll nichtöffentlicher Vorgänge
LIVE_ACCESS_LOG_SECONDS = 600

# Rangfolge der Stufen im Editor: niedriger = herabgestuft
ACCESS_RANK = {"view": 0, "comment": 1, "edit": 2}

# Colors for collaborator cursors (deterministic from user ID)
CURSOR_COLORS = [
    "#3b82f6",  # blue
    "#ef4444",  # red
    "#22c55e",  # green
    "#f59e0b",  # amber
    "#8b5cf6",  # violet
    "#ec4899",  # pink
    "#14b8a6",  # teal
    "#f97316",  # orange
]


# y-protocols (frontend/editor/collaboration.ts): erste Zahl = Nachrichtentyp, bei Sync die zweite
# den Schritt. Schritt 1 fragt nur den Stand an; Schritt 2 und Update tragen Dokumentänderungen.
MSG_SYNC = 0
MSG_AWARENESS = 1
SYNC_STEP1 = 0


# Kennung eines Editorfensters (#1018): zufällig im Browser erzeugt, hängt an der WebSocket-Adresse (?fenster=…) und
# geht beim Statuswechsel mit. Nur Buchstaben, Ziffern und Bindestriche; alles andere gilt als „keine Kennung“.
_FENSTER_KENNUNG = re.compile(r"[A-Za-z0-9-]{8,64}")


def fenster_kennung(wert: str | None) -> str:
    """Geprüfte Fensterkennung oder ``""``."""
    wert = (wert or "").strip()
    return wert if _FENSTER_KENNUNG.fullmatch(wert) else ""


def _read_var_uint(data: bytes, pos: int) -> tuple[int, int] | None:
    """lib0-VarUint ab ``pos`` lesen: (Wert, nächste Position) oder ``None`` bei Fehlern."""
    value = 0
    shift = 0
    while pos < len(data) and shift < 35:
        byte = data[pos]
        pos += 1
        value |= (byte & 0x7F) << shift
        if byte < 0x80:
            return value, pos
        shift += 7
    return None


def ist_lesende_sync_nachricht(data_b64: str) -> bool:
    """
    Darf eine Verbindung ohne Schreibrecht diese Yjs-Nachricht senden?

    Ja nur für die Sync-Anfrage (Schritt 1, enthält keinen Inhalt) und Cursor-/Präsenzdaten.
    """
    try:
        raw = base64.b64decode(data_b64 or "", validate=True)
    except (ValueError, binascii.Error):
        return False
    head = _read_var_uint(raw, 0)
    if head is None:
        return False
    msg_type, pos = head
    if msg_type == MSG_AWARENESS:
        return True
    if msg_type != MSG_SYNC:
        return False
    step = _read_var_uint(raw, pos)
    return step is not None and step[0] == SYNC_STEP1


def _in_parteien(freigaben: Any) -> Any:
    """
    Bedingung über Mitgliedschaften: Organisationen mit bestätigter Partei im Teilbaum einer Partei, an die
    ``freigaben`` gehen (Issue #1820). Nur Vorauswahl; ob eine Freigabe das Dokument erfasst, prüft die Regel.
    """
    from django.db.models import Q

    from apps.tenants.models import partei_teilbaum, parteibaum

    parteien = set(freigaben.filter(partei__isnull=False).values_list("partei_id", flat=True))
    if not parteien:
        return Q(pk__in=[])
    baum = parteibaum()
    zweige = set().union(*(partei_teilbaum(partei, baum) for partei in parteien))
    return Q(organization__party_group_id__in=zweige, organization__partei_bestaetigt_am__isnull=False)


class DocumentCollaborationConsumer(AsyncJsonWebsocketConsumer):
    """
    WebSocket consumer for real-time document collaboration.

    Client ↔ Server protocol (JSON messages):
    - yjs_sync:  {"type": "yjs_sync", "data": "<base64>"}  — Yjs sync/update data
    - awareness: {"type": "awareness", "data": "<base64>"} — Cursor/selection state
    - yjs_save:  {"type": "yjs_save", "data": "<base64>", "html": "<p>…</p>"} — Explicit save request
                 (html optional: aktueller Editor-Inhalt für content_encrypted + Revisionen)
    - connected: {"type": "connected", "user": {...}}       — Server → Client on connect
    - yjs_state: {"type": "yjs_state", "data": "<base64>"} — Server → Client (initial state)
    - presence:  {"type": "presence", "users": [...]}       — Server → Client
    - reload:    {"type": "reload"}                         — Server → Client (z.B. nach Revision-Restore, POST-Speichern)
    - Das Fenster, das einen Statuswechsel auslöst, bekommt keine Aufforderung (Kennung ``?fenster=`` an der Adresse,
                 #1018): Es hat vorher gesichert und lädt selbst neu; sein letztes Sichern gilt nicht als veraltet.
    - reload mit Grund: {"type": "reload", "reason": "access_changed" | "access_revoked"} — Zugriff herabgestuft
                 bzw. entzogen (Issue #582); bei „access_revoked“ schließt der Server die Verbindung danach (4403)
    - Gilt nur die Sitzung der Verbindung nicht mehr (abgemeldet, beendet, neues Passwort), schließt der Server ohne
                 Nachricht mit 4440 (``apps.accounts.websocket.CLOSE_SESSION_ENDED``); der Editor verbindet einmal neu
    - yjs_save_rejected: {"type": "yjs_save_rejected", "reason": "reload_pending"} — Server → Client, yjs_save nach reload verworfen

    Entzug wirkt sofort (Issue #582): Jede Verbindung ist zusätzlich in der Gruppe ihrer Person
    (``collab_user_<id>``). Ändert sich etwas, das Zugriff nehmen kann (Freigabe, Mitgliedschaft, Rechte,
    Sichtbarkeit …), schicken Signale ``access.recheck`` an die Gruppe des Dokuments bzw. der Person
    (apps/work/motions/freigaben.py). Die Verbindung bestimmt ihre Stufe dann neu: ohne Zugriff wird sie
    getrennt, mit niedrigerer Stufe herabgestuft. Erreicht sie keine Nachricht, prüft sie ihren Zugriff
    spätestens nach ``ACCESS_RECHECK_INTERVAL_SECONDS`` selbst nach, sobald sie etwas sendet oder empfängt.
    """

    # Teilnehmer pro Dokument (prozesslokal). Bei mehreren Workern ist die
    # Zählung pro Prozess — die Disconnect-Revision ist dann konservativ
    # (wird ggf. öfter geprüft), aber niemals falsch, da inhaltsgleiche
    # Revisionen übersprungen werden.
    _participants: dict[str, int] = {}

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.document_id = None
        self.group_name = None
        # Gruppe aller offenen Bearbeitungen derselben Person (Entzug, Issue #582)
        self.user_group = None
        # Zugriff entzogen: Die Verbindung wird geschlossen und nimmt nichts mehr an (Issue #582)
        self.entzogen = False
        # Die Zugriffsprüfung ist an der Sitzung gescheitert, nicht am Zugriff der Person: eigener Schließcode
        self.sitzung_beendet = False
        self._zugriff_geprueft_um = 0.0
        self.user = None
        self.user_info = None
        self.membership_id = None
        # Organisation der Mitgliedschaft, mit der die Person bearbeitet: die Eigentümerin oder – über eine Freigabe
        # an ihre Organisation – eine andere (Issue #582); in ihrem Namen sichert die Verbindung
        self.organisation_id = None
        # Zeitpunkt (time.monotonic), zu dem eine Freigabe an eine andere Organisation abläuft: dann prüft die Verbindung
        # bei der nächsten Nachricht sofort nach, nicht erst nach ACCESS_RECHECK_INTERVAL_SECONDS
        self._ablauf_um = None
        self._counted = False
        self._save_counter = 0
        # Nach einer Reload-Aufforderung ist der Stand dieser Verbindung veraltet:
        # ein spaetes yjs_save (Tab-Wechsel, beforeunload, destroy) darf den
        # inzwischen per POST gespeicherten Inhalt nicht mehr ueberschreiben (#184).
        self.veraltet = False
        # Zuletzt gesicherter Stand (Fingerabdruck von Zustand und HTML, Fingerabdruck des Textes): Der Browser sichert
        # alle paar Sekunden, auch ohne Änderung; ein unveränderter Stand geht nicht noch einmal an den Befehl.
        self._gesichert: tuple[str, str] | None = None
        # Der Befehl hat die letzte Sicherung abgelehnt (Recht, Größe): Der Browser bekommt yjs_save_rejected
        self.sicherung_abgelehnt = False
        # Kennung des Editorfensters (#1018), leer bei älteren Clients
        self.fenster = ""

    async def connect(self):
        self.document_id = self.scope["url_route"]["kwargs"]["document_id"]
        self.group_name = f"doc_{self.document_id}"
        self.user = self.scope.get("user")
        abfrage = parse_qs((self.scope.get("query_string") or b"").decode("latin-1"))
        self.fenster = fenster_kennung((abfrage.get("fenster") or [""])[0])

        # Reject anonymous users
        if not self.user or self.user.is_anonymous:
            await self.close(code=4401)
            return

        # Check document access
        access, membership_id = await self._check_access()
        if not access:
            await self.close(code=4403)
            return
        self.membership_id = membership_id
        # „Nichtöffentliche Vorgänge“ (Issue #873): Die Verbindung liefert den Editorzustand, auch ohne dass die
        # Editorseite vorher geöffnet wurde. Der Eintrag entsteht deshalb hier, vor der Annahme der Verbindung.
        await self._log_non_public_access()

        # Assign cursor color deterministically
        color_index = hash(str(self.user.id)) % len(CURSOR_COLORS)

        self.user_info = {
            "id": str(self.user.id),
            "name": await self._get_display_name(),
            "color": CURSOR_COLORS[color_index],
            "access_level": access,
        }

        # Join the document group
        await self.channel_layer.group_add(self.group_name, self.channel_name)
        from .freigaben import user_group

        self.user_group = user_group(self.user.id)
        await self.channel_layer.group_add(self.user_group, self.channel_name)
        self._zugriff_geprueft_um = time.monotonic()
        await self.accept()

        # Track participants (for last-disconnect revision snapshot)
        self._participants[self.document_id] = self._participants.get(self.document_id, 0) + 1
        self._counted = True

        # Send connection confirmation
        await self.send_json(
            {
                "type": "connected",
                "user": self.user_info,
            }
        )

        # Always send yjs_state (even if null) so client knows when to seed from HTML
        yjs_state = await self._load_yjs_state()
        await self.send_json(
            {
                "type": "yjs_state",
                "data": base64.b64encode(yjs_state).decode("ascii") if yjs_state else None,
            }
        )

        logger.info(f"User {self.user.id} connected to document {self.document_id}")

    async def disconnect(self, close_code):
        if self.group_name:
            await self.channel_layer.group_discard(self.group_name, self.channel_name)
        if self.user_group:
            await self.channel_layer.group_discard(self.user_group, self.channel_name)

        remaining = None
        if self._counted and self.document_id in self._participants:
            self._participants[self.document_id] = max(0, self._participants[self.document_id] - 1)
            remaining = self._participants[self.document_id]
            if remaining == 0:
                self._participants.pop(self.document_id, None)

        # Letzter Teilnehmer weg → Revision vom aktuellen Stand sichern
        # (übersprungen, wenn sich seit der letzten Revision nichts geändert hat).
        if remaining == 0 and self.membership_id:
            try:
                await self._create_disconnect_revision()
            except Exception as e:
                logger.warning(f"Failed to create disconnect revision for {self.document_id}: {e}")

        logger.info(
            f"User {getattr(self.user, 'id', '?')} disconnected from document {self.document_id} (code={close_code})"
        )

    async def receive_json(self, content, **kwargs):
        if self.entzogen or not await self._zugriff_gedrosselt_pruefen():
            return
        msg_type = content.get("type")

        if msg_type == "yjs_sync":
            # Ohne Schreibrecht nur Sync-Anfragen und Cursor weiterleiten – Yjs-Änderungen
            # Lesender würden die Schreibenden übernehmen und speichern.
            if not self._darf_weiterleiten(content.get("data", "")):
                return
            # Broadcast Yjs sync update to all other clients
            await self.channel_layer.group_send(
                self.group_name,
                {
                    "type": "yjs.sync",
                    "data": content.get("data", ""),
                    "sender_channel": self.channel_name,
                },
            )

        elif msg_type == "awareness":
            await self.channel_layer.group_send(
                self.group_name,
                {
                    "type": "awareness.update",
                    "data": content.get("data", ""),
                    "sender_channel": self.channel_name,
                    "user_info": self.user_info,
                },
            )

        elif msg_type == "yjs_save":
            if self.veraltet:
                # Der Client wurde zum Neuladen aufgefordert; sein Yjs-Zustand ist aelter als
                # der gespeicherte Inhalt. Verwerfen statt persistieren.
                await self.send_json({"type": "yjs_save_rejected", "reason": "reload_pending"})
                return
            # Client sends full state (plus aktuelles HTML) for persistence
            content_hash = await self._persist_yjs_state(content.get("data", ""), content.get("html"))
            if content_hash:
                # Fingerabdruck des gespeicherten Inhalts zurückmelden: Von diesem Stand
                # geht der Client aus, wenn er später ohne Verbindung speichert (#184).
                await self.send_json({"type": "yjs_saved", "content_hash": content_hash})
            elif self.sicherung_abgelehnt:
                # Nichts gesichert: Der Editor zeigt die Sicherung als offen statt „gespeichert“
                await self.send_json({"type": "yjs_save_rejected", "reason": "abgelehnt"})

    def _schreibt(self) -> bool:
        return bool(self.user_info and self.user_info.get("access_level") == "edit")

    def _darf_weiterleiten(self, data_b64: str) -> bool:
        """Schreibende leiten alles weiter, alle anderen nur lesende Protokollnachrichten."""
        if self._schreibt():
            return True
        return ist_lesende_sync_nachricht(data_b64)

    async def _zugriff_gedrosselt_pruefen(self) -> bool:
        """
        Zugriff spätestens nach ``ACCESS_RECHECK_INTERVAL_SECONDS`` nachprüfen (Issue #582), für Schreibende wie
        Lesende. Fängt Entzüge auf, deren Nachricht die Verbindung nicht erreicht hat. ``False``: Zugriff entzogen.
        """
        jetzt = time.monotonic()
        abgelaufen = self._ablauf_um is not None and jetzt >= self._ablauf_um
        if abgelaufen or jetzt - self._zugriff_geprueft_um >= ACCESS_RECHECK_INTERVAL_SECONDS:
            await self._zugriff_neu_pruefen()
        return not self.entzogen

    async def _zugriff_neu_pruefen(self) -> None:
        """
        Zugriff nach einer Änderung neu bestimmen (Issue #582): ohne Zugriff trennen, bei niedrigerer Stufe
        herabstufen und den Client neu laden lassen. Eine höhere Stufe gilt sofort, ohne Neuladen.
        """
        if self.entzogen or not self.user_info:
            return
        self._zugriff_geprueft_um = time.monotonic()
        level, _membership_id = await self._check_access()
        if level is None:
            await self._zugriff_entziehen()
            return
        bisher = self.user_info.get("access_level")
        if level == bisher:
            return
        self.user_info["access_level"] = level
        if ACCESS_RANK.get(level, 0) < ACCESS_RANK.get(bisher, 0):
            await self.send_json({"type": "reload", "reason": "access_changed"})

    async def _zugriff_entziehen(self) -> None:
        """Verbindung ohne Zugriff sofort aus den Gruppen nehmen, den Client informieren und schließen."""
        self.entzogen = True
        if self.user_info:
            self.user_info["access_level"] = None
        # Keine Sicherung mehr im Namen der Person, deren Zugriff entzogen ist
        self.membership_id = None
        if self.group_name:
            await self.channel_layer.group_discard(self.group_name, self.channel_name)
        if self.user_group:
            await self.channel_layer.group_discard(self.user_group, self.channel_name)
        if self.sitzung_beendet:
            # Die Sitzung gilt nicht mehr, der Zugriff der Person besteht: kein „Zugriff entzogen“. Der Editor
            # verbindet mit dem Cookie neu, das der Browser jetzt hat (erneute Anmeldung, Passwortwechsel im Profil).
            from apps.accounts.websocket import CLOSE_SESSION_ENDED

            await self.close(code=CLOSE_SESSION_ENDED)
            return
        await self.send_json({"type": "reload", "reason": "access_revoked"})
        await self.close(code=4403)

    # --- Group message handlers ---

    async def access_recheck(self, event):
        """Zugriff neu prüfen – nach Entzug oder Änderung einer Freigabe, Mitgliedschaft oder Sichtbarkeit."""
        await self._zugriff_neu_pruefen()

    async def yjs_sync(self, event):
        """Forward Yjs sync to client (skip sender)."""
        if self.entzogen or not await self._zugriff_gedrosselt_pruefen():
            return
        if event.get("sender_channel") != self.channel_name:
            await self.send_json(
                {
                    "type": "yjs_sync",
                    "data": event["data"],
                }
            )

    async def awareness_update(self, event):
        """Forward awareness update to client (skip sender)."""
        if self.entzogen or not await self._zugriff_gedrosselt_pruefen():
            return
        if event.get("sender_channel") != self.channel_name:
            await self.send_json(
                {
                    "type": "awareness",
                    "data": event["data"],
                    "user_info": event.get("user_info"),
                }
            )

    async def doc_reload(self, event):
        """Ask all clients to reload the document (e.g. after revision restore or POST save)."""
        if self.fenster and event.get("ausser_fenster") == self.fenster:
            # Dieses Fenster hat den Statuswechsel ausgelöst, vorher gesichert und lädt selbst neu (#1018)
            return
        self.veraltet = True
        await self.send_json(
            {
                "type": "reload",
                "version": event.get("version"),
            }
        )

    # --- Database helpers ---

    @database_sync_to_async
    def _check_access(self):
        """
        Zugriff prüfen: (Stufe, Mitgliedschaft) oder (None, None).

        Bearbeitet wird mit der Mitgliedschaft der Person in der Eigentümerin oder – über eine Freigabe an ihre
        Organisation, Issue #582 – mit einer Mitgliedschaft in einer anderen Organisation; gilt beides, die höhere
        Stufe (bei Gleichstand die Eigentümerin). Läuft die Freigabe ab, merkt sich die Verbindung den Zeitpunkt.
        """
        from django.db.models import Q
        from django.utils import timezone

        from apps.tenants.models import Membership

        from .models import KoalitionMitglied, Motion, OrganizationShare

        try:
            # mandant: auch ein freigegebenes Dokument einer anderen Organisation; die Zugriffsstufe folgt darunter
            motion = Motion.objects.defer(*Motion.YJS_FIELDS).get(id=self.document_id)
        except Motion.DoesNotExist:
            return None, None

        # Auch ein deaktiviertes Konto beendet den Zugriff (Stand aus der Datenbank, nicht aus der Sitzung); gesperrte
        # oder beendete Organisationen wie über HTTP nicht
        aktive = Membership.objects.filter(
            user=self.user, is_active=True, user__is_active=True, organization__is_active=True
        ).select_related("organization")
        eigene = aktive.filter(organization_id=motion.organization_id).first()
        # Andere Organisationen nur ohne Gast-Zugang (Gäste erreichen über Freigaben an ihre Organisation nichts) und
        # nur, wenn die Eigentümerin dorthin gerade etwas freigibt; welche Freigabe das Dokument erfasst, prüft die Regel
        kandidaten = [eigene] if eigene is not None else []
        empfaenger = OrganizationShare.objects.active().filter(organization_id=motion.organization_id)
        in_koalitionen = KoalitionMitglied.objects.filter(
            status=KoalitionMitglied.AKTIV, koalition_id__in=empfaenger.values("koalition_id")
        ).values("organization_id")
        kandidaten += list(
            aktive.exclude(organization_id=motion.organization_id).filter(
                Q(organization_id__in=empfaenger.values("recipient_id"))
                | Q(organization_id__in=in_koalitionen)
                | _in_parteien(empfaenger),
                is_guest=False,
            )
        )
        if not kandidaten:
            return None, None

        from apps.accounts.websocket import requirement_open, session_valid

        # Sitzung beendet (Abmelden, Geräteliste, neues Passwort): Die Verbindung endet wie der Zugriff über HTTP
        if not session_valid(self, self.user):
            self.sitzung_beendet = True
            return None, None

        # Offene Pflicht zum zweiten Faktor: erst einrichten (über HTTP leitet die Middleware dorthin)
        if requirement_open(self.user):
            return None, None

        # Zentrale Stufenlogik (Motion.get_collab_access_level):
        # can_edit/can_comment berücksichtigen Autor, Berechtigungen UND
        # Share-Level (inkl. Gast-/Ordner-Freigaben und Freigaben an Organisationen) als Obergrenze - sonst
        # könnten per Freigabe Bearbeitungsberechtigte im Kollab-Modus
        # schreiben, ohne dass gespeichert wird. Zusätzlich greift die
        # Status-Sperre (gesperrte Status frieren die Bearbeitung ein,
        # motions.edit_all darf trotzdem) - dieselbe Logik wie im HTTP-Editor.
        beste = None
        for membership in kandidaten:
            level = motion.get_collab_access_level(membership)
            if level is not None and (beste is None or ACCESS_RANK[level] > ACCESS_RANK[beste[0]]):
                beste = (level, membership)
        if beste is None:
            return None, None
        level, membership = beste
        self.organisation_id = membership.organization_id
        self._ablauf_um = None
        if motion.is_external_for(membership):
            ablaeufe = [share.expires_at for share in motion._external_shares(membership) if share.expires_at]
            if ablaeufe:
                rest = (min(ablaeufe) - timezone.now()).total_seconds()
                self._ablauf_um = time.monotonic() + max(rest, 0.0)
        return level, membership.id

    @database_sync_to_async
    def _log_non_public_access(self):
        """Verbindung zu einem Dokument in „Nichtöffentliche Vorgänge“ in die Änderungshistorie schreiben."""
        from apps.tenants.models import Membership

        from . import non_public
        from .models import Motion

        # mandant: Dokument und Mitgliedschaft der Verbindung, beim Verbinden geprüft
        motion = (
            Motion.objects.select_related("folder", "organization")
            .defer("content_encrypted", *Motion.YJS_FIELDS)
            .filter(id=self.document_id)
            .first()
        )
        if motion is None or not motion.is_sworn_in_only():
            return
        # mandant: siehe oben
        membership = Membership.objects.filter(id=self.membership_id).first()
        if membership is None:
            return
        # Der Editor verbindet nach jedem Abbruch neu: ein Eintrag je Person und Dokument in zehn Minuten, nicht einer
        # je Verbindungsaufbau
        from django.core.cache import cache

        if cache.add(f"work:noe-zugriff:live:{membership.id}:{motion.id}", 1, timeout=LIVE_ACCESS_LOG_SECONDS):
            non_public.log_access(motion, membership, None, non_public.ACCESS_COLLABORATION)

    @database_sync_to_async
    def _get_display_name(self):
        return self.user.get_full_name() or self.user.email

    @database_sync_to_async
    def _load_yjs_state(self):
        """Load persisted Yjs document state."""
        from .models import Motion

        try:
            motion = Motion.objects.select_related("organization").only("organization", *Motion.YJS_FIELDS)
            # mandant: Dokument der Verbindung, beim Verbinden geprüft
            return motion.get(id=self.document_id).get_yjs_state()
        except Motion.DoesNotExist:
            return None

    @database_sync_to_async
    def _persist_yjs_state(self, data_b64, html=None):
        """
        Zustand des gemeinsamen Editors und (wenn mitgeschickt) den Text über den Befehl ``work.document.save_live``
        sichern (Issue #1590): Stufe, Status-Sperre und Fassungen prüft der Befehl bei jedem Sichern. Liefert den
        Fingerabdruck des gespeicherten Textes, ohne Text oder ohne Schreibrecht ``None``.
        """
        # Auch der Yjs-Binärzustand darf nur von Schreibberechtigten persistiert werden - sonst könnte ein Nutzer mit
        # view/comment den gemeinsamen Dokumentzustand überschreiben. Die Stufe der Verbindung entscheidet, ob es
        # etwas zu sichern gibt; ob die Person (noch) schreiben darf, prüft der Befehl.
        self.sicherung_abgelehnt = False
        if not data_b64 and html is None:
            return None
        if not (self.user_info and self.user_info.get("access_level") == "edit"):
            return None
        stand = hashlib.sha256(f"{data_b64 or ''}|{html if html is not None else '-'}".encode()).hexdigest()
        if self._gesichert is not None and self._gesichert[0] == stand:
            return self._gesichert[1] or None
        inhalt = {}
        if data_b64:
            inhalt["state"] = data_b64
        if html is not None:
            inhalt["content"] = html
        ergebnis = self._sichern(inhalt)
        if ergebnis is None:
            return None
        if ergebnis.quittung is None:
            self.sicherung_abgelehnt = True
            return None
        content_hash = ergebnis.quittung.data.get("content_hash")
        self._gesichert = (stand, content_hash or "")
        return content_hash

    def _sichern(self, inhalt):
        """``work.document.save_live`` für die Person der Verbindung; ``None``, wenn es das Dokument nicht mehr gibt."""
        from apps.work import befehle
        from apps.work.befehle.dokument_live import LIVE_SICHERN

        from .models import Motion

        # mandant: Dokument der Verbindung, beim Verbinden geprüft; gelesen wird nur, wem es gehört
        eigentuemerin = Motion.objects.filter(id=self.document_id).values_list("organization_id", flat=True).first()
        if eigentuemerin is None:
            return None
        # Im Namen der Organisation, mit deren Mitgliedschaft die Person bearbeitet (auch über eine Freigabe, #582);
        # vor der ersten Zugriffsprüfung die Eigentümerin. Der Befehl prüft Mitgliedschaft und Stufe in jedem Fall selbst.
        organisation = self.organisation_id or eigentuemerin
        ergebnis = befehle.ausfuehren_fuer(
            self.user, organisation, LIVE_SICHERN, {"document": str(self.document_id), **inhalt}
        )
        if ergebnis.problem is not None:
            # Abgelehnt (Recht, Status-Sperre, Größe) oder gescheitert: nie still, der Inhalt bleibt sonst ungesichert
            logger.warning(
                "Sicherung der Live-Bearbeitung von %s abgelehnt: %s %s",
                self.document_id,
                ergebnis.problem.status,
                ergebnis.problem.kind,
            )
        return ergebnis

    @database_sync_to_async
    def _create_disconnect_revision(self):
        """Letzte Verbindung schließt: Fassung vom aktuellen Stand (``work.document.save_live`` mit ``final``)."""
        self._sichern({"final": True})
