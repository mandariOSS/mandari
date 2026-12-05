# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Transparent verschlüsselte Inhaltsfelder (Issue #1695, Schritt 2).

Text- und JSON-Felder bleiben in ihrer Spalte; gespeichert wird statt des Klartexts ein Geheimtext mit Kennzeichen::

    enc:v1:<art>:<mandant>:<Base64url(Nonce ‖ Geheimtext ‖ Tag)>

``art`` ist ``o`` (Organisation, Work) oder ``s`` (Session-Mandant), ``mandant`` dessen Primärschlüssel (UUID als
32 Hexzeichen). Verschlüsselt wird mit AES-256-GCM und dem Mandantenschlüssel; Feld und Mandant gehen als
zusätzliche authentifizierte Daten ein. Ein Geheimtext lässt sich deshalb weder in ein anderes Feld noch zu einem
anderen Mandanten kopieren.

- **Lesen** (``from_db_value``) entschlüsselt beim Laden; auch ``values()``, ``values_list()`` und ``only()``
  liefern Klartext. Werte ohne Kennzeichen sind Altbestand im Klartext und kommen unverändert zurück: Das macht die
  Umstellung abwärtskompatibel.
- **Schreiben** (``pre_save``) verschlüsselt mit dem Mandanten aus ``get_encryption_organization()`` der Instanz.
  Das Attribut der Instanz bleibt Klartext.
- ``QuerySet.update()`` und ``bulk_update()`` laufen nicht über ``pre_save``. Ein Klartext auf diesem Weg wird
  abgewiesen (``KlartextSchreibError``); Code schreibt solche Felder über ``save()``.
- ``filter(feld__icontains=…)`` und ``order_by("feld")`` arbeiten auf dem Geheimtext und sind deshalb sinnlos;
  gefiltert und sortiert wird nach dem Laden. Für Gleichheit gibt es ``blind_index()``.
- Mit ``FELDVERSCHLUESSELUNG = False`` (Rückweg, ``docs/KRYPTOKONZEPT.md``, Abschnitt 1.2) wird wieder Klartext
  geschrieben; gelesen wird weiter beides.

Entpackte Mandantenschlüssel hält jeder Prozess höchstens ``CACHE_SEKUNDEN`` im Speicher, nie im gemeinsamen
Zwischenspeicher. Passt ein Schlüssel nicht, wird einmal neu geladen (Schlüsselwechsel in einem anderen Prozess).
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import json
import logging
import re
import threading
import time
import uuid
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any, ClassVar

from cryptography.exceptions import InvalidTag
from django import forms
from django.apps import apps
from django.conf import settings
from django.core import validators
from django.core.exceptions import FieldDoesNotExist, ValidationError
from django.db import DataError, IntegrityError, connection, models, transaction
from django.dispatch import Signal

from apps.common.encryption import DecryptionError, TenantEncryption, aes_open, aes_seal, decrypt_key

logger = logging.getLogger(__name__)

#: Kennzeichen eines Geheimtexts in einer Text- oder JSON-Spalte
PRAEFIX = "enc:v1:"

#: Art des Mandanten im Geheimtext → Modell
ARTEN: dict[str, str] = {"o": "tenants.Organization", "s": "session.SessionTenant"}
ART_VON_MODELL: dict[str, str] = {modell: art for art, modell in ARTEN.items()}
#: Personenschlüssel aus dem Tresor (Issue #1696): ``enc:v1:p:<Schlüsselkennung>:…``
ART_PERSON = "p"
#: ``person=`` eines Felds, dessen Modell selbst den Personenschlüssel trägt
SELBST = "self"

#: So lange hält ein Prozess einen entpackten Mandantenschlüssel
CACHE_SEKUNDEN = 60

#: Nach einem Wechsel des Mandantenschlüssels (``rotate_encryption``) je Mandant gesendet: ``sender`` ist das
#: Mandantenmodell, ``mandant_pk`` sein Primärschlüssel. Blind-Indizes und verschlüsselte Suchindizes, die aus dem
#: alten Schlüssel abgeleitet sind, bauen sich daraufhin neu auf.
mandantenschluessel_gewechselt = Signal()


class KlartextSchreibError(ValueError):
    """Ein verschlüsseltes Feld sollte über ``update()``/``bulk_update()`` Klartext bekommen."""


@dataclass(frozen=True)
class Geheimtext:
    """Ein gespeicherter Geheimtext: Art und Kennung des Mandanten, Nonce ‖ Geheimtext ‖ Tag."""

    art: str
    ref: str
    daten: bytes

    @classmethod
    def lesen(cls, wert: str) -> Geheimtext | None:
        """``None`` für Klartext; ``DecryptionError`` für einen beschädigten Geheimtext."""
        if not wert.startswith(PRAEFIX):
            return None
        try:
            art, ref, kodiert = wert[len(PRAEFIX) :].split(":", 2)
            daten = base64.urlsafe_b64decode(kodiert.encode("ascii"))
        except (ValueError, UnicodeEncodeError, binascii.Error):
            raise DecryptionError("Geheimtext beschädigt") from None
        if (art not in ARTEN and art != ART_PERSON) or not ref:
            raise DecryptionError("Geheimtext beschädigt")
        return cls(art, ref, daten)

    def text(self) -> str:
        return f"{PRAEFIX}{self.art}:{self.ref}:{base64.urlsafe_b64encode(self.daten).decode('ascii')}"


def ist_geheimtext(wert: Any) -> bool:
    return isinstance(wert, str) and wert.startswith(PRAEFIX)


def mandant_ref(mandant: models.Model) -> tuple[str, str]:
    """(Art, Kennung) eines Mandanten für den Geheimtext."""
    art = ART_VON_MODELL.get(mandant._meta.label)
    if art is None or mandant.pk is None:
        raise ValueError(f"{mandant._meta.label} ist kein gespeicherter Mandant.")
    pk = mandant.pk
    return art, pk.hex if isinstance(pk, uuid.UUID) else str(pk)


