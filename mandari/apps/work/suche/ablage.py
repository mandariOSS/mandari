# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Ablage des Suchindex einer Organisation (Issue #1698): verschlüsselt in der Datenbank, entschlüsselt nur im
Arbeitsspeicher des Prozesses, der sucht.

**Schreiben.** ``aktualisieren`` baut die Einträge zu Objekten aus dem aktuellen Bestand (nie aus der Nutzlast eines
Ereignisses), verschlüsselt Suchteil und Text mit dem Mandantenschlüssel (AES-256-GCM, ``TenantEncryption``) und
schreibt sie; ein Objekt, das es nicht mehr gibt oder das nicht mehr in den Index gehört, hinterlässt einen
Grabstein (leere Zeile). ``aufbauen`` baut den Index einer Organisation vollständig und erhöht danach die Generation.

**Laden.** ``gesperrt`` liefert den Bestand einer Organisation aus dem Speicher des Prozesses. Bei jeder Suche prüft
eine Abfrage (Generation und jüngste Änderung), ob er noch stimmt: Neues und Geändertes seit dem letzten Stand wird
nachgeladen (mit ``NACHLAUF`` Sekunden Überlappung für Transaktionen, die später festgeschrieben wurden), eine neue
Generation lädt alles neu. Bestände, die ``WORK_SUCHE_LEERLAUF_MINUTEN`` nicht gebraucht wurden, verwirft der Prozess;
übersteigen alle zusammen ``WORK_SUCHE_SPEICHER_MB``, zuerst die am längsten unbenutzten. Nichts davon geht in
Valkey, den Dateicache oder auf die Platte.

