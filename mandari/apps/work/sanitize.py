# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Positivliste für HTML aus dem Editor, wie Work sie nutzt.

Die Positivliste selbst liegt seit dem Vorlageneditor von Session (Issue #150) in ``apps/common/editor_html.py``:
Work und Session bereinigen ihr Editor-HTML mit denselben Regeln. Work importiert weiter von hier.
"""

from __future__ import annotations

from apps.common.editor_html import (
    MAX_TABLE_ROW_SPAN,
    MAX_TABLE_SPAN,
    bildart,
    is_raster_image,
    safe_editor_html,
    sanitize_editor_html,
)

__all__ = [
    "MAX_TABLE_ROW_SPAN",
    "MAX_TABLE_SPAN",
    "bildart",
    "is_raster_image",
    "safe_editor_html",
    "sanitize_editor_html",
]