def mandant_pk(art: str, ref: str) -> Any:
    """Primärschlüssel aus der Kennung im Geheimtext."""
    modell = apps.get_model(ARTEN[art])
    if isinstance(modell._meta.pk, models.UUIDField):
        return uuid.UUID(hex=ref)
    return ref


def zusatzdaten(feld: str, art: str, ref: str) -> bytes:
    """Zusätzliche authentifizierte Daten: Feld (``app.Modell.feld``) und Mandant."""
    return f"mandari-feld-v1|{feld}|{art}:{ref}".encode()


# --- Schlüssel -------------------------------------------------------------------------------------------------

_cache: dict[tuple[str, str], tuple[float, bytes | None, bytes | None]] = {}
_sperre = threading.Lock()


def _laden(art: str, ref: str) -> tuple[bytes | None, bytes | None]:
    modell = apps.get_model(ARTEN[art])
    zeile = (
        modell._base_manager.filter(pk=mandant_pk(art, ref))
        .values_list("encryption_key", "encryption_key_previous")
        .first()
    )
    if zeile is None:
        return None, None
    schluessel: list[bytes | None] = []
    for eingepackt in zeile:
        if not eingepackt:
            schluessel.append(None)
            continue
        try:
            schluessel.append(decrypt_key(bytes(eingepackt)))
        except InvalidTag:
            logger.error("Mandantenschlüssel nicht lesbar", extra={"art": art, "mandant": ref})
            schluessel.append(None)
    return schluessel[0], schluessel[1]


class Transaktionsspeicher:
    """
    Zwischenspeicher für Werte, die innerhalb einer offenen Transaktion gelesen wurden.

    Ein dort gelesener Schlüssel kann gerade erst entstanden sein; rollt die Transaktion oder ein Sicherungspunkt
    zurück, gäbe es ihn nie. Ein Eintrag gilt deshalb nur, solange der Stapel der ``atomic``-Blöcke, unter dem er
    gelesen wurde, noch offen ist (dieselben Blockobjekte als Anfang des aktuellen Stapels). Nach Ende oder Rollback
    des Blocks wird neu gelesen; andere Anfragen sehen den Eintrag nie. Je Datenbankverbindung (also je Thread).
    """

    ATTRIBUT = "_mandari_transaktionsspeicher"

    def __init__(self, alias: str = "default") -> None:
        self.alias = alias

    def _verbindung(self) -> Any:
        from django.db import connections

        return connections[self.alias]

    def holen(self, schluessel: Any) -> Any:
        verbindung = self._verbindung()
        eintrag = getattr(verbindung, self.ATTRIBUT, {}).get(schluessel)
        if eintrag is None:
            return None
        stapel, wert = eintrag
        aktuell = list(verbindung.atomic_blocks)
        if len(stapel) <= len(aktuell) and all(a is b for a, b in zip(stapel, aktuell, strict=False)):
            return wert
        return None

    def ablegen(self, schluessel: Any, wert: Any) -> None:
        verbindung = self._verbindung()
        speicher = verbindung.__dict__.setdefault(self.ATTRIBUT, {})
        speicher[schluessel] = (tuple(verbindung.atomic_blocks), wert)

    def verwerfen(self, schluessel: Any) -> None:
        getattr(self._verbindung(), self.ATTRIBUT, {}).pop(schluessel, None)

    def leeren(self) -> None:
        getattr(self._verbindung(), self.ATTRIBUT, {}).clear()


_transaktion = Transaktionsspeicher()


def mandantenschluessel(art: str, ref: str, *, neu_laden: bool = False) -> tuple[bytes | None, bytes | None]:
    """
    (aktueller, vorheriger) Mandantenschlüssel: außerhalb von Transaktionen höchstens ``CACHE_SEKUNDEN`` aus dem
    Prozessspeicher, innerhalb einer Transaktion aus dem :class:`Transaktionsspeicher` (nie in den Prozessspeicher, der
    Schlüssel könnte zurückgerollt werden).
    """
    jetzt = time.monotonic()
    if not neu_laden:
        with _sperre:
            eintrag = _cache.get((art, ref))
        if eintrag is not None and jetzt - eintrag[0] < CACHE_SEKUNDEN:
            return eintrag[1], eintrag[2]
        if connection.in_atomic_block:
            lokal = _transaktion.holen((art, ref))
            if lokal is not None:
                return lokal  # type: ignore[no-any-return]
    if neu_laden:
        with _sperre:
            _cache.pop((art, ref), None)  # veralteter Eintrag (Schlüsselwechsel in einem anderen Prozess)
    aktuell, vorher = _laden(art, ref)
    if connection.in_atomic_block:
        _transaktion.ablegen((art, ref), (aktuell, vorher))
    else:
        with _sperre:
            _cache[(art, ref)] = (jetzt, aktuell, vorher)
    return aktuell, vorher


def cache_leeren() -> None:
    """Zwischengespeicherte Mandantenschlüssel verwerfen (Tests, nach einem Schlüsselwechsel)."""
    with _sperre:
        _cache.clear()
        _indexschluessel.clear()
    _transaktion.leeren()


def _schreibschluessel(mandant: models.Model) -> bytes:
    art, ref = mandant_ref(mandant)
    aktuell, _vorher = mandantenschluessel(art, ref)
    if aktuell is None:
        # Noch kein Schlüssel: TenantEncryption legt ihn an, ohne einen bestehenden je zu überschreiben
        aktuell = TenantEncryption(mandant).key
        with _sperre:
            _cache.pop((art, ref), None)
        _transaktion.verwerfen((art, ref))
    return aktuell


