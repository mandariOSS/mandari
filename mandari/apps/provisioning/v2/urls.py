# SPDX-License-Identifier: AGPL-3.0-or-later
from django.urls import path, re_path

from . import views

app_name = "provisioning_v2"

urlpatterns = [
    path("work/", views.WorkCollectionView.as_view(), name="work_list"),
    # Die Kennung prüft die View (Antwort 400 mit Feldfehler statt einer stummen 404)
    re_path(r"^work/(?P<ref>[^/]+)/?$", views.WorkDetailView.as_view(), name="work_detail"),
    # Rundmail an alle Konten (Issue #1935); „recipients“ vor der Kennung
    re_path(r"^broadcasts/recipients/?$", views.BroadcastRecipientsView.as_view(), name="broadcast_recipients"),
    re_path(r"^broadcasts/(?P<ref>[^/]+)/?$", views.BroadcastDetailView.as_view(), name="broadcast_detail"),
]
