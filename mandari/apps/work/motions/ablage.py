# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Dokumentenablage wie in einem Cloud-Speicher (Issue #1820).

Was die Dokumentenliste über Ordner, Auswahl und die Aktionen je Zeile wissen muss, und die Angaben für den zentralen
Dialog „Teilen“ von Dokumenten und Ordnern (Entscheidung vom 29.09.2026 in #582: ein Dialog für Personen, Gäste und
andere Organisationen). Hier stehen keine Zugriffsregeln: Jede Aktion läuft über die bestehenden Befehle, die alles
prüfen. Die Angaben je Zeile blenden nur Menüpunkte aus, die die Person sicher nicht ausführen darf.

Ordner wie in einem Cloud-Speicher
    Ein geöffneter Ordner zeigt seine Unterordner und seine eigenen Dokumente. Suche und Filter erfassen auch die
    Unterordner, ebenso ``?unterordner=1`` (wie die Liste vor #1820). „Alle Dokumente“ bleibt die Gesamtliste.
"""

from __future__ import annotations

import copy
from typing import Any, Final, cast

from django.http import QueryDict

from .models import DocumentFolder, FolderGuestShare, Motion, MotionShare, OrganizationShare

#: Parameter der Dokumentenliste, mit denen ein geöffneter Ordner auch seine Unterordner durchsucht
FILTER_PARAMETER: Final = ("q", "status", "type", "thema", "verantwortlich", "mine")

#: Stufen im Dialog „Teilen“ (Verwalten bleibt bei Autor:in und „alle Anträge bearbeiten“)
STUFEN: Final = (("view", "Lesen"), ("comment", "Kommentieren"), ("edit", "Bearbeiten"))
STUFE_TEXT: Final = dict(STUFEN) | {"admin": "Verwalten"}


def mit_unterordnern(parameter: QueryDict) -> bool:
    """Erfasst die Liste im geöffneten Ordner auch die Unterordner? Bei Suche, einem Filter oder ``?unterordner=1``."""
    if parameter.get("unterordner") == "1":
        return True
    return any(wert.strip() for name in FILTER_PARAMETER for wert in parameter.getlist(name))


def gesperrte_ordner(eintraege: list[tuple[DocumentFolder, int]]) -> set[Any]:
    """
    Kennungen der Ordner im Bereich „Nichtöffentliche Vorgänge“ (der Ordner selbst oder ein übergeordneter, #873) aus
    der Vorordnungsliste ``[(ordner, tiefe)]`` – ohne weitere Abfragen.
    """
    gesperrt: set[Any] = set()
    for ordner, _tiefe in eintraege:
        if ordner.sworn_in_only or ordner.parent_id in gesperrt:
            gesperrt.add(ordner.id)
    return gesperrt


class Zeilenaktionen:
    """
    Welche Menüpunkte eine Zeile der Dokumentenliste zeigt. Nur aus den Rechten der Rolle und den Feldern des
    Dokuments, ohne Abfrage je Zeile; im Zweifel wird der Punkt gezeigt, und der Befehl entscheidet.

    - In den Papierkorb: eigene Dokumente mit „Eigene Anträge bearbeiten“, sonst „Anträge löschen“ (``can_delete``).
    - Teilen: „Dokumente teilen“ und Verwaltungsrecht (eigene oder „alle Anträge bearbeiten“), nie nichtöffentlich.
    - Verschieben: „Eigene Anträge bearbeiten“, nie aus „Nichtöffentliche Vorgänge“ heraus.
    """

    def __init__(self, membership: Any, gesperrt: set[Any]) -> None:
        self.membership_id = membership.pk
        self.gast = bool(getattr(membership, "is_guest", False))
        self.bearbeiten = membership.has_permission("motions.edit")
        self.alle_bearbeiten = membership.has_permission("motions.edit_all")
        self.loeschen = membership.has_permission("motions.delete")
        self.teilen = membership.has_permission("motions.share")
        self.gesperrt = gesperrt

    def fuer(self, motion: Motion) -> dict[str, bool]:
        eigen = motion.author_id == self.membership_id
        nichtoeffentlich = motion.folder_id in self.gesperrt
        return {
            "loeschen": not self.gast and ((eigen and self.bearbeiten) or self.loeschen),
            "teilen": not self.gast and self.teilen and not nichtoeffentlich and (eigen or self.alle_bearbeiten),
            "verschieben": not self.gast and self.bearbeiten and not nichtoeffentlich,
        }

    def anheften(self, motions: list[Motion]) -> None:
        """Angaben je Dokument als ``motion.ablage`` (für die Vorlagen)."""
        for motion in motions:
            motion.ablage = self.fuer(motion)  # type: ignore[attr-defined]


def unterordner(aktuell: DocumentFolder | None, ordner_eintraege: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Einträge der direkten Unterordner des geöffneten Ordners (aus ``folder_entries``, samt Zähler und Rechten)."""
    if aktuell is None:
        return []
    return [eintrag for eintrag in ordner_eintraege if eintrag["folder"].parent_id == aktuell.id]


def ordner_daten(ordner_eintraege: list[dict[str, Any]], gesperrt: set[Any]) -> list[dict[str, Any]]:
    """Ordnerbaum für die Alpine-Komponente (Verschieben per Dialog und Ziehen): Kennung, Eltern, Name, Farbe."""
    return [
        {
            "id": str(eintrag["folder"].id),
            "parent": str(eintrag["folder"].parent_id or ""),
            "name": eintrag["folder"].name,
            "color": eintrag["folder"].color,
            "locked": eintrag["folder"].id in gesperrt,
            "manage": eintrag["can_manage"],
        }
        for eintrag in ordner_eintraege
    ]


# =============================================================================
# Dialog „Teilen“
# =============================================================================


def sichtbares_dokument(membership: Any, kennung: Any) -> Motion | None:
    """Dokument, das ``membership`` sieht (``Motion.visible_to``), samt Beteiligten und Ordner; sonst ``None``."""
    sichtbar = cast(Any, Motion).visible_to(membership)
    return cast(
        "Motion | None",
        sichtbar.select_related("author__user", "responsible__user", "folder", "organization")
        .filter(pk=kennung)
        .first(),
    )


def dokumentfreigabe(motion: Motion, kennungen: list[str]) -> MotionShare | None:
    """Persönliche Freigabe (an Mitglied oder Gast) genau dieses Dokuments; sonst ``None``."""
    return MotionShare.objects.filter(pk__in=kennungen, motion=motion, scope="user").select_related("user").first()


def persoenlich_freigegeben(motion: Motion, adresse: str) -> bool:
    """Hat die Person mit dieser Adresse eine persönliche Freigabe des Dokuments? (Adressen sind verschlüsselt.)"""
    from django.contrib.auth import get_user_model

    konten = cast(Any, get_user_model()).objects.mit_email(adresse)
    return MotionShare.objects.filter(motion=motion, scope="user", user__in=konten).exists()


def ordnerfreigabe(folder: DocumentFolder, kennungen: list[str]) -> FolderGuestShare | None:
    """Freigabe an einen Gast genau dieses Ordners (nicht eines übergeordneten); sonst ``None``."""
    return FolderGuestShare.objects.filter(pk__in=kennungen, folder=folder).select_related("user").first()


def _mitgliedschaften(organization: Any, user_ids: set[Any]) -> dict[Any, Any]:
    """Mitgliedschaften (auch Gäste) der Organisation je Nutzer, für Namen und die Kennzeichnung „Gast“."""
    from apps.tenants.models import Membership

    if not user_ids:
        return {}
    return {
        membership.user_id: membership
        for membership in Membership.objects.filter(organization=organization, user_id__in=user_ids).select_related(
            "user"
        )
    }


def _person(user: Any, membership: Any) -> dict[str, Any]:
    return {
        "name": user.get_display_name() if user is not None else "Entferntes Konto",
        "email": getattr(user, "email", ""),
        "gast": bool(membership is not None and membership.is_guest),
        "aktiv": bool(membership is not None and membership.is_active),
    }


def vorschlaege(organization: Any, *, nur_gaeste: bool = False) -> list[dict[str, Any]]:
    """Aktive Mitglieder und Gäste der Organisation für die Auswahl im Dialog (Name, Adresse, Gast)."""
    from apps.common.feldverschluesselung import sortiert
    from apps.tenants.models import Membership

    abfrage = Membership.objects.filter(organization=organization, is_active=True).select_related("user")
    if nur_gaeste:
        abfrage = abfrage.filter(is_guest=True)
    return [
        {"name": m.user.get_display_name(), "email": m.user.email, "gast": m.is_guest}
        for m in sortiert(abfrage, "user__first_name", "user__last_name")
    ]


def dokument_freigaben(motion: Motion, membership: Any) -> dict[str, Any]:
    """
    Angaben für den Dialog „Teilen“ eines Dokuments: Beteiligte (Autor:in, Federführung, Mitarbeit), persönliche
    Freigaben an Mitglieder und Gäste, Gäste über Ordner-Freigaben (nur zur Ansicht) und Freigaben an andere
    Organisationen.
    """
    from . import organisationsfreigaben

    persoenlich = list(
        MotionShare.objects.filter(motion=motion, scope="user").select_related("user").order_by("created_at")
    )
    mitglieder = _mitgliedschaften(motion.organization, {share.user_id for share in persoenlich})
    personen = [
        {
            **_person(share.user, mitglieder.get(share.user_id)),
            "freigabe": share,
            "stufe": STUFE_TEXT.get(share.level, share.level),
        }
        for share in persoenlich
    ]

    beteiligte = []
    if motion.author is not None:
        beteiligte.append({"name": motion.author.user.get_display_name(), "rolle": "Autor:in"})
    if motion.responsible is not None and motion.responsible_id != motion.author_id:
        beteiligte.append({"name": motion.responsible.user.get_display_name(), "rolle": "Federführung"})
    for beteiligt in motion.contributors.select_related("user"):
        if beteiligt.pk not in (motion.author_id, motion.responsible_id):
            beteiligte.append({"name": beteiligt.user.get_display_name(), "rolle": "Mitarbeit"})

    gast_freigaben = [person for person in personen if person["gast"]]
    return {
        "personen": personen,
        "beteiligte": beteiligte,
        "ueber_ordner": _gaeste_ueber_ordner(motion),
        "gast_freigaben": gast_freigaben,
        "organisationen": organisationsfreigaben.ausgehende(motion.organization, motion=motion),
        "vorschlaege": vorschlaege(motion.organization),
        "stufen": STUFEN,
        "darf_einladen": membership.has_permission("guests.invite"),
    }


def _gaeste_ueber_ordner(motion: Motion) -> list[dict[str, str]]:
    """
    Gäste über Ordner-Freigaben mit ihrer wirksamen Stufe wie in Motion._guest_shares: Eine Freigabe, die das Dokument
    nicht erfasst oder an ihm nichts gibt (die freigebende Person sieht es selbst nicht), fehlt hier.
    """
    if motion.folder is None:
        return []
    gaeste = []
    ordner = [motion.folder, *motion.folder.iter_ancestors()]
    for share in FolderGuestShare.objects.filter(folder__in=ordner).select_related("user", "folder"):
        if not motion._folder_share_applies(share.created_by_id):
            continue
        stufe = motion._folder_share_level(share.level, share.created_by_id)
        if stufe != "none":
            gaeste.append(
                {
                    "name": share.user.get_display_name(),
                    "ordner": share.folder.name,
                    "stufe": STUFE_TEXT.get(stufe, stufe),
                }
            )
    return gaeste


def sichtbar_beim_teilen(motion: Motion) -> list[str]:
    """
    Wer ein privates Dokument über Ordner-Freigaben zusätzlich sieht, sobald es auf „Bestimmte Personen“ wechselt:
    Ordner-Freigaben der Autor:in an Gäste und andere Organisationen gelten auch für ihre geteilten Dokumente
    (``Motion._folder_share_applies``). Leer, wenn das Dokument nicht privat ist; dann zeigt der Dialog sie schon.
    """
    if motion.visibility != "private" or motion.folder is None:
        return []
    geteilt = copy.copy(motion)
    geteilt.visibility = "shared"
    namen = [f"{gast['name']} (Gast)" for gast in _gaeste_ueber_ordner(geteilt)]
    ordner = [motion.folder_id, *(vorfahr.id for vorfahr in motion.folder.iter_ancestors())]
    organisationen = (
        OrganizationShare.objects.active()
        .filter(organization_id=motion.organization_id, motion__isnull=True, folder_id__in=ordner)
        .select_related("created_by", "recipient", "person__user", "koalition")
    )
    for share in organisationen:
        freigebend = share.created_by.user_id if share.created_by else None
        # Wie Motion._external_shares: erfasst und mit wirksamer Stufe
        if geteilt._folder_share_applies(freigebend) and geteilt._folder_share_level(share.level, freigebend) != "none":
            namen.append(share.empfaenger_name)
    return sorted(set(namen))


def ordner_freigaben(folder: DocumentFolder, membership: Any) -> dict[str, Any]:
    """
    Angaben für den Dialog „Teilen“ eines Ordners: Freigaben an Gäste (direkt und über übergeordnete Ordner, diese nur
    zur Ansicht) und Freigaben an andere Organisationen. Mitglieder sehen Dokumente über deren Sichtbarkeit.
    """
    from . import organisationsfreigaben

    direkt = list(
        FolderGuestShare.objects.filter(folder=folder).select_related("user", "created_by").order_by("created_at")
    )
    vorfahren = list(folder.iter_ancestors())
    geerbt = list(FolderGuestShare.objects.filter(folder__in=vorfahren).select_related("user", "folder"))
    mitglieder = _mitgliedschaften(folder.organization, {share.user_id for share in [*direkt, *geerbt]})
    return {
        "gaeste": [
            {
                **_person(share.user, mitglieder.get(share.user_id)),
                "freigabe": share,
                "stufe": STUFE_TEXT.get(share.level, share.level),
            }
            for share in direkt
        ],
        "geerbt": [
            {
                **_person(share.user, mitglieder.get(share.user_id)),
                "ordner": share.folder.name,
                "stufe": share.get_level_display(),
            }
            for share in geerbt
        ],
        "organisationen": organisationsfreigaben.ausgehende(folder.organization, folder=folder),
        "vorschlaege": vorschlaege(folder.organization, nur_gaeste=True),
        "stufen": STUFEN,
        "darf_einladen": membership.has_permission("guests.invite"),
    }
