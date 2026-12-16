# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Eigene Modelle für die austauschbaren Modelle von django-oauth-toolkit (Issue #1206).

Die Bibliothek erlaubt, Anwendung, Tokens und Codes durch eigene Modelle zu ersetzen
(``OAUTH2_PROVIDER_*_MODEL``). Das geht nur, solange es keine Daten gibt; deshalb legt die Plattform alle
sechs Modelle von Anfang an selbst fest, auch die Gerätefreigabe (RFC 8628), die mandari noch nicht anbietet.
Die Tabellen der Bibliothek (``oauth2_provider_*``) entstehen dadurch nicht.

Was mandari ergänzt:

- :class:`OAuthApplication` trägt die erlaubten Scopes je Client (``allowed_scopes``) und einen Schalter
  ``is_active``. Erlaubt sind nur der Code-Ablauf (im Namen einer Person, PKCE S256) und Client Credentials
  (Dienste), Redirect-URIs nur mit https (http nur für localhost bei ``DEBUG``; öffentliche Clients nativer
  Apps auch mit eigenem Schema nach RFC 8252, z. B. ``de.mandari.app:/oauth/callback``), Signatur nur RS256, das
  Client-Secret immer gehasht, bei vertraulichen Anwendungen nie leer (#1215).
- Access- und Refresh-Token stehen nicht im Klartext in der Datenbank: Mit
  ``COMPLIANT_BCP_RFC9700_TOKEN_STORAGE`` bleibt ``token`` leer, nachgeschlagen wird über die SHA-256-Prüfsumme
  ``token_checksum`` (``apps/common/tokens.py``, Verzeichnis der Token-Felder).
- Code und Refresh-Token tragen den Zeitpunkt der Anmeldung in der Sitzung, aus der sie stammen (``auth_time``).
  Daraus entsteht ``auth_time`` im ID-Token, auch nach einem Refresh; ``User.last_login`` gilt dafür nicht, weil
  jede Anmeldung auf irgendeinem Gerät ihn neu setzt.
- Profil Nichtöffentliches (#565): Ein Dienst kann an genau einen Bereich gebunden sein (``binding``, eine fachfreie
  Kennung, die die Fachschicht auswertet, :mod:`.bindings`), und eine vertrauliche Anwendung kann sich statt mit
  Client-Secret mit ``private_key_jwt`` (RFC 7523) ausweisen; ihre öffentlichen Schlüssel stehen in ``jwks``. Gebundene
  Dienste weisen sich nur so aus. Angenommene Client-Assertions sperren ihre Kennung ``jti`` bis zum Ablauf
  (:class:`OAuthClientAssertion`).
- Eigene Oberflächen und Dienste (#1591): Eine Kommune (Session) oder Fraktion (Work) registriert Anwendungen selbst;
  ``owner`` nennt den Bereich als fachfreie Kennung wie ``binding``. Solche Anwendungen handeln nur im Namen von
  Personen (Code-Ablauf), immer mit Zustimmungsseite, und erhalten nur die Scopes, die die Fachschicht für ihre Art
  angemeldet hat (``bindings.Kind.scopes``). Jede Anwendung hat Grenzen: Anfragen je Minute über alle ihre Tokens
  (``rate_limit_per_minute``) und Einträge je Seite in Listen (``max_page_size``).

Die Modelle werden in ``apps/accounts/models.py`` eingebunden und gehören damit zur App ``accounts``.
"""

from __future__ import annotations

import re
from typing import Any
from urllib.parse import urlsplit

from django.conf import settings
from django.contrib.auth.hashers import check_password, identify_hasher
from django.core.exceptions import ValidationError
from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import models
from oauth2_provider.generators import generate_client_secret
from oauth2_provider.models import (
    AbstractAccessToken,
    AbstractApplication,
    AbstractDeviceGrant,
    AbstractGrant,
    AbstractIDToken,
    AbstractRefreshToken,
    ApplicationManager,
)

from . import bindings, catalog

#: Abläufe, die eine Anwendung haben darf
ALLOWED_GRANT_TYPES = (AbstractApplication.GRANT_AUTHORIZATION_CODE, AbstractApplication.GRANT_CLIENT_CREDENTIALS)
#: Hosts, für die bei ``DEBUG`` auch http-Redirects gelten (Entwicklung auf dem eigenen Rechner)
LOOPBACK_HOSTS = ("localhost", "127.0.0.1", "::1")
#: Eigenes Schema einer nativen App (RFC 8252, Abschnitt 7.1): umgekehrter Domainname, also mit Punkt, z. B.
#: ``de.mandari.app``. Schemas ohne Punkt (``app``, ``myapp``) kann jede andere App auf dem Gerät auch beanspruchen.
PRIVATE_USE_SCHEME = re.compile(r"[a-z][a-z0-9+-]*(\.[a-z0-9+-]+)+")
#: Schemas, die nie als eigenes Schema einer App gelten
RESERVED_SCHEMES = frozenset({"http", "https", "javascript", "data", "file", "blob", "about", "mailto", "intent"})
#: Mindestlänge eines neu eingetragenen Client-Secrets (erzeugt werden 128 Zeichen)
MIN_SECRET_LENGTH = 32
#: Grenzen je Anwendung (#1591): Anfragen je Minute über alle Tokens, Einträge je Seite in Listen der Schnittstelle
DEFAULT_RATE_LIMIT = 600
MAX_RATE_LIMIT = 100_000
DEFAULT_PAGE_SIZE = 100
MAX_PAGE_SIZE = 1000


def client_secret_problem(secret: str) -> str:
    """
    Grund, aus dem ein Client-Secret einer vertraulichen Anwendung nicht taugt, sonst ``""``.

    Ein leeres Secret wird gehasht gespeichert und gilt danach für jede Anfrage ohne Secret: Die Bibliothek prüft
    eine fehlende Angabe als leeren Text gegen den Hash. Eine vertrauliche Anwendung wäre damit ohne Secret nutzbar.
    """
    if not secret:
        return "Vertrauliche Anwendungen brauchen ein Client-Secret."
    try:
        identify_hasher(secret)
    except ValueError:
        # Klartext, also ein neu eingetragenes Secret
        if len(secret) < MIN_SECRET_LENGTH:
            return f"Das Client-Secret braucht mindestens {MIN_SECRET_LENGTH} Zeichen."
        return ""
    if check_password("", secret):
        return "Das gespeicherte Client-Secret ist leer. Bitte ein neues eintragen."
    return ""


def is_private_use_scheme(scheme: str) -> bool:
    """Ist das ein eigenes Schema einer nativen App nach RFC 8252 (umgekehrter Domainname, kleingeschrieben)?"""
    return scheme not in RESERVED_SCHEMES and PRIVATE_USE_SCHEME.fullmatch(scheme) is not None


def redirect_uri_problem(uri: str, *, debug: bool, public: bool = False) -> str:
    """
    Grund, aus dem eine Redirect-URI nicht taugt, sonst ``""``. Verglichen wird später immer exakt.

    Öffentliche Clients (native Apps ohne Secret, PKCE ist Pflicht) dürfen nach RFC 8252, Abschnitt 7.1, auf ein
    eigenes Schema zurückleiten: ``de.mandari.app:/oauth/callback``, mit genau einem Schrägstrich und ohne Host.
    Vertraulichen Anwendungen bleibt das verwehrt; sie laufen auf einem Server und haben eine https-Adresse.
    """
    try:
        parts = urlsplit(uri)
    except ValueError:
        return f"{uri}: keine gültige Adresse."
    if parts.fragment:
        return f"{uri}: Redirect-URIs dürfen kein Fragment (#…) enthalten."
    if parts.scheme == "https" and parts.hostname:
        return ""
    if parts.scheme == "http" and debug and parts.hostname in LOOPBACK_HOSTS:
        return ""
    if parts.scheme == "http":
        return f"{uri}: http ist nur bei DEBUG und nur für localhost erlaubt, sonst https."
    if public and is_private_use_scheme(parts.scheme):
        if parts.netloc or not parts.path.startswith("/") or parts.path.startswith("//"):
            return (
                f"{uri}: Eigene Schemas nativer Apps ohne Host und mit einem Schrägstrich, "
                "z. B. de.mandari.app:/oauth/callback."
            )
        return ""
    if public:
        return (
            f"{uri}: Nur https-Adressen oder ein eigenes Schema einer nativen App mit umgekehrtem Domainnamen "
            "(z. B. de.mandari.app:/oauth/callback) sind erlaubt."
        )
    return f"{uri}: Nur https-Adressen sind erlaubt."


class OAuthApplication(AbstractApplication):  # type: ignore[misc]  # Bibliothek ohne Typen
    """
    Eine Anwendung (Client), die sich bei mandari Tokens holt.

    Angelegt wird sie im Admin oder mit ``manage.py oidc_anwendung``, eine dynamische Registrierung gibt es nicht.
    Vertrauenswürdige eigene Anwendungen überspringen die Zustimmungsseite (``skip_authorization``).
    """

    allowed_scopes = models.JSONField(
        default=list,
        blank=True,
        verbose_name="Erlaubte Scopes",
        help_text="Mehr als diese Scopes kann die Anwendung nicht anfordern.",
    )
    is_active = models.BooleanField(
        default=True,
        verbose_name="Aktiv",
        help_text="Ausgeschaltet bekommt die Anwendung keine Tokens mehr, und ihre Tokens gelten nicht mehr.",
    )
    binding = models.CharField(
        max_length=128,
        blank=True,
        default="",
        db_default="",
        verbose_name="Bindung",
        help_text=(
            "Nur für Dienste: genau ein Bereich, an den die Anwendung gebunden ist, etwa ein Session-Mandant "
            "(„session-mandant:<Kennung>“). Leer: keine Bindung."
        ),
    )
    jwks = models.JSONField(
        null=True,
        blank=True,
        default=None,
        verbose_name="Öffentliche Schlüssel (JWKS)",
        help_text=(
            "Für die Anmeldung mit private_key_jwt (RFC 7523): öffentliche Schlüssel der Anwendung als JWK Set, "
            "nur RS256 (RSA ab 2048 Bit) und ES256 (P-256). Dann gilt kein Client-Secret."
        ),
    )

    owner = models.CharField(
        max_length=128,
        blank=True,
        default="",
        db_default="",
        verbose_name="Registriert von",
        help_text=(
            "Bereich, der die Anwendung selbst registriert hat, etwa eine Kommune („session-mandant:<Kennung>“) oder "
            "eine Fraktion („work-organisation:<Kennung>“). Leer: vom Betreiber angelegt."
        ),
    )
    rate_limit_per_minute = models.PositiveIntegerField(
        default=DEFAULT_RATE_LIMIT,
        db_default=DEFAULT_RATE_LIMIT,
        validators=[MaxValueValidator(MAX_RATE_LIMIT)],
        verbose_name="Anfragen je Minute",
        help_text="Höchstens so viele Anfragen je Minute an die Schnittstelle, über alle Tokens der Anwendung. 0: ohne Grenze.",
    )
    max_page_size = models.PositiveSmallIntegerField(
        default=DEFAULT_PAGE_SIZE,
        db_default=DEFAULT_PAGE_SIZE,
        validators=[MinValueValidator(1), MaxValueValidator(MAX_PAGE_SIZE)],
        verbose_name="Einträge je Seite",
        help_text="Höchstens so viele Einträge je Seite in Listen der Schnittstelle.",
    )

    objects = ApplicationManager()

    #: Feld der Bibliothek (``ClientSecretField``, ohne Typangaben); die Angabe nennt mypy nur den Typ
    client_secret: str

    class Meta(AbstractApplication.Meta):  # type: ignore[misc]
        verbose_name = "OIDC-Anwendung"
        verbose_name_plural = "OIDC-Anwendungen"

    def natural_key(self) -> tuple[str]:
        return (self.client_id,)

    @property
    def acts_for_person(self) -> bool:
        """Code-Ablauf: Die Anwendung handelt im Namen einer angemeldeten Person."""
        return bool(self.authorization_grant_type == AbstractApplication.GRANT_AUTHORIZATION_CODE)

    @property
    def scope_list(self) -> list[str]:
        """
        Erlaubte Scopes, die es im Katalog gibt und die zum Ablauf und zur Bindung der Anwendung passen.

        Bei einer Anwendung eines Bereichs (#1591) nur die, die die Fachschicht für dessen Art angemeldet hat: Nimmt
        sie einen Scope zurück, verliert ihn auch die Anwendung; ist die Art nicht angemeldet, gilt keiner.
        """
        names = self.allowed_scopes if isinstance(self.allowed_scopes, list) else []
        allowed = catalog.allowed_for(
            [str(name) for name in names], person=self.acts_for_person, bound=bool(self.binding)
        )
        if self.owner:
            registrable = set(bindings.registrable_scopes(str(self.owner)))
            allowed = [name for name in allowed if name in registrable]
        return allowed

    @property
    def uses_private_key_jwt(self) -> bool:
        """Weist sich die Anwendung mit ``private_key_jwt`` aus (öffentliche Schlüssel in ``jwks``)?"""
        return bool(self.jwks)

    def get_allowed_schemes(self) -> list[str]:
        """
        Schemas, auf die mandari nach der Anmeldung zurückleitet: https (bei ``DEBUG`` auch http).

        Öffentliche Clients bekommen dazu die eigenen Schemas ihrer eingetragenen Redirect-URIs (RFC 8252). Die
        Bibliothek prüft damit beim Eintragen und beim Zurückleiten; die Adresse selbst muss weiter exakt stimmen.
        """
        schemes = ["https", "http"] if settings.DEBUG else ["https"]
        if self.client_type == AbstractApplication.CLIENT_PUBLIC:
            for uri in str(self.redirect_uris or "").split():
                try:
                    scheme = urlsplit(uri).scheme
                except ValueError:
                    continue  # Die Prüfung der Redirect-URIs meldet die unlesbare Adresse.
                if is_private_use_scheme(scheme) and scheme not in schemes:
                    schemes.append(scheme)
        return schemes

    def is_usable(self, request: Any) -> bool:
        return bool(self.is_active) and self.authorization_grant_type in ALLOWED_GRANT_TYPES

    def clean(self) -> None:
        errors: dict[str, list[str]] = {}
        try:
            super().clean()
        except ValidationError as exc:
            for field, messages in exc.message_dict.items():
                errors.setdefault(field, []).extend(messages)

        if self.authorization_grant_type not in ALLOWED_GRANT_TYPES:
            errors.setdefault("authorization_grant_type", []).append(
                "Erlaubt sind nur der Code-Ablauf (Authorization Code mit PKCE) und Client Credentials."
            )
        for uri in self.redirect_uris.split():
            problem = redirect_uri_problem(
                uri, debug=bool(settings.DEBUG), public=self.client_type == AbstractApplication.CLIENT_PUBLIC
            )
            if problem:
                errors.setdefault("redirect_uris", []).append(problem)

        names = self.allowed_scopes if isinstance(self.allowed_scopes, list) else None
        if names is None:
            errors.setdefault("allowed_scopes", []).append("Erwartet wird eine Liste von Scopes.")
        else:
            unknown = sorted(str(name) for name in names if catalog.get(str(name)) is None)
            if unknown:
                errors.setdefault("allowed_scopes", []).append(f"Unbekannte Scopes: {', '.join(unknown)}.")
            unbound = sorted(str(name) for name in names if self._needs_binding(str(name)))
            if unbound:
                errors.setdefault("allowed_scopes", []).append(
                    f"Nur für Dienste mit Bindung an einen Bereich: {', '.join(unbound)}."
                )
            # Scopes, die der Bereich einer Anwendung nicht vergeben darf, meldet _clean_owner
            registrable = set(bindings.registrable_scopes(str(self.owner))) if self.owner else set()
            foreign = {str(name) for name in names if str(name) not in registrable} if self.owner else set()
            unfit = sorted(
                str(name)
                for name in names
                if catalog.get(str(name))
                and str(name) not in self.scope_list
                and str(name) not in unbound
                and str(name) not in foreign
            )
            if unfit:
                errors.setdefault("allowed_scopes", []).append(
                    f"Passen nicht zum Ablauf der Anwendung: {', '.join(unfit)}."
                )
        self._clean_binding_and_keys(errors)
        self._clean_owner(errors, names or [])

        if self.authorization_grant_type == AbstractApplication.GRANT_CLIENT_CREDENTIALS:
            if self.client_type != AbstractApplication.CLIENT_CONFIDENTIAL:
                errors.setdefault("client_type", []).append("Dienste (Client Credentials) brauchen ein Client-Secret.")
            if self.algorithm != AbstractApplication.NO_ALGORITHM:
                errors.setdefault("algorithm", []).append("Dienste bekommen kein ID-Token; Signatur bitte leer lassen.")
        elif self.authorization_grant_type == AbstractApplication.GRANT_AUTHORIZATION_CODE:
            if self.algorithm != AbstractApplication.RS256_ALGORITHM:
                errors.setdefault("algorithm", []).append("ID-Tokens signiert mandari nur mit RS256.")
        if self.client_type == AbstractApplication.CLIENT_CONFIDENTIAL and not self.uses_private_key_jwt:
            problem = client_secret_problem(str(self.client_secret or ""))
            if problem:
                errors.setdefault("client_secret", []).append(problem)
        if errors:
            raise ValidationError(errors)

    def _needs_binding(self, name: str) -> bool:
        """Passt der Scope zum Ablauf, verlangt aber eine Bindung, die die Anwendung nicht hat?"""
        scope = catalog.get(name)
        if scope is None or not scope.bound or self.binding:
            return False
        return bool(scope.person if self.acts_for_person else scope.service)

    def _clean_binding_and_keys(self, errors: dict[str, list[str]]) -> None:
        """Bindung nur für Dienste mit ``private_key_jwt``; Schlüssel nur öffentlich, RS256 oder ES256 (#565)."""
        from .client_assertion import jwks_problems

        if self.jwks not in (None, {}, ""):
            problems = list(jwks_problems(self.jwks))
            if self.client_type != AbstractApplication.CLIENT_CONFIDENTIAL:
                problems.insert(0, "Öffentliche Schlüssel gibt es nur für vertrauliche Anwendungen.")
            if problems:
                errors.setdefault("jwks", []).extend(problems)
        if not self.binding:
            return
        problem = bindings.problem(str(self.binding))
        if problem:
            errors.setdefault("binding", []).append(problem)
        if self.authorization_grant_type != AbstractApplication.GRANT_CLIENT_CREDENTIALS:
            errors.setdefault("binding", []).append("Gebunden werden nur Dienste (Client Credentials).")
        if not self.uses_private_key_jwt:
            errors.setdefault("jwks", []).append(
                "Gebundene Dienste weisen sich mit private_key_jwt aus; bitte öffentliche Schlüssel (JWKS) eintragen."
            )

    def _clean_owner(self, errors: dict[str, list[str]], names: list[Any]) -> None:
        """Anwendungen einer Kommune oder Fraktion (#1591): nur Code-Ablauf mit Zustimmung, nur Scopes ihrer Art."""
        if not self.owner:
            return
        problem = bindings.problem(str(self.owner))
        if problem:
            errors.setdefault("owner", []).append(problem)
            return
        registrable = bindings.registrable_scopes(str(self.owner))
        if not registrable:
            errors.setdefault("owner", []).append("Bereiche dieser Art registrieren keine Anwendungen.")
            return
        if self.authorization_grant_type != AbstractApplication.GRANT_AUTHORIZATION_CODE:
            errors.setdefault("authorization_grant_type", []).append(
                "Anwendungen einer Kommune oder Fraktion handeln nur im Namen von Personen (Code-Ablauf)."
            )
        if self.skip_authorization:
            errors.setdefault("skip_authorization", []).append(
                "Anwendungen einer Kommune oder Fraktion fragen die Person immer um Zustimmung."
            )
        if self.binding or self.jwks not in (None, {}, ""):
            errors.setdefault("owner", []).append("Bindung und öffentliche Schlüssel gibt es nur beim Betreiber.")
        foreign = sorted(str(name) for name in names if str(name) not in registrable)
        if foreign:
            errors.setdefault("allowed_scopes", []).append(
                f"Für Anwendungen dieses Bereichs nicht vorgesehen: {', '.join(foreign)}."
            )

    def save(self, *args: Any, **kwargs: Any) -> None:
        # Unabhängig vom Formular: Secret immer gehasht, Herkunft immer „von Hand angelegt“
        self.hash_client_secret = True
        self.registration_source = AbstractApplication.RegistrationSource.MANUAL
        if not self.client_secret:
            # Öffentliche Anwendungen nutzen kein Secret; ein zufälliges, nie angezeigtes statt eines leeren, das
            # sonst jede Anfrage ohne Secret als Client-Authentifizierung durchgehen ließe
            self.client_secret = str(generate_client_secret())
        super().save(*args, **kwargs)


class OAuthClientAssertion(models.Model):
    """
    Angenommene Client-Assertion (``private_key_jwt``, RFC 7523, Abschnitt 3): ihre Kennung ``jti`` ist bis zum Ablauf
    gesperrt, eine zweite Nutzung wird abgelehnt. Ebenso hier gesperrt: verbrauchte Anmeldungen für eine Anfrage eines
    öffentlichen Clients (``jti`` = ``anmeldung:`` und die Prüfsumme der Kennung, :func:`.reauth.reserve`).

    Ohne Fremdschlüssel (nur die Client-ID): Ein älteres Image, das die Tabelle nicht kennt, kann Anwendungen weiter
    löschen. Abgelaufene Einträge räumt das Annehmen neuer Assertions weg.
    """

    client_id = models.CharField(max_length=100, verbose_name="Client-ID")
    jti = models.CharField(max_length=255, verbose_name="Kennung (jti)")
    expires = models.DateTimeField(verbose_name="Gesperrt bis")
    created = models.DateTimeField(auto_now_add=True, verbose_name="Angenommen am")

    class Meta:
        verbose_name = "OIDC-Client-Assertion"
        verbose_name_plural = "OIDC-Client-Assertions"
        constraints = [models.UniqueConstraint(fields=["client_id", "jti"], name="oidc_assertion_jti_einmal")]
        indexes = [models.Index(fields=["expires"], name="oidc_assertion_ablauf")]

    def __str__(self) -> str:
        return f"{self.client_id}: {self.jti}"


class OAuthAccessToken(AbstractAccessToken):  # type: ignore[misc]  # Bibliothek ohne Typen
    """Access-Token; in der Datenbank steht nur die SHA-256-Prüfsumme (``token`` bleibt leer)."""

    class Meta(AbstractAccessToken.Meta):  # type: ignore[misc]
        verbose_name = "OIDC-Access-Token"
        verbose_name_plural = "OIDC-Access-Tokens"


class OAuthRefreshToken(AbstractRefreshToken):  # type: ignore[misc]  # Bibliothek ohne Typen
    """Refresh-Token mit Rotation; in der Datenbank steht nur die SHA-256-Prüfsumme (``token`` bleibt leer)."""

    auth_time = models.DateTimeField(
        null=True,
        blank=True,
        verbose_name="Anmeldezeitpunkt",
        help_text="Anmeldung der Person in der Sitzung, aus der die Kette stammt (auth_time im ID-Token).",
    )

    class Meta(AbstractRefreshToken.Meta):  # type: ignore[misc]
        verbose_name = "OIDC-Refresh-Token"
        verbose_name_plural = "OIDC-Refresh-Tokens"


class OAuthIDToken(AbstractIDToken):  # type: ignore[misc]  # Bibliothek ohne Typen
    """Ausgestelltes ID-Token; gespeichert sind nur Kennung (``jti``), Ablauf und Scopes, nicht das Token."""

    class Meta(AbstractIDToken.Meta):  # type: ignore[misc]
        verbose_name = "OIDC-ID-Token"
        verbose_name_plural = "OIDC-ID-Tokens"


class OAuthGrant(AbstractGrant):  # type: ignore[misc]  # Bibliothek ohne Typen
    """
    Autorisierungscode des Code-Ablaufs.

    Bleibt im Klartext: Er gilt 60 Sekunden, nur einmal, und ist an PKCE (S256) gebunden. Ohne den
    ``code_verifier``, der nie gespeichert wird, ist er wertlos.
    """

    auth_time = models.DateTimeField(
        null=True,
        blank=True,
        verbose_name="Anmeldezeitpunkt",
        help_text="Anmeldung der Person in der Sitzung, in der der Code entstand (auth_time im ID-Token).",
    )

    class Meta(AbstractGrant.Meta):  # type: ignore[misc]
        verbose_name = "OIDC-Autorisierungscode"
        verbose_name_plural = "OIDC-Autorisierungscodes"


class OAuthDeviceGrant(AbstractDeviceGrant):  # type: ignore[misc]  # Bibliothek ohne Typen
    """Gerätefreigabe (RFC 8628). mandari bietet den Ablauf nicht an; das Modell ist nur vorab festgelegt."""

    class Meta(AbstractDeviceGrant.Meta):  # type: ignore[misc]
        verbose_name = "OIDC-Gerätefreigabe"
        verbose_name_plural = "OIDC-Gerätefreigaben"


class OAuthTokenUse(models.Model):
    """
    Prüfprotokoll je Token: ein Aufruf der Schnittstelle mit einem Access-Token (Issue #1591, :mod:`.usage`).

    Ohne Fremdschlüssel auf das Token, damit der Eintrag die Löschung abgelaufener Tokens überdauert; ``chain`` fasst
    alle Tokens einer Anmeldung zusammen. Nie im Eintrag: das Token, Abfrageparameter, Inhalte.
    """

    id = models.BigAutoField(primary_key=True)
    created = models.DateTimeField(auto_now_add=True, verbose_name="Zeitpunkt")
    token_id = models.BigIntegerField(verbose_name="Token (Kennung)")
    chain = models.UUIDField(
        null=True,
        blank=True,
        verbose_name="Kette",
        help_text="Alle Tokens einer Anmeldung (Familie der Refresh-Tokens).",
    )
    # Ohne Bindung in der Datenbank: Das Löschen einer Anwendung muss nicht alle ihre Einträge anfassen; ``client_id``
    # nennt sie weiter
    application = models.ForeignKey(
        settings.OAUTH2_PROVIDER_APPLICATION_MODEL,
        null=True,
        blank=True,
        on_delete=models.DO_NOTHING,
        db_constraint=False,
        related_name="+",
        verbose_name="Anwendung",
    )
    client_id = models.CharField(max_length=100, verbose_name="Client-ID")
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="+",
        verbose_name="Person",
        help_text="Leer bei Diensten ohne Person.",
    )
    method = models.CharField(max_length=10, verbose_name="Methode")
    path = models.CharField(max_length=400, verbose_name="Pfad")
    status = models.PositiveSmallIntegerField(verbose_name="Antwortstatus")
    scopes = models.CharField(max_length=500, blank=True, verbose_name="Wirksame Scopes")
    ip_address = models.GenericIPAddressField(null=True, blank=True, verbose_name="IP-Adresse")

    class Meta:
        verbose_name = "Zugriff mit Access-Token"
        verbose_name_plural = "Prüfprotokoll je Token"
        ordering = ["-created"]
        indexes = [
            models.Index(fields=["created"], name="oidc_nutzung_zeit"),
            models.Index(fields=["application", "created"], name="oidc_nutzung_anwendung"),
            models.Index(fields=["user", "application", "created"], name="oidc_nutzung_person"),
            models.Index(fields=["token_id"], name="oidc_nutzung_token"),
            models.Index(fields=["chain"], name="oidc_nutzung_kette"),
        ]

    def __str__(self) -> str:
        return f"{self.client_id} {self.method} {self.path} → {self.status}"

    @property
    def person_fuer_bereich(self) -> str:
        """
        Wie die Seite „Anwendungen“ eines Bereichs die Person nennt: mit Namen nur, wenn die Person der Anwendung ihren
        Namen freigegeben hat (Scope ``profile``), sonst ohne. Jedes Konto kann sich bei einer Anwendung anmelden.
        """
        if self.user_id is None:
            return "Dienst oder gelöschtes Konto"
        if "profile" in self.scopes.split() and self.user is not None:
            return str(self.user.get_display_name())
        return "Person ohne Freigabe des Namens"
