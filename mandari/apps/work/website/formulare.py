# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Formulare aus den Feldern einer Operation (Issue #1961).

``WebsiteFormular`` baut aus den ``beschreibung.Feld``-Angaben ein Django-Formular: Text, langer Text, HTML (Editor
von Work, ohne JavaScript ein Textfeld mit HTML), Adresse, E-Mail, Datum und Uhrzeit (ohne Zeitzone gilt die der
Instanz), Zahl, Ja/Nein, Auswahl aus Aufzählungen, Verweise auf andere Bereiche (Titelbild aus den Medien, Kategorien)
als Auswahl, Listen (ein Wert je Zeile) und Dateien.

``nutzdaten`` macht daraus den Rumpf der Anfrage: beim Anlegen alle ausgefüllten Felder, beim Ändern nur die
geänderten (``PATCH`` ersetzt sonst Unverändertes, und bei Einträgen ohne Versionen wirkt jedes Feld sofort).
Feldfehler der Website (400/422) setzt ``fehler_uebernehmen`` an die Felder.

**Geändert** heißt: anders als der Stand, den das Formular gezeigt hat. Diesen Stand trägt das Formular als signierte
Fingerabdrücke je Feld mit (``basis``). Hat inzwischen jemand anderes den Eintrag geändert, führt
``zusammenfuehren`` beide Fassungen zusammen: Felder, die die Person geändert hat, behalten ihre Eingabe, alle anderen
zeigen den neuen Stand der Website. Hat die Website dasselbe Feld geändert, bekommt es eine Pflichtwahl
(``wahl__<feld>``: eigene Fassung oder die der Website, die daneben steht); die Basis merkt sich diese Felder.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime
from typing import Any, Final

from django import forms
from django.core import signing
from django.utils import timezone
from django.utils.dateparse import parse_date, parse_datetime

from apps.common.uploads import IMAGES, PDF, validate_upload

from .beschreibung import Feld, kurztext, volltext
from .verbindung import MAX_DATEI, Feldfehler

#: Format der Felder ``datetime-local``
DATUMZEIT_FORMAT: Final = "%Y-%m-%dT%H:%M"
#: Beschriftungen bekannter Auswahlwerte; sonst der Wert mit großem Anfangsbuchstaben
AUSWAHL_TEXT: Final[dict[str, str]] = {
    "ratssitzung": "Ratssitzung",
    "ausschuss": "Ausschuss",
    "bezirksvertretung": "Bezirksvertretung",
    "sprechstunde": "Sprechstunde",
    "gespraech": "Gespräch",
    "fraktionssitzung": "Fraktionssitzung",
    "veranstaltung": "Veranstaltung",
    "sonstiges": "Sonstiges",
    "keine": "keine",
    "optional": "freiwillig",
    "pflicht": "Pflicht",
    "ratsmitglied": "Ratsmitglied",
    "sachkundig": "Sachkundige Bürgerin / sachkundiger Bürger",
    "geschaeftsstelle": "Geschäftsstelle",
    "draft": "Entwurf",
    "published": "veröffentlicht",
    "image": "Bild",
    "pdf": "PDF",
    "sie": "Sie",
    "du": "du",
}
#: Leerer Eintrag einer Auswahl
OHNE_AUSWAHL: Final = ("", "–")
#: Salz der signierten Vergleichsbasis eines Änderungsformulars
BASIS_SALZ: Final = "work.website.basis"
#: Name der Wahl zwischen eigener Fassung und der der Website (nach einem Konflikt im selben Feld)
WAHL: Final = "wahl__"
EIGENE: Final = "eigene"
WEBSITE: Final = "website"


class Zeilen(forms.Textarea):
    """
    Mehrere Werte als Textfeld mit einem Wert je Zeile. Liest auch mehrfach gesendete Werte (etwa, wenn das Formular
    eine Mehrfachauswahl gezeigt hat und die Auswahl beim Speichern nicht geladen werden konnte).
    """

    def format_value(self, value: Any) -> str | None:
        if isinstance(value, list | tuple):
            value = "\n".join(str(w) for w in value)
        return super().format_value(value)

    def value_from_datadict(self, data: Any, files: Any, name: str) -> Any:
        if hasattr(data, "getlist"):
            werte = [str(w) for w in data.getlist(name)]
            return "\n".join(werte) if werte else None
        return super().value_from_datadict(data, files, name)


