# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Account models for user management and authentication.

Provides:
- Custom User model with email-based authentication
- Two-factor authentication (2FA) with TOTP
- Session management
- Security logging
"""

import uuid
from datetime import timedelta
from typing import Any

from django.contrib.auth.models import AbstractBaseUser, BaseUserManager, PermissionsMixin
from django.core.exceptions import ValidationError
from django.core.validators import validate_email
from django.db import IntegrityError, models
from django.utils import timezone

from apps.common.feldverschluesselung import (
    PRAEFIX,
    SELBST,
    PersonenschluesselFeld,
    Unlesbar,
    VerschluesseltesTextfeld,
    blind_index_plattform,
)
from apps.common.tokens import HashedTokenMixin, unusable_token_hash

#: Zweck des Blind-Index der Konto-Adresse (``common.Indexschluessel``)
EMAIL_INDEX_ZWECK = "konto-email"


class UserManager(BaseUserManager):
    """Custom user manager with email as the unique identifier."""

    @classmethod
    def normalize_email(cls, email: str | None) -> str:
        """
        Adresse eines Kontos in der gespeicherten Form: ohne Rand und ganz in Kleinbuchstaben (Issue #1397).

        Django schreibt nur den Teil hinter dem ``@`` klein. Für Menschen ist ``Otto.Gross@…`` dieselbe
        Adresse wie ``otto.gross@…``; mit einer einzigen Schreibweise gilt ``unique`` auch dafür.
        """
        return (email or "").strip().lower()

    @classmethod
    def email_index(cls, email: str | None) -> str | None:
        """
        Blind-Index der Adresse (klein geschrieben) für Anmeldung und Suche (Issue #1696): Die Adresse selbst ist mit
        dem Personenschlüssel verschlüsselt. ``None`` ohne Adresse.
        """
        wert = cls.normalize_email(email)
        return blind_index_plattform(wert, zweck=EMAIL_INDEX_ZWECK) if wert else None

    def mit_email(self, *emails: str | None) -> Any:
        """Konten mit diesen Adressen, ohne Beachtung der Groß-/Kleinschreibung (statt ``filter(email__iexact=…)``)."""
        indizes = [index for index in (self.email_index(email) for email in emails) if index]
        ohne = [k.pk for email in emails for k in self.ohne_index(self.normalize_email(email), schreibweise_egal=True)]
        if not ohne:
            return self.filter(email_index__in=indizes)
        # Konten ohne Index (Bestand vor inhalte_verschluesseln, Schreibvarianten aus der Zeit vor #1397) zählen mit
        return self.filter(models.Q(email_index__in=indizes) | models.Q(pk__in=ohne))

    def ohne_index(self, adresse: str, *, schreibweise_egal: bool = False) -> list[Any]:
        """
        Konten ohne Blind-Index mit dieser Adresse: Bestand vor ``inhalte_verschluesseln`` (Klartext, über die
        Datenbank) und Schreibvarianten aus der Zeit vor #1397, die keinen Index bekamen (verschlüsselt, wenige,
        verglichen nach dem Laden).
        """
        if not adresse:
            return []
        klartext = self.filter(email_index__isnull=True).exclude(email__startswith=PRAEFIX)
        treffer = list(klartext.filter(email__iexact=adresse) if schreibweise_egal else klartext.filter(email=adresse))
        gesucht = adresse.lower() if schreibweise_egal else adresse
        for konto in self.filter(email_index__isnull=True, email__startswith=PRAEFIX):
            if (str(konto.email).lower() if schreibweise_egal else konto.email) == gesucht:
                treffer.append(konto)
        return treffer

    def get_by_natural_key(self, email: str | None) -> Any:
        """
        Konto zur Adresse der Anmeldung, ohne Beachtung der Groß-/Kleinschreibung (Issues #1397, #1696).

        Gesucht wird über den Blind-Index der klein geschriebenen Adresse. Konten ohne Index (Schreibvarianten aus der
        Zeit vor #1397, Bestand vor ``inhalte_verschluesseln``) gelten wie bisher: Die exakte Schreibweise hat Vorrang;
        passt keine genau und kommen mehrere in Frage, gilt keins.
        """
        eingabe = (email or "").strip()
        normalisiert = self.normalize_email(eingabe)
        # Genaue Schreibweise eines Kontos ohne Index hat Vorrang (nur nötig, wenn die Eingabe Großbuchstaben hat)
        if eingabe != normalisiert:
            genau = self.ohne_index(eingabe)
            if genau:
                return genau[0]
        index = self.email_index(normalisiert)
        konto = self.filter(email_index=index).first() if index else None
        if konto is not None:
            return konto
        genau = self.ohne_index(normalisiert)
        if genau:
            return genau[0]
        aehnlich = self.ohne_index(normalisiert, schreibweise_egal=True)
        if len(aehnlich) == 1:
            return aehnlich[0]
        raise self.model.DoesNotExist(f"{self.model._meta.object_name} matching query does not exist.")

    def find_by_email(self, email: str | None) -> Any:
        """Konto zur Adresse wie bei der Anmeldung (:meth:`get_by_natural_key`), sonst ``None``."""
        try:
            return self.get_by_natural_key(email)
        except self.model.DoesNotExist:
            return None

    def create_user(self, email, password=None, **extra_fields):
        """Create and return a regular user."""
        if not email:
            raise ValueError("E-Mail-Adresse ist erforderlich")

        email = self.normalize_email(email)
        user = self.model(email=email, **extra_fields)
        user.set_password(password)
        user.save(using=self._db)
        return user

    def create_superuser(self, email, password=None, **extra_fields):
        """Create and return a superuser."""
        extra_fields.setdefault("is_staff", True)
        extra_fields.setdefault("is_superuser", True)
        extra_fields.setdefault("is_active", True)
        # Wer die Installation betreibt, legt das Konto an und bürgt für die Adresse (wie bei Konten, die eine
        # Verwaltung anlegt). Ohne bestätigte Adresse gäbe es weder Anmeldelink noch neue Passkeys (#1923).
        extra_fields.setdefault("email_verified", True)

        if extra_fields.get("is_staff") is not True:
            raise ValueError("Superuser muss is_staff=True haben")
        if extra_fields.get("is_superuser") is not True:
            raise ValueError("Superuser muss is_superuser=True haben")

        return self.create_user(email, password, **extra_fields)


class User(AbstractBaseUser, PermissionsMixin):
    """
    Custom user model with email-based authentication.

    Uses email instead of username for login.
    """

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)

    # Basic info: mit dem Personenschlüssel verschlüsselt (Issue #1696); Anmeldung und Suche über ``email_index``
    # ``unique`` verlangt Django für das Anmeldefeld (auth.E003); über Geheimtext mit zufälliger Nonce prüft es nichts,
    # die Eindeutigkeit der Adresse sichert ``email_index``
    email = VerschluesseltesTextfeld(
        max_length=254, unique=True, verbose_name="E-Mail", einzeilig=True, validators=[validate_email], person=SELBST
    )
    #: Blind-Index der klein geschriebenen Adresse (``UserManager.email_index``), eindeutig wie bisher die Adresse
    email_index = models.CharField(
        max_length=64, unique=True, null=True, blank=True, editable=False, verbose_name="E-Mail (Index)"
    )
    first_name = VerschluesseltesTextfeld(
        max_length=150, blank=True, verbose_name="Vorname", einzeilig=True, person=SELBST
    )
    last_name = VerschluesseltesTextfeld(
        max_length=150, blank=True, verbose_name="Nachname", einzeilig=True, person=SELBST
    )

    # Profile
    avatar = models.ImageField(upload_to="avatars/", blank=True, null=True, verbose_name="Profilbild")
    # Mit dem Personenschlüssel verschlüsselt (Issue #1696): nach dem Löschen des Kontos auch in Sicherungen unlesbar
    phone = VerschluesseltesTextfeld(max_length=50, blank=True, verbose_name="Telefon", einzeilig=True, person=SELBST)

    # Status
    is_active = models.BooleanField(default=True, verbose_name="Aktiv")
    is_staff = models.BooleanField(default=False, verbose_name="Mitarbeiter")
    email_verified = models.BooleanField(default=False, verbose_name="E-Mail verifiziert")
    # Issue #238: abgelehnte Registrierungsanfragen werden nach Frist automatisch gelöscht
    registration_rejected_at = models.DateTimeField(blank=True, null=True, verbose_name="Registrierung abgelehnt am")

    # Timestamps
    date_joined = models.DateTimeField(default=timezone.now, verbose_name="Beigetreten")
    last_login = models.DateTimeField(blank=True, null=True, verbose_name="Letzter Login")

    # Nutzungsbedingungen (Issue #1953, nutzungsbedingungen.py): Fassung nach ihrem Datum und Zeitpunkt der Zustimmung
    terms_version = models.DateField(blank=True, null=True, editable=False, verbose_name="Nutzungsbedingungen, Fassung")
    terms_accepted_at = models.DateTimeField(
        blank=True, null=True, editable=False, verbose_name="Nutzungsbedingungen, zugestimmt am"
    )

    # Settings
    settings = models.JSONField(default=dict, blank=True, verbose_name="Einstellungen")
    #: Kennung des Personenschlüssels im Tresor (Issue #1696); der Schlüssel selbst liegt nie in dieser Datenbank.
    #: Steht als letztes Feld: Ein verschlüsseltes Feld davor vergibt ihn beim ersten Speichern.
    personenschluessel = PersonenschluesselFeld(
        null=True, blank=True, unique=True, editable=False, verbose_name="Personenschlüssel (Kennung)"
    )

    objects = UserManager()

    USERNAME_FIELD = "email"
    REQUIRED_FIELDS = []

    class Meta:
        verbose_name = "Benutzer"
        verbose_name_plural = "Benutzer"
        # Adresse und Namen sind verschlüsselt (#1696): nicht danach sortieren
        ordering = ["date_joined"]

    def __str__(self) -> str:
        return str(self.email)

    def _normalize_email(self, *, check_all: bool) -> None:
        """
        Adresse in die gespeicherte Form bringen (klein geschrieben, Issue #1397).

        Trägt ein anderes Konto dieselbe Adresse in irgendeiner Schreibweise, gilt:

        - Ein bestehendes Konto mit unveränderter Adresse behält seine Schreibweise (Bestand aus der Zeit vor
          dieser Regel) – sonst ließe es sich nicht mehr speichern.
        - Eine neue oder geänderte Adresse wird abgelehnt (``ValidationError`` am Feld ``email``).

        ``check_all=False`` (Speichern eines bestehenden Kontos mit unveränderter Adresse) fragt die Datenbank
        nur, wenn die Adresse Großbuchstaben enthält: Der gewöhnliche Fall kostet keine Abfrage.
        """
        manager = type(self).objects
        if isinstance(self.email, Unlesbar):
            return  # Tresor gerade nicht erreichbar: Adresse und Index bleiben, wie sie sind
        wanted = manager.normalize_email(self.email)
        if wanted == self.email and not check_all and self.email_index:
            return
        index = manager.email_index(wanted)
        andere_ohne_index = [k for k in manager.ohne_index(wanted, schreibweise_egal=True) if k.pk != self.pk]
        if index and (manager.filter(email_index=index).exclude(pk=self.pk).exists() or andere_ohne_index):
            stored = None if self._state.adding else manager.filter(pk=self.pk).values_list("email", flat=True).first()
            if stored is not None and stored == self.email:
                # Bestand aus der Zeit vor #1397 (accounts.0012 übersprungen): behält seine Schreibweise; den Index
                # behält nur, wer ihn schon trägt
                if self.email_index != index:
                    self.email_index = None
                return
            raise ValidationError({"email": "Ein Konto mit dieser E-Mail-Adresse gibt es bereits."})
        self.email = wanted
        self.email_index = index

    def clean(self) -> None:
        """Vor der Eindeutigkeitsprüfung der Formulare: Adresse klein schreiben, andere Schreibweisen ablehnen."""
        super().clean()
        self._normalize_email(check_all=True)

    def save(self, *args: Any, **kwargs: Any) -> None:
        """Speichert die Adresse immer klein geschrieben, auch am Formular vorbei (Admin, Shell, Dienste)."""
        update_fields = kwargs.get("update_fields")
        writes_email = (update_fields is None or "email" in update_fields) and "email" not in self.get_deferred_fields()
        if writes_email:
            changed = self._state.adding or self.email != getattr(self, "_loaded_email", None)
            try:
                self._normalize_email(check_all=changed)
            except ValidationError as error:
                raise IntegrityError("accounts.User: Adresse gibt es in anderer Schreibweise schon") from error
            if update_fields is not None and "email_index" not in update_fields:
                kwargs["update_fields"] = [*update_fields, "email_index"]
        super().save(*args, **kwargs)
        if writes_email:
            self._loaded_email = self.email

    @classmethod
    def from_db(cls, *args: Any, **kwargs: Any) -> Any:
        """Merkt sich die geladene Adresse: ``save`` prüft Dubletten nur, wenn sie sich geändert hat."""
        instance = super().from_db(*args, **kwargs)
        instance._loaded_email = instance.__dict__.get("email")
        return instance

    @property
    def full_name(self) -> str:
        """Return the user's full name."""
        if self.first_name or self.last_name:
            return f"{self.first_name} {self.last_name}".strip()
        return self.email.split("@")[0]

    def get_full_name(self) -> str:
        """Return the user's full name (Django AbstractUser compatibility)."""
        if self.first_name or self.last_name:
            return f"{self.first_name} {self.last_name}".strip()
        return ""

    def get_short_name(self) -> str:
        """Return the user's first name (Django AbstractUser compatibility)."""
        return self.first_name

    @property
    def display_name(self) -> str:
        """Return a display name for the user."""
        return self.full_name

    def get_display_name(self) -> str:
        """Return a display name for the user (method version)."""
        return self.full_name

    def get_initials(self) -> str:
        """Return user initials for avatar placeholder."""
        if self.first_name and self.last_name:
            return f"{self.first_name[0]}{self.last_name[0]}".upper()
        return self.email[:2].upper()


class TwoFactorDevice(models.Model):
    """
    TOTP-based two-factor authentication device.

    Stores the encrypted TOTP secret for each user.
    """

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    user = models.OneToOneField(User, on_delete=models.CASCADE, related_name="totp_device")

    # TOTP secret (encrypted)
    secret_encrypted = models.BinaryField(verbose_name="Verschlüsseltes Secret")

    # Status
    is_confirmed = models.BooleanField(default=False, verbose_name="Bestätigt")
    is_active = models.BooleanField(default=True, verbose_name="Aktiv")

    # Timestamps
    created_at = models.DateTimeField(auto_now_add=True)
    confirmed_at = models.DateTimeField(blank=True, null=True)
    last_used_at = models.DateTimeField(blank=True, null=True)

    # Backup codes (encrypted JSON list)
    backup_codes_encrypted = models.BinaryField(blank=True, null=True, verbose_name="Backup-Codes")

    class Meta:
        verbose_name = "2FA-Gerät"
        verbose_name_plural = "2FA-Geräte"

    def __str__(self):
        return f"2FA für {self.user.email}"


class UserSession(models.Model):
    """
    Track user sessions for security and management.

    Allows users to see and revoke their active sessions.
    """

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name="sessions")

    # Session identification
    session_key = models.CharField(max_length=40, unique=True)

    # Device info
    device_name = models.CharField(max_length=200, blank=True)
    user_agent = models.CharField(max_length=500, blank=True)
    ip_address = models.GenericIPAddressField(blank=True, null=True)

    # Location (optional, from IP)
    location = models.CharField(max_length=200, blank=True)

    # Timestamps
    created_at = models.DateTimeField(auto_now_add=True)
    last_activity = models.DateTimeField(auto_now=True)
    expires_at = models.DateTimeField()

    # Status
    is_current = models.BooleanField(default=False)

    class Meta:
        verbose_name = "Benutzersitzung"
        verbose_name_plural = "Benutzersitzungen"
        ordering = ["-last_activity"]

    def __str__(self):
        return f"Session {self.session_key[:8]}... ({self.user.email})"


class LoginAttempt(models.Model):
    """
    Track login attempts for security monitoring.

    Used for rate limiting and detecting brute-force attacks.
    """

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)

    # Identification
    email = models.EmailField(db_index=True)
    ip_address = models.GenericIPAddressField(db_index=True)
    user_agent = models.CharField(max_length=500, blank=True)

    # Result
    was_successful = models.BooleanField(default=False)
    failure_reason = models.CharField(max_length=100, blank=True)

    # Timestamp
    timestamp = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        verbose_name = "Login-Versuch"
        verbose_name_plural = "Login-Versuche"
        ordering = ["-timestamp"]
        indexes = [
            models.Index(fields=["email", "timestamp"]),
            models.Index(fields=["ip_address", "timestamp"]),
        ]


class EmailVerificationToken(HashedTokenMixin, models.Model):
    """
    Bestätigungslink für eine E-Mail-Adresse (Selbstregistrierung).

    Gespeichert wird nur der SHA-256-Hash (apps/common/tokens.py); das Token steht einmal in der Mail.
    """

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name="email_verification_tokens")

    token = models.CharField(
        max_length=64, unique=True, default=unusable_token_hash, editable=False, verbose_name="Token (SHA-256)"
    )
    email = models.EmailField()  # The email being verified
    created_at = models.DateTimeField(auto_now_add=True)
    expires_at = models.DateTimeField()
    verified_at = models.DateTimeField(blank=True, null=True)

    class Meta:
        verbose_name = "E-Mail-Verifizierungstoken"
        verbose_name_plural = "E-Mail-Verifizierungstokens"

    @property
    def is_valid(self) -> bool:
        """Check if the token is still valid."""
        return self.verified_at is None and timezone.now() < self.expires_at

    @classmethod
    def create_for_user(cls, user, valid_hours: int = 48, raw: str | None = None):
        """
        Neuer Bestätigungslink; das Token für die Mail steht nur in ``plain_token``. ``raw`` ist ein Token, das der
        Aufrufer selbst erzeugt hat (``HashedTokenMixin.issue_token``), etwa mit einem Vorsatz für den Zweck.
        """
        verification = cls(user=user, email=user.email, expires_at=timezone.now() + timedelta(hours=valid_hours))
        verification.issue_token(raw)
        verification.save()
        return verification


class SecurityNotification(models.Model):
    """
    Security notifications for users.

    Alerts users to suspicious activity on their account.
    """

    NOTIFICATION_TYPES = [
        ("new_login", "Neuer Login"),
        ("password_changed", "Passwort geändert"),
        ("2fa_enabled", "2FA aktiviert"),
        ("2fa_disabled", "2FA deaktiviert"),
        ("device_added", "Gerät hinzugefügt"),
        ("device_removed", "Gerät entfernt"),
        ("session_revoked", "Sitzung beendet"),
        ("suspicious_activity", "Verdächtige Aktivität"),
    ]

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name="security_notifications")

    notification_type = models.CharField(max_length=50, choices=NOTIFICATION_TYPES)
    title = models.CharField(max_length=200)
    message = models.TextField()

    # Context
    ip_address = models.GenericIPAddressField(blank=True, null=True)
    device_info = models.CharField(max_length=200, blank=True)
    location = models.CharField(max_length=200, blank=True)

    # Status
    is_read = models.BooleanField(default=False)
    email_sent = models.BooleanField(default=False)

    # Timestamps
    created_at = models.DateTimeField(auto_now_add=True)
    read_at = models.DateTimeField(blank=True, null=True)

    class Meta:
        verbose_name = "Sicherheitsbenachrichtigung"
        verbose_name_plural = "Sicherheitsbenachrichtigungen"
        ordering = ["-created_at"]

    def __str__(self):
        return f"{self.title} ({self.user.email})"


