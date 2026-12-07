# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Sichtbarkeit, Freigaben und Ordner der Dokumente als Befehle (Issue #1590).

- Dokumente teilen: Sichtbarkeit, persönliche Freigaben an Mitglieder und Gäste, „Herunterladen erlauben“
  (Issue #582). Der Wechsel auf „Privat“ beendet persönliche Gast-Freigaben nur auf ausdrückliche Wahl.
- Ordner anlegen, ändern, verschieben, löschen; Dokumente in Ordner verschieben; Ordner für Gäste freigeben; Ordner
  als Quelle für KI-Entwürfe freigeben (Wissensbasis, Issue #1488).

Rechte wie bisher an den Views (``apps/work/motions/views/actions.py``, ``list.py``): Teilen braucht das
Freigaberecht am Dokument (``Motion.can_share``), Ordner verwaltet die Person, die ihn angelegt hat, mit dem Recht
„Dokumente anlegen“, fremde nur mit „Organisation bearbeiten“; „Nichtöffentliche Vorgänge“ verwaltet Work selbst.
"""

from __future__ import annotations

from typing import Any, Final, cast

from django.core.exceptions import ValidationError

from hub.commands import CommandError, HandlerResult, Problem

from .. import echtzeit
from ..motions import ereignisse, freigaben
from ..motions.models import DocumentFolder, FolderGuestShare, Motion, MotionShare
from ..motions.services import lock_for_save
from . import Kontext, befehl
from .antraege import DOKUMENT, KEINE_BERECHTIGUNG, dokument
from .antrag_details import benachrichtigen, zielordner

TEILEN: Final = "work.document.share"
FREIGABE_ENTZIEHEN: Final = "work.share.delete"
FREIGABE_AENDERN: Final = "work.share.update"
AUSWAHL_VERSCHIEBEN: Final = "work.document.move_selection"
ORDNER_ANLEGEN: Final = "work.folder.create"
ORDNER_AENDERN: Final = "work.folder.update"
ORDNER_LOESCHEN: Final = "work.folder.delete"
ORDNER_KI_QUELLE: Final = "work.folder.set_ki_source"
ORDNERFREIGABE_SPEICHERN: Final = "work.foldershare.save"
ORDNERFREIGABE_ENTZIEHEN: Final = "work.foldershare.delete"
ORDNERFREIGABE_AENDERN: Final = "work.foldershare.update"

#: Art des Problems, wenn eine Adresse zu keinem Mitglied gehört; die Oberfläche nennt dann die Adresse
KEIN_MITGLIED_ART: Final = "kein-mitglied"
KEIN_MITGLIED: Final = "Die Adresse gehört zu keinem Mitglied und keinem Gast dieser Organisation."
#: Art des Problems, wenn der Wechsel auf „Privat“ persönliche Gast-Freigaben berührt (Erweiterung ``guests``)
GAESTE_WAEHLEN_ART: Final = "gastfreigaben-offen"
FREIGABE_UNBEKANNT: Final = "Die Freigabe ist nicht bekannt."
ORDNER_UNBEKANNT: Final = "Ordner nicht gefunden"
KEIN_ORDNERRECHT: Final = "Keine Berechtigung für diesen Ordner."
NAME_FEHLT: Final = "Name ist erforderlich."
NICHTOEFFENTLICH_KEINE_QUELLE: Final = (
    "Ordner mit nichtöffentlichen Vorgängen und Ordner darunter lassen sich nicht als Quelle für Entwürfe freigeben."
)
NUR_GAESTE: Final = "Ordner-Freigaben gelten nur für Gastzugänge. Mitglieder sehen Dokumente über die Sichtbarkeit."


def ordner_verwalten_erlaubt(membership: Any, ordner: DocumentFolder) -> bool:
    """
    Ordner verwalten (umbenennen, verschieben, löschen, freigeben): eigene Ordner mit dem Recht „Dokumente anlegen“,
    fremde nur mit „Organisation bearbeiten“. „Nichtöffentliche Vorgänge“ verwaltet Work selbst (#873).
    """
    if ordner.sworn_in_only:
        return False
    if membership.has_permission("organization.edit"):
        return True
    return bool(ordner.created_by_id == membership.id and membership.has_permission("motions.create"))


def _mitglied_zur_adresse(kontext: Kontext, adresse: str) -> Any:
    """
    Aktive Mitgliedschaft (auch Gast) zu einer Adresse in dieser Organisation, sonst 422 mit fester Meldung.

    Wie bei der Anmeldung zählt jede Schreibweise, bei Mehrdeutigkeit gibt es kein Konto (Issue #1397). Eine Antwort für
    alle anderen Adressen: Ob zu einer Adresse ein Konto besteht, geht daraus nicht hervor.
    """
    from apps.accounts.models import User
    from apps.tenants.models import Membership

    konto = User.objects.find_by_email(adresse) if adresse else None
    mitglied = (
        Membership.objects.filter(user=konto, organization=kontext.organization, is_active=True).first()
        if konto is not None
        else None
    )
    if mitglied is None:
        raise CommandError(
            Problem(
                status=422,
                kind=KEIN_MITGLIED_ART,
                detail=KEIN_MITGLIED,
                errors=({"pointer": "/email", "detail": KEIN_MITGLIED},),
            )
        )
    return mitglied


def _download(kontext: Kontext) -> dict[str, bool]:
    """„Herunterladen erlauben“ nur, wenn angegeben; neue Freigaben erlauben es ohne Angabe (Modell)."""
    if "allow_download" not in kontext.inhalt:
        return {}
    return {"allow_download": bool(kontext.inhalt["allow_download"])}


# =============================================================================
# Dokumente teilen
# =============================================================================


@befehl(TEILEN, recht="motions.share")
def teilen(kontext: Kontext) -> HandlerResult:
    """
    Sichtbarkeit ändern und bei „Geteilt“ oder „Organisation“ eine Person mit Stufe freigeben (Teilen-Dialog).

    Der Wechsel auf „Privat“ an einem nicht privaten Dokument mit persönlichen Gast-Freigaben braucht die Wahl
    ``guest_shares`` (beenden oder behalten), sonst 409 mit den Namen der Gäste (``guests``) und ohne Änderung.
    """
    from apps.work.notifications.services import NotificationHub

    motion = dokument(kontext)
    membership = kontext.membership
    if not motion.can_share(membership):
        raise CommandError.of(403, "keine-berechtigung", KEINE_BERECHTIGUNG)
    # Zeilensperre: Zwischen dem Lesen der Gast-Freigaben und ihrem Beenden legt keine gleichzeitige Anfrage eine neue
    # an, die den Wechsel auf „Privat“ überlebt
    motion = lock_for_save(motion)

    sichtbarkeit = kontext.inhalt.get("visibility")
    if sichtbarkeit:
        if sichtbarkeit == "private":
            # Persönliche Freigaben an Gäste gelten auch an privaten Dokumenten (Issue #582): erst die ausdrückliche
            # Wahl beendet oder behält sie. An einem schon privaten Dokument ist die Wahl freiwillig.
            gast_freigaben = freigaben.personal_guest_shares(motion)
            wahl = kontext.inhalt.get("guest_shares")
            if gast_freigaben and not wahl and motion.visibility != "private":
                namen = freigaben.guest_share_names(gast_freigaben)
                satz = (
                    "Dieses Dokument ist persönlich für Gäste freigegeben: "
                    + ", ".join(namen)
                    + ". Bitte wählen Sie im Dialog, ob diese Freigaben enden oder bestehen bleiben."
                )
                raise CommandError.of(409, GAESTE_WAEHLEN_ART, satz, guests=namen)
            if wahl == freigaben.GUEST_SHARES_REVOKE:
                freigaben.revoke_shares(gast_freigaben)
            # Freigaben an andere Organisationen enden mit „Privat“ immer (privat heißt privat, Issue #582)
            from .organisationsfreigaben import bei_privat_entziehen

            bei_privat_entziehen(kontext, motion)
        vorher = motion.visibility
        motion.visibility = sichtbarkeit
        # Nur die Sichtbarkeit: Ein gleichzeitig geänderter Status oder Ordner bleibt, wie er ist
        motion.save(update_fields=["visibility", "updated_at"])
        if vorher != sichtbarkeit:
            kontext.protokoll("update", motion, beschreibung=DOKUMENT, sichtbarkeit=sichtbarkeit)

    adresse = str(kontext.inhalt.get("email") or "").strip()
    # Personen erhalten eine Freigabe an geteilten und an organisationsweiten Dokumenten (Issue #1820): Gäste öffnen ein
    # organisationsweites Dokument nur über ihre persönliche Freigabe, Mitglieder bekommen damit eine höhere Stufe. Ohne
    # Angabe zählt die gespeicherte Sichtbarkeit; ein privates Dokument wird über „Geteilt“ freigegeben.
    if adresse and (sichtbarkeit or motion.visibility) in ("shared", "organization"):
        ziel = _mitglied_zur_adresse(kontext, adresse)
        stufe = kontext.inhalt.get("level") or "view"
        bisher = MotionShare.objects.filter(motion=motion, scope="user", user=ziel.user).first()
        freigabe, _ = MotionShare.objects.update_or_create(
            motion=motion,
            scope="user",
            user=ziel.user,
            defaults={"level": stufe, "created_by": membership.user, **_download(kontext)},
        )
        kontext.protokoll(
            "update" if bisher else "create", freigabe, beschreibung="Freigabe eines Dokuments", stufe=stufe
        )
        # Benachrichtigung bei neuer Freigabe oder geänderter Stufe (Issue #75)
        if (bisher is None or bisher.level != stufe) and not ereignisse.melden(
            ereignisse.FREIGEGEBEN, motion, membership, member=ziel.id, level=stufe
        ):
            benachrichtigen(lambda: NotificationHub.notify_document_shared(motion, ziel, stufe, membership))
    return kontext.quittung(motion, visibility=motion.visibility)


def _dokument_freigabe(kontext: Kontext, **filter: Any) -> MotionShare:
    freigabe: MotionShare = kontext.hole(
        MotionShare.objects.select_related("motion"),
        kontext.inhalt["share"],
        meldung=FREIGABE_UNBEKANNT,
        sperren=True,
        motion__organization=kontext.organization,
        **filter,
    )
    # Freigaberecht am Dokument oder – bei persönlichen Gast-Freigaben – Gast-Verwaltung (Issue #77)
    if not freigaben.may_manage_document_share(kontext.membership, freigabe):
        raise CommandError.of(403, "keine-berechtigung", KEINE_BERECHTIGUNG)
    return freigabe


@befehl(FREIGABE_ENTZIEHEN, recht="motions.share")
def freigabe_entziehen(kontext: Kontext) -> HandlerResult:
    """Freigabe eines Dokuments entziehen; offene Bearbeitungen der Person werden getrennt (Signal)."""
    freigabe = _dokument_freigabe(kontext)
    quittung = kontext.quittung(freigabe)
    kontext.protokoll("delete", freigabe, beschreibung="Freigabe eines Dokuments")
    freigabe.delete()
    return quittung


@befehl(FREIGABE_AENDERN, recht="motions.share")
def freigabe_aendern(kontext: Kontext) -> HandlerResult:
    """„Herunterladen erlauben“ einer persönlichen Freigabe an- oder abschalten (Issue #582)."""
    freigabe = _dokument_freigabe(kontext, scope="user")
    erlaubt = bool(kontext.inhalt["allow_download"])
    freigaben.set_allow_download(freigabe, erlaubt)
    kontext.protokoll("update", freigabe, beschreibung="Freigabe eines Dokuments", herunterladen=erlaubt)
    return kontext.quittung(freigabe, allow_download=erlaubt)


# =============================================================================
# Dokumente verschieben (Mehrfachauswahl)
# =============================================================================


@befehl(AUSWAHL_VERSCHIEBEN, recht="motions.edit")
def auswahl_verschieben(kontext: Kontext) -> HandlerResult:
    """
    Mehrere Dokumente in einen Ordner verschieben. Verschoben wird nur, was die Person bearbeiten darf und was den
    Bereich „Nichtöffentliche Vorgänge“ nicht berührt; in einen für Gäste freigegebenen Ordner nur mit Freigaberecht.
    Die Sichtbarkeit der Dokumente ändert sich nicht. Die Quittung nennt die Zahl (``moved``).
    """
    ziel = zielordner(kontext, kontext.inhalt.get("folder"))
    dokumente = (
        Motion.objects.select_for_update(of=("self",))
        .filter(organization=kontext.organization, id__in=list(kontext.inhalt["documents"]))
        .exclude(status="deleted")
    )
    verschoben = 0
    bisherige: set[tuple[Any, str]] = set()
    # Echtzeit (#1821): Hinweise an die Dokumentenlisten am Ende gemeinsam bestimmen, nicht je Dokument
    with echtzeit.dokumente_gesammelt():
        for motion in dokumente:
            if motion.folder_move_denied(ziel):
                continue
            if (
                motion.can_edit(kontext.membership)
                and not motion.guest_folder_move_denied(ziel, kontext.membership)
                and not motion.ki_folder_move_denied(ziel, kontext.membership)
            ):
                bisherige.add((motion.folder_id, motion.visibility))
                motion.folder = ziel
                motion.save(update_fields=["folder", "updated_at"])
                kontext.protokoll("update", motion, beschreibung=DOKUMENT, ordner=str(ziel.pk) if ziel else "")
                verschoben += 1
        echtzeit.ordner_verlassen(kontext.organization.pk, bisherige)
    return HandlerResult(
        reference=str(ziel.pk) if ziel else str(kontext.organization.pk),
        aggregate_id=ziel.pk if ziel else None,
        data={"moved": verschoben},
    )


# =============================================================================
# Ordner
# =============================================================================


def _ordner(kontext: Kontext, kennung: Any = None, *, sperren: bool = False) -> DocumentFolder:
    """Ordner der Organisation, den die Person sieht; sonst 404 (auch „Nichtöffentliche Vorgänge“ ohne Vereidigung)."""
    ordner: DocumentFolder = kontext.hole(
        cast(Any, DocumentFolder).visible_to(kontext.organization, kontext.membership),
        kennung if kennung is not None else kontext.inhalt["folder"],
        meldung=ORDNER_UNBEKANNT,
        sperren=sperren,
    )
    return ordner


def _verwaltbar(kontext: Kontext, ordner: DocumentFolder) -> DocumentFolder:
    if not ordner_verwalten_erlaubt(kontext.membership, ordner):
        raise CommandError.of(403, "keine-berechtigung", KEIN_ORDNERRECHT)
    return ordner


def _pruefen_und_speichern(ordner: DocumentFolder, **optionen: Any) -> None:
    """Speichern unter der Sperre der Verschiebungen; Verstöße (Tiefe, Kreis) als Satz am Ordner."""
    try:
        ordner.save_checked(**optionen)
    except ValidationError as fehler:
        satz = " ".join(m for meldungen in fehler.message_dict.values() for m in meldungen)
        raise CommandError.rule(satz, "parent") from fehler


@befehl(ORDNER_ANLEGEN, recht="motions.create")
def ordner_anlegen(kontext: Kontext) -> HandlerResult:
    """Ordner anlegen, auf der obersten Ebene oder in einem Ordner."""
    oben = _ordner(kontext, kontext.inhalt["parent"]) if kontext.inhalt.get("parent") else None
    name = str(kontext.inhalt.get("name") or "").strip()
    if not name:
        raise CommandError.rule(NAME_FEHLT, "name")
    ordner = DocumentFolder(
        organization=kontext.organization,
        name=name,
        parent=oben,
        color=kontext.inhalt.get("color") or "",
        created_by=kontext.membership,
        position=DocumentFolder.objects.filter(organization=kontext.organization, parent=oben).count(),
    )
    _pruefen_und_speichern(ordner)
    kontext.protokoll("create", ordner)
    return kontext.quittung(ordner)


@befehl(ORDNER_AENDERN, recht=("motions.create", "organization.edit"), alle=False)
def ordner_aendern(kontext: Kontext) -> HandlerResult:
    """Ordner umbenennen, Farbe ändern oder verschieben (``parent``: leer = oberste Ebene); nur genannte Felder."""
    ordner = _verwaltbar(kontext, _ordner(kontext, sperren=True))
    inhalt = kontext.inhalt
    name = str(inhalt.get("name") or "").strip()
    if name:
        ordner.name = name
    if "color" in inhalt:
        ordner.color = inhalt["color"] or ""
    if "parent" in inhalt:
        oben = _ordner(kontext, inhalt["parent"]) if inhalt["parent"] else None
        # Unter einen für Gäste freigegebenen Ordner nur, wer die Dokumente darunter freigeben darf
        if (oben.id if oben else None) != ordner.parent_id:
            grund = ordner.guest_move_denied(oben, kontext.membership)
            if grund:
                raise CommandError.rule(grund, "parent")
        ordner.parent = oben
    _pruefen_und_speichern(ordner, mover=kontext.membership)
    kontext.protokoll("update", ordner)
    return kontext.quittung(ordner)


@befehl(ORDNER_KI_QUELLE, recht=("motions.create", "organization.edit"), alle=False)
def ordner_ki_quelle(kontext: Kontext) -> HandlerResult:
    """
    Ordner als Quelle für KI-Entwürfe freigeben oder die Freigabe zurücknehmen (Wissensbasis, Issue #1488, Schritt 4):
    Abschnitte der organisationsweiten Dokumente darin und darunter dürfen dann an den KI-Dienst gehen
    (``apps.work.ris.wissensbasis``). Verwaltet wird wie jeder Ordner; „Nichtöffentliche Vorgänge“ und Ordner darunter
    nie.
    """
    ordner = _verwaltbar(kontext, _ordner(kontext, sperren=True))
    freigeben = bool(kontext.inhalt["source"])
    if freigeben and ordner.is_sworn_in_only():
        raise CommandError.rule(NICHTOEFFENTLICH_KEINE_QUELLE, "source")
    if ordner.ki_quelle != freigeben:
        ordner.ki_quelle = freigeben
        ordner.save(update_fields=["ki_quelle"])
        kontext.protokoll("update", ordner)
    return kontext.quittung(ordner, source=freigeben)


@befehl(ORDNER_LOESCHEN, recht=("motions.create", "organization.edit"), alle=False)
def ordner_loeschen(kontext: Kontext) -> HandlerResult:
    """Ordner löschen: Dokumente und Unterordner wandern in den übergeordneten Ordner bzw. auf die oberste Ebene."""
    ordner = _verwaltbar(kontext, _ordner(kontext, sperren=True))
    quittung = kontext.quittung(ordner, parent=str(ordner.parent_id) if ordner.parent_id else None)
    kontext.protokoll("delete", ordner)
    cast(Any, ordner).delete()
    return quittung


# =============================================================================
# Ordner für Gäste freigeben
# =============================================================================


@befehl(ORDNERFREIGABE_SPEICHERN, recht=("guests.manage", "motions.share"), alle=False)
def ordnerfreigabe_speichern(kontext: Kontext) -> HandlerResult:
    """
    Ordner für einen Gast freigeben oder die Stufe ändern. Die Freigabe gilt für alle Unterordner, auch künftige, und
    dort für die organisationsweiten und geteilten Dokumente der freigebenden Person, nie für private (Issue #582).
    """
    from apps.work.notifications.services import NotificationHub

    ordner = _ordner(kontext, sperren=True)
    if not ordner_verwalten_erlaubt(kontext.membership, ordner):
        raise CommandError.of(403, "keine-berechtigung", KEIN_ORDNERRECHT)
    ziel = _mitglied_zur_adresse(kontext, str(kontext.inhalt.get("email") or "").strip())
    # Ordner-Freigaben wirken nur für Gastzugänge; Mitglieder sehen Dokumente über deren Sichtbarkeit
    if not ziel.is_guest:
        raise CommandError.rule(NUR_GAESTE, "email")
    stufe = kontext.inhalt.get("level") or "view"
    bisher = FolderGuestShare.objects.filter(folder=ordner, user=ziel.user).first()
    freigabe, _ = FolderGuestShare.objects.update_or_create(
        folder=ordner,
        user=ziel.user,
        defaults={"level": stufe, "created_by": kontext.membership.user, **_download(kontext)},
    )
    kontext.protokoll("update" if bisher else "create", freigabe, beschreibung="Freigabe eines Ordners", stufe=stufe)
    if bisher is None or bisher.level != stufe:
        membership = kontext.membership
        benachrichtigen(lambda: NotificationHub.notify_folder_shared(ordner, ziel, stufe, membership))
    return kontext.quittung(freigabe, folder=str(ordner.pk))


def _ordnerfreigabe(kontext: Kontext) -> FolderGuestShare:
    freigabe: FolderGuestShare = kontext.hole(
        FolderGuestShare.objects.select_related("folder"),
        kontext.inhalt["share"],
        meldung=FREIGABE_UNBEKANNT,
        sperren=True,
        folder__organization=kontext.organization,
    )
    if not ordner_verwalten_erlaubt(kontext.membership, freigabe.folder):
        raise CommandError.of(403, "keine-berechtigung", KEIN_ORDNERRECHT)
    return freigabe


@befehl(ORDNERFREIGABE_ENTZIEHEN, recht=("guests.manage", "motions.share"), alle=False)
def ordnerfreigabe_entziehen(kontext: Kontext) -> HandlerResult:
    """Freigabe eines Ordners entziehen."""
    freigabe = _ordnerfreigabe(kontext)
    quittung = kontext.quittung(freigabe, folder=str(freigabe.folder_id))
    kontext.protokoll("delete", freigabe, beschreibung="Freigabe eines Ordners")
    freigabe.delete()
    return quittung


@befehl(ORDNERFREIGABE_AENDERN, recht=("guests.manage", "motions.share"), alle=False)
def ordnerfreigabe_aendern(kontext: Kontext) -> HandlerResult:
    """„Herunterladen erlauben“ einer Ordner-Freigabe an- oder abschalten (Issue #582)."""
    freigabe = _ordnerfreigabe(kontext)
    erlaubt = bool(kontext.inhalt["allow_download"])
    freigaben.set_allow_download(freigabe, erlaubt)
    kontext.protokoll("update", freigabe, beschreibung="Freigabe eines Ordners", herunterladen=erlaubt)
    return kontext.quittung(freigabe, allow_download=erlaubt)
