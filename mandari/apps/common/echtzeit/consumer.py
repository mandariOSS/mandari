# SPDX-License-Identifier: AGPL-3.0-or-later
"""
WebSocket ``ws/echtzeit/``: eine Verbindung je Tab für alle Live-Bereiche der Seite (Issue #1821).

Protokoll (JSON):

Client → Server
    ``{"type": "abonnieren", "themen": [...], "tab": "<kennung>", "seit": <ms>}`` – die vollständige Liste der Themen
    der Seite; jede Nachricht ersetzt die vorige. ``tab``: Kennung des Tabs, damit er Hinweise auf seine eigenen Anfragen
    nicht bekommt. ``seit`` (freiwillig, Serverzeit in Millisekunden): Seit dann gilt der Stand der neuen Bereiche. Für
    neu abonnierte Themen, die sich seitdem geändert haben, kommt sofort ein Hinweis (die Lücke zwischen dem Ausliefern
    der Seite und dem Abo). Die Seite schickt die Liste nach jeder Änderung ihrer Bereiche und alle 30 Minuten.
    ``{"type": "da", "raum": "<thema>" | null, "bearbeitet": ["<16 hex>", ...]}`` – Anwesenheit auf der Seite (ein
    abonniertes Thema mit Anwesenheit) und die Formulare mit ungespeicherten Eingaben (Prüfsummen, die die Seite aus Thema
    und Formular bildet; der Server kennt die Formulare nicht). Die Seite schickt sie beim Betreten, wenn sich die
    Formulare ändern, alle ``DA_TAKT`` Sekunden als Lebenszeichen und ``null`` im Hintergrund.
Server → Client
    ``{"type": "verbunden", "zeit": <ms>}`` nach dem Aufbau (Serverzeit, für ``seit``);
    ``{"type": "abonniert", "themen": [...], "abgelehnt": [...]}`` nach jeder Prüfung; ``{"type": "geaendert",
    "thema": "..."}`` bei jeder Änderung; ``{"type": "anwesend", "raum": "...", "personen": [{"name": "...",
    "bearbeitet": [...]}]}``, wenn sich ändert, wer außer dem eigenen Konto gerade auf der Seite ist (``personen`` leer,
    wenn niemand; ohne Kreis für das Konto kommt nie etwas).

Über den Socket geht nie Inhalt. Jede Seite holt nach dem Hinweis ihren Stand per HTTP mit den eigenen Rechten.

Rechte: jedes Thema beim Abonnieren (``themen.erlaubte``) und erneut, sobald nach ``NEU_PRUEFEN`` Sekunden ein Hinweis
oder ein Lebenszeichen ankommt; dabei auch die Sitzung der Verbindung und die Pflicht zum zweiten Faktor wie in den
übrigen Consumern (``apps.accounts.websocket``). Endet die Sitzung, schließt der Server mit 4440, ohne Anmeldung mit 4401.
Endet eine Sitzung des Kontos (Signal ``sessions_ended``), prüft jede Verbindung des Kontos ihre Sitzung sofort statt erst
nach der Prüffrist (``sitzung``, Gruppe des Kontos, Issue #1885). Ist die Verbindung nicht in dieser Gruppe (Kanalschicht
gescheitert), prüft sie die Sitzung vor jeder Zustellung, bis das Eintragen beim nächsten Abo gelingt. Geht nur die
Nachricht beim Sitzungsende verloren, greift die Prüffrist: Später als ``NEU_PRUEFEN`` Sekunden nach dem Ende erreicht
eine beendete Sitzung nichts mehr.
Verliert das Konto Rechte (Mitgliedschaft, Rolle, Organisation gesperrt), prüft die Verbindung Themen und Anwesenheit
ebenso sofort neu (``echtzeit_rechte``, Issue #1883) und bleibt für die übrigen Themen des Kontos offen.
Scheitert dabei die Kanalschicht (Gruppen ein- oder austragen), bleibt die Verbindung offen: Die Abos folgen trotzdem den
Rechten (Hinweise filtert der Consumer selbst), die Prüfung gilt als unvollständig und wiederholt sich mit der nächsten
Nachricht der Seite, bis dahin gibt es keine Anwesenheit. Den Abgleich mit ``seit`` holt der Consumer je Thema nach,
sobald dessen Gruppe eingetragen ist.

Anwesenheit (Stufe 4): Nur auf einem abonnierten Thema, dessen Art Anwesenheit mit einem Kreis anmeldet
(``themen.anwesenheitsgruppe``). Die Verbindungen eines Kreises tauschen Anzeigename und Prüfsummen über eine eigene Gruppe
der Kanalschicht aus, nichts davon wird gespeichert: Wer neu kommt, ruft „hallo“, die anderen antworten ihm direkt; wer
geht oder die Verbindung verliert, meldet sich ab, sonst verfällt er nach ``DA_FRIST`` Sekunden ohne Lebenszeichen.
Den Kreis prüft der Consumer nach ``NEU_PRUEFEN`` Sekunden eigens neu (ein neues Abo ersetzt diese Prüfung nicht), ebenso
die Rechte bei jeder Meldung anderer (kommen, gehen). Verliert die Verbindung den Raum, bekommt die Seite eine leere
Liste. Auf „hallo“ antwortet nur, wer in der Frist ein eigenes Lebenszeichen geschickt hat, und nur mit der restlichen
Frist. Scheitert die Kanalschicht, gibt es eben keine Anwesenheit: Scheitert der Rundruf oder das erneute Eintragen nach
dem Betreten, verlässt die Verbindung den Raum (die Seite bekommt eine leere Liste), das nächste Lebenszeichen betritt
ihn neu. Hinweise und Seite arbeiten wie zuvor.
"""

