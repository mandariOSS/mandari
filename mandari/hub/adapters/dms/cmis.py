# SPDX-License-Identifier: AGPL-3.0-or-later
"""
CMIS 1.1 Browser Binding als Weg in das DMS (Issue #154; OASIS CMIS 1.1, Abschnitt 5).

**Ablage:** Je Akte ein Ordner im Zielordner, je Dokumentfassung ein Dokument darin. Der Adapter liest das
Repository aus dem Dienstdokument (Adresse der Anbindung), den Zielordner über seinen Pfad (``ordner``, Vorgabe die
Wurzel) und den Ordner der Akte über seine Kennung, sobald das DMS sie einmal genannt hat (``dms_id`` der Akte); sonst
über seinen Namen (Aktenzeichen, Titel und Kurzkennung), angelegt mit ``createFolder``, wenn es ihn nicht gibt.
Dokumente entstehen mit ``createDocument`` (Name, Typ ``cmis:document``, Inhalt).

**Keine Doppelablage:** Jedes Dokument trägt in ``cmis:description`` die Marke ``mandari:<Kennung>:<Fassung>``. Vor
dem Anlegen liest der Adapter die Dokumente im Ordner der Akte; gibt es die Marke schon (etwa nach einem Ausfall
zwischen Anlegen und Rückmeldung), meldet er die vorhandene Kennung, statt erneut anzulegen.

**Rückmeldung:** Kennung des Ordners als Kennung der Akte, je Dokument ``cmis:objectId``; mit dem Adressmuster
``oeffnen`` (etwa ``https://dms.example.org/akte/dokument/{id}``) dazu der Weg „Im DMS öffnen“.

Einstellungen der Anbindung: Adresse des Dienstdokuments (Browser Binding), ``repository`` (Kennung; ohne Angabe das
einzige oder erste), ``ordner`` (Pfad des Zielordners), ``oeffnen``, ``benutzer`` und ``passwort``. Fehler als feste
Codes, nie mit Antworttexten: ``repository_unbekannt``, ``ordner_fehlt``, ``antwort_unlesbar`` sowie die Codes von
``hub.adapters.verbindung``.
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping
from typing import Any, Final
from urllib.parse import quote, urlencode, urljoin, urlsplit

import httpx

from .. import verbindung
from ..ausgang import ZustellError
from ..models import Anbindung
from .gemeinsam import Abgelegt, DmsAdapter, DmsQuittung, client

NAME: Final = "dms.cmis"
MARKE: Final = "mandari:{datei}:{fassung}"
#: Kinder je Abruf (CMIS ``maxItems``)
SEITE: Final = 200
UNERLAUBT: Final = re.compile(r'[\\/:*?"<>|\x00-\x1f]+')
NICHT_GEFUNDEN: Final = 404


class CmisAdapter(DmsAdapter):
    """Legt die Dokumente einer Übergabe über CMIS 1.1 (Browser Binding) im Ordner ihrer Akte ab."""

    name = NAME
    zielsystem = "cmis"

    def ablegen(self, mandant: str, uebergabe: dict[str, Any], daten: dict[str, Any]) -> DmsQuittung:
        einstellungen = daten["einstellungen"]
        akte = uebergabe["record"]
        with client(daten) as http:
            wurzel = _wurzel(http, daten)
            ordner = _akte_ordner(http, wurzel, str(einstellungen.get("ordner") or ""), akte)
            vorhanden = _marken(http, wurzel, ordner)
            abgelegt = []
            for dokument in uebergabe["documents"]:
                marke = MARKE.format(datei=dokument["file"], fassung=dokument["version"])
                kennung = vorhanden.get(marke)
                if not kennung:
                    inhalt = self.inhalt(mandant, uebergabe, dokument)
                    kennung = _dokument_anlegen(http, wurzel, ordner, dokument, marke, inhalt)
                abgelegt.append(
                    Abgelegt(
                        datei=str(dokument["file"]),
                        kennung=kennung,
                        adresse=_oeffnen(einstellungen, kennung),
                    )
                )
        return DmsQuittung(referenz=ordner, dokumente=tuple(abgelegt))

    def verbindung_pruefen(self, anbindung: Anbindung) -> None:
        """Repository und Zielordner lesen, ohne etwas anzulegen."""
        daten = anbindung.daten()
        with client(daten) as http:
            wurzel = _wurzel(http, daten)
            _pfad(http, wurzel, str(daten["einstellungen"].get("ordner") or ""))


# =============================================================================
# Aufrufe
# =============================================================================


def _json(http: httpx.Client, methode: str, adresse: str, **kwargs: Any) -> dict[str, Any]:
    _, inhalt = verbindung.aufrufen(http, methode, adresse, **kwargs)
    try:
        wert = json.loads(inhalt)
    except ValueError:
        raise ZustellError("antwort_unlesbar", dauerhaft=True) from None
    if not isinstance(wert, dict):
        raise ZustellError("antwort_unlesbar", dauerhaft=True)
    return wert


def _wurzel(http: httpx.Client, daten: Mapping[str, Any]) -> str:
    """``rootFolderUrl`` des Repositorys aus dem Dienstdokument."""
    dienste = _json(http, "GET", daten["adresse"])
    gewuenscht = str(daten["einstellungen"].get("repository") or "")
    if gewuenscht:
        repository = dienste.get(gewuenscht)
    else:
        repository = next((wert for wert in dienste.values() if isinstance(wert, dict)), None)
    if not isinstance(repository, dict):
        raise ZustellError("repository_unbekannt", dauerhaft=True)
    wurzel = repository.get("rootFolderUrl")
    if not isinstance(wurzel, str) or not wurzel:
        raise ZustellError("antwort_unlesbar", dauerhaft=True)
    adresse = str(daten["adresse"])
    wurzel = urljoin(adresse, wurzel)
    # Alle weiteren Aufrufe gehen an diese Adresse: nur derselbe Ursprung wie die eingestellte Adresse, sonst könnte ein
    # (freigegebenes) DMS den Adapter an ein anderes Ziel lenken
    if _ursprung(wurzel) != _ursprung(adresse):
        raise ZustellError("antwort_unlesbar", dauerhaft=True)
    return wurzel.rstrip("/")


def _ursprung(adresse: str) -> tuple[str, str, int | None]:
    """Schema, Host und Port (mit dem Standardport des Schemas)."""
    try:
        teile = urlsplit(adresse)
        port = teile.port
    except ValueError:
        raise ZustellError("antwort_unlesbar", dauerhaft=True) from None
    schema = teile.scheme.lower()
    return schema, (teile.hostname or "").lower(), port or {"https": 443, "http": 80}.get(schema)


def _kennung(objekt: Mapping[str, Any]) -> str:
    """``cmis:objectId`` aus einer Antwort mit ``succinct=true``."""
    eigenschaften = objekt.get("succinctProperties")
    kennung = eigenschaften.get("cmis:objectId") if isinstance(eigenschaften, dict) else None
    if not isinstance(kennung, str) or not kennung:
        raise ZustellError("antwort_unlesbar", dauerhaft=True)
    return kennung


def _per_kennung(wurzel: str, kennung: str, **parameter: str) -> str:
    return f"{wurzel}?{urlencode({'objectId': kennung, **parameter})}"


def _pfad(http: httpx.Client, wurzel: str, pfad: str) -> str:
    """Kennung des Ordners unter diesem Pfad; gibt es ihn nicht, ``ordner_fehlt``."""
    teile = [quote(teil, safe="") for teil in pfad.split("/") if teil.strip(" .")]
    adresse = "/".join([wurzel, *teile]) + "?" + urlencode({"cmisselector": "object", "succinct": "true"})
    try:
        return _kennung(_json(http, "GET", adresse))
    except ZustellError as fehler:
        if fehler.antwortcode == NICHT_GEFUNDEN:
            raise ZustellError("ordner_fehlt", dauerhaft=True, antwortcode=NICHT_GEFUNDEN) from None
        raise


def _akte_ordner(http: httpx.Client, wurzel: str, zielordner: str, akte: Mapping[str, Any]) -> str:
    """Ordner der Akte: über die bekannte Kennung, sonst über den Namen im Zielordner, sonst neu angelegt."""
    bekannt = str(akte.get("dms_id") or "")
    if bekannt:
        try:
            return _kennung(_json(http, "GET", _per_kennung(wurzel, bekannt, cmisselector="object", succinct="true")))
        except ZustellError as fehler:
            if fehler.antwortcode != NICHT_GEFUNDEN:
                raise
    eltern = _pfad(http, wurzel, zielordner)
    name = ordnername(akte)
    teile = [quote(teil, safe="") for teil in zielordner.split("/") if teil.strip(" .")]
    adresse = "/".join([wurzel, *teile, quote(name, safe="")])
    try:
        return _kennung(_json(http, "GET", f"{adresse}?{urlencode({'cmisselector': 'object', 'succinct': 'true'})}"))
    except ZustellError as fehler:
        if fehler.antwortcode != NICHT_GEFUNDEN:
            raise
    felder = _eigenschaften({"cmis:name": name, "cmis:objectTypeId": "cmis:folder"})
    return _kennung(
        _json(
            http,
            "POST",
            _per_kennung(wurzel, eltern),
            data={"cmisaction": "createFolder", "succinct": "true", **felder},
        )
    )


def _marken(http: httpx.Client, wurzel: str, ordner: str) -> dict[str, str]:
    """Marke ``mandari:…`` → Kennung der Dokumente, die schon im Ordner der Akte liegen."""
    gefunden: dict[str, str] = {}
    versatz = 0
    while True:
        seite = _json(
            http,
            "GET",
            _per_kennung(
                wurzel, ordner, cmisselector="children", succinct="true", maxItems=str(SEITE), skipCount=str(versatz)
            ),
        )
        objekte = seite.get("objects")
        if not isinstance(objekte, list):
            raise ZustellError("antwort_unlesbar", dauerhaft=True)
        for eintrag in objekte:
            objekt = eintrag.get("object") if isinstance(eintrag, dict) else None
            eigenschaften = objekt.get("succinctProperties") if isinstance(objekt, dict) else None
            if not isinstance(eigenschaften, dict):
                continue
            marke = eigenschaften.get("cmis:description")
            kennung = eigenschaften.get("cmis:objectId")
            if isinstance(marke, str) and marke.startswith("mandari:") and isinstance(kennung, str):
                gefunden[marke] = kennung
        if not seite.get("hasMoreItems") or not objekte:
            return gefunden
        versatz += len(objekte)


def _dokument_anlegen(
    http: httpx.Client, wurzel: str, ordner: str, dokument: Mapping[str, Any], marke: str, inhalt: bytes
) -> str:
    felder = _eigenschaften(
        {"cmis:name": dokumentname(dokument), "cmis:objectTypeId": "cmis:document", "cmis:description": marke}
    )
    typ = str(dokument.get("mime_type") or "application/octet-stream")
    return _kennung(
        _json(
            http,
            "POST",
            _per_kennung(wurzel, ordner),
            data={"cmisaction": "createDocument", "succinct": "true", **felder},
            files={"content": (dokumentname(dokument), inhalt, typ)},
        )
    )


def _eigenschaften(werte: Mapping[str, str]) -> dict[str, str]:
    """Eigenschaften als Formularfelder ``propertyId[n]`` und ``propertyValue[n]``."""
    felder: dict[str, str] = {}
    for nummer, (schluessel, wert) in enumerate(werte.items()):
        felder[f"propertyId[{nummer}]"] = schluessel
        felder[f"propertyValue[{nummer}]"] = wert
    return felder


def _oeffnen(einstellungen: Mapping[str, Any], kennung: str) -> str:
    muster = str(einstellungen.get("oeffnen") or "")
    if not muster.lower().startswith("https://") or "{id}" not in muster:
        return ""
    return muster.replace("{id}", quote(kennung, safe=""))


# =============================================================================
# Namen
# =============================================================================


def _sauber(text: str) -> str:
    return " ".join(UNERLAUBT.sub(" ", text).split()).strip(" .")


def ordnername(akte: Mapping[str, Any]) -> str:
    """Aktenzeichen, Titel und Kurzkennung, etwa ``01.02 V-2026-0042 Radweg [3f2a9c1e]``; höchstens 200 Zeichen."""
    kopf = _sauber(" ".join(str(akte.get(feld) or "") for feld in ("file_plan_mark", "title")))
    kurz = f"[{str(akte['id'])[:8]}]"
    return f"{kopf[: 200 - len(kurz) - 1]} {kurz}".strip()


def dokumentname(dokument: Mapping[str, Any]) -> str:
    """Name mit Kurzkennung und Fassung, damit gleichnamige Dokumente und Fassungen im Ordner nebeneinander passen."""
    name = _sauber(str(dokument.get("name") or "")) or "Dokument"
    stamm, punkt, endung = name.rpartition(".")
    if not punkt or not stamm:
        stamm, endung = name, ""
    zusatz = f" ({str(dokument['file'])[:8]} Fassung {dokument['version']})"
    return f"{stamm[: 200 - len(zusatz) - len(endung) - 1]}{zusatz}{'.' + endung if endung else ''}"
