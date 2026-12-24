# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Notification views for the Work module.

Gelesen markieren geht über die Befehle ``work.notification.mark_seen`` und ``.mark_all_seen``
(``apps.work.befehle.persoenlich``); die übrigen Views lesen nur.
"""

from collections.abc import Iterable
from datetime import datetime, timedelta

from django.http import JsonResponse
from django.shortcuts import redirect
from django.utils import timezone
from django.views import View
from django.views.generic import TemplateView

from apps.common.mixins import WorkViewMixin
from apps.common.params import int_param
from apps.work.befehle import ausfuehren
from apps.work.befehle.persoenlich import ALLE_GELESEN, GELESEN
from apps.work.rahmen import NeueVorlageMixin

from .models import Notification, NotificationType
from .services import NotificationHub


def zeitgruppen(notifications: Iterable[Notification], jetzt: datetime | None = None) -> list[dict[str, object]]:
    """
    Benachrichtigungen, neueste zuerst, in höchstens vier Gruppen: Heute, Gestern, Diese Woche (ab Montag), Älter.

    Leere Gruppen fehlen. Montags gibt es „Diese Woche“ nicht, dienstags fällt sie mit „Gestern“ zusammen.
    """
    heute = timezone.localdate(jetzt)
    montag = heute - timedelta(days=heute.weekday())
    gruppen: list[tuple[str, list[Notification]]] = [("Heute", []), ("Gestern", []), ("Diese Woche", []), ("Älter", [])]
    for notification in notifications:
        tag = timezone.localdate(notification.created_at)
        if tag >= heute:
            stelle = 0
        elif tag == heute - timedelta(days=1):
            stelle = 1
        else:
            stelle = 2 if tag >= montag else 3
        gruppen[stelle][1].append(notification)
    return [{"titel": titel, "eintraege": eintraege} for titel, eintraege in gruppen if eintraege]


class NotificationCenterView(NeueVorlageMixin, WorkViewMixin, TemplateView):
    """Full notification center page."""

    # Nur eigene Benachrichtigungen (recipient=self.membership) – auch Gäste pollen die Glocke
    guest_allowed = True

    template_name = "work/notifications/center.html"
    neue_vorlage = "work/notifications/neu/liste.html"
    permission_required = None  # All members can view their notifications

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["active_nav"] = "notifications"

        # Get notifications with pagination
        page = int_param(self.request.GET.get("page"), 1, minimum=1)
        per_page = 20
        offset = (page - 1) * per_page

        own = NotificationHub.for_recipient(self.membership)
        total = own.count()
        # Reiter „Ungelesen“ (?filter=unread) zeigt nur Ungelesenes; bisher zeigte er alle (Issue #951)
        liste = own.filter(is_read=False) if self.request.GET.get("filter") == "unread" else own
        notifications = liste.select_related("actor__user")[offset : offset + per_page]

        context["notifications"] = notifications
        context["gruppen"] = zeitgruppen(notifications)
        context["total_count"] = total
        context["unread_count"] = NotificationHub.get_unread_count(self.membership)
        context["page"] = page
        context["has_more"] = (offset + per_page) < (total if liste is own else liste.count())
        context["notification_types"] = NotificationType.choices

        return context


class NotificationPreferencesView(WorkViewMixin, View):
    """Redirect to profile notification settings."""

    permission_required = None

    def get(self, request, *args, **kwargs):
        return redirect("work:profile_notifications", org_slug=self.organization.slug)

    def post(self, request, *args, **kwargs):
        return redirect("work:profile_notifications", org_slug=self.organization.slug)


class NotificationListPartialView(WorkViewMixin, View):
    """HTMX partial for notification dropdown."""

    # Nur eigene Benachrichtigungen (recipient=self.membership) – auch Gäste pollen die Glocke
    guest_allowed = True

    permission_required = None

    def get(self, request, *args, **kwargs):
        """Return recent notifications as HTML partial."""
        notifications = NotificationHub.for_recipient(self.membership).select_related("actor__user")[:10]

        unread_count = NotificationHub.get_unread_count(self.membership)

        from django.template.loader import render_to_string

        html = render_to_string(
            "work/notifications/partials/dropdown_list.html",
            {
                "notifications": notifications,
                "unread_count": unread_count,
                "organization": self.organization,
            },
            request=request,
        )

        return JsonResponse(
            {
                "html": html,
                "unread_count": unread_count,
            }
        )


class NotificationMarkReadView(WorkViewMixin, View):
    """Mark notification(s) as read."""

    # Nur eigene Benachrichtigungen (recipient=self.membership) – auch Gäste pollen die Glocke
    guest_allowed = True

    permission_required = None

    def post(self, request, *args, **kwargs):
        """Mark notification as read."""
        notification_id = kwargs.get("notification_id")

        if notification_id:
            # Eine eigene Benachrichtigung (eine Ankündigung gilt danach in allen Organisationen als gelesen)
            ergebnis = ausfuehren(request, GELESEN, {"notification": str(notification_id)})
            if not ergebnis.ok:
                return JsonResponse({"success": False, "error": "Not found"}, status=404)
            return JsonResponse({"success": True})
        # Alle eigenen Benachrichtigungen
        ergebnis = ausfuehren(request, ALLE_GELESEN, {"until": timezone.now().isoformat()})
        if not ergebnis.ok or ergebnis.quittung is None:
            return JsonResponse({"success": False, "error": ergebnis.meldung}, status=400)
        return JsonResponse({"success": True, "count": ergebnis.quittung.data["count"]})


class NotificationCountView(WorkViewMixin, View):
    """Get unread notification count (for polling/SSE)."""

    # Nur eigene Benachrichtigungen (recipient=self.membership) – auch Gäste pollen die Glocke
    guest_allowed = True

    permission_required = None

    def get(self, request, *args, **kwargs):
        """Return unread count as JSON."""
        count = NotificationHub.get_unread_count(self.membership)
        antwort = {"count": count}
        # Zahlen an der Navigation (Issue #1492) im selben Abruf: offene Aufgaben und wartende Freigaben der Person
        if not getattr(self.membership, "is_guest", False):
            from apps.work.dashboard.selectors import zaehler

            antwort["zaehler"] = zaehler(self.organization, self.membership)
        return JsonResponse(antwort)


class NotificationLatestView(WorkViewMixin, View):
    """Get latest unread notifications (for polling fallback)."""

    # Nur eigene Benachrichtigungen (recipient=self.membership) – auch Gäste pollen die Glocke
    guest_allowed = True

    permission_required = None

    def get(self, request, *args, **kwargs):
        """Return latest unread notifications."""
        since = request.GET.get("since")
        limit = int_param(request.GET.get("limit"), 5, minimum=1, maximum=20)

        # Ankündigungen zeigt Start einmal als eigene Meldung mit ihren Links (partials/toasts.html) und die
        # Glocke, nicht zusätzlich diese Abfrage (Issue #857); im Zähler bleiben sie
        notifications = (
            NotificationHub.for_recipient(self.membership)
            .filter(is_read=False)
            .exclude(notification_type=NotificationType.ANNOUNCEMENT)
            .select_related("actor__user")
        )

        if since:
            try:
                since_dt = datetime.fromisoformat(since.replace("Z", "+00:00"))
                notifications = notifications.filter(created_at__gt=since_dt)
            except (ValueError, TypeError):
                pass

        notifications = notifications[:limit]

        data = []
        for n in notifications:
            data.append(
                {
                    "id": str(n.id),
                    "title": n.title,
                    "message": n.message[:100],
                    "type": n.notification_type,
                    "icon": n.icon,
                    "color": n.color,
                    "link": n.link,
                    "created_at": n.created_at.isoformat(),
                }
            )

        return JsonResponse(
            {
                "notifications": data,
                "count": NotificationHub.get_unread_count(self.membership),
            }
        )
