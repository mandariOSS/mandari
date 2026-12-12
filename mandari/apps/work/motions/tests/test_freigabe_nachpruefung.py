# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Freigaben an Organisationen, Personen und Koalitionen (Issue #582): Befunde der dritten Prüfrunde von #1807.

- Ordnerfreigaben geben an einem Dokument nie mehr, als die freigebende Person selbst sieht (auch bei Gästen, #1357).
- Drosseln zählen dauerhaft (Datenbank statt Cache), auch abgelehnte Befehle und entzogene Freigaben; die Zählung
  eines abgelehnten Befehls ist festgeschrieben, bevor die Sperre der Drossel endet (vierte Runde, 4815796791).
- Kein Befehl wird ohne den Eintrag im Protokoll der handelnden Organisation abgeschlossen; der Ersatzvermerk für eine
  persönliche Freigabe nennt weder die Person noch die Eigentümerin.
- Sperren in fester Reihenfolge (Koalition vor Freigabe, Organisationen vor Kettenköpfen), eindeutige Personensuche bei
  Altkonten, das Teilen-Formular behält Eingaben.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any, cast

import pytest
from django.contrib.messages import get_messages
from django.core.cache import cache
from django.test import override_settings
from django.urls import reverse

from apps.work.befehle.koalitionen import ZU_VIELE_EINLADUNGEN
from apps.work.befehle.organisationsfreigaben import (
    KOALITION_ODER_ORGANISATION,
    PERSON_LEER,
    PERSON_UNBEKANNT,
    ZU_VIELE,
    ZU_VIELE_SUCHEN,
)
from apps.work.faction import audit
from apps.work.faction.models import FactionAuditLog
from apps.work.motions import organisationsfreigaben as dienst
from apps.work.motions.models import (
    DocumentFolder,
    FolderGuestShare,
    Freigabezaehler,
    Koalition,
    KoalitionMitglied,
    Motion,
    OrganizationShare,
)

from .test_freigabe_personen_koalitionen import (
    _einladen,
    _gruenden,
    _koalition_teilen,
    _mitteilungen,
    _person_teilen,
    _protokoll_ids,
    _sperren_aufzeichnen,
    _spiegel_scheitert,
    _verwaltung_c,
)
from .test_freigabe_stufen import Welt, _api, _client, _dokument, _mitglied, _ok, baue_welt

pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def _cache() -> Any:
    cache.clear()
    yield
    cache.clear()


@pytest.fixture
def welt() -> Welt:
    return baue_welt()


def _teilen_mit_b(w: Welt, **inhalt: Any) -> Any:
    return _api(
        w.autor,
        "work.organization_share.create",
        {"document": str(w.dokument.pk), "short_name": w.b.slug, **inhalt},
    )


def _beitreten(w: Welt, koalition: Koalition) -> None:
    assert _ok(_einladen(w, koalition, w.b))
    assert _ok(_api(w.alles_b, "work.coalition.accept", {"coalition": str(koalition.pk)}))


def _rechte_entziehen(membership: Any) -> None:
    for rolle in membership.roles.all():
        rolle.permissions.clear()
    cache.clear()


# =============================================================================
# Ordnerdeckel: nie mehr, als die freigebende Person selbst sieht (Prüfbefund B1)
# =============================================================================


def _ordner_mit_fremdem_dokument(w: Welt) -> tuple[DocumentFolder, Motion]:
    """Ordner von A mit einem organisationsweiten Dokument des Vorsitzes (kein Entwurf)."""
    ordner = DocumentFolder.objects.create(organization=w.a, name="Alles", created_by=w.autor)
    dokument = _dokument(w.a, w.vorsitz_a, "Strategie", folder=ordner, status="internal_review")
    dokument.visibility = "organization"
    dokument.save()
    return ordner, dokument


def test_ordnerfreigabe_braucht_anzeigerecht(welt: Welt) -> None:
    """Wer Ordner verwalten, aber keine Dokumente sehen darf, teilt den Ordner nicht (Befehl und Seite)."""
    ordner, _ = _ordner_mit_fremdem_dokument(welt)
    verwalter = _mitglied(welt.a, "organization.edit", "motions.share", "motions.create")
    antwort = _api(verwalter, "work.organization_share.create", {"folder": str(ordner.pk), "short_name": welt.b.slug})
    assert antwort.status_code == 403
    assert not OrganizationShare.objects.exists()
    # Die Seite zeigt kein Formular zum Teilen, Entziehen bleibt (auch fremde, ältere Freigaben des Ordners)
    adresse = reverse("work:folder_organisationen", kwargs={"org_slug": welt.a.slug, "folder_id": ordner.pk})
    client = _client(verwalter)
    seite = client.get(adresse)
    assert seite.status_code == 200
    assert 'data-testid="organisation-teilen-formular"' not in seite.content.decode()
    assert 'data-testid="ohne-anzeigerecht"' in seite.content.decode()
    antwort = _api(welt.autor, "work.organization_share.create", {"folder": str(ordner.pk), "short_name": welt.b.slug})
    assert _ok(antwort), antwort.content
    freigabe = OrganizationShare.objects.get()
    assert client.post(adresse, {"aktion": "entziehen", "share": str(freigabe.pk)}).status_code == 302
    assert not OrganizationShare.objects.exists()


def test_ordnerfreigabe_oeffnet_nichts_was_die_freigebende_person_nicht_sieht(welt: Welt) -> None:
    """
    Auch eine schon bestehende Ordnerfreigabe (vor der Regel angelegt oder das Recht später verloren) gibt an einem
    Dokument nichts, das die freigebende Person als aktives Mitglied nicht sieht, in Stufe und Listen. Ist sie kein
    aktives Mitglied mehr, gilt wie bisher Lesen.
    """
    ordner, dokument = _ordner_mit_fremdem_dokument(welt)
    verwalter = _mitglied(welt.a, "organization.edit", "motions.share", "motions.create")
    assert dokument.access_level(verwalter) == "none"
    OrganizationShare.objects.create(
        organization=welt.a, folder=ordner, recipient=welt.b, level="edit", created_by=verwalter
    )
    assert dokument.access_level(welt.bearbeiter_b) == "none"
    assert dokument.pk not in set(Motion.shared_with(welt.bearbeiter_b).values_list("id", flat=True))

    # Gegenprobe: Die freigebende Person ist kein aktives Mitglied mehr
    verwalter.is_active = False
    verwalter.save()
    assert dokument.access_level(welt.bearbeiter_b) == "view"
    assert dokument.pk in set(Motion.shared_with(welt.bearbeiter_b).values_list("id", flat=True))


def test_gast_ordnerfreigabe_oeffnet_nichts_was_die_freigebende_person_nicht_sieht(welt: Welt) -> None:
    """Dieselbe Regel für Ordnerfreigaben an Gäste (#1357), in Stufe und Listen; Gegenprobe mit einer Person, die es sieht."""
    ordner, dokument = _ordner_mit_fremdem_dokument(welt)
    verwalter = _mitglied(welt.a, "organization.edit", "motions.share", "motions.create")
    gast_ohne, gast_mit = _mitglied(welt.a, gast=True), _mitglied(welt.a, gast=True)
    FolderGuestShare.objects.create(folder=ordner, user=gast_ohne.user, level="view", created_by=verwalter.user)
    FolderGuestShare.objects.create(folder=ordner, user=gast_mit.user, level="edit", created_by=welt.autor.user)
    assert dokument.access_level(gast_ohne) == "none"
    assert dokument.pk not in set(cast(Any, Motion).visible_to(gast_ohne).values_list("id", flat=True))
    eigene = dokument.access_level(welt.autor, status_lock=False)
    assert eigene in ("view", "comment")
    assert dokument.access_level(gast_mit) == eigene
    assert dokument.pk in set(cast(Any, Motion).visible_to(gast_mit).values_list("id", flat=True))


# =============================================================================
# Drosseln zählen dauerhaft (4815271495, Prüfbefund B2)
# =============================================================================


def test_tagesgrenze_zaehlt_entzogene_freigaben(welt: Welt, monkeypatch: pytest.MonkeyPatch) -> None:
    """Teilen, entziehen, wieder teilen: Die zweite neue Freigabe zählt, die Empfängerin bekommt keine zweite Mitteilung."""
    monkeypatch.setattr(dienst, "NEUE_JE_TAG", 1)
    assert _ok(_teilen_mit_b(welt))
    freigabe = OrganizationShare.objects.get()
    assert _ok(_api(welt.autor, "work.organization_share.revoke", {"share": str(freigabe.pk)}))
    cache.clear()
    antwort = _teilen_mit_b(welt)
    assert antwort.status_code == 422
    assert ZU_VIELE in antwort.content.decode()
    assert not OrganizationShare.objects.exists()
    assert len(_mitteilungen(welt.alles_b, "Dokument mit Ihrer Organisation geteilt")) <= 1


def test_tagesgrenze_zaehlt_freigaben_an_koalitionen(welt: Welt, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(dienst, "NEUE_JE_TAG", 1)
    koalition = _gruenden(welt)
    _beitreten(welt, koalition)
    assert _ok(_koalition_teilen(welt, koalition))
    freigabe = OrganizationShare.objects.get()
    assert _ok(_api(welt.autor, "work.organization_share.revoke", {"share": str(freigabe.pk)}))
    antwort = _koalition_teilen(welt, koalition)
    assert antwort.status_code == 422
    assert ZU_VIELE in antwort.content.decode()


def test_abgelehnte_personensuchen_zaehlen_dauerhaft(welt: Welt, monkeypatch: pytest.MonkeyPatch) -> None:
    """Abgelehnte Suchen (422, zurückgerollt) zählen trotzdem, und ein geleerter Cache setzt nichts zurück."""
    monkeypatch.setattr(dienst, "PERSONENSUCHEN_JE_STUNDE", 2)
    for nummer in range(2):
        antwort = _teilen_mit_b(welt, person=f"niemand-{nummer}@beispiel.example")
        assert PERSON_UNBEKANNT in antwort.content.decode()
        cache.clear()
    assert Freigabezaehler.objects.filter(art=Freigabezaehler.PERSONENSUCHE).count() == 2
    antwort = _person_teilen(welt, welt.bearbeiter_b)
    assert antwort.status_code == 422
    assert ZU_VIELE_SUCHEN in antwort.content.decode()
    assert not OrganizationShare.objects.exists()


def test_einladungsgrenze_zaehlt_dauerhaft(welt: Welt, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(dienst, "EINLADUNGEN_JE_TAG", 1)
    koalition = _gruenden(welt)
    cache.clear()
    antwort = _einladen(welt, koalition, welt.b)
    assert antwort.status_code == 422
    assert ZU_VIELE_EINLADUNGEN in antwort.content.decode()
    assert not KoalitionMitglied.objects.filter(organization=welt.b).exists()


def test_scheiternde_neue_freigabe_zaehlt_und_meldet_422(welt: Welt, monkeypatch: pytest.MonkeyPatch) -> None:
    """
    Ist die gefundene Person beim Speichern kein Mitglied mehr (Wettlauf, hier nachgestellt), meldet der Befehl 422 wie
    ohne Treffer statt 500, und die Freigabe zählt trotzdem zur Tagesgrenze.
    """
    monkeypatch.setattr(dienst, "NEUE_JE_TAG", 1)
    monkeypatch.setattr(dienst, "person_in", lambda organisation, email: welt.gast_b)
    antwort = _person_teilen(welt, welt.bearbeiter_b)
    assert antwort.status_code == 422
    assert PERSON_UNBEKANNT in antwort.content.decode()
    assert Freigabezaehler.objects.filter(art=Freigabezaehler.NEUE_FREIGABE, schluessel=welt.a.pk).count() == 1
    antwort = _teilen_mit_b(welt)
    assert antwort.status_code == 422
    assert ZU_VIELE in antwort.content.decode()


def test_zaehler_vergessen_alte_eintraege(welt: Welt) -> None:
    """Zeilen älter als das längste Fenster fallen beim nächsten Zählen weg (keine wachsende Tabelle)."""
    import datetime as dt

    from django.utils import timezone

    alt = Freigabezaehler.objects.create(
        art=Freigabezaehler.EINLADUNG, schluessel=welt.a.pk, gezaehlt_am=timezone.now() - dt.timedelta(days=2)
    )
    assert not dienst.zu_viele_einladungen(welt.a)
    assert not Freigabezaehler.objects.filter(pk=alt.pk).exists()


def _ablauf_aufzeichnen(monkeypatch: pytest.MonkeyPatch) -> tuple[list[str], Any]:
    """
    Zeichnet in einer Liste auf: jede SQL-Anweisung, jede Sperre einer Drossel (``SPERRE <art>``, unter SQLite nur der
    Aufruf) und das Ende der Transaktion eines Befehls (``ENDE festgeschrieben`` bzw. ``ENDE zurückgerollt``; in Tests
    ist sie ein Sicherungspunkt). Liefert die Liste und den ``execute_wrapper`` für ``connection``.
    """
    from django.db import transaction

    ablauf: list[str] = []
    sperren = dienst._nacheinander

    def sperre(art: str, schluessel: Any) -> None:
        ablauf.append(f"SPERRE {art}")
        sperren(art, schluessel)

    monkeypatch.setattr(dienst, "_nacheinander", sperre)
    verlassen = transaction.Atomic.__exit__

    def ende(self: Any, exc_type: Any, *rest: Any) -> Any:
        ergebnis = verlassen(self, exc_type, *rest)
        if self.durable:
            ablauf.append("ENDE festgeschrieben" if exc_type is None else "ENDE zurückgerollt")
        return ergebnis

    monkeypatch.setattr(transaction.Atomic, "__exit__", ende)

    def aufzeichnen(execute: Any, sql: Any, params: Any, many: bool, context: Any) -> Any:
        ablauf.append(str(sql))
        return execute(sql, params, many, context)

    return ablauf, aufzeichnen


def _zaehlzeilen(ablauf: list[str]) -> list[int]:
    return [
        i for i, z in enumerate(ablauf) if z.lstrip().upper().startswith("INSERT") and "freigabezaehler" in z.lower()
    ]


def test_abgelehnte_personensuche_zaehlt_bevor_ihre_sperre_endet(welt: Welt, monkeypatch: pytest.MonkeyPatch) -> None:
    """
    Befund 4815796791: Die Zählzeile einer abgelehnten Suche ist in der Transaktion des Befehls festgeschrieben, die
    die Sperre der Drossel (``pg_advisory_xact_lock``) hält, nicht erst nach dem Zurückrollen in einer eigenen: Sonst
    bekäme ein gleichzeitiger Befehl desselben Kontos die Sperre und zählte ohne sie (die Grenze von 30 Suchen fiele
    bei vielen parallelen Anfragen weg). Unter SQLite nachgestellt über die Reihenfolge: Sperre, Zählzeile (genau
    einmal), Zurückrollen bis nach der Zählung, Ende der Transaktion als Festschreiben. Danach zählt die Suche, und
    derselbe Idempotenzschlüssel ist wieder frei.
    """
    from django.db import connection

    ablauf, aufzeichnen = _ablauf_aufzeichnen(monkeypatch)
    with connection.execute_wrapper(aufzeichnen):
        antwort = _teilen_mit_b(welt, person="niemand@beispiel.example")
    assert antwort.status_code == 422
    assert PERSON_UNBEKANNT in antwort.content.decode()

    zeilen = _zaehlzeilen(ablauf)
    assert len(zeilen) == 1, "die Zählung wird nicht nach dem Zurückrollen wiederholt"
    sperre = ablauf.index(f"SPERRE {Freigabezaehler.PERSONENSUCHE}")
    ende = ablauf.index("ENDE festgeschrieben")
    zurueck = [i for i, z in enumerate(ablauf) if z.upper().startswith("ROLLBACK TO SAVEPOINT")]
    assert sperre < zeilen[0] < ende
    assert any(zeilen[0] < i < ende for i in zurueck), "die Suche selbst rollt zurück"
    assert "ENDE zurückgerollt" not in ablauf
    assert Freigabezaehler.objects.filter(art=Freigabezaehler.PERSONENSUCHE).count() == 1
    from apps.events.models import IdempotencyKey

    assert not IdempotencyKey.objects.filter(label="work.organization_share.create").exists(), "keine Quittung"


def test_neue_freigabe_zaehlt_vor_dem_ersten_schreiben(welt: Welt, monkeypatch: pytest.MonkeyPatch) -> None:
    """
    Auch die Tagesgrenze neuer Freigaben zählt, bevor der Befehl schreibt (sonst ließe sich die Zählung nicht allein
    festschreiben): Scheitert er danach (hier der Spiegel bei B, 409), bleibt die Zählung, und sonst nichts.
    """
    from django.db import connection

    _spiegel_scheitert(monkeypatch, welt.b)
    ablauf, aufzeichnen = _ablauf_aufzeichnen(monkeypatch)
    vorher = _protokoll_ids(welt.a)
    with connection.execute_wrapper(aufzeichnen):
        antwort = _teilen_mit_b(welt)
    assert antwort.status_code == 409, antwort.content
    zeilen = _zaehlzeilen(ablauf)
    assert len(zeilen) == 1
    # Ab dem Idempotenzschlüssel (Beginn des Befehls): vor der Zählung schreibt er nichts
    beginn = next(i for i, z in enumerate(ablauf) if z.upper().startswith("INSERT") and "idempotency" in z.lower())
    geschrieben = [
        i
        for i, z in enumerate(ablauf[beginn + 1 :], start=beginn + 1)
        if z.lstrip().upper().startswith(("INSERT", "UPDATE", "DELETE")) and "idempotency" not in z.lower()
    ]
    assert geschrieben[0] == zeilen[0], [ablauf[i][:80] for i in geschrieben[:3]]
    assert "ENDE festgeschrieben" in ablauf
    assert Freigabezaehler.objects.filter(art=Freigabezaehler.NEUE_FREIGABE, schluessel=welt.a.pk).count() == 1
    assert not OrganizationShare.objects.exists()
    assert _protokoll_ids(welt.a) == vorher


def test_persoenliche_freigabe_behaelt_beide_zaehlungen_wenn_sie_danach_scheitert(
    welt: Welt, monkeypatch: pytest.MonkeyPatch
) -> None:
    """
    Zwei Blöcke in einem Befehl (``auch_bei_ablehnung``): erst die Suche nach der Person, dann die neue Freigabe, beide
    gesperrt vor der jeweiligen Zählung. Scheitert der Befehl danach (Spiegel bei B, 409), bleiben beide Zählungen,
    festgeschrieben in der Transaktion des Befehls, und sonst nichts.
    """
    from django.db import connection

    _spiegel_scheitert(monkeypatch, welt.b)
    ablauf, aufzeichnen = _ablauf_aufzeichnen(monkeypatch)
    vorher = _protokoll_ids(welt.a)
    with connection.execute_wrapper(aufzeichnen):
        antwort = _teilen_mit_b(welt, person=welt.bearbeiter_b.user.email)
    assert antwort.status_code == 409, antwort.content

    zeilen = _zaehlzeilen(ablauf)
    assert len(zeilen) == 2
    suche = ablauf.index(f"SPERRE {Freigabezaehler.PERSONENSUCHE}")
    neue = ablauf.index(f"SPERRE {Freigabezaehler.NEUE_FREIGABE}")
    assert suche < zeilen[0] < neue < zeilen[1] < ablauf.index("ENDE festgeschrieben")
    assert "ENDE zurückgerollt" not in ablauf
    assert Freigabezaehler.objects.filter(art=Freigabezaehler.PERSONENSUCHE).count() == 1
    assert Freigabezaehler.objects.filter(art=Freigabezaehler.NEUE_FREIGABE, schluessel=welt.a.pk).count() == 1
    assert not OrganizationShare.objects.exists()
    assert _protokoll_ids(welt.a) == vorher


@pytest.mark.django_db(transaction=True)
def test_sperre_der_drossel_haelt_bis_die_zaehlung_festgeschrieben_ist(
    welt: Welt, monkeypatch: pytest.MonkeyPatch
) -> None:
    """
    Befund 4815796791 mit echter zweiter Verbindung (nur PostgreSQL, in der CI): Bis die Zählung einer abgelehnten Suche
    festgeschrieben ist, bekommt niemand sonst die Sperre ihrer Drossel und sieht die Zählzeile auch nicht; mit dem
    COMMIT werden beide frei bzw. sichtbar. So zählt ein gleichzeitiger Befehl desselben Kontos sie mit.
    """
    from django.db import connection, connections

    if connection.vendor != "postgresql":
        pytest.skip("Advisory-Sperren gibt es nur in PostgreSQL")
    kennung = dienst._sperrkennung(Freigabezaehler.PERSONENSUCHE, welt.autor.user_id)
    tabelle = Freigabezaehler._meta.db_table
    verbindung = connections["default"]
    andere = type(verbindung)(dict(verbindung.settings_dict))
    abfrage = f"SELECT count(*) FROM {tabelle} WHERE art = %s"  # noqa: S608 – Tabellenname aus dem Modell

    def von_aussen() -> tuple[bool, int]:
        # Eigene Verbindung im Autocommit: Die Sperre gilt nur für diese eine Anweisung
        with andere.cursor() as cursor:
            cursor.execute("SELECT pg_try_advisory_xact_lock(%s)", [kennung])
            frei = bool(cursor.fetchone()[0])
            cursor.execute(abfrage, [Freigabezaehler.PERSONENSUCHE])
            return frei, int(cursor.fetchone()[0])

    beobachtet: list[tuple[tuple[bool, int], tuple[bool, int]]] = []
    festschreiben = connection.commit

    def commit() -> None:
        vorher = von_aussen()
        festschreiben()
        beobachtet.append((vorher, von_aussen()))

    try:
        with monkeypatch.context() as m:
            m.setattr(connection, "commit", commit)
            antwort = _teilen_mit_b(welt, person="niemand@beispiel.example")
        assert antwort.status_code == 422, antwort.content
        # Der COMMIT, mit dem die Zählung sichtbar wird
        (frei_vorher, _), (frei_nachher, _) = next(b for b in beobachtet if b[0][1] == 0 and b[1][1] == 1)
        assert not frei_vorher, "die Sperre hält bis zum Festschreiben der Zählung"
        assert frei_nachher
        assert von_aussen() == (True, 1)
    finally:
        andere.close()


# =============================================================================
# Pflichteintrag der handelnden Organisation (4815271469, 4815271460, 4815271464, 4815271486, 4815271489, B3)
# =============================================================================


def test_koalitionsbefehle_scheitern_ohne_eigenen_eintrag(welt: Welt, monkeypatch: pytest.MonkeyPatch) -> None:
    """Gründen, Beitreten, Ablehnen und Austreten schreiben nichts fest, wenn der eigene Eintrag scheitert (409)."""
    with monkeypatch.context() as m:
        _spiegel_scheitert(m, welt.a)
        assert _api(welt.vorsitz_a, "work.coalition.create", {"name": "Ampel"}).status_code == 409
        assert not Koalition.objects.exists()
    koalition = _gruenden(welt)
    assert _ok(_einladen(welt, koalition, welt.b))
    with monkeypatch.context() as m:
        _spiegel_scheitert(m, welt.b)
        for inhalt in ({"action": "decline"}, {}):
            antwort = _api(welt.alles_b, "work.coalition.leave", {"coalition": str(koalition.pk), **inhalt})
            assert antwort.status_code == 409
        assert _api(welt.alles_b, "work.coalition.accept", {"coalition": str(koalition.pk)}).status_code == 409
        assert KoalitionMitglied.objects.get(organization=welt.b).status == KoalitionMitglied.EINGELADEN
    assert _ok(_api(welt.alles_b, "work.coalition.accept", {"coalition": str(koalition.pk)}))
    with monkeypatch.context() as m:
        _spiegel_scheitert(m, welt.b)
        antwort = _api(welt.alles_b, "work.coalition.leave", {"coalition": str(koalition.pk), "action": "leave"})
        assert antwort.status_code == 409
        assert KoalitionMitglied.objects.get(organization=welt.b).status == KoalitionMitglied.AKTIV


def test_entziehen_scheitert_ohne_eigenen_eintrag(welt: Welt, monkeypatch: pytest.MonkeyPatch) -> None:
    assert _ok(_teilen_mit_b(welt))
    freigabe = OrganizationShare.objects.get()
    vorher_b = _protokoll_ids(welt.b)
    _spiegel_scheitert(monkeypatch, welt.a)
    assert _api(welt.autor, "work.organization_share.revoke", {"share": str(freigabe.pk)}).status_code == 409
    assert OrganizationShare.objects.filter(pk=freigabe.pk).exists()
    assert _protokoll_ids(welt.b) == vorher_b


@pytest.mark.parametrize("persoenlich", [True, False])
def test_entfernen_scheitert_ohne_eintrag_der_empfaengerin(
    welt: Welt, persoenlich: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Die empfangende Organisation handelt: Ohne ihren eigenen Eintrag wird nichts entfernt, auch bei der Person."""
    assert _ok(_person_teilen(welt, welt.bearbeiter_b) if persoenlich else _teilen_mit_b(welt))
    freigabe = OrganizationShare.objects.get()
    vorher_a = _protokoll_ids(welt.a)
    _spiegel_scheitert(monkeypatch, welt.b)
    wer = welt.bearbeiter_b if persoenlich else welt.alles_b
    assert _api(wer, "work.organization_share.decline", {"share": str(freigabe.pk)}).status_code == 409
    assert OrganizationShare.objects.filter(pk=freigabe.pk).exists()
    assert _protokoll_ids(welt.a) == vorher_a


def test_vermerk_beim_entfernen_nennt_weder_person_noch_eigentuemerin(
    welt: Welt, monkeypatch: pytest.MonkeyPatch
) -> None:
    """
    Die Person entfernt eine persönliche Freigabe, der Eintrag bei A scheitert: Bei B stehen der eigene Eintrag und ein
    Vermerk, beide ohne Person (auch nicht als handelnde), ohne Kennung oder Namen von A und ohne IP-Adresse.
    """
    person = welt.bearbeiter_b
    assert _ok(_person_teilen(welt, person, "comment"))
    freigabe = OrganizationShare.objects.get()
    vorher_b = _protokoll_ids(welt.b)
    _spiegel_scheitert(monkeypatch, welt.a)
    assert _ok(_api(person, "work.organization_share.decline", {"share": str(freigabe.pk)}))
    assert not OrganizationShare.objects.exists()
    neu = list(FactionAuditLog.objects.filter(organization=welt.b).exclude(pk__in=vorher_b))
    assert sorted(e.object_repr for e in neu) == sorted([dienst.SPIEGEL_PERSOENLICH, audit.SPIEGEL_FEHLT])
    vermerk = next(e for e in neu if e.object_repr == audit.SPIEGEL_FEHLT)
    assert vermerk.changes == {"spiegel_fehlt_bei": "eigentuemerin", "grund": "von_der_person_entfernt"}
    for eintrag in neu:
        text = str(eintrag.changes)
        assert eintrag.membership_id is None
        assert not eintrag.actor_label
        assert eintrag.ip_address is None
        for verraeterisch in (str(welt.a.pk), welt.a.name, str(person.pk), str(person.user.pk), person.user.email):
            assert verraeterisch not in text


def test_vermerk_beim_entfernen_einer_organisationsfreigabe_nennt_die_eigentuemerin(
    welt: Welt, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Gegenprobe: Bei einer Freigabe an die ganze Organisation kennt B die Eigentümerin; der Vermerk nennt sie."""
    assert _ok(_teilen_mit_b(welt))
    freigabe = OrganizationShare.objects.get()
    _spiegel_scheitert(monkeypatch, welt.a)
    assert _ok(_api(welt.alles_b, "work.organization_share.decline", {"share": str(freigabe.pk)}))
    assert any(
        e.object_repr == audit.SPIEGEL_FEHLT and e.changes.get("spiegel_fehlt_bei") == str(welt.a.pk)
        for e in FactionAuditLog.objects.filter(organization=welt.b)
    )


# =============================================================================
# Persönliche Freigabe ohne Rechte entfernen (4815271483)
# =============================================================================


def test_person_ohne_rechte_entfernt_ihre_persoenliche_freigabe(welt: Welt) -> None:
    assert _ok(_person_teilen(welt, welt.bearbeiter_b))
    freigabe = OrganizationShare.objects.get()
    _rechte_entziehen(welt.bearbeiter_b)
    assert _ok(_api(welt.bearbeiter_b, "work.organization_share.decline", {"share": str(freigabe.pk)}))
    assert not OrganizationShare.objects.exists()


def test_ohne_rechte_gibt_es_nur_die_eigene_persoenliche_freigabe(welt: Welt) -> None:
    """Ohne jedes Recht in B: fremde persönliche und Organisationsfreigaben sind unbekannt (404), nicht verboten (403)."""
    assert _ok(_person_teilen(welt, welt.bearbeiter_b))
    assert _ok(_teilen_mit_b(welt))
    ohne = _mitglied(welt.b)
    for freigabe in OrganizationShare.objects.all():
        antwort = _api(ohne, "work.organization_share.decline", {"share": str(freigabe.pk)})
        assert antwort.status_code == 404
    assert OrganizationShare.objects.count() == 2


# =============================================================================
# Persönliche Freigabe ändern, wenn die Person inzwischen Gast ist (Prüfbefund B4)
# =============================================================================


def test_stufe_aendern_wenn_die_person_inzwischen_gast_ist(welt: Welt) -> None:
    assert _ok(_person_teilen(welt, welt.bearbeiter_b, "comment"))
    freigabe = OrganizationShare.objects.get()
    welt.bearbeiter_b.is_guest = True
    welt.bearbeiter_b.save()
    antwort = _api(
        welt.autor,
        "work.organization_share.create",
        {"document": str(welt.dokument.pk), "share": str(freigabe.pk), "level": "view"},
    )
    assert _ok(antwort), antwort.content
    freigabe.refresh_from_db()
    assert freigabe.level == "view"
    # Wirkung hat sie als Gast nicht
    assert welt.dokument.access_level(welt.bearbeiter_b) == "none"
    # Über die Adresse: dieselbe Freigabe, ebenfalls ohne Fehler
    assert _ok(_person_teilen(welt, welt.bearbeiter_b, "edit"))
    assert OrganizationShare.objects.get().level == "edit"


# =============================================================================
# Personensuche bei Altkonten (4815271496)
# =============================================================================


def _altkonten(w: Welt) -> tuple[Any, Any]:
    """Zwei Mitglieder von B mit Altkonten (ohne Blind-Index), deren Adressen sich nur in der Schreibweise unterscheiden."""
    erste, zweite = _mitglied(w.b, "motions.view"), _mitglied(w.b, "motions.view")
    with override_settings(FELDVERSCHLUESSELUNG=False):
        type(erste.user).objects.filter(pk=erste.user.pk).update(email="Paar.Rat@example.org", email_index=None)
        type(zweite.user).objects.filter(pk=zweite.user.pk).update(email="PAAR.rat@example.org", email_index=None)
    return erste, zweite


def test_personensuche_altkonten_nur_genau_oder_gar_nicht(welt: Welt) -> None:
    erste, zweite = _altkonten(welt)
    antwort = _teilen_mit_b(welt, person="paar.rat@example.org")
    assert antwort.status_code == 422
    assert PERSON_UNBEKANNT in antwort.content.decode()
    assert not OrganizationShare.objects.exists()
    assert _ok(_teilen_mit_b(welt, person="PAAR.rat@example.org", level="view"))
    assert OrganizationShare.objects.get().person_id == zweite.pk
    # Die genaue Schreibweise des ersten Kontos ändert nicht die Freigabe des zweiten, sie legt eine eigene an
    assert _ok(_teilen_mit_b(welt, person="Paar.Rat@example.org", level="edit"))
    assert OrganizationShare.objects.get(person=zweite).level == "view"
    assert OrganizationShare.objects.get(person=erste).level == "edit"


def test_personensuche_konto_mit_index_und_altkonto_nur_genau(welt: Welt) -> None:
    """Konto mit Index neben einem Altkonto derselben Adresse: ohne genaue Schreibweise niemand (4815271496)."""
    mit_index, alt = _mitglied(welt.b, "motions.view"), _mitglied(welt.b, "motions.view")
    konten = type(mit_index.user).objects
    mit_index.user.email = "otto.gross@example.org"
    mit_index.user.save()
    assert konten.get(pk=mit_index.user.pk).email_index
    with override_settings(FELDVERSCHLUESSELUNG=False):
        konten.filter(pk=alt.user.pk).update(email="Otto.Gross@example.org", email_index=None)
    # Bei der Anmeldung hätte das Konto mit Index Vorrang, beim Teilen nicht
    assert konten.find_by_email("OTTO.GROSS@example.org").pk == mit_index.user.pk
    antwort = _teilen_mit_b(welt, person="OTTO.GROSS@example.org")
    assert antwort.status_code == 422
    assert PERSON_UNBEKANNT in antwort.content.decode()
    assert not OrganizationShare.objects.exists()
    assert _ok(_teilen_mit_b(welt, person="otto.gross@example.org", level="view"))
    assert OrganizationShare.objects.get().person_id == mit_index.pk
    assert _ok(_teilen_mit_b(welt, person="Otto.Gross@example.org", level="edit"))
    assert OrganizationShare.objects.get(person=alt).level == "edit"
    assert OrganizationShare.objects.get(person=mit_index).level == "view"


# =============================================================================
# Sperren in fester Reihenfolge (4815271473, 4815271477)
# =============================================================================


def test_entziehen_aendern_und_privat_sperren_die_koalition_vor_der_freigabe(
    welt: Welt, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Wie Beitritt und Austritt: erst die Koalition, dann die Freigabe (die Empfängerinnen ändern sich nicht mehr)."""
    koalition = _gruenden(welt)
    _beitreten(welt, koalition)

    def reihenfolge(befehl: str, inhalt: dict[str, Any]) -> list[Any]:
        assert _ok(_koalition_teilen(welt, koalition, "comment"))
        freigabe = OrganizationShare.objects.get()
        with monkeypatch.context() as m:
            gesperrt = _sperren_aufzeichnen(m, Koalition, OrganizationShare)
            antwort = _api(welt.autor, befehl, {k: str(freigabe.pk) if v is None else v for k, v in inhalt.items()})
        assert _ok(antwort), antwort.content
        return gesperrt

    for befehl, inhalt in (
        ("work.organization_share.create", {"document": str(welt.dokument.pk), "share": None, "level": "view"}),
        ("work.organization_share.revoke", {"share": None}),
        ("work.document.share", {"document": str(welt.dokument.pk), "visibility": "private"}),
    ):
        gesperrt = reihenfolge(befehl, inhalt)
        assert Koalition in gesperrt and OrganizationShare in gesperrt, befehl
        assert gesperrt.index(Koalition) < gesperrt.index(OrganizationShare), befehl
        if befehl == "work.document.share":
            assert not OrganizationShare.objects.exists()
            welt.dokument.refresh_from_db()
            welt.dokument.visibility = "shared"
            welt.dokument.save()


def test_austritt_liest_die_nachfolge_unter_sperre(welt: Welt, monkeypatch: pytest.MonkeyPatch) -> None:
    """Die Organisationen der Nachfolge sind gesperrt, bevor ihr Status zählt, und vor den Kettenköpfen."""
    from apps.common import audit_chain
    from apps.tenants.models import Organization

    koalition = _gruenden(welt)
    _beitreten(welt, koalition)
    verwaltung_c = _verwaltung_c(welt)
    assert _ok(_einladen(welt, koalition, welt.c))
    assert _ok(_api(verwaltung_c, "work.coalition.accept", {"coalition": str(koalition.pk)}))
    # B ist länger dabei, aber gesperrt: Die Pflege geht an C
    Organization.objects.filter(pk=welt.b.pk).update(is_active=False)

    gesperrt = _sperren_aufzeichnen(monkeypatch, Koalition, Organization)
    original = audit_chain.lock_head

    def kopf(spec: Any, scope_id: Any) -> Any:
        if spec is audit_chain.FACTION:
            gesperrt.append("kopf")
        return original(spec, scope_id)

    monkeypatch.setattr(audit_chain, "lock_head", kopf)
    assert _ok(_api(welt.vorsitz_a, "work.coalition.leave", {"coalition": str(koalition.pk)}))
    assert gesperrt.index(Koalition) < gesperrt.index(Organization) < gesperrt.index("kopf")
    koalition.refresh_from_db()
    assert koalition.organization_id == welt.c.pk


# =============================================================================
# Personenbezogener Vertrag: Hash mit Schlüssel (4815271517)
# =============================================================================


def test_anlegen_hasht_den_inhalt_mit_schluessel(welt: Welt) -> None:
    from hub.commands.canonical import content_hash, keyed_content_hash

    inhalt = {
        "document": str(welt.dokument.pk),
        "short_name": welt.b.slug,
        "person": welt.bearbeiter_b.user.email,
        "level": "view",
    }
    antwort = _api(welt.autor, "work.organization_share.create", inhalt)
    assert _ok(antwort), antwort.content
    assert antwort.json()["content_hash"] == keyed_content_hash(inhalt)
    assert antwort.json()["content_hash"] != content_hash(inhalt)


# =============================================================================
# Teilen-Formular (4815271510, 4815271541)
# =============================================================================


def _adresse(w: Welt) -> str:
    return reverse("work:document_organisationen", kwargs={"org_slug": w.a.slug, "motion_id": w.dokument.pk})


def test_formular_lehnt_ein_personenfeld_aus_leerzeichen_ab(welt: Welt) -> None:
    client = _client(welt.autor)
    antwort = client.post(
        _adresse(welt), {"aktion": "anlegen", "short_name": welt.b.slug, "person": "   ", "level": "edit"}
    )
    assert antwort.status_code == 200
    assert [str(m) for m in get_messages(antwort.wsgi_request)] == [PERSON_LEER]
    assert not OrganizationShare.objects.exists()
    # Ganz leer heißt: die ganze Organisation
    antwort = client.post(_adresse(welt), {"aktion": "anlegen", "short_name": welt.b.slug, "person": ""})
    assert antwort.status_code == 302
    freigabe = OrganizationShare.objects.get()
    assert freigabe.recipient_id == welt.b.pk
    assert freigabe.person_id is None


def test_formular_behaelt_eingaben_und_laesst_die_wahl_aufheben(welt: Welt) -> None:
    koalition = _gruenden(welt)
    _beitreten(welt, koalition)
    client = _client(welt.autor)
    seite = client.get(_adresse(welt), {"q": "Beta Kreistag"}).content.decode()
    assert 'data-testid="treffer-keine"' in seite
    antwort = client.post(
        _adresse(welt),
        {
            "aktion": "anlegen",
            "q": "Beta Kreistag",
            "organization": str(welt.b.pk),
            "coalition": str(koalition.pk),
            "level": "comment",
            "expires_on": "2099-12-31",
        },
    )
    assert antwort.status_code == 200
    assert [str(m) for m in get_messages(antwort.wsgi_request)] == [KOALITION_ODER_ORGANISATION]
    text = antwort.content.decode()
    assert f'name="organization" value="{welt.b.pk}" checked' in text
    assert f'value="{koalition.pk}" selected' in text
    assert 'name="level" value="comment" checked' in text
    assert 'value="2099-12-31"' in text
    assert not OrganizationShare.objects.exists()
    # „Keine“ hebt die Wahl des Treffers auf: dann geht die Freigabe an die Koalition
    antwort = client.post(
        _adresse(welt),
        {"aktion": "anlegen", "q": "Beta Kreistag", "organization": "", "coalition": str(koalition.pk)},
    )
    assert antwort.status_code == 302
    assert OrganizationShare.objects.get().koalition_id == koalition.pk


def test_nachfolge_wartet_nicht_und_uebergeht_keine_gerade_gesperrte_aeltere(
    welt: Welt, monkeypatch: pytest.MonkeyPatch
) -> None:
    """
    Befund 4815796794: Ist die Zeile einer dienstälteren Organisation gerade gesperrt (hier nachgestellt: ``SKIP LOCKED``
    liefert sie nicht), übernimmt keine jüngere, sondern der Austritt endet mit einem wiederholbaren Konflikt (409) und
    ändert nichts. Ohne die fremde Sperre übernimmt die dienstälteste aktive. Eine gerade gesperrte jüngere stört nicht.
    Gewartet wird nie (``skip_locked``): Eine Löschung sperrt Organisation und Koalition in umgekehrter Reihenfolge.
    """
    from apps.tenants.models import Organization

    koalition = _gruenden(welt)
    _beitreten(welt, koalition)
    verwaltung_c = _verwaltung_c(welt)
    assert _ok(_einladen(welt, koalition, welt.c))
    assert _ok(_api(verwaltung_c, "work.coalition.accept", {"coalition": str(koalition.pk)}))
    original = Organization.objects.select_for_update
    gerade_gesperrt: set[Any] = {welt.b.pk}

    def mit_fremder_sperre(**optionen: Any) -> Any:
        assert optionen.get("skip_locked") is True
        return original(**optionen).exclude(pk__in=gerade_gesperrt)

    monkeypatch.setattr(Organization.objects, "select_for_update", mit_fremder_sperre)
    # B ist länger dabei als C, aber gerade gesperrt: nicht C vorziehen
    with pytest.raises(dienst.NachfolgeUngeklaertError):
        dienst.nachfolge(koalition, welt.a, sperren=True)
    antwort = _api(welt.vorsitz_a, "work.coalition.leave", {"coalition": str(koalition.pk)})
    assert antwort.status_code == 409, antwort.content
    koalition.refresh_from_db()
    assert koalition.organization_id == welt.a.pk
    assert KoalitionMitglied.objects.filter(koalition=koalition, organization=welt.a).exists()
    # Nur B bleibt und ist gerade gesperrt: ebenso
    with pytest.raises(dienst.NachfolgeUngeklaertError):
        dienst.nachfolge(koalition, welt.a, entfallend=[welt.c.pk], sperren=True)
    # Die jüngere C ist gerade gesperrt, B bestätigt aktiv: B übernimmt
    gerade_gesperrt.clear()
    gerade_gesperrt.add(welt.c.pk)
    assert dienst.nachfolge(koalition, welt.a, sperren=True) == welt.b
    # Die Sperre ist vorbei: Der wiederholte Austritt gibt die Pflege an B
    gerade_gesperrt.clear()
    assert _ok(_api(welt.vorsitz_a, "work.coalition.leave", {"coalition": str(koalition.pk)}))
    koalition.refresh_from_db()
    assert koalition.organization_id == welt.b.pk


# =============================================================================
# Mit echter Gleichzeitigkeit (nur PostgreSQL, in der CI; CodeRabbit 4815271473 und 4815271495 in #1807)
# =============================================================================


def _nur_postgresql() -> None:
    from django.db import connection

    if connection.vendor != "postgresql":
        pytest.skip("Zeilen- und Advisory-Sperren über zwei Verbindungen gibt es nur in PostgreSQL")


def _mit_frist(anfrage: Callable[[], Any], sekunden: float, freigeben: Callable[[], Any]) -> Any:
    """
    ``anfrage`` in einem eigenen Thread (eigene Verbindung). Wartet sie länger als ``sekunden`` (etwa auf eine Sperre),
    scheitert der Test, statt zu hängen: ``freigeben`` löst die Sperre, dann erst ``pytest.fail``. Ohne Sitzungszustand
    wie ``lock_timeout``, der auf einer Verbindung im Pool stehen bliebe.
    """
    import threading

    from django.db import connections

    ergebnis: list[Any] = []

    def lauf() -> None:
        try:
            ergebnis.append(anfrage())
        finally:
            connections.close_all()

    thread = threading.Thread(target=lauf)
    thread.start()
    thread.join(sekunden)
    if thread.is_alive():
        freigeben()
        thread.join(60)
        pytest.fail("die Anfrage hat auf eine Sperre gewartet")
    assert ergebnis, "die Anfrage ist gescheitert"
    return ergebnis[0]


@pytest.mark.django_db(transaction=True)
@pytest.mark.parametrize("deaktivierung_bleibt", [False, True])
def test_austritt_waehrend_eine_andere_transaktion_die_aeltere_nachfolgerin_deaktiviert(
    welt: Welt, deaktivierung_bleibt: bool
) -> None:
    """
    Eine zweite Verbindung deaktiviert B (länger dabei als C) und hält dabei Bs Zeile. Der Austritt von A wartet nicht
    und übergibt nicht an C, sondern endet mit 409 und ändert nichts. Danach entscheidet, was die andere Transaktion
    getan hat: zurückgerollt übernimmt beim erneuten Austritt B, festgeschrieben C.
    """
    from django.db import connections

    from apps.tenants.models import Organization

    _nur_postgresql()
    koalition = _gruenden(welt)
    _beitreten(welt, koalition)
    verwaltung_c = _verwaltung_c(welt)
    assert _ok(_einladen(welt, koalition, welt.c))
    assert _ok(_api(verwaltung_c, "work.coalition.accept", {"coalition": str(koalition.pk)}))
    meta = Organization._meta
    aendern = (
        f"UPDATE {meta.db_table} SET {meta.get_field('is_active').column} = false "  # noqa: S608 – Namen aus dem Modell
        f"WHERE {meta.pk.column} = %s"
    )
    verbindung = connections["default"]
    andere = type(verbindung)(dict(verbindung.settings_dict))
    try:
        andere.set_autocommit(False)
        with andere.cursor() as cursor:
            cursor.execute(aendern, [welt.b.pk])
        antwort = _mit_frist(
            lambda: _api(welt.vorsitz_a, "work.coalition.leave", {"coalition": str(koalition.pk)}), 15, andere.rollback
        )
        assert antwort.status_code == 409, antwort.content
        koalition.refresh_from_db()
        assert koalition.organization_id == welt.a.pk
        assert KoalitionMitglied.objects.filter(koalition=koalition, organization=welt.a).exists()
        if deaktivierung_bleibt:
            andere.commit()
        else:
            andere.rollback()
        andere.set_autocommit(True)

        assert _ok(_api(welt.vorsitz_a, "work.coalition.leave", {"coalition": str(koalition.pk)}))
        koalition.refresh_from_db()
        assert koalition.organization_id == (welt.c.pk if deaktivierung_bleibt else welt.b.pk)
        assert not KoalitionMitglied.objects.filter(koalition=koalition, organization=welt.a).exists()
    finally:
        andere.close()


@pytest.mark.django_db(transaction=True)
def test_gleichzeitige_abgelehnte_suchen_ueberschreiten_die_grenze_nicht(
    welt: Welt, monkeypatch: pytest.MonkeyPatch
) -> None:
    """
    Zwei Befehle desselben Kontos suchen gleichzeitig nach einer unbekannten Person, erlaubt ist eine Suche. Der erste
    zählt und hält mitten in der Suche an; der zweite wartet an der Sperre der Drossel. Scheitert der erste (422), ist
    seine Zählung festgeschrieben, bevor der zweite die Sperre bekommt: Der zweite zählt sie mit und sucht nicht.
    """
    import threading
    import time

    from django.db import connection, connections

    _nur_postgresql()
    monkeypatch.setattr(dienst, "PERSONENSUCHEN_JE_STUNDE", 1)
    in_suche, weiter = threading.Event(), threading.Event()
    suchen: list[str] = []
    suchen_wirklich = dienst.person_in

    def angehaltene_suche(*args: Any, **kwargs: Any) -> Any:
        suchen.append(threading.current_thread().name)
        if not in_suche.is_set():
            in_suche.set()
            assert weiter.wait(30), "nicht fortgesetzt"
        return suchen_wirklich(*args, **kwargs)

    monkeypatch.setattr(dienst, "person_in", angehaltene_suche)
    antworten: dict[str, Any] = {}
    # Je ein Dokument: Das Anlegen sperrt sein Dokument vor der Drossel (sonst wartete die zweite schon dort)
    dokumente = {"erste": welt.dokument, "zweite": _dokument(welt.a, welt.autor, "Zweites")}

    def anfrage() -> None:
        name = threading.current_thread().name
        try:
            antworten[name] = _api(
                welt.autor,
                "work.organization_share.create",
                {"document": str(dokumente[name].pk), "short_name": welt.b.slug, "person": "niemand@beispiel.example"},
            )
        finally:
            connections.close_all()

    # Die Advisory-Sperre der Drossel dieses Kontos, wie pg_locks sie zeigt (64 Bit in zwei Hälften)
    kennung = dienst._sperrkennung(Freigabezaehler.PERSONENSUCHE, welt.autor.user_id) & 0xFFFFFFFFFFFFFFFF
    wartet = (
        "SELECT count(*) FROM pg_locks WHERE locktype = 'advisory' AND NOT granted AND classid = %s AND objid = %s "
        "AND database = (SELECT oid FROM pg_database WHERE datname = current_database())"
    )
    erste = threading.Thread(target=anfrage, name="erste")
    zweite = threading.Thread(target=anfrage, name="zweite")
    try:
        erste.start()
        assert in_suche.wait(30), "die erste Suche hat nicht begonnen"
        zweite.start()
        # Bis die zweite an der Advisory-Sperre der Drossel wartet
        frist = time.monotonic() + 30
        while True:
            with connection.cursor() as cursor:
                cursor.execute(wartet, [kennung >> 32, kennung & 0xFFFFFFFF])
                if cursor.fetchone()[0]:
                    break
            assert zweite.is_alive(), "die zweite ist fertig, ohne an der Sperre zu warten"
            assert time.monotonic() < frist, "die zweite wartet nicht an der Sperre"
            time.sleep(0.05)
    finally:
        weiter.set()
        erste.join(60)
        zweite.join(60)

    assert antworten["erste"].status_code == 422, antworten["erste"].content
    assert PERSON_UNBEKANNT in antworten["erste"].content.decode()
    assert antworten["zweite"].status_code == 422, antworten["zweite"].content
    assert ZU_VIELE_SUCHEN in antworten["zweite"].content.decode()
    assert suchen == ["erste"], "die zweite sucht nicht"
    assert Freigabezaehler.objects.filter(art=Freigabezaehler.PERSONENSUCHE).count() == 1


def test_laesst_sich_die_suche_nicht_zaehlen_findet_sie_nicht_statt(
    welt: Welt, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Schlägt das Schreiben der Zählung fehl, scheitert der Befehl ganz: keine Suche, keine Freigabe, keine Quittung."""
    from django.db import DatabaseError

    from apps.events.models import IdempotencyKey

    suchen: list[str] = []
    gezaehlt: list[str] = []
    monkeypatch.setattr(dienst, "person_in", lambda *args, **kwargs: suchen.append("gesucht"))
    schreiben = Freigabezaehler.objects.create

    def zaehlen(**felder: Any) -> Any:
        if felder.get("art") == Freigabezaehler.PERSONENSUCHE:
            gezaehlt.append("versucht")
            raise DatabaseError("Zähler nicht beschreibbar")
        return schreiben(**felder)

    monkeypatch.setattr(Freigabezaehler.objects, "create", zaehlen)
    antwort = _teilen_mit_b(welt, person=welt.bearbeiter_b.user.email)

    assert antwort.status_code >= 500, antwort.content
    assert gezaehlt == ["versucht"], "der Fehler kommt aus der Zählung"
    assert suchen == []
    assert not OrganizationShare.objects.exists()
    assert not Freigabezaehler.objects.exists()
    assert not IdempotencyKey.objects.filter(label="work.organization_share.create").exists()
