"""
Anwesenheit über den Echtzeit-Socket (Issue #1821, Stufe 4): „Gerade hier: …“ und „bearbeitet das gerade auch“.

Geprüft wird:

- Zwei Konten im selben Kreis sehen sich (nur den Anzeigenamen und die Prüfsummen ihrer Formulare), das eigene Konto
  (zweiter Tab) erscheint nie.
- Wer keinen Kreis hat (Gast, andere Organisation) oder in einem anderen Kreis ist, sieht nichts und wird nicht gesehen.
- Anwesenheit nur auf einem abonnierten Thema; ``raum: null`` und Trennen melden ab, Schweigen verfällt nach der Frist.
- Fällt die Kanalschicht für die Anwesenheit aus, kommen die Hinweise trotzdem an; scheitert sie bei der erneuten
  Prüfung, bleibt die Verbindung offen, ohne Anwesenheit bis zur nächsten gelungenen Prüfung. Scheitert der Rundruf
  nach dem Betreten, leert sich die Liste der eigenen Seite; das nächste Lebenszeichen betritt den Raum neu.
- Scheitert das erste Eintragen eines Themas, holt der Consumer den Abgleich mit ``seit`` nach dem gelungenen Eintragen
  nach.
- Den Kreis prüft der Consumer nach der Frist eigens, auch wenn die Seite fleißig neu abonniert; ohne Recht kommt auch
  nach dem Gehen anderer keine Liste mehr. Wer den Raum verliert, bekommt eine leere Liste.
- Verliert das Konto Rechte (Issue #1883), prüft der Consumer den Kreis sofort, nicht erst nach der Frist.
- Auf „hallo“ antwortet nur, wer in der Frist ein Lebenszeichen geschickt hat, und nur für die restliche Frist.
- ``themen.anwesenheitsgruppe``: Gruppe aus Thema und Kreis, ohne Kreis oder bei Fehlern keine.
"""

from __future__ import annotations

import asyncio
import time
import uuid
from types import SimpleNamespace
from typing import Any, cast

import pytest
from channels.layers import get_channel_layer
from channels.testing import WebsocketCommunicator

from apps.common.echtzeit import consumer as consumer_modul
from apps.common.echtzeit import sitzung, themen
from apps.common.echtzeit.consumer import OHNE_NAMEN, EchtzeitConsumer, anzeigename
from apps.common.tests import factories

ART = "testart"
ERLAUBT = uuid.UUID("11111111-1111-4111-8111-111111111111")
THEMA = f"{ART}.{ERLAUBT}"
ANDERES = f"{ART}.22222222-2222-4222-8222-222222222222"
FORMULAR = "0123456789abcdef"


@pytest.fixture
def kreise(monkeypatch: pytest.MonkeyPatch) -> dict[Any, Any]:
    """Testart mit Anwesenheit: Jedes Thema der Art ist erlaubt, der Kreis steht je Konto in ``kreise[konto.pk]``."""
    zuordnung: dict[Any, Any] = {}

    def pruefen(konto: Any, kennungen: list[uuid.UUID]) -> list[uuid.UUID]:
        return list(kennungen)

    monkeypatch.setitem(themen._arten, ART, themen.Art(ART, pruefen))
    monkeypatch.setitem(themen._kreise, ART, lambda konto, kennung: zuordnung.get(konto.pk))
    return zuordnung


