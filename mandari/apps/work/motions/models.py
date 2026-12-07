# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Motion/Antrag models for the Work module.

Provides motion management with:
- Customizable motion types per organization
- Templates linked to types
- Letterheads (PDF backgrounds)
- Status workflow
- Version history
- Granular sharing (user, role, organization, party, regional)
- Inline comments
- Document attachments
"""

import hashlib
import json
import logging
import uuid
from collections.abc import Iterable, Iterator
from datetime import datetime, timedelta
from typing import Any

from django.core.validators import validate_email
from django.db import models
from django.db.models import F
from django.utils import timezone

from apps.common.dateiverschluesselung import VerschluesseltesDateifeld
from apps.common.encryption import DecryptionError, EncryptedTextField, EncryptionMixin, TenantEncryption
from apps.common.feldverschluesselung import Mandantenbezug, VerschluesseltesJSONFeld, VerschluesseltesTextfeld
from apps.common.formatting import member_name
from apps.work.files import AttachmentDisplayMixin, letterhead_path, motion_document_path

logger = logging.getLogger(__name__)


class MotionType(Mandantenbezug, models.Model):
    """
    Customizable motion/document type per organization.

    Allows organizations to define their own types like:
    - Antrag (Motion)
    - Anfrage (Inquiry)
    - Stellungnahme (Statement)
    - Pressemitteilung (Press Release)
    - Protokoll (Minutes)
    - etc.
    """

    #: Weg zum Mandanten für die verschlüsselten Felder (apps/common/feldverschluesselung.py)
    mandanten_pfad = "organization"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)

    organization = models.ForeignKey(
        "tenants.Organization",
        on_delete=models.CASCADE,
        related_name="motion_types",
        verbose_name="Organisation",
    )

    name = VerschluesseltesTextfeld(max_length=100, verbose_name="Name", einzeilig=True)
    slug = models.SlugField(max_length=100, verbose_name="Kurzname")
    description = VerschluesseltesTextfeld(blank=True, verbose_name="Beschreibung")

    # Icon and color for UI
    icon = models.CharField(max_length=50, default="file-text", verbose_name="Icon (Lucide)")
    color = models.CharField(max_length=20, default="blue", verbose_name="Farbe")

    # Workflow settings
    requires_approval = models.BooleanField(
        default=True,
        verbose_name="Freigabe erforderlich",
        help_text="Dokument muss vor Einreichung freigegeben werden",
    )
    is_submittable = models.BooleanField(
        default=True, verbose_name="Einreichbar", help_text="Kann offiziell eingereicht werden"
    )

    # Standard-Checkliste: Liste von Strings, wird beim Anlegen eines
    # Dokuments dieses Typs automatisch als Checklisten-Punkte erzeugt.
    default_checklist = VerschluesseltesJSONFeld(
        default=list,
        blank=True,
        verbose_name="Standard-Checkliste",
        help_text="Ein Punkt je Zeile; wird bei neuen Dokumenten dieses Typs angelegt",
    )

    # Status
    is_default = models.BooleanField(default=False, verbose_name="Standard-Typ")
    is_active = models.BooleanField(default=True, verbose_name="Aktiv")
    sort_order = models.IntegerField(default=0, verbose_name="Sortierung")

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = "Dokumenttyp"
        verbose_name_plural = "Dokumenttypen"
        ordering = ["sort_order", "created_at"]
        unique_together = [["organization", "slug"]]

    def __str__(self):
        return self.name


class OrganisationsBriefkoepfe(models.Manager["OrganizationLetterhead"]):
    """Briefköpfe der Organisation ohne das dokumenteigene Briefpapier treu übernommener PDFs (Issue #1600)."""

    def get_queryset(self) -> "models.QuerySet[OrganizationLetterhead]":
        return super().get_queryset().filter(dokument__isnull=True)


class OrganizationLetterhead(Mandantenbezug, models.Model):
    """
    Letterhead for document exports.

    Two kinds:
    - pdf: An uploaded PDF serves as background, content is overlaid.
    - generated: The letterhead is rendered from the organization's
      corporate design (logo, colors) plus the fields below.
    """

    #: Weg zum Mandanten für die verschlüsselten Felder (apps/common/feldverschluesselung.py)
    mandanten_pfad = "organization"

    KIND_CHOICES = [
        ("pdf", "PDF-Datei"),
        ("generated", "Generiert (Corporate Design)"),
    ]

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)

    organization = models.ForeignKey(
        "tenants.Organization",
        on_delete=models.CASCADE,
        related_name="letterheads",
        verbose_name="Organisation",
    )

    name = VerschluesseltesTextfeld(max_length=200, verbose_name="Name", einzeilig=True)
    description = VerschluesseltesTextfeld(blank=True, verbose_name="Beschreibung")

    kind = models.CharField(
        max_length=20,
        choices=KIND_CHOICES,
        default="pdf",
        verbose_name="Art",
        help_text="PDF-Hintergrund oder aus dem Corporate Design generierter Briefkopf",
    )

    # The PDF file (only for kind=pdf)
    pdf_file = VerschluesseltesDateifeld(upload_to=letterhead_path, blank=True, null=True, verbose_name="PDF-Datei")
    # Eingepackter Datenschlüssel der Datei (Issue #1695, apps/common/dateiverschluesselung.py)
    pdf_file_schluessel = models.BinaryField(null=True, blank=True, editable=False)

    # === Generated letterhead (kind=generated) ===
    header_logo_enabled = models.BooleanField(
        default=True,
        verbose_name="Logo anzeigen",
        help_text="Nutzt das Logo der Organisation (bzw. der Parteigruppe)",
    )
    sender_line = VerschluesseltesTextfeld(
        max_length=300,
        blank=True,
        verbose_name="Absenderzeile",
        help_text="Einzeilige Absenderzeile über dem Adressfeld, z. B. „Fraktion XYZ · Rathausplatz 1 · 12345 Stadt“",
        einzeilig=True,
    )
    address_block = VerschluesseltesTextfeld(
        blank=True,
        verbose_name="Absenderblock",
        help_text="Absenderblock rechts oben (mehrzeilig)",
    )
    footer_text = VerschluesseltesTextfeld(
        blank=True,
        verbose_name="Fußzeile",
        help_text="Fußzeile auf jeder Seite, z. B. Kontakt/Bank/Web; Angaben je Zeile mit · trennbar",
    )
    accent_color_enabled = models.BooleanField(
        default=True,
        verbose_name="Akzentfarbe verwenden",
        help_text="Akzentlinie in der Primärfarbe der Organisation",
    )

    # Content positioning (in mm from top-left)
    content_margin_top = models.PositiveIntegerField(
        default=60,
        verbose_name="Abstand oben (mm)",
        help_text="Abstand vom oberen Rand zum Textbereich",
    )
    content_margin_left = models.PositiveIntegerField(default=25, verbose_name="Abstand links (mm)")
    content_margin_right = models.PositiveIntegerField(default=20, verbose_name="Abstand rechts (mm)")
    content_margin_bottom = models.PositiveIntegerField(default=30, verbose_name="Abstand unten (mm)")

    # Font settings
    font_family = VerschluesseltesTextfeld(max_length=100, default="Arial", verbose_name="Schriftart", einzeilig=True)
    font_size = models.PositiveIntegerField(default=11, verbose_name="Schriftgröße (pt)")

    # Status
    is_default = models.BooleanField(default=False, verbose_name="Standard-Briefkopf")
    is_active = models.BooleanField(default=True, verbose_name="Aktiv")

    # Dokumenteigenes Briefpapier aus einem treu übernommenen PDF (Issue #1600): der Hintergrund der Originalseiten
    # (Logos, Kopf, Fuß). Es gehört zu genau einem Dokument und steht in keiner Auswahl der Organisation.
    dokument = models.ForeignKey(
        "Motion",
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name="eigene_briefpapiere",
        verbose_name="Dokument",
    )
    #: Genaue Maße des übernommenen Satzes (Ränder in mm als Gleitkomma, Seitengröße, Grundschrift, Seitenzahl,
    #: Hintergrundseite je Seite); leer bei Briefköpfen der Organisation (``satz.py``)
    satz = VerschluesseltesJSONFeld(default=dict, blank=True, null=True, verbose_name="Satz")

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    #: Briefköpfe der Organisation (Auswahl, Einstellungen); dokumenteigene nur über ``alle`` oder ``motion.letterhead``
    objects = OrganisationsBriefkoepfe()
    alle: "models.Manager[OrganizationLetterhead]" = models.Manager()

    class Meta:
        verbose_name = "Briefkopf"
        verbose_name_plural = "Briefköpfe"
        ordering = ["-is_default", "created_at"]

    def __str__(self):
        return f"{self.name} ({self.organization.name})"

    @property
    def is_generated(self) -> bool:
        """True, wenn der Briefkopf aus dem Corporate Design generiert wird."""
        return self.kind == "generated"


class MotionTemplate(Mandantenbezug, models.Model):
    """
    Template for motions (e.g., official letter format).

    Templates can be linked to specific types and letterheads.
    """

    #: Weg zum Mandanten für die verschlüsselten Felder (apps/common/feldverschluesselung.py)
    mandanten_pfad = "organization"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)

    organization = models.ForeignKey(
        "tenants.Organization",
        on_delete=models.CASCADE,
        related_name="motion_templates",
        verbose_name="Organisation",
    )

    # Link to type (optional - if set, only available for this type)
    motion_type = models.ForeignKey(
        MotionType,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="templates",
        verbose_name="Dokumenttyp",
        help_text="Vorlage nur für diesen Typ verfügbar (leer = alle Typen)",
    )

    # Link to letterhead (optional)
    letterhead = models.ForeignKey(
        OrganizationLetterhead,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="templates",
        verbose_name="Briefkopf",
    )

    name = VerschluesseltesTextfeld(max_length=200, verbose_name="Name", einzeilig=True)
    description = VerschluesseltesTextfeld(blank=True, verbose_name="Beschreibung")

    # Initial content template (HTML/Markdown)
    content_template = VerschluesseltesTextfeld(
        blank=True,
        verbose_name="Inhaltsvorlage",
        help_text="Vorausgefüllter Inhalt für neue Dokumente",
    )

    # Structure hints for AI
    structure_hints = VerschluesseltesTextfeld(
        blank=True,
        verbose_name="Strukturhinweise",
        help_text="Hinweise für die KI-Unterstützung (z.B. Abschnitte, Formatierung)",
    )

    # Signature block
    signature_block = VerschluesseltesTextfeld(blank=True, verbose_name="Signaturblock")

    # Sharing
    is_shared_party = models.BooleanField(default=False, verbose_name="Partei-weit teilen")

    # Status
    is_default = models.BooleanField(default=False, verbose_name="Standard-Vorlage")
    is_active = models.BooleanField(default=True, verbose_name="Aktiv")

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = "Dokumentvorlage"
        verbose_name_plural = "Dokumentvorlagen"
        ordering = ["-is_default", "created_at"]

    def __str__(self):
        type_suffix = f" ({self.motion_type.name})" if self.motion_type else ""
        return f"{self.name}{type_suffix}"


