# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Fachlogik des Schlüsseldienstes (Issue #1697): prüft Form und Grenzen, speichert, liefert aus.

Der Server prüft nur die Form der Matrix-Nutzlasten (Kennungen der eigenen Identität, Typen, Größen) und die
Mandantengrenze. Signaturen prüft er nicht: Das tun die Geräte selbst (``matrix-sdk-crypto``), denn ein Server, der
prüft, könnte ebenso gut fälschen. Teilnehmen dürfen aktive Mitgliedschaften (keine Gäste) mit einem der Rechte aus
``RECHTE_GRUPPE``, solange die Organisation die Verschlüsselung eingeschaltet hat; nur sie erscheinen in Abfragen
und erhalten Nachrichten.

Fehler melden die Funktionen als ``E2EError`` mit festem Satz (nie mit Werten aus der Nutzlast); die Befehle machen
daraus 422 bzw. 409.
"""

from __future__ import annotations

import json
import re
import uuid
from collections.abc import Iterable, Mapping
from typing import Any, Final

from django.db import transaction
from django.db.models import Count, Max

from .models import (
    E2EAenderung,
    E2EEinmalschluessel,
    E2EGeraet,
    E2EGeraeteNachricht,
    E2ERaum,
    E2ESicherung,
    E2ESicherungsSitzung,
    E2ESignierschluessel,
    E2ETresor,
    matrix_kennung,
    mitgliedschaft_aus,
    raum_kennung,
)

#: Zur Gruppe gehört, wer eines dieser Rechte hat: Kommentare an Aufgaben, an Dokumenten (Anträgen) und die
#: Diskussion der Sitzungsvorbereitung. Gäste und Mitglieder anderer Organisationen gehören nicht dazu.
RECHTE_GRUPPE: Final[tuple[str, ...]] = ("tasks.view", "motions.view", "meetings.prepare")
#: Verfahren der Gruppe und der Sicherung (so speichert sie die Bibliothek)
MEGOLM: Final = "m.megolm.v1.aes-sha2"
SICHERUNG_VERFAHREN: Final = "m.megolm_backup.v1.curve25519-aes-sha2"
#: Sicherung, die nur eingehüllte Sitzungen enthält (Issue #1940): Um das Paket der Bibliothek liegt eine zweite Hülle
#: aus AES-256-GCM, deren Schlüssel der Browser aus der Wiederherstellungs-Passphrase ableitet (``frontend/e2e/huelle.ts``)
SICHERUNG_HUELLE: Final = "de.mandari.megolm_backup.v1.a256gcm.curve25519-aes-sha2"
#: Kennzeichen und Felder der Hülle am Paket (``session_data``)
HUELLE: Final = "A256GCM"
HUELLE_FELDER: Final = {"huelle": str, "v": int, "iv": str, "ciphertext": str}
#: Algorithmus der Einmalschlüssel
EINMAL: Final = "signed_curve25519"
#: Nachrichten an Geräte, die der Server annimmt: Olm-Chiffrat, Verifizierung ohne Geheimnis, zurückgehaltene Schlüssel
NACHRICHTENARTEN: Final[frozenset[str]] = frozenset(
    {
        "m.room.encrypted",
        "m.room_key.withheld",
        "m.room_key_request",
        "m.secret.request",
        "m.key.verification.request",
        "m.key.verification.ready",
        "m.key.verification.start",
        "m.key.verification.accept",
        "m.key.verification.key",
        "m.key.verification.mac",
        "m.key.verification.cancel",
        "m.key.verification.done",
    }
)

#: Grenzen (Zeichen bzw. Anzahl)
MAX_GERAETESCHLUESSEL: Final = 8_000
MAX_EINMALSCHLUESSEL_JE_AUFRUF: Final = 100
MAX_EINMALSCHLUESSEL_JE_GERAET: Final = 200
MAX_GERAETE: Final = 20
MAX_NACHRICHT: Final = 65_536
MAX_EMPFAENGER: Final = 2_000
MAX_ABHOLEN: Final = 200
MAX_SITZUNG: Final = 16_384
#: Mit der zusätzlichen Hülle (Issue #1940): Base64 vergrößert das Paket um ein Drittel, dazu kommen die Felder der
#: Hülle. Was ohne Hülle angenommen wurde, passt eingehüllt hinein; sonst ließe sich eine Sicherung nie umstellen.
MAX_SITZUNG_HUELLE: Final = 24_576
MAX_SITZUNGEN_JE_AUFRUF: Final = 500
MAX_TRESOR: Final = 16_384
#: Wartende Nachrichten je Gerät; darüber nimmt der Server keine weiteren an (sonst ließe sich ein Postfach fluten)
MAX_WARTEND: Final = 1_000
#: Summe aller Nachrichten eines Aufrufs nach dem Verteilen auf die Geräte (Zeichen)
MAX_VERTEILT: Final = 4_000_000
#: Gesicherte Sitzungen je Sicherung
MAX_SITZUNGEN_GESAMT: Final = 50_000
#: Ein Schlüssel samt aller Signaturen (Geräte, Hauptschlüssel mit Bestätigungen der Mitglieder)
MAX_SIGNIERT: Final = 32_000
#: Signaturschlüssel je Unterzeichner an einem Schlüssel (Gerät, Selbst-Signierschlüssel, Nutzer-Signierschlüssel …)
MAX_SIGNATUREN_JE_UNTERZEICHNER: Final = 8
#: Nicht abgeholte Nachrichten und Einträge der Schlüsseländerungen verfallen nach so vielen Tagen
AUFBEWAHRUNG_NACHRICHTEN_TAGE: Final = 30
AUFBEWAHRUNG_AENDERUNGEN_TAGE: Final = 90
#: Frühere Sicherung und früherer Tresor bleiben nach einem Neueinrichten so viele Tage (oder bis die Person verwirft)
AUFBEWAHRUNG_VORHER_TAGE: Final = 30
MAX_KOMMENTAR: Final = 65_536
#: Gerätekennung: wie Matrix großgeschrieben und kurz, damit sie nie Freitext ist
GERAET_RE: Final = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
SCHLUESSEL_ID_RE: Final = re.compile(r"^[A-Za-z0-9_+./:=-]{1,100}$")

#: Feste Sätze
NICHT_AKTIV: Final = "Die Organisation hat die Ende-zu-Ende-Verschlüsselung nicht eingeschaltet."
KEIN_TEILNEHMER: Final = "Diese Mitgliedschaft nimmt nicht an der Ende-zu-Ende-Verschlüsselung teil."
UNGUELTIG: Final = "Die Angaben haben nicht das erwartete Format."
ZU_GROSS: Final = "Die Angaben sind zu groß."
GERAET_UNBEKANNT: Final = "Das Gerät ist nicht bekannt."
ZU_VIELE_GERAETE: Final = "Zu viele Geräte; bitte zuerst ein altes Gerät entfernen."
FREMDE_KENNUNG: Final = "Die Angaben nennen eine andere Identität oder ein anderes Gerät."
EMPFAENGER_UNBEKANNT: Final = "Mindestens ein Empfänger nimmt nicht an der Ende-zu-Ende-Verschlüsselung teil."
SICHERUNG_UNBEKANNT: Final = "Die Version der Schlüsselsicherung ist nicht (mehr) aktuell."
HUELLE_NOETIG: Final = (
    "Diese Schlüsselsicherung nimmt nur eingehüllte Sitzungen an. Bitte geben Sie auf der Seite "
    "„Ende-zu-Ende-Verschlüsselung“ einmal Ihre Wiederherstellungs-Passphrase ein."
)
HUELLE_OFFEN: Final = "In der Schlüsselsicherung liegen noch Sitzungen ohne Hülle."
POSTFACH_VOLL: Final = "Ein Gerät hat zu viele nicht abgeholte Nachrichten; bitte später erneut versuchen."
PASSWORT_NOETIG: Final = "Zum Ersetzen Ihrer bestehenden Schlüssel bestätigen Sie bitte mit Ihrem Passwort."
PASSWORT_FALSCH: Final = "Das Passwort stimmt nicht."
IDENTITAET_UNVOLLSTAENDIG: Final = (
    "Ein neuer Hauptschlüssel braucht im selben Aufruf auch den Selbst- und den Nutzer-Signierschlüssel."
)


class E2EError(Exception):
    """Fachliche Ablehnung mit festem Satz; ``status`` 422 (Form) oder 409 (Zustand)."""

    def __init__(self, satz: str, status: int = 422, art: str = "unzulaessig") -> None:
        super().__init__(satz)
        self.satz = satz
        self.status = status
        self.art = art


# =============================================================================
# Schalter und Gruppe
# =============================================================================


def ist_aktiv(organization: Any) -> bool:
    """Verschlüsselt die Organisation Kommentare Ende-zu-Ende?"""
    return E2ERaum.objects.filter(organization=organization, aktiv=True).exists()


def setze_aktiv(organization: Any, aktiv: bool) -> E2ERaum:
    """Schalter setzen (Befehl ``work.organization.configure_encryption``)."""
    raum, _neu = E2ERaum.objects.select_for_update().get_or_create(organization=organization)
    if raum.aktiv != aktiv:
        raum.aktiv = aktiv
        raum.save(update_fields=["aktiv", "geaendert_am"])
    return raum


def darf_teilnehmen(membership: Any) -> bool:
    """Aktive Mitgliedschaft (kein Gast) mit einem der Rechte aus ``RECHTE_GRUPPE``."""
    return bool(
        membership is not None
        and membership.is_active
        and not membership.is_guest
        and any(membership.has_permission(recht) for recht in RECHTE_GRUPPE)
    )


def teilnehmer(organization: Any) -> list[Any]:
    """Alle Mitgliedschaften der Gruppe, sortiert nach Kennung (die Liste „Wer mitlesen kann“)."""
    from apps.tenants.models import Membership

    kandidaten = (
        Membership.objects.filter(organization=organization, is_active=True, user__is_active=True)
        .select_related("user")
        .prefetch_related("roles__permissions", "individual_permissions", "denied_permissions")
        .order_by("id")
    )
    return [m for m in kandidaten if darf_teilnehmen(m)]


def teilnehmer_nach_kennung(organization: Any) -> dict[str, Any]:
    return {matrix_kennung(m.pk): m for m in teilnehmer(organization)}


def hat_identitaet(membership: Any) -> bool:
    """Hat die Mitgliedschaft schon eine Identität (Cross-Signing-Hauptschlüssel)?"""
    return E2ESignierschluessel.objects.filter(membership=membership, art="master").exists()


def pruefe_teilnahme(organization: Any, membership: Any, *, auch_wenn_aus: bool = False) -> None:
    """
    Organisation eingeschaltet und Mitgliedschaft in der Gruppe, sonst 409. ``auch_wenn_aus``: Wer schon eine
    Identität hat, darf auch nach dem Ausschalten Schlüssel austauschen und wiederherstellen, damit früher
    verschlüsselte Kommentare lesbar bleiben; neu einrichten und neu kommentieren geht nur eingeschaltet.
    """
    if not auch_wenn_aus and not ist_aktiv(organization):
        raise E2EError(NICHT_AKTIV, 409, "nicht-eingeschaltet")
    if not darf_teilnehmen(membership):
        raise E2EError(KEIN_TEILNEHMER, 409, "keine-teilnahme")


# =============================================================================
# Hilfen
# =============================================================================


def json_aus(text: str, grenze: int) -> dict[str, Any]:
    """JSON-Objekt aus dem Text eines Befehls; zu groß, kein Objekt oder kaputt: 422."""
    if not isinstance(text, str):
        raise E2EError(UNGUELTIG)
    if len(text) > grenze:
        raise E2EError(ZU_GROSS)
    try:
        wert = json.loads(text)
    except ValueError:
        raise E2EError(UNGUELTIG) from None
    if not isinstance(wert, dict):
        raise E2EError(UNGUELTIG)
    return wert


def _groesse(wert: Any) -> int:
    return len(json.dumps(wert, separators=(",", ":"), ensure_ascii=False))


def _objekt(wert: Any) -> dict[str, Any]:
    if not isinstance(wert, dict):
        raise E2EError(UNGUELTIG)
    return wert


def pruefe_geraet_id(device_id: Any) -> str:
    if not isinstance(device_id, str) or not GERAET_RE.match(device_id):
        raise E2EError(UNGUELTIG)
    return device_id


def _schluessel_id(wert: Any) -> str:
    if not isinstance(wert, str) or not SCHLUESSEL_ID_RE.match(wert):
        raise E2EError(UNGUELTIG)
    return wert


def sperre(membership: Any) -> None:
    """Mitgliedschaft bis zum Ende der Transaktion sperren: Geräte und Sicherungen entstehen nacheinander."""
    _sperre(membership.pk)


def _sperre(membership_id: Any) -> None:
    from apps.tenants.models import Membership

    Membership.objects.select_for_update().filter(pk=membership_id).first()


def pruefe_passwort(membership: Any, passwort: str | None) -> None:
    """Bestehende Schlüssel ersetzt nur, wer das Passwort des Kontos kennt (wie eine erneute Anmeldung)."""
    if not passwort:
        raise E2EError(PASSWORT_NOETIG, 403, "passwort-noetig")
    if not membership.user.check_password(passwort):
        raise E2EError(PASSWORT_FALSCH, 403, "passwort-falsch")


def sicherheitshinweis(membership: Any, titel: str, text: str) -> None:
    """Hinweis auf der Sicherheitsseite des Kontos und per Mail (neues Gerät, neue Identität)."""
    from apps.accounts import security_notifications

    security_notifications.notify(membership.user, security_notifications.DEVICE_ADDED, titel, text, mail=True)


def eigenes_geraet(membership: Any, device_id: str, *, sperren: bool = False) -> E2EGeraet:
    abfrage = E2EGeraet.objects.filter(membership=membership, device_id=pruefe_geraet_id(device_id))
    if sperren:
        abfrage = abfrage.select_for_update()
    geraet = abfrage.first()
    if geraet is None:
        raise E2EError(GERAET_UNBEKANNT, 404, "nicht-gefunden")
    return geraet


def aenderung_melden(organization: Any, kennung: str, art: str = "changed") -> None:
    """
    Schlüssel einer Identität haben sich geändert: Die übrigen Geräte fragen neu ab (``device_lists``). Die Zeile des
    Schalters bleibt dabei bis zum Commit gesperrt: So werden die Nummern in der Reihenfolge festgeschrieben, in der
    sie vergeben wurden, und ein Gerät, das bis zu einer Nummer abgefragt hat, verpasst keine kleinere.
    """
    from datetime import timedelta

    from django.utils import timezone

    E2ERaum.objects.select_for_update().get_or_create(organization=organization)
    E2EAenderung.objects.create(organization=organization, kennung=kennung, art=art)
    grenze = timezone.now() - timedelta(days=AUFBEWAHRUNG_AENDERUNGEN_TAGE)
    E2EAenderung.objects.filter(organization=organization, angelegt_am__lt=grenze).delete()


def _signaturen_zusammenfuehren(ziel: dict[str, Any], neu: Mapping[str, Any], unterzeichner: str) -> None:
    """Signaturen von ``unterzeichner`` in ``ziel["signatures"]`` übernehmen (andere bleiben unverändert)."""
    signaturen = _objekt(neu.get("signatures", {})).get(unterzeichner)
    if signaturen is None:
        raise E2EError(FREMDE_KENNUNG)
    eigene = _objekt(signaturen)
    for key_id, signatur in eigene.items():
        _schluessel_id(key_id)
        if not isinstance(signatur, str) or len(signatur) > 200:
            raise E2EError(UNGUELTIG)
    # Zusammenführen: Ein Gerät signiert sich selbst, der Selbst-Signierschlüssel derselben Identität signiert es dazu.
    # Je Unterzeichner höchstens MAX_SIGNATUREN_JE_UNTERZEICHNER Schlüssel, damit niemand fremde Schlüssel aufbläht.
    zusammen = {**(ziel.setdefault("signatures", {}).get(unterzeichner) or {}), **eigene}
    if len(zusammen) > MAX_SIGNATUREN_JE_UNTERZEICHNER:
        raise E2EError(ZU_GROSS)
    ziel["signatures"][unterzeichner] = zusammen
    if _groesse(ziel) > MAX_SIGNIERT:
        raise E2EError(ZU_GROSS)


# =============================================================================
# Geräte und Einmalschlüssel
# =============================================================================


@transaction.atomic
def schluessel_hochladen(
    organization: Any, membership: Any, device_id: str, nutzlast: Mapping[str, Any], bezeichnung: str = ""
) -> dict[str, Any]:
    """
    ``keys/upload``: Geräteschlüssel (anlegen oder ersetzen), Einmal- und Ersatzschlüssel. Liefert die Zahl freier
    Einmalschlüssel je Algorithmus (``one_time_key_counts``) für die Antwort an die Bibliothek.
    """
    kennung = matrix_kennung(membership.pk)
    pruefe_geraet_id(device_id)
    sperre(membership)
    geraet = E2EGeraet.objects.select_for_update().filter(membership=membership, device_id=device_id).first()
    neu = geraet is None
    device_keys = nutzlast.get("device_keys")
    if device_keys is not None:
        device_keys = _objekt(device_keys)
        if device_keys.get("user_id") != kennung or device_keys.get("device_id") != device_id:
            raise E2EError(FREMDE_KENNUNG)
        if _groesse(device_keys) > MAX_GERAETESCHLUESSEL or not isinstance(device_keys.get("keys"), dict):
            raise E2EError(UNGUELTIG)
        if geraet is None:
            if E2EGeraet.objects.filter(membership=membership).count() >= MAX_GERAETE:
                raise E2EError(ZU_VIELE_GERAETE, 409, "zu-viele-geraete")
            geraet = E2EGeraet(organization=organization, membership=membership, device_id=device_id)
        else:
            # Signaturen anderer Schlüssel (etwa des Selbst-Signierschlüssels) bleiben beim Ersetzen erhalten
            for unterzeichner, signaturen in (geraet.schluessel.get("signatures") or {}).items():
                if unterzeichner == kennung:
                    device_keys.setdefault("signatures", {}).setdefault(unterzeichner, {})
                    for key_id, signatur in signaturen.items():
                        device_keys["signatures"][unterzeichner].setdefault(key_id, signatur)
        geraet.schluessel = device_keys
        geraet.bezeichnung = (bezeichnung or geraet.bezeichnung or "")[:100]
        geraet.save()
        aenderung_melden(organization, kennung)
        if neu:
            sicherheitshinweis(
                membership,
                "Neues Gerät für verschlüsselte Kommentare",
                f"In {organization.name} liest ab jetzt ein weiteres Gerät Ihre Ende-zu-Ende verschlüsselten Kommentare "
                f"({geraet.bezeichnung or geraet.device_id}). Waren Sie das nicht, entfernen Sie es auf der Seite "
                "„Ende-zu-Ende-Verschlüsselung“ und ändern Sie Ihr Passwort.",
            )
    if geraet is None:
        raise E2EError(GERAET_UNBEKANNT, 404, "nicht-gefunden")

    einmal = _objekt(nutzlast.get("one_time_keys") or {})
    if len(einmal) > MAX_EINMALSCHLUESSEL_JE_AUFRUF:
        raise E2EError(ZU_GROSS)
    vorhanden = geraet.einmalschluessel.filter(ersatz=False).count()
    if vorhanden + len(einmal) > MAX_EINMALSCHLUESSEL_JE_GERAET:
        raise E2EError(ZU_GROSS)
    for key_id, schluessel in einmal.items():
        _schluessel_id(key_id)
        if _groesse(schluessel) > 1_000:
            raise E2EError(ZU_GROSS)
        E2EEinmalschluessel.objects.get_or_create(
            geraet=geraet, key_id=key_id, ersatz=False, defaults={"schluessel": schluessel}
        )

    ersatz = _objekt(nutzlast.get("fallback_keys") or {})
    if len(ersatz) > 5:
        raise E2EError(ZU_GROSS)
    for key_id, schluessel in ersatz.items():
        _schluessel_id(key_id)
        if _groesse(schluessel) > 1_000:
            raise E2EError(ZU_GROSS)
        algorithmus = key_id.split(":", 1)[0]
        # Ein neuer Ersatzschlüssel ersetzt den bisherigen desselben Algorithmus
        geraet.einmalschluessel.filter(ersatz=True, key_id__startswith=f"{algorithmus}:").exclude(
            key_id=key_id
        ).delete()
        E2EEinmalschluessel.objects.update_or_create(
            geraet=geraet, key_id=key_id, ersatz=True, defaults={"schluessel": schluessel, "benutzt": False}
        )
    geraet.save(update_fields=["zuletzt_am"])
    return {"one_time_key_counts": einmalschluessel_zaehlen(geraet)}


def einmalschluessel_zaehlen(geraet: E2EGeraet) -> dict[str, int]:
    zahlen: dict[str, int] = {}
    for key_id in geraet.einmalschluessel.filter(ersatz=False).values_list("key_id", flat=True):
        algorithmus = key_id.split(":", 1)[0]
        zahlen[algorithmus] = zahlen.get(algorithmus, 0) + 1
    zahlen.setdefault(EINMAL, 0)
    return zahlen


def freie_ersatzschluessel(geraet: E2EGeraet) -> list[str]:
    return sorted(
        {
            k.split(":", 1)[0]
            for k in geraet.einmalschluessel.filter(ersatz=True, benutzt=False).values_list("key_id", flat=True)
        }
    )


@transaction.atomic
def geraet_entfernen(organization: Any, membership: Any, device_id: str) -> None:
    """Eigenes Gerät entfernen: Schlüssel und wartende Nachrichten fallen weg, die übrigen Geräte fragen neu ab."""
    geraet = eigenes_geraet(membership, device_id, sperren=True)
    geraet.delete()
    aenderung_melden(organization, matrix_kennung(membership.pk))


@transaction.atomic
def einmalschluessel_abholen(organization: Any, anfrage: Mapping[str, Any]) -> dict[str, Any]:
    """
    ``keys/claim``: je angefragtem Gerät einen Einmalschlüssel (verbraucht) oder, wenn keiner mehr da ist, den
    Ersatzschlüssel. Nur Geräte der Gruppe dieser Organisation.
    """
    gruppe = teilnehmer_nach_kennung(organization)
    gefragt = _objekt(anfrage.get("one_time_keys") or {})
    if sum(len(_objekt(geraete)) for geraete in gefragt.values()) > MAX_EMPFAENGER:
        raise E2EError(ZU_GROSS)
    ergebnis: dict[str, dict[str, Any]] = {}
    for kennung, geraete in gefragt.items():
        mitglied = gruppe.get(kennung)
        if mitglied is None:
            continue
        for device_id, algorithmus in _objekt(geraete).items():
            if not isinstance(algorithmus, str) or algorithmus != EINMAL:
                continue
            geraet = E2EGeraet.objects.filter(membership=mitglied, device_id=device_id).first()
            if geraet is None:
                continue
            schluessel = (
                E2EEinmalschluessel.objects.select_for_update(skip_locked=True)
                .filter(geraet=geraet, ersatz=False, key_id__startswith=f"{algorithmus}:")
                .order_by("angelegt_am", "key_id")
                .first()
            )
            if schluessel is not None:
                schluessel.delete()
            else:
                schluessel = (
                    E2EEinmalschluessel.objects.select_for_update()
                    .filter(geraet=geraet, ersatz=True, key_id__startswith=f"{algorithmus}:")
                    .first()
                )
                if schluessel is None:
                    continue
                schluessel.benutzt = True
                schluessel.save(update_fields=["benutzt"])
            ergebnis.setdefault(kennung, {})[device_id] = {schluessel.key_id: schluessel.schluessel}
    return {"one_time_keys": ergebnis, "failures": {}}


# =============================================================================
# Cross-Signing
# =============================================================================


def _pruefe_identitaet_ganz(membership: Any, nutzlast: Mapping[str, Any]) -> None:
    """
    Ein anderer Hauptschlüssel ist eine neue Identität. Selbst- und Nutzer-Signierschlüssel hat der bisherige
    beglaubigt, sie gelten dann nicht mehr und müssen im selben Aufruf mitkommen. Damit hat jede neue Identität
    auch neue Zeilen für diese beiden Schlüssel, und an ihnen erkennt ``tresor_veraltet`` den Wechsel.
    """
    neu = nutzlast.get("master_key")
    if neu is None:
        return
    bisher = E2ESignierschluessel.objects.filter(membership=membership, art="master").first()
    if bisher is not None and _objekt(neu).get("keys") == bisher.schluessel.get("keys"):
        return
    if nutzlast.get("self_signing_key") is None or nutzlast.get("user_signing_key") is None:
        raise E2EError(IDENTITAET_UNVOLLSTAENDIG)


@transaction.atomic
def signierschluessel_hochladen(
    organization: Any, membership: Any, nutzlast: Mapping[str, Any], passwort: str | None = None
) -> None:
    """
    ``keys/device_signing/upload``: öffentliche Cross-Signing-Schlüssel der eigenen Identität. Eine bestehende
    Identität ersetzt nur, wer das Passwort bestätigt; die Person erfährt es per Mail.
    """
    kennung = matrix_kennung(membership.pk)
    sperre(membership)
    ersetzt = hat_identitaet(membership)
    if ersetzt:
        pruefe_passwort(membership, passwort)
        _pruefe_identitaet_ganz(membership, nutzlast)
    for art, feld in (
        ("master", "master_key"),
        ("self_signing", "self_signing_key"),
        ("user_signing", "user_signing_key"),
    ):
        wert = nutzlast.get(feld)
        if wert is None:
            continue
        schluessel = _objekt(wert)
        if schluessel.get("user_id") != kennung or not isinstance(schluessel.get("keys"), dict):
            raise E2EError(FREMDE_KENNUNG)
        if _groesse(schluessel) > 4_000:
            raise E2EError(ZU_GROSS)
        E2ESignierschluessel.objects.update_or_create(
            membership=membership, art=art, defaults={"organization": organization, "schluessel": schluessel}
        )
    aenderung_melden(organization, kennung)
    if ersetzt:
        sicherheitshinweis(
            membership,
            "Neue Identität für verschlüsselte Kommentare",
            f"Für {organization.name} haben Sie eine neue Identität angelegt. Mitglieder, die Sie bestätigt hatten, "
            "bestätigen Sie neu. Waren Sie das nicht, ändern Sie sofort Ihr Passwort.",
        )


@transaction.atomic
def signaturen_hochladen(organization: Any, membership: Any, nutzlast: Mapping[str, Any]) -> dict[str, Any]:
    """
    ``keys/signatures/upload``: Signaturen der eigenen Identität an eigenen Geräten, am eigenen Hauptschlüssel oder am
    Hauptschlüssel eines anderen Mitglieds der Gruppe (Bestätigung einer fremden Identität). Gespeichert werden nur
    Signaturen, die die eigene Identität geleistet hat.
    """
    kennung = matrix_kennung(membership.pk)
    gruppe = teilnehmer_nach_kennung(organization)
    for ziel_kennung, objekte in _objekt(nutzlast).items():
        ziel = gruppe.get(ziel_kennung)
        if ziel is None:
            raise E2EError(EMPFAENGER_UNBEKANNT, 409, "keine-teilnahme")
        for key_id, objekt in _objekt(objekte).items():
            objekt = _objekt(objekt)
            if _groesse(objekt) > 8_000:
                raise E2EError(ZU_GROSS)
            if ziel_kennung == kennung:
                geraet = E2EGeraet.objects.select_for_update().filter(membership=membership, device_id=key_id).first()
                if geraet is not None:
                    schluessel = dict(geraet.schluessel)
                    _signaturen_zusammenfuehren(schluessel, objekt, kennung)
                    geraet.schluessel = schluessel
                    geraet.save(update_fields=["schluessel", "zuletzt_am"])
                    continue
            haupt = E2ESignierschluessel.objects.select_for_update().filter(membership=ziel, art="master").first()
            if haupt is None or key_id not in {k.split(":", 1)[-1] for k in (haupt.schluessel.get("keys") or {})}:
                raise E2EError(UNGUELTIG)
            schluessel = dict(haupt.schluessel)
            _signaturen_zusammenfuehren(schluessel, objekt, kennung)
            haupt.schluessel = schluessel
            haupt.save(update_fields=["schluessel", "geaendert_am"])
        aenderung_melden(organization, ziel_kennung)
    return {"failures": {}}


# =============================================================================
# Abfrage der Schlüssel (Lesen)
# =============================================================================


def schluessel_abfragen(organization: Any, membership: Any, kennungen: Iterable[str]) -> dict[str, Any]:
    """``keys/query``: Geräte- und Cross-Signing-Schlüssel der angefragten Mitglieder der Gruppe."""
    gruppe = teilnehmer_nach_kennung(organization)
    eigene = matrix_kennung(membership.pk)
    antwort: dict[str, Any] = {
        "device_keys": {},
        "master_keys": {},
        "self_signing_keys": {},
        "user_signing_keys": {},
        "failures": {},
    }
    angefragt = list(dict.fromkeys(kennungen))
    gesucht = [gruppe[k] for k in angefragt if k in gruppe]
    # Wer nicht (mehr) zur Gruppe gehört, hat für diese Abfrage keine Geräte (die Bibliothek vergisst sie)
    for kennung in angefragt:
        if kennung not in gruppe and mitgliedschaft_aus(kennung) is not None:
            antwort["device_keys"][kennung] = {}
    for geraet in E2EGeraet.objects.filter(organization=organization, membership__in=gesucht):
        if not geraet.schluessel:
            continue
        schluessel = dict(geraet.schluessel)
        if geraet.bezeichnung:
            schluessel["unsigned"] = {"device_display_name": geraet.bezeichnung}
        antwort["device_keys"].setdefault(matrix_kennung(geraet.membership_id), {})[geraet.device_id] = schluessel
    for mitglied in gesucht:
        antwort["device_keys"].setdefault(matrix_kennung(mitglied.pk), {})
    for signier in E2ESignierschluessel.objects.filter(organization=organization, membership__in=gesucht):
        kennung = matrix_kennung(signier.membership_id)
        if signier.art == "master":
            # Signaturen der Eigentümerin selbst bleiben; wer sie bestätigt hat, sieht nur, wer bestätigt hat
            schluessel = dict(signier.schluessel)
            schluessel["signatures"] = {
                k: v for k, v in (schluessel.get("signatures") or {}).items() if k in {kennung, eigene}
            }
            antwort["master_keys"][kennung] = schluessel
        elif signier.art == "self_signing":
            antwort["self_signing_keys"][kennung] = signier.schluessel
        elif kennung == eigene:
            # Den Nutzer-Signierschlüssel sieht nur seine Eigentümerin
            antwort["user_signing_keys"][kennung] = signier.schluessel
    return antwort


def mitglieder(organization: Any, membership: Any) -> dict[str, Any]:
    """Wer mitlesen kann: Mitglieder der Gruppe mit Name und ob sie eine Identität eingerichtet haben."""
    from apps.common.formatting import member_name

    gruppe = teilnehmer(organization)
    eingerichtet = set(
        E2ESignierschluessel.objects.filter(organization=organization, art="master").values_list(
            "membership_id", flat=True
        )
    )
    return {
        "raum": raum_kennung(organization.pk),
        "eigene": matrix_kennung(membership.pk),
        "mitglieder": [
            {"kennung": matrix_kennung(m.pk), "name": member_name(m), "eingerichtet": m.pk in eingerichtet}
            for m in gruppe
        ],
    }


# =============================================================================
# Nachrichten an Geräte
# =============================================================================


@transaction.atomic
def nachrichten_senden(organization: Any, membership: Any, typ: str, nachrichten: Mapping[str, Any]) -> int:
    """``sendToDevice``: je Empfängergerät eine Nachricht; ``*`` steht für alle Geräte eines Mitglieds."""
    if typ not in NACHRICHTENARTEN:
        raise E2EError(UNGUELTIG)
    absender = matrix_kennung(membership.pk)
    gruppe = teilnehmer_nach_kennung(organization)
    neue: list[E2EGeraeteNachricht] = []
    verteilt = 0
    wartend: dict[Any, int] = {}
    for kennung, geraete in _objekt(nachrichten).items():
        mitglied = gruppe.get(kennung)
        if mitglied is None:
            raise E2EError(EMPFAENGER_UNBEKANNT, 409, "keine-teilnahme")
        for device_id, inhalt in _objekt(geraete).items():
            inhalt = _objekt(inhalt)
            if _groesse(inhalt) > MAX_NACHRICHT:
                raise E2EError(ZU_GROSS)
            ziele = E2EGeraet.objects.filter(membership=mitglied)
            if device_id != "*":
                ziele = ziele.filter(device_id=pruefe_geraet_id(device_id))
            groesse = _groesse(inhalt)
            for geraet in ziele:
                if geraet.pk not in wartend:
                    wartend[geraet.pk] = geraet.nachrichten.count()
                wartend[geraet.pk] += 1
                verteilt += groesse
                if wartend[geraet.pk] > MAX_WARTEND:
                    raise E2EError(POSTFACH_VOLL, 409, "postfach-voll")
                if verteilt > MAX_VERTEILT:
                    raise E2EError(ZU_GROSS)
                neue.append(
                    E2EGeraeteNachricht(
                        organization=organization, empfaenger=geraet, absender=absender, typ=typ, inhalt=inhalt
                    )
                )
            if len(neue) > MAX_EMPFAENGER:
                raise E2EError(ZU_GROSS)
    E2EGeraeteNachricht.objects.bulk_create(neue)
    return len(neue)


def nachrichten_abholen(geraet: E2EGeraet) -> tuple[list[dict[str, Any]], int]:
    """
    Wartende Nachrichten des Geräts (höchstens ``MAX_ABHOLEN``) und die höchste Nummer darunter. Was länger als
    ``AUFBEWAHRUNG_NACHRICHTEN_TAGE`` liegt, verfällt (das Gerät stellt dann aus der Sicherung wieder her).
    """
    from datetime import timedelta

    from django.utils import timezone

    grenze = timezone.now() - timedelta(days=AUFBEWAHRUNG_NACHRICHTEN_TAGE)
    geraet.nachrichten.filter(angelegt_am__lt=grenze).delete()
    nachrichten = list(geraet.nachrichten.order_by("id")[:MAX_ABHOLEN])
    ereignisse = [{"type": n.typ, "sender": n.absender, "content": n.inhalt} for n in nachrichten]
    return ereignisse, (nachrichten[-1].id if nachrichten else 0)


@transaction.atomic
def nachrichten_bestaetigen(membership: Any, device_id: str, bis: int) -> int:
    """Empfang bestätigt: Nachrichten bis einschließlich ``bis`` entfallen."""
    geraet = eigenes_geraet(membership, device_id)
    geloescht, _arten = geraet.nachrichten.filter(id__lte=bis).delete()
    return geloescht


def aenderungen_seit(organization: Any, seit: int | None) -> tuple[list[str], int, list[str]]:
    """
    Identitäten mit geänderten Schlüsseln seit ``seit``, der jetzige Stand und die seither ausgeschiedenen; ohne
    ``seit`` nur der Stand.
    """
    stand = E2EAenderung.objects.filter(organization=organization).aggregate(m=Max("id"))["m"] or 0
    if not seit:
        return [], stand, []
    eintraege = E2EAenderung.objects.filter(organization=organization, id__gt=seit, id__lte=stand)
    geaendert = set(eintraege.filter(art="changed").values_list("kennung", flat=True))
    ausgeschieden = set(eintraege.filter(art="left").values_list("kennung", flat=True))
    return sorted(geaendert), stand, sorted(ausgeschieden - geaendert)


# =============================================================================
# Schlüsselsicherung und Tresor
# =============================================================================


def aktuelle_sicherung(membership: Any) -> E2ESicherung | None:
    return E2ESicherung.objects.filter(membership=membership).order_by("-version").first()


def _fruehere_sicherungen(membership: Any) -> Any:
    """Alle Versionen der Sicherung außer der aktuellen."""
    fruehere = E2ESicherung.objects.filter(membership=membership)
    aktuelle = aktuelle_sicherung(membership)
    return fruehere.exclude(pk=aktuelle.pk) if aktuelle is not None else fruehere


@transaction.atomic
def sicherung_anlegen(
    organization: Any,
    membership: Any,
    algorithmus: str,
    auth_data: Mapping[str, Any],
    passwort: str | None = None,
) -> int:
    """
    Neue Version der Sicherung; ab jetzt gilt nur sie. Eine bestehende Sicherung ersetzt nur, wer das Passwort
    bestätigt.

    Als frühere Sicherung bleibt die neueste Version mit Sitzungen (``AUFBEWAHRUNG_VORHER_TAGE``). Eine Version ohne
    Sitzungen entfällt wie alles Ältere: Sie stammt aus einer Einrichtung, die nach dem Anlegen abbrach, oder von einem
    Gerät, das nie etwas gesichert hat, und aus ihr ließe sich nichts einlesen. Sonst verdrängte der zweite Versuch die
    Sicherung mit den Sitzungen und behielte die leere (Issue #1943).
    """
    sperre(membership)
    if E2ESicherung.objects.filter(membership=membership).exists():
        pruefe_passwort(membership, passwort)
    # Der Browser legt nur noch Sicherungen mit Hülle an. Das frühere Verfahren kommt von einer Seite, die über das
    # Update hinweg offen war: Sie hat die Identität dann schon hochgeladen, eine Ablehnung ließe die Einrichtung halb
    # fertig zurück. Der Browser stellt eine solche Sicherung später um wie jede aus der Zeit davor. Ablehnen lässt es
    # sich frühestens eine Version nach der Hülle, wenn keine solche Seite mehr offen sein kann.
    if algorithmus not in (SICHERUNG_HUELLE, SICHERUNG_VERFAHREN):
        raise E2EError(UNGUELTIG)
    auth = _objekt(auth_data)
    if not isinstance(auth.get("public_key"), str) or _groesse(auth) > 4_000:
        raise E2EError(UNGUELTIG)
    bisher = list(E2ESicherung.objects.select_for_update().filter(membership=membership).order_by("-version"))
    version = (bisher[0].version if bisher else 0) + 1
    behalten = next((sicherung for sicherung in bisher if sicherung.sitzungen.exists()), None)
    E2ESicherung.objects.filter(pk__in=[sicherung.pk for sicherung in bisher if sicherung is not behalten]).delete()
    if behalten is None or behalten is bisher[0]:
        # Ein früherer Tresor gehörte zu einer Sicherung, die jetzt entfallen ist. Den Tresor, der die behaltene öffnet
        # (der aktuelle), macht ``tresor_speichern`` zum früheren.
        E2ETresor.objects.filter(membership=membership).update(vorher=None, vorher_bis=None)
    E2ESicherung.objects.create(
        organization=organization, membership=membership, version=version, algorithmus=algorithmus, auth_data=auth
    )
    return version


def _eingehuellt(paket: Any) -> bool:
    """
    Trägt das Paket (``session_data``) die zusätzliche Hülle? Geprüft wird nur die Form; öffnen kann der Server sie
    nicht. Ein Paket, das sich als Hülle ausgibt und nicht die Form hat, ist ungültig.
    """
    if not isinstance(paket, dict) or "huelle" not in paket:
        return False
    if (
        set(paket) != set(HUELLE_FELDER)
        or any(not isinstance(paket[feld], typ) or isinstance(paket[feld], bool) for feld, typ in HUELLE_FELDER.items())
        or paket["huelle"] != HUELLE
        or paket["v"] != 1
    ):
        raise E2EError(UNGUELTIG)
    return True


def _erster_index(daten: Mapping[str, Any]) -> int:
    """``first_message_index`` einer gesicherten Sitzung (fehlt er, gilt 0)."""
    wert = daten.get("first_message_index", 0)
    if isinstance(wert, bool) or not isinstance(wert, int) or wert < 0:
        raise E2EError(UNGUELTIG)
    return wert


def _ohne_huelle(sicherung: E2ESicherung) -> Any:
    """Sitzungen der Sicherung, deren Paket keine Hülle trägt."""
    return sicherung.sitzungen.exclude(daten__session_data__has_key="huelle")


@transaction.atomic
def sicherung_speichern(
    membership: Any, version: int, raeume: Mapping[str, Any], nur_huelle: bool = False
) -> dict[str, Any]:
    """
    ``room_keys/keys``: eingepackte Sitzungen speichern. Eine vorhandene Sitzung wird nur durch eine bessere ersetzt
    (früherer erster Index), wie in der Matrix-Schnittstelle.

    Zusätzliche Hülle (Issue #1940): Eine Sicherung mit dem Verfahren ``SICHERUNG_HUELLE`` nimmt nur eingehüllte
    Sitzungen an. Eine Sicherung aus der Zeit davor nimmt beides an; bei gleichem ersten Index ersetzt dort die
    eingehüllte Sitzung die ohne Hülle, nie umgekehrt. Mit ``nur_huelle`` stellt der Aufruf die Sicherung um, sobald
    keine Sitzung ohne Hülle mehr vorliegt (sonst 409, und nichts aus dem Aufruf bleibt).
    """
    sicherung = E2ESicherung.objects.select_for_update().filter(membership=membership, version=version).first()
    if sicherung is None or sicherung != aktuelle_sicherung(membership):
        raise E2EError(SICHERUNG_UNBEKANNT, 409, "sicherung-veraltet")
    umgestellt = sicherung.algorithmus == SICHERUNG_HUELLE
    anzahl = 0
    bestand = sicherung.sitzungen.count()
    for raum, eintrag in _objekt(raeume).items():
        if not isinstance(raum, str) or len(raum) > 255:
            raise E2EError(UNGUELTIG)
        for sitzung, daten in _objekt(_objekt(eintrag).get("sessions") or {}).items():
            daten = _objekt(daten)
            anzahl += 1
            groesse = _groesse(daten)
            if anzahl > MAX_SITZUNGEN_JE_AUFRUF or groesse > MAX_SITZUNG_HUELLE:
                raise E2EError(ZU_GROSS)
            if not isinstance(sitzung, str) or len(sitzung) > 255 or not isinstance(daten.get("session_data"), dict):
                raise E2EError(UNGUELTIG)
            huelle = _eingehuellt(daten["session_data"])
            if not huelle and groesse > MAX_SITZUNG:
                raise E2EError(ZU_GROSS)
            neu = _erster_index(daten)
            if umgestellt and not huelle:
                raise E2EError(HUELLE_NOETIG, 409, "huelle-noetig")
            vorhanden = sicherung.sitzungen.filter(raum=raum, sitzung=sitzung).first()
            if vorhanden is None:
                bestand += 1
                if bestand > MAX_SITZUNGEN_GESAMT:
                    raise E2EError(ZU_GROSS)
                E2ESicherungsSitzung.objects.create(sicherung=sicherung, raum=raum, sitzung=sitzung, daten=daten)
                continue
            bisher_huelle = "huelle" in _objekt(vorhanden.daten.get("session_data"))
            alt = int(vorhanden.daten.get("first_message_index", 0))
            # Besser ist der frühere erste Index, auch ohne Hülle: Sonst fehlte der Sicherung der Anfang der Sitzung,
            # und das Gerät hielte sie für gesichert (umstellen lässt sie sich dann erst, wenn auch diese Sitzung
            # eingehüllt ist). Bei gleichem Index gewinnt die Hülle.
            if neu < alt or (neu == alt and huelle and not bisher_huelle):
                vorhanden.daten = daten
                vorhanden.save(update_fields=["daten"])
    sicherung.etag += 1
    felder = ["etag"]
    if nur_huelle and not umgestellt:
        if _ohne_huelle(sicherung).exists():
            raise E2EError(HUELLE_OFFEN, 409, "huelle-offen")
        sicherung.algorithmus = SICHERUNG_HUELLE
        felder.append("algorithmus")
    sicherung.save(update_fields=felder)
    return {"etag": str(sicherung.etag), "count": sicherung.sitzungen.count(), "algorithm": sicherung.algorithmus}


def sicherung_lesen(membership: Any) -> dict[str, Any] | None:
    sicherung = aktuelle_sicherung(membership)
    if sicherung is None:
        return None
    return {
        "version": str(sicherung.version),
        "algorithm": sicherung.algorithmus,
        "auth_data": sicherung.auth_data,
        "etag": str(sicherung.etag),
        "count": sicherung.sitzungen.count(),
    }


def sicherung_huelle(membership: Any) -> tuple[bool, bool]:
    """
    Stand der zusätzlichen Hülle für die Statusabfrage: Nimmt die aktuelle Sicherung nur noch eingehüllte Sitzungen an,
    und liegen in ihr noch Sitzungen ohne Hülle (dann stellt das nächste Gerät mit dem Schlüssel der Hülle sie um)?
    """
    sicherung = aktuelle_sicherung(membership)
    if sicherung is None:
        return False, False
    return sicherung.algorithmus == SICHERUNG_HUELLE, _ohne_huelle(sicherung).exists()


def gesicherte_sitzungen(membership: Any, version: int) -> dict[str, Any] | None:
    sicherung = E2ESicherung.objects.filter(membership=membership, version=version).first()
    if sicherung is None:
        return None
    raeume: dict[str, Any] = {}
    for eintrag in sicherung.sitzungen.all():
        raeume.setdefault(eintrag.raum, {"sessions": {}})["sessions"][eintrag.sitzung] = eintrag.daten
    return {"rooms": raeume}


#: Pflichtfelder des Tresors (Format von ``frontend/e2e/tresor.ts``)
TRESOR_FELDER: Final = {"v": int, "kdf": str, "salt": str, "iv": str, "ciphertext": str}


@transaction.atomic
def tresor_speichern(
    organization: Any, membership: Any, tresor: Mapping[str, Any], passwort: str | None = None
) -> None:
    """
    Verschlüsselten Tresor ablegen; geprüft wird nur das Format. Einen bestehenden Tresor ersetzt nur, wer das Passwort
    bestätigt.

    Der frühere Tresor ist immer der, dessen Passphrase die frühere Sicherung öffnet (``sicherung_anlegen``): Der
    bisherige wird es nur, wenn es eine frühere Sicherung gibt und noch kein früherer Tresor gemerkt ist.
    """
    sperre(membership)
    if E2ETresor.objects.filter(membership=membership).exists():
        pruefe_passwort(membership, passwort)
    for feld, typ in TRESOR_FELDER.items():
        if not isinstance(tresor.get(feld), typ):
            raise E2EError(UNGUELTIG)
    if tresor["kdf"] != "HKDF-SHA-256" or set(tresor) - {*TRESOR_FELDER, "aad"}:
        raise E2EError(UNGUELTIG)
    from datetime import timedelta

    from django.utils import timezone

    vorhanden = E2ETresor.objects.select_for_update().filter(membership=membership).first()
    if vorhanden is None:
        E2ETresor.objects.create(organization=organization, membership=membership, inhalt=dict(tresor))
        return
    felder = ["inhalt", "geaendert_am"]
    # Den bisherigen Tresor nicht wegwerfen: Er öffnet mit der früheren Passphrase die frühere Sicherung. Ist schon ein
    # früherer gemerkt, öffnet der sie (die Einrichtung dazwischen hat nichts gesichert, ihre Sicherung ist entfallen);
    # er bleibt dann, und seine Frist läuft weiter.
    if not vorhanden.vorher and _fruehere_sicherungen(membership).exists():
        vorhanden.vorher = vorhanden.inhalt
        vorhanden.vorher_bis = timezone.now() + timedelta(days=AUFBEWAHRUNG_VORHER_TAGE)
        felder += ["vorher", "vorher_bis"]
    vorhanden.inhalt = dict(tresor)
    vorhanden.save(update_fields=felder)


def tresor_lesen(membership: Any) -> dict[str, Any] | None:
    tresor = E2ETresor.objects.filter(membership=membership).first()
    return tresor.inhalt if tresor else None


def tresor_veraltet(membership: Any) -> bool:
    """
    Identität oder Sicherung sind jünger als der Tresor: Ein Neueinrichten hat sie ersetzt und brach vor dem Tresor ab
    (Issue #1943). Der Tresor öffnet dann eine Identität, die es auf dem Server nicht mehr gibt; wiederherstellen lässt
    sich erst nach einem neuen Versuch. Die Einrichtung speichert den Tresor immer zuletzt.

    Für die Identität zählen Selbst- und Nutzer-Signierschlüssel: Sie ändern sich nur beim Hochladen der Identität,
    und ein anderer Hauptschlüssel kommt nie ohne sie (``_pruefe_identitaet_ganz``). Die Zeile des Hauptschlüssels
    ändert auch jede Signatur (``signaturen_hochladen``).
    """
    tresor = E2ETresor.objects.filter(membership=membership).only("geaendert_am").first()
    if tresor is None:
        return False
    aktuelle = aktuelle_sicherung(membership)
    if aktuelle is not None and aktuelle.angelegt_am > tresor.geaendert_am:
        return True
    return (
        E2ESignierschluessel.objects.filter(membership=membership, geaendert_am__gt=tresor.geaendert_am)
        .exclude(art="master")
        .exists()
    )


def vorherige_sicherung(membership: Any) -> dict[str, Any] | None:
    """
    Frühere Sicherung samt früherem Tresor nach einem Neueinrichten, solange sie gilt; abgelaufene verwirft die
    Abfrage gleich mit.
    """
    from django.utils import timezone

    tresor = E2ETresor.objects.filter(membership=membership).first()
    if tresor is None or not tresor.vorher:
        return None
    if tresor.vorher_bis is not None and tresor.vorher_bis < timezone.now():
        vorherige_verwerfen(membership)
        return None
    frueher = _fruehere_sicherungen(membership).order_by("-version").first()
    return {
        "vault": tresor.vorher,
        "version": str(frueher.version) if frueher else None,
        "bis": tresor.vorher_bis.isoformat() if tresor.vorher_bis else None,
    }


def verfallene_nachrichten_loeschen() -> int:
    """
    Zeitplan: Nachrichten an Geräte, die länger als ``AUFBEWAHRUNG_NACHRICHTEN_TAGE`` warten, löschen. Beim Abholen
    verfallen sie ohnehin (``nachrichten_abholen``); ohne den Zeitplan blieben die Olm-Chiffrate eines Geräts, das nie
    wieder abruft, unbegrenzt liegen. Zählt die Nachrichten.
    """
    from datetime import timedelta

    from django.utils import timezone

    grenze = timezone.now() - timedelta(days=AUFBEWAHRUNG_NACHRICHTEN_TAGE)
    geloescht, _arten = E2EGeraeteNachricht.objects.filter(angelegt_am__lt=grenze).delete()
    return int(geloescht)


def abgelaufene_vorherige_loeschen() -> int:
    """
    Zeitplan: frühere Sicherungen und Tresore, deren Frist um ist, löschen (auch wenn die Person die Seite nicht mehr
    öffnet). Zählt die betroffenen Personen.
    """
    from datetime import timedelta

    from django.utils import timezone

    jetzt = timezone.now()
    anzahl = 0
    abgelaufen = E2ETresor.objects.filter(vorher__isnull=False, vorher_bis__lt=jetzt)
    for membership_id in abgelaufen.values_list("membership_id", flat=True):
        anzahl += _abgelaufene_verwerfen(membership_id)
    # Frühere Sicherung ohne früheren Tresor: Das Neueinrichten brach nach dem Anlegen der Sicherung ab. Den Tresor,
    # der sie öffnet, macht erst der nächste Versuch zum früheren. Die Frist zählt deshalb ab dem abgebrochenen Versuch
    # (Anlage der aktuellen Sicherung), nicht ab dem Alter der früheren: Die ist meist älter als die Frist und wäre
    # sonst am Tag nach dem Abbruch gelöscht (Issue #1943).
    grenze = jetzt - timedelta(days=AUFBEWAHRUNG_VORHER_TAGE)
    mit_vorher = E2ETresor.objects.filter(vorher__isnull=False).values("membership_id")
    mehrere = (
        E2ESicherung.objects.exclude(membership_id__in=mit_vorher)
        .values("membership_id")
        .annotate(anzahl=Count("pk"))
        .filter(anzahl__gt=1)
        .values_list("membership_id", flat=True)
    )
    for membership_id in list(mehrere):
        anzahl += _verwaiste_verwerfen(membership_id, grenze)
    return anzahl


@transaction.atomic
def _verwaiste_verwerfen(membership_id: Any, grenze: Any) -> int:
    """
    Frühere Sicherungen einer Person ohne früheren Tresor löschen, wenn die aktuelle Sicherung unter Sperre noch immer
    vor ``grenze`` angelegt wurde.
    """
    _sperre(membership_id)
    sicherungen = list(E2ESicherung.objects.filter(membership_id=membership_id).order_by("-version"))
    if len(sicherungen) < 2 or sicherungen[0].angelegt_am >= grenze:
        return 0
    if E2ETresor.objects.filter(membership_id=membership_id, vorher__isnull=False).exists():
        return 0
    E2ESicherung.objects.filter(pk__in=[sicherung.pk for sicherung in sicherungen[1:]]).delete()
    return 1


def _neu_eingerichtet(aktuelle: E2ESicherung, jetzt: Any) -> bool:
    """
    Die aktuelle Sicherung ist jünger als ein Tag: Vielleicht läuft gerade ein Neueinrichten (Sicherung angelegt, Tresor
    noch nicht gespeichert). Dann bleibt die bisherige Sicherung, sie wird gleich die frühere.
    """
    from datetime import timedelta

    return bool(aktuelle.angelegt_am > jetzt - timedelta(days=1))


@transaction.atomic
def _abgelaufene_verwerfen(membership_id: Any) -> int:
    """Frühere Sicherung und Tresor einer Person verwerfen, wenn die Frist unter Sperre noch immer um ist."""
    from django.utils import timezone

    # Dieselbe Reihenfolge wie ``sicherung_anlegen`` (Mitgliedschaft, dann Sicherungen und Tresor), sonst verklemmen
    # sich Zeitplan und Neueinrichten
    _sperre(membership_id)
    jetzt = timezone.now()
    tresor = E2ETresor.objects.select_for_update().filter(membership_id=membership_id).first()
    if tresor is None or not tresor.vorher or tresor.vorher_bis is None or tresor.vorher_bis >= jetzt:
        return 0
    aktuelle = aktuelle_sicherung(tresor.membership)
    if aktuelle is not None and _neu_eingerichtet(aktuelle, jetzt):
        return 0
    vorherige_verwerfen(tresor.membership)
    return 1


@transaction.atomic
def vorherige_verwerfen(membership: Any) -> None:
    """Frühere Sicherung und früheren Tresor löschen (die Person braucht sie nicht mehr, oder die Frist ist um)."""
    # Unter der Sperre: Legt ein Neueinrichten gerade die nächste Version an, gälte sonst die falsche als aktuell
    sperre(membership)
    _fruehere_sicherungen(membership).delete()
    E2ETresor.objects.filter(membership=membership).update(vorher=None, vorher_bis=None)


# =============================================================================
# Kommentare
# =============================================================================


def kommentar_pruefen(inhalt: Mapping[str, Any]) -> dict[str, Any]:
    """Megolm-Chiffrat eines Kommentars: Verfahren, Sitzung und Chiffrat vorhanden, nichts sonst."""
    erlaubt = {"algorithm", "ciphertext", "session_id", "sender_key", "device_id"}
    if set(inhalt) - erlaubt or inhalt.get("algorithm") != MEGOLM:
        raise E2EError(UNGUELTIG)
    for feld in ("ciphertext", "session_id"):
        if not isinstance(inhalt.get(feld), str) or not inhalt[feld]:
            raise E2EError(UNGUELTIG)
    for feld in ("sender_key", "device_id"):
        if feld in inhalt and not isinstance(inhalt[feld], str):
            raise E2EError(UNGUELTIG)
    return dict(inhalt)


def ereignis_fuer(aktivitaet: Any, organization_id: uuid.UUID) -> dict[str, Any] | None:
    """Ereignis im Matrix-Format für den Browser (``decryptRoomEvent``); ``None`` ohne Chiffrat."""
    gespeichert = getattr(aktivitaet, "e2e_inhalt", None)
    if not gespeichert:
        return None
    return {
        "type": "m.room.encrypted",
        "event_id": f"${aktivitaet.pk}",
        "sender": gespeichert.get("absender", ""),
        "origin_server_ts": int(aktivitaet.created_at.timestamp() * 1000),
        "room_id": raum_kennung(organization_id),
        "content": gespeichert.get("inhalt", {}),
    }


# =============================================================================
# Ende einer Mitgliedschaft
# =============================================================================


def mitgliedschaft_deaktiviert(membership: Any) -> None:
    """
    Deaktiviert oder im Auslauf: Geräte, Einmalschlüssel und wartende Nachrichten entfallen sofort, damit nichts Neues
    mehr ankommt. Identität, Sicherung und Tresor bleiben bis zum endgültigen Entfernen (dann ``CASCADE``); nach einer
    Reaktivierung stellt die Person mit ihrer Passphrase wieder her. Die übrigen Geräte beginnen beim nächsten Senden
    eine neue Megolm-Sitzung, weil die Person nicht mehr in der Gruppe steht.
    """
    if E2EGeraet.objects.filter(membership=membership).exists():
        E2EGeraet.objects.filter(membership=membership).delete()
    if E2ESignierschluessel.objects.filter(membership=membership).exists():
        aenderung_melden(membership.organization, matrix_kennung(membership.pk), art="left")


__all__ = ["E2EError", "mitgliedschaft_aus"]
