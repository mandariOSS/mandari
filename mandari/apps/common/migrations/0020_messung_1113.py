# SPDX-License-Identifier: AGPL-3.0-or-later
# Nur zur Messung in einem Entwurfs-PR (Issue #1113), wird nie gemergt: eine neue Migration ohne Operationen.
from django.db import migrations


class Migration(migrations.Migration):
    dependencies = [
        ("common", "0019_konto_personenschluessel"),
    ]

    operations: list[migrations.operations.base.Operation] = []