class DocumentFolder(Mandantenbezug, models.Model):
    """
    Ordner für die Dokument-Ablage (Baumstruktur, max. Tiefe 4).

    Bewusst NATIV implementiert statt über ein Fremdsystem (z. B. Nextcloud):
    Die Dokumente sind tenant-spezifisch verschlüsselt und ihre Sichtbarkeit
    hängt am eigenen RBAC-/Share-System — beides würde bei einer externen
    Datei-Ablage brechen. Ordner sind reine Organisations-Struktur: Sie
    steuern für Mitglieder KEINE Sichtbarkeit (die regeln weiterhin
    ausschließlich Motion.visibility und MotionShare). Einzige Ausnahme:
    Gäste können per FolderGuestShare für einen Ordner (rekursiv inkl.
    aller Unterordner) freigegeben werden; die Freigabe umfasst die
    organisationsweiten und die geteilten Dokumente der freigebenden Person,
    private Dokumente nie (Issue #582).

    Ausnahme „Nichtöffentliche Vorgänge“ (``sworn_in_only``, Issue #873): Dokumente in diesem Ordner
    (und darunter) öffnen ausschließlich vereidigte Mitglieder der Organisation – alle Vereidigten,
    unabhängig von gespeicherter Sichtbarkeit, Freigaben, Federführung oder Mitarbeit. Gespeichert werden
    sie als „privat“: Eine ältere Version ohne diese Regel (Rückfall) zeigt sie dann nur Autor:in,
    Federführung und Mitarbeit. Der Ordner wird von Work angelegt, liegt auf der Wurzelebene und lässt sich
    weder umbenennen, verschieben, löschen noch freigeben.
    """

    #: Weg zum Mandanten für die verschlüsselten Felder (apps/common/feldverschluesselung.py)
    mandanten_pfad = "organization"

    MAX_DEPTH = 4

    #: Name des Ordners für nichtöffentliche Unterlagen (Issue #873)
    NON_PUBLIC_NAME = "Nichtöffentliche Vorgänge"

    # Kleine Palette, identisch zu tenants.Topic.COLOR_CHOICES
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

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)

    organization = models.ForeignKey(
        "tenants.Organization",
        on_delete=models.CASCADE,
        related_name="document_folders",
        verbose_name="Organisation",
    )

    name = VerschluesseltesTextfeld(max_length=100, verbose_name="Name", einzeilig=True)

    # Baum: parent=None ist die Wurzelebene ("Alle Dokumente").
    # on_delete=SET_NULL nur als Fallback bei Queryset-Löschungen —
    # DocumentFolder.delete() hängt Unterordner explizit an den Parent um.
    parent = models.ForeignKey(
        "self",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="children",
        verbose_name="Übergeordneter Ordner",
    )

    color = models.CharField(max_length=20, choices=COLOR_CHOICES, blank=True, default="", verbose_name="Farbe")
    position = models.IntegerField(default=0, verbose_name="Sortierung")

    # Nur für vereidigte Mitglieder (Issue #873). Datenbank-Standardwert: Eine ältere Version (Rückfall)
    # legt Ordner ohne diese Spalte an.
    sworn_in_only = models.BooleanField(
        default=False,
        db_default=False,
        editable=False,
        verbose_name="Nur für vereidigte Mitglieder",
    )

    # Wissensbasis der Fraktion (Issue #1488, Schritt 4): Abschnitte der Dokumente in diesem Ordner und darunter dürfen
    # in KI-Entwürfe einfließen (apps.work.ris.wissensbasis). Voreinstellung aus; Datenbank-Standardwert für den Rückfall.
    ki_quelle = models.BooleanField(
        default=False,
        db_default=False,
        editable=False,
        verbose_name="Als Quelle für Entwürfe freigegeben",
    )

    created_by = models.ForeignKey(
        "tenants.Membership",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="created_document_folders",
        verbose_name="Erstellt von",
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = "Dokumentordner"
        verbose_name_plural = "Dokumentordner"
        ordering = ["position", "created_at"]
        constraints = [
            # Eindeutige Namen je Ebene prüft clean(): Der Name ist verschlüsselt (#1695), die Datenbank sähe nur
            # Geheimtext mit zufälliger Nonce
            # Höchstens ein Ordner „Nichtöffentliche Vorgänge“ je Organisation
            models.UniqueConstraint(
                fields=["organization"],
                condition=models.Q(sworn_in_only=True),
                name="uniq_document_folder_sworn_in_only",
            ),
        ]

    def __str__(self):
        return self.name

    def is_sworn_in_only(self) -> bool:
        """Liegt der Ordner (selbst oder über einen übergeordneten Ordner) im Bereich nur für Vereidigte?"""
        node: DocumentFolder | None = self
        depth = 0
        while node is not None and depth <= self.MAX_DEPTH:
            if node.sworn_in_only:
                return True
            node = node.parent
            depth += 1
        return False

    @classmethod
    def visible_to(cls, organization, membership=None):
        """
        Ordner der Organisation; mit ``membership`` ohne „Nichtöffentliche Vorgänge“ (samt Inhalt) für alle, die
        ihn nicht öffnen dürfen (Issue #873). Ordner steuern sonst keine Sichtbarkeit.
        """
        from apps.work.faction.visibility import is_sworn_member

        folders = cls.objects.filter(organization=organization)
        if membership is not None and not is_sworn_member(membership):
            folders = folders.exclude(sworn_in_only_q(""))
        return folders

    @classmethod
    def non_public_folder(cls, organization, created_by=None) -> "DocumentFolder":
        """
        Ordner „Nichtöffentliche Vorgänge“ der Organisation; legt ihn beim ersten Aufruf auf der Wurzelebene an.

        Gibt es auf der Wurzelebene schon einen gewöhnlichen Ordner dieses Namens, bleibt er unverändert
        (seine Dokumente behalten ihre Rechte); der neue Ordner erhält dann einen Zusatz.
        """
        from django.db import IntegrityError, transaction

        existing = cls.objects.filter(organization=organization, sworn_in_only=True).first()
        if existing is not None:
            return existing
        taken = set(cls.objects.filter(organization=organization, parent__isnull=True).values_list("name", flat=True))
        name = cls.NON_PUBLIC_NAME
        counter = 2
        while name in taken:
            name = f"{cls.NON_PUBLIC_NAME} ({counter})"
            counter += 1
        try:
            with transaction.atomic():
                return cls.objects.create(
                    organization=organization,
                    name=name,
                    parent=None,
                    color="amber",
                    position=-1,
                    sworn_in_only=True,
                    created_by=created_by,
                )
        except IntegrityError:
            # Gleichzeitig angelegt: den vorhandenen Ordner verwenden
            return cls.objects.get(organization=organization, sworn_in_only=True)

    def iter_ancestors(self) -> Iterator["DocumentFolder"]:
        """
        Vorfahren vom direkten Parent zur Wurzel. Endet auch, wenn die Elternkette (durch einen Fehler im Bestand)
        einen Zyklus bildet: Kein Ordner kommt zweimal, der Ordner selbst gar nicht.
        """
        seen = {self.pk}
        node = self.parent
        while node is not None and node.pk not in seen:
            seen.add(node.pk)
            yield node
            node = node.parent

    def get_depth(self) -> int:
        """Tiefe im Baum (Ordner auf Wurzelebene = 1)."""
        return 1 + sum(1 for _ in self.iter_ancestors())

    def get_ancestors(self) -> list["DocumentFolder"]:
        """Vorfahren von der Wurzel bis zum direkten Parent (für Breadcrumbs)."""
        ancestors = list(self.iter_ancestors())
        ancestors.reverse()
        return ancestors

    def is_ki_source(self) -> bool:
        """Ist dieser Ordner (direkt oder über einen übergeordneten) als Quelle für KI-Entwürfe freigegeben?"""
        return self.ki_quelle or any(ancestor.ki_quelle for ancestor in self.get_ancestors())

    def is_shared_with_guests(self) -> bool:
        """
        Ist dieser Ordner (direkt oder über einen übergeordneten Ordner) für Gäste oder andere Organisationen
        freigegeben (Issue #582)? Verschieben dorthin ist dann eine Freigabe.
        """
        folder_ids = [self.id, *(ancestor.id for ancestor in self.get_ancestors())]
        return (
            FolderGuestShare.objects.filter(folder_id__in=folder_ids).exists()
            or OrganizationShare.objects.filter(folder_id__in=folder_ids).exists()
        )

    def guest_move_denied(self, new_parent: "DocumentFolder | None", membership) -> str:
        """
        Feste Meldung, wenn das Umhängen unter ``new_parent`` Dokumente dieses Ordners (samt Unterordnern) für
        Gäste öffnen würde, die ``membership`` nicht freigeben darf, sonst ``""``.

        Ordner-Freigaben gelten für alles darunter. Wer einen Ordner unter einen freigegebenen hängt, erweitert
        also den Kreis der Lesenden seiner Dokumente; das darf nur, wer jedes betroffene Dokument freigeben
        darf (``Motion.can_share``), wie beim Verschieben einzelner Dokumente. Geprüft werden nur Freigaben, die
        neu hinzukommen, und nur Dokumente, für die sie gelten (``Motion._folder_share_applies``).
        """
        if new_parent is None:
            return ""
        new_ids = [new_parent.id, *(ancestor.id for ancestor in new_parent.get_ancestors())]
        old_ids = [ancestor.id for ancestor in self.get_ancestors()]
        creators = set(
            FolderGuestShare.objects.filter(folder_id__in=new_ids)
            .exclude(folder_id__in=old_ids)
            .values_list("created_by_id", flat=True)
        )
        # Ordner-Freigaben an andere Organisationen (Issue #582): Person der Freigabe über ihre Mitgliedschaft
        organisationen = OrganizationShare.objects.filter(folder_id__in=new_ids).exclude(folder_id__in=old_ids)
        creators |= set(organisationen.values_list("created_by__user_id", flat=True))
        if not creators:
            return ""
        folder_ids = [self.id, *(folder.id for folder in self.get_descendants())]
        motions = Motion.objects.filter(folder_id__in=folder_ids).exclude(visibility="private")
        for motion in motions.select_related("author", "folder"):
            opens = any(motion._folder_share_applies(created_by_id) for created_by_id in creators)
            if opens and not motion.can_share(membership):
                return GUEST_FOLDER_SUBTREE_DENIED
        return ""

    def get_descendants(self) -> list["DocumentFolder"]:
        """Alle Unterordner (rekursiv); jeder Ordner höchstens einmal, auch bei einem Zyklus im Bestand."""
        result = []
        seen = {self.pk}
        stack = list(self.children.all())
        while stack:
            node = stack.pop()
            if node.pk in seen:
                continue
            seen.add(node.pk)
            result.append(node)
            stack.extend(node.children.all())
        return result

    def save_checked(self, mover=None) -> None:
        """
        Prüfen (``full_clean``) und speichern, Anlagen und Verschiebungen einer Organisation nacheinander.

        Zwei gleichzeitige Verschiebungen (A unter B, B unter A) bestünden sonst beide die Zyklusprüfung, und eine
        Anlage unter einem Ordner, der gleichzeitig tiefer wandert, die Tiefenprüfung. Mit Elternordner werden
        deshalb die Ordner der Organisation gesperrt und der Zielordner danach neu gelesen, damit die Prüfung den
        Stand der anderen Anfrage sieht. Mit ``mover`` (wer einen bestehenden Ordner verschiebt) wird unter der
        Sperre auch geprüft, ob das Umhängen Dokumente für Gäste öffnet, die diese Person nicht freigeben darf
        (``guest_move_denied``): Der Zielordner kann inzwischen unter einen freigegebenen gewandert sein. Wirft
        ``ValidationError`` wie ``full_clean``.
        """
        from django.core.exceptions import ValidationError
        from django.db import transaction

        with transaction.atomic():
            # Die Ordner der Organisation sperren: auch für die oberste Ebene, weil eindeutige Namen je Ebene nur
            # clean() prüft (der Name ist verschlüsselt, #1695), zwei gleichzeitige Anlagen sonst beide durchkämen
            list(
                DocumentFolder.objects.select_for_update()
                .filter(organization_id=self.organization_id)
                .values_list("pk", flat=True)
            )
            if self.parent_id is not None:
                self.parent = DocumentFolder.objects.get(pk=self.parent_id)
                if mover is not None and not self._state.adding:
                    # Am gespeicherten Ordner prüfen: Dieser hier trägt schon den Zielordner, seine Vorfahren wären
                    # die neuen, und jede hinzukommende Freigabe gälte als schon vorhanden
                    stored = DocumentFolder.objects.filter(pk=self.pk).first()
                    if stored is not None and stored.parent_id != self.parent_id:
                        denied = stored.guest_move_denied(self.parent, mover)
                        if denied:
                            raise ValidationError({"parent": denied})
            self.full_clean()
            self.save()

    def get_subtree_height(self) -> int:
        """Höhe des eigenen Teilbaums (nur dieser Ordner = 1); endet auch bei einem Zyklus im Bestand."""
        height = 0
        seen = {self.pk}
        level = [self]
        while level:
            height += 1
            following = []
            for node in level:
                for child in node.children.all():
                    if child.pk not in seen:
                        seen.add(child.pk)
                        following.append(child)
            level = following
        return height

    def clean(self):
        from django.core.exceptions import ValidationError

        # „Nichtöffentliche Vorgänge“ (Issue #873): bleibt auf der Wurzelebene und ohne Unterordner, damit
        # kein Dokument über Ordnerverschiebungen aus dem Bereich nur für Vereidigte herausfällt
        if self.sworn_in_only and self.parent_id is not None:
            raise ValidationError({"parent": "Dieser Ordner bleibt auf der obersten Ebene."})
        if self.parent is not None and self.parent.is_sworn_in_only():
            raise ValidationError({"parent": "In diesem Ordner sind keine Unterordner möglich."})

        if self.parent is not None:
            if self.parent_id == self.id:
                raise ValidationError({"parent": "Ein Ordner kann nicht sein eigener Unterordner sein."})
            if self.parent.organization_id != self.organization_id:
                raise ValidationError({"parent": "Der übergeordnete Ordner gehört zu einer anderen Organisation."})
            # Zyklen verhindern (Ordner in eigenen Unterordner verschieben)
            seen = set()
            node = self.parent
            while node is not None and node.pk not in seen:
                if node.pk == self.pk:
                    raise ValidationError(
                        {"parent": "Ein Ordner kann nicht in einen eigenen Unterordner verschoben werden."}
                    )
                seen.add(node.pk)
                node = node.parent

        # Ein Name je Ebene, wie früher der Datenbank-Constraint (genauer Vergleich); der Name ist verschlüsselt (#1695)
        geschwister = DocumentFolder.objects.filter(organization_id=self.organization_id, parent_id=self.parent_id)
        if self.pk:
            geschwister = geschwister.exclude(pk=self.pk)
        if self.name and self.name in set(geschwister.values_list("name", flat=True)):
            raise ValidationError({"name": "Einen Ordner dieses Namens gibt es hier schon."})

        # Maximale Verschachtelungstiefe (inkl. eigenem Teilbaum beim Verschieben)
        parent_depth = self.parent.get_depth() if self.parent is not None else 0
        subtree_height = self.get_subtree_height() if self.pk else 1
        if parent_depth + subtree_height > self.MAX_DEPTH:
            raise ValidationError(
                {"parent": f"Maximale Verschachtelungstiefe von {self.MAX_DEPTH} Ebenen überschritten."}
            )

    def delete(self, *args, **kwargs):
        """
        Löschen ohne Datenverlust: Dokumente und Unterordner wandern zum
        Parent (bzw. zur Wurzel "Alle Dokumente"). Bewusst KEIN Cascade
        auf Motions.

        Der Ordner „Nichtöffentliche Vorgänge“ lässt sich nicht löschen: Seine Dokumente würden sonst für
        alle Mitglieder sichtbar (Issue #873).
        """
        if self.sworn_in_only:
            raise ValueError("Der Ordner für nichtöffentliche Vorgänge kann nicht gelöscht werden.")
        self.motions.update(folder=self.parent)

        # Unterordner einzeln umhängen; Namenskollisionen auf der
        # Zielebene per Suffix auflösen (unique je Ebene)
        sibling_names = set(
            DocumentFolder.objects.filter(organization=self.organization, parent=self.parent)
            .exclude(pk=self.pk)
            .values_list("name", flat=True)
        )
        for child in self.children.all():
            new_name = child.name
            counter = 2
            while new_name in sibling_names:
                new_name = f"{child.name} ({counter})"
                counter += 1
            sibling_names.add(new_name)
            child.name = new_name
            child.parent = self.parent
            child.save(update_fields=["name", "parent"])

        return super().delete(*args, **kwargs)


class FolderGuestShare(models.Model):
    """
    Ordner-Freigabe an einzelne Nutzer (insbesondere Gäste).

    Die Freigabe gilt für den Ordner UND rekursiv für alle Unterordner
    sowie die enthaltenen Dokumente — auch künftig hinzukommende. Erfasst
    werden organisationsweite Dokumente und geteilte Dokumente der
    freigebenden Person; private Dokumente bleiben privat und lassen sich
    nur einzeln freigeben (Motion._folder_share_applies, Issue #582).
    Die Stufe gilt je Dokument höchstens so weit, wie die freigebende
    Person es selbst darf (Motion._folder_share_level).
    Zugriffs-Checks laufen zentral über Motion.get_guest_share_level()
    bzw. shared_folder_levels(); Views/Consumer prüfen NICHT einzeln.
    """

    LEVEL_CHOICES = [
        ("view", "Lesen"),
        ("comment", "Kommentieren"),
        ("edit", "Bearbeiten"),
    ]

    # Rangfolge für "höchstes Level gewinnt" (direkt vs. geerbt)
    LEVEL_RANK = {"view": 0, "comment": 1, "edit": 2}

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)

    folder = models.ForeignKey(
        DocumentFolder,
        on_delete=models.CASCADE,
        related_name="guest_shares",
        verbose_name="Ordner",
    )
    user = models.ForeignKey(
        "accounts.User",
        on_delete=models.CASCADE,
        related_name="folder_shares",
        verbose_name="Benutzer",
    )
    level = models.CharField(max_length=20, choices=LEVEL_CHOICES, default="view", verbose_name="Berechtigung")
    # Export (PDF/DOCX) und Anhänge für Gäste (Issue #582). Datenbank-Standardwert: Bestehende Freigaben und
    # eine ältere Version (Rückfall) behalten das bisherige Verhalten.
    allow_download = models.BooleanField(
        default=True,
        db_default=True,
        verbose_name="Herunterladen erlauben",
        help_text="Gäste dürfen das Dokument als PDF oder DOCX exportieren und Anhänge herunterladen.",
    )

    created_by = models.ForeignKey(
        "accounts.User",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="created_folder_shares",
        verbose_name="Erstellt von",
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = "Ordner-Freigabe"
        verbose_name_plural = "Ordner-Freigaben"
        ordering = ["-created_at"]
        constraints = [
            models.UniqueConstraint(fields=["folder", "user"], name="uniq_folder_guest_share_per_user"),
        ]

    def __str__(self):
        return f"{self.folder.name} → {self.user} ({self.level})"

    def save(self, *args, **kwargs):
        """„Nichtöffentliche Vorgänge“ lassen sich nicht freigeben – auch nicht an der Oberfläche vorbei (#873)."""
        if self.folder.is_sworn_in_only():
            raise ValueError("Der Ordner für nichtöffentliche Vorgänge kann nicht freigegeben werden.")
        super().save(*args, **kwargs)

    @classmethod
    def shared_folder_levels(cls, user, organization) -> dict:
        """
        Effektive Ordner-Freigaben eines Nutzers in einer Organisation.

        Returns {folder_id: level} für alle direkt freigegebenen Ordner
        UND (rekursiv geerbt) alle deren Unterordner. Bei mehreren
        Freigaben auf einem Pfad gewinnt das höchste Level.
        """
        direct: dict = {}
        # „Nichtöffentliche Vorgänge“ lassen sich nicht freigeben (Issue #873); Altlasten wirken nicht
        qs = cls.objects.filter(user=user, folder__organization=organization).exclude(sworn_in_only_q("folder"))
        for folder_id, level in qs.values_list("folder_id", "level"):
            current = direct.get(folder_id)
            if current is None or cls.LEVEL_RANK.get(level, 0) > cls.LEVEL_RANK.get(current, 0):
                direct[folder_id] = level
        if not direct:
            return {}

        # Baum einmal laden und Level top-down vererben
        children: dict = {}
        for folder_id, parent_id in DocumentFolder.objects.filter(organization=organization).values_list(
            "id", "parent_id"
        ):
            children.setdefault(parent_id, []).append(folder_id)

        levels: dict = {}

        def walk(folder_id, inherited):
            own = direct.get(folder_id)
            effective = inherited
            if own is not None and (effective is None or cls.LEVEL_RANK.get(own, 0) > cls.LEVEL_RANK.get(effective, 0)):
                effective = own
            if effective is not None:
                levels[folder_id] = effective
            for child_id in children.get(folder_id, []):
                walk(child_id, effective)

        for root_id in children.get(None, []):
            walk(root_id, None)
        return levels

    @classmethod
    def shared_folder_scopes(cls, user, organization) -> list[tuple[set, int | None]]:
        """
        Je Ordner-Freigabe eines Nutzers: (IDs des Ordners und aller Unterordner, User-ID der freigebenden Person).

        Grundlage dafür, welche Dokumente eine Ordner-Freigabe umfasst (Motion._folder_share_applies).
        """
        shares = list(
            cls.objects.filter(user=user, folder__organization=organization)
            .exclude(sworn_in_only_q("folder"))
            .values_list("folder_id", "created_by_id")
        )
        if not shares:
            return []
        children: dict = {}
        for folder_id, parent_id in DocumentFolder.objects.filter(organization=organization).values_list(
            "id", "parent_id"
        ):
            children.setdefault(parent_id, []).append(folder_id)

        scopes = []
        for root_id, created_by_id in shares:
            subtree = set()
            stack = [root_id]
            while stack:
                folder_id = stack.pop()
                if folder_id in subtree:
                    continue
                subtree.add(folder_id)
                stack.extend(children.get(folder_id, []))
            scopes.append((subtree, created_by_id))
        return scopes


#: Feste Meldungen zum Ordner „Nichtöffentliche Vorgänge“ (Issue #873)
NON_PUBLIC_MOVE_OUT = "Nichtöffentliche Unterlagen bleiben im Ordner „Nichtöffentliche Vorgänge“."
NON_PUBLIC_MOVE_IN = (
    "Vorhandene Dokumente lassen sich nicht nach „Nichtöffentliche Vorgänge“ verschieben. "
    "Neue Unterlagen dort anlegen oder in der Fraktionssitzung einlesen."
)

#: Verschieben in einen Ordner, der als Quelle für KI-Entwürfe freigegeben ist (Wissensbasis, Issue #1488)
KI_FOLDER_MOVE_DENIED = (
    "Dieser Ordner ist als Quelle für Entwürfe freigegeben. Dorthin verschiebt nur, wer das Dokument freigeben darf."
)

#: Feste Meldungen zu Ordnern, die für Gäste freigegeben sind (Issue #582)
GUEST_FOLDER_MOVE_DENIED = (
    "Dieser Ordner ist für Gäste oder andere Organisationen freigegeben. Dorthin verschiebt nur, wer das Dokument "
    "freigeben darf."
)
GUEST_FOLDER_SUBTREE_DENIED = (
    "Der Zielordner ist für Gäste oder andere Organisationen freigegeben, und dieser Ordner enthält Dokumente, die "
    "Sie nicht freigeben dürfen."
)


def sworn_in_only_q(prefix: str = "folder") -> models.Q:
    """
    Bedingung „liegt im Bereich nur für Vereidigte“ (Issue #873) für Abfragen über ``prefix``.

    ``prefix="folder"`` für Dokumente, ``prefix="motion__folder"`` für Anhänge, ``prefix=""`` für Ordner selbst.
    Prüft den Ordner und seine übergeordneten Ordner bis zur maximalen Tiefe in einer Abfrage (Verknüpfungen
    statt Zusatzabfragen).
    """
    condition = models.Q()
    path = f"{prefix}__" if prefix else ""
    for _ in range(DocumentFolder.MAX_DEPTH):
        condition |= models.Q(**{f"{path}sworn_in_only": True})
        path = f"{path}parent__"
    return condition


def exclude_sworn_in_only(queryset, membership=None, prefix: str = "folder"):
    """
    Dokumente aus „Nichtöffentliche Vorgänge“ entfernen, wenn ``membership`` sie nicht öffnen darf.

    Ohne ``membership`` werden sie immer entfernt – für Verknüpfungen, über die Titel bei anderen Personen
    landen würden (Aufgaben, Redebeiträge, Bezugsanträge).
    """
    from apps.work.faction.visibility import is_sworn_member

    if membership is not None and is_sworn_member(membership):
        return queryset
    return queryset.exclude(sworn_in_only_q(prefix))


class StatusTransitionError(ValueError):
    """Statuswechsel, der in ``Motion.VALID_TRANSITIONS`` nicht vorgesehen ist."""


class Motion(EncryptionMixin, models.Model):
    """
    Motion/Antrag/Anfrage document.

    The main document created by members for submission to councils.
    Always editable - changes are tracked via revisions.
    """

    # Legacy type choices (for backwards compatibility)
    LEGACY_TYPE_CHOICES = [
        ("motion", "Antrag"),
        ("inquiry", "Anfrage"),
        ("statement", "Stellungnahme"),
        ("amendment", "Änderungsantrag"),
    ]

    VISIBILITY_CHOICES = [
        ("private", "Privat"),  # Only the author can see
        ("shared", "Geteilt"),  # Specific people via MotionShare
        ("organization", "Organisation"),  # Everyone in the organization
    ]

    STATUS_CHOICES = [
        ("draft", "Entwurf"),
        ("review", "In Prüfung"),
        ("approved", "Freigegeben"),
        ("submitted", "Eingereicht"),
        ("completed", "Erledigt"),
        ("rejected", "Abgelehnt"),
        ("archived", "Archiviert"),
        ("deleted", "Gelöscht"),
        # Extended workflow statuses
        ("internal_review", "Interne Absprache"),
        ("external_review", "Externe Absprache"),  # Coalition review
        ("at_admin", "Bei Verwaltung"),
        ("on_agenda", "Auf Tagesordnung"),
        # Ergebnis der Beratung (Rückmeldung der Verwaltung, Issue #316)
        ("adopted", "Beschlossen"),
        ("withdrawn", "Zurückgezogen"),
    ]

    # Geführte Pipeline (Reihenfolge für den Status-Tracker in der Übersicht).
    # external_review ist optional und kann übersprungen werden.
    PIPELINE_ORDER = [
        "draft",
        "internal_review",
        "external_review",
        "approved",
        "submitted",
        "at_admin",
        "on_agenda",
        "completed",
    ]

    # Zentrale Übergangsmatrix: Status -> erlaubte Folgestatus.
    # Rücksprünge (z. B. zurück zu draft) sind bewusst erlaubt.
    # Ergebnisse der Beratung (Beschlossen, Erledigt, Abgelehnt, Zurückgezogen) lassen sich zurück
    # auf „Auf Tagesordnung“ setzen: Korrigiert die Verwaltung ein erfasstes Ergebnis, folgt die
    # Rückmeldung über diesen Weg (Issue #316).
    VALID_TRANSITIONS = {
        "draft": ["internal_review", "archived"],
        "internal_review": ["external_review", "approved", "draft", "rejected"],
        "external_review": ["approved", "internal_review", "draft", "rejected"],
        "approved": ["submitted", "internal_review", "draft"],
        "submitted": ["at_admin", "completed", "rejected", "withdrawn", "approved"],
        "at_admin": ["on_agenda", "completed", "rejected", "withdrawn", "submitted"],
        "on_agenda": ["adopted", "completed", "rejected", "withdrawn", "at_admin"],
        "adopted": ["completed", "archived", "on_agenda"],
        "completed": ["archived", "on_agenda"],
        "rejected": ["draft", "archived", "on_agenda"],
        "withdrawn": ["draft", "archived", "on_agenda"],
        "archived": ["draft"],
        # Legacy-Status: Bestandsdokumente können in die neue Pipeline wechseln
        "review": ["internal_review", "draft", "approved", "rejected"],
    }

    # Abgeschlossene Dokumente: keine Fristen-Erinnerungen, nicht „überfällig“
    CLOSED_STATUSES = ("completed", "adopted", "rejected", "withdrawn", "archived", "deleted")

    # Status, in denen der Inhalt bearbeitet werden darf (Status-Sperre).
    # Alle anderen Status frieren die Bearbeitung ein — im HTTP-Editor UND
    # im Live-Kollaborationsmodus. Ausnahme: motions.edit_all (siehe
    # apply_status_lock).
    EDITABLE_STATUSES = ("draft", "review", "internal_review", "external_review")

    EDIT_MODE_CHOICES = [
        ("edit", "Bearbeiten"),
        ("suggest", "Vorschlagen"),
        ("comment", "Nur Kommentieren"),
        ("view", "Nur Ansehen"),
    ]

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)

    organization = models.ForeignKey(
        "tenants.Organization",
        on_delete=models.CASCADE,
        related_name="motions",
        verbose_name="Organisation",
    )

    # Type - can be dynamic (MotionType) or legacy (string)
    document_type = models.ForeignKey(
        MotionType,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="motions",
        verbose_name="Dokumenttyp",
    )
    # Legacy field for backwards compatibility
    motion_type = models.CharField(
        max_length=20,
        choices=LEGACY_TYPE_CHOICES,
        default="motion",
        verbose_name="Typ (legacy)",
        blank=True,
    )

    # Ordner-Ablage: reine Organisations-Struktur, steuert KEINE Sichtbarkeit.
    # null = Wurzelebene "Alle Dokumente".
    folder = models.ForeignKey(
        DocumentFolder,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="motions",
        verbose_name="Ordner",
    )

    title = VerschluesseltesTextfeld(max_length=500, verbose_name="Titel", einzeilig=True)
    summary = VerschluesseltesTextfeld(blank=True, verbose_name="Zusammenfassung", help_text="Öffentliche Kurzfassung")

    # Content (encrypted, stored as HTML from WYSIWYG editor)
    content_encrypted = EncryptedTextField(verbose_name="Inhalt")

    # Status
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default="draft", verbose_name="Status")

    # Default edit mode for collaborators
    default_edit_mode = models.CharField(
        max_length=20,
        choices=EDIT_MODE_CHOICES,
        default="edit",
        verbose_name="Standard-Bearbeitungsmodus",
        help_text="Standard-Modus für neue Mitarbeiter",
    )

    # Template used
    template = models.ForeignKey(
        MotionTemplate,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="motions",
        verbose_name="Vorlage",
    )

    # Letterhead for export
    letterhead = models.ForeignKey(
        OrganizationLetterhead,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="motions",
        verbose_name="Briefkopf",
    )
    #: Wasserzeichen „Entwurf“ quer über jeder Seite, im Editor und im PDF (Befehl ``work.document.set_draft_mark``).
    #: Unabhängig vom Arbeitsstand: Die Person kennzeichnet ein Dokument ausdrücklich als Entwurf.
    draft_mark = models.BooleanField(
        db_default=False,
        default=False,
        verbose_name="Als Entwurf gekennzeichnet",
        help_text="Zeigt quer über jeder Seite das Wasserzeichen „Entwurf“, im Editor und im PDF.",
    )

    # Linkages to OParl
    related_paper = models.ForeignKey(
        "insight_core.OParlPaper",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="work_motions",
        verbose_name="Verknüpfter Vorgang",
        help_text="OParl-Vorlage wenn eingereicht",
    )
    # Bezug (Issue #586): Sitzung im RIS, auf die sich das Dokument bezieht
    related_meeting = models.ForeignKey(
        "insight_core.OParlMeeting",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="work_motions",
        verbose_name="Bezugssitzung",
    )

    # Bezugsantrag (Änderungsantrag zu …): ein Dokument der Organisation oder eine Vorlage des RIS,
    # höchstens eines von beiden (apps.work.motions.references)
    parent_motion = models.ForeignKey(
        "self",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="amendments",
        verbose_name="Bezugsantrag",
    )
    parent_paper = models.ForeignKey(
        "insight_core.OParlPaper",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="work_amendments",
        verbose_name="Bezugsvorlage (RIS)",
    )

    # Zustand des gemeinsamen Editors (Yjs), mit dem Organisationsschlüssel verschlüsselt.
    # Nur über get_yjs_state()/set_yjs_state() lesen und schreiben.
    yjs_document_encrypted = models.BinaryField(
        blank=True,
        null=True,
        editable=False,
        verbose_name="Editor-Zustand (verschlüsselt)",
        help_text="Yjs-Zustand des gemeinsamen Editors, AES-256-GCM mit dem Organisationsschlüssel",
    )
    # Frühere Klartextspalte, siehe get_yjs_state(). Entfällt mit einer Folgeversion.
    yjs_document_legacy = models.BinaryField(
        blank=True,
        null=True,
        editable=False,
        db_column="yjs_document",
        verbose_name="Editor-Zustand (Altbestand)",
    )

    # Visibility (simplified permission system)
    visibility = models.CharField(
        max_length=20,
        choices=VISIBILITY_CHOICES,
        default="private",
        verbose_name="Sichtbarkeit",
        help_text="Wer kann dieses Dokument sehen?",
    )

    # Metadata
    author = models.ForeignKey(
        "tenants.Membership",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="authored_motions",
        verbose_name="Autor",
    )
    # Deprecated: JSON-Tags, ersetzt durch topics (M2M auf tenants.Topic).
    # Wird nur noch für die Datenmigration behalten.
    tags = VerschluesseltesJSONFeld(default=list, blank=True, verbose_name="Tags")

    # Zuständigkeiten
    responsible = models.ForeignKey(
        "tenants.Membership",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="responsible_motions",
        verbose_name="Federführung",
    )
    contributors = models.ManyToManyField(
        "tenants.Membership",
        blank=True,
        related_name="contributing_motions",
        verbose_name="Mitarbeit",
    )

    # Themenkatalog
    topics = models.ManyToManyField(
        "tenants.Topic",
        blank=True,
        related_name="motions",
        verbose_name="Themen",
    )

    # Frist
    due_date = models.DateField(blank=True, null=True, verbose_name="Frist")

    # Stand von Titel, Dokumenttyp und Briefpapier aus dem Editor (#1199): Jeder angenommene Speicher-POST mit einem
    # dieser Felder zählt ihn weiter. Der Editor schickt den Stand mit, von dem er ausgeht; ein überholter Request
    # (nach einer Zeitüberschreitung erst nach dem Wiederholversuch verarbeitet) wird abgelehnt. Nur über
    # services.meta_ueberholt() weiterzählen.
    meta_version = models.PositiveIntegerField(
        db_default=0, default=0, editable=False, verbose_name="Stand der Kopfdaten"
    )

    # Timestamps
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    submitted_at = models.DateTimeField(blank=True, null=True, verbose_name="Eingereicht am")
    # Digitale Einreichung bei der Verwaltung (Issue #40): der im Session-RIS
    # angelegte Antrag; Statuswechsel dort laufen per Signal zurück.
    session_application = models.OneToOneField(
        "session.SessionApplication",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="work_motion",
        verbose_name="Antrag bei der Verwaltung",
    )
    # Zuletzt aus der Rückmeldung der Verwaltung abgeleiteter Status (Issue #316). Der Work-Status
    # folgt der Verwaltung nur, wenn sich dieser Stand ändert – eine Hand-Korrektur der Fraktion
    # (z. B. „Erledigt“) bleibt stehen, bis in Session wieder etwas passiert.
    administration_status = models.CharField(
        max_length=20,
        choices=STATUS_CHOICES,
        blank=True,
        verbose_name="Stand laut Verwaltung",
    )
    deleted_at = models.DateTimeField(
        blank=True,
        null=True,
        verbose_name="Gelöscht am",
        help_text="Zeitpunkt der Löschung (30 Tage Papierkorb)",
    )

    class Meta:
        verbose_name = "Dokument"
        verbose_name_plural = "Dokumente"
        ordering = ["-updated_at"]
        indexes = [
            models.Index(fields=["organization", "status"]),
            models.Index(fields=["organization", "document_type"]),
        ]

    def __str__(self):
        type_name = self.get_type_display()
        return f"{type_name}: {self.title}"

    def get_encryption_organization(self):
        return self.organization

    #: Spalten des Editor-Zustands (für ``only()``/``defer()`` und ``update_fields``)
    YJS_FIELDS = ("yjs_document_encrypted", "yjs_document_legacy")

    def get_yjs_state(self) -> bytes | None:
        """
        Gespeicherter Zustand des gemeinsamen Editors im Klartext oder ``None``.

        Übergang von der früheren Klartextspalte (``yjs_document_legacy``): Diese Version
        schreibt dort beim Speichern ``b""`` als Markierung, die Migration work/0057 ebenso.
        Eine ältere Version (Rückfall) kennt nur diese Spalte:

        - enthält sie Daten, hat eine ältere Version sie nach dem letzten verschlüsselten
          Stand geschrieben – sie sind die jüngeren;
        - ist sie ``NULL`` neben einem verschlüsselten Stand, hat eine ältere Version den
          Zustand verworfen (Speichern ohne Verbindung, Wiederherstellung, #184). Der
          verschlüsselte Stand ist dann veraltet und wird nicht ausgeliefert.

        Nicht lesbar (falscher Schlüssel): ``None``; der Editor baut den Zustand dann aus
        dem gespeicherten Inhalt neu auf.
        """
        legacy = self.yjs_document_legacy
        if legacy:
            return bytes(legacy)
        if legacy is None or not self.yjs_document_encrypted:
            return None
        try:
            return TenantEncryption(self.organization).decrypt_bytes(self.yjs_document_encrypted) or None
        except DecryptionError:
            logger.warning("Editor-Zustand von Dokument %s nicht lesbar, wird neu aufgebaut", self.pk)
            return None

    def set_yjs_state(self, state: bytes | None) -> None:
        """Zustand des gemeinsamen Editors verschlüsselt ablegen; ``None`` verwirft ihn. Erst ``save()`` speichert."""
        if not state:
            self.yjs_document_encrypted = None
            self.yjs_document_legacy = None
            return
        self.yjs_document_encrypted = TenantEncryption(self.organization).encrypt_bytes(state)
        self.yjs_document_legacy = b""

    #: Rangfolge der Zugriffsstufen (access_level)
    ACCESS_RANK = {"none": 0, "view": 1, "comment": 2, "edit": 3, "admin": 4}

    @classmethod
    def visible_to(cls, membership, *, include_deleted=False):
        """
        Queryset der Dokumente, die ein Mitglied sehen darf – Gegenstück zu ``access_level``.

        Einzige Quelle für Dokumentlisten aller Art – Liste, Kacheln, Ordner-Zähler, Dashboard,
        Auswahlfelder, Papierkorb. Enthält genau die Dokumente, für die ``access_level`` nicht
        ``"none"`` liefert (``motions/tests/test_dokument_zugriffsmatrix.py`` prüft das):

        - Mitglieder brauchen ``motions.view``; dann eigene Dokumente, Federführung, Mitarbeit,
          organisationsweite und bei geteilten Dokumenten persönlich freigegebene. Entwürfe anderer
          nur mit ``motions.view_drafts``. Dokumente entfernter Mitglieder (ohne Autor:in) zusätzlich
          mit ``motions.view_former_members``, auch Entwürfe und private (Issue #590).
        - Gäste ausschließlich persönlich freigegebene Dokumente sowie in für sie freigegebenen Ordnern
          (rekursiv) die organisationsweiten und geteilten Dokumente der freigebenden Person – nie private
          Dokumente über einen Ordner (Issue #582), nie Dokumente im Papierkorb.
        - Dokumente in „Nichtöffentliche Vorgänge“ nur für vereidigte Mitglieder, nie für Gäste (Issue #873).

        Args:
            include_deleted: Auch Dokumente im Papierkorb liefern (nur für Mitglieder).
        """
        qs = exclude_sworn_in_only(cls.objects.filter(organization=membership.organization), membership)
        is_guest = getattr(membership, "is_guest", False)
        if not include_deleted or is_guest:
            qs = qs.exclude(status="deleted")
        if is_guest:
            # Ordner-Freigaben: organisationsweite und geteilte Dokumente der freigebenden Person, nie private
            # (wie _folder_share_applies, Issue #582)
            folder_q = models.Q(pk__in=[])
            for folder_ids, created_by_id in FolderGuestShare.shared_folder_scopes(
                membership.user, membership.organization
            ):
                applies = models.Q(visibility="organization")
                if created_by_id is not None:
                    applies |= models.Q(visibility="shared", author__user_id=created_by_id)
                # Nie mehr, als die freigebende Person selbst sieht (wie _folder_share_level)
                applies &= cls._creator_visible_q(membership.organization_id, created_by_id)
                folder_q |= models.Q(folder_id__in=folder_ids) & applies
            return qs.filter(models.Q(shares__scope="user", shares__user=membership.user) | folder_q).distinct()
        if not membership.has_permission("motions.view"):
            return qs.none()
        # Dokumente entfernter Mitglieder (Autor:in geleert, #420) für Berechtigte (Issue #590)
        former = membership.has_permission("motions.view_former_members")
        if not membership.has_permission("motions.view_drafts"):
            hidden_drafts = models.Q(status="draft") & ~models.Q(author=membership)
            if former:
                hidden_drafts &= models.Q(author__isnull=False)
            qs = qs.exclude(hidden_drafts)
        access = (
            models.Q(author=membership)
            # Federführung und Mitarbeit sehen und öffnen das Dokument, für das sie eingeteilt
            # sind (Issue #249).
            | models.Q(responsible=membership)
            | models.Q(contributors=membership)
            | models.Q(visibility="organization")
            | models.Q(visibility="shared", shares__scope="user", shares__user=membership.user)
        )
        if former:
            access |= models.Q(author__isnull=True)
        # „Nichtöffentliche Vorgänge“: für Vereidigte wie organisationsweit (Nicht-Vereidigte sind oben entfernt)
        from apps.work.faction.visibility import is_sworn_member

        if is_sworn_member(membership):
            access |= sworn_in_only_q()
        return qs.filter(access).distinct()

    @property
    def content(self):
        """
        Get decrypted content for templates.

        This property provides easy access to the decrypted content
        without having to call get_content_decrypted() explicitly.
        """
        return self.get_content_decrypted()

    @property
    def is_editable(self):
        """
        Check if the document can be edited.
        Documents are always editable - changes are tracked via revisions.
        """
        return True

    @property
    def is_submittable(self):
        """Check if the document can be submitted."""
        if self.document_type:
            return self.document_type.is_submittable
        return True

    def _guest_shares(self, membership) -> list[tuple[str, datetime, bool]]:
        """
        Wirksame Freigaben eines Gast-Zugangs für dieses Dokument als (Stufe, angelegt am, Herunterladen erlaubt).

        Persönliche Dokument-Freigaben (MotionShare, scope=user) und Ordner-Freigaben (FolderGuestShare) auf dem
        Ordner des Dokuments bzw. seinen Vorfahren, soweit sie das Dokument erfassen (_folder_share_applies). Die
        Stufe einer Ordner-Freigabe gilt je Dokument höchstens so weit, wie die freigebende Person es selbst darf
        (_folder_share_level).
        """
        shares = list(
            self.shares.filter(scope="user", user=membership.user).values_list("level", "created_at", "allow_download")
        )
        # Ordner-Freigaben gelten rekursiv: Ordner des Dokuments + Vorfahren
        folders = [self.folder, *self.folder.iter_ancestors()] if self.folder is not None else []
        for node in folders:
            for level, created_at, allow_download, created_by_id in node.guest_shares.filter(
                user=membership.user
            ).values_list("level", "created_at", "allow_download", "created_by_id"):
                if not self._folder_share_applies(created_by_id):
                    continue
                stufe = self._folder_share_level(level, created_by_id)
                # Sieht die freigebende Person das Dokument selbst nicht, gibt ihre Ordner-Freigabe daran nichts
                if stufe != "none":
                    shares.append((stufe, created_at, allow_download))
        return shares

    def _folder_share_level(self, level: str, created_by_id) -> str:
        """
        Stufe einer Ordner-Freigabe an diesem Dokument: höchstens, was die freigebende Person hier selbst darf, bis zu
        ``"none"`` (dann gibt die Freigabe an diesem Dokument nichts).

        Eine Ordner-Freigabe erfasst auch organisationsweite Dokumente anderer. Ohne diese Grenze gäbe „Bearbeiten“
        am Ordner einem Gast mehr, als die freigebende Person an solchen Dokumenten hat (lesen oder kommentieren),
        und mehr, als sie über eine einzelne Freigabe vergeben dürfte (``can_share``); und wer Ordner verwalten, aber
        keine Dokumente sehen darf (ohne „Anträge anzeigen“, Entwürfe anderer ohne „Entwürfe sehen“), öffnete über den
        Ordner, was er selbst nicht liest. Was die Freigabe erfasst, regelt ``_folder_share_applies``. Ist die
        freigebende Person kein aktives Mitglied mehr, lässt sich nichts mehr prüfen; die Freigabe gilt dann zum
        Lesen, bis jemand sie neu vergibt. Gegenstück für Listen: ``_creator_visible_q``.
        """
        from apps.tenants.models import Membership

        creator = (
            Membership.objects.filter(
                user_id=created_by_id, organization_id=self.organization_id, is_active=True, is_guest=False
            ).first()
            if created_by_id
            else None
        )
        own = self.access_level(creator, status_lock=False) if creator is not None else "view"
        if own == "admin":
            own = "edit"  # Gäste erhalten nie Verwaltungsrechte
        return min(level, own, key=self.ACCESS_RANK.__getitem__)

    @classmethod
    def _creator_visible_q(cls, organization_id: Any, created_by_id: Any) -> models.Q:
        """
        Bedingung für Listen, Gegenstück zu ``_folder_share_level``: Dokumente, die eine Ordner-Freigabe von
        ``created_by_id`` überhaupt öffnen kann. Ist die Person aktives Mitglied der Organisation, nur die, die sie
        selbst sieht (``visible_to``); sonst alle (die Freigabe gilt dann zum Lesen).
        """
        from apps.tenants.models import Membership

        creator = (
            Membership.objects.filter(
                user_id=created_by_id, organization_id=organization_id, is_active=True, is_guest=False
            ).first()
            if created_by_id
            else None
        )
        if creator is None:
            return models.Q()
        return models.Q(pk__in=cls.visible_to(creator).values("pk"))

    def get_guest_share_level(self, membership) -> str | None:
        """
        Freigabe-Level eines Gast-Zugangs für dieses Dokument.

        Gäste erhalten Zugriff ausschließlich über persönliche Freigaben:
        Dokument-Freigaben (MotionShare, scope=user) ODER Ordner-Freigaben
        (FolderGuestShare) auf den Ordner des Dokuments bzw. einen seiner
        übergeordneten Ordner. Returns 'view'/'comment'/'edit'/'admin'
        oder None, wenn keine Freigabe existiert.
        """
        levels = {level for level, _created_at, _allow_download in self._guest_shares(membership)}
        for level in ("admin", "edit", "comment", "view"):
            if level in levels:
                return level
        return None

    def guest_share_since(self, membership):
        """
        Zeitpunkt, seit dem ein Gast-Zugang dieses Dokument sieht (oder None).

        Frühester Beginn aller wirksamen Freigaben: persönliche Dokument-
        Freigabe (MotionShare, scope=user) oder Ordner-Freigaben auf dem
        Ordner des Dokuments bzw. seinen Vorfahren. Datenschutz: Gäste sehen
        die Versionshistorie erst ab diesem Zeitpunkt – Entwürfe und
        Änderungen vor der Freigabe bleiben ihnen verborgen.
        """
        timestamps = [created_at for _level, created_at, _allow_download in self._guest_shares(membership)]
        return min(timestamps) if timestamps else None

    def can_download(self, membership) -> bool:
        """
        Darf die Person das Dokument exportieren (PDF/DOCX) und seine Anhänge herunterladen? (Issue #582)

        Mitglieder: wer das Dokument öffnen darf. Gäste: ab der Stufe „Lesen“, solange mindestens eine ihrer
        wirksamen Freigaben das Herunterladen erlaubt (wie bei den Stufen gilt die weitestgehende Freigabe).
        """
        if self.access_level(membership, status_lock=False) == "none":
            return False
        if self.is_external_for(membership):
            # Mitglieder anderer Organisationen: wie Gäste nach dem Schalter ihrer Freigaben (Issue #582)
            return any(share.allow_download for share in self._external_shares(membership))
        if not getattr(membership, "is_guest", False):
            return True
        return any(allow_download for _level, _created_at, allow_download in self._guest_shares(membership))

    def revisions_for(self, membership):
        """
        Versionshistorie, die ein Mitglied sehen darf.

        Mitglieder mit Zugriff sehen alle Versionen; Gäste nur die ab dem
        Beginn ihrer Freigabe (guest_share_since).
        """
        qs = self.revisions.all()
        if self.is_external_for(membership):
            # Andere Organisationen: erst ab der frühesten wirksamen Freigabe (wie Gäste, Issue #582)
            shares = self._external_shares(membership)
            if not shares:
                return qs.none()
            return qs.filter(created_at__gte=min(share.created_at for share in shares))
        if getattr(membership, "is_guest", False):
            since = self.guest_share_since(membership)
            if since is None:
                return qs.none()
            qs = qs.filter(created_at__gte=since)
        return qs

    def can_access(self, membership) -> bool:
        """Darf die Person das Dokument sehen und öffnen? (``access_level`` ≠ ``"none"``, wie ``visible_to``)."""
        return self.access_level(membership, status_lock=False) != "none"

    def can_edit(self, membership) -> bool:
        """
        Darf die Person das Dokument bearbeiten – Status, Metadaten, Checkliste, Anhänge, Papierkorb,
        Einreichung? Stufe ``edit``/``admin`` ohne Status-Sperre (die Sperre betrifft nur den Inhalt).

        Mitglieder anderer Organisationen nie: Die Stufe „Bearbeiten“ einer Freigabe an ihre Organisation gibt nur Titel
        und Text frei (``editor_access_level``), die Verwaltung des Dokuments bleibt bei der Eigentümerin (Issue #582).
        """
        if self.is_external_for(membership):
            return False
        return self.access_level(membership, status_lock=False) in ("edit", "admin")

    @property
    def is_status_locked(self) -> bool:
        """Status-Sperre: In diesem Status ist der Inhalt eingefroren."""
        return self.status not in self.EDITABLE_STATUSES

    def apply_status_lock(self, level: str, membership) -> str:
        """
        Status-Sperre zentral auf eine Zugriffsstufe anwenden.

        Einzige Stelle für die Sperr-Semantik — genutzt vom HTTP-Editor
        (DocumentEditorView._get_access_level) UND vom WebSocket-Consumer
        (über get_collab_access_level). In gesperrten Status werden
        Schreibstufen ('edit'/'admin') herabgestuft:
        - Gäste: auf 'comment' (wie bisher im HTTP-Editor)
        - Mitglieder: auf 'comment' (mit motions.comment) bzw. 'view'
        - Ausnahme: motions.edit_all ("alle Anträge bearbeiten") behält 'edit'
        - Mitglieder anderer Organisationen: wie Mitglieder, aber ohne die Ausnahme – „alle Anträge bearbeiten“ in der
          eigenen Organisation gilt nicht für Dokumente der Eigentümerin (Issue #582)
        Lesestufen ('comment'/'view') bleiben unverändert.
        """
        if level not in ("edit", "admin") or not self.is_status_locked:
            return level
        if getattr(membership, "is_guest", False):
            return "comment"
        if self.is_external_for(membership):
            return "comment" if membership.has_permission("motions.comment") else "view"
        if membership.has_permission("motions.edit_all"):
            return "edit"
        return "comment" if membership.has_permission("motions.comment") else "view"

    def access_level(self, membership, *, status_lock: bool = True) -> str:
        """
        Zugriffsstufe ``admin``, ``edit``, ``comment``, ``view`` oder ``none`` – die einzige Zugriffsregel
        für Dokumente. Liste (``visible_to``), Öffnen, Editor, Live-Kollaboration, Export, Anhänge,
        Versionen, Kommentare, Bearbeiten und Teilen leiten sich daraus ab.

        - Mandantengrenze: nur Dokumente der eigenen Organisation.
        - Gäste: ausschließlich ihre persönliche oder Ordner-Freigabe (nie Verwaltungsrechte), nie
          Dokumente im Papierkorb.
        - Mitglieder brauchen ``motions.view``, für Entwürfe anderer zusätzlich ``motions.view_drafts``.
          Zugang: Autor:in, Federführung, Mitarbeit, alle bei organisationsweiten, persönlich
          Freigegebene bei geteilten Dokumenten.
        - Stufe: Autor:in verwaltet (mit ``motions.edit``), ``motions.edit_all`` bearbeitet;
          Federführung, Mitarbeit und eine persönliche Freigabe „Bearbeiten“ bearbeiten mit
          ``motions.edit``; wer nur über eine Freigabe Zugang hat, bleibt bei deren Stufe; sonst
          Kommentieren (``motions.comment``) oder Lesen.
        - Dokumente entfernter Mitglieder (Autor:in geleert): mit ``motions.view_former_members``
          mindestens Lesen, auch Entwürfe und private Dokumente (Issue #590).
        - Dokumente in „Nichtöffentliche Vorgänge“: nur vereidigte Mitglieder, nie Gäste – vor allen anderen
          Regeln, auch vor Freigaben, Federführung und Mitarbeit. Für Vereidigte gelten sie unabhängig von
          ihrer gespeicherten Sichtbarkeit wie organisationsweite Dokumente (Issue #873).
        - ``status_lock``: danach greift die Status-Sperre für den Inhalt (apply_status_lock).
        - Mitglieder anderer Organisationen: nur über eine Freigabe an ihre Organisation (``OrganizationShare``),
          in deren Stufe (Lesen, Kommentieren, Bearbeiten), nie mehr, als ihre Rolle dort erlaubt, nie Verwalten
          (``_external_access_level``, Issue #582); danach die Status-Sperre.
        """
        if membership is None:
            return "none"
        if membership.organization_id != self.organization_id:
            level = self._external_access_level(membership)
            return self.apply_status_lock(level, membership) if status_lock else level
        sworn_in_only = self.is_sworn_in_only()
        if sworn_in_only:
            from apps.work.faction.visibility import is_sworn_member

            if not is_sworn_member(membership):
                return "none"

        if getattr(membership, "is_guest", False):
            if self.status == "deleted":
                return "none"
            level = self.get_guest_share_level(membership)
            if level is None:
                return "none"
            if level == "admin":
                level = "edit"  # Gäste erhalten nie Verwaltungsrechte
            return self.apply_status_lock(level, membership) if status_lock else level

        if not membership.has_permission("motions.view"):
            return "none"
        # Dokument eines entfernten Mitglieds (Autor:in geleert, #420): mit dem Recht mindestens
        # lesbar, auch als Entwurf oder privat (Issue #590)
        former = self.author_id is None and membership.has_permission("motions.view_former_members")
        if (
            self.status == "draft"
            and self.author_id != membership.id
            and not former
            and not membership.has_permission("motions.view_drafts")
        ):
            return "none"
        base = "comment" if membership.has_permission("motions.comment") else "view"
        if self.author_id == membership.id:
            level = "admin" if membership.has_permission("motions.edit") else base
            return self.apply_status_lock(level, membership) if status_lock else level

        # Abfragen nur, wo sie das Ergebnis ändern können (Freigaben, Mitarbeit)
        edit_all = membership.has_permission("motions.edit_all")
        can_edit_own = membership.has_permission("motions.edit")
        if self.visibility == "organization" or sworn_in_only:
            if edit_all or (
                can_edit_own
                and (self._member_share_level(membership) in ("edit", "admin") or self._is_assigned(membership))
            ):
                level = "edit"
            else:
                level = base
        elif self.visibility == "shared":
            share = self._member_share_level(membership)
            assigned = self._is_assigned(membership)
            if not share and not assigned:
                return "view" if former else "none"
            if edit_all or (can_edit_own and (share in ("edit", "admin") or assigned)):
                level = "edit"
            elif share and not assigned:
                # Zugang nur über die persönliche Freigabe: nicht mehr als deren Stufe
                level = min(share, base, key=self.ACCESS_RANK.__getitem__)
            else:
                level = base
        else:  # privat: nur Autor:in, Federführung und Mitarbeit
            if not self._is_assigned(membership):
                return "view" if former else "none"
            level = "edit" if (edit_all or can_edit_own) else base
        return self.apply_status_lock(level, membership) if status_lock else level

    def _external_shares(self, membership: Any) -> list["OrganizationShare"]:
        """
        Wirksame Freigaben dieses Dokuments an die Organisation von ``membership`` (Issue #582).

        Leer für Gäste, Mitglieder ohne „Anträge anzeigen“, Dokumente im Papierkorb, in „Nichtöffentliche Vorgänge“
        und für Eigentümerinnen, die gesperrt oder beendet sind. Ein direkt freigegebenes Dokument wirkt, solange es
        nicht privat ist; eine Ordner-Freigabe auf dem Ordner des Dokuments oder einem übergeordneten wirkt für
        organisationsweite Dokumente und die geteilten Dokumente der freigebenden Person (``_folder_share_applies``).
        Gegenstück für Listen: ``Motion.shared_with``.
        """
        if (
            membership is None
            or membership.organization_id == self.organization_id
            or not external_reader(membership)
            or self.status == "deleted"
            or self.is_sworn_in_only()
        ):
            return []
        folder_ids = [self.folder_id, *(f.id for f in self.folder.iter_ancestors())] if self.folder_id else []
        shares = (
            OrganizationShare.objects.active()
            .fuer(membership)
            .filter(organization_id=self.organization_id)
            .filter(models.Q(motion_id=self.pk) | models.Q(folder_id__in=folder_ids))
            .select_related("created_by")
        )
        result = []
        for share in shares:
            if share.motion_id:
                if self.visibility != "private":
                    result.append(share)
            else:
                freigebend = share.created_by.user_id if share.created_by else None
                # Entwürfe gehen über einen Ordner nur nach außen, wenn die freigebende Person sie selbst schreibt
                entwurf_anderer = self.status == "draft" and (
                    freigebend is None or self.author is None or self.author.user_id != freigebend
                )
                if not self._folder_share_applies(freigebend) or entwurf_anderer:
                    continue
                # Sieht die freigebende Person das Dokument selbst nicht, gibt ihre Ordner-Freigabe daran nichts
                # (``_folder_share_level``); die Stufe gilt für ``_organization_share_level`` weiter
                stufe = self._folder_share_level(share.level, freigebend)
                if stufe != "none":
                    share.stufe_am_dokument = stufe
                    result.append(share)
        return result

    def _external_access_level(self, membership: Any) -> str:
        """
        Stufe für Mitglieder anderer Organisationen (Issue #582): die weitestgehende wirksame Freigabe, gedeckelt durch
        die Rolle in der eigenen Organisation (``external_role_cap``); ohne wirksame Freigabe ``none``.
        """
        shares = self._external_shares(membership)
        if not shares:
            return "none"
        rank = self.ACCESS_RANK
        level = max((self._organization_share_level(share) for share in shares), key=lambda stufe: rank.get(stufe, 0))
        if level not in OrganizationShare.LEVELS:
            return "none"
        return min(level, external_role_cap(membership), key=rank.__getitem__)

    def _organization_share_level(self, share: "OrganizationShare") -> str:
        """
        Stufe einer Freigabe an eine Organisation an diesem Dokument. Eine Ordner-Freigabe gibt an einem Dokument
        höchstens, was die freigebende Person daran selbst darf (``_folder_share_level``, wie bei Gästen), nichts, wenn
        sie es nicht sieht; ist sie kein aktives Mitglied mehr, Lesen. Eine Dokument-Freigabe hat die freigebende Person
        mit ``can_share`` vergeben.
        """
        if share.motion_id:
            return share.level
        if share.stufe_am_dokument is not None:
            return share.stufe_am_dokument
        return self._folder_share_level(share.level, share.created_by.user_id if share.created_by else None)

    def external_share_since(self, membership: Any) -> datetime | None:
        """Beginn der frühesten wirksamen Freigabe an die Organisation von ``membership`` (oder ``None``)."""
        shares = self._external_shares(membership)
        return min((share.created_at for share in shares), default=None)

    def comments_end_to_end(self) -> bool:
        """
        Verschlüsselt die Eigentümerin Kommentare Ende-zu-Ende (Issue #1697)? Liest den mit ``organization__e2e_raum``
        vorgeladenen Schalter, sonst fragt sie nach. Mitglieder anderer Organisationen und Gäste kommentieren dann im
        Klartext, gekennzeichnet (ADR 2026-12-02, ADR 2026-12-03 Nachtrag 05.12.).
        """
        from apps.work.e2e.models import E2ERaum

        try:
            raum = self.organization.e2e_raum
        except E2ERaum.DoesNotExist:
            return False
        return bool(raum.aktiv)

    def comments_for(self, membership: Any) -> "models.QuerySet[MotionComment]":
        """
        Kommentare (samt Antworten), die ``membership`` sieht.

        Mitglieder der Eigentümerin und Gäste: alle. Mitglieder anderer Organisationen (Issue #582): erst ab der
        frühesten wirksamen Freigabe (wie Versionen), nie Ende-zu-Ende verschlüsselte (sie haben keinen Schlüssel) und
        nur Kommentare von Mitgliedern der Eigentümerin und der eigenen Organisation – was andere Organisationen
        schreiben, mit denen dasselbe Dokument geteilt ist, bleibt bei ihnen.
        """
        qs = self.comments.all()
        if not self.is_external_for(membership):
            return qs
        # Kommentare erst ab der Stufe „Kommentieren“ (auch nach einer Herabstufung oder ohne das Recht dazu in der
        # eigenen Organisation: keine Auszüge per Benachrichtigung)
        if self.access_level(membership, status_lock=False) not in ("comment", "edit"):
            return qs.none()
        since = self.external_share_since(membership)
        if since is None:
            return qs.none()
        organisationen = [self.organization_id, membership.organization_id]
        # Antworten nur unter Kommentaren, die die Person selbst sieht (nie unter verschlüsselten oder unter denen einer
        # dritten Organisation)
        return qs.filter(
            created_at__gte=since,
            e2e_inhalt__isnull=True,
            author__organization_id__in=organisationen,
        ).filter(
            models.Q(parent__isnull=True)
            | models.Q(
                parent__created_at__gte=since,
                parent__e2e_inhalt__isnull=True,
                parent__author__organization_id__in=organisationen,
            )
        )

    def is_external_for(self, membership: Any) -> bool:
        """Öffnet ``membership`` dieses Dokument aus einer anderen Organisation (über eine Freigabe)?"""
        return membership is not None and membership.organization_id != self.organization_id

    @classmethod
    def shared_with(cls, membership: Any) -> "models.QuerySet[Motion]":
        """
        Queryset der Dokumente anderer Organisationen, die ``membership`` über Freigaben an ihre Organisation lesen
        darf („Mit uns geteilt“, Issue #582) – Gegenstück zu ``access_level`` für Mitglieder anderer Organisationen.
        """
        condition = shared_with_q(membership)
        if condition is None:
            return cls.objects.none()
        return (
            cls.objects.filter(condition, organization__is_active=True)
            .exclude(organization_id=membership.organization_id)
            .exclude(status="deleted")
            .exclude(sworn_in_only_q())
            .distinct()
        )

    def _is_assigned(self, membership) -> bool:
        """Federführung oder Mitarbeit? (Zugang und – mit ``motions.edit`` – Bearbeiten)"""
        return self.responsible_id == membership.id or self.contributors.filter(pk=membership.pk).exists()

    def editor_access_level(self, membership) -> str:
        """Zugriffsstufe im Editor (HTTP und Live-Kollaboration): ``access_level`` mit Status-Sperre."""
        return self.access_level(membership)

    def _member_share_level(self, membership) -> str | None:
        """Höchste persönliche Freigabestufe (scope=user) eines Mitglieds oder ``None``."""
        levels = set(self.shares.filter(scope="user", user_id=membership.user_id).values_list("level", flat=True))
        return next((level for level in ("admin", "edit", "comment", "view") if level in levels), None)

    def get_collab_access_level(self, membership) -> str | None:
        """
        Zugriffsstufe im Live-Kollaborationsmodus (WebSocket-Consumer).

        Dieselbe Stufe wie im HTTP-Editor (editor_access_level, inkl. Status-Sperre);
        'admin' zählt hier als 'edit'. Returns 'edit'/'comment'/'view' oder None ohne Zugriff.
        """
        level = self.editor_access_level(membership)
        if level == "none":
            return None
        return "edit" if level == "admin" else level

    def can_comment(self, membership) -> bool:
        """Darf die Person kommentieren? Stufe ``comment`` oder höher (mit Status-Sperre)."""
        return self.access_level(membership) in ("comment", "edit", "admin")

    def can_manage(self, membership) -> bool:
        """
        Verwaltungsrecht: Autor:in (Stufe ``admin``) oder ``motions.edit_all`` mit Zugang, nie Gäste.
        Grundlage für Teilen und Versionen wiederherstellen.
        """
        # Gäste und Mitglieder anderer Organisationen verwalten nie (Freigabe an Organisationen, Issue #582)
        if membership is None or getattr(membership, "is_guest", False) or self.is_external_for(membership):
            return False
        level = self.access_level(membership, status_lock=False)
        return level == "admin" or (level != "none" and membership.has_permission("motions.edit_all"))

    def can_delete(self, membership) -> bool:
        """
        Löschen – in den Papierkorb und endgültig: eigene Dokumente als Autor:in (Stufe ``admin``),
        Dokumente anderer nur mit ``motions.delete`` und Bearbeiten-Stufe; nie Gäste. Stufe ohne
        Status-Sperre; der Editor verlangt fürs Verschieben zusätzlich seine Schreibstufe.
        """
        if membership is None or getattr(membership, "is_guest", False) or self.is_external_for(membership):
            return False
        level = self.access_level(membership, status_lock=False)
        return level == "admin" or (level == "edit" and membership.has_permission("motions.delete"))

    def can_share(self, membership) -> bool:
        """
        Darf die Person Freigaben und Sichtbarkeit ändern? Verwaltungsrecht und ``motions.share``.

        Dokumente in „Nichtöffentliche Vorgänge“ lassen sich nie freigeben (Issue #873).
        """
        if self.is_sworn_in_only():
            return False
        return self.can_manage(membership) and membership.has_permission("motions.share")

    def is_sworn_in_only(self) -> bool:
        """Liegt das Dokument in „Nichtöffentliche Vorgänge“ (oder darunter)? Ohne Ordner keine Abfrage."""
        if self.folder_id is None:
            return False
        folder = self.folder
        return folder is not None and folder.is_sworn_in_only()

    def folder_move_denied(self, target) -> str:
        """
        Feste Meldung, wenn das Verschieben nach ``target`` (``None`` = Wurzel) den Bereich „Nichtöffentliche
        Vorgänge“ berühren würde, sonst ``""`` (Issue #873).

        - Heraus geht ein Dokument nie: Es würde sonst für alle sichtbar, die das Dokument sonst sehen dürften.
        - Hinein auch nicht: Ein bestehendes Dokument kann mit Aufgaben, Bezügen oder Freigaben verknüpft sein,
          über die sein Titel bei anderen steht. Nichtöffentliche Unterlagen entstehen im Ordner selbst.
        """
        target_restricted = target is not None and target.is_sworn_in_only()
        if self.is_sworn_in_only():
            return "" if target_restricted else NON_PUBLIC_MOVE_OUT
        return NON_PUBLIC_MOVE_IN if target_restricted else ""

    def guest_folder_move_denied(self, target, membership) -> str:
        """
        Feste Meldung, wenn ``membership`` das Dokument nicht nach ``target`` verschieben darf, weil der Ordner
        für Gäste freigegeben ist, sonst ``""``.

        In einem freigegebenen Ordner (auch über einen übergeordneten) lesen Gäste mit: Das Verschieben dorthin
        ist eine Freigabe und braucht das Freigaberecht (``can_share``). Eine Regel für alle Wege, auf denen
        ein Dokument seinen Ordner wechselt.
        """
        if target is None or not target.is_shared_with_guests() or self.can_share(membership):
            return ""
        return GUEST_FOLDER_MOVE_DENIED

    def ki_folder_move_denied(self, target, membership) -> str:
        """
        Feste Meldung, wenn ``membership`` das Dokument nicht nach ``target`` verschieben darf, weil der Ordner als
        Quelle für KI-Entwürfe freigegeben ist (Wissensbasis, Issue #1488), sonst ``""``. Dort geht ein Dokument der
        ganzen Organisation an den KI-Dienst; das Verschieben ist deshalb eine Freigabe und braucht ``can_share``.
        """
        if target is None or self.visibility != "organization" or not target.is_ki_source():
            return ""
        return "" if self.can_share(membership) else KI_FOLDER_MOVE_DENIED

    def _folder_share_applies(self, created_by_id) -> bool:
        """
        Gilt eine Ordner-Freigabe (angelegt von ``created_by_id``) für dieses Dokument?

        Ordner-Freigaben umfassen organisationsweite Dokumente und die geteilten Dokumente der
        freigebenden Person. Private Dokumente bleiben privat, auch die eigenen der freigebenden Person
        (Issue #582); gezielt geteilte Dokumente anderer bleiben ebenfalls außen vor. Einzelne
        Dokumente lassen sich weiterhin persönlich freigeben (MotionShare).
        """
        if self.visibility == "organization":
            return True
        if self.visibility != "shared" or created_by_id is None:
            return False
        return self.author is not None and self.author.user_id == created_by_id

    def get_visibility_icon(self) -> str:
        """Get the Lucide icon name for the current visibility."""
        icons = {
            "private": "lock",
            "shared": "users",
            "organization": "building",
        }
        return icons.get(self.visibility, "lock")

    def get_visibility_badge_class(self) -> str:
        """Get the CSS class for the visibility badge."""
        classes = {
            "private": "bg-gray-100 dark:bg-gray-700 text-gray-600 dark:text-gray-400",
            "shared": "bg-blue-100 dark:bg-blue-900/30 text-blue-700 dark:text-blue-300",
            "organization": "bg-green-100 dark:bg-green-900/30 text-green-700 dark:text-green-300",
        }
        return classes.get(self.visibility, classes["private"])

    def get_type_icon(self) -> str:
        """Get the Lucide icon name for the document type."""
        # First check custom document type
        if self.document_type:
            return self.document_type.icon or "file-text"

        # Fall back to legacy type
        icons = {
            "motion": "file-text",
            "inquiry": "circle-question-mark",
            "statement": "message-square",
            "amendment": "square-pen",
        }
        return icons.get(self.motion_type, "file-text")

    def get_type_display(self) -> str:
        """Get the display name for the document type."""
        # First check custom document type
        if self.document_type:
            return self.document_type.name

        # Fall back to legacy type display
        return self.get_motion_type_display()

    def allowed_next_statuses(self) -> list[tuple[str, str]]:
        """Erlaubte Folgestatus als (value, label)-Liste für Dropdowns."""
        status_labels = dict(self.STATUS_CHOICES)
        return [(value, status_labels[value]) for value in self.VALID_TRANSITIONS.get(self.status, [])]

    # -------------------------------------------------------------------------
    # Status-Übergänge: einziger Weg, den Status zu ändern (Issue #316)
    # -------------------------------------------------------------------------

    def transition_to(self, new_status: str) -> None:
        """
        Einen Übergang der Übergangsmatrix ausführen und speichern.

        Raises:
            StatusTransitionError: Der Übergang ist in VALID_TRANSITIONS nicht vorgesehen.
        """
        if new_status not in self.VALID_TRANSITIONS.get(self.status, []):
            labels = dict(self.STATUS_CHOICES)
            raise StatusTransitionError(
                f"Ungültiger Statusübergang von '{labels.get(self.status, self.status)}' "
                f"zu '{labels.get(new_status, new_status)}'"
            )
        self.status = new_status
        fields = ["status", "updated_at"]
        if new_status == "submitted":
            self.submitted_at = timezone.now()
            fields.append("submitted_at")
        self.save(update_fields=fields)

    def transition_path(
        self, target: str, *, via: tuple[str, ...] | set[str] | frozenset[str] = ()
    ) -> list[str] | None:
        """
        Kürzeste Folge definierter Übergänge vom aktuellen Status zu ``target`` (ohne Startstatus).

        Zwischenschritte sind nur über Status aus ``via`` erlaubt; ``None``, wenn es keinen Weg gibt.
        """
        if target == self.status:
            return []
        allowed = set(via) | {target}
        previous: dict[str, str] = {}
        queue = [self.status]
        seen = {self.status}
        while queue:
            current = queue.pop(0)
            for nxt in self.VALID_TRANSITIONS.get(current, []):
                if nxt in seen or nxt not in allowed:
                    continue
                previous[nxt] = current
                if nxt == target:
                    path = [nxt]
                    while previous.get(path[0]) not in (None, self.status):
                        path.insert(0, previous[path[0]])
                    return path
                seen.add(nxt)
                queue.append(nxt)
        return None

    def advance_to(self, target: str, *, via: tuple[str, ...] | set[str] | frozenset[str] = ()) -> list[str]:
        """
        Über definierte Übergänge zum Zielstatus wechseln (jeder Schritt einzeln geprüft und gespeichert).

        Raises:
            StatusTransitionError: Es gibt keinen Weg über die erlaubten Zwischenschritte.
        """
        path = self.transition_path(target, via=via)
        if path is None:
            labels = dict(self.STATUS_CHOICES)
            raise StatusTransitionError(
                f"Kein Übergang von '{labels.get(self.status, self.status)}' zu '{labels.get(target, target)}'"
            )
        for step in path:
            self.transition_to(step)
        return path

    def get_pipeline_steps(self) -> list[dict]:
        """
        Status-Tracker für die Übersicht: Pipeline-Schritte mit Füllstand.

        Jeder Schritt: {"key", "label", "reached", "current"}.
        Bei abgelehnten/archivierten Dokumenten wird der Tracker
        entsprechend markiert (state "rejected"/"off").
        """
        status_labels = dict(self.STATUS_CHOICES)
        # „Beschlossen“ ist wie „Erledigt“ der letzte Schritt der Pipeline
        pipeline_status = "completed" if self.status == "adopted" else self.status
        try:
            current_index = self.PIPELINE_ORDER.index(pipeline_status)
        except ValueError:
            # Nicht auf der Pipeline (rejected, withdrawn, archived, legacy review)
            current_index = -1

        steps = []
        for index, key in enumerate(self.PIPELINE_ORDER):
            label = status_labels[key]
            if key == "completed" and self.status == "adopted":
                label = status_labels["adopted"]
            steps.append(
                {
                    "key": key,
                    "label": label,
                    "reached": current_index >= 0 and index <= current_index,
                    "current": index == current_index,
                }
            )
        return steps

    @property
    def pipeline_state(self) -> str:
        """Zustand für den Tracker: 'on' (auf Pipeline), 'rejected' oder 'off'."""
        if self.status == "rejected":
            return "rejected"
        if self.status in self.PIPELINE_ORDER or self.status == "adopted":
            return "on"
        return "off"

    @property
    def is_overdue(self) -> bool:
        """Frist überschritten und Dokument noch nicht abgeschlossen?"""
        if not self.due_date:
            return False
        if self.status in self.CLOSED_STATUSES:
            return False
        return self.due_date < timezone.localdate()

    @property
    def checklist_progress(self) -> dict:
        """Checklisten-Fortschritt {done, total, percent}. Nutzt Prefetch-Cache."""
        items = self.checklist_items.all()
        total = len(items)
        done = sum(1 for item in items if item.is_completed)
        percent = round(done / total * 100) if total else 0
        return {"done": done, "total": total, "percent": percent}

    def apply_default_checklist(self):
        """
        Legt die Standard-Checkliste des Dokumenttyps als Checklisten-Punkte an.

        Wird beim Erstellen eines Dokuments aufgerufen; tut nichts, wenn der
        Typ keine Standard-Checkliste hat oder bereits Punkte existieren.
        """
        if not self.document_type or not self.document_type.default_checklist:
            return
        if self.checklist_items.exists():
            return
        items = [
            MotionChecklistItem(motion=self, title=str(title)[:300], position=index)
            for index, title in enumerate(self.document_type.default_checklist)
            if str(title).strip()
        ]
        MotionChecklistItem.objects.bulk_create(items)

    @property
    def approval_summary(self) -> dict:
        """Freigabe-Zusammenfassung {approved, rejected, pending, total}. Nutzt Prefetch-Cache."""
        approvals = self.approvals.all()
        total = len(approvals)
        approved = sum(1 for a in approvals if a.approved is True)
        rejected = sum(1 for a in approvals if a.approved is False)
        return {
            "approved": approved,
            "rejected": rejected,
            "pending": total - approved - rejected,
            "total": total,
        }


