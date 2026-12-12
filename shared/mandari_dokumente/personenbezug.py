# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Vorgänge mit kritischem Personenbezug erkennen (Issues #1269, #1560): die Regeln, die Anwendung und Ingestor teilen.

Eingaben aus der Einwohnerschaft und Vorgänge der Bauordnung nennen oft eine Privatanschrift (``ort_nach_art``,
Anwendung: ``insight_core.services.ortsschutz``). Personalangelegenheiten, Einwendungen aus der Öffentlichkeit und
Einzelfälle mit Privatpersonen nennen Menschen ohne Amt (``grund_nach_art``). Dokumente können Angaben zu
Privatpersonen enthalten (``TEXT_MUSTER``, ``im_text``). Für solche Vorgänge steht kein Volltext im Suchindex
(``ohne_volltext``), auf welchem Weg der Index auch geschrieben wird: von der Anwendung
(``insight_core.services.personenbezug``, ``search_documents``) oder vom Ingestor (``indexing.document_builders``).

Ohne Django- und Datenbankbezug: Welche Dokumente eines Vorgangs Angaben enthalten, ermittelt der Aufrufer in seiner
Datenbank mit ``TEXT_MUSTER`` (PostgreSQL ``~*``).
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from typing import Final

EINWOHNERSCHAFT: Final = "einwohnerschaft"
BAUORDNUNG: Final = "bauordnung"
PERSONAL: Final = "personal"
EINWENDUNGEN: Final = "einwendungen"
EINZELFALL: Final = "einzelfall"

# --- Privatanschrift (Issue #1269) -----------------------------------------------------------------------------------

#: Vorgangsart (OParl ``paperType``) einer Eingabe aus der Einwohnerschaft; „Bürgerbegehren“ ist ein förmliches
#: Verfahren ohne Privatanschrift und zählt nicht. Bindestrich als ``\s*(?:-\s*)?`` statt ``\s*-?\s*``: Zwei Läufe
#: ``\s*`` direkt hintereinander ließen lange Leerraumfolgen polynomiell lange prüfen (ReDoS)
EINWOHNER_ART: Final = re.compile(
    r"bürger\s*(?:-\s*)?(?:antr[aä]g|brief|eingabe|anregung|frage)|"
    r"einwohner\s*(?:-\s*)?(?:antr[aä]g|frage|anfrage|eingabe|anregung)|anregung|beschwerde|\beingabe|petition",
    re.IGNORECASE,
)
#: Titel einer Eingabe aus der Einwohnerschaft (strenger als die Art: „Anregung“ allein kommt in vielen Titeln vor)
EINWOHNER_TITEL: Final = re.compile(
    r"bürger\s*(?:-\s*)?(?:antr[aä]g|brief|eingabe|anregung)|"
    r"einwohner\s*(?:-\s*)?(?:antr[aä]g|frage|anfrage|eingabe)|"
    r"anregungen?\s+(?:und|u\.|&|bzw\.?)\s+beschwerden?|(?:anregung|beschwerde|eingabe)\s+(?:gem\.?|gemäß|nach)\s*§|"
    r"§\s*24\s*go\b|petition",
    re.IGNORECASE,
)
#: Vorgangsart der Bauordnung (Bauantrag, Voranfrage, Vorbescheid, Fällgenehmigung)
BAU_ART: Final = re.compile(
    r"bau\s*(?:-\s*)?(?:antr[aä]g|voranfrage|vorbescheid|genehmigung|ordnung|aufsicht)|"
    r"fäll\s*(?:-\s*)?(?:genehmigung|antrag)",
    re.IGNORECASE,
)
#: Titel eines Vorgangs zu einem privaten Bauvorhaben
BAU_TITEL: Final = re.compile(
    r"bau\s*(?:-\s*)?(?:antr[aä]g|voranfrage|vorbescheid|genehmigung)|nutzungsänderung|"
    r"§\s*3[1456]\s*(?:abs\.?\s*\d\s*)?baugb|einvernehmen\s+(?:der\s+(?:gemeinde|stadt)\s+)?(?:gem\.?|gemäß|nach)\s*§\s*36|"
    r"befreiung\s+von\s+(?:den\s+)?festsetzungen|fäll\s*(?:-\s*)?(?:genehmigung|antrag)",
    re.IGNORECASE,
)

# --- Menschen ohne Amt (Issue #1560) ---------------------------------------------------------------------------------

