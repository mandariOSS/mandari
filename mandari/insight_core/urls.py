# SPDX-License-Identifier: AGPL-3.0-or-later
"""
URL-Routing für Mandari Insight Core.

Struktur:
- /insight/         → RIS-Portal (Ratsinformationen)
- /public/          → Öffentliche Protokolle
- /sitemap-insight- → Body-Sitemaps

Ohne Bürgerportal (``MODUL_PORTAL=aus``, Issue #1594) bleiben nur robots.txt und die gemeinsamen Adressen unter
/insight/ (``gemeinsame_patterns``), die auch Work nutzt. Die öffentlichen Protokolle brauchen zusätzlich Work.
"""

from django.urls import URLPattern, URLResolver, include, path, re_path

from apps.common import module

from . import views
from .services.indexierung import listenseite, ohne_index, suchseite

app_name = "insight_core"

#: Adressen unter /insight/, die auch ohne Bürgerportal bleiben: Die Recherche in Work zeigt Dokumente und Karten über
#: sie an. Sie gehören zur Drehscheibe (``apps.common.module``, ``gemeinsam`` des Bürgerportals).
gemeinsame_patterns = [
    path("dokumente/<uuid:file_id>/preview/", ohne_index(views.file_proxy), name="file_proxy"),
    # Tile Proxy (DSGVO-konform - alle Map-Tiles werden serverseitig geladen)
    path("tiles/<int:z>/<int:x>/<int:y>", ohne_index(views.tile_proxy), name="tile_proxy"),
]

