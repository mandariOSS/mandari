# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Views für Mandari Insight Core.

Server-Side Rendering mit Django Templates + HTMX.
Thematisch aufgeteiltes Paket; alle Namen werden hier re-exportiert,
damit bestehende Imports (``from insight_core import views``)
unverändert funktionieren.
"""

from ._helpers import (
    get_active_body,
    is_all_bodies_mode,
)
from .bookmarks import (
    MerklisteView,
    bookmark_entities,
    bookmark_ids,
    bookmark_toggle,
)
from .chat import (
    ChatView,
    _check_rate_limit,
    _get_client_ip,
    chat_message,
)
from .decisions import (  # noqa: F401
    DecisionDetailView,
    DecisionListView,
    DecisionTrackingView,
    confirm_decision_subscription,
    unsubscribe_decision,
)
from .districts import portal_district, portal_district_feed, portal_district_list
from .feedback import page_feedback
from .feeds import (
    decision_feed,
    feed_hilfe,
    meeting_ics,
    organization_feed,
    paper_feed,
    paper_list_feed,
    search_feed,
)
from .files import (
    FileListView,
    _annotate_files_with_context,
    _file_proxy_error,
    file_proxy,
)
from .home import (
    PortalHomeView,
    clear_body,
    set_body,
)
from .inquiries import portal_inquiries
from .kommunen import (
    kommunen_naehe,
    kommunen_seite,
    kommunen_stoebern,
    kommunen_vorschlaege,
)
from .live import meeting_live, meeting_live_kino
from .maps import (
    MapView,
    map_markers,
    tile_proxy,
)
from .meetings import (
    MeetingCalendarView,
    MeetingDetailView,
    MeetingListView,
    MeetingYearPlanView,
    calendar_events,
    calendar_feed,
)
from .neighborhood import (
    NeighborhoodView,
    neighborhood_autocomplete,
    neighborhood_results,
)
from .neuigkeiten import NeuigkeitenView
from .offene_daten import offene_daten
from .organizations import (
    OrganizationDetailView,
    OrganizationListView,
)
from .papers import (
    PaperDetailView,
    PaperListView,
    paper_summary,
    paper_summary_bewertung,
)
from .participation import portal_participation
from .persons import (
    COUNCIL_ROLES,
    PersonDetailView,
    PersonListView,
)
from .portal import portal_entry, portal_list, portal_preview, portal_preview_end
from .protocols import (
    PublicProtocolDetailView,
    PublicProtocolListView,
)
from .questions import (
    AnswerQuestionView,
    AskQuestionStartView,
    AskQuestionView,
    QuestionDetailView,
    QuestionPortalView,
    QuestionSubmittedView,
    VerifyQuestionView,
)
from .search import (
    SearchView,
    search_results,
)
from .sitemap import (
    body_sitemap,
    body_sitemap_seite,
    indexnow_schluessel,
    robots_txt,
    sitemap_index,
)
from .sitzung_stand import meeting_stand, meeting_stand_teile
from .subscriptions import (
    SubscribeView,
    confirm_subscription,
    manage_subscription,
    unsubscribe,
)
from .topics import portal_topic, portal_topic_feed, portal_topic_list
from .vorgang_abo import (
    vorgang_abo_abmelden,
    vorgang_abo_alle_abmelden,
    vorgang_abo_bestaetigen,
    vorgang_abo_eintragen,
)

__all__ = [
    "AnswerQuestionView",
    "AskQuestionStartView",
    "AskQuestionView",
    "COUNCIL_ROLES",
    "ChatView",
    "FileListView",
    "MapView",
    "MeetingCalendarView",
    "MeetingYearPlanView",
    "MeetingDetailView",
    "MeetingListView",
    "MerklisteView",
    "NeighborhoodView",
    "NeuigkeitenView",
    "OrganizationDetailView",
    "OrganizationListView",
    "PaperDetailView",
    "PaperListView",
    "PersonDetailView",
    "PersonListView",
    "PortalHomeView",
    "kommunen_naehe",
    "kommunen_seite",
    "kommunen_stoebern",
    "kommunen_vorschlaege",
    "portal_district",
    "portal_district_feed",
    "portal_district_list",
    "portal_inquiries",
    "portal_participation",
    "portal_topic",
    "portal_topic_feed",
    "portal_topic_list",
    "portal_entry",
    "portal_preview",
    "portal_preview_end",
    "portal_list",
    "PublicProtocolDetailView",
    "PublicProtocolListView",
    "QuestionDetailView",
    "QuestionPortalView",
    "QuestionSubmittedView",
    "SearchView",
    "SubscribeView",
    "VerifyQuestionView",
    "_annotate_files_with_context",
    "_check_rate_limit",
    "_file_proxy_error",
    "_get_client_ip",
    "body_sitemap",
    "body_sitemap_seite",
    "indexnow_schluessel",
    "robots_txt",
    "sitemap_index",
    "bookmark_entities",
    "bookmark_ids",
    "bookmark_toggle",
    "calendar_events",
    "calendar_feed",
    "chat_message",
    "clear_body",
    "confirm_subscription",
    "decision_feed",
    "feed_hilfe",
    "meeting_ics",
    "organization_feed",
    "paper_feed",
    "paper_list_feed",
    "search_feed",
    "file_proxy",
    "get_active_body",
    "is_all_bodies_mode",
    "manage_subscription",
    "map_markers",
    "meeting_live",
    "meeting_live_kino",
    "meeting_stand",
    "meeting_stand_teile",
    "neighborhood_autocomplete",
    "neighborhood_results",
    "offene_daten",
    "page_feedback",
    "paper_summary",
    "paper_summary_bewertung",
    "search_results",
    "set_body",
    "tile_proxy",
    "unsubscribe",
    "vorgang_abo_abmelden",
    "vorgang_abo_alle_abmelden",
    "vorgang_abo_bestaetigen",
    "vorgang_abo_eintragen",
]