class MotionShare(Mandantenbezug, models.Model):
    """
    Sharing configuration for a motion.

    Supports granular sharing at multiple levels:
    - User: Share with a specific user
    - Role: Share with all members of a role
    - Organization: Share with an entire organization
    - Party: Share with all organizations in party hierarchy
    - Regional: Share with all organizations in same OParl Body
    """

    #: Weg zum Mandanten für die verschlüsselten Felder (apps/common/feldverschluesselung.py): die Organisation des
    #: Dokuments, nicht ``organization`` (Ziel der Freigabe, bei Freigaben an Personen, Rollen und Gruppen leer)
    mandanten_pfad = "motion__organization"

    SCOPE_CHOICES = [
        ("user", "Einzelner Benutzer"),
        ("role", "Rolle"),
        ("organization", "Organisation"),
        ("party_group", "Parteigruppe"),
        ("regional", "Regional (OParl Body)"),
    ]

    LEVEL_CHOICES = [
        ("view", "Lesen"),
        ("comment", "Kommentieren"),
        ("edit", "Bearbeiten"),
        ("admin", "Verwalten"),
    ]

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)

    motion = models.ForeignKey(Motion, on_delete=models.CASCADE, related_name="shares", verbose_name="Antrag")

    # Scope and level
    scope = models.CharField(max_length=20, choices=SCOPE_CHOICES, verbose_name="Bereich")
    level = models.CharField(max_length=20, choices=LEVEL_CHOICES, default="view", verbose_name="Berechtigung")

    # Target (only one should be set based on scope)
    user = models.ForeignKey(
        "accounts.User",
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name="motion_shares",
        verbose_name="Benutzer",
    )
    role = models.ForeignKey(
        "tenants.Role",
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name="motion_shares",
        verbose_name="Rolle",
    )
    organization = models.ForeignKey(
        "tenants.Organization",
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name="shared_motions",
        verbose_name="Organisation",
    )
    party_group = models.ForeignKey(
        "tenants.PartyGroup",
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name="shared_motions",
        verbose_name="Parteigruppe",
    )
    body = models.ForeignKey(
        "insight_core.OParlBody",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="shared_motions",
        verbose_name="OParl Body",
    )

    # Metadata
    created_by = models.ForeignKey(
        "accounts.User",
        on_delete=models.CASCADE,
        related_name="created_motion_shares",
        verbose_name="Erstellt von",
    )
    created_at = models.DateTimeField(auto_now_add=True)
    message = VerschluesseltesTextfeld(
        blank=True, verbose_name="Nachricht", help_text="Optionale Nachricht an den Empfänger"
    )
    # Export (PDF/DOCX) und Anhänge für Gäste (Issue #582); für Mitglieder ohne Wirkung. Datenbank-Standardwert:
    # Bestehende Freigaben und eine ältere Version (Rückfall) behalten das bisherige Verhalten.
    allow_download = models.BooleanField(
        default=True,
        db_default=True,
        verbose_name="Herunterladen erlauben",
        help_text="Gäste dürfen das Dokument als PDF oder DOCX exportieren und Anhänge herunterladen.",
    )

    class Meta:
        verbose_name = "Antragsfreigabe"
        verbose_name_plural = "Antragsfreigaben"
        ordering = ["-created_at"]

    def __str__(self):
        target = self.user or self.role or self.organization or self.party_group or self.body
        return f"{self.motion.title} → {target} ({self.level})"

    def save(self, *args, **kwargs):
        """Dokumente in „Nichtöffentliche Vorgänge“ lassen sich nicht freigeben (Issue #873, Motion.can_share)."""
        if self._state.adding and self.motion.is_sworn_in_only():
            raise ValueError("Nichtöffentliche Unterlagen können nicht freigegeben werden.")
        super().save(*args, **kwargs)


