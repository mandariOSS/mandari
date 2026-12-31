# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Tenant models for multi-organization support.

Implements a dual grouping system:
1. Party Hierarchy: Organizations can belong to a party structure
   (e.g., Volt Deutschland → Volt NRW → Volt Münster)
2. Regional Grouping: Organizations can be linked to an OParl Body
   (e.g., Stadt Münster has multiple faction organizations)

An organization can belong to BOTH hierarchies simultaneously,
enabling features like:
- Party-wide motion sharing (e.g., share with all Volt organizations)
- Regional collaboration (e.g., coalition work within a municipality)
"""

import hashlib
import uuid
from typing import Any, ClassVar

from django.conf import settings as django_settings
from django.core.validators import URLValidator, validate_email
from django.db import models
from django.utils.text import slugify

from apps.accounts import leerlauf
from apps.common.dateiverschluesselung import VerschluesseltesBildfeld
from apps.common.encryption import MandantenManager, encrypt_key, exclude_key_fields_from_save, generate_key
from apps.common.feldverschluesselung import (
    EindeutigVerschluesselt,
    Mandantenbezug,
    VerschluesseltesJSONFeld,
    VerschluesseltesTextfeld,
    erster_mit,
)
from apps.common.ki_anbieter import ANBIETER_VORLAGEN, auswahl_organisation
from apps.common.permissions import DEFAULT_ROLES, PERMISSIONS
from apps.common.tokens import HashedTokenMixin, unusable_token_hash

# Status einer Organisation aus Sicht der Provisioning-API v2. „gesperrt“ und „beendet“ schalten die
# Organisation ab (is_active=False); „beendet“ hält zusätzlich fest, dass der Vertrag geendet hat.
PROVISIONING_STATUS_ACTIVE = "aktiv"
PROVISIONING_STATUS_SUSPENDED = "gesperrt"
PROVISIONING_STATUS_ENDED = "beendet"
PROVISIONING_STATUS_CHOICES = [
    (PROVISIONING_STATUS_ACTIVE, "Aktiv"),
    (PROVISIONING_STATUS_SUSPENDED, "Gesperrt"),
    (PROVISIONING_STATUS_ENDED, "Beendet"),
]


class PartyGroup(models.Model):
    """
    Party hierarchy for grouping organizations.

    Represents a political party or umbrella organization at various levels:
    - Federal level (e.g., "Volt Deutschland")
    - State level (e.g., "Volt NRW")
    - Can be nested to any depth

    This is NOT the actual workspace (that's Organization).
    PartyGroup is only for hierarchical grouping.
    """

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)

    # Basic info
    name = models.CharField(max_length=200, verbose_name="Name")
    slug = models.SlugField(max_length=100, unique=True, verbose_name="URL-Slug")
    abbreviation = models.CharField(
        max_length=20,
        blank=True,
        default="",
        verbose_name="Kürzel",
        help_text="z.B. SPD, B90/Grüne, Volt",
    )
    description = models.TextField(blank=True, verbose_name="Beschreibung")

    # Hierarchy (self-referencing for nested structure)
    parent = models.ForeignKey(
        "self",
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name="children",
        verbose_name="Übergeordnete Gruppe",
    )

    # Branding (inherited by child organizations unless overridden)
    logo = models.ImageField(upload_to="parties/logos/", blank=True, null=True, verbose_name="Logo")
    primary_color = models.CharField(max_length=7, default="#6366f1", verbose_name="Primärfarbe")
    website = models.URLField(blank=True, verbose_name="Website")

    # Settings (inherited by children)
    settings = models.JSONField(default=dict, blank=True, verbose_name="Einstellungen")

    # Status
    is_active = models.BooleanField(default=True, verbose_name="Aktiv")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = "Parteigruppe"
        verbose_name_plural = "Parteigruppen"
        ordering = ["name"]

    def __str__(self):
        return self.name

    def save(self, *args, **kwargs):
        if not self.slug:
            self.slug = slugify(self.name)
        super().save(*args, **kwargs)

    @property
    def full_path(self) -> str:
        """Return the full hierarchical path (e.g., 'Volt > NRW > Münster')."""
        parts = [self.name]
        current = self.parent
        while current:
            parts.insert(0, current.name)
            current = current.parent
        return " > ".join(parts)

    @property
    def level(self) -> int:
        """Return the hierarchy level (0 = root)."""
        level = 0
        current = self.parent
        while current:
            level += 1
            current = current.parent
        return level

    def get_ancestors(self):
        """Return all ancestor groups (parent, grandparent, etc.)."""
        ancestors = []
        current = self.parent
        while current:
            ancestors.append(current)
            current = current.parent
        return ancestors

    def get_descendants(self):
        """Return all descendant groups (children, grandchildren, etc.)."""
        descendants = list(self.children.all())
        for child in self.children.all():
            descendants.extend(child.get_descendants())
        return descendants


def parteibaum() -> dict[Any, Any]:
    """Je Partei die Kennung der übergeordneten (``None`` an der Wurzel); eine Abfrage, die Tabelle ist klein."""
    return dict(PartyGroup.objects.values_list("pk", "parent_id"))


def partei_kette(partei_id: Any, baum: dict[Any, Any]) -> list[Any]:
    """Die Partei und alle übergeordneten, von unten nach oben (gegen Kreise im Baum geschützt)."""
    kette: list[Any] = []
    knoten = partei_id
    while knoten is not None and knoten not in kette:
        kette.append(knoten)
        knoten = baum.get(knoten)
    return kette


def partei_teilbaum(partei_id: Any, baum: dict[Any, Any]) -> set[Any]:
    """Die Partei und alle untergeordneten Parteien, in jeder Tiefe."""
    return {kennung for kennung in baum if partei_id in partei_kette(kennung, baum)}


class Organization(models.Model):
    """
    The actual tenant/workspace for a political organization.

    This is where users work - it has members, motions, meetings, etc.

    Organizations can optionally belong to:
    1. A PartyGroup (party hierarchy)
    2. An OParlBody (regional grouping)
    3. Both (most common for local political groups)
    """

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)

    # Basic info
    name = models.CharField(max_length=200, verbose_name="Name")
    slug = models.SlugField(max_length=100, unique=True, verbose_name="URL-Slug")
    # Inhalte der Organisation mit dem eigenen Mandantenschlüssel verschlüsselt (#1695); der Name bleibt Klartext
    # (Kundenname für Betrieb und Abrechnung)
    description = VerschluesseltesTextfeld(blank=True, verbose_name="Beschreibung")

    # === DUAL GROUPING ===

    # Partei (FK, Pflicht bei aktiven Organisationen).
    # Jede Organisation gehört genau EINER Partei an; das M2M `parties`
    # dient nur der Vernetzung (vertikaler/horizontaler Austausch).
    party_group = models.ForeignKey(
        PartyGroup,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="organizations",
        verbose_name="Partei",
        help_text="Partei, der die Organisation angehört (Pflicht bei aktiven Organisationen)",
    )

    # Parteizugehörigkeit bestätigt (Issue #1820): Die Partei kann aus der Buchung stammen, die die Kundin selbst
    # ausfüllt. Freigaben an die ganze Partei senden und empfangen deshalb nur Organisationen, deren Partei die
    # Plattform geprüft hat (mandari-Admin). Ändert sich ``party_group``, endet die Bestätigung (``save``).
    partei_bestaetigt_am = models.DateTimeField(
        null=True,
        blank=True,
        verbose_name="Partei bestätigt am",
        help_text="Gesetzt nur im mandari-Admin nach Prüfung; Voraussetzung für Freigaben an die ganze Partei.",
    )

    # Heimat-Kommune (FK, Pflicht bei aktiven Organisationen).
    # Jede Organisation gehört genau EINER Stadt/Kommune an; das M2M
    # `bodies` gewährt zusätzlichen RIS-Zugriff auf weitere Kommunen.
    body = models.ForeignKey(
        "insight_core.OParlBody",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="work_organizations",
        verbose_name="Stadt/Kommune",
        help_text="Heimat-Kommune der Organisation (Pflicht bei aktiven Organisationen)",
    )

    # Weitere Kommunen (M2M) — nur für RIS-Zugriff: eine Organisation kann
    # zusätzlich zur Heimat-Kommune weitere Ratsinformationssysteme einsehen.
    bodies = models.ManyToManyField(
        "insight_core.OParlBody",
        blank=True,
        related_name="linked_work_organizations",
        verbose_name="Weitere Kommunen (RIS-Zugriff)",
        help_text="Weitere OParl-Bodies, deren Ratsinformationen die Organisation einsehen kann",
    )

    # Partei-Zugehörigkeit (M2M) — eine Organisation kann einer oder
    # mehreren Parteien/Parteigruppen angehören. Mehrere Organisationen
    # können dieselbe Partei teilen (Basis für vertikalen Austausch:
    # gleiche Partei, verschiedene Kommunen — und horizontalen Austausch:
    # gleiche Kommune, verschiedene Parteien).
    parties = models.ManyToManyField(
        PartyGroup,
        blank=True,
        related_name="member_organizations",
        verbose_name="Parteien",
        help_text="Parteien/Parteigruppen, denen die Organisation angehört",
    )

    # Optional: specific OParl organizations (factions/committees)
    oparl_organizations = models.ManyToManyField(
        "insight_core.OParlOrganization",
        blank=True,
        related_name="work_organizations",
        verbose_name="OParl-Gremien",
        help_text="Verknüpfte Gremien im RIS (z.B. Fraktion, Ausschüsse)",
    )

    # === BRANDING ===

    # Verschlüsselt wie die Anhänge (#1695): ausgeliefert über ``work:organization_logo`` nur an Mitglieder
    logo = VerschluesseltesBildfeld(upload_to="organizations/logos/", blank=True, null=True, verbose_name="Logo")
    logo_schluessel = models.BinaryField(blank=True, null=True)
    primary_color = models.CharField(max_length=7, default="#6366f1", verbose_name="Primärfarbe")
    secondary_color = models.CharField(max_length=7, default="#8b5cf6", verbose_name="Sekundärfarbe")

    # === CONTACT ===

    contact_email = VerschluesseltesTextfeld(
        max_length=254, blank=True, verbose_name="Kontakt-E-Mail", einzeilig=True, validators=[validate_email]
    )
    contact_phone = VerschluesseltesTextfeld(max_length=50, blank=True, verbose_name="Telefon", einzeilig=True)
    website = VerschluesseltesTextfeld(
        max_length=200, blank=True, verbose_name="Website", einzeilig=True, validators=[URLValidator()]
    )
    address = VerschluesseltesTextfeld(blank=True, verbose_name="Adresse")

    # Administration contact for motion submissions
    administration_email = VerschluesseltesTextfeld(
        max_length=254,
        blank=True,
        verbose_name="Verwaltungs-E-Mail",
        help_text="Standard-E-Mail für Anträge an die Verwaltung",
        einzeilig=True,
        validators=[validate_email],
    )

    # Coalition configuration
    coalition_name = VerschluesseltesTextfeld(
        max_length=200,
        blank=True,
        verbose_name="Koalitionsname",
        help_text="z.B. 'Ampel', 'Rot-Grün'",
        einzeilig=True,
    )

    # === SMTP (for sending emails from org domain) ===

    # Eigene Absender-Adresse (Issue #65): Die Organisation entscheidet,
    # ob Fraktions-Mails über das eigene SMTP oder den mandari-Standard
    # laufen. SPF/DKIM der eigenen Domain verantwortet die Organisation.
    MAIL_SENDER_MODE_CHOICES = [
        ("mandari", "mandari-Standardversand"),
        ("smtp", "Eigenes SMTP der Organisation"),
    ]
    mail_sender_mode = models.CharField(
        max_length=10,
        choices=MAIL_SENDER_MODE_CHOICES,
        default="mandari",
        verbose_name="Versandweg",
        help_text="Fraktions-Mails über eigenes SMTP oder den mandari-Standard versenden",
    )
    smtp_fallback_to_mandari = models.BooleanField(
        default=True,
        verbose_name="Bei SMTP-Fehler auf mandari-Versand zurückfallen",
        help_text="Deaktiviert: Der Versand schlägt bei SMTP-Fehlern sichtbar fehl",
    )

    smtp_host = VerschluesseltesTextfeld(max_length=200, blank=True, einzeilig=True)
    smtp_port = models.PositiveIntegerField(default=587)
    smtp_username = VerschluesseltesTextfeld(max_length=200, blank=True, einzeilig=True)
    smtp_password_encrypted = models.BinaryField(blank=True, null=True)
    smtp_use_tls = models.BooleanField(default=True)
    smtp_from_email = VerschluesseltesTextfeld(max_length=254, blank=True, einzeilig=True, validators=[validate_email])
    smtp_from_name = VerschluesseltesTextfeld(max_length=200, blank=True, einzeilig=True)

    # === AI Provider Settings (Work DMS) ===
    # Eigene KI-Konfiguration der Organisation (Issue #950): wirkt nur mit eigenem Schlüssel und nur, wenn der
    # Host in KI_ERLAUBTE_HOSTS steht (apps.common.ki_anbieter.endpunkt_fuer_work); sonst gilt die Plattform.
    AI_PROVIDER_PLATFORM = ""

    ai_enabled = models.BooleanField(
        default=True,
        verbose_name="KI im DMS aktiviert",
        help_text="Erlaubt KI-Chat und KI-Aktionen im Dokumenten-Editor.",
    )
    ai_provider = models.CharField(
        max_length=20,
        # Als Aufruf: Eine neue Vorlage braucht keine Migration (Issue #1046)
        choices=auswahl_organisation,
        default=AI_PROVIDER_PLATFORM,
        blank=True,
        verbose_name="KI-Anbieter",
        help_text=(
            "Nur mit eigenem KI API Key: Vorlage oder eigener Endpunkt. Ohne eigenen Key gelten die "
            "KI-Einstellungen der Plattform."
        ),
    )
    ai_base_url = VerschluesseltesTextfeld(
        max_length=200,
        blank=True,
        verbose_name="KI API Base URL",
        help_text=(
            "Leer: Basis-URL der Vorlage. Beim eigenen Endpunkt Pflicht. Nur https, nur Hosts aus KI_ERLAUBTE_HOSTS."
        ),
        einzeilig=True,
        validators=[URLValidator()],
    )
    ai_anzeigename = VerschluesseltesTextfeld(
        max_length=100,
        blank=True,
        default="",
        db_default="",
        verbose_name="KI-Anzeigename",
        help_text="Name des Anbieters in Hinweisen. Leer: Name der Vorlage; beim eigenen Endpunkt Pflicht.",
        einzeilig=True,
    )
    ai_verarbeitungsort = VerschluesseltesTextfeld(
        max_length=200,
        blank=True,
        default="",
        db_default="",
        verbose_name="KI-Verarbeitungsort",
        help_text="Etwa: Rechenzentren in Deutschland (EU). Leer: Angabe der Vorlage; beim eigenen Endpunkt Pflicht.",
        einzeilig=True,
    )
    ai_model = VerschluesseltesTextfeld(
        max_length=100,
        default="openai/gpt-oss-120b",
        verbose_name="KI-Modell",
        help_text="Modellname beim gewählten Anbieter (nur mit eigenem KI API Key).",
        einzeilig=True,
    )
    ai_api_key_encrypted = models.BinaryField(
        blank=True,
        null=True,
        verbose_name="KI API Key (verschluesselt)",
        help_text="Wird tenant-spezifisch AES-256-GCM verschluesselt gespeichert.",
    )
    ai_token_limit_daily = models.PositiveIntegerField(
        default=250000,
        verbose_name="Token-Limit pro Tag",
    )
    ai_token_limit_weekly = models.PositiveIntegerField(
        default=1000000,
        verbose_name="Token-Limit pro Woche",
    )
    ai_token_limit_monthly = models.PositiveIntegerField(
        blank=True,
        null=True,
        default=None,
        verbose_name="Token-Limit pro Monat (abgelöst)",
        help_text=(
            "Nicht mehr verwendet: Seit Issue #1641 gilt das Monatskontingent in KI-Credits. Bleibt für ältere "
            "Images nach einem Rückfall."
        ),
    )
    ki_credits_monat = models.PositiveIntegerField(
        blank=True,
        null=True,
        default=None,
        verbose_name="KI-Credits pro Monat",
        help_text=(
            "Frei verfügbare KI-Credits je Kalendermonat. Leer = Standard aus den KI-Einstellungen, 0 = keine freien "
            "Credits (gekauftes Guthaben wirkt weiter). Abschalten: „KI im DMS aktiviert“."
        ),
    )

    # Speicherkontingent (apps/common/speicher.py, Issue #2076)
    speicher_gb = models.PositiveIntegerField(
        blank=True,
        null=True,
        default=None,
        verbose_name="Speicher in GB",
        help_text="Obergrenze für die Dateien der Organisation. Leer = Vorgabe der Installation, 0 = ohne Grenze.",
    )

    # === ENCRYPTION ===

    encryption_key = models.BinaryField(
        blank=True,
        null=True,
        editable=False,
        verbose_name="Verschlüsselungsschlüssel",
        help_text="Encrypted with master key, used for tenant data",
    )
    encryption_key_previous = models.BinaryField(
        blank=True,
        null=True,
        editable=False,
        verbose_name="Vorheriger Verschlüsselungsschlüssel",
        help_text="Nur während eines Schlüsselwechsels gesetzt, nur zum Lesen; mit dem Hauptschlüssel verschlüsselt",
    )

    # === SETTINGS ===

    settings = VerschluesseltesJSONFeld(default=dict, blank=True, verbose_name="Einstellungen")
    publish_protocols = models.BooleanField(
        default=False,
        verbose_name="Protokolle veröffentlichen",
        help_text=(
            "Expliziter Opt-in: genehmigte Fraktionsprotokolle erscheinen in der "
            "öffentlichen Protokollansicht des Bürgerportals (nur Ö-Teile)."
        ),
    )
    require_2fa = models.BooleanField(
        default=False,
        verbose_name="2FA erforderlich",
        help_text="Alle Mitglieder müssen 2FA aktivieren",
    )
    admin_idle_minutes = models.PositiveIntegerField(
        default=leerlauf.STANDARD_WORK,
        db_default=leerlauf.STANDARD_WORK,
        choices=leerlauf.AUSWAHL,
        verbose_name="Verwaltung abmelden nach",
        help_text="So lange ohne Eingabe bleiben Mitglieder mit Verwaltungsrechten angemeldet (Issue #1885)",
    )
    # Ohne Wirkung seit 0.16 (Issue #1773): Work hat nur noch ein Erscheinungsbild. Die Spalte bleibt bis 0.17, damit
    # ein Rückweg auf 0.15 (``deploy.sh rollback``) die Organisationen im gewohnten Erscheinungsbild zeigt.
    work_new_design = models.BooleanField(
        default=False,
        db_default=False,
        verbose_name="Neues Erscheinungsbild in Work",
        help_text=(
            "Schaltet für diese Organisation den neuen Rahmen von Work ein (Seitenleiste mit sechs Bereichen, "
            "Suche in der Kopfzeile, Leiste unten am Handy). Aus: bisheriger Rahmen. Daten ändern sich nicht."
        ),
    )

    # Papierkorb (Issue #1820): Gelöschte Dokumente werden so viele Tage nach dem Löschen endgültig gelöscht; leer =
    # nie. Neue Organisationen beginnen mit 30 Tagen, bestehende behalten „nie“ (Migration ohne Standardwert), bis
    # ihre Verwaltung es ändert. ``papierkorb_frist_seit``: Seit diesem Zeitpunkt gilt eine kürzere Frist; vorher
    # Gelöschtes bekommt die volle Frist ab dann (``apps.work.motions.papierkorb``).
    PAPIERKORB_FRISTEN = [(30, "30 Tage"), (90, "3 Monate")]
    papierkorb_tage = models.PositiveSmallIntegerField(
        null=True,
        blank=True,
        default=30,
        choices=PAPIERKORB_FRISTEN,
        verbose_name="Papierkorb automatisch leeren nach",
        help_text="Leer: nie automatisch löschen.",
    )
    papierkorb_frist_seit = models.DateTimeField(
        null=True,
        blank=True,
        verbose_name="Frist des Papierkorbs gilt seit",
    )

    # === SELF-REGISTRATION ===

    registration_enabled = models.BooleanField(
        default=False,
        verbose_name="Selbstregistrierung aktiviert",
        help_text="Nutzer können sich selbst für diese Organisation registrieren",
    )
    registration_email_domains = models.JSONField(
        default=list,
        blank=True,
        verbose_name="Erlaubte E-Mail-Domains",
        help_text='Liste von Domains, z.B. ["volt-muenster.de"]. Leer = alle erlaubt.',
    )
    registration_auto_approve = models.BooleanField(
        default=False,
        verbose_name="Automatische Freischaltung",
        help_text="Neue Mitglieder werden sofort freigeschaltet (ohne Admin-Bestätigung)",
    )
    registration_default_role = models.ForeignKey(
        "Role",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="default_for_registration",
        verbose_name="Standardrolle für Registrierungen",
        help_text="Rolle, die Selbstregistrierten automatisch zugewiesen wird",
    )

    # === STATUS ===

    # Owner is nullable for GDPR compliance:
    # - Admin can create organization structure without personal data
    # - First member to join via Work portal becomes owner
    # - This ensures personal data stays in Work, not Django Admin
    owner = models.ForeignKey(
        django_settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="owned_organizations",
        verbose_name="Eigentümer",
        help_text="Wird automatisch gesetzt wenn erste Person beitritt",
    )
    is_active = models.BooleanField(default=True, verbose_name="Aktiv")

    # SaaS/Hosting: gesetzt vom Billing-Portal über die Provisioning-API
    plan = models.CharField(
        max_length=50,
        default="community",
        verbose_name="Plan",
        help_text="Abo-Plan (community = selbst gehostet/kostenlos)",
    )
    billing_reference = models.CharField(
        max_length=100,
        blank=True,
        verbose_name="Billing-Referenz",
        help_text="Subscription-ID im Billing-Portal",
    )
    member_limit = models.PositiveIntegerField(
        null=True,
        blank=True,
        verbose_name="Mitglieder-Limit",
        help_text="Maximale aktive Mitglieder laut Plan (leer = unbegrenzt). Gäste zählen nicht mit.",
    )
    guest_limit = models.PositiveIntegerField(
        default=25,
        verbose_name="Gast-Limit",
        help_text="Maximale aktive Gast-Zugänge (Standard 25, per Addon erweiterbar)",
    )

    # Provisioning-API v2 (deklarativ, Issue #1132): Kennung der Bereitstellung im aufrufenden System und
    # der dort zuletzt gesetzte Status. Alle Felder nullbar, damit ein älteres Image nach einem Rückfall
    # weiter Organisationen anlegen kann. „beendet“ sperrt nur, Daten bleiben vollständig erhalten.
    provisioning_ref = models.CharField(
        max_length=64,
        unique=True,
        null=True,
        blank=True,
        verbose_name="Bereitstellungs-Referenz",
        help_text="Externe Kennung der Bereitstellung (Provisioning-API v2); leer = nicht verknüpft",
    )
    provisioning_status = models.CharField(
        max_length=20,
        choices=PROVISIONING_STATUS_CHOICES,
        null=True,
        blank=True,
        verbose_name="Bereitstellungs-Status",
        help_text="Zuletzt über die Provisioning-API v2 gesetzter Status (leer = nie gesetzt)",
    )
    provisioning_status_changed_at = models.DateTimeField(
        null=True,
        blank=True,
        verbose_name="Bereitstellungs-Status geändert am",
    )

    # Demo-Organisation mit Laufzeit (Issue #1406): Die Laufzeit beginnt mit der ersten angenommenen
    # Einladung; danach sperrt der Zeitplan ``demo_ablauf`` die Organisation, die Daten bleiben erhalten.
    demo_laufzeit_tage = models.PositiveSmallIntegerField(
        null=True,
        blank=True,
        verbose_name="Demo-Laufzeit (Tage)",
        help_text="Demo-Organisation: Zugang endet so viele Tage nach der ersten angenommenen Einladung "
        "(leer = keine Demo)",
    )
    demo_endet_am = models.DateTimeField(
        null=True,
        blank=True,
        verbose_name="Demo endet am",
        help_text="Wird bei der ersten angenommenen Einladung gesetzt. Danach ist die Organisation gesperrt, "
        "die Anmeldung zeigt „Demozeit abgelaufen“. Verlängern: Datum verschieben und Organisation aktivieren.",
    )
    # Erinnerung an die Löschung einer gesperrten Demo (Issue #1575): kleinste schon verschickte Stufe in Stunden vor
    # der Löschung (168 = 7 Tage, 24), jede höchstens einmal. Das Sperren setzt sie zurück.
    demo_erinnert_stunden = models.PositiveSmallIntegerField(
        null=True,
        blank=True,
        verbose_name="Erinnerung an die Löschung verschickt (Stunden vorher)",
    )

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    #: bulk_create legt wie save() den eigenen Schlüssel an
    objects = MandantenManager()

    class Meta:
        verbose_name = "Organisation"
        verbose_name_plural = "Organisationen"
        ordering = ["name"]

    def __str__(self):
        return self.name

    def save(self, *args: Any, **kwargs: Any) -> None:
        if not self.slug:
            self.slug = slugify(self.name)
        if self._state.adding and not self.encryption_key:
            # Eigene Felder sind mit dem eigenen Schlüssel verschlüsselt (#1695): eine neue Organisation bringt ihn mit
            self.encryption_key = encrypt_key(generate_key())
        allgemein = not self._state.adding and kwargs.get("update_fields") is None and not kwargs.get("force_insert")
        self._bestaetigung_pruefen(kwargs)
        # Schlüsselspalten nie über ein allgemeines save() zurückschreiben (Schlüsselwechsel)
        kwargs = exclude_key_fields_from_save(self, kwargs)
        if allgemein:
            # Bestätigung der Partei und Frist des Papierkorbs ebenso wenig (Issue #1820): Eine vorher geladene Instanz
            # stellte sonst eine widerrufene Bestätigung wieder her oder eine inzwischen geänderte Frist zurück. Sie
            # ändern nur die ausdrücklichen Übergänge (``partei_bestaetigen``, ``partei_bestaetigung_beenden``,
            # ``papierkorb_frist_setzen``) oder gezielte ``update_fields``.
            gesetzt = self._ausdruecklich_gesetzt()
            kwargs["update_fields"] = [
                feld for feld in kwargs["update_fields"] if feld not in self.GESCHUETZTE_FELDER or feld in gesetzt
            ]
        try:
            super().save(*args, **kwargs)
        finally:
            self._ausdruecklich_gesetzt().clear()
            self._partei_bestaetigung_beendet = False

    #: Felder, die ein allgemeines ``save()`` nur nach einem ausdrücklichen Übergang schreibt (Issue #1820)
    GESCHUETZTE_FELDER: ClassVar[frozenset[str]] = frozenset(
        {"partei_bestaetigt_am", "papierkorb_tage", "papierkorb_frist_seit"}
    )

    def _ausdruecklich_gesetzt(self) -> set[str]:
        """Geschützte Felder, die ein ausdrücklicher Übergang seit dem letzten Speichern gesetzt hat."""
        gesetzt: set[str] = self.__dict__.setdefault("_ausdruecklich_gesetzte_felder", set())
        return gesetzt

    def partei_bestaetigen(self, jetzt: Any) -> None:
        """Partei als von der Plattform geprüft bestätigen (nur mandari-Admin, Issue #1820), ohne zu speichern."""
        self.partei_bestaetigt_am = jetzt
        self._ausdruecklich_gesetzt().add("partei_bestaetigt_am")

    def partei_bestaetigung_beenden(self) -> None:
        """Bestätigung der Partei aufheben, ohne zu speichern; Freigaben an die Partei wirken dann nicht mehr."""
        self.partei_bestaetigt_am = None
        self._ausdruecklich_gesetzt().add("partei_bestaetigt_am")
        # Für Work: Offene Bearbeitungen über Freigaben an die Partei prüfen ihren Zugriff neu
        self._partei_bestaetigung_beendet = True

    def _bestaetigung_pruefen(self, kwargs: dict[str, Any]) -> None:
        """
        Eine neue Partei ist nicht geprüft: Ändert sich ``party_group``, endet die Bestätigung (Issue #1820), gleich
        über welchen Weg (Admin, Bereitstellung aus dem ERP). Nur eine im selben Schritt ausdrücklich gesetzte
        Bestätigung (``partei_bestaetigen``, der Haken im Admin) gilt für die neue Partei; bei einem Parteiwechsel wird
        die Bestätigung immer mitgeschrieben. Endet eine Bestätigung (Wechsel der bisher bestätigten Partei oder
        Widerruf, auch über gezielte ``update_fields``), prüfen offene Bearbeitungen über ihre Freigaben ihren Zugriff
        neu (``_partei_bestaetigung_beendet``).
        """
        if self._state.adding:
            return
        felder = kwargs.get("update_fields")
        gesetzt = self._ausdruecklich_gesetzt()
        schreibt_partei = felder is None or bool({"party_group", "party_group_id"} & set(felder))
        schreibt_bestaetigung = "partei_bestaetigt_am" in (gesetzt if felder is None else set(felder))
        if not (schreibt_partei or schreibt_bestaetigung):
            return
        bisher = type(self).objects.filter(pk=self.pk).values_list("party_group_id", "partei_bestaetigt_am").first()
        if bisher is None:
            return
        partei_neu = schreibt_partei and bisher[0] != self.party_group_id
        if partei_neu:
            if "partei_bestaetigt_am" not in gesetzt:
                self.partei_bestaetigung_beenden()
            if felder is not None and "partei_bestaetigt_am" not in felder:
                kwargs["update_fields"] = [*felder, "partei_bestaetigt_am"]
            schreibt_bestaetigung = True
        widerrufen = schreibt_bestaetigung and self.partei_bestaetigt_am is None
        # Für Work: Auch bei neu bestätigter Partei enden die Freigaben über die bisherige
        self._partei_bestaetigung_beendet = bisher[1] is not None and (partei_neu or widerrufen)

    def papierkorb_frist_setzen(self, tage: int | None, jetzt: Any) -> bool:
        """
        Frist des Papierkorbs ändern (Issue #1820), ohne zu speichern; ``False``, wenn sie schon gilt. Wird sie kürzer
        (oder von „nie“ zu einer Frist), gilt sie ab ``jetzt``: Was schon im Papierkorb liegt, bekommt die volle neue
        Frist ab der Änderung, nichts verschwindet sofort (``papierkorb_frist_seit``). Gerechnet wird gegen den Stand
        der Instanz; wer gleichzeitige Änderungen fürchtet, lädt sie vorher unter Sperre.
        """
        bisher = self.papierkorb_tage
        if tage == bisher:
            return False
        if tage is not None and (bisher is None or tage < bisher):
            self.papierkorb_frist_seit = jetzt
        self.papierkorb_tage = tage
        self._ausdruecklich_gesetzt().update({"papierkorb_tage", "papierkorb_frist_seit"})
        return True

    @property
    def partei_bestaetigt(self) -> bool:
        """Partei gesetzt und von der Plattform bestätigt (Freigaben an die ganze Partei, Issue #1820)."""
        return bool(self.party_group_id and self.partei_bestaetigt_am)

    def clean(self) -> None:
        """
        Validierung der Pflicht-Zuordnungen.

        Jede aktive Organisation gehört genau EINER Stadt/Kommune (body)
        und EINER Partei (party_group) an. Die M2M-Felder (bodies/parties)
        sind nur Zusatz (RIS-Zugriff bzw. Vernetzung).
        """
        from django.core.exceptions import ValidationError

        super().clean()

        if self.is_active:
            errors = {}
            if not self.body_id:
                errors["body"] = "Aktive Organisationen benötigen eine Stadt/Kommune (Heimat-Kommune)."
            if not self.party_group_id:
                errors["party_group"] = "Aktive Organisationen benötigen eine Partei."
            if errors:
                raise ValidationError(errors)

    # === MITGLIEDER-/GAST-ZÄHLUNG ===

    def get_active_member_count(self) -> int:
        """Aktive reguläre Mitglieder (ohne Gäste) — zählen gegen member_limit."""
        return self.memberships.filter(is_active=True, is_guest=False).count()

    def get_active_guest_count(self) -> int:
        """Aktive Gast-Zugänge — zählen gegen guest_limit (nicht gegen member_limit)."""
        return self.memberships.filter(is_active=True, is_guest=True).count()

    def has_free_guest_slot(self) -> bool:
        """True, wenn noch ein Gast-Platz frei ist."""
        return self.get_active_guest_count() < self.guest_limit

    def has_free_member_slot(self, reserved: int = 0) -> bool:
        """
        True, wenn unter ``member_limit`` noch ein Platz frei ist (leer = unbegrenzt).

        ``reserved`` zählt zusätzlich belegte Plätze mit, etwa offene Einladungen. Bestehende
        Mitglieder über dem Limit bleiben unberührt; es kommen nur keine neuen hinzu.
        """
        if self.member_limit is None:
            return True
        return self.get_active_member_count() + reserved < self.member_limit

    # === MULTI-BODY / MULTI-PARTY HELPERS ===

    def get_all_bodies(self):
        """
        Alle verknüpften Kommunen (M2M `bodies` + primärer FK `body`).

        Dedupliziertes QuerySet — nutzbar für `body__in=...`-Filter. Gelesen wird über die eigenen Beziehungen
        (Modell der Beziehung `bodies`): Die Plattform importiert den RIS-Bestand nicht (Schichtenmodell).
        """
        kommunen = self.bodies.model
        q = models.Q(pk__in=self.bodies.values("pk"))
        if self.body_id:
            q |= models.Q(pk=self.body_id)
        return kommunen._default_manager.filter(q)

    @property
    def all_body_ids(self) -> list:
        """Liste aller verknüpften Body-UUIDs (für ES-terms-Queries)."""
        return list(self.get_all_bodies().values_list("id", flat=True))

    def get_primary_body(self):
        """Primäre Kommune (FK), Fallback: erste verknüpfte Kommune."""
        if self.body_id:
            return self.body
        return self.get_all_bodies().order_by("name").first()

    @property
    def has_multiple_bodies(self) -> bool:
        return self.get_all_bodies().count() > 1

    def get_all_parties(self):
        """
        Alle Parteien (M2M `parties` + primärer FK `party_group`).

        Dedupliziertes QuerySet.
        """
        q = models.Q(pk__in=self.parties.values("pk"))
        if self.party_group_id:
            q |= models.Q(pk=self.party_group_id)
        return PartyGroup.objects.filter(q)

    def is_email_allowed_for_registration(self, email: str) -> bool:
        """Prüft ob eine E-Mail-Adresse für Selbstregistrierung zugelassen ist."""
        if not self.registration_enabled:
            return False
        domains = self.registration_email_domains
        if not domains:
            return True  # Keine Einschränkung
        email_domain = email.rsplit("@", 1)[-1].lower()
        return email_domain in [d.lower().strip() for d in domains]

    @property
    def effective_primary_color(self) -> str:
        """Get primary color (inherit from party if not set)."""
        if self.primary_color and self.primary_color != "#6366f1":
            return self.primary_color
        if self.party_group:
            return self.party_group.primary_color
        return self.primary_color

    @property
    def effective_logo(self):
        """Get logo (inherit from party if not set)."""
        if self.logo:
            return self.logo
        if self.party_group and self.party_group.logo:
            return self.party_group.logo
        return None

    @property
    def logo_url(self) -> str:
        """
        Adresse des eigenen Logos: Es liegt verschlüsselt im Speicher, ausgeliefert wird es entschlüsselt über
        ``work:organization_logo`` und nur an Mitglieder. Der Zusatz ``?v=`` wechselt mit jedem Hochladen
        (Zwischenspeicher im Browser).
        """
        if not self.logo:
            return ""
        from django.urls import reverse

        # Der eingepackte Datenschlüssel ist je Hochladen neu (der Dateiname kann gleich bleiben)
        fassung = hashlib.sha256(bytes(self.logo_schluessel or b"") + str(self.logo.name).encode()).hexdigest()[:12]
        return f"{reverse('work:organization_logo', kwargs={'org_slug': self.slug})}?v={fassung}"

    @property
    def effective_logo_url(self) -> str:
        """Adresse des eigenen Logos oder, ohne eigenes, des Logos der Partei (Plattform, nicht verschlüsselt)."""
        if self.logo:
            return self.logo_url
        if self.party_group and self.party_group.logo:
            return str(self.party_group.logo.url)
        return ""

    def get_encryption_organization(self):
        """Required for EncryptionMixin compatibility."""
        return self

    def set_smtp_password(self, password: str):
        """
        Encrypt and store SMTP password.

        Security: Uses tenant-specific AES-256-GCM encryption.
        """
        from apps.common.encryption import TenantEncryption

        if not password:
            self.smtp_password_encrypted = None
            return

        encryption = TenantEncryption(self)
        self.smtp_password_encrypted = encryption.encrypt(password)

    def get_smtp_password(self) -> str:
        """
        Decrypt and return SMTP password.

        Security: Uses tenant-specific AES-256-GCM encryption.
        """
        from apps.common.encryption import TenantEncryption

        if not self.smtp_password_encrypted:
            return ""

        encryption = TenantEncryption(self)
        return encryption.decrypt(self.smtp_password_encrypted)

    def set_ai_api_key(self, api_key: str):
        """Encrypt and store organization-specific AI API key."""
        from apps.common.encryption import TenantEncryption

        if not api_key:
            self.ai_api_key_encrypted = None
            return

        encryption = TenantEncryption(self)
        self.ai_api_key_encrypted = encryption.encrypt(api_key)

    def get_ai_api_key(self) -> str:
        """Get decrypted organization-specific AI API key."""
        from apps.common.encryption import TenantEncryption

        if not self.ai_api_key_encrypted:
            return ""

        encryption = TenantEncryption(self)
        return encryption.decrypt(self.ai_api_key_encrypted)

    def get_effective_ai_base_url(self) -> str:
        """Eingetragene Basis-URL, sonst die der Vorlage, sonst leer (geprüft wird in ``ki_anbieter``)."""
        if self.ai_base_url:
            return self.ai_base_url
        vorlage = ANBIETER_VORLAGEN.get(self.ai_provider or "")
        return vorlage.basis_url if vorlage else ""


class Permission(models.Model):
    """
    Permission definition for role-based access control.

    Populated from apps.common.permissions.PERMISSIONS on migration.
    """

    codename = models.CharField(max_length=100, unique=True, primary_key=True, verbose_name="Code")
    name = models.CharField(max_length=200, verbose_name="Name")
    category = models.CharField(max_length=50, verbose_name="Kategorie")

    class Meta:
        verbose_name = "Berechtigung"
        verbose_name_plural = "Berechtigungen"
        ordering = ["category", "codename"]

    def __str__(self):
        return f"{self.name} ({self.codename})"

    @classmethod
    def sync_permissions(cls):
        """Synchronize permissions from PERMISSIONS dict."""
        for codename, name in PERMISSIONS.items():
            category = codename.split(".")[0]
            cls.objects.update_or_create(codename=codename, defaults={"name": name, "category": category})


class Role(EindeutigVerschluesselt, Mandantenbezug, models.Model):
    """
    Role with permissions for an organization.

    Roles are organization-specific, but default roles are created
    for each new organization.
    """

    #: Weg zum Mandanten für die verschlüsselten Felder (apps/common/feldverschluesselung.py)
    mandanten_pfad = "organization"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    organization = models.ForeignKey(
        Organization, on_delete=models.CASCADE, related_name="roles", verbose_name="Organisation"
    )

    # Name und Beschreibung verschlüsselt (#1695): eindeutig je Organisation prüft der Befehl, sortiert wird im Speicher
    name = VerschluesseltesTextfeld(max_length=100, verbose_name="Name", einzeilig=True)
    #: Name je Organisation eindeutig (früher ``unique_together``; verglichen nach dem Entschlüsseln)
    eindeutig_verschluesselt = (("organization", "name"),)
    description = VerschluesseltesTextfeld(blank=True, verbose_name="Beschreibung")

    # Permissions
    permissions = models.ManyToManyField(Permission, blank=True, related_name="roles", verbose_name="Berechtigungen")
    is_admin = models.BooleanField(default=False, verbose_name="Administrator", help_text="Hat alle Berechtigungen")

    # Settings
    is_system_role = models.BooleanField(
        default=False, verbose_name="Systemrolle", help_text="Kann nicht gelöscht werden"
    )
    priority = models.PositiveIntegerField(
        default=50, verbose_name="Priorität", help_text="Höhere Priorität bei Konflikten"
    )
    require_2fa = models.BooleanField(default=False, verbose_name="2FA erforderlich")
    color = models.CharField(max_length=7, default="#6b7280", verbose_name="Farbe")

    # Timestamps
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = "Rolle"
        verbose_name_plural = "Rollen"
        ordering = ["-priority", "created_at"]

    def __str__(self):
        return f"{self.name} ({self.organization.name})"

    @classmethod
    def create_default_roles(cls, organization):
        """
        Create default roles for a new organization.

        Uses the DEFAULT_ROLES from apps.common.permissions which define
        the standard faction roles (Vorsitz, Mitglied, Sachkundige, etc.).
        """
        created_roles = []

        for _role_key, role_config in DEFAULT_ROLES.items():
            # Check if role already exists
            existing = erster_mit(cls.objects.filter(organization=organization), "name", role_config["name"])

            if existing:
                # Update existing role
                existing.description = role_config.get("description", "")
                existing.is_system_role = role_config.get("is_system_role", False)
                existing.is_admin = role_config.get("is_admin", False)
                existing.priority = role_config.get("priority", 50)
                existing.color = role_config.get("color", "#6b7280")
                existing.save()

                # Update permissions
                permission_codes = role_config.get("permissions", [])
                permissions = Permission.objects.filter(codename__in=permission_codes)
                existing.permissions.set(permissions)
                created_roles.append(existing)
            else:
                # Create new role
                role = cls.objects.create(
                    organization=organization,
                    name=role_config["name"],
                    description=role_config.get("description", ""),
                    is_system_role=role_config.get("is_system_role", False),
                    is_admin=role_config.get("is_admin", False),
                    priority=role_config.get("priority", 50),
                    color=role_config.get("color", "#6b7280"),
                )

                # Add permissions
                permission_codes = role_config.get("permissions", [])
                permissions = Permission.objects.filter(codename__in=permission_codes)
                role.permissions.set(permissions)
                created_roles.append(role)

        return created_roles

    @classmethod
    def get_default_definition(cls, name: str) -> dict | None:
        """Standard-Rollen-Definition (aus DEFAULT_ROLES) zu einem Rollennamen."""
        for role_config in DEFAULT_ROLES.values():
            if role_config["name"] == name:
                return role_config
        return None

    @property
    def has_default_definition(self) -> bool:
        """True, wenn der Rollenname einer Standard-Rolle entspricht (Template-freundlich)."""
        return Role.get_default_definition(self.name) is not None

    def reset_to_default(self) -> bool:
        """
        Setzt diese Rolle auf ihre Standard-Definition (setup_roles) zurück.

        Nur möglich für Rollen, deren Name einer Standard-Rolle entspricht.
        Returns False, wenn keine Standard-Definition existiert.
        """
        role_config = Role.get_default_definition(self.name)
        if role_config is None:
            return False

        self.description = role_config.get("description", "")
        self.is_system_role = role_config.get("is_system_role", False)
        self.is_admin = role_config.get("is_admin", False)
        self.priority = role_config.get("priority", 50)
        self.color = role_config.get("color", "#6b7280")
        self.save()

        permission_codes = role_config.get("permissions", [])
        permissions = Permission.objects.filter(codename__in=permission_codes)
        self.permissions.set(permissions)
        return True

    @classmethod
    def restore_missing_default_roles(cls, organization) -> list:
        """
        Legt fehlende Standard-Rollen für eine Organisation an.

        Bestehende Rollen (auch angepasste) bleiben unverändert —
        anders als create_default_roles(), das Bestand überschreibt.
        """
        created_roles = []
        for role_config in DEFAULT_ROLES.values():
            if erster_mit(cls.objects.filter(organization=organization), "name", role_config["name"]) is not None:
                continue
            role = cls.objects.create(
                organization=organization,
                name=role_config["name"],
                description=role_config.get("description", ""),
                is_system_role=role_config.get("is_system_role", False),
                is_admin=role_config.get("is_admin", False),
                priority=role_config.get("priority", 50),
                color=role_config.get("color", "#6b7280"),
            )
            permission_codes = role_config.get("permissions", [])
            permissions = Permission.objects.filter(codename__in=permission_codes)
            role.permissions.set(permissions)
            created_roles.append(role)
        return created_roles


class Topic(EindeutigVerschluesselt, Mandantenbezug, models.Model):
    """
    Themenkatalog einer Organisation.

    Themen werden Dokumenten (work.Motion.topics) zugeordnet und von
    Mitgliedern als Fachgebiete (Membership.expertise_topics) gewählt.
    Lebt in tenants, da sowohl Membership als auch die work-App darauf
    zugreifen und work bereits von tenants abhängt (keine neue
    App-Abhängigkeit in Gegenrichtung).
    """

    COLOR_CHOICES = [
        ("red", "Rot"),
        ("orange", "Orange"),
        ("amber", "Gelb"),
        ("green", "Grün"),
        ("teal", "Türkis"),
        ("blue", "Blau"),
        ("indigo", "Indigo"),
        ("purple", "Lila"),
        ("pink", "Rosa"),
        ("gray", "Grau"),
    ]

    # Rotations-Palette für automatisch angelegte Themen (Datenmigration, get_or_create)
    COLOR_PALETTE = ["blue", "green", "amber", "purple", "teal", "pink", "orange", "indigo"]

    #: Weg zum Mandanten für die verschlüsselten Felder (apps/common/feldverschluesselung.py)
    mandanten_pfad = "organization"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    organization = models.ForeignKey(
        Organization,
        on_delete=models.CASCADE,
        related_name="topics",
        verbose_name="Organisation",
    )
    # Name verschlüsselt (#1695): eindeutig je Organisation prüft der Befehl, sortiert wird nach ``sort_order``
    name = VerschluesseltesTextfeld(max_length=100, verbose_name="Name", einzeilig=True)
    #: Name je Organisation eindeutig (früher ``unique_together``; verglichen nach dem Entschlüsseln)
    eindeutig_verschluesselt = (("organization", "name"),)
    color = models.CharField(max_length=20, choices=COLOR_CHOICES, default="blue", verbose_name="Farbe")
    sort_order = models.IntegerField(default=0, verbose_name="Sortierung")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = "Thema"
        verbose_name_plural = "Themen"
        ordering = ["sort_order", "created_at"]

    def __str__(self):
        return self.name


class Membership(models.Model):
    """
    User membership in an organization.

    Links users to organizations with role-based permissions.
    A user can be a member of multiple organizations.
    """

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)

    user = models.ForeignKey(
        django_settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="memberships",
        verbose_name="Benutzer",
    )
    organization = models.ForeignKey(
        Organization,
        on_delete=models.CASCADE,
        related_name="memberships",
        verbose_name="Organisation",
    )

    # Roles (multiple roles possible)
    roles = models.ManyToManyField(Role, blank=True, related_name="memberships", verbose_name="Rollen")

    # Individual permissions (in addition to role permissions)
    individual_permissions = models.ManyToManyField(
        Permission,
        blank=True,
        related_name="individual_memberships",
        verbose_name="Individuelle Berechtigungen",
        help_text="Zusätzlich zu Rollenberechtigungen",
    )

    # Denied permissions (override role permissions)
    denied_permissions = models.ManyToManyField(
        Permission,
        blank=True,
        related_name="denied_memberships",
        verbose_name="Verweigerte Berechtigungen",
        help_text="Explizit verweigert, auch wenn Rolle sie hat",
    )

    # Optional link to OParl person
    oparl_person = models.ForeignKey(
        "insight_core.OParlPerson",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="work_memberships",
        verbose_name="OParl-Person",
        help_text="Verknüpfung zur Person im RIS",
    )

    # Assigned OParl committees/organizations (Gremien)
    # Determines which meetings appear in "Meine Sitzungen"
    oparl_committees = models.ManyToManyField(
        "insight_core.OParlOrganization",
        blank=True,
        related_name="work_memberships",
        verbose_name="Zugewiesene Gremien",
        help_text="OParl-Gremien deren Sitzungen angezeigt werden",
    )

    # Personally followed OParl committees ("Meine Gremien")
    # Freely editable by the member (unlike oparl_committees, which is
    # admin-assigned). Used to personalize dashboard meeting/document lists.
    followed_organizations = models.ManyToManyField(
        "insight_core.OParlOrganization",
        blank=True,
        related_name="following_memberships",
        verbose_name="Meine Gremien",
        help_text="Vom Mitglied selbst gewählte Gremien für personalisierte Ansichten",
    )

    # Fachgebiete: Themen, in denen das Mitglied Kompetenz hat.
    # Vom Mitglied selbst im Profil wählbar, zusätzlich von Admins in der
    # Mitgliederverwaltung pflegbar. Grundlage der "Kompetenz im Thema"-Kachel.
    expertise_topics = models.ManyToManyField(
        Topic,
        blank=True,
        related_name="experts",
        verbose_name="Fachgebiete",
        help_text="Themen, in denen dieses Mitglied Fachwissen hat",
    )

    # Status
    is_active = models.BooleanField(default=True, verbose_name="Aktiv")
    is_guest = models.BooleanField(
        default=False,
        verbose_name="Gast",
        help_text=(
            "Gast-Zugang: sieht ausschließlich explizit freigegebene Dokumente, "
            "hat keine Rollen und keine Berechtigungen. Zählt gegen das Gast-Limit."
        ),
    )
    is_sworn_in = models.BooleanField(
        default=False,
        verbose_name="Vereidigt",
        help_text="Zugang zu nicht-öffentlichen Inhalten nach Verpflichtungserklärung",
    )

    # Timestamps
    joined_at = models.DateTimeField(auto_now_add=True, verbose_name="Beigetreten")
    updated_at = models.DateTimeField(auto_now=True)

    # Invitation tracking
    invited_by = models.ForeignKey(
        django_settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="sent_invitations",
        verbose_name="Eingeladen von",
    )
    invitation_accepted_at = models.DateTimeField(blank=True, null=True, verbose_name="Einladung angenommen")
    # Selbstregistrierung: gesetzt, solange eine bestätigte Anfrage auf Freischaltung wartet.
    # Unterscheidet offene Anfragen eindeutig von deaktivierten Mitgliedschaften.
    registration_requested_at = models.DateTimeField(blank=True, null=True, verbose_name="Registrierung angefragt")
    # Auslauf „Nur Lesen, Löschung nach 30 Tagen“ (Issue #1237): gesetzt zusammen mit is_active=False. Bis dahin sieht
    # die Person in der Organisation nur die Auslauf-Seite mit ihrem Datenexport; der Lauf in
    # apps.work.organization.auslauf erinnert und löscht. Unterscheidet den Auslauf von „deaktiviert“.
    deletion_scheduled_at = models.DateTimeField(blank=True, null=True, verbose_name="Löschung geplant am")
    # Kleinste Erinnerungsstufe (Tage vor der Löschung), die schon verschickt ist: jede Erinnerung höchstens einmal
    deletion_reminder_days = models.PositiveSmallIntegerField(
        blank=True, null=True, verbose_name="Erinnerung an die Löschung verschickt (Tage vorher)"
    )

    class Meta:
        verbose_name = "Mitgliedschaft"
        verbose_name_plural = "Mitgliedschaften"
        unique_together = ["user", "organization"]
        ordering = ["-joined_at"]

    def __str__(self):
        return f"{self.user.email} @ {self.organization.name}"

    @property
    def deletion_pending(self) -> bool:
        """Im Auslauf: nur noch Lesen der eigenen Daten, Löschung geplant (Issue #1237)."""
        return not self.is_active and self.deletion_scheduled_at is not None

    def save(self, *args: Any, **kwargs: Any) -> None:
        # Aktiv heißt: kein Auslauf (Issue #1237). Ein Löschdatum überdauert keine Reaktivierung, gleich auf welchem
        # Weg (Mitgliederverwaltung, Admin); sonst schaltete ein späteres Deaktivieren die alte Löschung wieder scharf.
        if self.is_active and (self.deletion_scheduled_at is not None or self.deletion_reminder_days is not None):
            self.deletion_scheduled_at = None
            self.deletion_reminder_days = None
            update_fields = kwargs.get("update_fields")
            if update_fields is not None:
                kwargs["update_fields"] = {*update_fields, "deletion_scheduled_at", "deletion_reminder_days"}
        super().save(*args, **kwargs)

    def clean(self):
        """
        Validate that roles belong to the same organization.

        Security: Prevents cross-organization role assignment.
        """
        from django.core.exceptions import ValidationError

        if self.pk:  # Only check for existing memberships
            if self.is_guest and self.roles.exists():
                raise ValidationError("Gast-Zugänge dürfen keine Rollen haben.")
            for role in self.roles.all():
                if role.organization_id != self.organization_id:
                    raise ValidationError(
                        f"Role '{role.name}' belongs to a different organization. "
                        "Roles must belong to the same organization as the membership."
                    )

    def has_permission(self, permission: str) -> bool:
        """
        Check if this membership has a specific permission.

        Uses the PermissionChecker for consistent permission evaluation.
        """
        # Ein Checker je Membership-Objekt: Rechte werden einmal je Anfrage geladen statt bei jeder
        # Prüfung erneut (Performance-Budgets); Änderungen an Rollen/Rechten leeren ihn (signals.py).
        checker = self.__dict__.get("_permission_checker")
        if checker is None:
            from apps.common.permissions import PermissionChecker

            checker = PermissionChecker(self)
            self.__dict__["_permission_checker"] = checker
        return bool(checker.has_permission(permission))


class UserInvitation(Mandantenbezug, HashedTokenMixin, models.Model):
    """
    Invitation for a user to join an organization.

    Used when inviting someone who may or may not have an account yet.

    Gespeichert wird nur der SHA-256-Hash des Tokens (apps/common/tokens.py); das Token steht einmal
    in der Einladungsmail. Erneutes Senden erzeugt einen neuen Link.
    """

    #: Weg zum Mandanten für die verschlüsselten Felder (apps/common/feldverschluesselung.py)
    mandanten_pfad = "organization"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)

    organization = models.ForeignKey(
        Organization,
        on_delete=models.CASCADE,
        related_name="invitations",
        verbose_name="Organisation",
    )

    # Invitation details; Adresse verschlüsselt (#1695): gesucht wird unter den offenen Einladungen nach dem Laden
    # (``mit_adresse``)
    email = VerschluesseltesTextfeld(max_length=254, verbose_name="E-Mail", einzeilig=True, validators=[validate_email])
    token = models.CharField(
        max_length=64, unique=True, default=unusable_token_hash, editable=False, verbose_name="Token (SHA-256)"
    )

    # Pre-assigned roles
    roles = models.ManyToManyField(Role, blank=True, related_name="invitations", verbose_name="Rollen")

    # Personal message
    message = VerschluesseltesTextfeld(
        blank=True,
        verbose_name="Nachricht",
        help_text="Persönliche Nachricht in der Einladungs-E-Mail",
    )

    # Status
    invited_by = models.ForeignKey(
        django_settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="created_invitations",
        verbose_name="Eingeladen von",
    )
    created_at = models.DateTimeField(auto_now_add=True)
    expires_at = models.DateTimeField(verbose_name="Gültig bis")
    accepted_at = models.DateTimeField(blank=True, null=True)
    accepted_by = models.ForeignKey(
        django_settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="accepted_invitations",
    )

    class Meta:
        verbose_name = "Einladung"
        verbose_name_plural = "Einladungen"
        ordering = ["-created_at"]

    def __str__(self):
        return f"Einladung für {self.email} zu {self.organization.name}"

    @property
    def is_valid(self) -> bool:
        """Check if invitation is still valid."""
        from django.utils import timezone

        return self.accepted_at is None and timezone.now() < self.expires_at

    @classmethod
    def create_for_organization(
        cls,
        organization,
        email: str,
        invited_by,
        roles=None,
        message: str = "",
        valid_days: int = 7,
    ):
        """
        Neue Einladung; das Token für den Link steht nur in ``plain_token`` (gespeichert wird der Hash).
        """
        from datetime import timedelta

        from django.utils import timezone

        invitation = cls(
            organization=organization,
            email=email.lower().strip(),
            invited_by=invited_by,
            message=message,
            expires_at=timezone.now() + timedelta(days=valid_days),
        )
        invitation.issue_token()
        invitation.save()

        if roles:
            # Security: Validate roles belong to the organization
            for role in roles:
                if role.organization_id != organization.id:
                    invitation.delete()
                    raise ValueError(f"Role '{role.name}' does not belong to organization '{organization.name}'")
            invitation.roles.set(roles)

        return invitation