# --- Ver- und Entschlüsseln -------------------------------------------------------------------------------------


def verschluesseln(mandant: models.Model, feld: str, klartext: str) -> str:
    """Klartext eines Felds (``app.Modell.feld``) als Geheimtext mit Kennzeichen."""
    art, ref = mandant_ref(mandant)
    daten = aes_seal(_schreibschluessel(mandant), klartext.encode("utf-8"), zusatzdaten(feld, art, ref))
    return Geheimtext(art, ref, daten).text()


def oeffnen(geheim: Geheimtext, feld: str, schluessel: tuple[bytes | None, ...]) -> bytes | None:
    """Klartext-Bytes oder ``None``, wenn keiner der Schlüssel passt."""
    aad = zusatzdaten(feld, geheim.art, geheim.ref)
    for key in schluessel:
        if key is None:
            continue
        try:
            return aes_open(key, geheim.daten, aad)
        except (InvalidTag, ValueError):
            continue
    return None


def entschluesseln(feld: str, gespeichert: str) -> str:
    """
    Gespeicherten Wert lesen: Geheimtext entschlüsseln, Klartext (Altbestand) unverändert.

    Ein Geheimtext unter einem **vernichteten** Personenschlüssel ergibt ``""`` (die Person ist gelöscht). Fehlt ein
    Personenschlüssel ohne Vernichtung, ist das ein Fehler (``DecryptionError``), kein leerer Wert: Sonst überschriebe
    das nächste Speichern einen Wert, dessen Schlüssel nur vorübergehend fehlt.
    """
    geheim = Geheimtext.lesen(gespeichert)
    if geheim is None:
        return gespeichert
    if geheim.art == ART_PERSON:
        return _entschluesseln_person(feld, geheim)
    for neu_laden in (False, True):
        klartext = oeffnen(geheim, feld, mandantenschluessel(geheim.art, geheim.ref, neu_laden=neu_laden))
        if klartext is not None:
            try:
                return klartext.decode("utf-8")
            except UnicodeDecodeError:
                break
    raise DecryptionError(f"{feld}: Wert nicht lesbar (Schlüssel fehlt oder Daten verändert)")


def _kennung(geheim: Geheimtext) -> uuid.UUID:
    try:
        return uuid.UUID(hex=geheim.ref)
    except ValueError:
        raise DecryptionError("Geheimtext beschädigt") from None


class Unlesbar(str):
    """
    Platzhalter für einen Wert, dessen Personenschlüssel gerade nicht zu haben ist (Tresor nicht erreichbar, Schlüssel
    fehlt ohne Vernichtung). Angezeigt wird er leer; beim Speichern schreibt das Feld den gespeicherten Geheimtext
    unverändert zurück. So legt ein Ausfall des Tresors weder Anmeldung noch Listen lahm, und das nächste Speichern
    überschreibt nichts.
    """

    roh: str

    def __new__(cls, roh: str) -> Unlesbar:
        objekt = super().__new__(cls, "")
        objekt.roh = roh
        return objekt


def _entschluesseln_person(feld: str, geheim: Geheimtext) -> str:
    from django.db import DatabaseError

    from apps.tresor import dienst

    kennung = _kennung(geheim)
    try:
        for neu_laden in (False, True):
            schluessel = dienst.schluessel(kennung, neu_laden=neu_laden)
            if schluessel is None:
                continue
            klartext = oeffnen(geheim, feld, (schluessel,))
            if klartext is not None:
                try:
                    return klartext.decode("utf-8")
                except UnicodeDecodeError:
                    break
        if dienst.ist_vernichtet(kennung):
            return ""
    except DatabaseError:
        logger.error("Schlüsseltresor nicht erreichbar", extra={"feld": feld})
        return Unlesbar(geheim.text())
    logger.error("Personenschlüssel fehlt ohne Vernichtung", extra={"feld": feld, "schluessel": str(kennung)})
    return Unlesbar(geheim.text())


class PersonenschluesselFeld(models.UUIDField):  # type: ignore[type-arg]
    """
    Kennung des Personenschlüssels am Inhaber (Konto, Session-Person). ``save()`` schreibt sie nur beim Anlegen; bei
    jedem späteren ``save()`` bleibt der Wert der Datenbank stehen (``SET spalte = spalte``). Eine veraltete Instanz
    kann eine vergebene Kennung so weder mit ``NULL`` überschreiben noch eine vernichtete zurückschreiben. Geändert wird
    sie nur gezielt: vergeben in :func:`personenschluessel_fuer`, geleert beim Vernichten.
    """

    def pre_save(self, model_instance: models.Model, add: bool) -> Any:
        if add:
            return super().pre_save(model_instance, add)
        return models.F(self.attname)


def personenschluessel_fuer(inhaber: models.Model) -> uuid.UUID:
    """
    Kennung des Personenschlüssels eines Inhabers (``accounts.User``, ``session.SessionPerson``); beim ersten Bedarf
    aus dem Vorrat des Tresors vergeben. Ein gespeicherter Inhaber bekommt die Kennung atomar (nie überschreiben);
    ein neuer bekommt sie ins Attribut und speichert sie mit (das Feld steht am Ende des Modells).
    """
    from apps.tresor import dienst

    vorhanden = getattr(inhaber, "personenschluessel", None)
    if vorhanden is not None:
        return vorhanden  # type: ignore[no-any-return]
    kennung = dienst.schluessel_vergeben()
    if inhaber.pk is not None and not inhaber._state.adding:
        manager = type(inhaber)._base_manager
        if not manager.filter(pk=inhaber.pk, personenschluessel__isnull=True).update(personenschluessel=kennung):
            kennung = manager.filter(pk=inhaber.pk).values_list("personenschluessel", flat=True).get()
    inhaber.personenschluessel = kennung  # type: ignore[attr-defined]
    return kennung