from __future__ import annotations

import logging
import math
import re
import time
from typing import Any, Final

from asgiref.sync import sync_to_async
from channels.db import database_sync_to_async
from channels.generic.websocket import AsyncJsonWebsocketConsumer

from apps.accounts.websocket import CLOSE_SESSION_ENDED, requirement_open, session_valid

from . import themen as _themen
from .hinweise import TAB_MUSTER, geaendert_seit
from .sitzung import konto_gruppe

logger = logging.getLogger(__name__)

#: Schließcode ohne Anmeldung (wie die übrigen Consumer)
CLOSE_UNAUTHENTICATED: Final = 4401
#: Rechte spätestens nach so vielen Sekunden neu prüfen (beim nächsten Hinweis)
NEU_PRUEFEN: Final = 60.0
#: Höchstens so viele Nachrichten der Seite je Zeitfenster; darüber schließt der Server (Missbrauch, Endlosschleife)
MAX_NACHRICHTEN: Final = 30
ZEITFENSTER: Final = 60.0
CLOSE_ZU_VIELE: Final = 4429
#: Lebenszeichen der Seite (Sekunden, nur zur Doku: der Takt steht in ``echtzeit.ts``) und die Frist, nach der eine
#: Verbindung ohne Lebenszeichen als gegangen gilt
DA_TAKT: Final = 25
DA_FRIST: Final = 70.0
#: Höchstens so viele Formulare je Verbindung und Personen je Liste
MAX_FORMULARE: Final = 10
MAX_PERSONEN: Final = 20
#: Prüfsumme eines Formulars (die Seite bildet sie aus Thema und Formular)
FORMULAR: Final = re.compile(r"^[0-9a-f]{16}$")
#: Anzeigename, wenn das Konto keinen Namen hat (nie die Adresse)
OHNE_NAMEN: Final = "Eine weitere Person"


def _formulare(werte: Any) -> list[str]:
    """Gültige Prüfsummen von Formularen, entdoppelt, höchstens ``MAX_FORMULARE``."""
    if not isinstance(werte, list):
        return []
    return sorted({w for w in werte if isinstance(w, str) and FORMULAR.match(w)})[:MAX_FORMULARE]


def anzeigename(konto: Any) -> str:
    """Name, unter dem andere das Konto auf einer Seite sehen: Vor- und Nachname, sonst ``OHNE_NAMEN``."""
    try:
        name = str(konto.get_full_name() or "").strip()
    except Exception:  # noqa: BLE001 — ein unlesbarer Name soll die Anwesenheit nicht verhindern
        name = ""
    return name[:80] or OHNE_NAMEN


