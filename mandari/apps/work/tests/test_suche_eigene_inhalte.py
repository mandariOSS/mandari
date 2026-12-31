# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Suche über die eigenen Inhalte einer Organisation (Issue #1698): verschlüsselter Index, Rechte wie in den Ansichten,
Gelöschtes und Entzogenes sofort weg, Aktualisierung über ``work.content.changed``, Seite in beiden
Erscheinungsbildern.
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from datetime import timedelta
from typing import Any, cast

import pytest
from django.core.management import call_command
from django.test import Client
from django.urls import reverse
from django.utils import timezone

from apps.common.tests.factories import MembershipFactory, OrganizationFactory, UserFactory
from apps.events.models import Event
from apps.events.registry import Delivery
from apps.work.faction.models import FactionAgendaItem, FactionMeeting, FactionProtocolEntry
from apps.work.motions.models import Motion
from apps.work.suche import ablage, abonnement, bedeutung, dienst, ereignisse, kern
from apps.work.suche.models import SuchEintrag, SuchStand
from apps.work.tasks.models import Task, TaskShare

pytestmark = pytest.mark.django_db

DOKUMENTE = ["motions.view", "motions.view_drafts"]


@pytest.fixture(autouse=True)
def _suche_an(settings: Any) -> Any:
    settings.WORK_SUCHE = "aktiv"
    settings.WORK_SUCHE_EINBETTUNG = ""
    ereignisse.register()  # beim Start nur mit eingeschaltetem Schalter verbunden
    ablage.vergessen()
    bedeutung.einbettung.cache_clear()
    yield
    ereignisse.abmelden()
    ablage.vergessen()
    bedeutung.einbettung.cache_clear()


def _titel(ergebnis: dienst.Ergebnis) -> set[str]:
    return {"".join(t for t, _m in treffer.titel) for g in ergebnis.gruppen for treffer in g.treffer}


def _suchen(membership: Any, text: str) -> dienst.Ergebnis:
    return dienst.suchen(membership.organization, membership, text)


# --- Verschlüsselung ------------------------------------------------------------------------------------------


def test_index_liegt_nur_verschluesselt_in_der_datenbank(org: Any, make_member: Any) -> None:
    autorin = make_member(org, DOKUMENTE)
    Motion.objects.create(
        organization=org,
        author=autorin,
        title="Radwegeplan Nordstadt",
        visibility="organization",
        content_encrypted=None,
    )
    ablage.aufbauen(org)

    zeilen = list(SuchEintrag.objects.filter(organization=org))
    assert zeilen
    for zeile in zeilen:
        for wert in (bytes(zeile.such_encrypted), bytes(zeile.text_encrypted)):
            assert b"Radweg" not in wert and b"radweg" not in wert and b"Nordstadt" not in wert
    assert {z.art for z in zeilen} == {"dokument"}


# --- Rechte ---------------------------------------------------------------------------------------------------


def test_dokumente_nur_mit_den_rechten_der_ansicht(org: Any, make_member: Any) -> None:
    autorin = make_member(org, DOKUMENTE)
    leser = make_member(org, DOKUMENTE)
    ohne_recht = make_member(org, [])
    Motion.objects.create(organization=org, author=autorin, title="Radwege privat", visibility="private")
    Motion.objects.create(organization=org, author=autorin, title="Radwege für alle", visibility="organization")
    ablage.aufbauen(org)

    assert _titel(_suchen(autorin, "Radweg")) == {"Radwege privat", "Radwege für alle"}
    assert _titel(_suchen(leser, "Radweg")) == {"Radwege für alle"}
    assert _titel(_suchen(ohne_recht, "Radweg")) == set()


def test_andere_organisation_sieht_nichts(org: Any, make_member: Any) -> None:
    autorin = make_member(org, DOKUMENTE)
    Motion.objects.create(organization=org, author=autorin, title="Haushaltsrede", visibility="organization")
    ablage.aufbauen(org)
    fremd = make_member(cast(Any, OrganizationFactory)(), DOKUMENTE)

    assert _titel(_suchen(fremd, "Haushaltsrede")) == set()
    # Auch mit der fremden Mitgliedschaft unter der eigenen Organisation prüft jede Art die Organisation
    assert _titel(dienst.suchen(org, fremd, "Haushaltsrede")) == set()