class WebAuthnCredential(models.Model):
    """
    Passkey oder Sicherheitsschlüssel (WebAuthn/FIDO2): Anmeldung ohne Passwort (``standalone_login``) und zweiter
    Anmeldeschritt.

    Gespeichert werden nur öffentliche Schlüsseldaten; das Geheimnis verlässt
    das Gerät nie.
    """

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name="webauthn_credentials")
    name = models.CharField(max_length=100, verbose_name="Bezeichnung")
    credential_id = models.CharField(max_length=512, unique=True, verbose_name="Credential-ID")
    public_key = models.BinaryField(verbose_name="Öffentlicher Schlüssel")
    sign_count = models.PositiveBigIntegerField(default=0, verbose_name="Signaturzähler")
    transports = models.JSONField(default=list, blank=True, verbose_name="Übertragungswege")
    aaguid = models.CharField(max_length=36, blank=True, verbose_name="Geräte-Modell (AAGUID)")
    device_type = models.CharField(max_length=32, blank=True, verbose_name="Gerätetyp")
    backed_up = models.BooleanField(default=False, verbose_name="Synchronisiert")
    # Passkey für die Anmeldung ohne Passwort (auffindbar, das Konto hat ihn schon mit Prüfung der Person benutzt);
    # ``None``: offen (vor #1923 registriert oder der Browser meldete es nicht), bis er im zweiten Schritt mit Prüfung
    # der Person benutzt wird; ``False``: nur zweiter Schritt nach Passwort oder Anmeldelink
    standalone_login = models.BooleanField(blank=True, null=True, verbose_name="Anmeldung ohne Passwort")
    created_at = models.DateTimeField(auto_now_add=True)
    last_used_at = models.DateTimeField(blank=True, null=True)

    class Meta:
        verbose_name = "Sicherheitsschlüssel"
        verbose_name_plural = "Sicherheitsschlüssel"
        ordering = ["created_at"]

    def __str__(self):
        return f"{self.name} ({self.user.email})"

    @property
    def is_hardware_key(self) -> bool:
        """Gerätegebundener Schlüssel (z. B. YubiKey) statt synchronisiertem Passkey."""
        return self.device_type == "single_device" and not self.backed_up


