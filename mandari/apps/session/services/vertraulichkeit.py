# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Stufe „vertraulich“ und benannter Kreis (Issue #774): der einzige Weg, sie zu ändern.

Gelesen wird die Stufe in der zentralen Prüfung (``rechte.kreis``, ``rechte.pruefung``). Hier stehen die Regeln beim
Schreiben:

- Vertrauliches ist nie öffentlich (auch als Regel in der Datenbank).
- Wer etwas vertraulich stellt, ist als Erstes benannt. Einen leeren Kreis gibt es nicht, außer an TOPs, deren
  Vertraulichkeit aus der Vorlage oder dem Oberpunkt folgt: Dort gilt deren Kreis.
- Ein TOP mit vertraulicher Vorlage und die Unterpunkte eines vertraulichen TOP sind selbst vertraulich
  (:func:`ableiten`, :func:`nachziehen`). Wird die Stufe der Vorlage oder des Oberpunkts aufgehoben, gilt das auch für
  TOPs, die nur deshalb vertraulich waren.
- Beim Aufheben an Vorlage oder Anlage bleibt der Kreis gespeichert (Fassungen aus vertraulicher Zeit), am TOP nicht.

Die Stufe gehört nicht zum genehmigten Inhalt der Niederschrift: Sie lässt sich auch danach setzen und aufheben
(``protocol_lock``). „Geheimhaltungspflichtig“ (Issue #754) ist etwas anderes und löst hier nichts aus.
"""

from __future__ import annotations

from collections.abc import Collection, Iterable
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Final

from apps.session.models import (
    SessionAgendaItem,
    SessionConfidentialAccess,
    SessionFile,
    SessionOrganization,
    SessionPaper,
    SessionRole,
    SessionUser,
)

from . import cosign_service
from .staff_recipients import StaffRecipients

#: Beziehung im Kreis je Modell
BEZUG: Final[dict[type[Any], str]] = {SessionPaper: "paper", SessionAgendaItem: "agenda_item", SessionFile: "file"}

NIE_OEFFENTLICH: Final = "Vertrauliches ist nie öffentlich. Bitte zuerst die Stufe „vertraulich“ aufheben."
KREIS_LEER: Final = "Bitte mindestens eine Person, eine Rolle, ein Amt oder ein Gremium benennen."
UMLAUF: Final = (
    "Die Vorlage gehört zu einem Umlaufverfahren. Dessen Beschlusstext sehen alle mit Recht auf nichtöffentliche "
    "Sitzungen; vertraulich kann die Vorlage deshalb nicht sein."
)
TOP_FOLGT: Final = "Der TOP ist vertraulich, weil seine Vorlage oder sein Oberpunkt es ist."


def bezug(objekt: Any) -> str:
    """Beziehung des Kreises zu diesem Objekt (``paper``, ``agenda_item``, ``file``)."""
    return BEZUG[type(objekt)]


def _mandant_id(objekt: Any) -> Any:
    return objekt.meeting.tenant_id if isinstance(objekt, SessionAgendaItem) else objekt.tenant_id


def kreis(objekt: Any) -> Any:
    """Zeilen des eigenen Kreises dieses Objekts."""
    return SessionConfidentialAccess.objects.filter(**{bezug(objekt): objekt})


# =============================================================================
# TOPs: aus Vorlage und Oberpunkt abgeleitet
# =============================================================================


def abgeleitet(punkt: SessionAgendaItem) -> bool:
    """Ist der TOP schon wegen seiner Vorlage oder seines Oberpunkts vertraulich?"""
    vorlage, oberpunkt = punkt.paper, punkt.parent
    return bool(
        (vorlage is not None and vorlage.is_confidential) or (oberpunkt is not None and oberpunkt.is_confidential)
    )


def ableiten(punkt: SessionAgendaItem) -> bool:
    """TOP mit vertraulicher Vorlage oder vertraulichem Oberpunkt vertraulich stellen (ohne Speichern)."""
    if punkt.is_confidential or not abgeleitet(punkt):
        return False
    punkt.is_public = False
    punkt.is_confidential = True
    return True


def _angleichen(punkt: SessionAgendaItem) -> None:
    """Gespeicherten TOP und seine Unterpunkte an Vorlage und Oberpunkt angleichen."""
    if ableiten(punkt):
        punkt.save(update_fields=["is_public", "is_confidential", "updated_at"])
    elif punkt.is_confidential and not abgeleitet(punkt) and not kreis(punkt).exists():
        punkt.is_confidential = False
        punkt.save(update_fields=["is_confidential", "updated_at"])
    nachziehen(punkt)


def nachziehen(objekt: Any) -> None:
    """
    Nach einer Änderung der Stufe: TOPs der Vorlage bzw. Unterpunkte des TOP angleichen. Jeder TOP einzeln gespeichert
    (Prüfprotokoll). Anlagen haben nichts, das ihnen folgt.
    """
    if isinstance(objekt, SessionPaper):
        for punkt in objekt.agenda_items.select_related("meeting", "parent"):
            punkt.paper = objekt
            _angleichen(punkt)
    elif isinstance(objekt, SessionAgendaItem) and objekt.parent_id is None:
        for unterpunkt in objekt.sub_items.select_related("meeting", "paper"):
            unterpunkt.parent = objekt
            _angleichen(unterpunkt)


# =============================================================================
# Stufe und Kreis setzen
# =============================================================================


def stufe_uebernehmen(objekt: Any, inhalt: Any) -> str:
    """
    ``is_confidential`` aus dem Inhalt eines Befehls an das Objekt (ohne Speichern); Meldung, wenn es nicht geht.

    Vertraulich heißt nichtöffentlich: Nennt der Inhalt nur ``is_confidential``, folgt ``is_public``. Verlangt er beides
    oder soll Vertrauliches öffentlich werden, ist das ein Widerspruch.
    """
    if "is_confidential" in inhalt:
        objekt.is_confidential = bool(inhalt["is_confidential"])
    if not objekt.is_confidential:
        return ""
    if inhalt.get("is_public"):
        return NIE_OEFFENTLICH
    objekt.is_public = False
    return ""


def gespeichert(objekt: Any, *, vorher: bool, von: SessionUser | None) -> None:
    """
    Nach dem Speichern: Wer etwas vertraulich stellt, ist als Erstes benannt; an TOPs und Unterpunkte weitergeben.

    ``vorher``: Stufe vor der Änderung.
    """
    if objekt.is_confidential:
        ist_top = isinstance(objekt, SessionAgendaItem)
        if von is not None and not (ist_top and abgeleitet(objekt)) and not kreis(objekt).exists():
            SessionConfidentialAccess.objects.create(
                tenant_id=_mandant_id(objekt), session_user=von, created_by=von, **{bezug(objekt): objekt}
            )
    elif vorher and isinstance(objekt, SessionAgendaItem):
        kreis(objekt).delete()
    if vorher != objekt.is_confidential:
        nachziehen(objekt)


@dataclass(frozen=True)
class Empfaenger:
    """Wen ein Kreis nennt, als Kennungen."""

    personen: frozenset[str] = frozenset()
    rollen: frozenset[str] = frozenset()
    gremien: frozenset[str] = frozenset()

    def __bool__(self) -> bool:
        return bool(self.personen or self.rollen or self.gremien)


#: Feld im Kreis je Empfängerart
_FELDER: Final = (("session_user_id", "personen"), ("role_id", "rollen"), ("organization_id", "gremien"))


def _texte(werte: Iterable[Any]) -> frozenset[str]:
    return frozenset(str(wert) for wert in werte if wert is not None)


def benannt(objekt: Any) -> Empfaenger:
    """Aktueller Kreis als Kennungen."""
    zeilen = list(kreis(objekt).values_list(*(feld for feld, _ in _FELDER)))
    return Empfaenger(
        personen=_texte(z[0] for z in zeilen),
        rollen=_texte(z[1] for z in zeilen),
        gremien=_texte(z[2] for z in zeilen),
    )


def unbekannt(tenant: Any, empfaenger: Empfaenger, bisher: Empfaenger) -> list[str]:
    """
    Empfängerarten mit Kennungen, die es im Mandanten nicht (aktiv) gibt; schon Benannte dürfen inaktiv sein.
    """
    fehlend = []
    for art, abfrage in (
        ("personen", SessionUser.objects.filter(tenant=tenant, is_active=True, user__is_active=True)),
        ("rollen", SessionRole.objects.filter(tenant=tenant, is_active=True)),
        ("gremien", SessionOrganization.objects.filter(tenant=tenant, is_active=True)),
    ):
        neu: Collection[str] = getattr(empfaenger, art) - getattr(bisher, art)
        if neu and _texte(abfrage.filter(pk__in=sorted(neu)).values_list("pk", flat=True)) != frozenset(neu):
            fehlend.append(art)
    return fehlend


def kreis_setzen(objekt: Any, empfaenger: Empfaenger, *, von: SessionUser | None) -> tuple[Empfaenger, Empfaenger]:
    """Kreis auf genau diese Empfänger setzen; liefert, wer dazukam und wer entfiel."""
    bisher = benannt(objekt)
    dazu, weg = {}, {}
    for feld, art in _FELDER:
        dazu[art] = getattr(empfaenger, art) - getattr(bisher, art)
        weg[art] = getattr(bisher, art) - getattr(empfaenger, art)
        if weg[art]:
            kreis(objekt).filter(**{f"{feld}__in": sorted(weg[art])}).delete()
        for kennung in sorted(dazu[art]):
            SessionConfidentialAccess.objects.create(
                tenant_id=_mandant_id(objekt), created_by=von, **{bezug(objekt): objekt, feld: kennung}
            )
    return Empfaenger(**dazu), Empfaenger(**weg)


# =============================================================================
# Seite „Wer darf das sehen?“
# =============================================================================


@dataclass(frozen=True)
class Eintrag:
    """Eine Zeile des Kreises: wen sie nennt und seit wann, für die Anzeige."""

    #: ``personen``, ``rollen`` oder ``gremien`` (wie in :class:`Empfaenger`)
    art: str
    kennung: str
    name: str
    zusatz: str
    #: Konto gesperrt oder Gremium aufgelöst: sieht nichts mehr
    ruht: bool
    seit: datetime
    von: str


def eintraege(zeilen: Iterable[SessionConfidentialAccess]) -> list[Eintrag]:
    """Zeilen eines Kreises (:func:`mit_namen`) für die Anzeige: Personen, Rollen, Ämter und Gremien, je nach Namen."""
    ergebnis = []
    angaben: tuple[str, Any, str, str, bool]
    for zeile in zeilen:
        von = zeile.created_by.user.get_display_name() if zeile.created_by is not None else ""
        if zeile.session_user is not None:
            konto = zeile.session_user
            ruht = not (konto.is_active and konto.user.is_active)
            angaben = ("personen", konto, konto.user.get_display_name(), "Zugang gesperrt" if ruht else "", ruht)
        elif zeile.role is not None:
            angaben = ("rollen", zeile.role, zeile.role.name, "Rolle", False)
        else:
            gremium = zeile.organization
            assert gremium is not None  # Regel der Datenbank: genau ein Empfänger
            angaben = ("gremien", gremium, gremium.name, _gremium_art(gremium), not gremium.is_active)
        art, objekt, name, zusatz, ruht = angaben
        ergebnis.append(Eintrag(art, str(objekt.pk), name, zusatz, ruht, zeile.created_at, von))
    reihenfolge = [art for _, art in _FELDER]
    return sorted(ergebnis, key=lambda e: (reihenfolge.index(e.art), e.name.casefold()))


def mit_namen(zeilen: Any) -> Any:
    """Zeilen des Kreises samt den Objekten, die :func:`eintraege` nennt (keine Abfrage je Zeile)."""
    return zeilen.select_related("session_user__user", "role", "organization", "created_by__user")


def _gremium_art(gremium: SessionOrganization) -> str:
    return "Amt" if gremium.organization_type == "department" else "Gremium"


@dataclass(frozen=True)
class Vorschlag:
    """Amt oder Gremium, das mit der Unterlage arbeitet und noch nicht im Kreis steht."""

    kennung: str
    name: str
    grund: str


def vorschlaege(objekt: Any) -> list[Vorschlag]:
    """
    Wer nach dem Ablauf mit der Unterlage zu tun hat: federführendes Amt, mitzeichnende Ämter, beratende Gremien.

    Nur Vorschläge; aufgenommen wird, wen die Person bestätigt. Wer schon benannt ist, fehlt in der Liste.
    """
    vorlage, sitzung = _vorgang(objekt)
    gefunden: list[tuple[SessionOrganization | None, str]] = []
    if vorlage is not None:
        gefunden.append((vorlage.lead_department, "Federführendes Amt"))
        stationen = list(vorlage.cosignatures.select_related("department")) or cosign_service.vorgesehen(vorlage)
        gefunden += [(station.department, "Zeichnet mit") for station in stationen]
        gefunden += [
            (beratung.organization, "Berät darüber")
            for beratung in vorlage.consultations.select_related("organization").order_by("order")
        ]
    if sitzung is not None:
        gremien = [sitzung.organization, *sitzung.joint_organizations.all()]
        gefunden += [(gremium, "Berät darüber") for gremium in gremien]
    schon = set(benannt(objekt).gremien)
    ergebnis = []
    for gremium, grund in gefunden:
        if gremium is not None and gremium.is_active and str(gremium.pk) not in schon:
            schon.add(str(gremium.pk))
            ergebnis.append(Vorschlag(str(gremium.pk), gremium.name, grund))
    return ergebnis


def _vorgang(objekt: Any) -> tuple[SessionPaper | None, Any]:
    """Vorlage und Sitzung, zu denen die Unterlage gehört."""
    if isinstance(objekt, SessionPaper):
        return objekt, None
    if isinstance(objekt, SessionAgendaItem):
        return objekt.paper, objekt.meeting
    punkt = objekt.agenda_item
    return objekt.paper or (punkt.paper if punkt is not None else None), (
        punkt.meeting if punkt is not None else objekt.meeting
    )


def freigabe_fehlt(objekt: Any) -> bool:
    """Vorlage vor der Freigabe, die niemand mit „Vorlagen freigeben“ sehen kann: Der Freigabelauf bliebe stehen."""
    if not isinstance(objekt, SessionPaper) or objekt.status not in ("draft", "review"):
        return False
    empfaenger = StaffRecipients(objekt.tenant, "approve_papers")
    return not empfaenger.emails(lambda zugriff: zugriff.kreis.vorlage(objekt), objekt=objekt)


def uebernehmen(von_objekt: Any, nach_objekt: Any, *, von: SessionUser | None) -> None:
    """Kreis eines Objekts für ein daraus entstandenes übernehmen (Unternummer einer vertraulichen Vorlage)."""
    kreis_setzen(nach_objekt, benannt(von_objekt), von=von)