# =============================================================================
# Insight Portal URLs (RIS) - unter /insight/
#
# Indexierung (Issue #914, services/indexierung.py): ``listenseite`` = noindex mit Filter-, Seiten- oder
# Sortierparametern, ``suchseite`` = immer noindex, ``ohne_index`` = X-Robots-Tag für Teilansichten und Dateien.
# =============================================================================
insight_patterns = [
    # Portal-Startseite
    path("", views.PortalHomeView.as_view(), name="portal_home"),
    # Kommune wechseln
    path("kommune/<uuid:body_id>/", views.set_body, name="set_body"),
    path("kommune/alle/", views.clear_body, name="clear_body"),
    # Kommunenwechsel für Tausende Kommunen (Issue #783): Vorschläge, Nähe, Stöbern, Seite ohne JavaScript
    path("kommunen/", views.kommunen_seite, name="kommunen"),
    path("kommunen/vorschlaege/", ohne_index(views.kommunen_vorschlaege), name="kommunen_vorschlaege"),
    path("kommunen/naehe/", ohne_index(views.kommunen_naehe), name="kommunen_naehe"),
    path("kommunen/stoebern/", ohne_index(views.kommunen_stoebern), name="kommunen_stoebern"),
    # Bürgerportal je Körperschaft (Issue #317): eigener Einstieg, optional mit Zielseite
    path("k/<slug:slug>/", views.portal_entry, name="portal_entry"),
    # Vorschau eines gebuchten, noch nicht freigeschalteten Kommunenportals (Epic #2040)
    path("k/<slug:slug>/vorschau/<str:zeichen>/", ohne_index(views.portal_preview), name="portal_preview"),
    path("vorschau/beenden/", ohne_index(views.portal_preview_end), name="portal_preview_end"),
    # Listen je Kommune mit eigener Adresse, ohne Sitzung (Issue #939, navigation.KOMMUNEN_LISTEN); vor dem
    # Einstieg mit Pfad, der sonst auf die Liste im gemeinsamen Portal weiterleitet
    path(
        "k/<slug:slug>/termine/",
        listenseite(views.portal_list),
        {"liste": "meeting_list"},
        name="portal_meeting_list",
    ),
    path("k/<slug:slug>/vorgaenge/", listenseite(views.portal_list), {"liste": "paper_list"}, name="portal_paper_list"),
    path(
        "k/<slug:slug>/gremien/",
        listenseite(views.portal_list),
        {"liste": "organization_list"},
        name="portal_organization_list",
    ),
    path(
        "k/<slug:slug>/personen/",
        listenseite(views.portal_list),
        {"liste": "person_list"},
        name="portal_person_list",
    ),
    path(
        "k/<slug:slug>/beschluesse/",
        listenseite(views.portal_list),
        {"liste": "decision_list"},
        name="portal_decision_list",
    ),
    # Suche je Kommune (Issue #2022): Adresse mit Kommune und Suchbegriff zum Weitergeben, nie im Index
    path("k/<slug:slug>/suche/", suchseite(views.portal_list), {"liste": "search"}, name="portal_search"),
    # Ersatzsuche ohne Elasticsearch: dieselbe Kommune wie die Seite, die sie nachlädt
    path(
        "k/<slug:slug>/suche/partials/results/",
        ohne_index(views.portal_list),
        {"liste": "search_results"},
        name="portal_search_results",
    ),
    # Seiten je Stadtteil (Issue #2030), nur für Kommunen mit Flächen und genug zugeordneten Vorgängen
    path("k/<slug:slug>/stadtteile/", views.portal_district_list, name="portal_district_list"),
    path("k/<slug:slug>/stadtteile/<slug:stadtteil>/", views.portal_district, name="portal_district"),
    path(
        "k/<slug:slug>/stadtteile/<slug:stadtteil>/feed.atom",
        ohne_index(views.portal_district_feed),
        name="portal_district_feed",
    ),
    # Seiten je Thema (Issue #2032), nur für Kommunen mit genug zugeordneten Vorgängen
    path("k/<slug:slug>/mitreden/", views.portal_participation, name="portal_participation"),
    path("k/<slug:slug>/anfragen/", views.portal_inquiries, name="portal_inquiries"),
    path("k/<slug:slug>/themen/", views.portal_topic_list, name="portal_topic_list"),
    path("k/<slug:slug>/themen/<slug:thema>/", views.portal_topic, name="portal_topic"),
    path("k/<slug:slug>/themen/<slug:thema>/feed.atom", ohne_index(views.portal_topic_feed), name="portal_topic_feed"),
    path("k/<slug:slug>/<path:rest>", views.portal_entry, name="portal_entry_path"),
    # Gremien (Organizations)
    path("gremien/", listenseite(views.OrganizationListView.as_view()), name="organization_list"),
    path("gremien/<uuid:pk>/", views.OrganizationDetailView.as_view(), name="organization_detail"),
    path("gremien/<uuid:pk>/feed.atom", ohne_index(views.organization_feed), name="organization_feed"),
    # Personen
    path("personen/", listenseite(views.PersonListView.as_view()), name="person_list"),
    path("personen/<uuid:pk>/", views.PersonDetailView.as_view(), name="person_detail"),
    path("personen/<uuid:pk>/frage-stellen/", views.AskQuestionView.as_view(), name="ask_question"),
    # Öffentliche Fragen (Ratsfragen-Portal)
    # Beschlüsse als Liste der Entscheidungen (Issue #1270), die Umsetzung „Was wurde aus …?“ als Reiter (Issue #48)
    path("beschluesse/", listenseite(views.DecisionListView.as_view()), name="decision_list"),
    path("beschluesse/umsetzung/", listenseite(views.DecisionTrackingView.as_view()), name="decision_tracking"),
    # Feeds (Issue #1274, views/feeds.py): Atom je Auswahl, Vorgang und Gremium, noindex wie das Kalender-Abo
    path("beschluesse/feed.atom", ohne_index(views.decision_feed), name="decision_feed"),
    path("beschluesse/<uuid:pk>/", views.DecisionDetailView.as_view(), name="decision_detail"),
    path("beschluesse/abo/bestaetigen/<uuid:token>/", views.confirm_decision_subscription, name="decision_confirm"),
    path("beschluesse/abo/abmelden/<uuid:token>/", views.unsubscribe_decision, name="decision_unsubscribe"),
    path("fragen/", listenseite(views.QuestionPortalView.as_view()), name="question_portal"),
    path("fragen/stellen/", views.AskQuestionStartView.as_view(), name="question_start"),
    path("fragen/verifizieren/<str:token>/", views.VerifyQuestionView.as_view(), name="verify_question"),
    path("fragen/antworten/<uuid:token>/", views.AnswerQuestionView.as_view(), name="answer_question"),
    path("fragen/gesendet/", views.QuestionSubmittedView.as_view(), name="question_submitted"),
    path("fragen/<uuid:pk>/", views.QuestionDetailView.as_view(), name="question_detail"),
    # Vorgänge (Papers)
    path("vorgaenge/", listenseite(views.PaperListView.as_view()), name="paper_list"),
    path("vorgaenge/feed.atom", ohne_index(views.paper_list_feed), name="paper_list_feed"),
    path("vorgaenge/<uuid:pk>/", views.PaperDetailView.as_view(), name="paper_detail"),
    path("vorgaenge/<uuid:pk>/feed.atom", ohne_index(views.paper_feed), name="paper_feed"),
    # E-Mail bei Neuem zu einem Vorgang (Issue #2025)
    path("vorgaenge/<uuid:pk>/abo/", ohne_index(views.vorgang_abo_eintragen), name="vorgang_abo_eintragen"),
    path("vorgaenge/abo/bestaetigen/<uuid:token>/", views.vorgang_abo_bestaetigen, name="vorgang_abo_bestaetigen"),
    path("vorgaenge/abo/abmelden/<uuid:token>/", views.vorgang_abo_abmelden, name="vorgang_abo_abmelden"),
    path(
        "vorgaenge/abo/abmelden/alle/<str:kennung>/", views.vorgang_abo_alle_abmelden, name="vorgang_abo_alle_abmelden"
    ),
    path("vorgaenge/<uuid:pk>/zusammenfassung/", ohne_index(views.paper_summary), name="paper_summary"),
    path(
        "vorgaenge/<uuid:pk>/zusammenfassung/bewertung/",
        ohne_index(views.paper_summary_bewertung),
        name="paper_summary_bewertung",
    ),
    # Termine (Meetings)
    path("termine/", listenseite(views.MeetingListView.as_view()), name="meeting_list"),
    path("termine/kalender/", listenseite(views.MeetingCalendarView.as_view()), name="meeting_calendar"),
    path("termine/kalender.ics", ohne_index(views.calendar_feed), name="calendar_feed"),
    path("termine/jahresplan/", listenseite(views.MeetingYearPlanView.as_view()), name="meeting_year_plan"),
    path("termine/<uuid:pk>/", views.MeetingDetailView.as_view(), name="meeting_detail"),
    # Kalenderdatei einer Sitzung („Termin speichern“, Issue #1274), dieselbe UID wie im Kalender-Abo
    path("termine/<uuid:pk>/kalender.ics", ohne_index(views.meeting_ics), name="meeting_ics"),
    # Live-Seite einer Sitzung und Kinomodus (Issue #915): verlinkt nur von der Sitzungsseite (#951), noindex (setzen
    # den X-Robots-Tag selbst)
    path("termine/<uuid:pk>/live/", views.meeting_live, name="meeting_live"),
    path("termine/<uuid:pk>/live/kino/", views.meeting_live_kino, name="meeting_live_kino"),
    # Live-Stand der Sitzungsseite (Issue #1821, insight_core/sitzung_stand.py): Versionsadresse mit ETag/304 und die
    # Bereiche, die sich während der Sitzung ändern; beantwortet vor Sitzung und Anmeldung (SitzungsStandMiddleware)
    path("termine/<uuid:pk>/stand/", ohne_index(views.meeting_stand), name="meeting_stand"),
    path("termine/<uuid:pk>/stand/teile/", ohne_index(views.meeting_stand_teile), name="meeting_stand_teile"),
    path("termine/partials/calendar-events/", ohne_index(views.calendar_events), name="calendar_events"),
    # Dokumente (Files)
    path("dokumente/", views.FileListView.as_view(), name="file_list"),
    # Suche
    path("suche/", suchseite(views.SearchView.as_view()), name="search"),
    path("suche/partials/results/", ohne_index(views.search_results), name="search_results"),
    path("suche/feed.atom", ohne_index(views.search_feed), name="search_feed"),
    # Anleitung „Abonnieren“ mit der Adresse eines Feeds (?feed=<pfad>), noindex
    path("abonnieren/", ohne_index(views.feed_hilfe), name="feed_hilfe"),
    # Karte
    path("karte/", listenseite(views.MapView.as_view()), name="map"),
    path("karte/partials/markers/", ohne_index(views.map_markers), name="map_markers"),
    # Nachbarschaft
    path("nachbarschaft/", listenseite(views.NeighborhoodView.as_view()), name="neighborhood"),
    path("nachbarschaft/autocomplete/", ohne_index(views.neighborhood_autocomplete), name="neighborhood_autocomplete"),
    path("nachbarschaft/partials/results/", ohne_index(views.neighborhood_results), name="neighborhood_results"),
    # Merkliste (Bookmarks)
    path("gespeichert/", views.MerklisteView.as_view(), name="saved"),
    path("merkliste/api/toggle/", ohne_index(views.bookmark_toggle), name="bookmark_toggle"),
    path("merkliste/api/ids/", ohne_index(views.bookmark_ids), name="bookmark_ids"),
    path("merkliste/api/entities/", ohne_index(views.bookmark_entities), name="bookmark_entities"),
    # Benachrichtigungen (Subscriptions)
    path("benachrichtigungen/", views.SubscribeView.as_view(), name="notifications"),
    path("abo/bestaetigen/<uuid:token>/", views.confirm_subscription, name="confirm_subscription"),
    path("abo/verwalten/<uuid:token>/", views.manage_subscription, name="manage_subscription"),
    path("abo/abmelden/<uuid:token>/", views.unsubscribe, name="unsubscribe"),
    # Chat (KI-Assistent)
    path("chat/", views.ChatView.as_view(), name="chat"),
    path("chat/api/message/", ohne_index(views.chat_message), name="chat_message"),
    # IndexNow (Issue #939, services/indexnow.py): Schlüsseldatei, nur mit INDEXNOW_KEY, sonst 404
    re_path(r"^(?P<name>[A-Za-z0-9-]{8,128})\.txt$", views.indexnow_schluessel, name="indexnow_schluessel"),
    # Rückmeldung am Seitenende („War diese Seite hilfreich?“)
    path("rueckmeldung/", ohne_index(views.page_feedback), name="page_feedback"),
    # „Was ist neu?“: Neuigkeiten in Bürgersprache, verlinkt von der Versionsnummer im Fuß (Issue #1261)
    path("neuigkeiten/", views.NeuigkeitenView.as_view(), name="neuigkeiten"),
    # „Offene Daten“: OParl-Schnittstelle mit den Adressen je Kommune, verlinkt im Fuß und aus /oparl/ (Issue #1282)
    path("offene-daten/", views.offene_daten, name="offene_daten"),
    *gemeinsame_patterns,
]