def _an_partei(membership: Any) -> models.Q:
    """
    Bedingung für Freigaben an die ganze Partei, die ``membership`` erreichen (Issue #1820): Ihre Organisation hat eine
    bestätigte Partei, die Freigabe gilt dieser oder einer übergeordneten Partei, und die Eigentümerin gehört mit
    bestätigter Partei ebenfalls zu deren Teilbaum. Wechselt eine der beiden die Partei (Bestätigung endet), wirkt
    die Freigabe sofort nicht mehr.
    """
    from apps.tenants.models import partei_kette, partei_teilbaum, parteibaum

    organisation = membership.organization
    keine = models.Q(pk__in=[])
    if not organisation.partei_bestaetigt:
        return keine
    baum = parteibaum()
    bedingung = keine
    for partei in partei_kette(organisation.party_group_id, baum):
        bedingung |= models.Q(
            partei_id=partei,
            organization__party_group_id__in=partei_teilbaum(partei, baum),
            organization__partei_bestaetigt_am__isnull=False,
        )
    return bedingung


class OrganizationShareQuerySet(models.QuerySet["OrganizationShare"]):
    def active(self, now: datetime | None = None) -> "OrganizationShareQuerySet":
        """
        Nicht abgelaufene Freigaben (``expires_at`` leer oder in der Zukunft) aktiver Organisationen an aktive
        Organisationen bzw. an Koalitionen (deren Mitglieder prüft ``fuer``).
        """
        now = now or timezone.now()
        return self.filter(
            models.Q(expires_at__isnull=True) | models.Q(expires_at__gt=now),
            models.Q(recipient__isnull=True) | models.Q(recipient__is_active=True),
            organization__is_active=True,
        )

    def fuer(self, membership: Any) -> "OrganizationShareQuerySet":
        """
        Freigaben, die ``membership`` als Empfängerin erreichen (Issue #582): an ihre ganze Organisation, an sie
        persönlich, an eine Koalition, der ihre Organisation angehört (``KoalitionMitglied`` aktiv), oder an ihre ganze
        Partei (``_an_partei``, Issue #1820). Nie die eigenen Freigaben der Organisation. Ob die Person überhaupt fremde Dokumente liest, prüft ``external_reader``.
        """
        org_id = membership.organization_id
        koalitionen = KoalitionMitglied.objects.filter(organization_id=org_id, status=KoalitionMitglied.AKTIV).values(
            "koalition_id"
        )
        an_organisation = models.Q(recipient_id=org_id) & (
            models.Q(person__isnull=True) | models.Q(person_id=membership.pk)
        )
        # Eine Koalitionsfreigabe gilt nur, solange auch die Eigentümerin der Koalition angehört (ihr Austritt beendet
        # ihre Freigaben; diese Bedingung hält auch bei gleichzeitigem Teilen und Austreten)
        eigentuemerin_dabei = models.Exists(
            KoalitionMitglied.objects.filter(
                koalition_id=models.OuterRef("koalition_id"),
                organization_id=models.OuterRef("organization_id"),
                status=KoalitionMitglied.AKTIV,
            )
        )
        an_koalition = models.Q(koalition_id__in=koalitionen) & models.Q(eigentuemerin_dabei)
        return self.filter(an_organisation | an_koalition | _an_partei(membership)).exclude(organization_id=org_id)


