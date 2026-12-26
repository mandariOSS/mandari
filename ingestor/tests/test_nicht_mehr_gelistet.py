# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Nach einem Vollabgleich: Objekte, die die Quelle nicht mehr führt und nie als gelöscht gemeldet hat
(``src/sync/nicht_mehr_gelistet.py``).
"""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from types import SimpleNamespace
from typing import Any
from uuid import UUID

import httpx
import pytest

from src.client.oparl_client import FetchResult
from src.sync import nicht_mehr_gelistet
from src.sync.orchestrator import SyncOrchestrator
from tests.test_quellenanlage import BASE, _client, _ohne_pause  # noqa: F401 - autouse-Fixture

OPARL = "https://schema.oparl.org/1.1"
FEHLER = {"type": "https://schema.oparl.org/1.0/Error", "message": "The Include file does not return a value!"}


def kennung(nummer: int) -> str:
    return f"{BASE}/meeting/{nummer}"


def antwort(nummer: int, status: int = 200, data: dict[str, Any] | None = None) -> FetchResult:
    return FetchResult(url=kennung(nummer), data=data, status_code=status, error=None if data else f"HTTP {status}")


def objekt(nummer: int, **felder: Any) -> dict[str, Any]:
    return {"id": kennung(nummer), "type": f"{OPARL}/Meeting", **felder}


@pytest.mark.parametrize(
    ("result", "weg"),
    [
        (antwort(1, data=objekt(1, deleted=True)), True),  # SD.NET RIM, ALLRIS 4
        (antwort(1, 401), True),  # SessionNet
        (antwort(1, 400), True),  # more! rubin
        (antwort(1, data=FEHLER), False),  # Fehlerobjekt mit HTTP 200: Störung
        (antwort(1, 404), True),
        (antwort(1, 403), True),  # nicht mehr freigegeben
        (antwort(1, data=objekt(1)), False),
        (antwort(1, 500), False),
        (antwort(1, 0), False),  # Zeitüberschreitung, robots.txt
    ],
)
def test_was_als_verneint_gilt(result: FetchResult, weg: bool) -> None:
    assert nicht_mehr_gelistet.verneint(result) is weg


class Quelle:
    def __init__(self, antworten: dict[int, FetchResult]) -> None:
        self.antworten = antworten
        self.abrufe: list[int] = []
        self.markiert: list[tuple[str, Any]] = []

    async def abrufen(self, url: str) -> FetchResult:
        nummer = int(url.rsplit("/", 1)[1])
        self.abrufe.append(nummer)
        return self.antworten.get(nummer) or antwort(nummer, data=objekt(nummer))

    async def markieren(self, item: dict[str, Any]) -> bool:
        self.markiert.append((item["id"], item["modified"]))
        return True

    async def pruefen(self, bestand: list[int], liste: list[int], **kwargs: Any) -> nicht_mehr_gelistet.Ergebnis:
        optionen: dict[str, Any] = {"frisch": lambda _data: False, "weiter": lambda: True, **kwargs}
        return await nicht_mehr_gelistet.pruefen(
            [kennung(n) for n in bestand],
            {nicht_mehr_gelistet.schluessel(kennung(n)): kennung(n) for n in liste},
            abrufen=self.abrufen,
            markieren=self.markieren,
            **optionen,
        )


async def test_nur_verneintes_wird_markiert() -> None:
    quelle = Quelle({4: antwort(4, 401), 5: antwort(5, 500), 6: antwort(6, data=objekt(6, deleted=True, modified="x"))})
    ergebnis = await quelle.pruefen([1, 2, 3, 4, 5, 6, 7], [1, 2, 3])
    assert quelle.abrufe == [3, 4, 5, 6, 7, 3]  # die vier fehlenden zwischen zwei Gegenproben
    assert quelle.markiert == [(kennung(4), None), (kennung(6), "x")]
    assert (ergebnis.kandidaten, ergebnis.abrufe, ergebnis.markiert) == (4, 6, 2)


async def test_zugang_waehrend_der_pruefung_gesperrt() -> None:
    class Gesperrt(Quelle):
        async def abrufen(self, url: str) -> FetchResult:
            self.abrufe.append(int(url.rsplit("/", 1)[1]))
            return antwort(3, data=objekt(3)) if len(self.abrufe) == 1 else antwort(3, 403)

    quelle = Gesperrt({})
    ergebnis = await quelle.pruefen([1, 2, 3, 4, 5], [1, 2, 3])
    assert quelle.abrufe == [3, 4, 5, 3] and quelle.markiert == []
    assert "zweite Gegenprobe" in ergebnis.hinweis


async def test_http_und_https_sind_dieselbe_kennung() -> None:
    quelle = Quelle({})
    gelistet = {nicht_mehr_gelistet.schluessel(kennung(1).replace("https://", "http://")): kennung(1)}
    ergebnis = await nicht_mehr_gelistet.pruefen(
        [kennung(1)],
        gelistet,
        abrufen=quelle.abrufen,
        markieren=quelle.markieren,
        frisch=lambda _data: False,
        weiter=lambda: True,
    )
    assert ergebnis.kandidaten == 0 and quelle.abrufe == []


@pytest.mark.parametrize("probe", [antwort(3, 401), antwort(3, 0), antwort(3, data=FEHLER), antwort(3, data={"a": 1})])
async def test_gescheiterte_gegenprobe_markiert_nichts(probe: FetchResult) -> None:
    """Sperrt die Quelle den Zugang, verneint sie alles: Dann beweist die Antwort nichts."""
    quelle = Quelle({3: probe, 4: antwort(4, 401)})
    ergebnis = await quelle.pruefen([1, 2, 3, 4], [1, 2, 3])
    assert quelle.abrufe == [3] and quelle.markiert == []
    assert "Gegenprobe" in ergebnis.hinweis


async def test_unvollstaendiges_verzeichnis_wird_nicht_geprueft() -> None:
    quelle = Quelle({})
    ergebnis = await quelle.pruefen(list(range(500)), [1, 2, 3])
    assert quelle.abrufe == [] and ergebnis.kandidaten == 497 and "nur einen Teil" in ergebnis.hinweis


async def test_hoechstens_so_viele_abrufe_je_liste(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(nicht_mehr_gelistet, "MAX_JE_LISTE", 3)
    monkeypatch.setattr(nicht_mehr_gelistet, "MAX_ANTEIL", 1.0)
    quelle = Quelle({n: antwort(n, 404) for n in range(10, 20)})
    ergebnis = await quelle.pruefen([*range(10, 20), 1], [1])
    assert ergebnis.markiert == 3 and len(quelle.abrufe) == 5
    # Der Ausschnitt wechselt täglich, damit jedes Objekt an die Reihe kommt
    monkeypatch.setattr(nicht_mehr_gelistet, "date", SimpleNamespace(today=lambda: date.today() + timedelta(days=1)))
    morgen = Quelle(quelle.antworten)
    await morgen.pruefen([*range(10, 20), 1], [1])
    assert morgen.markiert != quelle.markiert


async def test_frische_loeschmarke_und_fensterende() -> None:
    quelle = Quelle({4: antwort(4, data=objekt(4, deleted=True))})
    assert (await quelle.pruefen([1, 4], [1], frisch=lambda data: data["id"] == kennung(4))).markiert == 0
    offen = iter([True, True, False])
    quelle = Quelle({n: antwort(n, 404) for n in (4, 5)})
    ergebnis = await quelle.pruefen([1, 4, 5], [1], weiter=lambda: next(offen))
    assert ergebnis.markiert == 1 and ergebnis.hinweis == "Zeitfenster abgelaufen"


# ---------------------------------------------------------------------------
# Im Vollabgleich
# ---------------------------------------------------------------------------


class Speicher:
    def __init__(self, bestand: list[int]) -> None:
        self.bestand = bestand
        self.gespeichert: list[str] = []
        self.geloescht: list[str] = []

    async def active_external_ids(self, entity_type: str, body_id: UUID) -> list[str]:
        assert entity_type == "meeting"
        return [kennung(n) for n in self.bestand]

    async def mark_entity_deleted(self, entity_type: str, external_id: str, **_: Any) -> UUID | None:
        if entity_type == "meeting":
            self.geloescht.append(external_id)
        return UUID(int=1)


def _ris(liste: list[dict[str, Any]], abbruch: bool = False) -> Any:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/body/1/meeting"):
            if "page" in request.url.params:
                return httpx.Response(400)
            links = {"next": f"{BASE}/body/1/meeting?page=2"} if abbruch else {}
            return httpx.Response(200, json={"data": liste, "links": links})
        nummer = int(request.url.path.rsplit("/", 1)[1])
        treffer = [o for o in liste if o["id"] == kennung(nummer)]
        return httpx.Response(200, json=treffer[0]) if treffer else httpx.Response(401)

    return handler


async def _vollabgleich(monkeypatch: pytest.MonkeyPatch, speicher: Speicher, handler: Any, **optionen: Any) -> int:
    orchestrator = SyncOrchestrator.__new__(SyncOrchestrator)
    orchestrator.storage = speicher  # type: ignore[assignment]

    class Prozessor:
        parse_datetime = staticmethod(lambda _wert: None)

        def process(self, item: dict[str, Any], _body: str) -> dict[str, Any]:
            return item

    async def store(_self: Any, entity: dict[str, Any], *_: Any) -> bool:
        speicher.gespeichert.append(entity["id"])
        return True

    orchestrator.processor = Prozessor()  # type: ignore[assignment]
    monkeypatch.setattr(SyncOrchestrator, "_store_entity", store)
    client = _client(handler)
    client.tombstone_delay = optionen.pop("reife", None)
    try:
        return await orchestrator._sync_entity_type(
            client, f"{BASE}/body/1/meeting", "meeting", UUID(int=2), f"{BASE}/body/1", es_deletions={}, **optionen
        )
    finally:
        await client._client.aclose()


async def test_zurueckgehaltene_loeschmarke_gilt_als_gelistet(monkeypatch: pytest.MonkeyPatch) -> None:
    # Die Liste nennt Sitzung 3 mit frischer Löschmarke, der Einzelabruf antwortet mit HTTP 401
    frisch = objekt(3, deleted=True, modified=datetime.now(UTC).isoformat())
    liste = [frisch, objekt(1)]
    ris = _ris(liste)

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(401) if request.url.path.endswith("/3") else ris(request)

    speicher = Speicher([1, 3])
    await _vollabgleich(monkeypatch, speicher, handler, full=True, reife=timedelta(hours=4))
    assert speicher.geloescht == []


async def test_vollabgleich_markiert_verschwundene_sitzungen(monkeypatch: pytest.MonkeyPatch) -> None:
    speicher = Speicher([1, 2, 3])
    assert await _vollabgleich(monkeypatch, speicher, _ris([objekt(1), objekt(2)]), full=True) == 2
    assert speicher.geloescht == [kennung(3)]


async def test_abgebrochene_liste_markiert_nichts(monkeypatch: pytest.MonkeyPatch) -> None:
    speicher = Speicher([1, 2, 3])
    with pytest.raises(Exception, match="HTTP 400"):
        await _vollabgleich(monkeypatch, speicher, _ris([objekt(1), objekt(2)], abbruch=True), full=True)
    assert speicher.gespeichert == [kennung(1), kennung(2)]
    assert speicher.geloescht == []


async def test_frisch_geloescht_gemeldetes_bleibt_im_bestand(monkeypatch: pytest.MonkeyPatch) -> None:
    """ALLRIS meldet Sitzung 2 gerade als gelöscht: zurückgehalten in der Liste und in der Einzelprüfung."""
    frisch = objekt(2, deleted=True, modified=(datetime.now(UTC) - timedelta(minutes=10)).isoformat())
    speicher = Speicher([1, 2])
    await _vollabgleich(monkeypatch, speicher, _ris([objekt(1), frisch]), full=True, reife=timedelta(hours=4))
    assert speicher.gespeichert == [kennung(1)] and speicher.geloescht == []