# =============================================================================
# Haupt-URL-Patterns
# =============================================================================


def portal_patterns() -> list[URLPattern | URLResolver]:
    """Adressen des Bürgerportals (Sitemaps, /insight/, öffentliche Protokolle mit Work)."""
    return [
        # SEO: Sitemap-Index + Body-Sitemaps (bleiben in Mandari, da OParl-Daten hier liegen)
        # Wichtig: Index VOR dem Slug-Pattern registrieren ("index" wäre ein gültiger Slug). Alle Pfade beginnen
        # mit /sitemap-insight-: Nur dieser Präfix geht in der Produktion an Django (Caddyfile).
        path("sitemap-insight-index.xml", views.sitemap_index, name="sitemap_index"),
        # Vorgänge und Sitzungen je Kommune in nummerierten Dateien (Issue #914); vor dem Slug-Pattern, das
        # „koeln-vorgaenge-2“ sonst als Slug läse
        re_path(
            r"^sitemap-insight-(?P<body_slug>[-a-zA-Z0-9_]+)-(?P<art>vorgaenge|sitzungen)-(?P<seite>[1-9][0-9]{0,5})"
            r"\.xml$",
            views.body_sitemap_seite,
            name="body_sitemap_seite",
        ),
        path("sitemap-insight-<slug:body_slug>.xml", views.body_sitemap, name="body_sitemap"),
        # Insight Portal (RIS) - alle unter /insight/
        path("insight/", include((insight_patterns, "insight"))),
        *module.nur_mit(module.WORK, oeffentliche_protokolle),
    ]


def oeffentliche_protokolle() -> list[URLPattern | URLResolver]:
    """Öffentliche Fraktionsprotokolle (ohne Login); sie lesen Work."""
    return [
        path(
            "public/<slug:body_slug>/protokolle/",
            views.PublicProtocolListView.as_view(),
            name="public_protocols",
        ),
        path(
            "public/<slug:body_slug>/protokolle/<uuid:meeting_id>/",
            views.PublicProtocolDetailView.as_view(),
            name="public_protocol_detail",
        ),
    ]


def ohne_portal() -> list[URLPattern | URLResolver]:
    """Ohne Bürgerportal nur die gemeinsamen Adressen unter /insight/, im selben Namensraum."""
    return [path("insight/", include((gemeinsame_patterns, "insight")))]


urlpatterns = [
    # SEO: robots.txt (greift im Self-Hosting; in Produktion via Marketing-Site)
    path("robots.txt", views.robots_txt, name="robots_txt"),
    *(portal_patterns() if module.aktiv(module.PORTAL) else ohne_portal()),
]
