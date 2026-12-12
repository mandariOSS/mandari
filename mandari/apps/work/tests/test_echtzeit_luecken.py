# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Lücken aus Stufe 3 der Echtzeit in Work (Issue #1821).

- Startseite: ``vorbereitung.<organisation>`` (Positionen zu TOPs aus dem RIS) und ``ris_sitzungen.<kommune>`` aus dem
  Abonnement ``work.echtzeit`` der Datendrehscheibe (nur öffentliche Ereignisse mit Kommune, ein Hinweis je Kommune und
  Lauf). Abonnieren nur mit ``dashboard.view`` und nur Kommunen der eigenen Organisation; keine Gäste.
- „Mit uns geteilt“: ``geteilt.<organisation>``, ``geteilt_partei.<partei>`` (nur bestätigte Partei) und
  ``ich.geteilt`` (persönliche Freigaben). Freigaben, Koalitionen und Änderungen geteilter Inhalte melden die
  Empfängerinnen; private und nichtöffentliche Dokumente nie. Gäste bekommen keine Themen.
- Verschieben: Wer ein Dokument nur über den bisherigen Ordner sah, erfährt es (private Dokumente nie Gäste oder andere
  Organisationen); die Mehrfachauswahl meldet gesammelt mit wenigen Abfragen dieselben Themen. Ein Datenbankfehler im
  Hinweis kostet nie die Aktion, auch beim einzelnen Speichern. Umgehängte Ordner melden die Freigaben der bisherigen
  und der neuen Vorfahren.
