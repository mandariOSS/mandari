# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Nachweis der DMS-Anbindung gegen das amtliche xdomea-Schema und ein echtes CMIS-System (Issue #154).

Braucht Schemadateien und einen Server; beides stellt ``scripts/dms_nachweis.py`` bereit (Workflow
``dms-nachweis.yml``). Ohne das Skript sammelt pytest hier nichts.
"""

import os

if not (os.environ.get("DMS_NACHWEIS_SCHEMA") and os.environ.get("DMS_NACHWEIS_CMIS")):
    collect_ignore_glob = ["test_*.py"]