class AdministrationContact(Mandantenbezug, models.Model):
    """
    Verwaltungs-E-Mail-Empfänger für Anträge/Änderungsanträge.

    Mehrere Empfänger pro Organisation möglich (z.B. Ratsbüro, OB-Büro).
    Anträge werden immer an alle hinterlegten Kontakte versendet.
    """

    #: Weg zum Mandanten für die verschlüsselten Felder (apps/common/feldverschluesselung.py)
    mandanten_pfad = "organization"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)

    organization = models.ForeignKey(
        "Organization",
        on_delete=models.CASCADE,
        related_name="administration_contacts",
        verbose_name="Organisation",
    )

    # Bezeichnung und Adresse verschlüsselt (#1695)
    label = VerschluesseltesTextfeld(
        max_length=200, verbose_name="Bezeichnung", help_text="z.B. Ratsbüro, OB-Büro", einzeilig=True
    )
    email = VerschluesseltesTextfeld(max_length=254, verbose_name="E-Mail", einzeilig=True, validators=[validate_email])
    order = models.IntegerField(default=0, verbose_name="Reihenfolge")

    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = "Verwaltungskontakt"
        verbose_name_plural = "Verwaltungskontakte"
        ordering = ["order", "created_at"]

    def __str__(self):
        return f"{self.label} <{self.email}>"


