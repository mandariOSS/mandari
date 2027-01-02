# SPDX-License-Identifier: AGPL-3.0-or-later
"""
URL configuration for accounts app (authentication).
"""

from django.urls import path

from .oidc.views import ConnectedApplicationsView
from .views import (
    DemoAbgelaufenView,
    LoggedOutView,
    LoginLinkConfirmView,
    LoginLinkRequestView,
    LoginLinkSentView,
    LoginTwoFactorView,
    LoginView,
    LogoutView,
    PasswordResetCompleteView,
    PasswordResetConfirmView,
    PasswordResetDoneView,
    PasswordResetView,
    RegisterView,
    SelfRegisterConfirmView,
    SelfRegisterView,
    TwoFactorEnrollView,
)
from .views_adresse import AdresseBestaetigenLinkView, AdresseBestaetigenView
from .views_bestaetigung import BestaetigenView
from .views_leerlauf import AktivView
from .views_neues_geraet import MailNeuesGeraetView, NichtIchView
from .views_nutzungsbedingungen import NutzungsbedingungenView
from .views_webauthn import (
    LoginOptionsView,
    LoginVerifyView,
    PasskeyLoginView,
    PasskeyOptionsView,
    RegistrationOptionsView,
    RegistrationVerifyView,
    SecurityKeysView,
)

app_name = "accounts"

urlpatterns = [
    # Login / Logout
    path("login/", LoginView.as_view(), name="login"),
    path("login/zwei-faktor/", LoginTwoFactorView.as_view(), name="login_2fa"),
    path("zwei-faktor/einrichten/", TwoFactorEnrollView.as_view(), name="two_factor_enroll"),
    # Sicherheitsschlüssel und Passkeys (WebAuthn)
    path("sicherheitsschluessel/", SecurityKeysView.as_view(), name="security_keys"),
    path(
        "sicherheitsschluessel/registrieren/optionen/",
        RegistrationOptionsView.as_view(),
        name="webauthn_register_options",
    ),
    path("sicherheitsschluessel/registrieren/", RegistrationVerifyView.as_view(), name="webauthn_register"),
    path("login/sicherheitsschluessel/optionen/", LoginOptionsView.as_view(), name="webauthn_login_options"),
    path("login/sicherheitsschluessel/", LoginVerifyView.as_view(), name="webauthn_login"),
    # Anmeldung ohne Passwort (Issue #1923): Passkey als erster Schritt, Anmeldelink per E-Mail
    path("login/passkey/optionen/", PasskeyOptionsView.as_view(), name="passkey_options"),
    path("login/passkey/", PasskeyLoginView.as_view(), name="passkey_login"),
    path("login/link/", LoginLinkRequestView.as_view(), name="login_link_request"),
    path("login/link/gesendet/", LoginLinkSentView.as_view(), name="login_link_sent"),
    path("login/link/<uidb64>/<bindung>/<token>/", LoginLinkConfirmView.as_view(), name="login_link_confirm"),
    # Erneute Bestätigung vor heiklen Schritten (Issue #1885)
    path("bestaetigen/", BestaetigenView.as_view(), name="bestaetigen"),
    # Leerlauf-Grenze für Verwaltungsrollen: Meldung der offenen Seite (Issue #1885)
    path("aktiv/", AktivView.as_view(), name="aktiv"),
    # Mail bei neuem Gerät: „Das war ich nicht“ und der Schalter dazu (Issue #1885)
    path("nicht-ich/<str:token>/", NichtIchView.as_view(), name="nicht_ich"),
    path("neues-geraet/", MailNeuesGeraetView.as_view(), name="mail_neues_geraet"),
    # E-Mail-Adresse nachträglich bestätigen (Issue #1923)
    path("nutzungsbedingungen/", NutzungsbedingungenView.as_view(), name="terms"),
    path("adresse-bestaetigen/", AdresseBestaetigenView.as_view(), name="adresse_bestaetigen"),
    path("adresse-bestaetigen/<str:token>/", AdresseBestaetigenLinkView.as_view(), name="adresse_bestaetigen_link"),
    # OpenID-Connect-Anbieter (Issue #1206): Anwendungen, die im eigenen Namen handeln, mit Widerruf
    path("verbundene-anwendungen/", ConnectedApplicationsView.as_view(), name="connected_applications"),
    path("logout/", LogoutView.as_view(), name="logout"),
    path("logged-out/", LoggedOutView.as_view(), name="logged_out"),
    # Demo-Organisation abgelaufen (Issue #1406)
    path("demo-abgelaufen/", DemoAbgelaufenView.as_view(), name="demo_abgelaufen"),
    # Registration (for invited users)
    path("register/", RegisterView.as_view(), name="register"),
    # Self-registration (for organizations with open registration)
    path("register/<slug:org_slug>/", SelfRegisterView.as_view(), name="self_register"),
    path(
        "register/<slug:org_slug>/bestaetigen/<str:token>/",
        SelfRegisterConfirmView.as_view(),
        name="self_register_confirm",
    ),
    # Password Reset
    path("password-reset/", PasswordResetView.as_view(), name="password_reset"),
    path("password-reset/done/", PasswordResetDoneView.as_view(), name="password_reset_done"),
    path(
        "password-reset/<uidb64>/<token>/",
        PasswordResetConfirmView.as_view(),
        name="password_reset_confirm",
    ),
    path(
        "password-reset/complete/",
        PasswordResetCompleteView.as_view(),
        name="password_reset_complete",
    ),
]
