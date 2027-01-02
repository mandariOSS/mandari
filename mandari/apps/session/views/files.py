# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Datei-Upload und Anlagenverwaltung für das Session RIS (Issue #25).

Anlagen können an Vorlagen, Sitzungen und Tagesordnungspunkte gehängt
werden — jeweils mit Ö/NÖ-Kennzeichnung je Anlage.

Sicherheit:
- Nichtöffentliche Anlagen sind ausschließlich über die geschützte
  Download-View erreichbar (kein direktes Media-URL-Leak; /media/ blockt
  den Pfad session/files/).
- Upload/Ändern/Ersetzen/Löschen erfordern die Edit-Berechtigung des jeweiligen
  Elternobjekts (Vorlage: edit_papers, Sitzung: edit_meetings, TOP: tagesordnung.bearbeiten),
  NÖ-Downloads die entsprechende NÖ-Sichtberechtigung.
- Nichtöffentliche Anlagen und Ziele (NÖ-Vorlage, NÖ-Sitzung, NÖ-TOP, TOP einer NÖ-Sitzung)
  gibt es ohne NÖ-Sichtrecht nicht (404) – auch nicht für Bearbeitungsberechtigte.
- Den MIME-Typ bestimmt der Server aus der Endung, nie der Browser (``file_service``).