class CouncilParty(EindeutigVerschluesselt, Mandantenbezug, models.Model):
    """
    Council party/faction for coalition management.

    Represents a political party/faction in the local council.
    Used for sharing motions with coalition partners.
    """

    #: Weg zum Mandanten für die verschlüsselten Felder (apps/common/feldverschluesselung.py)
    mandanten_pfad = "organization"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)

    organization = models.ForeignKey(
        Organization,
        on_delete=models.CASCADE,
        related_name="council_parties",
        verbose_name="Organisation",
    )

    # Verschlüsselt (#1695): den eindeutigen Kurznamen prüft der Befehl, sortiert wird im Speicher
    name = VerschluesseltesTextfeld(max_length=200, verbose_name="Name", einzeilig=True)
    short_name = VerschluesseltesTextfeld(max_length=20, verbose_name="Kurzname", einzeilig=True)
    #: Kurzname je Organisation eindeutig (früher ``unique_together``; verglichen nach dem Entschlüsseln)
    eindeutig_verschluesselt = (("organization", "short_name"),)

    # Contact information
    email = VerschluesseltesTextfeld(
        max_length=254,
        blank=True,
        verbose_name="E-Mail",
        help_text="E-Mail für Antragsversand",
        einzeilig=True,
        validators=[validate_email],
    )
    contact_name = VerschluesseltesTextfeld(max_length=200, blank=True, verbose_name="Ansprechpartner", einzeilig=True)
    contact_phone = VerschluesseltesTextfeld(max_length=50, blank=True, verbose_name="Telefon", einzeilig=True)

    # Branding
    color = models.CharField(max_length=7, default="#6b7280", verbose_name="Farbe")

    # Coalition membership
    is_coalition_member = models.BooleanField(default=False, verbose_name="Koalitionspartner")
    coalition_order = models.IntegerField(default=0, verbose_name="Reihenfolge in Koalition")

    # Status
    is_active = models.BooleanField(default=True, verbose_name="Aktiv")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = "Ratsfraktion"
        verbose_name_plural = "Ratsfraktionen"
        ordering = ["coalition_order", "created_at"]

    def __str__(self):
        coalition = " (Koalition)" if self.is_coalition_member else ""
        return f"{self.name}{coalition}"