def verschluesseln_person(kennung: uuid.UUID, feld: str, klartext: str) -> str:
    """Klartext eines Felds mit dem Personenschlüssel ``kennung`` als Geheimtext mit Kennzeichen."""
    from apps.tresor import dienst

    schluessel = dienst.schluessel(kennung) or dienst.schluessel(kennung, neu_laden=True)
    if schluessel is None:
        raise ValueError(f"{feld}: Personenschlüssel {kennung} fehlt im Tresor (vernichtet?).")
    ref = kennung.hex
    daten = aes_seal(schluessel, klartext.encode("utf-8"), zusatzdaten(feld, ART_PERSON, ref))
    return Geheimtext(ART_PERSON, ref, daten).text()


#: Entpackte Indexschlüssel ohne Mandanten je Zweck (ändern sich nie, auch nicht beim Wechsel des Hauptschlüssels)
_indexschluessel: dict[str, bytes] = {}


def blind_index_plattform(wert: str, *, zweck: str) -> str:
    """
    Blind-Index ohne Mandanten (Issue #1696), etwa für die Anmeldung mit der Adresse eines Kontos: HMAC-SHA-256 mit
    einem zufälligen Schlüssel je Zweck (``common.Indexschluessel``, eingepackt mit dem Hauptschlüssel). Normalisieren
    ist Sache des Aufrufers.
    """
    from django.db import IntegrityError, transaction

    from apps.common.encryption import encrypt_key, generate_key
    from apps.common.models import Indexschluessel

    schluessel = _indexschluessel.get(zweck) or _transaktion.holen(("index", zweck))
    if schluessel is None:
        zeile = Indexschluessel.objects.filter(zweck=zweck).first()
        neu_angelegt = zeile is None
        if zeile is None:
            try:
                with transaction.atomic():
                    zeile = Indexschluessel.objects.create(zweck=zweck, eingepackt=encrypt_key(generate_key()))
            except IntegrityError:
                zeile = Indexschluessel.objects.get(zweck=zweck)  # gleichzeitig angelegt
                neu_angelegt = False
        schluessel = decrypt_key(bytes(zeile.eingepackt))
        if neu_angelegt and transaction.get_connection().in_atomic_block:
            # Erst mit dem Commit gilt er: Rollt die äußere Transaktion zurück, verschwindet die Zeile, und ein
            # prozessweit gemerkter Schlüssel passte zu keinem anderen Prozess mehr
            _transaktion.ablegen(("index", zweck), schluessel)
        else:
            with _sperre:
                _indexschluessel[zweck] = schluessel
    return hmac.new(schluessel, wert.encode("utf-8"), hashlib.sha256).hexdigest()


def blind_index(mandant: models.Model, wert: str, *, zweck: str) -> str:
    """
    Blind-Index für Gleichheit ohne Klartext: HMAC-SHA-256 des Werts mit einem Schlüssel, der zweckgebunden aus dem
    Mandantenschlüssel abgeleitet ist. Normalisieren (etwa ``casefold()``, Leerzeichen) ist Sache des Aufrufers.
    Nach einem Wechsel des Mandantenschlüssels ändern sich alle Indizes (Signal ``mandantenschluessel_gewechselt``).
    """
    abgeleitet = hmac.new(_schreibschluessel(mandant), f"mandari-blindindex-v1|{zweck}".encode(), hashlib.sha256)
    return hmac.new(abgeleitet.digest(), wert.encode("utf-8"), hashlib.sha256).hexdigest()


# --- Felder -------------------------------------------------------------------------------------------------------


def mandant_laut_verzeichnis(instance: models.Model, feld: str) -> models.Model | None:
    """
    Mandant einer Instanz über die Pfade, die das Verzeichnis (``crypto_registry.py``) für ``feld``
    (``app.Modell.feld``) nennt. Für den Modellstand einer Migration (``apps.get_model``, etwa in ``post_migrate``):
    Er kennt die Methoden des Modells nicht, also auch kein ``get_encryption_organization()``.
    """
    from apps.common.crypto_registry import ENCRYPTED_FIELDS, SELF

    for eintrag in ENCRYPTED_FIELDS:
        if eintrag.label != feld:
            continue
        for pfad in eintrag.tenant_paths:
            ziel: Any = instance
            if pfad != SELF:
                for teil in pfad.split("__"):
                    ziel = getattr(ziel, teil, None)
                    if ziel is None:
                        break
            if isinstance(ziel, models.Model):
                return ziel
    return None


class Mandantenbezug:
    """
    Mandant einer Instanz über ``mandanten_pfad`` (Fremdschlüssel, mit ``__`` getrennt, wie im Verzeichnis
    ``crypto_registry.py``). Für Modelle mit verschlüsselten Feldern, die kein eigenes
    ``get_encryption_organization()`` haben.
    """

    mandanten_pfad: ClassVar[str]

    def get_encryption_organization(self) -> Any:
        ziel: Any = self
        for teil in self.mandanten_pfad.split("__"):
            ziel = getattr(ziel, teil, None)
            if ziel is None:
                return None
        return ziel