class Haken(forms.CheckboxSelectMultiple):
    """
    Mehrfachauswahl, die auch Zeilen liest: Das Formular kann ein Textfeld gezeigt haben, weil die Auswahl beim
    Anzeigen nicht lud. Jede Zeile wird ein eigener Wert, gültige bleiben angehakt.
    """

    def value_from_datadict(self, data: Any, files: Any, name: str) -> Any:
        werte = super().value_from_datadict(data, files, name) or []
        return [zeile.strip() for wert in werte for zeile in str(wert).splitlines() if zeile.strip()]


#: Maße von Work (wie ``c-form.field dicht``): Feld 36 px, Schrift 14 px; Textflächen ohne feste Höhe
_RAND: Final = (
    "w-full px-3 rounded-md border border-gray-300 dark:border-gray-700 bg-band-hell text-sm text-gray-900 "
    "dark:text-white focus:outline-hidden focus:ring-1 focus:ring-primary-600 focus:border-primary-600"
)
_EINGABE: Final = f"{_RAND} h-9"
_FLAECHE: Final = f"{_RAND} py-2"


def auswahl_text(wert: str) -> str:
    return AUSWAHL_TEXT.get(wert, wert.replace("_", " ")[:1].upper() + wert.replace("_", " ")[1:])


def _attrs(feld: Feld, **mehr: Any) -> dict[str, Any]:
    attrs: dict[str, Any] = {"class": _FLAECHE if "rows" in mehr else _EINGABE}
    if feld.hilfe:
        attrs["aria-describedby"] = f"hilfe-{feld.name}"
    attrs.update(mehr)
    return attrs


#: Hinweis, wenn ein Verweis frei eingegeben wird (Auswahl nicht ladbar oder zu groß); die Liste zeigt beides
FREIE_NUMMER: Final = "Nummer des Eintrags, wie sie in der Liste des Bereichs steht."
FREIE_NUMMERN: Final = "Eine Nummer je Zeile, wie sie in der Liste des Bereichs steht."
FREIE_KURZNAMEN: Final = "Ein Kurzname je Zeile, wie er in der Liste des Bereichs steht."


def nach_kurzname(feld: Feld) -> bool:
    """Verweist das Feld über Kurznamen (``slug``, etwa Kategorien) statt über die Nummer (``id``)?"""
    eintrag = feld.schema.get("items")
    return feld.art == "verweise" and isinstance(eintrag, Mapping) and eintrag.get("type") == "string"


def _freie_eingabe(feld: Feld) -> str:
    if feld.art == "verweis":
        return FREIE_NUMMER
    return FREIE_KURZNAMEN if nach_kurzname(feld) else FREIE_NUMMERN


