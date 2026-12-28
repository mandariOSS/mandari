# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Eine Konfiguration für jeden KI-Aufruf (Issue #950).

Schreibhilfe und Co-Editor in Work, Zusammenfassung, Bürger-Chat und KI-Verortung im Bürgerportal holen ihren
Endpunkt nur hier: ``endpunkt_fuer_work()`` bzw. ``endpunkt_fuer_insight()``. Anbieter, Basis-URL, Modell und
Schlüssel stehen im Admin (KI-Einstellungen, für Work auch je Organisation); die Positivliste erlaubter Hosts
kommt aus der Umgebung (``KI_ERLAUBTE_HOSTS``, ``mandari_dokumente.ki_hosts``) und ist ohne Eintrag leer. Es
gibt keinen fest eingebauten Anbieter und keinen stillen Rückfall: Fehlt etwas oder steht der Host nicht in der
Liste, ist die KI aus (``None``). Jede Adresse wird bei jedem Aufruf neu geprüft, auch wenn sie direkt in der
Datenbank steht. Eine Vorlage gibt keinen Host frei; sie füllt nur Anzeigename, Verarbeitungsort und Basis-URL.

Ein Anbieterwechsel ist damit reine Konfiguration: Host in ``KI_ERLAUBTE_HOSTS`` aufnehmen, dann Vorlage oder
eigener Endpunkt, Modell und Schlüssel im Admin oder mit ``manage.py ki_anbieter einrichten`` (Issue #1046).
``pruefe_ki_einstellungen()`` stellt je Modell einen Testaufruf mit höchstens einem Token Antwort an den
eingerichteten Endpunkt (Befehl ``ki_anbieter pruefen``, Admin „Speichern und Verbindung prüfen“).

Nur die Zusammenfassungen im Bürgerportal können einen eigenen Anbieter haben: die Claude API von Anthropic
(``claude_fuer_zusammenfassung()``, Einzelaufruf und Message Batches, ``insight_ai.providers.claude``). Auch sie
wirkt nur mit „KI im Bürgerportal aktiviert“, eigenem Schlüssel und dem Host ``ANTHROPIC_HOST`` in der
Positivliste; KI-Assistent und KI-Verortung bleiben beim OpenAI-kompatiblen Endpunkt. Die Verarbeitung findet
auch außerhalb der EU statt (USA); verarbeitet werden nur öffentliche Dokumente der Ratsinformationssysteme.
"""

from __future__ import annotations

import hashlib
import json
import logging
import ssl
from dataclasses import dataclass, field, replace
from decimal import Decimal
from enum import StrEnum
from typing import TYPE_CHECKING, Any
from urllib.parse import urlsplit

import httpx
from django.conf import settings
from django.core.exceptions import ValidationError
from mandari_dokumente.ki_hosts import gepruefter_host, ist_erlaubter_host, normalisiere_host

from .db_connections import release_idle_thread_connections

if TYPE_CHECKING:
    from apps.common.models import AISettings
    from apps.tenants.models import Organization

logger = logging.getLogger(__name__)

#: Schlüssel der Vorlage für einen frei eingetragenen OpenAI-kompatiblen Endpunkt
EIGENER = "eigener"

#: Anbieter der Zusammenfassungen: Claude API von Anthropic (nur Zusammenfassungen öffentlicher Dokumente)
ANTHROPIC = "anthropic"
#: Host der Claude API. Einzige Stelle mit dieser Adresse (Wächter ``test_keine_nicht_eu_endpunkte``); wirksam nur,
#: wenn er in ``KI_ERLAUBTE_HOSTS`` steht. Das SDK bekommt die Adresse ausdrücklich, ``ANTHROPIC_BASE_URL`` gilt nicht
ANTHROPIC_HOST = "api.anthropic.com"
#: Anzeige in Hinweisen unter der Zusammenfassung
ANTHROPIC_ANZEIGENAME = "Claude von Anthropic"
#: Anthropic verarbeitet standardmäßig weltweit (``inference_geo`` „global“, sonst nur „us“); eine Region nur in der
#: EU gibt es nicht
ANTHROPIC_VERARBEITUNGSORT = "weltweit, auch in den USA (außerhalb der EU)"
#: Auswahl „Anbieter der Zusammenfassungen“ (leer: wie das Bürgerportal)
ZUSAMMENFASSUNG_AUSWAHL: list[tuple[str, str]] = [
    ("", "Wie KI-Assistent und KI-Verortung (Anbieter oben)"),
    (ANTHROPIC, "Claude API (Anthropic) – nur öffentliche Dokumente, Verarbeitung auch in den USA"),
]
#: Standardmodell und Monatsbudget (USD) der Zusammenfassungen mit der Claude API
STANDARD_MODELL_ZUSAMMENFASSUNG = "claude-haiku-5-5"
STANDARD_MONATSBUDGET_USD = 100

#: Hinweis bei einer Adresse, deren Host nicht in der Positivliste steht
NICHT_FREIGEGEBEN = "nicht freigegebener Endpunkt (KI_ERLAUBTE_HOSTS)"

#: Hinweis bei einer Vorlage mit Basis-URL eines anderen Hosts: Anzeigename und Verarbeitungsort der Vorlage
#: gälten dann für einen anderen Anbieter (Einwilligung, Hinweise)
FREMDER_HOST = "Für einen anderen Host „Eigener Endpunkt“ wählen."

#: Hinweis im Protokoll, wenn der Anbieter die verlangte Antwortlänge ablehnt (``max_tokens`` über dem Limit)
LAENGENLIMIT_AUSGABE = (
    "Antwortlänge über dem Limit des Modells: „Max. Output-Tokens“ in den KI-Einstellungen auf höchstens die "
    "dokumentierte maximale Antwortlänge des Modells beim Anbieter setzen"
)

#: Hinweis im Protokoll, wenn die Eingabe nicht ins Kontextfenster des Modells passt
LAENGENLIMIT_KONTEXT = (
    "Eingabe zu lang für das Kontextfenster des Modells: Text bzw. Gesprächsverlauf kürzen oder ein Modell mit "
    "größerem Kontextfenster wählen (Eingabe und Antwortlänge zählen zusammen)"
)


class Stufe(StrEnum):
    """
    Modellstufe einer Aufgabe in Work nach ihrem Aufwand (Issue #1641): eigenes Modell und eigener Preis je Stufe in
    den KI-Einstellungen (``AISettings.modell_<stufe>``, ``preis_<stufe>_eingabe``/``_ausgabe``).
    """

    HOCH = "hoch"
    MITTEL = "mittel"
    NIEDRIG = "niedrig"


@dataclass(frozen=True)
class Preis:
    """Einkaufspreis eines Modells in EUR je Million Token (netto), getrennt nach Eingabe und Ausgabe."""

    eingabe: Decimal
    ausgabe: Decimal


@dataclass(frozen=True)
class StufenModell:
    """Vorschlag einer Vorlage für eine Modellstufe in Work: Modell beim Anbieter und sein Listenpreis (netto)."""

    stufe: Stufe
    modell: str
    preis: Preis


@dataclass(frozen=True)
class AnbieterVorlage:
    """
    Bekannter OpenAI-kompatibler Anbieter: Anzeige, Vertragspartner, Verarbeitungsort, Standard-Basis-URL.

    Der Verarbeitungsort erscheint in Einwilligung und Hinweisen; er nennt nur, was eine Quelle des Anbieters
    belegt (Fundstelle als Kommentar an der Vorlage). ``auch_max_completion_tokens``: Der Anbieter beachtet
    ``max_tokens`` nicht, die Antwortlänge geht zusätzlich als ``max_completion_tokens`` mit. ``denkaufwand``: Wert
    für ``reasoning_effort`` in jeder Anfrage; leer schickt das Feld nicht. ``denkaufwand_je_modell``: Paare aus
    Anfang des Modellnamens (klein geschrieben) und eigenem Wert, die für passende Modelle vor ``denkaufwand``
    gelten. ``stufen``: Modelle und Listenpreise für die Modellstufen in Work, die ``ki_anbieter einrichten
    --stufen-der-vorlage`` übernimmt. ``strukturiert``: Die Chat-Schnittstelle antwortet auf Wunsch als JSON nach
    Schema (``response_format`` mit ``json_schema``), geprüft mit den Modellen der Vorlage.
    """

    anzeigename: str
    vertragspartner: str
    verarbeitungsort: str
    basis_url: str
    auch_max_completion_tokens: bool = False
    denkaufwand: str = ""
    denkaufwand_je_modell: tuple[tuple[str, str], ...] = ()
    stufen: tuple[StufenModell, ...] = ()
    strukturiert: bool = False


#: Vorlagen für die Auswahl im Admin. Nutzbar ist eine Vorlage nur, wenn ihr Host ausdrücklich in der
#: Positivliste ``KI_ERLAUBTE_HOSTS`` steht; eine Vorlage allein gibt keinen Host frei.
ANBIETER_VORLAGEN: dict[str, AnbieterVorlage] = {
    # Hetzner Online GmbH, Gunzenhausen. „Sämtliche im Rahmen des Inference-Dienstes verarbeiteten Daten werden
    # ausschließlich innerhalb der Europäischen Union (EU) verarbeitet“, Anfragen und Antworten werden nicht
    # gespeichert (hetzner.com/de/legal/privacy-policy, Abschnitt 4.5.2), „Die Modelle laufen ausnahmslos in unseren
    # eigenen Rechenzentren“ (hetzner.com/de/ai/inference-api), Stand 12/2026. Ohne ``reasoning_effort`` denken die
    # GLM-Modelle auf der höchsten Stufe („max“) und können die ganze Antwortlänge verbrauchen; sie kennen „low“,
    # „high“ und „max“, ein unbekannter Wert wie „none“ wird stillschweigend „max“. Kolibri 1 kennt „none“ bis „max“
    # (docs.hetzner.com/de/ai/inference-api/models/models-and-licences), denkt aber schon auf „low“ 200 bis 500 Token
    # lang und antwortet bei den kurzen Längen der Stufe „niedrig“ leer; mit „none“ antwortet es sofort (geprüft
    # 03.12.2026, Issue #1757). Ein unbekannter Modellname ergibt dort HTTP 401, nicht 404. Preise: Listenpreise je
    # Million Token ohne Umsatzsteuer, Stand 12/2026 (die Produktseite nennt sie mit 19 % Umsatzsteuer).
    "hetzner": AnbieterVorlage(
        anzeigename="Hetzner Inference API",
        vertragspartner="Hetzner Online GmbH",
        verarbeitungsort="Eigene Rechenzentren von Hetzner, Verarbeitung nur in der EU – laut Anbieter",
        basis_url="https://inference.hetzner.com/v1",
        denkaufwand="low",
        denkaufwand_je_modell=(("aleph-alpha/kolibri", "none"),),
        stufen=(
            StufenModell(Stufe.HOCH, "zai-org/GLM-5.3", Preis(Decimal("0.63"), Decimal("2.52"))),
            StufenModell(Stufe.MITTEL, "zai-org/GLM-5.3-Flash", Preis(Decimal("0.10"), Decimal("0.40"))),
            StufenModell(Stufe.NIEDRIG, "Aleph-Alpha/Kolibri-1", Preis(Decimal("0.07"), Decimal("0.28"))),
        ),
        # GLM-5.3 und GLM-5.3-Flash mit ``strict`` geprüft (28.12.2026, Issue #2028)
        strukturiert=True,
    ),
    # Nicht als Standard vorgesehen; wirkt nur nach ausdrücklicher Freigabe des Hosts
    "stackit": AnbieterVorlage(
        anzeigename="STACKIT AI Model Serving",
        vertragspartner="STACKIT GmbH & Co. KG",
        # „All models are operated in data centers in Germany and Austria“ (stackit.com, Wissen: LLM)
        verarbeitungsort="Rechenzentren in Deutschland und Österreich (EU)",
        basis_url="https://api.openai-compat.model-serving.eu01.onstackit.cloud/v1",
    ),
    "ionos": AnbieterVorlage(
        anzeigename="IONOS AI Model Hub",
        vertragspartner="IONOS SE",
        # https://docs.ionos.com/cloud/ai/ai-model-hub/data-handling
        verarbeitungsort="Rechenzentren in Deutschland (EU)",
        basis_url="https://openai.inference.de-txl.ionos.com/v1",
    ),
    "scaleway": AnbieterVorlage(
        anzeigename="Scaleway Generative APIs",
        vertragspartner="Scaleway SAS",
        # https://www.scaleway.com/en/docs/generative-apis/reference-content/data-privacy/
        verarbeitungsort="Speicherung in Paris, Frankreich, Verarbeitung in Europa (EU) – laut Anbieter",
        basis_url="https://api.scaleway.ai/v1",
        # Denkende Modelle (glm-5.3, deepseek-v4.1-flash) verbrauchen ohne Vorgabe die ganze Antwortlänge fürs
        # Denken und antworten leer (geprüft 30.11.2026, Issue #1641). „low“ nehmen alle Modelle an, „none“ lehnt
        # gpt-oss-120b mit HTTP 400 ab.
        denkaufwand="low",
        # Listenpreise je Million Token ohne Umsatzsteuer, Stand 11/2026 (Standardwerte der KI-Einstellungen)
        stufen=(
            StufenModell(Stufe.HOCH, "glm-5.3", Preis(Decimal("1.80"), Decimal("5.50"))),
            StufenModell(Stufe.MITTEL, "deepseek-v4.1-flash-1017", Preis(Decimal("0.60"), Decimal("1.80"))),
            StufenModell(Stufe.NIEDRIG, "gpt-oss-120b", Preis(Decimal("0.15"), Decimal("0.60"))),
        ),
    ),
    # Vorbereitet, nicht freigegeben: Die schriftliche Zusage zum Verarbeitungsort steht aus. Der Ort ist bisher
    # nur eine Angabe des Anbieters (Dokumentation), keine Zusage im Vertrag.
    "ovh": AnbieterVorlage(
        anzeigename="OVHcloud AI Endpoints",
        vertragspartner="OVH GmbH",
        verarbeitungsort="Rechenzentrum Gravelines, Frankreich (EU) – Angabe des Anbieters",
        basis_url="https://oai.endpoints.kepler.ai.cloud.ovh.net/v1",
    ),
    # Vorbereitet, nicht freigegeben: Schriftliche Zusagen stehen aus. Ort nach dem Auftragsverarbeitungsvertrag
    # (Anhang III Ziff. 5, deutschlandgpt.de/auftragsverarbeitung). Die Schnittstelle beachtet
    # ``max_tokens`` nicht; die Antwortlänge geht deshalb zusätzlich als ``max_completion_tokens`` mit.
    "deutschlandgpt": AnbieterVorlage(
        anzeigename="DeutschlandGPT Platform API",
        vertragspartner="DeutschlandGPT GmbH",
        verarbeitungsort="Speicherung in Deutschland, Verarbeitung in der EU/im EWR – laut AVV des Anbieters",
        basis_url="https://api.deutschlandgpt.de/v2",
        auch_max_completion_tokens=True,
    ),
    # Weiter nutzbar nach Entscheidung des Betreibers (Issue #1046), kein Anbieter mit Verarbeitung nur in der EU.
    # Unterauftragsverarbeiter laut docs.nebius.com/legal/sub-processors_tofa (Stand 23.09.2026), Verarbeitung für
    # die Modelle: Nebius Inc. in den USA, Nebius B.V. in Frankreich, Island, Finnland und im Vereinigten Königreich,
    # Nebius Israel Ltd. in Israel, Dienstleister (RunPod, BoostRun, Shadeform, Axe Compute) in Island, den USA und
    # Kanada; Betrieb und Support zusätzlich in weiteren Ländern innerhalb und außerhalb der EU (etwa Serbien). Den
    # Ort je öffentlichem Modell zeigt die Oberfläche des Anbieters.
    # Zeigt sie für das gewählte Modell einen festen Ort, kann ihn das Feld „Verarbeitungsort“ genauer nennen.
    "nebius": AnbieterVorlage(
        anzeigename="Nebius Token Factory",
        vertragspartner="Gesellschaft der Nebius Group laut Vertrag",
        verarbeitungsort=(
            "je nach Modell innerhalb und außerhalb der EU, auch in den USA – laut Unterauftragsverarbeiterliste "
            "des Anbieters"
        ),
        basis_url="https://api.tokenfactory.nebius.com/v1",
    ),
    # Basis-URL, Anzeigename und Verarbeitungsort sind hier Pflicht (Admin-Formular, Auflösung)
    EIGENER: AnbieterVorlage(
        anzeigename="Eigener OpenAI-kompatibler Endpunkt",
        vertragspartner="",
        verarbeitungsort="",
        basis_url="",
    ),
}

#: Auswahl für Modellfelder (Schlüssel, Anzeigename)
ANBIETER_AUSWAHL: list[tuple[str, str]] = [(key, vorlage.anzeigename) for key, vorlage in ANBIETER_VORLAGEN.items()]


def auswahl_ki_einstellungen() -> list[tuple[str, str]]:
    """
    Auswahl des Anbieters in den KI-Einstellungen: „nicht eingerichtet“ und alle Vorlagen.

    Als Aufruf an das Modellfeld übergeben: Die Migration verweist auf die Funktion statt die Liste festzuschreiben,
    eine neue Vorlage braucht so keine Migration.
    """
    return [("", "Nicht eingerichtet (KI aus)"), *ANBIETER_AUSWAHL]


def auswahl_organisation() -> list[tuple[str, str]]:
    """Auswahl des Anbieters einer Organisation: „Plattform-Einstellung“ und alle Vorlagen (wie oben als Aufruf)."""
    return [("", "Plattform-Einstellung"), *ANBIETER_AUSWAHL]


def positivliste() -> tuple[str, ...]:
    """Positivliste aus den Einstellungen (``KI_ERLAUBTE_HOSTS``) wie eingetragen; leer ist nichts erlaubt."""
    eingestellt: Any = getattr(settings, "KI_ERLAUBTE_HOSTS", None) or ()
    if isinstance(eingestellt, str):
        eingestellt = eingestellt.split(",")
    return tuple(dict.fromkeys(normalisiere_host(host) for host in eingestellt if str(host).strip()))


def erlaubte_hosts() -> tuple[str, ...]:
    """
    Freigegebene Hosts für OpenAI-kompatible Endpunkte und OCR: die Positivliste ohne den Host der Claude API.

    Der Claude-Host gilt nur für die Zusammenfassungen im Bürgerportal (``claude_host_freigegeben``). KI-Assistent,
    KI-Verortung, Organisationen und OCR können ihn nicht nutzen, auch wenn er in ``KI_ERLAUBTE_HOSTS`` steht.
    """
    return tuple(host for host in positivliste() if host != ANTHROPIC_HOST)


def vorlage_nutzbar(anbieter: str) -> bool:
    """Steht der Host der Vorlage in der Positivliste? ``eigener`` hat keine Vorlage-URL und gilt als nutzbar."""
    vorlage = ANBIETER_VORLAGEN.get(anbieter)
    if vorlage is None:
        return False
    return anbieter == EIGENER or ist_erlaubter_host(vorlage.basis_url, erlaubte_hosts())


def vorlage_host(anbieter: str) -> str | None:
    """Host der Basis-URL einer Vorlage; ``eigener`` und unbekannte Anbieter haben keinen."""
    vorlage = ANBIETER_VORLAGEN.get(anbieter or "")
    if vorlage is None or not vorlage.basis_url:
        return None
    return gepruefter_host(vorlage.basis_url)


def fremder_host_fuer_vorlage(anbieter: str, url: str) -> bool:
    """
    Gehört die eingetragene Basis-URL zu einem anderen Host als die Vorlage?

    Bei einer Vorlage (außer ``eigener``) darf nur der Pfad abweichen; leer gilt die URL der Vorlage. Sonst
    nennten Einwilligung und Hinweise Anbieter und Verarbeitungsort der Vorlage für einen anderen Anbieter.
    """
    roh = (url or "").strip()
    host = vorlage_host(anbieter)
    if not roh or host is None:
        return False
    return gepruefter_host(roh) != host


def auch_max_completion_tokens(host: str) -> bool:
    """
    Braucht der Host die Antwortlänge zusätzlich als ``max_completion_tokens``?

    Entscheidet der Host, nicht die gewählte Vorlage: Auch ein eigener Endpunkt an diesem Host bekommt die Grenze.
    """
    return any(
        vorlage.auch_max_completion_tokens and vorlage.basis_url and gepruefter_host(vorlage.basis_url) == host
        for vorlage in ANBIETER_VORLAGEN.values()
    )


def denkaufwand(host: str) -> str:
    """``reasoning_effort`` für Anfragen an den Host (wie ``auch_max_completion_tokens``: der Host entscheidet)."""
    for vorlage in ANBIETER_VORLAGEN.values():
        if vorlage.denkaufwand and vorlage.basis_url and gepruefter_host(vorlage.basis_url) == host:
            return vorlage.denkaufwand
    return ""


def denkaufwand_je_modell(host: str) -> tuple[tuple[str, str], ...]:
    """Abweichender ``reasoning_effort`` einzelner Modelle am Host (Anfang des Modellnamens, Wert)."""
    for vorlage in ANBIETER_VORLAGEN.values():
        if vorlage.denkaufwand_je_modell and vorlage.basis_url and gepruefter_host(vorlage.basis_url) == host:
            return vorlage.denkaufwand_je_modell
    return ()


def strukturiert(host: str) -> bool:
    """Antwortet der Host auf Wunsch als JSON nach Schema (``AnbieterVorlage.strukturiert``)?"""
    return any(
        vorlage.strukturiert and vorlage.basis_url and gepruefter_host(vorlage.basis_url) == host
        for vorlage in ANBIETER_VORLAGEN.values()
    )


def wirksamer_host(anbieter: str, url: str) -> str | None:
    """Host, an den die Aufrufe gingen: eingetragene Basis-URL, sonst die der Vorlage; ohne Vorlage ``None``."""
    if (anbieter or "") not in ANBIETER_VORLAGEN:
        return None
    roh = (url or "").strip() or ANBIETER_VORLAGEN[anbieter].basis_url
    return gepruefter_host(roh) if roh else None


#: Merkmale einer Ablehnung der verlangten Antwortlänge in der Fehlerantwort (klein geschrieben)
_AUSGABELIMIT_MERKMALE = (
    "max_tokens",
    "max_completion_tokens",
    "max_new_tokens",
    "maximum generation",
)

#: Merkmale einer Eingabe, die nicht ins Kontextfenster passt (klein geschrieben)
_KONTEXTLIMIT_MERKMALE = (
    "maximum context length",
    "context length",
    "context_length",
    "context window",
    "too many tokens",
)


def laengenlimit_hinweis(status: int, antworttext: str) -> str | None:
    """
    Hinweis fürs Protokoll, wenn der Anbieter die Anfrage wegen ihrer Länge ablehnt, sonst ``None``.

    OpenAI-kompatible Server (etwa vLLM) antworten dann mit HTTP 400 und nennen ``max_tokens`` (verlangte
    Antwortlänge zu groß: ``LAENGENLIMIT_AUSGABE``) oder nur die Kontextlänge (Eingabe zu lang:
    ``LAENGENLIMIT_KONTEXT``). Nennt die Antwort beides, liegt es an der verlangten Antwortlänge. Der Antworttext
    wird nur durchsucht, nie protokolliert (er kann Teile der Anfrage enthalten).
    """
    if status not in (400, 413, 422):
        return None
    text = (antworttext or "").lower()
    if any(merkmal in text for merkmal in _AUSGABELIMIT_MERKMALE):
        return LAENGENLIMIT_AUSGABE
    if any(merkmal in text for merkmal in _KONTEXTLIMIT_MERKMALE):
        return LAENGENLIMIT_KONTEXT
    return None


def _host_fuer_protokoll(url: str) -> str:
    """Hostname einer (auch unzulässigen) Adresse für Warnungen; nie Pfad, Abfrage oder Zugangsdaten."""
    try:
        return urlsplit((url or "").strip()).hostname or "(keiner)"
    except ValueError:
        return "(unlesbar)"


def pruefe_basis_url(url: str) -> str:
    """
    Normalisierte Basis-URL (``https://host/pfad`` ohne Schrägstrich am Ende) oder ``ValidationError``.

    Verlangt wird ``https`` ohne Zugangsdaten und ohne Port außer 443, ein Host aus der Positivliste und weder
    Abfrage noch Fragment.
    """
    roh = (url or "").strip()
    if not roh:
        raise ValidationError("Basis-URL fehlt.", code="leer")
    if not ist_erlaubter_host(roh, erlaubte_hosts()):
        raise ValidationError(f"Basis-URL: {NICHT_FREIGEGEBEN}.", code="nicht_freigegeben")
    teile = urlsplit(roh)
    if teile.query or teile.fragment:
        raise ValidationError("Basis-URL ohne Abfrage und ohne Fragment angeben.", code="abfrage")
    return f"https://{gepruefter_host(roh)}{teile.path.rstrip('/')}"


@dataclass(frozen=True)
class KiHinweis:
    """Was die Oberfläche über den Anbieter zeigen darf (Einwilligung, Hinweise), ohne Zugangsdaten."""

    anbieter: str
    anzeigename: str
    verarbeitungsort: str
    host: str

    @property
    def einwilligungskennung(self) -> str:
        """
        Eine Einwilligung gilt nur für diesen Anbieter an diesem Host mit genau diesem Anzeigenamen und
        Verarbeitungsort; ändert sich eins davon, wird erneut gefragt.

        Prüfsumme statt Klartext: Die Chatseite schickt die Kennung des angezeigten Anbieters beim Einwilligen
        mit, ohne den Host im Quelltext zu nennen.
        """
        merkmale = json.dumps([self.anbieter, self.host, self.anzeigename, self.verarbeitungsort], ensure_ascii=False)
        return hashlib.sha256(merkmale.encode("utf-8")).hexdigest()


@dataclass(frozen=True)
class KiEndpunkt:
    """Aufgelöster, geprüfter Endpunkt eines KI-Aufrufs. ``repr`` und ``str`` nennen den Schlüssel nie."""

    anbieter: str
    anzeigename: str
    verarbeitungsort: str
    base_url: str
    api_key: str = field(repr=False)
    modell: str
    ausweichmodell: str = ""
    #: Obergrenze der Antwortlänge je Aufruf; 0 = keine eigene Grenze
    max_output_tokens: int = 0
    #: Antwortlänge zusätzlich als ``max_completion_tokens`` schicken (Anbieter beachtet ``max_tokens`` nicht)
    auch_max_completion_tokens: bool = False
    #: ``reasoning_effort`` je Anfrage (leer: Feld nicht schicken), siehe ``AnbieterVorlage.denkaufwand``
    denkaufwand: str = ""
    #: Abweichungen je Modell, siehe ``AnbieterVorlage.denkaufwand_je_modell``
    denkaufwand_je_modell: tuple[tuple[str, str], ...] = ()
    #: Antwortet auf Wunsch als JSON nach Schema, siehe ``AnbieterVorlage.strukturiert``
    strukturiert: bool = False
    #: Modellstufe der Aufgabe in Work (leer außerhalb von Work)
    stufe: str = ""
    #: Preis der Stufe für die KI-Credits; ``None``: nicht über Credits abgerechnet (eigener Schlüssel der
    #: Organisation, Bürgerportal)
    preis: Preis | None = None

    def __repr__(self) -> str:
        return (
            f"KiEndpunkt(anbieter={self.anbieter!r}, host={self.host!r}, modell={self.modell!r}, "
            f"ausweichmodell={self.ausweichmodell!r}, max_output_tokens={self.max_output_tokens}, "
            f"stufe={self.stufe!r})"
        )

    __str__ = __repr__

    @property
    def host(self) -> str:
        return urlsplit(self.base_url).hostname or ""

    @property
    def chat_url(self) -> str:
        """Adresse der OpenAI-kompatiblen Chat-Schnittstelle."""
        return self.base_url.rstrip("/") + "/chat/completions"

    def hinweis(self) -> KiHinweis:
        return KiHinweis(
            anbieter=self.anbieter, anzeigename=self.anzeigename, verarbeitungsort=self.verarbeitungsort, host=self.host
        )

    def denkaufwand_fuer(self, modell: str = "") -> str:
        """``reasoning_effort`` für das Modell der Anfrage (leer: das Modell des Endpunkts)."""
        name = (modell or self.modell).strip().lower()
        for anfang, aufwand in self.denkaufwand_je_modell:
            if name.startswith(anfang):
                return aufwand
        return self.denkaufwand

    def laengengrenze(self, max_tokens: int, modell: str = "") -> dict[str, int | str]:
        """
        Felder der Antwortlänge für die Anfrage: ``max_tokens``, bei Bedarf auch ``max_completion_tokens`` und
        ``reasoning_effort`` (begrenzt, wie viel der Länge ein denkendes Modell fürs Denken verbraucht).

        ``modell``: Modell der Anfrage, wenn es nicht das des Endpunkts ist (Ausweichmodell, Verbindungsprüfung).
        """
        felder: dict[str, int | str] = {"max_tokens": max_tokens}
        if self.auch_max_completion_tokens:
            felder["max_completion_tokens"] = max_tokens
        aufwand = self.denkaufwand_fuer(modell)
        if aufwand:
            felder["reasoning_effort"] = aufwand
        return felder


def _endpunkt_oder_grund(
    *,
    anbieter: str,
    base_url: str,
    anzeigename: str,
    verarbeitungsort: str,
    api_key: str,
    modell: str,
    ausweichmodell: str = "",
    max_output_tokens: int = 0,
) -> KiEndpunkt | str:
    """Endpunkt aus Einstellungen oder der Grund, warum die KI aus ist (ohne Schlüssel, nur Hostnamen)."""
    vorlage = ANBIETER_VORLAGEN.get(anbieter or "")
    if vorlage is None:
        return "kein freigegebener Anbieter gewählt"
    if fremder_host_fuer_vorlage(anbieter, base_url):
        return f"Basis-URL mit Host {_host_fuer_protokoll(base_url)} passt nicht zur Vorlage {anbieter}. {FREMDER_HOST}"
    try:
        geprueft = pruefe_basis_url(base_url or vorlage.basis_url)
    except ValidationError:
        host = _host_fuer_protokoll(base_url or vorlage.basis_url)
        return f"Endpunkt gesperrt, Host {host} steht nicht in KI_ERLAUBTE_HOSTS"
    anzeigename = (anzeigename or "").strip() or (vorlage.anzeigename if anbieter != EIGENER else "")
    verarbeitungsort = (verarbeitungsort or "").strip() or vorlage.verarbeitungsort
    if not anzeigename or not verarbeitungsort:
        return "Anzeigename und Verarbeitungsort des Endpunkts fehlen"
    if not (modell or "").strip():
        return "kein Modell eingetragen"
    return KiEndpunkt(
        anbieter=anbieter,
        anzeigename=anzeigename,
        verarbeitungsort=verarbeitungsort,
        base_url=geprueft,
        api_key=api_key,
        modell=modell.strip(),
        ausweichmodell=(ausweichmodell or "").strip(),
        max_output_tokens=max(0, int(max_output_tokens or 0)),
        auch_max_completion_tokens=auch_max_completion_tokens(gepruefter_host(geprueft) or ""),
        denkaufwand=denkaufwand(gepruefter_host(geprueft) or ""),
        denkaufwand_je_modell=denkaufwand_je_modell(gepruefter_host(geprueft) or ""),
        strukturiert=strukturiert(gepruefter_host(geprueft) or ""),
    )


def _baue_endpunkt(*, quelle: str, **angaben: Any) -> KiEndpunkt | None:
    """Endpunkt aus Einstellungen; unvollständig oder nicht freigegeben ergibt ``None`` mit Warnung (ohne Schlüssel)."""
    ergebnis = _endpunkt_oder_grund(**angaben)
    if isinstance(ergebnis, str):
        logger.warning("KI aus (%s): %s", quelle, ergebnis)
        return None
    return ergebnis


def endpunkt_der_einstellungen(ki: AISettings | None = None) -> KiEndpunkt | str:
    """
    Endpunkt der KI-Einstellungen unabhängig von den Schaltern für Work und Bürgerportal, sonst der Grund.

    Für Übersicht und Verbindungsprüfung (``ki_anbieter``): Es gelten dieselben Prüfungen wie bei jedem Aufruf
    (Positivliste, Vorlage nur für ihren Host, Pflichtangaben), nur die Schalter nicht. Modell ist das für Work.
    """
    if getattr(settings, "DEMO_INSTANCE", False):
        return "öffentliche Demo: KI immer aus"
    if ki is None:
        from .models import AISettings

        ki = AISettings.get_settings()
    if not ki.api_key_encrypted:
        return "kein Schlüssel gespeichert"
    key = ki.get_api_key()
    if not key:
        return "Schlüssel nicht lesbar (ENCRYPTION_MASTER_KEY prüfen)"
    return _endpunkt_oder_grund(
        anbieter=ki.provider or "",
        base_url=ki.base_url or "",
        anzeigename=ki.anzeigename or "",
        verarbeitungsort=ki.verarbeitungsort or "",
        api_key=key,
        modell=ki.model_name or "",
        ausweichmodell=ki.fallback_model or "",
        max_output_tokens=ki.max_output_tokens,
    )


def modell_der_stufe(ki: AISettings, stufe: Stufe | str) -> str:
    """Modell einer Stufe in Work; leer eingetragen: das Modell für Work."""
    return (getattr(ki, f"modell_{Stufe(stufe).value}", "") or "").strip() or (ki.model_name or "").strip()


def preis_der_stufe(ki: AISettings, stufe: Stufe | str) -> Preis:
    """Einkaufspreis einer Stufe (EUR je Million Token); nie negativ."""
    wert = Stufe(stufe).value
    return Preis(
        eingabe=max(Decimal(0), Decimal(getattr(ki, f"preis_{wert}_eingabe") or 0)),
        ausgabe=max(Decimal(0), Decimal(getattr(ki, f"preis_{wert}_ausgabe") or 0)),
    )


def endpunkt_fuer_work(
    organization: Organization | None = None, stufe: Stufe | str = Stufe.MITTEL
) -> KiEndpunkt | None:
    """
    Endpunkt für Schreibhilfe, Co-Editor, Fragen an die Ratsdaten und Antwortentwürfe in Work.

    1. Organisation mit eigenem Schlüssel: ihr Anbieter, ihre Basis-URL, ihr Modell für jede Stufe (kein Rückfall
       auf die Plattform, wenn ihre Angaben nicht taugen). Sie zahlt ihren Anbieter selbst: keine KI-Credits.
    2. Sonst die KI-Einstellungen, nur wenn „KI in Work aktiviert“ und ein Schlüssel gesetzt ist: Modell und Preis
       der ``stufe`` (Issue #1641), leeres Modell der Stufe = das Modell für Work.
    3. Sonst ``None``.

    ``organization.ai_enabled`` aus und die öffentliche Demo ergeben immer ``None``.
    """
    if getattr(settings, "DEMO_INSTANCE", False):
        return None
    if organization is not None and not organization.ai_enabled:
        return None

    org_key = organization.get_ai_api_key() if organization is not None else ""
    if organization is not None and org_key:
        eigener = _baue_endpunkt(
            quelle=f"Organisation {organization.pk}",
            anbieter=organization.ai_provider or "",
            base_url=organization.ai_base_url or "",
            anzeigename=organization.ai_anzeigename or "",
            verarbeitungsort=organization.ai_verarbeitungsort or "",
            api_key=org_key,
            modell=organization.ai_model or "",
        )
        return replace(eigener, stufe=Stufe(stufe).value) if eigener is not None else None

    from .models import AISettings

    ki = AISettings.get_settings()
    if not ki.enabled:
        return None
    key = ki.get_api_key()
    if not key:
        return None
    plattform = _baue_endpunkt(
        quelle="KI-Einstellungen, Work",
        anbieter=ki.provider or "",
        base_url=ki.base_url or "",
        anzeigename=ki.anzeigename or "",
        verarbeitungsort=ki.verarbeitungsort or "",
        api_key=key,
        modell=modell_der_stufe(ki, stufe),
        ausweichmodell=ki.fallback_model or "",
        max_output_tokens=ki.max_output_tokens,
    )
    if plattform is None:
        return None
    return replace(plattform, stufe=Stufe(stufe).value, preis=preis_der_stufe(ki, stufe))


def endpunkt_fuer_insight() -> KiEndpunkt | None:
    """
    Endpunkt für Zusammenfassung, Bürger-Chat und KI-Verortung im Bürgerportal.

    Nur aus den KI-Einstellungen, nur mit „KI im Bürgerportal aktiviert“ und gesetztem Schlüssel. Modell ist das
    Bürgerportal-Modell, sonst das allgemeine; die Antwortlänge begrenzt ``insight_max_output_tokens``.
    """
    if getattr(settings, "DEMO_INSTANCE", False):
        return None

    from .models import AISettings

    ki = AISettings.get_settings()
    if not ki.insight_enabled:
        return None
    key = ki.get_api_key()
    if not key:
        return None
    return _baue_endpunkt(
        quelle="KI-Einstellungen, Bürgerportal",
        anbieter=ki.provider or "",
        base_url=ki.base_url or "",
        anzeigename=ki.anzeigename or "",
        verarbeitungsort=ki.verarbeitungsort or "",
        api_key=key,
        modell=(ki.insight_model or "").strip() or ki.model_name or "",
        ausweichmodell=ki.fallback_model or "",
        max_output_tokens=ki.insight_max_output_tokens,
    )


# =============================================================================
# Zusammenfassungen mit der Claude API (Anthropic)
# =============================================================================


@dataclass(frozen=True)
class ClaudeEndpunkt:
    """
    Geprüfter Zugang zur Claude API für die Zusammenfassungen. ``repr`` und ``str`` nennen den Schlüssel nie.

    ``batch``: neue Vorgänge vorab über die Message Batches API zusammenfassen (``batch_tage`` zurück);
    ``monatsbudget_usd``: Obergrenze der Kosten je Kalendermonat (``insight_ai.kosten``).
    """

    api_key: str = field(repr=False)
    modell: str
    max_output_tokens: int
    batch: bool
    batch_tage: int
    monatsbudget_usd: Decimal
    anbieter: str = ANTHROPIC
    anzeigename: str = ANTHROPIC_ANZEIGENAME
    verarbeitungsort: str = ANTHROPIC_VERARBEITUNGSORT

    def __repr__(self) -> str:
        return (
            f"ClaudeEndpunkt(host={self.host!r}, modell={self.modell!r}, batch={self.batch}, "
            f"monatsbudget_usd={self.monatsbudget_usd})"
        )

    __str__ = __repr__

    @property
    def host(self) -> str:
        return ANTHROPIC_HOST

    @property
    def base_url(self) -> str:
        """Adresse für das SDK; ausdrücklich gesetzt, damit keine Umgebungsvariable sie umlenkt."""
        return f"https://{ANTHROPIC_HOST}"

    def hinweis(self) -> KiHinweis:
        return KiHinweis(
            anbieter=self.anbieter, anzeigename=self.anzeigename, verarbeitungsort=self.verarbeitungsort, host=self.host
        )

    @property
    def zusammenfassung_hinweis(self) -> str:
        """Angabe unter jeder damit erstellten Zusammenfassung (gespeichert in ``OParlPaper.summary_hinweis``)."""
        return zusammenfassung_hinweis(self.anzeigename, self.modell, self.verarbeitungsort)


def zusammenfassung_hinweis(anzeigename: str, modell: str, verarbeitungsort: str) -> str:
    """Anbieter, Modell und Verarbeitungsort einer Zusammenfassung, wie sie unter dem Text steht."""
    return f"{anzeigename} ({modell}); Verarbeitungsort: {verarbeitungsort}"


def claude_host_freigegeben() -> bool:
    """Steht der Host der Claude API in der Positivliste ``KI_ERLAUBTE_HOSTS``? (nur für Zusammenfassungen)"""
    return ist_erlaubter_host(f"https://{ANTHROPIC_HOST}", positivliste())


def claude_der_einstellungen(ki: AISettings | None = None) -> ClaudeEndpunkt | str | None:
    """
    Claude-Zugang der KI-Einstellungen unabhängig vom Schalter „KI im Bürgerportal“, sonst der Grund.

    ``None``: Die Zusammenfassungen nutzen keinen eigenen Anbieter (Auswahl leer). Für Übersicht und
    Verbindungsprüfung; es gelten dieselben Prüfungen wie bei jedem Aufruf (Positivliste, Schlüssel, Modell).
    """
    if ki is None:
        from .models import AISettings

        ki = AISettings.get_settings()
    if (getattr(ki, "summary_provider", "") or "") != ANTHROPIC:
        return None
    if getattr(settings, "DEMO_INSTANCE", False):
        return "öffentliche Demo: KI immer aus"
    if not claude_host_freigegeben():
        return f"Claude API gesperrt, Host {ANTHROPIC_HOST} steht nicht in KI_ERLAUBTE_HOSTS"
    if not ki.summary_api_key_encrypted:
        return "kein Schlüssel für die Claude API gespeichert"
    key = ki.get_summary_api_key()
    if not key:
        return "Schlüssel der Claude API nicht lesbar (ENCRYPTION_MASTER_KEY prüfen)"
    modell = (ki.summary_model or "").strip()
    if not modell:
        return "kein Modell für die Zusammenfassungen eingetragen"
    return ClaudeEndpunkt(
        api_key=key,
        modell=modell,
        max_output_tokens=int(ki.insight_max_output_tokens or 0),
        batch=bool(ki.summary_batch_enabled),
        batch_tage=max(1, int(ki.summary_batch_days or 1)),
        monatsbudget_usd=Decimal(ki.summary_monthly_budget_usd or 0),
    )


def claude_fuer_zusammenfassung() -> ClaudeEndpunkt | None:
    """
    Claude-Zugang für die Zusammenfassungen, nur mit „KI im Bürgerportal aktiviert“; sonst ``None``.

    Ist Claude gewählt, aber nicht nutzbar (Host gesperrt, Schlüssel fehlt), gibt es keinen stillen Rückfall auf
    einen anderen Anbieter: ``zusammenfassung_nutzt_claude()`` bleibt wahr, die Zusammenfassungen sind aus.
    """
    from .models import AISettings

    ki = AISettings.get_settings()
    if not ki.insight_enabled:
        return None
    ergebnis = claude_der_einstellungen(ki)
    if isinstance(ergebnis, str):
        logger.warning("Zusammenfassungen mit Claude aus: %s", ergebnis)
        return None
    return ergebnis


def zusammenfassung_nutzt_claude() -> bool:
    """Ist für die Zusammenfassungen die Claude API gewählt (auch wenn sie gerade nicht nutzbar ist)?"""
    from .models import AISettings

    return (AISettings.get_settings().summary_provider or "") == ANTHROPIC


def claude_client(endpunkt: ClaudeEndpunkt, *, timeout: float = 300.0, max_retries: int = 2) -> Any:
    """
    SDK-Client für die Claude API mit Schlüssel und Adresse aus dem geprüften Endpunkt.

    Schlüssel und Basis-URL gehen ausdrücklich mit: Umgebungsvariablen (``ANTHROPIC_API_KEY``,
    ``ANTHROPIC_BASE_URL``) und Profile auf der Festplatte gelten nicht.
    """
    import anthropic

    return anthropic.Anthropic(
        api_key=endpunkt.api_key, base_url=endpunkt.base_url, timeout=timeout, max_retries=max_retries
    )


# =============================================================================
# Verbindungsprüfung (Issue #1046)
# =============================================================================

#: Zeitgrenze eines Testaufrufs in Sekunden (Verbindungsaufbau höchstens 5 s)
PRUEF_ZEITGRENZE = 15.0

#: Inhalt des Testaufrufs: fest, ohne Bezug zu Personen oder Dokumenten
_PRUEF_NACHRICHT = "Antworte nur mit OK."


@dataclass(frozen=True)
class Pruefergebnis:
    """
    Ergebnis einer Verbindungsprüfung. Enthält nur Art, Host und Modell, nie Schlüssel, Anfrage oder Antworttext.

    ``art``: ``ok``, ``nicht_eingerichtet``, ``schluessel``, ``nicht_gefunden``, ``abgelehnt``, ``limit``,
    ``umleitung``, ``anbieter``, ``unerwartet``, ``format``, ``zeit``, ``tls``, ``verbindung`` oder ``zeichen``.
    """

    ok: bool
    art: str
    meldung: str
    host: str = ""
    modell: str = ""
    zweck: str = ""

    @property
    def text(self) -> str:
        if not self.modell:
            return f"KI-Einstellungen: {self.meldung}"
        return f"{self.zweck}: Modell {self.modell} an {self.host}: {self.meldung}"


def _ist_tls_fehler(fehler: BaseException) -> bool:
    """Liegt einem Verbindungsfehler ein TLS-Fehler zugrunde (Zertifikat, Protokoll)? Durchsucht die Ursachenkette."""
    aktuell: BaseException | None = fehler
    for _ in range(10):
        if aktuell is None:
            return False
        if isinstance(aktuell, ssl.SSLError):
            return True
        aktuell = aktuell.__cause__ or aktuell.__context__
    return False


def _bewerte_antwort(antwort: httpx.Response) -> tuple[str, str]:
    """Art und Meldung zu einer HTTP-Antwort; der Antworttext wird nur auf das Format geprüft, nie ausgegeben."""
    status = antwort.status_code
    if status == 200:
        try:
            daten = antwort.json()
        except ValueError:
            daten = None
        if isinstance(daten, dict) and isinstance(daten.get("choices"), list):
            return "ok", "Verbindung in Ordnung"
        return "format", "Antwort ohne OpenAI-kompatibles Format (HTTP 200): Basis-URL prüfen"
    if status == 401:
        # Manche Anbieter (etwa Hetzner) antworten so auch auf einen unbekannten Modellnamen
        return "schluessel", "Schlüssel abgelehnt (HTTP 401) oder Modellname beim Anbieter unbekannt"
    if status == 403:
        return "schluessel", "Schlüssel abgelehnt (HTTP 403)"
    if status == 404:
        return "nicht_gefunden", "Modell oder Schnittstelle nicht gefunden (HTTP 404): Modellname und Basis-URL prüfen"
    if status in (400, 422):
        return "abgelehnt", f"Anfrage abgelehnt (HTTP {status}), etwa wegen eines unbekannten Modells"
    if status in (402, 429):
        return "limit", f"Ratenlimit oder Guthaben beim Anbieter erschöpft (HTTP {status})"
    if 300 <= status < 400:
        return "umleitung", f"Umleitung (HTTP {status}) nicht gefolgt: Basis-URL prüfen"
    if status >= 500:
        return "anbieter", f"Fehler beim Anbieter (HTTP {status})"
    return "unerwartet", f"Unerwartete Antwort (HTTP {status})"


def pruefe_verbindung(
    endpunkt: KiEndpunkt,
    *,
    modell: str | None = None,
    zweck: str = "",
    zeitgrenze: float = PRUEF_ZEITGRENZE,
    transport: httpx.BaseTransport | None = None,
) -> Pruefergebnis:
    """
    Ein Testaufruf an die Chat-Schnittstelle des geprüften Endpunkts mit höchstens einem Token Antwort.

    Prüft Erreichbarkeit, TLS, Schlüssel und Modell auf demselben Weg wie die echten Aufrufe. Weiterleitungen werden
    nicht verfolgt (der Host stünde sonst nicht mehr fest). Während des Aufrufs liegt die Datenbankverbindung beim
    Pool wie bei den echten Aufrufen (Issue #1024); in einer offenen Transaktion bleibt sie. Ins Protokoll gehen nur
    Host, Modell und Art des Ergebnisses. ``transport`` nur für Tests (``httpx.MockTransport``).
    """
    modell = (modell or endpunkt.modell).strip()
    nutzlast = {
        "model": modell,
        "messages": [{"role": "user", "content": _PRUEF_NACHRICHT}],
        "stream": False,
        **endpunkt.laengengrenze(1, modell),
    }
    kopf = {"Authorization": f"Bearer {endpunkt.api_key}", "Content-Type": "application/json"}
    zeit = httpx.Timeout(zeitgrenze, connect=min(5.0, zeitgrenze))
    release_idle_thread_connections()
    try:
        with httpx.Client(timeout=zeit, transport=transport, follow_redirects=False) as client:
            art, meldung = _bewerte_antwort(client.post(endpunkt.chat_url, json=nutzlast, headers=kopf))
    except httpx.TimeoutException:
        art, meldung = "zeit", f"Keine Antwort innerhalb von {zeitgrenze:g} s"
    except httpx.HTTPError as fehler:
        # Die Fehlermeldung selbst bleibt draußen: Sie kann die Adresse samt Pfad enthalten
        if _ist_tls_fehler(fehler) or "SSL" in str(fehler):
            art, meldung = "tls", "TLS-Verbindung fehlgeschlagen (Zertifikat oder Protokoll)"
        elif isinstance(fehler, httpx.ConnectError):
            art, meldung = "verbindung", "Keine Verbindung zum Host (DNS, Netz oder Firewall)"
        else:
            art, meldung = "verbindung", f"Netzwerkfehler ({type(fehler).__name__})"
    except (ValueError, httpx.InvalidURL):
        # Etwa ein mitkopiertes unsichtbares Zeichen im Schlüssel (Kopfzeilen nur ASCII): Der Text der Ausnahme
        # nennt Zeichen und Stelle und bleibt draußen
        art, meldung = "zeichen", "Schlüssel oder Adresse enthält unzulässige Zeichen (etwa ein unsichtbares Zeichen)"
    logger.info("KI-Verbindungsprüfung: Host %s, Modell %s: %s", endpunkt.host, modell, art)
    return Pruefergebnis(ok=art == "ok", art=art, meldung=meldung, host=endpunkt.host, modell=modell, zweck=zweck)


def zu_pruefende_modelle(ki: AISettings) -> list[tuple[str, str]]:
    """Jedes eingetragene Modell einmal, mit seinen Zwecken (Work und seine Stufen, Bürgerportal, Ausweichmodell)."""
    zwecke: dict[str, list[str]] = {}
    for zweck, modell in (
        ("Work", ki.model_name),
        ("Work, hoher Aufwand", getattr(ki, "modell_hoch", "")),
        ("Work, mittlerer Aufwand", getattr(ki, "modell_mittel", "")),
        ("Work, niedriger Aufwand", getattr(ki, "modell_niedrig", "")),
        ("Bürgerportal", (ki.insight_model or "").strip() or ki.model_name),
        ("Ausweichmodell", ki.fallback_model),
    ):
        if (modell or "").strip():
            zwecke.setdefault(modell.strip(), []).append(zweck)
    return [(modell, ", ".join(namen)) for modell, namen in zwecke.items()]


def pruefe_ki_einstellungen(
    ki: AISettings | None = None,
    *,
    zeitgrenze: float = PRUEF_ZEITGRENZE,
    transport: httpx.BaseTransport | None = None,
) -> list[Pruefergebnis]:
    """
    Verbindungsprüfung der KI-Einstellungen: je eingetragenem Modell ein Testaufruf (Befehl und Admin).

    Unabhängig von den Schaltern für Work und Bürgerportal, damit sich ein Anbieter vor dem Einschalten prüfen
    lässt; Positivliste und Pflichtangaben gelten wie bei jedem Aufruf. Ohne gültigen Endpunkt kein Aufruf,
    sondern der Grund.
    """
    if ki is None:
        from .models import AISettings

        ki = AISettings.get_settings()
    ergebnisse: list[Pruefergebnis] = []
    endpunkt = endpunkt_der_einstellungen(ki)
    if isinstance(endpunkt, str):
        ergebnisse.append(Pruefergebnis(ok=False, art="nicht_eingerichtet", meldung=endpunkt))
    else:
        ergebnisse.extend(
            pruefe_verbindung(endpunkt, modell=modell, zweck=zweck, zeitgrenze=zeitgrenze, transport=transport)
            for modell, zweck in zu_pruefende_modelle(ki)
        )
    claude = claude_der_einstellungen(ki)
    if isinstance(claude, str):
        ergebnisse.append(
            Pruefergebnis(ok=False, art="nicht_eingerichtet", meldung=f"Zusammenfassungen (Claude): {claude}")
        )
    elif claude is not None:
        ergebnisse.append(pruefe_claude(claude, zeitgrenze=zeitgrenze))
    return ergebnisse


def pruefe_claude(
    endpunkt: ClaudeEndpunkt, *, zeitgrenze: float = PRUEF_ZEITGRENZE, client: Any = None
) -> Pruefergebnis:
    """
    Verbindungsprüfung der Claude API ohne Kosten: das eingetragene Modell abrufen (Models API).

    Prüft Erreichbarkeit, Schlüssel und Modellnamen. Ins Ergebnis gehen nur Host, Modell und Art, nie Schlüssel oder
    Antworttext. ``client`` nur für Tests.
    """
    import anthropic

    release_idle_thread_connections()
    try:
        (client or claude_client(endpunkt, timeout=zeitgrenze, max_retries=0)).models.retrieve(endpunkt.modell)
        art, meldung = "ok", "Verbindung in Ordnung"
    except anthropic.AuthenticationError:
        art, meldung = "schluessel", "Schlüssel abgelehnt (HTTP 401)"
    except anthropic.PermissionDeniedError:
        art, meldung = "schluessel", "Schlüssel ohne Berechtigung (HTTP 403)"
    except anthropic.NotFoundError:
        art, meldung = "nicht_gefunden", "Modell nicht gefunden (HTTP 404): Modellnamen prüfen"
    except anthropic.RateLimitError:
        art, meldung = "limit", "Ratenlimit beim Anbieter (HTTP 429)"
    except anthropic.APITimeoutError:
        art, meldung = "zeit", f"Keine Antwort innerhalb von {zeitgrenze:g} s"
    except anthropic.APIConnectionError:
        art, meldung = "verbindung", "Keine Verbindung zum Host (DNS, Netz oder Firewall)"
    except anthropic.APIStatusError as fehler:
        status = int(getattr(fehler, "status_code", 0) or 0)
        if status >= 500:
            art, meldung = "anbieter", f"Fehler beim Anbieter (HTTP {status})"
        else:
            art, meldung = "unerwartet", f"Unerwartete Antwort (HTTP {status})"
    logger.info("KI-Verbindungsprüfung: Host %s, Modell %s: %s", endpunkt.host, endpunkt.modell, art)
    return Pruefergebnis(
        ok=art == "ok",
        art=art,
        meldung=meldung,
        host=endpunkt.host,
        modell=endpunkt.modell,
        zweck="Zusammenfassungen (Claude)",
    )
