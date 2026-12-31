# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Authentication forms for Mandari.

Provides forms for:
- Login
- Password reset
- Password change
"""

from collections.abc import Callable
from typing import Any

from django import forms
from django.contrib.auth import authenticate, get_user_model
from django.contrib.auth.forms import (
    PasswordResetForm as DjangoPasswordResetForm,
)
from django.contrib.auth.forms import (
    SetPasswordForm as DjangoSetPasswordForm,
)
from django.contrib.auth.password_validation import validate_password
from django.core.exceptions import ValidationError
from django.template.loader import render_to_string

from apps.common import mail
from apps.common.email import render_email

from . import nutzungsbedingungen
from .nutzungsbedingungen import ZustimmungMixin

User = get_user_model()


def _candidate_user(email: str, cleaned_data: dict[str, Any]) -> Any:
    """Ungespeichertes Konto mit den Formularangaben – für den Ähnlichkeitsvergleich der Passwortprüfung."""
    return User(
        email=email or "",
        first_name=cleaned_data.get("first_name", ""),
        last_name=cleaned_data.get("last_name", ""),
    )


def anmeldehindernis(user: Any, weg: str = "mit Passwort") -> ValidationError | None:
    """
    Grund, aus dem sich das Konto hier nicht anmelden darf, obwohl die Prüfung selbst stimmt; ``None``: kein Hindernis.
    Gilt für jeden Weg der Anmeldung (Passwort, Passkey, Anmeldelink); ``weg`` steht im Hinweis.
    """
    if not user.is_active:
        return ValidationError(
            "Dieses Konto ist deaktiviert. Bitte kontaktiere den Administrator.",
            code="inactive",
        )

    # Konto eines Anmeldedienstes (Single Sign-on, Issue #95): keine eigene Anmeldung, solange der Dienst an ist –
    # sonst wirkte eine Sperre beim Identitätsdienst nicht.
    from . import anbindungen

    dienst = anbindungen.anmeldedienst(user)
    if dienst:
        return ValidationError(f"Dieses Konto meldet sich über „{dienst}“ an, nicht {weg}.", code="anmeldedienst")

    # Demo-Organisation (Issue #1406): Wer nur noch über eine abgelaufene Demo Zugang hätte, meldet sich nicht mehr an.
    from apps.tenants import demo

    abgelaufen = demo.abgelaufene_demo_fuer(user)
    if abgelaufen is not None:
        return ValidationError(demo.hinweis(abgelaufen), code="demo_abgelaufen")
    return None


class LoginForm(forms.Form):
    """Login form with email and password."""

    email = forms.EmailField(
        max_length=255,
        widget=forms.EmailInput(
            attrs={
                "class": "form-control",
                "placeholder": "deine@email.de",
                "autofocus": True,
                "autocomplete": "email",
            }
        ),
        label="E-Mail-Adresse",
    )
    password = forms.CharField(
        widget=forms.PasswordInput(
            attrs={
                "class": "form-control",
                "placeholder": "Dein Passwort",
                "autocomplete": "current-password",
            }
        ),
        label="Passwort",
    )
    remember_me = forms.BooleanField(
        required=False,
        widget=forms.CheckboxInput(attrs={"class": "form-check-input"}),
        label="Angemeldet bleiben",
    )

    def __init__(self, *args, request=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.request = request
        self.user_cache = None

    def clean(self):
        cleaned_data = super().clean()
        email = cleaned_data.get("email")
        password = cleaned_data.get("password")

        if email and password:
            # Authenticate using email as username
            self.user_cache = authenticate(
                self.request,
                username=email,
                password=password,
            )

            if self.user_cache is None:
                raise ValidationError(
                    "E-Mail-Adresse oder Passwort ist falsch.",
                    code="invalid_login",
                )

            # Erst nach dem richtigen Passwort, damit der Hinweis nichts über fremde Konten verrät
            hindernis = anmeldehindernis(self.user_cache)
            if hindernis is not None:
                raise hindernis

        return cleaned_data

    def get_user(self):
        """Return the authenticated user."""
        return self.user_cache


class PasswordResetForm(DjangoPasswordResetForm):
    """Custom password reset form with German labels."""

    email = forms.EmailField(
        max_length=255,
        widget=forms.EmailInput(
            attrs={
                "class": "form-control",
                "placeholder": "deine@email.de",
                "autofocus": True,
                "autocomplete": "email",
            }
        ),
        label="E-Mail-Adresse",
    )

    #: Setzt die Ansicht eine Liste, legt ``save`` die Suche nach dem Konto und den Versand dort ab, statt beides
    #: gleich auszuführen; die Ansicht erledigt es nach dem Senden der Antwort (``PasswordResetView``). ``None``: sofort.
    nach_der_antwort: list[Callable[[], None]] | None = None

    def save(self, *args: Any, **kwargs: Any) -> None:
        if self.nach_der_antwort is None:
            super().save(*args, **kwargs)
            return
        speichern = super().save
        self.nach_der_antwort.append(lambda: speichern(*args, **kwargs))

    def get_users(self, email: str) -> Any:
        """
        Wie Django (aktive Konten mit Passwort), dazu Konten ohne Passwort, für die ein Fachmodul es erlaubt: etwa
        Konten eines Anmeldedienstes, nachdem der Mandant ihn abgeschaltet hat (Issue #95). Gesucht wird über den
        Blind-Index der Adresse: Sie ist mit dem Personenschlüssel verschlüsselt (#1696), ``email__iexact`` in der
        Datenbank fände nichts.
        """
        from django.contrib.auth import get_user_model
        from django.contrib.auth.forms import _unicode_ci_compare

        from . import anbindungen

        for user in get_user_model()._default_manager.mit_email(email).filter(is_active=True):
            if not _unicode_ci_compare(email, user.email):
                continue
            if user.has_usable_password() or anbindungen.passwort_setzen_erlaubt(user):
                yield user

    def send_mail(
        self,
        subject_template_name: str,
        email_template_name: str,
        context: dict[str, Any],
        from_email: str | None,
        to_email: str,
        html_email_template_name: str | None = None,
    ) -> None:
        """Wie Django, aber die HTML-Fassung läuft durch das Basis-Layout und den Inliner.

        Die Textfassung kommt weiterhin aus ``email_template_name`` (gepflegtes ``.txt``). Versand über
        den Mail-Dienst auf dem Weg der Plattform (Mailart ``konto.passwort``).

        Scheitert der Versand, steht das wie bei Django nur im Protokoll: Diese Methode läuft nur für Adressen
        mit Konto, eine Fehlerseite verriete also, dass es das Konto gibt.
        """
        subject = "".join(render_to_string(subject_template_name, context).splitlines())
        if html_email_template_name:
            html_body, body = render_email(html_email_template_name, context, text_template_name=email_template_name)
        else:
            html_body, body = None, render_to_string(email_template_name, context)

        mail.send(
            kind="konto.passwort",
            subject=subject,
            body=body,
            html_body=html_body,
            from_email=from_email,
            to=[to_email],
            fail_silently=True,
        )


class SetPasswordForm(DjangoSetPasswordForm):
    """Custom set password form with German labels."""

    new_password1 = forms.CharField(
        widget=forms.PasswordInput(
            attrs={
                "class": "form-control",
                "placeholder": "Neues Passwort",
                "autocomplete": "new-password",
            }
        ),
        label="Neues Passwort",
        help_text="Mindestens 12 Zeichen.",
    )
    new_password2 = forms.CharField(
        widget=forms.PasswordInput(
            attrs={
                "class": "form-control",
                "placeholder": "Passwort bestätigen",
                "autocomplete": "new-password",
            }
        ),
        label="Passwort bestätigen",
    )

    def save(self, commit: bool = True) -> Any:
        """
        Nur das Passwort schreiben. Das Konto wurde beim Prüfen des Links gelesen; ein vollständiges Speichern
        schriebe eine inzwischen gesetzte Sperre oder entzogene Plattformrechte aus diesem Stand zurück.
        """
        user = super().save(commit=False)
        if commit:
            user.save(update_fields=["password"])
        return user


class RegistrationForm(ZustimmungMixin, forms.Form):
    """Registration form for invited users."""

    first_name = forms.CharField(
        max_length=150,
        widget=forms.TextInput(
            attrs={
                "class": "form-control",
                "placeholder": "Max",
                "autofocus": True,
                "autocomplete": "given-name",
            }
        ),
        label="Vorname",
    )
    last_name = forms.CharField(
        max_length=150,
        widget=forms.TextInput(
            attrs={
                "class": "form-control",
                "placeholder": "Mustermann",
                "autocomplete": "family-name",
            }
        ),
        label="Nachname",
    )
    password1 = forms.CharField(
        widget=forms.PasswordInput(
            attrs={
                "class": "form-control",
                "placeholder": "Mindestens 12 Zeichen",
                "autocomplete": "new-password",
            }
        ),
        label="Passwort",
        help_text="Mindestens 12 Zeichen.",
    )
    password2 = forms.CharField(
        widget=forms.PasswordInput(
            attrs={
                "class": "form-control",
                "placeholder": "Passwort wiederholen",
                "autocomplete": "new-password",
            }
        ),
        label="Passwort bestätigen",
    )

    def __init__(self, *args, email=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.email = email
        self.zustimmung_verlangen()

    def clean_password2(self):
        password1 = self.cleaned_data.get("password1")
        password2 = self.cleaned_data.get("password2")

        if password1 and password2 and password1 != password2:
            raise ValidationError("Die Passwörter stimmen nicht überein.")

        # Passwortrichtlinie wie überall (AUTH_PASSWORD_VALIDATORS)
        if password1:
            validate_password(password1, user=_candidate_user(self.email, self.cleaned_data))

        return password2

    def save(self):
        """Create the user account."""
        return User.objects.create_user(
            email=self.email,
            password=self.cleaned_data["password1"],
            first_name=self.cleaned_data["first_name"],
            last_name=self.cleaned_data["last_name"],
            **nutzungsbedingungen.angaben(),
        )


class SelfRegistrationForm(ZustimmungMixin, forms.Form):
    """Formular für Selbstregistrierung (ohne Einladung)."""

    email = forms.EmailField(
        widget=forms.EmailInput(
            attrs={
                "class": "form-control",
                "placeholder": "name@beispiel.de",
                "autocomplete": "email",
            }
        ),
        label="E-Mail-Adresse",
    )
    first_name = forms.CharField(
        max_length=150,
        widget=forms.TextInput(
            attrs={
                "class": "form-control",
                "placeholder": "Vorname",
                "autocomplete": "given-name",
            }
        ),
        label="Vorname",
    )
    last_name = forms.CharField(
        max_length=150,
        widget=forms.TextInput(
            attrs={
                "class": "form-control",
                "placeholder": "Nachname",
                "autocomplete": "family-name",
            }
        ),
        label="Nachname",
    )
    password1 = forms.CharField(
        widget=forms.PasswordInput(
            attrs={
                "class": "form-control",
                "placeholder": "Mindestens 12 Zeichen",
                "autocomplete": "new-password",
            }
        ),
        label="Passwort",
    )
    password2 = forms.CharField(
        widget=forms.PasswordInput(
            attrs={
                "class": "form-control",
                "placeholder": "Passwort wiederholen",
                "autocomplete": "new-password",
            }
        ),
        label="Passwort bestätigen",
    )

    def __init__(self, *args, org=None, user=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.org = org
        self.user = user

        # Eingeloggte User brauchen kein Passwort/Name
        if user and user.is_authenticated:
            self.fields["email"].initial = user.email
            self.fields["email"].widget.attrs["readonly"] = True
            self.fields["first_name"].initial = user.first_name
            self.fields["first_name"].widget.attrs["readonly"] = True
            self.fields["last_name"].initial = user.last_name
            self.fields["last_name"].widget.attrs["readonly"] = True
            del self.fields["password1"]
            del self.fields["password2"]
        else:
            # Ein vorhandenes Konto fragt NutzungsbedingungenMiddleware
            self.zustimmung_verlangen()

    def clean_email(self):
        email = self.cleaned_data["email"].lower().strip()
        if self.user and self.user.is_authenticated:
            return self.user.email
        return email

    def clean_password2(self):
        if self.user and self.user.is_authenticated:
            return None
        password1 = self.cleaned_data.get("password1")
        password2 = self.cleaned_data.get("password2")
        if password1 and password2 and password1 != password2:
            raise ValidationError("Die Passwörter stimmen nicht überein.")
        # Passwortrichtlinie wie überall (AUTH_PASSWORD_VALIDATORS)
        if password1:
            validate_password(password1, user=_candidate_user(self.cleaned_data.get("email", ""), self.cleaned_data))
        return password2