def _formularfeld(feld: Feld, *, pflicht: bool, optionen: Sequence[tuple[str, str]] | None) -> forms.Field | None:
    hilfe = feld.hilfe
    if feld.art in ("verweis", "verweise") and optionen is None:
        hilfe = " ".join(t for t in (feld.hilfe, _freie_eingabe(feld)) if t)
    beschrieben = {"aria-describedby": f"hilfe-{feld.name}"} if hilfe else {}
    gemeinsam: dict[str, Any] = {"label": feld.label, "required": pflicht, "help_text": hilfe}
    laenge: dict[str, Any] = {"max_length": feld.max_laenge, "min_length": feld.min_laenge if pflicht else None}
    if feld.art == "text":
        return forms.CharField(**gemeinsam, **laenge, strip=True, widget=forms.TextInput(attrs=_attrs(feld)))
    if feld.art == "langtext":
        return forms.CharField(**gemeinsam, **laenge, strip=True, widget=forms.Textarea(attrs=_attrs(feld, rows=4)))
    widget: forms.Widget
    if feld.art == "html":
        widget = forms.Textarea(attrs=_attrs(feld, rows=12, **{"data-website-html": "1"}))
        return forms.CharField(**gemeinsam, max_length=feld.max_laenge, strip=False, widget=widget)
    if feld.art == "adresse":
        widget = forms.URLInput(attrs=_attrs(feld))
        return forms.URLField(**gemeinsam, max_length=feld.max_laenge, assume_scheme="https", widget=widget)
    if feld.art == "email":
        return forms.EmailField(**gemeinsam, max_length=feld.max_laenge, widget=forms.EmailInput(attrs=_attrs(feld)))
    if feld.art == "datumzeit":
        widget = forms.DateTimeInput(attrs=_attrs(feld, type="datetime-local"), format=DATUMZEIT_FORMAT)
        return forms.DateTimeField(**gemeinsam, input_formats=[DATUMZEIT_FORMAT, "%Y-%m-%dT%H:%M:%S"], widget=widget)
    if feld.art == "datum":
        widget = forms.DateInput(attrs=_attrs(feld, type="date"), format="%Y-%m-%d")
        return forms.DateField(**gemeinsam, input_formats=["%Y-%m-%d"], widget=widget)
    if feld.art in ("ganzzahl", "zahl") or (feld.art == "verweis" and optionen is None):
        grenzen: dict[str, Any] = {"min_value": feld.minimum, "max_value": feld.maximum}
        widget = forms.NumberInput(attrs=_attrs(feld, **beschrieben))
        if feld.art == "zahl":
            return forms.FloatField(**gemeinsam, **grenzen, widget=widget)
        return forms.IntegerField(**gemeinsam, **grenzen, widget=widget)
    if feld.art == "wahr":
        return forms.BooleanField(label=feld.label, required=False, help_text=feld.hilfe)
    if feld.art == "auswahl":
        auswahl = [OHNE_AUSWAHL, *((w, auswahl_text(w)) for w in feld.auswahl)]
        return forms.ChoiceField(**gemeinsam, choices=auswahl, widget=forms.Select(attrs=_attrs(feld)))
    if feld.art == "mehrfach":
        auswahl = [(w, auswahl_text(w)) for w in feld.auswahl]
        return forms.MultipleChoiceField(**gemeinsam, choices=auswahl, widget=forms.CheckboxSelectMultiple)
    if feld.art == "verweis":
        auswahl = [OHNE_AUSWAHL, *(optionen or [])]
        return forms.ChoiceField(**gemeinsam, choices=auswahl, widget=forms.Select(attrs=_attrs(feld)))
    if feld.art == "verweise":
        if optionen is None:
            return forms.CharField(**gemeinsam, widget=Zeilen(attrs=_attrs(feld, rows=3, **beschrieben)))
        return forms.MultipleChoiceField(**gemeinsam, choices=list(optionen), widget=Haken)
    if feld.art == "liste":
        return forms.CharField(**gemeinsam, widget=Zeilen(attrs=_attrs(feld, rows=3)))
    if feld.art == "datei":
        return forms.FileField(**gemeinsam, validators=[datei_pruefen])
    return None


def datei_pruefen(datei: Any) -> None:
    """Gemeinsame Upload-Prüfung (Issue #260): Bilder und PDF bis ``MAX_DATEI``; den Inhalt prüft die Website selbst."""
    validate_upload(datei, allowed=IMAGES | PDF, max_bytes=MAX_DATEI, bezeichnung="Datei")


def _anfangswert(feld: Feld, wert: Any) -> Any:
    """Wert aus der Website für das Formular (Datum in Ortszeit, Listen als Zeilen, Verweise als Text)."""
    if wert is None:
        return None
    if feld.art == "datumzeit" and isinstance(wert, str):
        zeitpunkt = parse_datetime(wert)
        if zeitpunkt is None:
            return None
        if timezone.is_aware(zeitpunkt):
            zeitpunkt = timezone.localtime(zeitpunkt)
        return zeitpunkt.replace(tzinfo=None)
    if feld.art == "datum" and isinstance(wert, str):
        return parse_date(wert[:10])
    if feld.art in ("liste",) and isinstance(wert, list):
        return "\n".join(str(w) for w in wert)
    if feld.art == "verweise" and isinstance(wert, list):
        return [str(w) for w in wert]
    if feld.art == "verweis":
        return str(wert)
    return wert


