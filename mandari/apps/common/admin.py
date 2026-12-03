# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Admin configuration for common app.

Includes SiteSettings admin for global configuration.
"""

import logging

from django import forms
from django.contrib import admin, messages
from django.db import transaction
from django.http import HttpRequest
from unfold.admin import ModelAdmin
from unfold.decorators import action

from .admin_mixins import SingletonAdminMixin, confirm_before_change
from .ki_anbieter import (
    ANBIETER_VORLAGEN,
    ANTHROPIC,
    ANTHROPIC_HOST,
    EIGENER,
    FREMDER_HOST,
    claude_host_freigegeben,
    erlaubte_hosts,
    fremder_host_fuer_vorlage,
    pruefe_basis_url,
    pruefe_ki_einstellungen,
    vorlage_nutzbar,
    wirksamer_host,
)
from .models import AISettings, ProblemReport, SiteSettings


class SiteSettingsAdminForm(forms.ModelForm):
    """
    Systemeinstellungen mit Geheimnissen, die nur geschrieben werden.

    Das SMTP-Passwort ist ein reines Formularfeld: Es wird nie ins HTML ausgegeben, ein
    eingetragener Wert verschlüsselt gespeichert (Hauptschlüssel), und ein leer gelassenes Feld
    behält den gespeicherten Wert. Steht noch ein Klartextwert in der früheren Spalte, wird er beim
    Speichern verschlüsselt übernommen. KI-Zugänge stehen in den KI-Einstellungen (Issue #950).
    """

    #: Formularfeld → Setter am Modell
    SECRET_FIELDS = {
        "email_host_password": "set_email_host_password",
    }

    email_host_password = forms.CharField(
        widget=forms.PasswordInput(render_value=False, attrs={"autocomplete": "new-password"}),
        required=False,
        label="SMTP Passwort",
        help_text="Wird verschlüsselt gespeichert. Leer lassen, um ein vorhandenes Passwort beizubehalten.",
    )

    class Meta:
        model = SiteSettings
        fields = "__all__"

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if self.instance and self.instance.pk and self.instance.has_email_host_password:
            self.fields["email_host_password"].help_text = "Passwort ist gesetzt. Leer lassen, um es beizubehalten."

    def _secret_to_store(self, field: str) -> str:
        """Neu eingetragener Wert, sonst ein Klartextwert einer älteren Version (Rückfall), sonst leer."""
        return self.cleaned_data.get(field) or getattr(self.instance, f"{field}_legacy", "") or ""

    def clean(self):
        cleaned_data = super().clean()
        if any(self._secret_to_store(field) for field in self.SECRET_FIELDS):
            from apps.common.encryption import get_master_key

            try:
                get_master_key()
            except ValueError:
                raise forms.ValidationError(
                    "Geheimnisse können nicht verschlüsselt werden: ENCRYPTION_MASTER_KEY fehlt oder ist ungültig."
                ) from None
        return cleaned_data

    def save(self, commit=True):
        obj = super().save(commit=False)
        for field, setter in self.SECRET_FIELDS.items():
            value = self._secret_to_store(field)
            if value:
                getattr(obj, setter)(value)
        if commit:
            obj.save()
        return obj


@admin.register(SiteSettings)
class SiteSettingsAdmin(SingletonAdminMixin, ModelAdmin):
    """
    Admin for global site settings.

    Provides a single-page configuration interface.
    """

    form = SiteSettingsAdminForm

    fieldsets = (
        (
            "E-Mail / SMTP Einstellungen",
            {
                "fields": (
                    "email_host",
                    ("email_port", "email_use_tls", "email_use_ssl"),
                    "email_host_user",
                    "email_host_password",
                    "email_timeout",
                    ("default_from_email", "default_from_name"),
                ),
                "description": (
                    "Konfiguration des SMTP-Servers für den E-Mail-Versand. "
                    "Wenn leer, werden die Umgebungsvariablen verwendet."
                ),
            },
        ),
        (
            "Wartungsmodus",
            {
                "fields": (
                    "maintenance_mode",
                    "maintenance_message",
                ),
                "description": (
                    "Im Wartungsmodus antworten Bürgerportal, Work, Session und die APIs mit 503 und "
                    "der Wartungsnachricht. Erreichbar bleiben die Administration samt Anmeldung, "
                    "Gesundheitsprüfungen und Metriken; angemeldete Konten mit Mitarbeiterstatus sehen "
                    "die Anwendung weiter. Die Umstellung wirkt sofort nach dem Speichern."
                ),
                "classes": ("collapse",),
            },
        ),
    )

    actions_detail = ["test_email"]

    def get_urls(self):
        from django.urls import path

        from .admin_integrationen import integrationen_view

        # Seite „Integrationen“ (Issue #964): die Prüfungen von manage.py doctor im Admin, nur für Superuser
        eigene = [
            path(
                "integrationen/",
                self.admin_site.admin_view(lambda request: integrationen_view(self, request)),
                name="common_integrationen",
            ),
        ]
        return eigene + super().get_urls()

    @action(description="Test-E-Mail senden", permissions=["change"])
    def test_email(self, request, object_id):
        """Send a test email to verify SMTP settings."""
        from django.urls import reverse

        from apps.common import mail

        # Der Aufruf (GET) zeigt nur die Bestätigung; gesendet wird erst mit dem abgeschickten Formular (POST)
        bestaetigung = confirm_before_change(
            self,
            request,
            title="Test-E-Mail senden",
            text=f"Eine Test-E-Mail an {request.user.email} senden?",
            back_url=reverse("admin:common_sitesettings_changelist"),
        )
        if bestaetigung is not None:
            return bestaetigung

        config = SiteSettings.get_email_config()

        try:
            # Sofort über den Weg der Plattform: Das Ergebnis zeigt der Admin an
            mail.send(
                kind="betrieb.testmail",
                sofort=True,
                subject="Mandari Test-E-Mail",
                body=(
                    "Dies ist eine Test-E-Mail von Mandari.\n\n"
                    f"SMTP-Server: {config['EMAIL_HOST']}:{config['EMAIL_PORT']}\n"
                    f"TLS: {config['EMAIL_USE_TLS']}, SSL: {config['EMAIL_USE_SSL']}\n\n"
                    "Wenn Sie diese E-Mail erhalten, funktioniert die Konfiguration."
                ),
                to=[request.user.email],
            )

            messages.success(request, f"Test-E-Mail wurde erfolgreich an {request.user.email} gesendet.")
        except Exception:
            # Details (Server-Antwort, Ausnahme) nur ins Protokoll
            logging.getLogger(__name__).exception("Test-E-Mail über die Systemeinstellungen fehlgeschlagen")
            messages.error(
                request,
                "Die Test-E-Mail konnte nicht gesendet werden. Bitte die SMTP-Einstellungen prüfen; "
                "Einzelheiten stehen im Anwendungsprotokoll.",
            )

        from django.http import HttpResponseRedirect

        # Zurück zu den Einstellungen (der Referer wäre jetzt die Bestätigungsseite)
        return HttpResponseRedirect(reverse("admin:common_sitesettings_changelist"))

    def changeform_view(self, request, object_id=None, form_url="", extra_context=None):
        # Always edit the singleton instance
        if object_id is None:
            settings, _ = SiteSettings.objects.get_or_create(pk=1)
            from django.shortcuts import redirect

            return redirect(f"/admin/common/sitesettings/{settings.pk}/change/")
        return super().changeform_view(request, object_id, form_url, extra_context)


def anbieter_auswahl_mit_freigabe(choices: list[tuple[str, str]]) -> list[tuple[str, str]]:
    """Auswahl der Anbieter; Vorlagen, deren Host nicht in KI_ERLAUBTE_HOSTS steht, sind gekennzeichnet."""
    return [
        (key, label if key not in ANBIETER_VORLAGEN or vorlage_nutzbar(key) else f"{label} (nicht freigegeben)")
        for key, label in choices
    ]


def pruefe_ki_endpunkt(
    form: forms.ModelForm, *, anbieter_feld: str, url_feld: str, anzeigename_feld: str, ort_feld: str
) -> None:
    """
    Gemeinsame Prüfung der Admin-Formulare (KI-Einstellungen, Organisation): Basis-URL bzw. URL der Vorlage
    muss einen Host aus KI_ERLAUBTE_HOSTS haben; beim eigenen Endpunkt sind URL, Anzeigename und
    Verarbeitungsort Pflicht. Bei einer Vorlage darf eine eingetragene URL nur im Pfad abweichen, nicht im Host
    (sonst nennte die Einwilligung den falschen Anbieter). Eine eingetragene URL wird normalisiert gespeichert.
    """
    data = form.cleaned_data
    anbieter = data.get(anbieter_feld) or ""
    if anbieter not in ANBIETER_VORLAGEN:
        return
    url = (data.get(url_feld) or "").strip()
    if fremder_host_fuer_vorlage(anbieter, url):
        form.add_error(url_feld, f"Die Basis-URL gehört nicht zur Vorlage. {FREMDER_HOST}")
        return
    if anbieter == EIGENER:
        for feld, text in (
            (url_feld, "Beim eigenen Endpunkt ist die Basis-URL Pflicht."),
            (anzeigename_feld, "Beim eigenen Endpunkt ist der Anzeigename Pflicht."),
            (ort_feld, "Beim eigenen Endpunkt ist der Verarbeitungsort Pflicht."),
        ):
            if not (data.get(feld) or "").strip():
                form.add_error(feld, text)
        if not url:
            return
    vorlage = ANBIETER_VORLAGEN[anbieter]
    try:
        geprueft = pruefe_basis_url(url or vorlage.basis_url)
    except forms.ValidationError as fehler:
        form.add_error(url_feld if url else anbieter_feld, fehler)
        return
    if url:
        data[url_feld] = geprueft


def pruefe_ki_schluessel(
    form: forms.ModelForm,
    *,
    anbieter_feld: str,
    url_feld: str,
    schluessel_feld: str,
    loeschen_feld: str,
    gespeichert: bool,
    ohne_anbieter: str,
) -> None:
    """
    Gemeinsame Prüfung des Schlüssels in den Admin-Formularen (KI-Einstellungen, Organisation).

    - Ein Schlüssel gehört zu genau einem Anbieter: Ist einer gespeichert und ändert sich der Host, an den die
      Aufrufe gingen (oder war bisher keine Vorlage gewählt, etwa nach Migration common/0011 bzw.
      tenants/0027), muss der Schlüssel des neuen Anbieters eingetragen werden. Sonst ginge der bisherige
      Schlüssel an den neuen Anbieter.
    - Ein Schlüssel ohne Anbieter bliebe wirkungslos (und schaltet bei Organisationen die KI ab): Anbieter
      wählen oder den Schlüssel löschen.
    """
    data = form.cleaned_data
    neu = bool((data.get(schluessel_feld) or "").strip())
    loeschen = bool(data.get(loeschen_feld))
    if neu and loeschen:
        form.add_error(loeschen_feld, "Entweder einen neuen Key eintragen oder den gespeicherten löschen.")
        return
    # Der gespeicherte Schlüssel bliebe in Gebrauch
    behalten = gespeichert and not loeschen and not neu
    anbieter = data.get(anbieter_feld) or ""
    if anbieter not in ANBIETER_VORLAGEN:
        if neu or behalten:
            form.add_error(anbieter_feld, ohne_anbieter)
        return
    if not behalten:
        return
    bisher = wirksamer_host(form.initial.get(anbieter_feld) or "", form.initial.get(url_feld) or "")
    jetzt = wirksamer_host(anbieter, data.get(url_feld) or "")
    if bisher is None or bisher != jetzt:
        form.add_error(schluessel_feld, "Bei einem Anbieterwechsel bitte den Schlüssel des neuen Anbieters eintragen.")


class AISettingsAdminForm(forms.ModelForm):
    """KI-Einstellungen mit Schlüssel, der nur geschrieben wird, und Prüfung gegen die Positivliste."""

    api_key = forms.CharField(
        widget=forms.PasswordInput(render_value=False, attrs={"autocomplete": "new-password"}),
        required=False,
        label="API Key",
        help_text="Wird verschlüsselt gespeichert (AES-256-GCM, Master-Key).",
    )
    api_key_loeschen = forms.BooleanField(
        required=False,
        label="API Key löschen",
        help_text="Entfernt den gespeicherten Key; die KI bleibt dann aus, bis ein neuer eingetragen ist.",
    )
    summary_api_key = forms.CharField(
        widget=forms.PasswordInput(render_value=False, attrs={"autocomplete": "new-password"}),
        required=False,
        label="Claude-API-Key",
        help_text="Nur für die Zusammenfassungen. Wird verschlüsselt gespeichert (AES-256-GCM, Master-Key).",
    )
    summary_api_key_loeschen = forms.BooleanField(
        required=False,
        label="Claude-API-Key löschen",
        help_text="Entfernt den gespeicherten Key; mit gewählter Claude API sind die Zusammenfassungen dann aus.",
    )

    class Meta:
        model = AISettings
        fields = "__all__"

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        if self.instance and self.instance.pk and self.instance.api_key_encrypted:
            self.fields[
                "api_key"
            ].help_text = "Ein Key ist gesetzt. Für Rotation neuen Key eintragen, sonst leer lassen."
        if self.instance and self.instance.pk and self.instance.summary_api_key_encrypted:
            self.fields[
                "summary_api_key"
            ].help_text = "Ein Claude-API-Key ist gesetzt. Für Rotation neuen Key eintragen, sonst leer lassen."
        self.fields["provider"].choices = anbieter_auswahl_mit_freigabe(list(self.fields["provider"].choices))

    def clean(self):
        cleaned_data = super().clean()
        pruefe_ki_endpunkt(
            self,
            anbieter_feld="provider",
            url_feld="base_url",
            anzeigename_feld="anzeigename",
            ort_feld="verarbeitungsort",
        )
        pruefe_ki_schluessel(
            self,
            anbieter_feld="provider",
            url_feld="base_url",
            schluessel_feld="api_key",
            loeschen_feld="api_key_loeschen",
            gespeichert=bool(self.instance.pk and self.instance.api_key_encrypted),
            ohne_anbieter="Anbieter wählen oder den API Key löschen.",
        )
        self._pruefe_zusammenfassungen()
        return cleaned_data

    def _pruefe_zusammenfassungen(self) -> None:
        """
        Claude API für die Zusammenfassungen: Host freigegeben, Schlüssel vorhanden (neu oder gespeichert).

        Wie beim Anbieter oben gibt die Auswahl keinen Host frei; ohne Eintrag in KI_ERLAUBTE_HOSTS wird nicht
        gespeichert. Ein Schlüssel ohne gewählte Claude API darf stehen bleiben (Umschalten ohne Neueingabe).
        """
        data = self.cleaned_data
        neu = bool((data.get("summary_api_key") or "").strip())
        loeschen = bool(data.get("summary_api_key_loeschen"))
        if neu and loeschen:
            self.add_error(
                "summary_api_key_loeschen", "Entweder einen neuen Key eintragen oder den gespeicherten löschen."
            )
            return
        if (data.get("summary_provider") or "") != ANTHROPIC:
            return
        if not claude_host_freigegeben():
            self.add_error(
                "summary_provider",
                f"Host {ANTHROPIC_HOST} steht nicht in KI_ERLAUBTE_HOSTS; erst nach Freigabe des Hosts wählbar.",
            )
        gespeichert = bool(self.instance.pk and self.instance.summary_api_key_encrypted)
        if not neu and (loeschen or not gespeichert):
            self.add_error("summary_api_key", "Für die Claude API einen API-Key eintragen.")
        if not (data.get("summary_model") or "").strip():
            self.add_error("summary_model", "Modell eintragen, etwa claude-haiku-5-5.")

    def save(self, commit=True):
        obj = super().save(commit=False)
        api_key = self.cleaned_data.get("api_key", "").strip()
        if api_key:
            obj.set_api_key(api_key)
        elif self.cleaned_data.get("api_key_loeschen"):
            obj.set_api_key("")
        summary_api_key = (self.cleaned_data.get("summary_api_key") or "").strip()
        if summary_api_key:
            obj.set_summary_api_key(summary_api_key)
        elif self.cleaned_data.get("summary_api_key_loeschen"):
            obj.set_summary_api_key("")
        if commit:
            obj.save()
        return obj


@admin.register(AISettings)
class AISettingsAdmin(SingletonAdminMixin, ModelAdmin):
    """
    Eine KI-Konfiguration für Work und Bürgerportal (Issue #950).

    Anbieter (Vorlage oder eigener Endpunkt), Schlüssel, Modelle, Schalter je Bereich und Grenzen. Wirksam ist
    eine Adresse nur, wenn ihr Host in der Positivliste KI_ERLAUBTE_HOSTS steht. „Speichern und Verbindung prüfen“
    speichert wie „Speichern“ (gleiche Prüfungen) und stellt danach je Modell einen Testaufruf (Issue #1046).
    """

    form = AISettingsAdminForm
    # Knopf neben „Speichern“: POST mit CSRF-Schutz, nur mit Änderungsrecht, erst nach gültigem Speichern
    actions_submit_line = ["speichern_und_pruefen"]

    fieldsets = (
        (
            "Anbieter",
            {
                "fields": ("provider", "base_url", "anzeigename", "verarbeitungsort", "api_key", "api_key_loeschen"),
                "description": (
                    "OpenAI-kompatibler Anbieter; der Verarbeitungsort erscheint in Hinweisen und in der "
                    "Einwilligung. Ohne Anbieter bleibt die KI aus. Freigegeben sind nur Hosts aus der "
                    "Umgebungsvariable KI_ERLAUBTE_HOSTS (derzeit: {hosts}); jede Adresse wird bei jedem Aufruf "
                    "erneut geprüft. Auf der Kommandozeile: manage.py ki_anbieter."
                ),
            },
        ),
        (
            "Work",
            {
                "fields": ("enabled", "model_name", "work_eigene_quellen"),
                "description": (
                    "Schreibhilfe und Co-Editor im Dokumenten-Editor. Organisationen mit eigenem Schlüssel "
                    "(Organization → KI) nutzen ihre eigene Konfiguration."
                ),
            },
        ),
        (
            "Bürgerportal",
            {
                "fields": ("insight_enabled", "insight_model", "fallback_model"),
                "description": "Zusammenfassungen, KI-Assistent und KI-Verortung im Bürgerportal.",
            },
        ),
        (
            "Zusammenfassungen",
            {
                "fields": (
                    "summary_provider",
                    "summary_model",
                    "summary_api_key",
                    "summary_api_key_loeschen",
                    "summary_batch_enabled",
                    "summary_batch_days",
                    "summary_monthly_budget_usd",
                ),
                "description": (
                    "Nur die Zusammenfassungen öffentlicher Dokumente können einen eigenen Anbieter nutzen: die "
                    "Claude API von Anthropic. Verarbeitet wird dann auch außerhalb der EU (USA); unter jeder "
                    "Zusammenfassung steht, mit welchem Anbieter und Modell sie entstand. KI-Assistent und "
                    "KI-Verortung bleiben beim Anbieter oben. Batches und Verbrauch: Insight AI → "
                    "Zusammenfassungs-Batches, KI-Verbrauch."
                ),
            },
        ),
        (
            "Work: Modellstufen",
            {
                "fields": (
                    ("modell_hoch", "preis_hoch_eingabe", "preis_hoch_ausgabe"),
                    ("modell_mittel", "preis_mittel_eingabe", "preis_mittel_ausgabe"),
                    ("modell_niedrig", "preis_niedrig_eingabe", "preis_niedrig_ausgabe"),
                ),
                "description": (
                    "Jede Aufgabe in Work läuft nach ihrem Aufwand auf einer Stufe (Issue #1641). Leeres Modell: "
                    "das Modell für Work. Der Preis der Stufe (EUR je Million Token, Einkauf netto) bestimmt, wie "
                    "viele Credits ein Aufruf kostet; Organisationen sehen nur Credits."
                ),
            },
        ),
        (
            "Work: KI-Credits",
            {
                "fields": ("ki_credits_monat", "ki_credit_wert"),
                "description": (
                    "Freie Credits je Organisation und Kalendermonat (pro Organisation überschreibbar über "
                    "Organization → „KI-Credits pro Monat“); darüber hinaus wirkt gekauftes Guthaben (Work → "
                    "KI-Guthaben, Aufladung aus dem Kundenportal über die Provisioning-API). Organisationen mit "
                    "eigenem Schlüssel verbrauchen keine Credits."
                ),
            },
        ),
        (
            "Limits",
            {
                "fields": ("max_output_tokens", "insight_max_output_tokens"),
            },
        ),
    )

    @action(description="Speichern und Verbindung prüfen", permissions=["change"])
    def speichern_und_pruefen(self, request: HttpRequest, obj: AISettings) -> None:
        """
        Testaufruf je Modell an den gerade gespeicherten Endpunkt (wie ``manage.py ki_anbieter pruefen``).

        Unfold ruft die Aktion beim Speichern auf, noch in der Transaktion des Admins. Geprüft wird erst nach dem
        Commit: Die Testaufrufe (je bis zu 15 s) halten weder die Zeilensperre noch eine Datenbankverbindung, und ein
        Fehler dabei kann das Gespeicherte nicht zurückrollen. Die Meldungen nennen nur Host, Modell und Art des
        Ergebnisses, nie Schlüssel oder Inhalte.
        """
        transaction.on_commit(lambda: self._melde_verbindungspruefung(request, obj), robust=True)

    @staticmethod
    def _melde_verbindungspruefung(request: HttpRequest, obj: AISettings) -> None:
        try:
            ergebnisse = pruefe_ki_einstellungen(obj)
        except Exception as fehler:  # noqa: BLE001 – nur der Typ, der Text könnte Adresse oder Zeichen nennen
            logging.getLogger(__name__).warning("KI-Verbindungsprüfung abgebrochen: %s", type(fehler).__name__)
            messages.error(request, f"Verbindungsprüfung abgebrochen ({type(fehler).__name__}).")
            return
        for ergebnis in ergebnisse:
            (messages.success if ergebnis.ok else messages.error)(request, f"Verbindungsprüfung – {ergebnis.text}")

    def changeform_view(self, request, object_id=None, form_url="", extra_context=None):
        # Always edit the singleton instance
        if object_id is None:
            instance, _ = AISettings.objects.get_or_create(pk=1)
            from django.shortcuts import redirect

            return redirect(f"/admin/common/aisettings/{instance.pk}/change/")
        return super().changeform_view(request, object_id, form_url, extra_context)

    def get_fieldsets(self, request, obj=None):
        # Die freigegebenen Hosts stehen in der Beschreibung (Umgebung, nicht im Admin änderbar). Ohne Eintrag ist
        # jeder Host gesperrt; die Beschreibung sagt das, statt eine leere Klammer zu zeigen.
        hosts = ", ".join(erlaubte_hosts()) or "keine, jeder KI-Aufruf ist gesperrt"
        return [
            (name, {**optionen, "description": optionen.get("description", "").replace("{hosts}", hosts)})
            for name, optionen in super().get_fieldsets(request, obj)
        ]


@admin.register(ProblemReport)
class ProblemReportAdmin(ModelAdmin):
    """Fehlermeldungen als Tickets im Admin-Dashboard (Issue-Formular „Problem melden")."""

    list_display = ("reference", "status", "short_message", "error_id", "reporter", "created_at")
    list_filter = ("status", "created_at")
    search_fields = ("reference", "error_id", "message", "email", "url")
    readonly_fields = (
        "reference",
        "error_id",
        "url",
        "message",
        "browser_info",
        "user",
        "email",
        "ip_address",
        "created_at",
        "notified_at",
    )
    fieldsets = (
        ("Meldung", {"fields": ("reference", "status", "error_id", "url", "message", "browser_info")}),
        ("Kontakt", {"fields": ("user", "email", "ip_address", "created_at")}),
        ("Bearbeitung", {"fields": ("admin_note", "resolved_at", "notified_at")}),
    )
    actions = ("mark_resolved_and_notify",)

    @admin.display(description="Beschreibung")
    def short_message(self, obj):
        return obj.message[:80]

    @admin.display(description="Meldende Person")
    def reporter(self, obj):
        return obj.reporter_email or "anonym"

    @admin.action(description="Als gelöst markieren und Rückmeldung senden", permissions=["change"])
    def mark_resolved_and_notify(self, request, queryset):
        from django.utils import timezone

        from apps.common import mail

        notified = 0
        for report in queryset:
            report.status = "resolved"
            report.resolved_at = timezone.now()
            recipient = report.reporter_email
            if recipient:
                body = (
                    f"Guten Tag,\n\n"
                    f"vielen Dank für deine Fehlermeldung {report.reference}"
                    f"{f' (Fehler-ID {report.error_id})' if report.error_id else ''}.\n"
                    f"Das Problem wurde behoben.\n\n"
                    + (f"Anmerkung unseres Teams: {report.admin_note}\n\n" if report.admin_note else "")
                    + "Mit freundlichen Grüßen\nDein mandari-Team"
                )
                if mail.send(
                    kind="plattform.fehlermeldung",
                    subject=f"Rückmeldung zu deiner Fehlermeldung {report.reference}",
                    body=body,
                    to=[recipient],
                    fail_silently=True,
                ):
                    report.notified_at = timezone.now()
                    notified += 1
            report.save()
        self.message_user(
            request,
            f"{queryset.count()} Meldung(en) als gelöst markiert, {notified} Rückmeldung(en) versandt.",
        )
