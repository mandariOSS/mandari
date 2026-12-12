# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Öffentliche Ratsfragen (Abgeordnetenwatch-Stil) für Mandari Insight.

- Portal: alle Fragen einer Kommune mit Filtern, Statistik und Fraktions-Ranking
- Detailseite je Frage (teilbar, SEO)
- Einstieg „Frage stellen“ mit Auswahl der Mandatsträger:in
- Formular, E-Mail-Verifizierung, Antwort per Token-Link

Pausiert (``INSIGHT_QUESTIONS_ENABLED``, Standard aus, Issue #734): Portal und Detailseiten bleiben
lesbar – mit Hinweis und ohne Antwortquoten je Person und Fraktion. Stellen, Bestätigen und Antworten
antworten mit 404.
"""

from django.db.models import Case, Count, F, IntegerField, Q, Value, When
from django.http import Http404
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.generic import DetailView, FormView, ListView, TemplateView, View

from apps.common.params import uuid_param
from hub.ris import selectors as ris_selectors

from .. import throttle
from ..models import PublicQuestion
from ..services import personen_liste, personen_sichtbarkeit, question_service
from ._helpers import ActiveBodyRequiredMixin, get_active_body, link_confirmation

SORT_OPTIONS = [
    ("neu", "Neueste zuerst"),
    ("offen", "Am längsten offen"),
    ("beantwortet", "Zuletzt beantwortet"),
]


class QuestionsEnabledRequiredMixin:
    """Ratsfragen pausiert (``INSIGHT_QUESTIONS_ENABLED``, Standard aus): Die Seite antwortet mit 404."""

    def dispatch(self, request, *args, **kwargs):
        if not question_service.questions_enabled():
            raise Http404("Ratsfragen sind pausiert.")
        return super().dispatch(request, *args, **kwargs)


def _filter_querystring(request, drop=("page",)) -> str:
    params = request.GET.copy()
    for key in drop:
        params.pop(key, None)
    encoded = params.urlencode()
    return f"&{encoded}" if encoded else ""


class QuestionPortalView(ActiveBodyRequiredMixin, ListView):
    """Alle veröffentlichten Ratsfragen der aktiven Kommune."""

    template_name = "pages/questions/portal.html"
    context_object_name = "questions"
    paginate_by = 20

    def get_queryset(self):
        body = get_active_body(self.request)
        if not body:
            return PublicQuestion.objects.none()
        # Nur Fragen an Personen mit laufendem Amt (Issue #1560): Die Frage nennt ihren Namen
        qs = personen_sichtbarkeit.an_oeffentliche(
            PublicQuestion.objects.filter(body=body, status="published")
        ).select_related("recipient")
        get = self.request.GET

        status = get.get("status", "")
        if status == "offen":
            qs = qs.exclude(answer_status="published")
        elif status == "beantwortet":
            qs = qs.filter(answer_status="published")

        topic = get.get("thema", "")
        if topic in dict(PublicQuestion.TOPIC_CHOICES):
            qs = qs.filter(topic=topic)

        # Kennungen aus der Adresse: Ungültige treffen nichts (statt eines Serverfehlers)
        if get.get("person", ""):
            person = uuid_param(get.get("person"))
            qs = qs.filter(recipient_id=person) if person else qs.none()

        if get.get("fraktion", ""):
            faction = uuid_param(get.get("fraktion"))
            today = timezone.now().date()
            qs = (
                qs.filter(
                    personen_liste.bestehende_mitgliedschaft(
                        "recipient", Q(end_date__isnull=True) | Q(end_date__gte=today), organization_id=faction
                    )
                )
                if faction
                else qs.none()
            )

        q = get.get("q", "").strip()
        if q:
            qs = qs.filter(
                Q(subject__icontains=q)
                | Q(question_text__icontains=q)
                # Nur veröffentlichte Antworten: Eine Antwort, die auf die Moderation wartet, darf die Treffer nicht
                # beeinflussen (ihr Text ließe sich sonst Stück für Stück erfragen)
                | Q(answer_text__icontains=q, answer_status="published")
                | Q(recipient__name__icontains=q)
                | Q(recipient__family_name__icontains=q)
            )

        sort = get.get("sort", "neu")
        if sort == "offen":
            # Nur die veröffentlichte Antwort zählt: Eine Antwort, die auf die Moderation wartet, steht wie eine Frage
            # ohne Antwort (nach ``answer_status`` sortiert, käme sie hinter alle offenen und verriete sich)
            qs = qs.annotate(
                antwort_veroeffentlicht=Case(
                    When(answer_status="published", then=Value(1)), default=Value(0), output_field=IntegerField()
                )
            ).order_by("antwort_veroeffentlicht", "published_at")
        elif sort == "beantwortet":
            # Der Zeitpunkt einer noch nicht veröffentlichten Antwort zählt nicht für die Reihenfolge
            qs = qs.annotate(
                beantwortet_am=Case(When(answer_status="published", then=F("answered_at")), default=Value(None))
            ).order_by(F("beantwortet_am").desc(nulls_last=True), "-published_at")
        else:
            qs = qs.order_by("-published_at", "-created_at")
        return qs

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        body = get_active_body(self.request)
        get = self.request.GET

        questions = list(context["questions"])
        faction_map = question_service.get_faction_map([q.recipient for q in questions])
        for q in questions:
            q.recipient_faction = faction_map.get(q.recipient_id)

        enabled = question_service.questions_enabled()
        ranking = question_service.get_faction_ranking(body) if body else []
        context.update(
            {
                "questions": questions,
                "stats": question_service.get_body_stats(body) if body else {},
                # Pausiert keine Antwortquote je Fraktion; die Fraktionen bleiben als Filter
                "faction_ranking": ranking if enabled else [],
                "faction_options": [row for row in ranking if row["organization"]],
                "topic_counts": question_service.get_topic_counts(body) if body else [],
                "topic_choices": PublicQuestion.TOPIC_CHOICES,
                "sort_options": SORT_OPTIONS,
                "filter_status": get.get("status", ""),
                "filter_topic": get.get("thema", ""),
                "filter_faction": get.get("fraktion", ""),
                "filter_person": get.get("person", ""),
                "filter_q": get.get("q", "").strip(),
                "filter_sort": get.get("sort", "neu"),
                "has_filters": any(get.get(k) for k in ("status", "thema", "fraktion", "person", "q")),
                "filter_querystring": _filter_querystring(self.request),
                "top_recipients": question_service.get_top_recipients(body) if body else [],
            }
        )
        person_id = uuid_param(get.get("person"))
        if person_id and body:
            # Nur Personen dieser Kommune, die weder gelöscht noch zurückgenommen sind: Die Kennung allein darf
            # keinen Namen liefern
            context["filter_person_obj"] = ris_selectors.public_person([body], person_id)

        from ..seo import get_page_seo

        context["seo"] = get_page_seo(
            self.request,
            title="Ratsfragen",
            description=(
                "Öffentliche Fragen an Ratsmitglieder und ihre Antworten – "
                "transparent, nachvollziehbar und für alle sichtbar."
            ),
            body=body,
            keywords=["Ratsfragen", "Fragen an Ratsmitglieder", "Kommunalpolitik", "Transparenz"],
        ).to_dict()
        return context


class QuestionDetailView(DetailView):
    """Einzelne veröffentlichte Frage mit Antwort — eigene, teilbare URL."""

    model = PublicQuestion
    template_name = "pages/questions/detail.html"
    context_object_name = "question"

    def get_queryset(self):
        return personen_sichtbarkeit.an_oeffentliche(PublicQuestion.objects.filter(status="published")).select_related(
            "recipient", "body"
        )

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        question = self.object
        person = question.recipient
        enabled = question_service.questions_enabled()
        related = (
            PublicQuestion.objects.filter(recipient=person, status="published")
            .exclude(id=question.id)
            .order_by("-published_at")[:5]
        )
        context.update(
            {
                "person": person,
                "faction": question_service.get_faction(person),
                "council_role": question_service.get_council_role(person),
                # Pausiert eingefroren: keine Antwortquote, keine weitere Frage
                "answer_stats": question_service.get_answer_stats(person) if enabled else None,
                "related_questions": related,
                "can_ask": enabled and question_service.is_mandate_holder(person),
            }
        )

        from ..seo import get_question_seo

        context["seo"] = get_question_seo(question, self.request).to_dict()
        return context


class AskQuestionStartView(QuestionsEnabledRequiredMixin, ActiveBodyRequiredMixin, TemplateView):
    """Einstieg: Mandatsträger:in auswählen, an die eine Frage gehen soll."""

    template_name = "pages/questions/start.html"

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        body = get_active_body(self.request)
        q = self.request.GET.get("q", "").strip()

        persons = personen_sichtbarkeit.nur_oeffentliche(question_service.mandate_holders_queryset(body)).annotate(
            question_count=Count("public_questions", filter=Q(public_questions__status="published"), distinct=True),
            answered_count=Count(
                "public_questions",
                filter=Q(public_questions__status="published", public_questions__answer_status="published"),
                distinct=True,
            ),
        )
        if q:
            persons = persons.filter(
                Q(name__icontains=q)
                | Q(family_name__icontains=q)
                | Q(given_name__icontains=q)
                | Q(personen_liste.bestehende_mitgliedschaft("pk", organization__name__icontains=q))
            ).distinct()
        persons = list(persons.order_by("family_name", "given_name")[:300])
        faction_map = question_service.get_faction_map(persons)
        for person in persons:
            person.faction = faction_map.get(person.id)

        factions = ris_selectors.organizations_by_ids({org.id for org in faction_map.values()})

        context.update({"persons": persons, "filter_q": q, "factions": factions})

        from ..seo import get_page_seo

        context["seo"] = get_page_seo(
            self.request,
            title="Frage stellen",
            description="Wählen Sie ein Ratsmitglied aus und stellen Sie Ihre öffentliche Frage.",
            body=body,
            robots="noindex, follow",
        ).to_dict()
        return context


class AskQuestionView(QuestionsEnabledRequiredMixin, FormView):
    """Formular zum Stellen einer öffentlichen Frage an ein Ratsmitglied."""

    template_name = "pages/persons/ask_question.html"

    def get_form_class(self):
        from ..forms import PublicQuestionForm

        return PublicQuestionForm

    def dispatch(self, request, *args, **kwargs):
        self.active_body = get_active_body(request)
        self.person = ris_selectors.existing_persons_by_ids([kwargs["pk"]]).first()
        if self.person is None:
            raise Http404
        if self.active_body and self.person.body_id != self.active_body.id:
            raise Http404
        if not question_service.is_mandate_holder(self.person) or not personen_sichtbarkeit.ist_oeffentlich(
            self.person
        ):
            raise Http404
        return super().dispatch(request, *args, **kwargs)

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["person"] = self.person
        context["faction"] = question_service.get_faction(self.person)
        context["answer_stats"] = question_service.get_answer_stats(self.person)
        context["topic_choices"] = PublicQuestion.TOPIC_CHOICES

        from ..seo import get_page_seo

        context["seo"] = get_page_seo(
            self.request,
            title=f"Frage an {self.person.display_name}",
            description=f"Stellen Sie {self.person.display_name} eine öffentliche Frage.",
            body=self.person.body,
            robots="noindex, follow",
        ).to_dict()
        return context

    def form_valid(self, form):
        email = form.cleaned_data["questioner_email"]
        if not question_service.check_rate_limit(email):
            form.add_error(
                None,
                "Sie haben heute bereits zu viele Fragen eingereicht. Bitte versuchen Sie es morgen erneut.",
            )
            return self.form_invalid(form)
        # Die Frage löst eine Bestätigungsmail aus: zusätzlich je IP-Adresse gedrosselt
        if throttle.mail_ip_exceeded(self.request):
            form.add_error(None, "Es wurden gerade zu viele Fragen gestellt. Bitte versuchen Sie es später erneut.")
            return self.form_invalid(form)

        # Speichert die Frage und bittet per Mail um Bestätigung (aus der Anfrage oder aus dem Abonnement, #529)
        question_service.frage_einreichen(form, self.person)
        return redirect("insight_core:insight:question_submitted")


class VerifyQuestionView(QuestionsEnabledRequiredMixin, View):
    """E-Mail-Verifizierung einer eingereichten Frage (GET zeigt die Bestätigungsseite, POST bestätigt)."""

    @staticmethod
    def _question_or_404(token: str) -> PublicQuestion:
        question = PublicQuestion.find_by_token(token, PublicQuestion.objects.filter(status="unverified"))
        if question is None:
            raise Http404
        return question

    def get(self, request, token):
        question = self._question_or_404(token)
        return link_confirmation(
            request,
            title="Frage bestätigen",
            message=f"Bitte bestätigen Sie Ihre Frage an {question.recipient.display_name}.",
            button="Frage bestätigen",
        )

    def post(self, request, token):
        question = self._question_or_404(token)
        question_service.frage_bestaetigen(question)  # informiert auch die Moderation (#529)
        return render(request, "pages/questions/verified.html", {"question": question})


class AnswerQuestionView(QuestionsEnabledRequiredMixin, FormView):
    """Antwort-Formular für Ratsmitglieder (Token-basiert, kein Login nötig)."""

    template_name = "pages/questions/answer_form.html"

    def get_form_class(self):
        from ..forms import PublicAnswerForm

        return PublicAnswerForm

    def dispatch(self, request, *args, **kwargs):
        self.question = get_object_or_404(
            PublicQuestion,
            answer_token=kwargs["token"],
            status="published",
            answer_status="none",
        )
        return super().dispatch(request, *args, **kwargs)

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        context["question"] = self.question
        return context

    def form_valid(self, form):
        # informiert auch die Moderation (#529)
        question_service.antwort_einreichen(self.question, form.cleaned_data["answer_text"])
        return render(self.request, "pages/questions/answer_submitted.html", {"question": self.question})


class QuestionSubmittedView(QuestionsEnabledRequiredMixin, TemplateView):
    """Bestätigungsseite nach Absenden einer Frage."""

    template_name = "pages/questions/submitted.html"
