# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Befehle des Schlüsseldienstes für die Ende-zu-Ende-Verschlüsselung (Issue #1697,
``docs/adr/20261202-ende-zu-ende-verschluesselung.md``).

Sie transportieren nur öffentliche Schlüssel und Chiffrat im Format der Matrix-Schnittstelle; die Nutzlasten kommen als
JSON-Text in einem Inhaltsfeld (``x-content``), weil ihre Schlüssel (Kennungen von Geräten und Schlüsseln) frei sind.
Die Fachlogik steht in ``apps.work.e2e.dienste``.

- Eines der Rechte der Gruppe (``dienste.RECHTE_GRUPPE``) für alles, was an der Gruppe teilnimmt:
  ``work.e2e_device.upload_keys``, ``work.e2e_key.claim``, ``work.e2e_identity.upload``, ``work.e2e_to_device.send``,
  ``work.e2e_backup.create``, ``work.e2e_backup.store_keys``, ``work.e2e_vault.store``. Dazu muss die Organisation
  die Verschlüsselung eingeschaltet haben.
- Nur Eigenes, auch ohne das Recht und bei ausgeschalteter Verschlüsselung: ``work.e2e_device.delete`` und
  ``work.e2e_to_device.acknowledge``.

Alle nur von der Person selbst, nie über das Access-Token einer Anwendung (``nur_person``): Eine Anwendung, die ein
Gerät anmelden dürfte, könnte mitlesen. Das Prüfprotokoll nennt nur Gerät und Anzahl, nie Schlüssel oder Chiffrat.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from typing import Final

from hub.commands import CommandError, HandlerResult

from ..e2e import dienste
from ..e2e.dienste import E2EError
from ..e2e.models import E2EGeraet, matrix_kennung
from . import EIGENES, Kontext, befehl

SCHLUESSEL_HOCHLADEN: Final = "work.e2e_device.upload_keys"
GERAET_ENTFERNEN: Final = "work.e2e_device.delete"
EINMAL_ABHOLEN: Final = "work.e2e_key.claim"
IDENTITAET_HOCHLADEN: Final = "work.e2e_identity.upload"
NACHRICHTEN_SENDEN: Final = "work.e2e_to_device.send"
NACHRICHTEN_BESTAETIGEN: Final = "work.e2e_to_device.acknowledge"
SICHERUNG_ANLEGEN: Final = "work.e2e_backup.create"
SICHERUNG_SPEICHERN: Final = "work.e2e_backup.store_keys"
TRESOR_SPEICHERN: Final = "work.e2e_vault.store"
FRUEHERE_VERWERFEN: Final = "work.e2e_backup.discard_previous"

RECHT: Final = dienste.RECHTE_GRUPPE
#: Meldung, wenn eine Anwendung statt der Person sendet
NUR_PERSON: Final = "Schlüssel der Ende-zu-Ende-Verschlüsselung verwaltet nur die Person selbst im Browser."


@contextmanager
def fachfehler() -> Iterator[None]:
    """``E2EError`` als Ablehnung des Befehls mit festem Satz (422 Form, 409 Zustand, 404 Gerät)."""
    try:
        yield
    except E2EError as fehler:
        if fehler.status == 422:
            raise CommandError.rule(fehler.satz) from None
        raise CommandError.of(fehler.status, fehler.art, fehler.satz) from None


def _teilnahme(kontext: Kontext) -> None:
    """Teilnahme an der Gruppe; wer schon eine Identität hat, auch bei ausgeschalteter Verschlüsselung."""
    with fachfehler():
        dienste.pruefe_teilnahme(
            kontext.organization, kontext.membership, auch_wenn_aus=dienste.hat_identitaet(kontext.membership)
        )


def _passwort(kontext: Kontext) -> str | None:
    return str(kontext.inhalt["password"]) if kontext.inhalt.get("password") else None