**Texte** (für Ausschnitte und Phrasen) lädt ``texte`` je Anfrage nur für die gezeigten Treffer.
"""

from __future__ import annotations

import logging
import struct
import threading
import time
import uuid
import zlib
from collections import OrderedDict
from collections.abc import Callable, Iterable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from typing import Any, Final

from django.conf import settings
from django.db import connection, transaction
from django.db.models import Max
from django.utils import timezone

from apps.common.encryption import DecryptionError, TenantEncryption

from . import bedeutung, kern
from .arten import NACH_ART, QUELLEN, Quelle
from .models import SuchEintrag, SuchSchnappschuss, SuchStand

logger = logging.getLogger(__name__)

#: Überlappung beim Nachladen: Transaktionen, die ihren Zeitstempel vor dem Festschreiben gesetzt haben
NACHLAUF: Final = timedelta(seconds=30)
#: Zeilen je Schreibvorgang beim Aufbau
PAKET: Final = 200
#: Arten, deren Text die Texterkennung liefert
DATEIARTEN: Final = frozenset({"datei"})
#: Größe eines Teils des Schnappschusses (Klartext; jeder Teil für sich verschlüsselt)
SCHNAPPSCHUSS_TEIL: Final = 32 * 1024 * 1024
#: Ab so vielen Zeilen, die beim Laden einzeln entschlüsselt werden mussten, wird ein neuer Schnappschuss eingereiht
SCHNAPPSCHUSS_AB: Final = 500
#: Fehler beim Lesen eines gespeicherten Eintrags (falscher Schlüssel, veränderte oder fremde Daten): überspringen
UNLESBAR: Final = (DecryptionError, kern.UnbekanntesFormatError, ValueError, zlib.error, struct.error, KeyError)


# --- Schreiben --------------------------------------------------------------------------------------------------


def eintrag_bauen(
    quelle: Quelle, objekt: Any, *, vektoren: bool = True, dateitext: bool = False
) -> tuple[kern.Eintrag, str] | None:
    """Eintrag und Text eines Objekts; ``None``, wenn es nicht in den Index gehört. ``dateitext`` liest bei Dateien
    den Text mit der Texterkennung (nur im Auftrag ``suchindex_dateien``, Warteschlange ``ocr``)."""
    inhalt = quelle.inhalt(objekt)
    if inhalt is None:
        return None
    if dateitext and quelle.art in DATEIARTEN:
        from .dateitext import text_der_datei

        inhalt = replace(inhalt, text=text_der_datei(objekt))
    vektor_liste: tuple[kern.Vektor, ...] = ()
    modell = ""
    if vektoren:
        try:
            vektor_liste, modell = bedeutung.vektoren(inhalt.text, inhalt.titel)
        except Exception:  # noqa: BLE001 – ohne Vektoren bleibt der Eintrag über Wörter auffindbar
            logger.warning("Suchindex: Einbettung für %s %s gescheitert", quelle.art, objekt.pk, exc_info=True)
    return kern.eintrag(
        quelle.art, str(objekt.pk), inhalt.titel, inhalt.text, inhalt.meta, vektoren=vektor_liste, modell=modell
    )


#: Zeile für ``_schreiben``: Art, Kennung, Suchteil, Text (beides verschlüsselt; leer = Grabstein)
Zeile = tuple[str, str, bytes, bytes]


def _zeile(schluessel: TenantEncryption, art: str, objekt: str, gebaut: tuple[kern.Eintrag, str] | None) -> Zeile:
    if gebaut is None:
        return art, objekt, b"", b""
    e, roh = gebaut
    text = schluessel.encrypt_bytes(kern.text_verpacken(roh)) if roh else b""
    return art, objekt, schluessel.encrypt_bytes(kern.verpacken(e)), text


def _schreiben(organization: Any, zeilen: list[Zeile], gelesen: datetime) -> None:
    """Zeilen schreiben, außer wo schon ein Eintrag aus einem jüngeren Stand der Quelle steht.

    ``gelesen`` ist der Zeitpunkt, zu dem die Quelle gelesen wurde (``quelle_stand``): Ein langer Aufbau oder eine
    Texterkennung, die vor einer Änderung gelesen hat, überschreibt so nicht den Eintrag, den das Abonnement danach
    geschrieben hat. ``geaendert`` ist der Zeitpunkt des Schreibens selbst; danach laden die Prozesse nach.
    Ein Befehl (``INSERT … ON CONFLICT … DO UPDATE … WHERE``), PostgreSQL wie SQLite.
    """
    if not zeilen:
        return
    meta = SuchEintrag._meta
    felder: list[Any] = [
        meta.get_field(n) for n in ("organization", "art", "objekt", "such_encrypted", "text_encrypted")
    ]
    stand: Any = meta.get_field("quelle_stand")
    geaendert: Any = meta.get_field("geaendert")
    q = connection.ops.quote_name
    jetzt = timezone.now()
    werte: list[Any] = []
    for art, objekt, such, text in zeilen:
        roh = (organization.pk, art, uuid.UUID(objekt), such, text)
        werte.extend(f.get_db_prep_save(w, connection) for f, w in zip(felder, roh, strict=True))
        werte.append(stand.get_db_prep_save(gelesen, connection))
        werte.append(geaendert.get_db_prep_save(jetzt, connection))
    spalten: list[str] = [f.column for f in felder] + [stand.column, geaendert.column]
    tabelle = q(str(meta.db_table))
    platz = "(" + ", ".join(["%s"] * len(spalten)) + ")"
    neu = ", ".join(f"{q(c)} = EXCLUDED.{q(c)}" for c in spalten[3:])
    sql = (
        f"INSERT INTO {tabelle} ({', '.join(q(c) for c in spalten)}) VALUES {', '.join([platz] * len(zeilen))} "
        f"ON CONFLICT ({', '.join(q(c) for c in spalten[:3])}) DO UPDATE SET {neu} "
        f"WHERE {tabelle}.{q(stand.column)} IS NULL OR {tabelle}.{q(stand.column)} <= EXCLUDED.{q(stand.column)}"
    )
    with connection.cursor() as cursor:
        cursor.execute(sql, werte)


def aktualisieren(
    organization: Any, art: str, kennungen: Iterable[str], *, dateitext: bool = False, nur_grabsteine: bool = False
) -> int:
    """Einträge zu den genannten Objekten einer Art neu schreiben; Anzahl der geschriebenen Zeilen.

    Ein Objekt, das es nicht mehr gibt oder das nicht in den Index gehört, bekommt einen Grabstein, aber nur, wenn es
    einen Eintrag hatte. ``nur_grabsteine`` schreibt nur diese (Dateien: den Rest schreibt die Texterkennung).
    """
    quelle = NACH_ART.get(art)
    kennungen = sorted({str(k) for k in kennungen})
    if quelle is None or not kennungen:
        return 0
    gelesen = timezone.now()
    schluessel = TenantEncryption(organization)
    vorhanden = {str(o.pk): o for o in quelle.objekte(organization.pk, kennungen)}
    im_index = {
        str(k)
        for k in SuchEintrag.objects.filter(organization=organization, art=art, objekt__in=kennungen)
        .exclude(such_encrypted=b"")
        .values_list("objekt", flat=True)
    }
    zeilen: list[Zeile] = []
    for kennung in kennungen:
        objekt = vorhanden.get(kennung)
        if objekt is not None and nur_grabsteine:
            continue
        gebaut = eintrag_bauen(quelle, objekt, dateitext=dateitext) if objekt is not None else None
        if gebaut is None and kennung not in im_index:
            continue  # nie im Index: kein Grabstein nötig
        zeilen.append(_zeile(schluessel, art, kennung, gebaut))
    _schreiben(organization, zeilen, gelesen)
    return len(zeilen)


def aufbauen(
    organization: Any,
    *,
    arten: Iterable[str] | None = None,
    vektoren: bool = True,
    dateitext: str = "einreihen",
    melden: Callable[[str, int], None] | None = None,
) -> dict[str, int]:
    """Index einer Organisation vollständig aufbauen; danach Generation erhöhen (Prozesse laden neu).

    Einträge, die der Aufbau nicht berührt hat (Objekt gelöscht), entfallen; Einträge, die das Abonnement während des
    Aufbaus aus einem jüngeren Stand geschrieben hat, bleiben (``_schreiben``). Ein Objekt, das sich nicht lesen lässt,
    wird übersprungen und protokolliert, statt den Aufbau abzubrechen. ``arten`` begrenzt den Aufbau (dann bleibt alles
    andere unverändert). Dateien: ``einreihen`` (Standard) schreibt zuerst den Namen und reiht die Texterkennung als
    Aufträge in ``ocr`` ein, ``sofort`` liest den Text gleich hier, ``aus`` nur den Namen. Liefert die Zahl der
    Einträge je Art.
    """
    stand, _neu = SuchStand.objects.get_or_create(organization=organization)
    SuchStand.objects.filter(pk=stand.pk).update(aufbau_begonnen=timezone.now())
    beginn = timezone.now()
    schluessel = TenantEncryption(organization)
    gewaehlt = set(arten) if arten is not None else None
    zahlen: dict[str, int] = {}
    dateien: list[str] = []
    for quelle in QUELLEN:
        if gewaehlt is not None and quelle.art not in gewaehlt:
            continue
        zeilen: list[Zeile] = []
        anzahl = 0
        gelesen = timezone.now()
        for objekt in quelle.objekte(organization.pk).iterator(chunk_size=PAKET):
            try:
                gebaut = eintrag_bauen(quelle, objekt, vektoren=vektoren, dateitext=dateitext == "sofort")
            except Exception:  # noqa: BLE001 – ein unlesbares Objekt darf den Aufbau nicht aufhalten
                logger.warning("Suchindex: %s %s beim Aufbau nicht lesbar, übersprungen", quelle.art, objekt.pk)
                continue
            if gebaut is None:
                continue
            if quelle.art in DATEIARTEN and dateitext == "einreihen":
                dateien.append(str(objekt.pk))
            zeilen.append(_zeile(schluessel, quelle.art, str(objekt.pk), gebaut))
            anzahl += 1
            if len(zeilen) >= PAKET:
                _schreiben(organization, zeilen, gelesen)
                zeilen = []
        _schreiben(organization, zeilen, gelesen)
        zahlen[quelle.art] = anzahl
        if melden is not None:
            melden(quelle.art, anzahl)
    alt = SuchEintrag.objects.filter(organization=organization, geaendert__lt=beginn)
    if gewaehlt is not None:
        alt = alt.filter(art__in=gewaehlt)
    alt.delete()
    with transaction.atomic():
        gesperrt = SuchStand.objects.select_for_update().get(pk=stand.pk)
        gesperrt.generation += 1
        gesperrt.aufgebaut = timezone.now()
        gesperrt.save(update_fields=["generation", "aufgebaut"])
    schnappschuss_schreiben(organization)
    if dateien:
        from .auftraege import dateien_einreihen

        dateien_einreihen(organization, dateien)
    return zahlen


def leeren(organization: Any) -> int:
    """Index einer Organisation löschen (Generation erhöht, Prozesse verwerfen ihren Bestand)."""
    SuchSchnappschuss.objects.filter(organization=organization).delete()
    anzahl, _ = SuchEintrag.objects.filter(organization=organization).delete()
    SuchStand.objects.update_or_create(organization=organization, defaults={"aufgebaut": None})
    with transaction.atomic():
        stand = SuchStand.objects.select_for_update().get(organization=organization)
        stand.generation += 1
        stand.save(update_fields=["generation"])
    return int(anzahl)


def grabsteine_aufraeumen(alter: timedelta = timedelta(days=2)) -> int:
    """Grabsteine löschen, die älter sind als ``alter`` (länger hält kein Prozess einen Bestand) und als der
    Schnappschuss ihrer Organisation (sonst käme ein gelöschter Eintrag aus dem Schnappschuss zurück)."""
    grenze = timezone.now() - alter
    staende = dict(SuchSchnappschuss.objects.filter(teil=0).values_list("organization_id", "stand"))
    grabsteine = SuchEintrag.objects.filter(such_encrypted=b"", geaendert__lt=grenze)
    anzahl = 0
    for organization_id in grabsteine.values_list("organization_id", flat=True).distinct():
        bis = grenze
        if organization_id in staende:
            bis = min(grenze, staende[organization_id] - NACHLAUF)
        geloescht, _ = grabsteine.filter(organization_id=organization_id, geaendert__lt=bis).delete()
        anzahl += geloescht
    return anzahl


# --- Laden ------------------------------------------------------------------------------------------------------


@dataclass
class _Geladen:
    generation: int
    stand: datetime | None
    bestand: kern.Bestand
    geladen: float
    benutzt: float
    groesse: int


_SPEICHER: OrderedDict[Any, _Geladen] = OrderedDict()
_SPERRE = threading.Lock()
_LADESPERREN: dict[Any, threading.Lock] = {}


def _grenze_bytes() -> int:
    return int(getattr(settings, "WORK_SUCHE_SPEICHER_MB", 512)) * 1024 * 1024


def _leerlauf() -> float:
    return float(getattr(settings, "WORK_SUCHE_LEERLAUF_MINUTEN", 30)) * 60


def _neu_laden_nach() -> float:
    """Spätestens nach dieser Zeit lädt ein Prozess vollständig neu (Grabsteine, Änderungen ohne Zeitstempel)."""
    return float(getattr(settings, "WORK_SUCHE_NEU_LADEN_MINUTEN", 120)) * 60


def _entschluesseln(
    schluessel: TenantEncryption, daten: bytes | memoryview, art: str, objekt: Any
) -> kern.Eintrag | None:
    try:
        return kern.entpacken(schluessel.decrypt_bytes(daten))
    except UNLESBAR:
        logger.warning("Suchindex: Eintrag %s:%s nicht lesbar (Neuaufbau nötig?)", art, objekt)
        return None


def _aus_zeilen(organization: Any) -> tuple[kern.Bestand, datetime | None, int]:
    """Bestand Eintrag für Eintrag aus den Zeilen; jüngste Änderung und Zahl der Zeilen."""
    schluessel = TenantEncryption(organization)
    bestand = kern.Bestand()
    stand: datetime | None = None
    anzahl = 0
    zeilen = (
        SuchEintrag.objects.filter(organization=organization)
        .exclude(such_encrypted=b"")
        .values_list("art", "objekt", "such_encrypted", "geaendert")
    )
    for art, objekt, daten, geaendert in zeilen.iterator(chunk_size=500):
        anzahl += 1
        e = _entschluesseln(schluessel, daten, art, objekt)
        if e is not None:
            bestand.setzen(e)
        stand = geaendert if stand is None or geaendert > stand else stand
    return bestand, stand, anzahl


def _aus_schnappschuss(organization: Any, generation: int) -> tuple[kern.Bestand, datetime] | None:
    """Bestand aus dem Schnappschuss, wenn einer zur Generation passt und lesbar ist."""
    teile = list(
        SuchSchnappschuss.objects.filter(organization=organization)
        .order_by("teil")
        .values_list("generation", "stand", "daten_encrypted")
    )
    if not teile or any(g != generation for g, _s, _d in teile):
        return None
    schluessel = TenantEncryption(organization)
    try:
        roh = b"".join(schluessel.decrypt_bytes(d) for _g, _s, d in teile)
        return kern.Bestand.aus_schnappschuss(roh), teile[0][1]
    except UNLESBAR:
        logger.warning(
            "Suchindex: Schnappschuss der Organisation %s nicht lesbar; Laden aus den Zeilen", organization.pk
        )
        return None


def _vollstaendig(organization: Any, generation: int) -> tuple[kern.Bestand, datetime | None]:
    """Bestand neu laden: Schnappschuss und Änderungen seit ihm, sonst alle Zeilen. Sind seit dem Schnappschuss
    viele Einträge geändert worden (oder gibt es keinen), wird ein neuer eingereiht."""
    schnapp = _aus_schnappschuss(organization, generation)
    if schnapp is None:
        bestand, stand, anzahl = _aus_zeilen(organization)
    else:
        bestand, stand = schnapp
        geladen = _Geladen(generation, stand, bestand, 0.0, 0.0, 0)
        anzahl = _nachladen(organization, geladen)
        stand = geladen.stand
    if anzahl > SCHNAPPSCHUSS_AB:
        from .auftraege import schnappschuss_einreihen

        schnappschuss_einreihen(organization)
    return bestand, stand


def _nachladen(organization: Any, geladen: _Geladen) -> int:
    """Geänderte Einträge seit ``geladen.stand`` (mit Überlappung) übernehmen; Anzahl der Zeilen."""
    schluessel = TenantEncryption(organization)
    seit = geladen.stand - NACHLAUF if geladen.stand is not None else None
    zeilen = SuchEintrag.objects.filter(organization=organization)
    if seit is not None:
        zeilen = zeilen.filter(geaendert__gte=seit)
    anzahl = 0
    for art, objekt, daten, geaendert in zeilen.values_list("art", "objekt", "such_encrypted", "geaendert"):
        anzahl += 1
        key = kern.schluessel(art, str(objekt))
        if not daten:
            geladen.bestand.entfernen(key)
        else:
            e = _entschluesseln(schluessel, daten, art, objekt)
            if e is not None:
                geladen.bestand.setzen(e)
        geladen.stand = geaendert if geladen.stand is None or geaendert > geladen.stand else geladen.stand
    return anzahl


def schnappschuss_schreiben(organization: Any) -> int:
    """Schnappschuss des Index aus den Zeilen schreiben (ersetzt den bisherigen); Größe in Byte."""
    generation, _juengste = _stand(organization)
    bestand, stand, _anzahl = _aus_zeilen(organization)
    if stand is None:
        SuchSchnappschuss.objects.filter(organization=organization).delete()
        return 0
    roh = bestand.schnappschuss()
    schluessel = TenantEncryption(organization)
    teile = [
        SuchSchnappschuss(
            organization=organization,
            generation=generation,
            teil=nummer,
            stand=stand,
            daten_encrypted=schluessel.encrypt_bytes(roh[anfang : anfang + SCHNAPPSCHUSS_TEIL]),
        )
        for nummer, anfang in enumerate(range(0, len(roh), SCHNAPPSCHUSS_TEIL))
    ]
    with transaction.atomic():
        SuchSchnappschuss.objects.filter(organization=organization).delete()
        SuchSchnappschuss.objects.bulk_create(teile)
    return sum(len(t.daten_encrypted) for t in teile)


def _stand(organization: Any) -> tuple[int, datetime | None]:
    generation = SuchStand.objects.filter(organization=organization).values_list("generation", flat=True).first()
    juengste = SuchEintrag.objects.filter(organization=organization).aggregate(m=Max("geaendert"))["m"]
    return int(generation or 0), juengste


@contextmanager
def gesperrt(organization: Any) -> Iterator[kern.Bestand]:
    """Bestand der Organisation, auf dem Stand der Datenbank, unter der Sperre der Organisation.

    Solange der Block läuft, ändert kein anderer Faden dieses Prozesses den Bestand (Nachladen, Neuladen); gesucht
    wird deshalb innerhalb des Blocks. Gleichzeitige Suchen derselben Organisation laufen nacheinander (je etwa
    10–200 ms), andere Organisationen unabhängig davon.
    """
    generation, juengste = _stand(organization)
    with _SPERRE:
        ladesperre = _LADESPERREN.setdefault(organization.pk, threading.Lock())
    with ladesperre:
        jetzt = time.monotonic()
        with _SPERRE:
            _verwerfen(jetzt)
            geladen = _SPEICHER.get(organization.pk)
        if geladen is None or geladen.generation != generation or jetzt - geladen.geladen > _neu_laden_nach():
            b, stand = _vollstaendig(organization, generation)
            geladen = _Geladen(generation, stand, b, jetzt, jetzt, b.groesse())
        elif juengste is not None and (geladen.stand is None or juengste > geladen.stand):
            _nachladen(organization, geladen)
        geladen.benutzt = jetzt
        with _SPERRE:
            _SPEICHER[organization.pk] = geladen
            _SPEICHER.move_to_end(organization.pk)
            _verwerfen(jetzt)
        yield geladen.bestand


def bestand(organization: Any) -> kern.Bestand:
    """Bestand der Organisation auf dem Stand der Datenbank (ohne Sperre danach; zum Suchen ``gesperrt``)."""
    with gesperrt(organization) as b:
        return b


def _verwerfen(jetzt: float) -> None:
    """Unbenutzte Bestände verwerfen; über der Grenze die am längsten unbenutzten (ohne den zuletzt benutzten)."""
    for key in [k for k, g in _SPEICHER.items() if jetzt - g.benutzt > _leerlauf()]:
        del _SPEICHER[key]
    grenze = _grenze_bytes()
    while len(_SPEICHER) > 1 and sum(g.groesse for g in _SPEICHER.values()) > grenze:
        _SPEICHER.popitem(last=False)


def vergessen(organization_id: Any = None) -> None:
    """Bestand einer Organisation (oder alle) aus dem Speicher dieses Prozesses entfernen (Tests, Verwaltung)."""
    with _SPERRE:
        if organization_id is None:
            _SPEICHER.clear()
        else:
            _SPEICHER.pop(organization_id, None)


def texte(organization: Any, schluessel_liste: Iterable[str]) -> dict[str, str]:
    """Texte zu Schlüsseln (``art:kennung``) für Ausschnitte und Phrasen, entschlüsselt."""
    gesucht: dict[str, str] = {}
    for key in schluessel_liste:
        art, _, kennung = key.partition(":")
        gesucht[kennung] = art
    if not gesucht:
        return {}
    schluessel = TenantEncryption(organization)
    ergebnis: dict[str, str] = {}
    zeilen = SuchEintrag.objects.filter(organization=organization, objekt__in=list(gesucht)).values_list(
        "art", "objekt", "text_encrypted"
    )
    for art, objekt, daten in zeilen:
        if gesucht.get(str(objekt)) != art or not daten:
            continue
        try:
            ergebnis[kern.schluessel(art, str(objekt))] = kern.text_entpacken(schluessel.decrypt_bytes(daten))
        except UNLESBAR:
            logger.warning("Suchindex: Text %s:%s nicht lesbar", art, objekt)
    return ergebnis


def aufgebaut(organization: Any) -> bool:
    """Ist der Index der Organisation einmal vollständig aufgebaut worden?"""
    return SuchStand.objects.filter(organization=organization, aufgebaut__isnull=False).exists()
