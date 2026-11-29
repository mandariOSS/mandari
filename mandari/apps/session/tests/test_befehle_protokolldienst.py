# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Anbindung an einen Protokolldienst über Befehle (Issue #1592, ``apps/session/befehle/protokolldienst.py``).

Die Oberfläche (Einstellungsseite, Übernehmen und Verwerfen auf der Seite der Niederschrift) prüft
``test_protokolldienst_rueckweg.py``; hier steht derselbe Weg über die gemeinsame Schnittstelle
``POST /api/mandari/v1/session/<mandant>/befehle/<befehl>/v1``: Rechte, Mandantentrennung, Sichtbarkeit
nichtöffentlicher Sitzungen, Fehler am Feld und dass kein Schlüssel in Quittung, Prüfprotokoll oder Idempotenzspeicher
landet.
"""

from __future__ import annotations

import json
import uuid
from collections.abc import Iterator
from typing import Any

import pytest
from django.core.cache import cache
from django.test import Client

from apps.common import tokens
from apps.events.models import IdempotencyKey
from apps.session import befehle
from apps.session.befehle import protokolldienst as pd
from apps.session.models import SessionAuditLog, SessionMeeting, SessionNiederschriftVorschlag, SessionProtokolldienst
from apps.session.protokolldienst import einstellungen
from apps.session.tests._niederschrift import client, nutzer
from apps.session.tests.test_protokolldienst_rueckweg import ENTWURF, Welt
from hub.commands import get_dispatcher

pytestmark = pytest.mark.django_db

Vorschlag = SessionNiederschriftVorschlag
PROTOKOLLFUEHRUNG = ("view_meetings", "view_protocols", "edit_protocols", "view_non_public_meetings")


@pytest.fixture(autouse=True)
def _cache() -> Iterator[None]:
    cache.clear()
    yield
    cache.clear()


@pytest.fixture
def w() -> Welt:
    return Welt("pd")


def _api(c: Client, w: Welt, befehl: str, inhalt: dict[str, Any]) -> Any:
    url = f"/api/mandari/v1/session/{w.tenant.slug}/befehle/{befehl}/v1"
    headers = {"Idempotency-Key": str(uuid.uuid4())}
    return c.post(url, data=json.dumps(inhalt), content_type="application/json", headers=headers)


def _vorschlag(w: Welt, top: Any) -> Vorschlag:
    w.senden()
    return Vorschlag.objects.get(agenda_item=top, status=Vorschlag.OFFEN)


@pytest.mark.parametrize(
    ("name", "fachfunktion"),
    [
        (pd.EINRICHTEN, pd.einrichten),
        (pd.RUECKGABESCHLUESSEL, pd.rueckgabeschluessel_setzen),
        (pd.UEBERNEHMEN, pd.uebernehmen),
        (pd.VERWERFEN, pd.verwerfen),
    ],
)
def test_handler_ist_die_fachfunktion_und_freigegeben(name: str, fachfunktion: Any) -> None:
    assert get_dispatcher().handlers[(name, 1)].__wrapped__ is fachfunktion  # type: ignore[attr-defined]
    assert get_dispatcher().exposure(name, 1) == befehle.FREIGABE


# =============================================================================
# Einstellungen
# =============================================================================


def test_einrichten_speichert_ohne_schluessel_in_quittung_und_protokoll() -> None:
    w = Welt("pd-einrichten", angebunden=False)
    c = client(nutzer(w.tenant, "verwaltung", "manage_settings"))
    antwort = _api(
        c, w, pd.EINRICHTEN, {"enabled": False, "base_url": "https://protokoll.example.org", "api_key": "geheim"}
    )

    assert antwort.status_code == 201, antwort.content
    assert antwort.json()["data"] == {"geaendert": ["adresse", "api_schluessel"]}
    assert "geheim" not in antwort.content.decode()
    konfiguration = SessionProtokolldienst.objects.get(tenant=w.tenant)
    assert konfiguration.base_url == "https://protokoll.example.org" and not konfiguration.enabled
    assert einstellungen.api_schluessel(konfiguration) == "geheim"
    eintraege = str(list(SessionAuditLog.objects.filter(tenant=w.tenant).values_list("changes", flat=True)))
    assert "api_schluessel" in eintraege and "geheim" not in eintraege

    # Einschalten ohne neuen Schlüssel: der gespeicherte bleibt
    antwort = _api(c, w, pd.EINRICHTEN, {"enabled": True, "base_url": "https://protokoll.example.org"})
    assert antwort.status_code == 201, antwort.content
    konfiguration.refresh_from_db()
    assert konfiguration.enabled and einstellungen.api_schluessel(konfiguration) == "geheim"


@pytest.mark.parametrize(
    ("inhalt", "feld", "meldung"),
    [
        ({"enabled": False, "base_url": "https://10.0.0.1"}, "/base_url", einstellungen.EIGENES_NETZ),
        ({"enabled": False, "base_url": "http://protokoll.example.org"}, "/base_url", einstellungen.NUR_HTTPS),
        ({"enabled": True, "base_url": ""}, "/enabled", einstellungen.EINSCHALTEN_UNVOLLSTAENDIG),
    ],
)
def test_einrichten_fehler_am_feld(inhalt: dict[str, Any], feld: str, meldung: str) -> None:
    w = Welt("pd-fehler", angebunden=False)
    antwort = _api(client(nutzer(w.tenant, "verwaltung", "manage_settings")), w, pd.EINRICHTEN, inhalt)

    assert antwort.status_code == 422, antwort.content
    assert antwort.json()["errors"] == [{"pointer": feld, "detail": meldung}]
    assert not SessionProtokolldienst.objects.filter(tenant=w.tenant).exists()


def test_rueckgabeschluessel_steht_nur_als_hash() -> None:
    w = Welt("pd-schluessel", angebunden=False)
    roh = tokens.new_token()
    antwort = _api(
        client(nutzer(w.tenant, "verwaltung", "manage_settings")), w, pd.RUECKGABESCHLUESSEL, {"return_key": roh}
    )

    assert antwort.status_code == 201, antwort.content
    konfiguration = SessionProtokolldienst.objects.get(tenant=w.tenant)
    assert einstellungen.rueckgabe_schluessel_passt(konfiguration, roh)
    assert not konfiguration.enabled
    assert antwort.json()["data"] == {"anfang": roh[:8]}
    assert roh not in antwort.content.decode()
    assert roh not in str(list(IdempotencyKey.objects.values()))
    assert roh not in str(list(SessionAuditLog.objects.filter(tenant=w.tenant).values_list("changes", flat=True)))


def test_bisheriger_rueckgabeschluessel_gilt_nicht_mehr(w: Welt) -> None:
    alt = w.schluessel
    neu = tokens.new_token()
    antwort = _api(
        client(nutzer(w.tenant, "verwaltung", "manage_settings")), w, pd.RUECKGABESCHLUESSEL, {"return_key": neu}
    )

    assert antwort.status_code == 201, antwort.content
    assert w.senden(schluessel=alt).status_code == 401
    assert w.senden(schluessel=neu).status_code == 201


@pytest.mark.parametrize("roh", ["zu-kurz", "a" * 42, "x" * 129, "ä" * 43, "a b" * 20])
def test_rueckgabeschluessel_nur_im_vorgesehenen_format(roh: str) -> None:
    w = Welt("pd-format", angebunden=False)
    antwort = _api(
        client(nutzer(w.tenant, "verwaltung", "manage_settings")), w, pd.RUECKGABESCHLUESSEL, {"return_key": roh}
    )

    assert antwort.status_code == 422
    assert not SessionProtokolldienst.objects.filter(tenant=w.tenant).exists()


def test_einstellungen_nur_mit_recht() -> None:
    w = Welt("pd-recht", angebunden=False)
    c = client(nutzer(w.tenant, "protokoll", *PROTOKOLLFUEHRUNG))

    assert _api(c, w, pd.EINRICHTEN, {"enabled": False, "base_url": ""}).status_code == 403
    assert _api(c, w, pd.RUECKGABESCHLUESSEL, {"return_key": tokens.new_token()}).status_code == 403
    assert not SessionProtokolldienst.objects.filter(tenant=w.tenant).exists()


# =============================================================================
# Übernehmen und Verwerfen
# =============================================================================


def test_uebernehmen_und_zweites_mal_409(w: Welt) -> None:
    vorschlag = _vorschlag(w, w.top)
    c = client(nutzer(w.tenant, "protokoll", *PROTOKOLLFUEHRUNG))
    inhalt = {"meeting": str(w.meeting.pk), "proposal": str(vorschlag.pk)}

    antwort = _api(c, w, pd.UEBERNEHMEN, inhalt)
    assert antwort.status_code == 201, antwort.content
    assert antwort.json()["reference"] == str(vorschlag.pk)
    assert antwort.json()["data"] == {"hinweise": []}
    assert ENTWURF not in antwort.content.decode()
    w.top.refresh_from_db()
    assert w.top.protocol_note == ENTWURF
    vorschlag.refresh_from_db()
    assert vorschlag.status == Vorschlag.UEBERNOMMEN

    nochmal = _api(c, w, pd.UEBERNEHMEN, inhalt)
    assert nochmal.status_code == 409
    assert nochmal.json()["type"].endswith("/vorschlag-nicht-moeglich")


def test_verwerfen_laesst_die_niederschrift_unveraendert(w: Welt) -> None:
    vorschlag = _vorschlag(w, w.top)
    c = client(nutzer(w.tenant, "protokoll", *PROTOKOLLFUEHRUNG))

    antwort = _api(c, w, pd.VERWERFEN, {"meeting": str(w.meeting.pk), "proposal": str(vorschlag.pk)})
    assert antwort.status_code == 201, antwort.content
    vorschlag.refresh_from_db()
    w.top.refresh_from_db()
    assert vorschlag.status == Vorschlag.VERWORFEN and not w.top.protocol_note


def test_nichtoeffentliches_nur_mit_noe_recht(w: Welt) -> None:
    vorschlag = _vorschlag(w, w.top_noe)
    ohne_noe = client(nutzer(w.tenant, "ohne-noe", "view_meetings", "view_protocols", "edit_protocols"))
    inhalt = {"meeting": str(w.meeting.pk), "proposal": str(vorschlag.pk)}

    # Nichtöffentlicher TOP in öffentlicher Sitzung: wie ein unbekannter Vorschlag
    assert _api(ohne_noe, w, pd.UEBERNEHMEN, inhalt).status_code == 409
    # Nichtöffentliche Sitzung: unbekannt
    SessionMeeting.objects.filter(pk=w.meeting.pk).update(is_public=False)
    assert _api(ohne_noe, w, pd.VERWERFEN, inhalt).status_code == 404
    vorschlag.refresh_from_db()
    assert vorschlag.status == Vorschlag.OFFEN


def test_ohne_recht_und_fremder_mandant(w: Welt) -> None:
    vorschlag = _vorschlag(w, w.top)
    inhalt = {"meeting": str(w.meeting.pk), "proposal": str(vorschlag.pk)}
    leser = client(nutzer(w.tenant, "leser", "view_meetings", "view_protocols"))
    assert _api(leser, w, pd.UEBERNEHMEN, inhalt).status_code == 403

    fremd = Welt("pd-fremd", angebunden=False)
    fremde_protokollfuehrung = client(nutzer(fremd.tenant, "protokoll", *PROTOKOLLFUEHRUNG))
    # Mit der Sitzung von w im eigenen Mandanten: unbekannt
    assert _api(fremde_protokollfuehrung, fremd, pd.UEBERNEHMEN, inhalt).status_code == 404
    # Im Mandanten von w ohne Zugang dort
    assert _api(fremde_protokollfuehrung, w, pd.UEBERNEHMEN, inhalt).status_code == 403
    vorschlag.refresh_from_db()
    assert vorschlag.status == Vorschlag.OFFEN
