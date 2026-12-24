# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Prüfungen der Dokumentablage, der Texterkennung und der Geodienste für ``manage.py doctor`` (Issue #964).

- **Objektspeicher:** Eingeschaltet, aber unvollständig eingestellt, ist er stillschweigend aus
  (``object_storage.enabled``); genau das meldet die Prüfung als Fehler. Vollständig eingestellt fragt sie nur
  ``HeadBucket``: Sie liest, schreibt und löscht kein Objekt. Eine ``http://``-Adresse außerhalb des eigenen Netzes
  ist eine Warnung.
- **Texterkennung:** Tesseract und pdftoppm vorhanden, Sprachpaket ``deu`` installiert (lokal, ohne Netz).
- **Externe Texterkennung:** Mistral-kompatibler Dienst; nur mit Schlüssel, Basis-URL und erlaubtem Host aktiv. Die
  Prüfung fragt nur die Modellliste ab (kostenlos), der Schlüssel erscheint nie.
- **Geodienste:** Photon (Verortung), Nominatim und Kartenkacheln von OpenStreetMap, nur mit eingeschaltetem
  Bürgerportal. Abgefragt wird mit unserer Kennung und im Takt je Host (``services.dienste``); ein Ausfall ist eine
  Warnung, kein Fehler: Die Dienste gehören Dritten, mandari arbeitet ohne sie eingeschränkt weiter.
"""

from __future__ import annotations

import ipaddress
import re
import shutil
import subprocess
from typing import Final
from urllib.parse import urlsplit

import httpx
from django.conf import settings

from apps.common.doctor import Befund, Kontext, Status, fehler, ok, pruefung, uebersprungen, warnung
from insight_core.services import dienste, object_storage

ZUGANG: Final = ("OBJ_ENDPOINT", "OBJ_BUCKET", "OBJ_KEY", "OBJ_SECRET")
#: Fehlercode des Objektspeichers, wie er in eine Meldung darf (bei HEAD der HTTP-Status)
_CODE: Final = re.compile(r"[A-Za-z0-9]{1,40}")
_NICHT_GEFUNDEN: Final = ("404", "NoSuchBucket", "NotFound")
_ABGELEHNT: Final = ("401", "403", "AccessDenied", "InvalidAccessKeyId", "SignatureDoesNotMatch")
_WO: Final = "OBJ_* in der .env prüfen (docs/FILE_CACHE.md, „Objektspeicher“), danach docker compose up -d."


def _fehlercode(exc: BaseException) -> str:
    """Code aus der Antwort des Objektspeichers; leer, wenn es keine Antwort gab oder der Code kein Code ist."""
    antwort = getattr(exc, "response", None)
    if not isinstance(antwort, dict):
        return ""
    code = str(dict(antwort.get("Error") or {}).get("Code", ""))
    return code if _CODE.fullmatch(code) else ""


def _unverschluesselt_nach_aussen(adresse: str) -> bool:
    """``http://`` zu einer öffentlichen Adresse; im eigenen Netz (MinIO im selben Cluster) ist das zulässig."""
    teile = urlsplit(adresse)
    host = teile.hostname or ""
    if teile.scheme.lower() != "http":
        return False
    try:
        return ipaddress.ip_address(host).is_global
    except ValueError:
        return "." in host and not host.endswith((".local", ".internal", ".lan", ".svc"))


@pruefung("objektspeicher", "Objektspeicher (S3)", rang=50)
def pruefe_objektspeicher(kontext: Kontext) -> Befund:
    if not getattr(settings, "OBJ_ENABLED", False):
        return uebersprungen("nicht eingeschaltet (OBJ_ENABLED)")
    fehlt = [name for name in ZUGANG if not getattr(settings, name, "")]
    if fehlt:
        return fehler(
            f"eingeschaltet, aber {', '.join(fehlt)} fehlt: Der Objektspeicher bleibt aus",
            f"Alle vier Angaben setzen ({', '.join(ZUGANG)}). {_WO}",
        )
    try:
        object_storage.probe(kontext.zeitgrenze)
    except Exception as exc:  # noqa: BLE001 - jede Störung ist ein Befund; ihr Text bleibt draußen
        code = _fehlercode(exc)
        if code in _NICHT_GEFUNDEN:
            return fehler(f"Bucket nicht gefunden (Code {code})", f"OBJ_BUCKET und OBJ_ENDPOINT stimmen? {_WO}")
        if code in _ABGELEHNT:
            return fehler(f"Zugang abgelehnt (Code {code})", f"OBJ_KEY, OBJ_SECRET und die Rechte am Bucket? {_WO}")
        art = f"Code {code}" if code else type(exc).__name__
        return fehler(f"nicht erreichbar ({art})", f"OBJ_ENDPOINT, OBJ_REGION und Firewall? {_WO}")
    if _unverschluesselt_nach_aussen(settings.OBJ_ENDPOINT):
        return warnung("Bucket erreichbar, aber unverschlüsselt (http://)", f"OBJ_ENDPOINT mit https:// angeben. {_WO}")
    return ok("Bucket erreichbar (nur gelesen)")