class EindeutigVerschluesselt:
    """
    Ersatz für ``unique_together`` mit einem verschlüsselten Feld: Der Geheimtext ist bei jedem Speichern anders, die
    Datenbank kann ihn nicht vergleichen. ``eindeutig_verschluesselt`` nennt je Regel ``(bereich, feld)``, etwa
    ``("organization", "name")``; ``bereich`` ist ein Fremdschlüssel.

    - ``save()`` sperrt die Zeile des Bereichs bis zum Ende der Transaktion und weist einen gleichen entschlüsselten
      Wert ab wie zuvor die Datenbank (``IntegrityError``). Zwei gleichzeitige Anfragen legen so nicht doppelt an.
    - ``validate_unique()`` meldet dasselbe in Formularen (etwa im Admin) als Fehler am Feld.

    ``bulk_create()`` und ``QuerySet.update()`` prüfen nicht (wie ``save()`` mit ``update_fields`` ohne die Felder).
    """

    eindeutig_verschluesselt: ClassVar[tuple[tuple[str, str], ...]] = ()

    def _schon_vergeben(self, bereich: str, feld: str) -> bool:
        wert = getattr(self, feld)
        if wert is None or isinstance(wert, Unlesbar):
            return False
        attname = self._meta.get_field(bereich).attname  # type: ignore[attr-defined]
        andere = type(self)._base_manager.filter(**{attname: getattr(self, attname)}).exclude(pk=self.pk)  # type: ignore[attr-defined]
        return bool(pks_mit(andere, feld, [wert]))

    def validate_unique(self, exclude: Any = None) -> None:
        super().validate_unique(exclude=exclude)  # type: ignore[misc]
        fehler: dict[str, list[ValidationError]] = {}
        for bereich, feld in self.eindeutig_verschluesselt:
            if exclude and (bereich in exclude or feld in exclude):
                continue
            if self._schon_vergeben(bereich, feld):
                meldung = self.unique_error_message(type(self), (bereich, feld))  # type: ignore[attr-defined]
                fehler.setdefault(feld, []).append(meldung)
        if fehler:
            raise ValidationError(fehler)

    def save(self, *args: Any, **kwargs: Any) -> None:
        geaendert = kwargs.get("update_fields")
        regeln = [
            (bereich, feld)
            for bereich, feld in self.eindeutig_verschluesselt
            if geaendert is None or {bereich, feld} & set(geaendert)
        ]
        if not regeln:
            super().save(*args, **kwargs)  # type: ignore[misc]
            return
        with transaction.atomic(using=kwargs.get("using")):
            for bereich, feld in regeln:
                fk = self._meta.get_field(bereich)  # type: ignore[attr-defined]
                gesperrt = fk.related_model._base_manager.select_for_update().filter(pk=getattr(self, fk.attname))
                list(gesperrt.values_list("pk", flat=True))
                if self._schon_vergeben(bereich, feld):
                    raise IntegrityError(f"{self._meta.label}: {feld} ist je {bereich} schon vergeben")  # type: ignore[attr-defined]
            super().save(*args, **kwargs)  # type: ignore[misc]


def _schreiben_aktiv() -> bool:
    return bool(getattr(settings, "FELDVERSCHLUESSELUNG", True))


def _ist_ausdruck(wert: Any) -> bool:
    return hasattr(wert, "resolve_expression")


class _VerschluesseltMixin:
    """Gemeinsame Logik der verschlüsselten Text- und JSON-Felder."""

    model: type[models.Model]
    name: str
    attname: str
    #: Weg zum Inhaber des Personenschlüssels (``SELBST`` für das Modell selbst); ``None``: Mandantenschlüssel
    person: str | None = None

    @property
    def feldname(self) -> str:
        return f"{self.model._meta.label}.{self.name}"

    def _inhaber(self, instance: models.Model) -> models.Model:
        assert self.person is not None
        ziel: Any = instance
        if self.person != SELBST:
            for teil in self.person.split("__"):
                ziel = getattr(ziel, teil, None)
                if ziel is None:
                    raise ValueError(f"{self.feldname}: keine Person am Pfad '{self.person}'.")
        return ziel  # type: ignore[no-any-return]

    def verschluesseln_fuer(self, instance: models.Model, klartext: str) -> str:
        """Klartext für dieses Feld der Instanz verschlüsseln: mit dem Personen- oder dem Mandantenschlüssel."""
        if self.person is not None:
            kennung = personenschluessel_fuer(self._inhaber(instance))
            return verschluesseln_person(kennung, self.feldname, klartext)
        return verschluesseln(self._mandant(instance), self.feldname, klartext)

    def _mandant(self, instance: models.Model) -> models.Model:
        hole = getattr(instance, "get_encryption_organization", None)
        mandant: models.Model | None = hole() if callable(hole) else mandant_laut_verzeichnis(instance, self.feldname)
        if mandant is None:
            raise ValueError(f"{self.feldname}: kein Mandant – get_encryption_organization() fehlt oder ist leer.")
        return mandant

    def _schon_verschluesselt(self, wert: Any) -> bool:
        """Ein gültiger Geheimtext dieses Felds (etwa nach ``fuer_massenschreiben``) wird nicht noch einmal verschlüsselt.
        Eingetippter Text mit Kennzeichen lässt sich nicht öffnen und wird wie jeder Text verschlüsselt."""
        if not ist_geheimtext(wert):
            return False
        try:
            entschluesseln(self.feldname, wert)
        except DecryptionError:
            return False
        return True

    def _klartext_abweisen(self, wert: Any) -> None:
        if _schreiben_aktiv():
            raise KlartextSchreibError(
                f"{self.feldname} ist verschlüsselt und wird nur über save() geschrieben, nicht über update() "
                "oder bulk_update()."
            )


