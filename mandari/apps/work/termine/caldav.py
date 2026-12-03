# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Abgleich mit dem eigenen Kalenderprogramm über CalDAV (Issue #1489, Schritt 3).

mandari ist Kalender-Server für die eigenen Termine der Organisation (RFC 4791, das Nötige aus RFC 4918): Ein
Kalenderprogramm (iPhone, Thunderbird, DAVx⁵, Outlook mit Erweiterung) meldet sich mit der E-Mail-Adresse und dem
Passwort eines Zugangs je Gerät an (``caldav_zugang``) und sieht den Kalender „Termine“ mit allen Terminen, die die
Person in Work sieht. Dort angelegte Termine erscheinen in mandari (zunächst nur für die Person selbst sichtbar),
Änderungen und Löschungen gehen in beide Richtungen, soweit die Person den Termin auch in Work ändern dürfte.
Sitzungen der Gremien und interne Sitzungen bleiben im Kalender-Abruf (iCal) und sind hier nicht enthalten.

Adressen:

- ``/.well-known/caldav`` → ``/caldav/`` (Auffinden)
- ``/caldav/`` Einstieg, nennt die Person
- ``/caldav/<mitgliedschaft>/`` Person und Kalender-Heim
- ``/caldav/<mitgliedschaft>/termine/`` Kalender
- ``/caldav/<mitgliedschaft>/termine/<datei>.ics`` Termin