# ---------------------------------------------------------------------------------------------- Abruf


def _abruf(url: str, kopf: dict[str, str], zeitgrenze: float) -> httpx.Response:
    """Ein GET ohne Weiterleitungen (der Host steht fest); Nahtstelle für Tests ohne Netz."""
    zeit = httpx.Timeout(zeitgrenze, connect=min(5.0, zeitgrenze))
    with httpx.Client(timeout=zeit, follow_redirects=False) as client:
        return client.get(url, headers=kopf)


# ---------------------------------------------------------------------------------------------- Texterkennung

#: Sprachpaket, das die Texterkennung verlangt (``mandari_dokumente.ocr.OcrLimits.lang``)
SPRACHE: Final = "deu"


@pruefung("texterkennung", "Texterkennung (Tesseract)", rang=72)
def pruefe_texterkennung(kontext: Kontext) -> Befund:
    """Programme und Sprachpaket für die Erkennung aus dem Bild; im eigenen Betrieb, ohne Netz."""
    worker = str(getattr(settings, "TEXT_EXTRACTION_RUNNER", "ingestor")) == "worker"
    fehlt = [programm for programm in ("tesseract", "pdftoppm") if shutil.which(programm) is None]
    if fehlt:
        meldung = f"{' und '.join(fehlt)} fehlt in diesem Container: Gescannte Dokumente bleiben ohne Text"
        hinweis = "Das Image ghcr.io/mandarioss/mandari bringt beides mit; eigenes Image prüfen."
        # Mit TEXT_EXTRACTION_RUNNER=worker erkennt der Worker aus demselben Image den Text aller RIS-Dateien
        return fehler(meldung, hinweis) if worker else warnung(meldung, hinweis)
    try:
        ausgabe = subprocess.run(  # noqa: S603 - fester Befehl ohne Eingaben von außen
            ["tesseract", "--list-langs"],  # noqa: S607
            capture_output=True,
            text=True,
            timeout=max(1.0, kontext.zeitgrenze - 1),
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        return warnung(f"tesseract antwortet nicht ({type(exc).__name__})", "Installation von Tesseract prüfen.")
    # Kopfzeile „List of available languages …“ gezielt auslassen (manche Versionen schreiben sie nach stderr)
    sprachen = {
        zeile.strip()
        for zeile in (ausgabe.stdout or "").splitlines()
        if zeile.strip() and not zeile.startswith("List of available")
    }
    if SPRACHE not in sprachen:
        return fehler(
            f"Sprachpaket {SPRACHE} fehlt: Die Erkennung bricht ab",
            "Paket tesseract-ocr-deu installieren (im Image ghcr.io/mandarioss/mandari enthalten).",
        )
    wer = "Worker (TEXT_EXTRACTION_RUNNER=worker)" if worker else "Ingestor (TEXT_EXTRACTION_RUNNER=ingestor)"
    return ok(f"tesseract und pdftoppm vorhanden, Sprachpaket {SPRACHE}; RIS-Dateien erkennt der {wer}")


def _ocr_basis(url: str) -> str:
    """Basis-URL (``…/v1``) aus ``MISTRAL_BASE_URL``, die auch schon die volle Adresse der Schnittstelle sein darf."""
    from mandari_dokumente.mistral import MistralConfig

    # Die Adresse der Chat-Schnittstelle bildet nur die zentrale Konfiguration (test_keine_nicht_eu_endpunkte)
    return MistralConfig(url=url).endpoint.rsplit("/", 2)[0]


@pruefung("texterkennung-extern", "Externe Texterkennung (Mistral)", rang=73)
def pruefe_texterkennung_extern(kontext: Kontext) -> Befund:
    from mandari_dokumente.ki_hosts import ist_erlaubter_host

    from apps.common.ki_anbieter import erlaubte_hosts

    schluessel = str(getattr(settings, "MISTRAL_API_KEY", "") or "")
    url = str(getattr(settings, "MISTRAL_BASE_URL", "") or "")
    if not schluessel:
        return uebersprungen("nicht eingeschaltet (MISTRAL_API_KEY leer): Texterkennung nur im eigenen Betrieb")
    if not url:
        return warnung(
            "Schlüssel gesetzt, aber MISTRAL_BASE_URL fehlt: Die externe Texterkennung bleibt aus",
            "MISTRAL_BASE_URL setzen (OpenAI-kompatible Basis-URL, etwa https://…/v1), Host in KI_ERLAUBTE_HOSTS.",
        )
    if not ist_erlaubter_host(url, erlaubte_hosts()):
        return warnung(
            "Schlüssel gesetzt, aber der Host von MISTRAL_BASE_URL steht nicht in KI_ERLAUBTE_HOSTS: Sie bleibt aus",
            "Host in KI_ERLAUBTE_HOSTS aufnehmen (nur https, Port 443), dann Dienste neu starten.",
        )
    try:
        antwort = _abruf(_ocr_basis(url) + "/models", {"Authorization": f"Bearer {schluessel}"}, kontext.zeitgrenze)
    except httpx.TimeoutException:
        return fehler("keine Antwort innerhalb der Zeitgrenze", "Netz und Firewall prüfen.")
    except httpx.HTTPError as exc:
        return fehler(f"keine Verbindung ({type(exc).__name__})", "DNS, Netz und Firewall prüfen.")
    if antwort.status_code in (401, 403):
        return fehler(f"Schlüssel abgelehnt (HTTP {antwort.status_code})", "MISTRAL_API_KEY prüfen.")
    if antwort.status_code != 200:
        return warnung(
            f"Modellliste nicht abrufbar (HTTP {antwort.status_code})",
            "Basis-URL prüfen; die Erkennung fällt bei Fehlern auf Tesseract zurück.",
        )
    return ok("Schlüssel angenommen; Dateien ohne Textebene gehen an den externen Dienst")


# ---------------------------------------------------------------------------------------------- Geodienste

#: Statusseite von Nominatim: kleinste Anfrage, die die Nutzungsregeln vorsehen
_NOMINATIM_STATUS: Final = "https://nominatim.openstreetmap.org/status?format=json"


def _geoprobe(name: str, dienst: str, url: str, budget: float) -> tuple[bool | None, str]:
    """
    Eine Anfrage mit unserer Kennung im Takt je Host, Warten und Abruf zusammen höchstens ``budget`` Sekunden.
    ``(erreichbar, Zeile)``, ``None`` = nicht geprüft. Die Zeile nennt nur Name und Art.
    """
    warten = min(1.0, budget / 4)
    if not dienste.warten(url, dienst, max_wait=warten):
        return None, f"{name}: nicht geprüft, der Takt je Host ließ gerade keine Anfrage zu"
    try:
        antwort = _abruf(url, dienste.headers(), budget - warten)
    except httpx.HTTPError as exc:
        return False, f"{name}: nicht erreichbar ({type(exc).__name__})"
    if antwort.status_code != 200:
        return False, f"{name}: HTTP {antwort.status_code}"
    return True, f"{name}: erreichbar"


@pruefung("geodienste", "Geodienste (Photon, Nominatim, Karten)", rang=74)
def pruefe_geodienste(kontext: Kontext) -> Befund:
    from apps.common import module

    if not module.aktiv(module.PORTAL):
        return uebersprungen("Bürgerportal abgeschaltet (MODUL_PORTAL): keine Karten und keine Verortung")
    proben: list[tuple[str, str, str]] = [
        ("Kartenkacheln (OpenStreetMap)", dienste.KACHELN, dienste.OSM_KACHEL_URL.format(z=0, x=0, y=0)),
        ("Nominatim", dienste.NOMINATIM, _NOMINATIM_STATUS),
    ]
    photon = str(getattr(settings, "PHOTON_API_URL", "") or "").strip()
    if getattr(settings, "GEOREF_ENABLED", False) and photon:
        trenner = "&" if "?" in photon else "?"
        proben.insert(0, ("Photon (Verortung)", dienste.PHOTON, f"{photon}{trenner}q=Rathaus&limit=1"))
    # Nacheinander, jede mit ihrem Anteil an der Zeitgrenze: Ohne Netz nach außen (stille Firewall) bleibt der Lauf so
    # unter der Grenze und meldet eine Warnung statt „keine Antwort“
    budget = kontext.zeitgrenze / (len(proben) + 1)
    ergebnisse = [_geoprobe(name, dienst, url, budget) for name, dienst, url in proben]
    zeilen = [zeile for _, zeile in ergebnisse]
    gestoert = sum(1 for erreichbar, _ in ergebnisse if erreichbar is False)
    geprueft = sum(1 for erreichbar, _ in ergebnisse if erreichbar is not None)
    if not geprueft:
        return Befund(
            Status.UEBERSPRUNGEN, "nicht geprüft: Der Takt je Host ließ gerade keine Anfrage zu", "", tuple(zeilen)
        )
    if gestoert:
        return warnung(
            f"{gestoert} von {len(proben)} Diensten nicht erreichbar: Karten oder Verortung eingeschränkt",
            "Ausgehende Verbindungen (HTTPS) erlaubt? Eigene Photon-Instanz: PHOTON_API_URL (docs/INSIGHT.md).",
            zeilen,
        )
    nicht_geprueft = len(proben) - geprueft
    zusatz = f", {nicht_geprueft} nicht geprüft (Takt je Host)" if nicht_geprueft else ""
    return Befund(Status.OK, f"{geprueft} von {len(proben)} Diensten erreichbar{zusatz}", "", tuple(zeilen))
