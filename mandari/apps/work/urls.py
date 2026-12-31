# SPDX-License-Identifier: AGPL-3.0-or-later
"""
URL configuration for the Work module.

All URLs are prefixed with /work/<org_slug>/
"""

from django.urls import path
from django.views.generic import RedirectView

from apps.work.dashboard import views as dashboard_views
from apps.work.e2e import views as e2e_views
from apps.work.faction import views as faction_views
from apps.work.meetings import views as meetings_views
from apps.work.meetings.views import session_invitations as session_invitation_views
from apps.work.motions import views as motions_views
from apps.work.notifications import abbestellen_views, geraet_views
from apps.work.notifications import views as notifications_views
from apps.work.organization import views as organization_views
from apps.work.organization.mandate import eigene_mandate
from apps.work.ris import views as ris_views
from apps.work.suche import views as suche_views
from apps.work.support import views as support_views
from apps.work.tasks import views as tasks_views
from apps.work.termine import abgleich_views, gast_views, umfrage_views
from apps.work.termine import views as termine_views
from apps.work.website import views as website_views

app_name = "work"


def _work_root_redirect(request):
    """
    /work/ ohne Org-Slug: eingeloggte Nutzer zur eigenen Organisation, ohne Organisation
    zum eigenen Mandat, alle anderen zum Login (mit Rücksprung hierher).
    """
    from django.shortcuts import redirect

    if request.user.is_authenticated:
        from apps.tenants import demo

        membership = (
            request.user.memberships.filter(is_active=True, organization__is_active=True)
            .exclude(demo.abgelaufen_q(prefix="organization__"))
            .select_related("organization")
            .first()
        )
        if membership:
            return redirect("work:dashboard", org_slug=membership.organization.slug)
        # Nur noch eine Mitgliedschaft im Auslauf „Nur Lesen“ (Issue #1237): zu deren Auslauf-Seite
        expiring = (
            request.user.memberships.filter(
                is_active=False, is_guest=False, deletion_scheduled_at__isnull=False, organization__is_active=True
            )
            .select_related("organization")
            .first()
        )
        if expiring:
            return redirect("work:membership_expiry", org_slug=expiring.organization.slug)
        # Nur noch eine abgelaufene Demo-Organisation (Issue #1406): Hinweis, die Seite meldet ab
        if demo.abgelaufene_demo_fuer(request.user) is not None:
            return redirect("accounts:demo_abgelaufen")
        # Mandatskonto ohne Fraktion in Work (Issue #152)
        return redirect(eigene_mandate(request.user)["start_url"] or "/insight/")
    return redirect("/accounts/login/?next=/work/")