def test_gaeste_suchen_nicht(org: Any, make_member: Any) -> None:
    autorin = make_member(org, DOKUMENTE)
    Motion.objects.create(organization=org, author=autorin, title="Haushaltsrede", visibility="organization")
    ablage.aufbauen(org)
    gast = cast(Any, MembershipFactory)(user=cast(Any, UserFactory)(), organization=org, is_guest=True)

    assert dienst.suchen(org, gast, "Haushaltsrede").gruppen == []


def test_geloeschtes_verschwindet_sofort(org: Any, make_member: Any) -> None:
    person = make_member(org, ["tasks.view"])
    aufgabe = Task.objects.create(
        organization=org, title="Spielplatz prüfen", created_by=person, visibility="organization"
    )
    ablage.aufbauen(org)
    assert _titel(_suchen(person, "Spielplatz")) == {"Spielplatz prüfen"}

    # Der Index ist noch nicht nachgezogen; die Rechteprüfung kennt die Aufgabe nicht mehr
    Task.objects.filter(pk=aufgabe.pk).delete()
    assert _titel(_suchen(person, "Spielplatz")) == set()


def test_entzogene_freigabe_wirkt_sofort(org: Any, make_member: Any) -> None:
    autorin = make_member(org, ["tasks.view"])
    leser = make_member(org, ["tasks.view"])
    aufgabe = Task.objects.create(
        organization=org, title="Vertrauliche Prüfung", created_by=autorin, visibility="shared"
    )
    freigabe = TaskShare.objects.create(task=aufgabe, membership=leser, shared_by=autorin)
    ablage.aufbauen(org)
    assert _titel(_suchen(leser, "Prüfung")) == {"Vertrauliche Prüfung"}

    freigabe.delete()
    assert _titel(_suchen(leser, "Prüfung")) == set()


def test_nichtoeffentlicher_top_nur_fuer_vereidigte(org: Any, make_member: Any) -> None:
    leitung = make_member(org, ["faction.view_public", "faction.manage"])
    vereidigt = make_member(org, ["faction.view_public", "faction.view_non_public"])
    vereidigt.is_sworn_in = True
    vereidigt.save(update_fields=["is_sworn_in"])
    nicht_vereidigt = make_member(org, ["faction.view_public", "faction.view_non_public"])
    sitzung = FactionMeeting.objects.create(
        organization=org, title="Fraktionssitzung", start=timezone.now() + timedelta(days=1), created_by=leitung
    )
    top: Any = FactionAgendaItem(meeting=sitzung, number="1", title="Personalfrage", visibility="internal", order=1)
    top.save()
    eintrag: Any = FactionProtocolEntry(meeting=sitzung, agenda_item=top, entry_type="note", created_by=leitung)
    eintrag.set_content_encrypted("Kämmerer wechselt im Frühjahr")
    eintrag.save()
    ablage.aufbauen(org)

    assert _titel(_suchen(nicht_vereidigt, "Personalfrage")) == set()
    ergebnis = _suchen(vereidigt, "Personalfrage")
    treffer = [t for g in ergebnis.gruppen for t in g.treffer]
    assert treffer and all(t.noe for t in treffer)
    # Protokoll nur mit dem Recht auf das ganze Protokoll
    assert _titel(_suchen(vereidigt, "Kämmerer")) == set()


# --- Aktualisierung über die Drehscheibe ----------------------------------------------------------------------


def _zustellen() -> None:
    events = list(Event.objects.filter(type="work.content.changed").order_by("id"))
    abonnement.suchindex(events, Delivery(subscription=abonnement.NAME, shadow=False))
    Event.objects.filter(type="work.content.changed").delete()