class EchtzeitConsumer(AsyncJsonWebsocketConsumer):  # type: ignore[misc]  # channels ohne Typangaben
    """Abos prüfen, Gruppen der Kanalschicht pflegen, Hinweise ohne Inhalt weitergeben."""

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.konto: Any = None
        self.tab = ""
        #: Thema → Gruppe der abonnierten, erlaubten Themen
        self.abos: dict[str, str] = {}
        self._geprueft_um = 0.0
        #: Gruppe des Kontos nicht eingetragen (Kanalschicht): Ohne Nachricht beim Sitzungsende prüft dann jeder Hinweis
        #: und jede Meldung der Anwesenheit die Sitzung sofort statt erst nach ``NEU_PRUEFEN`` Sekunden
        self._konto_gruppe_fehlt = False
        #: Gruppen der Abos nicht vollständig ein- oder ausgetragen (Kanalschicht): beim nächsten Anlass erneut, bis
        #: dahin keine Anwesenheit
        self._unvollstaendig = False
        #: Gruppen, deren Austragen an der Kanalschicht scheiterte: beim nächsten Abo erneut austragen
        self._austragen: set[str] = set()
        #: Thema → ``seit`` des Abos, das es brachte, solange seine Gruppe nicht eingetragen ist: Der Abgleich folgt
        #: dem ersten gelungenen Eintragen (sonst fehlten die Änderungen aus der Zwischenzeit)
        self._nachholen: dict[str, int] = {}
        self._nachrichten: list[float] = []
        # Anwesenheit: Thema und Gruppe des Raums, eigener Name, eigene Formulare, die anderen je Kanal
        self.raum: str | None = None
        self.raum_gruppe: str | None = None
        self.name = ""
        self.bearbeitet: list[str] = []
        self.andere: dict[str, dict[str, Any]] = {}
        self._ohne_raum: set[str] = set()
        self._zuletzt_anwesend: list[dict[str, Any]] | None = None
        #: Zuletzt erfolgreich geprüfter Kreis des Raums (nur hier und in ``_noch_erlaubt`` gesetzt, nie beim Abo)
        self._kreis_geprueft_um = 0.0
        #: Letztes eigenes Lebenszeichen im Raum (``da``): Antworten auf „hallo“ nur innerhalb von ``DA_FRIST``
        self._da_um = 0.0

    async def connect(self) -> None:
        konto = self.scope.get("user")
        if konto is None or not getattr(konto, "is_authenticated", False):
            await self.close(code=CLOSE_UNAUTHENTICATED)
            return
        self.konto = konto
        await self.accept()
        # Gruppe des Kontos: Endet eine seiner Sitzungen, prüft die Verbindung sofort nach (``echtzeit_sitzung``)
        await self._konto_gruppe_eintragen()
        await self.send_json({"type": "verbunden", "zeit": int(time.time() * 1000)})

    async def disconnect(self, code: int) -> None:
        await self._gehen(seite=False)
        if self.konto is not None:
            await self._sicher(self.channel_layer.group_discard(konto_gruppe(self.konto.pk), self.channel_name))
        for gruppe in set(self.abos.values()) | self._austragen:
            await self.channel_layer.group_discard(gruppe, self.channel_name)
        self.abos = {}
        self._austragen = set()

    async def receive_json(self, content: Any, **kwargs: Any) -> None:
        if self.konto is None or not isinstance(content, dict):
            return
        jetzt = time.monotonic()
        self._nachrichten = [t for t in self._nachrichten if jetzt - t < ZEITFENSTER] + [jetzt]
        if len(self._nachrichten) > MAX_NACHRICHTEN:
            await self.close(code=CLOSE_ZU_VIELE)
            return
        if content.get("type") == "da":
            raum = content.get("raum")
            await self._da(raum if isinstance(raum, str) else None, _formulare(content.get("bearbeitet")))
            return
        if content.get("type") != "abonnieren":
            return
        liste = content.get("themen")
        if not isinstance(liste, list):
            return
        tab = content.get("tab")
        self.tab = tab if isinstance(tab, str) and TAB_MUSTER.match(tab) else ""
        # Erst Texte auswählen: Listen und Objekte in der Liste ließen sich nicht als Schlüssel entdoppeln
        gewuenscht = list(dict.fromkeys(text for text in liste if isinstance(text, str)))[: _themen.MAX_THEMEN]
        seit = content.get("seit")
        await self._abonnieren(gewuenscht, seit=seit if isinstance(seit, int) and not isinstance(seit, bool) else None)

    # -- Prüfen und Gruppen ----------------------------------------------------------------------------------

    def _sitzung_gilt(self) -> bool:
        """Gilt die Sitzung der Verbindung noch, ohne offene Pflicht zum zweiten Faktor? (synchron, Datenbank)"""
        return session_valid(self, self.konto) and not requirement_open(self.konto)

    def _pruefen(self, gewuenscht: list[str]) -> set[str] | None:
        """Erlaubte Themen; ``None``, wenn die Sitzung der Verbindung nicht mehr gilt (synchron, Datenbank)."""
        if not self._sitzung_gilt():
            return None
        return _themen.erlaubte(self.konto, gewuenscht)

    async def _konto_gruppe_eintragen(self) -> None:
        """Gruppe des Kontos eintragen (Sitzungsende, ``echtzeit_sitzung``); scheitert das, prüft jede Zustellung."""
        gruppe = konto_gruppe(self.konto.pk)
        self._konto_gruppe_fehlt = not await self._sicher(self.channel_layer.group_add(gruppe, self.channel_name))

    async def _sitzung_beendet(self) -> None:
        """Abos austragen und mit 4440 schließen."""
        # Erst austragen, dann vergessen: ``disconnect`` kennt die Gruppen danach nicht mehr (geschlossen wird auch,
        # wenn die Kanalschicht dabei scheitert)
        for gruppe in set(self.abos.values()) | self._austragen:
            await self._sicher(self.channel_layer.group_discard(gruppe, self.channel_name))
        self.abos = {}
        self._austragen = set()
        self._nachholen = {}
        await self.close(code=CLOSE_SESSION_ENDED)

    async def _abonnieren(self, gewuenscht: list[str], *, seit: int | None = None) -> bool:
        """Abos auf die erlaubten Themen setzen; ``False``, wenn die Sitzung endete (Verbindung geschlossen)."""
        erlaubt = await database_sync_to_async(self._pruefen)(gewuenscht)
        if erlaubt is None:
            await self._sitzung_beendet()
            return False
        self._geprueft_um = time.monotonic()
        # Auch die Gruppe des Kontos erneut: Die Kanalschicht vergisst Mitglieder nach einem Tag
        await self._konto_gruppe_eintragen()
        neu = {text: _themen.gruppe(text, self.konto.pk) for text in erlaubt}
        # Auch Gruppen, deren Austragen zuletzt scheiterte: Sie stehen nicht mehr in den Abos
        weg = (set(self.abos.values()) | self._austragen) - set(neu.values())
        # Scheitert die Kanalschicht, bleibt die Verbindung offen (``_sicher``): Die Abos folgen trotzdem den Rechten,
        # Hinweise auf andere Themen filtert ``echtzeit_hinweis``; nicht eingetragene Gruppen kommen beim nächsten
        # Anlass erneut dran
        nicht_ausgetragen: set[str] = set()
        for gruppe in weg:
            if not await self._sicher(self.channel_layer.group_discard(gruppe, self.channel_name)):
                nicht_ausgetragen.add(gruppe)
        # Auch bestehende Gruppen erneut eintragen: Die Kanalschicht vergisst Mitglieder nach einem Tag
        fehlen: set[str] = set()
        for gruppe in set(neu.values()):
            if not await self._sicher(self.channel_layer.group_add(gruppe, self.channel_name)):
                fehlen.add(gruppe)
        hinzu = {text: gruppe for text, gruppe in neu.items() if text not in self.abos}
        # Abgleich mit ``seit`` je Thema erst, wenn seine Gruppe eingetragen ist; Themen ohne Abo fallen weg
        offen = {text: wert for text, wert in self._nachholen.items() if text in neu}
        if seit is not None:
            for text in hinzu:
                offen.setdefault(text, seit)
        abgleich = {text: wert for text, wert in offen.items() if neu[text] not in fehlen}
        self._nachholen = {text: wert for text, wert in offen.items() if text not in abgleich}
        self.abos = neu
        self._austragen = nicht_ausgetragen
        self._unvollstaendig = bool(nicht_ausgetragen) or bool(fehlen)
        self._ohne_raum.clear()
        # Unvollständig geprüft: keine Anwesenheit, bis eine Prüfung ganz gelingt
        if self.raum is not None and (self.raum not in self.abos or self._unvollstaendig):
            await self._gehen()
        abgelehnt = sorted(set(gewuenscht) - erlaubt)
        # Nur Themen, deren Gruppe eingetragen ist: Für die übrigen kommen (noch) keine Hinweise
        angenommen = sorted(text for text in erlaubt if neu[text] not in fehlen)
        await self.send_json({"type": "abonniert", "themen": angenommen, "abgelehnt": abgelehnt})
        # Nach dem Eintragen nachsehen: Was sich danach ändert, kommt über die Gruppe, was davor, steht im Stand
        je_seit: dict[int, dict[str, str]] = {}
        for text, wert in abgleich.items():
            je_seit.setdefault(wert, {})[text] = neu[text]
        for wert, gruppen in je_seit.items():
            for thema in await sync_to_async(geaendert_seit)(gruppen, wert):
                await self.send_json({"type": "geaendert", "thema": thema})
        return True

    # -- Hinweise aus der Kanalschicht -----------------------------------------------------------------------

    async def echtzeit_hinweis(self, event: dict[str, Any]) -> None:
        thema = event.get("thema")
        if not isinstance(thema, str) or thema not in self.abos:
            return
        # Der Tab, der die Änderung selbst geschickt hat, hat ihre Antwort schon
        if self.tab and event.get("tab") == self.tab:
            return
        faellig = self._konto_gruppe_fehlt or time.monotonic() - self._geprueft_um > NEU_PRUEFEN
        if faellig and (not await self._abonnieren(list(self.abos)) or thema not in self.abos):
            return
        await self.send_json({"type": "geaendert", "thema": thema})

    async def echtzeit_sitzung(self, event: dict[str, Any]) -> None:
        """Eine Sitzung des Kontos endete: die eigene sofort prüfen; gilt sie nicht mehr, schließen (Issue #1885)."""
        if self.konto is None or await database_sync_to_async(self._sitzung_gilt)():
            return
        await self._sitzung_beendet()

    async def echtzeit_rechte(self, event: dict[str, Any]) -> None:
        """
        Rechte des Kontos geändert (aus einer Organisation entfernt, Rolle entzogen, Issue #1883): Themen und Anwesenheit
        sofort neu prüfen statt erst nach ``NEU_PRUEFEN`` Sekunden. Was wegfällt, erfährt die Seite mit ``abonniert``.
        """
        if self.konto is None:
            return
        self._geprueft_um = self._kreis_geprueft_um = -math.inf
        await self._noch_erlaubt()

    # -- Anwesenheit -----------------------------------------------------------------------------------------------

    def _raum_pruefen(self, raum: str) -> tuple[str | None, str]:
        """Gruppe der Anwesenheit und eigener Name (synchron, Datenbank); ``None`` ohne Anwesenheit."""
        return _themen.anwesenheitsgruppe(self.konto, raum), anzeigename(self.konto)

    async def _noch_erlaubt(self) -> bool:
        """
        Darf die Verbindung (weiter) Anwesenheit sehen und zeigen? Nach ``NEU_PRUEFEN`` Sekunden Rechte und Sitzung neu
        prüfen, nach einer unvollständigen Prüfung sofort; den Kreis des Raums nach ``NEU_PRUEFEN`` Sekunden eigens
        (ein Abo der Seite prüft ihn nicht). Auch wenn nur andere sich melden: Eine Verbindung ohne eigene Nachrichten
        bliebe sonst im Raum. ``False``: keine Anwesenheit (Verbindung beendet, Prüfung unvollständig, Kreis verloren;
        den Raum hat sie dann schon verlassen).
        """
        faellig = self._unvollstaendig or self._konto_gruppe_fehlt or time.monotonic() - self._geprueft_um > NEU_PRUEFEN
        if self.abos and faellig and not await self._abonnieren(list(self.abos)):
            return False
        if self._unvollstaendig:
            return False
        if self.raum is not None and time.monotonic() - self._kreis_geprueft_um > NEU_PRUEFEN:
            # Kreis neu bestimmen: Mitgliedschaft oder Rechte können sich geändert haben
            gruppe, _ = await database_sync_to_async(self._raum_pruefen)(self.raum)
            if gruppe != self.raum_gruppe:
                await self._gehen()
                return False
            self._kreis_geprueft_um = time.monotonic()
        return True

    async def _da(self, raum: str | None, bearbeitet: list[str]) -> None:
        """Anwesenheit setzen, ändern oder beenden (``raum`` ``None``)."""
        if not await self._noch_erlaubt():
            return
        if raum is None or raum not in self.abos or raum in self._ohne_raum:
            await self._gehen()
            return
        if raum != self.raum:
            await self._gehen()
            gruppe, name = await database_sync_to_async(self._raum_pruefen)(raum)
            if gruppe is None:
                self._ohne_raum.add(raum)
                return
            if not await self._sicher(self.channel_layer.group_add(gruppe, self.channel_name)):
                return
            self.raum, self.raum_gruppe, self.name, self.bearbeitet = raum, gruppe, name, bearbeitet
            self._kreis_geprueft_um = self._da_um = time.monotonic()
            if not await self._rundruf(hallo=True):
                await self._gehen()
                return
            await self._anwesende_senden()
            return
        self.bearbeitet = bearbeitet
        self._da_um = time.monotonic()
        # Erneut eintragen: Die Kanalschicht vergisst Mitglieder einer Gruppe nach einem Tag (wie bei den Abos).
        # Scheitert sie, verlässt die Verbindung den Raum (die Seite bekommt eine leere Liste); das nächste
        # Lebenszeichen betritt ihn neu
        if not (
            await self._sicher(self.channel_layer.group_add(self.raum_gruppe, self.channel_name))
            and await self._rundruf()
        ):
            await self._gehen()
            return
        if self._aufraeumen():
            await self._anwesende_senden()

    def _stand(self, *, hallo: bool = False, rest: float | None = None) -> dict[str, Any]:
        """Eigener Stand für den Raum; ``rest``: restliche Frist (Antwort auf „hallo“), sonst gilt ``DA_FRIST``."""
        stand: dict[str, Any] = {
            "type": "echtzeit.da",
            "gruppe": self.raum_gruppe,
            "kanal": self.channel_name,
            "konto": str(self.konto.pk),
            "name": self.name,
            "bearbeitet": self.bearbeitet,
            "hallo": hallo,
        }
        if rest is not None:
            stand["rest"] = rest
        return stand

    async def _rundruf(self, *, hallo: bool = False) -> bool:
        """Eigenen Stand an den Raum schicken; ``False``, wenn die Kanalschicht dabei scheitert."""
        if self.raum_gruppe is None:
            return True
        return await self._sicher(self.channel_layer.group_send(self.raum_gruppe, self._stand(hallo=hallo)))

    async def _gehen(self, *, seite: bool = True) -> None:
        """
        Den Raum verlassen und es den anderen sagen (auch beim Trennen). Zeigt die eigene Seite noch jemanden, bekommt
        sie eine leere Liste (``seite``; nicht beim Trennen): Sie hielte die Namen sonst bis zum Neuladen.
        """
        gruppe, raum = self.raum_gruppe, self.raum
        if seite and raum is not None and self._zuletzt_anwesend:
            await self.send_json({"type": "anwesend", "raum": raum, "personen": []})
        self.raum = self.raum_gruppe = None
        self.andere = {}
        self.bearbeitet = []
        self._zuletzt_anwesend = None
        if gruppe is None:
            return
        await self._sicher(self.channel_layer.group_discard(gruppe, self.channel_name))
        await self._sicher(
            self.channel_layer.group_send(
                gruppe, {"type": "echtzeit.weg", "gruppe": gruppe, "kanal": self.channel_name}
            )
        )

    async def _sicher(self, aufruf: Any) -> bool:
        """Aufruf der Kanalschicht; scheitert sie, gibt es eben keine Anwesenheit (``False``)."""
        try:
            await aufruf
        except Exception:  # noqa: BLE001 — Anwesenheit ist entbehrlich, die Verbindung nicht
            logger.debug("Echtzeit: Anwesenheit über die Kanalschicht gescheitert", exc_info=True)
            return False
        return True

    def _aufraeumen(self) -> bool:
        """Verbindungen ohne Lebenszeichen seit ``DA_FRIST`` vergessen; ``True``, wenn jemand ging."""
        jetzt = time.monotonic()
        weg = [kanal for kanal, eintrag in self.andere.items() if eintrag["bis"] < jetzt]
        for kanal in weg:
            del self.andere[kanal]
        return bool(weg)

    async def _anwesende_senden(self) -> None:
        """
        Wer außer dem eigenen Konto da ist (je Konto einmal, nach Namen), nur wenn es sich geändert hat. Jeder Aufrufer
        prüft vorher die Rechte (``_noch_erlaubt``).
        """
        if self.raum is None:
            return
        eigenes = str(self.konto.pk)
        je_konto: dict[str, dict[str, Any]] = {}
        for eintrag in self.andere.values():
            if eintrag["konto"] == eigenes:
                continue
            person = je_konto.setdefault(eintrag["konto"], {"name": eintrag["name"], "bearbeitet": set()})
            person["bearbeitet"] |= set(eintrag["bearbeitet"])
        personen = sorted(
            ({"name": p["name"], "bearbeitet": sorted(p["bearbeitet"])} for p in je_konto.values()),
            key=lambda p: (p["name"].casefold(), p["bearbeitet"]),
        )[:MAX_PERSONEN]
        if personen == self._zuletzt_anwesend:
            return
        self._zuletzt_anwesend = personen
        await self.send_json({"type": "anwesend", "raum": self.raum, "personen": personen})

    async def echtzeit_da(self, event: dict[str, Any]) -> None:
        """Stand einer anderen Verbindung im Raum (Rundruf oder direkte Antwort auf „hallo“)."""
        kanal, konto, name = event.get("kanal"), event.get("konto"), event.get("name")
        if (
            self.raum_gruppe is None
            or event.get("gruppe") != self.raum_gruppe
            or not isinstance(kanal, str)
            or kanal == self.channel_name
            or not isinstance(konto, str)
            or not isinstance(name, str)
        ):
            return
        # Wer nichts mehr sehen darf, sieht auch niemanden mehr und antwortet keinem
        if not await self._noch_erlaubt() or event.get("gruppe") != self.raum_gruppe:
            return
        # Direkte Antwort auf „hallo“: nur für die restliche Frist ihres letzten Lebenszeichens
        rest = event.get("rest")
        frist = DA_FRIST
        if isinstance(rest, (int, float)) and not isinstance(rest, bool):
            frist = min(max(float(rest), 0.0), DA_FRIST)
        jetzt = time.monotonic()
        if frist > 0:
            self.andere[kanal] = {
                "konto": konto,
                "name": name[:80] or OHNE_NAMEN,
                "bearbeitet": _formulare(event.get("bearbeitet")),
                "bis": jetzt + frist,
            }
        # Nur dem Neuen antworten, nicht allen (sonst je Betreten ein Rundruf aller), und nur mit einem Lebenszeichen in
        # der Frist: Eine hängende Seite erschiene sonst beim Neuen wieder als anwesend
        eigener_rest = DA_FRIST - (jetzt - self._da_um)
        if event.get("hallo") and eigener_rest > 0:
            await self._sicher(self.channel_layer.send(kanal, self._stand(rest=eigener_rest)))
        self._aufraeumen()
        await self._anwesende_senden()

    async def echtzeit_weg(self, event: dict[str, Any]) -> None:
        """Eine andere Verbindung hat den Raum verlassen."""
        if self.raum_gruppe is None or event.get("gruppe") != self.raum_gruppe:
            return
        # Wie beim Kommen: Wer nichts mehr sehen darf, bekommt auch nach dem Gehen anderer keine Liste mehr
        if not await self._noch_erlaubt() or event.get("gruppe") != self.raum_gruppe:
            return
        if self.andere.pop(str(event.get("kanal")), None) is not None:
            await self._anwesende_senden()
