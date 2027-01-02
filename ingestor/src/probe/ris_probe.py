"""
Zensus-Werkzeug ``probe_ris`` (Issue #114).

Bevor ein weiterer Adapter entsteht, muss klar sein, welches Ratsinformationssystem
eine Kommune einsetzt, ob ihre robots.txt Crawling erlaubt, ob ein Bot-Gate davor
liegt und ob nicht längst eine OParl-Schnittstelle existiert. Diese Prüfung stellt
je Kommune **höchstens fünf Anfragen** (robots.txt, Startseite, bei 403 eine
Vergleichsanfrage mit neutralem Client, danach OParl-Kandidaten) und umgeht nichts:
Gates werden erkannt und gemeldet, nicht überwunden.

Der Takt je Host gilt auch hier (Issue #1027): Vor jeder Anfrage, auch vor jeder
Weiterleitung, reserviert die Prüfung einen Zeitpunkt in der Drossel des Ingestors
(``src/client/host_pacing.py``, Redis über alle Prozesse), also höchstens eine Anfrage je
``settings.request_interval`` (Standard eine Sekunde) an denselben Host. Ist für den Host
eine Quelle mit größerem ``request_interval`` registriert, gilt deren Abstand
(``host_intervals``). Jede Weiterleitung zählt als eigene Anfrage gegen die fünf. Die
Vergleichsanfrage trägt wie im Abgleich die Standardkennung der HTTP-Bibliothek
(``oparl_client.NEUTRAL_USER_AGENT``, ``python-httpx/<Version>``), geht an die Adresse,
die 403 geliefert hat, folgt keiner Weiterleitung und entfällt, wenn
``settings.oparl_ua_probe_enabled`` aus ist. Nur eine erfolgreiche Antwort (2xx) darauf ergibt
den Befund „User-Agent gesperrt“; eine Weiterleitung bleibt unklar (Hinweis mit Status und Ziel).

Die robots.txt gilt auch hier (RFC 9309, ``mandari_oparl.robots``): Gesperrte Pfade fragen
wir nicht an, auch nicht als Ziel einer Weiterleitung (geprüft gegen die robots.txt des
Ziel-Hosts, die neu zu ladende kostet eine Anfrage). Ist die Startseite gesperrt, entfallen
Startseite und Vergleichsanfrage; ist die robots.txt nicht erreichbar (5xx, 408, 429,
Netzfehler), endet die Prüfung nach dieser einen Anfrage mit dem Befund „nicht erreichbar“.

Die reinen Funktionen (Fingerprint, robots-Verdict, Gate-Erkennung, Kandidatenliste)
sind ohne Netz testbar; ``probe_url`` bindet sie mit einem ``httpx.AsyncClient``
zusammen.
"""

from __future__ import annotations

import json
import re
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import asdict, dataclass, field
from typing import Any
from urllib.parse import urljoin, urlparse, urlunparse

import httpx
from mandari_oparl.abgleich import detect_gate
from mandari_oparl.crawler import PRODUCT_TOKEN, product_token
from mandari_oparl.pacing import interval_for_host
from mandari_oparl.robots import STATE_UNREACHABLE, RobotsTxt, host_key
from mandari_oparl.robots import robots_url as robots_txt_url

from src.client.host_pacing import host_pacer
from src.client.oparl_client import NEUTRAL_USER_AGENT, neutral_redirect_note
from src.client.oparl_compat import detect_oparl_version, is_oparl_error
from src.config import settings

MAX_REQUESTS = 5
TIMEOUT_SECONDS = 15.0

VENDOR_LABELS = {
    "sessionnet": "Somacos SessionNet",
    "allris3": "ALLRIS 3 (klassische ASP-Oberfläche)",
    "allris4": "ALLRIS 4 (Wicket/Ajax, /public/)",
    "sternberg_rim": "Sternberg RIM (SD.NET RIM)",
    "rubin": "more! rubin (gremien.info)",
    "regisafe": "regisafe (Liferay-Portlet)",
    "komuna": "komuna (React-SPA)",
    "unbekannt": "unbekannt",
}