class OrganizationShare(models.Model):
    """
    Freigabe eines Dokuments oder Ordners an eine andere Organisation (Issue #582, ADR 2026-12-03).

    Die Organisation, der Dokument oder Ordner gehört (``organization``), gibt es einer anderen Organisation
    (``recipient``) frei: zum Lesen, Kommentieren oder Bearbeiten (``level``). Mitglieder der empfangenden Organisation
    mit „Anträge anzeigen“ öffnen es dort unter „Mit uns geteilt“, mit höchstens der Stufe, die ihre Rolle dort für
    Dokumente erlaubt (``external_role_cap``); Gäste der empfangenden Organisation erreichen nichts. Eigentum, Verwaltung und
    Verschlüsselung bleiben bei der Eigentümerin: Der Server entschlüsselt mit deren Mandantenschlüssel, nachdem
    ``Motion.access_level`` den Zugriff geprüft hat. Es gibt weder Schlüsselweitergabe noch Kopie.

    - Dokument: wirkt, solange das Dokument nicht privat ist (privat heißt privat).
    - Ordner: wirkt rekursiv für Unterordner und für die organisationsweiten Dokumente darin sowie die geteilten
      Dokumente der freigebenden Person, nie für private (wie Ordner-Freigaben an Gäste, ``Motion._folder_share_applies``).
    - Nie für „Nichtöffentliche Vorgänge“ und nie für Dokumente im Papierkorb.
    - Ablauf (``expires_at``) wirkt sofort in jeder Abfrage; Widerruf löscht die Zeile.
    - Empfänger ist genau eines: eine Organisation (wahlweise nur eine Person dort), eine Koalition oder die ganze
      Partei (``partei``, Issue #1820). An die Partei teilen nur Organisationen mit bestätigter Partei
      (``Organization.partei_bestaetigt_am``, nur von der Plattform gesetzt), höchstens zum Kommentieren; erreicht
      werden alle Organisationen mit bestätigter Partei in deren Teilbaum.

    Stufen: Lesen; Kommentieren (Kommentare und Änderungsvorschläge; verschlüsselt die Eigentümerin Kommentare
    Ende-zu-Ende, im Klartext und gekennzeichnet, ohne Einblick in ihre verschlüsselten Kommentare); Bearbeiten (Titel
    und Text im Editor, auch gemeinsam live). Verwalten, Status, Angaben, Anhänge, Freigaben und Löschen bleiben bei
    der Eigentümerin.
    """

    LEVEL_CHOICES = [
        ("view", "Lesen"),
        ("comment", "Kommentieren"),
        ("edit", "Bearbeiten"),
    ]
    #: Gültige Stufen (Reihenfolge wie ``Motion.ACCESS_RANK``)
    LEVELS = ("view", "comment", "edit")
    #: Stufen einer Freigabe an die ganze Partei: nie Bearbeiten (Issue #1820)
    PARTEI_STUFEN = ("view", "comment")

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    #: Eigentümerin des Dokuments bzw. Ordners (Mandant der Freigabe)
    organization = models.ForeignKey(
        "tenants.Organization",
        on_delete=models.CASCADE,
        related_name="outgoing_shares",
        verbose_name="Organisation",
    )
    motion = models.ForeignKey(
        Motion,
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name="organization_shares",
        verbose_name="Dokument",
    )
    folder = models.ForeignKey(
        DocumentFolder,
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name="organization_shares",
        verbose_name="Ordner",
    )
    #: Organisation, die lesen darf; leer bei einer Freigabe an eine Koalition
    recipient = models.ForeignKey(
        "tenants.Organization",
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name="incoming_shares",
        verbose_name="Empfangende Organisation",
    )
    #: Nur diese Person der empfangenden Organisation (statt aller Mitglieder mit „Anträge anzeigen“)
    person = models.ForeignKey(
        "tenants.Membership",
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name="personal_organization_shares",
        verbose_name="Person",
    )
    #: Freigabe an alle Organisationen einer Koalition, der die Eigentümerin angehört (statt ``recipient``)
    koalition = models.ForeignKey(
        "work.Koalition",
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name="freigaben",
        verbose_name="Koalition",
    )
    #: Freigabe an alle Organisationen dieser Partei und ihrer Unterparteien (Issue #1820), statt ``recipient``
    partei = models.ForeignKey(
        "tenants.PartyGroup",
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name="dokument_freigaben",
        verbose_name="Partei",
    )
    level = models.CharField(max_length=20, choices=LEVEL_CHOICES, default="view", verbose_name="Stufe")
    allow_download = models.BooleanField(
        default=True,
        verbose_name="Herunterladen erlauben",
        help_text="Mitglieder der empfangenden Organisation dürfen exportieren (PDF, Word) und Anhänge herunterladen.",
    )
    expires_at = models.DateTimeField(null=True, blank=True, verbose_name="Gilt bis")
    created_by = models.ForeignKey(
        "tenants.Membership",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="created_organization_shares",
        verbose_name="Freigegeben von",
    )
    created_at = models.DateTimeField(auto_now_add=True, verbose_name="Freigegeben am")

    objects = OrganizationShareQuerySet.as_manager()

    #: Kein Feld: Stufe an einem bestimmten Dokument, zwischengespeichert von ``Motion._external_shares``
    stufe_am_dokument: str | None = None

    class Meta:
        verbose_name = "Freigabe an eine Organisation"
        verbose_name_plural = "Freigaben an Organisationen"
        ordering = ["-created_at"]
        constraints = [
            models.CheckConstraint(
                condition=(models.Q(motion__isnull=False, folder__isnull=True))
                | (models.Q(motion__isnull=True, folder__isnull=False)),
                name="organization_share_motion_xor_folder",
            ),
            models.CheckConstraint(
                condition=~models.Q(recipient=models.F("organization")),
                name="organization_share_other_recipient",
            ),
            # Genau eines: eine Organisation (wahlweise nur eine Person dort), eine Koalition oder die ganze Partei
            models.CheckConstraint(
                condition=models.Q(recipient__isnull=False, koalition__isnull=True, partei__isnull=True)
                | models.Q(recipient__isnull=True, koalition__isnull=False, partei__isnull=True, person__isnull=True)
                | models.Q(recipient__isnull=True, koalition__isnull=True, partei__isnull=False, person__isnull=True),
                name="organization_share_genau_ein_empfaenger",
            ),
            # An die ganze Partei nie zum Bearbeiten
            models.CheckConstraint(
                condition=models.Q(partei__isnull=True) | models.Q(level__in=["view", "comment"]),
                name="organization_share_partei_ohne_bearbeiten",
            ),
            models.UniqueConstraint(
                fields=["motion", "recipient"],
                condition=models.Q(motion__isnull=False, person__isnull=True, recipient__isnull=False),
                name="uniq_organization_share_motion_org",
            ),
            models.UniqueConstraint(
                fields=["folder", "recipient"],
                condition=models.Q(folder__isnull=False, person__isnull=True, recipient__isnull=False),
                name="uniq_organization_share_folder_org",
            ),
            models.UniqueConstraint(
                fields=["motion", "person"],
                condition=models.Q(motion__isnull=False, person__isnull=False),
                name="uniq_organization_share_motion_person",
            ),
            models.UniqueConstraint(
                fields=["folder", "person"],
                condition=models.Q(folder__isnull=False, person__isnull=False),
                name="uniq_organization_share_folder_person",
            ),
            models.UniqueConstraint(
                fields=["motion", "koalition"],
                condition=models.Q(motion__isnull=False, koalition__isnull=False),
                name="uniq_organization_share_motion_koalition",
            ),
            models.UniqueConstraint(
                fields=["folder", "koalition"],
                condition=models.Q(folder__isnull=False, koalition__isnull=False),
                name="uniq_organization_share_folder_koalition",
            ),
            models.UniqueConstraint(
                fields=["motion", "partei"],
                condition=models.Q(motion__isnull=False, partei__isnull=False),
                name="uniq_organization_share_motion_partei",
            ),
            models.UniqueConstraint(
                fields=["folder", "partei"],
                condition=models.Q(folder__isnull=False, partei__isnull=False),
                name="uniq_organization_share_folder_partei",
            ),
        ]
        indexes = [
            models.Index(fields=["recipient", "expires_at"], name="org_share_recipient_idx"),
        ]

    def __str__(self) -> str:
        return f"Freigabe an {self.koalition_id or self.partei_id or self.recipient_id}"

    @property
    def empfaenger_name(self) -> str:
        """Bezeichnung der Empfängerin für Listen und Prüfprotokoll: Organisation, Person, Koalition oder Partei."""
        if self.koalition_id:
            return f"Koalition „{self.koalition.name}“"
        if self.partei_id:
            return f"Ganze Partei „{self.partei.name}“"
        name = self.recipient.name if self.recipient_id else ""
        if self.person_id:
            return f"{self.person.user.get_display_name()} ({name})"
        return name

    def empfangende_organisationen(self, *, nur_aktive: bool = False) -> list[Any]:
        """
        Organisationen, die diese Freigabe erreicht: die Empfängerin oder die Mitglieder der Koalition (beigetreten),
        mit ``nur_aktive`` ohne gesperrte oder beendete Organisationen. Bei einer Freigabe an die ganze Partei keine:
        Sie hat keine bestimmten Empfängerinnen, nur einen Kreis, der sich mit jeder Bestätigung ändert (kein Spiegel im
        Prüfprotokoll, keine Mitteilung, ``organisationsfreigaben.spiegel``).
        """
        if self.partei_id:
            return []
        if not self.koalition_id:
            ziele = [self.recipient] if self.recipient_id else []
        else:
            ziele = [
                mitglied.organization
                for mitglied in self.koalition.mitglieder.filter(status=KoalitionMitglied.AKTIV)
                .exclude(organization_id=self.organization_id)
                .select_related("organization")
            ]
        return [o for o in ziele if o.is_active] if nur_aktive else ziele

    @property
    def audit_repr(self) -> str:
        """Beschreibung im Prüfprotokoll: ohne Titel (die Hash-Kette lässt sich nicht bereinigen)."""
        return (
            "Freigabe eines Ordners an eine Organisation"
            if self.folder_id
            else "Freigabe eines Dokuments an eine Organisation"
        )

    @property
    def is_expired(self) -> bool:
        return self.expires_at is not None and self.expires_at <= timezone.now()

    def save(self, *args: Any, **kwargs: Any) -> None:
        """
        Nur eigene Dokumente und Ordner, nie „Nichtöffentliche Vorgänge“ (Issue #873), nie an sich selbst.

        Eine persönliche Freigabe nur an ein Mitglied (kein Gast) der empfangenden Organisation, geprüft beim Anlegen
        und wenn sich Person oder Empfängerin ändern: Wird die Person später Gast, wirkt die Freigabe nicht mehr
        (``external_reader``), Stufe, Ablauf und Herunterladen lassen sich aber weiter ändern.
        """
        target = self.motion if self.motion_id else self.folder
        if target is None or target.organization_id != self.organization_id:
            raise ValueError("Freigaben gelten nur für Dokumente und Ordner der eigenen Organisation.")
        if target.is_sworn_in_only():
            raise ValueError("Nichtöffentliche Unterlagen können nicht freigegeben werden.")
        if self.recipient_id == self.organization_id:
            raise ValueError("Eine Organisation gibt nichts an sich selbst frei.")
        felder = kwargs.get("update_fields")
        empfaenger_neu = (
            self._state.adding
            or felder is None
            or bool({"person", "person_id", "recipient", "recipient_id"} & set(felder))
        )
        if (
            self.person_id
            and empfaenger_neu
            and (self.person.organization_id != self.recipient_id or self.person.is_guest)
        ):
            raise ValueError("Eine persönliche Freigabe gilt nur für ein Mitglied der empfangenden Organisation.")
        if (
            self.koalition_id
            and self._state.adding
            and not KoalitionMitglied.objects.filter(
                koalition_id=self.koalition_id, organization_id=self.organization_id, status=KoalitionMitglied.AKTIV
            ).exists()
        ):
            raise ValueError("Mit einer Koalition teilt nur, wer ihr angehört.")
        if self.partei_id and self._state.adding and not darf_an_partei(self.organization, self.partei_id):
            raise ValueError("Mit einer Partei teilt nur eine Organisation, deren bestätigte Partei dazugehört.")
        super().save(*args, **kwargs)


