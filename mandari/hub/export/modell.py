# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Auftrag für einen Gesamtexport (Issue #1795). Die Fachmodule leiten ihr Modell davon ab (``work.Gesamtexport``,
``session.SessionGesamtexport``) und ergänzen Mandant und auslösende Person.

Der Eintrag bleibt als Nachweis stehen, wenn das Paket gelöscht ist: Wer hat wann die Daten der Organisation
mitgenommen? Namen und Schlüssel stehen darin verschlüsselt.
"""

from __future__ import annotations

import uuid
from typing import Any, ClassVar, Final

from django.db import models, transaction
from django.db.models.signals import class_prepared, post_delete
from django.dispatch import receiver
from django.utils import timezone

from apps.common.dateiverschluesselung import VerschluesseltesDateifeld, Zufallsname
from apps.common.feldverschluesselung import VerschluesseltesTextfeld

#: Ablage der Pakete; ``exports/`` liefert ``/media/`` nie aus (``mandari/media.py``)
ABLAGE: Final = "exports/gesamt/%Y/%m/"


class Exportauftrag(models.Model):
    """Ein Gesamtexport: angestoßen, erzeugt, abgelegt, nach Ablauf gelöscht."""

    class Status(models.TextChoices):
        WARTET = "pending", "Wartet"
        LAEUFT = "processing", "Wird erstellt"
        FERTIG = "completed", "Fertig"
        FEHLGESCHLAGEN = "failed", "Fehlgeschlagen"
        ABGELAUFEN = "expired", "Abgelaufen und gelöscht"
        GELOESCHT = "deleted", "Gelöscht"

    class Anlass(models.TextChoices):
        PERSON = "person", "In mandari angestoßen"
        KUNDENKONTO = "customer_account", "Über das Kundenkonto angestoßen"

    #: Feld mit dem Mandanten
    mandant_feld: ClassVar[str]

    id = models.UUIDField(primary_key=True, default=uuid.uuid4, editable=False)
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.WARTET, verbose_name="Status")
    source = models.CharField(max_length=20, choices=Anlass.choices, default=Anlass.PERSON, verbose_name="Anlass")
    requested_by_name = VerschluesseltesTextfeld(
        max_length=200, blank=True, verbose_name="Angestoßen von (Name)", einzeilig=True
    )
    #: Ohne das Recht, das Prüfprotokoll zu exportieren, entsteht das Paket ohne dieses (Funktionstrennung, Issue #221)
    includes_audit_log = models.BooleanField(default=True, verbose_name="Mit Prüfprotokoll")
    progress = models.PositiveSmallIntegerField(default=0, verbose_name="Fortschritt (Prozent)")

    created_at = models.DateTimeField(auto_now_add=True, verbose_name="Angestoßen am")
    started_at = models.DateTimeField(null=True, blank=True, verbose_name="Begonnen am")
    completed_at = models.DateTimeField(null=True, blank=True, verbose_name="Fertig am")
    expires_at = models.DateTimeField(null=True, blank=True, verbose_name="Wird gelöscht am")
    downloaded_at = models.DateTimeField(null=True, blank=True, verbose_name="Zuletzt heruntergeladen am")
    downloads = models.PositiveIntegerField(default=0, verbose_name="Anzahl der Downloads")

    file = VerschluesseltesDateifeld(upload_to=Zufallsname(ABLAGE), blank=True, verbose_name="Paket")
    file_schluessel = models.BinaryField(null=True, blank=True, editable=False, verbose_name="Datenschlüssel (Paket)")
    size = models.PositiveBigIntegerField(default=0, verbose_name="Größe (Bytes)")
    sha256 = VerschluesseltesTextfeld(max_length=64, blank=True, verbose_name="SHA-256 des Pakets", einzeilig=True)
    records = models.PositiveIntegerField(default=0, verbose_name="Datensätze")
    files = models.PositiveIntegerField(default=0, verbose_name="Dateien")
    errors = models.PositiveIntegerField(default=0, verbose_name="Nicht lesbare Werte und Dateien")

    openpgp_key = VerschluesseltesTextfeld(blank=True, verbose_name="Öffentlicher OpenPGP-Schlüssel")
    openpgp_fingerprint = VerschluesseltesTextfeld(
        max_length=64, blank=True, verbose_name="Fingerabdruck des OpenPGP-Schlüssels", einzeilig=True
    )

    class Meta:
        abstract = True

    @property
    def mandant(self) -> Any:
        return getattr(self, self.mandant_feld)

    @property
    def laeuft(self) -> bool:
        return self.status in (self.Status.WARTET, self.Status.LAEUFT)

    @property
    def abrufbar(self) -> bool:
        """Fertig, nicht abgelaufen, Paket vorhanden."""
        return bool(
            self.status == self.Status.FERTIG and self.file and self.expires_at and self.expires_at > timezone.now()
        )

    # --- Von den Fachmodulen ausgefüllt ---

    def melden(self) -> None:
        """Der Stand hat sich geändert: offene Seiten aktualisieren."""

    def vermerken(self, aktion: str) -> None:
        """Eintrag im Prüfprotokoll des Mandanten: ``full_export``, ``full_export_download``, ``full_export_delete``."""

    def benachrichtigen(self) -> None:
        """Den übrigen Administrator:innen sagen, dass jemand die Daten der Organisation mitnimmt."""


@receiver(class_prepared)
def _mit_loeschen(sender: Any, **_: Any) -> None:
    """Jedes abgeleitete Modell räumt sein Paket mit weg."""
    if issubclass(sender, Exportauftrag):
        post_delete.connect(_paket_entfernen, sender=sender, dispatch_uid=f"gesamtexport-{sender._meta.label}")


def _paket_entfernen(instance: Exportauftrag, **_: Any) -> None:
    """Das Paket überlebt seinen Eintrag nie, auch nicht, wenn Organisation oder Mandant gelöscht wird."""
    if instance.file:
        ablage, name = instance.file.storage, str(instance.file.name)
        transaction.on_commit(lambda: ablage.delete(name))