#: OParl-Pfadmuster je Hersteller (Reihenfolge = Probierreihenfolge), danach die allgemeinen.
OPARL_PATHS_BY_VENDOR: dict[str, list[str]] = {
    "sessionnet": ["/bi/oparl/1.0/system.asp", "/oparl/1.0/system.asp"],
    "allris4": ["/public/oparl/system", "/oparl/v1/system"],
    "allris3": ["/oparl/v1/system"],
    "sternberg_rim": ["/webservice/oparl/v1.1/system", "/webservice/oparl/v1/system"],
    "rubin": ["/oparl/system", "/oparl/v1.1/system"],
    "regisafe": ["/oparl/v1/system"],
    "komuna": ["/oparl/v1/system"],
}
OPARL_PATHS_GENERIC = ["/oparl/system", "/oparl/v1/system", "/oparl/v1.1/system"]

_STERNBERG = re.compile(r"sd\.?net(?:\s*rim)?|sdnetrim")
_GREMIEN_INFO = re.compile(r"gremien\.info")


def _hostname_matches(host: str, domain: str) -> bool:
    """Exakter Host oder Subdomain – kein Teilstring-Vergleich."""
    host = host.split(":")[0]
    return host == domain or host.endswith("." + domain)


@dataclass
class ProbeResult:
    url: str
    host: str = ""
    vendor: str = "unbekannt"
    vendor_label: str = VENDOR_LABELS["unbekannt"]
    landing_status: int | None = None
    robots: str = "unbekannt"  # erlaubt | gesperrt | nicht_vorhanden | nicht_erreichbar | unbekannt
    robots_detail: str = ""
    gate: str | None = None  # browser_verification | proof_of_work | waf_forbidden
    ua_blocked: bool = False
    oparl_endpoint: str | None = None
    oparl_version: str | None = None
    oparl_checked: list[str] = field(default_factory=list)
    requests: int = 0
    sync_config: dict[str, Any] | None = None
    #: Verzeichnis der Seiten eines Scraper-Adapters (ALLRIS 3: dort liegen si010_e.asp, vo020.asp …)
    scraper_base_url: str | None = None
    notes: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


# ---------------------------------------------------------------------------
# Reine Funktionen
# ---------------------------------------------------------------------------


def fingerprint(html: str, url: str = "", headers: dict[str, str] | None = None) -> str:
    """Hersteller aus Startseite, URL und Antwort-Headern erkennen (Kennung aus VENDOR_LABELS)."""
    text = (html or "").lower()
    try:
        host = urlparse(url).netloc.lower() if url else ""
    except ValueError:  # etwa eine unvollständige IPv6-Adresse
        host = ""
    kopf = {k.lower(): v.lower() for k, v in (headers or {}).items()}
    generator = ""
    m = re.search(r'<meta[^>]+name=["\']generator["\'][^>]+content=["\']([^"\']+)', text)
    if m:
        generator = m.group(1)

    # Regulaere Ausdruecke statt Teilstring-Vergleichen auf domain-artige Zeichenketten:
    # Das ist Fingerprinting von HTML, keine Sicherheitsentscheidung ueber eine URL.
    if _STERNBERG.search(generator) or _STERNBERG.search(text):
        return "sternberg_rim"
    if (
        _hostname_matches(host, "gremien.info")
        or _GREMIEN_INFO.search(text[:5000])
        or "rubin" in generator
        or "more! rubin" in text
    ):
        return "rubin"
    if "regisafe" in text and ("liferay" in text or "portlet" in text or "liferay" in kopf.get("set-cookie", "")):
        return "regisafe"
    if "komuna" in text and ('id="root"' in text or "komuna" in host):
        return "komuna"
    if "allris" in text or "allris" in host:
        # ALLRIS 4 liefert Wicket-Seiten unter /public/, ALLRIS 3 klassische *.asp mit dreistelligen Nummern
        if "/public/" in text or "wicket" in text or "allris-net" in text:
            return "allris4"
        if re.search(r"\b(si|to|vo|au)\d{3}\.asp", text):
            return "allris3"
        return "allris4" if "/public/" in url else "allris3"
    # SessionNet: vierstellige Seitenkennungen (si0040, si0057, to0040, vo0050) und Bürgerinfo-Layout
    if "sessionnet" in text or "session net" in text or re.search(r"\b(si|to|vo|au)\d{4}\.(asp|php)", text):
        return "sessionnet"
    if "/bi/" in url and re.search(r"\b(si|to|vo)\d{4}\.(asp|php)", text):
        return "sessionnet"
    return "unbekannt"


#: Seiten einer ALLRIS-3-Oberfläche: dreistellige Kürzel mit *.asp (si010_e, to010, vo020, au020 …)
_ALLRIS3_PAGE_RE = re.compile(
    r"""href\s*=\s*["']([^"'#?]*\b(?:si|to|vo|au|pa|fr|kp)\d{3}(?:_[a-z])?\.asp)\b""", re.IGNORECASE
)


