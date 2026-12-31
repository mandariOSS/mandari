# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Echtzeit-Plattform (Issue #1821): Themen, Hinweise nach dem Commit, Postausgang je Anfrage und der WebSocket.

- Themen: nur gültig geschriebene, angemeldete Arten; persönliche Themen ohne Kennung, die Gruppe bildet der Server.
- Prüfung: einmal je Art für alle Kennungen; scheitert sie, fallen nur ihre Themen weg; ohne Anmeldung gibt es nichts.
- Hinweise: erst nach dem Commit, nie nach einem Rollback; je Anfrage einmal gebündelt mit dem Tab der Anfrage.
- Quellen: Speichern und Löschen melden; reine Zeitstempel (``ignorieren``) und Fixtures (``raw``) nicht, mit ``nur``
  nur das Speichern der genannten Felder; ein Fehler beim Bestimmen der Themen bricht nie das Speichern.
- Stand: Jeder Versand merkt sich die Zeit je Gruppe; ``geaendert_seit`` nennt, was sich nach dem Ausliefern einer
  Seite geändert hat, und alles, wenn diese Zeit vergessen ist.
- WebSocket: ohne Anmeldung kein Aufbau; ``verbunden`` nennt die Serverzeit; fremde Themen und Nicht-Texte abgelehnt;
  der eigene Tab bekommt seinen Hinweis nicht; ein Abo mit ``seit`` meldet sofort, was sich in der Lücke geändert hat;
  nach Ablauf der Prüffrist zählt das aktuelle Recht, und endet dabei die Sitzung, kommt kein Hinweis mehr; endet eine
  Sitzung des Kontos (``sessions_ended``), prüft jede Verbindung des Kontos sofort und nur die beendete schließt
  (Issue #1885); zu viele Nachrichten schließen die Verbindung.
"""

from __future__ import annotations

import asyncio
import uuid
from collections.abc import Iterator
from types import SimpleNamespace
from typing import Any, cast

import pytest
from asgiref.sync import async_to_sync
from channels.layers import get_channel_layer
from channels.testing import WebsocketCommunicator
from django.contrib.auth.models import AnonymousUser
from django.core.cache import cache
from django.db import transaction
from django.db.models.signals import post_delete, post_save
from django.http import HttpRequest, HttpResponse
from django.test import RequestFactory

from apps.accounts.websocket import CLOSE_SESSION_ENDED
from apps.common.echtzeit import consumer as consumer_modul
from apps.common.echtzeit import hinweise, sitzung, themen
from apps.common.echtzeit.consumer import CLOSE_UNAUTHENTICATED, CLOSE_ZU_VIELE, EchtzeitConsumer
from apps.common.tests import factories

ART = "testart"
ERLAUBT = uuid.UUID("11111111-1111-4111-8111-111111111111")
FREMD = uuid.UUID("22222222-2222-4222-8222-222222222222")
TAB = "tab-aaaaaaaa"


@pytest.fixture
def freigaben(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    """Testart ``testart``: erlaubt ist, was in ``freigaben["erlaubt"]`` steht; zählt die Aufrufe der Prüfung."""
    zustand: dict[str, Any] = {"erlaubt": {ERLAUBT}, "aufrufe": []}

    def pruefen(konto: Any, kennungen: list[uuid.UUID]) -> list[uuid.UUID]:
        zustand["aufrufe"].append(sorted(kennungen))
        return [k for k in kennungen if k in zustand["erlaubt"]]

    monkeypatch.setitem(themen._arten, ART, themen.Art(ART, pruefen))
    monkeypatch.setattr(themen, "_ich_bereiche", {*themen._ich_bereiche, "testbereich"})
    return zustand


def _konto() -> Any:
    return SimpleNamespace(pk=uuid.uuid4(), is_authenticated=True, is_active=True)


# ---- Themen ----------------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("text", "erwartet"),
    [
        (f"{ART}.{ERLAUBT}", (ART, str(ERLAUBT))),
        ("ich.benachrichtigungen", ("ich", "benachrichtigungen")),
        ("ich.11111111-1111-4111-8111-111111111111", None),  # persönlich nie mit Kennung
        (f"{ART}.benachrichtigungen", None),  # Fachthemen nur mit UUID
        (f"{ART}.AAAAAAAA-1111-4111-8111-111111111111", None),
        ("Testart.11111111-1111-4111-8111-111111111111", None),
        (f"{ART}.{ERLAUBT}.x", None),
        ("", None),
        (42, None),
    ],
)
def test_zerlegen_nur_gueltig_geschriebene_themen(text: Any, erwartet: Any) -> None:
    assert themen.zerlegen(text) == erwartet


def test_gruppe_persoenlich_aus_dem_konto() -> None:
    konto = uuid.uuid4()
    assert themen.gruppe(f"{ART}.{ERLAUBT}") == f"echtzeit.{ART}.{ERLAUBT}"
    assert themen.gruppe("ich.glocke", konto) == f"echtzeit.ich.glocke.{konto}"
    with pytest.raises(ValueError, match="Konto"):
        themen.gruppe("ich.glocke")
    with pytest.raises(ValueError, match="Ungültiges Thema"):
        themen.gruppe("nicht gültig")


def test_registrieren_lehnt_ungueltige_namen_ab() -> None:
    for name in ("ich", "Gross", "a", "mit-strich"):
        with pytest.raises(ValueError):
            themen.registrieren(name, lambda konto, kennungen: [])


def test_erlaubte_prueft_einmal_je_art(freigaben: dict[str, Any]) -> None:
    angefragt = [
        f"{ART}.{ERLAUBT}",
        f"{ART}.{FREMD}",
        f"unbekannt.{ERLAUBT}",
        "ich.testbereich",
        "ich.nicht_angemeldet",
        "kaputt",
    ]

    assert themen.erlaubte(_konto(), angefragt) == {f"{ART}.{ERLAUBT}", "ich.testbereich"}
    assert freigaben["aufrufe"] == [sorted([ERLAUBT, FREMD])]


def test_erlaubte_ohne_anmeldung_oder_inaktiv_nichts(freigaben: dict[str, Any]) -> None:
    thema = f"{ART}.{ERLAUBT}"
    assert themen.erlaubte(None, [thema]) == set()
    assert themen.erlaubte(AnonymousUser(), [thema]) == set()
    assert themen.erlaubte(SimpleNamespace(pk=uuid.uuid4(), is_authenticated=True, is_active=False), [thema]) == set()
    assert freigaben["aufrufe"] == []


def test_gescheiterte_pruefung_kostet_nur_ihre_themen(
    monkeypatch: pytest.MonkeyPatch, freigaben: dict[str, Any]
) -> None:
    def kaputt(konto: Any, kennungen: list[uuid.UUID]) -> list[uuid.UUID]:
        raise RuntimeError("Datenbank weg")

    monkeypatch.setitem(themen._arten, "kaputte_art", themen.Art("kaputte_art", kaputt))

    erlaubt = themen.erlaubte(_konto(), [f"kaputte_art.{ERLAUBT}", f"{ART}.{ERLAUBT}"])

    assert erlaubt == {f"{ART}.{ERLAUBT}"}


# ---- Hinweise nach dem Commit ----------------------------------------------------------------------------------


@pytest.fixture
def gesendet(monkeypatch: pytest.MonkeyPatch) -> list[tuple[set[tuple[str, str]], str]]:
    """Ruft ``senden`` nicht die Kanalschicht, sondern sammelt (Einträge, Tab)."""
    aufrufe: list[tuple[set[tuple[str, str]], str]] = []
    monkeypatch.setattr(hinweise, "senden", lambda eintraege, tab="": aufrufe.append((set(eintraege), tab)))
    return aufrufe


@pytest.mark.django_db
def test_melden_erst_nach_dem_commit(django_capture_on_commit_callbacks: Any, gesendet: list[Any]) -> None:
    thema = f"{ART}.{ERLAUBT}"
    with django_capture_on_commit_callbacks(execute=True):
        hinweise.melden(thema, "ungültig")
        assert gesendet == []

    assert gesendet == [({(f"echtzeit.{ART}.{ERLAUBT}", thema)}, "")]


@pytest.mark.django_db
def test_kein_hinweis_nach_rollback(django_capture_on_commit_callbacks: Any, gesendet: list[Any]) -> None:
    with django_capture_on_commit_callbacks(execute=True) as rueckrufe:
        try:
            with transaction.atomic():
                hinweise.melden(f"{ART}.{ERLAUBT}")
                raise RuntimeError("abgebrochen")
        except RuntimeError:
            pass

    assert rueckrufe == []
    assert gesendet == []


@pytest.mark.django_db
def test_melden_ich_je_konto_eine_gruppe(django_capture_on_commit_callbacks: Any, gesendet: list[Any]) -> None:
    a, b = uuid.uuid4(), uuid.uuid4()
    with django_capture_on_commit_callbacks(execute=True):
        hinweise.melden_ich([a, None, b, a], "glocke")

    assert gesendet == [({(f"echtzeit.ich.glocke.{a}", "ich.glocke"), (f"echtzeit.ich.glocke.{b}", "ich.glocke")}, "")]


@pytest.mark.django_db
def test_postausgang_buendelt_je_anfrage_mit_tab(django_capture_on_commit_callbacks: Any, gesendet: list[Any]) -> None:
    thema = f"{ART}.{ERLAUBT}"

    def view(request: HttpRequest) -> HttpResponse:
        with django_capture_on_commit_callbacks(execute=True):
            hinweise.melden(thema)
        with django_capture_on_commit_callbacks(execute=True):
            hinweise.melden(thema, f"{ART}.{FREMD}")
        assert gesendet == []  # erst nach der Antwort
        return HttpResponse("ok")

    anfrage = RequestFactory().post("/", HTTP_X_ECHTZEIT_TAB=TAB)
    hinweise.EchtzeitMiddleware(view)(anfrage)

    assert gesendet == [
        ({(f"echtzeit.{ART}.{ERLAUBT}", thema), (f"echtzeit.{ART}.{FREMD}", f"{ART}.{FREMD}")}, TAB),
    ]


@pytest.mark.django_db
def test_postausgang_sendet_auch_nach_ausnahme_und_ignoriert_falschen_tab(
    django_capture_on_commit_callbacks: Any, gesendet: list[Any]
) -> None:
    def view(request: HttpRequest) -> HttpResponse:
        with django_capture_on_commit_callbacks(execute=True):
            hinweise.melden(f"{ART}.{ERLAUBT}")
        raise RuntimeError("nach dem Commit gescheitert")

    anfrage = RequestFactory().get("/", HTTP_X_ECHTZEIT_TAB="<script>")
    with pytest.raises(RuntimeError):
        hinweise.EchtzeitMiddleware(view)(anfrage)

    assert [tab for _, tab in gesendet] == [""]


@pytest.fixture
def uhr(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    """Uhr des Postausgangs zum Vorstellen (``uhr[0] += sekunden``)."""
    stand = [1000.0]
    monkeypatch.setattr(hinweise, "time", SimpleNamespace(monotonic=lambda: stand[0], time=lambda: stand[0]))
    return stand


@pytest.mark.django_db
def test_gebuendelt_erster_hinweis_sofort_weitere_gedrosselt_rest_am_ende(
    django_capture_on_commit_callbacks: Any, gesendet: list[Any], uhr: list[float]
) -> None:
    a, b = f"{ART}.{ERLAUBT}", f"{ART}.{FREMD}"
    eintrag_a, eintrag_b = (f"echtzeit.{a}", a), (f"echtzeit.{b}", b)

    def commit(*themen_: str) -> None:
        with django_capture_on_commit_callbacks(execute=True):
            hinweise.melden(*themen_)

    with hinweise.gebuendelt():
        commit(a)
        assert gesendet == [({eintrag_a}, "")], "der erste Hinweis geht sofort"
        uhr[0] += hinweise.SAMMELN_HOECHSTENS / 2
        commit(a)
        commit(b)
        assert len(gesendet) == 1, "innerhalb des Abstands gesammelt"
        uhr[0] += hinweise.SAMMELN_HOECHSTENS
        commit(b)
        assert gesendet[1] == ({eintrag_a, eintrag_b}, ""), "nach dem Abstand alles Gesammelte, jedes Thema einmal"
        commit(a)
        assert len(gesendet) == 2

    assert gesendet[2:] == [({eintrag_a}, "")], "der Rest am Ende"


@pytest.mark.django_db
def test_gebuendelt_sendet_den_rest_auch_nach_ausnahme_und_nichts_zurueckgerolltes(
    django_capture_on_commit_callbacks: Any, gesendet: list[Any], uhr: list[float]
) -> None:
    a, b = f"{ART}.{ERLAUBT}", f"{ART}.{FREMD}"
    with pytest.raises(RuntimeError), hinweise.gebuendelt():
        with django_capture_on_commit_callbacks(execute=True):
            hinweise.melden(a)
        with django_capture_on_commit_callbacks(execute=True):
            hinweise.melden(a)
        try:
            with django_capture_on_commit_callbacks(execute=True), transaction.atomic():
                hinweise.melden(b)
                raise ValueError("zurückgerollt")
        except ValueError:
            pass
        raise RuntimeError("Auftrag gescheitert")

    assert gesendet == [({(f"echtzeit.{a}", a)}, ""), ({(f"echtzeit.{a}", a)}, "")]


@pytest.mark.django_db
def test_gebuendelt_in_einer_anfrage_sammelt_der_postausgang_der_anfrage(
    django_capture_on_commit_callbacks: Any, gesendet: list[Any]
) -> None:
    thema = f"{ART}.{ERLAUBT}"

    def view(request: HttpRequest) -> HttpResponse:
        with hinweise.gebuendelt(), django_capture_on_commit_callbacks(execute=True):
            hinweise.melden(thema)
        assert gesendet == [], "erst nach der Antwort, mit dem Tab der Anfrage"
        return HttpResponse("ok")

    hinweise.EchtzeitMiddleware(view)(RequestFactory().post("/", HTTP_X_ECHTZEIT_TAB=TAB))

    assert gesendet == [({(f"echtzeit.{thema}", thema)}, TAB)]


def test_senden_erreicht_die_gruppe_der_kanalschicht() -> None:
    layer = get_channel_layer()
    gruppe = f"echtzeit.{ART}.{ERLAUBT}"

    async def abonnent() -> str:
        kanal: str = await layer.new_channel()
        await layer.group_add(gruppe, kanal)
        return kanal

    kanal = async_to_sync(abonnent)()
    hinweise.senden({(gruppe, f"{ART}.{ERLAUBT}")}, TAB)

    nachricht = async_to_sync(layer.receive)(kanal)
    assert nachricht == {"type": "echtzeit.hinweis", "thema": f"{ART}.{ERLAUBT}", "tab": TAB}


def test_senden_ueberlebt_ausfall_der_kanalschicht(monkeypatch: pytest.MonkeyPatch) -> None:
    class Kaputt:
        async def group_send(self, gruppe: str, nachricht: dict[str, Any]) -> None:
            raise ConnectionError("Valkey weg")

    monkeypatch.setattr("channels.layers.get_channel_layer", lambda: Kaputt())

    hinweise.senden({(f"echtzeit.{ART}.{ERLAUBT}", f"{ART}.{ERLAUBT}")})  # keine Ausnahme


#: Feste Serverzeit (ms) für die Tests zum Stand
JETZT_MS = 2_000_000_000_000


@pytest.fixture
def stand_beginn() -> Iterator[None]:
    """Stand seit einer Minute vor ``JETZT_MS`` lückenlos; danach ohne Marke (der Cache bleibt zwischen Tests)."""
    cache.set(hinweise.STAND_BEGINN, JETZT_MS - 60_000, timeout=None)
    yield
    cache.delete(hinweise.STAND_BEGINN)


def _gesendet_um(monkeypatch: pytest.MonkeyPatch, zeit_ms: int, *themen_: str) -> None:
    """``themen_`` zur Serverzeit ``zeit_ms`` senden (merkt ihren Stand)."""
    with monkeypatch.context() as zeit:
        zeit.setattr(hinweise, "_jetzt_ms", lambda: zeit_ms)
        hinweise.senden({(themen.gruppe(text), text) for text in themen_})


def test_geaendert_seit_nennt_aenderungen_nach_dem_ausliefern(
    monkeypatch: pytest.MonkeyPatch, stand_beginn: None
) -> None:
    frueher, spaeter, ruhig = (themen.thema(ART, uuid.uuid4()) for _ in range(3))
    gruppen = {text: themen.gruppe(text) for text in (frueher, spaeter, ruhig)}
    _gesendet_um(monkeypatch, JETZT_MS - 5000, frueher)
    _gesendet_um(monkeypatch, JETZT_MS, spaeter)
    monkeypatch.setattr(hinweise, "_jetzt_ms", lambda: JETZT_MS)

    assert hinweise.geaendert_seit(gruppen, JETZT_MS - 1000) == [spaeter]
    assert hinweise.geaendert_seit(gruppen, JETZT_MS - 9000) == sorted([frueher, spaeter])
    assert hinweise.geaendert_seit(gruppen, JETZT_MS) == []
    # Älter als das Fenster: Der Stand dieser Zeit ist vergessen, alles gilt als geändert
    vergessen = JETZT_MS - hinweise.STAND_SEKUNDEN * 1000 - 1
    assert hinweise.geaendert_seit(gruppen, vergessen) == sorted(gruppen)
    assert hinweise.geaendert_seit({}, vergessen) == []


def test_geaendert_seit_nach_geleertem_cache_alles(monkeypatch: pytest.MonkeyPatch, stand_beginn: None) -> None:
    """Cache geleert oder Marke verdrängt: Was davor geschah, ist unbekannt; ab dann zählt der Stand wieder."""
    thema = themen.thema(ART, uuid.uuid4())
    gruppen = {thema: themen.gruppe(thema)}
    monkeypatch.setattr(hinweise, "_jetzt_ms", lambda: JETZT_MS)
    cache.delete(hinweise.STAND_BEGINN)

    assert hinweise.geaendert_seit(gruppen, JETZT_MS - 1000) == [thema], "Seite von vor dem Leeren"
    assert cache.get(hinweise.STAND_BEGINN) == JETZT_MS
    assert hinweise.geaendert_seit(gruppen, JETZT_MS) == [], "Seite danach: ohne Hinweis unverändert"


# ---- Quellen ---------------------------------------------------------------------------------------------------


class Attrappe:
    """Modellersatz für die Signale (nur ``_meta.label``)."""

    _meta = SimpleNamespace(label="tests.Attrappe")

    def __init__(self, kennung: uuid.UUID | None) -> None:
        self.kennung = kennung


@pytest.fixture
def quelle_angemeldet(monkeypatch: pytest.MonkeyPatch) -> Iterator[list[tuple[str, ...]]]:
    gemeldet: list[tuple[str, ...]] = []
    monkeypatch.setattr(hinweise, "melden", lambda *t: gemeldet.append(t))

    def themen_der(instanz: Attrappe) -> list[str]:
        if instanz.kennung is None:
            raise AttributeError("ohne Kennung")
        return [themen.thema(ART, instanz.kennung), ""]

    hinweise.quelle(Attrappe, themen_der, ignorieren=["zuletzt_gesehen"])
    yield gemeldet
    post_save.disconnect(sender=cast(Any, Attrappe), dispatch_uid="echtzeit-speichern-tests.Attrappe-themen")
    post_delete.disconnect(sender=cast(Any, Attrappe), dispatch_uid="echtzeit-loeschen-tests.Attrappe-themen")


def test_quelle_meldet_speichern_und_loeschen(quelle_angemeldet: list[Any]) -> None:
    instanz = Attrappe(ERLAUBT)
    erwartet = (f"{ART}.{ERLAUBT}",)

    post_save.send(sender=Attrappe, instance=instanz, created=True, update_fields=None, raw=False)
    post_save.send(
        sender=Attrappe, instance=instanz, created=False, update_fields={"titel", "zuletzt_gesehen"}, raw=False
    )
    post_delete.send(sender=Attrappe, instance=instanz)

    assert quelle_angemeldet == [erwartet, erwartet, erwartet]


def test_quelle_still_bei_zeitstempel_fixtures_und_fehlern(quelle_angemeldet: list[Any]) -> None:
    post_save.send(
        sender=Attrappe, instance=Attrappe(ERLAUBT), created=False, update_fields={"zuletzt_gesehen"}, raw=False
    )
    post_save.send(sender=Attrappe, instance=Attrappe(ERLAUBT), created=True, update_fields=None, raw=True)
    post_save.send(sender=Attrappe, instance=Attrappe(None), created=True, update_fields=None, raw=False)

    assert quelle_angemeldet == []


def test_quelle_nur_fuer_genannte_felder(monkeypatch: pytest.MonkeyPatch) -> None:
    gemeldet: list[tuple[str, ...]] = []
    monkeypatch.setattr(hinweise, "melden", lambda *t: gemeldet.append(t))
    hinweise.quelle(Attrappe, lambda instanz: [themen.thema(ART, instanz.kennung)], nur=["status"])
    instanz = Attrappe(ERLAUBT)
    try:
        post_save.send(sender=Attrappe, instance=instanz, created=False, update_fields=None, raw=False)
        post_save.send(sender=Attrappe, instance=instanz, created=False, update_fields={"inhalt"}, raw=False)
        assert gemeldet == [], "Tippen (Inhalt) und Speichern ohne Felder melden nichts"
        post_save.send(
            sender=Attrappe, instance=instanz, created=False, update_fields={"status", "geaendert"}, raw=False
        )
        post_delete.send(sender=Attrappe, instance=instanz)
        assert gemeldet == [(f"{ART}.{ERLAUBT}",)] * 2
    finally:
        post_save.disconnect(sender=cast(Any, Attrappe), dispatch_uid="echtzeit-speichern-tests.Attrappe-themen")
        post_delete.disconnect(sender=cast(Any, Attrappe), dispatch_uid="echtzeit-loeschen-tests.Attrappe-themen")


# ---- WebSocket -------------------------------------------------------------------------------------------------


def _kommunikator(konto: Any) -> WebsocketCommunicator:
    kommunikator = WebsocketCommunicator(EchtzeitConsumer.as_asgi(), "/ws/echtzeit/")
    kommunikator.scope["user"] = konto
    return kommunikator


async def _verbinden(konto: Any) -> WebsocketCommunicator:
    kommunikator = _kommunikator(konto)
    verbunden, _ = await kommunikator.connect()
    assert verbunden
    nachricht = await kommunikator.receive_json_from()
    assert nachricht.keys() == {"type", "zeit"}
    assert nachricht["type"] == "verbunden"
    assert isinstance(nachricht["zeit"], int), "Serverzeit in Millisekunden für ``seit``"
    return kommunikator


async def _hinweis(thema: str, tab: str = "", konto: Any = None) -> None:
    layer = get_channel_layer()
    await layer.group_send(themen.gruppe(thema, konto), {"type": "echtzeit.hinweis", "thema": thema, "tab": tab})


@pytest.mark.django_db(transaction=True)
def test_ohne_anmeldung_kein_aufbau() -> None:
    async def lauf() -> tuple[bool, Any]:
        kommunikator = _kommunikator(AnonymousUser())
        verbunden, code = await kommunikator.connect()
        await kommunikator.disconnect()
        return verbunden, code

    assert asyncio.run(lauf()) == (False, CLOSE_UNAUTHENTICATED)


@pytest.mark.django_db(transaction=True)
def test_abonnieren_hinweis_und_eigener_tab(freigaben: dict[str, Any]) -> None:
    konto: Any = cast(Any, factories).UserFactory()
    erlaubt, fremd = f"{ART}.{ERLAUBT}", f"{ART}.{FREMD}"

    async def lauf() -> tuple[dict[str, Any], list[dict[str, Any]], bool]:
        kommunikator = await _verbinden(konto)
        # Nicht-Texte (Zahl, Liste, Objekt) fallen weg, statt das Entdoppeln zu sprengen
        liste = [erlaubt, fremd, erlaubt, 7, [erlaubt], {"thema": erlaubt}]
        await kommunikator.send_json_to({"type": "abonnieren", "themen": liste, "tab": TAB})
        abonniert: dict[str, Any] = await kommunikator.receive_json_from()
        await _hinweis(erlaubt, tab=TAB)  # Änderung aus diesem Tab: kommt nicht an
        await _hinweis(erlaubt, tab="anderer-tab")
        await _hinweis(fremd)  # nicht abonniert
        await _hinweis("ich.testbereich", konto=konto.pk)  # nicht abonniert
        angekommen = [await kommunikator.receive_json_from()]
        still = await kommunikator.receive_nothing(timeout=0.2)
        await kommunikator.disconnect()
        return abonniert, angekommen, still

    abonniert, angekommen, still = asyncio.run(lauf())

    assert abonniert == {"type": "abonniert", "themen": [erlaubt], "abgelehnt": [fremd]}
    assert angekommen == [{"type": "geaendert", "thema": erlaubt}]
    assert still


@pytest.mark.django_db(transaction=True)
def test_persoenliche_themen_nur_fuer_das_eigene_konto(freigaben: dict[str, Any]) -> None:
    anna, bert = cast(Any, factories).UserFactory(), cast(Any, factories).UserFactory()

    async def lauf() -> tuple[list[dict[str, Any]], bool]:
        bei_anna = await _verbinden(anna)
        bei_bert = await _verbinden(bert)
        for kommunikator in (bei_anna, bei_bert):
            await kommunikator.send_json_to({"type": "abonnieren", "themen": ["ich.testbereich"]})
            await kommunikator.receive_json_from()
        await _hinweis("ich.testbereich", konto=anna.pk)
        angekommen = [await bei_anna.receive_json_from()]
        still = await bei_bert.receive_nothing(timeout=0.2)
        await bei_anna.disconnect()
        await bei_bert.disconnect()
        return angekommen, still

    angekommen, still = asyncio.run(lauf())

    assert angekommen == [{"type": "geaendert", "thema": "ich.testbereich"}]
    assert still


@pytest.mark.django_db(transaction=True)
def test_nach_der_pruefzeit_zaehlt_das_aktuelle_recht(
    monkeypatch: pytest.MonkeyPatch, freigaben: dict[str, Any]
) -> None:
    konto: Any = cast(Any, factories).UserFactory()
    thema = f"{ART}.{ERLAUBT}"

    async def lauf() -> list[dict[str, Any]]:
        kommunikator = await _verbinden(konto)
        await kommunikator.send_json_to({"type": "abonnieren", "themen": [thema]})
        await kommunikator.receive_json_from()
        # Recht entzogen und Prüffrist abgelaufen: Der nächste Hinweis prüft neu und kommt nicht mehr an
        freigaben["erlaubt"] = set()
        monkeypatch.setattr(consumer_modul, "NEU_PRUEFEN", -1.0)
        await _hinweis(thema)
        erhalten = [await kommunikator.receive_json_from()]
        assert await kommunikator.receive_nothing(timeout=0.2)
        await kommunikator.disconnect()
        return erhalten

    erhalten = asyncio.run(lauf())

    assert erhalten == [{"type": "abonniert", "themen": [], "abgelehnt": [thema]}]


@pytest.mark.django_db(transaction=True)
def test_abo_mit_seit_meldet_die_luecke(
    monkeypatch: pytest.MonkeyPatch, freigaben: dict[str, Any], stand_beginn: None
) -> None:
    konto: Any = cast(Any, factories).UserFactory()
    kennungen = [uuid.uuid4() for _ in range(3)]
    freigaben["erlaubt"] |= set(kennungen)
    frueher, spaeter, ruhig = (themen.thema(ART, kennung) for kennung in kennungen)
    _gesendet_um(monkeypatch, JETZT_MS - 5000, frueher)  # vor dem Ausliefern der Seite: steht schon in ihr
    _gesendet_um(monkeypatch, JETZT_MS, spaeter)  # zwischen Ausliefern und Abo: sonst verpasst
    monkeypatch.setattr(hinweise, "_jetzt_ms", lambda: JETZT_MS)
    seit = JETZT_MS - 1000

    async def lauf() -> tuple[list[dict[str, Any]], bool, list[dict[str, Any]]]:
        kommunikator = await _verbinden(konto)
        await kommunikator.send_json_to({"type": "abonnieren", "themen": [frueher, spaeter, ruhig], "seit": seit})
        erstes = [await kommunikator.receive_json_from() for _ in range(2)]
        assert await kommunikator.receive_nothing(timeout=0.2)
        # Dieselben Themen erneut (alle 30 Minuten) und ``seit`` als Wahrheitswert: nichts Neues, kein Abgleich
        await kommunikator.send_json_to({"type": "abonnieren", "themen": [frueher, spaeter, ruhig], "seit": seit})
        await kommunikator.receive_json_from()
        still = await kommunikator.receive_nothing(timeout=0.2)
        neues = cast(Any, themen.thema(ART, ERLAUBT))
        await kommunikator.send_json_to({"type": "abonnieren", "themen": [neues], "seit": True})
        zweites = [await kommunikator.receive_json_from()]
        assert await kommunikator.receive_nothing(timeout=0.2)
        await kommunikator.disconnect()
        return erstes, still, zweites

    erstes, still, zweites = asyncio.run(lauf())

    assert erstes == [
        {"type": "abonniert", "themen": sorted([frueher, spaeter, ruhig]), "abgelehnt": []},
        {"type": "geaendert", "thema": spaeter},
    ]
    assert still
    assert [nachricht["type"] for nachricht in zweites] == ["abonniert"]


@pytest.mark.django_db(transaction=True)
def test_endet_die_sitzung_kommt_kein_hinweis_mehr(monkeypatch: pytest.MonkeyPatch, freigaben: dict[str, Any]) -> None:
    konto: Any = cast(Any, factories).UserFactory()
    thema = f"{ART}.{ERLAUBT}"
    layer = get_channel_layer()
    ausgetragen: list[str] = []
    austragen = layer.group_discard

    async def merken(gruppe: str, kanal: str) -> None:
        ausgetragen.append(gruppe)
        await austragen(gruppe, kanal)

    monkeypatch.setattr(layer, "group_discard", merken)

    async def lauf() -> list[dict[str, Any]]:
        kommunikator = await _verbinden(konto)
        await kommunikator.send_json_to({"type": "abonnieren", "themen": [thema]})
        await kommunikator.receive_json_from()
        # Prüffrist abgelaufen und Sitzung beendet: Der Hinweis prüft neu, schließt und wird nicht mehr zugestellt
        monkeypatch.setattr(consumer_modul, "session_valid", lambda consumer, konto: False)
        monkeypatch.setattr(consumer_modul, "NEU_PRUEFEN", -1.0)
        await _hinweis(thema)
        ausgaben = [await kommunikator.receive_output()]
        assert await kommunikator.receive_nothing(timeout=0.2)
        await kommunikator.disconnect()
        return ausgaben

    assert asyncio.run(lauf()) == [{"type": "websocket.close", "code": CLOSE_SESSION_ENDED}]
    assert themen.gruppe(thema) in ausgetragen, "Gruppe vor dem Schließen ausgetragen, nicht erst nach Ablauf"


@pytest.mark.django_db(transaction=True)
def test_sitzungsende_des_kontos_schliesst_sofort(monkeypatch: pytest.MonkeyPatch, freigaben: dict[str, Any]) -> None:
    """Ohne Hinweis und vor Ablauf der Prüffrist: Die Nachricht an die Gruppe des Kontos lässt sofort prüfen."""
    konto: Any = cast(Any, factories).UserFactory()
    thema = f"{ART}.{ERLAUBT}"

    async def lauf() -> list[dict[str, Any]]:
        kommunikator = await _verbinden(konto)
        await kommunikator.send_json_to({"type": "abonnieren", "themen": [thema]})
        await kommunikator.receive_json_from()
        monkeypatch.setattr(consumer_modul, "session_valid", lambda consumer, konto: False)
        await get_channel_layer().group_send(sitzung.konto_gruppe(konto.pk), dict(sitzung.EREIGNIS))
        ausgaben = [await kommunikator.receive_output()]
        # Auch ein Hinweis danach kommt nicht mehr an: Die Gruppe des Themas ist ausgetragen
        await _hinweis(thema)
        assert await kommunikator.receive_nothing(timeout=0.2)
        await kommunikator.disconnect()
        return ausgaben

    assert asyncio.run(lauf()) == [{"type": "websocket.close", "code": CLOSE_SESSION_ENDED}]


@pytest.mark.django_db(transaction=True)
def test_gilt_die_eigene_sitzung_bleibt_die_verbindung(freigaben: dict[str, Any]) -> None:
    """Die Sitzung, aus der die Person den Schritt ausgelöst hat, bleibt verbunden und bekommt weiter Hinweise."""
    konto: Any = cast(Any, factories).UserFactory()
    thema = f"{ART}.{ERLAUBT}"

    async def lauf() -> dict[str, Any]:
        kommunikator = await _verbinden(konto)
        await kommunikator.send_json_to({"type": "abonnieren", "themen": [thema]})
        await kommunikator.receive_json_from()
        await get_channel_layer().group_send(sitzung.konto_gruppe(konto.pk), dict(sitzung.EREIGNIS))
        assert await kommunikator.receive_nothing(timeout=0.2)
        await _hinweis(thema)
        nachricht: dict[str, Any] = await kommunikator.receive_json_from()
        await kommunikator.disconnect()
        return nachricht

    assert asyncio.run(lauf()) == {"type": "geaendert", "thema": thema}


@pytest.mark.django_db(transaction=True)
def test_ohne_gruppe_des_kontos_prueft_jeder_hinweis(
    monkeypatch: pytest.MonkeyPatch, freigaben: dict[str, Any]
) -> None:
    """Scheitert das Eintragen in die Gruppe des Kontos, prüft jede Zustellung sofort, nicht erst nach der Frist."""
    konto: Any = cast(Any, factories).UserFactory()
    thema = f"{ART}.{ERLAUBT}"
    layer = get_channel_layer()
    eintragen = layer.group_add

    async def ohne_konto(gruppe: str, kanal: str) -> None:
        if gruppe == sitzung.konto_gruppe(konto.pk):
            raise ConnectionError("Kanalschicht weg")
        await eintragen(gruppe, kanal)

    monkeypatch.setattr(layer, "group_add", ohne_konto)

    async def lauf() -> list[dict[str, Any]]:
        kommunikator = await _verbinden(konto)
        await kommunikator.send_json_to({"type": "abonnieren", "themen": [thema]})
        await kommunikator.receive_json_from()
        # Innerhalb der Prüffrist, die Nachricht beim Sitzungsende erreicht die Verbindung nicht
        monkeypatch.setattr(consumer_modul, "session_valid", lambda consumer, konto: False)
        await _hinweis(thema)
        ausgaben = [await kommunikator.receive_output()]
        await kommunikator.disconnect()
        return ausgaben

    assert asyncio.run(lauf()) == [{"type": "websocket.close", "code": CLOSE_SESSION_ENDED}]


@pytest.mark.django_db
def test_sitzungsende_meldet_die_gruppe_des_kontos_nach_dem_commit(
    monkeypatch: pytest.MonkeyPatch, django_capture_on_commit_callbacks: Any
) -> None:
    from apps.accounts.signals import announce_sessions_ended

    gesendet: list[str] = []
    monkeypatch.setattr(sitzung, "senden", gesendet.append)
    konto = SimpleNamespace(pk=uuid.uuid4())

    with django_capture_on_commit_callbacks(execute=True):
        announce_sessions_ended(konto)
        assert gesendet == [], "erst nach dem Commit"

    assert gesendet == [sitzung.konto_gruppe(konto.pk)]


def test_sitzungsende_ueberlebt_ausfall_der_kanalschicht(monkeypatch: pytest.MonkeyPatch) -> None:
    class Kaputt:
        async def group_send(self, gruppe: str, nachricht: dict[str, Any]) -> None:
            raise ConnectionError("Kanalschicht weg")

    monkeypatch.setattr("channels.layers.get_channel_layer", lambda *args, **kwargs: Kaputt())
    sitzung.senden(sitzung.konto_gruppe(uuid.uuid4()))


@pytest.mark.django_db(transaction=True)
def test_entzogenes_recht_wirkt_sofort_und_die_uebrigen_themen_bleiben(freigaben: dict[str, Any]) -> None:
    """Aus einer Organisation entfernt (Issue #1883): innerhalb der Prüffrist, ohne Hinweis und ohne neues Abo."""
    konto: Any = cast(Any, factories).UserFactory()
    bleibt = uuid.uuid4()
    freigaben["erlaubt"] = {ERLAUBT, bleibt}
    thema, weiteres = f"{ART}.{ERLAUBT}", f"{ART}.{bleibt}"

    async def lauf() -> list[dict[str, Any]]:
        kommunikator = await _verbinden(konto)
        await kommunikator.send_json_to({"type": "abonnieren", "themen": [thema, weiteres]})
        await kommunikator.receive_json_from()
        freigaben["erlaubt"] = {bleibt}
        await get_channel_layer().group_send(sitzung.konto_gruppe(konto.pk), dict(sitzung.RECHTE))
        erhalten = [await kommunikator.receive_json_from()]
        await _hinweis(thema)
        assert await kommunikator.receive_nothing(timeout=0.2), "das entzogene Thema schweigt"
        await _hinweis(weiteres)
        erhalten.append(await kommunikator.receive_json_from())
        await kommunikator.disconnect()
        return erhalten

    assert asyncio.run(lauf()) == [
        {"type": "abonniert", "themen": [weiteres], "abgelehnt": [thema]},
        {"type": "geaendert", "thema": weiteres},
    ]


@pytest.mark.django_db
def test_rechte_geaendert_meldet_je_konto_einmal_nach_dem_commit(
    monkeypatch: pytest.MonkeyPatch, django_capture_on_commit_callbacks: Any
) -> None:
    gesendet: list[tuple[str, Any]] = []

    def merken(gruppe: str, ereignis: Any) -> bool:
        gesendet.append((gruppe, ereignis))
        return True

    monkeypatch.setattr(sitzung, "senden", merken)
    anna, bert = uuid.uuid4(), uuid.uuid4()

    with django_capture_on_commit_callbacks(execute=True):
        sitzung.rechte_geaendert([anna, bert, str(anna), None])
        assert gesendet == [], "erst nach dem Commit"

    assert gesendet == [(gruppe, sitzung.RECHTE) for gruppe in sorted(map(sitzung.konto_gruppe, (anna, bert)))]


@pytest.mark.django_db(transaction=True)
def test_zu_viele_nachrichten_schliessen() -> None:
    konto: Any = cast(Any, factories).UserFactory()

    async def lauf() -> dict[str, Any]:
        kommunikator = await _verbinden(konto)
        for _ in range(consumer_modul.MAX_NACHRICHTEN + 1):
            await kommunikator.send_json_to({"type": "unbekannt"})
        ausgabe: dict[str, Any] = await kommunikator.receive_output()
        await kommunikator.disconnect()
        return ausgabe

    assert asyncio.run(lauf()) == {"type": "websocket.close", "code": CLOSE_ZU_VIELE}