class VerschluesseltesTextfeld(_VerschluesseltMixin, models.TextField):  # type: ignore[type-arg]
    """
    Textfeld, das mit dem Mandantenschlüssel verschlüsselt gespeichert wird. Ersetzt ``CharField`` und ``TextField``;
    ``max_length`` gilt weiter für Formulare und ``full_clean()``, nicht für die Spalte (der Geheimtext ist länger).
    ``einzeilig=True`` (frühere ``CharField``) behält im Formular das einzeilige Eingabefeld und lässt beim Speichern
    wie zuvor ``varchar(n)`` höchstens ``max_length`` Zeichen zu (``DataError``): Sonst stünde ein Wert in der
    Datenbank, den der Rückweg auf ``varchar(n)`` still kürzte.
    """

    description = "Text, verschlüsselt mit dem Mandantenschlüssel"

    def __init__(self, *args: Any, einzeilig: bool = False, person: str | None = None, **kwargs: Any) -> None:
        self.einzeilig = einzeilig
        self.person = person
        super().__init__(*args, **kwargs)
        if self.max_length is not None:
            self.validators.append(validators.MaxLengthValidator(self.max_length))

    def deconstruct(self) -> Any:
        name, path, args, kwargs = super().deconstruct()
        if self.einzeilig:
            kwargs["einzeilig"] = True
        if self.person is not None:
            kwargs["person"] = self.person
        return name, path, args, kwargs

    def formfield(self, **kwargs: Any) -> Any:
        if self.einzeilig:
            # Frühere URL- und E-Mail-Felder behalten ihr Formularfeld: „example.org“ wird wie vorher zu
            # „https://example.org“ ergänzt statt abgewiesen, Adressen werden wie vorher bereinigt
            if any(isinstance(pruefung, validators.URLValidator) for pruefung in self.validators):
                kwargs = {"form_class": forms.URLField, "assume_scheme": "https", **kwargs}
            elif any(isinstance(pruefung, validators.EmailValidator) for pruefung in self.validators):
                kwargs = {"form_class": forms.EmailField, **kwargs}
            return models.Field.formfield(self, **{"max_length": self.max_length, **kwargs})
        return super().formfield(**kwargs)

    def from_db_value(self, value: Any, expression: Any, connection: Any) -> Any:
        if value is None or value == "":
            return value
        return entschluesseln(self.feldname, value)

    def pre_save(self, model_instance: models.Model, add: bool) -> Any:
        wert = super().pre_save(model_instance, add)
        if isinstance(wert, Unlesbar):
            return wert.roh  # Personenschlüssel gerade nicht zu haben: gespeicherten Geheimtext behalten
        if wert is None or wert == "" or _ist_ausdruck(wert):
            return wert
        if not _schreiben_aktiv() and not ist_geheimtext(wert):
            self._laenge_pruefen(wert)
            return wert
        if self._schon_verschluesselt(wert):
            return wert
        self._laenge_pruefen(wert)
        return self.verschluesseln_fuer(model_instance, str(wert))

    def _laenge_pruefen(self, wert: Any) -> None:
        """Ein früheres ``CharField`` nimmt wie die alte Spalte höchstens ``max_length`` Zeichen auf (ohne den Wert zu nennen)."""
        laenge = len(str(wert))
        if self.einzeilig and self.max_length is not None and laenge > self.max_length:
            raise DataError(
                f"{self.feldname}: {laenge} Zeichen, höchstens {self.max_length} wie in der früheren Spalte"
            )

    def get_db_prep_save(self, value: Any, connection: Any) -> Any:
        if isinstance(value, str) and value and not ist_geheimtext(value):
            self._klartext_abweisen(value)
        return super().get_db_prep_save(value, connection)


class UnlesbarJSON(dict[str, Any]):
    """Wie :class:`Unlesbar`, für JSON-Felder: leer angezeigt, beim Speichern bleibt der Geheimtext."""

    def __init__(self, roh: str) -> None:
        super().__init__()
        self.roh = roh


class VerschluesseltesJSONFeld(_VerschluesseltMixin, models.JSONField):
    """JSON-Feld, dessen Inhalt als ein verschlüsselter JSON-Text (ein JSON-String) gespeichert wird."""

    description = "JSON, verschlüsselt mit dem Mandantenschlüssel"

    def __init__(self, *args: Any, person: str | None = None, **kwargs: Any) -> None:
        self.person = person
        super().__init__(*args, **kwargs)

    def deconstruct(self) -> Any:
        name, path, args, kwargs = super().deconstruct()
        if self.person is not None:
            kwargs["person"] = self.person
        return name, path, args, kwargs

    def from_db_value(self, value: Any, expression: Any, connection: Any) -> Any:
        python = super().from_db_value(value, expression, connection)
        if ist_geheimtext(python):
            klartext = entschluesseln(self.feldname, python)
            if isinstance(klartext, Unlesbar):
                return UnlesbarJSON(klartext.roh)
            return json.loads(klartext, cls=self.decoder) if klartext else None
        return python

    def pre_save(self, model_instance: models.Model, add: bool) -> Any:
        wert = super().pre_save(model_instance, add)
        if isinstance(wert, UnlesbarJSON):
            return wert.roh  # Personenschlüssel gerade nicht zu haben: gespeicherten Geheimtext behalten
        if wert is None or _ist_ausdruck(wert):
            return wert
        if not _schreiben_aktiv() and not ist_geheimtext(wert):
            return wert
        if self._schon_verschluesselt(wert):
            return wert
        klartext = json.dumps(wert, cls=self.encoder, ensure_ascii=False)
        return self.verschluesseln_fuer(model_instance, klartext)

    def get_db_prep_save(self, value: Any, connection: Any) -> Any:
        if value is not None and not _ist_ausdruck(value) and not ist_geheimtext(value):
            self._klartext_abweisen(value)
        return super().get_db_prep_save(value, connection)


def suchwoerter(suchtext: str) -> list[str]:
    """
    Wörter einer Suche wie in der Admin-Suche von Django (``smart_split``): getrennt an Leerzeichen, in
    Anführungszeichen zusammen; klein geschrieben (``casefold``) für den Vergleich im Speicher.
    """
    from django.utils.text import smart_split, unescape_string_literal

    woerter = []
    for wort in smart_split(suchtext):
        if len(wort) > 1 and wort[0] in "\"'" and wort[-1] == wort[0]:
            wort = unescape_string_literal(wort)
        if wort.strip():
            woerter.append(wort.casefold())
    return woerter


