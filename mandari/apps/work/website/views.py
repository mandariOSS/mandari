# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Seiten der Website-Verwaltung in Work (Issue #1961).

- **Start** (``work:website``): verbundene Websites; mit genau einer geht es direkt zu ihr, ohne eine zum Verbinden.
- **Verbinden** (``website.manage``): Domain und Schnittstellenschlüssel, Befehl ``work.website.connect``.
- **Übersicht** einer Website: Bereiche (Beiträge, Termine …) und der KI-Assistent.
- **Verbindung** (``website.manage``): Angaben der Verbindung, Schlüssel ersetzen, trennen; prüfen darf jede Person
  mit ``website.view`` (Befehl ``work.website.check``).
- **Bereich**: Liste mit Filter nach Stand und Sprache, Seiten zu je 25 Einträgen; Einstellungen ohne Liste als Angaben.
- **Eintrag**: Formular aus der Beschreibung der Website (anlegen, ändern), Aktionen (veröffentlichen, planen,
  zurückziehen) und die Links zur Vorschau und zur öffentlichen Seite.
- **Assistent** und **Vorschläge**: siehe ``apps.work.website.assistent``.

**Rechte** in mandari: ansehen ``website.view``, Entwürfe ``website.edit``, was online wirkt ``website.publish``
(veröffentlichen, zurückziehen, Änderungen an veröffentlichten Einträgen ohne Versionen und Felder, die laut Website
sofort wirken). Zusätzlich gilt die Stufe des Schlüssels je Bereich (``GET /me``); was er nicht darf, zeigt die Seite
nicht an, und die Website prüft selbst noch einmal.