def allris3_base_url(url: str, html: str = "") -> str:
    """
    Basis-URL einer ALLRIS-3-Oberfläche (Verzeichnis der ``*.asp``-Seiten, ohne Schrägstrich am Ende).

    Zuerst aus dem ersten Verweis der Startseite auf eine ALLRIS-Seite (``si010_e.asp``, ``vo020.asp`` …), sonst aus
    der Adresse: bis einschließlich ``/bi``, das Verzeichnis einer ``*.asp``-Adresse oder ``/bi`` unter dem Wurzelpfad
    (Standardpfad von ALLRIS 3).
    """
    match = _ALLRIS3_PAGE_RE.search(html or "")
    try:
        if match is not None:
            page = urljoin(url, str(match.group(1)))
            return page.rsplit("/", 1)[0]
        parsed = urlparse(url)
    except ValueError:  # keine gültige Adresse: Das Verzeichnis lässt sich nicht bestimmen
        return ""
    path = parsed.path or "/"
    lowered = path.lower()
    if "/bi/" in lowered or lowered.endswith("/bi"):
        end = lowered.index("/bi") + 3
        path = path[:end]
    elif lowered.endswith(".asp"):
        path = path.rsplit("/", 1)[0]
    else:
        path = path.rstrip("/") + "/bi"
    return urlunparse((parsed.scheme or "https", parsed.netloc, path, "", "", "")).rstrip("/")


def robots_verdict(robots_txt: str | None, user_agent: str, paths: list[str]) -> tuple[str, str]:
    """
    (Verdict, Detail) nach RFC 9309 für unseren User-Agent.

    Verdict: ``erlaubt``, ``gesperrt`` (mindestens einer der Pfade), ``nicht_vorhanden``.
    Geprüft wird das Produkt-Token (Text vor ``/`` oder Leerzeichen) mit Platzhaltern und längster
    Übereinstimmung, wie es der Ingestor beim Abruf auch tut (``mandari_oparl.robots``).
    """
    if robots_txt is None:
        return "nicht_vorhanden", "keine gültige robots.txt (RFC 9309: unavailable = erlaubt)"
    robots = RobotsTxt.parse(robots_txt)
    tokens = (product_token(user_agent), PRODUCT_TOKEN)
    gesperrt = [p for p in paths if not robots.decide(p, tokens).allowed]
    if gesperrt:
        alles = re.search(r"^\s*disallow\s*:\s*/\s*$", robots_txt, re.IGNORECASE | re.MULTILINE) is not None
        detail = (
            "Disallow: / (alles gesperrt)"
            if alles and len(gesperrt) == len(paths)
            else f"gesperrt: {', '.join(gesperrt)}"
        )
        return "gesperrt", detail
    return "erlaubt", f"{len(paths)} Pfad(e) erlaubt"


def oparl_candidates(url: str, vendor: str) -> list[str]:
    """Kandidaten-URLs für den OParl-System-Endpunkt, herstellerspezifische zuerst."""
    parsed = urlparse(url)
    basis = urlunparse((parsed.scheme or "https", parsed.netloc, "", "", "", ""))
    pfade = list(OPARL_PATHS_BY_VENDOR.get(vendor, [])) + OPARL_PATHS_GENERIC
    gesehen: list[str] = []
    for pfad in pfade:
        kandidat = basis + pfad
        if kandidat not in gesehen:
            gesehen.append(kandidat)
    return gesehen


def suggest_sync_config(result: ProbeResult) -> dict[str, Any] | None:
    """Vorschlag für ``sync_config`` der Quelle; ``None`` mit Begründung in ``notes``."""
    if result.oparl_endpoint:
        cfg: dict[str, Any] = {"type": "oparl", "system_url": result.oparl_endpoint}
        if result.oparl_version:
            cfg["oparl_version"] = result.oparl_version
        return cfg
    if result.gate or result.ua_blocked:
        result.notes.append("kein Vorschlag: Bot-Gate oder Sperre – Kooperationspfad (docs/adr, kein Scraping)")
        return None
    if result.robots == "gesperrt":
        result.notes.append("kein Vorschlag: robots.txt untersagt den Abruf (§ 44b UrhG)")
        return None
    if result.robots == "nicht_erreichbar":
        result.notes.append("kein Vorschlag: robots.txt nicht erreichbar – Prüfung später wiederholen")
        return None
    if result.vendor == "sessionnet":
        return {"scraper": "sessionnet", "base_url": result.url.rstrip("/")}
    if result.vendor == "allris3":
        # Adapter scraper:allris3 (Issue #121); die Basis-URL vor dem Anlegen prüfen (si010_e.asp liefert den Kalender)
        return {"scraper": "allris3", "base_url": result.scraper_base_url or allris3_base_url(result.url)}
    if result.vendor == "allris4":
        result.notes.append("ALLRIS 4 ohne OParl: Bridge bzw. App-API prüfen (Issues #119/#120), kein direkter Scraper")
        return None
    if result.vendor in ("sternberg_rim", "regisafe", "komuna"):
        result.notes.append("kein Scraping für diesen Hersteller (ADR 2026-09-17), OParl-Aktivierung anfragen")
        return None
    result.notes.append("Hersteller unbekannt – von Hand prüfen")
    return None


