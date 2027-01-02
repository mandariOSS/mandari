# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Security services for authentication and 2FA.

Provides:
- TOTP-based 2FA setup and verification
- Secure backup code generation
- Session management
- Password strength validation
"""

import base64
import hashlib
import hmac
import io
import json
import logging
import secrets
import struct
import time
from importlib import import_module
from typing import Any

from cryptography.fernet import InvalidToken, MultiFernet
from django.conf import settings
from django.contrib.auth import SESSION_KEY, update_session_auth_hash
from django.contrib.auth.password_validation import password_changed, validate_password
from django.core.cache import cache
from django.core.exceptions import ImproperlyConfigured, ValidationError
from django.db import transaction
from django.utils import timezone
from django.utils.crypto import constant_time_compare

from apps.common.audit_core import get_client_meta
from apps.common.encryption import (
    FERNET_PREFIX,
    TWO_FACTOR_PREFIX,
    two_factor_aes256,
    two_factor_aes_keys,
    two_factor_keys,
    two_factor_open,
    two_factor_seal,
)

from . import security_notifications
from .device_names import device_name
from .models import (
    LoginAttempt,
    TwoFactorDevice,
    User,
    UserSession,
)
from .signals import announce_sessions_ended

logger = logging.getLogger(__name__)


class TwoFactorService:
    """
    TOTP-based two-factor authentication service.

    Implements RFC 6238 TOTP with secure key encryption.
    """

    ISSUER_NAME = "Mandari Work"
    TOTP_DIGITS = 6
    TOTP_INTERVAL = 30  # seconds
    BACKUP_CODE_COUNT = 10
    BACKUP_CODE_LENGTH = 8

    def __init__(self) -> None:
        """
        Schlüssel für Secret und Backup-Codes aus dem Master-Key ableiten: für das Format mit AES-256-GCM
        (``_aes_keys``, der aktuelle zuerst) und für das bisherige Fernet-Format. Gelesen werden beide; welches
        geschrieben wird, sagt ``TWO_FACTOR_AES256`` (``apps.common.encryption.two_factor_aes256``).
        """
        self._fernet = self._build_fernet()
        self._aes_keys = two_factor_aes_keys()
        self._aes256 = bool(self._aes_keys) and two_factor_aes256()

    @staticmethod
    def _build_fernet() -> MultiFernet | None:
        """
        Zweckgebundener Fernet-Schlüssel aus ENCRYPTION_MASTER_KEY (Fallback: ENCRYPTION_KEY).

        Während eines Schlüsselwechsels liest der Bund zusätzlich mit den Schlüsseln aus
        ENCRYPTION_MASTER_KEY_PREVIOUS; verschlüsselt wird immer mit dem aktuellen.
        """
        return two_factor_keys()

    def _encrypt(self, data: str) -> bytes:
        """Verschlüsseln; ohne Schlüssel nur im DEBUG-Betrieb im Klartext."""
        if not self._fernet:
            if not settings.DEBUG:
                raise ImproperlyConfigured("ENCRYPTION_MASTER_KEY fehlt – 2FA-Daten können nicht verschlüsselt werden.")
            return data.encode()
        if self._aes256:
            return two_factor_seal(self._aes_keys[0], data.encode())
        return self._fernet.encrypt(data.encode())

    def _decrypt(self, data) -> str:
        """Entschlüsseln, in beiden Formaten; früher im Klartext gespeicherter Altbestand bleibt lesbar."""
        raw = bytes(data) if data is not None else b""
        if raw.startswith(TWO_FACTOR_PREFIX):
            klartext = two_factor_open(self._aes_keys, raw)
            return klartext.decode() if klartext is not None else ""
        if self._fernet:
            try:
                return self._fernet.decrypt(raw).decode()
            except InvalidToken:
                pass
        if raw.startswith(FERNET_PREFIX):
            # Fernet-Token, das kein Schlüssel öffnet: unlesbar, kein Klartext-Altbestand
            return ""
        try:
            return raw.decode()
        except UnicodeDecodeError:
            return ""

    def _is_encrypted(self, data) -> bool:
        """
        True, wenn die Daten so stehen, wie diese Installation schreibt. Mit ``TWO_FACTOR_AES256``: im Format mit
        AES-256-GCM (auch mit einem vorherigen Schlüssel, den Wechsel macht ``rotate_encryption``). Sonst: mit
        einem gültigen Schlüssel (auch einem vorherigen) entschlüsselbar, in einem der beiden Formate.
        """
        if not self._fernet or data is None:
            return False
        raw = bytes(data)
        if two_factor_open(self._aes_keys, raw) is not None:
            return True
        if self._aes256:
            return False
        try:
            self._fernet.decrypt(raw)
        except InvalidToken:
            return False
        return True

    def _reencrypt_legacy(self, device: TwoFactorDevice) -> None:
        """
        Altdaten beim nächsten erfolgreichen Einsatz umschreiben: im Klartext gespeicherte immer, mit
        ``TWO_FACTOR_AES256`` auch Werte im Fernet-Format. Ersetzt wird nur der eben gelesene Wert: Hat eine andere
        Anfrage inzwischen neue Backup-Codes gespeichert oder einen eingelöst, bleibt ihr Stand. Ein Wert, den kein
        Schlüssel öffnet, bleibt, wie er ist.
        """
        if not self._fernet:
            return
        for feld in ("secret_encrypted", "backup_codes_encrypted"):
            wert = getattr(device, feld)
            if not wert or self._is_encrypted(wert):
                continue
            klartext = self._decrypt(wert)
            if not klartext:
                continue
            neu = self._encrypt(klartext)
            if TwoFactorDevice.objects.filter(pk=device.pk, **{feld: bytes(wert)}).update(**{feld: neu}):
                setattr(device, feld, neu)

    def generate_secret(self) -> str:
        """Generate a new TOTP secret (base32 encoded)."""
        # Generate 160 bits of randomness
        random_bytes = secrets.token_bytes(20)
        # Base32 encode for TOTP compatibility
        return base64.b32encode(random_bytes).decode("ascii")

    def get_totp_uri(self, user, secret: str) -> str:
        """Generate otpauth:// URI for QR code scanning."""
        from urllib.parse import quote

        label = quote(user.email)
        issuer = quote(self.ISSUER_NAME)

        return (
            f"otpauth://totp/{issuer}:{label}"
            f"?secret={secret}"
            f"&issuer={issuer}"
            f"&algorithm=SHA1"
            f"&digits={self.TOTP_DIGITS}"
            f"&period={self.TOTP_INTERVAL}"
        )

    def generate_qr_code(self, uri: str) -> str | None:
        """QR-Code als base64-kodiertes PNG (reines Python via segno).

        Vorher stand hier ``import qrcode`` — das Paket ist keine Abhängigkeit des
        Projekts, der Import schlug also immer fehl und die Einrichtungsseite zeigte
        nie einen QR-Code, nur den Schlüssel zum Abtippen. Für QR-Codes nutzt mandari
        segno (siehe ``apps/work/faction/certificates.py``).

        ``None`` nur, wenn die Erzeugung scheitert; die Seite zeigt dann weiterhin den
        Schlüssel zur manuellen Eingabe, die Einrichtung bleibt also möglich.
        """
        try:
            import segno

            buffer = io.BytesIO()
            segno.make(uri, error="m").save(buffer, kind="png", scale=6, border=2)
            return base64.b64encode(buffer.getvalue()).decode("ascii")
        except Exception:
            logger.warning("QR-Code für die Zwei-Faktor-Einrichtung konnte nicht erzeugt werden")
            return None

    def _get_totp_code(self, secret: str, counter: int) -> str:
        """Generate TOTP code for a given counter value."""
        # Decode the base32 secret
        key = base64.b32decode(secret, casefold=True)

        # Pack counter as 8-byte big-endian
        counter_bytes = struct.pack(">Q", counter)

        # HMAC-SHA1
        hmac_hash = hmac.new(key, counter_bytes, hashlib.sha1).digest()

        # Dynamic truncation
        offset = hmac_hash[-1] & 0x0F
        code_int = struct.unpack(">I", hmac_hash[offset : offset + 4])[0]
        code_int &= 0x7FFFFFFF  # Remove sign bit

        # Get the specified number of digits
        code = code_int % (10**self.TOTP_DIGITS)

        return str(code).zfill(self.TOTP_DIGITS)

    def _matching_counter(self, secret: str, code: str, window: int = 1) -> int | None:
        """Zeitschritt, zu dem der Code passt, oder None (ohne gültiges Secret nie ein Treffer)."""
        if not secret:
            return None
        code = "".join((code or "").split())  # jeder Leerraum, auch Tabulator und geschütztes Leerzeichen
        if len(code) != self.TOTP_DIGITS or not code.isdigit():
            return None
        try:
            current_counter = int(time.time() // self.TOTP_INTERVAL)
            for offset in range(-window, window + 1):
                counter = current_counter + offset
                if hmac.compare_digest(code, self._get_totp_code(secret, counter)):
                    return counter
        except Exception:
            return None
        return None

    def verify_code(self, secret: str, code: str, window: int = 1) -> bool:
        """
        Verify a TOTP code.

        Args:
            secret: The base32-encoded TOTP secret
            code: The code to verify
            window: Number of intervals to check before/after current

        Returns:
            True if the code is valid
        """
        return self._matching_counter(secret, code, window) is not None

    def setup_2fa(self, user) -> dict:
        """
        Begin 2FA setup for a user.

        Returns dict with secret, QR code, and backup codes.
        """
        # Generate new secret
        secret = self.generate_secret()

        # Generate QR code
        uri = self.get_totp_uri(user, secret)
        qr_code = self.generate_qr_code(uri)

        # Generate backup codes
        backup_codes = self.generate_backup_codes()

        # Create or update the device (not confirmed yet)
        device, created = TwoFactorDevice.objects.update_or_create(
            user=user,
            defaults={
                "secret_encrypted": self._encrypt(secret),
                "backup_codes_encrypted": self._encrypt(json.dumps(backup_codes)),
                "is_confirmed": False,
                "is_active": True,
            },
        )

        return {
            "secret": secret,
            "qr_code": qr_code,
            "uri": uri,
            "backup_codes": backup_codes,
        }

    def confirm_2fa(self, user, code: str) -> bool:
        """
        Confirm 2FA setup by verifying initial code.

        Returns True if the code is valid and 2FA is now active.
        """
        try:
            device = user.totp_device
        except TwoFactorDevice.DoesNotExist:
            return False

        if device.is_confirmed:
            return False  # Already confirmed

        # Get the secret
        secret = self._decrypt(device.secret_encrypted)

        # Verify the code
        if self.verify_code(secret, code):
            device.is_confirmed = True
            device.confirmed_at = timezone.now()
            device.save()

            security_notifications.notify(
                user,
                security_notifications.TWO_FACTOR_ENABLED,
                "Zweiter Faktor eingerichtet",
                "Für dein Konto wurde die Anmeldung mit Authenticator-App (zweiter Faktor) eingerichtet.",
            )

            return True

        return False

    def verify_2fa(self, user, code: str) -> bool:
        """
        Verify a 2FA code during login.

        Also checks backup codes if TOTP fails.
        """
        try:
            device = user.totp_device
        except TwoFactorDevice.DoesNotExist:
            return False

        if not device.is_confirmed or not device.is_active:
            return False

        secret = self._decrypt(device.secret_encrypted)

        # Zuerst TOTP; jeder Zeitschritt ist je Nutzer nur einmal verwendbar (Replay-Schutz)
        counter = self._matching_counter(secret, code)
        if counter is not None:
            if not cache.add(f"accounts:2fa-used:{user.pk}:{counter}", True, timeout=self.TOTP_INTERVAL * 3):
                return False
            device.last_used_at = timezone.now()
            device.save(update_fields=["last_used_at"])
            self._reencrypt_legacy(device)
            return True

        # Danach Backup-Codes (jeweils einmalig)
        if self._use_backup_code(device, code):
            self._reencrypt_legacy(device)
            return True
        return False

    def _use_backup_code(self, device: TwoFactorDevice, code: str) -> bool:
        """
        Backup-Code einlösen: jeder Code genau einmal.

        Gelesen, gestrichen und gespeichert wird unter der Sperre der Zeile: Zwei gleichzeitige Anmeldungen mit
        demselben Code laufen nacheinander, die zweite findet ihn nicht mehr, und ein Speichern aus altem Lesestand
        schreibt keine neu erzeugte Liste zurück.
        """
        # Normalize code (remove dashes/spaces)
        code = self._normalize_backup_code(code)
        if not code:
            return False

        with transaction.atomic():
            locked = TwoFactorDevice.objects.select_for_update().filter(pk=device.pk).first()
            if locked is None or not locked.backup_codes_encrypted:
                return False
            try:
                codes = json.loads(self._decrypt(locked.backup_codes_encrypted))
            except (json.JSONDecodeError, Exception):
                return False

            for i, stored_code in enumerate(codes):
                if stored_code and hmac.compare_digest(code, self._normalize_backup_code(stored_code)):
                    # Mark code as used
                    codes[i] = None
                    locked.backup_codes_encrypted = self._encrypt(json.dumps(codes))
                    locked.last_used_at = timezone.now()
                    locked.save(update_fields=["backup_codes_encrypted", "last_used_at"])
                    # Das Objekt des Aufrufers trägt den neuen Stand (spätere Speicherungen schreiben ihn nicht zurück)
                    device.backup_codes_encrypted = locked.backup_codes_encrypted
                    device.last_used_at = locked.last_used_at
                    return True

        return False

    @staticmethod
    def _normalize_backup_code(code: str) -> str:
        """Backup-Codes werden mit Bindestrich ausgegeben – Vergleich ohne Trenner und Groß-/Kleinschreibung."""
        return (code or "").replace("-", "").replace(" ", "").strip().lower()

    def generate_backup_codes(self) -> list[str]:
        """Generate a list of backup codes."""
        codes = []
        for _ in range(self.BACKUP_CODE_COUNT):
            # Generate readable code with dashes
            code = secrets.token_hex(self.BACKUP_CODE_LENGTH // 2)
            formatted = f"{code[:4]}-{code[4:]}"
            codes.append(formatted)
        return codes

    def regenerate_backup_codes(self, user) -> list[str]:
        """Regenerate backup codes for a user."""
        try:
            device = user.totp_device
        except TwoFactorDevice.DoesNotExist:
            return []

        if not device.is_confirmed:
            return []

        codes = self.generate_backup_codes()
        with transaction.atomic():
            # Unter der Sperre der Zeile und nur dieses Feld: Eine gleichzeitige Anmeldung mit einem alten Code
            # wartet und findet danach die neue Liste
            locked = TwoFactorDevice.objects.select_for_update().filter(pk=device.pk).first()
            if locked is None or not locked.is_confirmed:
                return []
            locked.backup_codes_encrypted = self._encrypt(json.dumps(codes))
            locked.save(update_fields=["backup_codes_encrypted"])
        device.backup_codes_encrypted = locked.backup_codes_encrypted

        return codes

    def disable_2fa(self, user, *, except_current: str | None = None, request: Any = None) -> bool:
        """
        Authenticator-App samt Backup-Codes abschalten. Alle Sitzungen außer ``except_current`` (der, aus der
        abgeschaltet wird) enden damit: Sie stammen aus Anmeldungen mit dem alten Schutz (Issue #1885). Passkeys und
        Sicherheitsschlüssel bleiben (#1923): Sie hängen nicht mehr an der App und schützen die Anmeldung weiter;
        entfernt werden sie einzeln auf ihrer eigenen Seite.
        """
        from .oidc import audit as oidc_audit

        try:
            device = user.totp_device
        except TwoFactorDevice.DoesNotExist:
            return False
        # Gemeinsam oder gar nicht: Scheitert das Beenden der Sitzungen, bleibt der Faktor, und ein neuer Versuch
        # beendet sie dann (sonst fände er kein Gerät mehr und ließe die Sitzungen stehen)
        with transaction.atomic():
            device.delete()
            SessionService.end_sessions_after_security_event(
                user, by=oidc_audit.BY_PERSON, except_current=except_current, request=request
            )

        security_notifications.notify(
            user,
            security_notifications.TWO_FACTOR_DISABLED,
            "Zweiter Faktor abgeschaltet",
            "Für dein Konto wurde die Authenticator-App als zweiter Faktor abgeschaltet, alle anderen Sitzungen wurden "
            "beendet. Passkeys und Sicherheitsschlüssel deines Kontos bleiben bestehen.",
        )

        return True

    def is_active_secret(self, user, secret: str) -> bool:
        """Ist ``secret`` das Secret des bestätigten, aktiven Geräts des Kontos?"""
        try:
            device = user.totp_device
        except TwoFactorDevice.DoesNotExist:
            return False
        if not secret or not device.is_confirmed or not device.is_active:
            return False
        return constant_time_compare(self._decrypt(device.secret_encrypted), secret)

    def is_2fa_enabled(self, user) -> bool:
        """Check if a user has 2FA enabled."""
        try:
            device = user.totp_device
            return device.is_confirmed and device.is_active
        except TwoFactorDevice.DoesNotExist:
            return False


class SessionService:
    """Service for managing user sessions."""

    @classmethod
    def forget(cls, session_key: str | None) -> None:
        """Eintrag der Geräteliste zu einer Sitzung entfernen, die gleich endet (Abmelden, Demo abgelaufen)."""
        if session_key:
            UserSession.objects.filter(session_key=session_key).delete()

    @classmethod
    def get_user_sessions(cls, user):
        """Get all active sessions for a user."""
        return UserSession.objects.filter(user=user, expires_at__gt=timezone.now()).order_by("-last_activity")

    @classmethod
    def create_session(cls, user, request, session_key: str):
        """Record a new user session."""
        # Match expires_at to actual session expiry
        expiry_age = request.session.get_expiry_age()
        if expiry_age and expiry_age > 0:
            expires_at = timezone.now() + timezone.timedelta(seconds=expiry_age)
        else:
            # Browser-close sessions: default to 24h for display purposes
            expires_at = timezone.now() + timezone.timedelta(hours=24)

        ip_address, user_agent = get_client_meta(request)
        session, created = UserSession.objects.update_or_create(
            session_key=session_key,
            defaults={
                "user": user,
                "device_name": device_name(request),
                "user_agent": user_agent,
                "ip_address": ip_address,
                "expires_at": expires_at,
                "is_current": True,
            },
        )
        return session

    @classmethod
    def keep_session_after_password_change(cls, request, user) -> None:
        """
        Nach dem Passwortwechsel angemeldet bleiben, ohne dass die Sitzung aus der Geräteliste fällt.

        Django vergibt dabei einen neuen Sitzungsschlüssel. Der Eintrag der Geräteliste zieht auf ihn um, sonst
        ließe sich genau diese Sitzung später weder einzeln noch mit „Alle anderen Sitzungen beenden“ beenden.
        Die übrigen Sitzungen des Kontos gelten mit dem alten Passwort nicht mehr; sie enden hier sofort samt
        ihren Einträgen.
        """
        previous_key = request.session.session_key
        update_session_auth_hash(request, user)
        current_key = request.session.session_key
        if not current_key:
            return
        moved = 0
        if previous_key and previous_key != current_key:
            moved = UserSession.objects.filter(user=user, session_key=previous_key).update(session_key=current_key)
        if not moved and not UserSession.objects.filter(user=user, session_key=current_key).exists():
            cls.create_session(user, request, current_key)
        others = UserSession.objects.filter(user=user).exclude(session_key=current_key)
        for key in list(others.values_list("session_key", flat=True)):
            cls._end_django_session(key)
        others.delete()

    @staticmethod
    def _untracked_session_keys(user, known: set[str]) -> set[str]:
        """
        Laufende Sitzungen des Kontos, die in der Geräteliste fehlen.

        Betrifft Sitzungen, deren Schlüssel vor der Korrektur beim Passwortwechsel gewechselt hat, und Anmeldungen
        an der Geräteliste vorbei. Beide eingestellten Sitzungsspeicher (``db``, ``cached_db``) führen die Tabelle;
        mit einem anderen Speicher gibt es nichts zu durchsuchen.
        """
        if not settings.SESSION_ENGINE.endswith((".db", ".cached_db")):
            return set()
        from django.contrib.sessions.models import Session

        user_id = str(user.pk)
        found = set()
        for session in Session.objects.filter(expire_date__gt=timezone.now()).iterator(chunk_size=500):
            if session.session_key not in known and session.get_decoded().get(SESSION_KEY) == user_id:
                found.add(session.session_key)
        return found

    @staticmethod
    def _end_django_session(session_key: str) -> None:
        """Sitzung über den eingestellten Speicher löschen – bei ``cached_db`` auch aus dem Cache."""
        if session_key:
            import_module(settings.SESSION_ENGINE).SessionStore(session_key=session_key).delete()

    @classmethod
    def revoke_session(cls, user, session_key: str) -> bool:
        """Revoke a specific session."""
        try:
            session = UserSession.objects.get(user=user, session_key=session_key)

            # Delete Django session
            cls._end_django_session(session_key)

            session.delete()
            # Offene WebSocket-Verbindungen der Sitzung enden mit ihr
            announce_sessions_ended(user)

            security_notifications.notify(
                user,
                security_notifications.SESSION_REVOKED,
                "Sitzung beendet",
                "Eine deiner Sitzungen wurde beendet.",
            )

            return True
        except UserSession.DoesNotExist:
            return False

    @classmethod
    def revoke_all_sessions(cls, user, except_current: str = None, request=None):
        """
        Revoke all sessions for a user except optionally the current one.

        Auch die Zugänge verbundener Anwendungen (OpenID Connect) enden: Wer eine der Sitzungen zeitweise hatte,
        kann sich darüber Tokens geholt haben (Issue #1215).
        """
        from .oidc import audit as oidc_audit

        count = cls._end_sessions(user, except_current=except_current, request=request, by=oidc_audit.BY_PERSON)
        if count > 0:
            announce_sessions_ended(user)
            security_notifications.notify(
                user,
                security_notifications.SESSION_REVOKED,
                "Sitzungen beendet",
                f"{count} Sitzung(en) wurden beendet.",
            )

        return count

    @classmethod
    def end_sessions_after_security_event(
        cls, user: Any, *, by: str, except_current: str | None = None, request: Any = None
    ) -> int:
        """
        Nach einem Sicherheitsereignis enden alle Sitzungen des Kontos außer ``except_current`` (Issue #1885).

        Ereignisse: zweiter Faktor abgeschaltet oder zurückgesetzt, Passwort per Link neu gesetzt, Konto gesperrt.
        Mit den Sitzungen enden ihre offenen WebSocket-Verbindungen und die Zugänge verbundener Anwendungen; wer
        eine der Sitzungen hatte, soll das Ereignis nicht überstehen. ``by`` steht als Auslöser im Prüfprotokoll
        der Anwendungen. Eine eigene Meldung an die Person gibt es nicht, die zum Ereignis nennt das Ende.

        Die Verbindungen prüfen ihre Sitzung auch dann sofort nach, wenn hier keine zu finden war: Nach einem
        neuen Passwort gilt keine alte Sitzung mehr, auch nicht in einem Speicher ohne Tabelle.

        Returns: Anzahl der beendeten Sitzungen.
        """
        count = cls._end_sessions(user, except_current=except_current, request=request, by=by)
        announce_sessions_ended(user)
        return count

    @classmethod
    def _end_sessions(cls, user: Any, *, except_current: str | None, request: Any, by: str) -> int:
        """Sitzungen samt Einträgen der Geräteliste beenden und Anwendungszugänge widerrufen; liefert die Anzahl."""
        from .oidc import services as oidc_services

        sessions = UserSession.objects.filter(user=user)
        if except_current:
            sessions = sessions.exclude(session_key=except_current)

        keys = set(sessions.values_list("session_key", flat=True))
        # Auch Sitzungen ohne Eintrag in der Geräteliste enden: „alle“ heißt alle
        keys |= cls._untracked_session_keys(user, keys | ({except_current} if except_current else set()))
        for key in keys:
            cls._end_django_session(key)

        sessions.delete()
        oidc_services.revoke_all_for_user(request, user, by=by)
        return len(keys)


def revoke_oidc_after_password_change(request, user) -> int:
    """Nach Passwortwechsel oder -rücksetzung: alle Zugänge verbundener Anwendungen widerrufen (Issue #1215)."""
    from .oidc import audit as oidc_audit
    from .oidc import services as oidc_services

    return oidc_services.revoke_all_for_user(request, user, by=oidc_audit.BY_PASSWORD_CHANGE)


class PasswordService:
    """Service for password management."""

    MIN_LENGTH = 12  # wie MinimumLengthValidator in AUTH_PASSWORD_VALIDATORS
    REQUIRE_UPPERCASE = True
    REQUIRE_LOWERCASE = True
    REQUIRE_DIGIT = True
    REQUIRE_SPECIAL = False

    @classmethod
    def check_strength(cls, password: str) -> dict:
        """
        Check password strength.

        Returns dict with score (0-4), issues, and is_valid.
        """
        issues = []
        score = 0

        if len(password) < cls.MIN_LENGTH:
            issues.append(f"Mindestens {cls.MIN_LENGTH} Zeichen erforderlich")
        else:
            score += 1

        if len(password) >= 12:
            score += 1

        has_upper = any(c.isupper() for c in password)
        has_lower = any(c.islower() for c in password)
        has_digit = any(c.isdigit() for c in password)
        has_special = any(not c.isalnum() for c in password)

        if cls.REQUIRE_UPPERCASE and not has_upper:
            issues.append("Mindestens ein Großbuchstabe erforderlich")
        elif has_upper:
            score += 0.5

        if cls.REQUIRE_LOWERCASE and not has_lower:
            issues.append("Mindestens ein Kleinbuchstabe erforderlich")
        elif has_lower:
            score += 0.5

        if cls.REQUIRE_DIGIT and not has_digit:
            issues.append("Mindestens eine Zahl erforderlich")
        elif has_digit:
            score += 0.5

        if cls.REQUIRE_SPECIAL and not has_special:
            issues.append("Mindestens ein Sonderzeichen erforderlich")
        elif has_special:
            score += 0.5

        # Cap score at 4
        score = min(int(score), 4)

        return {
            "score": score,
            "issues": issues,
            "is_valid": len(issues) == 0,
            "strength_label": ["Sehr schwach", "Schwach", "Mittel", "Stark", "Sehr stark"][score],
        }

    @classmethod
    def change_password(cls, user, old_password: str, new_password: str, request=None) -> tuple[bool, str]:
        """
        Change user password.

        Verbundene Anwendungen (OpenID Connect) verlieren ihren Zugang und müssen die Person erneut fragen
        (Issue #1215).

        Returns (success, message).
        """
        # Verify old password
        if not user.check_password(old_password):
            return False, "Das aktuelle Passwort ist nicht korrekt."

        # Check new password strength
        strength = cls.check_strength(new_password)
        if not strength["is_valid"]:
            return False, "; ".join(strength["issues"])
        # Dieselbe Richtlinie wie bei Registrierung und Zurücksetzen (AUTH_PASSWORD_VALIDATORS)
        try:
            validate_password(new_password, user=user)
        except ValidationError as exc:
            return False, " ".join(exc.messages)

        # Nur das Passwort schreiben und nur, solange der gelesene Hash noch gilt. Das Konto stammt vom Beginn der
        # Anfrage: Ein vollständiges Speichern schriebe Sperre und Plattformrechte aus diesem Stand zurück, und ein
        # inzwischen geschriebener Wechsel oder ein Zurücksetzen per Link würde wieder aufgehoben.
        gelesen = user.password
        user.set_password(new_password)
        # Über das Modell, nicht type(user): Aus der Ansicht kommt request.user als SimpleLazyObject
        geschrieben = User.objects.filter(pk=user.pk, password=gelesen).update(password=user.password)
        if not geschrieben:
            user.password = gelesen
            user._password = None
            return False, "Das Passwort wurde inzwischen geändert. Bitte melde dich erneut an."
        # Wie AbstractBaseUser.save nach set_password: Prüfregeln über den Wechsel informieren
        password_changed(new_password, user)
        user._password = None
        revoke_oidc_after_password_change(request, user)
        # Mit dem alten Passwort gilt keine Sitzung mehr, also auch keine ihrer offenen WebSocket-Verbindungen
        announce_sessions_ended(user)

        security_notifications.notify(
            user,
            security_notifications.PASSWORD_CHANGED,
            "Passwort geändert",
            "Das Passwort deines Kontos wurde geändert.",
        )

        return True, "Passwort erfolgreich geändert."


# =============================================================================
# Anmeldung und Konto (Identitätsanbieter)
# =============================================================================
#
# Anmeldung, Registrierung, Bestätigung der E-Mail-Adresse und die Sicherheit des Kontos (Sitzungen, Schlüssel) gehören
# zum Identitätsanbieter der Installation und folgen dessen Abläufen (Formulare, Links per E-Mail, OpenID Connect),
# nicht der Befehlsschicht: Sie laufen vor oder ohne Anmeldung bzw. schützen sie (ADR „API-first ohne Ausnahme“,
# Abgrenzung). Geschrieben wird trotzdem nur hier, nie in Views (Kennzahl K9).


def record_login_attempt(email: str, ip_address: str | None, user_agent: str, *, success: bool) -> None:
    """Anmeldeversuch für die Sicherheitsüberwachung festhalten; scheitert das, scheitert die Anmeldung nicht."""
    from . import security_audit

    try:
        LoginAttempt.objects.create(
            email=security_audit.normalize_identifier(email),
            ip_address=ip_address,
            user_agent=user_agent[:500],
            was_successful=success,
            failure_reason="" if success else "invalid_credentials",
        )
    except Exception:  # noqa: BLE001 - Protokollieren darf die Anmeldung nie verhindern
        logger.warning("Anmeldeversuch nicht protokolliert", exc_info=True)


def confirm_email(user: Any) -> None:
    """E-Mail-Adresse als bestätigt vermerken (Link aus einer Mail von mandari eingelöst)."""
    if not user.email_verified:
        user.email_verified = True
        user.save(update_fields=["email_verified"])


def create_invited_account(form: Any) -> Any:
    """
    Konto aus dem Registrierungsformular einer Einladung anlegen. Der Einladungslink kam per E-Mail über mandari (nie
    über das SMTP der Organisation), die Adresse ist damit bestätigt.
    """
    with transaction.atomic():
        user = form.save()
        confirm_email(user)
    return user


def remove_security_key(credential: Any) -> None:
    """Sicherheitsschlüssel (WebAuthn) aus dem Konto entfernen; Passwort hat die View vorher geprüft."""
    credential.delete()
