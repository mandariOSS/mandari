# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Rollenzuweisungen: zuweisen, aufheben, Spiegel von ``SessionUser.roles`` (Issue #772).

Im Übergang bleibt ``SessionUser.roles`` maßgeblich für mandantenweite, unbefristete Rollen. Zu jedem Paar aus
Konto und Rolle gibt es genau eine aktive **Spiegelzuweisung**:

- jede Änderung von ``SessionUser.roles`` (Oberfläche, Einladung, Admin, Skripte) führt den Spiegel über das Signal
  ``m2m_changed`` nach (:func:`rollen_geaendert`);
- jeder ``migrate``-Lauf gleicht ab (:func:`abgleichen`) – für Änderungen eines älteren Images, das die Tabelle nicht
  kennt, und für Massenänderungen ohne Signal.

Die Spiegelung schreibt keine eigenen Einträge ins Prüfprotokoll; die Rollenänderung protokolliert wie bisher die
Oberfläche. Zuweisungen sind bis auf die Aufhebung unveränderlich (:func:`aufheben`); aufgehobene bleiben als
Nachweis.

**Ereignis** ``session.grant.changed`` (Issue #775, Vertrag ``hub/contracts/schemas/session.grant.changed``): eines je
Zuweisung, die hier vergeben (``granted``) oder aufgehoben (``revoked``) wird – auch für die Spiegel, also bei jeder
Änderung der Rollen eines Kontos. Es gilt der Schalter der Session-Ereignisse des Mandanten (``hub_events.mode``): aus,
Schattenbetrieb (ein Fehler beim Schreiben lässt die Rollenänderung bestehen) oder aktiv; bei „aus“ kostet eine
Rollenänderung höchstens eine kleine Abfrage nach dem Schalter. Auch der Abgleich nach ``migrate`` meldet, was er
nachholt (Änderungen eines älteren Images, das nichts gemeldet hat). Die Spiegel melden im Signal – abweichend von der
Regel der Ereignistechnik, Begründung im ADR „Rechte mit Geltungsbereich“, Abschnitt Ereignisse.
"""

from __future__ import annotations

import logging
from collections.abc import Iterable
from datetime import date
from typing import Any, Final

from django.db import connection, transaction
from django.db.models import Exists, OuterRef, Q
from django.utils import timezone

from . import entzug
from .bereiche import AMT, GREMIUM, KOERPERSCHAFT, bereich, bereichsbaum

logger = logging.getLogger(__name__)

#: Vermerk der Spiegelzuweisungen, die der Abgleich nach ``migrate`` anlegt
VERMERK_ABGLEICH = "Abgleich mit den Rollen des Kontos"

#: Ereignis je vergebener, abgelaufener oder aufgehobener Zuweisung (ADR „Rechte mit Geltungsbereich“)
GRANT_CHANGED: Final = "session.grant.changed"
VERGEBEN: Final = "granted"
AUFGEHOBEN: Final = "revoked"


def _nutzlast(zuweisung: Any, aenderung: str, konto: Any) -> dict[str, Any]:
    """Nur Kennungen, Codes und Daten (Vertrag ``session.grant.changed``)."""
    nutzlast: dict[str, Any] = {
        "assignment": str(zuweisung.pk),
        "user": str(konto),
        "session_user": str(zuweisung.user_id),
        "role": str(zuweisung.role_id),
        "scope_type": zuweisung.scope_type,
        "source": zuweisung.source,
        "change": aenderung,
    }
    if zuweisung.scope_id is not None:
        nutzlast["scope_id"] = str(zuweisung.scope_id)
    if zuweisung.valid_from is not None:
        nutzlast["valid_from"] = zuweisung.valid_from.isoformat()
    if zuweisung.valid_until is not None:
        nutzlast["valid_until"] = zuweisung.valid_until.isoformat()
    return nutzlast


def modi(mandanten: Iterable[Any], *, bekannt: Iterable[Any] = (), registry: Any = None) -> dict[Any, str]:
    """
    Schalter der Session-Ereignisse je Mandant (Kennung → ``aus``/``schatten``/``aktiv``).

    Schon geladene Mandanten (``bekannt``) kosten keine Abfrage, die übrigen eine gemeinsame, die nur den Schalter liest.
    """
    from types import SimpleNamespace

    from apps.session import hub_events

    gesucht = {kennung for kennung in mandanten if kennung is not None}
    ergebnis = {t.pk: hub_events.mode(t) for t in bekannt if t is not None and t.pk in gesucht}
    fehlend = gesucht - set(ergebnis)
    if fehlend:
        from django.apps import apps as global_apps

        # Any: auch das historische Modell einer Migration; der Mandanten-Manager ist generisch (#1695)
        modell: Any = (registry or global_apps).get_model("session", "SessionTenant")
        for kennung, wert in modell.objects.filter(pk__in=fehlend).values_list("pk", "hub_events"):
            ergebnis[kennung] = hub_events.mode(SimpleNamespace(hub_events=wert))
    return ergebnis


def _alle_aus(schalter: dict[Any, str]) -> bool:
    from apps.session import hub_events

    return all(modus == hub_events.AUS for modus in schalter.values())


def melden(zuweisungen: Iterable[Any], aenderung: str, *, schalter: dict[Any, str] | None = None) -> None:
    """
    ``session.grant.changed`` je Zuweisung, in der laufenden Transaktion (sonst in einer eigenen), nach dem Schalter der
    Session-Ereignisse des Mandanten: ``aus`` nichts, ``aktiv`` scheitert mit der Änderung, ``schatten`` in einem
    gemeinsamen Sicherungspunkt (ein Fehler steht nur im Protokoll, nur die Fehlerklasse; die Änderung bleibt).
    """
    from apps.events import CanonicalRef, publish, tenant_ref
    from apps.session import hub_events
    from apps.session.models import SessionUser

    liste = list(zuweisungen)
    if not liste:
        return
    if schalter is None:
        schalter = modi(z.tenant_id for z in liste)
    zu_melden = [z for z in liste if schalter.get(z.tenant_id, hub_events.AUS) != hub_events.AUS]
    if not zu_melden:
        return
    konten = dict(SessionUser.objects.filter(pk__in={z.user_id for z in zu_melden}).values_list("pk", "user_id"))

    def schreiben(gruppe: list[Any]) -> None:
        for zuweisung in gruppe:
            publish(
                GRANT_CHANGED,
                version=1,
                aggregate=CanonicalRef("RoleAssignment", zuweisung.pk),
                tenant=tenant_ref("session", zuweisung.tenant_id),
                visibility="personenbezogen",
                payload=_nutzlast(zuweisung, aenderung, konten.get(zuweisung.user_id)),
            )

    aktiv = [z for z in zu_melden if schalter[z.tenant_id] == hub_events.AKTIV]
    schatten = [z for z in zu_melden if schalter[z.tenant_id] == hub_events.SCHATTEN]
    with transaction.atomic(savepoint=False):
        schreiben(aktiv)
        if schatten:
            try:
                with transaction.atomic():
                    schreiben(schatten)
            except Exception as exc:  # noqa: BLE001 – Schattenbetrieb: die Rollenänderung geht vor
                logger.warning("Ereignis %s im Schattenbetrieb übersprungen (%s)", GRANT_CHANGED, type(exc).__name__)


def spiegel_q(prefix: str = "") -> Q:
    """Bedingung „aktive Spiegelzuweisung“: mandantenweit, unbefristet, nicht aufgehoben."""
    return Q(
        **{
            f"{prefix}revoked_at__isnull": True,
            f"{prefix}scope_type": "mandant",
            f"{prefix}valid_from__isnull": True,
            f"{prefix}valid_until__isnull": True,
        }
    )


def _spiegel_anlegen(
    modell: Any, konto_modell: Any, paare: Iterable[tuple[Any, Any]], *, quelle: str, vermerk: str = ""
) -> int:
    """Fehlende Spiegelzuweisungen für (Konto, Rolle) anlegen; vorhandene bleiben unverändert."""
    paare = set(paare)
    if not paare:
        return 0
    konten = {k for k, _ in paare}
    vorhanden = set(modell.objects.filter(spiegel_q(), user_id__in=konten).values_list("user_id", "role_id"))
    fehlend = paare - vorhanden
    if not fehlend:
        return 0
    zeilen = konto_modell.objects.filter(pk__in={k for k, _ in fehlend}).values_list(
        "pk", "tenant_id", "tenant__hub_events"
    )
    mandanten, eigene_schalter = {}, {}
    for konto, mandant, wert in zeilen:
        mandanten[konto] = mandant
        eigene_schalter[mandant] = wert
    neu = [
        modell(tenant_id=mandanten[konto], user_id=konto, role_id=rolle, source=quelle, note=vermerk)
        for konto, rolle in fehlend
        if konto in mandanten
    ]
    modell.objects.bulk_create(neu, ignore_conflicts=True)

    from types import SimpleNamespace

    from apps.session import hub_events

    # Schalter aus derselben Abfrage wie die Mandanten der Konten: bei „aus“ keine weitere Abfrage
    schalter = {m: hub_events.mode(SimpleNamespace(hub_events=w)) for m, w in eigene_schalter.items()}
    if not _alle_aus(schalter):
        # Nur die tatsächlich angelegten melden (bei einem Konflikt hat eine gleichzeitige Änderung schon angelegt)
        melden(modell.objects.filter(pk__in=[z.pk for z in neu]), VERGEBEN, schalter=schalter)
    return len(fehlend)


def _spiegel_aufheben(
    modell: Any, paare: Iterable[tuple[Any, Any]], *, mandant: Any = None, bekannt: Iterable[Any] = ()
) -> int:
    """Aktive Spiegelzuweisungen für (Konto, Rolle) aufheben; sie bleiben als Nachweis (wenige Paare je Änderung)."""
    paare = set(paare)
    if not paare:
        return 0
    bedingung = Q()
    for konto, rolle in paare:
        bedingung |= Q(user_id=konto, role_id=rolle)
    aktiv = modell.objects.filter(spiegel_q()).filter(bedingung)
    schalter = modi([mandant], bekannt=bekannt) if mandant is not None else None
    if schalter is not None and _alle_aus(schalter):
        return int(aktiv.update(revoked_at=timezone.now()))
    with transaction.atomic(savepoint=False):
        # Gesperrt lesen, dann genau diese aufheben und melden (keine gleichzeitige Aufhebung dazwischen)
        betroffen = list(aktiv.select_for_update())
        if not betroffen:
            return 0
        anzahl = int(modell.objects.filter(pk__in=[z.pk for z in betroffen]).update(revoked_at=timezone.now()))
        melden(betroffen, AUFGEHOBEN, schalter=schalter)
    return anzahl


def rollen_geaendert(sender: Any, instance: Any, action: str, reverse: bool, pk_set: Any, **kwargs: Any) -> None:
    """Signal ``m2m_changed`` von ``SessionUser.roles``: Spiegelzuweisungen nachführen."""
    from apps.session.models import SessionRoleAssignment, SessionUser

    if action == "pre_clear":
        # Vor dem Leeren merken, welche Paare wegfallen (post_clear kennt sie nicht mehr)
        if reverse:
            instance._rechte_geleert = [(k, instance.pk) for k in instance.users.values_list("pk", flat=True)]
        else:
            instance._rechte_geleert = [(instance.pk, r) for r in instance.roles.values_list("pk", flat=True)]
        return
    # Mandant der Änderung (Konto und Rolle gehören zu einem): geladen kostet sein Ereignisschalter keine Abfrage
    mandant = instance.tenant_id
    bekannt = [instance._state.fields_cache.get("tenant")]
    if action == "post_clear":
        _spiegel_aufheben(
            SessionRoleAssignment, getattr(instance, "_rechte_geleert", []), mandant=mandant, bekannt=bekannt
        )
        instance._rechte_geleert = []
        return
    if action not in ("post_add", "post_remove") or not pk_set:
        return
    # reverse: ``rolle.users.add(…)`` – instance ist die Rolle, pk_set die Konten
    paare = [(konto, instance.pk) for konto in pk_set] if reverse else [(instance.pk, rolle) for rolle in pk_set]
    if action == "post_add":
        _spiegel_anlegen(SessionRoleAssignment, SessionUser, paare, quelle=SessionRoleAssignment.SOURCE_MANUAL)
    else:
        _spiegel_aufheben(SessionRoleAssignment, paare, mandant=mandant, bekannt=bekannt)


def abgleichen(registry: Any = None) -> dict[str, int]:
    """
    Spiegel mit ``SessionUser.roles`` abgleichen: fehlende Spiegelzuweisungen anlegen, verwaiste aufheben.

    Idempotent. ``registry`` ist die App-Registry des Migrationsstands (``post_migrate``) oder ``None``.

    Beide Richtungen vergleichen Rollen und Spiegel in **einer** Abfrage (``NOT EXISTS``), nie zwei getrennt gelesene
    Stände: Eine Rollenänderung zwischen zwei Lesezugriffen ließe sonst ihren frischen Spiegel als verwaist aufheben
    bzw. einen Spiegel für eine eben entzogene Rolle anlegen. In PostgreSQL warten Rollenänderungen zudem, bis der
    Abgleich fertig ist (Sperre ``SHARE`` auf der Verknüpfungstabelle, nur Schreiben wartet): Signal und Abgleich
    sehen damit stets denselben Stand.
    """
    from django.apps import apps as global_apps

    registry = registry or global_apps
    try:
        modell = registry.get_model("session", "SessionRoleAssignment")
        konto_modell = registry.get_model("session", "SessionUser")
    except LookupError:
        return {}
    through = konto_modell.roles.through
    with transaction.atomic():
        if connection.vendor == "postgresql":
            with connection.cursor() as cursor:
                cursor.execute(f"LOCK TABLE {connection.ops.quote_name(through._meta.db_table)} IN SHARE MODE")
        aktiv = modell.objects.filter(spiegel_q())
        fehlend = list(
            through.objects.filter(
                ~Exists(aktiv.filter(user_id=OuterRef("sessionuser_id"), role_id=OuterRef("sessionrole_id")))
            ).values_list("sessionuser_id", "sessionrole_id", "sessionuser__tenant_id")
        )
        neu = [
            modell(tenant_id=mandant, user_id=konto, role_id=rolle, source="migration", note=VERMERK_ABGLEICH)
            for konto, rolle, mandant in fehlend
        ]
        if neu:
            modell.objects.bulk_create(neu, ignore_conflicts=True)
        verwaist = list(
            aktiv.filter(
                ~Exists(through.objects.filter(sessionuser_id=OuterRef("user_id"), sessionrole_id=OuterRef("role_id")))
            )
        )
        if verwaist:
            modell.objects.filter(pk__in=[z.pk for z in verwaist]).update(revoked_at=timezone.now())
        # Auch nachgeholte Änderungen melden: Ein Entzug, den ein älteres Image nicht gemeldet hat, fehlte sonst dauerhaft
        schalter = modi({z.tenant_id for z in neu} | {z.tenant_id for z in verwaist}, registry=registry)
        if not _alle_aus(schalter):
            melden(modell.objects.filter(pk__in=[z.pk for z in neu]), VERGEBEN, schalter=schalter)
            melden(verwaist, AUFGEHOBEN, schalter=schalter)
    return {"angelegt": len(fehlend), "aufgehoben": len(verwaist)}


def post_migrate_abgleichen(sender: Any, apps: Any = None, **kwargs: Any) -> None:
    """Nach jedem ``migrate``: Änderungen eines älteren Images an ``SessionUser.roles`` in den Spiegel übernehmen."""
    try:
        zahlen = abgleichen(apps)
    except Exception:
        # Ein Fehler hier darf den Deploy nicht abbrechen; der nächste Lauf versucht es erneut
        logger.exception("Rollenzuweisungen: Abgleich nach migrate fehlgeschlagen.")
        return
    if any(zahlen.values()):
        logger.info(
            "Rollenzuweisungen abgeglichen: %s angelegt, %s aufgehoben.", zahlen["angelegt"], zahlen["aufgehoben"]
        )


def _bereich_pruefen(session_user: Any, art: str, kennung: Any) -> None:
    from apps.session.models import SessionRoleAssignment

    if art == SessionRoleAssignment.SCOPE_TENANT:
        if kennung is not None:
            raise ValueError("Für den ganzen Mandanten gibt es keine Kennung des Geltungsbereichs.")
        return
    if art not in (KOERPERSCHAFT, GREMIUM, AMT) or kennung is None:
        raise ValueError("Unbekannter Geltungsbereich.")
    if not bereichsbaum(session_user.tenant).kennt(bereich(art, kennung)):
        raise ValueError("Der Geltungsbereich gehört nicht zu diesem Mandanten.")


@transaction.atomic
def zuweisen(
    session_user: Any,
    rolle: Any,
    *,
    bereich_art: str = "mandant",
    bereich_kennung: Any = None,
    gueltig_von: date | None = None,
    gueltig_bis: date | None = None,
    quelle: str = "manuell",
    vermerk: str = "",
    von: Any = None,
    zustaendig: bool = False,
) -> Any:
    """
    Eine Rolle zuweisen. Mandantenweit und unbefristet heißt: Eintrag in ``SessionUser.roles`` mit Spiegel.

    Administrator-Rollen nur mandantenweit und unbefristet; Rolle, Konto und Geltungsbereich aus demselben Mandanten.
    ``zustaendig`` nur bei einem Amt: Die Person zeichnet für das Amt mit und gibt Stellungnahmen ab (``rechte.aemter``).
    Rechteprüfung (nur innerhalb der eigenen Rechte) und Prüfprotokoll liegen beim Aufrufer.
    """
    from apps.session.models import SessionRoleAssignment

    if rolle.tenant_id != session_user.tenant_id:
        raise ValueError("Die Rolle gehört nicht zu diesem Mandanten.")
    if gueltig_von and gueltig_bis and gueltig_bis < gueltig_von:
        raise ValueError("Das Ende liegt vor dem Beginn.")
    if zustaendig and bereich_art != SessionRoleAssignment.SCOPE_DEPARTMENT:
        raise ValueError("Zuständig ist man nur für ein Amt.")
    _bereich_pruefen(session_user, bereich_art, bereich_kennung)
    spiegel = bereich_art == SessionRoleAssignment.SCOPE_TENANT and gueltig_von is None and gueltig_bis is None
    if rolle.is_admin and not spiegel:
        raise ValueError("Administrator-Rollen werden nur mandantenweit und unbefristet zugewiesen.")
    if spiegel:
        vorhanden = SessionRoleAssignment.objects.filter(spiegel_q(), user=session_user, role=rolle).first()
        if vorhanden is not None:
            session_user.roles.add(rolle)
            return vorhanden
    zuweisung = SessionRoleAssignment.objects.create(
        tenant_id=session_user.tenant_id,
        user=session_user,
        role=rolle,
        scope_type=bereich_art,
        scope_id=bereich_kennung,
        valid_from=gueltig_von,
        valid_until=gueltig_bis,
        source=quelle,
        note=vermerk,
        created_by=von,
        responsible=zustaendig,
    )
    melden([zuweisung], VERGEBEN)
    if spiegel:
        session_user.roles.add(rolle)
    return zuweisung


@transaction.atomic
def aufheben(zuweisung: Any, *, von: Any = None) -> bool:
    """
    Eine Zuweisung aufheben (bleibt als Nachweis); beim Spiegel auch die Rolle aus ``SessionUser.roles``.

    Bedingt in einer Abfrage (nur solange nicht aufgehoben): Heben zwei Aufrufe gleichzeitig auf, gilt der erste;
    Zeitpunkt und Person der Aufhebung überschreibt keiner. ``True``, wenn dieser Aufruf aufgehoben hat.
    """
    from apps.session.models import SessionRoleAssignment

    jetzt = timezone.now()
    getroffen = SessionRoleAssignment.objects.filter(pk=zuweisung.pk, revoked_at__isnull=True).update(
        revoked_at=jetzt, revoked_by=von
    )
    if not getroffen:
        zuweisung.refresh_from_db(fields=["revoked_at", "revoked_by"])
        return False
    zuweisung.revoked_at, zuweisung.revoked_by = jetzt, von
    # ``update`` löst kein Signal aus: offene Seiten des Kontos prüfen ihre Rechte trotzdem sofort neu (Issue #1883)
    entzug.konten_melden([zuweisung.user_id])
    melden([zuweisung], AUFGEHOBEN)
    if zuweisung.is_mirror:
        zuweisung.user.roles.remove(zuweisung.role)
    return True


# =============================================================================
# Lesen für die Verwaltung der Zuweisungen (Oberfläche, Issue #775)
# =============================================================================


def bereichsauswahl(tenant: Any) -> dict[str, list[tuple[str, str]]]:
    """Wählbare Geltungsbereiche des Mandanten je Art: (Kennung, Name), nach Namen sortiert."""
    from apps.session.models import SessionBody, SessionOrganization

    def nach_namen(zeilen: Iterable[tuple[Any, Any]]) -> list[tuple[str, str]]:
        # Die Namen sind verschlüsselt (#1695): sortiert wird nach dem Entschlüsseln, nicht in der Datenbank
        return sorted(((str(pk), str(name or "")) for pk, name in zeilen), key=lambda eintrag: eintrag[1].casefold())

    gremien = SessionOrganization.objects.filter(tenant=tenant)
    return {
        KOERPERSCHAFT: nach_namen(SessionBody.objects.filter(tenant=tenant).values_list("pk", "name")),
        GREMIUM: nach_namen(gremien.exclude(organization_type="department").values_list("pk", "name")),
        AMT: nach_namen(gremien.filter(organization_type="department").values_list("pk", "name")),
    }


def aktive_zuweisungen(session_user: Any) -> list[tuple[Any, str]]:
    """
    Nicht aufgehobene Zuweisungen mit Geltungsbereich oder Frist eines Zugangs, mit dem Namen des Bereichs (ältere
    zuerst). Die Rollen ohne Geltungsbereich und Frist stehen in ``SessionUser.roles``.
    """
    from apps.session.models import SessionRoleAssignment

    zeilen = list(
        SessionRoleAssignment.objects.filter(user=session_user, revoked_at__isnull=True)
        .exclude(spiegel_q())
        .select_related("role")
        .order_by("created_at")
    )
    namen = {
        (art, kennung): name
        for art, eintraege in bereichsauswahl(session_user.tenant).items()
        for kennung, name in eintraege
    }
    return [(zeile, namen.get((zeile.scope_type, str(zeile.scope_id)), "")) for zeile in zeilen]
