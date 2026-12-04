# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Laufende Fraktionssitzung und nichtöffentliche Unterlagen als Befehle (Issue #1590).

Jeder Befehl läuft auf beiden Wegen durch dieselbe Fachfunktion (``apps/work/befehle/laufende_sitzung.py`` und
``nichtoeffentliche_unterlagen.py``):

- **Oberfläche:** die Aktionen der Sitzungsansicht (``work:faction_session_action``) und die Seiten zum Einlesen und
  Übernehmen einer nichtöffentlichen Unterlage (``work:faction_internal_import`` und ``…_confirm``).
- **Schnittstelle:** ``POST /api/mandari/v1/work/<organisation>/befehle/<befehl>/v1`` mit der Browser-Sitzung (Dateien
  als ``multipart/form-data``) oder einem Access-Token im Namen einer Person.

Dazu die Ablehnungen (fehlendes Recht, fremde Organisation, ungültiger Inhalt) und die Rechte der Schriftführung, die
auch die bestehenden Befehle für Anlagen, Vorlagen, Dokumente und Gäste in der laufenden Sitzung nutzt.
"""

from __future__ import annotations

import hashlib
import io
import json
import uuid
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from datetime import timedelta
from typing import Any

import pytest
from django.core.cache import cache
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import Client, override_settings
from django.urls import reverse
from django.utils import timezone

from apps.accounts.oidc import catalog
from apps.accounts.tests import oidc_hilfen as h
from apps.accounts.tests.test_login_2fa import enable_2fa
from apps.common.feldverschluesselung import pks_wo
from apps.work import befehle
from apps.work.befehle import fraktionssitzungen as fs
from apps.work.befehle import laufende_sitzung as ls
from apps.work.befehle import nichtoeffentliche_unterlagen as nu
from apps.work.befehle import tagesordnung
from apps.work.faction import internal_documents, sitzung
from apps.work.faction.models import (
    FactionAgendaItem,
    FactionAgendaItemAttachment,
    FactionAttendance,
    FactionAuditLog,
    FactionMeeting,
)
from apps.work.motions.models import Motion
from apps.work.tasks.models import Task
from hub.commands import get_dispatcher

pytestmark = pytest.mark.django_db

TITEL_NOE = "Grundstuecksangelegenheit Musterweg"
UNTERLAGE = ["Tagesordnung der Sitzung des Rates", "Nichtöffentlicher Teil", f"N 1 {TITEL_NOE}"]


@pytest.fixture(autouse=True)
def _cache_und_medien(settings: Any, tmp_path: Any) -> Iterator[None]:
    settings.MEDIA_ROOT = tmp_path
    cache.clear()
    yield
    cache.clear()


@dataclass
class Welt:
    org: Any
    vorsitz: Any
    mitglied: Any
    meeting: FactionMeeting
    item: FactionAgendaItem
    zweiter: FactionAgendaItem
    extra: dict[str, Any] = field(default_factory=dict)

    def neu(self) -> FactionMeeting:
        return FactionMeeting.objects.get(pk=self.meeting.pk)

    def schriftfuehrung(self) -> None:
        FactionMeeting.objects.filter(pk=self.meeting.pk).update(minute_taker=self.mitglied)
        self.meeting.refresh_from_db()


@pytest.fixture
def welt(org: Any, make_member: Any) -> Welt:
    """Organisation im neuen Erscheinungsbild: vereidigter Vorsitz (alle Rechte), ein Mitglied, laufende Sitzung."""
    org.work_new_design = True
    org.save(update_fields=["work_new_design"])
    vorsitz = make_member(org, is_admin=True, email="vorsitz@example.org")
    vorsitz.is_sworn_in = True
    vorsitz.save(update_fields=["is_sworn_in"])
    mitglied = make_member(org, ["faction.view_public"], email="mitglied@example.org")
    meeting = FactionMeeting.objects.create(
        organization=org,
        title="Fraktionssitzung",
        start=timezone.now() - timedelta(minutes=10),
        started_at=timezone.now() - timedelta(minutes=10),
        status="ongoing",
        created_by=vorsitz,
    )
    item = FactionAgendaItem.objects.create(meeting=meeting, number="1", title="Haushalt", order=1)
    zweiter = FactionAgendaItem.objects.create(meeting=meeting, number="2", title="Radverkehr", order=2)
    for person in (vorsitz, mitglied):
        FactionAttendance.objects.create(meeting=meeting, membership=person, status="invited")
    return Welt(org=org, vorsitz=vorsitz, mitglied=mitglied, meeting=meeting, item=item, zweiter=zweiter)


def _client(user: Any) -> Client:
    client = Client()
    client.force_login(user)
    return client


def _api(client: Client, org: Any, befehl: str, inhalt: dict[str, Any], datei: bytes | None = None, **kopf: str) -> Any:
    """Befehl über die Schnittstelle; mit ``datei`` als ``multipart/form-data`` (Teil body, Teil attachment)."""
    url = f"/api/mandari/v1/work/{org.slug}/befehle/{befehl}/v1"
    headers = {"Idempotency-Key": str(uuid.uuid4()), **kopf}
    if datei is not None:
        teile = {"body": json.dumps(inhalt), "attachment": SimpleUploadedFile("unterlage.pdf", datei)}
        return client.post(url, data=teile, headers=headers)
    return client.post(url, data=json.dumps(inhalt), content_type="application/json", headers=headers)


def _pdf(zeilen: list[str] | None = None) -> bytes:
    from reportlab.lib.pagesizes import A4
    from reportlab.pdfgen import canvas

    puffer = io.BytesIO()
    leinwand = canvas.Canvas(puffer, pagesize=A4)
    for nummer, zeile in enumerate(zeilen or UNTERLAGE):
        leinwand.drawString(72, 780 - 24 * nummer, zeile)
    leinwand.showPage()
    leinwand.save()
    return puffer.getvalue()


def _angabe(daten: bytes, name: str = "unterlage.pdf") -> dict[str, Any]:
    return {"name": name, "size": len(daten), "sha256": hashlib.sha256(daten).hexdigest()}


def _am_top(w: Welt, item: FactionAgendaItem | None = None) -> dict[str, Any]:
    return {"item": str((item or w.item).pk), "meeting": str(w.meeting.pk)}


def _m(w: Welt) -> dict[str, Any]:
    return {"meeting": str(w.meeting.pk)}


# =============================================================================
# Fälle: je Befehl Vorbereitung, Inhalt, Aktion der Oberfläche und Wirkung
# =============================================================================


@dataclass(frozen=True)
class Fall:
    befehl: str
    #: Vorbereitung; liefert den Inhalt des Befehls (eine Datei legt sie in ``extra["datei"]`` ab)
    inhalt: Callable[[Welt], dict[str, Any]]
    #: Aktion der Oberfläche: (Ort, Formular); Ort ``sitzung``, ``einlesen`` oder ``uebernehmen``
    oberflaeche: Callable[[Welt, dict[str, Any]], tuple[str, dict[str, Any]]]
    #: Wirkung nach dem Befehl
    wirkung: Callable[[Welt, dict[str, Any]], bool]


def _sitzung(action: str, **felder: Any) -> Callable[[Welt, dict[str, Any]], tuple[str, dict[str, Any]]]:
    """Aktion der Sitzungsansicht; Werte in ``{…}`` kommen aus dem Inhalt des Befehls."""

    def formular(w: Welt, inhalt: dict[str, Any]) -> tuple[str, dict[str, Any]]:
        werte = {k: inhalt[v[1:-1]] if isinstance(v, str) and v.startswith("{") else v for k, v in felder.items()}
        return "sitzung", {"action": action, **werte}

    return formular


def _mit_aufgabe(w: Welt) -> dict[str, Any]:
    (task,) = sitzung.aufgaben_anlegen(w.item, w.vorsitz, titel="Rückfrage stellen", faellig=None, empfaenger=[])
    w.extra["task"] = task
    return {**_am_top(w), "task": str(task.pk)}


def _teilnahme(w: Welt) -> FactionAttendance:
    return FactionAttendance.objects.get(meeting=w.meeting, membership=w.mitglied)


def _mit_datei(w: Welt) -> dict[str, Any]:
    w.extra["datei"] = _pdf()
    return {**_m(w), "file": _angabe(w.extra["datei"])}


def _mit_unterlage(w: Welt) -> dict[str, Any]:
    datei = SimpleUploadedFile("unterlage.pdf", _pdf(), content_type="application/pdf")
    ergebnis = internal_documents.import_document(w.meeting, w.vorsitz, datei)
    w.extra["unterlage"] = ergebnis.motion
    return {**_m(w), "document": str(ergebnis.motion.pk), "items": [{"number": "N 1", "title": TITEL_NOE}]}


FAELLE: list[Fall] = [
    Fall(
        ls.NOTIZEN,
        lambda w: {**_am_top(w), "html": "<p>Rückfrage an die Verwaltung</p>", "base": sitzung.fingerabdruck("")},
        _sitzung("notizen", item_id="{item}", html="{html}", stand="{base}"),
        lambda w, i: "Rückfrage" in sitzung.notizen(FactionAgendaItem.objects.get(pk=w.item.pk)),
    ),
    Fall(
        ls.AUFGABEN,
        lambda w: {**_am_top(w), "title": "Stellungnahme", "persons": [str(w.mitglied.pk)], "due_date": "2027-01-15"},
        lambda w, i: (
            "sitzung",
            {
                "action": "aufgaben",
                "item_id": i["item"],
                "titel": "Stellungnahme",
                "personen": i["persons"],
                "faellig": "2027-01-15",
            },
        ),
        lambda w, i: Task.objects.filter(
            related_faction_agenda_item=w.item,
            assigned_to=w.mitglied,
            pk__in=pks_wo(
                Task.objects.filter(related_faction_agenda_item=w.item, assigned_to=w.mitglied),
                "title",
                lambda w: w == "Stellungnahme",
            ),
        ).exists(),
    ),
    Fall(
        ls.AUFGABE_UMSCHALTEN,
        _mit_aufgabe,
        _sitzung("aufgabe_erledigt", item_id="{item}", task_id="{task}"),
        lambda w, i: Task.objects.get(pk=i["task"]).is_completed,
    ),
    Fall(
        ls.ANWESENHEIT,
        lambda w: {**_m(w), "attendance": str(_teilnahme(w).pk), "status": "present", "participation_type": "online"},
        _sitzung("anwesenheit", attendance_id="{attendance}", status="present", participation_type="online"),
        lambda w, i: (_teilnahme(w).status, _teilnahme(w).participation_type) == ("present", "online"),
    ),
    Fall(
        ls.ROLLEN,
        lambda w: {**_m(w), "chair": str(w.vorsitz.pk), "minute_taker": str(w.mitglied.pk)},
        _sitzung("rollen", leitung="{chair}", schriftfuehrung="{minute_taker}"),
        lambda w, i: (w.neu().chaired_by_id, w.neu().minute_taker_id) == (w.vorsitz.pk, w.mitglied.pk),
    ),
    Fall(
        ls.TOP_ERGAENZEN,
        lambda w: {**_m(w), "title": "Dringlichkeitsantrag", "visibility": "public"},
        _sitzung("top_neu", title="Dringlichkeitsantrag", visibility="public"),
        lambda w, i: FactionAgendaItem.objects.filter(
            pk__in=pks_wo(
                FactionAgendaItem.objects.filter(meeting=w.meeting), "title", lambda w: w == ("Dringlichkeitsantrag")
            )
        ).exists(),
    ),
    Fall(
        ls.TOP_VERSCHIEBEN,
        lambda w: {**_m(w), "item": str(w.zweiter.pk), "direction": "up"},
        _sitzung("top_verschieben", item_id="{item}", richtung="up"),
        lambda w, i: FactionAgendaItem.objects.get(pk=w.zweiter.pk).number == "1",
    ),
    Fall(
        nu.EINLESEN,
        _mit_datei,
        lambda w, i: ("einlesen", {"datei": SimpleUploadedFile("unterlage.pdf", w.extra["datei"], "application/pdf")}),
        lambda w, i: any(m.is_sworn_in_only() for m in Motion.objects.filter(organization=w.org)),
    ),
    Fall(
        nu.UEBERNEHMEN,
        _mit_unterlage,
        lambda w, i: ("uebernehmen", {"nr": ["N 1"], "titel": [TITEL_NOE], "auswahl": ["0"]}),
        lambda w, i: FactionAgendaItem.objects.filter(
            pk__in=pks_wo(
                FactionAgendaItem.objects.filter(
                    meeting=w.meeting, visibility="internal", related_motions=w.extra["unterlage"]
                ),
                "title",
                lambda w: w == (TITEL_NOE),
            )
        ).exists(),
    ),
]
_IDS = [fall.befehl for fall in FAELLE]


def _oberflaeche(w: Welt, fall: Fall, inhalt: dict[str, Any]) -> Any:
    ort, formular = fall.oberflaeche(w, inhalt)
    kwargs = {"org_slug": w.org.slug, "meeting_id": w.meeting.pk}
    if ort == "einlesen":
        url = reverse("work:faction_internal_import", kwargs=kwargs)
    elif ort == "uebernehmen":
        url = reverse("work:faction_internal_import_confirm", kwargs={**kwargs, "motion_id": w.extra["unterlage"].pk})
    else:
        url = reverse("work:faction_session_action", kwargs=kwargs)
    return _client(w.vorsitz.user).post(url, formular, HTTP_HX_REQUEST="true")


def _stand(w: Welt) -> tuple[Any, ...]:
    """Grober Stand: Notizen, TOPs, Aufgaben, Teilnahmen, Rollen, Unterlagen, Anlagen."""
    return (
        sorted((sitzung.notizen(i), i.title, i.number) for i in FactionAgendaItem.objects.filter(meeting=w.meeting)),
        sorted(Task.objects.filter(organization=w.org).values_list("title", "is_completed")),
        sorted(FactionAttendance.objects.filter(meeting=w.meeting).values_list("status", "participation_type")),
        FactionMeeting.objects.filter(pk=w.meeting.pk).values_list("chaired_by", "minute_taker").first(),
        Motion.objects.filter(organization=w.org).count(),
        FactionAgendaItemAttachment.objects.filter(agenda_item__meeting=w.meeting).count(),
    )


def test_jeder_befehl_hat_einen_fall() -> None:
    module = {ls.__name__, nu.__name__}
    namen = {
        name
        for (name, _version), handler in get_dispatcher().handlers.items()
        if getattr(handler, "__wrapped__", handler).__module__ in module
    }
    assert namen == set(_IDS)


@pytest.mark.parametrize("fall", FAELLE, ids=_IDS)
@override_settings(MISTRAL_API_KEY="nie-verwenden")
def test_oberflaeche(welt: Welt, fall: Fall) -> None:
    inhalt = fall.inhalt(welt)
    response = _oberflaeche(welt, fall, inhalt)

    assert response.status_code in (200, 302), response.content
    assert fall.wirkung(welt, inhalt)


@pytest.mark.parametrize("fall", FAELLE, ids=_IDS)
@override_settings(MISTRAL_API_KEY="nie-verwenden")
def test_schnittstelle(welt: Welt, fall: Fall) -> None:
    inhalt = fall.inhalt(welt)
    response = _api(_client(welt.vorsitz.user), welt.org, fall.befehl, inhalt, welt.extra.get("datei"))

    assert response.status_code == 201, response.content
    assert response.json()["command"] == fall.befehl
    assert fall.wirkung(welt, inhalt)


@pytest.mark.parametrize("fall", FAELLE, ids=_IDS)
def test_ohne_recht(welt: Welt, fall: Fall) -> None:
    """Ein Mitglied, das nur den öffentlichen Teil sehen darf, ändert nichts (403)."""
    inhalt = fall.inhalt(welt)
    stand = _stand(welt)
    response = _api(_client(welt.mitglied.user), welt.org, fall.befehl, inhalt, welt.extra.get("datei"))

    assert response.status_code == 403, response.content
    assert _stand(welt) == stand


@pytest.mark.parametrize("name", _IDS)
def test_handler_ist_die_fachfunktion_und_freigegeben(name: str) -> None:
    handler = get_dispatcher().handlers[(name, 1)]
    assert handler.__wrapped__.__module__.startswith("apps.work.befehle.")  # type: ignore[attr-defined]
    assert get_dispatcher().exposure(name, 1) == befehle.FREIGABE


# =============================================================================
# Ablehnungen
# =============================================================================


def test_notizen_mit_zustand_des_editors(welt: Welt) -> None:
    """Das Live-Mitschreiben speichert über denselben Befehl, mit dem Zustand des gemeinsamen Editors (Issue #1590)."""
    import base64

    from apps.work.faction.models import FactionNotesState

    client = _client(welt.vorsitz.user)
    zustand = b"yjs-zustand-" + bytes(range(32))

    response = _api(
        client,
        welt.org,
        ls.NOTIZEN,
        {**_am_top(welt), "html": "<p>Live</p>", "state": base64.b64encode(zustand).decode()},
    )

    assert response.status_code == 201, response.content
    item = FactionAgendaItem.objects.get(pk=welt.item.pk)
    assert sitzung.notizen(item) == "<p>Live</p>"
    gespeichert = FactionNotesState.objects.get(item=item)
    gespeichert.item = item
    assert gespeichert.get_state() == zustand
    assert gespeichert.stand == response.json()["data"]["stand"] == sitzung.fingerabdruck("<p>Live</p>")


class TestAblehnungen:
    def test_andere_organisation(self, welt: Welt, make_member: Any) -> None:
        from apps.common.tests.factories import OrganizationFactory

        fremd = OrganizationFactory(name="Fraktion Fremd", slug="fraktion-fremd")  # type: ignore[no-untyped-call]
        admin_fremd = make_member(fremd, is_admin=True, email="fremd@example.org")
        client = _client(admin_fremd.user)
        inhalt = {**_am_top(welt), "html": "<p>Fremd</p>"}

        # Unter dem Kurznamen der Organisation: keine Mitgliedschaft
        response = _api(client, welt.org, ls.NOTIZEN, inhalt)
        assert response.status_code == 403
        assert response.json()["detail"] == befehle.KEIN_ZUGANG
        # Unter dem eigenen Kurznamen gibt es Sitzung und TOP der anderen Organisation nicht
        assert _api(client, fremd, ls.NOTIZEN, inhalt).status_code == 404
        assert _api(client, fremd, ls.ROLLEN, {**_m(welt), "chair": str(admin_fremd.pk)}).status_code == 404
        assert sitzung.notizen(FactionAgendaItem.objects.get(pk=welt.item.pk)) == ""
        assert welt.neu().chaired_by_id is None

    def test_ungueltiger_inhalt(self, welt: Welt) -> None:
        client = _client(welt.vorsitz.user)

        richtung = _api(client, welt.org, ls.TOP_VERSCHIEBEN, {**_m(welt), "item": str(welt.item.pk), "direction": "x"})
        stand = _api(client, welt.org, ls.NOTIZEN, {**_am_top(welt), "html": "<p>A</p>", "base": "kein-stand"})
        leer = _api(client, welt.org, ls.AUFGABEN, {**_am_top(welt), "title": "   "})
        gruppe = _api(client, welt.org, ls.AUFGABEN, {**_am_top(welt), "title": "X", "groups": ["vorstand"]})

        assert richtung.status_code == stand.status_code == leer.status_code == gruppe.status_code == 422
        assert richtung.json()["errors"][0]["pointer"] == "/direction"
        # Fachliche Regel mit ganzem Satz, den die Oberfläche unverändert zeigt
        assert leer.json()["detail"] == ls.AUFGABE_FEHLT
        assert leer.json()["type"].endswith("/unzulaessig")
        assert not Task.objects.filter(organization=welt.org).exists()

    def test_zustand_des_editors_muss_lesbar_sein(self, welt: Welt) -> None:
        client = _client(welt.vorsitz.user)

        response = _api(client, welt.org, ls.NOTIZEN, {**_am_top(welt), "html": "<p>A</p>", "state": "kein base64!"})

        assert response.status_code == 422
        assert response.json()["detail"] == ls.ZUSTAND_UNGUELTIG
        assert response.json()["errors"][0]["pointer"] == "/state"
        assert sitzung.notizen(FactionAgendaItem.objects.get(pk=welt.item.pk)) == ""

    def test_nichtoeffentlicher_top_nur_fuer_vereidigte(self, welt: Welt, make_member: Any) -> None:
        intern = FactionAgendaItem.objects.create(
            meeting=welt.meeting, title="Personal", visibility="internal", order=5
        )
        verwalter = make_member(welt.org, ["faction.view_public", "faction.manage"], email="verwalter@example.org")

        response = _api(_client(verwalter.user), welt.org, ls.NOTIZEN, {**_am_top(welt, intern), "html": "<p>X</p>"})

        assert response.status_code == 403
        assert response.json()["detail"] == tagesordnung.GESPERRT
        assert sitzung.notizen(FactionAgendaItem.objects.get(pk=intern.pk)) == ""

    def test_tops_nur_waehrend_der_sitzung(self, welt: Welt) -> None:
        FactionMeeting.objects.filter(pk=welt.meeting.pk).update(status="completed")
        client = _client(welt.vorsitz.user)

        neu = _api(client, welt.org, ls.TOP_ERGAENZEN, {**_m(welt), "title": "Zu spät"})
        verschoben = _api(
            client, welt.org, ls.TOP_VERSCHIEBEN, {**_m(welt), "item": str(welt.zweiter.pk), "direction": "up"}
        )

        assert neu.status_code == verschoben.status_code == 409
        assert neu.json()["detail"] == ls.SITZUNG_LAEUFT_NICHT
        assert not FactionAgendaItem.objects.filter(
            pk__in=pks_wo(FactionAgendaItem.objects.filter(), "title", lambda w: w == ("Zu spät"))
        ).exists()
        assert FactionAgendaItem.objects.get(pk=welt.zweiter.pk).number == "2"

    def test_unterlage_ohne_datei_und_fremde_unterlage(self, welt: Welt) -> None:
        client = _client(welt.vorsitz.user)
        datei = _pdf()
        normal = Motion.objects.create(
            organization=welt.org, author=welt.vorsitz, title="Antrag", visibility="organization"
        )

        # Der Inhalt nennt eine Datei, die nicht mitkommt
        ohne = _api(client, welt.org, nu.EINLESEN, {**_m(welt), "file": _angabe(datei)})
        keine = _api(client, welt.org, nu.EINLESEN, _m(welt))
        fremd = _api(
            client, welt.org, nu.UEBERNEHMEN, {**_m(welt), "document": str(normal.pk), "items": [{"title": "X"}]}
        )

        assert ohne.status_code == keine.status_code == 422
        assert ohne.json()["errors"][0]["pointer"] == "/file"
        assert fremd.status_code == 404
        assert Motion.objects.filter(organization=welt.org).count() == 1
        assert not FactionAgendaItem.objects.filter(
            pk__in=pks_wo(FactionAgendaItem.objects.filter(meeting=welt.meeting), "title", lambda w: w == ("X"))
        ).exists()


# =============================================================================
# Fachliche Abläufe über die Schnittstelle
# =============================================================================


def test_notizen_melden_einen_konflikt_mit_dem_aktuellen_stand(welt: Welt) -> None:
    client = _client(welt.vorsitz.user)
    erste = _api(
        client, welt.org, ls.NOTIZEN, {**_am_top(welt), "html": "<p>Erste</p>", "base": sitzung.fingerabdruck("")}
    )
    zweite = _api(
        client, welt.org, ls.NOTIZEN, {**_am_top(welt), "html": "<p>Zweite</p>", "base": sitzung.fingerabdruck("")}
    )

    assert erste.status_code == 201
    stand = erste.json()["data"]["stand"]
    assert zweite.status_code == 409
    assert zweite.json()["stand"] == stand
    assert sitzung.notizen(FactionAgendaItem.objects.get(pk=welt.item.pk)) == "<p>Erste</p>"


def test_gleicher_titel_erst_mit_bestaetigung(welt: Welt) -> None:
    client = _client(welt.vorsitz.user)
    inhalt = {**_m(welt), "title": "TOP 2 Radverkehr"}

    warnung = _api(client, welt.org, ls.TOP_ERGAENZEN, inhalt)
    bestaetigt = _api(client, welt.org, ls.TOP_ERGAENZEN, {**inhalt, "allow_duplicate": True})

    assert warnung.status_code == 409
    assert warnung.json()["type"].endswith(f"/{ls.TOP_DOPPELT}")
    assert "TOP 2" in warnung.json()["detail"] and "Radverkehr" not in warnung.json()["detail"]
    assert bestaetigt.status_code == 201, bestaetigt.content
    assert bestaetigt.json()["data"]["number"] == "3"


def test_aufgaben_fuer_eine_gruppe_und_ohne_auswahl(welt: Welt) -> None:
    client = _client(welt.vorsitz.user)

    alle = _api(client, welt.org, ls.AUFGABEN, {**_am_top(welt), "title": "Termin abstimmen", "groups": ["alle"]})
    selbst = _api(client, welt.org, ls.AUFGABEN, {**_am_top(welt), "title": "Selbst erledigen"})

    assert alle.status_code == selbst.status_code == 201
    assert len(alle.json()["data"]["tasks"]) == 2
    zustaendig = Task.objects.get(
        pk__in=pks_wo(Task.objects.filter(), "title", lambda w: w == "Selbst erledigen")
    ).assigned_to_id
    assert zustaendig == welt.vorsitz.pk


def test_vorlage_ausserhalb_der_kommunen_nennt_keine_vorlage(welt: Welt) -> None:
    inhalt = {"item": str(welt.item.pk), "paper": str(uuid.uuid4())}

    response = _api(_client(welt.vorsitz.user), welt.org, tagesordnung.VORLAGE_VERKNUEPFEN, inhalt)

    assert response.status_code == 201
    assert "paper" not in response.json().get("data", {})
    url = reverse("work:faction_session_action", kwargs={"org_slug": welt.org.slug, "meeting_id": welt.meeting.pk})
    seite = _client(welt.vorsitz.user).post(
        url, {"action": "vorlage", "item_id": str(welt.item.pk), "paper_id": inhalt["paper"]}
    )
    assert seite.status_code == 404


def test_zustand_des_editors_nicht_von_anwendungen(welt: Welt) -> None:
    """Den Zustand des gemeinsamen Editors speichert nur das Live-Mitschreiben, nie eine Anwendung (Issue #1590)."""
    import base64

    app = h.anwendung(name="Fraktionsapp", scopes=["openid", catalog.WORK_SCHREIBEN])[0]
    with h.eingeschaltet():
        enable_2fa(welt.vorsitz.user)
        token = h.access_token(app, welt.vorsitz.user, scope=f"openid {catalog.WORK_SCHREIBEN}")
        inhalt = {**_am_top(welt), "html": "<p>App</p>"}
        mit_zustand = _api(
            Client(),
            welt.org,
            ls.NOTIZEN,
            {**inhalt, "state": base64.b64encode(b"zustand").decode()},
            Authorization=f"Bearer {token}",
        )
        ohne_zustand = _api(Client(), welt.org, ls.NOTIZEN, inhalt, Authorization=f"Bearer {token}")

    assert mit_zustand.status_code == 422
    assert mit_zustand.json()["detail"] == ls.ZUSTAND_NUR_LIVE
    assert ohne_zustand.status_code == 201, ohne_zustand.content
    assert sitzung.notizen(FactionAgendaItem.objects.get(pk=welt.item.pk)) == "<p>App</p>"


def test_rollen_mit_access_token_und_im_aenderungsprotokoll(welt: Welt) -> None:
    app = h.anwendung(name="Fraktionsapp", scopes=["openid", catalog.WORK_SCHREIBEN])[0]
    with h.eingeschaltet():
        enable_2fa(welt.vorsitz.user)
        token = h.access_token(app, welt.vorsitz.user, scope=f"openid {catalog.WORK_SCHREIBEN}")
        inhalt = {**_m(welt), "minute_taker": str(welt.mitglied.pk)}
        response = _api(Client(), welt.org, ls.ROLLEN, inhalt, Authorization=f"Bearer {token}")
        entfernt = _api(
            Client(), welt.org, ls.ROLLEN, {**_m(welt), "minute_taker": None}, Authorization=f"Bearer {token}"
        )

    assert response.status_code == entfernt.status_code == 201, response.content
    assert welt.neu().minute_taker_id is None
    eintrag = FactionAuditLog.objects.filter(organization=welt.org, object_id=welt.meeting.pk).latest("created_at")
    assert eintrag.membership_id == welt.vorsitz.pk


# =============================================================================
# Schriftführung in der laufenden Sitzung
# =============================================================================


def test_schriftfuehrung_protokolliert_haengt_an_und_traegt_gaeste_ein(welt: Welt, make_member: Any) -> None:
    """Die Schriftführung ohne weitere Rechte nutzt auch die Befehle der Tagesordnung und der Teilnahme."""
    # Dokumente verknüpft sie wie bisher nur, wenn sie Dokumente sehen darf
    welt.mitglied.roles.add(make_member(welt.org, ["motions.view"], email="rolle@example.org").roles.first())
    welt.schriftfuehrung()
    client = _client(welt.mitglied.user)
    datei = _pdf()
    antrag = Motion.objects.create(
        organization=welt.org, author=welt.mitglied, title="Antrag", visibility="organization"
    )
    url = reverse("work:faction_session_action", kwargs={"org_slug": welt.org.slug, "meeting_id": welt.meeting.pk})

    notizen = _api(client, welt.org, ls.NOTIZEN, {**_am_top(welt), "html": "<p>Mitgeschrieben</p>"})
    anlage = _api(
        client, welt.org, tagesordnung.ANHANG_HOCHLADEN, {"item": str(welt.item.pk), "file": _angabe(datei)}, datei
    )
    gast = _api(
        client, welt.org, fs.TEILNAHME_HINZUFUEGEN, {**_m(welt), "attendee_type": "guest", "guest_name": "Erika Gast"}
    )
    anwesend = _api(
        client, welt.org, ls.ANWESENHEIT, {**_m(welt), "attendance": str(_teilnahme(welt).pk), "status": "present"}
    )
    dokument = client.post(url, {"action": "dokument", "item_id": str(welt.item.pk), "motion_id": str(antrag.pk)})

    for antwort in (notizen, anlage, gast, anwesend):
        assert antwort.status_code == 201, antwort.content
    assert dokument.status_code == 200, dokument.content
    assert welt.item.related_motions.filter(pk=antrag.pk).exists()
    assert FactionAgendaItemAttachment.objects.filter(agenda_item=welt.item).exists()
    assert (
        FactionAttendance.objects.get(
            pk__in=pks_wo(
                FactionAttendance.objects.filter(meeting=welt.meeting), "guest_name", lambda w: w == ("Erika Gast")
            )
        ).status
        == "present"
    )


def test_schriftfuehrung_vergibt_keine_rollen_und_traegt_niemanden_nach(welt: Welt, make_member: Any) -> None:
    welt.schriftfuehrung()
    neu = make_member(welt.org, ["faction.view_public"], email="neu@example.org")
    client = _client(welt.mitglied.user)

    rollen = _api(client, welt.org, ls.ROLLEN, {**_m(welt), "chair": str(welt.mitglied.pk)})
    nachtragen = _api(client, welt.org, ls.ANWESENHEIT, {**_m(welt), "membership": str(neu.pk), "status": "present"})
    mitglied = _api(
        client, welt.org, fs.TEILNAHME_HINZUFUEGEN, {**_m(welt), "attendee_type": "member", "membership": str(neu.pk)}
    )

    assert rollen.status_code == nachtragen.status_code == mitglied.status_code == 403
    assert welt.neu().chaired_by_id is None
    assert not FactionAttendance.objects.filter(meeting=welt.meeting, membership=neu).exists()


def test_schriftfuehrung_haengt_nach_dem_ende_nichts_mehr_an(welt: Welt) -> None:
    welt.schriftfuehrung()
    FactionMeeting.objects.filter(pk=welt.meeting.pk).update(status="completed")
    datei = _pdf()

    response = _api(
        _client(welt.mitglied.user),
        welt.org,
        tagesordnung.ANHANG_HOCHLADEN,
        {"item": str(welt.item.pk), "file": _angabe(datei)},
        datei,
    )

    assert response.status_code == 403
    assert not FactionAgendaItemAttachment.objects.filter(agenda_item=welt.item).exists()