def treffer_im_speicher(
    queryset: models.QuerySet[Any],
    suchtext: str,
    *felder: str,
    grenze: int | None = None,
    je_wort: bool = False,
) -> list[Any]:
    """
    Kennungen der Zeilen, deren (entschlüsselte) Felder ``suchtext`` enthalten, ohne Groß- und Kleinschreibung.

    Ersatz für ``filter(feld__icontains=…)`` auf verschlüsselten Feldern: gelesen wird nur ``pk`` und die genannten
    Felder des schon eingegrenzten Querysets (etwa einer Organisation), verglichen im Speicher. Mit ``grenze`` (Suche
    beim Tippen) endet das Lesen nach so vielen Treffern, in der Reihenfolge des Querysets.

    Mit ``je_wort`` wie die Admin-Suche von Django: Jedes Wort (:func:`suchwoerter`) muss in mindestens einem der Felder
    stehen („Frieda Bürgerverein“ trifft Name „Frieda Bürger“ mit Organisation „Bürgerverein“).
    """
    nadeln = suchwoerter(suchtext) if je_wort else [suchtext.casefold()]
    if not nadeln:
        return []
    zeilen = queryset if grenze else queryset.order_by()
    treffer: list[Any] = []
    for zeile in zeilen.values_list("pk", *felder).iterator(chunk_size=500):
        werte = [str(wert or "").casefold() for wert in zeile[1:]]
        if all(any(nadel in wert for wert in werte) for nadel in nadeln):
            treffer.append(zeile[0])
            if grenze and len(treffer) >= grenze:
                break
    return treffer


#: Lookups, die :func:`filtern` nach dem Entschlüsseln prüft
_VERGLEICHE: dict[str, Any] = {
    "exact": lambda w, x: w == x,
    "iexact": lambda w, x: (w or "").casefold() == (x or "").casefold(),
    "contains": lambda w, x: x in (w or ""),
    "icontains": lambda w, x: (x or "").casefold() in (w or "").casefold(),
    "startswith": lambda w, x: (w or "").startswith(x),
    "istartswith": lambda w, x: (w or "").casefold().startswith((x or "").casefold()),
    "endswith": lambda w, x: (w or "").endswith(x),
    "in": lambda w, x: w in x,
    "regex": lambda w, x: re.search(x, w or "") is not None,
}


def filtern(quelle: Any, **lookups: Any) -> models.QuerySet[Any]:
    """
    ``filter(**lookups)``, auch für verschlüsselte Felder: Bedingungen auf ihnen (``exact``, ``contains``,
    ``startswith``, ``in`` …) prüft die Funktion nach dem Entschlüsseln, alle anderen die Datenbank. Gedacht für Tests,
    Demodaten und kleine, schon eingegrenzte Mengen.

    Ein Weg über einen Fremdschlüssel auf ein verschlüsseltes Feld (``organization__name=…``) ist ein ``ValueError``:
    Die Datenbank fände nichts, still. Stattdessen das Zielmodell eingrenzen und über ``__in`` verknüpfen
    (``organization__in=filtern(SessionOrganization.objects…, name=…)``).
    """
    queryset: models.QuerySet[Any] = quelle.all() if hasattr(quelle, "all") else quelle._default_manager.all()
    modell = queryset.model
    datenbank: dict[str, Any] = {}
    speicher: list[tuple[str, Any, Any]] = []
    for schluessel, wert in lookups.items():
        name, _, art = schluessel.partition("__")
        try:
            feld = modell._meta.get_field(name)
        except Exception:  # noqa: BLE001 - kein Feld dieses Modells: der Datenbank überlassen
            feld = None
        if isinstance(feld, VERSCHLUESSELTE_FELDKLASSEN) and (art or "exact") in _VERGLEICHE:
            speicher.append((name, _VERGLEICHE[art or "exact"], wert))
        elif feld is not None and feld.is_relation and _ueber_fremdschluessel_verschluesselt(modell, schluessel):
            raise ValueError(
                f"filtern({schluessel}=…): Der Weg führt über einen Fremdschlüssel auf ein verschlüsseltes Feld. Erst "
                "das Zielmodell mit filtern() eingrenzen, dann über __in verknüpfen."
            )
        else:
            datenbank[schluessel] = wert
    queryset = queryset.filter(**datenbank)
    if not speicher:
        return queryset
    namen = [name for name, _vergleich, _wert in speicher]
    treffer = [
        zeile[0]
        for zeile in queryset.order_by().values_list("pk", *namen)
        if all(vergleich(zeile[i + 1], wert) for i, (_n, vergleich, wert) in enumerate(speicher))
    ]
    return queryset.filter(pk__in=treffer)


def _ueber_fremdschluessel_verschluesselt(modell: type[models.Model], schluessel: str) -> bool:
    """Erreicht ``schluessel`` (``fk__feld__lookup``) unterwegs ein verschlüsseltes Feld eines anderen Modells?"""
    teile = schluessel.split("__")
    return any(pfad_verschluesselt(modell, "__".join(teile[:n])) for n in range(2, len(teile) + 1))


def mit_adresse[M: models.Model](
    queryset: models.QuerySet[M], adresse: str | None, *, feld: str = "email"
) -> models.QuerySet[M]:
    """
    Zeilen des schon eingegrenzten Querysets (etwa offene Einladungen), deren verschlüsselte Adresse ``adresse`` ist,
    ohne Rand und ohne Beachtung der Groß- und Kleinschreibung (statt ``filter(email__iexact=…)``). Verglichen wird
    nach dem Entschlüsseln; ist ein Mandantenschlüssel nicht lesbar, bricht die Suche mit ``DecryptionError`` ab,
    statt die Zeile still zu übergehen.
    """
    gesucht = (adresse or "").strip().casefold()
    if not gesucht:
        return queryset.none()
    treffer = [
        pk for pk, wert in queryset.order_by().values_list("pk", feld) if str(wert or "").strip().casefold() == gesucht
    ]
    return queryset.filter(pk__in=treffer)