#: Personalangelegenheiten und Vorschlagslisten mit Privatpersonen (Schöffinnen und Schöffen)
PERSONAL_MUSTER: Final = re.compile(
    r"personalangelegenheit|personalsache|stellenbesetzung|höhergruppierung|beförderung\s+(?:von|der|des)|"
    r"einstellung\s+(?:einer|eines|von)\s|abmahnung|disziplinar|dienstaufsichtsbeschwerde|"
    r"versetzung\s+in\s+den\s+ruhestand|schöff|vorschlagsliste",
    re.IGNORECASE,
)
#: Einwendungen und Stellungnahmen aus der Öffentlichkeit (Bauleitplanung, Planfeststellung)
EINWENDUNGEN_MUSTER: Final = re.compile(
    r"einwendung|einwender|abwägung|stellungnahmen?\s+(?:aus\s+)?der\s+öffentlichkeit|"
    r"anregungen\s+(?:aus\s+)?der\s+öffentlichkeit",
    re.IGNORECASE,
)
#: Einzelfälle mit Privatpersonen: Forderungen, Widersprüche, Grundstücksgeschäfte, Hilfen
EINZELFALL_MUSTER: Final = re.compile(
    r"stundung|niederschlagung|erlass\s+(?:von|einer)\s+forderung|widerspruch\s+(?:gegen|des|der|von)\s|"
    r"vorkaufsrecht|grundstücks\s*(?:-\s*)?(?:angelegenheit|verkauf|ankauf|kauf|tausch)|erbbaurecht|"
    r"einbürgerung|härtefall|zwangsvollstreckung|zwangsversteigerung",
    re.IGNORECASE,
)

#: Angaben zu Privatpersonen im Text eines Dokuments. PostgreSQL (``~*``), SQLite (Tests) und Python lesen das Muster
#: gleich: nur Zeichenklassen, ``\s``, Wiederholungen und Alternativen, keine Wortgrenzen und Rückbezüge
TEXT_MUSTER: Final = (
    r"geb(\.|oren)\s+am\s+[0-9]|geburtsdatum|geburtsname|wohnhaft|"
    r"iban\s*:?\s*[a-z]{2}[0-9]{2}|"
    r"steuer-?id|steueridentifikationsnummer|sozialversicherungsnummer|personalausweisnummer|"
    r"unterschriftenliste|"
    r"@(gmx|web|gmail|googlemail|t-online|yahoo|hotmail|outlook|freenet|arcor|aol|icloud|posteo|mailbox)\.[a-z]"
)
_TEXT: Final = re.compile(TEXT_MUSTER, re.IGNORECASE)


def ort_nach_art(paper_type: str | None, name: str | None) -> str:
    """``EINWOHNERSCHAFT`` oder ``BAUORDNUNG``, wenn Art oder Titel auf eine Privatanschrift schließen lassen."""
    art = paper_type or ""
    titel = name or ""
    if EINWOHNER_ART.search(art) or EINWOHNER_TITEL.search(titel):
        return EINWOHNERSCHAFT
    if BAU_ART.search(art) or BAU_TITEL.search(titel):
        return BAUORDNUNG
    return ""


def grund_nach_art(paper_type: str | None, name: str | None) -> str:
    """Grund des Personenbezugs nach Art und Titel (Privatanschrift zuerst), sonst leer."""
    eigener = ort_nach_art(paper_type, name)
    if eigener:
        return eigener
    worte = f"{paper_type or ''} {name or ''}"
    if PERSONAL_MUSTER.search(worte):
        return PERSONAL
    if EINWENDUNGEN_MUSTER.search(worte):
        return EINWENDUNGEN
    if EINZELFALL_MUSTER.search(worte):
        return EINZELFALL
    return ""


def im_text(text: str | None) -> bool:
    """Nennt der Text Angaben zu Privatpersonen (``TEXT_MUSTER``)?"""
    return bool(text) and _TEXT.search(text or "") is not None


def ohne_volltext(
    paper_type: str | None, name: str | None, texte: Iterable[str | None] = (), dokumente_mit_angaben: bool = False
) -> bool:
    """
    Gehört der Volltext nicht in den Suchindex? Nach Art und Titel des Vorgangs, nach den übergebenen Texten und nach
    ``dokumente_mit_angaben`` (nennt ein Dokument des Vorgangs Angaben zu Privatpersonen, ermittelt vom Aufrufer).
    Für eine Datei ohne Vorgang (Sitzung) Art und Titel leer lassen: Dann entscheidet ihr eigener Text.
    """
    return bool(grund_nach_art(paper_type, name)) or any(im_text(text) for text in texte) or dokumente_mit_angaben
