# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Abgleich mit dem eigenen Kalenderprogramm über CalDAV (Issue #1489, Schritt 3).

Anmeldung je Gerät, Auffinden (Person, Kalender-Heim, Kalender), Auflisten mit ETag und CTag, Abrufen, Anlegen, Ändern
und Löschen über die Befehle mit denselben Rechten wie in Work, abgelehnte Formen (Serie), Beschreibung bleibt in Work,
Seite zum Verwalten der Zugänge.
"""

from __future__ import annotations

import base64
from datetime import timedelta
from typing import Any

import pytest
from django.core.cache import cache
from django.test import Client
from django.urls import reverse
from django.utils import timezone

from apps.common.feldverschluesselung import fuer_massenschreiben
from apps.work.faction.models import FactionAuditLog
from apps.work.termine import caldav_zugang
from apps.work.termine.models import KalenderGeraet, Termin

pytestmark = pytest.mark.django_db

LESEN = ["dashboard.view", "meetings.view"]
ANLEGEN = [*LESEN, "calendar.create"]
XML = "application/xml; charset=utf-8"


@pytest.fixture(autouse=True)
def _cache() -> Any:
    cache.clear()
    yield
    cache.clear()


@pytest.fixture
def vera(org: Any, make_member: Any) -> Any:
    return make_member(org, ANLEGEN, first_name="Vera", last_name="Beispiel", email="vera@example.org")


@pytest.fixture
def karim(org: Any, make_member: Any) -> Any:
    return make_member(org, LESEN, first_name="Karim", last_name="Kaya", email="karim@example.org")


def _zugang(mitglied: Any, name: str = "iPhone") -> tuple[KalenderGeraet, str]:
    geraet = KalenderGeraet(membership=mitglied)
    ablage: Any = geraet
    ablage.set_name_encrypted(name)
    geraet.save()
    return geraet, caldav_zugang.passwort(geraet)


def _anmeldung(email: str, passwort: str) -> str:
    return "Basic " + base64.b64encode(f"{email}:{passwort}".encode()).decode()


def _dav(mitglied: Any, passwort: str, methode: str, adresse: str, inhalt: bytes | str = b"", **kopf: Any) -> Any:
    return Client().generic(
        methode,
        adresse,
        inhalt,
        content_type=kopf.pop("content_type", XML),
        HTTP_AUTHORIZATION=_anmeldung(mitglied.user.email, passwort),
        **kopf,
    )


def _termin(org: Any, wer: Any, titel: str, sichtbarkeit: str = Termin.ALLE, tage: int = 3) -> Termin:
    start = timezone.now().replace(microsecond=0) + timedelta(days=tage)
    termin = Termin.objects.create(
        organization=org,
        title=titel,
        start=start,
        end=start + timedelta(hours=1),
        visibility=sichtbarkeit,
        created_by=wer,
        location="Rathaus",
    )
    ablage: Any = termin
    ablage.set_description_encrypted("Vertrauliche Beschreibung")
    termin.save()
    return termin


def _ics(uid: str, titel: str, zeile_start: str, zeile_ende: str, extra: str = "") -> bytes:
    zeilen = [
        "BEGIN:VCALENDAR",
        "VERSION:2.0",
        "PRODID:-//Test//DE",
        "BEGIN:VEVENT",
        f"UID:{uid}",
        "DTSTAMP:20261201T100000Z",
        zeile_start,
        zeile_ende,
        f"SUMMARY:{titel}",
        "LOCATION:Bürgerbüro",
        "DESCRIPTION:Aus dem Telefon",
        *([extra] if extra else []),
        "END:VEVENT",
        "END:VCALENDAR",
    ]
    return ("\r\n".join(zeilen) + "\r\n").encode()


def _kalender(mitglied: Any) -> str:
    return f"/caldav/{mitglied.pk}/termine/"


PROPFIND_KALENDER = b"""<?xml version="1.0"?>
<d:propfind xmlns:d="DAV:" xmlns:cs="http://calendarserver.org/ns/" xmlns:c="urn:ietf:params:xml:ns:caldav">
  <d:prop><d:resourcetype/><d:getetag/><cs:getctag/><d:displayname/><c:supported-calendar-component-set/></d:prop>