def test_ereignis_und_abonnement_halten_den_index_aktuell(org: Any, make_member: Any) -> None:
    person = make_member(org, ["tasks.view"])
    aufgabe = Task.objects.create(
        organization=org, title="Baumschutzsatzung", created_by=person, visibility="organization"
    )
    ereignis = Event.objects.get(type="work.content.changed")
    assert ereignis.payload == {"organization": str(org.pk), "kind": "aufgabe", "object": str(aufgabe.pk)}
    assert ereignis.visibility == "intern"
    _zustellen()
    assert _titel(_suchen(person, "Baumschutz")) == {"Baumschutzsatzung"}

    aufgabe.title = "Lärmschutz"
    aufgabe.save()
    _zustellen()
    assert _titel(_suchen(person, "Baumschutz")) == set()
    assert _titel(_suchen(person, "Lärmschutz")) == {"Lärmschutz"}

    kennung = aufgabe.pk
    aufgabe.delete()
    _zustellen()
    zeile = SuchEintrag.objects.get(organization=org, objekt=kennung)
    assert zeile.geloescht


def test_doppelte_zustellung_schreibt_einen_eintrag(org: Any, make_member: Any) -> None:
    person = make_member(org, ["tasks.view"])
    aufgabe = Task.objects.create(
        organization=org, title="Ampel am Markt", created_by=person, visibility="organization"
    )
    aufgabe.title = "Ampel am Marktplatz"
    aufgabe.save()
    events = list(Event.objects.filter(type="work.content.changed").order_by("id"))
    assert len(events) == 2
    zustellung = Delivery(subscription=abonnement.NAME, shadow=False)
    abonnement.suchindex(events, zustellung)
    abonnement.suchindex(events, zustellung)  # dieselben Ereignisse noch einmal

    assert SuchEintrag.objects.filter(organization=org, objekt=aufgabe.pk).count() == 1
    assert _titel(_suchen(person, "Ampel")) == {"Ampel am Marktplatz"}


def test_ohne_schalter_kein_ereignis(org: Any, make_member: Any, settings: Any) -> None:
    settings.WORK_SUCHE = "aus"
    ereignisse.abmelden()
    assert not ereignisse.register()  # ohne Schalter keine Signale (schnelles Löschen bleibt)
    person = make_member(org, ["tasks.view"])
    Task.objects.create(organization=org, title="Ohne Index", created_by=person, visibility="organization")
    assert not Event.objects.filter(type="work.content.changed").exists()


def test_aelterer_stand_ueberschreibt_keinen_juengeren(org: Any, make_member: Any) -> None:
    """Ein langer Aufbau, der vor einer Änderung gelesen hat, überschreibt den Eintrag des Abonnements nicht."""
    from apps.common.encryption import TenantEncryption

    person = make_member(org, ["tasks.view"])
    aufgabe = Task.objects.create(organization=org, title="Neuer Titel", created_by=person, visibility="organization")
    vorher = timezone.now() - timedelta(minutes=5)
    ablage.aktualisieren(org, "aufgabe", [str(aufgabe.pk)])
    alt = ablage._zeile(  # noqa: SLF001 – der Schreibweg selbst ist hier Gegenstand
        TenantEncryption(org), "aufgabe", str(aufgabe.pk), kern.eintrag("aufgabe", str(aufgabe.pk), "Alter Titel", "")
    )
    ablage._schreiben(org, [alt], vorher)  # noqa: SLF001
    assert _titel(_suchen(person, "Titel")) == {"Neuer Titel"}


def test_nie_indexiertes_hinterlaesst_keinen_grabstein(org: Any, make_member: Any) -> None:
    from apps.work.tasks.models import TaskActivity

    person = make_member(org, ["tasks.view"])
    aufgabe = Task.objects.create(organization=org, title="Spielplatz", created_by=person, visibility="organization")
    status = TaskActivity.objects.create(task=aufgabe, actor=person, activity_type="status_changed")
    ablage.aktualisieren(org, "aufgabe_kommentar", [str(status.pk)])
    assert not SuchEintrag.objects.filter(organization=org, objekt=status.pk).exists()


