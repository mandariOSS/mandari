# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Profil: Sichtbarkeit/Kontakt und „Meine Gremien“ (inkl. Fachgebiete).

Jede Änderung ist ein Befehl (``apps/work/befehle/profil.py``, Issue #1590).
"""

from django.contrib import messages
from django.shortcuts import redirect
from django.views.generic import TemplateView

from apps.common.mixins import WorkViewMixin
from apps.work.befehle import ausfuehren, profil
from apps.work.rahmen import NeueVorlageMixin

from .. import selectors


class ProfileVisibilityView(NeueVorlageMixin, WorkViewMixin, TemplateView):
    """Visibility settings, bio, and contact preferences."""

    template_name = "work/profile/visibility.html"
    neue_vorlage = "work/profile/neu/sichtbarkeit.html"
    permission_required = "dashboard.view"

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["active_nav"] = None
        context["active_tab"] = "visibility"
        context.update(selectors.profile_settings(self.request.user))
        context["oparl_person"] = self.membership.oparl_person
        return context

    def post(self, request, *args, **kwargs):
        inhalt = {
            "bio": request.POST.get("bio", "").strip(),
            "show_email": request.POST.get("show_email") == "on",
            "show_phone": request.POST.get("show_phone") == "on",
            "preferred_contact": request.POST.get("preferred_contact", "email"),
            "contact_signal": request.POST.get("contact_signal", "").strip(),
        }
        _melden(request, ausfuehren(request, profil.SICHTBARKEIT, inhalt), "Sichtbarkeitseinstellungen gespeichert.")
        return redirect("work:profile_visibility", org_slug=self.organization.slug)


class ProfileCommitteesView(NeueVorlageMixin, WorkViewMixin, TemplateView):
    """Personal selection of followed committees ("Meine Gremien").

    Unlike the admin-assigned ``Membership.oparl_committees`` this list is
    freely editable by the member and only personalizes dashboard views.
    """

    template_name = "work/profile/committees.html"
    neue_vorlage = "work/profile/neu/gremien.html"
    permission_required = "dashboard.view"

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["active_nav"] = None
        context["active_tab"] = "committees"
        context.update(selectors.profile_committee_context(self.organization, self.membership))
        # Fachgebiete (Themenkatalog der Organisation)
        context["org_topics"] = selectors.org_topics(self.organization)
        context["expertise_ids"] = selectors.expertise_ids(self.membership)
        return context

    def post(self, request, *args, **kwargs):
        # Fachgebiete speichern (eigenes Formular auf derselben Seite)
        if request.POST.get("action") == "save_expertise":
            inhalt = {"topics": request.POST.getlist("expertise_topics")}
            _melden(request, ausfuehren(request, profil.FACHGEBIETE, inhalt), "Fachgebiete gespeichert.")
            return redirect("work:profile_committees", org_slug=self.organization.slug)

        inhalt = {"committees": request.POST.getlist("committees")}
        _melden(request, ausfuehren(request, profil.GREMIEN, inhalt), "Meine Gremien gespeichert.")
        return redirect("work:profile_committees", org_slug=self.organization.slug)


def _melden(request, ergebnis, erfolg: str) -> None:
    if ergebnis.ok:
        messages.success(request, erfolg)
    else:
        messages.error(request, ergebnis.meldung)
