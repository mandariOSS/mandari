# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Zentrale Prüfung der Session-Rechte (Issue #773, ADR „Rechte mit Geltungsbereich“).

Eine Stelle beantwortet zwei Fragen, für Oberfläche, Befehle und Schnittstelle gleich:

- :func:`darf` – darf die Person ein Recht des Katalogs (``vorlage.bearbeiten``) an diesem Objekt ausüben, oder, ohne
  Objekt, irgendwo im Mandanten?
- Listenfilter je Objektart (:meth:`Zugriff.sitzung_q`, :meth:`Zugriff.top_q`, :meth:`Zugriff.vorlage_q`,
  :meth:`Zugriff.anlage_q`) – welche Sitzungen, Tagesordnungspunkte, Vorlagen und Anlagen sieht die Person? Als
  Q-Ausdruck, ohne Abfrage je Objekt; ``visible_to()`` und die Bausteine in ``visibility.py`` nutzen sie.

Beide lesen nur den :class:`Zugriff`, der einmal je Anfrage entsteht (:func:`zugriff_fuer`).

**Als Menge** enthält ein ``Zugriff`` die mandantenweiten, unbefristeten Rechte der Person (``SessionPermissionChecker``:
eigene Rollen und Vertretungen), als Kennungen des Katalogs und als bisherige Rechtenamen, deren Leitrecht darunter
ist. Prüfstellen fragen ``"sitzung.laden" in rechte`` oder noch mit einem bisherigen Namen. Befristete Zuweisungen für
den ganzen Mandanten zählen dazu, solange sie gelten; Zuweisungen mit Geltungsbereich gewähren auf diesem Weg nichts.

**Am Objekt** (:meth:`Zugriff.an`) kommen die Rechte dazu, die an einer bestimmten Vorlage, Sitzung, einem Umlauf oder
Antrag über einen Geltungsbereich gelten. Seiten (``SessionPermissionMixin.bezug``) und Befehle (``Kontext.bezug``)
verorten ihren Zugriff, sobald sie das Objekt geladen haben; danach fragen dieselben Prüfstellen dieselbe Menge.

**Regel.** Mandantenweit gelten die Rechte aus den bisherigen Namen und aus befristeten mandantenweiten Zuweisungen;
mit Geltungsbereich gelten Rechte nur bei eingeschaltetem Schalter des Mandanten. Ein Objekt liegt in einem
Geltungsbereich, wenn einer seiner Bereiche (:func:`geltungsbereiche`) im Teilbaum der Zuweisung liegt: Eine Zuweisung
für eine Körperschaft wirkt auf deren Gremien, eine für ein Amt auf die Ämter und Sachgebiete darunter.

- **Grundrecht** (``sitzung.sehen``, ``vorlage.sehen``): Wer es mandantenweit hat oder gar nicht, für den schränken
  die Listenfilter nichts ein – das prüft wie bisher der Zugang zur Liste. Wer es nur mit Geltungsbereich hat, sieht
  nur Objekte darin.
- **Nichtöffentliches:** Nichtöffentliche Sitzungen (samt TOPs und Anlagen) bzw. Vorlagen sieht, wer das NÖ-Recht
  (``sitzung.noe_sehen`` bzw. ``vorlage.noe_sehen``) mandantenweit hat, wie bisher mit ``view_non_public_*``, oder es
  mit Geltungsbereich hat und dort zugleich das Grundrecht: Sitzungen (samt Umlaufverfahren) über ihre Gremien (bei
  gemeinsamer Sitzung alle beteiligten), Vorlagen über ihre Körperschaft und ihr federführendes Amt.
- **Beratungsfolge nur lesend in der Schnittstelle:** Die Gremien der Beratungsfolge einer Vorlage gelten laut ADR nur
  zum Lesen. Oberfläche und Befehle filtern mit denselben Listen auch Schreibwege (Bearbeiten, Freigeben, Anlagen);
  deshalb gibt die Beratungsfolge hier keine Rechte. Nur die rein lesende Sicht der Schnittstelle
  (``visibility.Sicht``) wertet sie aus (:attr:`Zugriff.vorlage_gremien`).