class SecurityAuditLog(models.Model):
    """
    Mandantenübergreifendes Sicherheitsprotokoll (Issue #221).

    Nimmt Anmeldungen, Abmeldungen und fehlgeschlagene Anmeldungen von Konten auf, die keinem
    Session-Mandanten zugeordnet sind (Work-Portal, Bürgerportal, Plattform-Administration),
    sowie Fehlversuche mit unbekannter Kennung. Ereignisse von Session-Nutzern stehen im
    Protokoll ihres Mandanten (``SessionAuditLog``). Von der Drosselung abgewiesene Anmeldeversuche
    (``login_throttled``) stehen immer hier, höchstens ein Eintrag je Adresse und Zeitfenster
    (Issue #366, :func:`apps.accounts.security_audit.record_throttled`). Dazu kommen Eingriffe der
    Plattform-Administration in den Betrieb (``betrieb``, etwa ein Abonnement der Ereignistechnik
    pausieren oder ein geparktes Ereignis verwerfen) mit Aktion und Kennungen in ``details``.
    Der OpenID-Connect-Anbieter (Issue #1206) schreibt hier die Ausgabe von Tokens (``oidc_token``), jeden
    Widerruf (``oidc_widerruf``) und Änderungen an Anwendungen (``oidc_anwendung``), mit Client-ID und Scopes,
    nie mit einem Token oder Secret. Die Zustimmung zu den Nutzungsbedingungen (``terms_accepted``, Issue #1953) nennt
    die Fassung.

    Datensparsam: kein Passwort, keine eingegebene Kennung im Klartext. Für Fehlversuche mit
    unbekannter Kennung steht nur ein geheimer, schlüsselgebundener Hash (HMAC-SHA-256) darin –
    gleiche Kennungen lassen sich so zusammenführen, ohne sie lesbar zu speichern.

    Bewusst ohne Fremdschlüssel auf das Konto: ``user_ref`` ist eine reine Referenz. So hält das
    Protokoll kein Konto am Leben (Löschung verwaister Konten) und bleibt als Hash-Kette prüfbar,
    auch wenn das Konto später gelöscht wird.
    """

    EVENT_CHOICES = [
        ("login", "Anmeldung"),
        ("logout", "Abmeldung"),
        ("login_failed", "Anmeldung fehlgeschlagen"),
        ("login_throttled", "Anmeldung durch Drosselung abgewiesen"),
        ("betrieb", "Eingriff in den Betrieb"),
        ("terms_accepted", "Nutzungsbedingungen zugestimmt"),
        # OpenID-Connect-Anbieter (Issue #1206, apps/accounts/oidc/audit.py)
        ("oidc_token", "Token für eine Anwendung ausgegeben"),
        ("oidc_widerruf", "Zugang einer Anwendung widerrufen"),
        ("oidc_anwendung", "Anwendung (OIDC-Client) geändert"),
    ]

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    created_at = models.DateTimeField(default=timezone.now, editable=False, verbose_name="Zeitpunkt")
    event = models.CharField(max_length=30, choices=EVENT_CHOICES, verbose_name="Ereignis")
    user_ref = models.UUIDField(blank=True, null=True, editable=False, verbose_name="Konto-Referenz")
    identifier_hash = models.CharField(max_length=64, blank=True, editable=False, verbose_name="Kennung (HMAC-SHA-256)")
    ip_address = models.GenericIPAddressField(blank=True, null=True, verbose_name="IP-Adresse")
    user_agent = models.CharField(max_length=300, blank=True, verbose_name="User-Agent")
    details = models.JSONField(default=dict, blank=True, verbose_name="Angaben")

    # Hash-Kette (ein Bereich für die ganze Plattform, apps/common/audit_chain.py)
    seq = models.BigIntegerField(blank=True, null=True, editable=False, verbose_name="Laufende Nummer")
    prev_hash = models.CharField(max_length=64, blank=True, null=True, editable=False, verbose_name="Vorgänger-Hash")
    entry_hash = models.CharField(max_length=64, blank=True, null=True, editable=False, verbose_name="Eintrags-Hash")

    class Meta:
        verbose_name = "Sicherheitsprotokoll-Eintrag"
        verbose_name_plural = "Sicherheitsprotokoll"
        ordering = ["-created_at"]
        indexes = [
            models.Index(fields=["created_at"], name="security_audit_created"),
            models.Index(fields=["user_ref", "created_at"], name="security_audit_user_created"),
        ]
        constraints = [
            models.UniqueConstraint(
                fields=["seq"], condition=models.Q(seq__isnull=False), name="uniq_security_audit_seq"
            ),
        ]

    def __str__(self):
        return f"{self.get_event_display()} {self.created_at:%d.%m.%Y %H:%M}"

    def save(self, *args: Any, **kwargs: Any) -> None:
        """Revisionssicherheit: Einträge sind unveränderbar; neue Einträge laufen über die Hash-Kette."""
        if not self._state.adding:
            raise ValueError("Protokolleinträge sind unveränderbar und können nicht aktualisiert werden.")
        from apps.common import audit_chain

        if audit_chain.is_chain_insert(self):
            super().save(*args, **kwargs)
            return
        audit_chain.append(audit_chain.SECURITY, self)

    def delete(self, *args: Any, **kwargs: Any) -> Any:
        """Revisionssicherheit: Einträge verschwinden nur über die fristgerechte Löschung mit Archiv."""
        raise ValueError("Protokolleinträge sind unveränderbar und können nicht gelöscht werden.")