def test_notizen_eines_fraktions_tops_melden_sich(org: Any, make_member: Any) -> None:
    from apps.work.faction import sitzung as fraktionssitzung

    leitung = make_member(org, ["faction.view_public", "faction.manage", "protocols.create", "protocols.edit"])
    meeting = FactionMeeting.objects.create(
        organization=org, title="Fraktionssitzung", start=timezone.now(), status="ongoing", created_by=leitung
    )
    top: Any = FactionAgendaItem(meeting=meeting, number="1", title="Haushalt", visibility="public", order=1)
    top.save()
    Event.objects.filter(type="work.content.changed").delete()
    fraktionssitzung.notizen_speichern(top, "<p>Kita-Ausbau im Norden</p>", basis=None, membership=leitung)
    assert Event.objects.filter(type="work.content.changed", payload__object=str(top.pk)).exists()
    _zustellen()
    assert _titel(_suchen(leitung, "Kita")) == {"TOP 1 Haushalt"}


def test_bestand_laedt_nach_und_neu(org: Any, make_member: Any) -> None:
    person = make_member(org, ["tasks.view"])
    a = Task.objects.create(organization=org, title="Erste Aufgabe", created_by=person, visibility="organization")
    ablage.aufbauen(org)
    assert len(ablage.bestand(org)) == 1
    b = Task.objects.create(organization=org, title="Zweite Aufgabe", created_by=person, visibility="organization")
    ablage.aktualisieren(org, "aufgabe", [str(b.pk)])
    assert len(ablage.bestand(org)) == 2  # nachgeladen
    Task.objects.filter(pk=a.pk).delete()
    ablage.aktualisieren(org, "aufgabe", [str(a.pk)])
    assert len(ablage.bestand(org)) == 1  # Grabstein entfernt den Eintrag
    generation = SuchStand.objects.get(organization=org).generation
    ablage.aufbauen(org)
    assert SuchStand.objects.get(organization=org).generation == generation + 1
    assert not SuchEintrag.objects.filter(organization=org, objekt=a.pk).exists()


# --- Bedeutung ------------------------------------------------------------------------------------------------

_THEMEN = {"rad": 0, "fahrrad": 0, "schul": 1, "haushalt": 2}


class _Einbettung:
    """Einbettung für Tests: Themen-Wörter als Achsen (Rad/Fahrrad, Schule, Haushalt)."""

    modell = "test-themen"
    lokal = True
    schwelle = 0.5

    def abschnitte(self, text: str) -> list[tuple[int, int, str]]:
        return [(0, len(text), text)]

    def einbetten(self, texte: Sequence[str], *, abfrage: bool = False) -> list[list[float]]:
        ergebnis = []
        for text in texte:
            v = [0.01, 0.01, 0.01, 0.01]
            klein = text.lower()
            for wort, achse in _THEMEN.items():
                if wort in klein:
                    v[achse] += 1.0
            ergebnis.append(v)
        return ergebnis


def einbettung_fuer_tests() -> _Einbettung:
    return _Einbettung()


class _Fremd(_Einbettung):
    lokal = False


def fremde_einbettung() -> _Fremd:
    return _Fremd()


def test_bedeutung_findet_thematisch_aehnliches(org: Any, make_member: Any, settings: Any) -> None:
    settings.WORK_SUCHE_EINBETTUNG = f"{__name__}.einbettung_fuer_tests"
    bedeutung.einbettung.cache_clear()
    person = make_member(org, ["tasks.view"])
    Task.objects.create(
        organization=org, title="Fahrradständer am Gymnasium", created_by=person, visibility="organization"
    )
    Task.objects.create(organization=org, title="Haushaltsrede schreiben", created_by=person, visibility="organization")
    ablage.aufbauen(org)

    # „Rad“ ist als Wort zu kurz für „Fahrradständer“ (Teilwörter erst ab vier Zeichen); die Bedeutung findet es
    ergebnis = _suchen(person, "Rad")
    treffer = {"".join(t for t, _m in x.titel): x.quelle for g in ergebnis.gruppen for x in g.treffer}
    assert treffer == {"Fahrradständer am Gymnasium": "bedeutung"}
    assert ergebnis.mit_bedeutung
    assert math.isclose(bedeutung.abfragevektor("Rad")[2], 0.5)