def darf_an_partei(organization: Any, partei_id: Any) -> bool:
    """
    Darf ``organization`` mit der Partei ``partei_id`` teilen (Issue #1820)? Nur mit bestätigter Partei
    (``Organization.partei_bestaetigt``), und ``partei_id`` ist diese oder eine übergeordnete.
    """
    from apps.tenants.models import partei_kette, parteibaum

    if not organization.partei_bestaetigt:
        return False
    return str(partei_id) in {str(p) for p in partei_kette(organization.party_group_id, parteibaum())}


class Koalition(models.Model):
    """
    Koalition: mehrere Organisationen, die gemeinsam Freigaben empfangen (Issue #582, ADR 2026-12-03, Abschnitt 8).

    Gepflegt von den beteiligten Organisationen selbst (``KoalitionMitglied``): Jedes Mitglied lädt weitere
    Organisationen ein, benennt um und tritt aus. Eine Freigabe an die Koalition (``OrganizationShare.koalition``) gilt
    für alle Organisationen, die ihr gerade angehören, außer der Eigentümerin; wer austritt, verliert den Zugriff sofort,
    und seine eigenen Freigaben an die Koalition enden. Der Name ist mit dem Schlüssel der pflegenden Organisation
    (``organization``) verschlüsselt; tritt sie aus, übernimmt ein anderes Mitglied.
    """

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    #: Pflegende Organisation (Mandant des verschlüsselten Namens), ein aktives Mitglied. Wird sie gelöscht, übergibt
    #: ``organisationsfreigaben.vor_dem_loeschen`` (``pre_delete``) die Pflege an ein anderes Mitglied oder löscht die
    #: Koalition; eine Kaskade hier nähme sie samt den Mitgliedschaften und Freigaben der anderen mit, bevor das Signal
    #: sie übergeben könnte. Die Fremdschlüsselprüfung der Datenbank bleibt.
    organization = models.ForeignKey(
        "tenants.Organization",
        on_delete=models.DO_NOTHING,
        related_name="gepflegte_koalitionen",
        verbose_name="Pflegende Organisation",
    )
    name = VerschluesseltesTextfeld(max_length=200, verbose_name="Name", einzeilig=True)
    created_at = models.DateTimeField(auto_now_add=True, verbose_name="Angelegt am")

    class Meta:
        verbose_name = "Koalition"
        verbose_name_plural = "Koalitionen"
        ordering = ["created_at"]

    def __str__(self) -> str:
        return f"Koalition {self.pk}"

    @property
    def audit_repr(self) -> str:
        """Beschreibung im Prüfprotokoll: ohne Namen (die Hash-Kette lässt sich nicht bereinigen)."""
        return "Koalition"

    def get_encryption_organization(self) -> Any:
        return self.organization

    def aktive_organisationen(self) -> list[Any]:
        """Organisationen, die der Koalition gerade angehören (nach Beitritt)."""
        return [
            mitglied.organization
            for mitglied in self.mitglieder.filter(status=KoalitionMitglied.AKTIV).select_related("organization")
        ]


class KoalitionMitglied(models.Model):
    """Zugehörigkeit einer Organisation zu einer Koalition: eingeladen oder beigetreten."""

    EINGELADEN = "eingeladen"
    AKTIV = "aktiv"
    STATUS_CHOICES = [(EINGELADEN, "Eingeladen"), (AKTIV, "Mitglied")]

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    koalition = models.ForeignKey(Koalition, on_delete=models.CASCADE, related_name="mitglieder")
    organization = models.ForeignKey(
        "tenants.Organization", on_delete=models.CASCADE, related_name="koalitionen", verbose_name="Organisation"
    )
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default=EINGELADEN, verbose_name="Status")
    eingeladen_von = models.ForeignKey(
        "tenants.Organization",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="+",
        verbose_name="Eingeladen von",
    )
    created_at = models.DateTimeField(auto_now_add=True, verbose_name="Eingeladen am")
    beigetreten_am = models.DateTimeField(null=True, blank=True, verbose_name="Beigetreten am")

    class Meta:
        verbose_name = "Mitglied einer Koalition"
        verbose_name_plural = "Mitglieder von Koalitionen"
        ordering = ["created_at"]
        constraints = [
            models.UniqueConstraint(fields=["koalition", "organization"], name="uniq_koalition_mitglied"),
        ]
        indexes = [models.Index(fields=["organization", "status"], name="koalition_mitglied_org_idx")]

    def __str__(self) -> str:
        return f"{self.organization_id} in {self.koalition_id} ({self.status})"

    @property
    def audit_repr(self) -> str:
        return "Mitglied einer Koalition"