class Rundmail(models.Model):
    """
    Rundmail an alle Konten (Issue #1935): Sicherheitshinweis, Betriebsmitteilung, wichtige Information oder
    Mitteilung zum Konto, angestoßen vom System des Betreibers über die Provisioning-API v2.

    Das aufrufende System schickt die fertige Mail (Betreff, HTML und Text) unter seiner eigenen Kennung ``ref``;
    mandari hält beim Anlegen die Empfänger fest (:class:`RundmailEmpfaenger`) und legt je Konto eine Mail in den
    Postausgang (``apps.accounts.rundmail``). Die Adressen verlassen mandari nie, das aufrufende System sieht nur
    Anzahlen. Inhalt ohne Personenbezug, deshalb unverschlüsselt; er bleibt als Nachweis, was an alle Konten ging.
    """

    class Status(models.TextChoices):
        LAEUFT = "laeuft", "Wird eingereiht"
        EINGEREIHT = "eingereiht", "Eingereiht"

    class Kategorie(models.TextChoices):
        SICHERHEIT = "sicherheit", "Sicherheitshinweis"
        BETRIEB = "betrieb", "Betriebsmitteilung"
        INFORMATION = "information", "Wichtige Information"
        KONTO = "konto", "Mitteilung zum Konto"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    ref = models.CharField(max_length=64, unique=True, verbose_name="Kennung im aufrufenden System")
    kategorie = models.CharField(max_length=20, choices=Kategorie.choices, verbose_name="Art")
    betreff = models.CharField(max_length=200, verbose_name="Betreff")
    text = models.TextField(verbose_name="Text")
    html = models.TextField(verbose_name="HTML")
    antwort_an = models.EmailField(blank=True, verbose_name="Antwort an")
    angefordert_von = models.CharField(max_length=200, blank=True, verbose_name="Angefordert von")
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.LAEUFT, verbose_name="Status")
    empfaenger_anzahl = models.PositiveIntegerField(default=0, verbose_name="Empfänger beim Anlegen")
    erstellt_am = models.DateTimeField(auto_now_add=True, verbose_name="Angelegt am")
    eingereiht_am = models.DateTimeField(blank=True, null=True, verbose_name="Eingereiht am")

    class Meta:
        verbose_name = "Rundmail"
        verbose_name_plural = "Rundmails"
        ordering = ["-erstellt_am"]

    def __str__(self) -> str:
        return f"{self.ref}: {self.betreff}"


