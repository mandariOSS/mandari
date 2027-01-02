# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Benannter Kreis für die Stufe „vertraulich“ (Issue #774).

Vertrauliches (Vorlage, TOP, Anlage mit ``is_confidential``) sieht nur, wen der Sitzungsdienst dafür benannt hat
(``SessionConfidentialAccess``): eine Person, eine Rolle, ein Amt oder ein Gremium. Allgemeine Rechte auf
Nichtöffentliches reichen nicht, auch nicht die der Administration. Die Benennung ersetzt nur das NÖ-Recht; das
Grundrecht (Vorlagen bzw. Sitzungen sehen) bleibt nötig, das prüft ``pruefung.Zugriff``.

Wer im Kreis steht, entscheidet der heutige Tag:

- **Person:** das Konto selbst. Eine Vertretung erbt den Kreis nicht; sie muss selbst benannt sein.
- **Rolle:** Konten, denen die Rolle mandantenweit zugewiesen ist (dauerhaft oder gerade befristet). Eine Zuweisung nur
  für ein Gremium oder Amt zählt nicht.
- **Amt:** Konten, die genau diesem Amt zugeordnet sind. Untergeordnete Sachgebiete werden eigens benannt.
- **Gremium:** Mitglieder mit laufender Besetzung und verknüpftem Mandatskonto (#1899). Für ein Mandatskonto ohne
  Zugang zum Sitzungsdienst (``person``, #761) ist das der einzige Weg in den Kreis.

Welcher Kreis gilt:

- **Vorlage:** ihr eigener.
- **TOP:** der eigene, der seiner Vorlage und der seines Oberpunkts (samt dessen Vorlage). Ein TOP mit vertraulicher
  Vorlage ist immer selbst vertraulich (``services.vertraulichkeit``), braucht aber keinen eigenen Kreis.
- **Anlage:** Die Person sieht das Bezugsobjekt (Vorlage, TOP) und steht, wenn die Anlage selbst vertraulich ist, in
  deren Kreis.

Wird die Stufe an Vorlage oder Anlage aufgehoben, bleibt der Kreis gespeichert: Fassungen aus der vertraulichen Zeit
sieht weiterhin nur er.

Ein leerer Kreis heißt: niemand. ``NIEMAND`` ist der Kreis ohne Person, etwa für Dienste, Ladungen, Vorabfassungen und
Prüfstellen, die nur mit Rechtenamen arbeiten. ``ALLE`` gibt es nur für die vollständige Akte (Ablage) und den Export
des ganzen Mandanten; was daraus entsteht, sehen Einzelne wieder nur nach der Regel.
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from functools import cached_property
from typing import TYPE_CHECKING, Any, Final

from django.core.exceptions import EmptyResultSet
from django.db.models import Q, QuerySet
from django.db.models.expressions import RawSQL
from django.utils import timezone

from .aemter import aemter_abfrage

if TYPE_CHECKING:
    from apps.session.models import SessionConfidentialAccess

#: Beziehung von ``SessionConfidentialAccess`` je Objektart
VORLAGE: Final = "paper_id"
TOP: Final = "agenda_item_id"
ANLAGE: Final = "file_id"


@dataclass(frozen=True)
class Kreis:
    """
    Was eine Person an Vertraulichem sieht; ohne Person nichts. ``session_user`` ist ihr Zugang zum Sitzungsdienst,
    ``person`` die Mandatsperson eines Kontos ohne Zugang (Issue #761).
    """

    session_user: Any = None
    tag: date | None = None
    person: Any = None

    @cached_property
    def _zeilen(self) -> QuerySet[SessionConfidentialAccess] | None:
        """Benennungen, die auf diese Person zutreffen (nur als Unterabfrage verwendet)."""
        if not self.session_user and not self.person:
            return None
        from apps.session.models import (
            SessionConfidentialAccess,
            SessionOrganizationMembership,
            SessionRoleAssignment,
        )
        from apps.session.services import membership_service

        tag = self.tag or timezone.localdate()
        laufend = SessionOrganizationMembership.objects.filter(membership_service.active_q(tag))
        if not self.session_user:
            gremien = laufend.filter(person=self.person).values("organization_id")
            return SessionConfidentialAccess.objects.filter(
                organization__in=gremien, tenant_id=self.person.tenant_id
            ).order_by()
        konto = self.session_user
        befristet = SessionRoleAssignment.objects.filter(
            Q(valid_from__isnull=True) | Q(valid_from__lte=tag),
            Q(valid_until__isnull=True) | Q(valid_until__gte=tag),
            user=konto,
            scope_type=SessionRoleAssignment.SCOPE_TENANT,
            revoked_at__isnull=True,
        )
        besetzungen = laufend.filter(person__account_id=konto.user_id, person__tenant_id=konto.tenant_id)
        benannt = (
            Q(session_user=konto)
            | Q(role__in=konto.roles.values("pk"))
            | Q(organization__in=aemter_abfrage(konto, tag))
            | Q(organization__in=besetzungen.values("organization_id"))
        )
        if konto.tenant.scoped_permissions_enabled:
            benannt |= Q(role__in=befristet.values("role_id"))
        return SessionConfidentialAccess.objects.filter(benannt, tenant_id=konto.tenant_id).order_by()

    @cached_property
    def _uebersetzt(self) -> dict[str, RawSQL | None]:
        """Zwischenspeicher für :meth:`_benannt_sql`."""
        return {}

    def _benannt_sql(self, art: str) -> RawSQL | None:
        """
        Unterabfrage der benannten Objekte einer Art, einmal übersetzt. Ein Listenfilter braucht sie bis zu vierzehnmal
        (Anlagen: Vorlage, TOP, Oberpunkt, eingefrorene Dokumente); als QuerySet baute Django sie jedes Mal neu auf. Der
        SQL-Text stammt aus dem ORM, Werte bleiben Parameter, und die Datenbank liest den Kreis weiter bei jeder
        Abfrage. ``None``: Es kann keine Benennung geben.
        """
        if self._zeilen is None:
            return None
        if art not in self._uebersetzt:
            try:
                sql, werte = self._zeilen.filter(**{f"{art}__isnull": False}).values(art).query.sql_with_params()
                self._uebersetzt[art] = RawSQL(sql, werte)
            except EmptyResultSet:
                self._uebersetzt[art] = None
        return self._uebersetzt[art]

    @cached_property
    def _kennungen(self) -> dict[str, frozenset[str]]:
        """Benannte Objekte je Art, für geladene Objekte; eine Abfrage, erst wenn etwas Vertrauliches geprüft wird."""
        if self._zeilen is None:
            return {VORLAGE: frozenset(), TOP: frozenset(), ANLAGE: frozenset()}
        zeilen = list(self._zeilen.values_list(VORLAGE, TOP, ANLAGE))
        return {
            art: frozenset(str(zeile[stelle]) for zeile in zeilen if zeile[stelle] is not None)
            for stelle, art in enumerate((VORLAGE, TOP, ANLAGE))
        }

    # -- Listenfilter: nicht vertraulich oder im Kreis -----------------------------------------------------------

    def _frei_q(self, prefix: str, *felder: tuple[str, str]) -> Q:
        """Nicht vertraulich, oder eines der Felder verweist auf ein Objekt der Art, für das die Person benannt ist."""
        frei = Q(**{f"{prefix}is_confidential": False})
        for feld, art in felder:
            benannt = self._benannt_sql(art)
            if benannt is not None:
                frei |= Q(**{f"{prefix}{feld}__in": benannt})
        return frei

    def vorlage_q(self, prefix: str = "") -> Q:
        """Vorlagen, die nicht vertraulich sind oder für die die Person benannt ist."""
        return self._frei_q(prefix, ("pk", VORLAGE))

    def top_q(self, prefix: str = "") -> Q:
        """TOPs, die nicht vertraulich sind oder für die die Person über TOP, Vorlage oder Oberpunkt benannt ist."""
        return self._frei_q(
            prefix, ("pk", TOP), ("paper_id", VORLAGE), ("parent_id", TOP), ("parent__paper_id", VORLAGE)
        )

    def anlage_q(self, prefix: str = "") -> Q:
        """Anlagen, die selbst nicht vertraulich sind oder für die die Person benannt ist (ohne Bezugsobjekt)."""
        return self._frei_q(prefix, ("pk", ANLAGE))

    # -- Prüfungen geladener Objekte -----------------------------------------------------------------------------

    def _benannt(self, art: str, kennung: Any) -> bool:
        return kennung is not None and str(kennung) in self._kennungen[art]

    def vorlage_benannt(self, kennung: Any) -> bool:
        """Ist die Person für diese Vorlage benannt? (auch nach dem Aufheben der Stufe, für frühere Fassungen)"""
        return self._benannt(VORLAGE, kennung)

    def anlage_benannt(self, kennung: Any) -> bool:
        """Ist die Person für diese Anlage benannt? (wie :meth:`vorlage_benannt`)"""
        return self._benannt(ANLAGE, kennung)

    def war_benannt(self, session_file: Any) -> bool:
        """Für die Anlage, ihre Vorlage oder ihren TOP benannt: sieht Fassungen der Anlage aus vertraulicher Zeit."""
        return (
            self._benannt(ANLAGE, session_file.pk)
            or self._benannt(VORLAGE, session_file.paper_id)
            or self._benannt(TOP, session_file.agenda_item_id)
        )

    def vorlage(self, paper: Any) -> bool:
        """Geladene Vorlage nach :meth:`vorlage_q`."""
        return not paper.is_confidential or self._benannt(VORLAGE, paper.pk)

    def top(self, item: Any) -> bool:
        """Geladener TOP nach :meth:`top_q`."""
        if not item.is_confidential:
            return True
        return (
            self._benannt(TOP, item.pk)
            or self._benannt(VORLAGE, item.paper_id)
            or self._benannt(TOP, item.parent_id)
            or (item.parent_id is not None and self._benannt(VORLAGE, item.parent.paper_id))
        )

    def anlage(self, session_file: Any) -> bool:
        """Geladene Anlage nach :meth:`anlage_q` (ohne Bezugsobjekt)."""
        return not session_file.is_confidential or self._benannt(ANLAGE, session_file.pk)


@dataclass(frozen=True)
class Vollstaendig(Kreis):
    """Alles Vertrauliche, ohne Person: nur für die Akte in der Ablage und den Export des ganzen Mandanten."""

    def _frei_q(self, prefix: str, *felder: tuple[str, str]) -> Q:
        return Q()

    def _benannt(self, art: str, kennung: Any) -> bool:
        return kennung is not None


#: Kreis ohne Person: sieht nichts Vertrauliches
NIEMAND: Final = Kreis()
#: Vollständige Akte, nie für eine Person oder einen Versand
ALLE: Final = Vollstaendig()


def kreis_von(rechte: Any) -> Kreis:
    """Kreis zu den Rechten einer Person; ohne Rechte oder mit bloßen Rechtenamen ``NIEMAND``."""
    return getattr(rechte, "kreis", NIEMAND)
