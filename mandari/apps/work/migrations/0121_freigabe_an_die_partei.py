# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Freigabe an die ganze Partei (Issue #1820): ``OrganizationShare.partei`` als dritter Empfänger neben Organisation und
Koalition. Bestehende Freigaben erfüllen die neuen Bedingungen (``partei`` leer); es ändert sich keine Zeile.
"""

import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("tenants", "0039_partei_bestaetigt_papierkorb"),
        ("work", "0120_freigabe_personen_koalitionen"),
    ]

    operations = [
        migrations.AddField(
            model_name="organizationshare",
            name="partei",
            field=models.ForeignKey(
                blank=True,
                null=True,
                on_delete=django.db.models.deletion.CASCADE,
                related_name="dokument_freigaben",
                to="tenants.partygroup",
                verbose_name="Partei",
            ),
        ),
        migrations.RemoveConstraint(
            model_name="organizationshare",
            name="organization_share_recipient_xor_koalition",
        ),
        migrations.AddConstraint(
            model_name="organizationshare",
            constraint=models.CheckConstraint(
                condition=models.Q(recipient__isnull=False, koalition__isnull=True, partei__isnull=True)
                | models.Q(recipient__isnull=True, koalition__isnull=False, partei__isnull=True, person__isnull=True)
                | models.Q(recipient__isnull=True, koalition__isnull=True, partei__isnull=False, person__isnull=True),
                name="organization_share_genau_ein_empfaenger",
            ),
        ),
        migrations.AddConstraint(
            model_name="organizationshare",
            constraint=models.CheckConstraint(
                condition=models.Q(partei__isnull=True) | models.Q(level__in=["view", "comment"]),
                name="organization_share_partei_ohne_bearbeiten",
            ),
        ),
        migrations.AddConstraint(
            model_name="organizationshare",
            constraint=models.UniqueConstraint(
                condition=models.Q(motion__isnull=False, partei__isnull=False),
                fields=("motion", "partei"),
                name="uniq_organization_share_motion_partei",
            ),
        ),
        migrations.AddConstraint(
            model_name="organizationshare",
            constraint=models.UniqueConstraint(
                condition=models.Q(folder__isnull=False, partei__isnull=False),
                fields=("folder", "partei"),
                name="uniq_organization_share_folder_partei",
            ),
        ),
    ]