@pytest.mark.parametrize(
    ("suchart", "text", "quelle"),
    [("wort", "Schulwege", "wort"), ("bedeutung", "Rad", "bedeutung"), ("beides", "Fahrradständer", "beides")],
)
def test_keine_suchart_ueberschreitet_die_organisation(
    org: Any, make_member: Any, settings: Any, suchart: str, text: str, quelle: str
) -> None:
    """Zwei Organisationen mit gleichen Inhalten (Issue #1883): nur Eigenes, und Nichtöffentliches nur für Vereidigte."""
    if suchart != "wort":
        settings.WORK_SUCHE_EINBETTUNG = f"{__name__}.einbettung_fuer_tests"
        bedeutung.einbettung.cache_clear()
    rechte = ["tasks.view", "faction.view_public", "faction.view_non_public"]
    personen = {}
    for name, organisation in (("A", org), ("B", cast(Any, OrganizationFactory)())):
        personen[name] = person = make_member(organisation, rechte)
        vereidigt = make_member(organisation, rechte)
        vereidigt.is_sworn_in = True
        vereidigt.save(update_fields=["is_sworn_in"])
        personen[f"{name} vereidigt"] = vereidigt
        Task.objects.create(
            organization=organisation,
            title=f"Fahrradständer und Schulwege {name}",
            created_by=person,
            visibility="organization",
        )
        sitzung = FactionMeeting.objects.create(
            organization=organisation, title="Haushalt", start=timezone.now() + timedelta(days=1), created_by=vereidigt
        )
        FactionAgendaItem.objects.create(
            meeting=sitzung,
            number="1",
            title=f"Fahrradständer und Schulwege, nichtöffentlich {name}",
            visibility="internal",
            order=1,
        )
        ablage.aufbauen(organisation)

    for name in ("A", "B"):
        offen = f"Fahrradständer und Schulwege {name}"
        intern = f"TOP 1 Fahrradständer und Schulwege, nichtöffentlich {name}"
        ergebnis = _suchen(personen[name], text)
        assert _titel(ergebnis) == {offen}
        assert {t.quelle for g in ergebnis.gruppen for t in g.treffer} == {quelle}
        assert _titel(_suchen(personen[f"{name} vereidigt"], text)) == {offen, intern}
    # Fremde Mitgliedschaft am Index einer Organisation: Die Rechteprüfung je Art lässt nichts durch
    assert _titel(dienst.suchen(org, personen["B vereidigt"], text)) == set()


def test_nur_lokale_einbettung(settings: Any) -> None:
    settings.WORK_SUCHE_EINBETTUNG = f"{__name__}.fremde_einbettung"
    bedeutung.einbettung.cache_clear()
    assert bedeutung.einbettung() is None
    assert bedeutung.abfragevektor("Rad") == (None, "", 0.0)


# --- Seite ----------------------------------------------------------------------------------------------------


def _client(membership: Any) -> Client:
    client = Client()
    client.force_login(membership.user)
    return client


def test_seite_in_beiden_erscheinungsbildern(org: Any, make_member: Any) -> None:
    person = make_member(org, ["tasks.view"])
    Task.objects.create(organization=org, title="Spielplatz am Hafen", created_by=person, visibility="organization")
    ablage.aufbauen(org)
    adresse = reverse("work:suche", kwargs={"org_slug": org.slug})

    antwort = _client(person).get(adresse, {"q": "Spielplatz"})
    assert antwort.status_code == 200
    html = antwort.content.decode()
    assert "Aufgaben" in html and "Spielplatz" in html and "am Hafen" in html
    assert 'id="suchergebnis"' in html
    assert f'<form action="{adresse}" method="get" role="search"' in html

    teil = _client(person).get(adresse, {"q": "Spielplatz"}, HTTP_HX_REQUEST="true")
    assert teil.status_code == 200
    assert "<html" not in teil.content.decode()
    assert "am Hafen" in teil.content.decode()


def test_seite_ohne_schalter_fuehrt_zur_recherche(org: Any, make_member: Any, settings: Any) -> None:
    settings.WORK_SUCHE = "aus"
    person = make_member(org, ["ris.view"])
    antwort = _client(person).get(reverse("work:suche", kwargs={"org_slug": org.slug}), {"q": "Haushalt"})
    assert antwort.status_code == 302
    assert antwort["Location"].startswith(reverse("work:ris_search", kwargs={"org_slug": org.slug}))