- **Vertraulich** (Issue #774) hat Vorrang vor allen anderen Leserechten: Vorlagen, TOPs und Anlagen dieser Stufe sieht
  nur der benannte Kreis (:mod:`.kreis`), gleich welche NÖ-Rechte jemand hat. Die Benennung ersetzt das NÖ-Recht am
  Objekt, nicht das Grundrecht; einen vertraulichen TOP sieht nur, wer auch die Sitzung sieht. Ein ``Zugriff`` ohne
  Person (bloße Rechtenamen) sieht nichts Vertrauliches. ``sieht_noe_sitzung`` fragt nur nach der Sitzung – einzelne
  TOPs prüfen :meth:`Zugriff.sieht_top` und :meth:`Zugriff.top_q`.

- **Mandat** (Issue #761): Wer mit einem Mandatskonto verknüpft ist, sieht zusätzlich das Nichtöffentliche, das die
  Besetzung abdeckt (:mod:`.mandat`): geladene Sitzungen und deren Vorlagen. Das ist ein reines Leserecht. Oberfläche
  und Befehle filtern mit denselben Listen auch Schreibwege; deshalb zählt es hier nur für Personen, die an der
  jeweiligen Objektart nichts ändern dürfen. Wer in der Verwaltung schreibt, sieht Nichtöffentliches über die Rolle.

Ohne eingeschalteten Schalter und ohne Mandat ergeben die Listenfilter genau die bisherigen Bedingungen aus ``visibility.py``
(Äquivalenztest in ``test_rechte_pruefung.py``). Die Sicht der Schnittstelle (``visibility.Sicht``) liest dieselben
Geltungsbereiche aus dem Zugriff und ergänzt nur, was die Ausgabe nach außen zusätzlich verlangt (keine
Arbeitsstände, Mitwirkungsverbot).
"""

from __future__ import annotations

from collections.abc import Callable, Collection, Iterable
from datetime import date
from functools import cached_property
from typing import Any, Final

from django.db.models import Q

from . import katalog, kern
from .bereiche import AMT, GREMIUM, KOERPERSCHAFT, bereich
from .kreis import Kreis
from .mandat import OHNE, Mandatsrechte, fuer_konto

#: NÖ-Recht und Grundrecht je Objektart: Das NÖ-Recht mit Geltungsbereich wirkt nur, wo auch das Grundrecht gilt
SITZUNG_NOE: Final = ("sitzung.noe_sehen", "sitzung.sehen")
VORLAGE_NOE: Final = ("vorlage.noe_sehen", "vorlage.sehen")
#: Rechte, die nichtöffentliche Inhalte einer Sitzung zeigen (die Niederschrift folgt der Sitzung)
SITZUNG_NOE_RECHTE: Final = frozenset({"sitzung.noe_sehen", "niederschrift.noe_sehen"})
#: Anträge und Anfragen: ein Grundrecht, keine Stufe
ANTRAG_SEHEN: Final = "antrag.sehen"
#: Umlaufverfahren: Nichtöffentliches folgt den Sitzungen, das Grundrecht ist ein eigenes
UMLAUF_SEHEN: Final = "umlauf.sehen"
#: Stationsrecht: gilt auch am Amt der Station (Issue #773, ADR „Rechte mit Geltungsbereich“)
MITZEICHNEN: Final = "vorlage.mitzeichnen"
#: Leserechte, die auch am Vorgang gelten, zu dem ein Amt im Geltungsbereich eine Station hat (Mitzeichnung,
#: Stellungnahme im Geschäftsgang) – sonst sähe die mitzeichnende Person nicht, worüber sie entscheidet. Sie bleiben
#: nach der Entscheidung, damit das Amt nachlesen kann, wozu es Stellung genommen hat, und enden mit der Rücknahme der
#: Anforderung (``STATION_ZURUECKGEZOGEN``); eine Mitzeichnung wird nicht zurückgezogen
STATION_LESEN: Final = frozenset({*VORLAGE_NOE, ANTRAG_SEHEN})
#: ``SessionApplicationStation.CANCELLED``; ein Test hält beides zusammen
STATION_ZURUECKGEZOGEN: Final = "cancelled"
#: Arten von Geltungsbereichen, die Objekte einer Objektart tragen (:func:`geltungsbereiche`); Zuweisungen für andere
#: Arten (etwa „Sitzungen bearbeiten“ für ein Amt) wirken an keinem Objekt und zählen deshalb auch ohne Objekt nicht
BEREICHSARTEN: Final[dict[str, frozenset[str]]] = {
    **{art: frozenset({GREMIUM}) for art in ("sitzung", "tagesordnung", "niederschrift", "beschluss", "umlauf")},
    "vorlage": frozenset({KOERPERSCHAFT, AMT}),
    "antrag": frozenset({GREMIUM, AMT}),
}
#: Objektarten je Bereich der Oberfläche; ein Recht darin, das mehr als Lesen erlaubt, schließt das Mandat aus (#761).
#: Mitzeichnen hängt an der Station einer Vorlage und kommt mit „Vorlagen sehen“; es ändert die Vorlage nicht.
_SITZUNGSARTEN: Final = frozenset({"sitzung", "tagesordnung", "niederschrift", "beschluss", "umlauf"})
_VORLAGENARTEN: Final = frozenset({"vorlage"})
_LESEN: Final = frozenset({"sehen", "noe_sehen", "mitzeichnen"})


def _leer(prefix: str) -> Q:
    """Bedingung ohne Treffer (mit Präfix, damit sie in Beziehungen passt)."""
    return Q(**{f"{prefix}pk__in": []})


def _oder(teile: Iterable[Q]) -> Q | None:
    """Oder-Verknüpfung; ``None`` ohne Teile (nie ``Q()``, das in einer Oder-Verknüpfung „alle“ hieße)."""
    ergebnis: Q | None = None
    for teil in teile:
        ergebnis = teil if ergebnis is None else ergebnis | teil
    return ergebnis


def _und(*teile: Q | None) -> Q:
    """Und-Verknüpfung; ``None`` heißt „keine Einschränkung“, ohne Einschränkung ergibt sich ``Q()``."""
    ergebnis = Q()
    for teil in teile:
        if teil is not None:
            ergebnis &= teil
    return ergebnis


def sitzungen_der_gremien_q(gremien: Collection[str], prefix: str = "") -> Q | None:
    """Sitzungen dieser Gremien, federführend oder als weiteres Gremium beteiligt; ``None`` ohne Gremien."""
    if not gremien:
        return None
    from apps.session.models import SessionMeeting

    liste = sorted(gremien)
    gemeinsam = SessionMeeting.joint_organizations.through.objects.filter(sessionorganization_id__in=liste)
    return Q(**{f"{prefix}organization_id__in": liste}) | Q(
        **{f"{prefix}pk__in": gemeinsam.values("sessionmeeting_id")}
    )


def vorlagen_der_bereiche_q(
    koerperschaften: Collection[str],
    aemter: Collection[str],
    gremien: Collection[str],
    prefix: str = "",
    *,
    stationen: Collection[str] = (),
) -> Q | None:
    """
    Vorlagen dieser Körperschaften, federführenden Ämter, mit Beratung in diesen Gremien oder mit einer
    Mitzeichnungsstation dieser Ämter (``stationen``); ``None`` ohne Bereich.
    """
    teile: list[Q] = []
    if koerperschaften:
        teile.append(Q(**{f"{prefix}body_id__in": sorted(koerperschaften)}))
    if aemter:
        teile.append(Q(**{f"{prefix}lead_department_id__in": sorted(aemter)}))
    if gremien:
        from apps.session.models import SessionConsultation

        beratungen = SessionConsultation.objects.filter(organization_id__in=sorted(gremien))
        teile.append(Q(**{f"{prefix}pk__in": beratungen.values("paper_id")}))
    if stationen:
        from apps.session.models import SessionCosignature

        mitzeichnungen = SessionCosignature.objects.filter(department_id__in=sorted(stationen))
        teile.append(Q(**{f"{prefix}pk__in": mitzeichnungen.values("paper_id")}))
    return _oder(teile)


def antraege_der_bereiche_q(
    gremien: Collection[str], aemter: Collection[str], prefix: str = "", *, stationen: Collection[str] = ()
) -> Q | None:
    """
    Anträge an diese Gremien, unter Federführung dieser Ämter oder mit einer Station dieser Ämter im Geschäftsgang
    (``stationen``, ohne zurückgezogene); ``None`` ohne Bereich.
    """
    teile: list[Q] = []
    if gremien:
        teile.append(Q(**{f"{prefix}target_organization_id__in": sorted(gremien)}))
    if aemter:
        teile.append(Q(**{f"{prefix}lead_department_id__in": sorted(aemter)}))
    if stationen:
        from apps.session.models import SessionApplicationStation

        beteiligt = SessionApplicationStation.objects.filter(department_id__in=sorted(stationen)).exclude(
            status=STATION_ZURUECKGEZOGEN
        )
        teile.append(Q(**{f"{prefix}pk__in": beteiligt.values("application_id")}))
    return _oder(teile)


class Zugriff(frozenset[str]):
    """
    Rechte einer Person in einem Mandanten, einmal je Anfrage berechnet.

    Als Menge die mandantenweiten, unbefristeten Rechte (Kennungen und bisherige Namen). Dazu der Zugriffskontext: je
    Katalogrecht mandantenweit oder die Geltungsbereiche, in denen es gilt.

    Nennt die Menge zu einem bisherigen Namen auch dessen Leitrecht, stehen alle Einzelrechte darin (Rollen speichern
    sie, Issue #775). Ein Name ohne sein Leitrecht steht wie früher für alle Rechte seines Häkchens.
    """

    kontext: kern.Zugriffskontext
    session_user: Any
    #: Benannter Kreis der Person für Vertrauliches (Issue #774); ohne Person leer
    kreis: Kreis
    #: Stichtag; ``None`` heißt heute
    tag: date | None
    #: Objekte, an denen dieser Zugriff verortet ist (:meth:`an`), und der Zugriff ohne sie
    bezuege: tuple[Any, ...]
    _basis: Zugriff | None

    def __new__(
        cls,
        rechtenamen: Iterable[str] = (),
        *,
        kontext: kern.Zugriffskontext | None = None,
        session_user: Any = None,
        tag: date | None = None,
    ) -> Zugriff:
        namen = set(rechtenamen)
        gewaehrt = {name for name in namen if name in katalog.KATALOG}
        gewaehrt |= katalog.rechte_aus_haekchen(
            name for name in namen if name in katalog.LEITRECHTE and katalog.LEITRECHTE[name] not in gewaehrt
        )
        zugriff = super().__new__(cls, namen | gewaehrt | katalog.haekchen_aus_rechten(gewaehrt))
        mandantenweit = set(gewaehrt)
        bereiche: dict[str, frozenset[kern.Bereich]] = {}
        if kontext is not None:
            mandantenweit |= kontext.mandantenweit
            bereiche = {recht: menge for recht, menge in kontext.bereiche.items() if recht not in mandantenweit}
        zugriff.kontext = kern.Zugriffskontext(mandantenweit=frozenset(mandantenweit), bereiche=bereiche)
        zugriff.session_user = session_user
        zugriff.kreis = Kreis(session_user, tag)
        zugriff.tag = tag
        zugriff.bezuege = ()
        zugriff._basis = None
        return zugriff

    def an(self, objekt: Any) -> Zugriff:
        """
        Derselbe Zugriff, verortet an einem Objekt: Zur Menge kommen die Rechte, die an ihm über einen Geltungsbereich
        gelten, mit ihren bisherigen Namen. Kontext und Listenfilter bleiben unverändert.

        Jede Objektart hat eigene Rechte: An einer Vorlage kommen nur Rechte an Vorlagen dazu, an einer Sitzung nur
        Rechte an Sitzung, Tagesordnung, Niederschrift und Beschluss. Nacheinander an mehreren Objekten derselben Art
        verortet, bleiben nur Rechte, die an allen gelten. Objekte ohne Geltungsbereich ändern nichts.
        """
        if not self.kontext.bereiche:
            return self
        bezug = bezugsobjekt(objekt)
        if bezug is None:
            return self
        # Nicht ``self._basis or self``: Mit Rechten nur im Geltungsbereich ist die Menge der Basis leer
        basis = self if self._basis is None else self._basis
        arten = BEZUGSARTEN[type(bezug).__name__]
        # Objektarten, für die schon ein Objekt verortet ist: Dort bleibt nur, was bisher galt
        bekannt = frozenset().union(*(BEZUGSARTEN[type(b).__name__] for b in self.bezuege))
        dazu = {
            recht
            for recht in self.kontext.bereiche
            if (
                (recht in self or art not in bekannt) and basis.gilt_fuer(recht, bezug)
                if (art := recht.split(".", 1)[0]) in arten
                else recht in self
            )
        }
        verortet = Zugriff(set(basis) | dazu, kontext=self.kontext, session_user=self.session_user, tag=self.tag)
        # Nur die Menge ist verortet: Die Listenfilter lesen weiter, was mandantenweit und was im Bereich gilt
        verortet.kontext = self.kontext
        verortet.kreis = self.kreis
        verortet.bezuege = (*self.bezuege, bezug)
        verortet._basis = basis
        return verortet

    @cached_property
    def irgendwo_menge(self) -> frozenset[str]:
        """
        Rechte, die mandantenweit oder in mindestens einem Geltungsbereich gelten, mit ihren bisherigen Namen: für den
        Zugang zu Seiten, die ihre Listen filtern oder den Zugriff verorten, und für die Navigation. Nie für die
        Entscheidung an einem Objekt.
        """
        dazu = {recht for recht in self.kontext.bereiche if self._im_bereich(recht)}
        return frozenset(self) | dazu | katalog.haekchen_aus_rechten(dazu) if dazu else frozenset(self)

    def moeglich(self, recht: str) -> bool:
        """
        Gilt das Recht hier, oder ist die Frage noch offen? Offen ist sie für Rechte einer Objektart, für die noch kein
        Objekt verortet ist (am Antrag das Recht, daraus eine Vorlage anzulegen): Dann genügt ein Geltungsbereich, und
        der Befehl entscheidet am neuen Objekt.
        """
        if recht in self:
            return True
        art = katalog.LEITRECHTE.get(recht, recht).split(".", 1)[0]
        bekannt = frozenset().union(*(BEZUGSARTEN[type(b).__name__] for b in self.bezuege))
        return art not in bekannt and recht in self.irgendwo_menge

    # -- Rechte und Geltungsbereiche -----------------------------------------------------------------------------

    def mandantenweit(self, recht: str) -> bool:
        """Gilt ``recht`` im ganzen Mandanten?"""
        return self.kontext.gilt_mandantenweit(recht)

    def _im_bereich(self, recht: str) -> bool:
        """Gilt ``recht`` in einem Geltungsbereich, den Objekte seiner Objektart tragen können?"""
        arten = BEREICHSARTEN.get(recht.split(".", 1)[0], frozenset())
        return any(b.art in arten for b in self.kontext.bereiche_fuer(recht))

    def irgendwo(self, recht: str) -> bool:
        """Gilt ``recht`` mandantenweit oder in mindestens einem Geltungsbereich seiner Objektart?"""
        return self.mandantenweit(recht) or self._im_bereich(recht)

    def nur_im_bereich(self, recht: str) -> bool:
        """Gilt ``recht`` nur in Geltungsbereichen, nicht mandantenweit? Dann schränken die Listenfilter ein."""
        return not self.mandantenweit(recht) and self._im_bereich(recht)

    def gilt_fuer(self, recht: str, objekt: Any) -> bool:
        """
        Gilt ``recht`` für dieses Objekt: mandantenweit oder in einem Geltungsbereich des Objekts, der zur Objektart des
        Rechts passt (``BEREICHSARTEN``; „Sitzungsgeld erfassen“ für ein Gremium wirkt an keiner Sitzung)?
        """
        if self.mandantenweit(recht):
            return True
        if type(objekt).__name__ == "SessionCosignature":
            if recht == MITZEICHNEN and self.kontext.gilt_in(recht, [bereich(AMT, objekt.department_id)]):
                return True
            objekt = objekt.paper
        arten = BEREICHSARTEN.get(recht.split(".", 1)[0], frozenset())
        bereiche = geltungsbereiche(objekt)
        if self.kontext.gilt_in(recht, [b for b in bereiche if b.art in arten]):
            return True
        return recht in STATION_LESEN and self._an_station(objekt, self.kontext.kennungen(recht, AMT))

    def _an_station(self, objekt: Any, aemter: Collection[str]) -> bool:
        """Hat eines der Ämter eine Station an dieser Vorlage oder diesem Antrag (dort ohne zurückgezogene)?"""
        if not aemter:
            return False
        name = type(objekt).__name__
        if name == "SessionPaper":
            return bool(objekt.cosignatures.filter(department_id__in=sorted(aemter)).exists())
        if name == "SessionApplication":
            stationen = objekt.stations.filter(department_id__in=sorted(aemter))
            return bool(stationen.exclude(status=STATION_ZURUECKGEZOGEN).exists())
        return False

    def _noe_kennungen(self, rechte: tuple[str, str], art: str) -> frozenset[str]:
        """Kennungen der Bereiche einer Art, in denen das NÖ-Recht mit Geltungsbereich gilt und dort das Grundrecht."""
        noe_recht, grundrecht = rechte
        return frozenset(
            kennung
            for kennung in self.kontext.kennungen(noe_recht, art)
            if self.kontext.gilt_in(grundrecht, [bereich(art, kennung)])
        )

    @property
    def alle_noe_sitzungen(self) -> bool:
        """Nichtöffentliches aller Sitzungen (wie bisher mit ``view_non_public_meetings``)."""
        return self.mandantenweit(SITZUNG_NOE[0])

    @property
    def alle_noe_vorlagen(self) -> bool:
        """Alle nichtöffentlichen Vorlagen (wie bisher mit ``view_non_public_papers``)."""
        return self.mandantenweit(VORLAGE_NOE[0])

    @cached_property
    def sitzung_gremien(self) -> frozenset[str]:
        """Gremien, deren nichtöffentliche Sitzungen die Person über einen Geltungsbereich sieht."""
        return self._noe_kennungen(SITZUNG_NOE, GREMIUM)

    @cached_property
    def vorlage_koerperschaften(self) -> frozenset[str]:
        """Körperschaften, deren nichtöffentliche Vorlagen die Person über einen Geltungsbereich sieht."""
        return self._noe_kennungen(VORLAGE_NOE, KOERPERSCHAFT)

    @cached_property
    def vorlage_aemter(self) -> frozenset[str]:
        """Federführende Ämter, deren nichtöffentliche Vorlagen die Person über einen Geltungsbereich sieht."""
        return self._noe_kennungen(VORLAGE_NOE, AMT)

    @cached_property
    def vorlage_gremien(self) -> frozenset[str]:
        """
        Gremien, deren Beratungsfolge nichtöffentliche Vorlagen sichtbar macht – nur für die lesende Sicht der
        Schnittstelle, nie für Oberfläche und Befehle (siehe Moduldokumentation).
        """
        return self._noe_kennungen(VORLAGE_NOE, GREMIUM)

    # -- Mandat (Issue #761) -------------------------------------------------------------------------------------

    @cached_property
    def mandat(self) -> Mandatsrechte:
        """Leserechte aus dem Mandat des Kontos; gelesen erst, wenn eine Regel danach fragt."""
        if not self.session_user:
            return OHNE
        return fuer_konto(self.session_user.tenant_id, self.session_user.user_id, tag=self.tag)

    def _aendert(self, arten: frozenset[str]) -> bool:
        """Hat die Person an einer dieser Objektarten irgendwo ein Recht, das mehr als Lesen erlaubt?"""
        rechte = {*self.kontext.mandantenweit, *self.kontext.bereiche}
        return any(art in arten and tat not in _LESEN for art, _, tat in (recht.partition(".") for recht in rechte))

    @cached_property
    def _mandat_sitzungen(self) -> Mandatsrechte:
        return OHNE if self.alle_noe_sitzungen or self._aendert(_SITZUNGSARTEN) else self.mandat

    @cached_property
    def _mandat_vorlagen(self) -> Mandatsrechte:
        return OHNE if self.alle_noe_vorlagen or self._aendert(_VORLAGENARTEN) else self.mandat

    # -- Listenfilter --------------------------------------------------------------------------------------------

    def recht_q(self, recht: str, prefix: str = "") -> Q:
        """
        Objekte, an denen ``recht`` gilt: alle mit dem Recht im ganzen Mandanten, sonst die in den Geltungsbereichen,
        ohne das Recht keines. Je Objektart des Rechts über Vorlagen, Sitzungen, Umlaufverfahren oder Anträge; dazu
        gehört immer der Listenfilter für Nichtöffentliches (``visible_to``).
        """
        if self.mandantenweit(recht):
            return Q()
        art = recht.split(".", 1)[0]
        kennungen = self.kontext.kennungen
        if art == "vorlage":
            teile = vorlagen_der_bereiche_q(kennungen(recht, KOERPERSCHAFT), kennungen(recht, AMT), (), prefix)
            return teile or _leer(prefix)
        gremien = kennungen(recht, GREMIUM)
        if art in _SITZUNGSARTEN - {"umlauf"}:
            return sitzungen_der_gremien_q(gremien, prefix) or _leer(prefix)
        if art == "umlauf" and gremien:
            return Q(**{f"{prefix}organization_id__in": sorted(gremien)})
        if art == "antrag":
            return antraege_der_bereiche_q(gremien, kennungen(recht, AMT), prefix) or _leer(prefix)
        return _leer(prefix)

    def mitzeichnen_q(self, prefix: str = "") -> Q:
        """Mitzeichnungsstationen, an denen „mitzeichnen“ gilt: am Amt der Station oder an ihrer Vorlage."""
        if self.mandantenweit(MITZEICHNEN):
            return Q()
        am_amt = Q(**{f"{prefix}department_id__in": sorted(self.kontext.kennungen(MITZEICHNEN, AMT))})
        return am_amt | self.recht_q(MITZEICHNEN, f"{prefix}paper__")

    def antrag_q(self, prefix: str = "") -> Q:
        """
        Anträge und Anfragen: mit „Anträge sehen“ im ganzen Mandanten alle; nur mit Geltungsbereich die an seine
        Gremien, unter Federführung seiner Ämter und mit einer Station seiner Ämter im Geschäftsgang.
        """
        if not self.nur_im_bereich(ANTRAG_SEHEN):
            return Q()
        gremien, aemter = (self.kontext.kennungen(ANTRAG_SEHEN, art) for art in (GREMIUM, AMT))
        return antraege_der_bereiche_q(gremien, aemter, prefix, stationen=aemter) or _leer(prefix)

    def _sitzung_grund_q(self, prefix: str) -> Q | None:
        """Sitzungen im Geltungsbereich von ``sitzung.sehen``; ``None`` = keine Einschränkung (siehe Moduldoku)."""
        if not self.nur_im_bereich(SITZUNG_NOE[1]):
            return None
        gremien = self.kontext.kennungen(SITZUNG_NOE[1], GREMIUM)
        return sitzungen_der_gremien_q(gremien, prefix) or _leer(prefix)

    def _vorlage_grund_q(self, prefix: str) -> Q | None:
        """Vorlagen im Geltungsbereich von ``vorlage.sehen``; ``None`` = keine Einschränkung (siehe Moduldoku)."""
        recht = VORLAGE_NOE[1]
        if not self.nur_im_bereich(recht):
            return None
        aemter = self.kontext.kennungen(recht, AMT)
        teile = vorlagen_der_bereiche_q(
            self.kontext.kennungen(recht, KOERPERSCHAFT), aemter, (), prefix, stationen=aemter
        )
        return teile or _leer(prefix)

    def _sitzung_noe_q(self, prefix: str, oeffentlich: Q) -> Q | None:
        """Ö/NÖ-Teil für Sitzungen: ``oeffentlich`` oder Sitzung mit sichtbarem Nichtöffentlichen; ``None`` = alle."""
        if self.alle_noe_sitzungen:
            return None
        bereich_q = sitzungen_der_gremien_q(self.sitzung_gremien, prefix)
        return _oder(q for q in (oeffentlich, bereich_q, self._mandat_sitzungen.sitzung_q(prefix)) if q is not None)

    def _vorlage_noe_q(self, prefix: str, oeffentlich: Q) -> Q | None:
        """Ö/NÖ-Teil für Vorlagen: ``oeffentlich`` oder Vorlage mit sichtbarem Nichtöffentlichen; ``None`` = alle."""
        if self.alle_noe_vorlagen:
            return None
        aemter = self.vorlage_aemter
        bereich_q = vorlagen_der_bereiche_q(self.vorlage_koerperschaften, aemter, (), prefix, stationen=aemter)
        return _oder(q for q in (oeffentlich, bereich_q, self._mandat_vorlagen.vorlage_q(prefix)) if q is not None)

    def sitzung_q(self, prefix: str = "") -> Q:
        """Sitzungen: öffentliche und die nichtöffentlichen, die die Person sehen darf."""
        return _und(
            self._sitzung_grund_q(prefix),
            self._sitzung_noe_q(prefix, Q(**{f"{prefix}is_public": True})),
        )

    def top_q(self, prefix: str = "") -> Q:
        """
        TOPs: öffentliche TOPs öffentlicher Sitzungen und die TOPs der Sitzungen mit sichtbarem Nichtöffentlichen;
        vertrauliche nur für den benannten Kreis.
        """
        sitzung = f"{prefix}meeting__"
        ohne_noe_recht = Q(**{f"{sitzung}is_public": True}) & (
            Q(**{f"{prefix}is_public": True}) | Q(**{f"{prefix}is_confidential": True})
        )
        return _und(
            self._sitzung_grund_q(sitzung), self._sitzung_noe_q(sitzung, ohne_noe_recht), self.kreis.top_q(prefix)
        )

    def vorlage_q(self, prefix: str = "") -> Q:
        """
        Vorlagen: öffentliche und die nichtöffentlichen, die die Person sehen darf; vertrauliche nur für den benannten
        Kreis.
        """
        ohne_noe_recht = Q(**{f"{prefix}is_public": True}) | Q(**{f"{prefix}is_confidential": True})
        return _und(
            self._vorlage_grund_q(prefix), self._vorlage_noe_q(prefix, ohne_noe_recht), self.kreis.vorlage_q(prefix)
        )

    def umlauf_q(self, prefix: str = "") -> Q:
        """
        Umlaufverfahren: wie Sitzungen ihres Gremiums – nichtöffentliche nur mit dem NÖ-Recht für Sitzungen. „Sitzungen
        sehen“ und „Umlaufverfahren sehen“ grenzen je für sich ein, wo sie nur mit Geltungsbereich gelten.
        """
        grund = [
            Q(**{f"{prefix}organization_id__in": sorted(self.kontext.kennungen(recht, GREMIUM))})
            for recht in (SITZUNG_NOE[1], UMLAUF_SEHEN)
            if self.nur_im_bereich(recht)
        ]
        noe: Q | None = None
        if not self.alle_noe_sitzungen:
            noe = Q(**{f"{prefix}is_public": True})
            if self.sitzung_gremien:
                noe |= Q(**{f"{prefix}organization_id__in": sorted(self.sitzung_gremien)})
            mandat = self._mandat_sitzungen.umlauf_q(prefix)
            if mandat is not None:
                noe |= mandat
        return _und(*grund, noe)

    def anlage_q(self, prefix: str = "") -> Q:
        """
        Anlagen nach der Regel von ``file_service.file_visible``, erweitert um die Geltungsbereiche.

        Das Elternobjekt bestimmt das Recht in derselben Reihenfolge wie ``file_service.file_parent``: Vorlage vor TOP
        vor Sitzung vor eingereichtem Antrag; Anlagen ohne Elternobjekt zählen wie Vorlagen-Anlagen. Das Grundrecht des
        Elternobjekts (Vorlagen, Sitzungen bzw. Anträge sehen) ist hier Teil der Regel; eine nichtöffentliche Anlage
        oder ein nichtöffentliches Elternobjekt verlangt zusätzlich, dass die Person dessen Nichtöffentliches sieht.
        Anhänge eines Antrags sind intern und nur mit ``antrag.sehen`` sichtbar (#584). Anlagen ohne Elternobjekt sieht
        nur, wer Vorlagen mandantenweit sehen darf. Eine vertrauliche Anlage sieht nur, wer das Elternobjekt sieht und
        für die Anlage benannt ist; die Anlagen einer vertraulichen Vorlage oder eines vertraulichen TOP folgen deren
        Kreis (:mod:`.kreis`).
        """

        def cond(**lookups: Any) -> Q:
            return Q(**{f"{prefix}{key}": value for key, value in lookups.items()})

        teile: list[Q] = []
        if self.irgendwo(VORLAGE_NOE[1]):
            vorlage = f"{prefix}paper__"
            # Benannt statt NÖ-Recht: für die vertrauliche Vorlage oder für die Anlage an einer öffentlichen Vorlage
            vorlage_oe = cond(paper__is_public=True) & (cond(is_public=True) | cond(is_confidential=True))
            an_vorlage = cond(paper__isnull=False) & _und(
                self._vorlage_grund_q(vorlage),
                self._vorlage_noe_q(vorlage, vorlage_oe | cond(paper__is_confidential=True)),
                self.kreis.vorlage_q(vorlage),
            )
            teile.append(an_vorlage)
            if self.mandantenweit(VORLAGE_NOE[1]):
                ohne = cond(
                    paper__isnull=True,
                    agenda_item__isnull=True,
                    meeting__isnull=True,
                    application__isnull=True,
                    erzeugt_aus__isnull=True,
                )
                if not self.alle_noe_vorlagen:
                    ohne &= cond(is_public=True) | cond(is_confidential=True)
                teile.append(ohne)
        if self.irgendwo(SITZUNG_NOE[1]):
            top_sitzung, sitzung = f"{prefix}agenda_item__meeting__", f"{prefix}meeting__"
            eigene_oe = cond(is_public=True) | cond(is_confidential=True)
            top_oe = cond(agenda_item__meeting__is_public=True) & (
                (cond(agenda_item__is_public=True) & eigene_oe) | cond(agenda_item__is_confidential=True)
            )
            an_top = cond(paper__isnull=True, agenda_item__isnull=False) & _und(
                self._sitzung_grund_q(top_sitzung),
                self._sitzung_noe_q(top_sitzung, top_oe),
                self.kreis.top_q(f"{prefix}agenda_item__"),
            )
            sitzung_oe = cond(meeting__is_public=True) & eigene_oe
            an_sitzung = cond(paper__isnull=True, agenda_item__isnull=True, meeting__isnull=False) & _und(
                self._sitzung_grund_q(sitzung), self._sitzung_noe_q(sitzung, sitzung_oe)
            )
            teile += [an_top, an_sitzung, self._eingefroren_q(cond)]
        if self.irgendwo(ANTRAG_SEHEN):
            am_antrag = cond(
                paper__isnull=True, agenda_item__isnull=True, meeting__isnull=True, application__isnull=False
            )
            teile.append(am_antrag & self.antrag_q(f"{prefix}application__"))
        sichtbar = _oder(teile)
        return _leer(prefix) if sichtbar is None else sichtbar & self.kreis.anlage_q(prefix)

    def _eingefroren_q(self, cond: Callable[..., Q]) -> Q:
        """
        Beim Abschluss eingefrorene Dokumente der Ablage (Niederschrift, Einladung, Beschlussauszug; Issue #154) nach
        der Regel für Anlagen an ihrer Sitzung: Grundrecht für Sitzungen und, wenn Dokument oder Sitzung
        nichtöffentlich sind, deren Nichtöffentliches (wie ``file_service.eingefroren_aus`` für geladene Objekte).

        Ein nichtöffentliches eingefrorenes Dokument zeigt die Sitzung vollständig, auch ihre vertraulichen TOPs.
        Es sieht deshalb nur, wer alle vertraulichen TOPs der Sitzung sieht (beim Beschlussauszug: diesen TOP).
        """
        from apps.session.models import SessionAgendaItem, SessionMeeting
        from apps.session.services.file_service import AUS_SITZUNG, AUS_TOP

        vertraulich = SessionAgendaItem.objects.filter(is_confidential=True)
        gesperrt = vertraulich.exclude(pk__in=vertraulich.filter(self.kreis.top_q()).values("pk"))

        def ursprung(sitzungen_q: Q, *, vollstaendig: bool) -> Q:
            sitzungen = SessionMeeting.objects.filter(sitzungen_q)
            tops = SessionAgendaItem.objects.filter(meeting__in=sitzungen.values("pk"))
            if vollstaendig:
                sitzungen = sitzungen.exclude(pk__in=gesperrt.values("meeting_id"))
                tops = tops.exclude(pk__in=gesperrt.values("pk"))
            return cond(dokumentart__in=AUS_SITZUNG, erzeugt_aus__in=sitzungen.values("pk")) | cond(
                dokumentart__in=AUS_TOP, erzeugt_aus__in=tops.values("pk")
            )

        grund = self._sitzung_grund_q("")
        sichtbar = cond(is_public=True) & ursprung(_und(grund, Q(is_public=True)), vollstaendig=False)
        noe = Q() if self.alle_noe_sitzungen else self._noe_ueber_bereiche_q()
        if noe is not None:
            sichtbar |= (cond(is_public=True) & ursprung(_und(grund, noe), vollstaendig=False)) | ursprung(
                _und(grund, noe), vollstaendig=True
            )
        eingefroren = cond(
            paper__isnull=True, agenda_item__isnull=True, meeting__isnull=True, erzeugt_aus__isnull=False
        )
        return eingefroren & sichtbar

    def _noe_ueber_bereiche_q(self) -> Q | None:
        """Sitzungen, deren Nichtöffentliches die Person über einen Geltungsbereich oder ihr Mandat sieht."""
        teile = (sitzungen_der_gremien_q(self.sitzung_gremien), self._mandat_sitzungen.sitzung_q())
        return _oder(teil for teil in teile if teil is not None)

    # -- Prüfungen geladener Objekte -----------------------------------------------------------------------------

    def _grund(self, recht: str, objekt: Any) -> bool:
        """Grundrecht wie in den Listenfiltern: Nur wer es ausschließlich mit Geltungsbereich hat, wird eingeschränkt."""
        return not self.nur_im_bereich(recht) or self.gilt_fuer(recht, objekt)

    def sieht_noe_sitzung(self, meeting: Any) -> bool:
        """
        Sieht die Person die nichtöffentlichen Inhalte dieser Sitzung? Vertrauliche TOPs prüft zusätzlich
        :meth:`sieht_top`.
        """
        if self.alle_noe_sitzungen:
            return True
        if self.sitzung_gremien and any(
            str(org_id) in self.sitzung_gremien for org_id in meeting.participating_organization_ids
        ):
            return True
        return self._mandat_sitzungen.sieht_sitzung(meeting)

    def sieht_noe_vorlage(self, paper: Any) -> bool:
        """Sieht die Person diese Vorlage mit ihren nichtöffentlichen Inhalten? Eine vertrauliche nur der Kreis."""
        if paper.is_confidential:
            return self.kreis.vorlage(paper)
        if self.alle_noe_vorlagen:
            return True
        if str(paper.body_id) in self.vorlage_koerperschaften or str(paper.lead_department_id) in self.vorlage_aemter:
            return True
        if self._an_station(paper, self.vorlage_aemter):
            return True
        return self._mandat_vorlagen.sieht_vorlage(paper)

    def sieht_noe_niederschrift(self, meeting: Any) -> bool:
        """
        Nichtöffentliche Teile der Niederschrift dieser Sitzung: das eigene Recht ``niederschrift.noe_sehen`` an der
        Sitzung und deren Nichtöffentliches (heute folgen beide aus demselben Häkchen, mit der Rollenmatrix getrennt).
        """
        if self.gilt_fuer("niederschrift.noe_sehen", meeting):
            return self.sieht_noe_sitzung(meeting)
        # Kraft Mandats: die Niederschrift gehört zu den Unterlagen des Gremiums (Issue #761)
        return self._mandat_sitzungen.sieht_sitzung(meeting)

    def sieht_noe_top(self, item: Any) -> bool:
        """
        Nichtöffentliche Texte dieses TOP (Beschluss, Protokoll, Stimmen in der Niederschrift): beim vertraulichen TOP
        der benannte Kreis (Issue #774), sonst wie :meth:`sieht_noe_niederschrift`.
        """
        if item.is_confidential:
            return self.sieht_top(item)
        return self.sieht_noe_niederschrift(item.meeting)

    def sieht_sitzung(self, meeting: Any) -> bool:
        """Einzelne Sitzung nach :meth:`sitzung_q`."""
        return self._grund(SITZUNG_NOE[1], meeting) and (bool(meeting.is_public) or self.sieht_noe_sitzung(meeting))

    def sieht_top(self, item: Any) -> bool:
        """Einzelner TOP nach :meth:`top_q`."""
        meeting = item.meeting
        ohne_noe_recht = bool(meeting.is_public and (item.is_public or item.is_confidential))
        return (
            self._grund(SITZUNG_NOE[1], meeting)
            and (ohne_noe_recht or self.sieht_noe_sitzung(meeting))
            and self.kreis.top(item)
        )

    def sieht_alle_tops(self, meeting: Any) -> bool:
        """
        Sieht die Person jeden vertraulichen TOP dieser Sitzung? Nur dann zeigen Dokumente mit dem vollständigen
        nichtöffentlichen Teil (eingefrorene Niederschrift, Ladung) nichts, was ihr verborgen bleiben muss.
        """
        vertraulich = meeting.agenda_items.filter(is_confidential=True)
        return not vertraulich.exclude(pk__in=vertraulich.filter(self.kreis.top_q()).values("pk")).exists()

    def sieht_vorlage(self, paper: Any) -> bool:
        """Einzelne Vorlage nach :meth:`vorlage_q`."""
        return self._grund(VORLAGE_NOE[1], paper) and (bool(paper.is_public) or self.sieht_noe_vorlage(paper))

    def sieht_umlauf(self, umlauf: Any) -> bool:
        """Einzelnes Umlaufverfahren nach :meth:`umlauf_q`."""
        if not self._grund(SITZUNG_NOE[1], umlauf) or not self._grund(UMLAUF_SEHEN, umlauf):
            return False
        return (
            bool(umlauf.is_public)
            or self.alle_noe_sitzungen
            or str(umlauf.organization_id) in self.sitzung_gremien
            or self._mandat_sitzungen.sieht_umlauf(umlauf)
        )

    def sieht_anlage(self, session_file: Any) -> bool:
        """Einzelne Anlage nach :meth:`anlage_q`, mit dem Grundrecht des Elternobjekts (``file_service.file_visible``)."""
        return self._anlage(session_file, grundrecht=True)

    def sieht(self, objekt: Any) -> bool:
        """
        Regel für Nichtöffentliches an einem geladenen Objekt. Objekte ohne Merkmal ``is_public`` gelten als sichtbar;
        ein Objekt mit diesem Merkmal, das die Regel nicht kennt, ist ein Programmierfehler (``ValueError``).
        """
        name = type(objekt).__name__
        if name == "SessionMeeting":
            return self.sieht_sitzung(objekt)
        if name == "SessionAgendaItem":
            return self.sieht_top(objekt)
        if name == "SessionPaper":
            return self.sieht_vorlage(objekt)
        if name == "SessionProtocol":
            return self.sieht_sitzung(objekt.meeting)
        if name == "SessionFile":
            return self._anlage(objekt, grundrecht=False)
        if name == "SessionCircularResolution":
            return self.sieht_umlauf(objekt)
        if hasattr(objekt, "is_public"):
            raise ValueError(f"Für {name} kennt die zentrale Prüfung keine Regel für Nichtöffentliches")
        return True

    def _anlage(self, session_file: Any, *, grundrecht: bool) -> bool:
        """Anlagenregel; ohne ``grundrecht`` nur der Teil für Nichtöffentliches (das Recht prüft dann :func:`darf`)."""
        from apps.session.services.file_service import eingefrorener_top, file_parent, is_application_file

        if not self.kreis.anlage(session_file):
            return False
        # Für eine vertrauliche Anlage ersetzt die Benennung (eben geprüft) das NÖ-Recht an der Anlage selbst
        eigene_oe = bool(session_file.is_public or session_file.is_confidential)
        eltern = file_parent(session_file)
        if is_application_file(session_file):
            # Anträge sind intern: sichtbar nur mit dem Recht, Anträge zu sehen (#584), gleich ob öffentlich markiert
            return self.gilt_fuer(ANTRAG_SEHEN, session_file.application)
        if eltern is None and getattr(session_file, "erzeugt_aus", None):
            # Eingefrorenes Dokument, dessen Sitzung es nicht mehr gibt: wie in ``anlage_q`` für niemanden
            return False
        if eltern is None:
            # Ohne Elternobjekt wie eine Anlage an einer Vorlage, also restriktiv
            if grundrecht and not self.mandantenweit(VORLAGE_NOE[1]):
                return False
            return self.alle_noe_vorlagen or eigene_oe
        if session_file.paper_id:
            noetig, oeffentlich, noe = VORLAGE_NOE[1], bool(eltern.is_public), self.sieht_noe_vorlage(eltern)
            bezug = eltern
        elif session_file.agenda_item_id:
            bezug = eltern.meeting
            oeffentlich = bool(eltern.is_public and bezug.is_public)
            noetig, noe = SITZUNG_NOE[1], self.sieht_noe_sitzung(bezug)
            if eltern.is_confidential:
                noe = (noe or bool(bezug.is_public)) and self.kreis.top(eltern)
        else:
            bezug = eltern
            oeffentlich = bool(bezug.is_public)
            noetig, noe = SITZUNG_NOE[1], self.sieht_noe_sitzung(bezug)
            if noe and not session_file.is_public and getattr(session_file, "erzeugt_aus", None):
                # Eingefrorenes Dokument: zeigt auch die vertraulichen TOPs der Sitzung (wie ``_eingefroren_q``)
                top = eingefrorener_top(session_file)
                noe = self.kreis.top(top) if top is not None else self.sieht_alle_tops(bezug)
        if grundrecht and not (self.irgendwo(noetig) and self._grund(noetig, bezug)):
            return False
        return (eigene_oe and oeffentlich) or noe


def zugriff_fuer(session_user: Any, *, rechtenamen: Collection[str] | None = None, tag: date | None = None) -> Zugriff:
    """
    Zugriff einer Person (``SessionUser``) in ihrem Mandanten.

    ``rechtenamen``: die schon berechneten Rechte der Person (``SessionPermissionChecker``), damit sie
    je Anfrage nur einmal entstehen. Ohne Schalter des Mandanten kostet der Zugriff keine weitere Abfrage
    (``aufloesung.zugriffskontext``).
    """
    from apps.session.permissions import SessionPermissionChecker

    from .aufloesung import zugriffskontext

    if not session_user:
        return Zugriff()
    if rechtenamen is None:
        rechtenamen = SessionPermissionChecker(session_user).permissions
    kontext = zugriffskontext(session_user, tag=tag)
    # Befristete Zuweisungen für den ganzen Mandanten gelten wie eine Rolle, solange sie wirken
    namen = {*rechtenamen, *kontext.mandantenweit}
    return Zugriff(namen, kontext=kontext, session_user=session_user, tag=tag)


def eigener_zugriff(session_user: Any, *, tag: date | None = None) -> Zugriff:
    """
    Zugriff nur aus den eigenen Rollen und Zuweisungen, ohne Vertretungen: für Empfänger von Mails, für das
    Vier-Augen-Prinzip und für die Frage, was eine vertretene Person selbst darf (keine Kettenvertretung).
    """
    from apps.session.permissions import role_permissions

    if not session_user:
        return Zugriff()
    return zugriff_fuer(session_user, rechtenamen=role_permissions(session_user), tag=tag)


def als_zugriff(rechte: Collection[str]) -> Zugriff:
    """Ein ``Zugriff`` bleibt, wie er ist; eine Menge von Rechten wird einer ohne Geltungsbereiche."""
    return rechte if isinstance(rechte, Zugriff) else Zugriff(rechte)


# =============================================================================
# Geltungsbereiche eines Objekts und die Prüfung darf()
# =============================================================================


#: Objekte mit eigenem Geltungsbereich und die Objektarten der Rechte, die an ihnen gelten
BEZUGSARTEN: Final[dict[str, frozenset[str]]] = {
    "SessionPaper": frozenset({"vorlage"}),
    # Station: das Mitzeichnen gilt auch an ihrem Amt, alles andere an der Vorlage (``Zugriff.gilt_fuer``)
    "SessionCosignature": frozenset({"vorlage"}),
    "SessionMeeting": frozenset({"sitzung", "tagesordnung", "niederschrift", "beschluss"}),
    "SessionCircularResolution": frozenset({"umlauf"}),
    "SessionApplication": frozenset({"antrag"}),
}
#: Weg von abhängigen Objekten zu ihrem Bezugsobjekt, auch über mehrere Schritte (Empfänger → Versand → Sitzung)
_BEZUGSWEGE: Final[dict[str, str]] = {
    "SessionAgendaItem": "meeting",
    "SessionApplicationProgress": "application",
    "SessionApplicationStation": "application",
    "SessionAttendance": "meeting",
    "SessionAttendanceDisruption": "attendance",
    "SessionCircularVote": "circular",
    "SessionConsultation": "paper",
    "SessionInvitationDispatch": "meeting",
    "SessionInvitationRecipient": "dispatch",
    "SessionMeetingPackage": "meeting",
    "SessionNiederschriftVorschlag": "meeting",
    "SessionPaperVersion": "paper",
    "SessionProtocol": "meeting",
    "SessionProtocolCorrection": "protocol",
    "SessionResolutionForwarding": "agenda_item",
    "SessionVote": "agenda_item",
}


def bezugsobjekt(objekt: Any) -> Any:
    """
    Vorlage, Sitzung, Umlaufverfahren oder Antrag, nach denen sich der Geltungsbereich eines Objekts richtet; ``None``
    für Objekte ohne Geltungsbereich (Personen, Gremien, Einstellungen).
    """
    name = type(objekt).__name__
    if name in BEZUGSARTEN:
        return objekt
    if name in _BEZUGSWEGE:
        eltern = getattr(objekt, _BEZUGSWEGE[name])
        return bezugsobjekt(eltern) if eltern is not None else None
    if name == "SessionFile":
        from apps.session.services.file_service import file_parent

        eltern = file_parent(objekt)
        return bezugsobjekt(eltern) if eltern is not None else None
    return None


def geltungsbereiche(objekt: Any, *, lesen: bool = False) -> list[kern.Bereich]:
    """
    Geltungsbereiche eines Objekts (ADR „Rechte mit Geltungsbereich“).

    Sitzung, TOP und Niederschrift: die beteiligten Gremien (die Körperschaft erfasst der Bereichsbaum). Umlaufverfahren:
    sein Gremium. Vorlage: ihre Körperschaft, das federführende Amt und mit ``lesen`` die Gremien der Beratungsfolge
    (nur für die lesende Sicht der Schnittstelle; Oberfläche und Befehle fragen ohne ``lesen``). Antrag: das
    Zielgremium und das federführende Amt. Stationen (Mitzeichnung, Geschäftsgang) ergänzt :meth:`Zugriff.gilt_fuer`
    nur für die Leserechte und das Mitzeichnen. Anlage: die ihres Elternobjekts. Andere Objekte haben keinen; für sie wirken nur mandantenweite Rechte.
    """
    name = type(objekt).__name__
    if name == "SessionMeeting":
        return [bereich(GREMIUM, org_id) for org_id in objekt.participating_organization_ids if org_id]
    if name in ("SessionAgendaItem", "SessionProtocol"):
        return geltungsbereiche(objekt.meeting)
    if name == "SessionPaper":
        bereiche = [bereich(KOERPERSCHAFT, objekt.body_id)] if objekt.body_id else []
        if objekt.lead_department_id:
            bereiche.append(bereich(AMT, objekt.lead_department_id))
        if lesen:
            bereiche += [bereich(GREMIUM, c.organization_id) for c in objekt.consultations.all() if c.organization_id]
        return bereiche
    if name == "SessionApplication":
        bereiche = [bereich(GREMIUM, objekt.target_organization_id)] if objekt.target_organization_id else []
        if objekt.lead_department_id:
            bereiche.append(bereich(AMT, objekt.lead_department_id))
        return bereiche
    if name == "SessionCircularResolution":
        return [bereich(GREMIUM, objekt.organization_id)] if objekt.organization_id else []
    if name == "SessionFile":
        from apps.session.services.file_service import file_parent

        eltern = file_parent(objekt)
        return geltungsbereiche(eltern, lesen=lesen) if eltern is not None else []
    return []


def darf(zugriff: Collection[str], recht: str, objekt: Any = None) -> bool:
    """
    Darf die Person ``recht`` (Kennung des Katalogs, z. B. ``vorlage.bearbeiten``) ausüben?

    - Ohne Objekt: Das Recht gilt mandantenweit oder in mindestens einem Geltungsbereich (für Menüs und den Zugang zu
      Listen; die Liste filtert dann mit den Listenfiltern).
    - Mit Objekt: Das Recht gilt in einem Geltungsbereich des Objekts, und die Person sieht das Objekt nach der Regel
      für Nichtöffentliches. Die NÖ-Rechte selbst (``sitzung.noe_sehen``, ``vorlage.noe_sehen``,
      ``niederschrift.noe_sehen``) fragen, ob die Person die nichtöffentlichen Inhalte dieses Objekts sieht.

    Unbekannte Kennungen sind ein Programmierfehler (``ValueError``), nie ein stilles „nein“.
    """
    if recht not in katalog.KATALOG:
        raise ValueError(f"Unbekanntes Recht: {recht}")
    zugriff = als_zugriff(zugriff)
    if objekt is None:
        return zugriff.irgendwo(recht)
    if recht in SITZUNG_NOE_RECHTE:
        sitzung = objekt if type(objekt).__name__ == "SessionMeeting" else getattr(objekt, "meeting", None)
        if sitzung is None:
            raise ValueError(f"{recht} gilt nur für Sitzungen, TOPs und Niederschriften")
        if type(objekt).__name__ == "SessionAgendaItem" and objekt.is_confidential:
            # Vertraulicher TOP: Die Benennung ersetzt das NÖ-Recht, das Recht an der Niederschrift ersetzt sie nicht
            return (
                (recht == SITZUNG_NOE[0] or zugriff.gilt_fuer(recht, sitzung))
                and zugriff.gilt_fuer(SITZUNG_NOE[1], sitzung)
                and zugriff.sieht_top(objekt)
            )
        # Das Recht selbst muss an der Sitzung gelten (Niederschrift eigens), dazu das Grundrecht und die NÖ-Regel
        return (
            zugriff.gilt_fuer(recht, sitzung)
            and zugriff.gilt_fuer(SITZUNG_NOE[1], sitzung)
            and zugriff.sieht_noe_sitzung(sitzung)
        )
    if recht == VORLAGE_NOE[0]:
        if type(objekt).__name__ != "SessionPaper":
            raise ValueError(f"{recht} gilt nur für Vorlagen")
        return zugriff.gilt_fuer(VORLAGE_NOE[1], objekt) and zugriff.sieht_noe_vorlage(objekt)
    if not zugriff.gilt_fuer(recht, objekt):
        return False
    return zugriff.sieht(objekt)