def pks_wo(queryset: models.QuerySet[Any], feld: str, bedingung: Any) -> list[Any]:
    """Kennungen der Zeilen, deren entschlüsseltes ``feld`` die ``bedingung`` erfüllt."""
    return [pk for pk, wert in queryset.order_by().values_list("pk", feld) if bedingung(wert)]


def pks_mit(queryset: models.QuerySet[Any], feld: str, werte: Any) -> list[Any]:
    """Kennungen der Zeilen, deren entschlüsseltes ``feld`` einen der ``werte`` hat (statt ``filter(feld__in=…)``)."""
    menge = set(werte)
    return [pk for pk, wert in queryset.order_by().values_list("pk", feld) if wert in menge]


def erster_mit[M: models.Model](queryset: models.QuerySet[M], feld: str, wert: Any) -> M | None:
    """
    Erste Zeile mit diesem entschlüsselten Wert oder ``None`` (statt ``filter(feld=wert).first()``): in der
    Reihenfolge des Querysets, ohne eine nach Kennung. Bei doppelten Werten also immer dieselbe Zeile.
    """
    geordnet = queryset if queryset.ordered else queryset.order_by("pk")
    for pk, gespeichert in geordnet.values_list("pk", feld):
        if gespeichert == wert:
            return queryset.filter(pk=pk).first()
    return None


def aktualisieren_oder_anlegen[M: models.Model](
    manager: models.Manager[M] | models.QuerySet[M],
    feld: str,
    wert: Any,
    *,
    defaults: dict[str, Any] | None = None,
    **lookup: Any,
) -> tuple[M, bool]:
    """``update_or_create`` mit einem verschlüsselten Feld als Schlüssel (Vergleich nach dem Entschlüsseln)."""
    objekt = erster_mit(manager.filter(**lookup), feld, wert)
    if objekt is None:
        return manager.create(**lookup, **{feld: wert}, **(defaults or {})), True
    for name, neu in (defaults or {}).items():
        setattr(objekt, name, neu)
    objekt.save()
    return objekt, False


def _pfadwert(objekt: Any, pfad: str) -> Any:
    """Wert eines Feldes, auch über Beziehungen (``person__family_name``); fehlt ein Glied, ``None``."""
    for teil in pfad.split("__"):
        if objekt is None:
            return None
        objekt = getattr(objekt, teil)
    return objekt


def sortiert[M: models.Model](objekte: Iterable[M], *felder: str) -> list[M]:
    """
    Nach entschlüsselten Feldern sortiert, ohne Groß- und Kleinschreibung (statt ``order_by(feld)``, das nach dem
    Geheimtext sortierte). Felder auch über Beziehungen (``person__family_name``). Für schon eingegrenzte, kleine
    Mengen: Listen in Formularen, Einstellungen, Gäste.
    """
    return sorted(objekte, key=lambda objekt: tuple(str(_pfadwert(objekt, feld) or "").casefold() for feld in felder))


def auswahl_sortieren(feld: Any, *felder: str) -> None:
    """
    Auswahl eines ``ModelChoiceField`` nach entschlüsselten Feldern sortieren (statt ``order_by``). Geprüft wird die
    Eingabe weiter gegen ``feld.queryset``; erst nach dem Setzen des Querysets aufrufen.
    """
    leer = [("", feld.empty_label)] if getattr(feld, "empty_label", None) is not None else []
    feld.choices = [*leer, *((o.pk, feld.label_from_instance(o)) for o in sortiert(feld.queryset, *felder))]


def fuer_massenschreiben(objekte: Any, felder: Any) -> None:
    """
    Verschlüsselte Felder vor ``bulk_update()`` verschlüsseln (``bulk_update`` ruft ``pre_save`` nicht auf). Danach
    tragen die Instanzen den Geheimtext im Attribut; sie sind nur noch zum Schreiben gedacht.
    """
    for objekt in objekte:
        for name in felder:
            feld = objekt._meta.get_field(name)
            if isinstance(feld, VERSCHLUESSELTE_FELDKLASSEN):
                setattr(objekt, feld.attname, feld.pre_save(objekt, False))


def fuer_update(objekt: models.Model, werte: dict[str, Any]) -> dict[str, Any]:
    """
    Werte für ``QuerySet.update()`` auf der Zeile von ``objekt``: verschlüsselte Felder als Geheimtext (``update`` ruft
    ``pre_save`` nicht auf). Die Instanz trägt danach die neuen Werte im Klartext.
    """
    ergebnis = dict(werte)
    for name, wert in werte.items():
        feld = objekt._meta.get_field(name)
        if isinstance(feld, VERSCHLUESSELTE_FELDKLASSEN):
            setattr(objekt, feld.attname, wert)
            ergebnis[name] = feld.pre_save(objekt, False)
    return ergebnis


def pfad_verschluesselt(model: type[models.Model], pfad: str) -> bool:
    """Endet ``pfad`` (``feld``, ``-feld`` oder ``fk__feld``) auf einem verschlüsselten Feld?"""
    ziel: Any = model
    teile = pfad.lstrip("-").split("__")
    for nummer, teil in enumerate(teile):
        try:
            feld = ziel._meta.get_field(teil)
        except FieldDoesNotExist:
            return False
        if nummer == len(teile) - 1:
            return isinstance(feld, VERSCHLUESSELTE_FELDKLASSEN)
        if not feld.is_relation or feld.related_model is None:
            return False
        ziel = feld.related_model
    return False


VERSCHLUESSELTE_FELDKLASSEN: tuple[type[models.Field[Any, Any]], ...] = (
    VerschluesseltesTextfeld,
    VerschluesseltesJSONFeld,
)