class WebsiteFormular(forms.Form):
    """Formular einer Operation; ``aendern`` macht alle Felder freiwillig (``PATCH`` schickt nur Geändertes)."""

    def __init__(
        self,
        *args: Any,
        felder: Sequence[Feld],
        optionen: Mapping[str, Sequence[tuple[str, str]]] | None = None,
        aendern: bool = False,
        werte: Mapping[str, Any] | None = None,
        konflikte: Iterable[str] = (),
        **kwargs: Any,
    ) -> None:
        self.felder = {f.name: f for f in felder}
        self.aendern = aendern
        self.werte = dict(werte or {})
        self.konflikte = tuple(dict.fromkeys(n for n in konflikte if n in self.felder))
        anfang = {
            name: _anfangswert(self.felder[name], wert) for name, wert in self.werte.items() if name in self.felder
        }
        kwargs.setdefault("initial", anfang)
        super().__init__(*args, **kwargs)
        for feld in felder:
            auswahl = (optionen or {}).get(feld.name)
            if auswahl is not None:
                auswahl = _mit_bisherigen(auswahl, self.werte.get(feld.name))
            formularfeld = _formularfeld(
                feld, pflicht=feld.pflicht and not aendern and feld.art not in ("wahr",), optionen=auswahl
            )
            if formularfeld is not None:
                self.fields[feld.name] = formularfeld
        if self.konflikte:
            # Die Wahl steht direkt unter ihrem Feld
            geordnet: dict[str, forms.Field] = {}
            for name, formularfeld in self.fields.items():
                geordnet[name] = formularfeld
                if name in self.konflikte:
                    geordnet[WAHL + name] = _wahlfeld(self.felder[name], self.werte.get(name))
            self.fields = geordnet

    def eigene_fassung(self, name: str) -> bool:
        """Gilt im Feld die Eingabe der Person? Nein nur, wenn sie nach einem Konflikt die Website gewählt hat."""
        return name not in self.konflikte or self.cleaned_data.get(WAHL + name) != WEBSITE

    def feld(self, name: str) -> Feld:
        return self.felder[name]

    @property
    def html_felder(self) -> list[str]:
        return [name for name, feld in self.felder.items() if feld.art == "html" and name in self.fields]


class Wahl(forms.ChoiceField):
    """Pflichtwahl nach einem Konflikt im selben Feld; ``website_fassung`` ist der vollständige Wert der Website."""

    website_fassung: str = ""


def _wahlfeld(feld: Feld, auf_der_website: Any) -> Wahl:
    """
    Pflichtwahl nach einem Konflikt im selben Feld: Der Hilfetext nennt den Anfang der Fassung der Website, die ganze
    Fassung (HTML als Quelltext) lässt sich aufklappen.
    """
    wahl = Wahl(
        label=f"{feld.label}: Welche Fassung gilt?",
        choices=[(EIGENE, "meine Fassung (oben)"), (WEBSITE, "die Fassung der Website")],
        widget=forms.RadioSelect,
        required=True,
        help_text=f"Auf der Website steht jetzt: {kurztext(auf_der_website, 200) or 'nichts'}",
        error_messages={"required": "Bitte wählen, welche Fassung gilt."},
    )
    wahl.website_fassung = volltext(auf_der_website) if auf_der_website not in (None, "", []) else ""
    return wahl


def _mit_bisherigen(auswahl: Sequence[tuple[str, str]], bisher: Any) -> list[tuple[str, str]]:
    """
    Auswahl um die Werte ergänzt, die der Eintrag schon hat: Fehlt ein Wert in der Liste des Zielbereichs (etwa in
    einer anderen Sprachfassung), darf er beim Speichern trotzdem nicht verloren gehen.
    """
    vorhanden = {wert for wert, _text in auswahl}
    werte = bisher if isinstance(bisher, list) else [bisher]
    fehlend = [str(w) for w in werte if w not in (None, "") and str(w) not in vorhanden]
    return [*auswahl, *((w, f"Nr. {w}" if w.isdigit() else w) for w in dict.fromkeys(fehlend))]