Geschrieben wird nur über die Befehle ``work.appointment.create``, ``.update`` und ``.delete`` (API-first), mit
denselben Rechten und Prüfungen wie in Work. Ausgeliefert werden Titel, Zeit, Ort und der Weg zur Seite in Work, nicht
die Beschreibung (wie beim Kalender-Abruf); eine Änderung aus dem Kalenderprogramm lässt die Beschreibung in Work
unverändert. Serien, mehrere Termine je Datei und Termine mit Uhrzeit über mehrere Tage nimmt der Server nicht an
(``ics_lesen``). Synchronisation über ``getctag`` und ``getetag``; ``sync-collection`` gibt es nicht.
"""

from __future__ import annotations

import hashlib
import logging
from collections.abc import Iterable
from datetime import UTC, datetime
from typing import Any, Final
from urllib.parse import quote, unquote, urlsplit
from xml.etree import ElementTree as ET  # noqa: S405 – nur zum Schreiben; gelesen wird mit defusedxml

from defusedxml import ElementTree as SicheresET
from django.conf import settings
from django.http import HttpRequest, HttpResponse, HttpResponsePermanentRedirect
from django.utils.decorators import method_decorator
from django.views import View
from django.views.decorators.csrf import csrf_exempt

from apps.common.ical import build_ics_object

from . import caldav_zugang, ics_lesen, termine
from .models import KalenderGeraet, Termin

logger = logging.getLogger(__name__)

DAV: Final = "DAV:"
CAL: Final = "urn:ietf:params:xml:ns:caldav"
CS: Final = "http://calendarserver.org/ns/"
ET.register_namespace("d", DAV)
ET.register_namespace("cal", CAL)
ET.register_namespace("cs", CS)

#: Größte Anfrage (PROPFIND, REPORT, PUT)
MAX_BYTES: Final = 256 * 1024
ERLAUBT: Final = "OPTIONS, PROPFIND, REPORT, GET, HEAD, PUT, DELETE"
REALM: Final = 'Basic realm="mandari Kalender", charset="UTF-8"'

WURZEL: Final = "wurzel"
HEIM: Final = "heim"
KALENDER: Final = "kalender"
TERMIN: Final = "termin"


def _q(ns: str, name: str) -> str:
    return f"{{{ns}}}{name}"


def _xml(wurzel: ET.Element, status: int = 207) -> HttpResponse:
    inhalt = ET.tostring(wurzel, encoding="utf-8", xml_declaration=True)
    return HttpResponse(inhalt, status=status, content_type='application/xml; charset="utf-8"')


def _fehler(status: int, ns: str, bedingung: str, text: str = "") -> HttpResponse:
    """Fehler mit Vorbedingung (RFC 4918, 16) und lesbarem Satz."""
    wurzel = ET.Element(_q(DAV, "error"))
    ET.SubElement(wurzel, _q(ns, bedingung))
    if text:
        ET.SubElement(wurzel, _q(DAV, "responsedescription")).text = text
    return _xml(wurzel, status)


# =============================================================================
# Termine als Kalenderobjekte
# =============================================================================


class _Sammlung:
    """Die Termine, die die Person sieht, mit ihren Dateinamen (einmal je Anfrage berechnet)."""

    def __init__(self, membership: Any) -> None:
        self.membership = membership
        self._termine: list[Termin] | None = None
        self._namen: dict[str, Termin] | None = None

    @property
    def termine(self) -> list[Termin]:
        if self._termine is None:
            self._termine = list(
                termine.sichtbare(self.membership).select_related("organization").order_by("start", "created_at")
            )
        return self._termine

    def name(self, termin: Termin) -> str:
        ablage: Any = termin
        gespeichert = ablage.get_ical_name_decrypted() if termin.ical_name_encrypted else ""
        return str(gespeichert or f"{termin.pk}.ics")

    def nach_namen(self) -> dict[str, Termin]:
        if self._namen is None:
            # Bei gleichem Namen (sollte nicht vorkommen, ``dateiname_frei``) gilt der ältere Termin
            namen: dict[str, Termin] = {}
            for termin in sorted(self.termine, key=lambda t: t.created_at):
                namen.setdefault(self.name(termin), termin)
            self._namen = namen
        return self._namen

    def finden(self, name: str) -> Termin | None:
        return self.nach_namen().get(name)

    def uid_vergeben(self, uid: str) -> bool:
        """
        Trägt schon ein Termin in diesem Kalender (den Terminen, die die Person sieht) diese Kennung? Eindeutig muss
        sie nur je Kalender sein (RFC 4791, 5.3.2); Termine, die die Person nicht sieht, bleiben unerwähnt.
        """
        return any(_uid(termin) == uid for termin in self.termine)

    def ctag(self) -> str:
        teile = "|".join(f"{termin.pk}:{termin.updated_at.isoformat()}" for termin in self.termine)
        return hashlib.sha256(teile.encode("utf-8")).hexdigest()[:32]


def _etag(termin: Termin) -> str:
    wert = hashlib.sha256(f"{termin.pk}:{termin.updated_at.isoformat()}".encode()).hexdigest()[:32]
    return f'"{wert}"'


def _uid(termin: Termin) -> str:
    ablage: Any = termin
    gespeichert = ablage.get_ical_uid_decrypted() if termin.ical_uid_encrypted else ""
    return str(gespeichert or f"termin-{termin.pk}@mandari")


def _ics(termin: Termin) -> bytes:
    basis = str(getattr(settings, "SITE_URL", "")).rstrip("/")
    slug = termin.organization.slug
    return build_ics_object(
        {
            "uid": _uid(termin),
            "summary": termin.title,
            "start": termin.start,
            "end": termin.end,
            "all_day": termin.all_day,
            "location": termin.location,
            "url": f"{basis}/work/{slug}/termine/{termin.pk}/",
            # Stabil je Fassung: Dasselbe ETag liefert immer denselben Inhalt
            "dtstamp": termin.updated_at,
        }
    )


# =============================================================================
# Ansicht
# =============================================================================


@method_decorator(csrf_exempt, name="dispatch")
class CalDAVAuffindenView(View):
    """
    ``/.well-known/caldav`` (RFC 6764, 5): Kalenderprogramme fragen hier mit PROPFIND oder GET nach dem Einstieg. Jede
    Methode wird auf ``/caldav/`` weitergeleitet; eine ``RedirectView`` kennte PROPFIND nicht (405).
    """

    def dispatch(self, request: HttpRequest, *args: Any, **kwargs: Any) -> Any:
        return HttpResponsePermanentRedirect("/caldav/")


@method_decorator(csrf_exempt, name="dispatch")
class CalDAVView(View):
    """CalDAV für die eigenen Termine; Anmeldung mit einem Zugang je Gerät (HTTP Basic)."""

    http_method_names = ["options", "propfind", "report", "get", "head", "put", "delete"]
    ebene: str = WURZEL

    geraet: KalenderGeraet
    sammlung: _Sammlung

    def dispatch(self, request: HttpRequest, *args: Any, **kwargs: Any) -> Any:
        if request.method == "OPTIONS":
            return self._optionen()
        if caldav_zugang.gesperrt(request):
            gesperrt = HttpResponse("Zu viele Fehlversuche.", status=429, content_type="text/plain; charset=utf-8")
            gesperrt["Retry-After"] = str(caldav_zugang.FEHLER_FENSTER)
            return gesperrt
        geraet = caldav_zugang.anmelden(request)
        if geraet is None:
            anmelden = HttpResponse("Anmeldung nötig.", status=401, content_type="text/plain; charset=utf-8")
            anmelden["WWW-Authenticate"] = REALM
            return anmelden
        mitglied = kwargs.get("mitglied")
        if mitglied is not None and str(mitglied) != str(geraet.membership_id):
            return HttpResponse(status=403)
        if int(request.META.get("CONTENT_LENGTH") or 0) > MAX_BYTES or len(request.body) > MAX_BYTES:
            return HttpResponse(status=413)
        self.geraet = geraet
        self.sammlung = _Sammlung(geraet.membership)
        # Für die Befehle (``apps.work.befehle.ausfuehren``): Person und Organisation des Zugangs
        anfrage: Any = request
        anfrage.user = geraet.membership.user
        anfrage.organization = geraet.membership.organization
        anfrage.membership = geraet.membership
        antwort: Any = super().dispatch(request, *args, **kwargs)
        antwort["DAV"] = "1, 3, calendar-access"
        return antwort

    def _optionen(self) -> HttpResponse:
        antwort = HttpResponse(status=200)
        antwort["DAV"] = "1, 3, calendar-access"
        antwort["Allow"] = ERLAUBT
        return antwort

    # -------------------------------------------------------------------------
    # Adressen
    # -------------------------------------------------------------------------

    def _heim(self) -> str:
        return f"/caldav/{self.geraet.membership_id}/"

    def _kalender(self) -> str:
        return f"{self._heim()}termine/"

    def _termin_adresse(self, termin: Termin) -> str:
        return f"{self._kalender()}{quote(self.sammlung.name(termin), safe='@+=')}"

    # -------------------------------------------------------------------------
    # PROPFIND
    # -------------------------------------------------------------------------

    def propfind(self, request: HttpRequest, *args: Any, **kwargs: Any) -> HttpResponse:
        gewuenscht = _gewuenschte_eigenschaften(request.body)
        tiefe = request.META.get("HTTP_DEPTH", "0")
        wurzel = ET.Element(_q(DAV, "multistatus"))
        if self.ebene == TERMIN:
            termin = self.sammlung.finden(str(kwargs["datei"]))
            if termin is None:
                return HttpResponse(status=404)
            self._antwort(wurzel, self._termin_adresse(termin), self._termin_props(termin), gewuenscht)
            return _xml(wurzel)
        if self.ebene == WURZEL:
            self._antwort(wurzel, "/caldav/", self._wurzel_props(), gewuenscht)
        elif self.ebene == HEIM:
            self._antwort(wurzel, self._heim(), self._heim_props(), gewuenscht)
            if tiefe == "1":
                self._antwort(wurzel, self._kalender(), self._kalender_props(), gewuenscht)
        else:
            self._antwort(wurzel, self._kalender(), self._kalender_props(), gewuenscht)
            if tiefe == "1":
                for termin in self.sammlung.termine:
                    self._antwort(wurzel, self._termin_adresse(termin), self._termin_props(termin), gewuenscht)
        return _xml(wurzel)

    def _gemeinsam(self) -> dict[str, Any]:
        return {
            _q(DAV, "current-user-principal"): _href(self._heim()),
            _q(DAV, "principal-URL"): _href(self._heim()),
            _q(CAL, "calendar-home-set"): _href(self._heim()),
        }

    def _wurzel_props(self) -> dict[str, Any]:
        return {
            _q(DAV, "resourcetype"): [_q(DAV, "collection")],
            _q(DAV, "displayname"): "mandari",
            **self._gemeinsam(),
        }

    def _heim_props(self) -> dict[str, Any]:
        person = self.geraet.membership.user
        return {
            _q(DAV, "resourcetype"): [_q(DAV, "collection"), _q(DAV, "principal")],
            _q(DAV, "displayname"): person.get_display_name() or person.email,
            _q(CAL, "calendar-user-address-set"): _href(f"mailto:{person.email}"),
            **self._gemeinsam(),
        }

    def _kalender_props(self) -> dict[str, Any]:
        organisation = self.geraet.membership.organization
        return {
            _q(DAV, "resourcetype"): [_q(DAV, "collection"), _q(CAL, "calendar")],
            _q(DAV, "displayname"): f"Termine {organisation.name}",
            _q(CAL, "supported-calendar-component-set"): _komponenten(),
            _q(CS, "getctag"): self.sammlung.ctag(),
            _q(DAV, "current-user-privilege-set"): _rechte(self._darf_anlegen()),
            _q(DAV, "owner"): _href(self._heim()),
            _q(DAV, "supported-report-set"): _berichte(),
            **self._gemeinsam(),
        }

    def _termin_props(self, termin: Termin) -> dict[str, Any]:
        return {
            _q(DAV, "resourcetype"): [],
            _q(DAV, "getetag"): _etag(termin),
            _q(DAV, "getcontenttype"): "text/calendar; charset=utf-8; component=vevent",
            _q(DAV, "current-user-privilege-set"): _rechte(termine.darf_aendern(self.geraet.membership, termin)),
        }

    def _darf_anlegen(self) -> bool:
        """Darf die Person im Kalender anlegen (wie „Termin anlegen“ in Work)? Sonst meldet er nur Lesen."""
        return bool(termine.darf_anlegen(self.geraet.membership))

    def _antwort(
        self, wurzel: ET.Element, adresse: str, vorhanden: dict[str, Any], gewuenscht: list[str] | None
    ) -> None:
        response = ET.SubElement(wurzel, _q(DAV, "response"))
        ET.SubElement(response, _q(DAV, "href")).text = adresse
        namen = list(vorhanden) if gewuenscht is None else gewuenscht
        gefunden = [name for name in namen if name in vorhanden]
        fehlend = [name for name in namen if name not in vorhanden]
        if gefunden:
            _propstat(response, [(name, vorhanden[name]) for name in gefunden], "HTTP/1.1 200 OK")
        if fehlend:
            _propstat(response, [(name, None) for name in fehlend], "HTTP/1.1 404 Not Found")

    # -------------------------------------------------------------------------
    # REPORT
    # -------------------------------------------------------------------------

    def report(self, request: HttpRequest, *args: Any, **kwargs: Any) -> HttpResponse:
        if self.ebene != KALENDER:
            return _fehler(403, DAV, "supported-report")
        try:
            anfrage = SicheresET.fromstring(request.body or b"<x/>")
        except Exception:
            return HttpResponse(status=400)
        art = anfrage.tag
        prop = anfrage.find(_q(DAV, "prop"))
        gewuenscht = [kind.tag for kind in prop] if prop is not None else []
        mit_daten = _q(CAL, "calendar-data") in gewuenscht
        wurzel = ET.Element(_q(DAV, "multistatus"))
        if art == _q(CAL, "calendar-multiget"):
            for href in anfrage.findall(_q(DAV, "href")):
                adresse = unquote(urlsplit((href.text or "").strip()).path)
                name = adresse.rsplit("/", 1)[-1]
                termin = self.sammlung.finden(name) if adresse.startswith(self._kalender()) else None
                if termin is None:
                    response = ET.SubElement(wurzel, _q(DAV, "response"))
                    ET.SubElement(response, _q(DAV, "href")).text = adresse
                    ET.SubElement(response, _q(DAV, "status")).text = "HTTP/1.1 404 Not Found"
                    continue
                self._objekt(wurzel, termin, mit_daten)
            return _xml(wurzel)
        if art == _q(CAL, "calendar-query"):
            # Nur Termine (VEVENT); eine Abfrage nach Aufgaben oder anderem liefert nichts
            komponenten = {element.get("name", "").upper() for element in anfrage.iter(_q(CAL, "comp-filter"))}
            if komponenten - {"VCALENDAR", "VEVENT"}:
                return _xml(wurzel)
            von, bis = _zeitraum(anfrage)
            for termin in self.sammlung.termine:
                if _im_zeitraum(termin, von, bis):
                    self._objekt(wurzel, termin, mit_daten)
            return _xml(wurzel)
        return _fehler(403, DAV, "supported-report")

    def _objekt(self, wurzel: ET.Element, termin: Termin, mit_daten: bool) -> None:
        response = ET.SubElement(wurzel, _q(DAV, "response"))
        ET.SubElement(response, _q(DAV, "href")).text = self._termin_adresse(termin)
        werte: list[tuple[str, Any]] = [(_q(DAV, "getetag"), _etag(termin))]
        if mit_daten:
            werte.append((_q(CAL, "calendar-data"), _ics(termin).decode("utf-8")))
        _propstat(response, werte, "HTTP/1.1 200 OK")

    # -------------------------------------------------------------------------
    # GET, PUT, DELETE
    # -------------------------------------------------------------------------

    def get(self, request: HttpRequest, *args: Any, **kwargs: Any) -> HttpResponse:
        if self.ebene != TERMIN:
            return HttpResponse("CalDAV von mandari", content_type="text/plain; charset=utf-8")
        termin = self.sammlung.finden(str(kwargs["datei"]))
        if termin is None:
            return HttpResponse(status=404)
        antwort = HttpResponse(_ics(termin), content_type="text/calendar; charset=utf-8")
        antwort["ETag"] = _etag(termin)
        return antwort

    def head(self, request: HttpRequest, *args: Any, **kwargs: Any) -> HttpResponse:
        antwort = self.get(request, *args, **kwargs)
        antwort.content = b""
        return antwort

    def put(self, request: HttpRequest, *args: Any, **kwargs: Any) -> HttpResponse:
        from apps.work.befehle import ausfuehren
        from apps.work.befehle import termine as befehle

        if self.ebene != TERMIN:
            return HttpResponse(status=405)
        name = str(kwargs["datei"])
        try:
            gelesen = ics_lesen.lesen(request.body)
        except ics_lesen.TerminUnpassendError as fehler:
            return _fehler(403, CAL, "valid-calendar-object-resource", str(fehler))
        termin = self.sammlung.finden(name)
        passt = request.META.get("HTTP_IF_MATCH")
        neu_verlangt = request.META.get("HTTP_IF_NONE_MATCH", "").strip() == "*"
        inhalt = _inhalt(gelesen)
        if termin is None:
            if passt:
                return HttpResponse(status=412)
            if self.sammlung.uid_vergeben(gelesen.uid):
                return _fehler(403, CAL, "no-uid-conflict", "Diese Kennung trägt schon ein Termin.")
            # Aus dem Kalenderprogramm: zunächst nur für die Person selbst sichtbar
            inhalt |= {"visibility": Termin.PRIVAT, "calendar_uid": gelesen.uid, "calendar_resource": name}
            ergebnis = ausfuehren(request, befehle.TERMIN_ANLEGEN, inhalt)
            return _befehl_antwort(ergebnis, 201)
        if neu_verlangt or not _passt(passt, termin):
            return HttpResponse(status=412)
        if not termine.darf_aendern(self.geraet.membership, termin):
            return _fehler(403, DAV, "need-privileges", "Diesen Termin dürfen Sie nicht ändern.")
        ergebnis = ausfuehren(request, befehle.TERMIN_AENDERN, {"appointment": str(termin.pk), **inhalt})
        return _befehl_antwort(ergebnis, 204)

    def delete(self, request: HttpRequest, *args: Any, **kwargs: Any) -> HttpResponse:
        from apps.work.befehle import ausfuehren
        from apps.work.befehle import termine as befehle

        if self.ebene != TERMIN:
            return HttpResponse(status=405)
        termin = self.sammlung.finden(str(kwargs["datei"]))
        if termin is None:
            return HttpResponse(status=404)
        if not _passt(request.META.get("HTTP_IF_MATCH"), termin):
            return HttpResponse(status=412)
        if not termine.darf_aendern(self.geraet.membership, termin):
            return _fehler(403, DAV, "need-privileges", "Diesen Termin dürfen Sie nicht löschen.")
        ergebnis = ausfuehren(request, befehle.TERMIN_LOESCHEN, {"appointment": str(termin.pk)})
        return _befehl_antwort(ergebnis, 204)


# =============================================================================
# Hilfen
# =============================================================================


def _inhalt(gelesen: ics_lesen.GelesenerTermin) -> dict[str, Any]:
    """Inhalt für ``work.appointment.create``/``.update`` aus einem gelesenen Termin (ohne Beschreibung)."""
    inhalt: dict[str, Any] = {
        "title": gelesen.titel,
        "day": gelesen.tag.isoformat(),
        "all_day": gelesen.ganztaegig,
        "location": gelesen.ort,
    }
    if gelesen.ganztaegig:
        inhalt |= {"last_day": gelesen.letzter_tag.isoformat() if gelesen.letzter_tag else None}
        inhalt |= {"start_time": None, "end_time": None}
    else:
        inhalt |= {
            "start_time": gelesen.beginn.strftime("%H:%M") if gelesen.beginn else None,
            "end_time": gelesen.ende.strftime("%H:%M") if gelesen.ende else None,
            "last_day": None,
        }
    return inhalt


def _befehl_antwort(ergebnis: Any, erfolg: int) -> HttpResponse:
    if ergebnis.ok:
        return HttpResponse(status=erfolg)
    problem = ergebnis.problem
    status = getattr(problem, "status", 500)
    if status in (403, 404):
        return _fehler(403, DAV, "need-privileges", ergebnis.meldung)
    if status == 422:
        return _fehler(403, CAL, "valid-calendar-object-resource", ergebnis.meldung)
    logger.warning("CalDAV: Befehl %s abgelehnt (%s)", ergebnis.befehl, status)
    return HttpResponse(status=500)


def _href(adresse: str) -> ET.Element:
    element = ET.Element(_q(DAV, "href"))
    element.text = adresse
    return element


def _komponenten() -> ET.Element:
    element = ET.Element(_q(CAL, "supported-calendar-component-set"))
    ET.SubElement(element, _q(CAL, "comp"), {"name": "VEVENT"})
    return element


def _rechte(schreiben: bool) -> ET.Element:
    """Rechte der Person: immer lesen, schreiben nur, wenn sie darf (sonst bieten Programme Bearbeiten erst an)."""
    element = ET.Element(_q(DAV, "current-user-privilege-set"))
    for recht in ("read", "write", "write-content", "bind", "unbind") if schreiben else ("read",):
        ET.SubElement(ET.SubElement(element, _q(DAV, "privilege")), _q(DAV, recht))
    return element


def _passt(if_match: str | None, termin: Termin) -> bool:
    """``If-Match``: ohne Angabe oder ``*`` passend, sonst ein ETag der Liste."""
    if not if_match:
        return True
    werte = {wert.strip() for wert in if_match.split(",")}
    return "*" in werte or _etag(termin) in werte


def _berichte() -> ET.Element:
    element = ET.Element(_q(DAV, "supported-report-set"))
    for bericht in ("calendar-multiget", "calendar-query"):
        ET.SubElement(
            ET.SubElement(ET.SubElement(element, _q(DAV, "supported-report")), _q(DAV, "report")), _q(CAL, bericht)
        )
    return element


def _propstat(response: ET.Element, werte: Iterable[tuple[str, Any]], status: str) -> None:
    propstat = ET.SubElement(response, _q(DAV, "propstat"))
    prop = ET.SubElement(propstat, _q(DAV, "prop"))
    for name, wert in werte:
        element = ET.SubElement(prop, name)
        if isinstance(wert, ET.Element):
            # Eine Hülle mit gleichem Namen (Komponenten, Rechte, Berichte) gibt nur ihre Kinder weiter
            for kind in list(wert) if wert.tag == name else [wert]:
                element.append(kind)
        elif isinstance(wert, list):
            for kind in wert:
                ET.SubElement(element, kind)
        elif wert is not None:
            element.text = str(wert)
    ET.SubElement(propstat, _q(DAV, "status")).text = status


def _gewuenschte_eigenschaften(body: bytes) -> list[str] | None:
    """Namen der gewünschten Eigenschaften; ``None`` für alle (leerer Inhalt, ``allprop``, ``propname``)."""
    if not body or not body.strip():
        return None
    try:
        anfrage = SicheresET.fromstring(body)
    except Exception:
        return None
    prop = anfrage.find(_q(DAV, "prop"))
    if prop is None:
        return None
    return [kind.tag for kind in prop]


def _zeitraum(anfrage: Any) -> tuple[datetime | None, datetime | None]:
    """Zeitraum aus ``time-range`` eines ``calendar-query`` (UTC), sonst offen."""
    bereich = anfrage.find(f".//{_q(CAL, 'time-range')}")
    if bereich is None:
        return None, None

    def _lesen(wert: str | None) -> datetime | None:
        if not wert:
            return None
        try:
            return datetime.strptime(wert.rstrip("Z"), "%Y%m%dT%H%M%S").replace(tzinfo=UTC)
        except ValueError:
            return None

    return _lesen(bereich.get("start")), _lesen(bereich.get("end"))


def _im_zeitraum(termin: Termin, von: datetime | None, bis: datetime | None) -> bool:
    """Überschneidet der Termin den Zeitraum (RFC 4791, 9.9)? Ein Termin, der genau zum Beginn endet, nicht."""
    if von is not None:
        if termin.end is not None and termin.end <= von:
            return False
        if termin.end is None and termin.start < von:
            return False
    return not (bis is not None and termin.start >= bis)