</d:propfind>"""


# =============================================================================
# Anmeldung
# =============================================================================


def test_optionen_ohne_anmeldung() -> None:
    antwort = Client().options("/caldav/")
    assert antwort.status_code == 200 and "calendar-access" in antwort["DAV"]


@pytest.mark.parametrize("methode", ["GET", "PROPFIND"])
def test_auffinden_ueber_well_known(methode: str) -> None:
    # Kalenderprogramme fragen mit PROPFIND (RFC 6764); jede Methode wird weitergeleitet
    antwort = Client().generic(methode, "/.well-known/caldav", PROPFIND_KALENDER, content_type=XML)
    assert antwort.status_code == 301 and antwort["Location"] == "/caldav/"


def test_anmeldung(vera: Any, karim: Any) -> None:
    geraet, passwort = _zugang(vera)
    assert Client().generic("PROPFIND", "/caldav/").status_code == 401
    assert _dav(vera, "falsch", "PROPFIND", "/caldav/").status_code == 401
    # Passwort von Vera, aber Benutzername von Karim
    falscher_name = Client().generic(
        "PROPFIND", "/caldav/", HTTP_AUTHORIZATION=_anmeldung("karim@example.org", passwort)
    )
    assert falscher_name.status_code == 401
    assert _dav(vera, passwort, "PROPFIND", "/caldav/").status_code == 207
    geraet.refresh_from_db()
    assert geraet.zuletzt_genutzt is not None
    geraet.delete()
    assert _dav(vera, passwort, "PROPFIND", "/caldav/").status_code == 401


def test_nur_aktive_mitglieder_mit_recht(vera: Any) -> None:
    _, passwort = _zugang(vera)
    vera.is_active = False
    vera.save()
    assert _dav(vera, passwort, "PROPFIND", "/caldav/").status_code == 401


def test_fremde_person_im_pfad(vera: Any, karim: Any) -> None:
    _, passwort = _zugang(vera)
    assert _dav(vera, passwort, "PROPFIND", f"/caldav/{karim.pk}/").status_code == 403


def test_sperre_nach_fehlversuchen(vera: Any) -> None:
    for _ in range(caldav_zugang.FEHLER):
        _dav(vera, "falsch", "PROPFIND", "/caldav/")
    _, passwort = _zugang(vera)
    gesperrt = _dav(vera, passwort, "PROPFIND", "/caldav/")
    assert gesperrt.status_code == 429 and int(gesperrt["Retry-After"]) > 0


# =============================================================================
# Auffinden und Auflisten
# =============================================================================


def test_person_und_kalender_heim(vera: Any) -> None:
    _, passwort = _zugang(vera)
    wurzel = _dav(vera, passwort, "PROPFIND", "/caldav/").content.decode()
    assert f"/caldav/{vera.pk}/" in wurzel and "current-user-principal" in wurzel
    heim = _dav(vera, passwort, "PROPFIND", f"/caldav/{vera.pk}/", HTTP_DEPTH="1").content.decode()
    assert "calendar-home-set" in heim and _kalender(vera) in heim and "calendar" in heim


def test_kalender_listet_sichtbare_termine(org: Any, vera: Any, karim: Any) -> None:
    alle = _termin(org, karim, "Klausur")
    privat_eigen = _termin(org, vera, "Notiz", Termin.PRIVAT)
    privat_fremd = _termin(org, karim, "Karims privater Termin", Termin.PRIVAT)
    _, passwort = _zugang(vera)
    text = _dav(vera, passwort, "PROPFIND", _kalender(vera), PROPFIND_KALENDER, HTTP_DEPTH="1").content.decode()
    assert f"{alle.pk}.ics" in text and f"{privat_eigen.pk}.ics" in text
    assert f"{privat_fremd.pk}.ics" not in text
    assert "getctag" in text and "getetag" in text and 'name="VEVENT"' in text


def test_ctag_aendert_sich(org: Any, vera: Any) -> None:
    termin = _termin(org, vera, "Klausur")
    _, passwort = _zugang(vera)

    def ctag() -> str:
        text = _dav(vera, passwort, "PROPFIND", _kalender(vera), PROPFIND_KALENDER).content.decode()
        return str(text.split("getctag>")[1].split("<")[0])

    vorher = ctag()
    termin.title = "Klausur, verschoben"
    termin.save()
    assert ctag() != vorher


def test_abfrage_und_abruf_ohne_beschreibung(org: Any, vera: Any) -> None:
    termin = _termin(org, vera, "Klausur")
    _, passwort = _zugang(vera)
    bericht = b"""<?xml version="1.0"?>