def _ausgabe(feld: Feld, wert: Any) -> Any:
    """Wert des Formulars als JSON für die Website."""
    if wert in (None, "", []) and feld.art not in ("wahr",):
        return None
    if feld.art == "datumzeit" and isinstance(wert, datetime):
        if timezone.is_naive(wert):
            wert = timezone.make_aware(wert)
        return timezone.localtime(wert).isoformat(timespec="minutes")
    if feld.art == "datum" and isinstance(wert, date):
        return wert.isoformat()
    if feld.art == "liste" or (feld.art == "verweise" and isinstance(wert, str)):
        return [zeile.strip() for zeile in str(wert).splitlines() if zeile.strip()]
    if feld.art == "verweis":
        try:
            return int(wert)
        except (TypeError, ValueError):
            return str(wert)
    if feld.art in ("verweise", "mehrfach"):
        return [str(w) for w in wert]
    return wert


def _vergleich(feld: Feld, wert: Any) -> Any:
    """Vergleichbare Form eines Werts (Ausgabe nach Hin- und Rückweg)."""
    return _ausgabe(feld, _anfangswert(feld, wert)) if wert is not None else None


def _leer(wert: Any) -> Any:
    return None if wert in (None, "", []) else wert


def _abdruck(wert: Any) -> str:
    """Kurzer Fingerabdruck eines vergleichbaren Werts (Leeres ist gleich)."""
    text = json.dumps(_leer(wert), sort_keys=True, ensure_ascii=False, default=str)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]


def _vergleichbare(formular: WebsiteFormular) -> list[tuple[str, Feld]]:
    return [(n, f) for n, f in formular.felder.items() if n in formular.fields and f.art != "datei"]


@dataclass(frozen=True)
class Basis:
    """Gezeigter Stand eines Änderungsformulars: Fingerabdruck je Feld und Felder mit Pflichtwahl nach einem Konflikt."""

    abdruecke: Mapping[str, str]
    konflikte: tuple[str, ...] = ()


def basis(formular: WebsiteFormular) -> str:
    """Signierte Basis des Stands, den das Formular zeigt (``formular.werte``), für das versteckte Feld."""
    abdruecke = {n: _abdruck(_vergleich(f, formular.werte.get(n))) for n, f in _vergleichbare(formular)}
    return signing.dumps({"f": abdruecke, "k": list(formular.konflikte)}, salt=BASIS_SALZ, compress=True)


def basis_lesen(roh: object) -> Basis | None:
    """Vergleichsbasis aus dem Formular; ``None``, wenn sie fehlt oder nicht von mandari stammt."""
    if not isinstance(roh, str) or not roh or len(roh) > 20_000:
        return None
    try:
        daten = signing.loads(roh, salt=BASIS_SALZ)
    except signing.BadSignature:
        return None
    if not isinstance(daten, dict) or not isinstance(daten.get("f"), dict):
        return None
    liste = daten.get("k")
    konflikte = liste if isinstance(liste, list) else []
    return Basis(abdruecke={str(k): str(v) for k, v in daten["f"].items()}, konflikte=tuple(str(n) for n in konflikte))


def _eingabe_geaendert(wert: Any, name: str, bisher: Any, gezeigt: Basis | None) -> bool:
    """Hat die Person das Feld geändert? Gegenüber dem gezeigten Stand, ohne Basis gegenüber dem jetzigen."""
    if gezeigt is not None and name in gezeigt.abdruecke:
        return _abdruck(wert) != gezeigt.abdruecke[name]
    return bool(_leer(wert) != _leer(bisher))