class Freigabezaehler(models.Model):
    """
    Zähler der Drosseln beim Teilen mit anderen Organisationen (Issue #582, ADR 2026-12-03, Abschnitte 4 und 8): eine
    Zeile je neuer Freigabe und je Gründung oder Einladung einer Koalition (Schlüssel: Kennung der Organisation) und je
    Suche nach einer Person (Schlüssel: Kennung des Kontos, nie die Adresse), gezählt im Zeitfenster
    (``organisationsfreigaben.gedrosselt``).

    In der Datenbank statt im Cache, der Einträge vor Ablauf verdrängen kann, und unabhängig von den Freigaben selbst:
    Entziehen, Ablehnen oder Austreten senken keinen Zähler. Zeilen älter als das längste Zeitfenster entfernt das
    nächste Zählen.
    """

    NEUE_FREIGABE = "freigabe"
    EINLADUNG = "einladung"
    PERSONENSUCHE = "personensuche"
    ARTEN = [
        (NEUE_FREIGABE, "Neue Freigabe an eine andere Organisation"),
        (EINLADUNG, "Gründung einer Koalition oder Einladung"),
        (PERSONENSUCHE, "Suche nach einer Person"),
    ]

    art = models.CharField(max_length=20, choices=ARTEN, verbose_name="Art")
    #: Kennung der Organisation bzw. des Kontos
    schluessel = models.UUIDField(verbose_name="Schlüssel")
    gezaehlt_am = models.DateTimeField(default=timezone.now, verbose_name="Gezählt am")

    class Meta:
        verbose_name = "Zähler einer Drossel beim Teilen"
        verbose_name_plural = "Zähler der Drosseln beim Teilen"
        indexes = [
            models.Index(fields=["art", "schluessel", "gezaehlt_am"], name="freigabezaehler_art_idx"),
            models.Index(fields=["gezaehlt_am"], name="freigabezaehler_zeit_idx"),
        ]

    def __str__(self) -> str:
        return f"{self.art} {self.gezaehlt_am:%Y-%m-%d %H:%M}"


def _folder_subtrees(organization_id: Any, roots: Iterable[Any]) -> dict[Any, set]:
    """Je Ordner aus ``roots``: seine Kennung und die aller Unterordner (ein Ladevorgang je Organisation)."""
    children: dict = {}
    for folder_id, parent_id in DocumentFolder.objects.filter(organization_id=organization_id).values_list(
        "id", "parent_id"
    ):
        children.setdefault(parent_id, []).append(folder_id)
    result: dict[Any, set] = {}
    for root in roots:
        subtree: set = set()
        stack = [root]
        while stack:
            folder_id = stack.pop()
            if folder_id in subtree:
                continue
            subtree.add(folder_id)
            stack.extend(children.get(folder_id, []))
        result[root] = subtree
    return result


def external_reader(membership: Any) -> bool:
    """Darf ``membership`` überhaupt fremde Dokumente lesen? Aktives Mitglied (kein Gast) mit „Anträge anzeigen“."""
    return bool(
        membership is not None
        and getattr(membership, "is_active", True)
        and not getattr(membership, "is_guest", False)
        and membership.has_permission("motions.view")
    )


def external_role_cap(membership: Any) -> str:
    """
    Höchste Stufe, die eine Freigabe an die Organisation von ``membership`` geben kann (Issue #582, Entscheidung 4):
    Bearbeiten nur mit „Anträge bearbeiten“, Kommentieren nur mit „Anträge kommentieren“, sonst Lesen. Jede Organisation
    bestimmt selbst, wer bei ihr was darf; eine Freigabe von außen gibt niemandem mehr.
    """
    if membership.has_permission("motions.edit"):
        return "edit"
    if membership.has_permission("motions.comment"):
        return "comment"
    return "view"


def shared_with_q(membership: Any) -> models.Q | None:
    """
    Bedingung über ``Motion`` für alle Dokumente anderer Organisationen, die ``membership`` über Freigaben an ihre
    Organisation lesen darf (Gegenstück zu ``Motion._external_shares``), oder ``None`` ohne Zugriff.
    """
    if not external_reader(membership):
        return None
    shares = list(
        OrganizationShare.objects.active()
        .fuer(membership)
        .values_list("organization_id", "motion_id", "folder_id", "created_by__user_id")
    )
    if not shares:
        return None
    condition = models.Q(pk__in=[motion_id for _org, motion_id, _folder, _user in shares if motion_id]) & ~models.Q(
        visibility="private"
    )
    folder_roots: dict[Any, list[tuple[Any, Any]]] = {}
    for org_id, motion_id, folder_id, user_id in shares:
        if folder_id and not motion_id:
            folder_roots.setdefault(org_id, []).append((folder_id, user_id))
    for org_id, entries in folder_roots.items():
        subtrees = _folder_subtrees(org_id, [folder_id for folder_id, _user in entries])
        for folder_id, user_id in entries:
            applies = models.Q(visibility="organization")
            if user_id is not None:
                applies |= models.Q(visibility="shared", author__user_id=user_id)
            # Entwürfe nur, wenn die freigebende Person sie selbst schreibt (wie Motion._external_shares)
            eigene_entwuerfe = models.Q(author__user_id=user_id) if user_id is not None else models.Q(pk__in=[])
            applies &= ~models.Q(status="draft") | eigene_entwuerfe
            # Nie mehr, als die freigebende Person selbst sieht (wie Motion._folder_share_level)
            applies &= Motion._creator_visible_q(org_id, user_id)
            condition |= models.Q(organization_id=org_id, folder_id__in=subtrees[folder_id]) & applies
    return condition


class MotionDocument(Mandantenbezug, AttachmentDisplayMixin, models.Model):
    """
    Anhang eines Dokuments (Import oder eigener Upload, #584).

    Neue Dateien liegen unter einem Zufallsnamen (``apps/work/files.py``); der Originalname steht in
    ``filename`` und wird beim Download gesetzt. Ausgeliefert wird nur über die zugriffsgeprüfte
    Download-View. Bei der Einreichung gehen die Anhänge an die Verwaltung mit.
    """

    #: Weg zum Mandanten für die verschlüsselten Felder (apps/common/feldverschluesselung.py)
    mandanten_pfad = "motion__organization"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)

    motion = models.ForeignKey(Motion, on_delete=models.CASCADE, related_name="documents", verbose_name="Antrag")

    file = VerschluesseltesDateifeld(upload_to=motion_document_path, verbose_name="Datei")
    # Eingepackter Datenschlüssel der Datei (Issue #1695, apps/common/dateiverschluesselung.py)
    file_schluessel = models.BinaryField(null=True, blank=True, editable=False)
    filename = VerschluesseltesTextfeld(max_length=255, verbose_name="Dateiname", einzeilig=True)
    mime_type = models.CharField(max_length=100, verbose_name="MIME-Typ")
    file_size = models.PositiveIntegerField(default=0, verbose_name="Dateigröße (Bytes)")

    # Extracted text for search
    text_content = VerschluesseltesTextfeld(blank=True, verbose_name="Extrahierter Text")

    # Metadata
    uploaded_by = models.ForeignKey(
        "tenants.Membership",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="uploaded_documents",
        verbose_name="Hochgeladen von",
    )
    uploaded_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = "Antragsdokument"
        verbose_name_plural = "Antragsdokumente"
        ordering = ["-uploaded_at"]

    def __str__(self):
        return self.filename


class MotionRevision(EncryptionMixin, models.Model):
    """
    Version history for motion content.

    Created automatically when content changes.
    """

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)

    motion = models.ForeignKey(Motion, on_delete=models.CASCADE, related_name="revisions", verbose_name="Antrag")

    version = models.PositiveIntegerField(verbose_name="Version")

    # Snapshot of content (encrypted)
    content_encrypted = EncryptedTextField(verbose_name="Inhalt")

    # Metadata
    changed_by = models.ForeignKey(
        "tenants.Membership",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="motion_revisions",
        verbose_name="Geändert von",
    )
    change_summary = VerschluesseltesTextfeld(
        max_length=500, blank=True, verbose_name="Änderungszusammenfassung", einzeilig=True
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = "Antragsversion"
        verbose_name_plural = "Antragsversionen"
        unique_together = ["motion", "version"]
        ordering = ["-version"]

    def __str__(self):
        return f"{self.motion.title} v{self.version}"

    @property
    def content(self):
        """Get decrypted content for templates."""
        return self.get_content_decrypted()

    def get_encryption_organization(self):
        return self.motion.organization


class MotionComment(Mandantenbezug, models.Model):
    """
    Inline comment on a motion (like Google Docs).

    Comments can be threaded (replies).
    """

    #: Weg zum Mandanten für die verschlüsselten Felder (apps/common/feldverschluesselung.py)
    mandanten_pfad = "motion__organization"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)

    motion = models.ForeignKey(Motion, on_delete=models.CASCADE, related_name="comments", verbose_name="Antrag")

    # Threading
    parent = models.ForeignKey(
        "self",
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name="replies",
        verbose_name="Antwort auf",
    )

    # Position in document (for inline comments)
    selection_start = models.PositiveIntegerField(null=True, blank=True, verbose_name="Auswahl Start")
    selection_end = models.PositiveIntegerField(null=True, blank=True, verbose_name="Auswahl Ende")
    selected_text = VerschluesseltesTextfeld(blank=True, verbose_name="Ausgewählter Text")

    # TipTap mark ID for inline comment highlighting
    mark_id = models.UUIDField(null=True, blank=True, verbose_name="Editor Mark ID")

    # Änderungsvorschlag (Teil von #856, Modus „Vorschlagen“, apps/work/motions/vorschlaege.py): vorgeschlagener
    # Ersatz für ``selected_text``; ``None`` = gewöhnlicher Kommentar, leer = Stelle streichen
    vorschlag = VerschluesseltesTextfeld(null=True, blank=True, default=None, verbose_name="Vorgeschlagener Text")
    # Entscheidung über den Vorschlag: ``None`` = offen, ``True`` = angenommen, ``False`` = abgelehnt
    vorschlag_angenommen = models.BooleanField(null=True, blank=True, default=None, verbose_name="Vorschlag angenommen")
    # Den Vorschlag hat der KI-Assistent formuliert (Issue #1584); angelegt hat ihn ``author``, entscheiden tun Menschen
    ki_erzeugt = models.BooleanField(default=False, verbose_name="Von der KI vorgeschlagen")

    # Content
    content = VerschluesseltesTextfeld(verbose_name="Kommentar")
    # Ende-zu-Ende verschlüsselter Kommentar (Issue #1697): Megolm-Chiffrat und Absender; ``content`` bleibt dann leer
    # (bei einem Änderungsvorschlag ohne Notiz steht dort die Beschreibung aus dem Dokumenttext)
    e2e_inhalt = models.JSONField(null=True, blank=True, default=None, verbose_name="Ende-zu-Ende-Chiffrat")

    # Metadata
    author = models.ForeignKey(
        "tenants.Membership",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="motion_comments",
        verbose_name="Autor",
    )
    is_resolved = models.BooleanField(default=False, verbose_name="Erledigt")
    resolved_by = models.ForeignKey(
        "tenants.Membership",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="resolved_comments",
        verbose_name="Erledigt von",
    )
    resolved_at = models.DateTimeField(blank=True, null=True, verbose_name="Erledigt am")

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    @property
    def ist_verschluesselt(self) -> bool:
        """Ende-zu-Ende verschlüsselt: lesbar nur im Browser der Mitglieder (Issue #1697)."""
        return bool(self.e2e_inhalt)

    class Meta:
        verbose_name = "Antragskommentar"
        verbose_name_plural = "Antragskommentare"
        ordering = ["created_at"]

    def __str__(self):
        preview = self.content[:50] + "..." if len(self.content) > 50 else self.content
        return f"{member_name(self.author)}: {preview}"


class MotionApproval(Mandantenbezug, models.Model):
    """
    Approval workflow for motions.

    Tracks who needs to approve a motion and their decisions.
    """

    #: Weg zum Mandanten für die verschlüsselten Felder (apps/common/feldverschluesselung.py)
    mandanten_pfad = "motion__organization"

    APPROVAL_TYPE_CHOICES = [
        ("chair", "Vorsitzende:r"),
        ("vice_chair", "Stellv. Vorsitzende:r"),
        ("council", "Ratsmitglied"),
        ("party_lead", "Fraktionsführung"),
    ]

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)

    motion = models.ForeignKey(Motion, on_delete=models.CASCADE, related_name="approvals", verbose_name="Antrag")
    approver = models.ForeignKey(
        "tenants.Membership",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="motion_approvals",
        verbose_name="Genehmiger",
    )
    approval_type = models.CharField(max_length=20, choices=APPROVAL_TYPE_CHOICES, verbose_name="Genehmigungstyp")

    # Decision: None=pending, True=approved, False=rejected
    approved = models.BooleanField(null=True, default=None, verbose_name="Genehmigt")
    comment = VerschluesseltesTextfeld(blank=True, verbose_name="Kommentar")

    # Timestamps
    created_at = models.DateTimeField(auto_now_add=True)
    decided_at = models.DateTimeField(null=True, blank=True, verbose_name="Entschieden am")

    class Meta:
        verbose_name = "Genehmigung"
        verbose_name_plural = "Genehmigungen"
        unique_together = [["motion", "approver", "approval_type"]]
        ordering = ["-created_at"]

    def __str__(self):
        status = "ausstehend"
        if self.approved is True:
            status = "genehmigt"
        elif self.approved is False:
            status = "abgelehnt"
        return f"{self.motion.title} - {self.approver} ({status})"

    @property
    def is_pending(self) -> bool:
        """Check if this approval is still pending."""
        return self.approved is None


class MotionChecklistItem(Mandantenbezug, models.Model):
    """Checklisten-Punkt eines Dokuments (Muster: tasks.TaskChecklistItem)."""

    #: Weg zum Mandanten für die verschlüsselten Felder (apps/common/feldverschluesselung.py)
    mandanten_pfad = "motion__organization"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    motion = models.ForeignKey(
        Motion, on_delete=models.CASCADE, related_name="checklist_items", verbose_name="Dokument"
    )
    title = VerschluesseltesTextfeld(max_length=300, verbose_name="Titel", einzeilig=True)
    is_completed = models.BooleanField(default=False, verbose_name="Erledigt")
    completed_by = models.ForeignKey(
        "tenants.Membership",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="completed_motion_checklist_items",
        verbose_name="Erledigt von",
    )
    completed_at = models.DateTimeField(blank=True, null=True, verbose_name="Erledigt am")
    position = models.PositiveIntegerField(default=0, verbose_name="Position")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = "Dokument-Checklisten-Punkt"
        verbose_name_plural = "Dokument-Checklisten-Punkte"
        ordering = ["position", "created_at"]

    def __str__(self):
        check = "✓" if self.is_completed else "○"
        return f"{check} {self.title}"


class OrganizationAITokenUsage(models.Model):
    """
    Aggregated AI token usage for organization-level budgeting.

    Stores token consumption per organization and period to enforce
    daily/weekly/monthly limits configured on the organization model.
    """

    PERIOD_DAY = "day"
    PERIOD_WEEK = "week"
    PERIOD_MONTH = "month"
    PERIOD_CHOICES = [
        (PERIOD_DAY, "Tag"),
        (PERIOD_WEEK, "Woche"),
        (PERIOD_MONTH, "Monat"),
    ]

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    organization = models.ForeignKey(
        "tenants.Organization",
        on_delete=models.CASCADE,
        related_name="ai_token_usage_entries",
        verbose_name="Organisation",
    )
    period_type = models.CharField(max_length=10, choices=PERIOD_CHOICES, verbose_name="Periode")
    period_start = models.DateField(verbose_name="Periodenbeginn")
    tokens_used = models.PositiveIntegerField(default=0, verbose_name="Verbrauchte Tokens")
    requests_count = models.PositiveIntegerField(default=0, verbose_name="Anfragen")
    # KI-Credits (Issue #1641), nur in Monatszeilen: aus dem freien Monatskontingent bzw. aus gekauftem Guthaben
    credits_frei = models.DecimalField(
        max_digits=14, decimal_places=3, default=0, db_default=0, verbose_name="Credits aus dem Monatskontingent"
    )
    credits_guthaben = models.DecimalField(
        max_digits=14, decimal_places=3, default=0, db_default=0, verbose_name="Credits aus dem Guthaben"
    )
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = "KI Tokenverbrauch"
        verbose_name_plural = "KI Tokenverbraeuche"
        unique_together = [["organization", "period_type", "period_start"]]
        indexes = [
            models.Index(fields=["organization", "period_type", "period_start"]),
        ]
        ordering = ["-period_start", "period_type"]

    def __str__(self):
        return f"{self.organization.name} {self.period_type} {self.period_start}: {self.tokens_used}"

    @classmethod
    def _period_start(cls, period_type: str, ref_date):
        if period_type == cls.PERIOD_DAY:
            return ref_date
        if period_type == cls.PERIOD_WEEK:
            return ref_date - timedelta(days=ref_date.weekday())
        if period_type == cls.PERIOD_MONTH:
            return ref_date.replace(day=1)
        return ref_date

    @classmethod
    def get_tokens_used(cls, organization, period_type: str, ref_date=None) -> int:
        ref_date = ref_date or timezone.localdate()
        period_start = cls._period_start(period_type, ref_date)
        entry = (
            cls.objects.filter(
                organization=organization,
                period_type=period_type,
                period_start=period_start,
            )
            .only("tokens_used")
            .first()
        )
        return int(entry.tokens_used) if entry else 0

    @classmethod
    def increment_usage(cls, organization, total_tokens: int, ref_date=None) -> None:
        if total_tokens <= 0:
            return

        ref_date = ref_date or timezone.localdate()
        for period_type in (cls.PERIOD_DAY, cls.PERIOD_WEEK, cls.PERIOD_MONTH):
            period_start = cls._period_start(period_type, ref_date)
            obj, created = cls.objects.get_or_create(
                organization=organization,
                period_type=period_type,
                period_start=period_start,
                defaults={"tokens_used": total_tokens, "requests_count": 1},
            )
            if not created:
                cls.objects.filter(pk=obj.pk).update(
                    tokens_used=F("tokens_used") + total_tokens,
                    requests_count=F("requests_count") + 1,
                )


class KiGuthabenkonto(models.Model):
    """
    Gekauftes KI-Guthaben einer Organisation in Credits (Issue #1641).

    Eine Zeile je Organisation; ``stand`` ändern nur ``apps.work.motions.ki_credits`` (Verbrauch unter Zeilensperre)
    und Aufladungen (``KiGuthabenBuchung``). Guthaben verfällt nicht am Monatsende und wird nie negativ.
    """

    organization = models.OneToOneField(
        "tenants.Organization",
        on_delete=models.CASCADE,
        related_name="ki_guthabenkonto",
        verbose_name="Organisation",
    )
    stand = models.DecimalField(max_digits=14, decimal_places=3, default=0, verbose_name="Guthaben (Credits)")
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        verbose_name = "KI-Guthaben"
        verbose_name_plural = "KI-Guthaben"

    def __str__(self) -> str:
        return f"{self.organization.name}: {self.stand} Credits"