urlpatterns = [
    # /work/ ohne Slug -> eigene Organisation bzw. Login
    path("", _work_root_redirect, name="root"),
    # Eingangsbestätigung einer Einreichung per E-Mail durch die Verwaltung (Issue #580) –
    # signiertes Token, ohne Anmeldung; zweites Segment ist kein Organisationspfad
    path(
        "eingang/bestaetigen/<str:token>/",
        motions_views.SubmissionConfirmView.as_view(),
        name="submission_confirm",
    ),
    # Terminumfrage für Gäste ohne Konto (Issue #1489) – Token, ohne Anmeldung; zweites Segment ist kein
    # Organisationspfad
    path("umfrage/antworten/<str:token>/", gast_views.UmfrageGastView.as_view(), name="umfrage_gast"),
    path(
        "umfrage/meine-antwort/<str:token>/",
        gast_views.UmfrageGastAntwortView.as_view(),
        name="umfrage_gast_antwort",
    ),
    # E-Mails zu Benachrichtigungen abbestellen (Issue #1987) – Token, ohne Anmeldung; zweites Segment ist kein
    # Organisationspfad
    path(
        "benachrichtigungen/abbestellen/<str:token>/",
        abbestellen_views.BenachrichtigungAbbestellenView.as_view(),
        name="benachrichtigung_abbestellen",
    ),
    # Dashboard
    path("<slug:org_slug>/", dashboard_views.DashboardView.as_view(), name="dashboard"),
    path(
        "<slug:org_slug>/dashboard/",
        dashboard_views.DashboardView.as_view(),
        name="dashboard_explicit",
    ),
    path(
        "<slug:org_slug>/start/hinweis/zwei-faktor-spaeter/",
        dashboard_views.ZweiFaktorHinweisSpaeterView.as_view(),
        name="two_factor_hint_later",
    ),
    # Kalender: eigener Bereich mit allen Terminen (Issue #1548, vorher /meetings/calendar/ unter „Sitzungen“)
    path("<slug:org_slug>/kalender/", meetings_views.MeetingCalendarView.as_view(), name="meetings_calendar"),
    path(
        "<slug:org_slug>/kalender/eintraege/",
        meetings_views.MeetingCalendarEventsView.as_view(),
        name="meetings_calendar_events",
    ),
    # Bisherige Adresse (Lesezeichen): vorübergehende Weiterleitung, damit ein Rückfall auf ein älteres Image sie
    # wieder selbst bedienen kann; nur lesend (GET/HEAD), sonst zählte sie als schreibender Endpunkt
    path(
        "<slug:org_slug>/meetings/calendar/",
        RedirectView.as_view(
            pattern_name="work:meetings_calendar", query_string=True, http_method_names=["get", "head"]
        ),
        name="meetings_calendar_bisher",
    ),
    # Bisherige Abrufadresse: Ein beim Deploy geöffneter Kalender ruft sie beim Blättern weiter auf (bis zum
    # nächsten Laden der Seite). Dieselbe Ansicht, nur lesend; kann mit einer späteren Version entfallen.
    path(
        "<slug:org_slug>/meetings/calendar/events/",
        meetings_views.MeetingCalendarEventsView.as_view(),
        name="meetings_calendar_events_bisher",
    ),
    # Website der Organisation über ihre Schnittstelle (Issue #1961)
    path("<slug:org_slug>/website/", website_views.WebsiteStartView.as_view(), name="website"),
    path("<slug:org_slug>/website/verbinden/", website_views.WebsiteVerbindenView.as_view(), name="website_verbinden"),
    path(
        "<slug:org_slug>/website/<uuid:website_id>/",
        website_views.WebsiteUebersichtView.as_view(),
        name="website_uebersicht",
    ),
    path(
        "<slug:org_slug>/website/<uuid:website_id>/verbindung/",
        website_views.WebsiteVerbindungView.as_view(),
        name="website_verbindung",
    ),
    path(
        "<slug:org_slug>/website/<uuid:website_id>/pruefen/",
        website_views.WebsitePruefenView.as_view(),
        name="website_pruefen",
    ),
    path(
        "<slug:org_slug>/website/<uuid:website_id>/assistent/",
        website_views.WebsiteAssistentView.as_view(),
        name="website_assistent",
    ),
    path(
        "<slug:org_slug>/website/<uuid:website_id>/vorschlag/<slug:kennung>/",
        website_views.WebsiteVorschlagView.as_view(),
        name="website_vorschlag",
    ),
    path(
        "<slug:org_slug>/website/<uuid:website_id>/bereich/<slug:bereich>/",
        website_views.WebsiteBereichView.as_view(),
        name="website_bereich",
    ),
    path(
        "<slug:org_slug>/website/<uuid:website_id>/bereich/<slug:bereich>/neu/",
        website_views.WebsiteEintragNeuView.as_view(),
        name="website_neu",
    ),
    path(
        "<slug:org_slug>/website/<uuid:website_id>/bereich/<slug:bereich>/eintrag/<str:kennung>/",
        website_views.WebsiteEintragView.as_view(),
        name="website_eintrag",
    ),
    path(
        "<slug:org_slug>/website/<uuid:website_id>/bereich/<slug:bereich>/eintrag/<str:kennung>/<slug:aktion>/",
        website_views.WebsiteAktionView.as_view(),
        name="website_aktion",
    ),
    # Meetings (OParl meeting preparation)
    path("<slug:org_slug>/meetings/", meetings_views.MeetingListView.as_view(), name="meetings"),
    # Eigene Termine der Organisation im Kalender (Issue #1489)
    # Abgleich mit dem eigenen Kalenderprogramm über CalDAV (Issue #1489, Schritt 3): Zugänge je Gerät
    path("<slug:org_slug>/termine/abgleich/", abgleich_views.KalenderAbgleichView.as_view(), name="kalender_abgleich"),
    path("<slug:org_slug>/termine/neu/", termine_views.TerminNeuView.as_view(), name="termin_neu"),
    path("<slug:org_slug>/termine/<uuid:termin_id>/", termine_views.TerminView.as_view(), name="termin"),
    path(
        "<slug:org_slug>/termine/<uuid:termin_id>/loeschen/",
        termine_views.TerminLoeschenView.as_view(),
        name="termin_loeschen",
    ),
    path(
        "<slug:org_slug>/termine/<uuid:termin_id>/antwort/",
        termine_views.TerminAntwortView.as_view(),
        name="termin_antwort",
    ),
    # Terminumfrage: einen Termin gemeinsam finden (Issue #1489)
    path("<slug:org_slug>/termine/umfragen/neu/", umfrage_views.UmfrageNeuView.as_view(), name="terminumfrage_neu"),
    path(
        "<slug:org_slug>/termine/umfragen/<uuid:umfrage_id>/",
        umfrage_views.UmfrageView.as_view(),
        name="terminumfrage",
    ),
    path(
        "<slug:org_slug>/termine/umfragen/<uuid:umfrage_id>/vorschlag/",
        umfrage_views.UmfrageVorschlagView.as_view(),
        name="terminumfrage_vorschlag",
    ),
    path(
        "<slug:org_slug>/termine/umfragen/<uuid:umfrage_id>/festlegen/",
        umfrage_views.UmfrageFestlegenView.as_view(),
        name="terminumfrage_festlegen",
    ),
    path(
        "<slug:org_slug>/termine/umfragen/<uuid:umfrage_id>/loeschen/",
        umfrage_views.UmfrageLoeschenView.as_view(),
        name="terminumfrage_loeschen",
    ),
    path(
        "<slug:org_slug>/termine/umfragen/<uuid:umfrage_id>/gaeste/",
        umfrage_views.UmfrageGaesteView.as_view(),
        name="terminumfrage_gaeste",
    ),
    # Ladungen der Verwaltung mit Rückmeldung (Issue #225)
    path(
        "<slug:org_slug>/meetings/ladungen/",
        session_invitation_views.SessionInvitationListView.as_view(),
        name="session_invitations",
    ),
    path(
        "<slug:org_slug>/meetings/ladungen/<uuid:recipient_id>/rueckmeldung/",
        session_invitation_views.SessionInvitationRespondView.as_view(),
        name="session_invitation_respond",
    ),
    path(
        "<slug:org_slug>/meetings/ladungen/<uuid:recipient_id>/tagesordnung.pdf",
        session_invitation_views.SessionInvitationAgendaView.as_view(),
        name="session_invitation_agenda",
    ),
    path(
        "<slug:org_slug>/meetings/<uuid:meeting_id>/",
        meetings_views.MeetingDetailView.as_view(),
        name="meeting_detail",
    ),
    path(
        "<slug:org_slug>/meetings/<uuid:meeting_id>/prepare/",
        meetings_views.MeetingPrepareView.as_view(),
        name="meeting_prepare",
    ),
    path(
        "<slug:org_slug>/meetings/<uuid:meeting_id>/summary/",
        meetings_views.PreparationSummaryView.as_view(),
        name="meeting_summary",
    ),
    path(
        "<slug:org_slug>/meetings/<uuid:meeting_id>/position/<uuid:item_id>/",
        meetings_views.AgendaPositionAPIView.as_view(),
        name="meeting_position_api",
    ),
    path(
        "<slug:org_slug>/meetings/<uuid:meeting_id>/position/<uuid:item_id>/<str:aktion>/",
        meetings_views.AgendaPositionEntscheidungView.as_view(),
        name="meeting_position_entscheidung",
    ),
    path(
        "<slug:org_slug>/meetings/<uuid:meeting_id>/notes/<uuid:item_id>/",
        meetings_views.AgendaNotesAPIView.as_view(http_method_names=["get", "head", "post"]),
        name="meeting_notes_api",
    ),
    path(
        "<slug:org_slug>/meetings/notes/<uuid:note_id>/delete/",
        meetings_views.AgendaNotesAPIView.as_view(http_method_names=["delete"]),
        name="meeting_note_delete",
    ),
    # Private notes (per user)
    path(
        "<slug:org_slug>/meetings/<uuid:meeting_id>/private-note/<uuid:item_id>/",
        meetings_views.PrivateNoteAPIView.as_view(),
        name="meeting_private_note_api",
    ),
    # Speech notes (per user, shareable)
    path(
        "<slug:org_slug>/meetings/<uuid:meeting_id>/speech/<uuid:item_id>/",
        meetings_views.SpeechNoteAPIView.as_view(),
        name="meeting_speech_api",
    ),
    # Redebeitrag als Dokument im Dokumenteditor (Issue #1861)
    path(
        "<slug:org_slug>/meetings/<uuid:meeting_id>/speech/<uuid:item_id>/dokument/",
        meetings_views.SpeechDocumentAPIView.as_view(),
        name="meeting_speech_document_api",
    ),
    # Weg der Vorlage für den Reiter „Beratungsverlauf“ (Issue #1855)
    path(
        "<slug:org_slug>/meetings/<uuid:meeting_id>/verlauf/<uuid:item_id>/",
        meetings_views.AgendaVerlaufAPIView.as_view(),
        name="meeting_verlauf_api",
    ),
    # Aufgaben aus einem TOP (neue Vorbereitung, #856)
    path(
        "<slug:org_slug>/meetings/<uuid:meeting_id>/tasks/<uuid:item_id>/",
        meetings_views.AgendaTasksAPIView.as_view(),
        name="meeting_tasks_api",
    ),
    # Verknüpfbare Dokumente für "Dokument als Redebeitrag"
    path(
        "<slug:org_slug>/meetings/speech-documents/",
        meetings_views.SpeechLinkableDocumentsAPIView.as_view(),
        name="meeting_speech_documents_api",
    ),
    # Teleprompter (eigener Redebeitrag, HTML-sanitized)
    path(
        "<slug:org_slug>/meetings/<uuid:meeting_id>/teleprompter/<uuid:item_id>/",
        meetings_views.TeleprompterView.as_view(),
        name="meeting_teleprompter",
    ),
    # Supplementary documents (links + uploads + OParl refs)
    path(
        "<slug:org_slug>/meetings/<uuid:meeting_id>/supplementary/<uuid:item_id>/",
        meetings_views.SupplementaryDocumentAPIView.as_view(http_method_names=["get", "head", "post"]),
        name="meeting_supplementary_api",
    ),
    path(
        "<slug:org_slug>/meetings/supplementary/<uuid:doc_id>/delete/",
        meetings_views.SupplementaryDocumentAPIView.as_view(http_method_names=["delete"]),
        name="meeting_supplementary_delete",
    ),
    path(
        "<slug:org_slug>/meetings/supplementary/<uuid:doc_id>/download/",
        meetings_views.SupplementaryDocumentDownloadView.as_view(),
        name="meeting_document_download",
    ),
    # Legacy URL compatibility (redirects to new supplementary endpoint)
    path(
        "<slug:org_slug>/meetings/<uuid:meeting_id>/documents/<uuid:item_id>/",
        meetings_views.SupplementaryDocumentAPIView.as_view(http_method_names=["get", "head", "post"]),
        name="meeting_documents_api",
    ),
    path(
        "<slug:org_slug>/meetings/documents/<uuid:link_id>/delete/",
        meetings_views.SupplementaryDocumentAPIView.as_view(http_method_names=["delete"]),
        name="meeting_document_delete",
    ),
    # Datei-Anmerkungen (seitenbezogen, an OParl-Dateien oder eigenen Anlagen)
    path(
        "<slug:org_slug>/meetings/annotations/<str:anchor_type>/<uuid:file_id>/",
        meetings_views.FileAnnotationAPIView.as_view(http_method_names=["get", "head", "post"]),
        name="meeting_file_annotations",
    ),
    path(
        "<slug:org_slug>/meetings/annotations/<uuid:annotation_id>/delete/",
        meetings_views.FileAnnotationAPIView.as_view(http_method_names=["delete"]),
        name="meeting_file_annotation_delete",
    ),
    # Paper comments (cross-committee collaboration)
    path(
        "<slug:org_slug>/paper/<uuid:paper_id>/comments/",
        meetings_views.PaperCommentAPIView.as_view(http_method_names=["get", "head", "post"]),
        name="paper_comments_api",
    ),
    path(
        "<slug:org_slug>/paper/comment/<uuid:comment_id>/delete/",
        meetings_views.PaperCommentAPIView.as_view(http_method_names=["delete"]),
        name="paper_comment_delete",
    ),
    # Gast-Übersicht: persönlich freigegebene Dokumente
    path(
        "<slug:org_slug>/freigaben/",
        motions_views.GuestSharedDocumentsView.as_view(),
        name="guest_documents",
    ),
    # Documents (formerly Motions)
    path("<slug:org_slug>/documents/", motions_views.MotionListView.as_view(), name="documents"),
    path(
        "<slug:org_slug>/documents/create/",
        motions_views.MotionCreateView.as_view(),
        name="document_create",
    ),
    path(
        "<slug:org_slug>/documents/import/",
        motions_views.MotionImportView.as_view(),
        name="document_import",
    ),
    # Ordner-Ablage (Dokumentordner)
    path(
        "<slug:org_slug>/documents/folders/create/",
        motions_views.DocumentFolderCreateView.as_view(),
        name="document_folder_create",
    ),
    path(
        "<slug:org_slug>/documents/folders/<uuid:folder_id>/update/",
        motions_views.DocumentFolderUpdateView.as_view(),
        name="document_folder_update",
    ),
    path(
        "<slug:org_slug>/documents/folders/<uuid:folder_id>/delete/",
        motions_views.DocumentFolderDeleteView.as_view(),
        name="document_folder_delete",
    ),
    path(
        "<slug:org_slug>/documents/folders/<uuid:folder_id>/share/",
        motions_views.FolderGuestShareUpdateView.as_view(),
        name="document_folder_share",
    ),
    path(
        "<slug:org_slug>/documents/folders/shares/<uuid:share_id>/remove/",
        motions_views.FolderGuestShareRemoveView.as_view(),
        name="document_folder_share_remove",
    ),
    path(
        "<slug:org_slug>/documents/folders/shares/<uuid:share_id>/download/",
        motions_views.FolderGuestShareDownloadView.as_view(),
        name="document_folder_share_download",
    ),
    # Freigaben an andere Organisationen (Issue #582)
    path(
        "<slug:org_slug>/documents/folders/<uuid:folder_id>/organisationen/",
        motions_views.TeilenMitOrganisationenView.as_view(),
        name="folder_organisationen",
    ),
    path(
        "<slug:org_slug>/documents/<uuid:motion_id>/organisationen/",
        motions_views.TeilenMitOrganisationenView.as_view(),
        name="document_organisationen",
    ),
    path(
        "<slug:org_slug>/mit-uns-geteilt/",
        motions_views.MitUnsGeteiltView.as_view(),
        name="organisationsfreigaben",
    ),
    path(
        "<slug:org_slug>/mit-uns-geteilt/dokumente/<uuid:motion_id>/",
        motions_views.GeteiltesDokumentView.as_view(),
        name="geteiltes_dokument",
    ),
    path(
        "<slug:org_slug>/mit-uns-geteilt/dokumente/<uuid:motion_id>/export/",
        motions_views.GeteiltesDokumentExportView.as_view(),
        name="geteiltes_dokument_export",
    ),
    path(
        "<slug:org_slug>/mit-uns-geteilt/dokumente/<uuid:motion_id>/dateien/<uuid:document_id>/",
        motions_views.GeteilterAnhangView.as_view(),
        name="geteilter_anhang",
    ),
    path(
        "<slug:org_slug>/documents/move-to-folder/",
        motions_views.MotionFolderMoveView.as_view(),
        name="document_move_to_folder",
    ),
    # Cloud-Speicher (Issue #1820): Auswahl in den Papierkorb, Dialog „Teilen“ für Dokument und Ordner
    path(
        "<slug:org_slug>/documents/trash-selection/",
        motions_views.MotionTrashSelectionView.as_view(),
        name="document_trash_selected",
    ),
    path(
        "<slug:org_slug>/documents/<uuid:motion_id>/share/",
        motions_views.DocumentShareDialogView.as_view(),
        name="document_share_dialog",
    ),
    path(
        "<slug:org_slug>/documents/folders/<uuid:folder_id>/share-dialog/",
        motions_views.FolderShareDialogView.as_view(),
        name="document_folder_share_dialog",
    ),
    path(
        "<slug:org_slug>/documents/ai/",
        motions_views.MotionAIAssistantView.as_view(),
        name="document_ai",
    ),
    path(
        "<slug:org_slug>/documents/<uuid:motion_id>/",
        motions_views.DocumentEditorView.as_view(),
        name="document_editor",
    ),
    path(
        "<slug:org_slug>/documents/<uuid:motion_id>/share/update/",
        motions_views.MotionShareUpdateView.as_view(),
        name="document_share_update",
    ),
    path(
        "<slug:org_slug>/documents/share/<uuid:share_id>/remove/",
        motions_views.MotionShareRemoveView.as_view(),
        name="document_share_remove",
    ),
    path(
        "<slug:org_slug>/documents/share/<uuid:share_id>/download/",
        motions_views.MotionShareDownloadView.as_view(),
        name="document_share_download",
    ),
    path(
        "<slug:org_slug>/documents/<uuid:motion_id>/status/",
        motions_views.MotionStatusView.as_view(),
        name="document_status",
    ),
    path(
        "<slug:org_slug>/documents/<uuid:motion_id>/meta/",
        motions_views.MotionMetaUpdateView.as_view(),
        name="document_meta",
    ),
    path(
        "<slug:org_slug>/documents/<uuid:motion_id>/bezug/suche/",
        motions_views.MotionReferenceSearchView.as_view(),
        name="document_reference_search",
    ),
    path(
        "<slug:org_slug>/documents/<uuid:motion_id>/checklist/",
        motions_views.MotionChecklistActionView.as_view(),
        name="document_checklist",
    ),
    path(
        "<slug:org_slug>/documents/<uuid:motion_id>/approvals/request/",
        motions_views.MotionApprovalRequestView.as_view(),
        name="document_approval_request",
    ),
    path(
        "<slug:org_slug>/documents/<uuid:motion_id>/approvals/<uuid:approval_id>/decide/",
        motions_views.MotionApprovalDecideView.as_view(),
        name="document_approval_decide",
    ),
    path(
        "<slug:org_slug>/documents/<uuid:motion_id>/comment/",
        motions_views.MotionCommentView.as_view(),
        name="document_comment",
    ),
    path(
        "<slug:org_slug>/documents/<uuid:motion_id>/comment/<uuid:comment_id>/resolve/",
        motions_views.MotionCommentResolveView.as_view(),
        name="document_comment_resolve",
    ),
    path(
        "<slug:org_slug>/documents/<uuid:motion_id>/upload/",
        motions_views.MotionDocumentUploadView.as_view(),
        name="document_upload",
    ),
    path(
        "<slug:org_slug>/documents/<uuid:motion_id>/files/<uuid:document_id>/download/",
        motions_views.MotionDocumentDownloadView.as_view(),
        name="document_file_download",
    ),
    path(
        "<slug:org_slug>/documents/<uuid:motion_id>/files/<uuid:document_id>/rename/",
        motions_views.MotionDocumentRenameView.as_view(),
        name="document_file_rename",
    ),
    path(
        "<slug:org_slug>/documents/<uuid:motion_id>/files/<uuid:document_id>/delete/",
        motions_views.MotionDocumentDeleteView.as_view(),
        name="document_file_delete",
    ),
    path(
        "<slug:org_slug>/documents/<uuid:motion_id>/export/",
        motions_views.MotionExportView.as_view(),
        name="document_export",
    ),
    # Antrag digital bei der Verwaltung einreichen (Issue #40)
    path(
        "<slug:org_slug>/documents/<uuid:motion_id>/submit-ris/",
        motions_views.MotionSubmitToAdministrationView.as_view(),
        name="document_submit_ris",
    ),
    # Dokument der Antwort der Verwaltung (Issue #1769), geholt beim Sitzungsdienst
    path(
        "<slug:org_slug>/documents/<uuid:motion_id>/verwaltung/antwort/",
        motions_views.AdministrationAnswerView.as_view(),
        name="document_administration_answer",
    ),
    # Briefkopf-PDF (nie über /media/, siehe apps/work/files.py)
    path(
        "<slug:org_slug>/documents/letterheads/<uuid:letterhead_id>/file/",
        motions_views.LetterheadFileView.as_view(),
        name="document_letterhead_file",
    ),
    # Trash (Papierkorb)
    path(
        "<slug:org_slug>/documents/trash/",
        motions_views.MotionTrashView.as_view(),
        name="document_trash",
    ),
    path(
        "<slug:org_slug>/documents/trash/empty/",
        motions_views.MotionEmptyTrashView.as_view(),
        name="document_empty_trash",
    ),
    # Auswahl im Papierkorb wiederherstellen oder endgültig löschen (Issue #1820)
    path(
        "<slug:org_slug>/documents/trash/selection/",
        motions_views.TrashSelectionView.as_view(),
        name="document_trash_selection",
    ),
    path(
        "<slug:org_slug>/documents/<uuid:motion_id>/restore/",
        motions_views.MotionRestoreView.as_view(),
        name="document_restore",
    ),
    path(
        "<slug:org_slug>/documents/<uuid:motion_id>/permanent-delete/",
        motions_views.MotionPermanentDeleteView.as_view(),
        name="document_permanent_delete",
    ),
    # Revisions (Version History)
    path(
        "<slug:org_slug>/documents/<uuid:motion_id>/revisions/",
        motions_views.DocumentRevisionsAPIView.as_view(),
        name="document_revisions",
    ),
    path(
        "<slug:org_slug>/documents/<uuid:motion_id>/revisions/<uuid:revision_id>/",
        motions_views.DocumentRevisionDetailAPIView.as_view(),
        name="document_revision_detail",
    ),
    path(
        "<slug:org_slug>/documents/<uuid:motion_id>/revisions/<uuid:revision_id>/restore/",
        motions_views.DocumentRevisionRestoreView.as_view(),
        name="document_revision_restore",
    ),
    # Legacy /motions/ redirects → /documents/
    path("<slug:org_slug>/motions/", motions_views.MotionRedirectView.as_view(), name="motions"),
    path(
        "<slug:org_slug>/motions/<uuid:motion_id>/",
        motions_views.MotionDetailRedirectView.as_view(),
        name="motion_detail",
    ),
    path(
        "<slug:org_slug>/motions/<uuid:motion_id>/edit/",
        motions_views.MotionDetailRedirectView.as_view(),
        name="motion_edit",
    ),
    path(
        "<slug:org_slug>/motions/<uuid:motion_id>/share/",
        motions_views.MotionDetailRedirectView.as_view(),
        name="motion_share",
    ),
    path("<slug:org_slug>/motions/create/", motions_views.MotionRedirectCreateView.as_view(), name="motion_create"),
    path("<slug:org_slug>/motions/trash/", motions_views.MotionRedirectTrashView.as_view(), name="motion_trash"),
    path("<slug:org_slug>/motions/import/", motions_views.MotionRedirectImportView.as_view(), name="motion_import"),
    # Document Settings
    path(
        "<slug:org_slug>/organization/documents/",
        motions_views.MotionSettingsView.as_view(),
        name="document_settings",
    ),
    path(
        "<slug:org_slug>/organization/documents/types/",
        motions_views.MotionTypeListView.as_view(),
        name="document_type_list",
    ),
    path(
        "<slug:org_slug>/organization/documents/types/create/",
        motions_views.MotionTypeCreateView.as_view(),
        name="document_type_create",
    ),
    path(
        "<slug:org_slug>/organization/documents/types/<uuid:type_id>/",
        motions_views.MotionTypeEditView.as_view(),
        name="document_type_edit",
    ),
    path(
        "<slug:org_slug>/organization/documents/types/<uuid:type_id>/delete/",
        motions_views.MotionTypeDeleteView.as_view(),
        name="document_type_delete",
    ),
    path(
        "<slug:org_slug>/organization/documents/topics/",
        motions_views.TopicListView.as_view(),
        name="document_topic_list",
    ),
    path(
        "<slug:org_slug>/organization/documents/topics/<uuid:topic_id>/update/",
        motions_views.TopicUpdateView.as_view(),
        name="document_topic_update",
    ),
    path(
        "<slug:org_slug>/organization/documents/topics/<uuid:topic_id>/delete/",
        motions_views.TopicDeleteView.as_view(),
        name="document_topic_delete",
    ),
    path(
        "<slug:org_slug>/organization/documents/templates/",
        motions_views.MotionTemplateListView.as_view(),
        name="document_template_list",
    ),
    path(
        "<slug:org_slug>/organization/documents/templates/create/",
        motions_views.MotionTemplateCreateView.as_view(),
        name="document_template_create",
    ),
    path(
        "<slug:org_slug>/organization/documents/templates/<uuid:template_id>/",
        motions_views.MotionTemplateEditView.as_view(),
        name="document_template_edit",
    ),
    path(
        "<slug:org_slug>/organization/documents/templates/<uuid:template_id>/delete/",
        motions_views.MotionTemplateDeleteView.as_view(),
        name="document_template_delete",
    ),
    path(
        "<slug:org_slug>/organization/documents/templates/<uuid:template_id>/preview/",
        motions_views.MotionTemplatePreviewView.as_view(),
        name="document_template_preview",
    ),
    path(
        "<slug:org_slug>/organization/documents/letterheads/",
        motions_views.LetterheadListView.as_view(),
        name="document_letterhead_list",
    ),
    path(
        "<slug:org_slug>/organization/documents/letterheads/create/",
        motions_views.LetterheadCreateView.as_view(),
        name="document_letterhead_create",
    ),
    path(
        "<slug:org_slug>/organization/documents/letterheads/preview/",
        motions_views.LetterheadPreviewView.as_view(),
        name="document_letterhead_preview",
    ),
    path(
        "<slug:org_slug>/organization/documents/letterheads/<uuid:letterhead_id>/",
        motions_views.LetterheadEditView.as_view(),
        name="document_letterhead_edit",
    ),
    path(
        "<slug:org_slug>/organization/documents/letterheads/<uuid:letterhead_id>/delete/",
        motions_views.LetterheadDeleteView.as_view(),
        name="document_letterhead_delete",
    ),
    # Faction meetings (simplified: 4 URLs)
    path("<slug:org_slug>/faction/", faction_views.FactionMeetingListView.as_view(), name="faction"),
    path(
        "<slug:org_slug>/faction/historie/",
        faction_views.FactionAuditLogView.as_view(),
        name="faction_audit",
    ),
    # Teilnahmenachweis (Issue #68): eigener Nachweis + Sammel-Export
    path(
        "<slug:org_slug>/faction/nachweis/",
        faction_views.FactionCertificateDownloadView.as_view(),
        name="faction_certificate",
    ),
    path(
        "<slug:org_slug>/faction/nachweise/export/",
        faction_views.FactionAttendanceExportView.as_view(),
        name="faction_attendance_export",
    ),
    path(
        "<slug:org_slug>/faction/<uuid:meeting_id>/",
        faction_views.FactionMeetingDetailView.as_view(),
        name="faction_detail",
    ),
    path(
        "<slug:org_slug>/faction/<uuid:meeting_id>/action/",
        faction_views.FactionActionView.as_view(),
        name="faction_action",
    ),
    # Sitzungsansicht der laufenden Sitzung (Issue #874, hinter dem Schalter der Organisation)
    path(
        "<slug:org_slug>/faction/<uuid:meeting_id>/sitzung/aktion/",
        faction_views.FactionSessionActionView.as_view(),
        name="faction_session_action",
    ),
    path(
        "<slug:org_slug>/faction/<uuid:meeting_id>/sitzung/top/<uuid:item_id>/",
        faction_views.FactionSessionItemView.as_view(),
        name="faction_session_item",
    ),
    # Teile der laufenden Sitzung zum Nachladen nach einem Echtzeit-Hinweis (Issue #1821)
    path(
        "<slug:org_slug>/faction/<uuid:meeting_id>/sitzung/teil/<slug:teil>/",
        faction_views.FactionSessionPartView.as_view(),
        name="faction_session_part",
    ),
    path(
        "<slug:org_slug>/faction/<uuid:meeting_id>/sitzung/top/<uuid:item_id>/unterlage/<str:schluessel>/",
        faction_views.FactionSessionDocumentView.as_view(),
        name="faction_session_document",
    ),
    path(
        "<slug:org_slug>/faction/<uuid:meeting_id>/item/<uuid:item_id>/panel/",
        faction_views.FactionItemPanelView.as_view(),
        name="faction_item_panel",
    ),
    path(
        "<slug:org_slug>/faction/<uuid:meeting_id>/item/<uuid:item_id>/panel/action/",
        faction_views.FactionItemPanelActionView.as_view(),
        name="faction_item_panel_action",
    ),
    # Titel und Beschreibung eines TOPs sofort speichern (Issue #1071)
    path(
        "<slug:org_slug>/faction/<uuid:meeting_id>/item/<uuid:item_id>/felder/",
        faction_views.FactionItemFieldsView.as_view(),
        name="faction_item_fields",
    ),
    path(
        "<slug:org_slug>/faction/<uuid:meeting_id>/item/<uuid:item_id>/attachments/<uuid:attachment_id>/download/",
        faction_views.FactionAttachmentDownloadView.as_view(),
        name="faction_attachment_download",
    ),
    # Nichtöffentliche Unterlage einlesen und als NÖ-TOPs übernehmen (Issue #873)
    path(
        "<slug:org_slug>/faction/<uuid:meeting_id>/nichtoeffentlich/einlesen/",
        faction_views.FactionInternalImportView.as_view(),
        name="faction_internal_import",
    ),
    path(
        "<slug:org_slug>/faction/<uuid:meeting_id>/nichtoeffentlich/<uuid:motion_id>/",
        faction_views.FactionInternalImportConfirmView.as_view(),
        name="faction_internal_import_confirm",
    ),
    path(
        "<slug:org_slug>/faction/<uuid:meeting_id>/termin.ics",
        faction_views.FactionMeetingIcsView.as_view(),
        name="faction_ics",
    ),
    path(
        "<slug:org_slug>/faction/<uuid:meeting_id>/niederschrift/<slug:variant>.pdf",
        faction_views.FactionProtocolPdfView.as_view(),
        name="faction_protocol_pdf",
    ),
    path(
        "<slug:org_slug>/faction/settings/",
        faction_views.FactionSettingsView.as_view(),
        name="faction_settings",
    ),
    # Tasks
    # Ende-zu-Ende-Verschlüsselung (Issue #1697): Seite und lesende Abfragen des Schlüsseldienstes
    path("<slug:org_slug>/e2e/", e2e_views.E2ESeiteView.as_view(), name="e2e"),
    path("<slug:org_slug>/e2e/status/", e2e_views.E2EStatusView.as_view(), name="e2e_status"),
    path("<slug:org_slug>/e2e/sync/", e2e_views.E2ESyncView.as_view(), name="e2e_sync"),
    path("<slug:org_slug>/e2e/schluessel/", e2e_views.E2ESchluesselView.as_view(), name="e2e_schluessel"),
    path("<slug:org_slug>/e2e/mitglieder/", e2e_views.E2EMitgliederView.as_view(), name="e2e_mitglieder"),
    path("<slug:org_slug>/e2e/sicherung/", e2e_views.E2ESicherungView.as_view(), name="e2e_sicherung"),
    path(
        "<slug:org_slug>/e2e/sicherung/sitzungen/",
        e2e_views.E2ESicherungSitzungenView.as_view(),
        name="e2e_sicherung_sitzungen",
    ),
    path("<slug:org_slug>/e2e/tresor/", e2e_views.E2ETresorView.as_view(), name="e2e_tresor"),
    path("<slug:org_slug>/tasks/", tasks_views.TaskListView.as_view(), name="tasks"),
    path("<slug:org_slug>/tasks/api/", tasks_views.TaskBoardAPIView.as_view(), name="tasks_api"),
    path("<slug:org_slug>/tasks/import/", tasks_views.TaskImportView.as_view(), name="tasks_import"),
    path("<slug:org_slug>/tasks/export/", tasks_views.TaskExportView.as_view(), name="tasks_export"),
    path(
        "<slug:org_slug>/tasks/import-file/",
        tasks_views.TaskFileImportView.as_view(),
        name="tasks_import_file",
    ),
    path("<slug:org_slug>/tasks/create/", tasks_views.TaskCreateView.as_view(), name="task_create"),
    path("<slug:org_slug>/tasks/labels/", tasks_views.TaskLabelManageView.as_view(), name="task_labels"),
    path(
        "<slug:org_slug>/tasks/labels/<uuid:label_id>/",
        tasks_views.TaskLabelManageView.as_view(),
        name="task_label_delete",
    ),
    path(
        "<slug:org_slug>/tasks/<uuid:task_id>/panel/",
        tasks_views.TaskPanelView.as_view(),
        name="task_panel",
    ),
    path(
        "<slug:org_slug>/tasks/<uuid:task_id>/panel/action/",
        tasks_views.TaskPanelActionView.as_view(),
        name="task_panel_action",
    ),
    path(
        "<slug:org_slug>/tasks/<uuid:task_id>/attachments/<uuid:attachment_id>/download/",
        tasks_views.TaskAttachmentDownloadView.as_view(),
        name="task_attachment_download",
    ),
    path(
        "<slug:org_slug>/tasks/<uuid:task_id>/share/",
        tasks_views.TaskShareView.as_view(),
        name="task_share",
    ),
    # Team directory
    path("<slug:org_slug>/team/", organization_views.TeamDirectoryView.as_view(), name="team"),
    path(
        "<slug:org_slug>/team/<uuid:member_id>/",
        organization_views.TeamMemberProfileView.as_view(),
        name="team_profile",
    ),
    # RIS (wrapped insight_core views)
    # Suche über eigene Inhalte und Ratsdaten (Issue #1698)
    path("<slug:org_slug>/suche/", suche_views.SucheView.as_view(), name="suche"),
    path("<slug:org_slug>/ris/", ris_views.RISOverviewView.as_view(), name="ris_overview"),
    path("<slug:org_slug>/ris/search/", ris_views.RISSearchView.as_view(), name="ris_search"),
    path("<slug:org_slug>/ris/search/frage/", ris_views.RISFrageView.as_view(), name="ris_frage"),
    path(
        "<slug:org_slug>/ris/search/frage/schritte/",
        ris_views.RISFrageSchritteView.as_view(),
        name="ris_frage_schritte",
    ),
    path("<slug:org_slug>/ris/anfrage/", ris_views.RISAnfrageView.as_view(), name="ris_anfrage"),
    path(
        "<slug:org_slug>/ris/anfrage/auswertung/",
        ris_views.RISAnfrageAuswertungView.as_view(),
        name="ris_anfrage_auswertung",
    ),
    path("<slug:org_slug>/ris/anfrage/eingang/", ris_views.RISAnfrageEingangView.as_view(), name="ris_anfrage_eingang"),
    path(
        "<slug:org_slug>/ris/anfrage/eingang/verwerfen/",
        ris_views.RISAnfrageEingangVerwerfenView.as_view(),
        name="ris_anfrage_eingang_verwerfen",
    ),
    path(
        "<slug:org_slug>/ris/anfrage/dokument/",
        ris_views.RISAnfrageDokumentView.as_view(),
        name="ris_anfrage_dokument",
    ),
    path("<slug:org_slug>/ris/papers/", ris_views.RISPapersView.as_view(), name="ris_papers"),
    path(
        "<slug:org_slug>/ris/papers/<uuid:paper_id>/",
        ris_views.RISPaperDetailView.as_view(),
        name="ris_paper_detail",
    ),
    path("<slug:org_slug>/ris/meetings/", ris_views.RISMeetingsView.as_view(), name="ris_meetings"),
    path(
        "<slug:org_slug>/ris/meetings/<uuid:meeting_id>/",
        ris_views.RISMeetingDetailView.as_view(),
        name="ris_meeting_detail",
    ),
    path(
        "<slug:org_slug>/ris/meetings/<uuid:meeting_id>/uebernahme/",
        ris_views.RISUebernahmeView.as_view(),
        name="ris_uebernahme_zuruecknehmen",
    ),
    path(
        "<slug:org_slug>/ris/organizations/",
        ris_views.RISOrganizationsView.as_view(),
        name="ris_organizations",
    ),
    path(
        "<slug:org_slug>/ris/organizations/<uuid:org_id>/",
        ris_views.RISOrganizationDetailView.as_view(),
        name="ris_organization_detail",
    ),
    path("<slug:org_slug>/ris/persons/", ris_views.RISPersonsView.as_view(), name="ris_persons"),
    path(
        "<slug:org_slug>/ris/persons/<uuid:person_id>/",
        ris_views.RISPersonDetailView.as_view(),
        name="ris_person_detail",
    ),
    path("<slug:org_slug>/ris/files/", ris_views.RISFilesView.as_view(), name="ris_files"),
    # Beschlusskontrolle für Mandatsträger (Issue #37)
    path("<slug:org_slug>/ris/decisions/", ris_views.RISDecisionsView.as_view(), name="ris_decisions"),
    path(
        "<slug:org_slug>/ris/decisions/<uuid:item_id>/",
        ris_views.RISDecisionDetailView.as_view(),
        name="ris_decision_detail",
    ),
    path("<slug:org_slug>/ris/map/", ris_views.RISMapView.as_view(), name="ris_map"),
    path("<slug:org_slug>/ris/map/data/", ris_views.RISMapDataView.as_view(), name="ris_map_data"),
    # Organization settings
    path(
        "<slug:org_slug>/organization/",
        organization_views.OrganizationSettingsView.as_view(),
        name="organization",
    ),
    path(
        "<slug:org_slug>/organization/faction-settings/",
        organization_views.OrganizationFactionSettingsView.as_view(),
        name="organization_faction_settings",
    ),
    path(
        "<slug:org_slug>/organization/api/",
        organization_views.OrganizationApiSettingsView.as_view(),
        name="organization_api_settings",
    ),
    # Eigene Anwendungen der Organisation über die Anmeldung von mandari (Issue #1591)
    path(
        "<slug:org_slug>/organization/anwendungen/",
        organization_views.OrganizationApplicationsView.as_view(),
        name="organization_applications",
    ),
    path(
        "<slug:org_slug>/organization/verwaltung/",
        organization_views.OrganizationRisSettingsView.as_view(),
        name="organization_ris_settings",
    ),
    # KI-Credits: Verbrauch im Monat, Guthaben, Nachkaufen (Issue #1641)
    path(
        "<slug:org_slug>/organization/ki-credits/",
        organization_views.OrganizationKiCreditsView.as_view(),
        name="organization_ki_credits",
    ),
    # Gesamtexport: alle Daten der Organisation in einem Paket (Issue #1795)
    path(
        "<slug:org_slug>/organization/gesamtexport/",
        organization_views.OrganizationFullExportView.as_view(),
        name="organization_full_export",
    ),
    path(
        "<slug:org_slug>/organization/gesamtexport/<uuid:export_id>/",
        organization_views.OrganizationFullExportDownloadView.as_view(),
        name="organization_full_export_download",
    ),
    path(
        "<slug:org_slug>/organization/documents-settings/",
        organization_views.OrganizationDocumentsView.as_view(),
        name="organization_documents",
    ),
    path(
        "<slug:org_slug>/organization/verwaltungskontakte/",
        organization_views.AdministrationContactListView.as_view(),
        name="organization_admin_contacts",
    ),
    path(
        "<slug:org_slug>/organization/email-settings/",
        organization_views.OrganizationEmailSettingsView.as_view(),
        name="organization_email_settings",
    ),
    path(
        "<slug:org_slug>/organization/members/",
        organization_views.MemberListView.as_view(),
        name="members",
    ),
    path(
        "<slug:org_slug>/organization/members/invite/",
        organization_views.MemberInviteView.as_view(),
        name="member_invite",
    ),
    path(
        "<slug:org_slug>/organization/members/invite-guest/",
        organization_views.GuestInviteView.as_view(),
        name="guest_invite",
    ),
    path(
        "<slug:org_slug>/organization/members/<uuid:member_id>/",
        organization_views.MemberDetailView.as_view(),
        name="member_detail",
    ),
    path(
        "<slug:org_slug>/organization/members/<uuid:member_id>/resend-access/",
        organization_views.GuestAccessResendView.as_view(),
        name="guest_access_resend",
    ),
    path(
        "<slug:org_slug>/organization/invitations/<uuid:invitation_id>/resend/",
        organization_views.InvitationResendView.as_view(),
        name="invitation_resend",
    ),
    path(
        "<slug:org_slug>/organization/invitations/<uuid:invitation_id>/cancel/",
        organization_views.InvitationCancelView.as_view(),
        name="invitation_cancel",
    ),
    path(
        "<slug:org_slug>/organization/roles/",
        organization_views.RoleListView.as_view(),
        name="roles",
    ),
    path(
        "<slug:org_slug>/organization/roles/create/",
        organization_views.RoleCreateView.as_view(),
        name="role_create",
    ),
    path(
        "<slug:org_slug>/organization/roles/<uuid:role_id>/",
        organization_views.RoleEditView.as_view(),
        name="role_edit",
    ),
    path(
        "<slug:org_slug>/organization/roles/<uuid:role_id>/delete/",
        organization_views.RoleDeleteView.as_view(),
        name="role_delete",
    ),
    path(
        "<slug:org_slug>/organization/roles/<uuid:role_id>/reset/",
        organization_views.RoleResetView.as_view(),
        name="role_reset",
    ),
    path(
        "<slug:org_slug>/organization/roles/restore-defaults/",
        organization_views.RoleRestoreDefaultsView.as_view(),
        name="roles_restore_defaults",
    ),
    # Registration Settings
    path(
        "<slug:org_slug>/organization/registration/",
        organization_views.RegistrationSettingsView.as_view(),
        name="organization_registration",
    ),
    # Member Approval / Rejection (Self-Registration)
    path(
        "<slug:org_slug>/organization/members/<uuid:membership_id>/approve/",
        organization_views.MemberApproveView.as_view(),
        name="member_approve",
    ),
    path(
        "<slug:org_slug>/organization/members/<uuid:membership_id>/reject/",
        organization_views.MemberRejectView.as_view(),
        name="member_reject",
    ),
    # Council Parties (Coalition management)
    path(
        "<slug:org_slug>/organization/parties/",
        organization_views.CouncilPartyListView.as_view(),
        name="council_parties",
    ),
    # Support
    path("<slug:org_slug>/support/", support_views.SupportListView.as_view(), name="support"),
    # „Was ist neu?“: die Neuerungen in Work je Version (Issue #1463)
    path("<slug:org_slug>/neuigkeiten/", support_views.NeuigkeitenView.as_view(), name="neuigkeiten"),
    path(
        "<slug:org_slug>/support/create/",
        support_views.SupportCreateView.as_view(),
        name="support_create",
    ),
    path(
        "<slug:org_slug>/support/<uuid:ticket_id>/",
        support_views.SupportDetailView.as_view(),
        name="support_detail",
    ),
    path(
        "<slug:org_slug>/support/<uuid:ticket_id>/messages/",
        support_views.SupportTicketMessagesPartialView.as_view(),
        name="support_messages_partial",
    ),
    path(
        "<slug:org_slug>/support/<uuid:ticket_id>/attachments/<uuid:attachment_id>/download/",
        support_views.SupportAttachmentDownloadView.as_view(),
        name="support_attachment_download",
    ),
    # Frühere Wissensdatenbank: Adressen leiten in die Anwenderdokumentation (Issue #589)
    path(
        "<slug:org_slug>/support/kb/",
        support_views.KnowledgeBaseRedirectView.as_view(),
        name="knowledge_base",
    ),
    path(
        "<slug:org_slug>/support/kb/<slug:category_slug>/",
        support_views.KnowledgeBaseRedirectView.as_view(),
        name="kb_category",
    ),
    path(
        "<slug:org_slug>/support/kb/<slug:category_slug>/<slug:article_slug>/",
        support_views.KnowledgeBaseRedirectView.as_view(),
        name="kb_article",
    ),
    # Notifications
    path(
        "<slug:org_slug>/notifications/",
        notifications_views.NotificationCenterView.as_view(),
        name="notifications",
    ),
    path(
        "<slug:org_slug>/notifications/preferences/",
        notifications_views.NotificationPreferencesView.as_view(),
        name="notification_preferences",
    ),
    path(
        "<slug:org_slug>/notifications/partials/list/",
        notifications_views.NotificationListPartialView.as_view(),
        name="notifications_partial",
    ),
    path(
        "<slug:org_slug>/notifications/mark-read/",
        notifications_views.NotificationMarkReadView.as_view(),
        name="notifications_mark_all_read",
    ),
    path(
        "<slug:org_slug>/notifications/<uuid:notification_id>/mark-read/",
        notifications_views.NotificationMarkReadView.as_view(),
        name="notification_mark_read",
    ),
    path(
        "<slug:org_slug>/notifications/count/",
        notifications_views.NotificationCountView.as_view(),
        name="notification_count",
    ),
    path(
        "<slug:org_slug>/notifications/latest/",
        notifications_views.NotificationLatestView.as_view(),
        name="notification_latest",
    ),
    # Push-Mitteilungen auf diesem Gerät (Issue #1987)
    path("<slug:org_slug>/notifications/geraet/", geraet_views.PushGeraetView.as_view(), name="push_geraet"),
    # User profile & security (within organization context)
    path("<slug:org_slug>/profile/", organization_views.ProfileView.as_view(), name="profile"),
    path(
        "<slug:org_slug>/profile/security/",
        organization_views.SecurityView.as_view(),
        name="security",
    ),
    path(
        "<slug:org_slug>/profile/notifications/",
        organization_views.ProfileNotificationsView.as_view(),
        name="profile_notifications",
    ),
    path(
        "<slug:org_slug>/profile/absence/",
        organization_views.ProfileAbsenceView.as_view(),
        name="profile_absence",
    ),
    path(
        "<slug:org_slug>/profile/requests/",
        organization_views.ProfileChangeRequestsView.as_view(),
        name="profile_requests",
    ),
    path(
        "<slug:org_slug>/profile/data/",
        organization_views.ProfileDataPrivacyView.as_view(),
        name="profile_data",
    ),
    path(
        "<slug:org_slug>/profile/data/exports/<uuid:export_id>/status/",
        organization_views.DataExportStatusView.as_view(),
        name="export_status",
    ),
    path(
        "<slug:org_slug>/profile/data/exports/<uuid:export_id>/download/",
        organization_views.DataExportDownloadView.as_view(),
        name="export_download",
    ),
    path(
        "<slug:org_slug>/profile/data/exports/<uuid:export_id>/delete/",
        organization_views.DataExportDeleteView.as_view(),
        name="export_delete",
    ),
    # Auslauf „Nur Lesen, Löschung nach 30 Tagen“ (Issue #1237): einzige Seite für Mitgliedschaften im Auslauf
    path(
        "<slug:org_slug>/zugang/auslauf/",
        organization_views.MembershipExpiryView.as_view(),
        name="membership_expiry",
    ),
    path(
        "<slug:org_slug>/zugang/auslauf/exporte/<uuid:export_id>/",
        organization_views.MembershipExpiryExportDownloadView.as_view(),
        name="membership_expiry_download",
    ),
    path(
        "<slug:org_slug>/zugang/auslauf/anhaenge/<slug:kind>/<uuid:attachment_id>/",
        organization_views.MembershipExpiryAttachmentView.as_view(),
        name="membership_expiry_attachment",
    ),
    path(
        "<slug:org_slug>/profile/activity/",
        organization_views.ProfileActivityView.as_view(),
        name="profile_activity",
    ),
    path(
        "<slug:org_slug>/profile/visibility/",
        organization_views.ProfileVisibilityView.as_view(),
        name="profile_visibility",
    ),
    path(
        "<slug:org_slug>/profile/committees/",
        organization_views.ProfileCommitteesView.as_view(),
        name="profile_committees",
    ),
    # Public invitation acceptance (no org_slug needed, token contains info)
    # Logo der Organisation, verschlüsselt gespeichert, entschlüsselt nur für Mitglieder (Teil von #1695)
    path(
        "<slug:org_slug>/logo/",
        organization_views.OrganizationLogoView.as_view(),
        name="organization_logo",
    ),
    path(
        "invitation/<str:token>/",
        organization_views.AcceptInvitationView.as_view(),
        name="accept_invitation",
    ),
]
