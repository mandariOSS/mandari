# SPDX-License-Identifier: AGPL-3.0-or-later
"""
RIS-Ereignisse des Ingestors: aus dem alten und dem neuen Stand eines Objekts wird ein Ereignis.

Der Ingestor ist der Eingangsadapter der Datendrehscheibe für fremde Ratsinformationssysteme
(``docs/adr/20260929-ereignistechnik-postgres.md``, ``docs/adr/20260929-ereignisvertraege.md``). Er
meldet Änderungen mit denselben Verträgen wie mandari Session (``mandari/hub/contracts/schemas/``):

==============  =====================================================================
Objekt          Ereignis
==============  =====================================================================
Meeting         ``ris.meeting.scheduled`` (neu erkannt), ``ris.meeting.changed``
Paper           ``ris.paper.released`` (neu erkannt), ``ris.paper.changed``
AgendaItem      ``ris.agendaitem.changed`` (``added``, ``changed``, ``moved``, ``deleted``)
Consultation    ``ris.consultation.changed`` (``added``, ``scheduled``, ``changed``)
File            ``ris.file.changed`` (``added``, ``replaced``, ``renamed``; ``enriched``: Text, Seitenzahl
                oder Prüfsumme gespeichert), ``ris.file.text_extracted`` (Text erkannt, Sichtbarkeit ``intern``)
Organization    ``ris.organization.changed`` (``added``, ``changed``)
Person          ``ris.person.changed`` (``added``, ``changed``)
Membership      ``ris.membership.changed`` (``added``, ``changed``)
Location        ``ris.location.changed`` (``added``, ``changed``)
LegislativeTerm ``ris.legislativeterm.changed`` (``added``, ``changed``)
Body            ``ris.body.changed`` (``added``, ``changed``)
alle Typen      ``ris.object.depublished`` (Löschmarkierung der Quelle)
==============  =====================================================================

Die Löschmarkierung eines nichtöffentlichen Tagesordnungspunkts ist keine Rücknahme (öffentliche
Empfänger haben ihn nie gesehen): Sie erscheint als ``ris.agendaitem.changed`` mit ``deleted``.

Jeder Typ des RIS-Bestands meldet damit Änderungen und Löschmarkierung (Issue #553).

Regeln:

- **Nur echte Änderungen.** Ein Upsert ohne inhaltliche Änderung ergibt kein Ereignis. Verglichen
  wird das Objekt der Quelle (``raw_json``) Feld für Feld, fachlich statt wörtlich
  (``comparable``): Listen sind Mengen, ihre Reihenfolge und doppelte Einträge zählen nicht (manche
  Quellen sortieren etwa ``participant`` bei jedem Abruf anders, Issue #553), außer in GeoJSON;
  ``null``, leere Listen, leere Objekte und leerer Text gelten als fehlendes Feld. ``created``,
  ``modified`` und der Content-Hash zählen auf keiner Ebene: Manche Quellen stempeln sie bei jedem
  Abruf neu. ``type`` zählt nur mit dem Namen der Klasse, nicht mit der OParl-Version im Namensraum:
  Die Bezirksregierung Köln bettet Mitgliedschaften als ``…/1.0/Membership`` in die Person ein und
  liefert sie in der eigenen Liste als ``…/1.1/Membership`` (Issue #1025). Der
  Rückverweis auf das übergeordnete Objekt (``meeting`` am Tagesordnungspunkt, ``paper`` an der
  Beratung, ``paper``/``meeting``/``agendaItem`` an der Datei, ``person`` an der Mitgliedschaft,
  ``body`` an der Wahlperiode, die Rückreferenzen eines Orts) zählt ebenfalls nicht: Eingebettet
  fehlt er, in der eigenen Liste steht er, und jeder Vollabgleich schriebe sonst beide Fassungen
  abwechselnd. Dasselbe gilt für ``body`` an eingebetteten Objekten (Tagesordnungspunkt, Beratung,
  Datei, Mitgliedschaft), das manche Quellen nur in der eigenen Liste nennen.
- **Zuordnungen zählen mit.** Ändert ein Abgleich nur die Zuordnung im Bestand und nicht das Objekt
  der Quelle, ist das trotzdem eine Änderung: Eine Datei hängt erstmals an einer Vorlage oder
  Sitzung (``added`` mit der neuen Zugehörigkeit) oder woanders als bisher (dazu die frühere in
  ``previous_paper`` usw.), die Gremien einer Sitzung oder die Orte einer Vorlage werden erstmals
  auflösbar (``changed`` mit ``organization`` bzw. ``location``).
- **Nur Kennungen.** Die Nutzlast nennt Kennungen, Codes und die Namen geänderter Felder, nie
  Inhalte. Feldnamen folgen OParl (``name``, ``paperType``); Erweiterungen mit Namensraum erscheinen
  mit Unterstrich (``mandari:meetingFormat`` als ``mandari_meetingFormat``), weil der Vertrag nur
  Buchstaben, Ziffern und Unterstrich zulässt. Felder, die auch so nicht darstellbar sind, werden
  nicht genannt.
- **Kennungen.** Das Objekt selbst trägt die Kennung seiner Zeile im RIS-Bestand; der Ingestor
  vergibt sie als kanonische Kennung (``mandari_oparl.ids.canonical_id``). Bezüge auf andere
  Objekte, die nur als URL vorliegen, werden mit derselben Funktion gebildet – bei umgezogenen
  Quellen auf der festgeschriebenen Basis ihrer Kennungen (``ids``, ``mandari_oparl.ids.IdBases``,
  Issue #733), wie die Kennungen der Objekte selbst.
- **Sichtbarkeit.** Was der Ingestor liest, hat die Quelle veröffentlicht: ``oeffentlich``.
  Ausnahme sind Tagesordnungspunkte, die die Quelle als nichtöffentlich kennzeichnet
  (``public: false``): Ihre Ereignisse sind ``nichtoeffentlich``. Wird ein bisher öffentlicher Punkt
  nichtöffentlich, meldet zusätzlich ``ris.object.depublished`` (Grund ``nichtoeffentlich``) die
  Rücknahme an öffentliche Empfänger; wird er öffentlich, erscheint er ihnen als ``added``. Löscht
  die Quelle einen nichtöffentlichen Punkt, bleibt auch diese Meldung ``nichtoeffentlich``. Eine Datei
  an einem nichtöffentlichen Punkt ist öffentlich (die Quelle veröffentlicht sie, die Schnittstelle gibt
  sie aus): Ihr Ereignis ist ``oeffentlich``, nennt den Punkt aber nicht (``without_agenda_item``,
  Issue #1229). Die Texterkennung (``ris.file.text_extracted``) ist laut Vertrag ``intern``: eine
  Anreicherung des Bestands, keine Veröffentlichung der Quelle; die Nutzlast nennt nur Datei, Verfahren
  und Länge. Was davon die Schnittstelle ausgibt (Text, Seitenzahl, Prüfsumme), meldet öffentlich
  ``ris.file.changed`` mit ``enriched`` (``enriched_events``), nur mit der Kennung der Datei.

Dieses Modul braucht nur die Standardbibliothek und ``mandari_oparl``; die Vertragstests der
Drehscheibe laden es ohne die übrige Umgebung des Ingestors
(``mandari/hub/contracts/tests/test_ingestor_events.py``).
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, replace
from typing import Any, Final
from uuid import UUID, uuid4

from mandari_oparl.ids import IdBases, canonical_id
from mandari_oparl.qualitaet import sitzungsangaben

#: Schemaversion aller Ereignisse dieses Moduls.
VERSION: Final = 1

OEFFENTLICH: Final = "oeffentlich"
NICHTOEFFENTLICH: Final = "nichtoeffentlich"
INTERN: Final = "intern"
UPSERT: Final = "upsert"
DELETE: Final = "delete"
#: Entfernung aus Datenschutzgründen: Abnehmer des Änderungsfeeds entfernen das Objekt auch aus Kopien
REDACT: Final = "redact"
#: ``ris.file.changed``: von mandari ergänzte Angaben der Datei geändert (Text, Seitenzahl, Prüfsumme)
ENRICHED: Final = "enriched"

#: Gründe einer Rücknahme (wie im Änderungsfeed).
REASON_DELETED_AT_SOURCE: Final = "quelle_geloescht"
REASON_NOT_PUBLIC: Final = "nichtoeffentlich"
#: Aus Datenschutzgründen entfernt (``insight_core.models.REASON_PRIVACY``). Diesen Grund setzt nur der Betrieb, nie
#: der Abgleich; eine solche Markierung hebt der Abgleich auch nicht auf (``database.keeps_withdrawal``).
REASON_PRIVACY: Final = "datenschutz"

#: Entity-Typ des Ingestors -> kanonischer Typ (``aggregate_type`` der Hülle).
AGGREGATE_TYPES: Final[dict[str, str]] = {
    "body": "Body",
    "organization": "Organization",
    "person": "Person",
    "membership": "Membership",
    "legislativeterm": "LegislativeTerm",
    "meeting": "Meeting",
    "agendaitem": "AgendaItem",
    "paper": "Paper",
    "consultation": "Consultation",
    "file": "File",
    "location": "Location",
}

#: Felder ohne Aussage über eine Änderung, auf jeder Ebene (wie ``VOLATILE_HASH_FIELDS`` der Scraper).
VOLATILE_FIELDS: Final = frozenset({"modified", "created", "mandari:contentHash"})
#: Felder, deren Listen geordnet verglichen werden: In GeoJSON trägt die Reihenfolge die Bedeutung
#: (Länge vor Breite, Verlauf einer Linie oder Fläche).
ORDERED_FIELDS: Final = frozenset({"geojson"})
#: Typangabe eines Objekts; verglichen wird nur der Klassenname (``_type_name``).
TYPE_FIELD: Final = "type"
#: OParl-Typ-URL mit Versionsnummer im Namensraum, z. B. ``https://schema.oparl.org/1.0/Membership``.
_TYPE_URL: Final = re.compile(r"^https?://schema\.oparl\.org/[0-9.]+/(?P<name>[A-Za-z]+)/?$")
#: Verweis auf die Kommune an eingebetteten Objekten; manche Quellen nennen ihn nur in der eigenen Liste
#: (Bezirksregierung Köln: ``AgendaItem.body``, Issue #1025).
BODY_BACKREF: Final = frozenset({"body"})
#: Rückverweise auf das übergeordnete Objekt; eingebettet fehlen sie.
AGENDA_ITEM_BACKREFS: Final = frozenset({"meeting"}) | BODY_BACKREF
CONSULTATION_BACKREFS: Final = frozenset({"paper"}) | BODY_BACKREF
FILE_BACKREFS: Final = frozenset({"paper", "meeting", "agendaItem"}) | BODY_BACKREF
#: In einer Person eingebettet fehlt der Mitgliedschaft die Person (OParl 1.1, ``Membership.person``).
MEMBERSHIP_BACKREFS: Final = frozenset({"person"}) | BODY_BACKREF
#: In der Kommune eingebettet fehlt der Wahlperiode die Kommune (``LegislativeTerm.body``).
LEGISLATIVE_TERM_BACKREFS: Final = frozenset({"body"})
#: Rückreferenzen eines Orts gibt die Quelle nur aus, wenn er nicht eingebettet ist (OParl 1.1,
#: ``Location``); sie ändern sich außerdem mit jeder Vorlage oder Sitzung, die den Ort nennt. Ob ein
#: Ort einer Vorlage oder Sitzung zugeordnet ist, meldet deren Ereignis.
LOCATION_BACKREFS: Final = frozenset({"bodies", "organizations", "persons", "meetings", "papers"})
#: Felder einer Datei, deren Änderung eine neue Fassung bedeutet (``replaced``).
FILE_CONTENT_FIELDS: Final = frozenset(
    {
        "accessUrl",
        "downloadUrl",
        "externalServiceUrl",
        "size",
        "sha1Checksum",
        "sha512Checksum",
        "mimeType",
        "date",
        "text",
        "masterFile",
        "derivativeFile",
    }
)
FILE_NAME_FIELDS: Final = frozenset({"name", "fileName"})

#: Feldnamen, wie sie die Verträge in ``changed`` zulassen.
_FIELD_NAME: Final = re.compile(r"^[a-z][A-Za-z0-9_]{0,63}$")
#: Verfahren der Texterkennung als Code (Vertrag ``ris.file.text_extracted``, Feld ``method``).
_METHOD: Final = re.compile(r"^[a-z][a-z0-9_]{0,31}$")
#: Verfahren, wenn der Code nicht darstellbar ist.
METHOD_UNKNOWN: Final = "unbekannt"
MAX_CHANGED: Final = 64
MAX_ORGANIZATIONS: Final = 50


@dataclass(frozen=True)
class Prior:
    """Stand einer Zeile vor dem Upsert."""

    raw_json: Mapping[str, Any]
    deleted: bool = False
    #: Sitzung eines Tagesordnungspunkts oder einer Datei vor dem Upsert
    meeting_id: UUID | None = None
    #: Vorlage einer Datei vor dem Upsert
    paper_id: UUID | None = None
    #: Tagesordnungspunkt einer Datei vor dem Upsert
    agenda_item_id: UUID | None = None
    #: Kennzeichen ``public`` eines Tagesordnungspunkts vor dem Upsert
    public: bool = True
    #: Ergebnis eines Tagesordnungspunkts vor dem Upsert (Spalte, auch aus der Beschlussdatei)
    result: str | None = None
    #: Grund der Löschmarkierung vor dem Upsert (leer ohne Markierung und bei Markierungen ohne Grund)
    deletion_reason: str | None = None

    @property
    def withheld(self) -> bool:
        """
        Die Zeile ist aus Datenschutzgründen zurückgenommen: Der Upsert lässt die Markierung stehen, und das Objekt
        erscheint in keinem Ereignis. Ohne diese Prüfung gälte die stehen gebliebene Markierung in jedem Abgleich
        als „wieder geliefert“ (``added``), und Abnehmer erführen Kennung und Inhalt erneut.
        """
        return self.deleted and self.deletion_reason == REASON_PRIVACY


@dataclass(frozen=True)
class Draft:
    """Ein Ereignis ohne Angaben zur Herkunft; Mandant, Kommune und Korrelation ergänzt der Speicher."""

    type: str
    aggregate_type: str
    aggregate_id: UUID
    payload: dict[str, Any]
    visibility: str = OEFFENTLICH
    operation: str = UPSERT
    version: int = VERSION


# --- Vergleich -----------------------------------------------------------------------------------


def _is_empty(value: Any) -> bool:
    return value is None or (isinstance(value, str | Mapping | list | tuple) and len(value) == 0)


#: Obergrenzen des Vergleichs. Eine ungeordnete Liste wird zur sortierten Menge der JSON-Texte ihrer Einträge; liegt
#: eine solche Liste in einer anderen, steht der innere Text maskiert im äußeren, und Anführungszeichen wie
#: Rückstriche verdoppeln sich je Ebene. Ohne Grenze reichen wenige hundert Byte einer Quelle mit tief geschachtelten
#: Listen für Gigabytes im Ingestor. Echte OParl-Objekte bleiben weit darunter (zwei bis vier Listenebenen).
MAX_COMPARE_DEPTH: Final = 64
MAX_COMPARE_KEY_CHARS: Final = 16 * 1024 * 1024


class _CompareLimitError(Exception):
    """Der Vergleichswert würde die Obergrenzen überschreiten; der Aufrufer nimmt die Prüfsumme des Rohwerts."""


class _Budget:
    """Zeichen, die die Sortierschlüssel eines Vergleichs zusammen noch belegen dürfen."""

    __slots__ = ("left",)

    def __init__(self, limit: int = MAX_COMPARE_KEY_CHARS) -> None:
        self.left = limit


def _sort_key(value: Any, budget: _Budget) -> str:
    key = json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"), default=str)
    budget.left -= len(key)
    if budget.left < 0:
        raise _CompareLimitError
    return key


def _digest(value: Any) -> str:
    """
    Prüfsumme des Rohwerts ohne Mengenbildung: linear in der Größe, Reihenfolge der Listen zählt.

    Ersatz für Werte über den Obergrenzen. Flüchtige Felder der obersten Ebene bleiben außen vor, damit sich die
    Prüfsumme nicht mit jedem ``modified`` ändert. Der Wert wird ohne Rekursion durchlaufen (eigener Stapel), die
    Prüfsumme ist deshalb auch bei beliebig tiefer Schachtelung bestimmt: gleicher Inhalt, gleiche Prüfsumme. Nur
    ein Wert, der sich selbst enthält, ist nicht darstellbar; er ergibt jedes Mal ein anderes Ergebnis und gilt
    damit in jedem Lauf als geändert, statt dass eine Änderung unbemerkt bleibt.
    """
    if isinstance(value, Mapping):
        value = {key: item for key, item in value.items() if key not in VOLATILE_FIELDS}
    digest = hashlib.sha256()
    open_containers: set[int] = set()
    # Einträge des Stapels: ("wert", Wert), ("text", Bytes der kanonischen Form) oder ("ende", id des Behälters)
    stack: list[tuple[str, Any]] = [("wert", value)]
    while stack:
        kind, item = stack.pop()
        if kind == "text":
            digest.update(item)
        elif kind == "ende":
            open_containers.discard(item)
        elif isinstance(item, Mapping | list | tuple):
            if id(item) in open_containers:
                return f"nicht-vergleichbar:{uuid4().hex}"
            open_containers.add(id(item))
            stack.append(("ende", id(item)))
            if isinstance(item, Mapping):
                stack.append(("text", b"}"))
                for key, child in sorted(((str(key), child) for key, child in item.items()), reverse=True, key=_key):
                    stack.append(("text", b","))
                    stack.append(("wert", child))
                    stack.append(("text", json.dumps(key, ensure_ascii=False).encode("utf-8") + b":"))
                stack.append(("text", b"{"))
            else:
                stack.append(("text", b"]"))
                for child in reversed(item):
                    stack.append(("text", b","))
                    stack.append(("wert", child))
                stack.append(("text", b"["))
        else:
            digest.update(json.dumps(item, ensure_ascii=False, default=str).encode("utf-8"))
    return "sha256:" + digest.hexdigest()


def _key(entry: tuple[str, Any]) -> str:
    return entry[0]


def _type_name(value: Any) -> Any:
    """Klassenname einer OParl-Typ-URL ohne Version (``…/1.0/Membership`` -> ``Membership``), sonst der Wert."""
    if isinstance(value, str):
        match = _TYPE_URL.match(value)
        if match:
            return match.group("name")
    return value


def _field(key: str, value: Any, ordered: bool, depth: int, budget: _Budget) -> Any:
    if key == TYPE_FIELD:
        value = _type_name(value)
    return _comparable(value, ordered or key in ORDERED_FIELDS, depth, budget)


def _comparable(value: Any, ordered: bool, depth: int, budget: _Budget) -> Any:
    if depth > MAX_COMPARE_DEPTH:
        raise _CompareLimitError
    result: Any
    if isinstance(value, Mapping):
        result = {}
        for key, item in value.items():
            if key in VOLATILE_FIELDS:
                continue
            item = _field(key, item, ordered, depth + 1, budget)
            if item is not None:
                result[key] = item
    elif isinstance(value, list | tuple):
        items = [_comparable(item, ordered, depth + 1, budget) for item in value]
        result = items if ordered else sorted({_sort_key(item, budget) for item in items if item is not None})
    else:
        result = value
    return None if _is_empty(result) else result


def _comparable_field(key: str, value: Any, *, ordered: bool = False) -> Any:
    """Vergleichswert des Felds ``key``: ``type`` als Klassenname, sonst wie :func:`comparable`."""
    try:
        return _field(key, value, ordered, 0, _Budget())
    except (_CompareLimitError, RecursionError):
        return _digest(value)


def comparable(value: Any, *, ordered: bool = False) -> Any:
    """
    Fachlicher Vergleichswert eines Felds der Quelle; gleiche Werte bedeuten: nichts geändert.

    - ``created``, ``modified`` und der Content-Hash fehlen auf jeder Ebene (``VOLATILE_FIELDS``).
    - ``type`` zählt auf jeder Ebene nur mit dem Klassennamen, ohne die OParl-Version (``_type_name``).
    - Listen werden zu Mengen: Reihenfolge und doppelte Einträge zählen nicht. Quellen liefern
      Verweislisten wie ``participant`` von Abruf zu Abruf unterschiedlich sortiert (Issue #553).
      Eingebettete Objekte werden dabei als Ganzes verglichen; ändert sich eines, ändert sich die
      Liste. Ausnahme sind Werte unter ``ORDERED_FIELDS`` (``ordered``).
    - ``null``, leere Listen, leere Objekte und leerer Text gelten als fehlend (``None``).
    - Über den Obergrenzen (``MAX_COMPARE_DEPTH``, ``MAX_COMPARE_KEY_CHARS``) steht die Prüfsumme des Rohwerts
      (:func:`_digest`): weiterhin gleich bei gleichem Inhalt, aber die Reihenfolge der Listen zählt dann.
    """
    try:
        return _comparable(value, ordered, 0, _Budget())
    except (_CompareLimitError, RecursionError):
        return _digest(value)


def content_fingerprint(raw: Mapping[str, Any]) -> str:
    """
    Prüfsumme des fachlichen Inhalts eines Objekts (:func:`comparable`): gleich, solange der Vergleich keine
    Änderung sieht.

    Für Quellen ohne verlässliche Zeitstempel (OParl 1.0, ``timestamps_unreliable``) entscheidet sie, ob ein
    Objekt neu geschrieben wird. Listen gehen wie im Vergleich als Mengen ein: gremien.info liefert dieselbe
    Person in den Listen mehrerer Kommunen mit den Mitgliedschaften in anderer Reihenfolge; eine Prüfsumme über
    die wörtliche Antwort schrieb sie deshalb in jedem Lauf neu (Issue #1025).
    """
    value = comparable(dict(raw))
    canonical = json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"), default=str)
    return "sha256:" + hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def differing_keys(
    old: Mapping[str, Any] | None, new: Mapping[str, Any] | None, ignore: Iterable[str] = ()
) -> list[str]:
    """
    Schlüssel der obersten Ebene, deren Wert sich fachlich geändert hat (``comparable``), sortiert
    (Schreibweise der Quelle).
    """
    old, new = old or {}, new or {}
    skip = VOLATILE_FIELDS.union(ignore)
    return sorted(
        key
        for key in old.keys() | new.keys()
        if key not in skip and _comparable_field(key, old.get(key)) != _comparable_field(key, new.get(key))
    )


def field_name(key: str) -> str | None:
    """Feldname, wie ihn die Verträge zulassen, oder ``None``, wenn er nicht darstellbar ist."""
    name = key.replace(":", "_")
    return name if _FIELD_NAME.fullmatch(name) else None


def field_names(keys: Iterable[str]) -> list[str]:
    """Darstellbare Feldnamen zu geänderten Schlüsseln: eindeutig, sortiert, höchstens ``MAX_CHANGED``."""
    names = sorted({name for name in map(field_name, keys) if name is not None})
    return names[:MAX_CHANGED]


def reference(value: Any, ids: IdBases | None = None) -> str | None:
    """
    Kanonische Kennung zu einem Verweis: URL oder eingebettetes Objekt mit ``id``.

    ``ids``: festgeschriebene Basen umgezogener Quellen (Issue #733); ohne Angabe ist die URL kanonisch.
    """
    if isinstance(value, Mapping):
        value = value.get("id")
    if isinstance(value, str) and value:
        return str(ids.id(value) if ids else canonical_id(value))
    return None


def references(value: Any, ids: IdBases | None = None) -> list[str]:
    """Kanonische Kennungen zu einem Verweis oder einer Liste von Verweisen, ohne Doppelte."""
    items = value if isinstance(value, list | tuple) else [value]
    found: list[str] = []
    for item in items:
        ref = reference(item, ids)
        if ref is not None and ref not in found:
            found.append(ref)
    return found


def _first_reference(value: Any, ids: IdBases | None = None) -> str | None:
    refs = references(value, ids)
    return refs[0] if refs else None


# --- Ereignisse je Objekt --------------------------------------------------------------------------


def meeting_events(
    meeting_id: UUID,
    raw: Mapping[str, Any],
    prior: Prior | None,
    *,
    organizations_changed: bool = False,
    ids: IdBases | None = None,
) -> list[Draft]:
    """
    ``ris.meeting.scheduled`` für eine neu erkannte, ``ris.meeting.changed`` für eine geänderte Sitzung.

    ``organizations_changed``: Der Upsert hat die Zuordnung der Gremien geändert, etwa weil ein Gremium
    erst jetzt im Bestand steht. Das zählt als Änderung von ``organization``, auch wenn die Quelle
    dasselbe Objekt liefert.
    """
    payload: dict[str, Any] = {"meeting": str(meeting_id)}
    organizations = references(raw.get("organization"), ids)
    if prior is None or prior.deleted:
        if 0 < len(organizations) <= MAX_ORGANIZATIONS:
            payload["organizations"] = organizations
        return [Draft("ris.meeting.scheduled", "Meeting", meeting_id, payload)]
    keys = differing_keys(prior.raw_json, raw)
    if organizations_changed:
        keys.append("organization")
    names = field_names(keys)
    if not names:
        return []
    payload["changed"] = names
    # Wie in der Spalte: auch eine Absage, die die Quelle nur in den Namen schreibt (Issue #1441)
    payload["cancelled"] = sitzungsangaben(raw).abgesagt
    if 0 < len(organizations) <= MAX_ORGANIZATIONS:
        payload["organizations"] = organizations
    return [Draft("ris.meeting.changed", "Meeting", meeting_id, payload)]


def paper_events(
    paper_id: UUID, raw: Mapping[str, Any], prior: Prior | None, *, locations_changed: bool = False
) -> list[Draft]:
    """
    ``ris.paper.released`` für eine neu erkannte, ``ris.paper.changed`` für eine geänderte Vorlage.

    ``locations_changed``: Der Upsert hat die Vorlage mit einem Ort verknüpft, der ihr bisher nicht
    zugeordnet war. Das zählt als Änderung von ``location``.
    """
    payload: dict[str, Any] = {"paper": str(paper_id)}
    if prior is None or prior.deleted:
        return [Draft("ris.paper.released", "Paper", paper_id, payload)]
    keys = differing_keys(prior.raw_json, raw)
    if locations_changed:
        keys.append("location")
    names = field_names(keys)
    if not names:
        return []
    payload["changed"] = names
    return [Draft("ris.paper.changed", "Paper", paper_id, payload)]


def agenda_item_events(
    item_id: UUID,
    raw: Mapping[str, Any],
    prior: Prior | None,
    *,
    meeting_id: UUID,
    public: bool,
    result_changed: bool = False,
) -> list[Draft]:
    """
    ``ris.agendaitem.changed``; bei Wechsel in den nichtöffentlichen Teil zusätzlich die Rücknahme.

    ``result_changed``: Das Ergebnis im Bestand ändert sich, auch wenn die Quelle es nicht in ``result`` nennt, sondern
    nur in der Beschlussdatei (``mandari_oparl.beschlussdatei``). Das zählt als Änderung von ``result``.
    """
    visibility = OEFFENTLICH if public else NICHTOEFFENTLICH
    payload: dict[str, Any] = {"agenda_item": str(item_id), "meeting": str(meeting_id)}
    if prior is None or prior.deleted or (public and not prior.public):
        # Neu, nach einer Löschmarkierung wieder geliefert oder jetzt öffentlich: Für die Empfänger
        # dieser Sichtbarkeit gibt es den Punkt erst ab hier.
        payload["change"] = "added"
        return [Draft("ris.agendaitem.changed", "AgendaItem", item_id, payload, visibility)]

    keys = differing_keys(prior.raw_json, raw, AGENDA_ITEM_BACKREFS)
    if result_changed and "result" not in keys:
        keys.append("result")
    moved = prior.meeting_id is not None and prior.meeting_id != meeting_id
    if not keys and not moved:
        return []
    payload["change"] = "moved" if moved else "changed"
    names = field_names(keys)
    if names:
        payload["changed"] = names
    if moved:
        payload["previous_meeting"] = str(prior.meeting_id)
    drafts = [Draft("ris.agendaitem.changed", "AgendaItem", item_id, payload, visibility)]
    if prior.public and not public:
        # Öffentliche Empfänger sehen das nichtöffentliche Ereignis nicht; ihnen gilt der Punkt als
        # zurückgenommen.
        drafts.insert(0, depublished_draft("agendaitem", item_id, REASON_NOT_PUBLIC))
    return drafts


def consultation_events(
    consultation_id: UUID,
    raw: Mapping[str, Any],
    prior: Prior | None,
    *,
    paper_id: UUID | None = None,
    paper_external_id: str | None = None,
    ids: IdBases | None = None,
    agenda_item_id: UUID | None = None,
    paper_linked: bool = False,
) -> list[Draft]:
    """
    ``ris.consultation.changed``; ohne bekannte Vorlage lässt sich die Beratung nicht melden.

    ``agenda_item_id``: Zeile des Tagesordnungspunkts im Bestand. Sie gilt vor der aus der Adresse gerechneten
    Kennung: Eine umgeschriebene Zeile behält ihre Kennung (ADR kanonisches Modell, Nachträge #88 und #863), und
    Ereignisse verweisen nur auf Zeilen des Bestands.

    ``paper_linked``: Die Zeile hat gerade erst ihre Vorlage bekommen (``link_consultations_to_papers``). Das gilt als
    Änderung; der Verweis selbst zählt sonst nicht, weil er eingebettet fehlt.
    """
    paper = str(paper_id) if paper_id is not None else reference(paper_external_id or raw.get("paper"), ids)
    if paper is None:
        return []
    payload: dict[str, Any] = {"consultation": str(consultation_id), "paper": paper}
    if prior is None or prior.deleted:
        payload["change"] = "added"
    else:
        keys = differing_keys(prior.raw_json, raw, CONSULTATION_BACKREFS)
        if paper_linked:
            keys.append("paper")
        if not keys:
            return []
        newly_scheduled = not prior.raw_json.get("meeting") and bool(raw.get("meeting"))
        payload["change"] = "scheduled" if newly_scheduled else "changed"
        names = field_names(keys)
        if names:
            payload["changed"] = names
    for name, value in (
        ("organization", raw.get("organization")),
        ("meeting", raw.get("meeting")),
        # ALLRIS schreibt "agendaitem" (src/client/oparl_compat.py, consultation_agenda_item)
        ("agenda_item", raw.get("agendaItem") or raw.get("agendaitem")),
    ):
        ref = _first_reference(value, ids)
        if ref is not None:
            payload[name] = str(agenda_item_id) if name == "agenda_item" and agenda_item_id is not None else ref
    return [Draft("ris.consultation.changed", "Consultation", consultation_id, payload)]


def file_events(
    file_id: UUID,
    raw: Mapping[str, Any],
    prior: Prior | None,
    *,
    paper_id: UUID | None = None,
    meeting_id: UUID | None = None,
    ids: IdBases | None = None,
    agenda_item_id: UUID | None = None,
) -> list[Draft]:
    """
    ``ris.file.changed``: ``added``, ``replaced`` (neue Fassung) oder ``renamed``.

    ``added`` gilt auch, wenn eine bekannte Datei erstmals an einer Vorlage, Sitzung oder einem
    Tagesordnungspunkt hängt (zuerst einzeln geliefert, später eingebettet); die Nutzlast nennt die neue
    Zugehörigkeit. Hängt sie jetzt an einer anderen Vorlage, Sitzung oder einem anderen Tagesordnungspunkt als
    bisher, nennen ``previous_paper``, ``previous_meeting`` bzw. ``previous_agenda_item`` die frühere (``moved_from``):
    Sie gibt die Datei nicht mehr aus, und der Änderungsfeed nennt auch sie (Issue #1229). Eine Datei, die an
    mehreren Vorlagen oder Sitzungen hängt, bleibt an der bisherigen, solange diese sie nennt
    (``DatabaseStorage._keep_parents``); sonst meldete jeder Vollabgleich den Wechsel hin und zurück.
    """
    payload: dict[str, Any] = {"file": str(file_id)}
    previous: dict[str, str] = {}
    if prior is None or prior.deleted:
        payload["change"] = "added"
    else:
        keys = differing_keys(prior.raw_json, raw, FILE_BACKREFS)
        newly_attached = (
            (paper_id is not None and prior.paper_id is None)
            or (meeting_id is not None and prior.meeting_id is None)
            or (agenda_item_id is not None and prior.agenda_item_id is None)
        )
        previous = moved_from(prior, paper_id=paper_id, meeting_id=meeting_id, agenda_item_id=agenda_item_id)
        if FILE_CONTENT_FIELDS.intersection(keys):
            payload["change"] = "replaced"
        elif FILE_NAME_FIELDS.intersection(keys):
            payload["change"] = "renamed"
        elif newly_attached or previous:
            payload["change"] = "added"
        else:
            # Übrige Angaben (z. B. Lizenz) kennt der Vertrag nicht als Änderung der Datei.
            return []
    paper = str(paper_id) if paper_id is not None else _first_reference(raw.get("paper"), ids)
    meeting = str(meeting_id) if meeting_id is not None else _first_reference(raw.get("meeting"), ids)
    agenda_item = str(agenda_item_id) if agenda_item_id is not None else _first_reference(raw.get("agendaItem"), ids)
    for name, ref in (("paper", paper), ("meeting", meeting), ("agenda_item", agenda_item)):
        if ref is not None:
            payload[name] = ref
    payload.update(previous)
    return [Draft("ris.file.changed", "File", file_id, payload)]


def moved_from(
    prior: Prior,
    *,
    paper_id: UUID | None = None,
    meeting_id: UUID | None = None,
    agenda_item_id: UUID | None = None,
) -> dict[str, str]:
    """
    Frühere Zugehörigkeit einer Datei, die jetzt woanders hängt: ``previous_paper``, ``previous_meeting`` und
    ``previous_agenda_item`` (Vertrag ``ris.file.changed``). Ohne neue Angabe bleibt die bisherige stehen und zählt
    nicht; ebenso eine erstmalige Zugehörigkeit.
    """
    previous: dict[str, str] = {}
    for name, new, old in (
        ("previous_paper", paper_id, prior.paper_id),
        ("previous_meeting", meeting_id, prior.meeting_id),
        ("previous_agenda_item", agenda_item_id, prior.agenda_item_id),
    ):
        if new is not None and old is not None and new != old:
            previous[name] = str(old)
    return previous


def _changed_events(
    event_type: str,
    aggregate_type: str,
    key: str,
    object_id: UUID,
    raw: Mapping[str, Any],
    prior: Prior | None,
    *,
    ignore: Iterable[str] = (),
    refs: Mapping[str, UUID | None] | None = None,
) -> list[Draft]:
    """
    ``added`` für ein neu erkanntes oder wieder geliefertes Objekt, sonst ``changed`` mit den geänderten Feldern.

    ``ignore``: Rückverweise, die nicht zählen. ``refs``: Bezüge, die die Nutzlast zusätzlich nennt (ohne ``None``).
    """
    payload: dict[str, Any] = {key: str(object_id)}
    if prior is None or prior.deleted:
        payload["change"] = "added"
    else:
        names = field_names(differing_keys(prior.raw_json, raw, ignore))
        if not names:
            return []
        payload["change"] = "changed"
        payload["changed"] = names
    for name, ref in (refs or {}).items():
        if ref is not None:
            payload[name] = str(ref)
    return [Draft(event_type, aggregate_type, object_id, payload)]


def organization_events(organization_id: UUID, raw: Mapping[str, Any], prior: Prior | None) -> list[Draft]:
    """``ris.organization.changed``: Gremium neu erkannt (``added``) oder geändert (``changed``)."""
    return _changed_events("ris.organization.changed", "Organization", "organization", organization_id, raw, prior)


def person_events(person_id: UUID, raw: Mapping[str, Any], prior: Prior | None) -> list[Draft]:
    """``ris.person.changed``: Person neu erkannt (``added``) oder geändert (``changed``)."""
    return _changed_events("ris.person.changed", "Person", "person", person_id, raw, prior)


def membership_events(
    membership_id: UUID,
    raw: Mapping[str, Any],
    prior: Prior | None,
    *,
    person_id: UUID | None = None,
    organization_id: UUID | None = None,
) -> list[Draft]:
    """
    ``ris.membership.changed``: Mitgliedschaft neu erkannt (``added``) oder geändert (``changed``).

    Die Nutzlast nennt Person und Gremium (Kennungen der Zeilen im Bestand), damit Empfänger etwa die
    Funktion einer Person nachziehen, ohne die Mitgliedschaft zu lesen.
    """
    return _changed_events(
        "ris.membership.changed",
        "Membership",
        "membership",
        membership_id,
        raw,
        prior,
        ignore=MEMBERSHIP_BACKREFS,
        refs={"person": person_id, "organization": organization_id},
    )


def location_events(location_id: UUID, raw: Mapping[str, Any], prior: Prior | None) -> list[Draft]:
    """``ris.location.changed``: Ort neu erkannt (``added``) oder geändert (``changed``), ohne Rückreferenzen."""
    return _changed_events(
        "ris.location.changed", "Location", "location", location_id, raw, prior, ignore=LOCATION_BACKREFS
    )


def legislative_term_events(term_id: UUID, raw: Mapping[str, Any], prior: Prior | None) -> list[Draft]:
    """``ris.legislativeterm.changed``: Wahlperiode neu erkannt (``added``) oder geändert (``changed``)."""
    return _changed_events(
        "ris.legislativeterm.changed",
        "LegislativeTerm",
        "legislative_term",
        term_id,
        raw,
        prior,
        ignore=LEGISLATIVE_TERM_BACKREFS,
    )


def body_events(body_id: UUID, raw: Mapping[str, Any], prior: Prior | None) -> list[Draft]:
    """``ris.body.changed``: Kommune in ihrer Quelle neu erkannt (``added``) oder geändert (``changed``)."""
    return _changed_events("ris.body.changed", "Body", "body", body_id, raw, prior)


def unchanged(prior: Prior | None, drafts: Iterable[Draft]) -> bool:
    """
    Ändert ein Upsert nichts, was ein Empfänger erfahren würde? Ja, wenn die Zeile schon bestand (ohne
    Löschmarkierung) und der Upsert kein Ereignis ergibt (``drafts``, mit beliebiger Kennung des Objekts gebildet).
    Dann bleiben ``modified`` und ``updated_at`` der Zeile stehen (``database._stamp_update``, Issue #1229): Die
    Schnittstelle gibt sonst ein neues ``modified`` aus, ohne dass der Änderungsfeed einen Eintrag hat.
    """
    return prior is not None and not prior.deleted and not any(True for _ in drafts)


def method_code(method: str | None) -> str:
    """Verfahren der Texterkennung als Code des Vertrags; nicht darstellbare werden ``METHOD_UNKNOWN``."""
    code = (method or "").strip().lower()
    return code if _METHOD.fullmatch(code) else METHOD_UNKNOWN


def text_extracted_events(file_id: UUID, method: str | None, characters: int | None = None) -> list[Draft]:
    """
    ``ris.file.text_extracted``: Der Text einer Datei liegt vor (Sichtbarkeit ``intern``).

    Nur für eine Erkennung mit Text; ohne Text ändert sich am Bestand nichts, was ein Empfänger lesen könnte.
    Die Nutzlast nennt nie den Text selbst, nur seine Länge.
    """
    payload: dict[str, Any] = {"file": str(file_id), "method": method_code(method)}
    if characters is not None and characters >= 0:
        payload["characters"] = characters
    return [Draft("ris.file.text_extracted", "File", file_id, payload, INTERN)]


def enriched_events(file_id: UUID) -> list[Draft]:
    """
    ``ris.file.changed`` mit ``enriched``: Angaben, die mandari zur Datei ergänzt und die Schnittstelle ausgibt
    (erkannter Text, Seitenzahl, Prüfsumme), sind gespeichert (Issue #1229). Öffentlich und nur mit der Kennung der
    Datei; den Text selbst meldet ``ris.file.text_extracted`` (``intern``). Das Profil Änderungsfeed von kommParl
    verlangt für jede Änderung eines öffentlichen Objekts einen Eintrag; die einbettenden Objekte findet der Feed
    selbst. Dieselbe Nutzlast wie ``hub.ris.anreicherung`` in der Anwendung.
    """
    return [Draft("ris.file.changed", "File", file_id, {"file": str(file_id), "change": ENRICHED})]


def without_agenda_item(draft: Draft) -> Draft:
    """
    Ereignis einer Datei an einem nichtöffentlichen Tagesordnungspunkt: öffentlich, aber ohne dessen Kennung
    (``agenda_item``, ``previous_agenda_item``). Die Datei selbst gibt die Schnittstelle aus (an Vorlage und Sitzung,
    unter ihrer Adresse), den Punkt nicht; der Änderungsfeed nennt sonst die Datei nicht (Issue #1229).
    """
    payload = {key: value for key, value in draft.payload.items() if key not in ("agenda_item", "previous_agenda_item")}
    return replace(draft, payload=payload, visibility=OEFFENTLICH)


def depublished_draft(entity_type: str, object_id: UUID, reason: str = REASON_DELETED_AT_SOURCE) -> Draft:
    """
    ``ris.object.depublished``: Das Objekt ist nicht mehr öffentlich (Operation ``delete``, beim Grund
    ``datenschutz`` ``redact``).

    Dieselbe Regel wie in der Anwendung (``hub.ris.retraction.operation_for``; ein Test dort vergleicht beide über
    alle Gründe): Der Vertrag des Ereignisses verlangt beim Grund ``datenschutz`` die Operation ``redact``. Der
    Abgleich selbst setzt diesen Grund nie (``REASON_PRIVACY``); wer ihn hier übergibt, bekommt trotzdem die
    Meldung, die der Vertrag vorsieht.
    """
    aggregate_type = AGGREGATE_TYPES[entity_type]
    payload = {"object_type": aggregate_type, "object": str(object_id), "reason": reason}
    operation = REDACT if reason == REASON_PRIVACY else DELETE
    return Draft("ris.object.depublished", aggregate_type, object_id, payload, OEFFENTLICH, operation)


def depublished_events(
    entity_type: str, object_id: UUID, *, public: bool = True, meeting_id: UUID | None = None
) -> list[Draft]:
    """
    Löschmarkierung der Quelle; unbekannte Typen ergeben kein Ereignis.

    ``public`` und ``meeting_id`` gelten für Tagesordnungspunkte. Einen nichtöffentlichen Punkt haben
    öffentliche Empfänger nie gesehen; eine öffentliche Rücknahme nennte ihnen erstmals seine Kennung.
    Seine Löschung geht deshalb als ``ris.agendaitem.changed`` (``deleted``) nur an Empfänger der
    Sichtbarkeit ``nichtoeffentlich``.
    """
    if entity_type not in AGGREGATE_TYPES:
        return []
    if entity_type == "agendaitem" and not public:
        if meeting_id is None:
            return []
        payload = {"agenda_item": str(object_id), "meeting": str(meeting_id), "change": "deleted"}
        return [Draft("ris.agendaitem.changed", "AgendaItem", object_id, payload, NICHTOEFFENTLICH, DELETE)]
    return [depublished_draft(entity_type, object_id)]
