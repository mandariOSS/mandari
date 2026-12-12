# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Weitere Formate eines Dokuments aus dem Editor: Dokumentmodell (``modell``), Word (``docx``), OpenDocument (``odt``),
Markdown und Text (``text``) sowie das Wasserzeichen „Entwurf“ (``wasserzeichen``).

Die Module nehmen nur Parameter (bereinigtes HTML, Schrift, Ränder, Kopf und Fuß), kein Fachobjekt. Work schreibt
damit Anträge und Dokumente (``apps/work/motions/formate``), Session Vorlagen im Hauslayout (Issue #150,
``apps/session/services/vorlage_ausgabe.py``).
"""