def classify_batch(
    results: list[ProbeResult], registered_urls: set[str] | None = None
) -> dict[str, list[dict[str, Any]]]:
    """
    Zwei Listen für die Zielplanung: „ohne OParl, robots-frei“ (Scraper-Kandidaten) und
    „OParl vorhanden, nicht registriert“ (Aktivierung/Registrierung anstoßen).
    """
    registriert = {u.rstrip("/") for u in (registered_urls or set())}
    ohne_oparl: list[dict[str, Any]] = []
    oparl_unregistriert: list[dict[str, Any]] = []
    for r in results:
        if r.oparl_endpoint:
            if r.oparl_endpoint.rstrip("/") not in registriert:
                oparl_unregistriert.append({"url": r.url, "oparl_endpoint": r.oparl_endpoint, "vendor": r.vendor})
        elif r.robots in ("erlaubt", "nicht_vorhanden") and not r.gate and not r.ua_blocked:
            ohne_oparl.append({"url": r.url, "vendor": r.vendor, "robots": r.robots})
    return {"ohne_oparl_robots_frei": ohne_oparl, "oparl_vorhanden_nicht_registriert": oparl_unregistriert}


# ---------------------------------------------------------------------------
# Netz
# ---------------------------------------------------------------------------


class _Budget:
    """
    Höchstzahl der Anfragen je Kommune und Abstand je Host (Sekunden, 0 = keine Drossel).

    ``host_intervals``: größter ``request_interval`` registrierter Quellen je Host
    (:func:`mandari_oparl.pacing.host_intervals`); ist er größer als ``interval``, gilt er für diesen Host.
    """

    def __init__(self, limit: int, interval: float = 0.0, host_intervals: Mapping[str, float] | None = None) -> None:
        self.limit = limit
        self.used = 0
        self.interval = interval
        self.host_intervals = dict(host_intervals or {})

    def take(self) -> bool:
        if self.used >= self.limit:
            return False
        self.used += 1
        return True

    def interval_for(self, url: str) -> float:
        """Abstand für eine Anfrage an den Host von ``url``."""
        return interval_for_host(url, self.host_intervals, self.interval)


#: Prüft das Ziel einer Weiterleitung vor dem Folgen (robots.txt seines Hosts); ``False``: nicht folgen
Follow = Callable[[str], Awaitable[bool]]


async def _never(_url: str) -> bool:
    return False


async def _paced_get(
    client: httpx.AsyncClient, url: str, budget: _Budget, headers: dict[str, str], follow: Follow | None = None
) -> httpx.Response:
    """
    GET im Takt je Host (``src/client/host_pacing.py``): vor der Anfrage und vor jeder Weiterleitung einen
    Zeitpunkt reservieren. Deshalb folgen wir Weiterleitungen selbst; jede zählt als eigene Anfrage gegen das
    Budget (die erste hat der Aufrufer genommen). Vor jeder Weiterleitung prüft ``follow`` das Ziel gegen die
    robots.txt seines Hosts (ohne ``follow``: nur für die robots.txt selbst, die immer erlaubt ist). Ist das
    Budget aufgebraucht oder das Ziel gesperrt, ist die Weiterleitung die Antwort.
    """
    request = client.build_request("GET", url, headers=headers, timeout=TIMEOUT_SECONDS)
    while True:
        await host_pacer.wait(str(request.url), budget.interval_for(str(request.url)))
        response = await client.send(request, follow_redirects=False)
        next_request = response.next_request
        if next_request is None or budget.used >= budget.limit:
            return response
        if follow is not None and not await follow(str(next_request.url)):
            return response
        if not budget.take():
            return response
        request = next_request


