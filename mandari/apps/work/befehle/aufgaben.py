# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Aufgaben als Befehle (Issue #1590): Board, Panel, Labels und Übernahme aus Protokoll oder Datei.

Die Regeln stehen in ``apps.work.tasks.services`` und ``import_service`` und bleiben dort; geprüft werden die Eingaben
mit denselben Formularen wie bisher (``apps.work.tasks.forms``). Hier liegen nur die Befehle, die sie aufrufen:

- **Aufgabe** (Recht „Aufgaben erstellen“ zum Anlegen und Übernehmen, sonst „Aufgaben anzeigen“ und das
  Bearbeitungsrecht an der Aufgabe, ``services.can_edit_task``): ``work.task.create``, ``.update``, ``.delete``,
  ``.move``, ``.change_status``, ``.toggle_completion``, ``.share`` (Recht „Alle Aufgaben verwalten“), ``.comment`` und
  ``.add_encrypted_comment`` (Zugriff auf die Aufgabe genügt; Ende-zu-Ende, Issue #1697), ``.toggle_label``,
  ``.import_from_protocol`` und ``.import``.
- **Anhänge und Checkliste**: ``work.task_attachment.create`` und ``.delete``, ``work.task_checklist_item.create``,
  ``.toggle``, ``.delete`` und ``.reorder``.
- **Labels der Organisation** (Recht „Alle Aufgaben verwalten“): ``work.task_label.create`` und ``.delete``.

Eine Aufgabe, die die Person nicht sehen darf (privat, nichtöffentlicher TOP), ist 404; sieht sie sie, darf sie aber
nicht ändern, 403. Verlauf der Aufgabe (``TaskActivity``), Benachrichtigungen und Ereignisse (``work.task.assigned``,
``.completed``, ``.commented``) entstehen wie bisher in den Diensten, im selben Commit wie die Änderung. Das
Prüfprotokoll nennt nur die Aufgabe, nie Titel oder Texte.
"""

from __future__ import annotations

import json
import uuid
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from datetime import date
from typing import Any, Final, cast

from django.core.exceptions import PermissionDenied
from django.db import IntegrityError, transaction
from django.utils.datastructures import MultiValueDict

from apps.common.feldverschluesselung import filtern
from apps.tenants.models import Organization
from hub.commands import CommandError, HandlerResult

from ..e2e import dienste as e2e_dienste
from ..tasks import import_service, services
from ..tasks.forms import (
    WEITERE_GESENDET,
    WEITERE_STAND,
    TaskAttachmentForm,
    TaskChecklistItemForm,
    TaskForm,
    TaskLabelForm,
    TaskPanelForm,
)
from ..tasks.models import Task, TaskActivity, TaskAttachment, TaskChecklistItem, TaskLabel
from . import Kontext, befehl, e2e, formulare

ANLEGEN: Final = "work.task.create"
AENDERN: Final = "work.task.update"
LOESCHEN: Final = "work.task.delete"
VERSCHIEBEN: Final = "work.task.move"
STATUS_AENDERN: Final = "work.task.change_status"
ERLEDIGEN: Final = "work.task.toggle_completion"
TEILEN: Final = "work.task.share"
KOMMENTIEREN: Final = "work.task.comment"
VERSCHLUESSELT_KOMMENTIEREN: Final = "work.task.add_encrypted_comment"
LABEL_UMSCHALTEN: Final = "work.task.toggle_label"
AUS_PROTOKOLL: Final = "work.task.import_from_protocol"
IMPORTIEREN: Final = "work.task.import"
ANHANG_HOCHLADEN: Final = "work.task_attachment.create"
ANHANG_ENTFERNEN: Final = "work.task_attachment.delete"
PUNKT_ANLEGEN: Final = "work.task_checklist_item.create"
PUNKT_ABHAKEN: Final = "work.task_checklist_item.toggle"
PUNKT_LOESCHEN: Final = "work.task_checklist_item.delete"
PUNKTE_ORDNEN: Final = "work.task_checklist_item.reorder"
LABEL_ANLEGEN: Final = "work.task_label.create"
LABEL_LOESCHEN: Final = "work.task_label.delete"

SEHEN: Final = "tasks.view"
ERSTELLEN: Final = "tasks.create"
VERWALTEN: Final = "tasks.manage"

UNBEKANNT: Final = "Die Aufgabe ist nicht bekannt."
KEIN_BEARBEITEN: Final = "Keine Berechtigung."
ANHANG_UNBEKANNT: Final = "Der Anhang ist nicht bekannt."
PUNKT_UNBEKANNT: Final = "Der Punkt der Checkliste ist nicht bekannt."
LABEL_UNBEKANNT: Final = "Das Label ist nicht bekannt."
LABEL_DOPPELT: Final = "Ein Label mit diesem Namen gibt es schon."
#: Beschreibung im Prüfprotokoll: nie der Titel der Aufgabe
AUFGABE: Final = "Aufgabe"
#: Ende-zu-Ende-Verschlüsselung eingeschaltet (Issue #1697): kein Klartext mehr
NUR_VERSCHLUESSELT: Final = (
    "Diese Organisation verschlüsselt Kommentare Ende-zu-Ende; mandari nimmt Kommentare nur verschlüsselt an."
)
KOMMENTAR_VORHANDEN: Final = "Einen Kommentar mit dieser Kennung gibt es schon."

#: Felder des Vertrags, die anders heißen als im Formular (Vertrag -> Formular)
ZUM_FORMULAR: Final = {"additional_assignees": "weitere_zustaendige"}
ZUM_VERTRAG: Final = {formular: vertrag for vertrag, formular in ZUM_FORMULAR.items()}
#: Felder des Panels (``TaskPanelForm``), die ``work.task.update`` ändern kann
PANEL_FELDER: Final = services.PANEL_FELDER


# =============================================================================
# Hilfen
# =============================================================================


def _aufgabe(kontext: Kontext, kennung: Any = None, *, bearbeiten: bool = True) -> Task:
    """Aufgabe der Organisation, die die Person sieht (sonst 404) und, mit ``bearbeiten``, ändern darf (sonst 403)."""
    task: Task = kontext.hole(Task, kennung or kontext.inhalt["task"], meldung=UNBEKANNT)
    if not task.can_access(kontext.membership):
        raise CommandError.of(404, "nicht-gefunden", UNBEKANNT)
    if bearbeiten and not services.can_edit_task(task, kontext.membership):
        raise CommandError.of(403, "keine-berechtigung", KEIN_BEARBEITEN)
    return task


@contextmanager
def _am_jetzigen_stand() -> Iterator[None]:
    """Die Dienste prüfen das Bearbeitungsrecht noch einmal unter Zeilensperre; ist es weg, 403 statt der Ausnahme."""
    try:
        yield
    except PermissionDenied as fehler:
        raise CommandError.of(403, "keine-berechtigung", services.NICHT_MEHR_AENDERBAR) from fehler


def _weitere(inhalt: Mapping[str, Any], daten: dict[str, Any]) -> None:
    """Weitere Zuständige (Issue #1462) für das Formular: nur, wenn der Inhalt sie nennt; dazu der bekannte Stand."""
    if "additional_assignees" in inhalt:
        daten["weitere_zustaendige"] = [str(kennung) for kennung in inhalt["additional_assignees"]]
        daten[WEITERE_GESENDET] = "1"
    if "additional_assignees_known" in inhalt:
        daten[WEITERE_STAND] = ",".join(str(kennung) for kennung in inhalt["additional_assignees_known"])


def _formular_neu(inhalt: Mapping[str, Any]) -> dict[str, Any]:
    """Inhalt von ``work.task.create`` als Daten für ``TaskForm``; ohne Angabe die Vorgaben der Aufgabe."""
    daten: dict[str, Any] = {
        "title": inhalt["title"],
        "description": inhalt.get("description", ""),
        "status": inhalt.get("status", "todo"),
        "priority": inhalt.get("priority", "medium"),
        "visibility": inhalt.get("visibility", "private"),
        "due_date": inhalt.get("due_date") or "",
        "assigned_to": inhalt.get("assigned_to") or "",
        "tags": json.dumps(list(inhalt.get("tags") or [])),
    }
    _weitere(inhalt, daten)
    return daten


def _formular_panel(task: Task, inhalt: Mapping[str, Any]) -> dict[str, Any]:
    """Inhalt von ``work.task.update`` als Daten für ``TaskPanelForm``: Was der Inhalt nicht nennt, bleibt."""
    jetzt: dict[str, Any] = {
        "title": task.title,
        "description": task.description,
        "status": task.status,
        "priority": task.priority,
        "due_date": task.due_date.isoformat() if isinstance(task.due_date, date) else "",
        "assigned_to": str(task.assigned_to_id or ""),
        "visibility": task.visibility,
    }
    daten = {feld: (inhalt[feld] if feld in inhalt else jetzt[feld]) for feld in PANEL_FELDER}
    daten["due_date"] = daten["due_date"] or ""
    daten["assigned_to"] = daten["assigned_to"] or ""
    _weitere(inhalt, daten)
    return daten


# =============================================================================
# Aufgabe anlegen, ändern, löschen
# =============================================================================


@befehl(ANLEGEN, recht=ERSTELLEN)
def anlegen(kontext: Kontext) -> HandlerResult:
    """Aufgabe anlegen: aus dem Formular „Neue Aufgabe“ oder der Schnelleingabe auf dem Board."""
    form = cast(Any, TaskForm)(_formular_neu(kontext.inhalt), organization=kontext.organization)
    formulare.pruefen(form, ZUM_VERTRAG)
    task = services.create_task(
        form.save(commit=False),
        kontext.organization,
        kontext.membership,
        related_motion_id=kontext.inhalt.get("related_motion"),
        weitere_zustaendige=form.weitere_auswahl() or (),
    )
    kontext.protokoll("create", task, beschreibung=AUFGABE, status=task.status, sichtbarkeit=task.visibility)
    return kontext.quittung(task)


@befehl(AENDERN, recht=SEHEN)
def aendern(kontext: Kontext) -> HandlerResult:
    """
    Aufgabe im Panel ändern; nur die genannten Felder ändern sich. Die weiteren Zuständigen ändern sich nur, wenn der
    Inhalt sie nennt; mit ``additional_assignees_known`` gilt nur der Unterschied zu diesem Stand.

    Die Quittung nennt unter ``additional_assignees``, was aus der Auswahl gespeichert ist (das Panel merkt es sich).
    """
    task = _aufgabe(kontext)
    alte_werte = services.capture_old_values(task)
    werte = _formular_panel(task, kontext.inhalt)
    form = cast(Any, TaskPanelForm)(werte, instance=task, organization=kontext.organization)
    formulare.pruefen(form, ZUM_VERTRAG)
    auswahl = form.weitere_auswahl()
    with _am_jetzigen_stand():
        task = services.apply_panel_update(
            form.save(commit=False),
            kontext.membership,
            alte_werte,
            weitere_zustaendige=auswahl,
            weitere_stand=form.weitere_stand(),
        )
    felder = sorted(feld for feld in kontext.inhalt if feld != "task")
    kontext.protokoll("update", task, beschreibung=AUFGABE, felder=felder)
    daten: dict[str, Any] = {"status": task.status, "is_completed": task.is_completed}
    if auswahl is not None:
        daten["additional_assignees"] = [str(person.pk) for person in services.weitere_gespeichert(task, auswahl)]
    return kontext.quittung(task, **daten)


@befehl(LOESCHEN, recht=SEHEN)
def loeschen(kontext: Kontext) -> HandlerResult:
    """Aufgabe mit Checkliste, Anhängen und Verlauf löschen."""
    task = _aufgabe(kontext)
    quittung = kontext.quittung(task)
    kontext.protokoll("delete", task, beschreibung=AUFGABE)
    services.delete_task(task)
    return quittung


# =============================================================================
# Board: verschieben, Status, erledigen, teilen
# =============================================================================


@befehl(VERSCHIEBEN, recht=SEHEN)
def verschieben(kontext: Kontext) -> HandlerResult:
    """Karte in eine Spalte und an eine Position ziehen; die Spalten ordnen sich lückenlos nach."""
    task = _aufgabe(kontext)
    alt = task.status
    with _am_jetzigen_stand():
        services.move_task(
            task, kontext.membership, new_status=kontext.inhalt["status"], new_position=kontext.inhalt["position"]
        )
    kontext.protokoll("status" if alt != task.status else "update", task, beschreibung=AUFGABE, status=task.status)
    return kontext.quittung(task, status=task.status, is_completed=task.is_completed)


@befehl(STATUS_AENDERN, recht=SEHEN)
def status_aendern(kontext: Kontext) -> HandlerResult:
    """Spalte einer Aufgabe wechseln, ohne Eintrag im Verlauf und ohne neue Position."""
    task = _aufgabe(kontext)
    with _am_jetzigen_stand():
        services.set_status(task, kontext.membership, kontext.inhalt["status"])
    kontext.protokoll("status", task, beschreibung=AUFGABE, status=task.status)
    return kontext.quittung(task, status=task.status, is_completed=task.is_completed)


@befehl(ERLEDIGEN, recht=SEHEN)
def erledigen(kontext: Kontext) -> HandlerResult:
    """
    Erledigt oder wieder offen, je nach jetzigem Stand. Wieder geöffnet steht die Aufgabe in ``reopen_status``. Ohne
    ``record_activity`` (Abhaken in der Sitzungsvorbereitung) entsteht kein Eintrag im Verlauf und keine Nachricht.
    """
    task = _aufgabe(kontext)
    with _am_jetzigen_stand():
        services.toggle_completion(
            task,
            kontext.membership,
            reopen_status=kontext.inhalt.get("reopen_status", "in_progress"),
            record_activity=bool(kontext.inhalt.get("record_activity", True)),
        )
    kontext.protokoll("status", task, beschreibung=AUFGABE, status=task.status)
    return kontext.quittung(task, status=task.status, is_completed=task.is_completed)


@befehl(TEILEN, recht=VERWALTEN)
def teilen(kontext: Kontext) -> HandlerResult:
    """Sichtbarkeit festlegen; bei „geteilt“ die Personen, mit denen die Aufgabe geteilt ist (sonst keine)."""
    task = _aufgabe(kontext)
    personen = [str(kennung) for kennung in kontext.inhalt.get("share_with") or []]
    with _am_jetzigen_stand():
        services.update_visibility(task, kontext.membership, kontext.inhalt["visibility"], personen)
    kontext.protokoll("update", task, beschreibung=AUFGABE, sichtbarkeit=task.visibility)
    return kontext.quittung(task, visibility=task.visibility)


# =============================================================================
# Kommentar und Labels an der Aufgabe
# =============================================================================


@befehl(KOMMENTIEREN, recht=SEHEN)
def kommentieren(kontext: Kontext) -> HandlerResult:
    """
    Kommentar zur Aufgabe; wer sie sehen darf, darf kommentieren. Die Quittung nennt den Kommentar. Verschlüsselt die
    Organisation Kommentare Ende-zu-Ende (Issue #1697), nimmt mandari keinen Klartext an (409).
    """
    task = _aufgabe(kontext, bearbeiten=False)
    if e2e_dienste.ist_aktiv(kontext.organization):
        raise CommandError.of(409, "ende-zu-ende", NUR_VERSCHLUESSELT)
    kommentar = services.add_comment(task, kontext.membership, kontext.texte("content")["content"])
    kontext.protokoll("create", kommentar, beschreibung="Kommentar zu einer Aufgabe")
    return kontext.quittung(task, comment=str(kommentar.pk))


@befehl(VERSCHLUESSELT_KOMMENTIEREN, recht=SEHEN, nur_person=e2e.NUR_PERSON)
def verschluesselt_kommentieren(kontext: Kontext) -> HandlerResult:
    """
    Ende-zu-Ende verschlüsselter Kommentar (Issue #1697): Megolm-Chiffrat aus dem Browser, die Kennung des Kommentars
    erzeugt der Browser. Der Server prüft nur Form und Größe; Prüfprotokoll und Quittung nennen nur Kennungen.
    """
    task = _aufgabe(kontext, bearbeiten=False)
    with e2e.fachfehler():
        e2e_dienste.pruefe_teilnahme(kontext.organization, kontext.membership)
        inhalt = e2e_dienste.kommentar_pruefen(
            e2e_dienste.json_aus(kontext.inhalt["ciphertext"], e2e_dienste.MAX_KOMMENTAR)
        )
    kennung = uuid.UUID(str(kontext.inhalt["comment"]))
    # mandant: Die Kennung vergibt der Browser; sie muss in der ganzen Tabelle neu sein
    if TaskActivity.objects.filter(pk=kennung).exists():
        raise CommandError.of(409, "schon-vorhanden", KOMMENTAR_VORHANDEN)
    try:
        with transaction.atomic():
            kommentar = services.add_encrypted_comment(task, kontext.membership, kennung, inhalt)
    except IntegrityError:
        # Gleichzeitig mit derselben Kennung angelegt
        raise CommandError.of(409, "schon-vorhanden", KOMMENTAR_VORHANDEN) from None
    kontext.protokoll("create", kommentar, beschreibung="Verschlüsselter Kommentar zu einer Aufgabe")
    return kontext.quittung(task, comment=str(kommentar.pk))


@befehl(LABEL_UMSCHALTEN, recht=SEHEN)
def label_umschalten(kontext: Kontext) -> HandlerResult:
    """Label der Organisation an der Aufgabe an- oder abwählen; die Quittung sagt, ob es jetzt dran ist."""
    task = _aufgabe(kontext)
    label = kontext.hole(TaskLabel, kontext.inhalt["label"], meldung=LABEL_UNBEKANNT)
    dran = services.toggle_label(task, kontext.membership, label)
    kontext.protokoll("update", task, beschreibung=AUFGABE, label=str(label.pk), label_dran=dran)
    return kontext.quittung(task, label=str(label.pk), added=dran)


# =============================================================================
# Anhänge und Checkliste
# =============================================================================


@befehl(ANHANG_HOCHLADEN, recht=SEHEN)
def anhang_hochladen(kontext: Kontext) -> HandlerResult:
    """Datei an die Aufgabe hängen (Dokumente bis 20 MB, ``TaskAttachmentForm``); die Datei geht als Anlage mit."""
    task = _aufgabe(kontext)
    (datei,) = formulare.dateien(kontext, "file")
    form = TaskAttachmentForm({}, MultiValueDict({"file": [datei]}))
    formulare.pruefen(form)
    anhang = services.add_attachment(task, kontext.membership, form.save(commit=False), datei)
    kontext.protokoll("create", anhang, beschreibung="Anhang einer Aufgabe")
    return kontext.quittung(anhang, task=str(task.pk))


@befehl(ANHANG_ENTFERNEN, recht=SEHEN)
def anhang_entfernen(kontext: Kontext) -> HandlerResult:
    """Anhang samt Datei entfernen."""
    anhang = kontext.hole(
        TaskAttachment,
        kontext.inhalt["task_attachment"],
        meldung=ANHANG_UNBEKANNT,
        task__organization=kontext.organization,
    )
    task = _aufgabe(kontext, anhang.task_id)
    quittung = kontext.quittung(anhang, task=str(task.pk))
    kontext.protokoll("delete", anhang, beschreibung="Anhang einer Aufgabe")
    services.remove_attachment(task, kontext.membership, anhang)
    return quittung


def _punkt(kontext: Kontext) -> tuple[TaskChecklistItem, Task]:
    punkt: TaskChecklistItem = kontext.hole(
        TaskChecklistItem,
        kontext.inhalt["task_checklist_item"],
        meldung=PUNKT_UNBEKANNT,
        task__organization=kontext.organization,
    )
    return punkt, _aufgabe(kontext, punkt.task_id)


@befehl(PUNKT_ANLEGEN, recht=SEHEN)
def punkt_anlegen(kontext: Kontext) -> HandlerResult:
    """Punkt am Ende der Checkliste anhängen."""
    task = _aufgabe(kontext)
    form = TaskChecklistItemForm({"title": kontext.inhalt["title"]})
    formulare.pruefen(form)
    punkt = services.add_checklist_item(task, kontext.membership, form.save(commit=False))
    kontext.protokoll("create", punkt, beschreibung="Punkt der Checkliste einer Aufgabe")
    return kontext.quittung(punkt, task=str(task.pk))


@befehl(PUNKT_ABHAKEN, recht=SEHEN)
def punkt_abhaken(kontext: Kontext) -> HandlerResult:
    """Punkt abhaken oder wieder öffnen, je nach jetzigem Stand."""
    punkt, task = _punkt(kontext)
    services.toggle_checklist_item(task, kontext.membership, punkt)
    kontext.protokoll("update", punkt, beschreibung="Punkt der Checkliste einer Aufgabe", erledigt=punkt.is_completed)
    return kontext.quittung(punkt, task=str(task.pk), is_completed=punkt.is_completed)


@befehl(PUNKT_LOESCHEN, recht=SEHEN)
def punkt_loeschen(kontext: Kontext) -> HandlerResult:
    """Punkt aus der Checkliste löschen."""
    punkt, task = _punkt(kontext)
    quittung = kontext.quittung(punkt, task=str(task.pk))
    kontext.protokoll("delete", punkt, beschreibung="Punkt der Checkliste einer Aufgabe")
    services.delete_checklist_item(punkt)
    return quittung


@befehl(PUNKTE_ORDNEN, recht=SEHEN)
def punkte_ordnen(kontext: Kontext) -> HandlerResult:
    """Checkliste in die genannte Reihenfolge bringen; Punkte anderer Aufgaben bleiben unberührt."""
    task = _aufgabe(kontext)
    services.reorder_checklist(task, [str(kennung) for kennung in kontext.inhalt["order"]])
    kontext.protokoll("update", task, beschreibung=AUFGABE, checkliste="reihenfolge")
    return kontext.quittung(task)


# =============================================================================
# Labels der Organisation
# =============================================================================


@befehl(LABEL_ANLEGEN, recht=VERWALTEN)
def label_anlegen(kontext: Kontext) -> HandlerResult:
    """
    Label der Organisation anlegen; der Name ist in der Organisation eindeutig, auch in anderer Schreibweise (wie bei
    der Übernahme aus einer Datei, ``import_service``).
    """
    form = TaskLabelForm({"name": kontext.inhalt["name"], "color": kontext.inhalt.get("color", "blue")})
    formulare.pruefen(form)
    with transaction.atomic():
        # Der Name ist verschlüsselt (#1695): verglichen wird nach dem Laden, unter einer Sperre der Organisation,
        # damit zwei gleichzeitige Anlagen nicht beide durchkommen
        Organization.objects.select_for_update().filter(pk=kontext.organization.pk).exists()
        labels = TaskLabel.objects.filter(organization=kontext.organization)
        if filtern(labels, name__iexact=form.cleaned_data["name"]).exists():
            raise CommandError.rule(LABEL_DOPPELT, "name")
        label = services.save_label(kontext.organization, form.save(commit=False))
    kontext.protokoll("create", label, beschreibung="Label für Aufgaben", farbe=label.color)
    return kontext.quittung(label)


@befehl(LABEL_LOESCHEN, recht=VERWALTEN)
def label_loeschen(kontext: Kontext) -> HandlerResult:
    """Label löschen; an den Aufgaben fällt es weg."""
    label = kontext.hole(TaskLabel, kontext.inhalt["task_label"], meldung=LABEL_UNBEKANNT)
    quittung = kontext.quittung(label)
    kontext.protokoll("delete", label, beschreibung="Label für Aufgaben")
    services.delete_label(label)
    return quittung


# =============================================================================
# Übernehmen aus Protokoll und Datei
# =============================================================================


@befehl(AUS_PROTOKOLL, recht=ERSTELLEN)
def aus_protokoll(kontext: Kontext) -> HandlerResult:
    """
    Aufgaben aus Protokolleinträgen der Fraktionssitzungen (Art „Aufgabe“) anlegen. Schon übernommene, erledigte und
    nicht sichtbare Einträge fallen weg; die Quittung nennt die Zahl der neuen Aufgaben.
    """
    eintraege = [str(kennung) for kennung in kontext.inhalt["entries"]]
    angelegt = services.import_protocol_entries(kontext.organization, kontext.membership, eintraege)
    kontext.protokoll("create", kontext.organization, beschreibung="Aufgaben aus Protokolleinträgen", anzahl=angelegt)
    return kontext.quittung(kontext.organization, created=angelegt)


@befehl(IMPORTIEREN, recht=ERSTELLEN)
def importieren(kontext: Kontext) -> HandlerResult:
    """
    Aufgaben aus einer Datei (CSV, JSON, XML, auch Trello) anlegen oder ändern, nach der Regel von
    ``import_service``: bekannte Kennung ändert, gleicher Titel ist ein Duplikat. Die Quittung nennt nur Zahlen.
    """
    inhalt = kontext.inhalt
    try:
        _format, zeilen = import_service.parse_upload(str(inhalt["filename"]), str(inhalt["content"]).encode("utf-8"))
    except import_service.TaskImportError as fehler:
        # Nur der feste Satz der eigenen Ausnahme (siehe TaskImportError)
        raise CommandError.rule(str(fehler), "content") from None
    bericht = import_service.classify_rows(kontext.organization, kontext.membership, zeilen)
    import_service.apply_import(kontext.organization, kontext.membership, bericht)
    zahlen = {
        "total": bericht.total,
        "created": len(bericht.create),
        "updated": len(bericht.update),
        "skipped": len(bericht.skip),
        "failed": len(bericht.errors),
    }
    kontext.protokoll("create", kontext.organization, beschreibung="Aufgaben aus einer Datei", **zahlen)
    return kontext.quittung(kontext.organization, **zahlen)
