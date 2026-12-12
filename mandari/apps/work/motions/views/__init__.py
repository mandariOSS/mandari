# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Motion/Antrag views for the Work module.

Thematisch aufgeteiltes Paket; alle Namen werden hier re-exportiert,
damit bestehende Imports (``from apps.work.motions import views``)
unverändert funktionieren.
"""

from ._helpers import (
    _can_manage_folder,
    _flatten_folder_tree,
    _get_org_folder_or_404,
)
from .ablage import (
    DocumentShareDialogView,
    FolderShareDialogView,
    MotionTrashSelectionView,
    TrashSelectionView,
)
from .actions import (
    MotionAIAssistantView,
    MotionApprovalDecideView,
    MotionApprovalRequestView,
    MotionChecklistActionView,
    MotionCommentResolveView,
    MotionCommentView,
    MotionDocumentDownloadView,
    MotionExportView,
    MotionImportView,
    MotionMetaUpdateView,
    MotionReferenceSearchView,
    MotionShareDownloadView,
    MotionShareRemoveView,
    MotionShareUpdateView,
    MotionStatusView,
)
from .attachments import (
    MotionDocumentDeleteView,
    MotionDocumentRenameView,
    MotionDocumentUploadView,
)
from .editor import (
    DocumentEditorView,
    GuestSharedDocumentsView,
    MotionCreateView,
)
from .list import (
    DocumentFolderCreateView,
    DocumentFolderDeleteView,
    DocumentFolderUpdateView,
    FolderGuestShareDownloadView,
    FolderGuestShareRemoveView,
    FolderGuestShareUpdateView,
    MotionFolderMoveView,
    MotionListView,
)
from .redirects import (
    MotionDetailRedirectView,
    MotionRedirectCreateView,
    MotionRedirectImportView,
    MotionRedirectTrashView,
    MotionRedirectView,
)
from .revisions import (
    DocumentRevisionDetailAPIView,
    DocumentRevisionRestoreView,
    DocumentRevisionsAPIView,
)
from .settings import (
    LetterheadCreateView,
    LetterheadDeleteView,
    LetterheadEditorPreviewView,
    LetterheadEditView,
    LetterheadFileView,
    LetterheadListView,
    LetterheadPreviewView,
    MotionSettingsView,
    MotionTemplateCreateView,
    MotionTemplateDeleteView,
    MotionTemplateEditView,
    MotionTemplateListView,
    MotionTemplatePreviewView,
    MotionTypeCreateView,
    MotionTypeDeleteView,
    MotionTypeEditView,
    MotionTypeListView,
    TopicDeleteView,
    TopicListView,
    TopicUpdateView,
    _generated_letterhead_defaults,
)
from .submission_confirm import SubmissionConfirmView
from .trash import (
    MotionEmptyTrashView,
    MotionPermanentDeleteView,
    MotionRestoreView,
    MotionTrashView,
)

__all__ = [
    "DocumentEditorView",
    "DocumentShareDialogView",
    "FolderShareDialogView",
    "MotionTrashSelectionView",
    "TrashSelectionView",
    "DocumentFolderCreateView",
    "DocumentFolderDeleteView",
    "DocumentFolderUpdateView",
    "DocumentRevisionDetailAPIView",
    "DocumentRevisionRestoreView",
    "DocumentRevisionsAPIView",
    "FolderGuestShareDownloadView",
    "FolderGuestShareRemoveView",
    "FolderGuestShareUpdateView",
    "GuestSharedDocumentsView",
    "LetterheadCreateView",
    "LetterheadDeleteView",
    "LetterheadEditView",
    "LetterheadEditorPreviewView",
    "LetterheadFileView",
    "LetterheadListView",
    "LetterheadPreviewView",
    "MotionAIAssistantView",
    "MotionApprovalDecideView",
    "MotionApprovalRequestView",
    "MotionChecklistActionView",
    "MotionCommentResolveView",
    "MotionCommentView",
    "MotionCreateView",
    "MotionDetailRedirectView",
    "MotionDocumentDownloadView",
    "MotionDocumentUploadView",
    "MotionDocumentRenameView",
    "MotionDocumentDeleteView",
    "MotionEmptyTrashView",
    "MotionExportView",
    "MotionFolderMoveView",
    "MotionImportView",
    "MotionListView",
    "MotionMetaUpdateView",
    "MotionPermanentDeleteView",
    "MotionRedirectCreateView",
    "MotionRedirectImportView",
    "MotionRedirectTrashView",
    "MotionRedirectView",
    "MotionReferenceSearchView",
    "MotionRestoreView",
    "MotionSettingsView",
    "MotionShareDownloadView",
    "MotionShareRemoveView",
    "MotionShareUpdateView",
    "MotionStatusView",
    "MotionTemplateCreateView",
    "MotionTemplateDeleteView",
    "MotionTemplateEditView",
    "MotionTemplateListView",
    "MotionTemplatePreviewView",
    "MotionTrashView",
    "SubmissionConfirmView",
    "MotionTypeCreateView",
    "MotionTypeDeleteView",
    "MotionTypeEditView",
    "MotionTypeListView",
    "TopicDeleteView",
    "TopicListView",
    "TopicUpdateView",
    "_can_manage_folder",
    "_flatten_folder_tree",
    "_generated_letterhead_defaults",
    "_get_org_folder_or_404",
]

from .organisationen import (  # noqa: E402,F401
    GeteilterAnhangView,
    GeteiltesDokumentExportView,
    GeteiltesDokumentView,
    MitUnsGeteiltView,
    TeilenMitOrganisationenView,
)
from .ris import MotionSubmitToAdministrationView  # noqa: E402,F401