async def _get(
    client: httpx.AsyncClient,
    url: str,
    budget: _Budget,
    *,
    headers: dict[str, str],
    follow: Follow,
) -> httpx.Response | None:
    if not budget.take():
        return None
    try:
        return await _paced_get(client, url, budget, headers, follow)
    except httpx.HTTPError:
        return None


async def _load_robots(
    client: httpx.AsyncClient, robots_url: str, budget: _Budget, user_agent: str
) -> tuple[RobotsTxt, str | None]:
    """robots.txt abrufen und nach RFC 9309 einordnen; zweiter Wert: der Text, falls ausgewertet."""
    if not budget.take():
        return RobotsTxt.from_response(None), None
    try:
        antwort = await _paced_get(client, robots_url, budget, {"User-Agent": user_agent, "Accept": "text/plain"})
    except httpx.HTTPError:
        return RobotsTxt.from_response(None), None
    if antwort.next_request is not None:
        # Weiterleitung nicht mehr gefolgt (Budget aufgebraucht): keine Aussage, also nichts weiter anfragen
        return RobotsTxt.from_response(None), None
    robots = RobotsTxt.from_response(antwort.status_code, antwort.content)
    text = antwort.text if 200 <= antwort.status_code < 300 else None
    return robots, text


async def probe_url(
    url: str,
    client: httpx.AsyncClient,
    *,
    user_agent: str,
    max_requests: int = MAX_REQUESTS,
    interval: float | None = None,
    host_intervals: Mapping[str, float] | None = None,
) -> ProbeResult:
    """
    Eine Kommune prüfen; stellt höchstens ``max_requests`` Anfragen, jede im Takt je Host.

    ``interval``: Abstand je Host in Sekunden, sonst ``settings.request_interval`` wie im Abgleich.
    ``host_intervals``: größter ``request_interval`` registrierter Quellen je Host; ist er größer, gilt er
    (:func:`mandari_oparl.pacing.host_intervals`, Issue #1027).
    """
    if not url.startswith(("http://", "https://")):
        url = "https://" + url
    parsed = urlparse(url)
    result = ProbeResult(url=url, host=parsed.netloc.lower())
    budget = _Budget(max_requests, settings.request_interval if interval is None else interval, host_intervals)
    kopf = {"User-Agent": user_agent}
    # Wie im Abgleich: das Token unserer Kennung und immer mandari-ingestor (frühere Kennungen nur mit eigener Gruppe)
    tokens = (product_token(user_agent), PRODUCT_TOKEN)

    # 1) robots.txt (RFC 9309). Nicht erreichbar heißt: nichts weiter anfragen, später wiederholen.
    robots_url = urlunparse((parsed.scheme, parsed.netloc, "/robots.txt", "", "", ""))
    robots, robots_txt = await _load_robots(client, robots_url, budget, user_agent)
    # Ausgewertete robots.txt je Hostname (host_key, ohne Schema und Port): Ziele von Weiterleitungen prüfen wir gegen
    # die ihres Hosts
    robots_je_host: dict[str, RobotsTxt] = {host_key(url): robots}

    async def folgen(ziel: str) -> bool:
        """Weiterleitung nur zu Zielen, die die robots.txt ihres Hosts erlaubt (eine neue kostet eine Anfrage)."""
        schluessel = host_key(ziel)
        ziel_robots = robots_je_host.get(schluessel)
        if ziel_robots is None:
            ziel_robots, _ = await _load_robots(client, robots_txt_url(ziel), budget, user_agent)
            robots_je_host[schluessel] = ziel_robots
        entscheidung = ziel_robots.decide(ziel, tokens)
        if not entscheidung.allowed:
            result.notes.append(f"Weiterleitung nach {ziel} nicht gefolgt: {entscheidung.reason}")
        return entscheidung.allowed

    if robots.state == STATE_UNREACHABLE:
        status = robots.status_code
        ursache = f"HTTP {status}" if status else "Netzfehler"
        result.robots = "nicht_erreichbar"
        result.robots_detail = f"robots.txt nicht erreichbar ({ursache})"
        result.notes.append("robots.txt nicht erreichbar – keine weiteren Anfragen")
        result.requests = budget.used
        result.sync_config = suggest_sync_config(result)
        return result

    def erlaubt(adresse: str) -> bool:
        return robots.decide(adresse, tokens).allowed

    # 2) Startseite – nur, wenn die robots.txt sie erlaubt
    landing: httpx.Response | None = None
    if erlaubt(url):
        landing = await _get(client, url, budget, headers=kopf, follow=folgen)
    else:
        result.notes.append("Startseite per robots.txt gesperrt – nicht abgerufen")
    html = landing.text if landing is not None else ""
    header = dict(landing.headers) if landing is not None else {}
    result.landing_status = landing.status_code if landing is not None else None
    result.vendor = fingerprint(html, url, header)
    result.vendor_label = VENDOR_LABELS[result.vendor]
    result.gate = detect_gate(result.landing_status, html, header)

    # 3) 403 auf unseren User-Agent? Eine Vergleichsanfrage, nur zur Diagnose, mit derselben Kennung wie im
    #    Abgleich (python-httpx/<Version>) und nur, wenn die Vergleichsanfrage eingeschaltet ist. Sie geht an die
    #    Adresse, die 403 geliefert hat, und folgt keiner Weiterleitung: genau eine Anfrage mit dieser Kennung.
    #    Nur eine erfolgreiche Antwort (2xx) belegt die Sperre; eine Weiterleitung lässt offen, was am Ziel käme
    if landing is not None and result.landing_status == 403 and settings.oparl_ua_probe_enabled:
        vergleich = await _get(
            client, str(landing.url), budget, headers={"User-Agent": NEUTRAL_USER_AGENT}, follow=_never
        )
        if vergleich is not None and vergleich.is_success:
            result.ua_blocked = True
            result.notes.append(f"403 nur für unseren User-Agent (neutraler Client: {vergleich.status_code})")
            if result.vendor == "unbekannt":
                result.vendor = fingerprint(vergleich.text, url, dict(vergleich.headers))
                result.vendor_label = VENDOR_LABELS[result.vendor]
        elif vergleich is not None and 300 <= vergleich.status_code < 400:
            result.notes.append(f"Vergleichsanfrage: {neutral_redirect_note(vergleich)}")

    # 4) OParl-Autodiscovery mit dem Restbudget; gesperrte Kandidaten fragen wir nicht an
    kandidaten = oparl_candidates(url, result.vendor)
    pfade = [parsed.path or "/"] + [urlparse(k).path for k in kandidaten[:3]]
    if result.vendor == "allris3":
        # Der Adapter liest unter der Basis-URL: Sperrt die robots.txt sie, gibt es keinen Vorschlag. Relative
        # Verweise gelten zur Adresse der Startseite nach Weiterleitungen (etwa / -> /bi/allris.net.asp)
        landing_url = str(landing.url) if landing is not None else url
        result.scraper_base_url = allris3_base_url(landing_url, html)
        pfade.append((urlparse(result.scraper_base_url).path or "") + "/")
    result.robots, result.robots_detail = robots_verdict(robots_txt, user_agent, pfade)
    gesperrte = [k for k in kandidaten if not erlaubt(k)]
    if gesperrte:
        result.notes.append(f"{len(gesperrte)} OParl-Kandidat(en) per robots.txt gesperrt – nicht abgerufen")
    for kandidat in kandidaten:
        if budget.used >= budget.limit:
            break
        if kandidat in gesperrte:
            continue
        antwort = await _get(client, kandidat, budget, headers={**kopf, "Accept": "application/json"}, follow=folgen)
        result.oparl_checked.append(kandidat)
        if antwort is None or antwort.status_code != 200:
            continue
        try:
            daten = antwort.json()
        except (json.JSONDecodeError, ValueError):
            continue
        if not isinstance(daten, dict) or is_oparl_error(daten):
            continue
        typ = str(daten.get("type", ""))
        if "System" in typ or "body" in daten or detect_oparl_version(daten):
            result.oparl_endpoint = str(antwort.url)
            result.oparl_version = detect_oparl_version(daten)
            break

    result.requests = budget.used
    result.sync_config = suggest_sync_config(result)
    return result


def to_csv_rows(results: list[ProbeResult]) -> list[dict[str, str]]:
    """Flache Zeilen für die CSV-Ausgabe."""
    rows = []
    for r in results:
        rows.append(
            {
                "url": r.url,
                "hersteller": r.vendor,
                "status": str(r.landing_status or ""),
                "robots": r.robots,
                "gate": r.gate or "",
                "ua_gesperrt": "ja" if r.ua_blocked else "nein",
                "oparl": r.oparl_endpoint or "",
                "oparl_version": r.oparl_version or "",
                "anfragen": str(r.requests),
                "vorschlag": json.dumps(r.sync_config, ensure_ascii=False) if r.sync_config else "",
                "hinweise": "; ".join(r.notes),
            }
        )
    return rows
