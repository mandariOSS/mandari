# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Session RIS Models.

Implements the data model for the administrative RIS (Ratsinformationssystem).

Key concepts:
- SessionTenant: The administrative unit (Kommune/Verwaltung)
- All data is tenant-isolated using tenant_id foreign keys
- Sensitive data is encrypted using AES-256-GCM
- Models extend OParl entities with non-public fields

Security:
- Row-level security via tenant_id filtering
- Encrypted fields for non-public content
- Audit logging for all changes
"""

import re
import uuid
from collections.abc import Iterable
from datetime import date
from decimal import Decimal, InvalidOperation
from typing import Any

from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.validators import (
    MaxValueValidator,
    RegexValidator,
    URLValidator,
    validate_email,
    validate_ipv46_address,
)
from django.db import models
from django.utils import timezone
from django.utils.text import slugify

from apps.accounts import leerlauf
from apps.common.dateiverschluesselung import VerschluesseltesDateifeld, Zufallsname
from apps.common.encryption import (
    EncryptedTextField,
    EncryptionMixin,
    MandantenManager,
    encrypt_key,
    exclude_key_fields_from_save,
    generate_key,
)
from apps.common.feldverschluesselung import (
    SELBST,
    Mandantenbezug,
    PersonenschluesselFeld,
    Unlesbar,
    VerschluesseltesJSONFeld,
    VerschluesseltesTextfeld,
)
from apps.common.formatting import human_size
from apps.common.tokens import HashedTokenMixin, unusable_token_hash
from apps.session.dateiverweis import InhaltsverweisFeld
from hub.export.modell import Exportauftrag

from .visibility import AgendaItemQuerySet, FileQuerySet, MeetingQuerySet, PaperQuerySet

# Ladung mit Rückmeldung (Issue #225)
DELIVERY_CHANNEL_CHOICES = [
    ("email", "E-Mail"),
    ("portal", "Portal (mandari Work)"),
    ("letter", "Brief"),
]
# Herkunft einer Empfangsbestätigung bzw. Rückmeldung
RESPONSE_SOURCE_CHOICES = [
    ("link", "Rückmeldelink"),
    ("portal", "Portal"),
    ("staff", "Sitzungsdienst"),
]


def new_response_nonce() -> str:
    """Zufallswert je Ladungsempfänger; fließt in den signierten Rückmeldelink ein (Issue #225)."""
    import secrets

    return secrets.token_urlsafe(12)


# =============================================================================
# LANDESPROFIL (Issue #138)
# =============================================================================


class SessionStateProfile(models.Model):
    """
    Landesprofil: Was das Kommunalverfassungsrecht eines Landes zu hybriden und digitalen Sitzungen sagt.

    Referenzdaten für alle Mandanten, gepflegt in ``apps/session/presets/landesprofile.json`` und per
    Datenmigration bzw. ``manage.py session_state_profiles --sync`` übernommen. Quellen, Normen und
    Stand stehen je Land in der Datei und in ``docs/SESSION_SITZUNGSFORMAT_LANDESRECHT.md``.
    Keine Rechtsberatung: „ungeklärt“ heißt, die Recherche hat keine gesicherte Aussage ergeben.

    Grundlage für Sitzungsformat (#138), Teilnahmeart (#139) und Selbst-Abstimmung (#141).
    """

    RULE_REGULAR = "regular"
    RULE_EMERGENCY = "emergency"
    RULE_NONE = "none"
    RULE_UNCLEAR = "unclear"
    RULE_CHOICES = [
        (RULE_REGULAR, "zulässig (Regelbetrieb)"),
        (RULE_EMERGENCY, "nur in Notlagen"),
        (RULE_NONE, "nicht vorgesehen"),
        (RULE_UNCLEAR, "ungeklärt"),
    ]
    BASIS_HAUPTSATZUNG = "hauptsatzung"
    BASIS_GESCHAEFTSORDNUNG = "geschaeftsordnung"
    BASIS_BESCHLUSS = "beschluss"
    BASIS_CHOICES = [
        (BASIS_HAUPTSATZUNG, "Hauptsatzung"),
        (BASIS_GESCHAEFTSORDNUNG, "Geschäftsordnung"),
        (BASIS_BESCHLUSS, "Beschluss des Gremiums"),
        (RULE_UNCLEAR, "ungeklärt"),
    ]
    CHAIR_CHOICES = [
        ("required", "muss im Sitzungsraum anwesend sein"),
        ("not_required", "darf zugeschaltet sein"),
        (RULE_UNCLEAR, "ungeklärt"),
    ]
    # Regeln für Wahlen, geheime Abstimmungen und geheimhaltungspflichtige Beratungen (Issues #139, #754):
    # „ausgeschlossen“ nimmt nur die Zugeschalteten heraus (z. B. Bayern, Hessen); „in der Sitzung unzulässig“
    # sperrt den Vorgang für die ganze Sitzung, sobald jemand zugeschaltet teilnimmt (z. B. § 64 Abs. 3 Satz 6
    # NKomVG) – die Zugeschalteten abzuschalten genügt dort nicht.
    REMOTE_VOTE_EXCLUDED = "excluded"
    REMOTE_VOTE_MEETING = "meeting"
    REMOTE_VOTE_CHOICES = [
        ("allowed", "zulässig"),
        (REMOTE_VOTE_EXCLUDED, "für Zugeschaltete ausgeschlossen"),
        (REMOTE_VOTE_MEETING, "in der Sitzung unzulässig, sobald jemand zugeschaltet ist"),
        ("conditional", "nur unter Bedingungen"),
        (RULE_UNCLEAR, "ungeklärt"),
    ]
    ELECTIONS_ALL = "all"
    ELECTIONS_SECRET_ONLY = "secret_only"
    ELECTION_SCOPE_CHOICES = [
        (ELECTIONS_ALL, "alle Wahlen"),
        (ELECTIONS_SECRET_ONLY, "nur geheime Wahlen"),
    ]
    VERIFICATION_CHOICES = [
        ("wortlaut", "Gesetzeswortlaut eingesehen"),
        ("teilweise", "teilweise Wortlaut, teilweise Sekundärquellen"),
        ("sekundaer", "nur Sekundärquellen"),
    ]

    code = models.CharField(max_length=2, primary_key=True, verbose_name="Länderkürzel")
    name = models.CharField(max_length=60, verbose_name="Land")
    law = models.CharField(max_length=255, verbose_name="Kommunalverfassung")

    hybrid_council = models.CharField(max_length=20, choices=RULE_CHOICES, verbose_name="Hybrid: Rat/Vertretung")
    hybrid_committees = models.CharField(max_length=20, choices=RULE_CHOICES, verbose_name="Hybrid: Ausschüsse")
    digital_council = models.CharField(max_length=20, choices=RULE_CHOICES, verbose_name="Digital: Rat/Vertretung")
    digital_committees = models.CharField(max_length=20, choices=RULE_CHOICES, verbose_name="Digital: Ausschüsse")
    legal_basis = models.CharField(
        max_length=20,
        choices=BASIS_CHOICES,
        verbose_name="Voraussetzung im Regelbetrieb",
        help_text="Worin die Kommune hybride Sitzungen zulassen muss",
    )
    chair_present = models.CharField(max_length=20, choices=CHAIR_CHOICES, verbose_name="Vorsitz")
    remote_elections = models.CharField(
        max_length=20, choices=REMOTE_VOTE_CHOICES, verbose_name="Wahlen für Zugeschaltete"
    )
    remote_secret_votes = models.CharField(
        max_length=20, choices=REMOTE_VOTE_CHOICES, verbose_name="Geheime Abstimmungen für Zugeschaltete"
    )
    # Issue #754: DB-Defaults für den Rückfall per Image (älterer Code legt Profile ohne diese Spalten an)
    remote_elections_scope = models.CharField(
        max_length=20,
        choices=ELECTION_SCOPE_CHOICES,
        default=ELECTIONS_ALL,
        db_default=ELECTIONS_ALL,
        verbose_name="Regel für Wahlen gilt für",
        help_text="z. B. Niedersachsen: nur geheime Wahlen (§ 67 Satz 2 NKomVG); offene Wahlen bleiben möglich",
    )
    remote_secrecy_matters = models.CharField(
        max_length=20,
        choices=REMOTE_VOTE_CHOICES,
        default=RULE_UNCLEAR,
        db_default=RULE_UNCLEAR,
        verbose_name="Geheimhaltungspflichtige Angelegenheiten mit Zugeschalteten",
        help_text="Beratung von Angelegenheiten, deren Geheimhaltung gesetzlich vorgeschrieben oder behördlich "
        "angeordnet ist (z. B. § 6 Abs. 3 Satz 1 NKomVG)",
    )
    remote_vote_norm = models.CharField(
        max_length=255,
        blank=True,
        default="",
        db_default="",
        verbose_name="Norm zu Wahlen und geheimen Abstimmungen",
        help_text="Erscheint im Hinweis, wenn eine Abstimmung gesperrt ist",
    )
    excluded_committee_kinds = models.JSONField(
        default=list,
        blank=True,
        verbose_name="Ausgenommene Ausschussarten",
        help_text="Ausschussarten (SessionOrganization.committee_kind), für die der Regelbetrieb nicht gilt",
    )
    excluded_committee_rule = models.CharField(
        max_length=20,
        choices=RULE_CHOICES,
        default=RULE_NONE,
        verbose_name="Regel für ausgenommene Ausschüsse",
        help_text="z. B. NRW: Hauptausschuss nur in Notlagen hybrid (§ 47a statt § 58a GO NRW)",
    )
    emergency_needs_local_basis = models.BooleanField(
        default=False,
        verbose_name="Notlage nur mit örtlicher Rechtsgrundlage",
        help_text="Auch Sitzungen in einer Notlage setzen eine Regelung in Hauptsatzung bzw. Geschäftsordnung voraus",
    )
    approved_systems_required = models.BooleanField(
        default=False, verbose_name="Nur zugelassene Konferenz- und Abstimmungssysteme"
    )
    public_registration_required = models.BooleanField(
        default=False, verbose_name="Digitale Öffentlichkeit nur nach Anmeldung"
    )
    norm_regular = models.CharField(max_length=255, blank=True, verbose_name="Norm (Regelbetrieb)")
    norm_emergency = models.CharField(max_length=255, blank=True, verbose_name="Norm (Notlage)")
    emergency_requirements = models.TextField(blank=True, verbose_name="Voraussetzungen in der Notlage")
    excluded_matters = models.TextField(blank=True, verbose_name="Ausschlüsse (Sitzungen, Gegenstände, Wahlen)")
    public_rule = models.TextField(blank=True, verbose_name="Öffentlichkeit")
    notes = models.TextField(blank=True, verbose_name="Hinweise")
    sources = models.JSONField(default=list, blank=True, verbose_name="Quellen")
    as_of = models.DateField(verbose_name="Stand der Recherche")
    verification = models.CharField(max_length=20, choices=VERIFICATION_CHOICES, verbose_name="Prüftiefe")
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "session_state_profiles"
        verbose_name = "Landesprofil"
        verbose_name_plural = "Landesprofile"
        ordering = ["name"]

    def __str__(self) -> str:
        return self.name

    @property
    def excluded_committee_kind_labels(self) -> list[str]:
        """Ausgenommene Ausschussarten als Bezeichnungen (Anzeige)."""
        labels = dict(SessionOrganization.COMMITTEE_KIND_CHOICES)
        return [labels.get(kind, kind) for kind in self.excluded_committee_kinds or []]


class SessionStateProfileVersion(models.Model):
    """
    Fassung eines Landesprofils mit Stichtag (Issue #757): Sitzungsrecht ab ``valid_from``.

    Kommunalverfassungen ändern sich zu festen Stichtagen – in Niedersachsen am 07.05.2026 und am 01.11.2026,
    dem Beginn der Wahlperiode. Maßgeblich ist die Fassung zum Sitzungsdatum: die jüngste mit ``valid_from``
    am oder vor dem Tag. Spätere Fassungen erben die Einträge der früheren und überschreiben nur, was sich
    ändert (``state_law_service.effective``). Vor der ersten Fassung gilt das Landesprofil ohne Sitzungsrecht.

    ``law`` hält das Sitzungsrecht als Einträge aus dem Katalog ``state_law_service.LAW_FIELDS`` – je Eintrag
    Wert, Erläuterung, Norm, Quelle und Stand; ``overrides`` ändert Felder des Landesprofils ab dem Stichtag.
    Referenzdaten aus ``apps/session/presets/landesprofile.json`` (``session_state_profiles --sync``).
    """

    profile = models.ForeignKey(
        SessionStateProfile,
        on_delete=models.CASCADE,
        related_name="versions",
        verbose_name="Landesprofil",
    )
    valid_from = models.DateField(verbose_name="Gültig ab")
    title = models.CharField(max_length=255, verbose_name="Bezeichnung")
    amendment = models.CharField(
        max_length=255, blank=True, default="", verbose_name="Änderung", help_text="Änderungsgesetz mit Fundstelle"
    )
    overrides = models.JSONField(
        default=dict, blank=True, verbose_name="Abweichende Felder des Landesprofils ab dem Stichtag"
    )
    law = models.JSONField(default=dict, blank=True, verbose_name="Sitzungsrecht")
    sources = models.JSONField(default=list, blank=True, verbose_name="Quellen")
    as_of = models.DateField(verbose_name="Stand der Recherche")
    verification = models.CharField(
        max_length=20, choices=SessionStateProfile.VERIFICATION_CHOICES, verbose_name="Prüftiefe"
    )
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "session_state_profile_versions"
        verbose_name = "Fassung eines Landesprofils"
        verbose_name_plural = "Fassungen der Landesprofile"
        ordering = ["profile", "valid_from"]
        constraints = [
            models.UniqueConstraint(fields=["profile", "valid_from"], name="uniq_state_profile_version"),
        ]

    def __str__(self) -> str:
        return f"{self.profile_id}: {self.title}"


# =============================================================================
# TENANT MODEL
# =============================================================================

#: Arten einer Körperschaft (Issue #317, erweitert mit #756) – gemeinsam für Mandant und Körperschaft. Die
#: Bezeichnungen der älteren Werte erscheinen als ``classification`` in OParl und bleiben deshalb unverändert.
BODY_TYPES = [
    ("stadt", "Stadt"),
    ("kreisfreie_stadt", "Kreisfreie Stadt"),
    ("grosse_selbstaendige_stadt", "Große selbständige Stadt"),
    ("gemeinde", "Gemeinde"),
    ("einheitsgemeinde", "Einheitsgemeinde"),
    ("selbstaendige_gemeinde", "Selbständige Gemeinde"),
    ("samtgemeinde", "Samtgemeinde"),
    ("mitgliedsgemeinde", "Mitgliedsgemeinde"),
    ("kreis", "Kreis bzw. Landkreis"),
    ("region", "Region"),
    ("bezirk", "Bezirk"),
    ("gemeindeverband", "Gemeindeverband"),
    ("regionalverband", "Regionalverband"),
    ("zweckverband", "Zweckverband"),
    ("kommunale_gesellschaft", "Kommunale Gesellschaft"),
    ("sonstige", "Sonstige Körperschaft"),
]


class SessionTenant(models.Model):
    """
    Administrative unit that uses Session RIS.

    This represents a Kommune/Verwaltung that manages their own RIS.
    Can be linked to an OParlBody for public data synchronization.

    Security: All Session data is isolated by tenant_id.
    """

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)

    # Basic Info
    name = models.CharField(max_length=255, verbose_name="Name")
    slug = models.SlugField(max_length=100, unique=True, verbose_name="URL-Slug")
    # Inhalte des Mandanten mit dem eigenen Schlüssel verschlüsselt (#1695); Name und Slug bleiben Klartext (Kennung)
    short_name = VerschluesseltesTextfeld(max_length=50, blank=True, verbose_name="Kurzname", einzeilig=True)
    description = VerschluesseltesTextfeld(blank=True, verbose_name="Beschreibung")

    # Körperschaft (Issue #317): Art und Amtlicher Gemeindeschlüssel. Die Art erscheint in der OParl-API
    # als ``classification`` des Body, der Schlüssel als ``ags``. Bei Bestandsmandanten leer. Seit #756 führt
    # ein Mandant (die Verwaltung) eine oder mehrere Körperschaften (SessionBody); die Standardkörperschaft
    # übernimmt diese Angaben bei der Anlage, für die Veröffentlichung bleiben sie bis #758 hier maßgeblich.
    BODY_TYPE_CHOICES = BODY_TYPES
    body_type = models.CharField(
        max_length=30,
        choices=BODY_TYPE_CHOICES,
        blank=True,
        null=True,
        verbose_name="Körperschaftstyp",
    )
    ags = models.CharField(
        max_length=8,
        blank=True,
        null=True,
        verbose_name="Amtlicher Gemeindeschlüssel",
        help_text="8 Stellen für Gemeinden, 5 für Kreise, 2 oder 3 für Länder und Regierungsbezirke",
    )

    # OParl Connection (optional - for public data sync)
    oparl_body = models.OneToOneField(
        "insight_core.OParlBody",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="session_tenant",
        verbose_name="OParl-Kommune",
        help_text="Verknüpfung zur öffentlichen OParl-Schnittstelle",
    )

    # Branding
    logo = models.ImageField(
        upload_to="session/tenants/logos/",
        blank=True,
        null=True,
        verbose_name="Logo",
    )
    primary_color = models.CharField(max_length=7, default="#1e40af", verbose_name="Primärfarbe")
    secondary_color = models.CharField(max_length=7, default="#3b82f6", verbose_name="Sekundärfarbe")

    # Contact
    contact_email = VerschluesseltesTextfeld(
        max_length=254, blank=True, verbose_name="Kontakt-E-Mail", einzeilig=True, validators=[validate_email]
    )
    contact_phone = VerschluesseltesTextfeld(max_length=50, blank=True, verbose_name="Telefon", einzeilig=True)
    website = VerschluesseltesTextfeld(
        max_length=200, blank=True, verbose_name="Website", einzeilig=True, validators=[URLValidator()]
    )
    address = VerschluesseltesTextfeld(blank=True, verbose_name="Adresse")

    # Encryption Key (encrypted with master key)
    encryption_key = models.BinaryField(
        blank=True,
        null=True,
        editable=False,
        verbose_name="Verschlüsselungsschlüssel",
        help_text="AES-256 Schlüssel, verschlüsselt mit Master-Key",
    )
    encryption_key_previous = models.BinaryField(
        blank=True,
        null=True,
        editable=False,
        verbose_name="Vorheriger Verschlüsselungsschlüssel",
        help_text="Nur während eines Schlüsselwechsels gesetzt, nur zum Lesen; mit dem Hauptschlüssel verschlüsselt",
    )

    # Settings
    settings = VerschluesseltesJSONFeld(default=dict, blank=True, verbose_name="Einstellungen")

    # Freischaltung der OParl-Schnittstelle (Issue #319): Leer heißt nicht freigeschaltet – die
    # Schnittstelle unter /session/<slug>/api/oparl/ antwortet mit 404, das Bürgerportal registriert
    # keine Quelle. Neue Mandanten starten gesperrt (Einführung, Testdaten, Umstieg); der Bestand
    # wurde bei der Einführung des Schalters mit dem Datum der Anlage freigeschaltet.
    oparl_public_since = models.DateTimeField(
        null=True,
        blank=True,
        verbose_name="OParl-Schnittstelle öffentlich seit",
        help_text="Leer: Die OParl-Schnittstelle ist nicht freigeschaltet und antwortet mit 404",
    )
    # Lizenz der offenen Daten (OParl 1.1 ``license`` an System und Body): URL der Lizenz, leer heißt
    # keine Angabe. Die Verwaltung legt sie in den Einstellungen fest (Karte „OParl-Schnittstelle“,
    # services/oparl_access.py). DB-seitiger Default, damit ein älteres Image weiter Mandanten anlegen kann.
    oparl_license = VerschluesseltesTextfeld(
        max_length=255,
        blank=True,
        default="",
        db_default="",
        verbose_name="Lizenz der offenen Daten",
        help_text="URL der Lizenz, unter der die OParl-Schnittstelle die Daten anbietet; leer: keine Angabe",
        einzeilig=True,
        validators=[URLValidator()],
    )
    oparl_license_valid_since = models.DateTimeField(
        null=True,
        blank=True,
        verbose_name="Lizenz gültig seit",
        help_text="Zeitpunkt, seit dem die angegebene Lizenz gilt (OParl ``licenseValidSince``)",
    )
    # Kennung des Mandanten als Datenbereitsteller bei GovData (``dcatde:contributorID`` im Datenkatalog nach
    # DCAT-AP.de, docs/DCAT_KATALOG.md). GovData vergibt sie bei der Anmeldung; leer heißt keine Angabe.
    # DB-seitiger Default, damit ein älteres Image weiter Mandanten anlegen kann.
    dcat_contributor_id = models.CharField(
        max_length=255,
        blank=True,
        default="",
        db_default="",
        validators=[
            RegexValidator(
                r"^http://dcat-ap\.de/def/contributors/[A-Za-z0-9_.-]+$",
                "Bitte die Kennung aus der Liste von GovData angeben (http://dcat-ap.de/def/contributors/…).",
            )
        ],
        verbose_name="Kennung bei GovData",
        help_text=(
            "Kennung als Datenbereitsteller (http://dcat-ap.de/def/contributors/…), vergeben bei der Anmeldung bei "
            "GovData; erscheint im Datenkatalog an jedem Datensatz. Leer: keine Angabe"
        ),
    )

    # Bürgerportal-Veröffentlichung (Issue #36): Erst wenn der Mandant den
    # Schalter aktiviert, wird seine OParl-API als Quelle im Insight-Ingestor
    # registriert und die öffentlichen Daten fließen ins Bürgerportal.
    insight_publish = models.BooleanField(
        default=False,
        verbose_name="Im Bürgerportal veröffentlichen",
        help_text="Registriert die OParl-API dieses Mandanten als Quelle für das Insight-Bürgerportal",
    )
    # Veröffentlichung beendet (Issue #618): Was mit dem gespiegelten Bestand geschieht, solange
    # insight_publish aus ist. Leer ist der alte Stand (Quelle aus, Bestand ohne Hinweis sichtbar);
    # DB-seitiger Default, damit ein älteres Image weiter Mandanten anlegen kann.
    PORTAL_END_PAUSED = "paused"
    PORTAL_END_ARCHIVED = "archived"
    PORTAL_END_WITHDRAWN = "withdrawn"
    PORTAL_END_CHOICES = [
        (PORTAL_END_PAUSED, "Vorübergehend abgeschaltet"),
        (PORTAL_END_ARCHIVED, "Als Archiv behalten"),
        (PORTAL_END_WITHDRAWN, "Dauerhaft zurückgenommen"),
    ]
    #: Diese Möglichkeiten behalten Einstieg und Bestand im Bürgerportal (mit Hinweis)
    PORTAL_END_KEEPS_ENTRY = (PORTAL_END_PAUSED, PORTAL_END_ARCHIVED)
    insight_end_mode = models.CharField(
        max_length=20,
        choices=PORTAL_END_CHOICES,
        blank=True,
        default="",
        db_default="",
        verbose_name="Veröffentlichung im Bürgerportal beendet",
        help_text="Wie das Bürgerportal den Bestand zeigt, solange nicht veröffentlicht wird",
    )
    # Öffentliches Beschluss-Tracking (Issue #48): Opt-in der Verwaltung.
    implementation_publish = models.BooleanField(
        default=False,
        verbose_name="Umsetzungsstand im Bürgerportal veröffentlichen",
        help_text="Zeigt den Umsetzungsstand öffentlicher, angenommener Beschlüsse in Insight („Was wurde aus …?“)",
    )
    # Bezeichnung der Vorlagennummer in Oberfläche und Dokumenten (Nummernkreise, Issue #150):
    # „Drucksache“ (Bezirksversammlungen), „Vorlagen-Nr.“ (NRW-Kommunen) …
    reference_label = VerschluesseltesTextfeld(
        max_length=40,
        default="Vorlagen-Nr.",
        verbose_name="Bezeichnung der Vorlagennummer",
        help_text="z. B. „Drucksache“ oder „Vorlagen-Nr.“",
        einzeilig=True,
    )
    # Rückmeldung zur Bearbeitung eines Antrags (Issue #1769): Wie viel die Einreichenden vom Geschäftsgang sehen,
    # bestimmt die Kommune. Die Antwort selbst bekommen sie immer. DB-Default für den Rückfall per Image.
    PROCESSING_FULL = "full"
    PROCESSING_PROGRESS = "progress"
    PROCESSING_STATUS = "status"
    PROCESSING_CHOICES = [
        (PROCESSING_FULL, "Beteiligte Ämter, Zwischenstand und Termine"),
        (PROCESSING_PROGRESS, "Zwischenstand und Termine, ohne Ämter"),
        (PROCESSING_STATUS, "Nur den Status"),
    ]
    processing_feedback = models.CharField(
        max_length=20,
        choices=PROCESSING_CHOICES,
        default=PROCESSING_FULL,
        db_default=PROCESSING_FULL,
        verbose_name="Rückmeldung zur Bearbeitung von Anträgen",
        help_text="Was Einreichende vor der Antwort sehen; Personen und interne Stellungnahmen nie",
    )
    # Kennzahlen zu Anträgen und Anfragen im Bürgerportal (Issue #1769), ab Werk aus
    processing_statistics_publish = models.BooleanField(
        default=False,
        db_default=False,
        verbose_name="Zahlen zu Anträgen im Bürgerportal veröffentlichen",
        help_text="Eingänge, offene Vorgänge und Bearbeitungsdauer in Insight, ohne nichtöffentliche Vorgänge",
    )
    # Rechte mit Geltungsbereich (Issue #772): Erst mit dem Schalter wirken befristete Zuweisungen und Zuweisungen
    # für Körperschaften, Gremien oder Ämter. Ohne Schalter gilt genau das bisherige Rollenmodell.
    # DB-Default für den Rückfall per Image.
    scoped_permissions_enabled = models.BooleanField(
        default=False,
        db_default=False,
        verbose_name="Rechte mit Geltungsbereich",
        help_text="Befristete Rollenzuweisungen und Zuweisungen für Körperschaften, Gremien oder Ämter wirken lassen",
    )
    # Rechte aus dem Mandat (Issue #761) auch über Anwendungen in der nichtöffentlichen Ausgabe (#565): aus, bis die
    # Verwaltung es erlaubt. Gilt für Mandatskonten ohne Zugang zum Sitzungsdienst.
    mandate_api_access = models.BooleanField(
        default=False,
        db_default=False,
        verbose_name="Mandatstragende dürfen Anwendungen nutzen",
        help_text="Mandatskonten rufen ihre Unterlagen auch über freigegebene Anwendungen ab",
    )

    # Ereignisse an die Datendrehscheibe (Issue #533, apps.session.hub_events): leer = wie die Installation
    # (SESSION_EVENTS). DB-Default für den Rückfall per Image.
    HUB_EVENTS_CHOICES = [
        ("", "Wie die Installation"),
        ("aus", "Aus"),
        ("schatten", "Schattenbetrieb"),
        ("aktiv", "Aktiv"),
    ]
    hub_events = models.CharField(
        max_length=10,
        choices=HUB_EVENTS_CHOICES,
        blank=True,
        default="",
        db_default="",
        verbose_name="Ereignisse an die Datendrehscheibe",
        help_text="Fachliche Änderungen der Session als Ereignisse melden; leer: wie die Installation (SESSION_EVENTS)",
    )

    # Zwei-Faktor-Pflicht für alle Nutzer (Admins und Nutzer mit Verwaltungsrechten sind immer verpflichtet)
    require_2fa = models.BooleanField(
        default=False,
        verbose_name="2FA für alle Nutzer erforderlich",
        help_text="Alle Session-Nutzer dieses Mandanten müssen einen zweiten Faktor einrichten",
    )
    admin_idle_minutes = models.PositiveIntegerField(
        default=leerlauf.STANDARD_SESSION,
        db_default=leerlauf.STANDARD_SESSION,
        choices=leerlauf.AUSWAHL,
        verbose_name="Verwaltung abmelden nach",
        help_text="So lange ohne Eingabe bleiben Nutzer mit Verwaltungsrechten angemeldet (Issue #1885)",
    )

    # Ohne Wirkung seit 0.16 (#1773): Es gibt nur noch eine Oberfläche. Die Spalte bleibt bis 0.17 stehen, damit ein
    # Rückweg auf 0.15 per Image den früheren Stand zeigt.
    session_new_design = models.BooleanField(
        default=False,
        db_default=False,
        verbose_name="Neues Erscheinungsbild im Sitzungsdienst",
        help_text=(
            "Schaltet für diesen Mandanten den neuen Rahmen des Sitzungsdienstes ein (Seitenleiste wie Work, Suche "
            "in der Kopfzeile, Leiste unten am Handy). Aus: bisheriger Rahmen. Daten ändern sich nicht."
        ),
    )

    # Vier-Augen-Prinzip je Vorgangsart (Issue #222): Wer einen Vorgang erstellt oder zuletzt
    # inhaltlich bearbeitet hat, gibt ihn nicht selbst frei. Standard: an für Vorgänge mit
    # finanziellen Auswirkungen (Sitzungsgeld, Pauschalen), aus für die übrigen.
    FOUR_EYES_PAPER_CHOICES = [
        ("off", "Aus"),
        ("financial", "Nur bei finanziellen Auswirkungen"),
        ("always", "Immer"),
    ]
    four_eyes_papers = models.CharField(
        max_length=10,
        choices=FOUR_EYES_PAPER_CHOICES,
        default="off",
        verbose_name="Vier-Augen-Prinzip: Vorlagenfreigabe",
    )
    four_eyes_protocols = models.BooleanField(default=False, verbose_name="Vier-Augen-Prinzip: Niederschrift")
    four_eyes_allowances = models.BooleanField(
        default=True, verbose_name="Vier-Augen-Prinzip: Sitzungsgeld und Pauschalen"
    )
    four_eyes_forwardings = models.BooleanField(
        default=False, verbose_name="Vier-Augen-Prinzip: Übergabe von Beschlussauszügen"
    )

    # Genehmigungsweg der Niederschrift (Issue #318): Genehmigung in der Folgesitzung (Standard)
    # oder direkte Veröffentlichung ohne Genehmigungsschritt (z. B. Freischaltung im RIS).
    # Leer bedeutet Standard, damit bestehende Mandanten ohne Umschreiben der Tabelle bleiben.
    PROTOCOL_APPROVAL_FOLLOW_UP = "follow_up"
    PROTOCOL_APPROVAL_DIRECT = "direct"
    PROTOCOL_APPROVAL_CHOICES = [
        (PROTOCOL_APPROVAL_FOLLOW_UP, "Genehmigung in der Folgesitzung"),
        (PROTOCOL_APPROVAL_DIRECT, "Direkte Veröffentlichung ohne Genehmigungsschritt"),
    ]
    protocol_approval_mode = models.CharField(
        max_length=20,
        choices=PROTOCOL_APPROVAL_CHOICES,
        blank=True,
        null=True,
        verbose_name="Genehmigungsweg der Niederschrift",
        help_text="Leer: Genehmigung in der Folgesitzung",
    )

    # Fristen-Erinnerungen (Issue #83): Vorlaufzeiten und An/Aus je Typ.
    # Nur abweichende Werte werden gespeichert; Defaults siehe
    # REMINDER_DEFAULTS bzw. reminder_config().
    REMINDER_DEFAULTS = {
        "invitation_enabled": True,
        "invitation_days_before": 3,
        "paper_enabled": True,
        "paper_days_before": 3,
        "rsvp_enabled": True,
        "rsvp_days_before": 5,
        "resolution_enabled": True,
        "resolution_days_before": 7,
        # Antwortfristen von Anträgen und Stellungnahmen der Ämter (Issue #1769)
        "application_enabled": True,
        "application_days_before": 5,
    }
    # Erinnerungen zu Ladungen (Issue #619): Anlass, Empfängerkreis und mehrere Zeitpunkte, gemeinsam
    # für den Knopf in der Übersicht und den täglichen Lauf. Gespeichert in reminder_settings,
    # Standard wie bisher (fehlende Zu-/Absage, alle Geladenen, 5 Tage vorher).
    RSVP_REASON_RESPONSE = "response"
    RSVP_REASON_ACKNOWLEDGEMENT = "acknowledgement"
    RSVP_REASON_BOTH = "both"
    RSVP_REASON_CHOICES = [
        (RSVP_REASON_RESPONSE, "Zu- oder Absage fehlt"),
        (RSVP_REASON_ACKNOWLEDGEMENT, "Empfangsbestätigung fehlt (und keine Rückmeldung)"),
        (RSVP_REASON_BOTH, "Empfangsbestätigung oder Zu-/Absage fehlt"),
    ]
    RSVP_AUDIENCE_ALL = "all"
    RSVP_AUDIENCE_MEMBERS = "members"
    RSVP_AUDIENCE_VOTING = "voting"
    RSVP_AUDIENCE_CHOICES = [
        (RSVP_AUDIENCE_ALL, "Alle Geladenen"),
        (RSVP_AUDIENCE_MEMBERS, "Mitglieder der Gremien (ohne Gäste)"),
        (RSVP_AUDIENCE_VOTING, "Nur stimmberechtigte Mitglieder und ihre Vertretungen"),
    ]
    #: Höchstens so viele Erinnerungszeitpunkte je Sitzung
    RSVP_MAX_STAGES = 3
    reminder_settings = models.JSONField(
        default=dict,
        blank=True,
        verbose_name="Erinnerungs-Einstellungen",
        help_text="Abweichungen von den Standard-Vorlaufzeiten für Fristen-Erinnerungen",
    )

    # Sitzungsformate (Issue #138): Landesprofil und Nachweis der örtlichen Rechtsgrundlage für
    # hybride Sitzungen im Regelbetrieb (Hauptsatzung oder Geschäftsordnung mit Datum und Fundstelle).
    # Ohne Landesprofil bleiben nur Präsenzsitzungen möglich.
    state_profile = models.ForeignKey(
        SessionStateProfile,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="tenants",
        verbose_name="Landesprofil",
        help_text="Kommunalverfassungsrecht des Landes für hybride und digitale Sitzungen",
    )
    hybrid_basis_kind = models.CharField(
        max_length=20,
        choices=[
            (SessionStateProfile.BASIS_HAUPTSATZUNG, "Hauptsatzung"),
            (SessionStateProfile.BASIS_GESCHAEFTSORDNUNG, "Geschäftsordnung"),
            (SessionStateProfile.BASIS_BESCHLUSS, "Beschluss des Gremiums"),
        ],
        blank=True,
        default="",
        db_default="",
        verbose_name="Örtliche Rechtsgrundlage",
    )
    hybrid_basis_date = models.DateField(
        blank=True,
        null=True,
        verbose_name="Datum der Rechtsgrundlage",
        help_text="Beschluss- oder Inkrafttretensdatum der Regelung",
    )
    hybrid_basis_reference = VerschluesseltesTextfeld(
        max_length=255,
        blank=True,
        default="",
        db_default="",
        verbose_name="Fundstelle",
        help_text="z. B. „§ 7 Hauptsatzung, Amtsblatt 2024 Nr. 5“",
        einzeilig=True,
    )
    digital_public_registration_days = models.PositiveSmallIntegerField(
        blank=True,
        null=True,
        verbose_name="Anmeldefrist digitale Öffentlichkeit (Tage)",
        help_text="Frist laut Geschäftsordnung, bis zu der sich Zuhörende für den geschützten Zugang anmelden",
    )

    # Status
    is_active = models.BooleanField(default=True, verbose_name="Aktiv")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    #: ``modified`` der OParl-Schnittstelle über Änderungen hinweg, die nicht öffentlich sind (Issue #1229): War die
    #: letzte Änderung eine erfasste, die die Öffentlichkeit nicht erfährt (``nonpublic_updated_at`` gleich
    #: ``updated_at``), gilt dieser Zeitpunkt, sonst ``updated_at`` (``hub.ris.mapping.session.public_modified``).
    public_modified_at = models.DateTimeField("Öffentlich geändert am", null=True, blank=True, editable=False)
    nonpublic_updated_at = models.DateTimeField(
        "Zuletzt nichtöffentlich geändert am", null=True, blank=True, editable=False
    )

    #: bulk_create legt wie save() den eigenen Schlüssel an
    objects = MandantenManager()

    class Meta:
        db_table = "session_tenants"
        verbose_name = "Session-Mandant"
        verbose_name_plural = "Session-Mandanten"
        ordering = ["name"]

    def __str__(self):
        return self.name

    def save(self, *args: Any, **kwargs: Any) -> None:
        if not self.slug:
            self.slug = slugify(self.name)
        if self._state.adding and not self.encryption_key:
            # Eigene Felder sind mit dem eigenen Schlüssel verschlüsselt (#1695): ein neuer Mandant bringt ihn mit
            self.encryption_key = encrypt_key(generate_key())
        # Schlüsselspalten nie über ein allgemeines save() zurückschreiben (Schlüsselwechsel)
        super().save(*args, **exclude_key_fields_from_save(self, kwargs))

    @property
    def oparl_public(self) -> bool:
        """Ist die OParl-Schnittstelle freigeschaltet? (Issue #319; Voraussetzung fürs Bürgerportal)."""
        return self.oparl_public_since is not None

    def clean(self) -> None:
        super().clean()
        if self.insight_publish and not self.oparl_public:
            raise ValidationError(
                "Im Bürgerportal veröffentlicht nur ein Mandant mit freigeschalteter OParl-Schnittstelle."
            )

    @property
    def protocol_direct_publication(self) -> bool:
        """Niederschriften ohne Genehmigungsschritt veröffentlichen? (Issue #318)."""
        return self.protocol_approval_mode == self.PROTOCOL_APPROVAL_DIRECT

    @property
    def hybrid_basis_documented(self) -> bool:
        """Ist die örtliche Rechtsgrundlage vollständig nachgewiesen (Art, Datum, Fundstelle)? (Issue #138)."""
        return bool(self.hybrid_basis_kind and self.hybrid_basis_date and self.hybrid_basis_reference.strip())

    @property
    def hybrid_basis_label(self) -> str:
        """Nachweis als Zeile, z. B. „Hauptsatzung vom 12.03.2024, § 7 (Amtsblatt 2024 Nr. 5)“."""
        if not self.hybrid_basis_documented:
            return ""
        assert self.hybrid_basis_date is not None  # durch hybrid_basis_documented geprüft
        return (
            f"{self.get_hybrid_basis_kind_display()} vom {self.hybrid_basis_date:%d.%m.%Y}, "
            f"{self.hybrid_basis_reference.strip()}"
        )

    def reminder_config(self) -> dict:
        """
        Erinnerungs-Einstellungen mit Defaults zusammenführen (Issues #83, #619).

        Zusätzlich zu den Vorlaufzeiten: ``rsvp_days`` (Zeitpunkte der Erinnerung zur Ladung, absteigend,
        ohne Angabe ``[rsvp_days_before]``), ``rsvp_reason`` und ``rsvp_audience``. ``rsvp_days_before``
        ist der früheste Zeitpunkt (ältere Auswertungen lesen nur ihn).
        """
        config: dict[str, Any] = dict(self.REMINDER_DEFAULTS)
        stored = self.reminder_settings if isinstance(self.reminder_settings, dict) else {}
        for key, default in self.REMINDER_DEFAULTS.items():
            value = stored.get(key, default)
            if key.endswith("_enabled"):
                config[key] = bool(value)
            else:
                try:
                    config[key] = max(0, min(60, int(value)))
                except (TypeError, ValueError):
                    config[key] = default
        days = self.parse_rsvp_days(stored.get("rsvp_days"))
        config["rsvp_days"] = days or [config["rsvp_days_before"]]
        config["rsvp_days_before"] = config["rsvp_days"][0]
        reasons = {key for key, _ in self.RSVP_REASON_CHOICES}
        audiences = {key for key, _ in self.RSVP_AUDIENCE_CHOICES}
        reason = stored.get("rsvp_reason")
        audience = stored.get("rsvp_audience")
        config["rsvp_reason"] = reason if reason in reasons else self.RSVP_REASON_RESPONSE
        config["rsvp_audience"] = audience if audience in audiences else self.RSVP_AUDIENCE_ALL
        return config

    @classmethod
    def parse_rsvp_days(cls, value: Any) -> list[int]:
        """Zeitpunkte aus Liste oder Text („7, 2“): ganze Tage 0–60, ohne Doppelte, absteigend, höchstens drei."""
        if isinstance(value, str):
            parts: list[Any] = [part for part in value.replace(";", ",").replace(" ", ",").split(",") if part]
        elif isinstance(value, list | tuple):
            parts = list(value)
        else:
            return []
        days: set[int] = set()
        for part in parts:
            try:
                days.add(max(0, min(60, int(part))))
            except (TypeError, ValueError):
                continue
        return sorted(days, reverse=True)[: cls.RSVP_MAX_STAGES]

    def get_encryption_organization(self):
        """Required for EncryptionMixin compatibility."""
        return self


# =============================================================================
# KÖRPERSCHAFTEN IM MANDANTEN (Issue #756)
# =============================================================================


#: Was Personen, die einem Gremium nicht angehören, kraft Mandats davon sehen (Issue #761, ``rechte.mandat``)
MANDATE_DOCUMENTS = "documents"
MANDATE_AGENDA = "agenda"
MANDATE_NONE = "none"
MANDATE_ACCESS_CHOICES = [
    ("", "Vorgabe"),
    (MANDATE_DOCUMENTS, "Tagesordnung und Unterlagen"),
    (MANDATE_AGENDA, "Nur Ladung und Tagesordnung"),
    (MANDATE_NONE, "Nichts Nichtöffentliches"),
]


class SessionBody(Mandantenbezug, models.Model):
    """
    Körperschaft im Mandanten: die rechtliche Einheit, deren Gremien tagen (Issue #756).

    Der Mandant ist die Verwaltung, die den Sitzungsdienst führt – eine Samtgemeinde etwa für sich und ihre
    Mitgliedsgemeinden. Gremien, Vorlagen und Nummernkreise gehören zur Körperschaft; Personen, Konten,
    Rollen, Abläufe, Schlüssel und Prüfprotokoll zur Verwaltung. Jeder Mandant hat genau eine
    Standardkörperschaft (``is_default``); Bestandsmandanten bekommen sie per Migration aus den Angaben am
    Mandanten. Entscheidung und Abgrenzung: docs/adr/20261002-koerperschaften-im-mandanten.md.
    """

    #: Weg zum Mandanten für die verschlüsselten Felder (apps/common/feldverschluesselung.py)
    mandanten_pfad = "tenant"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    tenant = models.ForeignKey(
        SessionTenant,
        on_delete=models.CASCADE,
        related_name="bodies",
        verbose_name="Mandant",
    )
    name = VerschluesseltesTextfeld(
        max_length=255, verbose_name="Name", help_text="z. B. „Gemeinde Musterdorf“", einzeilig=True
    )
    short_name = VerschluesseltesTextfeld(
        max_length=50,
        blank=True,
        default="",
        verbose_name="Kurzname",
        help_text="z. B. „MD“; Wert des Platzhalters {koerperschaft} in Nummernkreisen",
        einzeilig=True,
    )
    slug = models.SlugField(
        max_length=100,
        verbose_name="Kurzkennung",
        help_text="Eindeutig im Mandanten; erscheint in Filteradressen",
    )
    body_type = models.CharField(
        max_length=30,
        choices=BODY_TYPES,
        blank=True,
        default="",
        verbose_name="Art der Körperschaft",
    )
    ags = models.CharField(
        max_length=8,
        blank=True,
        default="",
        validators=[RegexValidator(r"^(\d{2}|\d{3}|\d{5}|\d{8})$", "2, 3, 5 oder 8 Ziffern.")],
        verbose_name="Amtlicher Gemeindeschlüssel",
        help_text="8 Stellen für Gemeinden, 5 für Kreise",
    )
    rgs = models.CharField(
        max_length=12,
        blank=True,
        default="",
        validators=[RegexValidator(r"^(\d{9}|\d{12})$", "9 oder 12 Ziffern.")],
        verbose_name="Regionalschlüssel",
        help_text="12 Stellen; bei Mitgliedsgemeinden mit dem Verbandsschlüssel der Samtgemeinde",
    )
    parent = models.ForeignKey(
        "self",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="children",
        verbose_name="Übergeordnete Körperschaft",
        help_text="z. B. die Samtgemeinde einer Mitgliedsgemeinde",
    )
    is_default = models.BooleanField(
        default=False,
        verbose_name="Standardkörperschaft",
        help_text="Körperschaft, die die Verwaltung trägt; Vorgabe beim Anlegen und für ältere Daten",
    )
    # Ortsrecht (Issue #757): Regeln aus Hauptsatzung und Geschäftsordnung der Körperschaft – Zuschaltung,
    # Bild- und Tonaufnahmen, Öffentlichkeit per Video, Notlagenbeschluss, Fristen und Abläufe der GO. Schlüssel
    # und Prüfung in ``state_law_service.LocalRules``. In der Datenbank nullbar: Ein älteres Image legt
    # Körperschaften ohne diese Spalte an; leer heißt „nichts geregelt“.
    local_rules = VerschluesseltesJSONFeld(
        null=True,
        blank=True,
        default=dict,
        verbose_name="Ortsrecht (Hauptsatzung und Geschäftsordnung)",
    )
    # Rechte aus dem Mandat (Issue #761): Regeln je Körperschaft, ausgewertet nur in ``rechte.mandat``. Leer heißt
    # „Vorgabe“; sie hängt vom Land des Mandanten ab. DB-seitige Defaults für ein älteres Image.
    mandate_committees = models.CharField(
        max_length=10,
        choices=MANDATE_ACCESS_CHOICES,
        blank=True,
        default="",
        db_default="",
        verbose_name="Mitglieder der Vertretung: Ausschüsse und Hauptausschuss",
    )
    mandate_special_committees = models.CharField(
        max_length=10,
        choices=MANDATE_ACCESS_CHOICES,
        blank=True,
        default="",
        db_default="",
        verbose_name="Mitglieder der Vertretung: Ausschüsse nach besonderen Rechtsvorschriften",
    )
    mandate_local_councils = models.CharField(
        max_length=10,
        choices=MANDATE_ACCESS_CHOICES,
        blank=True,
        default="",
        db_default="",
        verbose_name="Mitglieder der Vertretung: Ortsräte und Stadtbezirksräte",
    )
    mandate_advisory_non_public = models.BooleanField(
        null=True, blank=True, verbose_name="Beratende Mitglieder und Grundmandat sehen Nichtöffentliches"
    )
    mandate_faction_chair = models.BooleanField(
        null=True, blank=True, verbose_name="Fraktionsvorsitz sieht Gremien, in denen die Fraktion vertreten ist"
    )
    mandate_grace_days = models.PositiveSmallIntegerField(
        null=True, blank=True, validators=[MaxValueValidator(365)], verbose_name="Nachlauf nach Mandatsende (Tage)"
    )
    mandate_substitute_days = models.PositiveSmallIntegerField(
        null=True,
        blank=True,
        validators=[MaxValueValidator(365)],
        verbose_name="Vertretungsfall: Tage nach der Sitzung",
    )
    is_active = models.BooleanField(default=True, verbose_name="Aktiv")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "session_bodies"
        verbose_name = "Körperschaft"
        verbose_name_plural = "Körperschaften"
        ordering = ["-is_default", "created_at"]  # Name verschlüsselt (#1695): nach dem Laden sortieren
        constraints = [
            models.UniqueConstraint(fields=["tenant", "slug"], name="uniq_session_body_slug"),
            # Genau eine Standardkörperschaft je Mandant (höchstens eine per Datenbank, mindestens eine per
            # Migration und Anlage)
            models.UniqueConstraint(
                fields=["tenant"], condition=models.Q(is_default=True), name="uniq_session_body_default"
            ),
        ]

    def __str__(self) -> str:
        return self.name

    @property
    def label(self) -> str:
        """Kurzname, sonst Name – für Filter, Spalten und Auswahl."""
        return self.short_name or self.name

    def clean(self) -> None:
        super().clean()
        if self.parent_id is not None:
            if self.parent_id == self.pk:
                raise ValidationError({"parent": "Eine Körperschaft kann sich nicht selbst untergeordnet sein."})
            if self.parent is not None and self.parent.tenant_id != self.tenant_id:
                raise ValidationError({"parent": "Die übergeordnete Körperschaft muss zum selben Mandanten gehören."})
        if self.is_default and not self.is_active:
            raise ValidationError({"is_active": "Die Standardkörperschaft lässt sich nicht deaktivieren."})

    def save(self, *args: Any, **kwargs: Any) -> None:
        if not self.slug and self.tenant_id is not None:
            from .services import body_service

            # Die eigene Zeile ausnehmen: Wer die Kurzkennung einer bestehenden Körperschaft leert, bekommt
            # dieselbe wieder (sonst „md-2“ statt „md“, und bestehende Filteradressen änderten sich).
            self.slug = body_service.free_slug(
                SessionBody, self.tenant_id, self.short_name or self.name, exclude_pk=self.pk
            )
        super().save(*args, **kwargs)


# =============================================================================
# USER & PERMISSION MODELS
# =============================================================================


class SessionRole(Mandantenbezug, models.Model):
    """
    Role definition for Session users.

    Roles define what actions a user can perform within Session.
    """

    #: Weg zum Mandanten für die verschlüsselten Felder (apps/common/feldverschluesselung.py)
    mandanten_pfad = "tenant"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    tenant = models.ForeignKey(
        SessionTenant,
        on_delete=models.CASCADE,
        related_name="roles",
        verbose_name="Mandant",
    )

    name = VerschluesseltesTextfeld(max_length=100, verbose_name="Name", einzeilig=True)
    description = VerschluesseltesTextfeld(blank=True, verbose_name="Beschreibung")

    # Permission flags (explicit for clarity and security)
    # Dashboard
    can_view_dashboard = models.BooleanField(default=True, verbose_name="Dashboard anzeigen")

    # Meetings
    can_view_meetings = models.BooleanField(default=True, verbose_name="Sitzungen anzeigen")
    can_create_meetings = models.BooleanField(default=False, verbose_name="Sitzungen erstellen")
    can_edit_meetings = models.BooleanField(default=False, verbose_name="Sitzungen bearbeiten")
    can_delete_meetings = models.BooleanField(default=False, verbose_name="Sitzungen löschen")
    can_view_non_public_meetings = models.BooleanField(
        default=False, verbose_name="Nicht-öffentliche Sitzungen anzeigen"
    )

    # Papers
    can_view_papers = models.BooleanField(default=True, verbose_name="Vorlagen anzeigen")
    can_create_papers = models.BooleanField(default=False, verbose_name="Vorlagen erstellen")
    can_edit_papers = models.BooleanField(default=False, verbose_name="Vorlagen bearbeiten")
    can_delete_papers = models.BooleanField(default=False, verbose_name="Vorlagen löschen")
    can_approve_papers = models.BooleanField(default=False, verbose_name="Vorlagen freigeben")
    can_view_non_public_papers = models.BooleanField(default=False, verbose_name="Nicht-öffentliche Vorlagen anzeigen")

    # Applications (from parties)
    can_view_applications = models.BooleanField(default=True, verbose_name="Anträge anzeigen")
    can_process_applications = models.BooleanField(default=False, verbose_name="Anträge bearbeiten")

    # Protocols
    can_view_protocols = models.BooleanField(default=True, verbose_name="Protokolle anzeigen")
    can_create_protocols = models.BooleanField(default=False, verbose_name="Protokolle erstellen")
    can_edit_protocols = models.BooleanField(default=False, verbose_name="Protokolle bearbeiten")
    can_approve_protocols = models.BooleanField(default=False, verbose_name="Protokolle freigeben")

    # Attendance & Allowances
    can_manage_attendance = models.BooleanField(default=False, verbose_name="Anwesenheit verwalten")
    # Sitzungscockpit (Issue #140): Sitzungsleitung und Protokollführung steuern die laufende Sitzung
    # (TOP aufrufen, Anwesenheitswechsel, Störungen, Abstimmung öffnen und schließen). Ohne das Recht
    # zeigt das Cockpit nur die Mitlese-Ansicht. DB-Default für den Rückfall per Image.
    can_conduct_meetings = models.BooleanField(
        default=False, db_default=False, verbose_name="Sitzungen leiten (Cockpit)"
    )
    can_manage_allowances = models.BooleanField(default=False, verbose_name="Sitzungsgelder verwalten")

    # Administration
    can_manage_users = models.BooleanField(default=False, verbose_name="Benutzer verwalten")
    can_manage_organizations = models.BooleanField(default=False, verbose_name="Gremien verwalten")
    can_manage_settings = models.BooleanField(default=False, verbose_name="Einstellungen verwalten")
    can_manage_devices = models.BooleanField(default=False, verbose_name="Endgeräte verwalten")

    # Kontrollrechte (Issue #221): nicht in der Administrator-Vollmacht enthalten (Funktionstrennung)
    can_view_audit_log = models.BooleanField(default=False, verbose_name="Audit-Log anzeigen")
    can_export_audit_log = models.BooleanField(default=False, verbose_name="Audit-Log exportieren und prüfen")

    # API Access
    can_access_api = models.BooleanField(default=False, verbose_name="API-Zugang")
    can_access_oparl_api = models.BooleanField(default=True, verbose_name="OParl-API-Zugang")

    # Role metadata
    is_admin = models.BooleanField(
        default=False,
        verbose_name="Administrator",
        help_text="Hat alle Berechtigungen",
    )
    is_system_role = models.BooleanField(
        default=False,
        verbose_name="Systemrolle",
        help_text="Kann nicht gelöscht werden",
    )
    # Rechte des Katalogs (Issue #775, apps/session/rechte/katalog.py): sortierte Liste der Kennungen; leer (NULL), solange
    # die Rolle nie über die Matrix gespeichert wurde – dann folgen ihre Rechte ganz den Häkchen oben. Bei einem
    # Widerspruch gilt das Häkchen (``katalog.abgeglichen``); setzen nur über ``katalog.rechte_setzen``.
    rechte = models.JSONField(null=True, blank=True, default=None, editable=False, verbose_name="Rechte")
    # Rolle mit früheren Zuweisungen: deaktiviert statt gelöscht, damit deren Nachweis bleibt (ADR „Rechte mit
    # Geltungsbereich“). Sie gewährt nichts und steht nirgends zur Auswahl.
    is_active = models.BooleanField(default=True, db_default=True, editable=False, verbose_name="Aktiv")
    priority = models.PositiveIntegerField(default=50, verbose_name="Priorität")
    color = models.CharField(max_length=7, default="#6b7280", verbose_name="Farbe")

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "session_roles"
        verbose_name = "Session-Rolle"
        verbose_name_plural = "Session-Rollen"
        # Eindeutige Namen je Mandant prüft der Befehl (apps/session/befehle/rollen.py): Der Name ist verschlüsselt
        ordering = ["-priority", "created_at"]

    def __str__(self):
        return f"{self.name} ({self.tenant.name})"

    def has_permission(self, permission: str) -> bool:
        """Gewährt die Rolle das Recht (Kennung des Katalogs oder bisheriger Rechtename)?"""
        from .rechte import katalog

        return katalog.LEITRECHTE.get(permission, permission) in katalog.rechte_der_rolle(self)

    @classmethod
    def create_default_roles(cls, tenant: SessionTenant) -> dict:
        """Create default roles for a new tenant."""
        return {
            key: cls.objects.create(tenant=tenant, is_system_role=True, **values)
            for key, values in cls.default_role_definitions().items()
        }

    @classmethod
    def ensure_default_roles(cls, tenant: SessionTenant) -> dict:
        """
        Fehlende Standardrollen ergänzen, vorhandene (gleicher Name) unverändert lassen (Issue #317).

        Für das idempotente Anlegen eines Mandanten und für Bestandsmandanten, denen z. B. die
        Kontrollrollen „Revision“ und „Datenschutz“ (Issue #221) noch fehlen. Gibt die neu
        angelegten Rollen zurück.
        """
        vorhanden = set(cls.objects.filter(tenant=tenant).values_list("name", flat=True))
        return {
            key: cls.objects.create(tenant=tenant, is_system_role=True, **values)
            for key, values in cls.default_role_definitions().items()
            if values["name"] not in vorhanden
        }

    @classmethod
    def default_role_definitions(cls) -> dict[str, dict[str, Any]]:
        """Alle Standardrollen in Anlagereihenfolge: Fachrollen, Rollen der Verwaltung, danach die Kontrollrollen."""
        return {**cls.BASE_ROLES, **cls.VERWALTUNG_ROLES, **cls.CONTROL_ROLES}

    #: Fachliche Standardrollen jedes Mandanten
    BASE_ROLES: dict[str, dict[str, Any]] = {
        "admin": {
            "name": "Administrator",
            "description": "Vollzugriff auf alle Funktionen",
            "is_admin": True,
            "priority": 100,
            "color": "#dc2626",
        },
        "clerk": {
            "name": "Sachbearbeiter",
            "description": "Kann Sitzungen und Vorlagen verwalten",
            "priority": 70,
            "color": "#7c3aed",
            "can_view_meetings": True,
            "can_create_meetings": True,
            "can_edit_meetings": True,
            "can_view_non_public_meetings": True,
            "can_view_papers": True,
            "can_create_papers": True,
            "can_edit_papers": True,
            "can_view_non_public_papers": True,
            "can_view_applications": True,
            "can_process_applications": True,
            "can_view_protocols": True,
            "can_create_protocols": True,
            "can_edit_protocols": True,
            "can_manage_attendance": True,
            "can_conduct_meetings": True,
        },
        "recorder": {
            "name": "Protokollant",
            "description": "Kann Protokolle erstellen und bearbeiten",
            "priority": 60,
            "color": "#2563eb",
            "can_view_meetings": True,
            "can_view_non_public_meetings": True,
            "can_view_papers": True,
            "can_view_non_public_papers": True,
            "can_view_protocols": True,
            "can_create_protocols": True,
            "can_edit_protocols": True,
            "can_manage_attendance": True,
            "can_conduct_meetings": True,
        },
        "viewer": {
            "name": "Lesezugriff",
            "description": "Nur Anzeige von Informationen",
            "priority": 10,
            "color": "#6b7280",
            "can_view_meetings": True,
            "can_view_papers": True,
            "can_view_applications": True,
            "can_view_protocols": True,
        },
    }

    #: Mitgelieferte Rollen für Verwaltungen (Issue #775, Landesprofil Niedersachsen): Mischungen derselben Häkchen wie die
    #: Fachrollen, alle ausdrücklich gesetzt (die Vorgabewerte des Modells schalten Sichtrechte an). Neue Mandanten
    #: erhalten sie mit den übrigen Standardrollen, Bestandsmandanten mit ``manage.py session_standardrollen``.
    VERWALTUNG_ROLES: dict[str, dict[str, Any]] = {
        "session_office": {
            "name": "Sitzungsdienst",
            "description": "Sitzungen planen, laden, leiten, nachbereiten und löschen; Gremien und Besetzungen pflegen",
            "priority": 80,
            "color": "#9333ea",
            "can_view_dashboard": True,
            "can_access_oparl_api": False,
            "can_view_meetings": True,
            "can_create_meetings": True,
            "can_edit_meetings": True,
            "can_delete_meetings": True,
            "can_view_non_public_meetings": True,
            "can_view_papers": True,
            "can_view_non_public_papers": True,
            "can_view_applications": True,
            "can_process_applications": True,
            "can_view_protocols": True,
            "can_create_protocols": True,
            "can_edit_protocols": True,
            "can_manage_attendance": True,
            "can_conduct_meetings": True,
            "can_manage_organizations": True,
        },
        "division": {
            "name": "Dezernat",
            "description": "Vorlagen lesen und freigeben; auf die Ämter des Dezernats begrenzt über Rechte mit Geltungsbereich",
            "priority": 75,
            "color": "#b45309",
            "can_view_dashboard": True,
            "can_access_oparl_api": False,
            "can_view_meetings": True,
            "can_view_non_public_meetings": True,
            "can_view_papers": True,
            "can_view_non_public_papers": True,
            "can_approve_papers": True,
            "can_view_applications": True,
            "can_view_protocols": True,
        },
        "executive_office": {
            "name": "Büro der Verwaltungsleitung",
            "description": "Büro der Hauptverwaltungsbeamtin oder des Hauptverwaltungsbeamten: Vorlagen freigeben, "
            "Anträge entgegennehmen",
            "priority": 75,
            "color": "#be123c",
            "can_view_dashboard": True,
            "can_access_oparl_api": False,
            "can_view_meetings": True,
            "can_view_non_public_meetings": True,
            "can_view_papers": True,
            "can_view_non_public_papers": True,
            "can_approve_papers": True,
            "can_view_applications": True,
            "can_process_applications": True,
            "can_view_protocols": True,
        },
        "dept_head": {
            "name": "Amtsleitung",
            "description": "Vorlagen erstellen, bearbeiten und freigeben; auf das Amt begrenzt über Rechte mit Geltungsbereich",
            "priority": 65,
            "color": "#0e7490",
            "can_view_dashboard": True,
            "can_access_oparl_api": False,
            "can_view_meetings": True,
            "can_view_non_public_meetings": True,
            "can_view_papers": True,
            "can_create_papers": True,
            "can_edit_papers": True,
            "can_view_non_public_papers": True,
            "can_approve_papers": True,
            "can_view_applications": True,
            "can_view_protocols": True,
        },
        "treasury": {
            "name": "Kämmerei",
            "description": "Sitzungsgeld und Pauschalen erfassen, prüfen, anordnen und exportieren; Sätze, Zahlungsempfänger "
            "und Bankdaten pflegen",
            "priority": 50,
            "color": "#15803d",
            "can_view_dashboard": True,
            "can_access_oparl_api": False,
            "can_view_meetings": True,
            "can_view_papers": True,
            "can_view_applications": False,
            "can_view_protocols": False,
            "can_manage_allowances": True,
        },
    }
    #: Standardrollen für die Protokollkontrolle (Issue #221). Nur das Protokoll, keine Fachrechte:
    #: Wer prüft, braucht keinen Zugriff auf Sitzungs- oder Vorlageninhalte.
    CONTROL_ROLES: dict[str, dict[str, Any]] = {
        "revision": {
            "name": "Revision",
            "description": "Rechnungsprüfung: Protokoll einsehen, exportieren und auf Manipulation prüfen",
            "priority": 20,
            "color": "#0f766e",
            "can_view_meetings": False,
            "can_view_papers": False,
            "can_view_applications": False,
            "can_view_protocols": False,
            "can_access_oparl_api": False,
            "can_view_audit_log": True,
            "can_export_audit_log": True,
        },
        "privacy": {
            "name": "Datenschutz",
            "description": "Datenschutzbeauftragte: Protokoll einsehen, exportieren und auf Manipulation prüfen",
            "priority": 20,
            "color": "#0369a1",
            "can_view_meetings": False,
            "can_view_papers": False,
            "can_view_applications": False,
            "can_view_protocols": False,
            "can_access_oparl_api": False,
            "can_view_audit_log": True,
            "can_export_audit_log": True,
        },
    }


class SessionUser(models.Model):
    """
    User membership in a Session tenant.

    Links Django users to Session tenants with role-based permissions.
    """

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="session_memberships",
        verbose_name="Benutzer",
    )
    tenant = models.ForeignKey(
        SessionTenant,
        on_delete=models.CASCADE,
        related_name="users",
        verbose_name="Mandant",
    )

    # Roles (multiple allowed)
    roles = models.ManyToManyField(
        SessionRole,
        blank=True,
        related_name="users",
        verbose_name="Rollen",
    )

    # Optional link to OParl person
    oparl_person = models.ForeignKey(
        "insight_core.OParlPerson",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="session_users",
        verbose_name="OParl-Person",
    )

    # User-specific settings
    settings = models.JSONField(default=dict, blank=True, verbose_name="Einstellungen")

    # Ämterstruktur (Issue #81): Zuordnung zu Ämtern/Fachbereichen
    # (SessionOrganization mit organization_type="department") für die
    # Mitzeichnung von Vorlagen.
    departments = models.ManyToManyField(
        "SessionOrganization",
        blank=True,
        related_name="assigned_users",
        verbose_name="Ämter/Fachbereiche",
    )

    # Status
    is_active = models.BooleanField(default=True, verbose_name="Aktiv")
    joined_at = models.DateTimeField(auto_now_add=True, verbose_name="Beigetreten")
    last_access = models.DateTimeField(blank=True, null=True, verbose_name="Letzter Zugriff")

    class Meta:
        db_table = "session_users"
        verbose_name = "Session-Benutzer"
        verbose_name_plural = "Session-Benutzer"
        unique_together = ["user", "tenant"]
        ordering = ["-joined_at"]

    def __str__(self):
        return f"{self.user.email} @ {self.tenant.name}"

    def has_permission(self, permission: str) -> bool:
        """Check if user has a specific permission through any role."""
        return any(role.has_permission(permission) for role in self.roles.all())

    def is_admin(self) -> bool:
        """Check if user is an administrator."""
        from .rechte.rollen import ist_administration

        return ist_administration(self, frisch=True)


class SessionInvitation(Mandantenbezug, HashedTokenMixin, models.Model):
    """
    Einladung eines Benutzers in einen Session-Mandanten (Issue #27).

    Vorbild: Work-Einladungsflow (tenants.UserInvitation). Ermöglicht das
    Einladen per E-Mail mit vorbelegten Rollen — auch für Personen, die
    noch kein Konto haben.

    Gespeichert wird nur der SHA-256-Hash des Tokens (apps/common/tokens.py); das Token steht einmal
    in der Einladungsmail. Erneutes Senden erzeugt einen neuen Link.
    """

    #: Weg zum Mandanten für die verschlüsselten Felder (apps/common/feldverschluesselung.py)
    mandanten_pfad = "tenant"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)

    tenant = models.ForeignKey(
        SessionTenant,
        on_delete=models.CASCADE,
        related_name="invitations",
        verbose_name="Mandant",
    )

    # Adresse verschlüsselt (#1695): gesucht wird unter den offenen Einladungen nach dem Laden (``mit_adresse``)
    email = VerschluesseltesTextfeld(max_length=254, verbose_name="E-Mail", einzeilig=True, validators=[validate_email])
    token = models.CharField(
        max_length=64, unique=True, default=unusable_token_hash, editable=False, verbose_name="Token (SHA-256)"
    )

    # Vorbelegte Rollen
    roles = models.ManyToManyField(
        SessionRole,
        blank=True,
        related_name="invitations",
        verbose_name="Rollen",
    )

    invited_by = models.ForeignKey(
        SessionUser,
        on_delete=models.SET_NULL,
        null=True,
        related_name="sent_invitations",
        verbose_name="Eingeladen von",
    )

    created_at = models.DateTimeField(auto_now_add=True)
    expires_at = models.DateTimeField(verbose_name="Gültig bis")
    accepted_at = models.DateTimeField(blank=True, null=True, verbose_name="Angenommen am")
    accepted_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="accepted_session_invitations",
        verbose_name="Angenommen von",
    )

    class Meta:
        db_table = "session_invitations"
        verbose_name = "Session-Einladung"
        verbose_name_plural = "Session-Einladungen"
        ordering = ["-created_at"]

    def __str__(self):
        return f"Einladung für {self.email} zu {self.tenant.name}"

    @property
    def is_valid(self) -> bool:
        """Einladung noch offen und nicht abgelaufen?"""
        return self.accepted_at is None and timezone.now() < self.expires_at

    @classmethod
    def create_for_tenant(cls, tenant, email: str, invited_by=None, roles=None, valid_days: int = 7):
        """Neue Einladung; das Token für den Link steht nur in ``plain_token`` (gespeichert wird der Hash)."""
        from datetime import timedelta

        invitation = cls(
            tenant=tenant,
            email=email.lower().strip(),
            invited_by=invited_by,
            expires_at=timezone.now() + timedelta(days=valid_days),
        )
        invitation.issue_token()
        invitation.save()
        if roles:
            for role in roles:
                if role.tenant_id != tenant.id:
                    invitation.delete()
                    raise ValueError(f"Rolle '{role.name}' gehört nicht zu diesem Mandanten.")
            invitation.roles.set(roles)
        return invitation


class SessionDelegation(models.Model):
    """
    Vertretung eines Session-Nutzers für einen Zeitraum (Issue #222).

    Wirkt nur vom ersten bis einschließlich zum letzten Tag und nur im gewählten Umfang:

    - Freigaben und Genehmigungen: Vorlagen freigeben und Niederschriften genehmigen,
      soweit die vertretene Person es selbst darf
    - Arbeitsvorrat: offene Mitzeichnungen der Ämter der vertretenen Person
    - Benachrichtigungen: E-Mails an die vertretene Person gehen in Kopie an die Vertretung

    Die Vertretung darf nie mehr als die vertretene Person. Rechte aus einer Vertretung werden
    nicht weitergereicht (keine Kettenvertretung), und das Vier-Augen-Prinzip gilt auch hier.
    Aufgehobene Vertretungen bleiben als Nachweis erhalten.
    """

    SCOPE_FIELDS = {
        "approvals": "scope_approvals",
        "worklist": "scope_worklist",
        "notifications": "scope_notifications",
    }

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    tenant = models.ForeignKey(
        SessionTenant,
        on_delete=models.CASCADE,
        related_name="delegations",
        verbose_name="Mandant",
    )
    principal = models.ForeignKey(
        SessionUser,
        on_delete=models.CASCADE,
        related_name="delegations_given",
        verbose_name="Vertretene Person",
    )
    deputy = models.ForeignKey(
        SessionUser,
        on_delete=models.CASCADE,
        related_name="delegations_received",
        verbose_name="Vertretung",
    )
    start_date = models.DateField(verbose_name="Von")
    end_date = models.DateField(verbose_name="Bis einschließlich")

    # Umfang
    scope_approvals = models.BooleanField(default=True, verbose_name="Freigaben und Genehmigungen")
    scope_worklist = models.BooleanField(default=True, verbose_name="Arbeitsvorrat")
    scope_notifications = models.BooleanField(default=True, verbose_name="Benachrichtigungen")

    created_by = models.ForeignKey(
        SessionUser,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="+",
        verbose_name="Eingetragen von",
    )
    created_at = models.DateTimeField(auto_now_add=True)
    revoked_at = models.DateTimeField(null=True, blank=True, verbose_name="Aufgehoben am")
    revoked_by = models.ForeignKey(
        SessionUser,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="+",
        verbose_name="Aufgehoben von",
    )

    class Meta:
        db_table = "session_delegations"
        verbose_name = "Vertretung"
        verbose_name_plural = "Vertretungen"
        ordering = ["start_date", "created_at"]
        indexes = [
            models.Index(fields=["tenant", "deputy", "end_date"]),
            models.Index(fields=["tenant", "principal", "end_date"]),
        ]
        constraints = [
            models.CheckConstraint(
                condition=~models.Q(principal=models.F("deputy")),
                name="session_delegation_not_self",
            ),
            models.CheckConstraint(
                condition=models.Q(end_date__gte=models.F("start_date")),
                name="session_delegation_period",
            ),
        ]

    def __str__(self) -> str:
        return (
            f"{self.deputy.user.email} vertritt {self.principal.user.email} "
            f"({self.start_date:%d.%m.%Y}–{self.end_date:%d.%m.%Y})"
        )

    @property
    def state(self) -> str:
        """Zustand für die Übersicht: aktiv, geplant, beendet oder aufgehoben."""
        if self.revoked_at is not None:
            return "revoked"
        today = timezone.localdate()
        if self.start_date > today:
            return "planned"
        return "active" if self.end_date >= today else "ended"

    @property
    def scope_labels(self) -> list[str]:
        """Beschriftungen des gewählten Umfangs."""
        return [
            str(self._meta.get_field(name).verbose_name) for name in self.SCOPE_FIELDS.values() if getattr(self, name)
        ]


class SessionRoleAssignment(Mandantenbezug, models.Model):
    """
    Rollenzuweisung: eine Rolle für ein Konto, einen Geltungsbereich und einen Zeitraum (Issue #772).

    Bis auf die Aufhebung unveränderlich; eine Änderung ist Aufhebung plus neue Zuweisung, aufgehoben wird nur über
    ``rechte.zuweisungen.aufheben``. Aufgehobene Zuweisungen bleiben als Nachweis. Im Übergang bleibt
    ``SessionUser.roles`` maßgeblich für mandantenweite, unbefristete Rollen; zu jedem solchen Paar gibt es eine
    gespiegelte Zuweisung (``apps.session.rechte``).

    Die Fremdschlüssel löschen in PostgreSQL selbst mit (Migration ``*_rollenzuweisungen_spiegeln``), damit ein
    älteres Image, das diese Tabelle nicht kennt, Konten, Rollen und Mandanten weiter löschen kann. Djangos
    ``DB_CASCADE``/``DB_SET_NULL`` gehen hier nicht: Konto, Rolle und Mandant verweisen selbst mit Python-Löschregeln
    weiter, und Django verbietet gemischte Ketten (Systemprüfung ``fields.E323``).
    """

    #: Weg zum Mandanten für die verschlüsselten Felder (apps/common/feldverschluesselung.py)
    mandanten_pfad = "tenant"

    SCOPE_TENANT = "mandant"
    SCOPE_BODY = "koerperschaft"
    SCOPE_ORGANIZATION = "gremium"
    SCOPE_DEPARTMENT = "amt"
    SCOPE_CHOICES = [
        (SCOPE_TENANT, "Mandant"),
        (SCOPE_BODY, "Körperschaft"),
        (SCOPE_ORGANIZATION, "Gremium"),
        (SCOPE_DEPARTMENT, "Amt"),
    ]

    SOURCE_MANUAL = "manuell"
    SOURCE_MANDATE = "mandat"
    SOURCE_POSITION = "stelle"
    SOURCE_DELEGATION = "vertretung"
    SOURCE_MIGRATION = "migration"
    SOURCE_CHOICES = [
        (SOURCE_MANUAL, "Manuell"),
        (SOURCE_MANDATE, "Mandat"),
        (SOURCE_POSITION, "Stelle"),
        (SOURCE_DELEGATION, "Vertretung"),
        (SOURCE_MIGRATION, "Migration"),
    ]

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    tenant = models.ForeignKey(
        SessionTenant,
        on_delete=models.CASCADE,
        related_name="role_assignments",
        verbose_name="Mandant",
    )
    user = models.ForeignKey(
        SessionUser,
        on_delete=models.CASCADE,
        related_name="role_assignments",
        verbose_name="Konto",
    )
    role = models.ForeignKey(
        SessionRole,
        on_delete=models.CASCADE,
        related_name="assignments",
        verbose_name="Rolle",
    )
    scope_type = models.CharField(
        max_length=20,
        choices=SCOPE_CHOICES,
        default=SCOPE_TENANT,
        verbose_name="Geltungsbereich",
    )
    scope_id = models.UUIDField(
        null=True,
        blank=True,
        verbose_name="Kennung des Geltungsbereichs",
        help_text="Körperschaft, Gremium oder Amt; leer für den ganzen Mandanten",
    )
    valid_from = models.DateField(null=True, blank=True, verbose_name="Gültig ab")
    valid_until = models.DateField(null=True, blank=True, verbose_name="Gültig bis einschließlich")
    source = models.CharField(
        max_length=20,
        choices=SOURCE_CHOICES,
        default=SOURCE_MANUAL,
        verbose_name="Quelle",
    )
    note = VerschluesseltesTextfeld(max_length=500, blank=True, verbose_name="Vermerk", einzeilig=True)
    #: Nur bei einem Amt: zeichnet für das Amt mit und gibt Stellungnahmen ab (``rechte.aemter``)
    responsible = models.BooleanField(default=False, db_default=False, verbose_name="Zuständig für das Amt")

    created_by = models.ForeignKey(
        SessionUser,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="+",
        verbose_name="Angelegt von",
    )
    created_at = models.DateTimeField(auto_now_add=True, verbose_name="Angelegt am")
    revoked_at = models.DateTimeField(null=True, blank=True, verbose_name="Aufgehoben am")
    revoked_by = models.ForeignKey(
        SessionUser,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="+",
        verbose_name="Aufgehoben von",
    )

    class Meta:
        db_table = "session_role_assignments"
        verbose_name = "Rollenzuweisung"
        verbose_name_plural = "Rollenzuweisungen"
        ordering = ["created_at"]
        # Kein eigener Index: Gelesen wird je Konto (``user``, Index des Fremdschlüssels) und je Mandant (``tenant``)
        constraints = [
            # Höchstens eine aktive Spiegelzuweisung (mandantenweit, unbefristet) je Konto und Rolle
            models.UniqueConstraint(
                fields=["user", "role"],
                condition=models.Q(
                    revoked_at__isnull=True,
                    scope_type="mandant",
                    valid_from__isnull=True,
                    valid_until__isnull=True,
                ),
                name="session_rz_spiegel_eindeutig",
            ),
            models.CheckConstraint(
                condition=models.Q(valid_from__isnull=True)
                | models.Q(valid_until__isnull=True)
                | models.Q(valid_until__gte=models.F("valid_from")),
                name="session_rz_zeitraum",
            ),
            models.CheckConstraint(
                condition=models.Q(scope_type="mandant", scope_id__isnull=True)
                | (~models.Q(scope_type="mandant") & models.Q(scope_id__isnull=False)),
                name="session_rz_bereich",
            ),
            models.CheckConstraint(
                condition=models.Q(responsible=False) | models.Q(scope_type="amt"),
                name="session_rz_zustaendig",
            ),
        ]

    def __str__(self) -> str:
        return f"{self.role.name} für {self.user.user.email} ({self.get_scope_type_display()})"

    def save(self, *args: Any, **kwargs: Any) -> None:
        """Nur neu anlegen: Eine bestehende Zuweisung ändert sich nur durch ``rechte.zuweisungen.aufheben``."""
        if not self._state.adding:
            raise ValueError("Rollenzuweisungen sind unveränderlich; eine Änderung ist Aufhebung plus neue Zuweisung.")
        super().save(*args, **kwargs)

    @property
    def is_mirror(self) -> bool:
        """Spiegel eines Eintrags in ``SessionUser.roles``: mandantenweit und unbefristet."""
        return self.scope_type == self.SCOPE_TENANT and self.valid_from is None and self.valid_until is None


# =============================================================================
# MANDANTENGRUPPEN UND LEITSTELLE (Issue #317)
# =============================================================================


class SessionTenantGroup(models.Model):
    """
    Mandantengruppe mit Leitstelle (Issue #317), z. B. die Bezirksämter eines Stadtstaats.

    Die Leitstelle sieht auf einer Übersichtsseite die Arbeitsvorräte, Fristen, Sitzungen und
    Kennzahlen aller Mandanten der Gruppe. Die Gruppe öffnet keinen Zugang zu den Mandanten selbst:
    Arbeiten, Lesen einzelner Vorgänge und Nichtöffentliches gibt es nur über eine echte
    Mitgliedschaft im Mandanten (SessionUser). Schlüssel und Ö/NÖ-Rechte bleiben je Mandant getrennt.

    Gepflegt wird die Gruppe im Django-Admin (Superuser bzw. Staff mit Modellrechten).
    """

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    name = models.CharField(max_length=200, verbose_name="Name")
    slug = models.SlugField(max_length=100, unique=True, verbose_name="URL-Kürzel")
    description = models.TextField(blank=True, verbose_name="Beschreibung")
    tenants = models.ManyToManyField(
        SessionTenant,
        through="SessionTenantGroupTenant",
        related_name="tenant_groups",
        blank=True,
        verbose_name="Mandanten",
    )
    is_active = models.BooleanField(default=True, verbose_name="Aktiv")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "session_tenant_groups"
        verbose_name = "Mandantengruppe"
        verbose_name_plural = "Mandantengruppen"
        ordering = ["name"]

    def __str__(self) -> str:
        return self.name


class SessionTenantGroupTenant(models.Model):
    """
    Zugehörigkeit eines Mandanten zu einer Mandantengruppe (Issue #317).

    Ein Mandant gehört höchstens einer Gruppe an (``tenant`` ist eindeutig): So bleibt für jeden
    Mandanten klar, welche Leitstelle seine Übersicht sieht, und die Liste der Personen mit
    mandantenübergreifender Sicht wächst nicht über mehrere Gruppen unbemerkt an.
    """

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    group = models.ForeignKey(
        SessionTenantGroup,
        on_delete=models.CASCADE,
        related_name="tenant_links",
        verbose_name="Mandantengruppe",
    )
    tenant = models.OneToOneField(
        SessionTenant,
        on_delete=models.CASCADE,
        related_name="group_link",
        verbose_name="Mandant",
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "session_tenant_group_tenants"
        verbose_name = "Mandant der Gruppe"
        verbose_name_plural = "Mandanten der Gruppe"
        ordering = ["tenant__name"]

    def __str__(self) -> str:
        return f"{self.tenant} in {self.group}"


class SessionTenantGroupMembership(models.Model):
    """
    Mitgliedschaft in der Leitstelle einer Mandantengruppe (Issue #317).

    Die Gruppenrolle gilt nur für die Leitstellen-Übersicht. Sie ersetzt keine Rolle im Mandanten
    und öffnet keine Mandantenseite.
    """

    ROLE_LEITSTELLE = "leitstelle"
    ROLE_KENNZAHLEN = "kennzahlen"
    ROLE_CHOICES = [
        (ROLE_LEITSTELLE, "Leitstelle (Arbeitsvorräte, Fristen, Sitzungen, Kennzahlen, Suche)"),
        (ROLE_KENNZAHLEN, "Kennzahlen (nur Zählwerte je Mandant)"),
    ]

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    group = models.ForeignKey(
        SessionTenantGroup,
        on_delete=models.CASCADE,
        related_name="memberships",
        verbose_name="Mandantengruppe",
    )
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="session_group_memberships",
        verbose_name="Benutzer",
    )
    role = models.CharField(max_length=20, choices=ROLE_CHOICES, default=ROLE_LEITSTELLE, verbose_name="Gruppenrolle")
    note = models.CharField(max_length=255, blank=True, verbose_name="Vermerk", help_text="z. B. Anlass der Freigabe")
    is_active = models.BooleanField(default=True, verbose_name="Aktiv")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "session_tenant_group_memberships"
        verbose_name = "Leitstellen-Mitgliedschaft"
        verbose_name_plural = "Leitstellen-Mitgliedschaften"
        ordering = ["group__name", "created_at"]
        constraints = [
            models.UniqueConstraint(fields=["group", "user"], name="uniq_session_tenant_group_member"),
        ]

    def __str__(self) -> str:
        return f"{self.user} – {self.group} ({self.get_role_display()})"

    @property
    def sees_worklists(self) -> bool:
        """Listen, Fristen, Sitzungen und Suche – nicht nur Zählwerte."""
        return self.role == self.ROLE_LEITSTELLE


# =============================================================================
# ORGANIZATION MODELS
# =============================================================================


class SessionOrganization(Mandantenbezug, models.Model):
    """
    Organization/Committee within Session.

    Extends OParlOrganization with Session-specific fields.
    """

    #: Weg zum Mandanten für die verschlüsselten Felder (apps/common/feldverschluesselung.py)
    mandanten_pfad = "tenant"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    tenant = models.ForeignKey(
        SessionTenant,
        on_delete=models.CASCADE,
        related_name="organizations",
        verbose_name="Mandant",
    )
    # Körperschaft (Issue #756): Pflicht im Modell (save() setzt die Standardkörperschaft), in der Datenbank
    # nullbar, damit ein älteres Image auf dem neuen Schema weiter Gremien anlegen kann. Leer gilt beim Lesen
    # als Standardkörperschaft (body_service.body_q); jeder migrate-Lauf ordnet solche Nachzügler zu.
    body = models.ForeignKey(
        SessionBody,
        on_delete=models.RESTRICT,
        null=True,
        blank=True,
        related_name="organizations",
        verbose_name="Körperschaft",
    )

    # OParl link (optional)
    oparl_organization = models.OneToOneField(
        "insight_core.OParlOrganization",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="session_organization",
        verbose_name="OParl-Gremium",
    )

    # Basic info
    name = VerschluesseltesTextfeld(max_length=500, verbose_name="Name", einzeilig=True)
    short_name = VerschluesseltesTextfeld(max_length=100, blank=True, verbose_name="Kurzname", einzeilig=True)
    # Ortsrat bzw. Stadtbezirksrat, Gruppe und Jugendbeteiligungsgremium seit Issue #757 (z. B. §§ 36, 57, 90
    # NKomVG). Der Hauptausschuss ist ein Ausschuss mit der gesetzlichen Ausschussart „Hauptausschuss“; seinen
    # gesetzlichen Namen je Körperschaftstyp liefert das Landesprofil (state_law_service.legal_designation).
    TYPE_LOCAL_COUNCIL = "local_council"
    TYPE_GROUP = "group"
    TYPE_YOUTH_COUNCIL = "youth_council"
    organization_type = models.CharField(
        max_length=100,
        choices=[
            ("committee", "Ausschuss"),
            ("council", "Rat"),
            (TYPE_LOCAL_COUNCIL, "Ortsrat bzw. Stadtbezirksrat"),
            ("faction", "Fraktion"),
            (TYPE_GROUP, "Gruppe"),
            ("advisory", "Beirat"),
            (TYPE_YOUTH_COUNCIL, "Jugendbeteiligungsgremium"),
            ("commission", "Kommission"),
            ("department", "Amt/Fachbereich"),
            ("other", "Sonstiges"),
        ],
        default="committee",
        verbose_name="Typ",
    )
    # Gesetzlich besonders geregelte Ausschüsse (Issue #138): Landesprofile nehmen sie teils von hybriden
    # Sitzungen aus, z. B. NRW Haupt-, Finanz- und Rechnungsprüfungsausschuss (§ 58a i. V. m. § 57 Abs. 2 GO NRW).
    # Leer heißt „nicht eingeordnet“; „anderer Ausschuss“ ist die geprüfte Aussage, dass keine besondere
    # Art zutrifft. Profile mit ausgenommenen Ausschussarten verlangen die Einordnung, bevor ein Ausschuss
    # hybrid oder digital tagt, dessen Name auf eine dieser Arten hindeutet (meeting_format_service).
    COMMITTEE_KIND_MAIN = "main"
    COMMITTEE_KIND_FINANCE = "finance"
    COMMITTEE_KIND_AUDIT = "audit"
    COMMITTEE_KIND_ORDINARY = "ordinary"
    # Ausschuss nach besonderen Rechtsvorschriften (Issue #757, z. B. Jugendhilfeausschuss, § 73 NKomVG)
    COMMITTEE_KIND_SPECIAL = "special"
    COMMITTEE_KIND_CHOICES = [
        (COMMITTEE_KIND_MAIN, "Hauptausschuss"),
        (COMMITTEE_KIND_FINANCE, "Finanzausschuss"),
        (COMMITTEE_KIND_AUDIT, "Rechnungsprüfungsausschuss"),
        (COMMITTEE_KIND_SPECIAL, "Ausschuss nach besonderen Rechtsvorschriften"),
        (COMMITTEE_KIND_ORDINARY, "Anderer Ausschuss (keine besondere Art)"),
    ]
    committee_kind = models.CharField(
        max_length=20,
        choices=COMMITTEE_KIND_CHOICES,
        blank=True,
        default="",
        db_default="",
        verbose_name="Gesetzliche Ausschussart",
        help_text="Für Sitzungsformate: Haupt-, Finanz- und Rechnungsprüfungsausschuss haben im Kommunalrecht "
        "teils besondere Regeln",
    )
    # Örtliche Abweichung für hybride Sitzungen (Issue #757): Die Hauptsatzung kann für Ausschüsse anderes
    # bestimmen als für die Vertretung (z. B. § 64 Abs. 8 NKomVG). Leer: Regel des Landesprofils.
    REMOTE_LOCAL_EXCLUDED = "excluded"
    REMOTE_LOCAL_CHOICES = [
        ("", "Wie im Landesprofil"),
        (REMOTE_LOCAL_EXCLUDED, "Laut Hauptsatzung keine Zuschaltung"),
    ]
    remote_local_rule = models.CharField(
        max_length=20,
        choices=REMOTE_LOCAL_CHOICES,
        blank=True,
        default="",
        db_default="",
        verbose_name="Zuschaltung (örtliche Regel)",
        help_text="Abweichung der Hauptsatzung für dieses Gremium, z. B. keine hybriden Ausschusssitzungen",
    )

    # Hierarchy
    parent = models.ForeignKey(
        "self",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="children",
        verbose_name="Übergeordnetes Gremium",
    )

    # Members
    members = models.ManyToManyField(
        "SessionPerson",
        through="SessionOrganizationMembership",
        through_fields=("organization", "person"),
        related_name="organizations",
        verbose_name="Mitglieder",
    )

    # Öffentlichkeit der Sitzungen (Issue #757): Standard nach Landesrecht und Geschäftsordnung oder abweichend am
    # Gremium; Termine nichtöffentlicher Sitzungen lassen sich veröffentlichen (Datum und Gremium, ohne Inhalte).
    # Ein stets nichtöffentlicher Ausschuss (z. B. Hauptausschuss, § 78 Abs. 2 NKomVG) tagt immer nichtöffentlich.
    PUBLICITY_PUBLIC = "public"
    PUBLICITY_NON_PUBLIC = "non_public"
    PUBLICITY_CHOICES = [
        ("", "Nach Landesrecht und Geschäftsordnung"),
        (PUBLICITY_PUBLIC, "Öffentlich"),
        (PUBLICITY_NON_PUBLIC, "Nichtöffentlich"),
    ]
    publicity = models.CharField(
        max_length=20,
        choices=PUBLICITY_CHOICES,
        blank=True,
        default="",
        db_default="",
        verbose_name="Öffentlichkeit der Sitzungen",
        help_text="Vorgabe für neue Sitzungen",
    )
    publish_dates = models.BooleanField(
        default=False,
        db_default=False,
        verbose_name="Termine nichtöffentlicher Sitzungen veröffentlichen",
        help_text="Datum, Uhrzeit und Gremium erscheinen in der OParl-Schnittstelle und im Bürgerportal, ohne "
        "Tagesordnung, Ort und Unterlagen",
    )
    # Rechte aus dem Mandat (Issue #761): Abweichung für dieses Gremium von der Regel der Körperschaft. Sie gilt für
    # alle, die dem Gremium nicht angehören (Mitglieder der Vertretung, Fraktionsvorsitz), nie für seine Mitglieder.
    mandate_access = models.CharField(
        max_length=10,
        choices=MANDATE_ACCESS_CHOICES,
        blank=True,
        default="",
        db_default="",
        verbose_name="Einsicht für Mandatstragende anderer Gremien",
        help_text="Was Mitglieder der Vertretung und der Fraktionsvorsitz sehen, wenn sie dem Gremium nicht angehören",
    )

    # Settings
    default_meeting_location = VerschluesseltesTextfeld(
        max_length=255, blank=True, verbose_name="Standardort für Sitzungen", einzeilig=True
    )
    default_meeting_start_time = models.TimeField(blank=True, null=True, verbose_name="Standardzeit für Sitzungen")

    # Sitzungsdienst-Stammdaten
    meeting_frequency = VerschluesseltesTextfeld(
        max_length=100,
        blank=True,
        verbose_name="Sitzungsturnus",
        help_text="z. B. monatlich, 6-wöchentlich, nach Bedarf",
        einzeilig=True,
    )
    invitation_period_days = models.PositiveIntegerField(
        default=7,
        verbose_name="Ladungsfrist (Tage)",
        help_text="Frist zwischen Ladung und Sitzung gemäß Geschäftsordnung",
    )
    target_member_count = models.PositiveIntegerField(
        null=True,
        blank=True,
        verbose_name="Mitgliederzahl (Soll)",
    )

    # Allowance settings
    allowance_amount = models.DecimalField(
        max_digits=8,
        decimal_places=2,
        default=Decimal("0.00"),
        verbose_name="Sitzungsgeld",
    )
    allowance_currency = models.CharField(max_length=3, default="EUR", verbose_name="Währung")

    # Status
    is_active = models.BooleanField(default=True, verbose_name="Aktiv")
    start_date = models.DateField(blank=True, null=True, verbose_name="Startdatum")
    end_date = models.DateField(blank=True, null=True, verbose_name="Enddatum")

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    #: ``modified`` der OParl-Schnittstelle über Änderungen hinweg, die nicht öffentlich sind (Issue #1229): War die
    #: letzte Änderung eine erfasste, die die Öffentlichkeit nicht erfährt (``nonpublic_updated_at`` gleich
    #: ``updated_at``), gilt dieser Zeitpunkt, sonst ``updated_at`` (``hub.ris.mapping.session.public_modified``).
    public_modified_at = models.DateTimeField("Öffentlich geändert am", null=True, blank=True, editable=False)
    nonpublic_updated_at = models.DateTimeField(
        "Zuletzt nichtöffentlich geändert am", null=True, blank=True, editable=False
    )

    class Meta:
        db_table = "session_organizations"
        verbose_name = "Gremium"
        verbose_name_plural = "Gremien"
        ordering = ["created_at"]  # Name verschlüsselt (#1695): nach dem Laden sortieren (sortiert())

    def __str__(self):
        return self.name

    def clean(self) -> None:
        super().clean()
        if self.body_id is not None and self.tenant_id is not None and self.body.tenant_id != self.tenant_id:
            raise ValidationError({"body": "Die Körperschaft muss zum Mandanten des Gremiums gehören."})

    def save(self, *args: Any, **kwargs: Any) -> None:
        # Ohne Angabe gehört ein Gremium zur Standardkörperschaft (Issue #756) – auf jedem Anlageweg
        if self.body_id is None and self.tenant_id is not None:
            from .services import body_service

            self.body = body_service.default_body(self.tenant)
            update_fields = kwargs.get("update_fields")
            if update_fields is not None:
                kwargs["update_fields"] = {*update_fields, "body"}
        super().save(*args, **kwargs)


class SessionPerson(EncryptionMixin, models.Model):
    """
    Person within Session (council members, etc.).

    Extends OParlPerson with Session-specific fields.

    Security: Kontaktdaten (Telefon, Adresse) und Bankdaten (Kontoinhaber,
    IBAN, BIC) werden AES-256-GCM-verschlüsselt gespeichert (Tenant-Key).
    Zugriff über die generierten Accessoren, z. B.
    person.set_bank_iban_encrypted("DE...") / person.get_bank_iban_decrypted().
    """

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    tenant = models.ForeignKey(
        SessionTenant,
        on_delete=models.CASCADE,
        related_name="persons",
        verbose_name="Mandant",
    )

    # OParl link (optional)
    oparl_person = models.OneToOneField(
        "insight_core.OParlPerson",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="session_person",
        verbose_name="OParl-Person",
    )

    # Basic info: mit dem Mandantenschlüssel verschlüsselt (Issue #1695). Nicht mit dem Personenschlüssel: Der Name
    # bleibt nach dem Löschlauf für ausgeschiedene Personen lesbar (Aufbewahrung), Kontakt- und Bankdaten nicht.
    title = VerschluesseltesTextfeld(max_length=50, blank=True, verbose_name="Titel", einzeilig=True)
    given_name = VerschluesseltesTextfeld(max_length=100, verbose_name="Vorname", einzeilig=True)
    family_name = VerschluesseltesTextfeld(max_length=100, verbose_name="Nachname", einzeilig=True)
    form_of_address = VerschluesseltesTextfeld(max_length=50, blank=True, verbose_name="Anrede", einzeilig=True)

    # Contact
    # Mit dem Personenschlüssel verschlüsselt (Issue #1696); gesucht wird im Speicher, veröffentlicht (OParl) nur
    # mit Einwilligung
    email = VerschluesseltesTextfeld(
        max_length=254, blank=True, verbose_name="E-Mail", einzeilig=True, validators=[validate_email], person=SELBST
    )
    # Kontaktdaten veröffentlichen (Issue #319): Die E-Mail erscheint in der OParl-Schnittstelle (und damit
    # im Bürgerportal) nur mit Kennzeichen, Datum und Nachweis der Einwilligung. Telefon und Adresse werden
    # nie veröffentlicht. DB-seitige Defaults, damit ein älteres Image weiter Personen anlegen kann.
    contact_publish = models.BooleanField(
        default=False,
        db_default=False,
        verbose_name="Kontaktdaten veröffentlichen",
        help_text="E-Mail-Adresse in der OParl-Schnittstelle und im Bürgerportal zeigen",
    )
    contact_consent_date = models.DateField(
        null=True,
        blank=True,
        verbose_name="Einwilligung vom",
    )
    # Mit dem Personenschlüssel verschlüsselt (Issue #1696)
    contact_consent_evidence = VerschluesseltesTextfeld(
        person=SELBST,
        einzeilig=True,
        max_length=255,
        blank=True,
        default="",
        db_default="",
        verbose_name="Nachweis der Einwilligung",
        help_text="z. B. „Schriftliche Erklärung, abgelegt in der Mandatsakte“",
    )
    # Bisherige Ablage (Mandantenschlüssel, binär): nur noch gelesen, bis inhalte_verschluesseln den Bestand in die
    # Felder darunter umzieht; der Rückweg schreibt ihn zurück (Issue #1696)
    phone_encrypted = EncryptedTextField(verbose_name="Telefon (bisherige Ablage)")
    address_encrypted = EncryptedTextField(verbose_name="Adresse (bisherige Ablage)")
    bank_account_holder_encrypted = EncryptedTextField(verbose_name="Kontoinhaber (bisherige Ablage)")
    bank_iban_encrypted = EncryptedTextField(verbose_name="IBAN (bisherige Ablage)")
    bank_bic_encrypted = EncryptedTextField(verbose_name="BIC (bisherige Ablage)")
    # Kontakt- und Bankdaten mit dem Personenschlüssel (Issue #1696): nach dem Löschlauf auch in Sicherungen unlesbar.
    # Gelesen und geschrieben über get_<feld>_decrypted() / set_<feld>_encrypted() wie bisher.
    telefon = VerschluesseltesTextfeld(
        blank=True, default="", db_default="", verbose_name="Telefon", einzeilig=True, person=SELBST
    )
    anschrift = VerschluesseltesTextfeld(blank=True, default="", db_default="", verbose_name="Adresse", person=SELBST)
    kontoinhaber = VerschluesseltesTextfeld(
        blank=True, default="", db_default="", verbose_name="Kontoinhaber", einzeilig=True, person=SELBST
    )
    iban = VerschluesseltesTextfeld(
        blank=True, default="", db_default="", verbose_name="IBAN", einzeilig=True, person=SELBST
    )
    bic = VerschluesseltesTextfeld(
        blank=True, default="", db_default="", verbose_name="BIC", einzeilig=True, person=SELBST
    )

    # Zustellweg für Ladungen (Issue #225): E-Mail mit Unterlagen, Portal
    # (Hinweis-Mail ohne Anhänge, Unterlagen und Rückmeldung in mandari Work)
    # oder Brief (keine Mail, Serienbrief-Export für den Postversand)
    delivery_channel = models.CharField(
        max_length=10,
        choices=DELIVERY_CHANNEL_CHOICES,
        default="email",
        verbose_name="Zustellweg für Ladungen",
    )

    # Widerspruch gegen Bild- und Tonaufnahmen (Issue #757, z. B. § 64 Abs. 2 Satz 3 NKomVG): Lässt die
    # Hauptsatzung Aufnahmen oder die Übertragung zu, darf jede bzw. jeder Abgeordnete widersprechen. Bezug
    # zum Livestream (#146). DB-seitige Defaults, damit ein älteres Image weiter Personen anlegen kann.
    recording_objection = models.BooleanField(
        default=False,
        db_default=False,
        verbose_name="Widerspruch gegen Bild- und Tonaufnahmen",
        help_text="Die Person widerspricht Aufnahmen und Übertragungen ihrer Person in Sitzungen",
    )
    recording_objection_date = models.DateField(null=True, blank=True, verbose_name="Widerspruch vom")
    # Ämter erst ab 18 (Issue #757, z. B. § 80 Abs. 4, § 92 Abs. 1, § 105 Abs. 1 NKomVG ab 01.11.2026): nur bei
    # minderjährigen Mitgliedern auszufüllen; ein Datum statt des Geburtsdatums genügt für die Prüfung.
    adult_from = models.DateField(
        null=True,
        blank=True,
        verbose_name="Volljährig ab",
        help_text="Nur bei Minderjährigen: Tag des 18. Geburtstags (Ämter, die das Landesrecht erst ab 18 zulässt)",
    )

    # Mandatskonto (Issue #1899): das Konto dieser Person. Es entsteht nur, indem die Person die Einladung des
    # Sitzungsdienstes annimmt (services/mandatskonten.py), nie über eine gleiche E-Mail-Adresse. Ein Konto kann in
    # mehreren Mandanten mit je einer Person verknüpft sein (mehrere Mandate).
    account = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="session_persons",
        verbose_name="Verknüpftes Konto",
    )
    account_linked_at = models.DateTimeField(null=True, blank=True, verbose_name="Konto verknüpft am")

    # Status
    is_active = models.BooleanField(default=True, verbose_name="Aktiv")
    start_date = models.DateField(blank=True, null=True, verbose_name="Mandatsbeginn")
    end_date = models.DateField(blank=True, null=True, verbose_name="Mandatsende")

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    #: ``modified`` der OParl-Schnittstelle über Änderungen hinweg, die nicht öffentlich sind (Issue #1229): War die
    #: letzte Änderung eine erfasste, die die Öffentlichkeit nicht erfährt (``nonpublic_updated_at`` gleich
    #: ``updated_at``), gilt dieser Zeitpunkt, sonst ``updated_at`` (``hub.ris.mapping.session.public_modified``).
    public_modified_at = models.DateTimeField("Öffentlich geändert am", null=True, blank=True, editable=False)
    nonpublic_updated_at = models.DateTimeField(
        "Zuletzt nichtöffentlich geändert am", null=True, blank=True, editable=False
    )
    #: Kennung des Personenschlüssels im Tresor (Issue #1696); der Schlüssel selbst liegt nie in dieser Datenbank.
    #: Steht als letztes Feld: Ein verschlüsseltes Feld davor vergibt ihn beim ersten Speichern.
    personenschluessel = PersonenschluesselFeld(
        null=True, blank=True, unique=True, editable=False, verbose_name="Personenschlüssel (Kennung)"
    )

    class Meta:
        db_table = "session_persons"
        verbose_name = "Person"
        verbose_name_plural = "Personen"
        # Namen sind verschlüsselt (#1695): Listen sortieren nach dem Laden (sortiert())
        ordering = ["created_at"]
        constraints = [
            # Ein Konto ist je Mandant höchstens eine Person (Issue #1899)
            models.UniqueConstraint(
                fields=["tenant", "account"],
                condition=models.Q(account__isnull=False),
                name="session_person_konto_je_mandant",
            )
        ]

    def __str__(self) -> str:
        if self.title:
            return f"{self.title} {self.given_name} {self.family_name}"
        return f"{self.given_name} {self.family_name}"

    @property
    def display_name(self):
        """Full name for display."""
        parts = []
        if self.title:
            parts.append(self.title)
        parts.append(self.given_name)
        parts.append(self.family_name)
        return " ".join(parts)

    @property
    def published_email(self) -> str:
        """E-Mail für die öffentliche OParl-Schnittstelle – nur mit Einwilligung (Issue #319), sonst leer."""
        return self.email if self.contact_publish else ""


#: Kontakt- und Bankdaten der Session-Person: bisherige binäre Ablage → neues Feld mit Personenschlüssel (#1696)
PERSON_UMZUG: dict[str, str] = {
    "phone_encrypted": "telefon",
    "address_encrypted": "anschrift",
    "bank_account_holder_encrypted": "kontoinhaber",
    "bank_iban_encrypted": "iban",
    "bank_bic_encrypted": "bic",
}


def _person_lesen(alt: str, neu: str) -> Any:
    lese_alt = getattr(SessionPerson, f"get_{alt.removesuffix('_encrypted')}_decrypted")

    def lesen(person: SessionPerson) -> str:
        wert = getattr(person, neu)
        if isinstance(wert, Unlesbar):
            # Tresor gerade nicht erreichbar: leer angezeigt, aber erkennbar; Speichern verweigert der Befehl
            return wert
        if wert:
            return str(wert)
        return str(lese_alt(person) or "") if getattr(person, alt) else ""

    return lesen


def _person_schreiben(alt: str, neu: str) -> Any:
    schreibe_alt = getattr(SessionPerson, f"set_{alt.removesuffix('_encrypted')}_encrypted")

    def schreiben(person: SessionPerson, klartext: str | None) -> None:
        if isinstance(klartext, Unlesbar) or (not klartext and isinstance(getattr(person, neu), Unlesbar)):
            return  # nicht lesbar (Tresor): Der gespeicherte Geheimtext bleibt, statt leer überschrieben zu werden
        if not getattr(settings, "FELDVERSCHLUESSELUNG", True):
            # Rückweg (FELDVERSCHLUESSELUNG=aus): wie vor #1696 mit dem Mandantenschlüssel in der bisherigen Ablage,
            # nie als Klartext; der ältere Stand liest nur sie
            schreibe_alt(person, klartext)
            setattr(person, neu, "")
            return
        setattr(person, neu, klartext or "")
        setattr(person, alt, None)  # die Kopie mit dem Mandantenschlüssel entfällt

    return schreiben


#: Felder der Session-Person mit dem Personenschlüssel
PERSON_FELDER: tuple[str, ...] = ("email", *PERSON_UMZUG.values())


for _alt, _neu in PERSON_UMZUG.items():
    _basis = _alt.removesuffix("_encrypted")
    setattr(SessionPerson, f"get_{_basis}_decrypted", _person_lesen(_alt, _neu))
    setattr(SessionPerson, f"set_{_basis}_encrypted", _person_schreiben(_alt, _neu))


class SessionMandateInvitation(Mandantenbezug, models.Model):
    """
    Einladung einer Person des Sitzungsdienstes zu ihrem Mandatskonto (Issue #1899, ``services/mandatskonten.py``).

    Anders als ``SessionInvitation`` gibt sie keinen Zugang zum Sitzungsdienst und keine Rolle: Die Annahme verknüpft
    das Konto mit genau dieser Person (``SessionPerson.account``). Je Person ist höchstens eine Einladung offen;
    erneutes Senden erneuert Link, Adresse und Gültigkeit. Der Link ist signiert und trägt den Zeitpunkt des Versands;
    gespeichert wird von ihm nichts.
    """

    #: Weg zum Mandanten für die verschlüsselten Felder (apps/common/feldverschluesselung.py)
    mandanten_pfad = "tenant"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    tenant = models.ForeignKey(
        SessionTenant,
        on_delete=models.CASCADE,
        related_name="mandate_invitations",
        verbose_name="Mandant",
    )
    person = models.ForeignKey(
        SessionPerson,
        on_delete=models.CASCADE,
        related_name="mandate_invitations",
        verbose_name="Person",
    )
    # Adresse, an die der Link ging. Ändert die Verwaltung danach die Adresse der Person, gilt der Link nicht mehr
    email = VerschluesseltesTextfeld(max_length=254, verbose_name="E-Mail", einzeilig=True, validators=[validate_email])
    invited_by = models.ForeignKey(
        SessionUser,
        on_delete=models.SET_NULL,
        null=True,
        related_name="sent_mandate_invitations",
        verbose_name="Eingeladen von",
    )
    created_at = models.DateTimeField(auto_now_add=True)
    sent_at = models.DateTimeField(verbose_name="Zuletzt gesendet am")
    expires_at = models.DateTimeField(verbose_name="Gültig bis")
    accepted_at = models.DateTimeField(blank=True, null=True, verbose_name="Angenommen am")
    accepted_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="accepted_mandate_invitations",
        verbose_name="Angenommen von",
    )

    class Meta:
        db_table = "session_mandate_invitations"
        verbose_name = "Einladung zum Mandatskonto"
        verbose_name_plural = "Einladungen zum Mandatskonto"
        ordering = ["-created_at"]
        constraints = [
            models.UniqueConstraint(
                fields=["person"],
                condition=models.Q(accepted_at__isnull=True),
                name="session_mandatseinladung_je_person",
            )
        ]

    def __str__(self) -> str:
        return f"Einladung zum Mandatskonto für {self.person}"


class SessionOrganizationMembership(models.Model):
    """
    Membership of a person in an organization.
    """

    #: Weg zum Mandanten (apps/common/mandanten.py)
    mandanten_pfad = "organization__tenant"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)

    organization = models.ForeignKey(
        SessionOrganization,
        on_delete=models.CASCADE,
        related_name="memberships",
        verbose_name="Gremium",
    )
    person = models.ForeignKey(
        SessionPerson,
        on_delete=models.CASCADE,
        related_name="memberships",
        verbose_name="Person",
    )

    # Funktionen nach Landesrecht seit Issue #757 (z. B. NKomVG): HVB kraft Amtes (§ 45), ehrenamtliche
    # Stellvertretung des HVB (§ 81 Abs. 2), Grundmandat (beratend, § 71 Abs. 4), hinzugewählt ohne Stimmrecht
    # (§ 71 Abs. 7), Ortsvorsteher/in (§ 96), Gemeindedirektor/in (§ 106).
    ROLE_HVB = "hvb"
    ROLE_HVB_DEPUTY = "hvb_deputy"
    ROLE_BASIC_MANDATE = "basic_mandate"
    ROLE_CO_OPTED = "co_opted"
    ROLE_LOCAL_MAYOR = "local_mayor"
    ROLE_MUNICIPAL_DIRECTOR = "municipal_director"
    #: Funktionen ohne Stimmrecht nach dem Gesetz – das Häkchen „stimmberechtigt“ gilt für sie nicht
    ROLES_WITHOUT_VOTE = frozenset({ROLE_BASIC_MANDATE, ROLE_CO_OPTED})
    ROLE_CHOICES = [
        ("member", "Mitglied"),
        ("chair", "Vorsitzende/r"),
        ("deputy_chair", "Stellv. Vorsitzende/r"),
        ("expert_citizen", "Sachkundige/r Bürger/in"),
        ("advisor", "Beratendes Mitglied"),
        (ROLE_HVB, "Hauptverwaltungsbeamtin/-beamter (kraft Amtes)"),
        (ROLE_HVB_DEPUTY, "Ehrenamtliche Stellvertretung des HVB"),
        (ROLE_BASIC_MANDATE, "Grundmandat (beratend)"),
        (ROLE_CO_OPTED, "Hinzugewählt (ohne Stimmrecht)"),
        (ROLE_LOCAL_MAYOR, "Ortsvorsteher/in"),
        (ROLE_MUNICIPAL_DIRECTOR, "Gemeindedirektor/in"),
        ("guest", "Gast"),
    ]
    role = models.CharField(
        max_length=100,
        choices=ROLE_CHOICES,
        default="member",
        verbose_name="Funktion",
    )

    start_date = models.DateField(blank=True, null=True, verbose_name="Von")
    end_date = models.DateField(blank=True, null=True, verbose_name="Bis")

    # Voting rights
    has_voting_rights = models.BooleanField(default=True, verbose_name="Stimmberechtigt")

    # Ende durch Abberufung (Issue #757, § 71 Abs. 8 NKomVG ab 01.11.2026): Sperrvermerk – dieselbe Person kann
    # in diesem Gremium und dieser Wahlperiode nicht erneut den Vorsitz übernehmen.
    END_RECALLED = "recalled"
    END_REASON_CHOICES = [("", "Kein besonderer Grund"), (END_RECALLED, "Abberufen")]
    end_reason = models.CharField(
        max_length=20,
        choices=END_REASON_CHOICES,
        blank=True,
        default="",
        db_default="",
        verbose_name="Grund des Endes",
    )

    # Vertreterregelung: Diese Mitgliedschaft vertritt eine andere Person
    substitute_for = models.ForeignKey(
        SessionPerson,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="substituted_by_memberships",
        verbose_name="Vertretung für",
        help_text="Wird als Stellvertreter/in dieser Person geführt",
    )

    # Wahlperiode (Issue #39): Besetzungen werden je Periode geführt —
    # nach dem Periodenwechsel bleiben Alt-Besetzungen unter der alten
    # Periode auffindbar (Archiv)
    legislative_term = models.ForeignKey(
        "SessionLegislativeTerm",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="memberships",
        verbose_name="Wahlperiode",
    )

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    #: ``modified`` der OParl-Schnittstelle über Änderungen hinweg, die nicht öffentlich sind (Issue #1229): War die
    #: letzte Änderung eine erfasste, die die Öffentlichkeit nicht erfährt (``nonpublic_updated_at`` gleich
    #: ``updated_at``), gilt dieser Zeitpunkt, sonst ``updated_at`` (``hub.ris.mapping.session.public_modified``).
    public_modified_at = models.DateTimeField("Öffentlich geändert am", null=True, blank=True, editable=False)
    nonpublic_updated_at = models.DateTimeField(
        "Zuletzt nichtöffentlich geändert am", null=True, blank=True, editable=False
    )

    class Meta:
        db_table = "session_organization_memberships"
        verbose_name = "Gremienmitgliedschaft"
        verbose_name_plural = "Gremienmitgliedschaften"
        unique_together = ["organization", "person", "start_date"]

    def __str__(self):
        return f"{self.person} - {self.organization} ({self.role})"

    @property
    def votes(self) -> bool:
        """
        Stimmrecht dieser Besetzung nach dem Gesetz (Issue #757): Grundmandat und Hinzugewählte stimmen nie mit,
        auch wenn das Kennzeichen gesetzt ist (Admin, Stammdaten-Import, Periodenwechsel).
        """
        return bool(self.has_voting_rights) and self.role not in self.ROLES_WITHOUT_VOTE


# =============================================================================
# MEETING MODELS
# =============================================================================


class SessionMeeting(EncryptionMixin, models.Model):
    """
    Meeting/Session within Session RIS.

    Extends OParlMeeting with non-public fields and workflow support.
    """

    # Sichtbarkeit nichtöffentlicher Sitzungen: SessionMeeting.objects.visible_to(permissions)
    objects = MeetingQuerySet.as_manager()

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    tenant = models.ForeignKey(
        SessionTenant,
        on_delete=models.CASCADE,
        related_name="meetings",
        verbose_name="Mandant",
    )

    # OParl link (optional - for public sync)
    oparl_meeting = models.OneToOneField(
        "insight_core.OParlMeeting",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="session_meeting",
        verbose_name="OParl-Sitzung",
    )

    # Basic info
    name = VerschluesseltesTextfeld(max_length=500, verbose_name="Name", einzeilig=True)
    organization = models.ForeignKey(
        SessionOrganization,
        on_delete=models.CASCADE,
        related_name="meetings",
        verbose_name="Gremium",
    )
    # Gemeinsame Sitzung mehrerer Gremien (Issue #317): weitere Gremien desselben Mandanten neben
    # dem federführenden Gremium. Wirkt auf Anzeige, Ladung, Anwesenheit, OParl und Gremienfilter.
    joint_organizations = models.ManyToManyField(
        SessionOrganization,
        blank=True,
        related_name="joint_meetings",
        verbose_name="Weitere beteiligte Gremien",
        help_text="Gemeinsame Sitzung: Gremien, die zusätzlich zum federführenden Gremium tagen",
    )

    # Wahlperiode (Issue #39) — wird bei Anlage automatisch aus dem
    # Sitzungsdatum abgeleitet, bleibt beim Periodenwechsel erhalten
    legislative_term = models.ForeignKey(
        "SessionLegislativeTerm",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="meetings",
        verbose_name="Wahlperiode",
    )

    # Date/Time
    start = models.DateTimeField(verbose_name="Beginn")
    end = models.DateTimeField(blank=True, null=True, verbose_name="Ende")
    actual_start = models.DateTimeField(blank=True, null=True, verbose_name="Tatsächlicher Beginn")
    actual_end = models.DateTimeField(blank=True, null=True, verbose_name="Tatsächliches Ende")
    # Sitzungsunterbrechung im Cockpit: gesetzt, solange die laufende Sitzung unterbrochen ist; Beginn und Ende stehen
    # im Prüfprotokoll (Signale) und gehen an einen angebundenen Protokolldienst (apps/session/protokolldienst)
    interrupted_at = models.DateTimeField(blank=True, null=True, verbose_name="Unterbrochen seit")

    # Location
    location = VerschluesseltesTextfeld(max_length=500, blank=True, verbose_name="Ort", einzeilig=True)
    room = VerschluesseltesTextfeld(max_length=100, blank=True, verbose_name="Raum", einzeilig=True)
    street_address = VerschluesseltesTextfeld(max_length=255, blank=True, verbose_name="Straße", einzeilig=True)
    postal_code = VerschluesseltesTextfeld(max_length=10, blank=True, verbose_name="PLZ", einzeilig=True)
    locality = VerschluesseltesTextfeld(max_length=100, blank=True, verbose_name="Stadt", einzeilig=True)

    # Sitzungsformat (Issue #138): präsent, hybrid (Zuschaltung einzelner Mitglieder) oder digital
    # (alle zugeschaltet). Zulässigkeit prüft meeting_format_service gegen das Landesprofil des Mandanten.
    FORMAT_PRESENCE = "presence"
    FORMAT_HYBRID = "hybrid"
    FORMAT_DIGITAL = "digital"
    FORMAT_CHOICES = [
        (FORMAT_PRESENCE, "Präsenzsitzung"),
        (FORMAT_HYBRID, "Hybride Sitzung"),
        (FORMAT_DIGITAL, "Digitale Sitzung"),
    ]
    format = models.CharField(
        max_length=20,
        choices=FORMAT_CHOICES,
        default=FORMAT_PRESENCE,
        db_default=FORMAT_PRESENCE,
        verbose_name="Sitzungsformat",
    )
    format_reason = VerschluesseltesTextfeld(
        blank=True,
        default="",
        db_default="",
        verbose_name="Begründung des Sitzungsformats",
        help_text="Pflicht bei digitalen Sitzungen und bei hybriden Sitzungen, die das Landesrecht nur in "
        "Notlagen zulässt: Notlage und zugrunde liegender Beschluss",
    )
    # Zugangsweg für zugeschaltete Mitglieder (z. B. Konferenzraum und Einwahl): verschlüsselt, erscheint
    # nur in der Ladung an die Mitglieder, nie in öffentlichen Dokumenten oder der OParl-API.
    remote_access_encrypted = EncryptedTextField(blank=True, null=True, verbose_name="Zugangsweg für Zugeschaltete")
    public_access_url = VerschluesseltesTextfeld(
        max_length=500,
        blank=True,
        default="",
        db_default="",
        verbose_name="Übertragung für die Öffentlichkeit",
        help_text="Adresse des Livestreams bzw. der Anmeldeseite für den geschützten Zugang",
        einzeilig=True,
        validators=[URLValidator()],
    )
    public_access_note = VerschluesseltesTextfeld(
        max_length=500,
        blank=True,
        default="",
        db_default="",
        verbose_name="Hinweis für die Öffentlichkeit",
        help_text="z. B. „Anmeldung zum geschützten Zugang bis zwei Tage vor der Sitzung per E-Mail“",
        einzeilig=True,
    )

    # Status
    meeting_state = models.CharField(
        max_length=50,
        choices=[
            ("draft", "Entwurf"),
            ("scheduled", "Geplant"),
            ("invitation_sent", "Einladung versandt"),
            ("in_progress", "Laufend"),
            ("completed", "Abgeschlossen"),
            ("cancelled", "Abgesagt"),
        ],
        default="draft",
        verbose_name="Status",
    )
    cancelled = models.BooleanField(default=False, verbose_name="Abgesagt")
    cancellation_reason = VerschluesseltesTextfeld(blank=True, verbose_name="Absagegrund")

    # Visibility
    is_public = models.BooleanField(
        default=True,
        verbose_name="Öffentlich",
        help_text="Wird über OParl-API veröffentlicht",
    )
    # Termin einer nichtöffentlichen Sitzung veröffentlichen (Issue #757): Name, Beginn, Ende, Status und Gremien
    # erscheinen in der OParl-Schnittstelle, nie Tagesordnung, Ort oder Unterlagen. Ohne Wirkung bei öffentlichen
    # Sitzungen. DB-seitiger Default, damit ein älteres Image weiter Sitzungen anlegen kann.
    date_public = models.BooleanField(
        default=False,
        db_default=False,
        verbose_name="Termin veröffentlichen",
        help_text="Nur bei nichtöffentlichen Sitzungen: Datum und Gremium öffentlich, ohne Inhalte",
    )

    # Non-public internal notes (encrypted)
    internal_notes_encrypted = EncryptedTextField(blank=True, null=True, verbose_name="Interne Notizen")

    # Invitation
    invitation_sent_at = models.DateTimeField(blank=True, null=True, verbose_name="Einladung versandt am")
    invitation_text = VerschluesseltesTextfeld(blank=True, verbose_name="Einladungstext")

    # Workflow
    created_by = models.ForeignKey(
        SessionUser,
        on_delete=models.SET_NULL,
        null=True,
        related_name="created_meetings",
        verbose_name="Erstellt von",
    )

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    #: ``modified`` der OParl-Schnittstelle über Änderungen hinweg, die nicht öffentlich sind (Issue #1229): War die
    #: letzte Änderung eine erfasste, die die Öffentlichkeit nicht erfährt (``nonpublic_updated_at`` gleich
    #: ``updated_at``), gilt dieser Zeitpunkt, sonst ``updated_at`` (``hub.ris.mapping.session.public_modified``).
    public_modified_at = models.DateTimeField("Öffentlich geändert am", null=True, blank=True, editable=False)
    nonpublic_updated_at = models.DateTimeField(
        "Zuletzt nichtöffentlich geändert am", null=True, blank=True, editable=False
    )

    class Meta:
        db_table = "session_meetings"
        verbose_name = "Sitzung"
        verbose_name_plural = "Sitzungen"
        ordering = ["-start"]

    def __str__(self):
        return f"{self.organization.name}: {self.name}"

    def clean(self) -> None:
        """
        Das Ende liegt nach dem Beginn – sonst rechnen ICS-Export und Kollisionsprüfung der Jahresplanung mit
        einem leeren Zeitfenster. Hier statt im Formular, damit Sitzungsformular und Admin gleich prüfen.
        """
        super().clean()
        if self.start and self.end and self.end <= self.start:
            raise ValidationError({"end": "Das Ende muss nach dem Beginn der Sitzung liegen."})

    def save(self, *args: Any, **kwargs: Any) -> None:
        """
        Neue Sitzungen ohne Wahlperiode bekommen sie aus dem Sitzungsdatum (Issue #39).

        Hier statt im Anlageformular, damit jeder Anlageweg sie setzt – Serienplanung, Demo- und Lastdaten,
        Schnittstellen. Archiv, Sitzungsliste und Suche zählen Sitzungen über diese Zuordnung.

        Absage: Häkchen ``cancelled`` und Status ``cancelled`` beschreiben denselben Sachverhalt und werden
        abgeglichen – sagt eines von beiden ab, ist die Sitzung abgesagt. Kalender, Abo-Feed, Dashboard und
        Erinnerungen prüfen das Häkchen, Statusfilter und Rückmeldelink den Status.
        """
        if self._state.adding and self.legislative_term_id is None and self.tenant_id and hasattr(self.start, "date"):
            start = timezone.localtime(self.start) if timezone.is_aware(self.start) else self.start
            self.legislative_term = SessionLegislativeTerm.for_date(self.tenant, start.date())
        self.apply_publicity_rules(kwargs)
        self.sync_cancellation()
        update_fields = kwargs.get("update_fields")
        if update_fields is not None and {"cancelled", "meeting_state"} & set(update_fields):
            kwargs["update_fields"] = {*update_fields, "cancelled", "meeting_state"}
        super().save(*args, **kwargs)

    def apply_publicity_rules(self, kwargs: dict[str, Any]) -> None:
        """
        Öffentlichkeit nach Landesrecht (Issue #757) auf jedem Speicherweg – Formular, Jahresplanung, Admin, API:

        - Ein stets nichtöffentlicher Ausschuss (z. B. Hauptausschuss, § 78 Abs. 2 NKomVG) tagt nie öffentlich; ein
          „öffentlich“ wird beim Speichern zurückgesetzt.
        - Neue nichtöffentliche Sitzungen eines Gremiums mit „Termine veröffentlichen“ erhalten den öffentlichen Termin –
          außer im Sitzungsformular, dessen Kästchen „Termin veröffentlichen“ die Vorgabe schon zeigt
          (``_publicity_from_form``).
        """
        if self.organization_id is None or self.tenant_id is None:
            return
        update_fields = kwargs.get("update_fields")
        if update_fields is not None and "is_public" not in update_fields and "organization" not in update_fields:
            return
        organization = self.organization
        if self.is_public and organization.committee_kind:
            from apps.session.services import state_law_service

            if state_law_service.publicity(organization, state_law_service.meeting_day(self)).locked:
                self.is_public = False
                if update_fields is not None:
                    kwargs["update_fields"] = {*update_fields, "is_public"}
        from_form = getattr(self, "_publicity_from_form", False)
        if self._state.adding and not self.is_public and organization.publish_dates and not from_form:
            self.date_public = True

    def sync_cancellation(self) -> None:
        """Häkchen und Status der Absage angleichen (abgesagt gewinnt)."""
        if self.meeting_state == "cancelled":
            self.cancelled = True
        elif self.cancelled:
            self.meeting_state = "cancelled"

    def align_cancellation_input(self, cleaned: dict[str, Any], changed: Iterable[str]) -> None:
        """
        Formulare mit Status und Häkchen (Sitzungsformular, Admin): Wer nur eines von beiden ändert, ändert das
        andere mit – auch die Rücknahme der Absage (wieder „Geplant“ bzw. „Einladung versandt“). Ändern sich
        beide widersprüchlich, gilt die Absage wie in :meth:`sync_cancellation`. ``self`` ist der bisherige Stand.
        """
        state, cancelled = cleaned.get("meeting_state"), bool(cleaned.get("cancelled"))
        changed = set(changed)
        if "meeting_state" in changed and "cancelled" not in changed:
            cleaned["cancelled"] = state == "cancelled"
        elif "cancelled" in changed and "meeting_state" not in changed:
            if cancelled:
                cleaned["meeting_state"] = "cancelled"
            elif state == "cancelled":
                cleaned["meeting_state"] = "invitation_sent" if self.invitation_sent_at else "scheduled"
        elif cancelled or state == "cancelled":
            cleaned["cancelled"], cleaned["meeting_state"] = True, "cancelled"

    @property
    def is_cancelled(self) -> bool:
        return bool(self.cancelled) or self.meeting_state == "cancelled"

    def assign_legislative_term(self) -> None:
        """
        Wahlperiode nachführen, wenn eine Sitzung verschoben wird (Issue #39): Liegt das neue Datum außerhalb
        der bisherigen Periode, gilt die Periode, die es enthält. Ohne passende Periode bleibt eine gesetzte
        Periode stehen; fehlt sie, gilt der Rückfall von :meth:`SessionLegislativeTerm.for_date`. Neue Sitzungen
        erhalten die Periode in :meth:`save`.
        """
        if not hasattr(self.start, "date") or self.tenant_id is None:
            return
        start = timezone.localtime(self.start) if timezone.is_aware(self.start) else self.start
        day = start.date()
        current = self.legislative_term if self.legislative_term_id else None
        if current is not None and current.contains(day):
            return
        terms = list(SessionLegislativeTerm.objects.filter(tenant_id=self.tenant_id))
        match = next((term for term in terms if term.contains(day)), None)
        if match is not None:
            self.legislative_term = match
        elif current is None and terms:
            self.legislative_term = SessionLegislativeTerm.for_date(self.tenant, day)

    def delete(self, *args: Any, **kwargs: Any) -> Any:
        """Sitzungen mit genehmigter Niederschrift bleiben erhalten (Issue #318)."""
        from apps.session.services import protocol_lock

        protocol_lock.guard_meeting_delete(self)
        return super().delete(*args, **kwargs)

    def get_encryption_organization(self):
        """Return tenant for encryption."""
        return self.tenant

    # --- Gemeinsame Sitzung mehrerer Gremien (Issue #317) -------------------------------------
    #: Annotation aus ``SessionMeeting.with_joint_flag``: hat die Sitzung weitere Gremien?
    JOINT_FLAG = "has_joint_organizations"

    @classmethod
    def with_joint_flag(cls, queryset: Any) -> Any:
        """
        Sitzungen vorab markieren, ob weitere Gremien beteiligt sind – ohne zusätzliche Abfrage.

        Listen und Detailseiten zeigen die weiteren Gremien nur für markierte Sitzungen und laden
        sie nur dann nach (Performance-Budgets).
        """
        through = cls.joint_organizations.through
        return queryset.annotate(
            **{cls.JOINT_FLAG: models.Exists(through.objects.filter(sessionmeeting_id=models.OuterRef("pk")))}
        )

    @property
    def joint_organization_list(self) -> list[Any]:
        """Weitere beteiligte Gremien, nach Namen sortiert (leer bei einer gewöhnlichen Sitzung)."""
        cached = getattr(self, "_joint_organization_list", None)
        if cached is not None:
            return list(cached)
        prefetched = getattr(self, "_prefetched_objects_cache", {}).get("joint_organizations")
        if prefetched is not None:
            items = list(prefetched)
        elif self._state.adding or getattr(self, self.JOINT_FLAG, True) in (False, 0):
            items = []
        else:
            items = list(self.joint_organizations.all())
        items.sort(key=lambda org: org.name)
        self._joint_organization_list = items
        return list(items)

    @property
    def is_joint(self) -> bool:
        """Gemeinsame Sitzung mehrerer Gremien?"""
        return bool(self.joint_organization_list)

    @property
    def participating_organizations(self) -> list[Any]:
        """Federführendes Gremium zuerst, danach die weiteren beteiligten Gremien."""
        return [self.organization, *self.joint_organization_list]

    @property
    def participating_organization_ids(self) -> list[Any]:
        return [self.organization_id, *(org.pk for org in self.joint_organization_list)]

    @property
    def organizations_label(self) -> str:
        """Gremien für Anzeige, Ladung und Kalender, z. B. „Bauausschuss und Umweltausschuss“."""
        names = [org.name for org in self.participating_organizations]
        if len(names) == 1:
            return names[0]
        return f"{', '.join(names[:-1])} und {names[-1]}"

    @staticmethod
    def organization_q(organization: Any, prefix: str = "") -> models.Q:
        """Filter „Sitzungen dieses Gremiums“ – federführend oder als weiteres Gremium beteiligt."""
        return models.Q(**{f"{prefix}organization": organization}) | models.Q(
            **{f"{prefix}joint_organizations": organization}
        )

    @property
    def invitation_period_days(self) -> int:
        """Ladungsfrist in Tagen; bei gemeinsamen Sitzungen gilt die längste Frist der Gremien."""
        return max((org.invitation_period_days or 0) for org in self.participating_organizations)

    @property
    def invitation_deadline(self):
        """
        Spätester Ladungstermin gemäß Ladungsfrist des Gremiums (Issue #29).

        Beispiel: Sitzung am 20.08., Ladungsfrist 7 Tage -> Ladung bis 13.08.
        Bei gemeinsamen Sitzungen gilt die längste Ladungsfrist der beteiligten Gremien (Issue #317).
        """
        from datetime import timedelta

        period = self.invitation_period_days
        return (timezone.localtime(self.start) - timedelta(days=period)).date()

    @property
    def invitation_overdue(self) -> bool:
        """Ladungsfrist verstrichen, ohne dass eine Einladung versandt wurde?"""
        if self.invitation_sent_at or self.cancelled:
            return False
        if self.meeting_state not in ("draft", "scheduled"):
            return False
        return timezone.localdate() > self.invitation_deadline


class SessionInvitationDispatch(Mandantenbezug, models.Model):
    """
    Versandvorgang einer Ladung/Einladung zu einer Sitzung (Issue #29).

    Dokumentiert gerichtsfest, wer wann welche Art von Ladung (Erstladung
    oder Nachtrags-Tagesordnung) an welchen Empfängerkreis versandt hat.
    Die einzelnen Empfänger inkl. Zustellstatus hängen als
    SessionInvitationRecipient daran.
    """

    #: Weg zum Mandanten für die verschlüsselten Felder (apps/common/feldverschluesselung.py)
    mandanten_pfad = "meeting__tenant"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)

    meeting = models.ForeignKey(
        SessionMeeting,
        on_delete=models.CASCADE,
        related_name="invitation_dispatches",
        verbose_name="Sitzung",
    )

    dispatch_type = models.CharField(
        max_length=20,
        choices=[
            ("invitation", "Ladung"),
            ("supplementary", "Nachladung/Nachtrag"),
            # Issue #225: automatische Benachrichtigung der Stellvertretung nach einer Absage
            ("substitution", "Vertretungsanfrage"),
        ],
        default="invitation",
        verbose_name="Versandart",
    )

    subject = VerschluesseltesTextfeld(max_length=500, verbose_name="Betreff", einzeilig=True)
    message = VerschluesseltesTextfeld(blank=True, verbose_name="Anschreiben")

    sent_by = models.ForeignKey(
        SessionUser,
        on_delete=models.SET_NULL,
        null=True,
        related_name="invitation_dispatches",
        verbose_name="Versandt von",
    )
    sent_at = models.DateTimeField(auto_now_add=True, verbose_name="Versandt am")

    class Meta:
        db_table = "session_invitation_dispatches"
        verbose_name = "Ladungsversand"
        verbose_name_plural = "Ladungsversände"
        ordering = ["-sent_at"]

    def __str__(self):
        return f"{self.get_dispatch_type_display()} für {self.meeting} am {self.sent_at:%d.%m.%Y}"


class SessionInvitationRecipient(Mandantenbezug, models.Model):
    """
    Einzelner Empfänger eines Ladungsversands inkl. Zustellstatus (Issue #29).

    Seit Issue #225 zusätzlich: Zustellweg, Versandzeitpunkt, Empfangsbestätigung
    (nur durch aktive Handlung – Link, Portal oder Eintrag des Sitzungsdienstes,
    nie durch bloßes Öffnen) und Erinnerungen. Die Rückmeldung selbst (Zu-/Absage,
    Vertretungswunsch) steht an der SessionAttendance der Person.
    """

    #: Weg zum Mandanten für die verschlüsselten Felder (apps/common/feldverschluesselung.py)
    mandanten_pfad = "dispatch__meeting__tenant"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)

    dispatch = models.ForeignKey(
        SessionInvitationDispatch,
        on_delete=models.CASCADE,
        related_name="recipients",
        verbose_name="Versand",
    )
    person = models.ForeignKey(
        SessionPerson,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="invitation_receipts",
        verbose_name="Person",
    )

    name = VerschluesseltesTextfeld(max_length=255, verbose_name="Name", einzeilig=True)
    email = VerschluesseltesTextfeld(
        max_length=254, blank=True, verbose_name="E-Mail", einzeilig=True, validators=[validate_email]
    )
    membership_role = VerschluesseltesTextfeld(max_length=100, blank=True, verbose_name="Funktion", einzeilig=True)

    # Ö/NÖ: hat dieser Empfänger die vollständige (inkl. NÖ-Teil) Tagesordnung erhalten?
    includes_non_public = models.BooleanField(
        default=False,
        verbose_name="Inkl. nichtöffentlicher Teil",
    )

    # Tatsächlich genutzter Zustellweg (Portal ohne Portalzugang fällt auf E-Mail zurück)
    channel = models.CharField(
        max_length=10,
        choices=DELIVERY_CHANNEL_CHOICES,
        default="email",
        verbose_name="Zustellweg",
    )

    status = models.CharField(
        max_length=20,
        choices=[
            ("sent", "Versandt"),
            ("failed", "Fehlgeschlagen"),
            ("letter_pending", "Brief vorzubereiten"),
            ("letter_sent", "Brief versandt"),
        ],
        default="sent",
        verbose_name="Zustellstatus",
    )
    error = VerschluesseltesTextfeld(blank=True, verbose_name="Fehler")
    sent_at = models.DateTimeField(blank=True, null=True, verbose_name="Versandt am")

    # Vertretungsanfrage: für wen soll diese Person vertreten?
    substitute_for = models.ForeignKey(
        SessionPerson,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="substitution_requests",
        verbose_name="Vertretung für",
    )

    # Empfangs-/Kenntnisnahmebestätigung (Issue #225)
    acknowledged_at = models.DateTimeField(blank=True, null=True, verbose_name="Empfang bestätigt am")
    acknowledged_via = models.CharField(
        max_length=10,
        choices=RESPONSE_SOURCE_CHOICES,
        blank=True,
        verbose_name="Empfang bestätigt über",
    )
    reminder_count = models.PositiveSmallIntegerField(default=0, verbose_name="Erinnerungen")
    last_reminded_at = models.DateTimeField(blank=True, null=True, verbose_name="Zuletzt erinnert am")

    # Geht in den signierten Rückmeldelink ein; ein neuer Wert macht alle bisherigen Links ungültig
    response_nonce = models.CharField(
        max_length=32,
        default=new_response_nonce,
        editable=False,
        verbose_name="Link-Schlüssel",
    )

    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "session_invitation_recipients"
        verbose_name = "Ladungsempfänger"
        verbose_name_plural = "Ladungsempfänger"
        ordering = ["created_at"]

    def __str__(self):
        return f"{self.name} <{self.email}> ({self.get_status_display()})"

    @property
    def delivered_at(self):
        """Versandzeitpunkt; Altbestand vor Issue #225 hat nur created_at."""
        if self.status in ("failed", "letter_pending"):
            return None
        return self.sent_at or self.created_at


class SessionAgendaItem(EncryptionMixin, models.Model):
    """
    Agenda item for a meeting.

    Extends OParlAgendaItem with voting results and non-public content.
    """

    # Sichtbarkeit nichtöffentlicher TOPs: SessionAgendaItem.objects.visible_to(permissions)
    objects = AgendaItemQuerySet.as_manager()

    #: Platzhalter für einen vertraulichen TOP, den die lesende Person nicht sehen darf
    #: (``agenda_service.platzhalter``): nur Nummer und Reihenfolge, nie gespeichert
    verdeckt: bool = False

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)

    meeting = models.ForeignKey(
        SessionMeeting,
        on_delete=models.CASCADE,
        related_name="agenda_items",
        verbose_name="Sitzung",
    )

    # OParl link (optional)
    oparl_agenda_item = models.OneToOneField(
        "insight_core.OParlAgendaItem",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="session_agenda_item",
        verbose_name="OParl-TOP",
    )

    # Basic info
    number = models.CharField(max_length=20, verbose_name="TOP-Nr.")
    name = VerschluesseltesTextfeld(max_length=500, verbose_name="Betreff", einzeilig=True)
    order = models.PositiveIntegerField(default=0, verbose_name="Reihenfolge")

    # Hierarchie: Unterpunkte (z. B. 5.1, 5.2)
    parent = models.ForeignKey(
        "self",
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name="sub_items",
        verbose_name="Übergeordneter TOP",
    )

    # Visibility
    is_public = models.BooleanField(default=True, verbose_name="Öffentlich")
    # Stufe „vertraulich“ (Issue #774): nie öffentlich, sichtbar nur für den benannten Kreis (SessionConfidentialAccess)
    is_confidential = models.BooleanField(default=False, db_default=False, verbose_name="Vertraulich")

    # Art des TOP (Issue #757): Die Einwohnerfragestunde gehört in den öffentlichen Teil; Zeitrahmen aus der
    # Geschäftsordnung, Fragen nach Landesrecht (z. B. § 62 NKomVG, ab 01.11.2026 nur von Anwesenden).
    KIND_RESIDENTS_QUESTIONS = "residents_questions"
    KIND_CHOICES = [("", "Tagesordnungspunkt"), (KIND_RESIDENTS_QUESTIONS, "Einwohnerfragestunde")]
    kind = models.CharField(
        max_length=30,
        choices=KIND_CHOICES,
        blank=True,
        default="",
        db_default="",
        verbose_name="Art des Tagesordnungspunkts",
    )

    # Absetzung (dokumentiert statt gelöscht)
    is_withdrawn = models.BooleanField(default=False, verbose_name="Abgesetzt")
    withdrawn_reason = VerschluesseltesTextfeld(blank=True, verbose_name="Absetzungsgrund")

    # Nachtrag (nach Versand der Ladung hinzugefügt)
    is_supplementary = models.BooleanField(
        default=False,
        verbose_name="Nachtrag",
        help_text="Nach Versand der Einladung hinzugefügt (Nachtragstagesordnung)",
    )

    # Ende-TOP: Standard-TOP am Schluss (z. B. „Verschiedenes“); ergänzte TOPs kommen davor
    is_end_item = models.BooleanField(
        default=False,
        db_default=False,
        verbose_name="Ende-TOP",
        help_text="Standard-TOP am Schluss der Tagesordnung; später ergänzte TOPs werden davor eingereiht",
    )

    # Paper reference
    paper = models.ForeignKey(
        "SessionPaper",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="agenda_items",
        verbose_name="Vorlage",
    )

    # Voting
    resolution_text = VerschluesseltesTextfeld(blank=True, verbose_name="Beschlusstext")
    resolution_text_encrypted = EncryptedTextField(
        blank=True,
        null=True,
        verbose_name="Nicht-öffentlicher Beschlusstext",
    )

    # Niederschrift (Issue #31): TOP-weise Protokolltexte
    protocol_note = VerschluesseltesTextfeld(
        blank=True,
        verbose_name="Protokolltext",
        help_text="Wortbeiträge/Beratungsverlauf zu diesem TOP (öffentlicher Teil der Niederschrift)",
    )
    protocol_note_encrypted = EncryptedTextField(
        blank=True,
        null=True,
        verbose_name="Nicht-öffentlicher Protokolltext",
    )

    # Beschlussregister (Issue #32): fortlaufende Beschlussnummer je Mandant/Jahr
    resolution_number = models.CharField(
        max_length=50,
        blank=True,
        verbose_name="Beschlussnummer",
        help_text="Wird bei der Beschlussausfertigung vergeben, z. B. B/2026/0012",
    )

    vote_result = models.CharField(
        max_length=50,
        choices=[
            ("pending", "Ausstehend"),
            ("approved", "Angenommen"),
            ("rejected", "Abgelehnt"),
            ("deferred", "Vertagt"),
            ("withdrawn", "Zurückgezogen"),
            ("noted", "Zur Kenntnis genommen"),
        ],
        default="pending",
        verbose_name="Abstimmungsergebnis",
    )
    votes_yes = models.PositiveIntegerField(default=0, verbose_name="Ja-Stimmen")
    votes_no = models.PositiveIntegerField(default=0, verbose_name="Nein-Stimmen")
    votes_abstain = models.PositiveIntegerField(default=0, verbose_name="Enthaltungen")

    # Digitale Abstimmung (Issue #41): Art der Abstimmung. Bei „namentlich"
    # und „offen (einzeln)" werden Einzelstimmen erfasst (SessionVote);
    # bei „geheim" werden bewusst nur Summen gespeichert.
    VOTING_METHOD_CHOICES = [
        ("summary", "Nur Summen"),
        ("open", "Offen (einzeln erfasst)"),
        ("roll_call", "Namentlich"),
        ("secret", "Geheim"),
    ]
    voting_method = models.CharField(
        max_length=20,
        choices=VOTING_METHOD_CHOICES,
        default="summary",
        verbose_name="Abstimmungsart",
    )
    # Wahl (Issue #139): Personalentscheidung. Das Landesprofil regelt, ob Zugeschaltete an Wahlen
    # teilnehmen (``SessionStateProfile.remote_elections``); DB-Default für den Rückfall per Image.
    is_election = models.BooleanField(
        default=False,
        db_default=False,
        verbose_name="Wahl",
        help_text="Personalentscheidung, z. B. Wahl in ein Gremium oder Amt",
    )
    # Geheimhaltungspflichtige Angelegenheit (Issue #754): nicht dasselbe wie nichtöffentlich – Personal- und
    # Grundstückssachen sind in der Regel nur nichtöffentlich. Das Landesprofil regelt, ob die Beratung mit
    # Zugeschalteten zulässig ist (``SessionStateProfile.remote_secrecy_matters``).
    requires_secrecy = models.BooleanField(
        default=False,
        db_default=False,
        verbose_name="Geheimhaltungspflichtig",
        help_text="Geheimhaltung gesetzlich vorgeschrieben oder behördlich angeordnet (z. B. § 6 Abs. 3 Satz 1 "
        "NKomVG); nicht dasselbe wie nichtöffentlich",
    )

    # Beschlusskontrolle (Issue #37): Umsetzung nach der Beschlussfassung.
    # Nur für angenommene Beschlüsse relevant; die Verwaltung dokumentiert
    # hier Zuständigkeit, Frist und Erledigung.
    IMPLEMENTATION_CHOICES = [
        ("open", "Offen"),
        ("in_progress", "In Umsetzung"),
        ("done", "Erledigt"),
        ("deferred", "Zurückgestellt"),
    ]
    implementation_status = models.CharField(
        max_length=20,
        choices=IMPLEMENTATION_CHOICES,
        default="open",
        verbose_name="Umsetzungsstand",
    )
    implementation_recipient = VerschluesseltesTextfeld(
        max_length=255,
        blank=True,
        verbose_name="Zuständige Stelle/Amt",
        help_text="z. B. Bauamt, Kämmerei",
        einzeilig=True,
    )
    implementation_deadline = models.DateField(blank=True, null=True, verbose_name="Erledigungsfrist")
    implementation_note = VerschluesseltesTextfeld(blank=True, verbose_name="Erledigungsvermerk")
    # Öffentliches Beschluss-Tracking (Issue #48): getrennt vom internen Vermerk.
    implementation_public = models.BooleanField(
        default=True,
        verbose_name="Umsetzungsstand öffentlich zeigen",
        help_text="Nur wirksam, wenn der Mandant die Veröffentlichung eingeschaltet hat",
    )
    implementation_public_note = VerschluesseltesTextfeld(
        blank=True,
        verbose_name="Öffentliche Statusmeldung",
        help_text="Kurzer Stand für Bürgerinnen und Bürger — ohne interne Details",
    )
    implementation_updated_at = models.DateTimeField(blank=True, null=True, verbose_name="Umsetzung aktualisiert am")
    implementation_updated_by = models.ForeignKey(
        SessionUser,
        on_delete=models.SET_NULL,
        blank=True,
        null=True,
        related_name="resolution_tracking_updates",
        verbose_name="Umsetzung aktualisiert von",
    )

    # Timing: Aufruf und Ende des TOP in der Sitzung; das Sitzungscockpit (Issue #140) füllt beides live
    start_time = models.TimeField(blank=True, null=True, verbose_name="Beginn")
    end_time = models.TimeField(blank=True, null=True, verbose_name="Ende")

    # Abstimmung im Sitzungscockpit (Issue #140): geöffnet und geschlossen von der Sitzungsleitung. Das Ergebnis
    # steht wie bisher in vote_result und den Summen bzw. Einzelstimmen; die Zeitpunkte dokumentieren den Ablauf.
    vote_opened_at = models.DateTimeField(blank=True, null=True, verbose_name="Abstimmung geöffnet")
    vote_closed_at = models.DateTimeField(blank=True, null=True, verbose_name="Abstimmung geschlossen")

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    #: ``modified`` der OParl-Schnittstelle über Änderungen hinweg, die nicht öffentlich sind (Issue #1229): War die
    #: letzte Änderung eine erfasste, die die Öffentlichkeit nicht erfährt (``nonpublic_updated_at`` gleich
    #: ``updated_at``), gilt dieser Zeitpunkt, sonst ``updated_at`` (``hub.ris.mapping.session.public_modified``).
    public_modified_at = models.DateTimeField("Öffentlich geändert am", null=True, blank=True, editable=False)
    nonpublic_updated_at = models.DateTimeField(
        "Zuletzt nichtöffentlich geändert am", null=True, blank=True, editable=False
    )

    class Meta:
        db_table = "session_agenda_items"
        verbose_name = "Tagesordnungspunkt"
        verbose_name_plural = "Tagesordnungspunkte"
        ordering = ["order", "number"]
        constraints = [
            models.CheckConstraint(
                condition=models.Q(is_confidential=False) | models.Q(is_public=False),
                name="session_agendaitem_confidential_np",
            )
        ]
        indexes = [
            # Vertrauliche TOPs einer Sitzung (Issue #774): wenige Zeilen, in vielen Sichtregeln gefragt
            models.Index(
                fields=["meeting"], condition=models.Q(is_confidential=True), name="session_item_confidential_idx"
            )
        ]

    def __str__(self):
        return f"TOP {self.number}: {self.name}"

    def save(self, *args: Any, **kwargs: Any) -> None:
        """
        Nach der Genehmigung der Niederschrift sind Ergebnis, Stimmen und Texte gesperrt (Issue #318). Ein neuer TOP
        mit vertraulicher Vorlage oder vertraulichem Oberpunkt ist selbst vertraulich (Issue #774).
        """
        from apps.session.services import protocol_lock

        if self.verdeckt:
            raise ValueError("Platzhalter für einen vertraulichen TOP lassen sich nicht speichern.")
        if self._state.adding and (self.paper_id or self.parent_id):
            from apps.session.services import vertraulichkeit

            vertraulichkeit.ableiten(self)
        protocol_lock.guard_agenda_item(self, kwargs.get("update_fields"))
        super().save(*args, **kwargs)

    def delete(self, *args: Any, **kwargs: Any) -> Any:
        """TOPs einer Sitzung mit genehmigter Niederschrift lassen sich nicht löschen (Issue #318)."""
        from apps.session.services import protocol_lock

        protocol_lock.guard_agenda_item_delete(self)
        return super().delete(*args, **kwargs)

    def get_encryption_organization(self):
        """Return tenant for encryption."""
        return self.meeting.tenant

    @property
    def vote_open(self) -> bool:
        """Läuft im Sitzungscockpit gerade eine Abstimmung zu diesem TOP? (Issue #140)."""
        return self.vote_opened_at is not None and self.vote_closed_at is None

    @property
    def implementation_overdue(self) -> bool:
        """Frist verstrichen, aber Beschluss noch nicht erledigt."""
        if not self.implementation_deadline or self.implementation_status == "done":
            return False
        return self.implementation_deadline < timezone.localdate()


class SessionResolutionForwarding(Mandantenbezug, models.Model):
    """
    Versand-/Übergabevermerk eines Beschlussauszugs (Issue #32).

    Dokumentiert nachweisbar, an welche Stelle (Fachamt, extern) der
    Beschlussauszug eines TOP wann übergeben wurde.
    """

    #: Weg zum Mandanten für die verschlüsselten Felder (apps/common/feldverschluesselung.py)
    mandanten_pfad = "agenda_item__meeting__tenant"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)

    agenda_item = models.ForeignKey(
        SessionAgendaItem,
        on_delete=models.CASCADE,
        related_name="forwardings",
        verbose_name="Tagesordnungspunkt",
    )

    recipient = VerschluesseltesTextfeld(
        max_length=255,
        verbose_name="Zuständige Stelle/Amt",
        help_text="z. B. Bauamt, Kämmerei, externe Stelle",
        einzeilig=True,
    )
    method = models.CharField(
        max_length=20,
        choices=[
            ("email", "E-Mail"),
            ("internal", "Interner Geschäftsgang"),
            ("mail", "Postweg"),
            ("handover", "Persönliche Übergabe"),
        ],
        default="internal",
        verbose_name="Übergabeweg",
    )
    note = VerschluesseltesTextfeld(blank=True, verbose_name="Vermerk")

    sent_by = models.ForeignKey(
        SessionUser,
        on_delete=models.SET_NULL,
        null=True,
        related_name="resolution_forwardings",
        verbose_name="Übergeben von",
    )
    sent_at = models.DateTimeField(auto_now_add=True, verbose_name="Übergeben am")

    class Meta:
        db_table = "session_resolution_forwardings"
        verbose_name = "Beschlussauszug-Übergabe"
        verbose_name_plural = "Beschlussauszug-Übergaben"
        ordering = ["-sent_at"]

    def __str__(self):
        return f"Auszug TOP {self.agenda_item.number} an {self.recipient} ({self.sent_at:%d.%m.%Y})"


# =============================================================================
# PAPER/APPLICATION MODELS
# =============================================================================


class SessionNumberRange(Mandantenbezug, models.Model):
    """
    Nummernkreis für Vorlagen bzw. Drucksachen eines Mandanten (Issue #150).

    Das Muster setzt sich aus Platzhaltern zusammen (siehe
    ``services/numbering_service.py``): ``{wp}-{lfd:4}`` ergibt „22-0593“ (Bezirks-
    versammlungen), ``V/{lfd:4}/{jahr}`` ergibt „V/0599/2024“ (Münster). Der Zähler läuft je
    Zählerbereich (Jahr, Wahlperiode oder nie zurückgesetzt) und wird atomar in
    ``SessionNumberCounter`` hochgezählt. Ein Kreis ohne ``paper_types`` gilt für alle
    Vorlagenarten, für die kein spezieller Kreis existiert.
    """

    RESET_CHOICES = [
        ("yearly", "Jährlich"),
        ("term", "Je Wahlperiode"),
        ("never", "Nie (fortlaufend)"),
    ]
    ASSIGN_CHOICES = [
        ("create", "Beim Anlegen"),
        ("release", "Bei der Freigabe"),
    ]

    #: Weg zum Mandanten für die verschlüsselten Felder (apps/common/feldverschluesselung.py)
    mandanten_pfad = "tenant"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    tenant = models.ForeignKey(
        SessionTenant,
        on_delete=models.CASCADE,
        related_name="number_ranges",
        verbose_name="Mandant",
    )
    # Geltungsbereich (Issue #756): leer = für alle Körperschaften des Mandanten, sonst nur für Vorlagen dieser
    # Körperschaft; der Kreis der Körperschaft hat Vorrang vor dem allgemeinen (numbering_service.range_for)
    body = models.ForeignKey(
        "SessionBody",
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name="number_ranges",
        verbose_name="Körperschaft",
        help_text="Leer: gilt für alle Körperschaften ohne eigenen Nummernkreis",
    )
    name = VerschluesseltesTextfeld(
        max_length=100, verbose_name="Bezeichnung", help_text="z. B. Drucksachen, Anträge der Politik", einzeilig=True
    )
    prefix = models.CharField(
        max_length=20, blank=True, verbose_name="Präfix", help_text="Wert des Platzhalters {prefix}"
    )
    pattern = models.CharField(
        max_length=100,
        default="V/{jahr}/{lfd:4}",
        verbose_name="Muster",
        help_text="Platzhalter: {lfd} bzw. {lfd:4}, {jahr}, {jj}, {wp}, {prefix}, {gremium}, {koerperschaft}",
    )
    reset = models.CharField(max_length=10, choices=RESET_CHOICES, default="yearly", verbose_name="Zähler zurücksetzen")
    assign_on = models.CharField(
        max_length=10, choices=ASSIGN_CHOICES, default="create", verbose_name="Nummer vergeben"
    )
    paper_types = models.JSONField(
        default=list,
        blank=True,
        verbose_name="Vorlagenarten",
        help_text="Leer = alle Vorlagenarten ohne eigenen Nummernkreis",
    )
    sub_pattern = models.CharField(
        max_length=60,
        default="{parent}.{sub}",
        verbose_name="Muster für Unternummern",
        help_text="Ergänzungen, Neufassungen, Antworten: Platzhalter {parent} und {sub} bzw. {sub:2}",
    )
    order = models.PositiveSmallIntegerField(default=0, verbose_name="Reihenfolge")
    is_active = models.BooleanField(default=True, verbose_name="Aktiv")

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "session_number_ranges"
        verbose_name = "Nummernkreis"
        verbose_name_plural = "Nummernkreise"
        ordering = ["order", "created_at"]  # Bezeichnung verschlüsselt (#1695)

    def __str__(self):
        return f"{self.name} ({self.pattern})"


class SessionNumberCounter(models.Model):
    """Stand eines Nummernkreises je Zählerbereich (z. B. „2026“ oder „wp22“); nur aufsteigend."""

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    number_range = models.ForeignKey(
        SessionNumberRange,
        on_delete=models.CASCADE,
        related_name="counters",
        verbose_name="Nummernkreis",
    )
    scope = models.CharField(max_length=120, blank=True, verbose_name="Zählerbereich")
    value = models.PositiveIntegerField(default=0, verbose_name="Zuletzt vergeben")
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "session_number_counters"
        verbose_name = "Zählerstand"
        verbose_name_plural = "Zählerstände"
        constraints = [
            models.UniqueConstraint(fields=["number_range", "scope"], name="uniq_session_number_counter_scope"),
        ]

    def __str__(self):
        return f"{self.number_range.name} [{self.scope or '–'}]: {self.value}"


#: Feste Vorlagenarten (Schlüssel, Bezeichnung). Auch Fassung und Mitzeichnungsregel speichern nur diese
#: Schlüssel; als Auswahlwerte gelten sie im Kryptoinventar als Schalter, nicht als Inhalt (#1695)
VORLAGENARTEN: list[tuple[str, str]] = [
    ("proposal", "Beschlussvorlage"),
    ("report", "Mitteilungsvorlage"),
    ("motion", "Antrag"),
    ("inquiry", "Anfrage"),
    ("major_inquiry", "Große Anfrage"),
    ("answer", "Antwort/Stellungnahme"),
    ("recommendation", "Beschlussempfehlung"),
    ("amendment", "Änderungsantrag"),
    ("resolution", "Resolution"),
    ("bylaw", "Satzung"),
    ("budget", "Haushalt"),
    ("other", "Sonstiges"),
]


class SessionHouseTemplate(Mandantenbezug, models.Model):
    """
    Hausvorlage für Vorlagen (Issues #150 und #1774): Briefkopf, Seitenränder, Schrift, Infoblock und Gliederung.

    Der Editor setzt eine Vorlage damit wie ein Word-Dokument im Hauslayout; dieselben Angaben gelten für PDF, DOCX
    und ODT (``services/hausvorlage_service.py``). Ohne eigene Zeile gilt die eingebaute Standard-Hausvorlage
    (``hausvorlage_service.STANDARD``), damit alles ohne Einrichtung funktioniert.
    """

    #: Weg zum Mandanten für die verschlüsselten Felder (apps/common/feldverschluesselung.py)
    mandanten_pfad = "tenant"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    tenant = models.ForeignKey(
        SessionTenant,
        on_delete=models.CASCADE,
        related_name="house_templates",
        verbose_name="Mandant",
    )
    name = VerschluesseltesTextfeld(max_length=100, verbose_name="Bezeichnung", einzeilig=True)
    is_default = models.BooleanField(
        default=False, verbose_name="Standard", help_text="Gilt für alle Vorlagenarten ohne eigene Hausvorlage"
    )
    # Briefkopf
    show_logo = models.BooleanField(default=True, verbose_name="Logo im Briefkopf")
    sender_line = VerschluesseltesTextfeld(
        max_length=200, blank=True, verbose_name="Absenderzeile", einzeilig=True, help_text="z. B. Stadt Musterstadt"
    )
    header_text = VerschluesseltesTextfeld(
        blank=True, verbose_name="Kopfzeile", help_text="Rechts im Briefkopf, z. B. Dienststelle und Anschrift"
    )
    footer_text = VerschluesseltesTextfeld(blank=True, verbose_name="Fußzeile", help_text="Eine Zeile je Absatz")
    font = VerschluesseltesTextfeld(
        max_length=60, blank=True, verbose_name="Schrift", einzeilig=True, help_text="Leer: Standardschrift"
    )
    font_size = models.PositiveSmallIntegerField(default=11, verbose_name="Schriftgröße (pt)")
    margin_top = models.PositiveSmallIntegerField(default=25, verbose_name="Rand oben (mm)")
    margin_right = models.PositiveSmallIntegerField(default=20, verbose_name="Rand rechts (mm)")
    margin_bottom = models.PositiveSmallIntegerField(default=20, verbose_name="Rand unten (mm)")
    margin_left = models.PositiveSmallIntegerField(default=25, verbose_name="Rand links (mm)")
    #: Angaben im Infoblock (Schlüssel aus ``hausvorlage_service.INFOFELDER``); ``None``: Standard
    info_fields = VerschluesseltesJSONFeld(null=True, blank=True, verbose_name="Infoblock")
    #: Gliederung: Liste von ``{"key", "title", "required", "template_text"}``; ``None``: Standardgliederung
    sections = VerschluesseltesJSONFeld(null=True, blank=True, verbose_name="Gliederung")

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "session_house_templates"
        verbose_name = "Hausvorlage"
        verbose_name_plural = "Hausvorlagen"
        ordering = ["-is_default", "created_at"]  # Bezeichnung verschlüsselt (#1695)
        constraints = [
            models.UniqueConstraint(
                fields=["tenant"], condition=models.Q(is_default=True), name="uniq_session_house_template_default"
            ),
        ]

    def __str__(self) -> str:
        return str(self.name)


class SessionDocumentTemplate(Mandantenbezug, models.Model):
    """
    Word-Hausvorlage für Einladung, Niederschrift oder Beschlussauszug (Issue #1902), je Körperschaft und Art höchstens
    eine. Ohne sie gilt das Layout von mandari (``services/dokumentvorlagen.py``).
    """

    #: Weg zum Mandanten für die verschlüsselten Felder (apps/common/feldverschluesselung.py)
    mandanten_pfad = "tenant"

    KIND_CHOICES = [
        ("invitation", "Einladung"),
        ("protocol", "Niederschrift"),
        ("resolution_extract", "Beschlussauszug"),
    ]

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    tenant = models.ForeignKey(
        SessionTenant,
        on_delete=models.CASCADE,
        related_name="document_templates",
        verbose_name="Mandant",
    )
    body = models.ForeignKey(
        SessionBody,
        on_delete=models.CASCADE,
        related_name="document_templates",
        verbose_name="Körperschaft",
    )
    kind = models.CharField(max_length=30, choices=KIND_CHOICES, verbose_name="Dokument")
    name = VerschluesseltesTextfeld(max_length=255, verbose_name="Dateiname", einzeilig=True)
    file = VerschluesseltesDateifeld(upload_to=Zufallsname("session/files/hausvorlagen/%Y/%m/"), verbose_name="Datei")
    file_schluessel = models.BinaryField(null=True, blank=True, editable=False, verbose_name="Datenschlüssel (Datei)")
    uploaded_by = models.ForeignKey(
        SessionUser,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="+",
        verbose_name="Hochgeladen von",
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "session_document_templates"
        verbose_name = "Word-Hausvorlage"
        verbose_name_plural = "Word-Hausvorlagen"
        ordering = ["kind", "created_at"]
        constraints = [
            models.UniqueConstraint(fields=["body", "kind"], name="uniq_session_document_template"),
        ]

    def __str__(self) -> str:
        return str(self.get_kind_display())


class SessionPaperKind(Mandantenbezug, models.Model):
    """
    Vorlagenart eines Mandanten (Issue #150): Kürzel, Bezeichnung, Nummernkreis, Hausvorlage, Gliederung,
    Pflichtabschnitte und -angaben sowie die Standard-Beratungsfolge.

    Jede Art gehört zu einer der festen Grundarten (``VORLAGENARTEN``), die als Schlüssel an der Vorlage
    (``SessionPaper.paper_type``), in OParl und in den Mitzeichnungsregeln bleiben. Regeln ohne eigenen Wert nehmen
    die Vorgabe der Grundart (``services/vorlagenart_service.py``).
    """

    #: Weg zum Mandanten für die verschlüsselten Felder (apps/common/feldverschluesselung.py)
    mandanten_pfad = "tenant"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    tenant = models.ForeignKey(
        SessionTenant,
        on_delete=models.CASCADE,
        related_name="paper_kinds",
        verbose_name="Mandant",
    )
    paper_type = models.CharField(max_length=100, choices=VORLAGENARTEN, verbose_name="Grundart")
    #: Leer: Bezeichnung der Grundart
    name = VerschluesseltesTextfeld(max_length=100, blank=True, verbose_name="Bezeichnung", einzeilig=True)
    short_name = VerschluesseltesTextfeld(max_length=20, blank=True, verbose_name="Kürzel", einzeilig=True)
    number_range = models.ForeignKey(
        SessionNumberRange,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="paper_kinds",
        verbose_name="Nummernkreis",
        help_text="Leer: Nummernkreis nach Grundart und Körperschaft",
    )
    house_template = models.ForeignKey(
        SessionHouseTemplate,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="paper_kinds",
        verbose_name="Hausvorlage",
        help_text="Leer: Standard-Hausvorlage",
    )
    #: ``{"sections", "required_sections", "required_fields", "consultations"}``; ``None`` oder fehlender Schlüssel:
    #: Vorgabe der Grundart
    rules = VerschluesseltesJSONFeld(null=True, blank=True, verbose_name="Regeln")
    order = models.PositiveSmallIntegerField(default=0, verbose_name="Reihenfolge")
    is_active = models.BooleanField(default=True, verbose_name="Aktiv")

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "session_paper_kinds"
        verbose_name = "Vorlagenart"
        verbose_name_plural = "Vorlagenarten"
        ordering = ["order", "created_at"]

    def __str__(self) -> str:
        return str(self.name or dict(VORLAGENARTEN).get(self.paper_type, self.paper_type))

    @property
    def label(self) -> str:
        """Bezeichnung für die Oberfläche: eigene oder die der Grundart."""
        return str(self)


class SessionPaper(EncryptionMixin, models.Model):
    """
    Paper/Vorlage within Session RIS.

    Extends OParlPaper with workflow and non-public content support.
    """

    # Sichtbarkeit nichtöffentlicher Vorlagen: SessionPaper.objects.visible_to(permissions)
    objects = PaperQuerySet.as_manager()

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    tenant = models.ForeignKey(
        SessionTenant,
        on_delete=models.CASCADE,
        related_name="papers",
        verbose_name="Mandant",
    )
    # Körperschaft (Issue #756): aus dem federführenden Gremium bzw. beim Anlegen gewählt, sonst die
    # Standardkörperschaft (save()). In der Datenbank nullbar wie SessionOrganization.body.
    body = models.ForeignKey(
        SessionBody,
        on_delete=models.RESTRICT,
        null=True,
        blank=True,
        related_name="papers",
        verbose_name="Körperschaft",
    )

    # OParl link (optional)
    oparl_paper = models.OneToOneField(
        "insight_core.OParlPaper",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="session_paper",
        verbose_name="OParl-Vorlage",
    )

    # Vorlagen- bzw. Drucksachennummer. Vergabe über den Nummernkreis (Issue #150), danach
    # unveränderlich; leer, solange die Vergabe noch aussteht (z. B. „bei Freigabe“).
    reference = models.CharField(
        max_length=100,
        blank=True,
        verbose_name="Vorlagennummer",
        help_text="Wird automatisch aus dem Nummernkreis vergeben, z. B. 22-0593 oder V/0599/2024",
    )
    reference_assigned_at = models.DateTimeField(null=True, blank=True, verbose_name="Nummer vergeben am")

    # Unternummern (Issue #150): Ergänzung, Neufassung, Antwort … zu einer Bezugsvorlage
    RELATION_CHOICES = [
        ("supplement", "Ergänzung"),
        ("revision", "Neufassung"),
        ("amendment", "Änderungsantrag"),
        ("answer", "Antwort/Stellungnahme"),
        ("recommendation", "Beschlussempfehlung"),
    ]
    parent_paper = models.ForeignKey(
        "self",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="child_papers",
        verbose_name="Bezugsvorlage",
    )
    relation_type = models.CharField(max_length=20, choices=RELATION_CHOICES, blank=True, verbose_name="Art des Bezugs")
    sub_number = models.PositiveSmallIntegerField(null=True, blank=True, verbose_name="Unternummer")

    # Basic info
    name = VerschluesseltesTextfeld(max_length=500, verbose_name="Betreff", einzeilig=True)
    paper_type = models.CharField(
        max_length=100,
        choices=VORLAGENARTEN,
        default="proposal",
        verbose_name="Vorlagenart",
    )
    # Vorlagenart des Mandanten (Issue #150); leer: die erste aktive Art zur Grundart ``paper_type``
    kind = models.ForeignKey(
        SessionPaperKind,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="papers",
        verbose_name="Vorlagenart des Mandanten",
    )

    # Content
    main_text = VerschluesseltesTextfeld(blank=True, verbose_name="Sachverhalt")
    resolution_text = VerschluesseltesTextfeld(blank=True, verbose_name="Beschlussvorschlag")
    #: Dokument aus dem Vorlageneditor (Issue #150): Abschnitte der Hausvorlage als bereinigtes HTML. Sachverhalt,
    #: Beschlussvorschlag und Erläuterung der Finanzen leitet ``vorlagen_inhalt`` beim Speichern daraus ab.
    content_html = VerschluesseltesTextfeld(blank=True, default="", db_default="", verbose_name="Dokument")

    # Non-public content (encrypted)
    confidential_text_encrypted = EncryptedTextField(blank=True, null=True, verbose_name="Vertraulicher Inhalt")

    # Visibility
    is_public = models.BooleanField(
        default=True,
        verbose_name="Öffentlich",
        help_text="Wird über OParl-API veröffentlicht",
    )
    # Stufe „vertraulich“ (Issue #774): nie öffentlich, sichtbar nur für den benannten Kreis (SessionConfidentialAccess)
    is_confidential = models.BooleanField(default=False, db_default=False, verbose_name="Vertraulich")

    # Workflow
    status = models.CharField(
        max_length=50,
        choices=[
            ("draft", "Entwurf"),
            ("review", "In Prüfung"),
            ("approved", "Freigegeben"),
            ("scheduled", "Terminiert"),
            ("completed", "Abgeschlossen"),
            ("withdrawn", "Zurückgezogen"),
        ],
        default="draft",
        verbose_name="Status",
    )

    # Dates
    date = models.DateField(blank=True, null=True, verbose_name="Datum")
    deadline = models.DateField(blank=True, null=True, verbose_name="Frist")

    # References
    originator_organization = models.ForeignKey(
        SessionOrganization,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="originated_papers",
        verbose_name="Einreichendes Gremium",
    )
    originator_person = models.ForeignKey(
        SessionPerson,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="originated_papers",
        verbose_name="Einreichende Person",
    )

    # Consultation chain
    main_organization = models.ForeignKey(
        SessionOrganization,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="main_papers",
        verbose_name="Federführendes Gremium",
    )

    # Ämterstruktur und Mitzeichnung (Issue #81)
    # Angelegenheit einer Ortschaft (Issue #761, z. B. § 94 NKomVG): Ortsrat und Ortsvorsteher sehen die Unterlage
    # kraft Mandats, auch wenn sie nicht auf ihrer eigenen Tagesordnung steht
    local_councils = models.ManyToManyField(
        SessionOrganization,
        blank=True,
        related_name="local_papers",
        limit_choices_to={"organization_type": SessionOrganization.TYPE_LOCAL_COUNCIL},
        verbose_name="Betrifft Ortschaft",
        help_text="Ortsrat bzw. Ortsvorsteherin oder Ortsvorsteher sehen die Unterlage, sobald sie beraten wird",
    )
    lead_department = models.ForeignKey(
        SessionOrganization,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="lead_papers",
        verbose_name="Federführendes Amt",
        help_text="Amt/Fachbereich, das die Vorlage erstellt hat",
    )
    # Pflichtangabe vor der Vorlage zur Freigabe; None = noch nicht erfasst
    has_financial_impact = models.BooleanField(null=True, blank=True, verbose_name="Finanzielle Auswirkungen")
    financial_impact_note = VerschluesseltesTextfeld(
        blank=True,
        verbose_name="Erläuterung der finanziellen Auswirkungen",
        help_text="z. B. Höhe, Haushaltsstelle, Deckung",
    )

    # Source (if from application)
    source_application = models.ForeignKey(
        "SessionApplication",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="created_papers",
        verbose_name="Ursprungsantrag",
    )

    # Workflow tracking
    created_by = models.ForeignKey(
        SessionUser,
        on_delete=models.SET_NULL,
        null=True,
        related_name="created_papers",
        verbose_name="Erstellt von",
    )
    approved_by = models.ForeignKey(
        SessionUser,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="approved_papers",
        verbose_name="Freigegeben von",
    )
    approved_at = models.DateTimeField(blank=True, null=True, verbose_name="Freigegeben am")
    # Vier-Augen-Prinzip und Vertretung (Issue #222)
    content_edited_by = models.ForeignKey(
        SessionUser,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="+",
        verbose_name="Zuletzt inhaltlich bearbeitet von",
    )
    approved_on_behalf_of = models.ForeignKey(
        SessionUser,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="+",
        verbose_name="Freigegeben in Vertretung für",
    )
    #: Anmerkung der letzten Zurückweisung im Freigabelauf (Issue #529). Die Mail an die erstellende Person liest sie
    #: hier, wenn sie aus dem Abonnement ``session.benachrichtigung`` kommt: Das Ereignis nennt nur Kennungen.
    rejection_note = VerschluesseltesTextfeld(
        blank=True, default="", db_default="", verbose_name="Anmerkung der Zurückweisung"
    )

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    #: ``modified`` der OParl-Schnittstelle über Änderungen hinweg, die nicht öffentlich sind (Issue #1229): War die
    #: letzte Änderung eine erfasste, die die Öffentlichkeit nicht erfährt (``nonpublic_updated_at`` gleich
    #: ``updated_at``), gilt dieser Zeitpunkt, sonst ``updated_at`` (``hub.ris.mapping.session.public_modified``).
    public_modified_at = models.DateTimeField("Öffentlich geändert am", null=True, blank=True, editable=False)
    nonpublic_updated_at = models.DateTimeField(
        "Zuletzt nichtöffentlich geändert am", null=True, blank=True, editable=False
    )

    class Meta:
        db_table = "session_papers"
        verbose_name = "Vorlage"
        verbose_name_plural = "Vorlagen"
        ordering = ["-date", "-created_at"]
        constraints = [
            # Eindeutig je Mandant, sobald vergeben; mehrere Entwürfe ohne Nummer sind erlaubt
            models.UniqueConstraint(
                fields=["tenant", "reference"],
                condition=~models.Q(reference=""),
                name="uniq_session_paper_reference",
            ),
            models.UniqueConstraint(
                fields=["parent_paper", "sub_number"],
                condition=models.Q(sub_number__isnull=False),
                name="uniq_session_paper_sub_number",
            ),
            models.CheckConstraint(
                condition=models.Q(is_confidential=False) | models.Q(is_public=False),
                name="session_paper_confidential_np",
            ),
        ]

    def __str__(self):
        return f"{self.reference or 'ohne Nummer'}: {self.name}"

    @property
    def display_reference(self) -> str:
        """Nummer für die Anzeige; vor der Vergabe ein klarer Hinweis statt eines leeren Felds."""
        return self.reference or "Nummer folgt"

    def save(self, *args: Any, **kwargs: Any) -> None:
        # Körperschaft vor der Nummernvergabe: Sie wählt den Nummernkreis und füllt {koerperschaft} (Issue #756)
        if self.body_id is None and self.tenant_id is not None:
            from .services import body_service

            self.body = body_service.body_for_paper(self)
            update_fields = kwargs.get("update_fields")
            if update_fields is not None:
                kwargs["update_fields"] = {*update_fields, "body"}
        # Nummernvergabe (Issue #150) in derselben Transaktion wie das Speichern: scheitert das
        # Speichern, wird auch der Zähler zurückgesetzt – keine verbrannten Nummern.
        if self.reference:
            super().save(*args, **kwargs)
            return
        from django.db import transaction

        from .services import numbering_service

        with transaction.atomic():
            bestand = not self._state.adding
            vergeben = numbering_service.assign_if_due(self)
            if vergeben:
                felder = {"reference", "reference_assigned_at", "sub_number"}
                if self.content_html:
                    from .services import vorlage_ausgabe

                    # Platzhalter {vorlagennummer} im Dokument: Die Textfelder (Niederschrift, OParl) tragen jetzt
                    # die Nummer statt „Nummer folgt“, auch wenn der Inhalt schon festgeschrieben ist (Issue #150)
                    abgeleitet = vorlage_ausgabe.felder_ableiten(self)
                    for feld, wert in abgeleitet.items():
                        setattr(self, feld, wert)
                    felder |= set(abgeleitet)
                update_fields = kwargs.get("update_fields")
                if update_fields is not None:
                    kwargs["update_fields"] = {*update_fields, *felder}
            super().save(*args, **kwargs)
            if vergeben and bestand:
                from .services import agenda_service

                # TOPs, die vor der Vergabe aus der Beratungsfolge entstanden sind, tragen jetzt die Nummer
                agenda_service.sync_paper_item_names(self)

    def get_encryption_organization(self):
        """Return tenant for encryption."""
        return self.tenant


# =============================================================================
# ANTRÄGE UND ANFRAGEN (Geschäftsgang: Issue #1769)
# =============================================================================

#: Arten eines Antrags (Schlüssel, Bezeichnung); auch die Antwortfristen speichern nur diese Schlüssel
ANTRAGSARTEN: list[tuple[str, str]] = [
    ("motion", "Antrag"),
    ("inquiry", "Anfrage"),
    ("resolution", "Resolution"),
    ("urgent", "Dringlichkeitsantrag"),
    ("amendment", "Änderungsantrag"),
    ("other", "Sonstiges"),
]

#: Wartegründe eines Zwischenstands: feste Liste, damit sich auswerten lässt, woran es liegt
WARTEGRUENDE: list[tuple[str, str]] = [
    ("department", "Beteiligung eines weiteren Amts"),
    ("external", "Antwort einer externen Stelle"),
    ("site_visit", "Prüfung vor Ort"),
    ("budget", "Haushalt und Finanzierung"),
    ("legal", "Rechtsprüfung"),
    ("coordination", "Abstimmung im Dezernat"),
    ("other", "Sonstiges"),
]


class SessionResponsePeriod(Mandantenbezug, models.Model):
    """
    Antwortfrist für Anträge und Anfragen (Issue #1769) je Art und Typ des einreichenden Gremiums.

    Fristen stehen in der Geschäftsordnung oder Hauptsatzung der Kommune (``source``) und sind deshalb eine Einstellung
    des Mandanten. Leere Angaben gelten für alle; es gilt die genaueste Regel
    (``services/geschaeftsgang_service.passende_regel``).
    """

    UNIT_DAYS = "days"
    UNIT_WEEKS = "weeks"
    UNIT_MONTHS = "months"
    UNIT_CHOICES = [(UNIT_DAYS, "Tage"), (UNIT_WEEKS, "Wochen"), (UNIT_MONTHS, "Monate")]

    #: Weg zum Mandanten für die verschlüsselten Felder (apps/common/feldverschluesselung.py)
    mandanten_pfad = "tenant"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    tenant = models.ForeignKey(
        SessionTenant,
        on_delete=models.CASCADE,
        related_name="response_periods",
        verbose_name="Mandant",
    )
    application_type = models.CharField(
        max_length=100, choices=ANTRAGSARTEN, blank=True, default="", verbose_name="Art des Antrags"
    )
    organization_type = models.CharField(
        max_length=100,
        choices=[
            (wert, text)
            for wert, text in SessionOrganization._meta.get_field("organization_type").choices
            if wert != "department"
        ],
        blank=True,
        default="",
        verbose_name="Einreichendes Gremium",
    )
    amount = models.PositiveSmallIntegerField(verbose_name="Frist")
    unit = models.CharField(max_length=10, choices=UNIT_CHOICES, default=UNIT_WEEKS, verbose_name="Einheit")
    source = VerschluesseltesTextfeld(max_length=200, blank=True, verbose_name="Rechtsgrundlage", einzeilig=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "session_response_periods"
        verbose_name = "Antwortfrist"
        verbose_name_plural = "Antwortfristen"
        ordering = ["application_type", "organization_type"]
        constraints = [
            models.UniqueConstraint(
                fields=["tenant", "application_type", "organization_type"], name="uniq_session_response_period"
            ),
        ]

    def __str__(self) -> str:
        return f"{self.art_text}, {self.gremium_text}: {self.frist_text}"

    @property
    def art_text(self) -> str:
        return str(self.get_application_type_display()) if self.application_type else "Alle Arten"

    @property
    def gremium_text(self) -> str:
        return str(self.get_organization_type_display()) if self.organization_type else "alle Gremien"

    @property
    def frist_text(self) -> str:
        einzahl = {self.UNIT_DAYS: "Tag", self.UNIT_WEEKS: "Woche", self.UNIT_MONTHS: "Monat"}
        return f"{self.amount} {einzahl[self.unit] if self.amount == 1 else self.get_unit_display()}"


class SessionApplication(EncryptionMixin, models.Model):
    """
    Application (Antrag) from political organizations.

    This enables simple form-based submission of applications from
    parties/factions without requiring document uploads.
    """

    #: Beantwortet: setzt nur die Antwort der Verwaltung (Befehl ``session.application.answer``, Issue #1769)
    ANSWERED = "answered"
    #: Stände, mit denen die Bearbeitung endet; das Datum steht in ``completed_on``
    FINAL_STATUSES = frozenset({"rejected", "converted", ANSWERED, "withdrawn"})

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    tenant = models.ForeignKey(
        SessionTenant,
        on_delete=models.CASCADE,
        related_name="applications",
        verbose_name="Mandant",
    )

    # Reference
    reference = models.CharField(
        max_length=100,
        blank=True,
        verbose_name="Eingangsnummer",
        help_text="Wird automatisch vergeben",
    )

    # Basic info
    title = VerschluesseltesTextfeld(max_length=500, verbose_name="Titel", einzeilig=True)
    application_type = models.CharField(
        max_length=100,
        choices=ANTRAGSARTEN,
        default="motion",
        verbose_name="Art des Antrags",
    )

    # Content
    justification = VerschluesseltesTextfeld(
        verbose_name="Begründung",
        help_text="Warum soll dieser Antrag beschlossen werden?",
    )
    resolution_proposal = VerschluesseltesTextfeld(
        verbose_name="Beschlussvorschlag",
        help_text="Was genau soll beschlossen werden?",
    )
    financial_impact = VerschluesseltesTextfeld(
        blank=True,
        verbose_name="Finanzielle Auswirkungen",
        help_text="Welche Kosten entstehen? (optional)",
    )

    # Additional content (encrypted for non-public)
    additional_info_encrypted = EncryptedTextField(
        blank=True, null=True, verbose_name="Zusätzliche vertrauliche Informationen"
    )

    # Submitter info
    submitting_organization = models.ForeignKey(
        "tenants.Organization",
        on_delete=models.SET_NULL,
        null=True,
        related_name="submitted_applications",
        verbose_name="Einreichende Organisation",
        help_text="Fraktion/Partei, die den Antrag einreicht",
    )
    # Einreichung per API-Token (Issue #316): Nur dieses Token (bzw. ein Token derselben verbundenen
    # Organisation) darf den Rückmeldestand über die Session-API abrufen.
    submitted_via_token = models.ForeignKey(
        "SessionAPIToken",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="+",
        verbose_name="Eingereicht mit API-Token",
    )
    submitter_name = VerschluesseltesTextfeld(max_length=255, verbose_name="Name des Einreichers", einzeilig=True)
    submitter_email = VerschluesseltesTextfeld(
        max_length=254, verbose_name="E-Mail des Einreichers", einzeilig=True, validators=[validate_email]
    )
    submitter_phone = VerschluesseltesTextfeld(
        max_length=50, blank=True, verbose_name="Telefon des Einreichers", einzeilig=True
    )

    # Co-signers
    co_signers = VerschluesseltesTextfeld(
        blank=True,
        verbose_name="Mitunterzeichner",
        help_text="Namen der Mitunterzeichner (einer pro Zeile)",
    )

    # Target committee
    target_organization = models.ForeignKey(
        SessionOrganization,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="received_applications",
        verbose_name="Zielgremium",
        help_text="An welches Gremium soll der Antrag gehen?",
    )

    # Status
    status = models.CharField(
        max_length=50,
        choices=[
            ("submitted", "Eingereicht"),
            ("received", "Eingegangen"),
            ("in_review", "In Prüfung"),
            ("accepted", "Angenommen"),
            ("rejected", "Abgelehnt"),
            ("converted", "In Vorlage umgewandelt"),
            (ANSWERED, "Beantwortet"),
            ("withdrawn", "Zurückgezogen"),
        ],
        default="submitted",
        verbose_name="Status",
    )

    # Processing
    received_at = models.DateTimeField(blank=True, null=True, verbose_name="Eingegangen am")
    received_by = models.ForeignKey(
        SessionUser,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="received_applications",
        verbose_name="Bearbeitet von",
    )
    processing_notes = VerschluesseltesTextfeld(blank=True, verbose_name="Bearbeitungsnotizen")

    # Urgency
    is_urgent = models.BooleanField(
        default=False,
        verbose_name="Dringend",
        help_text="Soll der Antrag bevorzugt behandelt werden?",
    )
    urgency_reason = VerschluesseltesTextfeld(blank=True, verbose_name="Begründung der Dringlichkeit")

    # Deadline
    deadline = models.DateField(
        blank=True,
        null=True,
        verbose_name="Gewünschter Beratungstermin",
        help_text="Bis wann soll der Antrag behandelt werden?",
    )

    # Timestamps
    submitted_at = models.DateTimeField(auto_now_add=True, verbose_name="Eingereicht am")
    updated_at = models.DateTimeField(auto_now=True)

    # Profil Einreichung (Issue #1228): Prüfsumme des Inhalts der Anfrage im Format von Content-Digest (RFC 9530),
    # wie sie die Eingangsbestätigung nennt. Leer bei Einreichungen über andere Wege.
    content_digest = models.CharField(
        max_length=100, blank=True, default="", db_default="", verbose_name="Prüfsumme der Einreichung"
    )
    # Person, die eingereicht hat (Auslöser ``user:<id>`` des Befehls ``submission.submit``: Work und das Profil
    # Einreichung). Im Profil sieht und zurücknimmt eine Person nur ihre eigenen Einreichungen. Leer bei
    # Einreichungen mit API-Token und bei älteren Einreichungen.
    submitted_by_user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="+",
        verbose_name="Eingereicht von (Konto)",
    )

    # Geschäftsgang (Issue #1769): Wer bearbeitet den Antrag, bis wann, und womit endet er? Die Stationen der
    # beteiligten Ämter stehen in SessionApplicationStation, die Zwischenstände in SessionApplicationProgress.
    origin_organization = models.ForeignKey(
        SessionOrganization,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="originated_applications",
        verbose_name="Einreichendes Gremium",
        help_text="z. B. der Ortsrat, von dem der Antrag kommt; bestimmt die Antwortfrist",
    )
    lead_department = models.ForeignKey(
        SessionOrganization,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="led_applications",
        verbose_name="Federführendes Amt",
    )
    lead_assigned_at = models.DateTimeField(blank=True, null=True, verbose_name="Federführung seit")
    response_due = models.DateField(blank=True, null=True, verbose_name="Antwortfrist")
    # Regel, aus der die Frist stammt; leer heißt von Hand gesetzt (oder die Regel gibt es nicht mehr)
    response_period = models.ForeignKey(
        SessionResponsePeriod,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="applications",
        verbose_name="Regel der Antwortfrist",
    )
    expected_on = models.DateField(blank=True, null=True, verbose_name="Voraussichtliche Antwort")
    completed_on = models.DateField(
        blank=True,
        null=True,
        verbose_name="Abgeschlossen am",
        help_text="Tag der Antwort, der Umwandlung, der Ablehnung oder der Rücknahme",
    )
    answer_text = VerschluesseltesTextfeld(blank=True, default="", db_default="", verbose_name="Antwort")
    answer_file = models.ForeignKey(
        "SessionFile",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="answered_applications",
        verbose_name="Antwort als Dokument",
    )

    class Meta:
        db_table = "session_applications"
        verbose_name = "Antrag"
        verbose_name_plural = "Anträge"
        ordering = ["-submitted_at"]
        constraints = [
            models.UniqueConstraint(
                fields=["tenant", "reference"],
                condition=~models.Q(reference=""),
                name="uniq_session_application_reference",
            ),
        ]

    def __str__(self):
        return f"{self.reference or 'NEU'}: {self.title}"

    def get_encryption_organization(self):
        """Return tenant for encryption."""
        return self.tenant

    @property
    def is_open(self) -> bool:
        """In Bearbeitung: noch nicht beantwortet, umgewandelt, abgelehnt oder zurückgezogen."""
        return self.status not in self.FINAL_STATUSES

    @property
    def response_overdue(self) -> bool:
        """Antwortfrist verstrichen, ohne dass die Bearbeitung beendet ist (Issue #1769)."""
        return self.is_open and self.response_due is not None and self.response_due < timezone.localdate()

    def _abschluss_festhalten(self, kwargs: dict[str, Any]) -> bool:
        """
        Tag des Abschlusses mit dem Status führen, auf jedem Weg (Bearbeitung, Umwandlung, Rücknahme, Verwaltung);
        wahr, wenn ein laufender Antrag jetzt endet.

        Ein abgeschlossener Antrag ohne Datum bekommt nur beim Wechsel eines; Bestand, der schon vor Issue #1769
        abgeschlossen war, bleibt ohne, statt ein falsches zu nennen.
        """
        update_fields = kwargs.get("update_fields")
        if update_fields is not None and "status" not in update_fields:
            return False
        bisher, neu = self.completed_on, self._state.adding
        beendet = False
        if self.is_open:
            self.completed_on = None
        else:
            alt = None if neu else type(self).objects.filter(pk=self.pk).values_list("status", flat=True).first()
            beendet = alt not in self.FINAL_STATUSES
            if beendet and self.completed_on is None:
                self.completed_on = timezone.localdate()
        if update_fields is not None and self.completed_on != bisher:
            kwargs["update_fields"] = {*update_fields, "completed_on"}
        return beendet and not neu

    def save(self, *args: Any, **kwargs: Any) -> None:
        from .services import geschaeftsgang_service

        beendet = self._abschluss_festhalten(kwargs)
        if self._state.adding and self.response_due is None:
            # Antwortfrist nach den Regeln des Mandanten (Issue #1769), auf jedem Weg der Einreichung
            geschaeftsgang_service.frist_setzen(self)
        # Auto-generate reference on first save.
        # Sicherheit: Die Vergabe läuft in einer Transaktion mit Zeilen-Lock
        # auf dem Tenant, damit parallele Einreichungen keine doppelten
        # Eingangsnummern erzeugen. Zusätzlich sichert der UniqueConstraint
        # (tenant, reference) auf DB-Ebene ab.
        if not self.reference:
            from django.db import transaction

            with transaction.atomic():
                # Serialisiert die Nummernvergabe pro Mandant
                SessionTenant.objects.select_for_update().get(pk=self.tenant_id)
                self.reference = self._next_reference()
                super().save(*args, **kwargs)
        else:
            super().save(*args, **kwargs)
        if beendet:
            # Offene Anforderungen an Ämter und der Zwischenstand enden mit der Bearbeitung
            geschaeftsgang_service.beenden(self)

    def _next_reference(self) -> str:
        """Nächste freie Eingangsnummer für Tenant + Jahr (numerisch ermittelt, Jahr in Ortszeit)."""
        year = timezone.localdate().year
        prefix = f"A/{year}/"
        max_num = 0
        refs = SessionApplication.objects.filter(
            tenant_id=self.tenant_id,
            reference__startswith=prefix,
        ).values_list("reference", flat=True)
        for ref in refs:
            try:
                num = int(ref.rsplit("/", 1)[-1])
            except (TypeError, ValueError):
                continue
            max_num = max(max_num, num)
        return f"{prefix}{max_num + 1:04d}"


class SessionApplicationStation(Mandantenbezug, models.Model):
    """
    Station eines beteiligten Amts im Geschäftsgang eines Antrags (Issue #1769).

    Stationen mit gleicher Reihenfolge laufen gleichzeitig, eine höhere wartet, bis die niedrigeren erledigt sind.
    ``question`` und ``opinion`` sind intern; ``result`` ist der Satz, den die Einreichenden sehen dürfen.
    """

    REQUESTED = "requested"
    GIVEN = "given"
    CANCELLED = "cancelled"
    STATUS_CHOICES = [
        (REQUESTED, "Stellungnahme angefordert"),
        (GIVEN, "Stellungnahme abgegeben"),
        (CANCELLED, "Anforderung zurückgezogen"),
    ]

    #: Weg zum Mandanten für die verschlüsselten Felder (apps/common/feldverschluesselung.py)
    mandanten_pfad = "application__tenant"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    application = models.ForeignKey(
        SessionApplication, on_delete=models.CASCADE, related_name="stations", verbose_name="Antrag"
    )
    department = models.ForeignKey(
        SessionOrganization,
        on_delete=models.CASCADE,
        related_name="application_stations",
        verbose_name="Amt/Fachbereich",
    )
    order = models.PositiveIntegerField(default=1, verbose_name="Reihenfolge")
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default=REQUESTED, verbose_name="Stand")
    question = VerschluesseltesTextfeld(blank=True, default="", verbose_name="Frage an das Amt")
    due_on = models.DateField(blank=True, null=True, verbose_name="Stellungnahme bis")
    opinion = VerschluesseltesTextfeld(blank=True, default="", verbose_name="Stellungnahme (intern)")
    result = VerschluesseltesTextfeld(blank=True, default="", verbose_name="Ergebnis für die Einreichenden")
    requested_at = models.DateTimeField(auto_now_add=True, verbose_name="Angefordert am")
    requested_by = models.ForeignKey(
        SessionUser, on_delete=models.SET_NULL, null=True, blank=True, related_name="+", verbose_name="Angefordert von"
    )
    #: Seit wann das Amt an der Reihe ist: bei der Anforderung oder mit dem Abschluss der Stationen davor
    started_at = models.DateTimeField(blank=True, null=True, verbose_name="An der Reihe seit")
    completed_at = models.DateTimeField(blank=True, null=True, verbose_name="Erledigt am")
    completed_by = models.ForeignKey(
        SessionUser, on_delete=models.SET_NULL, null=True, blank=True, related_name="+", verbose_name="Erledigt von"
    )

    class Meta:
        db_table = "session_application_stations"
        verbose_name = "Station im Geschäftsgang"
        verbose_name_plural = "Stationen im Geschäftsgang"
        ordering = ["order", "requested_at"]

    def __str__(self) -> str:
        return f"{self.department.name}: {self.get_status_display()}"

    @property
    def is_active(self) -> bool:
        """Das Amt ist an der Reihe."""
        return self.status == self.REQUESTED and self.started_at is not None

    @property
    def is_waiting(self) -> bool:
        """Angefordert, aber eine Station davor ist noch offen."""
        return self.status == self.REQUESTED and self.started_at is None

    @property
    def overdue(self) -> bool:
        return self.status == self.REQUESTED and self.due_on is not None and self.due_on < timezone.localdate()


class SessionApplicationProgress(Mandantenbezug, models.Model):
    """
    Zwischenstand zu einem Antrag für die Einreichenden (Issue #1769).

    Jede Meldung bleibt stehen; die jüngste gilt. ``ended_at`` hält fest, bis wann sie galt: So lässt sich auswerten,
    wie lange Vorgänge aus welchem Grund warten.
    """

    #: Weg zum Mandanten für die verschlüsselten Felder (apps/common/feldverschluesselung.py)
    mandanten_pfad = "application__tenant"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    application = models.ForeignKey(
        SessionApplication, on_delete=models.CASCADE, related_name="progress", verbose_name="Antrag"
    )
    department = models.ForeignKey(
        SessionOrganization,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="+",
        verbose_name="Amt/Fachbereich",
    )
    message = VerschluesseltesTextfeld(blank=True, default="", verbose_name="Zwischenstand")
    waiting_reason = models.CharField(
        max_length=30, choices=WARTEGRUENDE, blank=True, default="", verbose_name="Wartegrund"
    )
    created_by = models.ForeignKey(
        SessionUser, on_delete=models.SET_NULL, null=True, blank=True, related_name="+", verbose_name="Gemeldet von"
    )
    created_at = models.DateTimeField(auto_now_add=True, verbose_name="Gemeldet am")
    ended_at = models.DateTimeField(blank=True, null=True, verbose_name="Galt bis")

    class Meta:
        db_table = "session_application_progress"
        verbose_name = "Zwischenstand"
        verbose_name_plural = "Zwischenstände"
        ordering = ["-created_at"]

    def __str__(self) -> str:
        return f"Zwischenstand vom {timezone.localtime(self.created_at).strftime('%d.%m.%Y')}"


class SessionSubmissionUpload(Mandantenbezug, models.Model):
    """
    Anlage, die eine Person über das Profil Einreichung vorab hochgeladen hat (Issue #1228).

    Geprüft wird beim Hochladen wie bei Antrags-Anhängen (Dateityp, Größe, Virenprüfung). Die Datei gehört der
    Person, die sie hochgeladen hat, und nur bei diesem Mandanten; sie lässt sich bis ``expires_at`` in einer
    Einreichung verwenden. Beim Einreichen übernimmt der Befehl ``submission.submit`` sie in die Ablage der
    Anlagen; danach wird der Inhalt hier gelöscht, die Angaben (Name, Größe, SHA-256) bleiben für Wiederholungen
    mit demselben Idempotenzschlüssel bis zum Aufräumen erhalten.

    Die Dateien liegen unter ``session/files/`` und sind nie über /media/ abrufbar (PROTECTED_MEDIA_PREFIXES); das
    Profil liefert ihren Inhalt nie aus.
    """

    #: Weg zum Mandanten für die verschlüsselten Felder (apps/common/feldverschluesselung.py)
    mandanten_pfad = "tenant"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    tenant = models.ForeignKey(
        SessionTenant,
        on_delete=models.CASCADE,
        related_name="submission_uploads",
        verbose_name="Mandant",
    )
    # Beim Löschen des Kontos bleibt die Zeile ohne Person zurück, bis das Aufräumen auch die Datei löscht
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        related_name="+",
        verbose_name="Hochgeladen von",
    )
    client_id = models.CharField(max_length=100, blank=True, verbose_name="Anwendung (Client-ID)")
    name = VerschluesseltesTextfeld(max_length=255, verbose_name="Dateiname", einzeilig=True)
    mime_type = models.CharField(max_length=100, verbose_name="MIME-Typ")
    size = models.PositiveBigIntegerField(verbose_name="Größe (Bytes)")
    sha256 = models.CharField(max_length=64, verbose_name="SHA-256")
    # Verschlüsselt mit einem Datenschlüssel je Datei (Issue #1695)
    file = VerschluesseltesDateifeld(upload_to="session/files/einreichungen/%Y/%m/", blank=True, verbose_name="Datei")
    file_schluessel = models.BinaryField(null=True, blank=True, editable=False, verbose_name="Datenschlüssel (Datei)")
    created_at = models.DateTimeField(auto_now_add=True, verbose_name="Hochgeladen am")
    expires_at = models.DateTimeField(verbose_name="Verwendbar bis")
    used_at = models.DateTimeField(null=True, blank=True, verbose_name="Verwendet am")
    # SHA-256 des Idempotenzschlüssels der Einreichung, die die Datei verwendet: Eine Datei lässt sich nur in einer
    # Einreichung verwenden, eine Wiederholung mit demselben Schlüssel zählt nicht als zweite Verwendung
    used_for_key = models.CharField(max_length=64, blank=True, default="", verbose_name="Verwendet für (Schlüssel)")
    application = models.ForeignKey(
        SessionApplication,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="+",
        verbose_name="Einreichung",
    )

    class Meta:
        db_table = "session_submission_uploads"
        verbose_name = "Hochgeladene Anlage (Einreichung)"
        verbose_name_plural = "Hochgeladene Anlagen (Einreichung)"
        indexes = [
            models.Index(fields=["tenant", "user"], name="session_sub_upload_owner_idx"),
            models.Index(fields=["expires_at"], name="session_sub_upload_exp_idx"),
        ]

    def __str__(self) -> str:
        return f"Anlage {self.name}"


# =============================================================================
# LEGISLATIVE TERM (Wahlperioden, Issue #35)
# =============================================================================


class SessionLegislativeTerm(Mandantenbezug, models.Model):
    """
    Wahlperiode eines Mandanten (Issue #35).

    Wird in der Session-OParl-API als ``legislativeTerm`` am Body
    ausgeliefert. Pflege unter Einstellungen → Wahlperioden.
    """

    #: Weg zum Mandanten für die verschlüsselten Felder (apps/common/feldverschluesselung.py)
    mandanten_pfad = "tenant"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    tenant = models.ForeignKey(
        SessionTenant,
        on_delete=models.CASCADE,
        related_name="legislative_terms",
        verbose_name="Mandant",
    )

    name = VerschluesseltesTextfeld(
        max_length=255, verbose_name="Name", help_text="z. B. Wahlperiode 2025–2030", einzeilig=True
    )
    # Nummer der Wahlperiode für Drucksachennummern wie „22-0593“ (Platzhalter {wp}, Issue #150)
    number = models.PositiveSmallIntegerField(
        null=True,
        blank=True,
        verbose_name="Nummer",
        help_text="z. B. 22 für die 22. Wahlperiode; Grundlage des Platzhalters {wp} in Nummernkreisen",
    )
    start_date = models.DateField(blank=True, null=True, verbose_name="Beginn")
    end_date = models.DateField(blank=True, null=True, verbose_name="Ende")

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    #: ``modified`` der OParl-Schnittstelle über Änderungen hinweg, die nicht öffentlich sind (Issue #1229): War die
    #: letzte Änderung eine erfasste, die die Öffentlichkeit nicht erfährt (``nonpublic_updated_at`` gleich
    #: ``updated_at``), gilt dieser Zeitpunkt, sonst ``updated_at`` (``hub.ris.mapping.session.public_modified``).
    public_modified_at = models.DateTimeField("Öffentlich geändert am", null=True, blank=True, editable=False)
    nonpublic_updated_at = models.DateTimeField(
        "Zuletzt nichtöffentlich geändert am", null=True, blank=True, editable=False
    )

    class Meta:
        db_table = "session_legislative_terms"
        verbose_name = "Wahlperiode"
        verbose_name_plural = "Wahlperioden"
        ordering = ["-start_date", "created_at"]  # Name verschlüsselt (#1695)

    def __str__(self):
        return f"{self.name} ({self.tenant.name})"

    def contains(self, date) -> bool:
        """Liegt das Datum im Zeitraum der Periode (offene Grenzen zählen mit)?"""
        if date is None:
            return False
        if self.start_date and date < self.start_date:
            return False
        if self.end_date and date > self.end_date:
            return False
        return bool(self.start_date or self.end_date)

    def overlaps(self, start, end) -> bool:
        """Überschneidet sich die Periode mit dem Zeitraum [start, end]? Offene Grenzen gelten als unbegrenzt."""
        if self.end_date is not None and start is not None and self.end_date < start:
            return False
        return not (self.start_date is not None and end is not None and end < self.start_date)

    @property
    def is_current(self) -> bool:
        """Umfasst die Periode das heutige Datum?"""
        return self.contains(timezone.localdate())

    @classmethod
    def for_date(cls, tenant, date, *, fallback=True):
        """
        Passende Wahlperiode eines Mandanten zu einem Datum (Issue #39).

        Fallback: aktuelle Periode (enthält heute), sonst die jüngste. Ohne ``fallback`` nur die
        Periode, die das Datum enthält, sonst None (Besetzungen außerhalb jeder Periode).
        Gibt None zurück, wenn der Mandant keine Perioden pflegt.
        """
        terms = list(cls.objects.filter(tenant=tenant))
        if not terms:
            return None
        if date is not None:
            for term in terms:
                if term.contains(date):
                    return term
        return cls.current_for(tenant) if fallback else None

    @classmethod
    def current_for(cls, tenant):
        """Aktuelle Wahlperiode des Mandanten (enthält heute, sonst die jüngste)."""
        terms = list(cls.objects.filter(tenant=tenant))
        if not terms:
            return None
        today = timezone.localdate()
        for term in terms:
            if term.contains(today):
                return term
        # Jüngste Periode: höchstes Startdatum zuerst, Perioden ohne Datum zuletzt
        terms.sort(key=lambda t: (t.start_date is not None, t.start_date or timezone.localdate()), reverse=True)
        return terms[0]


# =============================================================================
# OPARL TOMBSTONES (Issue #35)
# =============================================================================


class SessionOParlTombstone(models.Model):
    """
    Tombstone für die Session-OParl-API (Issue #35, OParl 1.1 §2.8).

    Objekte, die einmal öffentlich über die OParl-API ausgeliefert wurden
    und danach gelöscht oder auf „nicht öffentlich“ gestellt werden,
    hinterlassen hier einen Grabstein. Die API liefert dafür weiterhin
    HTTP 200 mit dem gekürzten Objekt (``deleted: true``) und nimmt die
    Tombstones in ``modified_since``-Listen auf, damit inkrementelle
    Clients (z. B. der Insight-Ingestor) Löschungen zuverlässig mitbekommen.

    Sicherheit: Ein Tombstone enthält KEINE Inhalte — nur Objekttyp, ID
    und Zeitstempel.
    """

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    tenant = models.ForeignKey(
        SessionTenant,
        on_delete=models.CASCADE,
        related_name="oparl_tombstones",
        verbose_name="Mandant",
    )

    # Objekttyp = URL-Segment der API (meeting, paper, file, agendaitem, …)
    oparl_type = models.CharField(max_length=50, verbose_name="Objekttyp")
    object_id = models.UUIDField(verbose_name="Objekt-ID")

    # created des ursprünglichen Objekts (für das Pflichtfeld created)
    object_created_at = models.DateTimeField(verbose_name="Objekt erstellt am")
    deleted_at = models.DateTimeField(default=timezone.now, verbose_name="Gelöscht am")

    class Meta:
        db_table = "session_oparl_tombstones"
        verbose_name = "OParl-Tombstone"
        verbose_name_plural = "OParl-Tombstones"
        unique_together = ["tenant", "oparl_type", "object_id"]
        indexes = [
            models.Index(fields=["tenant", "oparl_type", "deleted_at"]),
        ]

    def __str__(self):
        return f"Tombstone {self.oparl_type}/{self.object_id} ({self.tenant.slug})"


# =============================================================================
# CONSULTATION MODELS (Beratungsfolge, Issue #34)
# =============================================================================


class SessionConsultation(models.Model):
    """
    Beratungsstation einer Vorlage (Beratungsfolge, Issue #34).

    Bildet den realen Entscheidungsweg einer Vorlage über mehrere Gremien ab
    (z. B. Fachausschuss -> Hauptausschuss -> Rat). Entspricht der OParl-
    Entität ``Consultation``: Rolle (Vorberatung/Anhörung/Entscheidung),
    ``authoritative``-Flag für die entscheidende Station, Verknüpfung zum
    Tagesordnungspunkt, sobald die Station terminiert ist, und Ergebnis je
    Station (wird beim Erfassen des Abstimmungsergebnisses am TOP
    automatisch zurückgeschrieben, siehe signals.sync_consultation_result).
    """

    #: Weg zum Mandanten (apps/common/mandanten.py)
    mandanten_pfad = "paper__tenant"

    ROLE_CHOICES = [
        ("preliminary", "Vorberatung"),
        ("hearing", "Anhörung"),
        ("decision", "Entscheidung"),
        ("information", "Kenntnisnahme"),
    ]

    # Ergebnis-Auswahl entspricht SessionAgendaItem.vote_result, damit die
    # Rückschreibung 1:1 möglich ist.
    RESULT_CHOICES = [
        ("pending", "Ausstehend"),
        ("approved", "Angenommen"),
        ("rejected", "Abgelehnt"),
        ("deferred", "Vertagt"),
        ("withdrawn", "Zurückgezogen"),
        ("noted", "Zur Kenntnis genommen"),
    ]

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)

    paper = models.ForeignKey(
        SessionPaper,
        on_delete=models.CASCADE,
        related_name="consultations",
        verbose_name="Vorlage",
    )
    organization = models.ForeignKey(
        SessionOrganization,
        on_delete=models.CASCADE,
        related_name="consultations",
        verbose_name="Gremium",
    )

    # Terminierung: Zielsitzung und (sobald angelegt) der zugehörige TOP
    meeting = models.ForeignKey(
        SessionMeeting,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="consultations",
        verbose_name="Sitzung",
        help_text="Zielsitzung dieser Beratungsstation (sobald terminiert)",
    )
    agenda_item = models.OneToOneField(
        SessionAgendaItem,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="consultation",
        verbose_name="Tagesordnungspunkt",
    )

    role = models.CharField(
        max_length=20,
        choices=ROLE_CHOICES,
        default="preliminary",
        verbose_name="Rolle",
    )
    authoritative = models.BooleanField(
        default=False,
        verbose_name="Entscheidende Beratung",
        help_text="OParl: authoritative — die Station, die abschließend entscheidet",
    )
    order = models.PositiveIntegerField(default=1, verbose_name="Reihenfolge")

    result = models.CharField(
        max_length=50,
        choices=RESULT_CHOICES,
        default="pending",
        verbose_name="Ergebnis",
    )

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    #: ``modified`` der OParl-Schnittstelle über Änderungen hinweg, die nicht öffentlich sind (Issue #1229): War die
    #: letzte Änderung eine erfasste, die die Öffentlichkeit nicht erfährt (``nonpublic_updated_at`` gleich
    #: ``updated_at``), gilt dieser Zeitpunkt, sonst ``updated_at`` (``hub.ris.mapping.session.public_modified``).
    public_modified_at = models.DateTimeField("Öffentlich geändert am", null=True, blank=True, editable=False)
    nonpublic_updated_at = models.DateTimeField(
        "Zuletzt nichtöffentlich geändert am", null=True, blank=True, editable=False
    )

    class Meta:
        db_table = "session_consultations"
        verbose_name = "Beratungsstation"
        verbose_name_plural = "Beratungsfolge"
        ordering = ["order", "created_at"]

    def __str__(self):
        return f"{self.paper.reference} – Station {self.order}: {self.organization.name} ({self.get_role_display()})"

    def save(self, *args: Any, **kwargs: Any) -> None:
        """Das Ergebnis einer Station mit gesperrtem TOP folgt nur dem TOP (Issue #318)."""
        from apps.session.services import protocol_lock

        protocol_lock.guard_consultation(self, kwargs.get("update_fields"))
        super().save(*args, **kwargs)

    @property
    def tenant(self):
        """Tenant der Station (für Audit-Attribution und Filterung)."""
        return self.paper.tenant

    @property
    def is_done(self) -> bool:
        """Station abgeschlossen (Ergebnis liegt vor)? „Vertagt“ schließt sie nicht ab (Issue #592)."""
        return self.result not in ("pending", "deferred")

    @property
    def is_deferred(self) -> bool:
        """Beratung vertagt: Die Station bleibt mit ihrem TOP stehen und ist nicht abgeschlossen."""
        return self.result == "deferred" and self.agenda_item_id is not None

    def hat_folgestation(self) -> bool:
        """Folgt eine weitere Station desselben Gremiums (erneute Beratung nach einer Vertagung, Issue #592)?"""
        return self.paper.consultations.filter(organization_id=self.organization_id, order__gt=self.order).exists()


# =============================================================================
# PROTOCOL MODELS
# =============================================================================


class SessionProtocol(EncryptionMixin, models.Model):
    """
    Meeting protocol.
    """

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)

    meeting = models.OneToOneField(
        SessionMeeting,
        on_delete=models.CASCADE,
        related_name="protocol",
        verbose_name="Sitzung",
    )

    # Content
    content = VerschluesseltesTextfeld(blank=True, verbose_name="Protokollinhalt")
    content_encrypted = EncryptedTextField(
        blank=True,
        null=True,
        verbose_name="Nicht-öffentlicher Protokollinhalt",
    )

    # Status
    status = models.CharField(
        max_length=50,
        choices=[
            ("draft", "Entwurf"),
            ("review", "Zur Prüfung"),
            ("approved", "Genehmigt"),
            ("published", "Veröffentlicht"),
        ],
        default="draft",
        verbose_name="Status",
    )

    # Workflow
    created_by = models.ForeignKey(
        SessionUser,
        on_delete=models.SET_NULL,
        null=True,
        related_name="created_protocols",
        verbose_name="Erstellt von",
    )
    review_requested_by = models.ForeignKey(
        SessionUser,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="submitted_protocols",
        verbose_name="Zur Prüfung gegeben von",
    )
    review_requested_at = models.DateTimeField(blank=True, null=True, verbose_name="Zur Prüfung gegeben am")
    approved_by = models.ForeignKey(
        SessionUser,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="approved_protocols",
        verbose_name="Genehmigt von",
    )
    approved_at = models.DateTimeField(blank=True, null=True, verbose_name="Genehmigt am")
    # Vier-Augen-Prinzip und Vertretung (Issue #222)
    content_edited_by = models.ForeignKey(
        SessionUser,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="+",
        verbose_name="Zuletzt inhaltlich bearbeitet von",
    )
    approved_on_behalf_of = models.ForeignKey(
        SessionUser,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="+",
        verbose_name="Genehmigt in Vertretung für",
    )
    published_at = models.DateTimeField(blank=True, null=True, verbose_name="Veröffentlicht am")
    # Genehmigungsweg dieser Niederschrift (Issue #525): beim Genehmigen bzw. beim Veröffentlichen ohne
    # Genehmigungsschritt festgehalten, übersteht Rücknahme und erneute Veröffentlichung (``published_at`` ändert
    # sich dabei, ``approved_at`` nicht). Leer: vor diesem Stand bzw. ohne den Workflow angelegt. DB-Default für den
    # Rückfall per Image.
    approval_mode = models.CharField(
        max_length=20,
        choices=SessionTenant.PROTOCOL_APPROVAL_CHOICES,
        blank=True,
        default="",
        db_default="",
        verbose_name="Genehmigungsweg",
    )

    # Genehmigungsvermerk (Issue #31): Genehmigung erfolgt üblicherweise in
    # der Folgesitzung des Gremiums
    approval_meeting = models.ForeignKey(
        SessionMeeting,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="approved_protocols",
        verbose_name="Genehmigt in Sitzung",
        help_text="Folgesitzung, in der die Niederschrift genehmigt wurde",
    )
    approval_note = VerschluesseltesTextfeld(
        max_length=500, blank=True, verbose_name="Genehmigungsvermerk", einzeilig=True
    )
    # TOP „Genehmigung der Niederschrift“ der Folgesitzung desselben Gremiums (Issue #318)
    approval_agenda_item = models.ForeignKey(
        "SessionAgendaItem",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="protocol_approvals",
        verbose_name="Genehmigt unter TOP",
    )

    # Öffentliche Fassung als Datei an der Sitzung (Issue #318): OParl resultsProtocol und
    # Bürgerportal. Entsteht beim Veröffentlichen, wird bei Berichtigung neu erzeugt und bei
    # Rücknahme gelöscht (Tombstone, sofortige Rücknahme aus dem Bürgerportal).
    public_file = models.OneToOneField(
        "SessionFile",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="public_protocol",
        verbose_name="Öffentliche Fassung (Datei)",
    )

    # Unterschriften-Block (Vorsitz + Protokollführung)
    chair_name = VerschluesseltesTextfeld(
        max_length=255, blank=True, verbose_name="Vorsitz (Unterschrift)", einzeilig=True
    )
    recorder_name = VerschluesseltesTextfeld(
        max_length=255, blank=True, verbose_name="Protokollführung (Unterschrift)", einzeilig=True
    )

    # Verlauf (eröffnet, geschlossen) und Behandlungszeiten der TOPs aus dem Sitzungscockpit (Issue #140)
    # ausweisen. Neue Niederschriften ja; bei der Einführung bereits genehmigte bzw. veröffentlichte nicht,
    # damit sich ihr Inhalt nicht nachträglich ändert (Migration 0050, DB-Default für ältere Stände).
    show_timings = models.BooleanField(default=True, db_default=False, verbose_name="Verlauf und TOP-Zeiten ausweisen")

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "session_protocols"
        verbose_name = "Protokoll"
        verbose_name_plural = "Protokolle"

    def __str__(self):
        return f"Protokoll: {self.meeting}"

    def save(self, *args: Any, **kwargs: Any) -> None:
        """Genehmigte Niederschrift: Inhalt gesperrt, kein Rückfall in Entwurf oder Prüfung (Issue #318)."""
        from apps.session.services import protocol_lock

        protocol_lock.guard_protocol(self, kwargs.get("update_fields"))
        super().save(*args, **kwargs)

    def delete(self, *args: Any, **kwargs: Any) -> Any:
        """Eine genehmigte Niederschrift lässt sich nicht löschen (Issue #318)."""
        from apps.session.services import protocol_lock

        protocol_lock.guard_protocol_delete(self)
        return super().delete(*args, **kwargs)

    def get_encryption_organization(self):
        """Return tenant for encryption."""
        return self.meeting.tenant

    @property
    def is_locked(self) -> bool:
        """Genehmigt oder veröffentlicht: Ergebnis, Stimmen und Texte sind schreibgeschützt (Issue #318)."""
        from apps.session.services import protocol_lock

        return self.status in protocol_lock.LOCKED_STATUSES


class SessionProtocolCorrection(EncryptionMixin, models.Model):
    """
    Berichtigung einer genehmigten Niederschrift (Issue #318).

    Nach der Genehmigung sind Ergebnis, Stimmen und Texte gesperrt; Korrekturen laufen nur über
    diesen dokumentierten Vorgang mit Grund und geänderten Werten. Ist das Vier-Augen-Prinzip
    für Niederschriften aktiv, wird eine Berichtigung erst wirksam, wenn eine zweite Person sie
    bestätigt; sonst sofort.

    Datenschutz: ``changes`` enthält nur unverschlüsselte Werte und dient der Anzeige, bei
    Berichtigungen des öffentlichen Teils auch in der öffentlichen Niederschrift. Die vollständigen
    alten und neuen Werte (auch nichtöffentliche) liegen verschlüsselt in ``payload_encrypted``.
    Der Grund einer Berichtigung des nichtöffentlichen Teils steht nur verschlüsselt in
    ``reason_encrypted``.
    """

    STATUS_PENDING = "pending"
    STATUS_APPLIED = "applied"
    STATUS_REJECTED = "rejected"
    STATUS_CHOICES = [
        (STATUS_PENDING, "Zur Bestätigung"),
        (STATUS_APPLIED, "Wirksam"),
        (STATUS_REJECTED, "Abgelehnt"),
    ]
    TARGET_ITEM = "item"
    TARGET_GENERAL = "general"
    TARGET_GENERAL_NP = "general_np"
    TARGET_CHOICES = [
        (TARGET_ITEM, "Tagesordnungspunkt"),
        (TARGET_GENERAL, "Allgemeiner Teil"),
        (TARGET_GENERAL_NP, "Allgemeiner Teil (nichtöffentlich)"),
    ]

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    protocol = models.ForeignKey(
        SessionProtocol,
        on_delete=models.CASCADE,
        related_name="corrections",
        verbose_name="Niederschrift",
    )
    target = models.CharField(max_length=20, choices=TARGET_CHOICES, verbose_name="Gegenstand")
    agenda_item = models.ForeignKey(
        "SessionAgendaItem",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="protocol_corrections",
        verbose_name="Tagesordnungspunkt",
    )
    is_public = models.BooleanField(
        default=False,
        verbose_name="Betrifft den öffentlichen Teil",
        help_text="Erscheint mit Datum und Grund in der öffentlichen Niederschrift",
    )
    reason = VerschluesseltesTextfeld(blank=True, verbose_name="Grund")
    reason_encrypted = EncryptedTextField(verbose_name="Grund (nichtöffentlich, verschlüsselt)")
    changes = VerschluesseltesJSONFeld(default=list, blank=True, verbose_name="Änderungen (Anzeige)")
    payload_encrypted = EncryptedTextField(verbose_name="Alte und neue Werte (verschlüsselt)")

    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default=STATUS_PENDING, verbose_name="Status")
    requested_by = models.ForeignKey(
        SessionUser,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="+",
        verbose_name="Berichtigt von",
    )
    requested_on_behalf_of = models.ForeignKey(
        SessionUser,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="+",
        verbose_name="Berichtigt in Vertretung für",
    )
    requested_at = models.DateTimeField(default=timezone.now, verbose_name="Berichtigt am")
    decided_by = models.ForeignKey(
        SessionUser,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="+",
        verbose_name="Bestätigt bzw. abgelehnt von",
    )
    decided_on_behalf_of = models.ForeignKey(
        SessionUser,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="+",
        verbose_name="Entschieden in Vertretung für",
    )
    decided_at = models.DateTimeField(blank=True, null=True, verbose_name="Entschieden am")
    decision_note = VerschluesseltesTextfeld(
        max_length=500, blank=True, verbose_name="Vermerk zur Entscheidung", einzeilig=True
    )
    applied_at = models.DateTimeField(blank=True, null=True, verbose_name="Wirksam seit")

    class Meta:
        db_table = "session_protocol_corrections"
        verbose_name = "Berichtigung der Niederschrift"
        verbose_name_plural = "Berichtigungen der Niederschrift"
        ordering = ["requested_at"]
        indexes = [models.Index(fields=["protocol", "status"], name="session_corr_protocol_status")]

    def __str__(self):
        subject = f"TOP {self.agenda_item.number}" if self.agenda_item_id and self.agenda_item else "Allgemeiner Teil"
        return f"Berichtigung vom {timezone.localtime(self.requested_at):%d.%m.%Y}, {subject}"

    def get_encryption_organization(self):
        """Mandanten-Schlüssel der Sitzung."""
        return self.protocol.meeting.tenant

    @property
    def tenant(self):
        """Mandant (Audit-Attribution)."""
        return self.protocol.meeting.tenant

    @property
    def subject_label(self) -> str:
        """Gegenstand für Anzeige und Niederschrift, z. B. „TOP 3“."""
        if self.target == self.TARGET_ITEM and self.agenda_item_id and self.agenda_item is not None:
            return f"TOP {self.agenda_item.number}"
        return self.get_target_display()


# =============================================================================
# ATTENDANCE & ALLOWANCE MODELS
# =============================================================================


class SessionAttendance(EncryptionMixin, models.Model):
    """
    Attendance record for a meeting.

    Rückmeldungen der Mandatstragenden (Issue #225) landen hier: Zusage
    (status="confirmed") oder Absage (status="declined", optional mit Grund und
    Vertretungswunsch) mit Zeitstempel und Herkunft (Link, Portal, Sitzungsdienst).
    Der Grund ist verschlüsselt und nur für den Sitzungsdienst sichtbar – weder
    OParl noch öffentliche Seiten geben ihn aus.
    """

    #: Weg zum Mandanten (apps/common/mandanten.py)
    mandanten_pfad = "meeting__tenant"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)

    meeting = models.ForeignKey(
        SessionMeeting,
        on_delete=models.CASCADE,
        related_name="attendances",
        verbose_name="Sitzung",
    )
    person = models.ForeignKey(
        SessionPerson,
        on_delete=models.CASCADE,
        related_name="attendances",
        verbose_name="Person",
    )

    # Attendance status
    status = models.CharField(
        max_length=50,
        choices=[
            ("invited", "Eingeladen"),
            ("confirmed", "Zugesagt"),
            ("declined", "Abgesagt"),
            ("present", "Anwesend"),
            ("absent", "Abwesend"),
            ("excused", "Entschuldigt"),
            ("left_early", "Vorzeitig gegangen"),
            ("joined_late", "Verspätet"),
        ],
        default="invited",
        verbose_name="Status",
    )

    # Teilnahmeart (Issue #139): im Sitzungsraum oder per Bild-Ton-Übertragung zugeschaltet (nur hybride
    # und digitale Sitzungen). Bei Zugeschalteten sind Ankunft und Abgang Zuschaltung und Trennung;
    # Unterbrechungen stehen als Störungsvermerke (SessionAttendanceDisruption) daneben.
    PARTICIPATION_IN_PERSON = "in_person"
    PARTICIPATION_REMOTE = "remote"
    PARTICIPATION_CHOICES = [
        (PARTICIPATION_IN_PERSON, "Vor Ort"),
        (PARTICIPATION_REMOTE, "Zugeschaltet"),
    ]
    participation_mode = models.CharField(
        max_length=10,
        choices=PARTICIPATION_CHOICES,
        default=PARTICIPATION_IN_PERSON,
        db_default=PARTICIPATION_IN_PERSON,
        verbose_name="Teilnahmeart",
    )

    # Timing
    arrival_time = models.TimeField(blank=True, null=True, verbose_name="Ankunft")
    departure_time = models.TimeField(blank=True, null=True, verbose_name="Abgang")
    # Unterbrechungen (Issue #140): gegangen und zurückgekommen, je Zeitraum {"left": "18:30", "returned": "18:50"}.
    # Das Sitzungscockpit schreibt sie beim Wechsel „zurück“; die Niederschrift weist sie aus
    # (participation_service.participation_note). NULL: Zeile aus einem älteren Stand, gleichbedeutend mit leer.
    interruptions = VerschluesseltesJSONFeld(
        default=list, blank=True, null=True, verbose_name="Unterbrechungen der Anwesenheit"
    )

    # Notes
    notes = VerschluesseltesTextfeld(blank=True, verbose_name="Notizen")
    excuse_reason = VerschluesseltesTextfeld(blank=True, verbose_name="Entschuldigungsgrund")

    # Role in this meeting
    role = models.CharField(
        max_length=50,
        choices=[
            ("member", "Mitglied"),
            ("chair", "Vorsitz"),
            ("deputy_chair", "Stellv. Vorsitz"),
            ("guest", "Gast"),
            ("expert", "Sachverständige/r"),
            ("recorder", "Protokollant/in"),
        ],
        default="member",
        verbose_name="Funktion",
    )

    # Voting rights (can be different from organization membership)
    has_voting_rights = models.BooleanField(default=True, verbose_name="Stimmberechtigt")

    # Rückmeldung der Person (Issue #225)
    responded_at = models.DateTimeField(blank=True, null=True, verbose_name="Rückmeldung am")
    response_source = models.CharField(
        max_length=10,
        choices=RESPONSE_SOURCE_CHOICES,
        blank=True,
        verbose_name="Rückmeldung über",
    )
    substitute_requested = models.BooleanField(default=False, verbose_name="Vertretung erbeten")
    response_reason_encrypted = EncryptedTextField(verbose_name="Grund der Absage (verschlüsselt)")
    substitutes_notified_at = models.DateTimeField(
        blank=True, null=True, verbose_name="Stellvertretung benachrichtigt am"
    )

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "session_attendances"
        verbose_name = "Anwesenheit"
        verbose_name_plural = "Anwesenheiten"
        unique_together = ["meeting", "person"]
        ordering = ["created_at"]  # Namen verschlüsselt (#1695)

    def __str__(self):
        return f"{self.person} - {self.meeting}: {self.status}"

    def save(self, *args: Any, **kwargs: Any) -> None:
        """Nach der Genehmigung der Niederschrift ist die Anwesenheit gesperrt (Teilnehmerverzeichnis)."""
        from apps.session.services import protocol_lock

        protocol_lock.guard_attendance(self, kwargs.get("update_fields"))
        super().save(*args, **kwargs)

    def delete(self, *args: Any, **kwargs: Any) -> Any:
        """Zeilen einer Sitzung mit genehmigter Niederschrift lassen sich nicht entfernen."""
        from apps.session.services import protocol_lock

        protocol_lock.guard_attendance_delete(self)
        return super().delete(*args, **kwargs)

    @property
    def is_remote(self) -> bool:
        """Per Bild-Ton-Übertragung zugeschaltet? (Issue #139)."""
        return self.participation_mode == self.PARTICIPATION_REMOTE

    def get_encryption_organization(self):
        """Mandanten-Schlüssel der Sitzung für den Absagegrund."""
        return self.meeting.tenant


class SessionAttendanceDisruption(Mandantenbezug, models.Model):
    """
    Störungsvermerk einer zugeschalteten Person (Issue #139).

    Zugeschaltete gelten nur als anwesend, solange sie sehen und hören und gesehen und gehört werden.
    Eine Störung (Beginn, Ende, Ursache) nimmt die Person für ihre Dauer aus der Beschlussfähigkeit und
    der Stimmabgabe; ohne Ende dauert sie an. Niederschrift und Anwesenheitsliste weisen sie mit Zeiten
    und Ursache aus – den freien Vermerk nur intern.
    """

    #: Weg zum Mandanten für die verschlüsselten Felder (apps/common/feldverschluesselung.py)
    mandanten_pfad = "attendance__meeting__tenant"

    CAUSE_CONNECTION = "connection"
    CAUSE_AUDIO = "audio"
    CAUSE_VIDEO = "video"
    CAUSE_OTHER = "other"
    CAUSE_CHOICES = [
        (CAUSE_CONNECTION, "Verbindung abgebrochen"),
        (CAUSE_AUDIO, "Ton gestört"),
        (CAUSE_VIDEO, "Bild gestört"),
        (CAUSE_OTHER, "Sonstige Ursache"),
    ]

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    attendance = models.ForeignKey(
        SessionAttendance,
        on_delete=models.CASCADE,
        related_name="disruptions",
        verbose_name="Anwesenheit",
    )
    started_at = models.TimeField(verbose_name="Beginn")
    ended_at = models.TimeField(blank=True, null=True, verbose_name="Ende", help_text="Leer: Die Störung dauert an")
    cause = models.CharField(max_length=20, choices=CAUSE_CHOICES, default=CAUSE_CONNECTION, verbose_name="Ursache")
    # Verantwortungsbereich (Issue #757, z. B. § 64 Abs. 5 NKomVG): Eine Störung, die die Kommune zu
    # verantworten hat, unterbricht die Sitzung; sonstige Störungen sind für die Sitzung unbeachtlich.
    RESPONSIBILITY_MUNICIPALITY = "municipality"
    RESPONSIBILITY_OTHER = "other"
    RESPONSIBILITY_CHOICES = [
        ("", "Nicht festgestellt"),
        (RESPONSIBILITY_MUNICIPALITY, "Im Verantwortungsbereich der Kommune"),
        (RESPONSIBILITY_OTHER, "Außerhalb des Verantwortungsbereichs der Kommune"),
    ]
    responsibility = models.CharField(
        max_length=20,
        choices=RESPONSIBILITY_CHOICES,
        blank=True,
        default="",
        db_default="",
        verbose_name="Verantwortungsbereich",
    )
    note = VerschluesseltesTextfeld(
        max_length=255, blank=True, verbose_name="Vermerk", help_text="Nur intern", einzeilig=True
    )

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "session_attendance_disruptions"
        verbose_name = "Störungsvermerk"
        verbose_name_plural = "Störungsvermerke"
        ordering = ["started_at", "created_at"]

    def __str__(self):
        return f"{self.attendance.person}: {self.get_cause_display()} ab {self.started_at:%H:%M}"

    def save(self, *args: Any, **kwargs: Any) -> None:
        """Störungsvermerke einer genehmigten Niederschrift sind gesperrt (Teilnehmerverzeichnis)."""
        from apps.session.services import protocol_lock

        protocol_lock.guard_disruption(self, kwargs.get("update_fields"))
        super().save(*args, **kwargs)

    def delete(self, *args: Any, **kwargs: Any) -> Any:
        from apps.session.services import protocol_lock

        protocol_lock.guard_disruption(self, deleting=True)
        return super().delete(*args, **kwargs)

    @property
    def meeting_id(self):
        """Sitzung der Störung (Audit, Sperre und öffentliche Fassung der Niederschrift)."""
        return self.attendance.meeting_id

    @property
    def ongoing(self) -> bool:
        return self.ended_at is None

    @property
    def duration_minutes(self) -> int | None:
        """Dauer in Minuten (über Mitternacht fortgesetzt); ``None``, solange die Störung andauert."""
        if self.ended_at is None:
            return None
        start = self.started_at.hour * 60 + self.started_at.minute
        end = self.ended_at.hour * 60 + self.ended_at.minute
        return (end - start) % (24 * 60)

    def covers(self, moment) -> bool:
        """
        Dauert die Störung zu diesem Zeitpunkt (Uhrzeit) an?

        Eine andauernde Störung (ohne Ende) gilt nur bis Mitternacht: Beginn 23:58 Uhr, Abstimmung um 00:05 Uhr ergibt
        „nicht gestört“ (Uhrzeiten ohne Datum; mit Ende, etwa 23:58–00:10 Uhr, stimmt es). Bekannt, nicht geändert
        (Issue #1045).
        """
        if self.ended_at is None:
            return moment >= self.started_at
        if self.ended_at >= self.started_at:
            return self.started_at <= moment < self.ended_at
        return moment >= self.started_at or moment < self.ended_at


class SessionAllowanceRate(models.Model):
    """
    Entschädigungssatz je Gremium und Funktion (Issue #38).

    Der Abrechnungslauf zieht für jede anrechenbare Anwesenheit den Satz
    der Funktion (Vorsitz, Mitglied, …) im Gremium heran; ohne
    Funktions-Satz gilt das Standard-Sitzungsgeld des Gremiums
    (``SessionOrganization.allowance_amount``).
    """

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)

    organization = models.ForeignKey(
        SessionOrganization,
        on_delete=models.CASCADE,
        related_name="allowance_rates",
        verbose_name="Gremium",
    )
    role = models.CharField(
        max_length=50,
        choices=[
            ("member", "Mitglied"),
            ("chair", "Vorsitz"),
            ("deputy_chair", "Stellv. Vorsitz"),
            ("expert", "Sachverständige/r"),
            ("recorder", "Protokollant/in"),
        ],
        default="member",
        verbose_name="Funktion",
    )
    amount = models.DecimalField(max_digits=8, decimal_places=2, verbose_name="Betrag")
    currency = models.CharField(max_length=3, default="EUR", verbose_name="Währung")

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "session_allowance_rates"
        verbose_name = "Entschädigungssatz"
        verbose_name_plural = "Entschädigungssätze"
        unique_together = ["organization", "role"]
        ordering = ["organization__created_at", "role"]  # Gremienname verschlüsselt (#1695)

    def __str__(self):
        return f"{self.organization.name} / {self.get_role_display()}: {self.amount} {self.currency}"


# =============================================================================
# ENTSCHÄDIGUNG 2.0 (Issue #152): Regeln, Profile, Fraktionssitzungen, Posten
# =============================================================================
# Konzept: docs/adr/20261209-session-entschaedigung-vorlagen-ablage.md, Teil A

#: Personengruppen der Entschädigung: Satzung und Landesrecht unterscheiden Sätze und Ansprüche nach ihnen
PERSONENGRUPPEN = [
    ("ratsmitglied", "Ratsmitglied"),
    ("sachkundig_buerger", "Sachkundige/r Bürger/in"),
    ("sachkundig_einwohner", "Sachkundige/r Einwohner/in"),
    ("bezirksvertretung", "Mitglied einer Bezirksvertretung bzw. eines Ortsrats"),
    ("hinzugewaehlt", "Hinzugewähltes Mitglied"),
    ("beirat", "Mitglied eines Beirats"),
    ("sonstige", "Sonstige"),
]

#: Arten der Posten einer Abrechnung; ``sitzungsgeld`` ist die einzige Art aus der Zeit vor Issue #152
POSTENARTEN = [
    ("sitzungsgeld", "Sitzungsgeld"),
    ("wegepauschale", "Wegepauschale"),
    ("fahrtkosten_km", "Fahrtkosten Kfz"),
    ("fahrtkosten_beleg", "Fahrtkosten Bus und Bahn"),
    ("verdienstausfall_regel", "Verdienstausfall (Regelsatz)"),
    ("verdienstausfall_nachweis", "Verdienstausfall (nachgewiesen)"),
    ("verdienstausfall_selbststaendig", "Verdienstausfall (Selbstständige)"),
    ("arbeitgeber_erstattung", "Erstattung an den Arbeitgeber"),
    ("haushaltsfuehrung", "Haushaltsführung"),
    ("betreuung", "Kinderbetreuung und Pflege"),
    ("auslage", "Auslage"),
]

#: Art der Posten aus der Anwesenheit vor Issue #152 (Bestand)
POSTENART_SITZUNGSGELD = "sitzungsgeld"

#: Nachweis, den eine Regel verlangt
NACHWEISARTEN = [
    ("keiner", "Kein Nachweis"),
    ("angabe", "Angabe der Person"),
    ("beleg", "Beleg"),
    ("bescheinigung", "Bescheinigung"),
    ("erklaerung", "Erklärung der Person"),
]

#: Steuerliche Einordnung eines Postens (für Jahresbescheinigung und Finanzverfahren)
STEUERARTEN = [
    ("aufwand", "Aufwandsentschädigung"),
    ("steuerfrei", "Steuerfreier Ersatz"),
    ("steuerpflichtig", "Steuerpflichtig"),
    ("arbeitgeber", "Sache des Arbeitgebers"),
]


class SessionEntschaedigungsregel(Mandantenbezug, models.Model):
    """
    Regel der Entschädigung nach Hauptsatzung und Landesrecht (Issue #152).

    Eine Regel legt für eine Postenart den Betrag oder Satz fest, optional nur für eine Personengruppe, einen Anlass
    (Gremien- oder Fraktionssitzung), eine Gremiumsart oder ein Gremium. Gelten mehrere Regeln, gilt die genaueste
    (``entschaedigung_service.regel_fuer``). Eine Änderung der Satzung ist eine neue Regel mit „gültig ab“; jede
    Sitzung wird nach der Regel abgerechnet, die an ihrem Tag galt. Regeln, nach denen schon abgerechnet wurde,
    lassen sich nicht löschen, nur beenden (``gueltig_bis``).
    """

    #: Weg zum Mandanten für die verschlüsselten Felder (apps/common/feldverschluesselung.py)
    mandanten_pfad = "tenant"

    ANLASS_GREMIUM = "gremium"
    ANLASS_FRAKTION = "fraktion"
    ANLASS_CHOICES = [
        ("", "Alle Anlässe"),
        (ANLASS_GREMIUM, "Gremiensitzung"),
        (ANLASS_FRAKTION, "Fraktionssitzung"),
    ]

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    tenant = models.ForeignKey(
        SessionTenant, on_delete=models.CASCADE, related_name="entschaedigungsregeln", verbose_name="Mandant"
    )
    art = models.CharField(max_length=40, choices=POSTENARTEN, verbose_name="Postenart")
    personengruppe = models.CharField(
        max_length=40,
        choices=[("", "Alle Personengruppen"), *PERSONENGRUPPEN],
        blank=True,
        default="",
        verbose_name="Personengruppe",
    )
    anlass = models.CharField(max_length=20, choices=ANLASS_CHOICES, blank=True, default="", verbose_name="Anlass")
    gremiumsart = models.CharField(
        max_length=100,
        choices=[("", "Alle Gremiumsarten"), *SessionOrganization._meta.get_field("organization_type").choices],
        blank=True,
        default="",
        verbose_name="Gremiumsart",
    )
    organization = models.ForeignKey(
        SessionOrganization,
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name="entschaedigungsregeln",
        verbose_name="Nur für das Gremium",
    )
    betrag = models.DecimalField(
        max_digits=8,
        decimal_places=2,
        verbose_name="Betrag oder Satz",
        help_text="Je Sitzung, je Kilometer oder je Stunde, je nach Postenart",
    )
    hoechstbetrag = models.DecimalField(
        max_digits=8, decimal_places=2, null=True, blank=True, verbose_name="Höchstbetrag je Posten"
    )
    hoechststunden_tag = models.DecimalField(
        max_digits=4, decimal_places=1, null=True, blank=True, verbose_name="Höchstens Stunden je Tag"
    )
    zuschlag_stunden = models.DecimalField(
        max_digits=4,
        decimal_places=1,
        default=Decimal("0.0"),
        verbose_name="Wegezeit in Stunden",
        help_text="Wird zur Dauer der Sitzung addiert",
    )
    zeitfenster_von = models.TimeField(null=True, blank=True, verbose_name="Anrechenbar ab")
    zeitfenster_bis = models.TimeField(null=True, blank=True, verbose_name="Anrechenbar bis")
    nur_werktags = models.BooleanField(default=False, verbose_name="Nur werktags")
    hoechstzahl_tag = models.PositiveSmallIntegerField(null=True, blank=True, verbose_name="Höchstens je Tag")
    hoechstzahl_jahr = models.PositiveSmallIntegerField(null=True, blank=True, verbose_name="Höchstens je Jahr")
    nachweis = models.CharField(max_length=20, choices=NACHWEISARTEN, default="keiner", verbose_name="Nachweis")
    steuer = models.CharField(max_length=20, choices=STEUERARTEN, default="aufwand", verbose_name="Steuer")
    gueltig_ab = models.DateField(verbose_name="Gültig ab")
    gueltig_bis = models.DateField(null=True, blank=True, verbose_name="Gültig bis")

    created_by = models.ForeignKey(
        SessionUser,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="+",
        verbose_name="Angelegt von",
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "session_entschaedigungsregeln"
        verbose_name = "Entschädigungsregel"
        verbose_name_plural = "Entschädigungsregeln"
        ordering = ["art", "-gueltig_ab", "created_at"]
        indexes = [models.Index(fields=["tenant", "art"], name="session_entsch_regel_art")]

    def __str__(self):
        return f"{self.get_art_display()}: {self.betrag} € ab {self.gueltig_ab:%d.%m.%Y}"


class SessionEntschaedigungsprofil(Mandantenbezug, models.Model):
    """
    Angaben einer Person für ihre Entschädigung (Issue #152), alle Inhalte mit ihrem Personenschlüssel verschlüsselt.

    Personengruppe (leer: aus den Mitgliedschaften), Kreditornummer im Finanzverfahren, Art des Verdienstausfalls mit
    Stundensatz und Gültigkeit des Nachweises, Haushaltsführung, Arbeitgeber als Zahlungsempfänger, Entfernung zum
    Sitzungsort und übliches Verkehrsmittel. Zahlen, Datum und Ja/Nein stehen als verschlüsselter Text und werden über
    die Eigenschaften gelesen und gesetzt. Löscht der Löschlauf den Personenschlüssel, ist keine Angabe mehr lesbar,
    auch nicht in Sicherungen.
    """

    #: Weg zum Mandanten (Protokoll); die Inhalte tragen den Personenschlüssel
    mandanten_pfad = "tenant"

    VERDIENSTAUSFALL_CHOICES = [
        ("", "Kein Verdienstausfall"),
        ("regel", "Regelsatz ohne Nachweis"),
        ("nachweis", "Nachgewiesener Verdienstausfall"),
        ("selbststaendig", "Selbstständig (Pauschale je Stunde)"),
        ("arbeitgeber", "Erstattung an den Arbeitgeber"),
    ]
    VERKEHRSMITTEL_CHOICES = [
        ("", "Keine Angabe"),
        ("kfz", "Kfz"),
        ("oepnv", "Bus und Bahn"),
        ("fahrrad", "Fahrrad oder zu Fuß"),
    ]

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    tenant = models.ForeignKey(
        SessionTenant, on_delete=models.CASCADE, related_name="entschaedigungsprofile", verbose_name="Mandant"
    )
    person = models.OneToOneField(
        SessionPerson, on_delete=models.CASCADE, related_name="entschaedigungsprofil", verbose_name="Person"
    )
    personengruppe = VerschluesseltesTextfeld(
        max_length=40,
        choices=[("", "Aus den Mitgliedschaften"), *PERSONENGRUPPEN],
        blank=True,
        default="",
        verbose_name="Personengruppe",
        einzeilig=True,
        person="person",
    )
    kreditornummer = VerschluesseltesTextfeld(
        max_length=40, blank=True, default="", verbose_name="Kreditornummer", einzeilig=True, person="person"
    )
    verdienstausfall = VerschluesseltesTextfeld(
        max_length=20,
        choices=VERDIENSTAUSFALL_CHOICES,
        blank=True,
        default="",
        verbose_name="Verdienstausfall",
        einzeilig=True,
        person="person",
    )
    stundensatz = VerschluesseltesTextfeld(
        max_length=20, blank=True, default="", verbose_name="Stundensatz", einzeilig=True, person="person"
    )
    #: Datum als ISO-Text (verschlüsselt); lesen und setzen über :attr:`nachweis_gueltig_bis`
    nachweis_bis = VerschluesseltesTextfeld(
        max_length=10, blank=True, default="", verbose_name="Nachweis gültig bis", einzeilig=True, person="person"
    )
    #: „1“ oder leer (verschlüsselt); lesen und setzen über :attr:`haushaltsfuehrung`
    haushalt = VerschluesseltesTextfeld(
        max_length=1, blank=True, default="", verbose_name="Führt einen Haushalt", einzeilig=True, person="person"
    )
    arbeitgeber_name = VerschluesseltesTextfeld(
        max_length=200, blank=True, default="", verbose_name="Arbeitgeber", einzeilig=True, person="person"
    )
    arbeitgeber_iban = VerschluesseltesTextfeld(
        max_length=40, blank=True, default="", verbose_name="IBAN des Arbeitgebers", einzeilig=True, person="person"
    )
    arbeitgeber_bic = VerschluesseltesTextfeld(
        max_length=20, blank=True, default="", verbose_name="BIC des Arbeitgebers", einzeilig=True, person="person"
    )
    entfernung_km = VerschluesseltesTextfeld(
        max_length=10,
        blank=True,
        default="",
        verbose_name="Entfernung zum Sitzungsort",
        einzeilig=True,
        person="person",
    )
    verkehrsmittel = VerschluesseltesTextfeld(
        max_length=20,
        choices=VERKEHRSMITTEL_CHOICES,
        blank=True,
        default="",
        verbose_name="Verkehrsmittel",
        einzeilig=True,
        person="person",
    )

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "session_entschaedigungsprofile"
        verbose_name = "Entschädigungsprofil"
        verbose_name_plural = "Entschädigungsprofile"

    def __str__(self):
        return f"Entschädigungsprofil {self.person_id}"

    @staticmethod
    def _zahl(text: str) -> Decimal | None:
        text = (text or "").strip().replace(",", ".")
        if not text:
            return None
        try:
            wert = Decimal(text)
        except InvalidOperation:
            return None
        return wert if wert.is_finite() and wert >= 0 else None

    @property
    def stundensatz_betrag(self) -> Decimal | None:
        """Stundensatz als Zahl (``None``: nicht angegeben oder unlesbar)."""
        return self._zahl(self.stundensatz)

    @property
    def entfernung(self) -> Decimal | None:
        """Entfernung zum Sitzungsort in Kilometern, einfache Strecke (``None``: nicht angegeben)."""
        return self._zahl(self.entfernung_km)

    @property
    def nachweis_gueltig_bis(self) -> date | None:
        """Bis wann der Nachweis im Profil gilt (``None``: keiner oder unlesbar)."""
        try:
            return date.fromisoformat(self.nachweis_bis) if self.nachweis_bis else None
        except ValueError:
            return None

    @nachweis_gueltig_bis.setter
    def nachweis_gueltig_bis(self, wert: date | None) -> None:
        self.nachweis_bis = wert.isoformat() if wert else ""

    @property
    def haushaltsfuehrung(self) -> bool:
        """Führt die Person einen Haushalt (Entschädigung für Haushaltsführung)?"""
        return self.haushalt == "1"

    @haushaltsfuehrung.setter
    def haushaltsfuehrung(self, wert: bool) -> None:
        self.haushalt = "1" if wert else ""


class SessionFraktionssitzung(Mandantenbezug, models.Model):
    """
    Gemeldete Sitzung einer Fraktion oder Gruppe (Issue #152).

    Sachkundige Bürger:innen und, je nach Satzung, Ratsmitglieder erhalten Sitzungsgeld auch für Fraktionssitzungen.
    Die Fraktion meldet Datum, Zeit, Art und Teilnehmende; der Sitzungsdienst erkennt die Meldung an oder lehnt sie
    ab. Erst anerkannte Sitzungen gehen in den Abrechnungslauf.
    """

    #: Weg zum Mandanten für die verschlüsselten Felder (apps/common/feldverschluesselung.py)
    mandanten_pfad = "tenant"

    ART_CHOICES = [
        ("gesamt", "Gesamtfraktion"),
        ("vorstand", "Fraktionsvorstand"),
        ("arbeitskreis", "Arbeitskreis"),
    ]
    STATUS_GEMELDET = "gemeldet"
    STATUS_ANERKANNT = "anerkannt"
    STATUS_ABGELEHNT = "abgelehnt"
    STATUS_CHOICES = [
        (STATUS_GEMELDET, "Gemeldet"),
        (STATUS_ANERKANNT, "Anerkannt"),
        (STATUS_ABGELEHNT, "Abgelehnt"),
    ]
    QUELLE_CHOICES = [
        ("erfassung", "Erfassung in Session"),
        ("work", "mandari Work"),
    ]

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    tenant = models.ForeignKey(
        SessionTenant, on_delete=models.CASCADE, related_name="fraktionssitzungen", verbose_name="Mandant"
    )
    fraktion = models.ForeignKey(
        SessionOrganization, on_delete=models.CASCADE, related_name="fraktionssitzungen", verbose_name="Fraktion"
    )
    datum = models.DateField(verbose_name="Datum")
    beginn = models.TimeField(verbose_name="Beginn")
    ende = models.TimeField(verbose_name="Ende")
    art = models.CharField(max_length=20, choices=ART_CHOICES, default="gesamt", verbose_name="Art")
    bezeichnung = VerschluesseltesTextfeld(
        max_length=200, blank=True, default="", verbose_name="Bezeichnung", einzeilig=True
    )
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default=STATUS_GEMELDET, verbose_name="Status")
    quelle = models.CharField(max_length=20, choices=QUELLE_CHOICES, default="erfassung", verbose_name="Quelle")
    anmerkung = VerschluesseltesTextfeld(blank=True, default="", verbose_name="Anmerkung")
    gemeldet_von = models.ForeignKey(
        SessionUser, on_delete=models.SET_NULL, null=True, blank=True, related_name="+", verbose_name="Gemeldet von"
    )
    entschieden_von = models.ForeignKey(
        SessionUser, on_delete=models.SET_NULL, null=True, blank=True, related_name="+", verbose_name="Entschieden von"
    )
    entschieden_am = models.DateTimeField(null=True, blank=True, verbose_name="Entschieden am")

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "session_fraktionssitzungen"
        verbose_name = "Fraktionssitzung"
        verbose_name_plural = "Fraktionssitzungen"
        ordering = ["-datum", "-beginn"]
        indexes = [models.Index(fields=["tenant", "datum"], name="session_fraktsitz_datum")]

    def __str__(self):
        return f"{self.get_art_display()} am {self.datum:%d.%m.%Y}"


class SessionFraktionssitzungTeilnahme(models.Model):
    """Teilnahme einer Person an einer gemeldeten Fraktionssitzung, optional mit Ankunft und Abgang."""

    #: Weg zum Mandanten (apps/common/mandanten.py)
    mandanten_pfad = "sitzung__tenant"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    sitzung = models.ForeignKey(
        SessionFraktionssitzung, on_delete=models.CASCADE, related_name="teilnahmen", verbose_name="Fraktionssitzung"
    )
    person = models.ForeignKey(
        SessionPerson, on_delete=models.CASCADE, related_name="fraktionssitzung_teilnahmen", verbose_name="Person"
    )
    ankunft = models.TimeField(null=True, blank=True, verbose_name="Ankunft")
    abgang = models.TimeField(null=True, blank=True, verbose_name="Abgang")

    class Meta:
        db_table = "session_fraktionssitzung_teilnahmen"
        verbose_name = "Teilnahme an einer Fraktionssitzung"
        verbose_name_plural = "Teilnahmen an Fraktionssitzungen"
        constraints = [models.UniqueConstraint(fields=["sitzung", "person"], name="uniq_session_fraktsitz_person")]

    def __str__(self):
        return f"{self.person_id} in {self.sitzung_id}"


#: Feste Codes, mit denen das Finanzverfahren einen Zahlungsauftrag ablehnt oder zurückgibt (Sätze für die Oberfläche:
#: ``services.zahlungsauftrag_service.GRUENDE``); ein unbekannter Code zeigt den allgemeinen Grund
#: Codes der Ablehnung eines Zahlungsauftrags (``session.payment_order.reject``, Enum im Vertrag); nur endgültige Gründe,
#: ein unklarer Ausgang (Antwort nicht lesbar, nicht erreichbar) gibt die Posten nicht frei
ABLEHNUNGSCODES: list[tuple[str, str]] = [
    ("kreditor_unbekannt", "Kreditor unbekannt"),
    ("kreditor_gesperrt", "Kreditor gesperrt"),
    ("kontierung_fehlt", "Sachkonto fehlt"),
    ("sap_abgelehnt", "Beleg abgelehnt"),
    ("ausgeschaltet", "Anbindung ausgeschaltet"),
    ("anmeldung", "Anmeldung abgelehnt"),
    ("abgelehnt", "Anfrage abgelehnt"),
    ("nur_https", "Nur über https"),
]
#: Codes eines Rückläufers (``session.payment_order.report_return``), nach den Rückgabegründen im SEPA-Verfahren
RUECKLAEUFERCODES: list[tuple[str, str]] = [
    ("konto_aufgeloest", "Konto aufgelöst"),
    ("konto_ungueltig", "Konto ungültig"),
    ("konto_gesperrt", "Konto gesperrt"),
    ("empfaenger_verstorben", "Empfänger verstorben"),
    ("sonstiger_grund", "Sonstiger Grund"),
]
FEHLERCODES: list[tuple[str, str]] = [*ABLEHNUNGSCODES, *RUECKLAEUFERCODES]


class SessionZahlungsauftrag(Mandantenbezug, models.Model):
    """
    Zahlungsauftrag an das angebundene Finanzverfahren (Issue #593, ADR 20261209, Teil A5).

    Bündelt die genehmigten Posten einer Person aus einer Übergabe zu einem Kreditorenbeleg. Die Referenz kommt aus
    demselben Zähler wie die SEPA-Exporte (``SG-2026-0004``) und steht im Referenzfeld des Belegs (SAP höchstens 16
    Zeichen); an ihr erkennt der Adapter eine schon gebuchte Übergabe. Den Stand meldet der Adapter über Befehle
    zurück: übergeben (mit Belegnummer), ausgezahlt (Ausgleich im Finanzverfahren), abgelehnt (die Posten sind dann
    wieder offen) oder Rückläufer. Keine Namen, keine Bankdaten: Die Kreditornummer liest der Adapter beim Übergeben
    aus dem Profil der Person.
    """

    mandanten_pfad = "tenant"

    ANGEORDNET = "angeordnet"
    UEBERGEBEN = "uebergeben"
    AUSGEZAHLT = "ausgezahlt"
    ABGELEHNT = "abgelehnt"
    ZURUECK = "zurueck"
    STATUS_CHOICES = [
        (ANGEORDNET, "Wird übergeben"),
        (UEBERGEBEN, "Übergeben"),
        (AUSGEZAHLT, "Ausgezahlt"),
        (ABGELEHNT, "Abgelehnt"),
        (ZURUECK, "Rückläufer"),
    ]

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    tenant = models.ForeignKey(
        SessionTenant, on_delete=models.CASCADE, related_name="zahlungsauftraege", verbose_name="Mandant"
    )
    person = models.ForeignKey(
        SessionPerson, on_delete=models.CASCADE, related_name="zahlungsauftraege", verbose_name="Person"
    )
    #: Referenz im Beleg ``SG-<Jahr>-<Nummer>`` (``referenz``), als Zahlen gespeichert: eindeutig je Mandant und
    #: kein Inhalt im Klartext
    jahr = models.PositiveSmallIntegerField(verbose_name="Jahr der Referenz")
    nummer = models.PositiveIntegerField(verbose_name="Nummer der Referenz")
    betrag = models.DecimalField(max_digits=10, decimal_places=2, verbose_name="Betrag")
    anzahl = models.PositiveIntegerField(default=0, verbose_name="Posten")
    zeitraum_von = models.DateField(verbose_name="Zeitraum von")
    zeitraum_bis = models.DateField(verbose_name="Zeitraum bis")
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default=ANGEORDNET, verbose_name="Stand")
    belegnummer = VerschluesseltesTextfeld(
        max_length=40,
        blank=True,
        default="",
        verbose_name="Belegnummer",
        help_text="Buchungskreis/Jahr/Beleg",
        einzeilig=True,
    )
    fehlercode = models.CharField(max_length=40, choices=FEHLERCODES, blank=True, default="", verbose_name="Fehlercode")
    angeordnet_von = models.ForeignKey(
        SessionUser,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="zahlungsauftraege",
        verbose_name="Übergeben von",
    )
    angeordnet_am = models.DateTimeField(default=timezone.now, verbose_name="Übergeben am")
    uebergeben_am = models.DateTimeField(null=True, blank=True, verbose_name="Gebucht am")
    ausgezahlt_am = models.DateField(null=True, blank=True, verbose_name="Ausgezahlt am")
    geaendert_am = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "session_zahlungsauftraege"
        verbose_name = "Zahlungsauftrag"
        verbose_name_plural = "Zahlungsaufträge"
        ordering = ["-angeordnet_am"]
        constraints = [
            models.UniqueConstraint(fields=["tenant", "jahr", "nummer"], name="uniq_session_zahlungsauftrag_referenz")
        ]
        indexes = [models.Index(fields=["tenant", "status"], name="session_zahlungsauftrag_stand")]

    def __str__(self) -> str:
        return f"{self.referenz} ({self.get_status_display()})"

    @property
    def referenz(self) -> str:
        """Referenz im Beleg, z. B. ``SG-2026-0004`` (höchstens 16 Zeichen wie das Referenzfeld in SAP)."""
        return f"SG-{self.jahr}-{self.nummer:04d}" if self.jahr else ""

    @staticmethod
    def referenz_teile(referenz: str) -> dict[str, int]:
        """``SG-2026-0004`` → ``{"jahr": 2026, "nummer": 4}`` (für ``objects.create``)."""
        treffer = re.fullmatch(r"SG-(\d{4})-(\d{1,8})", referenz)
        if treffer is None:
            raise ValueError("Die Referenz eines Zahlungsauftrags hat die Form SG-<Jahr>-<Nummer>.")
        return {"jahr": int(treffer[1]), "nummer": int(treffer[2])}


class SessionUeberweisung(models.Model):
    """
    Überweisung einer SEPA-Datei (Issue #593): eine je Empfänger eines Exports, für Sitzungsgeld und Monatspauschalen.

    Der Export (``allowance_service.export_sepa``) legt sie an; ihre Nummer steht als Ende-zu-Ende-Kennung in der Datei
    (:attr:`kennung`, z. B. ``SG-2026-0004-0001``). Daran erkennt der Kontoauszug (camt.053) die Zahlung wieder:
    ausgeführt heißt „ausgezahlt“, zurückgekommen „Rückläufer“. Die Posten hängen über Referenz, Person und
    Zahlungsempfänger daran. Keine Namen, keine Bankdaten.
    """

    UEBERGEBEN = "uebergeben"
    AUSGEZAHLT = "ausgezahlt"
    ZURUECK = "zurueck"
    STATUS_CHOICES = [(UEBERGEBEN, "Übergeben"), (AUSGEZAHLT, "Ausgezahlt"), (ZURUECK, "Rückläufer")]
    #: Art der Posten, wie ``allowance_service.KIND_SESSION`` und ``KIND_MONTHLY``
    ART_CHOICES = [("sitzungsgeld", "Sitzungsgeld"), ("pauschale", "Monatspauschale")]

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    tenant = models.ForeignKey(
        SessionTenant, on_delete=models.CASCADE, related_name="ueberweisungen", verbose_name="Mandant"
    )
    person = models.ForeignKey(
        SessionPerson, on_delete=models.CASCADE, related_name="ueberweisungen", verbose_name="Person"
    )
    #: Referenz des Exports ``SG-<Jahr>-<Nummer>`` in Zahlen, wie beim Zahlungsauftrag
    jahr = models.PositiveSmallIntegerField(verbose_name="Jahr der Referenz")
    nummer = models.PositiveIntegerField(verbose_name="Nummer der Referenz")
    position = models.PositiveIntegerField(verbose_name="Nummer in der Datei")
    art = models.CharField(max_length=20, choices=ART_CHOICES, verbose_name="Art")
    zahlungsempfaenger = models.CharField(
        max_length=20,
        choices=[("person", "Person"), ("arbeitgeber", "Arbeitgeber")],
        default="person",
        verbose_name="Zahlungsempfänger",
    )
    betrag = models.DecimalField(max_digits=10, decimal_places=2, verbose_name="Betrag")
    anzahl = models.PositiveIntegerField(default=0, verbose_name="Posten")
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default=UEBERGEBEN, verbose_name="Stand")
    fehlercode = models.CharField(
        max_length=40, choices=RUECKLAEUFERCODES, blank=True, default="", verbose_name="Grund des Rückläufers"
    )
    erstellt_am = models.DateTimeField(default=timezone.now, verbose_name="Datei erstellt am")
    ausgezahlt_am = models.DateField(null=True, blank=True, verbose_name="Ausgezahlt am")
    zurueck_am = models.DateField(null=True, blank=True, verbose_name="Zurückgekommen am")
    geaendert_am = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "session_ueberweisungen"
        verbose_name = "Überweisung"
        verbose_name_plural = "Überweisungen"
        ordering = ["-jahr", "-nummer", "position"]
        constraints = [
            models.UniqueConstraint(
                fields=["tenant", "jahr", "nummer", "position"], name="uniq_session_ueberweisung_position"
            )
        ]
        indexes = [models.Index(fields=["tenant", "status"], name="session_ueberweisung_stand")]

    def __str__(self) -> str:
        return f"{self.kennung} ({self.get_status_display()})"

    @property
    def referenz(self) -> str:
        """Referenz des Exports, z. B. ``SG-2026-0004``."""
        return f"SG-{self.jahr}-{self.nummer:04d}" if self.jahr else ""

    @property
    def kennung(self) -> str:
        """Ende-zu-Ende-Kennung in der SEPA-Datei und im Kontoauszug, z. B. ``SG-2026-0004-0001``."""
        return f"{self.referenz}-{self.position:04d}" if self.jahr else ""


#: Stände eines Entschädigungspostens; „übergeben“ und „Rückläufer“ seit dem Finanzverfahren (Issue #593)
POSTEN_STATUS = [
    ("pending", "Ausstehend"),
    ("approved", "Genehmigt"),
    ("transferred", "Übergeben"),
    ("paid", "Ausgezahlt"),
    ("returned", "Rückläufer"),
    ("cancelled", "Storniert"),
]


class SessionAllowance(Mandantenbezug, models.Model):
    """
    Posten einer Entschädigungsabrechnung (Issue #38, erweitert in Issue #152).

    Bis Issue #152 war jeder Posten Sitzungsgeld für genau eine Anwesenheit. Seitdem hat ein Posten eine Art
    (``kind``) und hängt an einer Anwesenheit (Gremiensitzung), einer Teilnahme an einer Fraktionssitzung oder, bei
    Auslagen ohne Sitzung, nur an einem Tag (``datum``). Je Anwesenheit bzw. Teilnahme gibt es jede Art höchstens
    einmal. Mandant und Person stehen am Posten selbst.
    """

    #: Weg zum Mandanten für die verschlüsselten Felder (apps/common/feldverschluesselung.py)
    mandanten_pfad = "tenant"

    ZAHLUNGSEMPFAENGER_CHOICES = [("person", "Person"), ("arbeitgeber", "Arbeitgeber")]
    NACHWEIS_CHOICES = [("", "Nicht nötig"), ("fehlt", "Fehlt"), ("liegt_vor", "Liegt vor")]

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)

    tenant = models.ForeignKey(
        SessionTenant, on_delete=models.CASCADE, related_name="allowances", verbose_name="Mandant"
    )
    person = models.ForeignKey(
        SessionPerson, on_delete=models.CASCADE, related_name="allowances", verbose_name="Person"
    )
    kind = models.CharField(
        max_length=40,
        choices=POSTENARTEN,
        default=POSTENART_SITZUNGSGELD,
        db_default=POSTENART_SITZUNGSGELD,
        verbose_name="Art",
    )

    attendance = models.ForeignKey(
        SessionAttendance,
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name="allowances",
        verbose_name="Anwesenheit",
    )
    fraktionsteilnahme = models.ForeignKey(
        SessionFraktionssitzungTeilnahme,
        on_delete=models.RESTRICT,
        null=True,
        blank=True,
        related_name="allowances",
        verbose_name="Teilnahme an einer Fraktionssitzung",
    )
    datum = models.DateField(
        null=True, blank=True, verbose_name="Tag", help_text="Nur bei Posten ohne Sitzung (etwa Auslagen)"
    )
    regel = models.ForeignKey(
        SessionEntschaedigungsregel,
        on_delete=models.RESTRICT,
        null=True,
        blank=True,
        related_name="posten",
        verbose_name="Regel",
    )
    menge = models.DecimalField(
        max_digits=8, decimal_places=2, null=True, blank=True, verbose_name="Menge", help_text="Kilometer oder Stunden"
    )
    einzelsatz = models.DecimalField(max_digits=8, decimal_places=2, null=True, blank=True, verbose_name="Satz")
    steuer = models.CharField(
        max_length=20, choices=STEUERARTEN, blank=True, default="", db_default="", verbose_name="Steuer"
    )
    zahlungsempfaenger = models.CharField(
        max_length=20,
        choices=ZAHLUNGSEMPFAENGER_CHOICES,
        default="person",
        db_default="person",
        verbose_name="Zahlungsempfänger",
    )
    nachweis = models.CharField(
        max_length=20, choices=NACHWEIS_CHOICES, blank=True, default="", db_default="", verbose_name="Nachweis"
    )
    beschreibung = VerschluesseltesTextfeld(
        blank=True, default="", db_default="", verbose_name="Beschreibung", einzeilig=True
    )

    # Amount
    amount = models.DecimalField(max_digits=8, decimal_places=2, verbose_name="Betrag")
    currency = models.CharField(max_length=3, default="EUR", verbose_name="Währung")

    # Status
    status = models.CharField(max_length=50, choices=POSTEN_STATUS, default="pending", verbose_name="Status")

    # Vier-Augen-Prinzip (Issue #38): Wer den Abrechnungslauf erzeugt hat,
    # darf die entstandenen Positionen nicht selbst genehmigen
    created_by = models.ForeignKey(
        SessionUser,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="created_allowances",
        verbose_name="Erzeugt von",
    )

    # Payment tracking
    approved_by = models.ForeignKey(
        SessionUser,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="approved_allowances",
        verbose_name="Genehmigt von",
    )
    approved_at = models.DateTimeField(blank=True, null=True, verbose_name="Genehmigt am")
    paid_at = models.DateTimeField(blank=True, null=True, verbose_name="Ausgezahlt am")

    # Export reference (for accounting systems)
    export_reference = models.CharField(max_length=100, blank=True, verbose_name="Export-Referenz")
    export_date = models.DateTimeField(blank=True, null=True, verbose_name="Export-Datum")
    #: Zahlungsauftrag an das Finanzverfahren (Issue #593); leer bei SEPA-Datei und CSV
    zahlungsauftrag = models.ForeignKey(
        SessionZahlungsauftrag,
        on_delete=models.RESTRICT,
        null=True,
        blank=True,
        related_name="posten",
        verbose_name="Zahlungsauftrag",
    )

    notes = VerschluesseltesTextfeld(blank=True, verbose_name="Notizen")

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "session_allowances"
        verbose_name = "Entschädigungsposten"
        verbose_name_plural = "Entschädigungsposten"
        ordering = ["-created_at"]
        constraints = [
            models.UniqueConstraint(
                fields=["attendance", "kind"],
                condition=models.Q(attendance__isnull=False),
                name="uniq_session_allowance_attendance_kind",
            ),
            models.UniqueConstraint(
                fields=["fraktionsteilnahme", "kind"],
                condition=models.Q(fraktionsteilnahme__isnull=False),
                name="uniq_session_allowance_fraktion_kind",
            ),
        ]
        indexes = [models.Index(fields=["tenant", "status"], name="session_allowance_status")]

    def __str__(self):
        return f"{self.person}: {self.get_kind_display()} {self.amount} {self.currency}"

    def save(self, *args: Any, **kwargs: Any) -> None:
        """Mandant und Person aus Anwesenheit bzw. Teilnahme übernehmen, wenn sie fehlen (wie vor Issue #152)."""
        if self.tenant_id is None or self.person_id is None:
            if self.attendance_id is not None:
                self.tenant_id = self.tenant_id or self.attendance.meeting.tenant_id
                self.person_id = self.person_id or self.attendance.person_id
            elif self.fraktionsteilnahme_id is not None:
                self.tenant_id = self.tenant_id or self.fraktionsteilnahme.sitzung.tenant_id
                self.person_id = self.person_id or self.fraktionsteilnahme.person_id
        super().save(*args, **kwargs)

    @property
    def gremium(self) -> Any:
        """Gremium der Sitzung bzw. Fraktion der Fraktionssitzung; ``None`` bei Posten ohne Sitzung."""
        if self.attendance_id is not None:
            return self.attendance.meeting.organization
        if self.fraktionsteilnahme_id is not None:
            return self.fraktionsteilnahme.sitzung.fraktion
        return None

    @property
    def anlass_datum(self) -> Any:
        """Tag des Anlasses: Sitzung, Fraktionssitzung oder der Tag am Posten."""
        if self.attendance_id is not None:
            return timezone.localtime(self.attendance.meeting.start).date()
        if self.fraktionsteilnahme_id is not None:
            return self.fraktionsteilnahme.sitzung.datum
        return self.datum

    @property
    def funktion_text(self) -> str:
        """Funktion in der Sitzung (nur bei Gremiensitzungen)."""
        return str(self.attendance.get_role_display()) if self.attendance_id is not None else ""

    @property
    def anlass_text(self) -> str:
        """Anlass ohne Gremiensitzung: Art der Fraktionssitzung bzw. Beschreibung oder Art des Postens."""
        if self.fraktionsteilnahme_id is not None:
            sitzung = self.fraktionsteilnahme.sitzung
            art = str(sitzung.get_art_display())
            return f"{art}: {sitzung.bezeichnung}" if sitzung.bezeichnung else art
        return self.beschreibung or str(self.get_kind_display())

    @property
    def anlass_bezeichnung(self) -> str:
        """
        Anlass für Listen und Mitteilungen: Name der Sitzung aus der Annotation ``meeting_label`` der Abrechnung
        (``allowance_service.meeting_label_expression``, achtet auf das Sichtrecht für nichtöffentliche Sitzungen),
        ohne Annotation nur „Sitzung“ (über das Sichtrecht entscheidet allein die Abfrage); sonst :attr:`anlass_text`.
        """
        if self.attendance_id is None:
            return self.anlass_text
        label = getattr(self, "meeting_label", None)
        return str(label) if label is not None else "Sitzung"


#: Was Mandatstragende zu ihrer Entschädigung einreichen können (Issue #152). Beim Verdienstausfall bestimmt erst die
#: Verwaltung die Postenart (Regelsatz, nachgewiesen, selbstständig, Arbeitgeber)
ANGABEARTEN = [
    ("fahrtkosten_km", "Fahrt mit dem Auto"),
    ("fahrtkosten_beleg", "Fahrt mit Bus und Bahn"),
    ("verdienstausfall", "Verdienstausfall"),
    ("haushaltsfuehrung", "Haushaltsführung"),
    ("betreuung", "Kinderbetreuung und Pflege"),
    ("auslage", "Auslage"),
]


class SessionEntschaedigungsangabe(Mandantenbezug, models.Model):
    """
    Kilometer, Stunden oder ein Beleg, den eine mandatstragende Person selbst einreicht (Issue #152).

    Die Verwaltung übernimmt die Angabe, dann entsteht daraus ein Posten (``SessionAllowance``), oder lehnt sie mit
    Begründung ab. ``datum`` steht immer, auch bei einer Sitzung: Entfällt deren Anwesenheit, bleibt die Angabe
    verständlich. Texte und Dateiname tragen den Personenschlüssel, der Beleg einen eigenen Datenschlüssel. Regeln:
    ``services/entschaedigungsangaben.py``.
    """

    #: Weg zum Mandanten für den verschlüsselten Beleg (apps/common/dateiverschluesselung.py)
    mandanten_pfad = "tenant"

    EINGEREICHT = "eingereicht"
    UEBERNOMMEN = "uebernommen"
    ABGELEHNT = "abgelehnt"
    STATUS_CHOICES = [(EINGEREICHT, "Eingereicht"), (UEBERNOMMEN, "Übernommen"), (ABGELEHNT, "Abgelehnt")]

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    tenant = models.ForeignKey(
        SessionTenant, on_delete=models.CASCADE, related_name="entschaedigungsangaben", verbose_name="Mandant"
    )
    person = models.ForeignKey(
        SessionPerson, on_delete=models.CASCADE, related_name="entschaedigungsangaben", verbose_name="Person"
    )
    art = models.CharField(max_length=40, choices=ANGABEARTEN, verbose_name="Art")
    attendance = models.ForeignKey(
        SessionAttendance,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="entschaedigungsangaben",
        verbose_name="Anwesenheit",
    )
    fraktionsteilnahme = models.ForeignKey(
        SessionFraktionssitzungTeilnahme,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="entschaedigungsangaben",
        verbose_name="Teilnahme an einer Fraktionssitzung",
    )
    datum = models.DateField(verbose_name="Tag")
    menge = models.DecimalField(
        max_digits=8, decimal_places=2, null=True, blank=True, verbose_name="Menge", help_text="Kilometer oder Stunden"
    )
    betrag = models.DecimalField(max_digits=8, decimal_places=2, null=True, blank=True, verbose_name="Betrag")
    beschreibung = VerschluesseltesTextfeld(
        max_length=200, blank=True, default="", verbose_name="Beschreibung", einzeilig=True, person="person"
    )
    beleg = VerschluesseltesDateifeld(
        upload_to=Zufallsname("session/files/entschaedigung/%Y/%m/"), blank=True, verbose_name="Beleg"
    )
    beleg_schluessel = models.BinaryField(null=True, blank=True, editable=False, verbose_name="Datenschlüssel (Beleg)")
    beleg_name = VerschluesseltesTextfeld(
        max_length=255, blank=True, default="", verbose_name="Dateiname", einzeilig=True, person="person"
    )

    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default=EINGEREICHT, verbose_name="Status")
    #: Begründung der Ablehnung oder einer Abweichung; die Person liest sie
    begruendung = VerschluesseltesTextfeld(
        max_length=500, blank=True, default="", verbose_name="Begründung", einzeilig=True, person="person"
    )
    posten = models.ForeignKey(
        SessionAllowance,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="angaben",
        verbose_name="Posten",
    )
    entschieden_von = models.ForeignKey(
        SessionUser, on_delete=models.SET_NULL, null=True, blank=True, related_name="+", verbose_name="Entschieden von"
    )
    entschieden_am = models.DateTimeField(null=True, blank=True, verbose_name="Entschieden am")

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "session_entschaedigungsangaben"
        verbose_name = "Angabe zur Entschädigung"
        verbose_name_plural = "Angaben zur Entschädigung"
        ordering = ["-created_at"]
        constraints = [
            # Zu einem Anlass liegt je Art höchstens eine offene Angabe vor
            models.UniqueConstraint(
                fields=["attendance", "art"],
                condition=models.Q(attendance__isnull=False, status="eingereicht"),
                name="uniq_session_angabe_anwesenheit",
            ),
            models.UniqueConstraint(
                fields=["fraktionsteilnahme", "art"],
                condition=models.Q(fraktionsteilnahme__isnull=False, status="eingereicht"),
                name="uniq_session_angabe_fraktion",
            ),
        ]
        indexes = [models.Index(fields=["tenant", "status"], name="session_angabe_status")]

    def __str__(self):
        return f"{self.get_art_display()} {self.datum}"

    @property
    def offen(self) -> bool:
        return self.status == self.EINGEREICHT

    @property
    def anlass_text(self) -> str:
        """Sitzung, Fraktionssitzung oder, ohne beides, die Beschreibung. Nur für die Person selbst und die Abrechnung."""
        if self.attendance is not None:
            meeting = self.attendance.meeting
            name, gremium = str(meeting.name), str(meeting.organization.name)
            return name if gremium in name else f"{gremium}: {name}"
        if self.fraktionsteilnahme is not None:
            return f"Fraktionssitzung {self.fraktionsteilnahme.sitzung.fraktion.name}"
        return str(self.beschreibung) or "Sitzung nicht mehr erfasst"


# =============================================================================
# FILE MODELS
# =============================================================================


#: Ablage (Issue #154): Art eines Dokuments in der E-Akte; leer heißt „aus dem Bezug“ (``ablage.dokumentart``)
DOKUMENTARTEN: list[tuple[str, str]] = [
    ("vorlage", "Vorlage"),
    ("anlage", "Anlage"),
    ("einladung", "Einladung"),
    ("sitzungsmappe", "Sitzungsmappe"),
    ("niederschrift", "Niederschrift"),
    ("beschlussauszug", "Beschlussauszug"),
    ("satzung", "Satzung"),
    ("geschaeftsordnung", "Geschäftsordnung"),
    ("schriftverkehr", "Schriftverkehr"),
    ("sonstiges", "Sonstiges"),
]
ENTWURF = "entwurf"
ENDGUELTIG = "endgueltig"
ABLAGE_STATUS: list[tuple[str, str]] = [(ENTWURF, "Entwurf"), (ENDGUELTIG, "Endgültig")]
#: Führung im Phasenmodell (Issue #154): mandari bis zum Abschluss, dann die Übergabe, danach das Original im DMS
FUEHRT_MANDARI = "mandari"
IN_UEBERGABE = "uebergabe"
FUEHRT_DMS = "dms"
FUEHRUNG: list[tuple[str, str]] = [
    (FUEHRT_MANDARI, "mandari führt"),
    (IN_UEBERGABE, "Übergabe an das DMS"),
    (FUEHRT_DMS, "Original im DMS"),
]
AUS_MANDARI = "mandari"
AUS_DMS = "dms"
HERKUNFT: list[tuple[str, str]] = [(AUS_MANDARI, "mandari"), (AUS_DMS, "Aus dem DMS übernommen")]


class SessionFile(Mandantenbezug, models.Model):
    """
    File/document attachment.

    Files can be attached to papers, agenda items, or meetings.
    """

    #: Weg zum Mandanten für die verschlüsselten Felder (apps/common/feldverschluesselung.py)
    mandanten_pfad = "tenant"

    # Sichtbarkeit nach der Anlagenregel (file_service.file_visible): SessionFile.objects.visible_to(permissions)
    objects = FileQuerySet.as_manager()

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    tenant = models.ForeignKey(
        SessionTenant,
        on_delete=models.CASCADE,
        related_name="files",
        verbose_name="Mandant",
    )

    # File info
    name = VerschluesseltesTextfeld(max_length=500, verbose_name="Name", einzeilig=True)
    # Nur der Speichername des aktuellen Inhalts (SessionFileBlob, verschlüsselt); gelesen und geschrieben wird über ihn
    # (apps/session/dateiverweis.py, Issue #1695)
    file = InhaltsverweisFeld(
        upload_to="session/files/%Y/%m/",
        verbose_name="Datei",
    )
    mime_type = models.CharField(max_length=100, blank=True, verbose_name="MIME-Typ")
    size = models.PositiveBigIntegerField(default=0, verbose_name="Größe (Bytes)")

    # Extracted text (for search)
    text_content = VerschluesseltesTextfeld(blank=True, verbose_name="Textinhalt")

    # Nummer der aktuellen Fassung; Ersetzen erhöht sie, frühere Fassungen in SessionFileVersion (Issue #226)
    version = models.PositiveIntegerField(default=1, verbose_name="Version")

    # Visibility
    is_public = models.BooleanField(default=True, verbose_name="Öffentlich")
    # Stufe „vertraulich“ (Issue #774): nie öffentlich, sichtbar nur für den benannten Kreis (SessionConfidentialAccess)
    is_confidential = models.BooleanField(default=False, db_default=False, verbose_name="Vertraulich")

    # Relationships
    paper = models.ForeignKey(
        SessionPaper,
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name="files",
        verbose_name="Vorlage",
    )
    meeting = models.ForeignKey(
        SessionMeeting,
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name="files",
        verbose_name="Sitzung",
    )
    agenda_item = models.ForeignKey(
        SessionAgendaItem,
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name="files",
        verbose_name="Tagesordnungspunkt",
    )
    # Anhänge eines aus mandari Work eingereichten Antrags (Issue #584): nichtöffentlich, bei der
    # Umwandlung in eine Vorlage hängen sie zusätzlich an der Vorlage
    application = models.ForeignKey(
        "SessionApplication",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="files",
        verbose_name="Antrag",
    )
    # PDF des eingereichten Antrags, beim Einreichen aus mandari Work erzeugt (Teil von #584): Anders als
    # die Anhänge wird es mit der Umwandlung in eine Vorlage öffentlich
    is_application_pdf = models.BooleanField(
        default=False,
        db_default=False,
        verbose_name="Antragsfassung (automatisch erzeugt)",
        help_text="PDF des eingereichten Antrags; wird mit der Vorlage öffentlich.",
    )

    # OParl link
    oparl_file = models.OneToOneField(
        "insight_core.OParlFile",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="session_file",
        verbose_name="OParl-Datei",
    )

    # Metadata
    created_by = models.ForeignKey(
        SessionUser,
        on_delete=models.SET_NULL,
        null=True,
        related_name="uploaded_files",
        verbose_name="Hochgeladen von",
    )

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    #: ``modified`` der OParl-Schnittstelle über Änderungen hinweg, die nicht öffentlich sind (Issue #1229): War die
    #: letzte Änderung eine erfasste, die die Öffentlichkeit nicht erfährt (``nonpublic_updated_at`` gleich
    #: ``updated_at``), gilt dieser Zeitpunkt, sonst ``updated_at`` (``hub.ris.mapping.session.public_modified``).
    public_modified_at = models.DateTimeField("Öffentlich geändert am", null=True, blank=True, editable=False)
    nonpublic_updated_at = models.DateTimeField(
        "Zuletzt nichtöffentlich geändert am", null=True, blank=True, editable=False
    )

    # Ablage (Issue #154, apps/session/ablage): Anlagen gehören über ihre Vorlage oder Sitzung zu deren Akte;
    # ``akte`` nennt nur die Akte von Dokumenten ohne Vorlage, Sitzung oder TOP (Gremienakte, Ordner)
    akte = models.ForeignKey(
        "SessionAkte",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="dokumente",
        verbose_name="Akte",
    )
    dokumentart = models.CharField(
        max_length=30, choices=DOKUMENTARTEN, blank=True, db_default="", default="", verbose_name="Dokumentart"
    )
    ablage_status = models.CharField(
        max_length=20, choices=ABLAGE_STATUS, db_default=ENTWURF, default=ENTWURF, verbose_name="Status in der Ablage"
    )
    #: Leer: Frist der Akte bzw. ihres Aktenplans
    aufbewahrung_jahre = models.PositiveSmallIntegerField(null=True, blank=True, verbose_name="Aufbewahrung (Jahre)")
    # Führung im Phasenmodell: bis zum Abschluss mandari, danach das Original in der E-Akte des DMS
    fuehrung = models.CharField(
        max_length=20, choices=FUEHRUNG, db_default=FUEHRT_MANDARI, default=FUEHRT_MANDARI, verbose_name="Führung"
    )
    dms_kennung = VerschluesseltesTextfeld(
        max_length=300, blank=True, db_default="", default="", verbose_name="Kennung im DMS", einzeilig=True
    )
    # Adresse im DMS („Im DMS öffnen“), verschlüsselt: Sie verrät Hosts und Ablageort der Verwaltung
    dms_adresse = VerschluesseltesTextfeld(
        max_length=1000, blank=True, db_default="", default="", verbose_name="Adresse im DMS", einzeilig=True
    )
    uebergeben_am = models.DateTimeField(null=True, blank=True, verbose_name="An das DMS übergeben am")
    uebergeben_fassung = models.PositiveIntegerField(null=True, blank=True, verbose_name="Übergebene Fassung")
    herkunft = models.CharField(
        max_length=20, choices=HERKUNFT, db_default=AUS_MANDARI, default=AUS_MANDARI, verbose_name="Herkunft"
    )
    #: Beim Abschluss eingefrorenes Dokument (Issue #154, ``ablage.uebergabe``): Kennung der Sitzung (Niederschrift,
    #: Einladung) oder des TOPs (Beschlussauszug), zusammen mit ``dokumentart`` eindeutig je Mandant; leer bei allen
    #: übrigen Dateien
    erzeugt_aus = models.UUIDField(null=True, blank=True, verbose_name="Beim Abschluss erzeugt aus")

    class Meta:
        db_table = "session_files"
        verbose_name = "Datei"
        verbose_name_plural = "Dateien"
        ordering = ["-created_at"]
        constraints = [
            models.UniqueConstraint(
                fields=["tenant", "dokumentart", "erzeugt_aus"],
                condition=models.Q(erzeugt_aus__isnull=False),
                name="uniq_session_file_erzeugt_aus",
            ),
            models.CheckConstraint(
                condition=models.Q(is_confidential=False) | models.Q(is_public=False),
                name="session_file_confidential_np",
            ),
        ]

    def __str__(self):
        return self.name

    @property
    def size_human(self) -> str:
        """Human-readable file size."""
        return human_size(self.size)

    @property
    def hat_ansicht(self) -> bool:
        """Im Browser anzusehen: PDF oder Office-Datei mit PDF-Fassung (Issue #1774)."""
        from apps.session.services import office_pdf

        return self.name.lower().endswith(".pdf") or office_pdf.moeglich(self.name)

    @property
    def text_fehlt(self) -> bool:
        """PDF oder Office-Datei, aus der sich kein Text lesen ließ (nur nach ``FileQuerySet.mit_textstand``)."""
        from apps.session.services import office_pdf

        erwartet = self.name.lower().endswith(".pdf") or office_pdf.ist_office(self.name)
        return erwartet and bool(getattr(self, "ohne_text", False))

    @property
    def dms_link(self) -> str:
        """
        Weg „Im DMS öffnen“ (Issue #154): die Adresse, die das DMS bei der Übergabe genannt hat, nur mit ``https``; eine
        andere Adresse, etwa ``javascript:``, erscheint nie als Link.
        """
        adresse = str(self.dms_adresse or "").strip()
        return adresse if self.dms_kennung and adresse.lower().startswith("https://") else ""


class SessionConfidentialAccess(Mandantenbezug, models.Model):
    """
    Benannter Kreis eines vertraulichen Objekts (Issue #774): eine Person, eine Rolle, ein Amt oder ein Gremium, das
    die Vorlage, den TOP oder die Anlage sehen darf.

    Je Zeile genau ein Objekt und genau ein Empfänger. Rolle, Amt und Gremium wirken über ihre jeweils aktuellen
    Mitglieder; gelesen wird der Kreis nur in der zentralen Prüfung (``rechte.kreis``), geändert nur über
    ``services.vertraulichkeit``. Wird die Stufe an Vorlage oder Anlage aufgehoben, bleibt ihr Kreis stehen: Er gilt
    weiter für Fassungen aus der vertraulichen Zeit.
    """

    #: Weg zum Mandanten für die verschlüsselten Felder (apps/common/feldverschluesselung.py)
    mandanten_pfad = "tenant"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    tenant = models.ForeignKey(
        SessionTenant, on_delete=models.CASCADE, related_name="confidential_accesses", verbose_name="Mandant"
    )

    paper = models.ForeignKey(
        SessionPaper,
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name="confidential_accesses",
        verbose_name="Vorlage",
    )
    agenda_item = models.ForeignKey(
        SessionAgendaItem,
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name="confidential_accesses",
        verbose_name="Tagesordnungspunkt",
    )
    file = models.ForeignKey(
        SessionFile,
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name="confidential_accesses",
        verbose_name="Anlage",
    )

    session_user = models.ForeignKey(
        SessionUser,
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name="confidential_accesses",
        verbose_name="Person",
    )
    role = models.ForeignKey(
        SessionRole,
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name="confidential_accesses",
        verbose_name="Rolle",
    )
    organization = models.ForeignKey(
        SessionOrganization,
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name="confidential_accesses",
        verbose_name="Amt oder Gremium",
    )

    created_by = models.ForeignKey(
        SessionUser, on_delete=models.SET_NULL, null=True, blank=True, related_name="+", verbose_name="Benannt von"
    )
    created_at = models.DateTimeField(auto_now_add=True, verbose_name="Benannt am")

    class Meta:
        db_table = "session_confidential_accesses"
        verbose_name = "Zugang zu Vertraulichem"
        verbose_name_plural = "Zugänge zu Vertraulichem"
        ordering = ["created_at"]
        constraints = [
            models.CheckConstraint(
                condition=(
                    models.Q(paper__isnull=False, agenda_item__isnull=True, file__isnull=True)
                    | models.Q(paper__isnull=True, agenda_item__isnull=False, file__isnull=True)
                    | models.Q(paper__isnull=True, agenda_item__isnull=True, file__isnull=False)
                ),
                name="session_confidential_one_object",
            ),
            models.CheckConstraint(
                condition=(
                    models.Q(session_user__isnull=False, role__isnull=True, organization__isnull=True)
                    | models.Q(session_user__isnull=True, role__isnull=False, organization__isnull=True)
                    | models.Q(session_user__isnull=True, role__isnull=True, organization__isnull=False)
                ),
                name="session_confidential_one_grantee",
            ),
        ]

    def __str__(self) -> str:
        return str(self.pk)


# =============================================================================
# RECHTE AUS DEM MANDAT (Issue #761)
# =============================================================================


class SessionMandateAccess(Mandantenbezug, models.Model):
    """
    Ausdrücklich zugewiesene Einsicht für Personen ohne Mandat (Issue #761), etwa Mitarbeitende einer Fraktion oder
    Gruppe: einzelne Gremien, immer befristet und nur mit dokumentierter Verpflichtung zur Verschwiegenheit
    (z. B. § 57 Abs. 4 NKomVG). Ausgewertet nur in ``rechte.mandat``.
    """

    #: Weg zum Mandanten für die verschlüsselten Felder (apps/common/feldverschluesselung.py)
    mandanten_pfad = "tenant"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    tenant = models.ForeignKey(
        SessionTenant, on_delete=models.CASCADE, related_name="mandate_accesses", verbose_name="Mandant"
    )
    person = models.ForeignKey(
        SessionPerson, on_delete=models.CASCADE, related_name="mandate_accesses", verbose_name="Person"
    )
    organizations = models.ManyToManyField(SessionOrganization, related_name="mandate_accesses", verbose_name="Gremien")
    valid_from = models.DateField(verbose_name="Von")
    valid_until = models.DateField(verbose_name="Bis (einschließlich)")
    obligation_date = models.DateField(verbose_name="Zur Verschwiegenheit verpflichtet am")
    obligation_evidence = VerschluesseltesTextfeld(
        max_length=255,
        verbose_name="Nachweis der Verpflichtung",
        help_text="z. B. „Niederschrift der Verpflichtung, abgelegt in der Fraktionsakte“",
        einzeilig=True,
    )
    revoked_at = models.DateTimeField(null=True, blank=True, verbose_name="Aufgehoben am")
    created_by = models.ForeignKey(
        SessionUser, on_delete=models.SET_NULL, null=True, blank=True, related_name="+", verbose_name="Zugewiesen von"
    )
    created_at = models.DateTimeField(auto_now_add=True, verbose_name="Zugewiesen am")

    class Meta:
        db_table = "session_mandate_accesses"
        verbose_name = "Zugewiesene Einsicht"
        verbose_name_plural = "Zugewiesene Einsichten"
        ordering = ["-created_at"]
        constraints = [
            models.CheckConstraint(
                condition=models.Q(valid_until__gte=models.F("valid_from")), name="session_mandate_access_period"
            ),
            models.CheckConstraint(
                condition=models.Q(obligation_date__lte=models.F("valid_from")),
                name="session_mandate_access_obligation_first",
            ),
        ]

    def __str__(self) -> str:
        return str(self.pk)


class SessionMandateGrant(models.Model):
    """
    Nachweis: Beginn und Ende der Rechte aus einem Mandat (Issue #761), je Besetzung und je Gremium einer zugewiesenen
    Einsicht eine Zeile. Sie gewährt nichts; welche Rechte gelten, berechnet ``rechte.mandat`` bei jedem Abruf.
    Der Abgleich (``services.mandatsrechte``) schreibt damit genau einmal ins Prüfprotokoll und als Ereignis.
    """

    SOURCE_MEMBERSHIP = "mandat"
    SOURCE_ACCESS = "zuweisung"
    SOURCE_CHOICES = [(SOURCE_MEMBERSHIP, "Besetzung"), (SOURCE_ACCESS, "Ausdrückliche Zuweisung")]

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    tenant = models.ForeignKey(
        SessionTenant, on_delete=models.CASCADE, related_name="mandate_grants", verbose_name="Mandant"
    )
    person = models.ForeignKey(
        SessionPerson, on_delete=models.CASCADE, related_name="mandate_grants", verbose_name="Person"
    )
    account = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="session_mandate_grants",
        verbose_name="Konto",
    )
    source = models.CharField(max_length=10, choices=SOURCE_CHOICES, verbose_name="Quelle")
    #: Kennung der Besetzung bzw. der zugewiesenen Einsicht; ohne Fremdschlüssel, der Nachweis überlebt sie
    source_id = models.UUIDField(verbose_name="Kennung der Quelle")
    organization = models.ForeignKey(
        SessionOrganization,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="mandate_grants",
        verbose_name="Gremium",
    )
    role = models.CharField(
        max_length=100,
        choices=SessionOrganizationMembership.ROLE_CHOICES,
        blank=True,
        default="",
        verbose_name="Funktion",
    )
    valid_until = models.DateField(null=True, blank=True, verbose_name="Gilt bis (einschließlich)")
    started_at = models.DateTimeField(auto_now_add=True, verbose_name="Begonnen am")
    ended_at = models.DateTimeField(null=True, blank=True, verbose_name="Beendet am")

    class Meta:
        db_table = "session_mandate_grants"
        verbose_name = "Recht aus dem Mandat"
        verbose_name_plural = "Rechte aus dem Mandat"
        ordering = ["-started_at"]
        constraints = [
            # Je Quelle, Gremium und Konto läuft höchstens ein Nachweis: zwei gleichzeitige Abgleiche melden nicht doppelt
            models.UniqueConstraint(
                fields=["source", "source_id", "organization", "account"],
                condition=models.Q(ended_at__isnull=True),
                name="session_mandate_grant_running",
            )
        ]

    def __str__(self) -> str:
        return str(self.pk)


# =============================================================================
# FASSUNGEN VON VORLAGEN UND ANLAGEN (Issue #226)
# =============================================================================


class ImmutableRecord(models.Model):
    """
    Revisionssicherer Eintrag: nach dem Anlegen weder änderbar noch einzeln löschbar (Issue #226).

    Verschwinden kann er nur mit seinem Elternobjekt (Vorlage, Anlage, Mandant) über die
    Kaskade der Datenbank – solange es die Vorlage gibt, bleibt jede gesicherte Fassung,
    insbesondere die beschlossene, genau so, wie sie entstanden ist.
    """

    class Meta:
        abstract = True

    def save(self, *args: Any, **kwargs: Any) -> None:
        if not self._state.adding:
            raise ValueError(f"{self._meta.verbose_name} ist unveränderlich und kann nicht geändert werden.")
        super().save(*args, **kwargs)

    def delete(self, *args: Any, **kwargs: Any) -> Any:
        raise ValueError(f"{self._meta.verbose_name} ist unveränderlich und kann nicht einzeln gelöscht werden.")


class SessionFileBlob(Mandantenbezug, models.Model):
    """
    Gespeicherter Dateiinhalt, je Mandant eindeutig über die SHA-256-Prüfsumme (Issue #226).

    Speicherkonzept: Jeder Inhalt liegt je Mandant genau einmal im Speicher. Die Anlage
    (``SessionFile.file``), ihre Fassungen und die Fassungen der Vorlagen verweisen auf
    denselben Speichernamen – wer eine Anlage durch eine schon bekannte Datei ersetzt oder
    eine ältere Fassung wiederherstellt, legt nichts doppelt ab. Gelöscht wird ein Inhalt
    erst, wenn nichts mehr auf ihn verweist (``file_version_service.collect_garbage``).

    Datenschutz-Löschung (``purged_at``): Der Inhalt verschwindet aus dem Speicher,
    Prüfsumme und Größe bleiben als Nachweis, Fassungen zeigen „Inhalt gelöscht“.

    Die Dateien liegen unter ``session/files/`` und sind nie direkt über /media/ abrufbar
    (PROTECTED_MEDIA_PREFIXES), nur über die zugriffsgeprüften Download-Views.
    """

    #: Weg zum Mandanten für die verschlüsselten Felder (apps/common/feldverschluesselung.py)
    mandanten_pfad = "tenant"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    tenant = models.ForeignKey(
        SessionTenant,
        on_delete=models.CASCADE,
        related_name="file_blobs",
        verbose_name="Mandant",
    )
    sha256 = models.CharField(max_length=64, verbose_name="SHA-256")
    size = models.PositiveBigIntegerField(default=0, verbose_name="Größe (Bytes)")
    # Verschlüsselt mit einem Datenschlüssel je Datei, unter einem Zufallsnamen (der Dateiname ist selbst Inhalt)
    file = VerschluesseltesDateifeld(upload_to=Zufallsname("session/files/%Y/%m/"), blank=True, verbose_name="Datei")
    file_schluessel = models.BinaryField(null=True, blank=True, editable=False, verbose_name="Datenschlüssel (Datei)")
    created_at = models.DateTimeField(auto_now_add=True)

    # Office-Datei als PDF, bei der ersten Ansicht oder für die Sitzungsmappe erzeugt (Issue #1774, office_pdf.py)
    pdf = VerschluesseltesDateifeld(
        upload_to=Zufallsname("session/files/%Y/%m/"), blank=True, default="", db_default="", verbose_name="PDF-Fassung"
    )
    pdf_schluessel = models.BinaryField(
        null=True, blank=True, editable=False, verbose_name="Datenschlüssel (PDF-Fassung)"
    )
    pdf_size = models.PositiveBigIntegerField(default=0, db_default=0, verbose_name="Größe der PDF-Fassung (Bytes)")
    #: Die Datei lässt sich nicht umwandeln (beschädigt, geschützt): kein neuer Versuch
    pdf_failed_at = models.DateTimeField(null=True, blank=True, verbose_name="Als PDF nicht möglich seit")

    purged_at = models.DateTimeField(null=True, blank=True, verbose_name="Inhalt gelöscht am")
    purged_by = models.ForeignKey(
        SessionUser,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="+",
        verbose_name="Inhalt gelöscht von",
    )
    purge_reason = VerschluesseltesTextfeld(
        max_length=300, blank=True, verbose_name="Grund der Löschung", einzeilig=True
    )

    class Meta:
        db_table = "session_file_blobs"
        verbose_name = "Dateiinhalt"
        verbose_name_plural = "Dateiinhalte"
        constraints = [
            # Gelöschte Inhalte zählen nicht: Wird dieselbe Datei später neu hochgeladen, entsteht ein neuer Eintrag
            models.UniqueConstraint(
                fields=["tenant", "sha256"],
                condition=models.Q(purged_at__isnull=True),
                name="uniq_session_file_blob_sha256",
            ),
        ]
        indexes = [models.Index(fields=["file"], name="session_blob_file_idx")]

    def __str__(self) -> str:
        return f"Dateiinhalt {self.sha256[:12]}"

    @property
    def is_available(self) -> bool:
        return self.purged_at is None and bool(self.file)


class SessionFileVersion(Mandantenbezug, ImmutableRecord):
    """
    Fassung einer Anlage (Issue #226): jeder gespeicherte Inhalt mit Nummer, Zeitpunkt und Urheber.

    Beim Ersetzen entsteht eine neue Fassung, die bisherige bleibt abrufbar. Sichtbar ist eine
    Fassung für die, die die Anlage selbst sehen dürfen (``file_service.file_visible``); eine Fassung, die abgelöst
    wurde, während die Anlage oder ihr Elternobjekt nichtöffentlich war, zusätzlich nur mit NÖ-Sichtrecht – auch nach
    einer späteren Freigabe (``vorgaenger_nichtoeffentlich`` an der nächsten Fassung).
    Anlagen aus der Zeit vor der Versionierung werden beim ersten Bedarf nachträglich erfasst
    (``file_version_service.ensure_current_version``) – ältere Inhalte kennt das System dann nicht.
    Mit der Anlage verschwindet ihr Verlauf; Inhalte, die in einer Fassung der Vorlage stecken,
    bleiben dort erhalten (``SessionPaperVersionFile``).
    """

    #: Weg zum Mandanten für die verschlüsselten Felder (apps/common/feldverschluesselung.py)
    mandanten_pfad = "tenant"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    tenant = models.ForeignKey(
        SessionTenant,
        on_delete=models.CASCADE,
        related_name="file_versions",
        verbose_name="Mandant",
    )
    session_file = models.ForeignKey(
        SessionFile,
        on_delete=models.CASCADE,
        related_name="versions",
        verbose_name="Anlage",
    )
    number = models.PositiveIntegerField(verbose_name="Fassung")
    blob = models.ForeignKey(
        SessionFileBlob,
        on_delete=models.RESTRICT,
        related_name="file_versions",
        verbose_name="Inhalt",
    )
    name = VerschluesseltesTextfeld(max_length=500, verbose_name="Name", einzeilig=True)
    mime_type = models.CharField(max_length=100, blank=True, verbose_name="MIME-Typ")
    size = models.PositiveBigIntegerField(default=0, verbose_name="Größe (Bytes)")
    note = VerschluesseltesTextfeld(max_length=200, blank=True, verbose_name="Hinweis", einzeilig=True)
    created_by = models.ForeignKey(
        SessionUser,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="+",
        verbose_name="Erfasst von",
    )
    created_at = models.DateTimeField(default=timezone.now, verbose_name="Erfasst am")
    #: Stand beim Ablösen der vorigen Fassung (steht hier, weil Fassungen unveränderlich sind): War die Anlage oder ihr
    #: Elternobjekt da nichtöffentlich, bleibt deren Inhalt dem NÖ-Sichtrecht vorbehalten. Leer bei Fassungen aus der
    #: Zeit davor und bei der ersten Fassung; leer gilt vorsichtshalber als nichtöffentlich.
    vorgaenger_nichtoeffentlich = models.BooleanField(
        null=True, blank=True, editable=False, verbose_name="Vorige Fassung nichtöffentlich abgelöst"
    )
    #: Wie oben für die Stufe „vertraulich“ (Issue #774): Der Inhalt bleibt auch nach dem Aufheben der Stufe dem
    #: benannten Kreis vorbehalten
    vorgaenger_vertraulich = models.BooleanField(
        default=False, db_default=False, editable=False, verbose_name="Vorige Fassung vertraulich abgelöst"
    )

    class Meta:
        db_table = "session_file_versions"
        verbose_name = "Anlagen-Fassung"
        verbose_name_plural = "Anlagen-Fassungen"
        ordering = ["-number"]
        constraints = [
            models.UniqueConstraint(fields=["session_file", "number"], name="uniq_session_file_version_number"),
        ]

    def __str__(self) -> str:
        return f"{self.name} – Fassung {self.number}"

    @property
    def size_human(self) -> str:
        return human_size(self.size)


class SessionPaperVersion(Mandantenbezug, ImmutableRecord):
    """
    Fassung einer Vorlage (Issue #226): unveränderlicher Stand von Texten, Angaben und Anlagen.

    Entsteht automatisch bei jedem Workflow-Übergang (Statuswechsel, egal wo ausgelöst) und bei
    jedem erfassten Beratungsergebnis, zusätzlich von Hand („Fassung sichern“). Wiederherstellen
    legt eine neue Fassung an – die Historie wird nie überschrieben.

    Die beschlossene Fassung (``is_resolved``) ist je Vorlage eindeutig: der Stand, zu dem die
    entscheidende Beratung „Angenommen“ erfasst hat. Wie jede Fassung ist sie unveränderlich;
    ihr Inhalt lässt sich auch nicht per Datenschutz-Löschung entfernen.

    Sichtbarkeit: wie die Vorlage und zusätzlich wie zum Zeitpunkt der Fassung – was damals
    nichtöffentlich war, bleibt es für die Historie (``paper_version_service.version_visible``).
    Der verschlüsselte „Vertrauliche Inhalt“ ist bewusst nicht Teil der Fassung.
    """

    TRIGGER_TRANSITION = "transition"
    TRIGGER_CONSULTATION = "consultation"
    TRIGGER_MANUAL = "manual"
    TRIGGER_BACKUP = "backup"
    TRIGGER_RESTORE = "restore"
    TRIGGER_CHOICES = [
        (TRIGGER_TRANSITION, "Workflow-Übergang"),
        (TRIGGER_CONSULTATION, "Beratungsergebnis"),
        (TRIGGER_MANUAL, "Von Hand gesichert"),
        (TRIGGER_BACKUP, "Sicherung vor Wiederherstellung"),
        (TRIGGER_RESTORE, "Wiederherstellung"),
    ]

    #: Weg zum Mandanten für die verschlüsselten Felder (apps/common/feldverschluesselung.py)
    mandanten_pfad = "tenant"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    tenant = models.ForeignKey(
        SessionTenant,
        on_delete=models.CASCADE,
        related_name="paper_versions",
        verbose_name="Mandant",
    )
    paper = models.ForeignKey(
        SessionPaper,
        on_delete=models.CASCADE,
        related_name="versions",
        verbose_name="Vorlage",
    )
    number = models.PositiveIntegerField(verbose_name="Fassung")
    trigger = models.CharField(max_length=20, choices=TRIGGER_CHOICES, verbose_name="Anlass")
    note = VerschluesseltesTextfeld(max_length=300, blank=True, verbose_name="Bemerkung", einzeilig=True)
    status = models.CharField(max_length=50, verbose_name="Status der Vorlage")
    previous_status = models.CharField(max_length=50, blank=True, verbose_name="Vorheriger Status")
    is_resolved = models.BooleanField(default=False, verbose_name="Beschlossene Fassung")
    agenda_item = models.ForeignKey(
        SessionAgendaItem,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="paper_versions",
        verbose_name="Tagesordnungspunkt",
    )
    restored_from = models.ForeignKey(
        "self",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="+",
        verbose_name="Wiederhergestellt aus",
    )
    fingerprint = models.CharField(max_length=64, verbose_name="Fingerabdruck")

    # Stand der Vorlage
    name = VerschluesseltesTextfeld(max_length=500, verbose_name="Betreff", einzeilig=True)
    reference = models.CharField(max_length=100, blank=True, verbose_name="Vorlagennummer")
    paper_type = models.CharField(max_length=100, choices=VORLAGENARTEN, verbose_name="Vorlagenart")
    is_public = models.BooleanField(verbose_name="Öffentlich")
    # Stand zum Zeitpunkt der Fassung (Issue #774): bleibt dem benannten Kreis der Vorlage vorbehalten
    is_confidential = models.BooleanField(default=False, db_default=False, verbose_name="Vertraulich")
    date = models.DateField(null=True, blank=True, verbose_name="Datum")
    deadline = models.DateField(null=True, blank=True, verbose_name="Frist")
    main_text = VerschluesseltesTextfeld(blank=True, verbose_name="Sachverhalt")
    resolution_text = VerschluesseltesTextfeld(blank=True, verbose_name="Beschlussvorschlag")
    #: Dokument aus dem Vorlageneditor (Issue #150); leer bei Fassungen ohne Dokument
    content_html = VerschluesseltesTextfeld(blank=True, default="", db_default="", verbose_name="Dokument")
    has_financial_impact = models.BooleanField(null=True, blank=True, verbose_name="Finanzielle Auswirkungen")
    financial_impact_note = VerschluesseltesTextfeld(
        blank=True, verbose_name="Erläuterung der finanziellen Auswirkungen"
    )
    details = VerschluesseltesJSONFeld(
        default=dict,
        blank=True,
        verbose_name="Weitere Angaben",
        help_text="Gremien, Amt, Urheber und Bezug im Wortlaut der Fassung, dazu die Kennungen",
    )

    created_by = models.ForeignKey(
        SessionUser,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="+",
        verbose_name="Gesichert von",
    )
    created_at = models.DateTimeField(default=timezone.now, verbose_name="Gesichert am")

    class Meta:
        db_table = "session_paper_versions"
        verbose_name = "Vorlagen-Fassung"
        verbose_name_plural = "Vorlagen-Fassungen"
        ordering = ["-number"]
        constraints = [
            models.UniqueConstraint(fields=["paper", "number"], name="uniq_session_paper_version_number"),
            # Genau eine beschlossene Fassung je Vorlage
            models.UniqueConstraint(
                fields=["paper"],
                condition=models.Q(is_resolved=True),
                name="uniq_session_paper_resolved_version",
            ),
        ]

    def __str__(self) -> str:
        return f"{self.reference or 'ohne Nummer'} – Fassung {self.number}"

    @property
    def status_display(self) -> str:
        """Status der Vorlage zum Zeitpunkt der Fassung, im Wortlaut der Oberfläche."""
        return str(dict(SessionPaper._meta.get_field("status").choices or []).get(self.status, self.status))

    @property
    def paper_type_display(self) -> str:
        return str(dict(SessionPaper._meta.get_field("paper_type").choices or []).get(self.paper_type, self.paper_type))


class SessionPaperVersionFile(Mandantenbezug, ImmutableRecord):
    """
    Anlage, wie sie in einer Fassung der Vorlage enthalten ist (Issue #226).

    Verweist direkt auf den Inhalt (``SessionFileBlob``), nicht auf die Anlage: Wird die Anlage
    später ersetzt oder gelöscht, bleibt die Fassung vollständig. ``attachment_id`` hält die
    Kennung der Anlage fest (für den Vergleich und die Sichtbarkeit); ``blob`` ist leer, wenn
    der Inhalt beim Sichern nicht lesbar war.
    """

    #: Weg zum Mandanten für die verschlüsselten Felder (apps/common/feldverschluesselung.py)
    mandanten_pfad = "version__tenant"  # der Blob kann fehlen (Anlage nicht mehr im Speicher)

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    version = models.ForeignKey(
        SessionPaperVersion,
        on_delete=models.CASCADE,
        related_name="files",
        verbose_name="Fassung",
    )
    attachment_id = models.UUIDField(verbose_name="Anlage")
    file_version_number = models.PositiveIntegerField(verbose_name="Fassung der Anlage")
    blob = models.ForeignKey(
        SessionFileBlob,
        on_delete=models.RESTRICT,
        null=True,
        blank=True,
        related_name="paper_version_files",
        verbose_name="Inhalt",
    )
    name = VerschluesseltesTextfeld(max_length=500, verbose_name="Name", einzeilig=True)
    mime_type = models.CharField(max_length=100, blank=True, verbose_name="MIME-Typ")
    size = models.PositiveBigIntegerField(default=0, verbose_name="Größe (Bytes)")
    sha256 = models.CharField(max_length=64, blank=True, verbose_name="SHA-256")
    is_public = models.BooleanField(verbose_name="Öffentlich")
    # Stand zum Zeitpunkt der Fassung (Issue #774): bleibt dem benannten Kreis der Anlage vorbehalten
    is_confidential = models.BooleanField(default=False, db_default=False, verbose_name="Vertraulich")
    position = models.PositiveIntegerField(default=0, verbose_name="Reihenfolge")

    class Meta:
        db_table = "session_paper_version_files"
        verbose_name = "Anlage einer Vorlagen-Fassung"
        verbose_name_plural = "Anlagen einer Vorlagen-Fassung"
        ordering = ["position"]

    def __str__(self) -> str:
        return str(self.name)

    @property
    def size_human(self) -> str:
        return human_size(self.size)


# =============================================================================
# SITZUNGSMAPPE (Issue #218)
# =============================================================================


class SessionMeetingPackage(Mandantenbezug, models.Model):
    """
    Sitzungsmappe einer Sitzung in einer Fassung (Issue #218).

    Gesamt-PDF (Deckblatt, Inhaltsverzeichnis, Lesezeichen, fortlaufende Seitenzählung) und
    ZIP-Paket aller Unterlagen, je Sitzung in der öffentlichen und der nichtöffentlichen
    Fassung. Erzeugt wird im Hintergrund (Management-Command ``build_meeting_packages``),
    Seitenaufrufe legen nur die Anforderung an.

    Fassungen: Ein Fingerabdruck der Eingaben (Tagesordnung, Vorlagen, Anlagen) erkennt
    Änderungen; die nächste Anforderung danach erzeugt eine neue Fassung mit eigenem Stand,
    ältere bleiben abrufbar. ``contents`` merkt sich die enthaltenen Objekte, damit eine
    ältere Fassung gesperrt wird, sobald ein enthaltener Teil gelöscht oder (öffentliche
    Fassung) nichtöffentlich wurde.

    Die Dateien liegen unter ``session/files/`` und sind damit nie direkt über /media/
    abrufbar (PROTECTED_MEDIA_PREFIXES), nur über die zugriffsgeprüfte Download-View.
    """

    #: Weg zum Mandanten für die verschlüsselten Dateien (apps/common/feldverschluesselung.py)
    mandanten_pfad = "tenant"

    VARIANT_PUBLIC = "public"
    VARIANT_INTERNAL = "internal"
    VARIANT_CHOICES = [
        (VARIANT_PUBLIC, "Öffentliche Fassung"),
        (VARIANT_INTERNAL, "Nichtöffentliche Fassung"),
    ]

    STATUS_REQUESTED = "requested"
    STATUS_BUILDING = "building"
    STATUS_READY = "ready"
    STATUS_FAILED = "failed"
    STATUS_CHOICES = [
        (STATUS_REQUESTED, "Angefordert"),
        (STATUS_BUILDING, "In Arbeit"),
        (STATUS_READY, "Fertig"),
        (STATUS_FAILED, "Fehlgeschlagen"),
    ]

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    tenant = models.ForeignKey(
        SessionTenant,
        on_delete=models.CASCADE,
        related_name="meeting_packages",
        verbose_name="Mandant",
    )
    meeting = models.ForeignKey(
        SessionMeeting,
        on_delete=models.CASCADE,
        related_name="packages",
        verbose_name="Sitzung",
    )
    variant = models.CharField(max_length=20, choices=VARIANT_CHOICES, verbose_name="Fassung")
    version = models.PositiveIntegerField(verbose_name="Fassungsnummer")
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default=STATUS_REQUESTED, verbose_name="Status")

    fingerprint = models.CharField(
        max_length=64,
        blank=True,
        verbose_name="Fingerabdruck",
        help_text="SHA-256 über die Eingaben (Tagesordnung, Vorlagen, Anlagen) dieser Fassung",
    )
    content_as_of = models.DateTimeField(null=True, blank=True, verbose_name="Stand")
    contents = models.JSONField(default=dict, blank=True, verbose_name="Enthaltene Objekte")

    # Verschlüsselt mit einem Datenschlüssel je Datei (Issue #1695); die Mappe enthält ggf. nichtöffentliche Inhalte
    pdf_file = VerschluesseltesDateifeld(upload_to="session/files/mappen/%Y/%m/", blank=True, verbose_name="Gesamt-PDF")
    pdf_file_schluessel = models.BinaryField(
        null=True, blank=True, editable=False, verbose_name="Datenschlüssel (Gesamt-PDF)"
    )
    zip_file = VerschluesseltesDateifeld(upload_to="session/files/mappen/%Y/%m/", blank=True, verbose_name="ZIP-Paket")
    zip_file_schluessel = models.BinaryField(
        null=True, blank=True, editable=False, verbose_name="Datenschlüssel (ZIP-Paket)"
    )
    pdf_size = models.PositiveBigIntegerField(default=0, verbose_name="Größe PDF (Bytes)")
    zip_size = models.PositiveBigIntegerField(default=0, verbose_name="Größe ZIP (Bytes)")
    page_count = models.PositiveIntegerField(default=0, verbose_name="Seiten")
    embedded_count = models.PositiveIntegerField(default=0, verbose_name="Eingebundene Anlagen")
    referenced_count = models.PositiveIntegerField(default=0, verbose_name="Anlagen als Verweisseite")

    error = models.TextField(blank=True, verbose_name="Fehler")
    attempts = models.PositiveSmallIntegerField(default=0, verbose_name="Versuche")

    requested_by = models.ForeignKey(
        SessionUser,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="requested_meeting_packages",
        verbose_name="Angefordert von",
    )
    requested_at = models.DateTimeField(default=timezone.now, verbose_name="Angefordert am")
    started_at = models.DateTimeField(null=True, blank=True, verbose_name="Begonnen am")
    finished_at = models.DateTimeField(null=True, blank=True, verbose_name="Fertig am")

    class Meta:
        db_table = "session_meeting_packages"
        verbose_name = "Sitzungsmappe"
        verbose_name_plural = "Sitzungsmappen"
        ordering = ["-version"]
        constraints = [
            models.UniqueConstraint(
                fields=["meeting", "variant", "version"], name="uniq_session_meeting_package_version"
            ),
        ]
        indexes = [models.Index(fields=["status", "requested_at"])]

    def __str__(self) -> str:
        return f"Sitzungsmappe {self.meeting.name} – {self.get_variant_display()}, Fassung {self.version}"

    @property
    def is_internal(self) -> bool:
        return self.variant == self.VARIANT_INTERNAL

    @property
    def in_progress(self) -> bool:
        return self.status in (self.STATUS_REQUESTED, self.STATUS_BUILDING)


# =============================================================================
# AUDIT LOG
# =============================================================================


class SessionAuditLog(Mandantenbezug, models.Model):
    """
    Revisionssicheres Protokoll des Mandanten (Issues #23, #221).

    Erfasst Änderungen an Kernobjekten, Lesezugriffe auf nichtöffentliche Inhalte, Anmeldungen,
    Stimmabgaben, Mitzeichnungen, Pauschalen sowie Rollen- und Rechteänderungen. Jeder Eintrag ist
    Glied einer Hash-Kette je Mandant (``seq``, ``prev_hash``, ``entry_hash``, siehe
    ``apps/common/audit_chain.py``); nachträgliche Änderungen erkennt ``verify_audit_chain``.
    """

    #: Weg zum Mandanten für die verschlüsselten Felder (apps/common/feldverschluesselung.py)
    mandanten_pfad = "tenant"

    ACTION_CHOICES = [
        ("create", "Erstellt"),
        ("update", "Geändert"),
        ("delete", "Gelöscht"),
        ("view", "Angesehen"),
        ("download", "Heruntergeladen"),
        ("approve", "Freigegeben"),
        ("publish", "Veröffentlicht"),
        ("invitation_sent", "Einladung versandt"),
        ("withdraw", "Abgesetzt"),
        ("replace", "Ersetzt"),
        ("login", "Anmeldung"),
        ("logout", "Abmeldung"),
        # Issue #221: direkte, sprechende Einträge
        ("login_failed", "Anmeldung fehlgeschlagen"),
        ("vote", "Stimmabgabe erfasst"),
        ("vote_result", "Abstimmungsergebnis festgestellt"),
        ("cosign", "Mitzeichnung entschieden"),
        ("allowance_created", "Entschädigung festgesetzt"),
        ("allowance_approved", "Entschädigung genehmigt"),
        ("allowance_paid", "Entschädigung ausgezahlt"),
        ("allowance_cancelled", "Entschädigung storniert"),
        ("roles_changed", "Rollen geändert"),
        ("permissions_changed", "Rechte geändert"),
        ("audit_view", "Protokoll eingesehen"),
        ("audit_export", "Protokoll exportiert"),
        ("audit_verify", "Protokoll geprüft"),
        ("audit_archive", "Protokoll archiviert"),
        # Issue #318: Niederschrift nach der Genehmigung
        ("unpublish", "Veröffentlichung zurückgenommen"),
        ("protocol_correction", "Niederschrift berichtigt"),
        ("protocol_correction_requested", "Berichtigung der Niederschrift beantragt"),
        ("protocol_correction_rejected", "Berichtigung der Niederschrift abgelehnt"),
        # Gesamtexport des Mandanten (Issue #1795)
        ("full_export", "Gesamtexport angestoßen"),
        ("full_export_download", "Gesamtexport heruntergeladen"),
        ("full_export_delete", "Gesamtexport gelöscht"),
    ]

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    tenant = models.ForeignKey(
        SessionTenant,
        on_delete=models.CASCADE,
        related_name="audit_logs",
        verbose_name="Mandant",
    )

    # Actor
    user = models.ForeignKey(
        SessionUser,
        on_delete=models.SET_NULL,
        null=True,
        related_name="audit_logs",
        verbose_name="Benutzer",
    )
    # Handlung aus einer Vertretung (Issue #222): „in Vertretung für …“
    on_behalf_of = models.ForeignKey(
        SessionUser,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="+",
        verbose_name="In Vertretung für",
    )
    # Unveränderliche Kopien der Nutzer-IDs (Issue #221): Die Hash-Kette sichert diese Referenzen.
    # ``user`` und ``on_behalf_of`` werden beim Löschen eines Nutzers geleert und sind deshalb
    # nicht Teil des Hashes.
    user_ref = models.UUIDField(blank=True, null=True, editable=False, verbose_name="Benutzer-Referenz")
    on_behalf_of_ref = models.UUIDField(
        blank=True, null=True, editable=False, verbose_name="Referenz „in Vertretung für“"
    )
    ip_address = VerschluesseltesTextfeld(
        blank=True, null=True, verbose_name="IP-Adresse", einzeilig=True, validators=[validate_ipv46_address]
    )
    user_agent = VerschluesseltesTextfeld(blank=True, verbose_name="User-Agent")

    # Action
    action = models.CharField(max_length=50, choices=ACTION_CHOICES, verbose_name="Aktion")

    # Target
    model_name = models.CharField(max_length=100, verbose_name="Modell")
    object_id = models.UUIDField(verbose_name="Objekt-ID")
    object_repr = VerschluesseltesTextfeld(
        max_length=500, blank=True, verbose_name="Objekt-Beschreibung", einzeilig=True
    )

    # Changes (JSON diff)
    changes = VerschluesseltesJSONFeld(default=dict, blank=True, verbose_name="Änderungen")

    # Zeitpunkt: setzt die Hash-Kette beim Schreiben (unter der Sperre des Kettenkopfs)
    created_at = models.DateTimeField(default=timezone.now, editable=False, verbose_name="Zeitpunkt")

    # Hash-Kette je Mandant (Issue #221); NULL = Altbestand, noch nicht verkettet
    seq = models.BigIntegerField(blank=True, null=True, editable=False, verbose_name="Laufende Nummer")
    prev_hash = models.CharField(max_length=64, blank=True, null=True, editable=False, verbose_name="Vorgänger-Hash")
    entry_hash = models.CharField(max_length=64, blank=True, null=True, editable=False, verbose_name="Eintrags-Hash")

    class Meta:
        db_table = "session_audit_logs"
        verbose_name = "Audit-Eintrag"
        verbose_name_plural = "Audit-Log"
        ordering = ["-created_at"]
        indexes = [
            models.Index(fields=["tenant", "model_name", "object_id"]),
            models.Index(fields=["tenant", "user", "created_at"]),
            models.Index(fields=["tenant", "created_at"], name="session_audit_tenant_created"),
        ]
        constraints = [
            # Keine Verzweigung der Kette, auch wenn die Sperre einmal fehlen sollte (Issue #221)
            models.UniqueConstraint(
                fields=["tenant", "seq"], condition=models.Q(seq__isnull=False), name="uniq_session_audit_seq"
            ),
        ]

    def __str__(self):
        return f"{self.user}: {self.action} {self.model_name} {self.object_repr}"

    def save(self, *args: Any, **kwargs: Any) -> None:
        """Revisionssicherheit: Einträge sind unveränderbar; neue Einträge laufen über die Hash-Kette."""
        if not self._state.adding:
            raise ValueError("Audit-Einträge sind unveränderbar und können nicht aktualisiert werden.")
        from apps.common import audit_chain

        if audit_chain.is_chain_insert(self):
            super().save(*args, **kwargs)
            return
        audit_chain.append(audit_chain.SESSION, self)

    def delete(self, *args: Any, **kwargs: Any) -> Any:
        """Revisionssicherheit: Einträge können nicht gelöscht werden."""
        raise ValueError("Audit-Einträge sind unveränderbar und können nicht gelöscht werden.")


# =============================================================================
# FRISTEN-ERINNERUNGEN (Issue #83)
# =============================================================================


class SessionReminderLog(Mandantenbezug, models.Model):
    """
    Protokoll versendeter Fristen-Erinnerungen (Issue #83).

    Der unique-Constraint auf (tenant, kind, dedup_key) macht den
    Erinnerungslauf idempotent: mehrfaches Ausführen am selben Tag
    erzeugt keine doppelten E-Mails.
    """

    #: Weg zum Mandanten für die verschlüsselten Felder (apps/common/feldverschluesselung.py)
    mandanten_pfad = "tenant"

    KIND_CHOICES = [
        ("invitation_upcoming", "Ladungsfrist läuft ab"),
        ("invitation_overdue", "Ladungsfrist verstrichen"),
        ("paper_deadline", "Vorlagenfrist läuft ab"),
        ("attendance_rsvp", "Rückmeldung zur Sitzung fehlt"),
        ("resolution_followup", "Wiedervorlage Beschlusskontrolle"),
        ("application_response", "Antwortfrist eines Antrags"),
        ("application_station", "Stellungnahme eines Amts"),
    ]

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    tenant = models.ForeignKey(
        SessionTenant,
        on_delete=models.CASCADE,
        related_name="reminder_logs",
        verbose_name="Mandant",
    )
    kind = models.CharField(max_length=40, choices=KIND_CHOICES, verbose_name="Erinnerungstyp")
    dedup_key = models.CharField(
        max_length=255,
        verbose_name="Deduplizierungs-Schlüssel",
        help_text="Objekt-/Frist-Bezug, verhindert doppelte Erinnerungen",
    )
    recipients = VerschluesseltesJSONFeld(default=list, blank=True, verbose_name="Empfänger")
    sent_at = models.DateTimeField(auto_now_add=True, verbose_name="Versendet am")

    class Meta:
        db_table = "session_reminder_logs"
        verbose_name = "Erinnerungs-Protokoll"
        verbose_name_plural = "Erinnerungs-Protokolle"
        constraints = [models.UniqueConstraint(fields=["tenant", "kind", "dedup_key"], name="uniq_session_reminder")]
        ordering = ["-sent_at"]

    def __str__(self):
        return f"{self.get_kind_display()} ({self.dedup_key})"


# =============================================================================
# MONATLICHE PAUSCHALEN (EntschVO NRW)
# =============================================================================


class SessionMonthlyRate(Mandantenbezug, models.Model):
    """
    Monatliche Pauschale nach EntschVO NRW: Aufwandsentschädigung
    (Voll-/Teilpauschale) sowie Funktionszulagen (z. B. Fraktionsvorsitz
    als Vielfaches der Vollpauschale, § 5 EntschVO NRW).

    Die Beträge pflegt die Verwaltung selbst — sie hängen von
    Gemeindegröße und Hauptsatzung ab und steigen jährlich (+2 % ab 2025).
    """

    #: Weg zum Mandanten für die verschlüsselten Felder (apps/common/feldverschluesselung.py)
    mandanten_pfad = "tenant"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    tenant = models.ForeignKey(
        SessionTenant,
        on_delete=models.CASCADE,
        related_name="monthly_rates",
        verbose_name="Mandant",
    )
    name = VerschluesseltesTextfeld(
        max_length=200,
        verbose_name="Bezeichnung",
        help_text="z. B. Aufwandsentschädigung (Teilpauschale), Zulage Fraktionsvorsitz",
        einzeilig=True,
    )
    amount = models.DecimalField(max_digits=8, decimal_places=2, verbose_name="Betrag/Monat")
    legal_basis = VerschluesseltesTextfeld(
        max_length=200,
        blank=True,
        verbose_name="Rechtsgrundlage",
        help_text="z. B. § 2 Abs. 1 EntschVO NRW",
        einzeilig=True,
    )
    is_active = models.BooleanField(default=True, verbose_name="Aktiv")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "session_monthly_rates"
        verbose_name = "Monatliche Pauschale"
        verbose_name_plural = "Monatliche Pauschalen"
        ordering = ["created_at"]

    def __str__(self):
        return f"{self.name} ({self.amount} €)"


class SessionPersonMonthlyRate(models.Model):
    """Zuordnung einer monatlichen Pauschale zu einer Person (mit Zeitraum)."""

    #: Weg zum Mandanten (apps/common/mandanten.py)
    mandanten_pfad = "person__tenant"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    person = models.ForeignKey(
        SessionPerson,
        on_delete=models.CASCADE,
        related_name="monthly_rates",
        verbose_name="Person",
    )
    rate = models.ForeignKey(
        SessionMonthlyRate,
        on_delete=models.CASCADE,
        related_name="assignments",
        verbose_name="Pauschale",
    )
    start_date = models.DateField(blank=True, null=True, verbose_name="Von")
    end_date = models.DateField(blank=True, null=True, verbose_name="Bis")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "session_person_monthly_rates"
        verbose_name = "Pauschalen-Zuordnung"
        verbose_name_plural = "Pauschalen-Zuordnungen"
        constraints = [models.UniqueConstraint(fields=["person", "rate"], name="uniq_session_person_monthly_rate")]

    def __str__(self):
        return f"{self.person.display_name}: {self.rate.name}"

    def active_in_month(self, first_of_month) -> bool:
        """Gilt die Zuordnung in diesem Monat (Stichtag Monatserster)?"""
        import calendar as _calendar
        from datetime import date as _date

        last_of_month = _date(
            first_of_month.year,
            first_of_month.month,
            _calendar.monthrange(first_of_month.year, first_of_month.month)[1],
        )
        if self.start_date and self.start_date > last_of_month:
            return False
        return not (self.end_date and self.end_date < first_of_month)


class SessionMonthlyAllowance(models.Model):
    """Abgerechnete monatliche Pauschale (ein Posten je Person, Pauschale und Monat)."""

    STATUS_CHOICES = [
        ("pending", "Ausstehend"),
        ("approved", "Genehmigt"),
        ("transferred", "Übergeben"),
        ("paid", "Ausgezahlt"),
        ("returned", "Rückläufer"),
        ("cancelled", "Storniert"),
    ]

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    tenant = models.ForeignKey(
        SessionTenant,
        on_delete=models.CASCADE,
        related_name="monthly_allowances",
        verbose_name="Mandant",
    )
    person = models.ForeignKey(
        SessionPerson,
        on_delete=models.CASCADE,
        related_name="monthly_allowances",
        verbose_name="Person",
    )
    rate = models.ForeignKey(
        SessionMonthlyRate,
        on_delete=models.PROTECT,
        related_name="allowances",
        verbose_name="Pauschale",
    )
    period = models.DateField(verbose_name="Monat", help_text="Jeweils der Monatserste")
    amount = models.DecimalField(max_digits=8, decimal_places=2, verbose_name="Betrag")
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default="pending", verbose_name="Status")
    approved_by = models.ForeignKey(
        SessionUser,
        on_delete=models.SET_NULL,
        blank=True,
        null=True,
        related_name="approved_monthly_allowances",
        verbose_name="Genehmigt von",
    )
    approved_at = models.DateTimeField(blank=True, null=True, verbose_name="Genehmigt am")
    paid_at = models.DateTimeField(blank=True, null=True, verbose_name="Ausgezahlt am")
    export_reference = models.CharField(max_length=100, blank=True, verbose_name="Export-Referenz")
    export_date = models.DateTimeField(blank=True, null=True, verbose_name="Export-Datum")
    created_by = models.ForeignKey(
        SessionUser,
        on_delete=models.SET_NULL,
        blank=True,
        null=True,
        related_name="created_monthly_allowances",
        verbose_name="Erstellt von",
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "session_monthly_allowances"
        verbose_name = "Monats-Pauschale"
        verbose_name_plural = "Monats-Pauschalen"
        constraints = [
            models.UniqueConstraint(fields=["person", "rate", "period"], name="uniq_session_monthly_allowance")
        ]
        ordering = ["-period", "created_at"]  # Namen verschlüsselt (#1695)

    def __str__(self):
        return f"{self.person.display_name}: {self.rate.name} {self.period:%m/%Y}"


class SessionExportCounter(models.Model):
    """
    Laufende Nummer der SEPA-Export-Referenzen (``SG-JJJJ-NNNN``) je Mandant und Jahr (Issue #428).

    Ein gemeinsamer Zähler für Sitzungsgeld und Monatspauschalen. Vergeben wird nur unter Sperre
    dieser Zeile (``allowance_service.next_export_reference``); der Stand steigt nur.
    """

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    tenant = models.ForeignKey(
        SessionTenant,
        on_delete=models.CASCADE,
        related_name="export_counters",
        verbose_name="Mandant",
    )
    year = models.PositiveSmallIntegerField(verbose_name="Jahr")
    value = models.PositiveIntegerField(default=0, verbose_name="Zuletzt vergeben")
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "session_export_counters"
        verbose_name = "Zählerstand Export-Referenz"
        verbose_name_plural = "Zählerstände Export-Referenz"
        constraints = [
            models.UniqueConstraint(fields=["tenant", "year"], name="uniq_session_export_counter_year"),
        ]

    def __str__(self):
        return f"{self.tenant} {self.year}: {self.value}"


# =============================================================================
# ENDGERÄTE FÜR DIE DIGITALE RATSARBEIT
# =============================================================================


class SessionDevice(Mandantenbezug, models.Model):
    """
    Endgerät für die digitale Ratsarbeit (z. B. iPad), das die Verwaltung
    an Mandatsträger ausgibt. Ausgabe/Rückgabe werden dokumentiert
    (Übergabeprotokoll als PDF, Historie in SessionDeviceLog).
    """

    #: Weg zum Mandanten für die verschlüsselten Felder (apps/common/feldverschluesselung.py)
    mandanten_pfad = "tenant"

    STATUS_CHOICES = [
        ("in_stock", "Im Bestand"),
        ("issued", "Ausgegeben"),
        ("defect", "Defekt"),
        ("retired", "Ausgemustert"),
    ]

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    tenant = models.ForeignKey(
        SessionTenant,
        on_delete=models.CASCADE,
        related_name="devices",
        verbose_name="Mandant",
    )
    label = VerschluesseltesTextfeld(
        max_length=200, verbose_name="Bezeichnung", help_text="z. B. iPad 10. Gen, 64 GB", einzeilig=True
    )
    serial_number = VerschluesseltesTextfeld(max_length=100, blank=True, verbose_name="Seriennummer", einzeilig=True)
    inventory_number = VerschluesseltesTextfeld(
        max_length=100, blank=True, verbose_name="Inventarnummer", einzeilig=True
    )
    accessories = VerschluesseltesTextfeld(
        max_length=300, blank=True, verbose_name="Zubehör", help_text="z. B. Hülle, Tastatur, Netzteil", einzeilig=True
    )
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default="in_stock", verbose_name="Status")
    issued_to = models.ForeignKey(
        SessionPerson,
        on_delete=models.SET_NULL,
        blank=True,
        null=True,
        related_name="devices",
        verbose_name="Ausgegeben an",
    )
    issued_at = models.DateTimeField(blank=True, null=True, verbose_name="Ausgegeben am")
    note = VerschluesseltesTextfeld(blank=True, verbose_name="Notiz")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "session_devices"
        verbose_name = "Endgerät"
        verbose_name_plural = "Endgeräte"
        ordering = ["created_at"]

    def __str__(self):
        return f"{self.label} ({self.inventory_number or self.serial_number or 'ohne Nr.'})"


class SessionDeviceLog(Mandantenbezug, models.Model):
    """Historie eines Endgeräts (Ausgabe, Rückgabe, Defekt, Vermerke)."""

    #: Weg zum Mandanten für die verschlüsselten Felder (apps/common/feldverschluesselung.py)
    mandanten_pfad = "device__tenant"

    ACTION_CHOICES = [
        ("created", "Angelegt"),
        ("issued", "Ausgegeben"),
        ("returned", "Zurückgenommen"),
        ("defect", "Defekt gemeldet"),
        ("retired", "Ausgemustert"),
        ("note", "Vermerk"),
    ]

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    device = models.ForeignKey(
        SessionDevice,
        on_delete=models.CASCADE,
        related_name="logs",
        verbose_name="Endgerät",
    )
    action = models.CharField(max_length=20, choices=ACTION_CHOICES, verbose_name="Aktion")
    person = models.ForeignKey(
        SessionPerson,
        on_delete=models.SET_NULL,
        blank=True,
        null=True,
        related_name="device_logs",
        verbose_name="Person",
    )
    note = VerschluesseltesTextfeld(blank=True, verbose_name="Vermerk")
    created_by = models.ForeignKey(
        SessionUser,
        on_delete=models.SET_NULL,
        blank=True,
        null=True,
        related_name="device_logs",
        verbose_name="Erfasst von",
    )
    created_at = models.DateTimeField(auto_now_add=True, verbose_name="Zeitpunkt")

    class Meta:
        db_table = "session_device_logs"
        verbose_name = "Geräte-Historie"
        verbose_name_plural = "Geräte-Historien"
        ordering = ["-created_at"]

    def __str__(self):
        return f"{self.device}: {self.get_action_display()}"


class SessionDeviceGrant(Mandantenbezug, models.Model):
    """
    Einmaliger Endgeräte-Zuschuss für die digitale Ratsarbeit
    (Alternative zur Geräteausgabe, z. B. 300–500 € je Mandatsträger
    laut Ratsbeschluss).
    """

    #: Weg zum Mandanten für die verschlüsselten Felder (apps/common/feldverschluesselung.py)
    mandanten_pfad = "tenant"

    STATUS_CHOICES = [
        ("pending", "Ausstehend"),
        ("approved", "Genehmigt"),
        ("paid", "Ausgezahlt"),
        ("cancelled", "Storniert"),
    ]

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    tenant = models.ForeignKey(
        SessionTenant,
        on_delete=models.CASCADE,
        related_name="device_grants",
        verbose_name="Mandant",
    )
    person = models.ForeignKey(
        SessionPerson,
        on_delete=models.CASCADE,
        related_name="device_grants",
        verbose_name="Person",
    )
    amount = models.DecimalField(max_digits=8, decimal_places=2, verbose_name="Betrag")
    note = VerschluesseltesTextfeld(blank=True, verbose_name="Vermerk", help_text="z. B. Ratsbeschluss, Beleg")
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default="pending", verbose_name="Status")
    approved_by = models.ForeignKey(
        SessionUser,
        on_delete=models.SET_NULL,
        blank=True,
        null=True,
        related_name="approved_device_grants",
        verbose_name="Genehmigt von",
    )
    approved_at = models.DateTimeField(blank=True, null=True, verbose_name="Genehmigt am")
    paid_at = models.DateTimeField(blank=True, null=True, verbose_name="Ausgezahlt am")
    created_by = models.ForeignKey(
        SessionUser,
        on_delete=models.SET_NULL,
        blank=True,
        null=True,
        related_name="created_device_grants",
        verbose_name="Erstellt von",
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "session_device_grants"
        verbose_name = "Endgeräte-Zuschuss"
        verbose_name_plural = "Endgeräte-Zuschüsse"
        ordering = ["-created_at"]

    def __str__(self):
        return f"{self.person.display_name}: {self.amount} €"


# =============================================================================
# DIGITALE ABSTIMMUNG UND UMLAUFBESCHLÜSSE (Issue #41)
# =============================================================================


class SessionVote(models.Model):
    """
    Einzelstimme eines Mitglieds zu einem TOP (Issue #41).

    Wird bei namentlicher bzw. offener Einzelabstimmung erfasst. „Befangen"
    dokumentiert das Mitwirkungsverbot nach Gemeindeordnung — die Person
    zählt nicht zur Abstimmung. Bei geheimer Abstimmung werden keine
    Einzelstimmen gespeichert (nur Befangenheits-Vermerke).
    """

    VOTE_CHOICES = [
        ("yes", "Ja"),
        ("no", "Nein"),
        ("abstain", "Enthaltung"),
        ("excluded", "Befangen (Mitwirkungsverbot)"),
        ("not_participating", "Nicht teilgenommen"),
    ]
    # Stimmen, die in die Summenzählung eingehen
    COUNTED_VOTES = ("yes", "no", "abstain")

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    agenda_item = models.ForeignKey(
        SessionAgendaItem,
        on_delete=models.CASCADE,
        related_name="votes",
        verbose_name="Tagesordnungspunkt",
    )
    person = models.ForeignKey(
        SessionPerson,
        on_delete=models.CASCADE,
        related_name="votes",
        verbose_name="Person",
    )
    vote = models.CharField(max_length=20, choices=VOTE_CHOICES, verbose_name="Stimme")
    recorded_by = models.ForeignKey(
        SessionUser,
        on_delete=models.SET_NULL,
        blank=True,
        null=True,
        related_name="recorded_votes",
        verbose_name="Erfasst von",
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "session_votes"
        verbose_name = "Einzelstimme"
        verbose_name_plural = "Einzelstimmen"
        constraints = [models.UniqueConstraint(fields=["agenda_item", "person"], name="uniq_session_vote")]
        ordering = ["created_at"]  # Namen verschlüsselt (#1695)

    def __str__(self):
        return f"{self.person.display_name}: {self.get_vote_display()}"

    def save(self, *args: Any, **kwargs: Any) -> None:
        """Namentliche Stimmen sind nach der Genehmigung der Niederschrift gesperrt (Issue #318)."""
        from apps.session.services import protocol_lock

        protocol_lock.guard_vote(self)
        super().save(*args, **kwargs)

    def delete(self, *args: Any, **kwargs: Any) -> Any:
        from apps.session.services import protocol_lock

        protocol_lock.guard_vote(self)
        return super().delete(*args, **kwargs)


class SessionCircularResolution(Mandantenbezug, models.Model):
    """
    Umlaufbeschluss (Issue #41): Beschlussfassung im schriftlichen Verfahren
    ohne Sitzung. Der Sitzungsdienst erfasst die Rückläufe der Mitglieder
    und stellt das Ergebnis fest.
    """

    #: Weg zum Mandanten für die verschlüsselten Felder (apps/common/feldverschluesselung.py)
    mandanten_pfad = "tenant"

    STATUS_CHOICES = [
        ("open", "Im Umlauf"),
        ("adopted", "Angenommen"),
        ("rejected", "Abgelehnt"),
        ("cancelled", "Abgebrochen"),
    ]

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    tenant = models.ForeignKey(
        SessionTenant,
        on_delete=models.CASCADE,
        related_name="circular_resolutions",
        verbose_name="Mandant",
    )
    organization = models.ForeignKey(
        SessionOrganization,
        on_delete=models.CASCADE,
        related_name="circular_resolutions",
        verbose_name="Gremium",
    )
    reference = models.CharField(max_length=50, blank=True, verbose_name="Umlauf-Nr.", help_text="z. B. U/2026/0001")
    title = VerschluesseltesTextfeld(max_length=500, verbose_name="Betreff", einzeilig=True)
    resolution_text = VerschluesseltesTextfeld(verbose_name="Beschlussvorschlag")
    paper = models.ForeignKey(
        "SessionPaper",
        on_delete=models.SET_NULL,
        blank=True,
        null=True,
        related_name="circular_resolutions",
        verbose_name="Vorlage",
    )
    deadline = models.DateField(verbose_name="Rückmeldefrist")
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default="open", verbose_name="Status")
    result_note = VerschluesseltesTextfeld(blank=True, verbose_name="Ergebnisvermerk")
    is_public = models.BooleanField(default=True, verbose_name="Öffentlich")
    created_by = models.ForeignKey(
        SessionUser,
        on_delete=models.SET_NULL,
        blank=True,
        null=True,
        related_name="circular_resolutions",
        verbose_name="Angelegt von",
    )
    decided_at = models.DateTimeField(blank=True, null=True, verbose_name="Ergebnis festgestellt am")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "session_circular_resolutions"
        verbose_name = "Umlaufbeschluss"
        verbose_name_plural = "Umlaufbeschlüsse"
        ordering = ["-created_at"]

    def __str__(self):
        return f"{self.reference or 'Umlauf'}: {self.title}"

    @property
    def is_overdue(self) -> bool:
        return self.status == "open" and self.deadline < timezone.localdate()


class SessionCircularVote(models.Model):
    """Rücklauf eines Mitglieds zu einem Umlaufbeschluss (Issue #41)."""

    #: Weg zum Mandanten (apps/common/mandanten.py)
    mandanten_pfad = "circular__tenant"

    VOTE_CHOICES = [
        ("yes", "Ja"),
        ("no", "Nein"),
        ("abstain", "Enthaltung"),
    ]

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    circular = models.ForeignKey(
        SessionCircularResolution,
        on_delete=models.CASCADE,
        related_name="votes",
        verbose_name="Umlaufbeschluss",
    )
    person = models.ForeignKey(
        SessionPerson,
        on_delete=models.CASCADE,
        related_name="circular_votes",
        verbose_name="Person",
    )
    vote = models.CharField(max_length=20, choices=VOTE_CHOICES, verbose_name="Stimme")
    received_at = models.DateField(verbose_name="Eingegangen am")
    recorded_by = models.ForeignKey(
        SessionUser,
        on_delete=models.SET_NULL,
        blank=True,
        null=True,
        related_name="recorded_circular_votes",
        verbose_name="Erfasst von",
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "session_circular_votes"
        verbose_name = "Umlauf-Rücklauf"
        verbose_name_plural = "Umlauf-Rückläufe"
        constraints = [models.UniqueConstraint(fields=["circular", "person"], name="uniq_session_circular_vote")]
        ordering = ["created_at"]  # Namen verschlüsselt (#1695)

    def __str__(self):
        return f"{self.person.display_name}: {self.get_vote_display()}"


# =============================================================================
# ÄMTERSTRUKTUR UND MITZEICHNUNG (Issue #81)
# =============================================================================


class SessionCosignatureRule(models.Model):
    """
    Standard-Mitzeichnungskette (Issue #81): Welche Ämter müssen eine
    Vorlage welcher Art in welcher Reihenfolge mitzeichnen, bevor sie
    freigegeben werden darf.
    """

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    tenant = models.ForeignKey(
        SessionTenant,
        on_delete=models.CASCADE,
        related_name="cosignature_rules",
        verbose_name="Mandant",
    )
    paper_type = models.CharField(
        max_length=100,
        blank=True,
        choices=VORLAGENARTEN,
        verbose_name="Vorlagenart",
        help_text="Leer = gilt für alle Vorlagenarten",
    )
    department = models.ForeignKey(
        SessionOrganization,
        on_delete=models.CASCADE,
        related_name="cosignature_rules",
        verbose_name="Amt/Fachbereich",
    )
    order = models.PositiveIntegerField(default=0, verbose_name="Reihenfolge")
    only_financial = models.BooleanField(
        default=False,
        verbose_name="Nur bei finanziellen Auswirkungen",
        help_text="z. B. Kämmerei: Mitzeichnung nur, wenn die Vorlage finanzielle Auswirkungen hat",
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "session_cosignature_rules"
        verbose_name = "Mitzeichnungsregel"
        verbose_name_plural = "Mitzeichnungsregeln"
        ordering = ["paper_type", "order"]

    def __str__(self):
        scope = self.get_paper_type_label()
        return f"{self.department.name} ({scope}, Position {self.order})"

    def get_paper_type_label(self) -> str:
        if not self.paper_type:
            return "alle Vorlagenarten"
        return dict(VORLAGENARTEN).get(self.paper_type, self.paper_type)


class SessionCosignature(Mandantenbezug, models.Model):
    """
    Mitzeichnungsstation einer konkreten Vorlage (Issue #81).

    Wird beim Vorlegen zur Freigabe aus den Mitzeichnungsregeln erzeugt.
    Die Freigabe der Vorlage ist erst möglich, wenn alle Stationen
    mitgezeichnet haben; eine Zurückweisung wirft die Vorlage zurück in
    den Entwurf.
    """

    #: Weg zum Mandanten für die verschlüsselten Felder (apps/common/feldverschluesselung.py)
    mandanten_pfad = "paper__tenant"

    STATUS_CHOICES = [
        ("pending", "Offen"),
        ("signed", "Mitgezeichnet"),
        ("rejected", "Zurückgewiesen"),
    ]

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    paper = models.ForeignKey(
        "SessionPaper",
        on_delete=models.CASCADE,
        related_name="cosignatures",
        verbose_name="Vorlage",
    )
    department = models.ForeignKey(
        SessionOrganization,
        on_delete=models.CASCADE,
        related_name="cosignatures",
        verbose_name="Amt/Fachbereich",
    )
    order = models.PositiveIntegerField(default=0, verbose_name="Reihenfolge")
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default="pending", verbose_name="Status")
    comment = VerschluesseltesTextfeld(blank=True, verbose_name="Kommentar")
    decided_by = models.ForeignKey(
        SessionUser,
        on_delete=models.SET_NULL,
        blank=True,
        null=True,
        related_name="cosignature_decisions",
        verbose_name="Entschieden von",
    )
    decided_at = models.DateTimeField(blank=True, null=True, verbose_name="Entschieden am")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "session_cosignatures"
        verbose_name = "Mitzeichnung"
        verbose_name_plural = "Mitzeichnungen"
        ordering = ["order", "created_at"]

    def __str__(self):
        return f"{self.department.name}: {self.get_status_display()}"


# =============================================================================
# TEXTBAUSTEINE UND STANDARD-TAGESORDNUNGSPUNKTE (Issue #85)
# =============================================================================


class SessionStandardAgendaItem(Mandantenbezug, models.Model):
    """
    Standard-Tagesordnungspunkt (Issue #85).

    Wird beim Anlegen einer Sitzung automatisch in die Tagesordnung
    übernommen — z. B. „Eröffnung der Sitzung", „Genehmigung der
    Niederschrift", „Anfragen und Mitteilungen".
    """

    PLACEMENT_CHOICES = [
        ("start", "Am Anfang"),
        ("end", "Am Ende"),
    ]

    #: Weg zum Mandanten für die verschlüsselten Felder (apps/common/feldverschluesselung.py)
    mandanten_pfad = "tenant"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    tenant = models.ForeignKey(
        SessionTenant,
        on_delete=models.CASCADE,
        related_name="standard_agenda_items",
        verbose_name="Mandant",
    )
    organization = models.ForeignKey(
        SessionOrganization,
        on_delete=models.CASCADE,
        blank=True,
        null=True,
        related_name="standard_agenda_items",
        verbose_name="Gremium",
        help_text="Leer = gilt für alle Gremien",
    )
    name = VerschluesseltesTextfeld(max_length=500, verbose_name="Betreff", einzeilig=True)
    # Art des TOP, den die Sitzung erhält (Issue #757), z. B. Einwohnerfragestunde
    kind = models.CharField(
        max_length=30,
        choices=[("", "Tagesordnungspunkt"), ("residents_questions", "Einwohnerfragestunde")],
        blank=True,
        default="",
        db_default="",
        verbose_name="Art des Tagesordnungspunkts",
    )
    placement = models.CharField(max_length=10, choices=PLACEMENT_CHOICES, default="start", verbose_name="Position")
    order = models.PositiveIntegerField(default=0, verbose_name="Reihenfolge")
    is_public = models.BooleanField(default=True, verbose_name="Öffentlich")
    is_active = models.BooleanField(default=True, verbose_name="Aktiv")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "session_standard_agenda_items"
        verbose_name = "Standard-Tagesordnungspunkt"
        verbose_name_plural = "Standard-Tagesordnungspunkte"
        ordering = ["placement", "order", "created_at"]  # Betreff verschlüsselt (#1695)

    def __str__(self):
        return self.name


class SessionTextBlock(Mandantenbezug, models.Model):
    """
    Textbaustein (Issue #85) für wiederkehrende Formulierungen in
    Beschlussvorschlägen und Niederschriften. Platzhalter wie {gremium},
    {datum} oder {vorlage} werden beim Einfügen ersetzt.
    """

    #: Weg zum Mandanten für die verschlüsselten Felder (apps/common/feldverschluesselung.py)
    mandanten_pfad = "tenant"

    CATEGORY_CHOICES = [
        ("resolution", "Beschlusstext"),
        ("protocol", "Protokolltext"),
        ("general", "Allgemein"),
    ]

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    tenant = models.ForeignKey(
        SessionTenant,
        on_delete=models.CASCADE,
        related_name="text_blocks",
        verbose_name="Mandant",
    )
    title = VerschluesseltesTextfeld(max_length=200, verbose_name="Titel", einzeilig=True)
    content = VerschluesseltesTextfeld(verbose_name="Text")
    category = models.CharField(max_length=20, choices=CATEGORY_CHOICES, default="general", verbose_name="Kategorie")
    order = models.PositiveIntegerField(default=0, verbose_name="Reihenfolge")
    is_active = models.BooleanField(default=True, verbose_name="Aktiv")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "session_text_blocks"
        verbose_name = "Textbaustein"
        verbose_name_plural = "Textbausteine"
        ordering = ["category", "order", "created_at"]

    def __str__(self):
        return self.title


# =============================================================================
# API TOKEN MODEL
# =============================================================================


class SessionAPIToken(Mandantenbezug, models.Model):
    """
    API Token for secure access to Session API.

    Used by external systems (e.g., Work module) to submit applications
    or access data via API.
    """

    #: Weg zum Mandanten für die verschlüsselten Felder (apps/common/feldverschluesselung.py)
    mandanten_pfad = "tenant"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    tenant = models.ForeignKey(
        SessionTenant,
        on_delete=models.CASCADE,
        related_name="api_tokens",
        verbose_name="Mandant",
    )

    # Token info
    name = VerschluesseltesTextfeld(
        max_length=100,
        verbose_name="Name",
        help_text="Beschreibender Name für den Token",
        einzeilig=True,
    )
    token = models.CharField(
        max_length=64,
        unique=True,
        editable=False,
        verbose_name="Token",
        help_text="SHA-256 Hash des API-Tokens",
    )
    token_prefix = models.CharField(
        max_length=8,
        editable=False,
        verbose_name="Token-Präfix",
        help_text="Die ersten 8 Zeichen des Tokens zur Identifikation",
    )

    # Permissions
    can_submit_applications = models.BooleanField(
        default=True,
        verbose_name="Anträge einreichen",
        help_text="Erlaubt das Einreichen von Anträgen",
    )
    # Lese-Flags: nur Öffentliches. Nichtöffentliche Daten und interne Notizen liefert die API nie an ein
    # Token (api/v1/auth.TOKEN_PERMISSIONS) – auch nicht bei Tokens, die vor dieser Regel angelegt wurden.
    can_read_meetings = models.BooleanField(
        default=True,
        verbose_name="Öffentliche Sitzungen lesen",
        help_text="Erlaubt das Lesen öffentlicher Sitzungsdaten – nie nichtöffentliche Sitzungen oder interne Notizen",
    )
    can_read_papers = models.BooleanField(
        default=True,
        verbose_name="Öffentliche Vorlagen lesen",
        help_text="Erlaubt das Lesen öffentlicher Vorlagen – nie nichtöffentliche Vorlagen oder deren Texte",
    )

    # Rate limiting
    rate_limit_per_minute = models.PositiveIntegerField(
        default=60,
        verbose_name="Rate-Limit pro Minute",
        help_text="Maximale Anzahl von Anfragen pro Minute",
    )

    # IP restrictions (optional)
    allowed_ips = models.TextField(
        blank=True,
        verbose_name="Erlaubte IP-Adressen",
        help_text="Komma-getrennte Liste erlaubter IP-Adressen (leer = alle)",
    )

    # Metadata
    description = VerschluesseltesTextfeld(blank=True, verbose_name="Beschreibung")
    created_by = models.ForeignKey(
        SessionUser,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="created_tokens",
        verbose_name="Erstellt von",
    )
    is_active = models.BooleanField(default=True, verbose_name="Aktiv")
    expires_at = models.DateTimeField(
        null=True,
        blank=True,
        verbose_name="Ablaufdatum",
        help_text="Token läuft zu diesem Zeitpunkt ab (leer = kein Ablauf)",
    )

    # Usage tracking
    last_used_at = models.DateTimeField(null=True, blank=True, verbose_name="Zuletzt verwendet")
    last_used_ip = VerschluesseltesTextfeld(
        null=True, blank=True, verbose_name="Letzte IP-Adresse", einzeilig=True, validators=[validate_ipv46_address]
    )
    usage_count = models.PositiveIntegerField(default=0, verbose_name="Verwendungszähler")

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "session_api_tokens"
        verbose_name = "API-Token"
        verbose_name_plural = "API-Tokens"
        ordering = ["-created_at"]

    def __str__(self):
        return f"{self.name} ({self.token_prefix}...)"

    @classmethod
    def generate_token(cls):
        """Generate a new random API token."""
        import secrets

        return secrets.token_hex(32)  # 64 characters

    @classmethod
    def hash_token(cls, raw_token: str) -> str:
        """Hash a raw token for storage."""
        import hashlib

        return hashlib.sha256(raw_token.encode()).hexdigest()

    @classmethod
    def create_token(cls, tenant: SessionTenant, name: str, **kwargs):
        """Create a new API token. Returns (token_instance, raw_token)."""
        raw_token = cls.generate_token()
        return cls.create_with_token(tenant, name, raw_token, **kwargs), raw_token

    @classmethod
    def create_with_token(cls, tenant: SessionTenant, name: str, raw_token: str, **kwargs):
        """Zugang mit einem vom Aufrufer erzeugten Token (Befehl ``session.api_token.create``); gespeichert wird nur der Hash."""
        return cls.objects.create(
            tenant=tenant,
            name=name,
            token=cls.hash_token(raw_token),
            token_prefix=raw_token[:8],
            **kwargs,
        )

    def is_valid(self) -> bool:
        """Check if token is valid (active and not expired)."""
        if not self.is_active:
            return False
        return not (self.expires_at and self.expires_at < timezone.now())

    def check_ip(self, ip_address: str) -> bool:
        """Check if IP address is allowed."""
        if not self.allowed_ips:
            return True
        allowed = [ip.strip() for ip in self.allowed_ips.split(",")]
        return ip_address in allowed

    def record_usage(self, ip_address: str = None):
        """Record token usage."""
        self.last_used_at = timezone.now()
        # Nur gültige Adressen, normalisiert (früher prüfte das die inet-Spalte; verschlüsselt ist es Text, #1695)
        from apps.common.audit_chain import normalize_ip

        self.last_used_ip = normalize_ip(ip_address)
        self.usage_count += 1
        self.save(update_fields=["last_used_at", "last_used_ip", "usage_count"])


# =============================================================================
# PROTOKOLLDIENST (Aufnahme, Transkript und Entwurf der Niederschrift außerhalb von mandari)
# =============================================================================


class SessionProtokolldienst(EncryptionMixin, models.Model):
    """
    Anbindung eines Mandanten an einen Protokolldienst (``apps/session/protokolldienst``, ``docs/PROTOKOLLDIENST.md``).

    Hinweg: Das Cockpit meldet TOP-Aufruf, Unterbrechung und Abstimmungsergebnis an die Ereignis-Schnittstelle des
    Dienstes (Adresse, API-Schlüssel des Dienstes mit dem Mandantenschlüssel verschlüsselt). Rückweg: Der Dienst
    übergibt Entwürfe je TOP mit einem an den Mandanten gebundenen Dienstkonto (Scope ``niederschrift:vorschlagen``).
    """

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    tenant = models.OneToOneField(
        SessionTenant, on_delete=models.CASCADE, related_name="protokolldienst", verbose_name="Mandant"
    )
    enabled = models.BooleanField(default=False, verbose_name="Eingeschaltet")
    # Adresse verschlüsselt (#1695): Sie verrät, welchen Dienst der Mandant nutzt
    base_url = VerschluesseltesTextfeld(
        max_length=300,
        blank=True,
        verbose_name="Adresse des Protokolldienstes",
        einzeilig=True,
        validators=[URLValidator()],
    )
    api_key_encrypted = EncryptedTextField(blank=True, null=True, verbose_name="API-Schlüssel des Protokolldienstes")
    # Stand der Zustellung (ohne Inhalte): letzter Erfolg, letzter Fehler als Code
    last_delivery_at = models.DateTimeField(blank=True, null=True, verbose_name="Zuletzt zugestellt")
    last_error = models.CharField(max_length=40, blank=True, verbose_name="Letzter Fehler")
    last_error_at = models.DateTimeField(blank=True, null=True, verbose_name="Letzter Fehler am")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "session_protokolldienst"
        verbose_name = "Protokolldienst"
        verbose_name_plural = "Protokolldienste"

    def __str__(self) -> str:
        return f"Protokolldienst {self.tenant}"

    def get_encryption_organization(self) -> SessionTenant:
        return self.tenant

    @property
    def configured(self) -> bool:
        """Eingeschaltet und mit Adresse und Schlüssel: nur dann gehen Meldungen hinaus."""
        return bool(self.enabled and self.base_url and self.api_key_encrypted)


class SessionProtokolldienstMeldung(Mandantenbezug, models.Model):
    """
    Meldung an den Protokolldienst, bis sie zugestellt ist (Postausgang, ``protokolldienst.meldungen``).

    Entsteht in der Transaktion der Aktion im Cockpit; zugestellt wird im Hintergrund (Auftrag
    ``protokolldienst.auftraege.zustellen``). Die Nutzdaten tragen nur öffentliche Angaben: TOP-Nummer, Summen der
    Abstimmung, Ergebnis, Grund einer Pause. Nie Einzelstimmen, Namen oder Texte.
    """

    TOP_AUFGERUFEN = "agenda_item_changed"
    PAUSE_BEGONNEN = "pause_started"
    PAUSE_BEENDET = "pause_ended"
    ABSTIMMUNG = "vote_result"
    KIND_CHOICES = [
        (TOP_AUFGERUFEN, "TOP aufgerufen"),
        (PAUSE_BEGONNEN, "Pause begonnen"),
        (PAUSE_BEENDET, "Pause beendet"),
        (ABSTIMMUNG, "Abstimmungsergebnis"),
    ]
    WARTEND = "wartend"
    ZUGESTELLT = "zugestellt"
    FEHLGESCHLAGEN = "fehlgeschlagen"
    STATUS_CHOICES = [(WARTEND, "Wartend"), (ZUGESTELLT, "Zugestellt"), (FEHLGESCHLAGEN, "Fehlgeschlagen")]

    #: Weg zum Mandanten für die verschlüsselten Nutzdaten (apps/common/feldverschluesselung.py)
    mandanten_pfad = "meeting__tenant"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    meeting = models.ForeignKey(
        SessionMeeting, on_delete=models.CASCADE, related_name="protokolldienst_meldungen", verbose_name="Sitzung"
    )
    agenda_item = models.ForeignKey(
        SessionAgendaItem, on_delete=models.SET_NULL, null=True, blank=True, related_name="+", verbose_name="TOP"
    )
    kind = models.CharField(max_length=30, choices=KIND_CHOICES, verbose_name="Art")
    occurred_at = models.DateTimeField(verbose_name="Zeitpunkt")
    # Bis zur Zustellung verschlüsselt (#1695); gesendet wird der entschlüsselte Inhalt
    payload = VerschluesseltesJSONFeld(default=dict, blank=True, verbose_name="Nutzdaten")
    # Stand nach dieser Meldung, nur intern (wird nicht gesendet): Läuft ein geschützter Teil (nichtöffentlicher TOP,
    # Einwohnerfragestunde)? Damit bleibt die Pause bestehen, bis ein anderer TOP aufgerufen wird, auch über eine
    # Unterbrechung hinweg
    geschuetzt = models.BooleanField(default=False, verbose_name="Geschützter Teil")
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default=WARTEND, verbose_name="Stand")
    attempts = models.PositiveSmallIntegerField(default=0, verbose_name="Versuche")
    error_code = models.CharField(max_length=40, blank=True, verbose_name="Fehler")
    created_at = models.DateTimeField(auto_now_add=True)
    delivered_at = models.DateTimeField(blank=True, null=True, verbose_name="Zugestellt am")

    class Meta:
        db_table = "session_protokolldienst_meldungen"
        verbose_name = "Meldung an den Protokolldienst"
        verbose_name_plural = "Meldungen an den Protokolldienst"
        ordering = ["occurred_at", "created_at"]
        indexes = [models.Index(fields=["meeting", "status"], name="session_pd_meldung_offen_idx")]

    def __str__(self) -> str:
        return f"{self.get_kind_display()} ({self.get_status_display()})"


class SessionNiederschriftVorschlag(EncryptionMixin, models.Model):
    """
    Vorschlag des Protokolldienstes für einen TOP der Niederschrift (Befehl ``session.minutes_draft.propose``).

    Der Vorschlag ändert die Niederschrift nicht. Erst wenn die Protokollführung ihn übernimmt, schreibt Session
    Protokolltext, Beschlusstext und, solange noch keins festgestellt ist, das Abstimmungsergebnis in den TOP
    (``protokolldienst.vorschlaege``). Texte verschlüsselt mit dem Mandantenschlüssel, auch bei öffentlichen TOPs:
    Es sind Entwürfe.
    """

    OFFEN = "offen"
    UEBERNOMMEN = "uebernommen"
    VERWORFEN = "verworfen"
    ERSETZT = "ersetzt"
    STATUS_CHOICES = [
        (OFFEN, "Offen"),
        (UEBERNOMMEN, "Übernommen"),
        (VERWORFEN, "Verworfen"),
        (ERSETZT, "Durch eine neuere Fassung ersetzt"),
    ]

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    meeting = models.ForeignKey(
        SessionMeeting, on_delete=models.CASCADE, related_name="niederschrift_vorschlaege", verbose_name="Sitzung"
    )
    agenda_item = models.ForeignKey(
        SessionAgendaItem, on_delete=models.CASCADE, related_name="niederschrift_vorschlaege", verbose_name="TOP"
    )
    # Herkunft beim Protokolldienst: Kennung des Dokuments und Fassung
    source_document = models.UUIDField(verbose_name="Dokument beim Protokolldienst")
    revision = models.PositiveIntegerField(default=1, verbose_name="Fassung")
    released_at = models.DateTimeField(blank=True, null=True, verbose_name="Beim Protokolldienst freigegeben")
    draft_text_encrypted = EncryptedTextField(blank=True, null=True, verbose_name="Entwurf des Protokolltexts")
    resolution_text_encrypted = EncryptedTextField(blank=True, null=True, verbose_name="Entwurf des Beschlusstexts")
    vote_result = VerschluesseltesTextfeld(
        max_length=50, blank=True, verbose_name="Vorgeschlagenes Ergebnis", einzeilig=True
    )
    votes_yes = models.PositiveIntegerField(blank=True, null=True, verbose_name="Ja")
    votes_no = models.PositiveIntegerField(blank=True, null=True, verbose_name="Nein")
    votes_abstain = models.PositiveIntegerField(blank=True, null=True, verbose_name="Enthaltung")
    unanimous = models.BooleanField(default=False, verbose_name="Einstimmig")
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default=OFFEN, verbose_name="Stand")
    received_at = models.DateTimeField(auto_now_add=True, verbose_name="Eingegangen")
    decided_at = models.DateTimeField(blank=True, null=True, verbose_name="Entschieden am")
    decided_by = models.ForeignKey(
        SessionUser, on_delete=models.SET_NULL, null=True, blank=True, related_name="+", verbose_name="Entschieden von"
    )

    class Meta:
        db_table = "session_niederschrift_vorschlaege"
        verbose_name = "Vorschlag für die Niederschrift"
        verbose_name_plural = "Vorschläge für die Niederschrift"
        ordering = ["agenda_item__order", "agenda_item__number", "-received_at"]
        indexes = [models.Index(fields=["meeting", "status"], name="session_nds_vorschlag_idx")]

    def __str__(self) -> str:
        return f"Vorschlag zu TOP {self.agenda_item.number} (Fassung {self.revision})"

    def get_encryption_organization(self) -> SessionTenant:
        return self.meeting.tenant

    @property
    def has_vote(self) -> bool:
        """Enthält der Vorschlag ein Ergebnis oder Stimmenzahlen?"""
        return bool(self.vote_result) or self.votes_yes is not None


# =============================================================================
# ANMELDEDIENST (Single Sign-on über OpenID Connect oder SAML 2.0 je Mandant, Issue #95, ``apps/session/sso``)
# =============================================================================


class SessionAnmeldedienst(EncryptionMixin, models.Model):
    """
    Anmeldung über den Identitätsdienst der Verwaltung (Entra ID, Keycloak, ADFS, kommunale IdPs), je Mandant.

    Eingeschaltet meldet sich, wer im Mandanten arbeitet, beim Anmeldedienst an. Beim ersten Login entsteht das Konto
    (nur mit einer Domain, die der Mandant erlaubt und der Betrieb bestätigt hat), Rollen kommen aus Gruppen, und Konten,
    die so entstehen, melden sich nur noch dort an: Wer im Anmeldedienst gesperrt ist, kommt nicht mehr hinein. Regeln in
    ``apps.session.sso``.
    """

    OIDC = "oidc"
    SAML = "saml"
    PROTOKOLLE = [(OIDC, "OpenID Connect"), (SAML, "SAML 2.0")]

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    tenant = models.OneToOneField(
        SessionTenant, on_delete=models.CASCADE, related_name="anmeldedienst", verbose_name="Mandant"
    )
    enabled = models.BooleanField(default=False, db_default=False, verbose_name="Eingeschaltet")
    protocol = models.CharField(max_length=10, choices=PROTOKOLLE, default=OIDC, verbose_name="Verfahren")
    display_name = models.CharField(
        max_length=100, default="Anmeldedienst der Verwaltung", verbose_name="Name auf dem Anmeldeknopf"
    )
    # OpenID Connect
    oidc_issuer = models.URLField(max_length=300, blank=True, verbose_name="Aussteller (Issuer)")
    oidc_client_id = models.CharField(max_length=255, blank=True, verbose_name="Client-ID")
    oidc_client_secret_encrypted = EncryptedTextField(blank=True, null=True, verbose_name="Client-Secret")
    oidc_scopes = models.CharField(max_length=300, default="openid email profile", verbose_name="Scopes")
    # SAML 2.0: Metadaten des Identitätsdienstes (abgerufen oder eingefügt)
    saml_metadata_url = models.URLField(max_length=500, blank=True, verbose_name="Adresse der Metadaten")
    saml_metadata = models.TextField(blank=True, verbose_name="Metadaten des Identitätsdienstes (XML)")
    saml_idp_entity_id = models.CharField(max_length=500, blank=True, verbose_name="Kennung des Identitätsdienstes")
    # Angaben aus dem Anmeldedienst
    email_attribute = models.CharField(max_length=200, default="email", verbose_name="Angabe für die E-Mail-Adresse")
    groups_attribute = models.CharField(max_length=200, default="groups", verbose_name="Angabe für die Gruppen")
    allowed_domains = models.JSONField(default=list, blank=True, verbose_name="Erlaubte E-Mail-Domains")
    #: Vom Betrieb bestätigt, dass die Domain zur Verwaltung gehört (Admin); nur bestätigte Domains gelten
    confirmed_domains = models.JSONField(
        default=list,
        blank=True,
        verbose_name="Vom Betrieb bestätigte Domains",
        help_text="Nur Domains, die nachweislich zu dieser Verwaltung gehören. Eine Domain gilt erst, wenn sie hier steht.",
    )
    create_accounts = models.BooleanField(default=True, verbose_name="Konten beim ersten Login anlegen")
    #: [{"gruppe": "<Name im Anmeldedienst>", "rolle": "<Kennung der SessionRole>"}, …]
    group_roles = models.JSONField(default=list, blank=True, verbose_name="Rollen aus Gruppen")
    default_role = models.ForeignKey(
        SessionRole,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="+",
        verbose_name="Rolle ohne passende Gruppe",
    )
    # Zweiter Faktor: nur mit ausdrücklicher Einstellung und bestätigter Mehr-Faktor-Anmeldung beim Anmeldedienst
    mfa_from_idp = models.BooleanField(
        default=False, db_default=False, verbose_name="Mehr-Faktor-Anmeldung des Anmeldedienstes anerkennen"
    )
    mfa_values = models.JSONField(
        default=list, blank=True, verbose_name="Werte, die eine Mehr-Faktor-Anmeldung belegen"
    )
    max_session_hours = models.PositiveSmallIntegerField(
        default=10, verbose_name="Höchstdauer einer Anmeldung (Stunden)"
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "session_anmeldedienst"
        verbose_name = "Anmeldedienst (Single Sign-on)"
        verbose_name_plural = "Anmeldedienste (Single Sign-on)"

    def __str__(self) -> str:
        return f"Anmeldedienst {self.tenant}"

    def get_encryption_organization(self) -> SessionTenant:
        return self.tenant


class SessionSsoKonto(models.Model):
    """
    Verknüpfung einer Kennung beim Anmeldedienst (``sub`` bzw. NameID) mit einem Konto, je Mandant (Issue #95).

    Nur über diese Verknüpfung findet der Anmeldedienst ein Konto wieder, nie über die E-Mail-Adresse allein. Ein so
    verknüpftes Konto meldet sich nur über den Anmeldedienst an, solange er eingeschaltet ist. ``roles`` merkt sich
    die Rollen, die der Anmeldedienst vergeben hat; nur sie nimmt er beim nächsten Login wieder weg.
    """

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    tenant = models.ForeignKey(
        SessionTenant, on_delete=models.CASCADE, related_name="sso_konten", verbose_name="Mandant"
    )
    issuer = models.CharField(max_length=500, verbose_name="Aussteller")
    subject = models.CharField(max_length=255, verbose_name="Kennung beim Anmeldedienst")
    user = models.ForeignKey(
        settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="sso_konten", verbose_name="Konto"
    )
    roles = models.JSONField(default=list, blank=True, verbose_name="Rollen vom Anmeldedienst")
    created_at = models.DateTimeField(auto_now_add=True)
    last_login_at = models.DateTimeField(null=True, blank=True, verbose_name="Zuletzt angemeldet")

    class Meta:
        db_table = "session_sso_konto"
        verbose_name = "Konto beim Anmeldedienst"
        verbose_name_plural = "Konten beim Anmeldedienst"
        constraints = [
            models.UniqueConstraint(fields=["tenant", "issuer", "subject"], name="session_sso_konto_eindeutig"),
        ]
        indexes = [models.Index(fields=["user", "tenant"], name="session_sso_konto_person")]

    def __str__(self) -> str:
        return f"{self.user} bei {self.tenant}"


# =============================================================================
# ABLAGE UND DMS (Issue #154, Phasenmodell: apps/session/ablage)
# =============================================================================

#: Akten entstehen automatisch je Vorlage, Sitzung und Gremium; Ordner legt die Verwaltung frei an
AKTE_VORGANG = "vorgang"
AKTE_SITZUNG = "sitzung"
AKTE_GREMIUM = "gremium"
AKTE_ORDNER = "ordner"
AKTENARTEN: list[tuple[str, str]] = [
    (AKTE_VORGANG, "Vorgangsakte"),
    (AKTE_SITZUNG, "Sitzungsakte"),
    (AKTE_GREMIUM, "Gremienakte"),
    (AKTE_ORDNER, "Ordner"),
]
#: Aussonderung nach Ablauf der Aufbewahrungsfrist (Bewertung des Archivs in xdomea)
AUSSONDERUNG: list[tuple[str, str]] = [
    ("bewerten", "Archiv bewertet"),
    ("archivieren", "Archivwürdig"),
    ("vernichten", "Vernichten"),
]


class SessionAktenplanEintrag(Mandantenbezug, models.Model):
    """
    Eintrag im Aktenplan eines Mandanten (Issue #154): Kennzeichen, Titel, Aufbewahrungsfrist und Aussonderung.

    Welche Akte unter welchem Eintrag steht, folgt aus den Zuordnungsregeln (``SessionAktenplanRegel``), solange
    niemand die Akte von Hand zuordnet (``ablage.akten.aktenplan``). Das Aktenzeichen einer Akte ist das Kennzeichen
    ihres Eintrags. Kennzeichen und Titel stehen verschlüsselt wie jeder Text eines Mandanten; deshalb sortiert und
    prüft Session sie in Python (``ablage.akten.aktenplan``, eindeutiges Kennzeichen unter einer Sperre je Mandant).
    """

    mandanten_pfad = "tenant"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    tenant = models.ForeignKey(
        SessionTenant, on_delete=models.CASCADE, related_name="aktenplan", verbose_name="Mandant"
    )
    kennzeichen = VerschluesseltesTextfeld(
        max_length=40, verbose_name="Kennzeichen", help_text="z. B. 022.30", einzeilig=True
    )
    titel = VerschluesseltesTextfeld(max_length=200, verbose_name="Titel", einzeilig=True)
    aufbewahrung_jahre = models.PositiveSmallIntegerField(null=True, blank=True, verbose_name="Aufbewahrung (Jahre)")
    aussonderung = models.CharField(
        max_length=20, choices=AUSSONDERUNG, default="bewerten", verbose_name="Nach Ablauf der Frist"
    )
    is_active = models.BooleanField(default=True, verbose_name="Aktiv")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "session_aktenplan"
        verbose_name = "Eintrag im Aktenplan"
        verbose_name_plural = "Aktenplan"
        ordering = ["created_at"]

    def __str__(self) -> str:
        return f"{self.kennzeichen} {self.titel}"


class SessionAktenplanRegel(models.Model):
    """
    Zuordnungsregel (Issue #154): Akten einer Art, wahlweise nur einer Vorlagenart oder eines Gremiums, stehen unter
    einem Eintrag des Aktenplans. Die genaueste Regel gewinnt (Vorlagenart und Gremium vor einem von beiden vor
    keinem); ``ablage.akten.passende_regel``.
    """

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    tenant = models.ForeignKey(
        SessionTenant, on_delete=models.CASCADE, related_name="aktenplan_regeln", verbose_name="Mandant"
    )
    eintrag = models.ForeignKey(
        SessionAktenplanEintrag, on_delete=models.CASCADE, related_name="regeln", verbose_name="Eintrag im Aktenplan"
    )
    aktenart = models.CharField(max_length=20, choices=AKTENARTEN[:3], default=AKTE_VORGANG, verbose_name="Akten")
    #: Nur Vorgangsakten: Grundart der Vorlage (``SessionPaper.paper_type``); leer: jede
    paper_type = models.CharField(
        max_length=100, choices=VORLAGENARTEN, blank=True, default="", verbose_name="Vorlagenart"
    )
    #: Vorgangsakte: federführendes Gremium; Sitzungsakte: Gremium der Sitzung; Gremienakte: das Gremium; leer: jedes
    organization = models.ForeignKey(
        SessionOrganization,
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name="aktenplan_regeln",
        verbose_name="Gremium",
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        db_table = "session_aktenplan_regeln"
        verbose_name = "Zuordnungsregel"
        verbose_name_plural = "Zuordnungsregeln"
        ordering = ["aktenart", "created_at"]
        # Je Angabe nur eine Regel; ohne Gremium gesondert, weil NULL in einer Eindeutigkeit nie gleich ist
        constraints = [
            models.UniqueConstraint(
                fields=["tenant", "aktenart", "paper_type", "organization"],
                condition=models.Q(organization__isnull=False),
                name="uniq_session_aktenplan_regel_gremium",
            ),
            models.UniqueConstraint(
                fields=["tenant", "aktenart", "paper_type"],
                condition=models.Q(organization__isnull=True),
                name="uniq_session_aktenplan_regel_ohne_gremium",
            ),
        ]

    def __str__(self) -> str:
        return f"{self.get_aktenart_display()} → {self.eintrag.kennzeichen}"


class SessionAkte(Mandantenbezug, models.Model):
    """
    Akte der Ablage (Issue #154): Vorgangsakte je Vorlage, Sitzungsakte je Sitzung, Gremienakte je Gremium (alle
    automatisch, ``ablage.akten``) und freie Ordner der Verwaltung (Satzungen, Geschäftsordnung, Schriftverkehr).

    Dokumente einer Vorgangs- oder Sitzungsakte sind die Anlagen ihrer Vorlage bzw. Sitzung und ihrer TOPs; Dokumente
    ohne Vorlage, Sitzung oder TOP nennen ihre Akte selbst (``SessionFile.akte``). ``aktenplan`` steht nur bei einer
    Zuordnung von Hand, sonst gilt die Regel. ``dms_kennung`` ist die Kennung der E-Akte im DMS, sobald eine Übergabe
    sie angelegt hat.
    """

    mandanten_pfad = "tenant"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    tenant = models.ForeignKey(SessionTenant, on_delete=models.CASCADE, related_name="akten", verbose_name="Mandant")
    art = models.CharField(max_length=20, choices=AKTENARTEN, verbose_name="Art")
    #: Nur Ordner; die übrigen Akten heißen wie ihre Vorlage, Sitzung oder ihr Gremium
    titel = VerschluesseltesTextfeld(max_length=200, blank=True, verbose_name="Titel", einzeilig=True)
    paper = models.OneToOneField(
        SessionPaper, on_delete=models.CASCADE, null=True, blank=True, related_name="akte", verbose_name="Vorlage"
    )
    meeting = models.OneToOneField(
        SessionMeeting, on_delete=models.CASCADE, null=True, blank=True, related_name="akte", verbose_name="Sitzung"
    )
    organization = models.ForeignKey(
        SessionOrganization,
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name="akten",
        verbose_name="Gremium",
    )
    aktenplan = models.ForeignKey(
        SessionAktenplanEintrag,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="akten",
        verbose_name="Aktenplan (von Hand)",
    )
    aufbewahrung_jahre = models.PositiveSmallIntegerField(null=True, blank=True, verbose_name="Aufbewahrung (Jahre)")
    dms_kennung = VerschluesseltesTextfeld(
        max_length=300, blank=True, default="", verbose_name="Kennung der E-Akte im DMS", einzeilig=True
    )
    dms_adresse = VerschluesseltesTextfeld(max_length=1000, blank=True, verbose_name="Adresse im DMS", einzeilig=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "session_akten"
        verbose_name = "Akte"
        verbose_name_plural = "Akten"
        ordering = ["art", "-created_at"]
        constraints = [
            models.UniqueConstraint(
                fields=["organization"],
                condition=models.Q(art="gremium"),
                name="uniq_session_akte_gremium",
            ),
            models.CheckConstraint(
                condition=(
                    models.Q(art="vorgang", paper__isnull=False, meeting__isnull=True, organization__isnull=True)
                    | models.Q(art="sitzung", meeting__isnull=False, paper__isnull=True, organization__isnull=True)
                    | models.Q(art="gremium", organization__isnull=False, paper__isnull=True, meeting__isnull=True)
                    | models.Q(art="ordner", paper__isnull=True, meeting__isnull=True, organization__isnull=True)
                ),
                name="session_akte_bezug_passt",
            ),
        ]
        indexes = [models.Index(fields=["tenant", "art"], name="session_akte_art_idx")]

    def __str__(self) -> str:
        return f"{self.get_art_display()} {self.pk}"


#: Zielsystem der Übergabe (Issue #154); leer: kein DMS, mandari bleibt führend. Liefert mandari, übernimmt der
#: Ausgangsadapter ``dms.<ziel>`` der Datendrehscheibe; Adresse und Zugang stehen in dessen Anbindung
#: (``hub_adapter_anbindung``), nicht in Session.
ZIELSYSTEME: list[tuple[str, str]] = [
    ("", "Kein DMS"),
    ("cmis", "CMIS 1.1 (Browser Binding)"),
    ("xdomea", "xdomea-Nachricht über WebDAV"),
    ("datei", "Dateien mit Metadaten-XML über WebDAV"),
    ("abholen", "Das DMS holt über die Schnittstelle ab"),
]
ZEITPUNKTE_VORLAGE: list[tuple[str, str]] = [
    ("freigabe", "Bei Freigabe der Vorlage"),
    ("beschluss", "Nach dem Beschluss"),
    ("aus", "Nicht übergeben"),
]
ZEITPUNKTE_NIEDERSCHRIFT: list[tuple[str, str]] = [
    ("genehmigung", "Bei Genehmigung der Niederschrift"),
    ("aus", "Nicht übergeben"),
]
ZEITPUNKTE_BESCHLUSS: list[tuple[str, str]] = [
    ("beschluss", "Bei Beschlussfassung"),
    ("genehmigung", "Mit Genehmigung der Niederschrift"),
    ("aus", "Nicht übergeben"),
]
ZEITPUNKTE_SITZUNG: list[tuple[str, str]] = [
    ("genehmigung", "Mit Genehmigung der Niederschrift"),
    ("ladung", "Beim Versand der Ladung"),
    ("aus", "Nicht übergeben"),
]


class SessionAblageEinstellung(models.Model):
    """
    Fachregeln der Ablage je Mandant (Issue #154, ``ablage.einstellungen``): Zielsystem, Zeitpunkt der Übergabe je
    Dokumentart und Löschfrist der Kopie in mandari (leer: keine).

    Adresse, Ablageort und Zugangsdaten des DMS gehören zur Anbindung des Ausgangsadapters in der Datendrehscheibe
    (``hub.adapters.anbindungen``, verschlüsselt mit dem Hauptschlüssel); Session hält hier nur, wann was wohin geht.
    """

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    tenant = models.OneToOneField(
        SessionTenant, on_delete=models.CASCADE, related_name="ablage_einstellung", verbose_name="Mandant"
    )
    ziel = models.CharField(max_length=20, choices=ZIELSYSTEME, blank=True, default="", verbose_name="Zielsystem")
    zeitpunkt_vorlage = models.CharField(
        max_length=20, choices=ZEITPUNKTE_VORLAGE, default="freigabe", verbose_name="Vorlagen mit Anlagen"
    )
    zeitpunkt_niederschrift = models.CharField(
        max_length=20, choices=ZEITPUNKTE_NIEDERSCHRIFT, default="genehmigung", verbose_name="Niederschriften"
    )
    zeitpunkt_beschluss = models.CharField(
        max_length=20, choices=ZEITPUNKTE_BESCHLUSS, default="beschluss", verbose_name="Beschlussauszüge"
    )
    zeitpunkt_sitzung = models.CharField(
        max_length=20, choices=ZEITPUNKTE_SITZUNG, default="genehmigung", verbose_name="Einladung und Sitzungsanlagen"
    )
    #: Leer: Die Kopie in mandari bleibt (Ratsarbeit, Veröffentlichung)
    kopie_loeschen_monate = models.PositiveSmallIntegerField(
        null=True, blank=True, verbose_name="Kopie in mandari löschen nach (Monaten)"
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        db_table = "session_ablage_einstellung"
        verbose_name = "Einstellung der Ablage"
        verbose_name_plural = "Einstellungen der Ablage"

    def __str__(self) -> str:
        return f"Ablage {self.tenant}"

    @property
    def eingerichtet(self) -> bool:
        """Ein DMS ist angebunden (sonst bleibt mandari führend)."""
        return bool(self.ziel)


class SessionAblageAenderung(models.Model):
    """
    Änderungsprotokoll der Ablage (Issue #154) für den Änderungsfeed der Schnittstelle: welche Akte oder welches
    Dokument sich wann geändert hat oder verschwunden ist, ohne Inhalte. Die Folgenummer (``id``) ist der Stand des
    Feeds; Einträge entstehen in der Transaktion der Änderung (``ablage.aenderungen``).
    """

    AKTE = "akte"
    DOKUMENT = "dokument"
    GEAENDERT = "geaendert"
    GELOESCHT = "geloescht"

    id = models.BigAutoField(primary_key=True)
    tenant = models.ForeignKey(
        SessionTenant, on_delete=models.CASCADE, related_name="ablage_aenderungen", verbose_name="Mandant"
    )
    art = models.CharField(max_length=10, choices=[(AKTE, "Akte"), (DOKUMENT, "Dokument")], verbose_name="Art")
    objekt = models.UUIDField(verbose_name="Kennung")
    aktion = models.CharField(
        max_length=10, choices=[(GEAENDERT, "Geändert"), (GELOESCHT, "Gelöscht")], verbose_name="Aktion"
    )
    zeitpunkt = models.DateTimeField(default=timezone.now, verbose_name="Zeitpunkt")

    class Meta:
        db_table = "session_ablage_aenderungen"
        verbose_name = "Änderung der Ablage"
        verbose_name_plural = "Änderungen der Ablage"
        indexes = [models.Index(fields=["tenant", "id"], name="session_ablage_feed_idx")]

    def __str__(self) -> str:
        return f"{self.art} {self.objekt} {self.aktion}"


#: Anlass einer Übergabe an das DMS (Issue #154, ``ablage.uebergabe``)
UEBERGABE_ANLAESSE: list[tuple[str, str]] = [
    ("freigabe", "Freigabe der Vorlage"),
    ("beschluss", "Beschluss"),
    ("genehmigung", "Genehmigung der Niederschrift"),
    ("ladung", "Versand der Ladung"),
    ("von_hand", "Von Hand"),
]


#: Feste Codes, mit denen das DMS eine Übergabe ablehnt (Sätze für die Oberfläche: ``ablage.uebergabe.GRUENDE``);
#: einen unbekannten Code speichert Session als ``sonstiges``
UEBERGABE_FEHLERCODES: list[tuple[str, str]] = [
    ("ausgeschaltet", "Anbindung ausgeschaltet"),
    ("anmeldung", "Anmeldung abgelehnt"),
    ("abgelehnt", "Anfrage abgelehnt"),
    ("antwort_unlesbar", "Antwort nicht lesbar"),
    ("repository_unbekannt", "Repository unbekannt"),
    ("ordner_fehlt", "Zielordner fehlt"),
    ("inhalt_fehlt", "Inhalt fehlt"),
    ("nur_https", "Nur über https"),
    ("verbindung", "Nicht erreichbar"),
    ("zeitgrenze", "Zeitgrenze überschritten"),
    ("dienstfehler", "Fehler im DMS"),
    ("ueberlastet", "DMS überlastet"),
    ("sonstiges", "Sonstiger Grund"),
]


class SessionAblageUebergabe(Mandantenbezug, models.Model):
    """
    Übergabe an das DMS (Issue #154, Paket 5b, ``ablage.uebergabe``): je Akte und Abschluss eine Zeile mit den
    übergebenen Dokumenten und ihren Fassungen (``dokumente``: Kennung und Fassung je Dokument, keine Inhalte).

    Solange sie läuft, sind die Dokumente schreibgeschützt (``fuehrung = uebergabe``). Den Ausgang meldet der
    Ausgangsadapter der Datendrehscheibe (CMIS, xdomea, Datei) oder beim Abholen das DMS selbst über die Befehle
    ``session.record.confirm_transfer`` (übernommen, mit den Kennungen im DMS) und ``session.record.reject``
    (abgelehnt, mit festem Code; die Dokumente führt wieder mandari). Das ist das Übergabeprotokoll der Akte.
    Dokumentliste und Kennung im DMS stehen verschlüsselt wie jeder Text eines Mandanten.
    """

    mandanten_pfad = "tenant"

    LAEUFT = "laeuft"
    UEBERGEBEN = "uebergeben"
    ABGELEHNT = "abgelehnt"
    STATUS_CHOICES = [(LAEUFT, "Läuft"), (UEBERGEBEN, "Übernommen"), (ABGELEHNT, "Abgelehnt")]

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    tenant = models.ForeignKey(
        SessionTenant, on_delete=models.CASCADE, related_name="ablage_uebergaben", verbose_name="Mandant"
    )
    akte = models.ForeignKey(SessionAkte, on_delete=models.CASCADE, related_name="uebergaben", verbose_name="Akte")
    ziel = models.CharField(max_length=20, choices=ZIELSYSTEME, verbose_name="Zielsystem")
    anlass = models.CharField(max_length=20, choices=UEBERGABE_ANLAESSE, verbose_name="Anlass")
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default=LAEUFT, verbose_name="Stand")
    #: ``[{"file": "<uuid>", "version": 2}, …]``: was übergeben wird, ohne Namen oder Inhalte
    dokumente = VerschluesseltesJSONFeld(default=list, blank=True, verbose_name="Dokumente und Fassungen")
    fehlercode = models.CharField(
        max_length=40, choices=UEBERGABE_FEHLERCODES, blank=True, default="", verbose_name="Fehlercode"
    )
    #: Kennung der E-Akte bzw. des Pakets im Zielsystem, sobald es die Übergabe bestätigt hat
    dms_kennung = VerschluesseltesTextfeld(
        max_length=300, blank=True, default="", verbose_name="Kennung im DMS", einzeilig=True
    )
    angelegt_von = models.ForeignKey(
        SessionUser,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="ablage_uebergaben",
        verbose_name="Ausgelöst von",
    )
    created_at = models.DateTimeField(default=timezone.now, verbose_name="Ausgelöst am")
    abgeschlossen_am = models.DateTimeField(null=True, blank=True, verbose_name="Abgeschlossen am")

    class Meta:
        db_table = "session_ablage_uebergaben"
        verbose_name = "Übergabe an das DMS"
        verbose_name_plural = "Übergaben an das DMS"
        ordering = ["-created_at"]
        indexes = [
            models.Index(fields=["tenant", "-created_at"], name="session_uebergabe_mandant"),
            models.Index(fields=["akte", "-created_at"], name="session_uebergabe_akte"),
        ]

    def __str__(self) -> str:
        return f"Übergabe {self.akte_id} ({self.status})"


class SessionGesamtexport(Mandantenbezug, Exportauftrag):
    """Gesamtexport des Mandanten im Format „mandari-Export 1“ (Issue #1795, ``hub/export``)."""

    #: Weg zum Mandanten für die verschlüsselten Felder (apps/common/feldverschluesselung.py)
    mandanten_pfad = "tenant"
    mandant_feld = "tenant"

    tenant = models.ForeignKey(
        SessionTenant, on_delete=models.CASCADE, related_name="full_exports", verbose_name="Mandant"
    )
    requested_by = models.ForeignKey(
        SessionUser,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="+",
        verbose_name="Angestoßen von",
    )

    class Meta:
        db_table = "session_full_exports"
        verbose_name = "Gesamtexport"
        verbose_name_plural = "Gesamtexporte"
        ordering = ["-created_at"]
        constraints = [
            models.UniqueConstraint(
                fields=["tenant"],
                condition=models.Q(status__in=("pending", "processing")),
                name="session_gesamtexport_ein_laufender",
            )
        ]

    def __str__(self) -> str:
        return f"Gesamtexport ({self.get_status_display()})"

    def melden(self) -> None:
        from .echtzeit import gesamtexport_melden

        gesamtexport_melden(self.tenant_id)

    def vermerken(self, aktion: str) -> None:
        from .services.gesamtexport_service import vermerken

        vermerken(self, aktion)

    def benachrichtigen(self) -> None:
        from .services.gesamtexport_service import benachrichtigen

        benachrichtigen(self)