class KiGuthabenBuchung(models.Model):
    """
    Aufladung (positiv) oder Korrektur des KI-Guthabens (Issue #1641); der Verbrauch steht in den Monatszeilen von
    ``OrganizationAITokenUsage``.

    ``referenz`` macht eine Aufladung wiederholbar: Dieselbe Referenz (etwa die Rechnungsnummer aus dem ERP) bucht je
    Organisation nur einmal.
    """

    class Art(models.TextChoices):
        AUFLADUNG = "aufladung", "Aufladung"
        KORREKTUR = "korrektur", "Korrektur"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    organization = models.ForeignKey(
        "tenants.Organization",
        on_delete=models.CASCADE,
        related_name="ki_guthabenbuchungen",
        verbose_name="Organisation",
    )
    art = models.CharField(max_length=20, choices=Art.choices, default=Art.AUFLADUNG, verbose_name="Art")
    credits = models.DecimalField(max_digits=14, decimal_places=3, verbose_name="Credits")
    stand_danach = models.DecimalField(max_digits=14, decimal_places=3, verbose_name="Guthaben danach")
    referenz = models.CharField(max_length=100, verbose_name="Referenz")
    notiz = models.CharField(max_length=200, blank=True, default="", verbose_name="Notiz")
    created_at = models.DateTimeField(auto_now_add=True, verbose_name="Gebucht am")

    class Meta:
        verbose_name = "KI-Guthaben-Buchung"
        verbose_name_plural = "KI-Guthaben-Buchungen"
        ordering = ["-created_at"]
        constraints = [
            models.UniqueConstraint(fields=["organization", "referenz"], name="ki_guthabenbuchung_referenz_einmal"),
        ]

    def __str__(self) -> str:
        return f"{self.organization.name} {self.get_art_display()} {self.credits} ({self.referenz})"


#: Codes einer Störung bei einer anderen Installation (Issue #542); Texte in ``verwaltung_entfernt.MELDUNGEN``
REMOTE_FEHLER_CHOICES = [
    ("adresse", "Adresse ungültig"),
    ("nur_https", "Nur über https"),
    ("internes_netz", "Adresse im internen Netz"),
    ("token", "Token ungültig"),
    ("anmeldung", "Token abgelehnt"),
    ("kein_recht", "Token ohne Einreichungsrecht"),
    ("ueberlastet", "Gegenstelle ausgelastet"),
    ("nicht_erreichbar", "Gegenstelle nicht erreichbar"),
    ("antwort", "Unerwartete Antwort"),
    ("nicht_gefunden", "Einreichung dort unbekannt"),
    ("demo", "In der Demo abgeschaltet"),
    ("getrennt", "Verbindung getrennt oder umgestellt"),
    ("fehler", "Fehler beim Abruf"),
]


class AdministrationConnection(models.Model):
    """
    Verbindung einer Organisation zu einer Verwaltung (Session-Mandant) für die
    digitale Antragseinreichung (Issue #40). Die Verwaltung stellt einen
    Einreichungs-Token (SessionAPIToken) aus.

    Betriebsart (Issue #542): ``lokal`` – die Verwaltung arbeitet in dieser Installation, hier liegt nur der Hash des
    Tokens. ``entfernt`` – die Verwaltung arbeitet in einer anderen mandari-Installation. Adresse, Mandant und Name der
    Gegenstelle, die Adresse des Rückmeldestands und das Token liegen mit dem Mandantenschlüssel der Organisation
    verschlüsselt (Issue #1695); gelesen über ``remote_url``, ``remote_tenant``, ``remote_tenant_name``,
    ``remote_feedback_url`` und ``get_remote_token``. ``tenant`` ist dann leer.
    """

    LOKAL = "lokal"
    ENTFERNT = "entfernt"
    MODE_CHOICES = [(LOKAL, "Diese Installation"), (ENTFERNT, "Andere mandari-Installation")]

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    organization = models.OneToOneField(
        "tenants.Organization",
        on_delete=models.CASCADE,
        related_name="administration_connection",
        verbose_name="Organisation",
    )
    tenant = models.ForeignKey(
        "session.SessionTenant",
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name="work_connections",
        verbose_name="Verwaltung",
    )
    token_hash = models.CharField(max_length=64, verbose_name="Token (SHA-256)")
    token_prefix = models.CharField(max_length=8, blank=True, verbose_name="Token-Präfix")
    connected_by = models.ForeignKey(
        "tenants.Membership",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="+",
        verbose_name="Verbunden von",
    )
    connected_at = models.DateTimeField(default=timezone.now, verbose_name="Verbunden am")
    last_used_at = models.DateTimeField(blank=True, null=True, verbose_name="Letzte Einreichung")
    is_active = models.BooleanField(default=True, verbose_name="Aktiv")
    # -- Andere Installation (Issue #542) --------------------------------------------------------------------------
    mode = models.CharField(
        max_length=12, choices=MODE_CHOICES, default=LOKAL, db_default=LOKAL, verbose_name="Betriebsart"
    )
    remote_url_encrypted = EncryptedTextField(verbose_name="Adresse der Installation (verschlüsselt)")
    remote_tenant_encrypted = EncryptedTextField(verbose_name="Mandant der Gegenstelle (verschlüsselt)")
    remote_tenant_name_encrypted = EncryptedTextField(verbose_name="Name der Verwaltung (verschlüsselt)")
    remote_feedback_url_encrypted = EncryptedTextField(verbose_name="Adresse des Rückmeldestands (verschlüsselt)")
    token_encrypted = models.BinaryField(blank=True, null=True, verbose_name="Token (verschlüsselt)")
    remote_error = models.CharField(
        max_length=40,
        choices=REMOTE_FEHLER_CHOICES,
        blank=True,
        default="",
        db_default="",
        verbose_name="Letzte Störung",
    )
    remote_error_at = models.DateTimeField(blank=True, null=True, verbose_name="Störung seit")
    remote_checked_at = models.DateTimeField(blank=True, null=True, verbose_name="Zuletzt erreicht")

    class Meta:
        verbose_name = "Verbindung zur Verwaltung"
        verbose_name_plural = "Verbindungen zur Verwaltung"

    def __str__(self):
        return f"{self.organization} → {self.tenant_name}"

    @property
    def is_remote(self) -> bool:
        return self.mode == self.ENTFERNT

    @property
    def remote_url(self) -> str:
        return self.get_remote_url_decrypted() if self.is_remote else ""

    @property
    def remote_tenant(self) -> str:
        return self.get_remote_tenant_decrypted() if self.is_remote else ""

    @property
    def remote_tenant_name(self) -> str:
        return self.get_remote_tenant_name_decrypted() if self.is_remote else ""

    @property
    def remote_feedback_url(self) -> str:
        return self.get_remote_feedback_url_decrypted() if self.is_remote else ""

    @property
    def tenant_name(self) -> str:
        """Name der Verwaltung, in beiden Betriebsarten."""
        if self.is_remote:
            return self.remote_tenant_name
        return self.tenant.name if self.tenant is not None else ""

    def get_encryption_organization(self):
        return self.organization

    def get_remote_token(self) -> str:
        """Token der anderen Installation im Klartext; leer ohne Token."""
        if not self.token_encrypted:
            return ""
        return TenantEncryption(self.organization).decrypt(bytes(self.token_encrypted))


class RemoteSubmission(models.Model):
    """
    Einreichung bei einer Verwaltung in einer anderen mandari-Installation (Issue #542).

    Gegenstück zu ``Motion.session_application`` in derselben Installation: die Kennung des Antrags dort, Eingangsnummer
    und der zuletzt abgerufene, öffentlich zulässige Rückmeldestand (Form der Session-API v1). Inhalte liegen mit dem
    Mandantenschlüssel der Organisation verschlüsselt (Issue #1695): Adresse, Eingangsnummer, Name der Verwaltung und
    Stand, gelesen über ``remote_url``, ``reference``, ``tenant_name`` und ``feedback``. ``abgeschlossen`` hält fest,
    dass der Stand endgültig ist (Beschluss, zurückgenommen, abgelehnt); der Zeitplan
    ``verwaltung_rueckmeldungen_abrufen`` fragt dann nicht mehr. ``next_sync_at`` hält eine Wartezeit der Gegenstelle
    (``Retry-After``) ein.

    Ohne Stand (``feedback_at`` leer) ist sie eine Vormerkung: angenommen, aber noch nicht festgehalten. Dafür steht fest,
    wer eingereicht hat (``eingereicht_von``) und über welche Fassung der Verbindung (``verbunden_am``, Zeitpunkt des
    Verbindens); nur diese Person hält über dieselbe Fassung fest (``ris_submission``).
    """

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    motion = models.OneToOneField(
        Motion, on_delete=models.CASCADE, related_name="remote_submission", verbose_name="Dokument"
    )
    remote_url_encrypted = EncryptedTextField(verbose_name="Adresse der Installation (verschlüsselt)")
    application_id = models.UUIDField(unique=True, verbose_name="Antrag in der anderen Installation")
    reference_encrypted = EncryptedTextField(verbose_name="Eingangsnummer (verschlüsselt)")
    tenant_name_encrypted = EncryptedTextField(verbose_name="Name der Verwaltung (verschlüsselt)")
    submitted_at = models.DateTimeField(null=True, blank=True, verbose_name="Eingereicht am")
    feedback_encrypted = EncryptedTextField(verbose_name="Rückmeldestand (verschlüsselt, JSON)")
    abgeschlossen = models.BooleanField(default=False, db_default=False, verbose_name="Stand endgültig")
    feedback_at = models.DateTimeField(null=True, blank=True, verbose_name="Stand abgerufen")
    next_sync_at = models.DateTimeField(null=True, blank=True, verbose_name="Nächster Abruf frühestens")
    sync_error = models.CharField(
        max_length=40, choices=REMOTE_FEHLER_CHOICES, blank=True, verbose_name="Letzte Störung beim Abruf"
    )
    eingereicht_von = models.ForeignKey(
        "tenants.Membership",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="+",
        verbose_name="Eingereicht von",
    )
    verbunden_am = models.DateTimeField(null=True, blank=True, verbose_name="Verbindung beim Einreichen vom")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        verbose_name = "Einreichung bei einer anderen Installation"
        verbose_name_plural = "Einreichungen bei anderen Installationen"

    def __str__(self):
        return f"Einreichung {self.application_id}"

    def get_encryption_organization(self):
        return self.motion.organization

    @property
    def remote_url(self) -> str:
        return self.get_remote_url_decrypted()

    @property
    def reference(self) -> str:
        return self.get_reference_decrypted()

    @property
    def tenant_name(self) -> str:
        return self.get_tenant_name_decrypted()

    @property
    def feedback(self) -> dict:
        """Zuletzt abgerufener Stand (bereinigte Form der Session-API v1); leer, solange es keinen gibt."""
        roh = self.get_feedback_decrypted()
        if not roh:
            return {}
        daten = json.loads(roh)
        return daten if isinstance(daten, dict) else {}

    @property
    def paper_reference(self) -> str:
        """Drucksachennummer aus dem Stand (nur bei veröffentlichter Vorlage); leer ohne."""
        paper = self.feedback.get("paper")
        return str(paper.get("reference") or "") if isinstance(paper, dict) else ""

    def set_feedback(self, daten: dict) -> None:
        """Stand verschlüsselt setzen (``abgeschlossen`` setzt der Aufrufer)."""
        self.set_feedback_encrypted(json.dumps(daten, ensure_ascii=False, sort_keys=True) if daten else "")


class LetzterRueckmeldestand(Mandantenbezug, models.Model):
    """
    Zuletzt bekannter Rückmeldestand eines Antrags bei der Verwaltung in derselben Installation (Issue #1590).

    Gegenstück zu ``RemoteSubmission.feedback`` (andere Installation): Work hält den öffentlich zulässigen Stand fest,
    den es über die Abfrage ``session.application.feedback`` erhalten hat (nach jedem Hinweis
    ``session.application.feedback_update`` und beim Festhalten der Einreichung), in der bereinigten Form der
    Session-API v1. Angezeigt wird er nur, wenn der Sitzungsdienst in dieser Installation ausgeschaltet ist
    (``MODUL_SESSION=aus``): Dann beantwortet niemand mehr die Abfrage, und Work zeigt diesen Stand mit Datum. Solange
    Session läuft, gilt immer deren aktueller Stand. ``erhalten_am`` ist der Zeitpunkt, zu dem Work den Stand zuletzt
    erhalten hat, auch wenn er sich nicht geändert hat.
    """

    #: Weg zum Mandanten für die verschlüsselten Felder (apps/common/feldverschluesselung.py)
    mandanten_pfad = "motion__organization"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    motion = models.OneToOneField(
        Motion, on_delete=models.CASCADE, related_name="letzter_rueckmeldestand", verbose_name="Dokument"
    )
    # Kennung des Antrags in Session (kein Fremdschlüssel: Work kennt die Tabellen von Session nicht); gezeigt wird der
    # Stand nur, solange das Dokument mit diesem Antrag verknüpft ist
    application_id = models.UUIDField(verbose_name="Antrag bei der Verwaltung")
    feedback = VerschluesseltesJSONFeld(default=dict, blank=True, verbose_name="Rückmeldestand")
    erhalten_am = models.DateTimeField(verbose_name="Stand erhalten am")

    class Meta:
        verbose_name = "Letzter Rückmeldestand"
        verbose_name_plural = "Letzte Rückmeldestände"

    def __str__(self):
        return f"Rückmeldestand {self.application_id}"


class MotionAdministrationEvent(models.Model):
    """
    Bereits gemeldete Rückmeldung der Verwaltung zu einem eingereichten Antrag (Issue #316).

    Der Schlüssel macht jede Meldung idempotent: „Beratung terminiert“ genau einmal je Termin (Sitzung,
    in der die Vorlage beraten wird), jeder Antragsstatus und jedes Beratungsergebnis genau einmal –
    egal, wie oft die Verwaltung die Station speichert, umsortiert oder neu nummeriert. Wird die Station
    auf eine andere Sitzung verschoben, ist das ein neuer Termin. Gespeichert wird bewusst nur
    der Schlüssel, kein Text: Die Anzeige in Work entsteht immer neu aus dem aktuellen, öffentlich
    zulässigen Stand. Wird eine Beratung später nicht-öffentlich, bleibt hier nichts davon lesbar.
    """

    KIND_CHOICES = [
        ("submitted", "Eingereicht"),
        ("status", "Antragsstatus"),
        ("paper", "Vorlagennummer"),
        ("scheduled", "Beratung terminiert"),
        ("result", "Beratungsergebnis"),
        ("decision", "Beschluss"),
    ]

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    motion = models.ForeignKey(
        Motion,
        on_delete=models.CASCADE,
        related_name="administration_events",
        verbose_name="Dokument",
    )
    key = models.CharField(max_length=200, verbose_name="Schlüssel")
    kind = models.CharField(max_length=20, choices=KIND_CHOICES, verbose_name="Art")
    created_at = models.DateTimeField(auto_now_add=True, verbose_name="Gemeldet am")

    class Meta:
        verbose_name = "Rückmeldung der Verwaltung"
        verbose_name_plural = "Rückmeldungen der Verwaltung"
        ordering = ["created_at"]
        constraints = [
            models.UniqueConstraint(fields=["motion", "key"], name="uniq_motion_administration_event"),
        ]

    def __str__(self):
        return f"{self.motion_id}: {self.key}"


def _confirmation_nonce() -> str:
    import secrets

    return secrets.token_hex(16)


class MotionEmailSubmission(Mandantenbezug, models.Model):
    """
    Einreichung eines Dokuments per E-Mail an die Verwaltungskontakte (Issue #580).

    Für Kommunen ohne mandari Session: Der Antrag geht als PDF mit seinen Anhängen über den
    Mailweg der Organisation an die gewählten Verwaltungskontakte. Festgehalten wird, wer wann
    an wen eingereicht hat; je Empfänger lässt sich der Eingang über einen Link bestätigen.
    """

    #: Weg zum Mandanten für die verschlüsselten Felder (apps/common/feldverschluesselung.py)
    mandanten_pfad = "motion__organization"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    motion = models.ForeignKey(
        Motion, on_delete=models.CASCADE, related_name="email_submissions", verbose_name="Dokument"
    )
    submitted_by = models.ForeignKey(
        "tenants.Membership",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="+",
        verbose_name="Eingereicht von",
    )
    # Name und Adresse zum Zeitpunkt der Einreichung (bleiben nach Austritt nachvollziehbar)
    submitted_by_name = VerschluesseltesTextfeld(
        max_length=255, verbose_name="Name der einreichenden Person", einzeilig=True
    )
    submitted_by_email = VerschluesseltesTextfeld(
        max_length=254,
        blank=True,
        verbose_name="E-Mail der einreichenden Person",
        einzeilig=True,
        validators=[validate_email],
    )
    subject = VerschluesseltesTextfeld(max_length=300, verbose_name="Betreff", einzeilig=True)
    attachment_names = VerschluesseltesJSONFeld(default=list, blank=True, verbose_name="Anhänge")
    sent_at = models.DateTimeField(default=timezone.now, verbose_name="Versendet am")

    class Meta:
        verbose_name = "Einreichung per E-Mail"
        verbose_name_plural = "Einreichungen per E-Mail"
        ordering = ["-sent_at"]
        constraints = [
            # Je Dokument höchstens eine Einreichung per E-Mail – auch bei parallelen Anfragen
            models.UniqueConstraint(fields=["motion"], name="work_email_submission_one_per_motion"),
        ]

    def __str__(self):
        return f"{self.subject} ({self.sent_at:%d.%m.%Y})"


class MotionEmailRecipient(Mandantenbezug, models.Model):
    """Empfänger einer Einreichung per E-Mail – mit Zustellung und Eingangsbestätigung (Issue #580)."""

    #: Weg zum Mandanten für die verschlüsselten Felder (apps/common/feldverschluesselung.py)
    mandanten_pfad = "submission__motion__organization"

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    submission = models.ForeignKey(
        MotionEmailSubmission, on_delete=models.CASCADE, related_name="recipients", verbose_name="Einreichung"
    )
    label = VerschluesseltesTextfeld(max_length=200, verbose_name="Bezeichnung", einzeilig=True)
    email = VerschluesseltesTextfeld(max_length=254, verbose_name="E-Mail", einzeilig=True, validators=[validate_email])
    delivered = models.BooleanField(default=False, verbose_name="Versendet")
    # Nur in der Datenbank: Neu setzen macht den Bestätigungslink ungültig
    confirmation_nonce = models.CharField(max_length=32, default=_confirmation_nonce, editable=False)
    confirmed_at = models.DateTimeField(null=True, blank=True, verbose_name="Eingang bestätigt am")

    class Meta:
        verbose_name = "Empfänger der Einreichung"
        verbose_name_plural = "Empfänger der Einreichung"
        # Bezeichnung und Adresse sind verschlüsselt (#1695): Listen sortieren nach dem Laden (sortiert())
        ordering = ["id"]

    def __str__(self):
        return f"{self.label} <{self.email}>"


def content_fingerprint(content: str | None) -> str:
    """
    Kurzer Fingerabdruck des gespeicherten Inhalts für die Konflikterkennung (#184).

    Der Editor bekommt ihn beim Laden und nach jedem Speichern; beim Speichern ohne
    Kollaborationsverbindung schickt er ihn zurück. Weicht er vom aktuellen Stand ab,
    hat jemand anderes inzwischen gespeichert, und der Server überschreibt nicht still.
    """
    return hashlib.sha256((content or "").encode("utf-8")).hexdigest()[:16]