class RundmailEmpfaenger(models.Model):
    """
    Ein Konto im Empfängerkreis einer Rundmail (Issue #1935), festgehalten beim Anlegen.

    Nur diese Konten bekommen die Rundmail, auch wenn später weitere ihre Adresse bestätigen. Der Zustand hält je
    Konto fest, ob die Mail schon im Postausgang liegt; eine Wiederaufnahme reiht nur offene Konten ein, auch wenn
    der Postausgang versendete Zeilen längst gelöscht hat. Keine Adresse, nur der Verweis aufs Konto; wird das Konto
    gelöscht, bleibt die Zeile ohne Verweis (die Zählung bleibt stimmig).
    """

    class Zustand(models.TextChoices):
        OFFEN = "offen", "Offen"
        EINGEREIHT = "eingereiht", "Eingereiht"
        UEBERSPRUNGEN = "uebersprungen", "Übersprungen"

    rundmail = models.ForeignKey(Rundmail, on_delete=models.CASCADE, related_name="empfaenger", verbose_name="Rundmail")
    konto = models.ForeignKey(
        User, on_delete=models.SET_NULL, null=True, blank=True, related_name="+", verbose_name="Konto"
    )
    zustand = models.CharField(max_length=20, choices=Zustand.choices, default=Zustand.OFFEN, verbose_name="Zustand")

    class Meta:
        verbose_name = "Empfänger einer Rundmail"
        verbose_name_plural = "Empfänger von Rundmails"
        constraints = [models.UniqueConstraint(fields=["rundmail", "konto"], name="rundmail_empfaenger_einmal")]
        indexes = [models.Index(fields=["rundmail", "zustand"], name="rundmail_empf_zustand_idx")]

    def __str__(self) -> str:
        return f"{self.rundmail_id} → {self.konto_id}: {self.zustand}"


# OpenID-Connect-Anbieter (Issue #1206): eigene Modelle für django-oauth-toolkit, siehe apps/accounts/oidc/models.py
from .oidc.models import (  # noqa: E402
    OAuthAccessToken,
    OAuthApplication,
    OAuthClientAssertion,
    OAuthDeviceGrant,
    OAuthGrant,
    OAuthIDToken,
    OAuthRefreshToken,
    OAuthTokenUse,
)

__all__ = [
    "EmailVerificationToken",
    "LoginAttempt",
    "OAuthAccessToken",
    "OAuthApplication",
    "OAuthClientAssertion",
    "OAuthDeviceGrant",
    "OAuthGrant",
    "OAuthIDToken",
    "OAuthRefreshToken",
    "OAuthTokenUse",
    "Rundmail",
    "RundmailEmpfaenger",
    "SecurityAuditLog",
    "SecurityNotification",
    "TwoFactorDevice",
    "User",
    "UserManager",
    "UserSession",
    "WebAuthnCredential",
]