<c:calendar-query xmlns:d="DAV:" xmlns:c="urn:ietf:params:xml:ns:caldav">
  <d:prop><d:getetag/><c:calendar-data/></d:prop>
  <c:filter><c:comp-filter name="VCALENDAR"><c:comp-filter name="VEVENT"/></c:comp-filter></c:filter>
</c:calendar-query>"""
    text = _dav(vera, passwort, "REPORT", _kalender(vera), bericht, HTTP_DEPTH="1").content.decode()
    assert "SUMMARY:Klausur" in text and f"termin-{termin.pk}@mandari" in text
    assert "Vertrauliche Beschreibung" not in text
    multiget = f"""<?xml version="1.0"?>
<c:calendar-multiget xmlns:d="DAV:" xmlns:c="urn:ietf:params:xml:ns:caldav">
  <d:prop><d:getetag/><c:calendar-data/></d:prop>
  <d:href>{_kalender(vera)}{termin.pk}.ics</d:href><d:href>{_kalender(vera)}gibt-es-nicht.ics</d:href>
</c:calendar-multiget>""".encode()
    text = _dav(vera, passwort, "REPORT", _kalender(vera), multiget).content.decode()
    assert "SUMMARY:Klausur" in text and "404 Not Found" in text
    abruf = _dav(vera, passwort, "GET", f"{_kalender(vera)}{termin.pk}.ics")
    assert abruf.status_code == 200 and b"METHOD" not in abruf.content and abruf["ETag"]
    assert b"Vertrauliche" not in abruf.content


# =============================================================================
# Schreiben
# =============================================================================


def _mit_titel(titel: str) -> list[Termin]:
    """Termine mit diesem Titel; er ist verschlüsselt (#1695), deshalb nach dem Laden verglichen."""
    return [termin for termin in Termin.objects.all() if termin.title == titel]


def test_anlegen_aendern_loeschen(org: Any, vera: Any) -> None:
    _, passwort = _zugang(vera)
    tag = (timezone.localdate() + timedelta(days=5)).strftime("%Y%m%d")
    adresse = f"{_kalender(vera)}ABC-123.ics"
    neu = _dav(
        vera,
        passwort,
        "PUT",
        adresse,
        _ics(
            "ABC-123@telefon",
            "Pressegespräch",
            f"DTSTART;TZID=Europe/Berlin:{tag}T100000",
            f"DTEND;TZID=Europe/Berlin:{tag}T113000",
        ),
        content_type="text/calendar; charset=utf-8",
        HTTP_IF_NONE_MATCH="*",
    )
    assert neu.status_code == 201, neu.content
    (termin,) = _mit_titel("Pressegespräch")
    assert termin.visibility == Termin.PRIVAT and termin.created_by == vera and termin.location == "Bürgerbüro"
    assert timezone.localtime(termin.start).strftime("%H:%M") == "10:00"
    assert timezone.localtime(termin.end).strftime("%H:%M") == "11:30"
    # Die Beschreibung aus dem Telefon wird nicht übernommen
    assert not termin.get_description_decrypted()  # type: ignore[attr-defined]
    abruf = _dav(vera, passwort, "GET", adresse)
    assert abruf.status_code == 200 and b"UID:ABC-123@telefon" in abruf.content
    etag = abruf["ETag"]
    # Zweimal mit derselben Kennung anlegen geht nicht
    doppelt = _dav(
        vera,
        passwort,
        "PUT",
        f"{_kalender(vera)}anders.ics",
        _ics("ABC-123@telefon", "Doppelt", f"DTSTART:{tag}T090000Z", f"DTEND:{tag}T100000Z"),
        content_type="text/calendar",
    )
    assert doppelt.status_code == 403 and b"no-uid-conflict" in doppelt.content
    # Ändern mit veraltetem ETag: 412, mit aktuellem: 204
    aendern = _ics(
        "ABC-123@telefon",
        "Pressegespräch (neu)",
        f"DTSTART;TZID=Europe/Berlin:{tag}T140000",
        f"DTEND;TZID=Europe/Berlin:{tag}T150000",
    )
    assert (
        _dav(vera, passwort, "PUT", adresse, aendern, content_type="text/calendar", HTTP_IF_MATCH='"alt"').status_code
        == 412
    )
    assert (
        _dav(vera, passwort, "PUT", adresse, aendern, content_type="text/calendar", HTTP_IF_MATCH=etag).status_code
        == 204
    )
    termin.refresh_from_db()
    assert termin.title == "Pressegespräch (neu)" and timezone.localtime(termin.start).strftime("%H:%M") == "14:00"
    assert FactionAuditLog.objects.filter(organization=org, model_name="Termin", action="update").exists()
    assert _dav(vera, passwort, "DELETE", adresse).status_code == 204
    assert not Termin.objects.filter(pk=termin.pk).exists()


def test_aenderung_laesst_beschreibung_stehen(org: Any, vera: Any) -> None:
    termin = _termin(org, vera, "Klausur")
    _, passwort = _zugang(vera)
    tag = timezone.localtime(termin.start).strftime("%Y%m%d")
    antwort = _dav(
        vera,
        passwort,
        "PUT",
        f"{_kalender(vera)}{termin.pk}.ics",
        _ics(
            f"termin-{termin.pk}@mandari",
            "Klausur am Abend",
            f"DTSTART;TZID=Europe/Berlin:{tag}T180000",
            f"DTEND;TZID=Europe/Berlin:{tag}T200000",
        ),
        content_type="text/calendar",
    )
    assert antwort.status_code == 204, antwort.content
    termin.refresh_from_db()
    assert termin.title == "Klausur am Abend"
    assert termin.get_description_decrypted() == "Vertrauliche Beschreibung"  # type: ignore[attr-defined]


def test_ganztaegig_ueber_mehrere_tage(vera: Any) -> None:
    _, passwort = _zugang(vera)
    erster = timezone.localdate() + timedelta(days=10)
    antwort = _dav(
        vera,
        passwort,
        "PUT",
        f"{_kalender(vera)}klausur.ics",
        _ics(
            "klausur@telefon",
            "Klausur",
            f"DTSTART;VALUE=DATE:{erster:%Y%m%d}",
            f"DTEND;VALUE=DATE:{erster + timedelta(days=2):%Y%m%d}",
        ),
        content_type="text/calendar",
    )
    assert antwort.status_code == 201, antwort.content
    (termin,) = _mit_titel("Klausur")
    assert termin.all_day
    assert timezone.localtime(termin.end).date() == erster + timedelta(days=2)


def test_serie_abgelehnt(vera: Any) -> None:
    _, passwort = _zugang(vera)
    tag = (timezone.localdate() + timedelta(days=5)).strftime("%Y%m%d")
    antwort = _dav(
        vera,
        passwort,
        "PUT",
        f"{_kalender(vera)}serie.ics",
        _ics("serie@telefon", "Jour fixe", f"DTSTART:{tag}T080000Z", f"DTEND:{tag}T090000Z", "RRULE:FREQ=WEEKLY"),
        content_type="text/calendar",
    )
    assert antwort.status_code == 403 and b"Serien" in antwort.content
    assert not Termin.objects.exists()


def test_rechte_wie_in_work(org: Any, vera: Any, karim: Any) -> None:
    fremd = _termin(org, vera, "Veras Termin")
    _, passwort = _zugang(karim)
    tag = timezone.localtime(fremd.start).strftime("%Y%m%d")
    # Ändern und Löschen eines fremden Termins
    aendern = _dav(
        karim,
        passwort,
        "PUT",
        f"{_kalender(karim)}{fremd.pk}.ics",
        _ics(f"termin-{fremd.pk}@mandari", "Gekapert", f"DTSTART:{tag}T080000Z", f"DTEND:{tag}T090000Z"),
        content_type="text/calendar",
    )
    assert aendern.status_code == 403
    assert _dav(karim, passwort, "DELETE", f"{_kalender(karim)}{fremd.pk}.ics").status_code == 403
    # Anlegen ohne „Termine im Kalender anlegen“
    anlegen = _dav(
        karim,
        passwort,
        "PUT",
        f"{_kalender(karim)}neu.ics",
        _ics("neu@telefon", "Neu", f"DTSTART:{tag}T080000Z", f"DTEND:{tag}T090000Z"),
        content_type="text/calendar",
    )
    assert anlegen.status_code == 403
    fremd.refresh_from_db()
    assert fremd.title == "Veras Termin" and Termin.objects.count() == 1


RECHTE = b"""<?xml version="1.0"?>
<d:propfind xmlns:d="DAV:"><d:prop><d:current-user-privilege-set/><d:getetag/></d:prop></d:propfind>"""


def test_rechte_im_kalender(org: Any, vera: Any, karim: Any) -> None:
    eigen = _termin(org, vera, "Veras Termin")
    # Karim darf nicht anlegen: Der Kalender meldet nur Lesen, damit das Programm kein Bearbeiten anbietet
    _, passwort = _zugang(karim)
    text = _dav(karim, passwort, "PROPFIND", _kalender(karim), RECHTE, HTTP_DEPTH="1").content.decode()
    assert "<d:read" in text and "<d:write" not in text and "<d:bind" not in text
    _, passwort = _zugang(vera)
    text = _dav(vera, passwort, "PROPFIND", _kalender(vera), RECHTE, HTTP_DEPTH="1").content.decode()
    assert "<d:bind" in text and f"{eigen.pk}.ics" in text
    termin = _dav(vera, passwort, "PROPFIND", f"{_kalender(vera)}{eigen.pk}.ics", RECHTE).content.decode()
    assert "<d:write-content" in termin


def test_dateiname_in_der_organisation_eindeutig(org: Any, vera: Any, make_member: Any) -> None:
    # Gleiche Dateinamen würden in den Kalendern der anderen einen Termin verdecken
    lena = make_member(org, ANLEGEN, first_name="Lena", last_name="Lang", email="lena@example.org")
    veras = _termin(org, vera, "Veras Notiz", Termin.PRIVAT)
    _, passwort_vera = _zugang(vera)
    tag = (timezone.localdate() + timedelta(days=5)).strftime("%Y%m%d")
    zeiten = (f"DTSTART:{tag}T080000Z", f"DTEND:{tag}T090000Z")
    angelegt = _dav(
        vera,
        passwort_vera,
        "PUT",
        f"{_kalender(vera)}geheim.ics",
        _ics("geheim@vera", "Geheim", *zeiten),
        content_type="text/calendar",
    )
    assert angelegt.status_code == 201
    _, passwort = _zugang(lena)
    for name in ("geheim.ics", f"{veras.pk}.ics"):
        antwort = _dav(
            lena,
            passwort,
            "PUT",
            f"{_kalender(lena)}{name}",
            _ics(f"{name}@lena", "Lenas Termin", *zeiten),
            content_type="text/calendar",
        )
        assert antwort.status_code == 403, name
    assert not Termin.objects.filter(created_by=lena).exists()
    # Kennungen müssen nur im eigenen Kalender eindeutig sein: Veras private Kennung verrät nichts
    gleiche_uid = _dav(
        lena,
        passwort,
        "PUT",
        f"{_kalender(lena)}lena.ics",
        _ics("geheim@vera", "Lenas Termin", *zeiten),
        content_type="text/calendar",
    )
    assert gleiche_uid.status_code == 201


def test_adresse_kodiert_und_if_match_stern(org: Any, vera: Any) -> None:
    _, passwort = _zugang(vera)
    tag = (timezone.localdate() + timedelta(days=5)).strftime("%Y%m%d")
    adresse = f"{_kalender(vera)}mein%20termin.ics"
    ics = _ics("leer@telefon", "Mit Leerzeichen", f"DTSTART:{tag}T080000Z", f"DTEND:{tag}T090000Z")
    assert _dav(vera, passwort, "PUT", adresse, ics, content_type="text/calendar").status_code == 201
    text = _dav(vera, passwort, "PROPFIND", _kalender(vera), RECHTE, HTTP_DEPTH="1").content.decode()
    assert "mein%20termin.ics" in text
    # „If-Match: *“ heißt: nur ändern, wenn es ihn gibt
    stern = _dav(vera, passwort, "PUT", adresse, ics, content_type="text/calendar", HTTP_IF_MATCH="*")
    assert stern.status_code == 204


def test_abfrage_nach_aufgaben_leer(org: Any, vera: Any) -> None:
    _termin(org, vera, "Klausur")
    _, passwort = _zugang(vera)
    bericht = b"""<?xml version="1.0"?>
<c:calendar-query xmlns:d="DAV:" xmlns:c="urn:ietf:params:xml:ns:caldav">
  <d:prop><d:getetag/></d:prop>
  <c:filter><c:comp-filter name="VCALENDAR"><c:comp-filter name="VTODO"/></c:comp-filter></c:filter>
</c:calendar-query>"""
    text = _dav(vera, passwort, "REPORT", _kalender(vera), bericht, HTTP_DEPTH="1").content.decode()
    assert "<d:response" not in text


def test_zeitraum_grenzen(org: Any, vera: Any) -> None:
    from apps.work.termine.caldav import _im_zeitraum

    termin = _termin(org, vera, "Klausur")
    assert termin.end is not None
    # Endet der Termin genau zum Beginn des Zeitraums, überschneidet er ihn nicht (RFC 4791, 9.9)
    assert not _im_zeitraum(termin, termin.end, None)
    assert _im_zeitraum(termin, termin.end - timedelta(minutes=1), None)
    assert not _im_zeitraum(termin, None, termin.start)


def test_ort_und_zeitstempel(org: Any, vera: Any) -> None:
    termin = _termin(org, vera, "Videokonferenz")
    termin.location, termin.video_url = "", "https://meet.example.org/raum"
    # Ort und Videolink sind verschlüsselt (#1695): ohne save() nur über bulk_update mit vorher verschlüsseltem Wert
    fuer_massenschreiben([termin], ["location", "video_url"])
    Termin.objects.bulk_update([termin], ["location", "video_url"])
    _, passwort = _zugang(vera)
    adresse = f"{_kalender(vera)}{termin.pk}.ics"
    erster = _dav(vera, passwort, "GET", adresse).content
    # Kein erfundener Ort; derselbe Stand liefert dieselben Bytes (DTSTAMP aus der letzten Änderung)
    assert b"LOCATION" not in erster
    assert _dav(vera, passwort, "GET", adresse).content == erster


def test_ics_lesen_grenzfaelle() -> None:
    from apps.work.termine import ics_lesen

    tag = (timezone.localdate() + timedelta(days=5)).strftime("%Y%m%d")
    mit_marke = b"\xef\xbb\xbf" + _ics("bom@telefon", "Mit Marke", f"DTSTART:{tag}T080000Z", f"DTEND:{tag}T090000Z")
    assert ics_lesen.lesen(mit_marke).titel == "Mit Marke"
    riesig = _ics("lang@telefon", "Lang", f"DTSTART:{tag}T080000Z", "DURATION:P99999999W")
    with pytest.raises(ics_lesen.TerminUnpassendError):
        ics_lesen.lesen(riesig)


# =============================================================================
# Seite der Zugänge
# =============================================================================


def test_zugang_anlegen_und_entfernen(org: Any, vera: Any) -> None:
    client = Client()
    client.force_login(vera.user)
    adresse = reverse("work:kalender_abgleich", kwargs={"org_slug": org.slug})
    assert client.post(adresse, {"aktion": "anlegen", "name": "iPhone"}).status_code == 302
    seite = client.get(adresse).content.decode()
    geraet = KalenderGeraet.objects.get(membership=vera)
    passwort = caldav_zugang.passwort(geraet)
    assert passwort in seite and "iPhone" in seite and "/caldav/" in seite
    assert passwort not in client.get(adresse).content.decode()  # nur einmal
    assert _dav(vera, passwort, "PROPFIND", "/caldav/").status_code == 207
    client.post(adresse, {"aktion": "entfernen", "geraet": str(geraet.pk)})
    assert not KalenderGeraet.objects.exists()
    assert _dav(vera, passwort, "PROPFIND", "/caldav/").status_code == 401


def test_fremden_zugang_nicht_entfernen(org: Any, vera: Any, karim: Any) -> None:
    geraet, _ = _zugang(vera)
    client = Client()
    client.force_login(karim.user)
    client.post(
        reverse("work:kalender_abgleich", kwargs={"org_slug": org.slug}),
        {"aktion": "entfernen", "geraet": str(geraet.pk)},
    )
    assert KalenderGeraet.objects.filter(pk=geraet.pk).exists()
