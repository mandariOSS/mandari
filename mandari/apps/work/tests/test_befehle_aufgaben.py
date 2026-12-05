# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Aufgaben als Befehle (Issue #1590): Board, Panel, Labels, Übernahme aus Protokoll und Datei.

Jeder Befehl aus ``apps/work/befehle/aufgaben.py`` läuft auf beiden Wegen: aus den Views des Aufgabenbereichs und über
``POST /api/mandari/v1/work/<organisation>/befehle/work.task….``. Geprüft werden Wirkung, Meldungen und Antworten der
Oberfläche wie bisher, das Prüfprotokoll mit dem Weg, Rechte, Mandantentrennung und ungültige Inhalte.
"""

from __future__ import annotations

import json
import uuid
from collections.abc import Iterator
from datetime import timedelta
from typing import Any

import pytest
from django.core.cache import cache
from django.core.files.uploadedfile import SimpleUploadedFile
from django.urls import reverse
from django.utils import timezone

from apps.common.api.idempotency import FORM_FIELD
from apps.common.feldverschluesselung import pks_wo
from apps.common.tests.factories import OrganizationFactory
from apps.work import befehle
from apps.work.befehle import aufgaben
from apps.work.tasks.models import Task, TaskActivity, TaskAttachment, TaskChecklistItem, TaskLabel, TaskShare

from .befehlshilfen import angemeldet, api, ist_freigegebene_fachfunktion, meldungen, mit_token, protokoll

pytestmark = pytest.mark.django_db

RECHTE = ["tasks.view", "tasks.create", "tasks.edit"]
PDF = b"%PDF-1.4\n1 0 obj\n<<>>\nendobj\ntrailer\n<<>>\n%%EOF\n"


@pytest.fixture(autouse=True)
def _cache() -> Iterator[None]:
    cache.clear()
    yield
    cache.clear()


@pytest.fixture
def mitglied(org: Any, make_member: Any) -> Any:
    return make_member(org, RECHTE, email="mitglied@example.org")


@pytest.fixture
def leitung(org: Any, make_member: Any) -> Any:
    return make_member(org, [*RECHTE, "tasks.manage"], email="leitung@example.org")


@pytest.fixture
def aufgabe(org: Any, mitglied: Any) -> Task:
    return Task.objects.create(
        organization=org,
        title="Haushaltsrede",
        created_by=mitglied,
        assigned_to=mitglied,
        visibility="organization",
        status="todo",
    )


def _panel(user: Any, org: Any, task: Task, **daten: Any) -> Any:
    url = reverse("work:task_panel_action", kwargs={"org_slug": org.slug, "task_id": task.pk})
    return angemeldet(user).post(url, daten)


def _board(user: Any, org: Any, **daten: Any) -> Any:
    return angemeldet(user).post(reverse("work:tasks_api", kwargs={"org_slug": org.slug}), daten)


def _protokolleintrag(org: Any, wer: Any) -> Any:
    from apps.work.faction.models import FactionAgendaItem, FactionMeeting, FactionProtocolEntry

    sitzung = FactionMeeting.objects.create(
        organization=org, title="Fraktionssitzung", start=timezone.now() - timedelta(hours=1), created_by=wer
    )
    top = FactionAgendaItem.objects.create(meeting=sitzung, number="1", title="Haushalt", visibility="public")
    eintrag: Any = FactionProtocolEntry(meeting=sitzung, agenda_item=top, entry_type="action", created_by=wer, order=1)
    eintrag.set_content_encrypted("Stellungnahme schreiben")
    eintrag.save()
    return eintrag


# =============================================================================
# Oberfläche
# =============================================================================


class TestOberflaeche:
    def test_anlegen_mit_weiteren_zustaendigen_und_protokoll(self, org: Any, mitglied: Any, make_member: Any) -> None:
        weitere = make_member(org, ["tasks.view"], email="weitere@example.org")
        response = angemeldet(mitglied.user).post(
            reverse("work:task_create", kwargs={"org_slug": org.slug}),
            {
                "title": "  Haushaltsrede vorbereiten ",
                "priority": "high",
                "status": "todo",
                "visibility": "organization",
                "due_date": "2026-12-10",
                "tags": '["Haushalt"]',
                "weitere_zustaendige_gesendet": "1",
                "weitere_zustaendige": [str(weitere.pk)],
            },
        )

        assert response.status_code == 302
        assert meldungen(response) == ["Aufgabe erfolgreich erstellt."]
        task = Task.objects.get(organization=org)
        assert (task.title, task.priority, task.visibility, task.tags) == (
            "Haushaltsrede vorbereiten",
            "high",
            "organization",
            ["Haushalt"],
        )
        assert task.assigned_to == mitglied and list(task.weitere_zustaendige.all()) == [weitere]
        eintrag = protokoll(org, task, "create")
        assert eintrag.membership == mitglied and eintrag.object_repr == aufgaben.AUFGABE
        assert eintrag.changes == {"status": "todo", "sichtbarkeit": "organization", "weg": "oberflaeche"}

    def test_anlegen_ohne_titel_zeigt_den_fehler_am_formular(self, org: Any, mitglied: Any) -> None:
        response = angemeldet(mitglied.user).post(
            reverse("work:task_create", kwargs={"org_slug": org.slug}), {"title": "  ", "visibility": "private"}
        )

        assert response.status_code == 200
        assert "Dieses Feld ist zwingend erforderlich." in response.content.decode()
        assert not Task.objects.filter(organization=org).exists()

    def test_doppelt_abgeschickt_wirkt_einmal(self, org: Any, mitglied: Any) -> None:
        daten = {"title": "Einmal", "visibility": "private", FORM_FIELD: str(uuid.uuid4())}
        url = reverse("work:task_create", kwargs={"org_slug": org.slug})
        erste = angemeldet(mitglied.user).post(url, daten)
        zweite = angemeldet(mitglied.user).post(url, daten)

        assert meldungen(erste) == meldungen(zweite) == ["Aufgabe erfolgreich erstellt."]
        assert Task.objects.filter(organization=org).count() == 1

    def test_formular_traegt_den_idempotenzschluessel(self, org: Any, mitglied: Any) -> None:
        response = angemeldet(mitglied.user).get(reverse("work:task_create", kwargs={"org_slug": org.slug}))
        assert f'name="{FORM_FIELD}"' in response.content.decode()

    def test_schnelleingabe_auf_dem_board(self, org: Any, mitglied: Any) -> None:
        response = angemeldet(mitglied.user).post(
            reverse("work:tasks_api", kwargs={"org_slug": org.slug}),
            {"action": "quick_add", "title": "Schnell notiert", "status": "in_progress"},
            headers={"X-Requested-With": "XMLHttpRequest"},
        )

        assert response.status_code == 200
        task = Task.objects.get(organization=org)
        assert response.json() == {
            "success": True,
            "task": {"id": str(task.pk), "title": "Schnell notiert", "status": "in_progress", "priority": "medium"},
        }
        assert task.assigned_to == mitglied and task.created_by == mitglied

    def test_board_verschieben_status_und_abhaken(self, org: Any, mitglied: Any, aufgabe: Task) -> None:
        client = angemeldet(mitglied.user)
        url = reverse("work:tasks_api", kwargs={"org_slug": org.slug})
        verschoben = client.post(
            url,
            data=json.dumps({"action": "move", "task_id": str(aufgabe.pk), "status": "in_progress", "position": 0}),
            content_type="application/json",
        )
        assert verschoben.json() == {
            "success": True,
            "task_id": str(aufgabe.pk),
            "status": "in_progress",
            "is_completed": False,
        }
        assert TaskActivity.objects.filter(task=aufgabe, activity_type="status_changed").exists()

        status = client.post(url, {"action": "update_status", "task_id": str(aufgabe.pk), "status": "done"})
        assert status.json() == {"success": True}
        aufgabe.refresh_from_db()
        assert (aufgabe.status, aufgabe.is_completed) == ("done", True)

        # Abhaken auf dem Board öffnet eine erledigte Aufgabe in „Zu erledigen“, ohne Eintrag im Verlauf
        offen = client.post(url, {"action": "toggle_complete", "task_id": str(aufgabe.pk)})
        assert offen.json() == {"success": True, "is_completed": False, "status": "todo"}
        assert not TaskActivity.objects.filter(task=aufgabe, activity_type="reopened").exists()
        assert {e.changes["weg"] for e in aufgabe_eintraege(org, aufgabe)} == {"oberflaeche"}

    def test_board_ungueltiger_status_wie_bisher(self, org: Any, mitglied: Any, aufgabe: Task) -> None:
        antwort = _board(mitglied.user, org, action="update_status", task_id=str(aufgabe.pk), status="spaeter")
        assert antwort.status_code == 400 and antwort.json() == {"error": "Ungültiger Status."}

    def test_panel_speichern_abhaken_kommentar_und_loeschen(self, org: Any, mitglied: Any, aufgabe: Task) -> None:
        felder = {"description": "", "status": "todo", "priority": "low", "visibility": "organization"}
        gespeichert = _panel(
            mitglied.user, org, aufgabe, action="save", title="Rede", assigned_to=str(mitglied.pk), **felder
        )
        assert gespeichert.status_code == 200
        assert json.loads(gespeichert["HX-Trigger"])["show-toast"]["message"] == "Gespeichert."
        aufgabe.refresh_from_db()
        assert (aufgabe.title, aufgabe.priority) == ("Rede", "low")
        aenderung = protokoll(org, aufgabe, "update")
        assert aenderung.changes["weg"] == "oberflaeche" and "title" in aenderung.changes["felder"]

        erledigt = _panel(mitglied.user, org, aufgabe, action="toggle_complete")
        assert json.loads(erledigt["HX-Trigger"])["show-toast"]["message"] == "Aufgabe als erledigt markiert."
        aufgabe.refresh_from_db()
        assert aufgabe.is_completed and aufgabe.status == "done"

        kommentar = _panel(mitglied.user, org, aufgabe, action="add_comment", content="Liegt im Ordner.")
        assert json.loads(kommentar["HX-Trigger"])["show-toast"]["message"] == "Kommentar hinzugefügt."
        # Der Inhalt ist verschlüsselt (#1695): Vergleich nach dem Laden
        assert "Liegt im Ordner." in [
            a.content for a in TaskActivity.objects.filter(task=aufgabe, activity_type="comment")
        ]

        geloescht = _panel(mitglied.user, org, aufgabe, action="delete")
        assert json.loads(geloescht["HX-Trigger"])["taskDeleted"] == {"taskId": str(aufgabe.pk)}
        assert not Task.objects.filter(pk=aufgabe.pk).exists()
        assert protokoll(org, aufgabe, "delete").membership == mitglied

    def test_panel_ungueltig_zeichnet_das_formular_mit_fehler(self, org: Any, mitglied: Any, aufgabe: Task) -> None:
        antwort = _panel(mitglied.user, org, aufgabe, action="save", title="", status="todo", priority="medium")
        assert antwort.status_code == 200
        assert json.loads(antwort["HX-Trigger"])["show-toast"] == {"message": "Fehler beim Speichern.", "type": "error"}
        assert "Dieses Feld ist zwingend erforderlich." in antwort.content.decode()
        aufgabe.refresh_from_db()
        assert aufgabe.title == "Haushaltsrede"

    def test_teilen(self, org: Any, leitung: Any, aufgabe: Task, make_member: Any) -> None:
        empfaenger = make_member(org, ["tasks.view"], email="empfaenger@example.org")
        response = angemeldet(leitung.user).post(
            reverse("work:task_share", kwargs={"org_slug": org.slug, "task_id": aufgabe.pk}),
            {"visibility": "shared", "share_with[]": [str(empfaenger.pk)]},
        )
        assert meldungen(response) == ["Sichtbarkeit aktualisiert."]
        aufgabe.refresh_from_db()
        assert aufgabe.visibility == "shared"
        assert list(TaskShare.objects.filter(task=aufgabe).values_list("membership_id", flat=True)) == [empfaenger.pk]

    def test_teilen_ohne_bearbeitungsrecht(self, org: Any, aufgabe: Task, make_member: Any) -> None:
        fremd = make_member(org, ["tasks.view", "tasks.manage"], email="fremd@example.org")
        Task.objects.filter(pk=aufgabe.pk).update(visibility="private")
        response = angemeldet(fremd.user).post(
            reverse("work:task_share", kwargs={"org_slug": org.slug, "task_id": aufgabe.pk}),
            {"visibility": "organization"},
        )
        assert meldungen(response) == [aufgaben.UNBEKANNT]
        aufgabe.refresh_from_db()
        assert aufgabe.visibility == "private"

    def test_labels_anlegen_umschalten_loeschen(self, org: Any, leitung: Any, aufgabe: Task) -> None:
        client = angemeldet(leitung.user)
        url = reverse("work:task_labels", kwargs={"org_slug": org.slug})
        angelegt = client.post(url, {"name": "Haushalt", "color": "green"})
        label = TaskLabel.objects.get(organization=org)
        assert angelegt.json() == {"success": True, "id": str(label.pk), "name": "Haushalt", "color": "green"}
        doppelt = client.post(url, {"name": "Haushalt", "color": "red"})
        assert doppelt.status_code == 400 and doppelt.json() == {"error": "Ungültige Daten."}

        _panel(leitung.user, org, aufgabe, action="toggle_label", label_id=str(label.pk))
        assert list(aufgabe.labels.all()) == [label]

        geloescht = client.delete(
            reverse("work:task_label_delete", kwargs={"org_slug": org.slug, "label_id": label.pk})
        )
        assert geloescht.json() == {"success": True}
        assert not TaskLabel.objects.filter(pk=label.pk).exists()
        assert protokoll(org, label, "delete").changes == {"weg": "oberflaeche"}

    def test_labels_auf_der_themenseite(self, org: Any, leitung: Any) -> None:
        """Einstellungen › Themen und Labels (#1230) nutzt dieselben Befehle wie das Aufgaben-Panel."""
        org.work_new_design = True
        org.save(update_fields=["work_new_design"])
        client = angemeldet(leitung.user)
        url = reverse("work:document_topic_list", kwargs={"org_slug": org.slug})
        assert client.get(url).content.decode().count('name="idempotency_key"') == 1  # nur „Anlegen“ ohne Labels

        angelegt = client.post(url, {"action": "add_label", "name": " Presse ", "color": "green"})
        assert angelegt.status_code == 302 and angelegt["Location"] == url
        assert meldungen(angelegt) == ["Label „Presse“ angelegt."]
        label = TaskLabel.objects.get(organization=org)
        assert (label.name, label.color) == ("Presse", "green")
        assert protokoll(org, label, "create").changes == {"farbe": "green", "weg": "oberflaeche"}
        # Dieselbe Bezeichnung in anderer Schreibweise: kein zweites Label, auch nicht über die Schnittstelle
        doppelt = client.post(url, {"action": "add_label", "name": "presse", "color": "red"})
        assert meldungen(doppelt)[-1] == "Das Label „presse“ gibt es bereits."
        ueber_api = api(leitung.user, org, aufgaben.LABEL_ANLEGEN, {"name": "PRESSE"})
        assert ueber_api.status_code == 422 and ueber_api.json()["detail"] == aufgaben.LABEL_DOPPELT
        ungueltig = client.post(url, {"action": "add_label", "name": "Haushalt", "color": "lila"})
        assert meldungen(ungueltig)[-1] == "Bitte Name und Farbe des Labels angeben."
        assert TaskLabel.objects.filter(organization=org).count() == 1

        geloescht = client.post(url, {"action": "delete_label", "label_id": str(label.pk)})
        assert meldungen(geloescht)[-1] == "Label „Presse“ gelöscht. Aufgaben verlieren nur die Zuordnung."
        assert protokoll(org, label, "delete").changes == {"weg": "oberflaeche"}
        assert client.post(url, {"action": "delete_label", "label_id": str(label.pk)}).status_code == 404

    def test_anhang_und_checkliste(self, org: Any, mitglied: Any, aufgabe: Task) -> None:
        datei = SimpleUploadedFile("entwurf.pdf", PDF, content_type="application/pdf")
        hoch = _panel(mitglied.user, org, aufgabe, action="upload_attachment", file=datei)
        assert json.loads(hoch["HX-Trigger"])["show-toast"]["message"] == '"entwurf.pdf" hochgeladen.'
        anhang = TaskAttachment.objects.get(task=aufgabe)
        assert (anhang.filename, anhang.mime_type, anhang.file_size) == ("entwurf.pdf", "application/pdf", len(PDF))
        weg = _panel(mitglied.user, org, aufgabe, action="delete_attachment", attachment_id=str(anhang.pk))
        assert json.loads(weg["HX-Trigger"])["show-toast"]["message"] == '"entwurf.pdf" entfernt.'
        assert not TaskAttachment.objects.filter(task=aufgabe).exists()

        falsch = SimpleUploadedFile("programm.exe", b"MZ", content_type="application/octet-stream")
        abgelehnt = _panel(mitglied.user, org, aufgabe, action="upload_attachment", file=falsch)
        assert json.loads(abgelehnt["HX-Trigger"])["show-toast"] == {
            "message": "Fehler beim Hochladen.",
            "type": "error",
        }

        for titel in ("Zahlen erfragen", "Entwurf schreiben"):
            _panel(mitglied.user, org, aufgabe, action="add_checklist_item", title=titel)
        erster, zweiter = TaskChecklistItem.objects.filter(task=aufgabe).order_by("position")
        _panel(mitglied.user, org, aufgabe, action="toggle_checklist_item", item_id=str(erster.pk))
        erster.refresh_from_db()
        assert erster.is_completed
        geordnet = _panel(
            mitglied.user, org, aufgabe, action="reorder_checklist", order=json.dumps([str(zweiter.pk), str(erster.pk)])
        )
        assert geordnet.json() == {"success": True}
        assert list(TaskChecklistItem.objects.filter(task=aufgabe).order_by("position")) == [zweiter, erster]
        _panel(mitglied.user, org, aufgabe, action="delete_checklist_item", item_id=str(erster.pk))
        assert list(TaskChecklistItem.objects.filter(task=aufgabe)) == [zweiter]

    def test_uebernahme_aus_protokoll_und_datei(self, org: Any, make_member: Any) -> None:
        person = make_member(org, [*RECHTE, "faction.view_public"], email="protokoll@example.org")
        eintrag = _protokolleintrag(org, person)
        client = angemeldet(person.user)
        uebernommen = client.post(
            reverse("work:tasks_import", kwargs={"org_slug": org.slug}), {"entry_ids[]": [str(eintrag.pk)]}
        )
        assert uebernommen.json() == {"success": True, "created": 1}
        assert Task.objects.get(organization=org).related_protocol_entry == eintrag

        url = reverse("work:tasks_import_file", kwargs={"org_slug": org.slug})
        csv = b"Titel;Status\nNeue Aufgabe;offen\n"
        vorschau = client.post(url, {"file": SimpleUploadedFile("aufgaben.csv", csv), "dry_run": "1"})
        assert vorschau.json()["report"]["created"] == 1
        assert Task.objects.filter(organization=org).count() == 1
        eingelesen = client.post(url, {"file": SimpleUploadedFile("aufgaben.csv", csv)})
        bericht = eingelesen.json()["report"]
        assert (bericht["created"], bericht["preview"]) == (1, ["Neue Aufgabe"])
        assert Task.objects.filter(
            organization=org,
            pk__in=pks_wo(Task.objects.filter(organization=org), "title", lambda w: w == "Neue Aufgabe"),
        ).exists()


def aufgabe_eintraege(org: Any, task: Task) -> Any:
    from apps.work.faction.models import FactionAuditLog

    return FactionAuditLog.objects.filter(organization=org, object_id=task.pk)


# =============================================================================
# Schnittstelle
# =============================================================================


class TestSchnittstelle:
    def test_anlegen_und_nur_genannte_felder_aendern(self, org: Any, mitglied: Any) -> None:
        angelegt = api(mitglied.user, org, aufgaben.ANLEGEN, {"title": "Rückfrage", "priority": "high"})
        assert angelegt.status_code == 201, angelegt.content
        task = Task.objects.get(pk=angelegt.json()["aggregate_id"])
        assert (task.title, task.priority, task.visibility, task.assigned_to) == (
            "Rückfrage",
            "high",
            "private",
            mitglied,
        )

        geaendert = api(mitglied.user, org, aufgaben.AENDERN, {"task": str(task.pk), "due_date": "2026-12-01"})
        assert geaendert.status_code == 201, geaendert.content
        task.refresh_from_db()
        assert (task.title, task.priority, str(task.due_date)) == ("Rückfrage", "high", "2026-12-01")
        assert geaendert.json()["data"] == {"status": "todo", "is_completed": False}

    def test_access_token_im_namen_einer_person(self, org: Any, mitglied: Any) -> None:
        antwort, anwendung = mit_token(mitglied.user, org, aufgaben.ANLEGEN, {"title": "Aus der App"})
        assert antwort.status_code == 201, antwort.content
        task = Task.objects.get(pk=antwort.json()["aggregate_id"])
        eintrag = protokoll(org, task, "create")
        assert (eintrag.changes["weg"], eintrag.changes["anwendung"]) == ("schnittstelle", anwendung)

    def test_board_befehle(self, org: Any, mitglied: Any, aufgabe: Task) -> None:
        kennung = str(aufgabe.pk)
        assert api(mitglied.user, org, aufgaben.VERSCHIEBEN, {"task": kennung, "status": "done", "position": 0}).json()[
            "data"
        ] == {"status": "done", "is_completed": True}
        assert api(mitglied.user, org, aufgaben.STATUS_AENDERN, {"task": kennung, "status": "todo"}).status_code == 201
        erledigt = api(mitglied.user, org, aufgaben.ERLEDIGEN, {"task": kennung})
        assert erledigt.json()["data"] == {"status": "done", "is_completed": True}
        offen = api(mitglied.user, org, aufgaben.ERLEDIGEN, {"task": kennung})
        assert offen.json()["data"] == {"status": "in_progress", "is_completed": False}

    def test_teilen_kommentieren_label(self, org: Any, leitung: Any, aufgabe: Task, make_member: Any) -> None:
        empfaenger = make_member(org, ["tasks.view"], email="empfaenger@example.org")
        kennung = str(aufgabe.pk)
        geteilt = api(
            leitung.user,
            org,
            aufgaben.TEILEN,
            {"task": kennung, "visibility": "shared", "share_with": [str(empfaenger.pk), str(leitung.pk)]},
        )
        assert geteilt.status_code == 201, geteilt.content
        assert TaskShare.objects.filter(task=aufgabe, membership=empfaenger).exists()

        kommentar = api(leitung.user, org, aufgaben.KOMMENTIEREN, {"task": kennung, "content": "Bitte prüfen."})
        assert kommentar.status_code == 201
        assert TaskActivity.objects.filter(pk=kommentar.json()["data"]["comment"], activity_type="comment").exists()

        label = api(leitung.user, org, aufgaben.LABEL_ANLEGEN, {"name": "Haushalt"})
        assert label.status_code == 201
        dran = api(leitung.user, org, aufgaben.LABEL_UMSCHALTEN, {"task": kennung, "label": label.json()["reference"]})
        assert dran.json()["data"]["added"] is True
        doppelt = api(leitung.user, org, aufgaben.LABEL_ANLEGEN, {"name": "Haushalt"})
        assert doppelt.status_code == 422 and doppelt.json()["detail"] == aufgaben.LABEL_DOPPELT
        weg = api(leitung.user, org, aufgaben.LABEL_LOESCHEN, {"task_label": label.json()["reference"]})
        assert weg.status_code == 201 and not aufgabe.labels.exists()

    def test_checkliste(self, org: Any, mitglied: Any, aufgabe: Task) -> None:
        kennung = str(aufgabe.pk)
        punkte = [
            api(mitglied.user, org, aufgaben.PUNKT_ANLEGEN, {"task": kennung, "title": titel}).json()["reference"]
            for titel in ("Erster", "Zweiter")
        ]
        assert api(mitglied.user, org, aufgaben.PUNKT_ABHAKEN, {"task_checklist_item": punkte[0]}).json()["data"][
            "is_completed"
        ]
        api(mitglied.user, org, aufgaben.PUNKTE_ORDNEN, {"task": kennung, "order": list(reversed(punkte))})
        assert [str(p.pk) for p in TaskChecklistItem.objects.filter(task=aufgabe).order_by("position")] == punkte[::-1]
        api(mitglied.user, org, aufgaben.PUNKT_LOESCHEN, {"task_checklist_item": punkte[1]})
        assert [str(p.pk) for p in TaskChecklistItem.objects.filter(task=aufgabe)] == punkte[:1]

    def test_uebernahme_aus_protokoll_und_datei(self, org: Any, make_member: Any) -> None:
        person = make_member(org, [*RECHTE, "faction.view_public"], email="protokoll@example.org")
        eintrag = _protokolleintrag(org, person)
        protokoll_antwort = api(person.user, org, aufgaben.AUS_PROTOKOLL, {"entries": [str(eintrag.pk)]})
        assert protokoll_antwort.json()["data"] == {"created": 1}

        datei = {"filename": "aufgaben.csv", "content": "Titel;Status\nAus der Datei;erledigt\n"}
        eingelesen = api(person.user, org, aufgaben.IMPORTIEREN, datei)
        assert eingelesen.status_code == 201, eingelesen.content
        assert eingelesen.json()["data"] == {"total": 1, "created": 1, "updated": 0, "skipped": 0, "failed": 0}
        assert (
            Task.objects.get(
                pk__in=pks_wo(Task.objects.filter(organization=org), "title", lambda w: w == "Aus der Datei")
            ).status
            == "done"
        )

        kaputt = api(person.user, org, aufgaben.IMPORTIEREN, {"filename": "aufgaben.csv", "content": "Name\nx\n"})
        assert kaputt.status_code == 422
        assert kaputt.json()["type"].endswith("/unzulaessig")
        assert kaputt.json()["detail"] == 'Keine Titel-Spalte gefunden (erwartet z. B. "Titel" oder "title").'

    def test_anhang_braucht_die_datei_als_anlage(self, org: Any, mitglied: Any, aufgabe: Task) -> None:
        inhalt = {"task": str(aufgabe.pk), "file": {"name": "entwurf.pdf", "size": len(PDF), "sha256": "a" * 64}}
        antwort = api(mitglied.user, org, aufgaben.ANHANG_HOCHLADEN, inhalt)
        assert antwort.status_code == 422
        assert antwort.json()["errors"] == [{"pointer": "/file", "detail": "Datei fehlt"}]

        anhang = TaskAttachment.objects.create(
            task=aufgabe, file=SimpleUploadedFile("alt.pdf", PDF), filename="alt.pdf", uploaded_by=mitglied
        )
        entfernt = api(mitglied.user, org, aufgaben.ANHANG_ENTFERNEN, {"task_attachment": str(anhang.pk)})
        assert entfernt.status_code == 201 and not TaskAttachment.objects.filter(pk=anhang.pk).exists()

    def test_loeschen(self, org: Any, mitglied: Any, aufgabe: Task) -> None:
        antwort = api(mitglied.user, org, aufgaben.LOESCHEN, {"task": str(aufgabe.pk)})
        assert antwort.status_code == 201 and antwort.json()["reference"] == str(aufgabe.pk)
        assert not Task.objects.filter(pk=aufgabe.pk).exists()


# =============================================================================
# Ablehnungen
# =============================================================================


class TestAblehnungen:
    def test_ohne_recht_403(self, org: Any, make_member: Any) -> None:
        lesend = make_member(org, ["tasks.view"], email="lesend@example.org")
        antwort = api(lesend.user, org, aufgaben.ANLEGEN, {"title": "Darf nicht"})
        assert antwort.status_code == 403 and antwort.json()["detail"] == befehle.KEIN_RECHT
        assert api(lesend.user, org, aufgaben.LABEL_ANLEGEN, {"name": "Neu"}).status_code == 403
        assert not Task.objects.exists() and not TaskLabel.objects.exists()

    def test_sichtbar_aber_nicht_bearbeitbar_403(self, org: Any, aufgabe: Task, make_member: Any) -> None:
        andere = make_member(org, ["tasks.view"], email="andere@example.org")
        antwort = api(andere.user, org, aufgaben.AENDERN, {"task": str(aufgabe.pk), "title": "Gekapert"})
        assert antwort.status_code == 403 and antwort.json()["detail"] == aufgaben.KEIN_BEARBEITEN
        # Kommentieren genügt der Zugriff
        assert (
            api(andere.user, org, aufgaben.KOMMENTIEREN, {"task": str(aufgabe.pk), "content": "Ok"}).status_code == 201
        )
        aufgabe.refresh_from_db()
        assert aufgabe.title == "Haushaltsrede"

    def test_private_aufgabe_anderer_404(self, org: Any, aufgabe: Task, leitung: Any) -> None:
        Task.objects.filter(pk=aufgabe.pk).update(visibility="private")
        for befehl, inhalt in (
            (aufgaben.LOESCHEN, {"task": str(aufgabe.pk)}),
            (aufgaben.KOMMENTIEREN, {"task": str(aufgabe.pk), "content": "Hallo"}),
        ):
            antwort = api(leitung.user, org, befehl, inhalt)
            assert antwort.status_code == 404 and antwort.json()["detail"] == aufgaben.UNBEKANNT
        assert Task.objects.filter(pk=aufgabe.pk).exists()

    def test_aufgabe_einer_anderen_organisation(self, aufgabe: Task, make_member: Any) -> None:
        fremd = OrganizationFactory()  # type: ignore[no-untyped-call]
        fremdes_mitglied = make_member(fremd, [*RECHTE, "tasks.manage"])
        antwort = api(fremdes_mitglied.user, fremd, aufgaben.LOESCHEN, {"task": str(aufgabe.pk)})
        assert antwort.status_code == 404
        ohne_zugang = api(fremdes_mitglied.user, aufgabe.organization, aufgaben.LOESCHEN, {"task": str(aufgabe.pk)})
        assert ohne_zugang.status_code == 403 and ohne_zugang.json()["detail"] == befehle.KEIN_ZUGANG
        assert Task.objects.filter(pk=aufgabe.pk).exists()

    def test_ungueltiger_inhalt_422(self, org: Any, mitglied: Any, aufgabe: Task) -> None:
        falscher_status = api(
            mitglied.user, org, aufgaben.VERSCHIEBEN, {"task": str(aufgabe.pk), "status": "x", "position": 0}
        )
        assert falscher_status.status_code == 422
        zu_lang = api(mitglied.user, org, aufgaben.ANLEGEN, {"title": "x" * 201})
        assert zu_lang.status_code == 422 and zu_lang.json()["errors"][0]["pointer"] == "/title"
        ohne_titel = api(mitglied.user, org, aufgaben.ANLEGEN, {"title": "   "})
        assert ohne_titel.status_code == 422
        assert ohne_titel.json()["errors"] == [
            {"pointer": "/title", "detail": "Dieses Feld ist zwingend erforderlich."}
        ]
        assert Task.objects.filter(organization=org).count() == 1


@pytest.mark.parametrize(
    ("name", "fachfunktion"),
    [
        (aufgaben.ANLEGEN, aufgaben.anlegen),
        (aufgaben.AENDERN, aufgaben.aendern),
        (aufgaben.LOESCHEN, aufgaben.loeschen),
        (aufgaben.VERSCHIEBEN, aufgaben.verschieben),
        (aufgaben.STATUS_AENDERN, aufgaben.status_aendern),
        (aufgaben.ERLEDIGEN, aufgaben.erledigen),
        (aufgaben.TEILEN, aufgaben.teilen),
        (aufgaben.KOMMENTIEREN, aufgaben.kommentieren),
        (aufgaben.LABEL_UMSCHALTEN, aufgaben.label_umschalten),
        (aufgaben.AUS_PROTOKOLL, aufgaben.aus_protokoll),
        (aufgaben.IMPORTIEREN, aufgaben.importieren),
        (aufgaben.ANHANG_HOCHLADEN, aufgaben.anhang_hochladen),
        (aufgaben.ANHANG_ENTFERNEN, aufgaben.anhang_entfernen),
        (aufgaben.PUNKT_ANLEGEN, aufgaben.punkt_anlegen),
        (aufgaben.PUNKT_ABHAKEN, aufgaben.punkt_abhaken),
        (aufgaben.PUNKT_LOESCHEN, aufgaben.punkt_loeschen),
        (aufgaben.PUNKTE_ORDNEN, aufgaben.punkte_ordnen),
        (aufgaben.LABEL_ANLEGEN, aufgaben.label_anlegen),
        (aufgaben.LABEL_LOESCHEN, aufgaben.label_loeschen),
    ],
)
def test_ein_weg_je_befehl(name: str, fachfunktion: Any) -> None:
    assert ist_freigegebene_fachfunktion(name, fachfunktion)