@befehl(SCHLUESSEL_HOCHLADEN, recht=RECHT, alle=False, nur_person=NUR_PERSON)
def schluessel_hochladen(kontext: Kontext) -> HandlerResult:
    """Öffentliche Geräteschlüssel, Einmal- und Ersatzschlüssel; die Quittung nennt die Zahl freier Einmalschlüssel."""
    _teilnahme(kontext)
    with fachfehler():
        nutzlast = dienste.json_aus(kontext.inhalt["keys"], 200_000)
        antwort = dienste.schluessel_hochladen(
            kontext.organization,
            kontext.membership,
            kontext.inhalt["device_id"],
            nutzlast,
            str(kontext.inhalt.get("display_name") or "").strip(),
        )
    geraet = E2EGeraet.objects.get(membership=kontext.membership, device_id=kontext.inhalt["device_id"])
    if "device_keys" in nutzlast:
        kontext.protokoll("update", geraet, beschreibung="Gerät (Ende-zu-Ende)", geraet=geraet.device_id)
    return kontext.quittung(geraet, **antwort)


@befehl(GERAET_ENTFERNEN, recht=EIGENES, nur_person=NUR_PERSON)
def geraet_entfernen(kontext: Kontext) -> HandlerResult:
    """Eigenes Gerät entfernen; die übrigen Geräte der Gruppe wechseln danach den Gruppenschlüssel."""
    with fachfehler():
        geraet = dienste.eigenes_geraet(kontext.membership, kontext.inhalt["device_id"])
        kontext.protokoll("delete", geraet, beschreibung="Gerät (Ende-zu-Ende)", geraet=geraet.device_id)
        dienste.geraet_entfernen(kontext.organization, kontext.membership, kontext.inhalt["device_id"])
    return kontext.quittung(kontext.membership, device_id=kontext.inhalt["device_id"])


@befehl(EINMAL_ABHOLEN, recht=RECHT, alle=False, nur_person=NUR_PERSON)
def einmal_abholen(kontext: Kontext) -> HandlerResult:
    """Einmalschlüssel anderer Geräte der Gruppe (öffentlich); eine Wiederholung erhält dieselben."""
    _teilnahme(kontext)
    with fachfehler():
        antwort = dienste.einmalschluessel_abholen(
            kontext.organization, dienste.json_aus(kontext.inhalt["request"], 200_000)
        )
    return kontext.quittung(kontext.membership, **antwort)


@befehl(IDENTITAET_HOCHLADEN, recht=RECHT, alle=False, nur_person=NUR_PERSON)
def identitaet_hochladen(kontext: Kontext) -> HandlerResult:
    """Öffentliche Cross-Signing-Schlüssel der eigenen Identität und Signaturen (eigene Geräte, bestätigte Mitglieder)."""
    _teilnahme(kontext)
    antwort: dict[str, object] = {}
    with fachfehler():
        if kontext.inhalt.get("signing_keys"):
            dienste.signierschluessel_hochladen(
                kontext.organization,
                kontext.membership,
                dienste.json_aus(kontext.inhalt["signing_keys"], 20_000),
                _passwort(kontext),
            )
            kontext.protokoll("update", kontext.membership, beschreibung="Identität (Ende-zu-Ende)", identitaet=True)
        if kontext.inhalt.get("signatures"):
            antwort = dienste.signaturen_hochladen(
                kontext.organization, kontext.membership, dienste.json_aus(kontext.inhalt["signatures"], 200_000)
            )
    return kontext.quittung(kontext.membership, **antwort)


@befehl(NACHRICHTEN_SENDEN, recht=RECHT, alle=False, nur_person=NUR_PERSON)
def nachrichten_senden(kontext: Kontext) -> HandlerResult:
    """Olm-Chiffrat an Geräte der Gruppe (Schlüsselverteilung, Verifizierung); die Quittung nennt die Anzahl."""
    _teilnahme(kontext)
    with fachfehler():
        anzahl = dienste.nachrichten_senden(
            kontext.organization,
            kontext.membership,
            kontext.inhalt["event_type"],
            dienste.json_aus(kontext.inhalt["messages"], 1_000_000),
        )
    return kontext.quittung(kontext.membership, count=anzahl)