def test_seite_baut_index_beim_ersten_aufruf(org: Any, make_member: Any) -> None:
    person = make_member(org, ["tasks.view"])
    Task.objects.create(organization=org, title="Spielplatz am Hafen", created_by=person, visibility="organization")
    SuchEintrag.objects.filter(organization=org).delete()
    antwort = _client(person).get(reverse("work:suche", kwargs={"org_slug": org.slug}), {"q": "Spielplatz"})
    assert antwort.status_code == 200
    # Testbetrieb: Aufträge laufen sofort; der Index ist danach aufgebaut
    assert ablage.aufgebaut(org)


def test_rahmen_oeffnet_die_neue_suche(org: Any, make_member: Any, settings: Any) -> None:
    from apps.work.rahmen import navigation

    person = make_member(org, [])
    assert navigation(org, person, "dashboard")["suche_url"] == reverse("work:suche", kwargs={"org_slug": org.slug})
    settings.WORK_SUCHE = "aus"
    assert navigation(org, person, "dashboard")["suche_url"] == reverse(
        "work:ris_search", kwargs={"org_slug": org.slug}
    )


def test_verwaltungsbefehl(org: Any, make_member: Any, capsys: Any) -> None:
    person = make_member(org, ["tasks.view"])
    Task.objects.create(organization=org, title="Spielplatz am Hafen", created_by=person, visibility="organization")
    call_command("work_suchindex", "aufbauen", "--organisation", org.slug)
    call_command("work_suchindex", "stand", "--organisation", org.slug)
    ausgabe = capsys.readouterr().out
    assert f"{org.slug}: 1 Einträge aufgebaut." in ausgabe
    assert "Spielplatz" not in ausgabe  # nie Inhalte
    call_command("work_suchindex", "leeren", "--organisation", org.slug)
    assert not SuchEintrag.objects.filter(organization=org).exists()


def test_schnappschuss_und_aenderungen_danach(org: Any, make_member: Any) -> None:
    from apps.work.suche.models import SuchSchnappschuss

    person = make_member(org, ["tasks.view"])
    alt = Task.objects.create(organization=org, title="Spielplatz alt", created_by=person, visibility="organization")
    ablage.aufbauen(org)
    teile = list(SuchSchnappschuss.objects.filter(organization=org))
    assert teile and b"Spielplatz" not in bytes(teile[0].daten_encrypted)

    neu = Task.objects.create(organization=org, title="Spielplatz neu", created_by=person, visibility="organization")
    ablage.aktualisieren(org, "aufgabe", [str(neu.pk)])
    kennung = str(alt.pk)
    alt.delete()
    ablage.aktualisieren(org, "aufgabe", [kennung])

    ablage.vergessen()  # kalter Prozess: Schnappschuss plus Änderungen danach
    assert {e.titel for e in ablage.bestand(org).eintraege.values()} == {"Spielplatz neu"}
    # Ein Grabstein bleibt, solange der Schnappschuss den Eintrag noch enthält
    assert ablage.grabsteine_aufraeumen(alter=timedelta(0)) == 0
    ablage.schnappschuss_schreiben(org)
    SuchEintrag.objects.filter(organization=org).update(geaendert=timezone.now() - timedelta(days=3))
    SuchSchnappschuss.objects.filter(organization=org).update(stand=timezone.now())
    assert ablage.grabsteine_aufraeumen() == 1