Fassungen (Issue #226): Ersetzen legt eine neue Fassung an, die bisherige bleibt im Verlauf
abrufbar – mit genau der Sichtbarkeit der Anlage. Gespeichert wird über
``file_version_service`` (Deduplizierung je Mandant über SHA-256). Die Datenschutz-Löschung
eines Inhalts braucht das Einstellungsrecht.

Jede Änderung ist ein Befehl (``apps/session/befehle/anlagen.py``, Issue #1589): Die Views laden die Anlage bzw. das
Ziel für Rechte und Rücksprung, lesen das Formular und rufen den Befehl auf; Dateien gehen als Anlage des Befehls mit.
"""

import hashlib
from pathlib import PurePosixPath
from typing import Any

from django.contrib import messages
from django.core.exceptions import PermissionDenied
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.views import View
from django.views.generic.base import ContextMixin

from apps.common.params import uuid_param

from .. import audit
from ..befehle import anlagen, ausfuehren
from ..models import (
    SessionAgendaItem,
    SessionFile,
    SessionFileBlob,
    SessionFileVersion,
    SessionMeeting,
    SessionPaper,
)
from ..permissions import SessionViewMixin
from ..services import file_service, file_version_service, office_pdf
from .nexturl import safe_next_url
from .paper_versions import protected_download
from .stufe import aus_post as stufe_aus_post

#: Meldungen, wenn eine Office-Anlage keine PDF-Fassung bekommt (Issue #1774)
OHNE_ANSICHT = (
    "Diese Anlage lässt sich nicht als PDF anzeigen. Vielleicht ist sie beschädigt oder mit einem Kennwort geschützt. "
    "Herunterladen können Sie sie über ihren Namen."
)
OHNE_ANSICHT_GERADE = (
    "Diese Anlage lässt sich gerade nicht als PDF anzeigen. Bitte versuchen Sie es später noch einmal oder laden Sie sie "
    "über ihren Namen herunter."
)

# =============================================================================
# HELPERS
# =============================================================================


#: Anlagen-Ziel → benötigtes Bearbeitungsrecht (ein TOP gehört zur Sitzung, auch mit verknüpfter Vorlage); wie im Befehl
TARGET_EDIT_PERMISSIONS = anlagen.ZIEL_RECHTE


def _resolve_target(view, target_type: str, target_id):
    """
    Zielobjekt (Vorlage/Sitzung/TOP) zum Hochladen laden: erst das Bearbeitungsrecht (403),
    dann mandantensicher und nach der Ö/NÖ-Regel (``visible_to``, sonst 404). Mit einem Geltungsbereich muss das
    Bearbeitungsrecht an genau diesem Objekt gelten (403, Issue #773).
    """
    permission = TARGET_EDIT_PERMISSIONS.get(target_type)
    if permission is None:
        raise Http404("Unbekannter Anlagen-Typ")
    if permission not in view.session_permissions.irgendwo_menge:
        raise PermissionDenied("Fehlende Berechtigung")
    if target_type == "paper":
        qs = SessionPaper.objects.filter(tenant=view.session_tenant)
    elif target_type == "meeting":
        qs = SessionMeeting.objects.filter(tenant=view.session_tenant)
    else:
        qs = SessionAgendaItem.objects.filter(meeting__tenant=view.session_tenant)
    # Ungültige Kennung wie unbekannte: 404 statt Serverfehler
    ziel = view.bezug(get_object_or_404(qs.visible_to(view.session_permissions), pk=uuid_param(target_id)))
    if permission not in view.session_permissions:
        raise PermissionDenied("Fehlende Berechtigung")
    return ziel


def _editable_file(view, file_id) -> SessionFile:
    """
    Anlage zum Ändern, Ersetzen oder Löschen laden: Bearbeitungsrecht des Elternobjekts (sonst 403),
    nichtöffentliche Anlage oder Anlage an einem NÖ-Objekt nur mit NÖ-Sichtrecht (sonst 404). Die öffentliche
    Fassung der Niederschrift ist keine gewöhnliche Anlage: Sie ändert nur der Ablauf der Niederschrift (403).
    """
    session_file = get_object_or_404(
        SessionFile.objects.select_related("paper", "meeting", "agenda_item__meeting"),
        pk=file_id,
        tenant=view.session_tenant,
    )
    view.bezug(session_file)
    if not anlagen.darf_bearbeiten(session_file, view.session_permissions):
        raise PermissionDenied("Fehlende Berechtigung")
    if not file_service.non_public_allowed(view.session_permissions, session_file):
        raise Http404("Anlage nicht gefunden")
    if file_service.is_public_protocol_file(session_file):
        raise PermissionDenied(file_service.PROTOCOL_FILE_MESSAGE)
    return session_file


def can_view_file(view, session_file: SessionFile) -> bool:
    """
    Prüft, ob die angemeldete Person eine Anlage sehen/herunterladen darf.

    Regeln (file_service.file_visible, dieselbe Prüfung nutzt die Sitzungsmappe), mit dem Zugriff der Anfrage
    (zentrale Prüfung, #773) – dieselbe Regel wie die Liste der Anlagen:
    - Basis-Sichtberechtigung des Elternobjekts (view_papers/view_meetings)
    - NÖ-Anlage oder NÖ-Elternobjekt: zusätzlich die NÖ-Berechtigung bzw. deren Geltungsbereich
    """
    if view.session_user is None:
        return False
    return file_service.file_visible(view.session_permissions, session_file)


def _download_changes(session_file: SessionFile, **extra) -> dict:
    """Angaben zum Download im Protokoll: Kennzeichen „nichtöffentlich“ (Issue #221), nie Inhalte."""
    changes = dict(extra)
    if file_service.is_non_public(session_file):
        changes["nichtoeffentlich"] = True
    return changes


def _redirect_to_parent(tenant_slug: str, session_file: SessionFile):
    """Nach einer Datei-Aktion zurück zur Detailseite des Elternobjekts."""
    if session_file.paper_id:
        return redirect("session:paper_detail", tenant_slug=tenant_slug, paper_id=session_file.paper_id)
    if session_file.agenda_item_id:
        return redirect(
            "session:meeting_detail",
            tenant_slug=tenant_slug,
            meeting_id=session_file.agenda_item.meeting_id,
        )
    if session_file.meeting_id:
        return redirect("session:meeting_detail", tenant_slug=tenant_slug, meeting_id=session_file.meeting_id)
    if file_service.is_application_file(session_file):
        return redirect(
            "session:application_detail", tenant_slug=tenant_slug, application_id=session_file.application_id
        )
    return redirect("session:dashboard", tenant_slug=tenant_slug)


# =============================================================================
# VIEWS
# =============================================================================


class FileUploadView(SessionViewMixin, View):
    """Mehrfach-Upload von Anlagen an Vorlage, Sitzung oder TOP."""

    http_method_names = ["post"]

    def post(self, request, tenant_slug):
        target_type = request.POST.get("target_type", "")
        target_id = request.POST.get("target_id", "")
        target = _resolve_target(self, target_type, target_id)

        uploads = request.FILES.getlist("files")
        if not uploads:
            messages.error(request, "Keine Dateien ausgewählt.")
            return self._redirect(tenant_slug, target_type, target)

        # Ein Befehl je Datei: Abgelehnte Dateien (Typ, Größe, Virenscan) überspringen, die übrigen gelten
        created = 0
        for uploaded in uploads:
            inhalt = {"target_type": target_type, "target": str(target.pk), **stufe_aus_post(request.POST)}
            ergebnis = _mit_datei(request, anlagen.HOCHLADEN, inhalt, uploaded)
            if ergebnis.quittung is not None:
                created += 1
                continue
            messages.error(request, ergebnis.meldung)
            if ergebnis.problem is not None and ergebnis.problem.kind == anlagen.FESTGESCHRIEBEN:
                # Während der Verarbeitung vorgelegt oder freigegeben: auch die übrigen Dateien nicht mehr
                break

        if created:
            messages.success(request, f"{created} Anlage{'n' if created != 1 else ''} hochgeladen.")
        return self._redirect(tenant_slug, target_type, target)

    def _redirect(self, tenant_slug, target_type, target):
        if target_type == "paper":
            return redirect("session:paper_detail", tenant_slug=tenant_slug, paper_id=target.pk)
        if target_type == "agenda_item":
            return redirect("session:meeting_detail", tenant_slug=tenant_slug, meeting_id=target.meeting_id)
        return redirect("session:meeting_detail", tenant_slug=tenant_slug, meeting_id=target.pk)


class FileDownloadView(SessionViewMixin, View):
    """
    Geschützte Auslieferung von Anlagen (kein direktes Media-URL-Leak). Mit ``?format=pdf`` zeigt der Browser die Anlage
    an: ein PDF selbst, eine Office-Datei mit ihrer PDF-Fassung (Issue #1774).
    """

    def get(self, request, tenant_slug, file_id):
        session_file = get_object_or_404(SessionFile, pk=file_id, tenant=self.session_tenant)

        if not can_view_file(self, session_file):
            raise PermissionDenied("Keine Berechtigung für diese Anlage")

        if request.GET.get("format") == "pdf" and session_file.hat_ansicht:
            return self._ansicht(tenant_slug, session_file)

        # Jeder Download ist ein Lesezugriff; nichtöffentliche sind gekennzeichnet (Issue #221)
        audit.log_event("download", session_file, changes=_download_changes(session_file))

        try:
            handle = session_file.file.open("rb")
        except (OSError, ValueError):  # fehlt im Speicher oder nicht lesbar (DateiNichtLesbarError)
            raise Http404("Datei nicht gefunden") from None

        return protected_download(handle, file_service.download_name(session_file))

    def _ansicht(self, tenant_slug, session_file: SessionFile):
        """Anlage als PDF im Browser; lässt sich die Office-Datei nicht umwandeln, zurück zur Liste mit einer Meldung."""
        name = file_service.download_name(session_file)
        try:
            if office_pdf.ist_office(session_file.name):
                handle: Any = office_pdf.oeffnen(session_file)
                name = f"{PurePosixPath(name).stem}.pdf"
            else:
                handle = session_file.file.open("rb")
        except office_pdf.KeinPdfError as fehler:
            messages.error(self.request, OHNE_ANSICHT_GERADE if fehler.voruebergehend else OHNE_ANSICHT)
            return _redirect_to_parent(tenant_slug, session_file)
        except (OSError, ValueError):
            raise Http404("Datei nicht gefunden") from None
        audit.log_event("download", session_file, changes=_download_changes(session_file, ansicht="PDF"))
        return protected_download(handle, name, inline=True)


class FileUpdateView(SessionViewMixin, View):
    """Ö/NÖ-Kennzeichnung und Namen einer Anlage ändern (mit Audit-Eintrag)."""

    http_method_names = ["post"]

    def post(self, request, tenant_slug, file_id):
        session_file = _editable_file(self, file_id)
        inhalt: dict[str, Any] = {"file": str(session_file.pk), **stufe_aus_post(request.POST)}
        if "name" in request.POST and request.POST["name"].strip():
            inhalt["name"] = request.POST["name"].strip()[:500]
        ergebnis = ausfuehren(request, anlagen.AENDERN, inhalt)
        if ergebnis.quittung is None:
            messages.error(request, ergebnis.meldung)
            return _redirect_to_parent(tenant_slug, session_file)
        messages.success(request, f"Anlage „{inhalt.get('name', session_file.name)}“ wurde aktualisiert.")
        return _redirect_to_parent(tenant_slug, session_file)


class FileReplaceView(SessionViewMixin, View):
    """Anlage durch eine neue Datei ersetzen (Versionierung + Audit)."""

    http_method_names = ["post"]

    def post(self, request, tenant_slug, file_id):
        session_file = _editable_file(self, file_id)
        uploaded = request.FILES.get("file")
        if not uploaded:
            messages.error(request, "Keine Datei ausgewählt.")
            return _redirect_to_parent(tenant_slug, session_file)
        ergebnis = _mit_datei(request, anlagen.ERSETZEN, {"file": str(session_file.pk)}, uploaded)
        if ergebnis.quittung is None:
            messages.error(request, ergebnis.meldung)
        elif not ergebnis.quittung.data["replaced"]:
            messages.info(request, "Die Datei gleicht der aktuellen Fassung – es wurde nichts geändert.")
        else:
            messages.success(
                request,
                f"Anlage wurde ersetzt (Version {ergebnis.quittung.data['version']}). "
                "Die bisherige Fassung bleibt im Verlauf abrufbar.",
            )
        return _redirect_to_parent(tenant_slug, session_file)


class FileDeleteView(SessionViewMixin, View):
    """Anlage löschen (Audit-Eintrag über delete-Signal)."""

    http_method_names = ["post"]

    def post(self, request, tenant_slug, file_id):
        session_file = _editable_file(self, file_id)
        response = _redirect_to_parent(tenant_slug, session_file)
        ergebnis = ausfuehren(request, anlagen.LOESCHEN, {"file": str(session_file.pk)})
        if ergebnis.quittung is None:
            messages.error(request, ergebnis.meldung)
        else:
            messages.success(self.request, f"Anlage „{session_file.name}“ wurde gelöscht.")
        return response


# =============================================================================
# FASSUNGEN EINER ANLAGE (Issue #226)
# =============================================================================


class _FileVersionMixin(SessionViewMixin, ContextMixin, View):
    """Anlage mandantengefiltert laden; Sichtbarkeit genau wie die Anlage selbst."""

    def get_visible_file(self, file_id):
        session_file = get_object_or_404(
            SessionFile.objects.select_related("paper", "meeting", "agenda_item__meeting"),
            pk=file_id,
            tenant=self.session_tenant,
        )
        if not can_view_file(self, session_file):
            raise PermissionDenied("Keine Berechtigung für diese Anlage")
        return self.bezug(session_file)


class FileVersionListView(_FileVersionMixin):
    """Verlauf einer Anlage: aktuelle und frühere Fassungen zum Herunterladen."""

    http_method_names = ["get"]

    def get(self, request, tenant_slug, file_id):
        session_file = self.get_visible_file(file_id)
        older = file_version_service.history(session_file)
        known = {version.number for version in older}
        # Fassungen aus nichtöffentlicher oder vertraulicher Zeit gibt es ohne NÖ-Sichtrecht bzw. außerhalb des Kreises
        # nicht, auch nicht ihren Namen
        vorbehalten = file_version_service.vorbehalten(self.session_permissions, session_file)
        older = [version for version in older if version.number not in vorbehalten]
        context = self.get_context_data(
            session_file=session_file,
            parent=file_service.file_parent(session_file),
            older_versions=older,
            # Bestand vor der Versionierung: frühere Nummern ohne gespeicherten Inhalt
            history_incomplete=any(number not in known for number in range(1, session_file.version)),
            purgeable=(
                file_version_service.purgeable_blob_ids(version.blob for version in older)
                if self.has_permission("manage_settings")
                else set()
            ),
        )
        return render(request, "session/neu/dateiversionen.html", context)


class FileVersionDownloadView(_FileVersionMixin):
    """Frühere Fassung einer Anlage herunterladen (protokolliert)."""

    http_method_names = ["get"]

    def get(self, request, tenant_slug, file_id, number):
        session_file = self.get_visible_file(file_id)
        version = get_object_or_404(
            SessionFileVersion.objects.select_related("blob"), session_file=session_file, number=number
        )
        # Abgelöst, während die Anlage oder ihr Elternobjekt nichtöffentlich (vertraulich) war: nur mit NÖ-Sichtrecht
        # (im Kreis), sonst wie nicht vorhanden – auch wenn die Anlage inzwischen freigegeben ist
        if version.number in file_version_service.vorbehalten(self.session_permissions, session_file):
            raise Http404("Fassung nicht gefunden")
        aus_noe_zeit = version.number in file_version_service.nur_mit_noe(session_file)
        handle = file_version_service.open_blob(version.blob)
        if handle is None:
            raise Http404("Der Inhalt dieser Fassung ist nicht mehr vorhanden.")
        changes = _download_changes(session_file, fassung=version.number)
        if aus_noe_zeit:
            changes["nichtoeffentlich"] = True
        audit.log_event("download", session_file, changes=changes)
        return protected_download(handle, file_service.blob_download_name(version.name, version.blob))


class FileContentPurgeView(SessionViewMixin, View):
    """
    Inhalt endgültig löschen (Datenschutz), auch aus gesicherten Fassungen – nur mit dem
    Einstellungsrecht, mit Grund und Audit-Eintrag. Nicht für den aktuellen Inhalt einer
    Anlage und nicht für die beschlossene Fassung (``file_version_service.purge_blocker``).
    """

    http_method_names = ["post"]
    permission_required = "manage_settings"

    def post(self, request, tenant_slug, blob_id):
        blob = get_object_or_404(SessionFileBlob, pk=blob_id, tenant=self.session_tenant)
        inhalt = {"blob": str(blob.pk), "reason": request.POST.get("reason", "")}
        ergebnis = ausfuehren(request, anlagen.INHALT_LOESCHEN, inhalt)
        if ergebnis.quittung is None:
            messages.error(request, ergebnis.meldung)
        else:
            messages.success(request, "Der Inhalt wurde endgültig gelöscht. Die Fassungen zeigen ihn als gelöscht an.")
        next_url = safe_next_url(request, tenant_slug)
        if next_url:
            return redirect(next_url)
        return redirect("session:dashboard", tenant_slug=tenant_slug)


def _mit_datei(request: Any, name: str, inhalt: dict[str, Any], uploaded: Any) -> Any:
    """Befehl mit einer hochgeladenen Datei als Anlage: Name, Größe und SHA-256 im Inhalt, die Datei daneben."""
    angabe, anlagen = dateiangabe(uploaded)
    return ausfuehren(request, name, {**inhalt, "upload": angabe}, anlagen=anlagen)


def dateiangabe(uploaded: Any) -> tuple[dict[str, Any], dict[str, Any]]:
    """Angabe ``upload`` eines Befehls zu einer hochgeladenen Datei und die Datei als Anlage je SHA-256."""
    digest = hashlib.sha256()
    size = 0
    uploaded.seek(0)
    for chunk in uploaded.chunks():
        digest.update(chunk)
        size += len(chunk)
    uploaded.seek(0)
    sha256 = digest.hexdigest()
    return {"name": uploaded.name or "anlage", "size": size, "sha256": sha256}, {sha256: uploaded}