def nutzdaten(formular: WebsiteFormular, gezeigt: Basis | None = None) -> dict[str, Any]:
    """
    Rumpf der Anfrage aus einem gültigen Formular: beim Anlegen alle ausgefüllten Felder, beim Ändern nur Felder, die
    die Person gegenüber dem gezeigten Stand (``gezeigt``, aus ``basis_lesen``) geändert hat und die anders sind als
    der jetzige Stand der Website (leer geleerte Felder als ``""`` bzw. ``null``, wenn die Website ``null`` erlaubt).
    """
    rumpf: dict[str, Any] = {}
    for name, feld in _vergleichbare(formular):
        wert = _ausgabe(feld, formular.cleaned_data.get(name))
        if not formular.aendern:
            if wert is not None:
                rumpf[name] = wert
            continue
        bisher = _vergleich(feld, formular.werte.get(name))
        if not formular.eigene_fassung(name):
            continue
        if _leer(wert) == _leer(bisher) or not _eingabe_geaendert(wert, name, bisher, gezeigt):
            continue
        if wert is None:
            wert = None if feld.nullbar else ([] if feld.art in ("liste", "verweise", "mehrfach") else "")
        rumpf[name] = wert
    return rumpf


def zusammenfuehren(
    formular: WebsiteFormular, gezeigt: Basis, jetzt: Mapping[str, Any]
) -> tuple[dict[str, Any], list[str]]:
    """
    Eingaben eines gültigen Formulars mit dem inzwischen geänderten Stand der Website (``jetzt``) zusammenführen:
    Anfangswerte für ein neues Formular (Eingaben der Person, sonst der neue Stand) und die Namen der Felder, die beide
    geändert haben (sie bekommen im neuen Formular die Pflichtwahl, ``konflikte``).
    """
    anfang = {
        name: _anfangswert(formular.felder[name], wert) for name, wert in jetzt.items() if name in formular.felder
    }
    beide: list[str] = []
    for name, feld in _vergleichbare(formular):
        wert = _ausgabe(feld, formular.cleaned_data.get(name))
        bisher = gezeigt.abdruecke.get(name)
        if bisher is None or _abdruck(wert) == bisher or not formular.eigene_fassung(name):
            continue
        anfang[name] = formular.cleaned_data.get(name)
        neu = _vergleich(feld, jetzt.get(name))
        if _abdruck(neu) != bisher and _leer(neu) != _leer(wert):
            beide.append(name)
    return anfang, beide


def sofort_wirksam(formular: WebsiteFormular, rumpf: Mapping[str, Any]) -> bool:
    """Ändert der Rumpf ein Feld, das laut Website sofort wirkt (auch bei Einträgen mit Versionen)?"""
    return any(formular.felder[name].sofort for name in rumpf if name in formular.felder)


def fehler_uebernehmen(formular: forms.Form, felder: Iterable[Feldfehler]) -> None:
    """Feldfehler der Website an die Felder setzen (``a.b`` gehört zu ``a``); Unbekanntes an das ganze Formular."""
    for fehler in felder:
        name = fehler.feld.split(".", 1)[0].split("[", 1)[0]
        text = fehler.text or "Die Website hat diesen Wert nicht angenommen."
        if name in formular.fields:
            formular.add_error(name, text)
        else:
            formular.add_error(None, text)


def optionen_aus(eintraege: Iterable[Mapping[str, Any]], feld: Feld) -> list[tuple[str, str]]:
    """
    Auswahl für ein Verweisfeld aus den Einträgen des Zielbereichs: Listen von Kurznamen (Kategorien) nach ``slug``,
    Kennungsfelder (``image_id``) nach ``id``. Medien je nach Feld nur Bilder oder nur PDF.
    """
    from .beschreibung import titel_von

    nach_slug = nach_kurzname(feld)
    nur = "pdf" if "pdf" in feld.name else ("image" if any(t in feld.name for t in ("image", "photo", "bild")) else "")
    auswahl: list[tuple[str, str]] = []
    for eintrag in eintraege:
        if nur and eintrag.get("kind") not in (None, nur):
            continue
        wert = eintrag.get("slug") if nach_slug else eintrag.get("id")
        if wert in (None, ""):
            continue
        text = titel_von(eintrag)
        gruppe = eintrag.get("group")
        auswahl.append((str(wert), f"{gruppe} › {text}" if isinstance(gruppe, str) and gruppe else text))
    return auswahl