@befehl(NACHRICHTEN_BESTAETIGEN, recht=EIGENES, nur_person=NUR_PERSON)
def nachrichten_bestaetigen(kontext: Kontext) -> HandlerResult:
    """Empfang bis zu einer Nummer bestätigen; die Nachrichten entfallen."""
    with fachfehler():
        anzahl = dienste.nachrichten_bestaetigen(
            kontext.membership, kontext.inhalt["device_id"], int(kontext.inhalt["up_to"])
        )
    return kontext.quittung(kontext.membership, count=anzahl)


@befehl(SICHERUNG_ANLEGEN, recht=RECHT, alle=False, nur_person=NUR_PERSON)
def sicherung_anlegen(kontext: Kontext) -> HandlerResult:
    """Neue Version der Schlüsselsicherung; als frühere bleibt die neueste mit Sitzungen. Die Quittung nennt die Version."""
    _teilnahme(kontext)
    with fachfehler():
        version = dienste.sicherung_anlegen(
            kontext.organization,
            kontext.membership,
            kontext.inhalt["algorithm"],
            dienste.json_aus(kontext.inhalt["auth_data"], 4_000),
            _passwort(kontext),
        )
    kontext.protokoll("create", kontext.membership, beschreibung="Schlüsselsicherung (Ende-zu-Ende)", version=version)
    return kontext.quittung(kontext.membership, version=str(version))


@befehl(SICHERUNG_SPEICHERN, recht=RECHT, alle=False, nur_person=NUR_PERSON)
def sicherung_speichern(kontext: Kontext) -> HandlerResult:
    """
    Eingepackte Megolm-Sitzungen in die aktuelle Sicherung. Mit ``require_envelope`` stellt der Aufruf die Sicherung auf
    die zusätzliche Hülle um (Issue #1940), sobald keine Sitzung ohne Hülle mehr vorliegt.
    """
    _teilnahme(kontext)
    bisher = dienste.aktuelle_sicherung(kontext.membership)
    vorher = bisher is not None and bisher.algorithmus == dienste.SICHERUNG_HUELLE
    with fachfehler():
        antwort = dienste.sicherung_speichern(
            kontext.membership,
            int(kontext.inhalt["version"]),
            dienste.json_aus(kontext.inhalt["rooms"], 4_000_000),
            nur_huelle=bool(kontext.inhalt.get("require_envelope")),
        )
    if not vorher and antwort["algorithm"] == dienste.SICHERUNG_HUELLE:
        kontext.protokoll("update", kontext.membership, beschreibung="Schlüsselsicherung (Ende-zu-Ende)", huelle=True)
    return kontext.quittung(kontext.membership, **antwort)


@befehl(TRESOR_SPEICHERN, recht=RECHT, alle=False, nur_person=NUR_PERSON)
def tresor_speichern(kontext: Kontext) -> HandlerResult:
    """Verschlüsselten Tresor der Identität ablegen (ersetzt den bisherigen)."""
    _teilnahme(kontext)
    with fachfehler():
        dienste.tresor_speichern(
            kontext.organization,
            kontext.membership,
            dienste.json_aus(kontext.inhalt["vault"], dienste.MAX_TRESOR),
            _passwort(kontext),
        )
    kontext.protokoll("update", kontext.membership, beschreibung="Tresor (Ende-zu-Ende)", tresor=True)
    return kontext.quittung(kontext.membership, user_id=matrix_kennung(kontext.membership.pk))


@befehl(FRUEHERE_VERWERFEN, recht=EIGENES, nur_person=NUR_PERSON)
def fruehere_verwerfen(kontext: Kontext) -> HandlerResult:
    """Frühere Schlüsselsicherung und früheren Tresor nach einem Neueinrichten löschen."""
    dienste.vorherige_verwerfen(kontext.membership)
    kontext.protokoll("delete", kontext.membership, beschreibung="Frühere Schlüsselsicherung (Ende-zu-Ende)")
    return kontext.quittung(kontext.membership)