- Ein zweiter Faktor meldet die Mitgliederverwaltung (Spalte der Liste), seine Benutzung nicht.
- Die Seiten tragen ihre Themen.
"""

from __future__ import annotations

import json
import uuid
from collections.abc import Callable
from types import SimpleNamespace
from typing import Any, cast

import pytest
from django.db import connection, transaction
from django.db.models import Max
from django.test import Client
from django.test.utils import CaptureQueriesContext
from django.urls import reverse
from django.utils import timezone

from apps.accounts.models import TwoFactorDevice
from apps.common.echtzeit import hinweise, themen
from apps.common.tests import factories
from apps.events import registry
from apps.events.dispatch import deliver_batch, ensure_subscription, rewind
from apps.events.models import Event, ParkedEvent
from apps.events.publishing import publish
from apps.events.registry import Subscriber, get
from apps.tenants.models import Membership, Organization, PartyGroup
from apps.work import echtzeit, subscribers
from apps.work.meetings.models import AgendaItemPosition
from apps.work.motions.models import (
    DocumentFolder,
    FolderGuestShare,
    Koalition,
    KoalitionMitglied,
    Motion,
    OrganizationShare,
)
from insight_core.models import OParlAgendaItem, OParlBody, OParlMeeting, OParlSource

pytestmark = pytest.mark.django_db

Gemeldet = Callable[[Callable[[], Any]], set[str]]
fabrik = cast(Any, factories)
TEILEN = ["motions.view", "motions.view_drafts", "motions.create", "motions.edit", "motions.share"]


@pytest.fixture
def gemeldet(monkeypatch: pytest.MonkeyPatch, django_capture_on_commit_callbacks: Any) -> Gemeldet:
    """Gruppen, an die ``aktion`` nach dem Commit Hinweise schickt."""

    def erfassen(aktion: Callable[[], Any]) -> set[str]:
        gruppen: list[str] = []
        monkeypatch.setattr(hinweise, "senden", lambda eintraege, tab="": gruppen.extend(g for g, _ in eintraege))
        with django_capture_on_commit_callbacks(execute=True):
            aktion()
        return set(gruppen)

    return erfassen


@pytest.fixture
def leeres_register(monkeypatch: pytest.MonkeyPatch) -> dict[str, Subscriber]:
    """Eigenes Register: Was ein Test registriert, bleibt nicht für andere stehen."""
    eintraege: dict[str, Subscriber] = {}
    monkeypatch.setattr(registry, "_REGISTRY", eintraege)
    return eintraege


def _gruppe(thema: str) -> str:
    return f"echtzeit.{thema}"


def _ich(bereich: str, konto: Any) -> str:
    return f"echtzeit.ich.{bereich}.{konto.pk}"


def _gast(org: Organization, email: str) -> Membership:
    return Membership.objects.create(user=fabrik.UserFactory(email=email), organization=org, is_guest=True)


def _kommune(org: Organization | None, nummer: int = 1) -> OParlBody:
    quelle = OParlSource.objects.create(name=f"RIS {nummer}", url=f"https://ris{nummer}.example.org/system")
    kommune = OParlBody.objects.create(
        external_id=f"https://ris{nummer}.example.org/body/1", source=quelle, name=f"Stadt {nummer}"
    )
    if org is not None:
        org.bodies.add(kommune)
    return kommune


def _nichtoeffentlich(org: Organization) -> DocumentFolder:
    """Der Ordner „Nichtöffentliche Vorgänge“ der Organisation (höchstens einer je Organisation)."""
    ordner = DocumentFolder.objects.filter(organization=org, sworn_in_only=True).first()
    return ordner or DocumentFolder.objects.create(organization=org, name="Nichtöffentlich", sworn_in_only=True)


def _andere(name: str, **felder: Any) -> Organization:
    return cast(Organization, fabrik.OrganizationFactory(name=name, slug=name.lower(), **felder))


# ---- Startseite: Vorbereitungsstand und Sitzungen aus dem RIS -----------------------------------------------------


def test_startseite_abo_nur_mit_startseitenrecht_und_eigener_kommune(org: Organization, make_member: Any) -> None:
    kommune, fremde_kommune = _kommune(org, 1), _kommune(None, 2)
    alle = [
        echtzeit.vorbereitung(org.pk),
        echtzeit.ris_sitzungen(kommune.pk),
        echtzeit.ris_sitzungen(fremde_kommune.pk),
    ]
    leser = make_member(org, ["dashboard.view"], email="leser@example.org")
    ohne = make_member(org, ["motions.view"], email="ohne@example.org")
    gast = _gast(org, "gast@example.org")
    fremd = make_member(_andere("Andere"), ["dashboard.view"], email="fremd@example.org")

    assert themen.erlaubte(leser.user, alle) == set(alle[:2]), "nie die Kommune einer anderen Organisation"
    assert themen.erlaubte(ohne.user, alle) == set()
    assert themen.erlaubte(gast.user, alle) == set()
    assert themen.erlaubte(fremd.user, alle) == set()


def test_themen_der_kommunen_nennt_alle_kommunen_der_organisation(org: Organization) -> None:
    assert echtzeit.themen_der_kommunen(org) == ""
    erste, zweite = _kommune(org, 1), _kommune(None, 2)
    org.body = zweite
    org.save(update_fields=["body"])

    erwartet = sorted(echtzeit.ris_sitzungen(k.pk) for k in (erste, zweite))
    assert sorted(echtzeit.themen_der_kommunen(org).split()) == erwartet


def test_position_meldet_den_vorbereitungsstand(org: Organization, gemeldet: Gemeldet) -> None:
    kommune = _kommune(org)
    sitzung = OParlMeeting.objects.create(
        external_id="https://ris1.example.org/meeting/1", body=kommune, name="Rat", start=timezone.now()
    )
    top = OParlAgendaItem.objects.create(
        external_id="https://ris1.example.org/agenda/1", meeting=sitzung, number="1", name="TOP 1"
    )

    assert _gruppe(echtzeit.vorbereitung(org.pk)) in gemeldet(
        lambda: AgendaItemPosition.objects.create(organization=org, agenda_item=top)
    )


def _ereignis(typ: str, kommune: Any, art: str = "Meeting", sicht: str = "oeffentlich") -> Any:
    return SimpleNamespace(type=typ, aggregate_type=art, visibility=sicht, body_id=kommune)


def test_ris_hinweise_nur_oeffentlich_mit_kommune(gemeldet: Gemeldet) -> None:
    eins, zwei = uuid.uuid4(), uuid.uuid4()
    ereignisse = [
        _ereignis("ris.meeting.changed", eins),
        _ereignis("ris.agendaitem.changed", eins, art="AgendaItem"),
        _ereignis("ris.meeting.changed", zwei, sicht="nichtoeffentlich"),
        _ereignis("ris.meeting.changed", None),
        _ereignis("ris.object.depublished", zwei, art="Paper"),
    ]

    assert gemeldet(lambda: echtzeit.ris_hinweise(ereignisse)) == {_gruppe(echtzeit.ris_sitzungen(eins))}
    assert gemeldet(lambda: echtzeit.ris_hinweise([_ereignis("ris.object.depublished", zwei, art="AgendaItem")])) == {
        _gruppe(echtzeit.ris_sitzungen(zwei))
    }, "ein zurückgezogener TOP verschwindet von der Startseite"


def _nummerieren() -> None:
    """Folgenummern wie der Sequenzierer vergeben (in der Reihenfolge der Erfassung)."""
    hoechste = Event.objects.aggregate(hoechste=Max("seq"))["hoechste"] or 0
    for event in Event.objects.filter(seq__isnull=True).order_by("id"):
        hoechste += 1
        Event.objects.filter(pk=event.pk).update(seq=hoechste)


def test_doppelte_zustellung_meldet_dieselben_kommunen(
    org: Organization,
    leeres_register: dict[str, Subscriber],
    monkeypatch: pytest.MonkeyPatch,
    django_capture_on_commit_callbacks: Any,
) -> None:
    """Zustellung mindestens einmal: Nachspielen meldet dieselben Kommunen noch einmal und ändert sonst nichts."""
    kommune = _kommune(org)
    gesendet: list[set[str]] = []
    monkeypatch.setattr(hinweise, "senden", lambda eintraege, tab="": gesendet.append({g for g, _ in eintraege}))
    subscribers.register_echtzeit()
    spec = get(echtzeit.ABONNEMENT)
    ensure_subscription(spec)
    with transaction.atomic():
        for sichtbarkeit in ("oeffentlich", "oeffentlich", "nichtoeffentlich"):
            sitzung = uuid.uuid4()
            publish(
                "ris.meeting.changed",
                version=1,
                aggregate=("Meeting", sitzung),
                tenant=f"source:{kommune.source_id}",
                visibility=sichtbarkeit,
                payload={"meeting": str(sitzung), "changed": ["start"]},
                body_id=kommune.id,
            )
    _nummerieren()
    with django_capture_on_commit_callbacks(execute=True):
        assert deliver_batch(spec).delivered == 3

    erstes = Event.objects.order_by("seq").first()
    assert erstes is not None and erstes.seq is not None
    rewind(echtzeit.ABONNEMENT, erstes.seq)
    with django_capture_on_commit_callbacks(execute=True):
        assert deliver_batch(spec).delivered == 3

    kommunen = {_gruppe(echtzeit.ris_sitzungen(kommune.pk))}
    assert gesendet == [kommunen, kommunen], "je Lauf ein Hinweis, beim Nachspielen derselbe"
    assert not ParkedEvent.objects.exists()


# ---- „Mit uns geteilt“ ----------------------------------------------------------------------------------------------


@pytest.fixture
def parteien(org: Organization) -> tuple[PartyGroup, PartyGroup, PartyGroup]:
    """Die Organisation gehört (bestätigt) zum Landesverband von Partei X; Partei Y ist fremd."""
    partei = PartyGroup.objects.create(name="Partei X", slug="partei-x")
    land = PartyGroup.objects.create(name="Partei X NRW", slug="partei-x-nrw", parent=partei)
    fremd = PartyGroup.objects.create(name="Partei Y", slug="partei-y")
    org.party_group = land
    org.partei_bestaetigen(timezone.now())
    org.save()
    return partei, land, fremd


def test_mit_uns_geteilt_abo_nur_mit_leserecht(
    org: Organization, make_member: Any, parteien: tuple[PartyGroup, PartyGroup, PartyGroup]
) -> None:
    partei, land, fremde_partei = parteien
    alle = [
        echtzeit.geteilt(org.pk),
        echtzeit.geteilt_partei(partei.pk),
        echtzeit.geteilt_partei(land.pk),
        echtzeit.geteilt_partei(fremde_partei.pk),
    ]
    leser = make_member(org, ["motions.view"], email="leser@example.org")
    ohne = make_member(org, ["dashboard.view"], email="ohne@example.org")
    gast = _gast(org, "gast@example.org")
    fremd = make_member(_andere("Andere"), ["motions.view"], email="fremd@example.org")

    assert themen.erlaubte(leser.user, alle) == set(alle[:3])
    assert themen.erlaubte(ohne.user, alle) == set()
    assert themen.erlaubte(gast.user, alle) == set()
    assert themen.erlaubte(fremd.user, alle) == set()
    assert set(echtzeit.themen_mit_uns_geteilt(leser).split()) == {*alle[:3], "ich.geteilt"}
    assert echtzeit.themen_mit_uns_geteilt(gast) == "", "Gäste lesen keine Freigaben anderer Organisationen"

    org.partei_bestaetigung_beenden()
    org.save()
    assert themen.erlaubte(leser.user, alle) == {alle[0]}, "ohne Bestätigung keine Freigaben an die Partei"


def test_freigaben_melden_die_empfaengerinnen(
    org: Organization, make_member: Any, gemeldet: Gemeldet, parteien: tuple[PartyGroup, PartyGroup, PartyGroup]
) -> None:
    autor = make_member(org, TEILEN, email="autor@example.org")
    beta, gamma = _andere("Beta"), _andere("Gamma")
    person = make_member(beta, ["motions.view"], email="person@example.org")
    eigen = _gruppe(echtzeit.geteilt(org.pk))

    radweg, kita, schule, haushalt = (
        Motion.objects.create(organization=org, author=autor, title=titel, visibility="shared")
        for titel in ("Radweg", "Kita", "Schule", "Haushalt")
    )

    an_beta = gemeldet(lambda: OrganizationShare.objects.create(organization=org, motion=radweg, recipient=beta))
    assert an_beta == {eigen, _gruppe(echtzeit.geteilt(beta.pk))}
    an_person = gemeldet(
        lambda: OrganizationShare.objects.create(organization=org, motion=kita, recipient=beta, person=person)
    )
    assert an_person == {eigen, _ich(echtzeit.GETEILT, person.user)}, "eine persönliche Freigabe sieht nur die Person"
    partei = parteien[0]
    an_partei = gemeldet(lambda: OrganizationShare.objects.create(organization=org, motion=schule, partei=partei))
    assert an_partei == {eigen, _gruppe(echtzeit.geteilt_partei(partei.pk))}

    koalition = Koalition.objects.create(organization=org, name="Ampel")
    KoalitionMitglied.objects.create(koalition=koalition, organization=org, status=KoalitionMitglied.AKTIV)
    KoalitionMitglied.objects.create(koalition=koalition, organization=beta, status=KoalitionMitglied.AKTIV)
    eingeladen: list[KoalitionMitglied] = []
    gemeldet(lambda: eingeladen.append(KoalitionMitglied.objects.create(koalition=koalition, organization=gamma)))
    an_koalition = gemeldet(
        lambda: OrganizationShare.objects.create(organization=org, motion=haushalt, koalition=koalition)
    )
    assert an_koalition == {eigen, _gruppe(echtzeit.geteilt(beta.pk))}, "nur aktive Mitglieder der Koalition"

    def beitreten() -> None:
        eingeladen[0].status = KoalitionMitglied.AKTIV
        eingeladen[0].save(update_fields=["status"])

    assert gemeldet(beitreten) == {eigen, _gruppe(echtzeit.geteilt(beta.pk)), _gruppe(echtzeit.geteilt(gamma.pk))}


def test_geteilte_inhalte_melden_private_und_nichtoeffentliche_nicht(
    org: Organization, make_member: Any, gemeldet: Gemeldet
) -> None:
    autor = make_member(org, TEILEN, email="autor@example.org")
    beta = _andere("Beta")
    beta_gruppe = _gruppe(echtzeit.geteilt(beta.pk))
    ordner = DocumentFolder.objects.create(organization=org, name="Koalition", created_by=autor)
    unterordner = DocumentFolder.objects.create(organization=org, name="Haushalt", parent=ordner, created_by=autor)
    OrganizationShare.objects.create(organization=org, folder=ordner, recipient=beta)
    dokumente: dict[str, Motion] = {}

    def anlegen(name: str, sichtbarkeit: str, ziel: DocumentFolder) -> Callable[[], None]:
        def aktion() -> None:
            dokumente[name] = Motion.objects.create(
                organization=org, author=autor, title=name, visibility=sichtbarkeit, folder=ziel
            )

        return aktion

    assert beta_gruppe in gemeldet(anlegen("geteilt", "shared", unterordner)), "auch über den übergeordneten Ordner"
    assert beta_gruppe not in gemeldet(anlegen("privat", "private", unterordner))

    def sichtbarkeit(wert: str) -> Callable[[], None]:
        def aktion() -> None:
            dokumente["privat"].visibility = wert
            dokumente["privat"].save(update_fields=["visibility", "updated_at"])

        return aktion

    assert beta_gruppe in gemeldet(sichtbarkeit("organization")), "wird sichtbar"
    assert beta_gruppe in gemeldet(sichtbarkeit("private")), "verschwindet dort wieder"

    def umbenennen() -> None:
        unterordner.name = "Haushalt 2027"
        unterordner.save()

    assert beta_gruppe in gemeldet(umbenennen)

    # Freigaben aus „Nichtöffentliche Vorgänge“ verhindert schon das Modell; gemeldet wird nur die eigene Liste
    nichtoeffentlich = _nichtoeffentlich(org)
    with pytest.raises(ValueError):
        OrganizationShare.objects.create(organization=org, folder=nichtoeffentlich, recipient=beta)
    gruppen = gemeldet(anlegen("geheim", "organization", nichtoeffentlich))
    assert not {g for g in gruppen if g.startswith("echtzeit.geteilt")}, "Nichtöffentliches nie an andere"
    assert _gruppe(echtzeit.dokumente(org.pk)) in gruppen


# ---- Verschieben ----------------------------------------------------------------------------------------------------


def _befehl(membership: Membership, befehl: str, inhalt: dict[str, Any]) -> Any:
    client = Client()
    client.force_login(membership.user)
    return client.post(
        f"/api/mandari/v1/work/{membership.organization.slug}/befehle/{befehl}/v1",
        data=json.dumps(inhalt),
        content_type="application/json",
        headers={"Idempotency-Key": str(uuid.uuid4())},
    )


def test_verschieben_meldet_wer_nur_den_bisherigen_ordner_sah(
    org: Organization, make_member: Any, gemeldet: Gemeldet
) -> None:
    autor = make_member(org, TEILEN, email="autor@example.org")
    gast = _gast(org, "gast@example.org")
    beta = _andere("Beta")
    alt = DocumentFolder.objects.create(organization=org, name="Alt", created_by=autor)
    neu = DocumentFolder.objects.create(organization=org, name="Neu", created_by=autor)
    FolderGuestShare.objects.create(folder=alt, user=gast.user, level="view", created_by=autor.user)
    OrganizationShare.objects.create(organization=org, folder=alt, recipient=beta)
    dokumente = [
        Motion.objects.create(
            organization=org, author=autor, title=f"Antrag {nr}", visibility="organization", folder=alt
        )
        for nr in range(3)
    ]

    gruppen = gemeldet(
        lambda: _befehl(
            autor,
            "work.document.move_selection",
            {"documents": [str(d.pk) for d in dokumente], "folder": str(neu.pk)},
        )
    )

    assert set(Motion.objects.filter(folder=neu).values_list("pk", flat=True)) == {d.pk for d in dokumente}
    assert {_ich(echtzeit.DOKUMENTE, gast.user), _gruppe(echtzeit.geteilt(beta.pk))} <= gruppen

    nichtoeffentlich = _nichtoeffentlich(org)
    aus_noe = gemeldet(lambda: echtzeit.ordner_verlassen(org.pk, [(nichtoeffentlich.pk, "organization")]))
    assert aus_noe == {_gruppe(echtzeit.dokumente(org.pk))}, "aus „Nichtöffentliche Vorgänge“ nur die eigene Liste"
    gemischt = gemeldet(
        lambda: echtzeit.ordner_verlassen(org.pk, [(nichtoeffentlich.pk, "private"), (alt.pk, "organization")])
    )
    assert {
        _gruppe(echtzeit.dokumente(org.pk)),
        _ich(echtzeit.DOKUMENTE, gast.user),
        _gruppe(echtzeit.geteilt(beta.pk)),
    } <= gemischt, "gemischte Auswahl: die übrigen Ordner wie sonst"


def test_fehler_beim_hinweis_kostet_nie_das_verschieben(
    monkeypatch: pytest.MonkeyPatch, org: Organization, make_member: Any
) -> None:
    autor = make_member(org, TEILEN, email="autor@example.org")
    alt = DocumentFolder.objects.create(organization=org, name="Alt", created_by=autor)
    neu = DocumentFolder.objects.create(organization=org, name="Neu", created_by=autor)
    dokumente = [
        Motion.objects.create(
            organization=org, author=autor, title=f"Antrag {nr}", visibility="organization", folder=alt
        )
        for nr in range(2)
    ]

    def datenbank_kaputt(*args: Any) -> None:
        # Ein Datenbankfehler (in PostgreSQL bricht er die Transaktion ab, der Sicherungspunkt fängt ihn auf)
        with connection.cursor() as cursor:
            cursor.execute("SELECT * FROM echtzeit_gibt_es_nicht")

    monkeypatch.setattr(echtzeit, "_ordner_verlassen_melden", datenbank_kaputt)
    # Auch über das Speichern einzeln (``beobachten`` im ``post_save``): ebenfalls mit Sicherungspunkt
    monkeypatch.setattr(echtzeit, "_dokumentenlisten_melden", datenbank_kaputt)

    einzeln = _befehl(autor, "work.document.move", {"document": str(dokumente[0].pk), "folder": str(neu.pk)})
    auswahl = _befehl(
        autor, "work.document.move_selection", {"documents": [str(dokumente[1].pk)], "folder": str(neu.pk)}
    )

    assert einzeln.status_code in {200, 201}, einzeln.content
    assert auswahl.status_code in {200, 201}, auswahl.content
    assert set(Motion.objects.filter(folder=neu).values_list("pk", flat=True)) == {d.pk for d in dokumente}


def test_hinweis_beim_einzelnen_speichern_mit_sicherungspunkt(
    monkeypatch: pytest.MonkeyPatch, org: Organization, make_member: Any
) -> None:
    """Ein Datenbankfehler im Hinweis (``post_save``) lässt die umgebende Transaktion brauchbar."""
    autor = make_member(org, TEILEN, email="autor@example.org")
    motion = Motion.objects.create(organization=org, author=autor, title="Antrag", visibility="organization")
    aufrufe: list[Any] = []

    def datenbank_kaputt(motions: list[Any]) -> None:
        aufrufe.append(motions)
        with connection.cursor() as cursor:
            cursor.execute("SELECT * FROM echtzeit_gibt_es_nicht")

    monkeypatch.setattr(echtzeit, "_dokumentenlisten_melden", datenbank_kaputt)

    with transaction.atomic(), CaptureQueriesContext(connection) as abfragen:
        motion.title = "Antrag (neu)"
        motion.save()
        # Weiter in derselben Transaktion (in PostgreSQL ohne Sicherungspunkt: „current transaction is aborted“)
        danach = Motion.objects.filter(pk=motion.pk).exists()

    assert aufrufe, "der Hinweis wurde versucht"
    assert danach
    assert any(abfrage["sql"].upper().startswith("SAVEPOINT") for abfrage in abfragen.captured_queries)
    assert Motion.objects.get(pk=motion.pk).title == "Antrag (neu)"


def test_verschieben_privater_dokumente_meldet_gaesten_und_anderen_nichts(
    org: Organization, make_member: Any, gemeldet: Gemeldet
) -> None:
    autor = make_member(org, TEILEN, email="autor@example.org")
    gast = _gast(org, "gast@example.org")
    beta = _andere("Beta")
    alt = DocumentFolder.objects.create(organization=org, name="Alt", created_by=autor)
    neu = DocumentFolder.objects.create(organization=org, name="Neu", created_by=autor)
    FolderGuestShare.objects.create(folder=alt, user=gast.user, level="view", created_by=autor.user)
    OrganizationShare.objects.create(organization=org, folder=alt, recipient=beta)
    privat = [
        Motion.objects.create(organization=org, author=autor, title=f"Privat {nr}", visibility="private", folder=alt)
        for nr in range(2)
    ]
    fremde = {_ich(echtzeit.DOKUMENTE, gast.user), _gruppe(echtzeit.geteilt(beta.pk))}

    einzeln = gemeldet(
        lambda: _befehl(autor, "work.document.move", {"document": str(privat[0].pk), "folder": str(neu.pk)})
    )
    auswahl = gemeldet(
        lambda: _befehl(
            autor, "work.document.move_selection", {"documents": [str(privat[1].pk)], "folder": str(neu.pk)}
        )
    )

    assert set(Motion.objects.filter(folder=neu).values_list("pk", flat=True)) == {d.pk for d in privat}
    assert not fremde & einzeln, "einzeln: Gäste und andere Organisationen sahen das private Dokument nie"
    assert not fremde & auswahl, "Mehrfachauswahl ebenso"
    assert _ich(echtzeit.DOKUMENTE, autor.user) in einzeln, "die Autorin erfährt es"
    # Gemischt aus demselben Ordner: Das nicht private Dokument sahen sie
    gemischt = gemeldet(lambda: echtzeit.ordner_verlassen(org.pk, [(alt.pk, "private"), (alt.pk, "shared")]))
    assert fremde <= gemischt


def test_umgehaengter_ordner_meldet_die_bisherigen_und_neuen_vorfahren(
    org: Organization, make_member: Any, gemeldet: Gemeldet
) -> None:
    autor = make_member(org, TEILEN, email="autor@example.org")
    gast = _gast(org, "gast@example.org")
    beta, gamma = _andere("Beta"), _andere("Gamma")
    oben = DocumentFolder.objects.create(organization=org, name="Koalition", created_by=autor)
    anderswo = DocumentFolder.objects.create(organization=org, name="Anderswo", created_by=autor)
    unten = DocumentFolder.objects.create(organization=org, name="Haushalt", parent=oben, created_by=autor)
    FolderGuestShare.objects.create(folder=oben, user=gast.user, level="view", created_by=autor.user)
    OrganizationShare.objects.create(organization=org, folder=oben, recipient=beta)
    OrganizationShare.objects.create(organization=org, folder=anderswo, recipient=gamma)
    an_beta, an_gamma, an_gast = (
        _gruppe(echtzeit.geteilt(beta.pk)),
        _gruppe(echtzeit.geteilt(gamma.pk)),
        _ich(echtzeit.DOKUMENTE, gast.user),
    )

    def umhaengen(ziel: DocumentFolder | None) -> Callable[[], None]:
        def aktion() -> None:
            unten.parent = ziel
            unten.save()

        return aktion

    nach_oben = gemeldet(umhaengen(None))
    assert {an_beta, an_gast} <= nach_oben, "die Freigaben des bisherigen Vorfahren erfahren es"
    nach_anderswo = gemeldet(umhaengen(anderswo))
    assert an_gamma in nach_anderswo and an_beta not in nach_anderswo, "oben war die Wurzel"
    zurueck = gemeldet(umhaengen(oben))
    assert {an_beta, an_gamma, an_gast} <= zurueck, "bisherige und neue Vorfahren"

    def umbenennen() -> None:
        unten.name = "Haushalt 2027"
        unten.save(update_fields=["name"])

    umbenannt = gemeldet(umbenennen)
    assert an_beta in umbenannt and an_gamma not in umbenannt, "nicht umgehängt: nur die eigene Kette"


def test_geloeschter_unterordner_meldet_die_freigabe_des_oberen(
    org: Organization, make_member: Any, gemeldet: Gemeldet
) -> None:
    autor = make_member(org, TEILEN, email="autor@example.org")
    beta = _andere("Beta")
    oben = DocumentFolder.objects.create(organization=org, name="Oben", created_by=autor)
    unten = DocumentFolder.objects.create(organization=org, name="Unten", parent=oben, created_by=autor)
    OrganizationShare.objects.create(organization=org, folder=oben, recipient=beta)

    assert _gruppe(echtzeit.geteilt(beta.pk)) in gemeldet(unten.delete)


def test_gesammelt_meldet_dieselben_themen_mit_wenigen_abfragen(
    org: Organization, make_member: Any, gemeldet: Gemeldet, django_capture_on_commit_callbacks: Any
) -> None:
    autor = make_member(org, TEILEN, email="autor@example.org")
    gast = _gast(org, "gast@example.org")
    ordner = DocumentFolder.objects.create(organization=org, name="Ordner", created_by=autor)
    FolderGuestShare.objects.create(folder=ordner, user=gast.user, level="view", created_by=autor.user)
    OrganizationShare.objects.create(organization=org, folder=ordner, recipient=_andere("Beta"))
    dokumente = [
        Motion.objects.create(organization=org, author=autor, title=f"Antrag {nr}", visibility="shared", folder=ordner)
        for nr in range(8)
    ]

    def einzeln() -> None:
        for dokument in dokumente:
            echtzeit.dokumentenliste_melden(dokument)

    def gesammelt() -> None:
        with echtzeit.dokumente_gesammelt():
            einzeln()

    assert gemeldet(gesammelt) == gemeldet(einzeln)
    with CaptureQueriesContext(connection) as je_dokument, django_capture_on_commit_callbacks(execute=False):
        einzeln()
    with CaptureQueriesContext(connection) as zusammen, django_capture_on_commit_callbacks(execute=False):
        gesammelt()
    assert len(zusammen) <= 8 < len(je_dokument), (len(zusammen), len(je_dokument))


# ---- Zweiter Faktor --------------------------------------------------------------------------------------------------


def test_zweiter_faktor_meldet_die_mitgliederverwaltung(
    org: Organization, make_member: Any, gemeldet: Gemeldet
) -> None:
    mitglied = make_member(org, ["motions.view"], email="mitglied@example.org")
    gruppe = _gruppe(echtzeit.mitglieder(org.pk))
    geraet: list[TwoFactorDevice] = []

    assert gruppe in gemeldet(
        lambda: geraet.append(
            TwoFactorDevice.objects.create(
                user=mitglied.user,
                secret_encrypted=b"geheim",
                backup_codes_encrypted=b"[]",
                is_confirmed=True,
                is_active=True,
            )
        )
    )

    def benutzt() -> None:
        geraet[0].last_used_at = timezone.now()
        geraet[0].save(update_fields=["last_used_at"])

    assert gemeldet(benutzt) == set(), "Anmelden mit dem zweiten Faktor ändert die Liste nicht"
    assert gruppe in gemeldet(geraet[0].delete)


# ---- Seiten ---------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize("neues_design", [True, False])
def test_startseite_traegt_kommunen_und_vorbereitung(
    org: Organization, make_member: Any, client_for: Any, neues_design: bool
) -> None:
    Organization.objects.filter(pk=org.pk).update(work_new_design=neues_design)
    org.refresh_from_db()
    kommune = _kommune(org)
    mitglied = make_member(org, ["dashboard.view", "faction.view_public"], email="m@example.org")

    html = client_for(mitglied.user).get(reverse("work:dashboard", kwargs={"org_slug": org.slug})).content.decode()

    kommunen = echtzeit.ris_sitzungen(kommune.pk)
    if neues_design:
        kopf = f'data-echtzeit="fraktionssitzungen.{org.pk} vorbereitung.{org.pk} {kommunen}" data-echtzeit-seite="1"'
        assert html.count(kopf) == 2, "Kopf und nächste Sitzungen"
        assert f'id="start-neu-in-gremien" data-echtzeit="{kommunen}" data-echtzeit-seite="1"' in html
    else:
        assert f'ich.aufgaben ich.dokumente {kommunen}"' in html


@pytest.mark.parametrize("neues_design", [True, False])
def test_mit_uns_geteilt_traegt_ihre_themen(
    org: Organization, make_member: Any, client_for: Any, neues_design: bool
) -> None:
    Organization.objects.filter(pk=org.pk).update(work_new_design=neues_design)
    org.refresh_from_db()
    leser = make_member(org, ["motions.view"], email="leser@example.org")

    html = client_for(leser.user).get(reverse("work:organisationsfreigaben", kwargs={"org_slug": org.slug}))

    assert html.status_code == 200
    themen_ = f"{echtzeit.geteilt(org.pk)} ich.geteilt"
    assert f'id="mit-uns-geteilt" data-echtzeit="{themen_}" data-echtzeit-seite="1"' in html.content.decode()
