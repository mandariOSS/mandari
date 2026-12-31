# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Antrag bei der Verwaltung einreichen — Vorschau, Formular und Statusseite (Issue #40).

Mit nutzbarer Einreichungsverbindung zu mandari Session geht der Antrag dorthin; sonst per E-Mail
an die gepflegten Verwaltungskontakte (Issue #580, ``email_submission``).

Eingereicht wird wie bisher außerhalb von Work (Befehl ``submission.submit`` beim Eigentümer Session bzw. Versand per
E-Mail, beides ohne offene Transaktion); danach hält der Befehl ``work.document.record_submission`` die Einreichung am
Dokument fest (``apps/work/befehle/einreichung.py``, Issue #1590).
"""

from io import BytesIO

from django.contrib import messages
from django.core.exceptions import PermissionDenied
from django.http import FileResponse, Http404
from django.shortcuts import get_object_or_404, redirect
from django.views.generic import TemplateView, View

from apps.common.feldverschluesselung import sortiert
from apps.common.mixins import WorkViewMixin
from apps.work.befehle import ausfuehren, einreichung
from apps.work.sanitize import safe_editor_html

from .. import (
    administration_feedback,
    email_submission,
    non_public,
    ris_submission,
    verwaltung_entfernt,
    verwaltung_lokal,
)
from ..models import Motion

APPLICATION_TYPE_CHOICES = [
    ("motion", "Antrag"),
    ("inquiry", "Anfrage"),
    ("resolution", "Resolution"),
    ("urgent", "Dringlichkeitsantrag"),
    ("amendment", "Änderungsantrag"),
    ("other", "Sonstiges"),
]


def _dokument(view: WorkViewMixin, *bezuege: str) -> Motion:
    """Dokument der Organisation aus der Adresse, mit den angegebenen Bezügen; sonst 404."""
    return get_object_or_404(
        Motion.objects.select_related(*bezuege), id=view.kwargs["motion_id"], organization=view.organization
    )


class MotionSubmitToAdministrationView(WorkViewMixin, TemplateView):
    """GET: Vorschau + Formular (oder Statusseite), POST: einreichen."""

    template_name = "work/motions/neu/einreichen.html"
    permission_required = "motions.submit_to_ris"

    def _get_motion(self):
        motion = _dokument(self, "document_type", "session_application__tenant", "remote_submission")
        if not motion.can_edit(self.membership):
            raise PermissionDenied("Kein Zugriff auf dieses Dokument.")
        return motion

    def get_context_data(self, **kwargs):
        context = super().get_context_data(**kwargs)
        motion = kwargs.get("motion") or self._get_motion()
        if motion.is_sworn_in_only():
            # „Nichtöffentliche Vorgänge“ (Issue #873): Die Seite zeigt den Inhalt als Vorschau, auch wenn sich
            # solche Dokumente nicht einreichen lassen. Jeder Aufruf steht in der Änderungshistorie.
            non_public.log_access(motion, self.membership, self.request, non_public.ACCESS_SUBMISSION_PREVIEW)
        connection = ris_submission.get_connection(self.organization)
        usable, reason = ris_submission.connection_state(connection)
        allowed, block_reason = ris_submission.can_submit(motion, self.membership)
        # E-Mail-Weg (#580): nur ohne nutzbare Session-Verbindung und mit gepflegten Kontakten
        contacts = email_submission.contacts_for(self.organization)
        # Öffentlich zulässiger Rückmeldestand der Verwaltung (Issue #316); bei ausgeschaltetem Sitzungsdienst der
        # zuletzt bekannte mit Datum (Issue #1590)
        feedback_stand = administration_feedback.anzeigestand(motion)

        context.update(
            {
                "motion": motion,
                "motion_content": safe_editor_html(motion.get_content_decrypted()),
                "connection": connection,
                "connection_usable": usable,
                "connection_reason": reason,
                "can_submit_now": usable and allowed,
                "block_reason": block_reason,
                "can_manage_connection": self.membership.has_permission("faction.manage"),
                "application": motion.session_application or administration_feedback.remote_application(motion),
                "feedback": feedback_stand.feedback,
                "feedback_stand": feedback_stand,
                "application_type_choices": APPLICATION_TYPE_CHOICES,
                # Gremien einer Verwaltung in einer anderen Installation kennt Work nicht (Issue #542)
                "target_organizations": (
                    verwaltung_lokal.zielgremien(connection.tenant_id)
                    if connection is not None and not connection.is_remote and connection.tenant_id
                    else []
                ),
                "email_submission": email_submission.latest_submission(motion),
                "email_mode": not usable and bool(contacts),
                "email_contacts": contacts,
                # Dieselben Regeln wie beim Session-Weg (can_submit berücksichtigt Einreichungen per E-Mail)
                "email_can_submit": allowed,
                "email_block_reason": block_reason,
                "email_attachments": email_submission.planned_attachments(motion),
                "email_pdf_name": email_submission.pdf_filename(motion),
                "email_max_mb": email_submission.EMAIL_ATTACHMENTS_MAX_BYTES // (1024 * 1024),
                "can_manage_contacts": self.membership.has_permission("organization.edit"),
            }
        )
        if "email_form" not in context:
            # Nach einem abgelehnten POST steht das eingegebene Formular schon im Kontext (kwargs)
            context["email_form"] = email_submission.initial_form(motion, contacts)
        if "form" not in context:
            context["form"] = kwargs.get("form") or ris_submission.build_prefill(motion)
        # Anhänge, die mitgehen, und solche, die die Verwaltung nicht annimmt (#584)
        context["attachments_accepted"], context["attachments_rejected"] = ris_submission.attachment_preview(motion)
        return context

    def _post_email(self, request, motion, email_form):
        errors = []
        if not email_form["confirmed"]:
            errors.append("Bitte bestätigen, dass der Antrag verbindlich eingereicht werden soll.")
        if not errors:
            try:
                # Der Versand läuft ohne offene Transaktion; danach hält der Befehl die Einreichung fest
                submission = email_submission.send_by_email(
                    motion,
                    self.membership,
                    contact_ids=email_form["contact_ids"],
                    subject=email_form["subject"],
                    message=email_form["message"],
                )
            except ris_submission.SubmissionError as exc:
                errors.append(str(exc))
            else:
                ergebnis = ausfuehren(
                    request, einreichung.FESTHALTEN, einreichung.inhalt(motion, submission.pk, einreichung.EMAIL)
                )
                recipients = sortiert(submission.recipients.all(), "label", "email")
                delivered = [r for r in recipients if r.delivered]
                messages.success(
                    request,
                    "Antrag per E-Mail eingereicht an " + ", ".join(r.label for r in delivered) + ".",
                )
                missing = [r for r in recipients if not r.delivered]
                if missing:
                    messages.warning(
                        request,
                        "Nicht zugestellt an: "
                        + ", ".join(r.label for r in missing)
                        + ". Bitte dort direkt nachreichen.",
                    )
                if not ergebnis.ok:
                    # Die Mails sind zugestellt; nur der Stand in Work fehlt noch
                    messages.error(request, ergebnis.meldung)
                return redirect("work:document_editor", org_slug=self.organization.slug, motion_id=motion.id)

        for error in errors:
            messages.error(request, error)
        context = self.get_context_data(motion=motion, email_form=email_form)
        return self.render_to_response(context)

    def post(self, request, *args, **kwargs):
        motion = self._get_motion()
        email_form = email_submission.form_from_post(request.POST)
        if email_form is not None:
            return self._post_email(request, motion, email_form)
        form, errors = ris_submission.form_from_post(request.POST)

        if not errors:
            skipped: list[str] = []
            # Der Weg steht vor dem Senden fest und gilt auch für das Festhalten (Issue #542)
            connection = ris_submission.get_connection(self.organization)
            remote = connection is not None and connection.is_remote
            try:
                # Befehl submission.submit an mandari Session, danach work.document.record_submission in Work
                receipt = ris_submission.send_submission(
                    motion, self.membership, form, skipped=skipped, connection=connection
                )
            except ris_submission.SubmissionError as exc:
                errors.append(str(exc))
            else:
                via = ris_submission.via_for(connection)
                ergebnis = ausfuehren(
                    request, einreichung.FESTHALTEN, einreichung.inhalt(motion, receipt.aggregate_id, via)
                )
                if not ergebnis.ok:
                    # Die Verwaltung hat den Antrag schon; nur der Stand in Work fehlt (Wiederholung hält ihn fest)
                    errors.append(
                        f"{ergebnis.meldung} Der Antrag ist bei der Verwaltung eingegangen "
                        f"(Eingangsnummer {receipt.reference})."
                    )
                else:
                    if remote:
                        self._submitted_remote(request, receipt, connection, skipped)
                    else:
                        self._submitted(request, receipt, skipped)
                    return redirect("work:document_editor", org_slug=self.organization.slug, motion_id=motion.id)

        for error in errors:
            messages.error(request, error)
        context = self.get_context_data(motion=motion, form=form)
        return self.render_to_response(context)

    def _submitted_remote(self, request, receipt, connection, skipped):
        """Meldungen nach der Einreichung bei einer anderen Installation (Issue #542): Eingangsnummer aus der Quittung."""
        messages.success(
            request, f"Antrag eingereicht. Eingangsnummer bei {connection.remote_tenant_name}: {receipt.reference}."
        )
        if skipped:
            messages.warning(
                request,
                "Nicht übermittelt: " + "; ".join(skipped) + ". Bitte bei Bedarf direkt nachreichen.",
            )

    def _submitted(self, request, receipt, skipped):
        """Meldungen nach der Einreichung: Eingangsnummer, Zahl der Anhänge, nicht übernommene Anhänge."""
        application = ris_submission.application_for(receipt, self.organization, request.user)
        if application is None:
            messages.success(request, "Antrag eingereicht.")
        else:
            # Die automatisch erzeugte Antragsfassung (PDF) zählt nicht als Anhang (zählt Session)
            anhaenge = int(application.get("attachments", 0))
            hinweis = (
                f" Mit {anhaenge} Anhang." if anhaenge == 1 else (f" Mit {anhaenge} Anhängen." if anhaenge else "")
            )
            messages.success(
                request,
                f"Antrag eingereicht. Eingangsnummer bei {application['tenant_name']}: {application['reference']}."
                f"{hinweis}",
            )
        if skipped:
            # Namen und Gründe stammen aus festen Texten der Prüfung, nicht aus Ausnahmen
            messages.warning(
                request,
                "Nicht übermittelt: " + "; ".join(skipped) + ". Bitte bei Bedarf direkt nachreichen.",
            )


class AdministrationAnswerView(WorkViewMixin, View):
    """
    Dokument, mit dem die Verwaltung auf den Antrag geantwortet hat (Issue #1769), als Download. Es liegt bei der
    Verwaltung und wird bei jedem Abruf dort geholt; sehen darf es, wer das Dokument in Work sieht (ohne Gäste).
    """

    permission_required = "motions.view"
    http_method_names = ["get", "head"]

    def get(self, request, *args, **kwargs):
        motion = _dokument(self, "organization", "remote_submission")
        if not motion.can_access(self.membership):
            raise PermissionDenied("Kein Zugriff auf dieses Dokument.")
        try:
            datei = administration_feedback.antwortdokument(motion)
        except verwaltung_entfernt.VerwaltungError as fehler:
            messages.error(request, fehler.meldung)
            return redirect("work:document_editor", org_slug=self.organization.slug, motion_id=motion.pk)
        if datei is None:
            raise Http404("Zu diesem Antrag gibt es kein Dokument der Antwort.")
        antwort = FileResponse(
            BytesIO(datei.inhalt), as_attachment=True, filename=datei.name, content_type="application/octet-stream"
        )
        antwort["X-Content-Type-Options"] = "nosniff"
        antwort["Cache-Control"] = "private, no-store"
        return antwort
