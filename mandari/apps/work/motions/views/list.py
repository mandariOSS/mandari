# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Motion/Antrag views for the Work module.
"""

import logging
from datetime import date
from typing import Any

from django.contrib import messages
from django.core.exceptions import PermissionDenied
from django.core.paginator import Paginator
from django.db.models import Count, Q, QuerySet
from django.http import Http404, JsonResponse
from django.shortcuts import get_object_or_404, redirect
from django.urls import reverse
from django.utils import timezone
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.generic import TemplateView, View

logger = logging.getLogger("apps.work.motions")

from apps.common.feldverschluesselung import sortiert, treffer_im_speicher
from apps.common.mixins import WorkViewMixin
from apps.common.next_url import safe_next_url
from apps.work.befehle import antrag_freigaben, ausfuehren
from apps.work.rahmen import NeueVorlageMixin
from apps.work.ris import wissensbasis
from apps.work.stats_text import documents_sentence, documents_sentence_links

from .. import ablage, freigaben
from ..administration_feedback import fill_references
from ..models import (
    DocumentFolder,
    FolderGuestShare,
    Motion,
    MotionType,
)
from ._helpers import (
    _can_manage_folder,
    _flatten_folder_tree,
    _get_org_folder_or_404,
    _share_download_response,
    befehl_fehler,
    kennungen,
)

# Platzhalter-UUID in Ordner-URLs, die das Frontend clientseitig durch die echte ID ersetzt
FOLDER_URL_PLACEHOLDER = "00000000-0000-0000-0000-000000000000"


def _spalten_mit_wert(motions: list[Motion]) -> dict[str, bool]:
    """Welche Zusatzspalten der neuen Dokumentenliste auf dieser Seite mindestens einen Wert haben (Issue #951)."""
    return {
        "federfuehrung": any(m.responsible_id for m in motions),
        "frist": any(m.due_date for m in motions),
        "themen": any(m.topics.all() for m in motions),
        "checkliste": any(m.checklist_progress["total"] for m in motions),
    }


def _stand_nach_status(visible: QuerySet[Motion], today: date) -> dict[str, int]:
    """
    Zahlen für den Satz über der Liste in einer Abfrage statt in sechs: je Status die Dokumente und davon die mit
    überschrittener Frist. ``order_by()`` leert die Meta-Sortierung, sonst zerfiele die Gruppierung.
    """
    zeilen = list(
        visible.order_by()
        .values("status")
        .annotate(n=Count("id", distinct=True), frist=Count("id", distinct=True, filter=Q(due_date__lt=today)))
    )
    je_status = {zeile["status"]: zeile["n"] for zeile in zeilen}
    return {
        "total": sum(je_status.values()),
        "draft": je_status.get("draft", 0),
        "submitted": je_status.get("submitted", 0),
        "completed": je_status.get("completed", 0) + je_status.get("adopted", 0),
        "in_consultation": je_status.get("at_admin", 0) + je_status.get("on_agenda", 0),
        "overdue": sum(zeile["frist"] for zeile in zeilen if zeile["status"] not in Motion.CLOSED_STATUSES),
    }


def _ablage_kontext(context: dict[str, Any], membership: Any, flattened: list[Any], seite: int) -> None:
    """
    Angaben für die Ablage wie in einem Cloud-Speicher (Issue #1820): Aktionen je Zeile, Unterordner des geöffneten
    Ordners oben in der Liste (nur auf Seite 1 und ohne Suche oder Filter), der Ordnerbaum für Verschieben und Ziehen.
    """
    gesperrt = ablage.gesperrte_ordner(flattened)
    ablage.Zeilenaktionen(membership, gesperrt).anheften([row["motion"] for row in context["motion_rows"]])
    ordner_teilen = membership.has_permission("guests.manage") or membership.has_permission("motions.share")
    for eintrag in context["folder_entries"]:
        eintrag["locked"] = eintrag["folder"].id in gesperrt
        eintrag["can_share"] = eintrag["can_manage"] and ordner_teilen and not eintrag["locked"]
    context["ordner_mit_organisationen"] = membership.has_permission("motions.share")
    aktuell = context["current_folder"]
    context["aktueller_eintrag"] = next(
        (
            eintrag
            for eintrag in context["folder_entries"]
            if aktuell is not None and eintrag["folder"].id == aktuell.id
        ),
        None,
    )
    alle_unterordner = ablage.unterordner(aktuell, context["folder_entries"])
    context["hat_unterordner"] = bool(alle_unterordner)
    zeigen = seite == 1 and not context["mit_unterordnern"]
    context["unterordner"] = alle_unterordner if zeigen else []
    config = context["document_manager_config"]
    config["folders"] = ablage.ordner_daten(context["folder_entries"], gesperrt)
    config["documents"] = [str(row["motion"].id) for row in context["motion_rows"]]


class MotionListView(NeueVorlageMixin, WorkViewMixin, TemplateView):
    """List of documents (formerly motions)."""

    template_name = "work/motions/list.html"
    neue_vorlage = "work/motions/neu/liste.html"
    permission_required = "motions.view"

    def get_context_data(self, **kwargs):
        from apps.tenants.models import Membership, Topic

        context = super().get_context_data(**kwargs)
        context["active_nav"] = "documents"

        # Grundmenge: nur Dokumente, die das Mitglied sehen darf. Liste,
        # Änderungsanträge, Kacheln und Ordner-Zähler rechnen über dieselbe Menge.
        visible = Motion.visible_to(self.membership)
        motions = visible

        # Ordner (?ordner=<id>) wie in einem Cloud-Speicher (Issue #1820): die eigenen Dokumente des Ordners; Suche,
        # Filter und ?unterordner=1 erfassen auch alle Unterordner. Die bisherige Vorlage hat weder Unterordner noch
        # den Schalter und zeigt deshalb weiter den ganzen Teilbaum. Fremde/ungültige Ordner → 404 (Org-Grenze).
        current_folder = None
        subtree_ids: list[Any] | None = None
        folder_param = self.request.GET.get("ordner")
        context["mit_unterordnern"] = not self.neue_ansicht() or ablage.mit_unterordnern(self.request.GET)
        if folder_param:
            current_folder = _get_org_folder_or_404(self.organization, folder_param, self.membership)
            subtree_ids = [current_folder.id]
            if context["mit_unterordnern"]:
                subtree_ids += [f.id for f in current_folder.get_descendants()]
            motions = motions.filter(folder_id__in=subtree_ids)
        context["current_folder"] = current_folder
        context["folder_breadcrumbs"] = current_folder.get_ancestors() if current_folder else []

        # Filter by status (Mehrfachauswahl möglich: ?status=a&status=b)
        statuses = [s for s in self.request.GET.getlist("status") if s]
        if statuses:
            motions = motions.filter(status__in=statuses)
            context["selected_status"] = statuses[0]
            context["selected_statuses"] = statuses

        # Filter by type
        motion_type = self.request.GET.get("type")
        if motion_type:
            motions = motions.filter(motion_type=motion_type)
            context["selected_type"] = motion_type

        # Filter by topic
        topic_id = self.request.GET.get("thema")
        if topic_id:
            motions = motions.filter(topics__id=topic_id)
            context["selected_topic"] = topic_id

        # Filter by responsible ("me" oder Membership-ID)
        responsible = self.request.GET.get("verantwortlich")
        if responsible == "me":
            motions = motions.filter(responsible=self.membership)
            context["selected_responsible"] = "me"
        elif responsible:
            motions = motions.filter(responsible__id=responsible)
            context["selected_responsible"] = responsible

        # Search
        search = self.request.GET.get("q", "").strip()
        if search:
            # Die Zusammenfassung ist verschlüsselt (#1695): im Speicher suchen
            motions = motions.filter(pk__in=treffer_im_speicher(motions, search, "title", "summary"))
            context["search_query"] = search

        # Filter by author (only own motions)
        if self.request.GET.get("mine") == "1":
            motions = motions.filter(author=self.membership)
            context["filter_mine"] = True

        # Order
        order = self.request.GET.get("order", "-updated_at")
        # Nicht nach Titel: Er ist verschlüsselt (#1695), die Datenbank sortierte nach Geheimtext
        if order in ["-updated_at", "-created_at", "due_date"]:
            motions = motions.order_by(order)

        motions = motions.distinct()

        # Select/prefetch related for tracker, chips and progress columns
        related = (
            "author__user",
            "responsible__user",
            "document_type",
            "template",
            "session_application__tenant",
            "remote_submission",
        )
        prefetches = ("topics", "checklist_items", "approvals")

        # Hauptanträge paginieren, Änderungsanträge (parent_motion) unter
        # ihrem Hauptantrag eingerückt anzeigen; Drucksachennummer der Verwaltung (Issue #316).
        # Steht der Bezugsantrag nicht in der Liste (nicht sichtbar oder ausgefiltert), erscheint
        # der Änderungsantrag als eigener Eintrag (Issue #616).
        parents = (
            motions.filter(Q(parent_motion__isnull=True) | ~Q(parent_motion__in=motions.values("pk")))
            .select_related(*related)
            .prefetch_related(*prefetches)
        )

        paginator = Paginator(parents, 20)
        page = self.request.GET.get("page", 1)
        page_obj = paginator.get_page(page)
        context["motions"] = page_obj
        context["paginator"] = paginator

        # Kinder der Seite laden und gruppiert anhängen. Im geöffneten Ordner der neuen Ansicht (Issue #1820) ohne die
        # Änderungsanträge, die selbst in einem anderen Ordner liegen; ohne eigenen Ordner gehören sie zu ihrem
        # Hauptantrag. Die bisherige Ansicht zeigt wie vorher alle sichtbaren.
        kinder = visible.filter(parent_motion__in=list(page_obj))
        if subtree_ids is not None and self.neue_ansicht():
            kinder = kinder.filter(Q(folder_id__in=subtree_ids) | Q(folder__isnull=True))
        amendments = list(kinder.select_related(*related).prefetch_related(*prefetches).order_by("-updated_at"))
        amendments_by_parent = {}
        for amendment in amendments:
            amendments_by_parent.setdefault(amendment.parent_motion_id, []).append(amendment)

        # Drucksachennummern der Verwaltung für die ganze Seite: eine Abfrage an Session, Einreichungen bei einer
        # anderen Installation aus dem abgerufenen Stand (verschlüsselt, Issues #316, #542, #1590)
        fill_references([*page_obj, *amendments], self.organization)

        motion_rows = []
        for motion in page_obj:
            motion_rows.append({"motion": motion, "is_amendment": False})
            for amendment in amendments_by_parent.get(motion.id, []):
                motion_rows.append({"motion": amendment, "is_amendment": True})
        context["motion_rows"] = motion_rows
        if self.neue_ansicht():
            # Neue Liste (#951): Spalten ohne einen einzigen Wert auf der Seite entfallen (nutzt die Prefetches)
            context["spalten"] = _spalten_mit_wert([row["motion"] for row in motion_rows])

        # Statistik über dieselbe sichtbare Menge wie Liste und Ordner-Zähler
        context["stats"] = _stand_nach_status(visible, timezone.localdate())
        # Zahlen im Satz statt als Zählerkacheln (Issue #851); im neuen Rahmen führt jede Zahl in die gefilterte
        # Liste (Issue #1492)
        context["stats_sentence"] = documents_sentence(context["stats"])
        context["stats_satz"] = documents_sentence_links(
            context["stats"], reverse("work:documents", kwargs={"org_slug": self.organization.slug})
        )

        # Filter out 'deleted' from visible status choices
        context["status_choices"] = [(value, label) for value, label in Motion.STATUS_CHOICES if value != "deleted"]
        context["type_choices"] = Motion.LEGACY_TYPE_CHOICES

        # Also get custom document types for this organization
        context["document_types"] = MotionType.objects.filter(organization=self.organization, is_active=True).order_by(
            "sort_order", "created_at"
        )

        # Filter-Dropdowns: Themen und Mitglieder der Organisation
        context["org_topics"] = Topic.objects.filter(organization=self.organization)
        context["org_members"] = sortiert(
            Membership.objects.filter(organization=self.organization, is_active=True).select_related("user"),
            "user__first_name",
            "user__last_name",
        )

        # === Ordner-Spalte ===
        # Zähler sichtbarkeitsabhängig: nur Dokumente, die der aktuelle
        # Nutzer sehen darf (Ordner machen nichts sichtbar!)
        # order_by() leert die Meta-Sortierung (-updated_at), sonst wandert
        # updated_at ins GROUP BY und die Zähler zerfallen in Einzelgruppen
        direct_counts = {
            row["folder"]: row["n"]
            for row in visible.order_by().values("folder").annotate(n=Count("id", distinct=True))
        }

        flattened = _flatten_folder_tree(self.organization, self.membership)

        # Teilbaum-Summen: Kinder vor Eltern aggregieren (Vorordnung rückwärts)
        totals = {folder.id: direct_counts.get(folder.id, 0) for folder, _ in flattened}
        for folder, _depth in reversed(flattened):
            if folder.parent_id in totals:
                totals[folder.parent_id] += totals[folder.id]

        context["folder_entries"] = [
            {
                "folder": folder,
                "depth": depth,
                "indent": (depth - 1) * 14,
                "count": totals[folder.id],
                "can_manage": _can_manage_folder(self.membership, folder),
            }
            for folder, depth in flattened
        ]
        context["root_document_count"] = visible.count()
        context["can_create_folder"] = self.membership.has_permission("motions.create")
        context["folder_color_choices"] = DocumentFolder.COLOR_CHOICES
        # Schalter „Als Quelle für Entwürfe freigeben“ nur mit zugelassenem KI-Endpunkt (Wissensbasis, #1488)
        context["ki_quellen_zugelassen"] = wissensbasis.zugelassen(self.organization)
        # Ohne Zulassung bleibt der Schalter, solange ein Ordner freigegeben ist: Die Freigabe lässt sich zurücknehmen
        context["ki_quellen_moeglich"] = context["ki_quellen_zugelassen"] or any(
            eintrag["folder"].ki_quelle for eintrag in context["folder_entries"]
        )
        # Freigaben an andere Organisationen (Issue #582): „Mit uns geteilt“ und den geöffneten Ordner teilen
        from apps.work.befehle.antrag_freigaben import ordner_verwalten_erlaubt

        from .. import organisationsfreigaben
        from ..models import OrganizationShare

        context["zeige_mit_uns_geteilt"] = organisationsfreigaben.verwaltet(self.membership) or (
            OrganizationShare.objects.active().fuer(self.membership).exists()
        )
        context["ordner_teilen_erlaubt"] = bool(
            current_folder is not None
            and not current_folder.is_sworn_in_only()
            and self.membership.has_permission("motions.share")
            and ordner_verwalten_erlaubt(self.membership, current_folder)
        )

        # Aktive Filter (ohne ordner/page/unterordner) für Ordner-Links erhalten
        preserved = self.request.GET.copy()
        preserved.pop("ordner", None)
        preserved.pop("page", None)
        preserved.pop("unterordner", None)
        context["filter_query"] = preserved.urlencode()

        # Konfiguration der Alpine-Komponente `documentManager` (frontend/alpine/document-manager.ts),
        # geht per json_script ins Template; die Ordner-URLs tragen eine Platzhalter-UUID.
        org_kwargs = {"org_slug": self.organization.slug}
        folder_kwargs = {**org_kwargs, "folder_id": FOLDER_URL_PLACEHOLDER}
        context["document_manager_config"] = {
            "currentFolderId": str(current_folder.id) if current_folder else "",
            "urls": {
                "folderCreate": reverse("work:document_folder_create", kwargs=org_kwargs),
                "folderUpdate": reverse("work:document_folder_update", kwargs=folder_kwargs),
                "folderDelete": reverse("work:document_folder_delete", kwargs=folder_kwargs),
                "moveToFolder": reverse("work:document_move_to_folder", kwargs=org_kwargs),
                "trashSelected": reverse("work:document_trash_selected", kwargs=org_kwargs),
                "shareDialog": reverse(
                    "work:document_share_dialog", kwargs={**org_kwargs, "motion_id": FOLDER_URL_PLACEHOLDER}
                ),
                "folderShareDialog": reverse("work:document_folder_share_dialog", kwargs=folder_kwargs),
            },
        }
        _ablage_kontext(context, self.membership, flattened, page_obj.number)

        return context


class DocumentFolderCreateView(WorkViewMixin, View):
    """Neuen Dokumentordner anlegen (im aktuell gewählten Ordner, Befehl ``work.folder.create``)."""

    permission_required = "motions.create"

    def post(self, request, *args, **kwargs):
        parent_id = request.POST.get("parent", "").strip()
        inhalt: dict[str, Any] = {"name": request.POST.get("name", "").strip()}
        if parent_id:
            inhalt["parent"] = parent_id
        color = request.POST.get("color", "").strip()
        if color in dict(DocumentFolder.COLOR_CHOICES):
            inhalt["color"] = color

        list_url = reverse("work:documents", kwargs={"org_slug": self.organization.slug})
        ergebnis = ausfuehren(request, antrag_freigaben.ORDNER_ANLEGEN, inhalt)
        if not ergebnis.ok:
            _ordner_unbekannt(ergebnis)
            messages.error(request, ergebnis.meldung)
            # Zurück in den Ordner, aus dem angelegt wurde; nur eine gültige Kennung kommt in die Adresse
            oben = kennungen([parent_id])
            return redirect(f"{list_url}?ordner={oben[0]}" if oben else list_url)

        folder = DocumentFolder.objects.get(pk=ergebnis.quittung.reference)
        messages.success(request, f"Ordner '{folder.name}' erstellt.")
        return redirect(f"{list_url}?ordner={folder.id}")


def _ordner_unbekannt(ergebnis: Any) -> None:
    """Ordner nicht sichtbar oder fremd: 404 wie bisher; fehlendes Recht am Ordner: 403."""
    problem = ergebnis.problem
    if problem is not None and problem.status == 404:
        raise Http404(ergebnis.meldung)
    if problem is not None and problem.status == 403:
        raise PermissionDenied(ergebnis.meldung)


class DocumentFolderUpdateView(WorkViewMixin, View):
    """Ordner umbenennen, Farbe ändern oder verschieben ("Verschieben nach", Befehl ``work.folder.update``)."""

    permission_required = ["motions.create", "organization.edit"]
    permission_require_all = False

    def post(self, request, *args, **kwargs):
        folder_id = str(kwargs.get("folder_id"))
        inhalt: dict[str, Any] = {"folder": folder_id}
        name = request.POST.get("name", "").strip()
        if name:
            inhalt["name"] = name
        # Ohne Feld bleibt die Farbe (Verschieben sendet nur das Ziel, Issue #1820); leer = keine Farbe, unbekannte
        # Farben ändern nichts
        if "color" in request.POST:
            color = request.POST.get("color", "").strip()
            if color in dict(DocumentFolder.COLOR_CHOICES) or color == "":
                inhalt["color"] = color
        # Verschieben: "" = Wurzelebene, sonst Ziel-Ordner der Organisation
        if "parent" in request.POST:
            inhalt["parent"] = request.POST.get("parent", "").strip() or None

        list_url = reverse("work:documents", kwargs={"org_slug": self.organization.slug})
        # Die Kennung stammt aus der Adresse (<uuid:…>); das Ziel bleibt trotzdem nachweislich auf dem eigenen Host
        # Verschieben per Ziehen oder Dialog (Issue #1820) führt mit ``next`` zurück auf die Seite, von der es kam
        back_url = safe_next_url(
            request, request.POST.get("next") or f"{list_url}?ordner={folder_id}", fallback=list_url
        )
        ergebnis = ausfuehren(request, antrag_freigaben.ORDNER_AENDERN, inhalt)
        if not ergebnis.ok:
            _ordner_unbekannt(ergebnis)
            messages.error(request, ergebnis.meldung)
            return redirect(back_url)

        folder = DocumentFolder.objects.get(pk=folder_id)
        # Wissensbasis (#1488): nur wenn der Dialog den Schalter angeboten hat, sonst bleibt die Freigabe, wie sie ist
        if request.POST.get("ki_quelle_angezeigt") == "1":
            gewuenscht = request.POST.get("ki_quelle") == "on"
            if folder.ki_quelle != gewuenscht:
                quelle = ausfuehren(
                    request, antrag_freigaben.ORDNER_KI_QUELLE, {"folder": folder_id, "source": gewuenscht}
                )
                if not quelle.ok:
                    messages.error(request, quelle.meldung)
                    return redirect(back_url)
        messages.success(request, f"Ordner '{folder.name}' aktualisiert.")
        return redirect(back_url)


class DocumentFolderDeleteView(WorkViewMixin, View):
    """
    Ordner löschen: Inhalte (Dokumente + Unterordner) wandern zum
    übergeordneten Ordner bzw. zur Wurzel "Alle Dokumente" (Befehl ``work.folder.delete``).
    """

    permission_required = ["motions.create", "organization.edit"]
    permission_require_all = False

    def post(self, request, *args, **kwargs):
        folder = _get_org_folder_or_404(self.organization, kwargs.get("folder_id"), self.membership)
        parent = folder.parent
        name = folder.name
        ergebnis = ausfuehren(request, antrag_freigaben.ORDNER_LOESCHEN, {"folder": str(folder.id)})
        if not ergebnis.ok:
            _ordner_unbekannt(ergebnis)
            messages.error(request, ergebnis.meldung)
            return redirect(reverse("work:documents", kwargs={"org_slug": self.organization.slug}))

        target = parent.name if parent else "Alle Dokumente"
        messages.success(request, f"Ordner '{name}' gelöscht. Inhalte wurden nach '{target}' verschoben.")

        list_url = reverse("work:documents", kwargs={"org_slug": self.organization.slug})
        zurueck = f"{list_url}?ordner={parent.id}" if parent else list_url
        # Aus dem Menü eines anderen Ordners (Issue #1820) bleibt die Liste, wo sie war
        return redirect(safe_next_url(request, request.POST.get("next"), fallback=zurueck))


class FolderGuestShareUpdateView(WorkViewMixin, View):
    """
    Ordner für einen Nutzer (insbesondere Gast) freigeben (Befehl ``work.foldershare.save``).

    Die Freigabe gilt rekursiv für alle Unterordner — auch künftig
    hinzukommende — und erfasst dort die organisationsweiten und geteilten
    Dokumente der freigebenden Person, nie private (FolderGuestShare,
    Motion._folder_share_applies, Issue #582).
    """

    permission_required = ["guests.manage", "motions.share"]
    permission_require_all = False

    def post(self, request, *args, **kwargs):
        folder = _get_org_folder_or_404(self.organization, kwargs.get("folder_id"), self.membership)
        email = request.POST.get("email", "").strip()
        level = request.POST.get("level", "view")
        if level not in dict(FolderGuestShare.LEVEL_CHOICES):
            level = "view"
        inhalt = {"folder": str(folder.id), "email": email, "level": level, **freigaben.download_update(request.POST)}

        ergebnis = ausfuehren(request, antrag_freigaben.ORDNERFREIGABE_SPEICHERN, inhalt)
        if not ergebnis.ok:
            problem = ergebnis.problem
            if problem is not None and problem.kind == antrag_freigaben.KEIN_MITGLIED_ART:
                # Eine Antwort für alle anderen Adressen (wie MotionShareUpdateView)
                return JsonResponse(
                    {"error": f"'{email}' ist kein Mitglied bzw. Gast dieser Organisation."}, status=400
                )
            return befehl_fehler(ergebnis)

        if request.headers.get("X-Requested-With") == "XMLHttpRequest":
            return JsonResponse({"success": True})
        messages.success(request, f"Ordner '{folder.name}' für {email} freigegeben.")
        list_url = reverse("work:documents", kwargs={"org_slug": self.organization.slug})
        return redirect(f"{list_url}?ordner={folder.id}")


class FolderGuestShareRemoveView(WorkViewMixin, View):
    """Ordner-Freigabe entziehen (Befehl ``work.foldershare.delete``)."""

    permission_required = ["guests.manage", "motions.share"]
    permission_require_all = False

    def post(self, request, *args, **kwargs):
        share = get_object_or_404(
            FolderGuestShare.objects.select_related("folder"),
            id=kwargs.get("share_id"),
            folder__organization=self.organization,
        )
        folder = share.folder
        ergebnis = ausfuehren(request, antrag_freigaben.ORDNERFREIGABE_ENTZIEHEN, {"share": str(share.id)})
        if not ergebnis.ok:
            return befehl_fehler(ergebnis)

        if request.headers.get("X-Requested-With") == "XMLHttpRequest":
            return JsonResponse({"success": True})
        messages.success(request, f"Ordner-Freigabe für '{folder.name}' entfernt.")
        next_url = request.POST.get("next", "")
        if next_url.startswith(f"/work/{self.organization.slug}/") and url_has_allowed_host_and_scheme(
            next_url, allowed_hosts=None
        ):
            return redirect(next_url)
        list_url = reverse("work:documents", kwargs={"org_slug": self.organization.slug})
        return redirect(f"{list_url}?ordner={folder.id}")


class FolderGuestShareDownloadView(WorkViewMixin, View):
    """„Herunterladen erlauben“ einer Ordner-Freigabe an- oder abschalten (Issue #582); Rechte wie beim Entziehen."""

    permission_required = ["guests.manage", "motions.share"]
    permission_require_all = False

    def post(self, request, *args, **kwargs):
        inhalt = {
            "share": str(kwargs.get("share_id")),
            "allow_download": freigaben.download_choice(request.POST, default=False),
        }
        ergebnis = ausfuehren(request, antrag_freigaben.ORDNERFREIGABE_AENDERN, inhalt)
        if not ergebnis.ok:
            if ergebnis.problem is not None and ergebnis.problem.status == 404:
                raise Http404(ergebnis.meldung)
            return befehl_fehler(ergebnis)
        return _share_download_response(request, self.organization, bool(ergebnis.quittung.data.get("allow_download")))


class MotionFolderMoveView(WorkViewMixin, View):
    """
    Dokumente in einen Ordner verschieben (einzeln oder Mehrfachauswahl, Befehl ``work.document.move_selection``).

    Verschoben werden nur Dokumente, die der Nutzer bearbeiten darf —
    die Sichtbarkeit der Dokumente ändert sich dadurch NICHT. In einen für
    Gäste freigegebenen Ordner verschiebt nur, wer das Dokument freigeben darf
    (das Verschieben erweitert dort den Kreis der Lesenden).
    """

    permission_required = "motions.edit"

    def post(self, request, *args, **kwargs):
        folder_id = request.POST.get("folder", "").strip()
        folder = _get_org_folder_or_404(self.organization, folder_id, self.membership) if folder_id else None
        inhalt = {
            "documents": kennungen(request.POST.getlist("motion_ids")),
            "folder": str(folder.id) if folder else None,
        }
        ergebnis = ausfuehren(request, antrag_freigaben.AUSWAHL_VERSCHIEBEN, inhalt)
        if not ergebnis.ok:
            if request.headers.get("X-Requested-With") == "XMLHttpRequest":
                return befehl_fehler(ergebnis)
            messages.error(request, ergebnis.meldung)
            return redirect(reverse("work:documents", kwargs={"org_slug": self.organization.slug}))
        moved = int(ergebnis.quittung.data.get("moved", 0))

        if request.headers.get("X-Requested-With") == "XMLHttpRequest":
            # Meldung für die neu geladene Liste (Issue #1820): verschoben und abgelehnt getrennt
            target = folder.name if folder else "Alle Dokumente"
            denied = len(inhalt["documents"]) - moved
            satz = f"{moved} Dokument{'' if moved == 1 else 'e'} nach „{target}“ verschoben." if moved else ""
            if denied:
                satz += f" {denied} Dokument{'' if denied == 1 else 'e'} {'darf' if denied == 1 else 'dürfen'} Sie nicht dorthin verschieben."
            (messages.success if moved else messages.error)(request, satz.strip())
            return JsonResponse({"success": True, "moved": moved, "denied": denied})

        target = folder.name if folder else "Alle Dokumente"
        messages.success(request, f"{moved} Dokument(e) nach '{target}' verschoben.")
        list_url = reverse("work:documents", kwargs={"org_slug": self.organization.slug})
        return redirect(f"{list_url}?ordner={folder.id}" if folder else list_url)