def test_lokale_einbettung_aus_der_vektorsuche(monkeypatch: pytest.MonkeyPatch, settings: Any) -> None:
    """Standard-Anschluss an den lokalen Dienst aus #1694: Abschnitte von dort, Suchanfrage mit kurzer Zeitgrenze,
    nach einem Fehler eine Pause statt Warten bei jeder Suche."""
    import sys
    import types

    aufrufe: list[dict[str, Any]] = []

    class Dienst:
        modell = "BAAI/bge-m3"

        def einbetten(self, texte: list[str], *, timeout: float | None = None) -> list[list[float]]:
            aufrufe.append({"texte": texte, "timeout": timeout})
            if texte == ["kaputt"]:
                raise OSError("Dienst weg")
            return [[1.0, 0.0] for _ in texte]

    einbettung_modul = types.ModuleType("insight_search.vektor.einbettung")
    einbettung_modul.lokaler_dienst = lambda: Dienst()  # type: ignore[attr-defined]
    abschnitte_modul = types.ModuleType("insight_search.vektor.abschnitte")
    abschnitte_modul.zerlege = lambda text: [types.SimpleNamespace(anfang=0, ende=len(text), text=text)]  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "insight_search.vektor.einbettung", einbettung_modul)
    monkeypatch.setitem(sys.modules, "insight_search.vektor.abschnitte", abschnitte_modul)
    monkeypatch.setattr(bedeutung, "_pause_bis", 0.0)
    settings.WORK_SUCHE_EINBETTUNG = "apps.work.suche.bedeutung.lokale_einbettung"
    bedeutung.einbettung.cache_clear()

    vektoren, modell = bedeutung.vektoren("Radwege an Schulen", "Antrag")
    assert modell == "BAAI/bge-m3" and len(vektoren) == 1
    assert aufrufe[-1] == {"texte": ["Antrag\nRadwege an Schulen"], "timeout": None}
    assert bedeutung.abfragevektor("Radweg")[0] == [1.0, 0.0]
    assert aufrufe[-1]["timeout"] == bedeutung.ANFRAGE_TIMEOUT
    assert bedeutung.abfragevektor("kaputt")[0] is None
    zahl = len(aufrufe)
    assert bedeutung.abfragevektor("Radweg")[0] is None  # Pause: kein erneuter Aufruf
    assert len(aufrufe) == zahl
    settings.WORK_SUCHE_EINBETTUNG = "aus"
    bedeutung.einbettung.cache_clear()
    assert bedeutung.einbettung() is None


def test_ende_zu_ende_kommentare_nie_im_index() -> None:
    from types import SimpleNamespace

    from apps.work.suche.arten import NACH_ART

    kommentar = SimpleNamespace(activity_type="comment", e2e_inhalt={"inhalt": "…"}, content="Klartext", task_id="1")
    assert NACH_ART["aufgabe_kommentar"].inhalt(kommentar) is None
    # Notizen, Diskussionsbeiträge und Kommentare an Dokumenten und Vorlagen mit Ende-zu-Ende-Chiffrat
    notiz = SimpleNamespace(ist_verschluesselt=True, migrated_to_paper_comment_id=None, content="Klartext")
    assert NACH_ART["top_notiz"].inhalt(notiz) is None
    assert NACH_ART["vorlagen_kommentar"].inhalt(SimpleNamespace(ist_verschluesselt=True, content="Klartext")) is None
    an_dokument = SimpleNamespace(ist_verschluesselt=True, motion=SimpleNamespace(status="draft"), content="Klartext")
    assert NACH_ART["dokument_kommentar"].inhalt(an_dokument) is None


def test_melden_fuer_nach_queryset_update(org: Any, make_member: Any, settings: Any) -> None:
    """``QuerySet.update`` (etwa das Umhängen an neu veröffentlichte RIS-Objekte) meldet sich über ``melden_fuer``."""
    from apps.work.suche.models import SuchStand

    person = make_member(org, ["tasks.view"])
    aufgabe = Task.objects.create(organization=org, title="Alt", created_by=person, visibility="organization")
    Event.objects.filter(type="work.content.changed").delete()
    Task.objects.filter(pk=aufgabe.pk).update(status="done")  # verschlüsselte Felder nur über save()
    assert ereignisse.melden_fuer(Task, [aufgabe.pk]) == 1
    assert Event.objects.filter(type="work.content.changed", payload__object=str(aufgabe.pk)).count() == 1
    assert ereignisse.melden_fuer(SuchStand, [1]) == 0  # keine Quelle der Suche
    settings.WORK_SUCHE = "aus"
    assert ereignisse.melden_fuer(Task, [aufgabe.pk]) == 0