@pytest.fixture
def uhr(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    """Uhr des Consumers zum Vorstellen: ``uhr[0] += sekunden``."""
    stand = [time.monotonic()]
    monkeypatch.setattr(consumer_modul, "time", SimpleNamespace(monotonic=lambda: stand[0], time=time.time))
    return stand


def _person(vorname: str, nachname: str = "Muster") -> Any:
    return cast(Any, factories).UserFactory(first_name=vorname, last_name=nachname)


async def _verbinden(konto: Any, *themen_: str) -> WebsocketCommunicator:
    kommunikator = WebsocketCommunicator(EchtzeitConsumer.as_asgi(), "/ws/echtzeit/")
    kommunikator.scope["user"] = konto
    verbunden, _ = await kommunikator.connect()
    assert verbunden
    assert (await kommunikator.receive_json_from())["type"] == "verbunden"
    await kommunikator.send_json_to({"type": "abonnieren", "themen": list(themen_ or [THEMA])})
    assert (await kommunikator.receive_json_from())["type"] == "abonniert"
    return kommunikator


async def _da(kommunikator: WebsocketCommunicator, raum: str | None = THEMA, bearbeitet: Any = ()) -> None:
    await kommunikator.send_json_to({"type": "da", "raum": raum, "bearbeitet": list(bearbeitet)})


async def _anwesend(kommunikator: WebsocketCommunicator, raum: str = THEMA) -> list[dict[str, Any]]:
    """Nächste Anwesenheitsliste (Bestätigungen einer erneuten Rechteprüfung dazwischen überspringen)."""
    nachricht = await kommunikator.receive_json_from()
    while nachricht["type"] == "abonniert":
        nachricht = await kommunikator.receive_json_from()
    assert nachricht["type"] == "anwesend", nachricht
    assert nachricht["raum"] == raum
    return cast(list[dict[str, Any]], nachricht["personen"])


async def _bis(
    kommunikator: WebsocketCommunicator, erwartet: list[dict[str, Any]], raum: str = THEMA
) -> list[dict[str, Any]]:
    """Liest Anwesenheitslisten, bis ``erwartet`` kommt (die Reihenfolge von Rundruf und Antwort ist nicht fest)."""
    for _ in range(5):
        personen = await _anwesend(kommunikator, raum)
        if personen == erwartet:
            return personen
    raise AssertionError(f"nicht angekommen: {erwartet}")


ANNA = {"name": "Anna Muster", "bearbeitet": []}
BERT = {"name": "Bert Muster", "bearbeitet": []}
CARL = {"name": "Carl Muster", "bearbeitet": []}
LEER = {"type": "anwesend", "raum": THEMA, "personen": []}


async def _alles(kommunikator: WebsocketCommunicator) -> list[dict[str, Any]]:
    """Alle Nachrichten, die gerade anstehen."""
    nachrichten = []
    while not await kommunikator.receive_nothing(timeout=0.3):
        nachrichten.append(await kommunikator.receive_json_from())
    return nachrichten


# ---- Gruppe aus Thema und Kreis --------------------------------------------------------------------------------


def test_gruppe_aus_thema_und_kreis(kreise: dict[Any, Any]) -> None:
    anna, bert, gast = (SimpleNamespace(pk=uuid.uuid4()) for _ in range(3))
    kreise.update({anna.pk: "org-1", bert.pk: "org-2"})

    gruppe = themen.anwesenheitsgruppe(anna, THEMA)

    assert gruppe is not None and gruppe.startswith(f"{themen.ANWESENHEIT}.")
    assert len(gruppe) < 100, "Grenze der Kanalschicht"
    assert str(ERLAUBT) not in gruppe and "org-1" not in gruppe, "verrät weder Thema noch Kreis"
    assert themen.anwesenheitsgruppe(SimpleNamespace(pk=anna.pk), THEMA) == gruppe, "gleicher Kreis, gleiche Gruppe"
    assert themen.anwesenheitsgruppe(bert, THEMA) not in {None, gruppe}, "anderer Kreis"
    assert themen.anwesenheitsgruppe(anna, ANDERES) not in {None, gruppe}, "anderes Thema"
    assert themen.anwesenheitsgruppe(gast, THEMA) is None, "ohne Kreis keine Anwesenheit"
    assert themen.anwesenheitsgruppe(anna, "ich.benachrichtigungen") is None
    assert themen.anwesenheitsgruppe(anna, "kaputt") is None
    assert ART in themen.mit_anwesenheit()


def test_gruppe_ohne_anmeldung_der_art_oder_bei_fehlern_keine(
    monkeypatch: pytest.MonkeyPatch, kreise: dict[Any, Any]
) -> None:
    konto = SimpleNamespace(pk=uuid.uuid4())

    def kaputt(konto: Any, kennung: uuid.UUID) -> Any:
        raise RuntimeError("Datenbank weg")

    monkeypatch.setitem(themen._kreise, ART, kaputt)
    assert themen.anwesenheitsgruppe(konto, THEMA) is None
    monkeypatch.delitem(themen._kreise, ART)
    assert themen.anwesenheitsgruppe(konto, THEMA) is None
    with pytest.raises(ValueError):
        themen.anwesenheit("nicht-angemeldet", lambda konto, kennung: None)


def test_anzeigename_nie_die_adresse() -> None:
    assert anzeigename(SimpleNamespace(get_full_name=lambda: "  Anna Muster ")) == "Anna Muster"
    assert anzeigename(SimpleNamespace(get_full_name=lambda: "", email="anna@example.org")) == OHNE_NAMEN
    assert anzeigename(SimpleNamespace()) == OHNE_NAMEN
    assert len(anzeigename(SimpleNamespace(get_full_name=lambda: "x" * 200))) == 80


# ---- Socket ----------------------------------------------------------------------------------------------------


@pytest.mark.django_db(transaction=True)
def test_zwei_im_selben_kreis_sehen_sich(kreise: dict[Any, Any]) -> None:
    anna, bert = _person("Anna"), _person("Bert")
    kreise.update({anna.pk: "org-1", bert.pk: "org-1"})

    async def lauf() -> dict[str, Any]:
        a = await _verbinden(anna)
        await _da(a)
        allein = await _anwesend(a)
        b = await _verbinden(bert)
        # ungültige Prüfsummen fallen weg, gültige kommen doppelt nur einmal an
        await _da(b, bearbeitet=[FORMULAR, FORMULAR, "zu-kurz", 7, "ABCDEF0123456789"])
        ergebnis = {
            "allein": allein,
            "anna_sieht": await _bis(a, [{"name": "Bert Muster", "bearbeitet": [FORMULAR]}]),
            "bert_sieht": await _bis(b, [{"name": "Anna Muster", "bearbeitet": []}]),
        }
        # Bert speichert: keine offenen Formulare mehr
        await _da(b)
        ergebnis["nach_speichern"] = await _anwesend(a)
        await b.disconnect()
        ergebnis["nach_bert"] = await _anwesend(a)
        ergebnis["still"] = await a.receive_nothing(timeout=0.2)
        await a.disconnect()
        return ergebnis

    ergebnis = asyncio.run(lauf())

    assert ergebnis["allein"] == []
    assert ergebnis["nach_speichern"] == [{"name": "Bert Muster", "bearbeitet": []}]
    assert ergebnis["nach_bert"] == []
    assert ergebnis["still"]


@pytest.mark.django_db(transaction=True)
def test_eigenes_konto_in_zwei_tabs_bleibt_unsichtbar(kreise: dict[Any, Any]) -> None:
    anna = _person("Anna")
    kreise[anna.pk] = "org-1"

    async def lauf() -> tuple[list[Any], bool, bool]:
        erster, zweiter = await _verbinden(anna), await _verbinden(anna)
        await _da(erster)
        allein = await _anwesend(erster)
        await _da(zweiter, bearbeitet=[FORMULAR])
        assert await _anwesend(zweiter) == []
        # Der erste Tab hört den zweiten, zeigt ihn aber nicht: Die Liste bleibt leer, also kommt nichts Neues
        still_erster = await erster.receive_nothing(timeout=0.2)
        still_zweiter = await zweiter.receive_nothing(timeout=0.2)
        await erster.disconnect()
        await zweiter.disconnect()
        return allein, still_erster, still_zweiter

    allein, still_erster, still_zweiter = asyncio.run(lauf())

    assert allein == []
    assert still_erster and still_zweiter


@pytest.mark.django_db(transaction=True)
def test_ohne_kreis_oder_in_anderem_kreis_nichts(kreise: dict[Any, Any]) -> None:
    anna, gast, fremd = _person("Anna"), _person("Gerd", "Gast"), _person("Frieda", "Fremd")
    kreise.update({anna.pk: "org-1", fremd.pk: "org-2"})  # gast: kein Kreis

    async def lauf() -> dict[str, Any]:
        a = await _verbinden(anna)
        await _da(a)
        assert await _anwesend(a) == []
        g = await _verbinden(gast)
        await _da(g, bearbeitet=[FORMULAR])
        f = await _verbinden(fremd)
        await _da(f, bearbeitet=[FORMULAR])
        ergebnis = {
            "fremd_allein": await _anwesend(f),
            "anna_still": await a.receive_nothing(timeout=0.3),
            "gast_still": await g.receive_nothing(timeout=0.1),
            "fremd_still": await f.receive_nothing(timeout=0.1),
        }
        for k in (a, g, f):
            await k.disconnect()
        return ergebnis

    ergebnis = asyncio.run(lauf())

    assert ergebnis["fremd_allein"] == [], "eigener Kreis, dort allein"
    assert ergebnis["anna_still"], "weder Gast noch andere Organisation erscheinen"
    assert ergebnis["gast_still"], "ohne Kreis kommt nie etwas"
    assert ergebnis["fremd_still"]


@pytest.mark.django_db(transaction=True)
def test_nur_auf_abonniertem_thema_und_null_meldet_ab(kreise: dict[Any, Any]) -> None:
    anna, bert = _person("Anna"), _person("Bert")
    kreise.update({anna.pk: "org-1", bert.pk: "org-1"})

    async def lauf() -> dict[str, Any]:
        a = await _verbinden(anna)
        await _da(a)
        await _anwesend(a)
        b = await _verbinden(bert, ANDERES)
        await _da(b)  # THEMA nicht abonniert: keine Anwesenheit
        ergebnis: dict[str, Any] = {"ohne_abo": await a.receive_nothing(timeout=0.2)}
        await b.send_json_to({"type": "abonnieren", "themen": [THEMA, ANDERES]})
        await b.receive_json_from()
        await _da(b)
        await _bis(a, [{"name": "Bert Muster", "bearbeitet": []}])
        await _da(b, None)  # Seite im Hintergrund
        ergebnis["nach_null"] = await _bis(a, [])
        await _da(b)
        await _bis(a, [{"name": "Bert Muster", "bearbeitet": []}])
        # Abo ohne das Thema (Seite gewechselt): Bert geht
        await b.send_json_to({"type": "abonnieren", "themen": [ANDERES]})
        ergebnis["nach_wechsel"] = await _bis(a, [])
        await a.disconnect()
        await b.disconnect()
        return ergebnis

    ergebnis = asyncio.run(lauf())

    assert ergebnis["ohne_abo"]
    assert ergebnis["nach_null"] == []
    assert ergebnis["nach_wechsel"] == []


@pytest.mark.django_db(transaction=True)
def test_direkter_wechsel_in_einen_anderen_raum(kreise: dict[Any, Any]) -> None:
    anna, bert = _person("Anna"), _person("Bert")
    kreise.update({anna.pk: "org-1", bert.pk: "org-1"})

    async def lauf() -> list[Any]:
        a = await _verbinden(anna)
        await _da(a)
        await _anwesend(a)
        b = await _verbinden(bert, THEMA, ANDERES)
        await _da(b)
        await _bis(a, [{"name": "Bert Muster", "bearbeitet": []}])
        await _alles(b)
        await _da(b, ANDERES)  # Bert öffnet im selben Tab die andere Seite
        bei_anna = await _bis(a, [])
        bei_bert = [n for n in await _alles(b) if n["type"] == "anwesend"]
        await a.disconnect()
        await b.disconnect()
        return [bei_anna, bei_bert]

    # Bert: erst die leere Liste des bisherigen Raums, dann die des neuen
    assert asyncio.run(lauf()) == [[], [LEER, {"type": "anwesend", "raum": ANDERES, "personen": []}]]


@pytest.mark.django_db(transaction=True)
def test_entzogenes_recht_verlaesst_den_raum_auch_ohne_eigenes_lebenszeichen(
    monkeypatch: pytest.MonkeyPatch, kreise: dict[Any, Any]
) -> None:
    """Bert meldet sich nicht mehr (Tab hängt) und verliert den Kreis: Wer neu kommt, sieht ihn nicht."""
    anna, bert, carl = _person("Anna"), _person("Bert"), _person("Carl")
    kreise.update({anna.pk: "org-1", bert.pk: "org-1", carl.pk: "org-1"})

    async def lauf() -> dict[str, Any]:
        a = await _verbinden(anna)
        await _da(a)
        await _anwesend(a)
        b = await _verbinden(bert)
        await _da(b)
        await _bis(a, [{"name": "Bert Muster", "bearbeitet": []}])
        await _alles(b)
        # Bert verliert die Mitgliedschaft; die Prüffrist ist vorbei
        del kreise[bert.pk]
        monkeypatch.setattr(consumer_modul, "NEU_PRUEFEN", -1.0)
        c = await _verbinden(carl)
        await _da(c)
        ergebnis = {
            "anna": await _bis(a, [{"name": "Carl Muster", "bearbeitet": []}]),
            "carl": [n for n in await _alles(c) if n["type"] == "anwesend"],
            "bert": [n for n in await _alles(b) if n["type"] == "anwesend"],
        }
        for k in (a, b, c):
            await k.disconnect()
        return ergebnis

    ergebnis = asyncio.run(lauf())

    assert ergebnis["anna"] == [{"name": "Carl Muster", "bearbeitet": []}], "Bert ist weg"
    assert not any(p["name"] == "Bert Muster" for n in ergebnis["carl"] for p in n["personen"]), "Carl sieht Bert nie"
    assert ergebnis["carl"][-1]["personen"] == [{"name": "Anna Muster", "bearbeitet": []}]
    assert not any(p["name"] == "Carl Muster" for n in ergebnis["bert"] for p in n["personen"]), "Bert sieht Carl nicht"


@pytest.mark.django_db(transaction=True)
def test_verlorener_kreis_leert_die_liste_sofort(kreise: dict[Any, Any]) -> None:
    """Aus der Organisation entfernt (Issue #1883): keine Namen mehr, auch ohne Meldung anderer vor der Prüffrist."""
    anna, bert = _person("Anna"), _person("Bert")
    kreise.update({anna.pk: "org-1", bert.pk: "org-1"})

    async def lauf() -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        a = await _verbinden(anna)
        await _da(a)
        b = await _verbinden(bert)
        await _da(b)
        await _bis(a, [BERT])
        await _bis(b, [ANNA])
        kreise[anna.pk] = None
        await get_channel_layer().group_send(sitzung.konto_gruppe(anna.pk), dict(sitzung.RECHTE))
        bei_anna, bei_bert = await _alles(a), await _alles(b)
        await a.disconnect()
        await b.disconnect()
        return bei_anna, bei_bert

    bei_anna, bei_bert = asyncio.run(lauf())

    assert bei_anna[-1] == LEER, "keine Namen mehr"
    assert bei_bert == [LEER], "die anderen sehen Anna nicht mehr"


@pytest.mark.django_db(transaction=True)
def test_ohne_lebenszeichen_verfaellt_die_anwesenheit(monkeypatch: pytest.MonkeyPatch, kreise: dict[Any, Any]) -> None:
    anna, bert = _person("Anna"), _person("Bert")
    kreise.update({anna.pk: "org-1", bert.pk: "org-1"})

    async def lauf() -> list[Any]:
        a = await _verbinden(anna)
        await _da(a)
        await _anwesend(a)
        b = await _verbinden(bert)
        await _da(b)
        await _bis(a, [{"name": "Bert Muster", "bearbeitet": []}])
        # Bert verstummt (Verbindung hängt, kein „weg“), die Frist ist vorbei: Annas Lebenszeichen räumt auf
        spaeter = time.monotonic() + consumer_modul.DA_FRIST + 1
        monkeypatch.setattr(consumer_modul, "time", SimpleNamespace(monotonic=lambda: spaeter, time=time.time))
        monkeypatch.setattr(consumer_modul, "NEU_PRUEFEN", 10.0**9)  # nur die Frist, keine neue Rechteprüfung
        await _da(a)
        personen = await _anwesend(a)
        await a.disconnect()
        await b.disconnect()
        return personen

    assert asyncio.run(lauf()) == []


@pytest.mark.django_db(transaction=True)
def test_ausfall_der_kanalschicht_kostet_nur_die_anwesenheit(
    monkeypatch: pytest.MonkeyPatch, kreise: dict[Any, Any]
) -> None:
    anna = _person("Anna")
    kreise[anna.pk] = "org-1"
    layer = get_channel_layer()
    echtes_add = type(layer).group_add

    async def group_add(self: Any, gruppe: str, kanal: str) -> None:
        if gruppe.startswith(themen.ANWESENHEIT):
            raise ConnectionError("Kanalschicht weg")
        await echtes_add(self, gruppe, kanal)

    monkeypatch.setattr(type(layer), "group_add", group_add)

    async def lauf() -> tuple[bool, dict[str, Any]]:
        a = await _verbinden(anna)
        await _da(a, bearbeitet=[FORMULAR])
        still = await a.receive_nothing(timeout=0.2)
        await layer.group_send(themen.gruppe(THEMA), {"type": "echtzeit.hinweis", "thema": THEMA, "tab": ""})
        hinweis = await a.receive_json_from()
        await a.disconnect()
        return still, hinweis

    still, hinweis = asyncio.run(lauf())

    assert still, "keine Anwesenheit, aber auch kein Abbruch"
    assert hinweis == {"type": "geaendert", "thema": THEMA}


@pytest.mark.django_db(transaction=True)
def test_wiederholtes_abonnieren_ersetzt_die_kreispruefung_nicht(kreise: dict[Any, Any], uhr: list[float]) -> None:
    """Bert verliert den Kreis, behält das Thema und abonniert neu: Sein nächstes Lebenszeichen prüft den Kreis trotzdem."""
    anna, bert = _person("Anna"), _person("Bert")
    kreise.update({anna.pk: "org-1", bert.pk: "org-1"})

    async def lauf() -> dict[str, Any]:
        a = await _verbinden(anna)
        await _da(a)
        await _anwesend(a)
        b = await _verbinden(bert)
        await _da(b)
        await _bis(a, [BERT])
        await _bis(b, [ANNA])
        await _alles(b)
        del kreise[bert.pk]
        uhr[0] += consumer_modul.NEU_PRUEFEN + 1
        # Ein neues Abo prüft Thema und Sitzung, nicht den Kreis (und setzt dessen Frist nicht zurück)
        await b.send_json_to({"type": "abonnieren", "themen": [THEMA]})
        abo = await b.receive_json_from()
        await _da(b)
        ergebnis = {"abo": abo, "anna": await _bis(a, []), "bert": await _alles(b)}
        await a.disconnect()
        await b.disconnect()
        return ergebnis

    ergebnis = asyncio.run(lauf())

    assert ergebnis["abo"]["type"] == "abonniert"
    assert ergebnis["anna"] == [], "Bert ist weg"
    assert ergebnis["bert"] == [LEER], "Bert sieht Anna nicht mehr"


@pytest.mark.django_db(transaction=True)
def test_ohne_recht_auch_nach_dem_gehen_anderer_keine_namen(kreise: dict[Any, Any], uhr: list[float]) -> None:
    """Anna verliert den Kreis, Carl geht: Annas Verbindung bekommt nicht die übrigen Namen, nur die leere Liste."""
    anna, bert, carl = _person("Anna"), _person("Bert"), _person("Carl")
    kreise.update({anna.pk: "org-1", bert.pk: "org-1", carl.pk: "org-1"})

    async def lauf() -> dict[str, Any]:
        a = await _verbinden(anna)
        await _da(a)
        await _anwesend(a)
        b = await _verbinden(bert)
        await _da(b)
        await _bis(a, [BERT])
        c = await _verbinden(carl)
        await _da(c)
        await _bis(a, [BERT, CARL])
        await _bis(b, [ANNA, CARL])
        for k in (a, b, c):
            await _alles(k)
        del kreise[anna.pk]
        uhr[0] += consumer_modul.NEU_PRUEFEN + 1
        await c.disconnect()
        ergebnis = {
            "anna": [n for n in await _alles(a) if n["type"] == "anwesend"],
            "bert": await _bis(b, []),
        }
        await a.disconnect()
        await b.disconnect()
        return ergebnis

    ergebnis = asyncio.run(lauf())

    assert ergebnis["anna"] == [LEER], "keine Namen mehr, nur die leere Liste beim Verlassen"
    assert ergebnis["bert"] == [], "Carl ging, Anna ebenfalls"


@pytest.mark.django_db(transaction=True)
def test_kanalschicht_scheitert_bei_der_erneuten_pruefung_die_verbindung_bleibt(
    monkeypatch: pytest.MonkeyPatch, kreise: dict[Any, Any], uhr: list[float]
) -> None:
    anna, bert = _person("Anna"), _person("Bert")
    kreise.update({anna.pk: "org-1", bert.pk: "org-1"})
    layer = get_channel_layer()
    echtes_add = type(layer).group_add
    # Kanäle in der Reihenfolge, in der sie das Thema eintragen (Anna zuerst); scheitern soll nur Annas Verbindung
    kanaele: list[str] = []
    kaputt: dict[str, str | None] = {"kanal": None}

    async def group_add(self: Any, gruppe: str, kanal: str) -> None:
        if gruppe == themen.gruppe(THEMA):
            if kanal not in kanaele:
                kanaele.append(kanal)
            if kanal == kaputt["kanal"]:
                raise ConnectionError("Kanalschicht weg")
        await echtes_add(self, gruppe, kanal)

    monkeypatch.setattr(type(layer), "group_add", group_add)

    async def lauf() -> dict[str, Any]:
        a = await _verbinden(anna)
        await _da(a)
        await _anwesend(a)
        b = await _verbinden(bert)
        await _da(b)
        await _bis(a, [BERT])
        await _bis(b, [ANNA])
        await _alles(a)
        await _alles(b)
        kaputt["kanal"] = kanaele[0]
        uhr[0] += consumer_modul.NEU_PRUEFEN + 1
        # Das Lebenszeichen löst die erneute Prüfung aus; die Kanalschicht scheitert dabei
        await _da(a)
        ergebnis: dict[str, Any] = {"lebenszeichen": await _alles(a), "bert": await _bis(b, [])}
        # Hinweise kommen weiter an, die Verbindung ist offen
        await layer.group_send(themen.gruppe(THEMA), {"type": "echtzeit.hinweis", "thema": THEMA, "tab": ""})
        ergebnis["hinweis"] = await a.receive_json_from()
        # Ein neues Abo der Seite behandelt den Fehler genauso
        await a.send_json_to({"type": "abonnieren", "themen": [THEMA]})
        ergebnis["abo"] = await _alles(a)
        # Die Kanalschicht ist zurück: Das nächste Lebenszeichen prüft erneut und kehrt in den Raum zurück
        kaputt["kanal"] = None
        await _da(a)
        ergebnis["wieder"] = await _bis(a, [BERT])
        await a.disconnect()
        await b.disconnect()
        return ergebnis

    ergebnis = asyncio.run(lauf())

    assert ergebnis["lebenszeichen"] == [LEER, {"type": "abonniert", "themen": [], "abgelehnt": []}], (
        "keine Anwesenheit, das Thema gilt als (noch) nicht eingetragen"
    )
    assert ergebnis["bert"] == [], "Anna hat den Raum verlassen"
    assert ergebnis["hinweis"] == {"type": "geaendert", "thema": THEMA}
    assert ergebnis["abo"] == [{"type": "abonniert", "themen": [], "abgelehnt": []}]
    assert ergebnis["wieder"] == [BERT]


@pytest.mark.django_db(transaction=True)
def test_gescheitertes_austragen_wird_beim_naechsten_abo_wiederholt(
    monkeypatch: pytest.MonkeyPatch, kreise: dict[Any, Any]
) -> None:
    anna = _person("Anna")
    kreise[anna.pk] = "org-1"
    layer = get_channel_layer()
    echtes_discard = type(layer).group_discard
    versuche: list[str] = []
    kaputt = {"an": True}

    async def group_discard(self: Any, gruppe: str, kanal: str) -> None:
        if gruppe == themen.gruppe(ANDERES):
            versuche.append(kanal)
            if kaputt["an"]:
                raise ConnectionError("Kanalschicht weg")
        await echtes_discard(self, gruppe, kanal)

    monkeypatch.setattr(type(layer), "group_discard", group_discard)

    async def lauf() -> dict[str, Any]:
        a = await _verbinden(anna, THEMA, ANDERES)
        # Die Seite braucht ANDERES nicht mehr; das Austragen scheitert
        await a.send_json_to({"type": "abonnieren", "themen": [THEMA]})
        ergebnis: dict[str, Any] = {"gescheitert": await _alles(a)}
        kaputt["an"] = False
        # Das nächste Abo trägt erneut aus, obwohl ANDERES nicht mehr in den Abos steht
        await a.send_json_to({"type": "abonnieren", "themen": [THEMA]})
        ergebnis["erneut"] = await _alles(a)
        # Danach ist nichts mehr auszutragen
        await a.send_json_to({"type": "abonnieren", "themen": [THEMA]})
        ergebnis["danach"] = await _alles(a)
        await a.disconnect()
        return ergebnis

    ergebnis = asyncio.run(lauf())

    abo = {"type": "abonniert", "themen": [THEMA], "abgelehnt": []}
    assert ergebnis == {"gescheitert": [abo], "erneut": [abo], "danach": [abo]}
    assert len(versuche) == 2, "einmal gescheitert, einmal wiederholt, danach nicht mehr"


@pytest.mark.django_db(transaction=True)
def test_gescheiterter_erstbeitritt_holt_den_abgleich_nach(
    monkeypatch: pytest.MonkeyPatch, kreise: dict[Any, Any]
) -> None:
    """Das erste Eintragen scheitert: Den Abgleich mit dem ``seit`` dieses Abos gibt es nach dem gelungenen Eintragen."""
    anna = _person("Anna")
    kreise[anna.pk] = "org-1"
    layer = get_channel_layer()
    echtes_add = type(layer).group_add
    kaputt = {"an": True}
    abgleiche: list[tuple[list[str], int]] = []

    async def group_add(self: Any, gruppe: str, kanal: str) -> None:
        if gruppe == themen.gruppe(THEMA) and kaputt["an"]:
            raise ConnectionError("Kanalschicht weg")
        await echtes_add(self, gruppe, kanal)

    def geaendert_seit(gruppen: dict[str, str], seit: int) -> list[str]:
        abgleiche.append((sorted(gruppen), seit))
        return sorted(gruppen)

    monkeypatch.setattr(type(layer), "group_add", group_add)
    monkeypatch.setattr(consumer_modul, "geaendert_seit", geaendert_seit)

    async def lauf() -> dict[str, Any]:
        a = WebsocketCommunicator(EchtzeitConsumer.as_asgi(), "/ws/echtzeit/")
        a.scope["user"] = anna
        assert (await a.connect())[0]
        await a.receive_json_from()
        await a.send_json_to({"type": "abonnieren", "themen": [THEMA, ANDERES], "seit": 1234})
        ergebnis: dict[str, Any] = {"gescheitert": await _alles(a), "abgleich_sofort": list(abgleiche)}
        kaputt["an"] = False
        # Die erneute Prüfung kommt ohne ``seit`` (etwa mit dem nächsten Abo der Seite)
        await a.send_json_to({"type": "abonnieren", "themen": [THEMA, ANDERES]})
        ergebnis["nachgeholt"] = await _alles(a)
        await a.send_json_to({"type": "abonnieren", "themen": [THEMA, ANDERES]})
        ergebnis["danach"] = await _alles(a)
        await a.disconnect()
        return ergebnis

    ergebnis = asyncio.run(lauf())

    geaendert = {"type": "geaendert", "thema": THEMA}
    abo = {"type": "abonniert", "themen": sorted([THEMA, ANDERES]), "abgelehnt": []}
    assert ergebnis["gescheitert"] == [
        {"type": "abonniert", "themen": [ANDERES], "abgelehnt": []},
        {"type": "geaendert", "thema": ANDERES},
    ], "das eingetragene Thema gleicht sofort ab, wie bisher"
    assert ergebnis["abgleich_sofort"] == [([ANDERES], 1234)]
    assert ergebnis["nachgeholt"] == [abo, geaendert], "nach dem Eintragen mit dem ursprünglichen seit"
    assert ergebnis["danach"] == [abo], "nur einmal"
    assert abgleiche == [([ANDERES], 1234), ([THEMA], 1234)]


@pytest.mark.django_db(transaction=True)
def test_gescheiterter_rundruf_nach_dem_betreten_leert_die_liste(
    monkeypatch: pytest.MonkeyPatch, kreise: dict[Any, Any]
) -> None:
    anna, bert = _person("Anna"), _person("Bert")
    kreise.update({anna.pk: "org-1", bert.pk: "org-1"})
    layer = get_channel_layer()
    echtes_send = type(layer).group_send
    # Kanal der ersten Verbindung im Raum (Anna); scheitern sollen nur ihre Rundrufe
    kanaele: list[str] = []
    kaputt: dict[str, str | None] = {"kanal": None}

    async def group_send(self: Any, gruppe: str, nachricht: dict[str, Any]) -> None:
        kanal = nachricht.get("kanal")
        if gruppe.startswith(themen.ANWESENHEIT) and isinstance(kanal, str):
            if kanal not in kanaele:
                kanaele.append(kanal)
            if kanal == kaputt["kanal"]:
                raise ConnectionError("Kanalschicht weg")
        await echtes_send(self, gruppe, nachricht)

    monkeypatch.setattr(type(layer), "group_send", group_send)

    async def lauf() -> dict[str, Any]:
        a = await _verbinden(anna)
        await _da(a)
        await _anwesend(a)
        b = await _verbinden(bert)
        await _da(b)
        await _bis(a, [BERT])
        await _bis(b, [ANNA])
        await _alles(a)
        kaputt["kanal"] = kanaele[0]
        # Lebenszeichen: Der Rundruf scheitert, Anna verlässt den Raum und sieht niemanden mehr
        await _da(a)
        ergebnis: dict[str, Any] = {"ausfall": await _alles(a)}
        # Die Kanalschicht ist zurück: Das nächste Lebenszeichen betritt den Raum neu
        kaputt["kanal"] = None
        await _da(a)
        ergebnis["wieder"] = await _bis(a, [BERT])
        await a.disconnect()
        await b.disconnect()
        return ergebnis

    ergebnis = asyncio.run(lauf())

    assert ergebnis["ausfall"] == [LEER]
    assert ergebnis["wieder"] == [BERT]


@pytest.mark.django_db(transaction=True)
def test_raumverlust_leert_die_liste_der_eigenen_seite(kreise: dict[Any, Any]) -> None:
    anna, bert = _person("Anna"), _person("Bert")
    kreise.update({anna.pk: "org-1", bert.pk: "org-1"})

    async def lauf() -> dict[str, Any]:
        a = await _verbinden(anna)
        await _da(a)
        await _anwesend(a)
        b = await _verbinden(bert, THEMA, ANDERES)
        await _da(b)
        await _bis(a, [BERT])
        await _bis(b, [ANNA])
        await _alles(b)
        # Das Abo verliert das Thema des Raums (Seite gewechselt, Recht entzogen)
        await b.send_json_to({"type": "abonnieren", "themen": [ANDERES]})
        ergebnis = {"verlust": await _alles(b)}
        # Ohne bisherigen Raum keine Liste
        await b.send_json_to({"type": "abonnieren", "themen": [ANDERES]})
        ergebnis["ohne_raum"] = await _alles(b)
        await a.disconnect()
        await b.disconnect()
        return ergebnis

    ergebnis = asyncio.run(lauf())

    abo = {"type": "abonniert", "themen": [ANDERES], "abgelehnt": []}
    assert ergebnis["verlust"] == [LEER, abo]
    assert ergebnis["ohne_raum"] == [abo]


@pytest.mark.django_db(transaction=True)
def test_hallo_erneuert_keine_abgelaufene_anwesenheit(
    monkeypatch: pytest.MonkeyPatch, kreise: dict[Any, Any], uhr: list[float]
) -> None:
    anna, bert, carl = _person("Anna"), _person("Bert"), _person("Carl")
    kreise.update({anna.pk: "org-1", bert.pk: "org-1", carl.pk: "org-1"})
    monkeypatch.setattr(consumer_modul, "NEU_PRUEFEN", 10.0**9)  # nur die Frist, keine neue Rechteprüfung

    async def lauf() -> dict[str, Any]:
        a = await _verbinden(anna)
        await _da(a)
        await _anwesend(a)
        # Annas Seite hängt: Nach der Frist ohne Lebenszeichen antwortet ihre Verbindung dem Neuen nicht
        uhr[0] += consumer_modul.DA_FRIST + 1
        b = await _verbinden(bert)
        await _da(b)
        ergebnis: dict[str, Any] = {"bert_allein": await _anwesend(b), "bert_still": await b.receive_nothing(0.3)}
        # Beide melden sich; 30 Sekunden später kommt Carl: Die Antworten gelten nur noch 40 Sekunden
        await _da(a)
        await _bis(b, [ANNA])
        uhr[0] += 30
        c = await _verbinden(carl)
        await _da(c)
        ergebnis["carl"] = await _bis(c, [ANNA, BERT])
        uhr[0] += consumer_modul.DA_FRIST - 30 + 1
        await _da(c)
        ergebnis["carl_danach"] = await _bis(c, [])
        for k in (a, b, c):
            await k.disconnect()
        return ergebnis

    ergebnis = asyncio.run(lauf())

    assert ergebnis["bert_allein"] == []
    assert ergebnis["bert_still"], "keine Antwort der hängenden Seite"
    assert ergebnis["carl"] == [ANNA, BERT]
    assert ergebnis["carl_danach"] == [], "die Antworten erneuern die Frist nicht"