Inhalte der Website gehören der Website: Die Seiten lesen und schreiben sie über deren Schnittstelle und speichern davon
nichts (keine Befehle von mandari). Jede Änderung steht ohne Inhalte im Änderungsprotokoll der Organisation.
``Idempotency-Key`` kommt aus dem versteckten Feld des Formulars (je angezeigtem Formular neu; nach einem Fehler ohne
klaren Ausgang bleibt er), ``If-Match`` aus dem ``etag`` des Eintrags, der mit dem Formular gezeigt wurde. Hat jemand
den Eintrag inzwischen geändert, führt die Seite beide Fassungen zusammen (``formulare.zusammenfuehren``): eigene
Änderungen bleiben, alle anderen Felder zeigen den neuen Stand, und Felder, die beide geändert haben, nennt ein Hinweis.
Antwortet die Website nicht, bleiben die Eingaben im Formular.
"""

from __future__ import annotations

import re
import uuid
from collections.abc import Mapping
from typing import Any, Final

from django.contrib import messages
from django.core.exceptions import PermissionDenied
from django.http import Http404, HttpRequest, HttpResponse
from django.shortcuts import redirect
from django.urls import reverse
from django.utils.http import url_has_allowed_host_and_scheme, urlencode
from django.views.generic import TemplateView, View

from apps.common.api.idempotency import FORM_FIELD
from apps.common.mixins import WorkViewMixin
from apps.work.befehle import ausfuehren
from apps.work.befehle import website as befehle

from . import assistent, beschreibung, formulare
from .beschreibung import Bereich, Beschreibung, Operation, zeitpunkt
from .dienste import protokollieren
from .models import ENTWERFEN, LESEN, STUFE_TEXT, VEROEFFENTLICHEN, Website, als_dict, stufe_rang
from .verbindung import WebsiteClient, WebsiteError

ORDNER: Final = "work/website/"
#: Einträge je Seite einer Liste
SEITE_GROESSE: Final = 25
#: Einträge je Abruf für die Auswahl in Verweisfeldern (Titelbild, Kategorien …) und höchstens so viele insgesamt
MAX_OPTIONEN: Final = 100
MAX_OPTIONEN_GESAMT: Final = 500
#: Kennung eines Eintrags in der Adresse
_KENNUNG: Final = re.compile(r"[A-Za-z0-9_.~-]{1,100}")
#: Angaben eines Eintrags, die Liste und Kopf zeigen, nicht die Angaben
SYSTEMFELDER: Final = frozenset(
    {
        "id",
        "etag",
        "links",
        "version",
        "created_at",
        "updated_at",
        "language",
        "languages",
        "status",
        "scheduled",
        "has_unpublished_changes",
        "published_at",
        "published",
    }
)
AKTION_TEXT: Final = {"publish": "Veröffentlichen", "unpublish": "Zurückziehen"}
AKTION_ERLEDIGT: Final = {"publish": "Veröffentlicht.", "unpublish": "Zurückgezogen."}
GEPLANT: Final = "Veröffentlichung geplant."
NICHTS_GEAENDERT: Final = "Es gab nichts zu speichern."
WIRKT_ONLINE: Final = (
    "Diese Änderung wirkt sofort auf der Website; dafür braucht es das Recht „Auf der Website veröffentlichen“."
)
KEIN_ENTWURF: Final = "Neue Einträge legt der Schlüssel dieser Website nicht an."
KONFLIKT_ZUSAMMENGEFUEHRT: Final = (
    "Der Eintrag wurde inzwischen auf der Website geändert. Ihre Änderungen stehen im Formular, alle anderen Felder "
    "zeigen den neuen Stand. Bitte prüfen und erneut speichern."
)
KONFLIKT_BEIDE: Final = "Auch auf der Website geändert: {felder}. Bitte dort wählen, welche Fassung gilt."
KONFLIKT_OHNE_BASIS: Final = (
    "Der Eintrag wurde inzwischen auf der Website geändert. Das Formular zeigt den neuen Stand; bitte die Änderung "
    "erneut eintragen."
)
NICHT_GESENDET: Final = "{meldung} Ihre Eingaben sind noch da; bitte gleich noch einmal senden."
DATEI_ERNEUT: Final = "Die Datei bitte erneut auswählen."
#: Fehler der Website, nach denen die Eingaben im Formular bleiben (Website nicht erreichbar, überlastet, unklar)
VORUEBERGEHEND: Final = frozenset({"nicht_erreichbar", "ueberlastet", "antwort"})


def _weiter(pfad: str, sprache: str = "") -> HttpResponse:
    """Weiterleitung auf eine Seite dieser Verwaltung (ein Pfad dieser Instanz), mit gewählter Sprachfassung."""
    url = f"{pfad}?{urlencode({'sprache': sprache})}" if sprache else pfad
    if not url_has_allowed_host_and_scheme(url, allowed_hosts=None):
        raise Http404("Ziel nicht gefunden.")
    return redirect(url)


def veroeffentlicht_direkt(op: Operation, rumpf: Mapping[str, Any]) -> bool:
    """
    Wirkt der Aufruf online, gleich ob am Entwurf oder nicht? Ein Stand außer ``draft`` im Rumpf oder eine Operation,
    die laut Website die Stufe „veröffentlichen“ verlangt (Anlegen ohne Entwurf, Ändern, das veröffentlicht).
    """
    return beschreibung.setzt_online(rumpf) or stufe_rang(op.stufe) > stufe_rang(ENTWERFEN)


def stand(eintrag: Mapping[str, Any]) -> tuple[str, str]:
    """Stand eines Eintrags als (Text, Kennung für die Darstellung): Entwurf, geplant, online, online mit Entwurf."""
    geplant = eintrag.get("scheduled") if isinstance(eintrag.get("scheduled"), Mapping) else None
    if geplant and geplant.get("publish_at"):
        return "geplant", "geplant"
    status = eintrag.get("status")
    if status is None and isinstance(eintrag.get("published"), bool):
        status = "published" if eintrag["published"] else "draft"
    if status == "published":
        if eintrag.get("has_unpublished_changes"):
            return "online, Entwurf offen", "offen"
        return "online", "online"
    if status == "draft":
        return "Entwurf", "entwurf"
    return "", ""


def _wert_text(wert: Any) -> str:
    """Wert einer Angabe als kurzer Text (Listen, Ja/Nein, verknüpfte Einträge)."""
    if isinstance(wert, bool):
        return "ja" if wert else "nein"
    if isinstance(wert, Mapping):
        return beschreibung.titel_von(wert) if wert else ""
    if isinstance(wert, list):
        return ", ".join(t for t in (_wert_text(w) for w in wert) if t)
    return "" if wert is None else str(wert)


def angaben(eintrag: Mapping[str, Any], felder: Mapping[str, str] | None = None) -> list[tuple[str, str]]:
    """Angaben eines Eintrags zum Lesen (ohne Systemfelder), beschriftet nach den Feldern der Beschreibung."""
    ergebnis: list[tuple[str, str]] = []
    for name, wert in eintrag.items():
        if name in SYSTEMFELDER or not isinstance(name, str):
            continue
        text = _wert_text(wert).strip()
        if text:
            label = (
                (felder or {}).get(name) or beschreibung.BESCHRIFTUNG.get(name) or name.replace("_", " ").capitalize()
            )
            ergebnis.append((label, text))
    return ergebnis


def _schluessel(request: HttpRequest, website: Website, vorgang: str) -> str:
    """``Idempotency-Key`` aus dem versteckten Feld des Formulars (je Formular neu), sonst ein neuer."""
    roh = str(request.POST.get(FORM_FIELD, ""))
    try:
        wert = uuid.UUID(roh)
    except ValueError:
        wert = uuid.uuid4()
    return f"mandari:{website.pk}:{vorgang}:{wert}"


class WebsiteMixin(WorkViewMixin):
    """Gemeinsames der Seiten einer verbundenen Website: Website, Client, Beschreibung, Bereich und Rechte."""

    permission_required: str | list[str] | None = "website.view"
    kwargs: dict[str, Any]

    _website: Website | None = None
    _client: WebsiteClient | None = None
    _beschreibung: Beschreibung | None = None
    _beschreibung_fehler: WebsiteError | None = None

    @property
    def website(self) -> Website:
        if self._website is None:
            ansicht: Any = self
            kennung = str(self.kwargs.get("website_id") or "")
            if not kennung:
                raise Http404("Website nicht gefunden.")
            website = Website.objects.filter(pk=kennung, organization=ansicht.organization).first()
            if website is None:
                raise Http404("Website nicht gefunden.")
            self._website = website
        return self._website

    @property
    def client(self) -> WebsiteClient:
        if self._client is None:
            self._client = WebsiteClient.fuer(self.website)
        return self._client

    @property
    def beschreibung(self) -> Beschreibung:
        """
        Beschreibung der Website (zwischengespeichert); ``WebsiteError``, wenn sie nicht zu laden ist. Ein Fehler gilt
        für die ganze Anfrage (kein zweiter Versuch mit derselben Wartezeit).
        """
        if self._beschreibung_fehler is not None:
            raise self._beschreibung_fehler
        if self._beschreibung is None:
            try:
                self._beschreibung = beschreibung.laden(self.website, self.client)
            except WebsiteError as fehler:
                self._beschreibung_fehler = fehler
                raise
        return self._beschreibung

    def darf(self, recht: str) -> bool:
        ansicht: Any = self
        return bool(ansicht.membership.has_permission(recht))

    def eigene_kwargs(self) -> dict[str, Any]:
        return dict(self.kwargs)

    def schluessel_darf(self, bereich: str, stufe: str) -> bool:
        """Erlaubt der Schlüssel die Stufe im Bereich? Ohne Angaben der Website entscheidet sie selbst."""
        stufen = self.website.stufen()
        return not stufen or stufe_rang(stufen.get(bereich, "")) >= stufe_rang(stufe)

    def bereich(self) -> Bereich:
        """Bereich aus der Adresse; 404, wenn es ihn nicht gibt oder der Schlüssel ihn nicht lesen darf."""
        bereich = self.beschreibung.bereiche.get(str(self.kwargs.get("bereich", "")))
        if bereich is None or not self.schluessel_darf(bereich.kennung, LESEN):
            raise Http404("Bereich nicht gefunden.")
        return bereich

    def kennung(self) -> str:
        kennung = str(self.kwargs.get("kennung", ""))
        if not _KENNUNG.fullmatch(kennung):
            raise Http404("Eintrag nicht gefunden.")
        return kennung

    def sprache(self, bereich: Bereich | None = None) -> str:
        """Gewählte Sprachfassung (``?sprache=``), nur eine der Website und nur in Bereichen mit Sprachfassungen."""
        if bereich is not None and not bereich.sprachen:
            return ""
        wert = str(self.request.POST.get("sprache") or self.request.GET.get("sprache") or "")
        return wert if wert in self.website.sprachen else ""

    def basis(self, **mehr: Any) -> dict[str, Any]:
        """Kontext jeder Seite einer Website: Website, Bereiche für die Reiter, Rechte."""
        kontext: dict[str, Any] = {
            "active_nav": "website",
            "website": self.website,
            "darf_bearbeiten": self.darf("website.edit"),
            "darf_veroeffentlichen": self.darf("website.publish"),
            "darf_verwalten": self.darf("website.manage"),
        }
        try:
            kontext["bereiche"] = beschreibung.sichtbare_bereiche(self.beschreibung, self.website.stufen())
        except WebsiteError as fehler:
            kontext["bereiche"] = []
            kontext.setdefault("stoerung", fehler.meldung)
        kontext.update(mehr)
        return kontext

    def stoerung(self, fehler: WebsiteError, vorlage: str = "stoerung.html", **mehr: Any) -> HttpResponse:
        """Seite mit dem Hinweis, dass die Website gerade nicht antwortet (oder den Schlüssel ablehnt)."""
        ansicht: Any = self
        kontext = ansicht.get_context_data(**self.basis(stoerung=fehler.meldung, fehler=fehler, **mehr))
        ansicht.template_name = ORDNER + vorlage
        status = 503 if fehler.code in ("nicht_erreichbar", "ueberlastet") else 502
        antwort: HttpResponse = ansicht.render_to_response(kontext, status=status)
        return antwort

    def _auswahl_laden(self, liste: Operation, sprache: str) -> list[Any] | None:
        """
        Alle Einträge eines Zielbereichs für die Auswahl, seitenweise. ``None`` (dann freie Eingabe der Nummer), wenn
        die Auswahl nicht vollständig wäre: mehr als ``MAX_OPTIONEN_GESAMT`` Einträge, eine volle Seite ohne
        ``offset`` zum Weiterblättern oder eine Seite, die nicht lädt. So bleibt jeder Eintrag erreichbar.
        """
        eintraege: list[Any] = []
        while len(eintraege) <= MAX_OPTIONEN_GESAMT:
            params: dict[str, Any] = {"limit": MAX_OPTIONEN}
            if eintraege:
                params["offset"] = len(eintraege)
            if sprache and "language" in liste.abfrage:
                params["language"] = sprache
            try:
                seite = _eintraege(self.client.anfrage("GET", liste.pfad, params=params).daten)
            except WebsiteError:
                return None
            eintraege.extend(seite)
            if len(seite) < MAX_OPTIONEN:
                return eintraege if len(eintraege) <= MAX_OPTIONEN_GESAMT else None
            if "offset" not in liste.abfrage:
                return None
        return None

    def optionen(self, felder: tuple[Any, ...], sprache: str = "") -> dict[str, list[tuple[str, str]]]:
        """Auswahl für Verweisfelder aus den Listen der Zielbereiche (je Bereich einmal; Fehler: freie Eingabe)."""
        ergebnis: dict[str, list[tuple[str, str]]] = {}
        geladen: dict[str, list[Any] | None] = {}
        for feld in felder:
            if not feld.verweis:
                continue
            if feld.verweis not in geladen:
                ziel = self.beschreibung.bereiche.get(feld.verweis)
                liste = ziel.op("list") if ziel else None
                eintraege: list[Any] | None = None
                if ziel is not None and liste is not None and self.schluessel_darf(ziel.kennung, LESEN):
                    eintraege = self._auswahl_laden(liste, sprache)
                geladen[feld.verweis] = eintraege
            if geladen[feld.verweis] is not None:
                ergebnis[feld.name] = formulare.optionen_aus(geladen[feld.verweis] or [], feld)
        return ergebnis


def _eintraege(daten: Any) -> list[dict[str, Any]]:
    """Einträge einer Liste (``{items: […]}`` oder eine Liste)."""
    if isinstance(daten, Mapping):
        daten = daten.get("items")
    return [e for e in daten or [] if isinstance(e, dict)] if isinstance(daten, list) else []


def _seite(daten: Any, offset: int) -> dict[str, Any]:
    """Blättern: Anzahl, vorige und nächste Seite (Offsets) einer Liste."""
    anzahl = daten.get("count") if isinstance(daten, Mapping) and isinstance(daten.get("count"), int) else None
    zahl = len(_eintraege(daten))
    weiter = (
        offset + SEITE_GROESSE
        if (anzahl is not None and offset + SEITE_GROESSE < anzahl) or (anzahl is None and zahl >= SEITE_GROESSE)
        else None
    )
    return {
        "anzahl": anzahl,
        "von": offset + 1 if zahl else 0,
        "bis": offset + zahl,
        "zurueck": max(0, offset - SEITE_GROESSE) if offset > 0 else None,
        "weiter": weiter,
    }


# -- Start, Verbinden, Verbindung ----------------------------------------------------------------------------------


class WebsiteStartView(WorkViewMixin, TemplateView):
    """Verbundene Websites der Organisation; mit genau einer direkt zu ihr."""

    template_name = ORDNER + "start.html"
    permission_required: str | list[str] | None = "website.view"

    def get(self, request: HttpRequest, *args: Any, **kwargs: Any) -> HttpResponse:
        ansicht: Any = self
        websites = list(Website.objects.filter(organization=ansicht.organization))
        if len(websites) == 1:
            return redirect("work:website_uebersicht", org_slug=ansicht.organization.slug, website_id=websites[0].pk)
        kontext = ansicht.get_context_data(**kwargs)
        kontext.update(
            active_nav="website", websites=websites, darf_verwalten=ansicht.membership.has_permission(befehle.RECHT)
        )
        return self.render_to_response(kontext)


class WebsiteVerbindenView(WorkViewMixin, TemplateView):
    """Website mit Domain und Schnittstellenschlüssel verbinden."""

    template_name = ORDNER + "verbinden.html"
    permission_required = ["website.view", befehle.RECHT]

    def get_context_data(self, **kwargs: Any) -> dict[str, Any]:
        ansicht: Any = super()
        kontext: dict[str, Any] = ansicht.get_context_data(**kwargs)
        kontext["active_nav"] = "website"
        kontext.setdefault("adresse", "")
        kontext.setdefault("fehler", {})
        return kontext

    def post(self, request: HttpRequest, *args: Any, **kwargs: Any) -> HttpResponse:
        ansicht: Any = self
        adresse = str(request.POST.get("address", "")).strip()
        ergebnis = ausfuehren(request, befehle.VERBINDEN, {"address": adresse, "key": str(request.POST.get("key", ""))})
        if not ergebnis.ok:
            fehler = {feld: "; ".join(texte) for feld, texte in ergebnis.feldfehler.items()}
            if not fehler:
                fehler[""] = ergebnis.meldung
            kontext = self.get_context_data(adresse=adresse, fehler=fehler, **kwargs)
            return self.render_to_response(kontext, status=422)
        quittung: Any = ergebnis.quittung
        messages.success(request, "Die Website ist verbunden.")
        return redirect("work:website_uebersicht", org_slug=ansicht.organization.slug, website_id=quittung.reference)


class WebsiteVerbindungView(WebsiteMixin, TemplateView):
    """Angaben der Verbindung; Schlüssel ersetzen und Verbindung trennen (``website.manage``)."""

    template_name = ORDNER + "verbindung.html"
    permission_required = ["website.view", befehle.RECHT]

    def get_context_data(self, **kwargs: Any) -> dict[str, Any]:
        ansicht: Any = super()
        kontext: dict[str, Any] = ansicht.get_context_data(**kwargs)
        website = self.website
        kontext.update(self.basis(reiter="verbindung"))
        kontext["ablauf"] = zeitpunkt((website.schluessel_ablauf or "")[:10])
        kontext["stufen"] = [
            {
                "bereich": s.get("label") or s.get("area"),
                "stufe": STUFE_TEXT.get(str(s.get("level") or ""), s.get("level")),
            }
            for s in (website.angaben or {}).get("scopes") or []
            if isinstance(s, dict)
        ]
        kontext.setdefault("fehler", {})
        return kontext

    def post(self, request: HttpRequest, *args: Any, **kwargs: Any) -> HttpResponse:
        ansicht: Any = self
        website = self.website
        slug = ansicht.organization.slug
        if request.POST.get("aktion") == "trennen":
            ergebnis = ausfuehren(request, befehle.TRENNEN, {"website": str(website.pk)})
            if ergebnis.ok:
                messages.success(
                    request, "Die Verbindung ist getrennt. Den Schlüssel widerrufen Sie in der Verwaltung der Website."
                )
                return redirect("work:website", org_slug=slug)
            messages.error(request, ergebnis.meldung)
            return redirect("work:website_verbindung", org_slug=slug, website_id=website.pk)
        inhalt = {"website": str(website.pk), "key": str(request.POST.get("key", ""))}
        ergebnis = ausfuehren(request, befehle.VERBINDEN, inhalt)
        if not ergebnis.ok:
            fehler = {feld: "; ".join(texte) for feld, texte in ergebnis.feldfehler.items()} or {"": ergebnis.meldung}
            return self.render_to_response(self.get_context_data(fehler=fehler, **kwargs), status=422)
        messages.success(request, "Der neue Schlüssel ist gespeichert.")
        return redirect("work:website_verbindung", org_slug=slug, website_id=website.pk)


class WebsitePruefenView(WebsiteMixin, View):
    """Verbindung prüfen und die Angaben der Website erneuern (Befehl ``work.website.check``)."""

    def post(self, request: HttpRequest, *args: Any, **kwargs: Any) -> HttpResponse:
        ansicht: Any = self
        ergebnis = ausfuehren(request, befehle.PRUEFEN, {"website": str(self.website.pk)})
        if ergebnis.ok:
            messages.success(request, "Die Verbindung funktioniert.")
        else:
            messages.error(request, ergebnis.meldung)
        ziel = request.POST.get("zurueck") == "verbindung" and self.darf(befehle.RECHT)
        name = "work:website_verbindung" if ziel else "work:website_uebersicht"
        return redirect(name, org_slug=ansicht.organization.slug, website_id=self.website.pk)


# -- Übersicht und Assistent ---------------------------------------------------------------------------------------


def assistent_verfuegbar(website: Website, membership: Any) -> bool:
    """Chat zeigen? Recht zum Bearbeiten, MCP-Server der Website und ein freigegebener KI-Endpunkt."""
    if not membership.has_permission("website.edit") or not website.mcp_url:
        return False
    return assistent._endpunkt(website.organization) is not None


class WebsiteUebersichtView(WebsiteMixin, TemplateView):
    """Bereiche der Website und der KI-Assistent."""

    template_name = ORDNER + "uebersicht.html"

    def get_context_data(self, **kwargs: Any) -> dict[str, Any]:
        ansicht: Any = super()
        eigene: Any = self
        kontext: dict[str, Any] = ansicht.get_context_data(**kwargs)
        kontext.update(self.basis(reiter="uebersicht"))
        stufen = self.website.stufen()
        kontext["zeilen"] = [
            {"bereich": b, "stufe": STUFE_TEXT.get(stufen.get(b.kennung, ""), "") if stufen else ""}
            for b in kontext["bereiche"]
        ]
        kontext["assistent"] = assistent_verfuegbar(self.website, eigene.membership)
        if kontext["assistent"] and "chat" not in kontext:
            # ``?vorschlag=``: ein offener Vorschlag nach einer Bestätigung ohne JavaScript (nur eigene, gültige)
            offen = assistent.offene_vorschlaege(
                eigene.membership, self.website, [str(k) for k in self.request.GET.getlist("vorschlag")]
            )
            kontext["chat"] = assistent.Ergebnis(
                vorschlaege=offen, verlauf=assistent.verlauf_signieren(eigene.membership, self.website, [])
            )
        return kontext


class WebsiteAssistentView(WebsiteUebersichtView):
    """Nachricht an den KI-Assistenten (HTMX: nur der Chat, sonst die ganze Übersicht)."""

    permission_required = ["website.view", "website.edit"]

    def get(self, request: HttpRequest, *args: Any, **kwargs: Any) -> HttpResponse:
        ansicht: Any = self
        return redirect("work:website_uebersicht", org_slug=ansicht.organization.slug, website_id=self.website.pk)

    def post(self, request: HttpRequest, *args: Any, **kwargs: Any) -> HttpResponse:
        ansicht: Any = self
        if not assistent_verfuegbar(self.website, ansicht.membership):
            raise PermissionDenied(assistent.KEIN_ZUGANG)
        chat = assistent.beantworten(
            self.website,
            ansicht.membership,
            str(request.POST.get("nachricht", "")),
            str(request.POST.get("verlauf", "")),
            [str(k) for k in request.POST.getlist("offen")],
        )
        kontext = {
            "website": self.website,
            "chat": chat,
            "darf_veroeffentlichen": self.darf("website.publish"),
            "organization": ansicht.organization,
        }
        if ansicht.is_htmx:
            ansicht.template_name = ORDNER + "_assistent.html"
            return self.render_to_response(kontext)
        return self.render_to_response(self.get_context_data(chat=chat, **kwargs))


class WebsiteVorschlagView(WebsiteMixin, TemplateView):
    """Vorschlag des Assistenten bestätigen oder verwerfen (``website.publish``)."""

    template_name = ORDNER + "_vorschlag.html"
    permission_required = ["website.view", "website.publish"]

    def post(self, request: HttpRequest, *args: Any, **kwargs: Any) -> HttpResponse:
        ansicht: Any = self
        kennung = str(kwargs.get("kennung", ""))
        if request.POST.get("aktion") == "verwerfen":
            assistent.vorschlag_verwerfen(ansicht.membership, self.website, kennung)
            meldung, ok = "Vorschlag verworfen.", True
        else:
            meldung = assistent.vorschlag_ausfuehren(self.website, ansicht.membership, kennung, client=self.client)
            ok = meldung.startswith("Erledigt")
        # Bleibt der Vorschlag offen (Ausgang unklar), steht er mit der Meldung wieder zum Bestätigen da
        offen = assistent.offene_vorschlaege(ansicht.membership, self.website, [kennung])
        if ansicht.is_htmx:
            return self.render_to_response(
                {
                    "meldung": meldung,
                    "ok": ok,
                    "vorschlag": offen[0] if offen else None,
                    "website": self.website,
                    "organization": ansicht.organization,
                    "darf_veroeffentlichen": True,
                }
            )
        (messages.success if ok else messages.error)(request, meldung)
        ziel = reverse(
            "work:website_uebersicht", kwargs={"org_slug": ansicht.organization.slug, "website_id": self.website.pk}
        )
        return redirect(f"{ziel}?{urlencode({'vorschlag': kennung})}" if offen else ziel)


# -- Bereiche und Einträge -----------------------------------------------------------------------------------------


class WebsiteBereichView(WebsiteMixin, TemplateView):
    """Einträge eines Bereichs (Liste) bzw. die Angaben eines Bereichs ohne Liste (Einstellungen)."""

    template_name = ORDNER + "bereich.html"

    def get(self, request: HttpRequest, *args: Any, **kwargs: Any) -> HttpResponse:
        ansicht: Any = self
        try:
            bereich = self.bereich()
            sprache = self.sprache(bereich)
            liste = bereich.op("list")
            kontext = ansicht.get_context_data(**kwargs)
            kontext.update(self.basis(bereich=bereich, sprache=sprache, reiter=bereich.kennung))
            if liste is None:
                lesen = bereich.op("read")
                if lesen is None:
                    raise Http404("Bereich nicht gefunden.")
                daten = self.client.anfrage("GET", lesen.pfad).daten
                kontext["angaben"] = angaben(daten if isinstance(daten, Mapping) else {})
                kontext["nur_angaben"] = True
                return self.render_to_response(kontext)
            try:
                offset = max(0, int(str(request.GET.get("offset", "0"))))
            except ValueError:
                offset = 0
            status = str(request.GET.get("status", ""))
            params: dict[str, Any] = {"limit": SEITE_GROESSE, "offset": offset}
            if status in ("draft", "published") and bereich.status_filter:
                params["status"] = status
            else:
                status = ""
            if sprache and "language" in liste.abfrage:
                params["language"] = sprache
            daten = self.client.anfrage("GET", liste.pfad, params=params).daten
        except WebsiteError as fehler:
            return self.stoerung(fehler)
        zeilen = []
        for eintrag in _eintraege(daten):
            text, art = stand(eintrag)
            zeilen.append(
                {
                    "kennung": str(eintrag.get("id", "")),
                    # Kurzname für Verweise per ``slug`` (Kategorien), frei eingegeben bei großen Auswahlen
                    "kurzname": eintrag["slug"] if isinstance(eintrag.get("slug"), str) else "",
                    "titel": beschreibung.titel_von(eintrag),
                    "stand": text,
                    "stand_art": art,
                    "datum": zeitpunkt(eintrag.get("start") or eintrag.get("date") or eintrag.get("updated_at")),
                    "art": formulare.auswahl_text(str(eintrag["kind"])) if isinstance(eintrag.get("kind"), str) else "",
                    "verlinkt": bereich.op("get") is not None and bool(_KENNUNG.fullmatch(str(eintrag.get("id", "")))),
                }
            )
        kontext.update(
            zeilen=zeilen,
            status=status,
            seite=_seite(daten, offset),
            darf_anlegen=self._darf_anlegen(bereich),
            anlegen_text="Neuer Entwurf" if bereich.op("create") else "Hochladen",
        )
        return self.render_to_response(kontext)

    def _darf_anlegen(self, bereich: Bereich) -> bool:
        op = bereich.op("create") or bereich.op("upload")
        return bool(op) and self.darf("website.edit") and self.schluessel_darf(bereich.kennung, ENTWERFEN)


def _datei(formular: formulare.WebsiteFormular) -> dict[str, tuple[str, bytes, str]]:
    """Hochgeladene Datei(en) für ``multipart/form-data``, geprüft im Formular (``formulare.datei_pruefen``)."""
    dateien: dict[str, tuple[str, bytes, str]] = {}
    for name, feld in formular.felder.items():
        datei = formular.cleaned_data.get(name) if feld.art == "datei" else None
        if datei is None:
            continue
        dateien[name] = (
            str(datei.name or "datei")[:200],
            datei.read(),
            str(datei.content_type or "application/octet-stream"),
        )
    return dateien


def _formular_text(wert: Any) -> str:
    """Wert eines Felds als Text für ``multipart/form-data``."""
    if isinstance(wert, bool):
        return "true" if wert else "false"
    if isinstance(wert, list):
        return ",".join(str(w) for w in wert)
    return str(wert)


class WebsiteEintragNeuView(WebsiteMixin, TemplateView):
    """Neuen Eintrag als Entwurf anlegen (bzw. eine Datei in die Medien hochladen)."""

    template_name = ORDNER + "eintrag.html"
    permission_required = ["website.view", "website.edit"]

    def _operation(self, bereich: Bereich) -> Operation:
        op = bereich.op("create") or bereich.op("upload")
        if op is None:
            raise Http404("In diesem Bereich legt man keine Einträge an.")
        return op

    def _antwort(
        self,
        formular: formulare.WebsiteFormular,
        bereich: Bereich,
        sprache: str,
        status: int = 200,
        idempotenz: str = "",
    ) -> HttpResponse:
        ansicht: Any = self
        kontext = ansicht.get_context_data(**self.eigene_kwargs())
        kontext.update(
            self.basis(
                bereich=bereich,
                sprache=sprache,
                reiter=bereich.kennung,
                formular=formular,
                neu=True,
                multipart=self._operation(bereich).multipart,
                darf_speichern=self.schluessel_darf(bereich.kennung, ENTWERFEN),
                idempotenz=idempotenz,
            )
        )
        return self.render_to_response(kontext, status=status)

    def get(self, request: HttpRequest, *args: Any, **kwargs: Any) -> HttpResponse:
        try:
            bereich = self.bereich()
            op = self._operation(bereich)
            sprache = self.sprache(bereich)
            formular = formulare.WebsiteFormular(felder=op.felder, optionen=self.optionen(op.felder, sprache))
        except WebsiteError as fehler:
            return self.stoerung(fehler)
        return self._antwort(formular, bereich, sprache)

    def post(self, request: HttpRequest, *args: Any, **kwargs: Any) -> HttpResponse:
        ansicht: Any = self
        try:
            bereich = self.bereich()
            op = self._operation(bereich)
            sprache = self.sprache(bereich)
            optionen = self.optionen(op.felder, sprache)
        except WebsiteError as fehler:
            return self.stoerung(fehler)
        formular = formulare.WebsiteFormular(request.POST, request.FILES, felder=op.felder, optionen=optionen)
        schluessel = _schluessel(request, self.website, f"{bereich.kennung}:anlegen")
        # Bei Fehlern vor dem Senden bleibt der Schlüssel: Er kann aus einem Versuch ohne Antwort stammen (503)
        gesendet = schluessel.rsplit(":", 1)[-1]
        if not self.schluessel_darf(bereich.kennung, ENTWERFEN):
            formular.add_error(None, KEIN_ENTWURF)
            return self._antwort(formular, bereich, sprache, status=403, idempotenz=gesendet)
        if not formular.is_valid():
            return self._antwort(formular, bereich, sprache, status=422, idempotenz=gesendet)
        rumpf = formulare.nutzdaten(formular)
        if veroeffentlicht_direkt(op, rumpf) and not self.darf("website.publish"):
            formular.add_error(None, WIRKT_ONLINE)
            return self._antwort(formular, bereich, sprache, status=403, idempotenz=gesendet)
        params = {"language": sprache} if sprache and "language" in op.abfrage else None
        try:
            if op.multipart:
                dateien = _datei(formular)
                text = {name: _formular_text(wert) for name, wert in rumpf.items()}
                antwort = self.client.anfrage(
                    "POST", op.pfad, params=params, dateien=dateien, formular=text, idempotency_key=schluessel
                )
            else:
                antwort = self.client.anfrage("POST", op.pfad, params=params, daten=rumpf, idempotency_key=schluessel)
        except WebsiteError as fehler:
            if fehler.code in ("ungueltig", "zu_gross"):
                formulare.fehler_uebernehmen(formular, fehler.felder or [])
                if not formular.errors:
                    formular.add_error(None, fehler.meldung)
                return self._antwort(formular, bereich, sprache, status=422)
            if fehler.code in ("kein_recht", "konflikt"):
                formular.add_error(None, fehler.meldung)
                return self._antwort(formular, bereich, sprache, status=409 if fehler.code == "konflikt" else 403)
            if fehler.code in VORUEBERGEHEND:
                # Ausgang offen: Eingaben und Idempotenzschlüssel bleiben, erneutes Senden legt höchstens einmal an
                # (eine Datei wählt man im Browser erneut aus)
                formular.add_error(None, NICHT_GESENDET.format(meldung=fehler.meldung))
                if op.multipart:
                    formular.add_error(None, DATEI_ERNEUT)
                return self._antwort(formular, bereich, sprache, status=503, idempotenz=gesendet)
            return self.stoerung(fehler)
        daten = antwort.daten if isinstance(antwort.daten, Mapping) else {}
        kennung = str(daten.get("id", ""))
        protokollieren(self.website, ansicht.membership, op.aktion, bereich.kennung, kennung)
        messages.success(request, "Hochgeladen." if op.multipart else "Entwurf angelegt.")
        slug = ansicht.organization.slug
        if bereich.op("get") is not None and _KENNUNG.fullmatch(kennung):
            ziel = reverse(
                "work:website_eintrag",
                kwargs={
                    "org_slug": slug,
                    "website_id": self.website.pk,
                    "bereich": bereich.kennung,
                    "kennung": kennung,
                },
            )
        else:
            ziel = reverse(
                "work:website_bereich",
                kwargs={"org_slug": slug, "website_id": self.website.pk, "bereich": bereich.kennung},
            )
        return _weiter(ziel, sprache)


def wirkt_online(
    op: Operation, eintrag: Mapping[str, Any], formular: formulare.WebsiteFormular, rumpf: Mapping[str, Any]
) -> bool:
    """
    Wirkt die Änderung sofort online? Bei Entwürfen nie; sonst bei Feldern, die laut Website sofort wirken, und bei
    Einträgen ohne Versionen (Werkzeug ohne ``_draft``: die Änderung ersetzt die veröffentlichte Fassung).
    """
    if stand(eintrag)[1] == "entwurf":
        return False
    if formulare.sofort_wirksam(formular, rumpf):
        return True
    return not op.werkzeug.endswith("_draft")


class WebsiteEintragView(WebsiteMixin, TemplateView):
    """Eintrag ansehen und, wer darf, ändern; dazu Aktionen (veröffentlichen, zurückziehen) und Links."""

    template_name = ORDNER + "eintrag.html"

    def _lesen(self, bereich: Bereich, sprache: str) -> tuple[dict[str, Any], str]:
        lesen = bereich.op("get")
        if lesen is None:
            raise Http404("Eintrag nicht gefunden.")
        params = {"language": sprache} if sprache and "language" in lesen.abfrage else None
        antwort = self.client.anfrage("GET", lesen.adresse(self.kennung()), params=params)
        daten = antwort.daten if isinstance(antwort.daten, dict) else {}
        return daten, antwort.etag or str(daten.get("etag") or "")

    def _antwort(
        self,
        bereich: Bereich,
        sprache: str,
        eintrag: Mapping[str, Any],
        etag: str,
        formular: formulare.WebsiteFormular | None = None,
        status: int = 200,
        basis: str = "",
        hinweis: str = "",
    ) -> HttpResponse:
        ansicht: Any = self
        aendern = bereich.op("update")
        darf_aendern = (
            aendern is not None and self.darf("website.edit") and self.schluessel_darf(bereich.kennung, ENTWERFEN)
        )
        if formular is None and darf_aendern and aendern is not None:
            formular = formulare.WebsiteFormular(
                felder=aendern.felder,
                optionen=self.optionen(aendern.felder, sprache),
                aendern=True,
                werte=beschreibung.werte_fuer_formular(aendern.felder, eintrag),
            )
        aktionen = []
        if self.darf("website.publish") and self.schluessel_darf(bereich.kennung, VEROEFFENTLICHEN):
            for op in bereich.aktionen:
                if op.aktion == "publish" and stand(eintrag)[1] == "online":
                    continue
                if op.aktion == "unpublish" and stand(eintrag)[1] == "entwurf":
                    continue
                zeit = next((f for f in op.felder if f.art == "datumzeit"), None)
                aktionen.append({"op": op, "text": AKTION_TEXT.get(op.aktion, op.titel or op.aktion), "zeit": zeit})
        text, art = stand(eintrag)
        beschriftung = {f.name: f.label for f in (aendern.felder if aendern else ())}
        kontext = ansicht.get_context_data(**self.eigene_kwargs())
        kontext.update(
            self.basis(
                bereich=bereich,
                sprache=sprache,
                reiter=bereich.kennung,
                eintrag=eintrag,
                titel=beschreibung.titel_von(eintrag),
                kennung=self.kennung(),
                etag=etag,
                stand=text,
                stand_art=art,
                geplant=zeitpunkt((eintrag.get("scheduled") or {}).get("publish_at"))
                if isinstance(eintrag.get("scheduled"), Mapping)
                else "",
                links=als_dict(eintrag.get("links")),
                formular=formular if darf_aendern else None,
                angaben=[] if darf_aendern else angaben(eintrag, beschriftung),
                aktionen=aktionen,
                versionen=bool(aendern and aendern.werkzeug.endswith("_draft")),
                sprachen_eintrag=[s for s in eintrag.get("languages") or [] if isinstance(s, str)],
                basis=(basis or formulare.basis(formular)) if darf_aendern and formular is not None else "",
                hinweis=hinweis,
            )
        )
        return self.render_to_response(kontext, status=status)

    def _konflikt(
        self,
        bereich: Bereich,
        sprache: str,
        aendern: Operation,
        formular: formulare.WebsiteFormular,
        gezeigt: formulare.Basis | None,
        eintrag: Mapping[str, Any],
        etag: str,
        alter_etag: str,
    ) -> HttpResponse:
        """
        Eintrag inzwischen auf der Website geändert: eigene Änderungen mit dem neuen Stand zusammenführen. Ist das
        Formular ungültig, bleibt es mit dem alten Stand stehen (das nächste Speichern führt dann zusammen).
        """
        if gezeigt is None:
            return self._antwort(bereich, sprache, eintrag, etag, status=409, hinweis=KONFLIKT_OHNE_BASIS)
        if not formular.is_valid():
            formular.add_error(None, WebsiteError("konflikt").meldung)
            basis = self.request.POST.get("basis", "")
            return self._antwort(bereich, sprache, eintrag, alter_etag, formular, status=409, basis=str(basis))
        werte = beschreibung.werte_fuer_formular(aendern.felder, eintrag)
        anfang, beide = formulare.zusammenfuehren(formular, gezeigt, werte)
        neu = formulare.WebsiteFormular(
            felder=aendern.felder,
            optionen=self.optionen(aendern.felder, sprache),
            aendern=True,
            werte=werte,
            initial=anfang,
            konflikte=beide,
        )
        hinweis = KONFLIKT_ZUSAMMENGEFUEHRT
        if beide:
            beschriftungen = ", ".join(str(neu.feld(name).label) for name in beide)
            hinweis = f"{hinweis} {KONFLIKT_BEIDE.format(felder=beschriftungen)}"
        return self._antwort(bereich, sprache, eintrag, etag, neu, status=409, hinweis=hinweis)

    def get(self, request: HttpRequest, *args: Any, **kwargs: Any) -> HttpResponse:
        try:
            bereich = self.bereich()
            sprache = self.sprache(bereich)
            eintrag, etag = self._lesen(bereich, sprache)
            return self._antwort(bereich, sprache, eintrag, etag)
        except WebsiteError as fehler:
            if fehler.code == "nicht_gefunden":
                raise Http404("Eintrag nicht gefunden.") from None
            return self.stoerung(fehler)

    def post(self, request: HttpRequest, *args: Any, **kwargs: Any) -> HttpResponse:
        ansicht: Any = self
        if not self.darf("website.edit"):
            raise PermissionDenied("Fehlende Berechtigung")
        try:
            bereich = self.bereich()
            aendern = bereich.op("update")
            if aendern is None or not self.schluessel_darf(bereich.kennung, ENTWERFEN):
                raise PermissionDenied("Diesen Eintrag ändert der Schlüssel der Website nicht.")
            sprache = self.sprache(bereich)
            eintrag, etag = self._lesen(bereich, sprache)
            optionen = self.optionen(aendern.felder, sprache)
        except WebsiteError as fehler:
            if fehler.code == "nicht_gefunden":
                raise Http404("Eintrag nicht gefunden.") from None
            return self.stoerung(fehler)
        werte = beschreibung.werte_fuer_formular(aendern.felder, eintrag)
        alter_etag = str(request.POST.get("etag", ""))
        gezeigt = formulare.basis_lesen(request.POST.get("basis"))
        formular = formulare.WebsiteFormular(
            request.POST,
            felder=aendern.felder,
            optionen=optionen,
            aendern=True,
            werte=werte,
            konflikte=gezeigt.konflikte if gezeigt else (),
        )
        if alter_etag and etag and alter_etag != etag:
            return self._konflikt(bereich, sprache, aendern, formular, gezeigt, eintrag, etag, alter_etag)
        if not formular.is_valid():
            return self._antwort(bereich, sprache, eintrag, etag, formular, status=422)
        rumpf = formulare.nutzdaten(formular, gezeigt)
        slug = ansicht.organization.slug
        ziel = reverse(
            "work:website_eintrag",
            kwargs={
                "org_slug": slug,
                "website_id": self.website.pk,
                "bereich": bereich.kennung,
                "kennung": self.kennung(),
            },
        )
        if not rumpf:
            messages.info(request, NICHTS_GEAENDERT)
            return _weiter(ziel, sprache)
        online = wirkt_online(aendern, eintrag, formular, rumpf) or veroeffentlicht_direkt(aendern, rumpf)
        if online and not self.darf("website.publish"):
            formular.add_error(None, WIRKT_ONLINE)
            return self._antwort(bereich, sprache, eintrag, etag, formular, status=403)
        params = {"language": sprache} if sprache and "language" in aendern.abfrage else None
        try:
            self.client.anfrage("PATCH", aendern.adresse(self.kennung()), params=params, daten=rumpf, if_match=etag)
        except WebsiteError as fehler:
            if fehler.code == "konflikt":
                try:
                    neuer, neuer_etag = self._lesen(bereich, sprache)
                except WebsiteError as zweiter:
                    return self.stoerung(zweiter)
                return self._konflikt(bereich, sprache, aendern, formular, gezeigt, neuer, neuer_etag, etag)
            if fehler.code == "ungueltig":
                formulare.fehler_uebernehmen(formular, fehler.felder or [])
                if not formular.errors:
                    formular.add_error(None, fehler.meldung)
                return self._antwort(bereich, sprache, eintrag, etag, formular, status=422)
            if fehler.code == "kein_recht":
                formular.add_error(None, fehler.meldung)
                return self._antwort(bereich, sprache, eintrag, etag, formular, status=403)
            if fehler.code in VORUEBERGEHEND:
                # If-Match schützt das erneute Senden: Hat die Website schon gespeichert, meldet sie einen Konflikt
                formular.add_error(None, NICHT_GESENDET.format(meldung=fehler.meldung))
                basis = str(request.POST.get("basis", ""))
                return self._antwort(bereich, sprache, eintrag, etag, formular, status=503, basis=basis)
            return self.stoerung(fehler)
        protokollieren(self.website, ansicht.membership, "update", bereich.kennung, self.kennung())
        if online:
            messages.success(request, "Gespeichert und online.")
        elif stand(eintrag)[1] in ("online", "offen", "geplant"):
            messages.success(
                request, "Als Entwurf gespeichert. Online erscheint die Änderung nach dem Veröffentlichen."
            )
        else:
            messages.success(request, "Gespeichert.")
        return _weiter(ziel, sprache)


class WebsiteAktionView(WebsiteMixin, View):
    """Aktion an einem Eintrag: veröffentlichen (sofort oder geplant), zurückziehen (``website.publish``)."""

    permission_required = ["website.view", "website.publish"]

    def post(self, request: HttpRequest, *args: Any, **kwargs: Any) -> HttpResponse:
        ansicht: Any = self
        slug = ansicht.organization.slug
        try:
            bereich = self.bereich()
        except WebsiteError as fehler:
            messages.error(request, fehler.meldung)
            return redirect("work:website_uebersicht", org_slug=slug, website_id=self.website.pk)
        kennung = self.kennung()
        op = next((o for o in bereich.aktionen if o.aktion == kwargs.get("aktion")), None)
        if op is None:
            raise Http404("Diese Aktion gibt es hier nicht.")
        if not self.schluessel_darf(bereich.kennung, VEROEFFENTLICHEN):
            raise PermissionDenied("Der Schlüssel der Website erlaubt das nicht.")
        sprache = self.sprache(bereich)
        ziel = reverse(
            "work:website_eintrag",
            kwargs={"org_slug": slug, "website_id": self.website.pk, "bereich": bereich.kennung, "kennung": kennung},
        )
        formular = formulare.WebsiteFormular(request.POST, felder=op.felder)
        if not formular.is_valid():
            messages.error(request, "Bitte den Zeitpunkt prüfen.")
            return _weiter(ziel, sprache)
        rumpf = formulare.nutzdaten(formular)
        params = {"language": sprache} if sprache and "language" in op.abfrage else None
        try:
            self.client.anfrage(
                "POST",
                op.adresse(kennung),
                params=params,
                daten=rumpf or None,
                if_match=str(request.POST.get("etag", "")),
                idempotency_key=_schluessel(request, self.website, f"{bereich.kennung}:{kennung}:{op.aktion}"),
            )
        except WebsiteError as fehler:
            if fehler.felder:
                messages.error(request, "; ".join(f.text for f in fehler.felder if f.text) or fehler.meldung)
            else:
                messages.error(request, fehler.meldung)
            return _weiter(ziel, sprache)
        protokollieren(self.website, ansicht.membership, op.aktion, bereich.kennung, kennung, geplant=bool(rumpf))
        messages.success(request, GEPLANT if rumpf else AKTION_ERLEDIGT.get(op.aktion, "Erledigt."))
        return _weiter(ziel, sprache)
