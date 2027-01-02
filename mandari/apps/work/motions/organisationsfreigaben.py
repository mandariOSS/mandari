# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Freigaben von Dokumenten und Ordnern an andere Organisationen (Issue #582, ADR 2026-12-03).

Wen man finden kann
    Im Teilen-Dialog sucht man Organisationen **derselben Partei** (``verzeichnis``): Organisationen, deren Partei
    (``Organization.party_group`` oder ``parties``, gepflegt nur von der Plattform, #1685) im selben Parteibaum liegt
    wie eine Partei der eigenen Organisation. Die Suche verlangt mindestens drei Zeichen und liefert höchstens
    ``VERZEICHNIS_TREFFER`` Treffer; eine Liste aller Organisationen oder Parteien der Plattform gibt es nie.
    Organisationen außerhalb der eigenen Partei (etwa ein Koalitionspartner) erreicht man nur, wenn man ihren
    Kurznamen genau nennt (``per_kurzname``), wie er in deren Adresse ``/work/<kurzname>/`` steht. Eine Organisation
    kann sich aus der Suche ihrer Partei austragen (``IN_PARTEISUCHE`` in ``Organization.settings``, Befehl
    ``work.organization.update_discoverability``); über den Kurznamen bleibt sie erreichbar.

Wer teilen und verwalten darf (Entscheidung 03.12.2026)
    Teilen nach außen ist ein Dokumentrecht: Teilen und eigene Freigaben entziehen braucht „Dokumente teilen“
    (``TEILEN``). Alle Freigaben der Organisation verwalten (fremde entziehen, eingehende ablehnen, Reiter
    „Von uns geteilt“) braucht dazu „Gastzugänge und Freigaben verwalten“ (``VERWALTEN``); allein reicht dieses
    Recht nicht (``verwaltet``).

Personen und Koalitionen (ADR 2026-12-03, Abschnitt 8)
    Eine Freigabe kann statt der ganzen Organisation nur eine Person dort erreichen (``OrganizationShare.person``):
    Man nennt die Organisation und die E-Mail-Adresse der Person (``person_in``, gedrosselt mit
    ``PERSONENSUCHEN_JE_STUNDE``; passen mehrere Konten, gilt wie bei der Anmeldung die genaue Schreibweise, sonst
    keins). Nur diese Person sieht die Freigabe, auch die Verwaltung ihrer Organisation nicht;
    sie kann sie selbst entfernen. Eine Koalition (``Koalition``) ist eine Gruppe von Organisationen, die ihre
    Mitglieder selbst pflegen (einladen, beitreten, umbenennen, austreten); eine Freigabe an sie erreicht alle
    Organisationen, die ihr gerade angehören.

Die ganze Partei (Issue #1820)
    Eine Freigabe kann alle Organisationen einer Partei erreichen (``OrganizationShare.partei``): die eigene Partei
    oder eine übergeordnete (``parteien_zum_teilen``), samt allen Unterparteien. Die Zugehörigkeit legt allein die
    Plattform fest und bestätigt sie ausdrücklich (``Organization.partei_bestaetigt_am`` im mandari-Admin); die Partei
    aus einer Buchung, die die Kundin selbst ausfüllt, genügt nicht. Senden und empfangen nur Organisationen mit
    bestätigter Partei; ändert sich die Partei, endet die Bestätigung und mit ihr jede Wirkung. Weil das ein großer
    Kreis ist, teilt an die Partei nur, wer dazu alle Freigaben der Organisation verwaltet (``verwaltet``), und nur
    zum Lesen oder Kommentieren. Es gibt weder Mitteilungen noch Spiegel in den Protokollen der empfangenden
    Organisationen (sie haben keine bestimmten Empfängerinnen); das Protokoll der Eigentümerin hält Anlegen, Ändern
    und Entziehen fest. Die Organisationen finden solche Dokumente unter „Mit uns geteilt“.

Wer benachrichtigt wird
    In der empfangenden Organisation die Mitglieder, die Freigaben verwalten (``verwaltet``, üblich Vorsitz und
    Geschäftsführung), bei einer Koalition in jeder ihrer Organisationen; bei einer persönlichen Freigabe nur die
    Person. Alle anderen finden das Dokument unter „Mit uns geteilt“. Die Mitteilung nennt Titel, Organisation und
    Stufe, nie den Inhalt.

Prüfprotokoll
    Anlegen, Ändern und Entziehen stehen im Protokoll der Eigentümerin (Befehl), dazu ein Spiegel ohne Titel im
    Protokoll jeder empfangenden Organisation (``spiegel``). Bei einer persönlichen Freigabe steht dort nur, dass ein
    Mitglied eine bekommen hat, mit Stufe: ohne Person, Titel, Eigentümerin und handelnde Person (``SPIEGEL_PERSOENLICH``).
    Alle Einträge sind Pflichteinträge: Fehlt einer, schreibt der Befehl nichts fest (409). Nur bei einem Rückzug
    (Entziehen, Privat, Austritt, Entfernen) darf der Spiegel bei einer *anderen* Organisation fehlen; dann steht statt
    seiner ein Vermerk bei der handelnden Organisation (``audit.spiegeln``), deren eigener Eintrag bleibt Pflicht.
    Wer in mehrere Protokolle schreibt, sperrt deren Kettenköpfe vorab in fester Reihenfolge
    (``audit.kettenkoepfe_sperren`` mit ``beteiligte``), betroffene Koalitionen und Freigaben davor, sonst verklemmen
    sich gleichzeitige Befehle.

Drosseln
    Neue Freigaben (``NEUE_JE_TAG``), Gründungen und Einladungen (``EINLADUNGEN_JE_TAG``) und Suchen nach Personen
    (``PERSONENSUCHEN_JE_STUNDE``) zählt ``gedrosselt`` dauerhaft in der Datenbank (``Freigabezaehler``), nicht im
    verdrängbaren Cache; Entziehen oder Austreten senken nichts, und abgelehnte Befehle zählen mit: Die Zählung steht
    in einem Block ``hub.commands.auch_bei_ablehnung`` und ist festgeschrieben, bevor ihre Sperre endet, auch wenn der
    Befehl danach scheitert. Deshalb zählen die Befehle, bevor sie etwas schreiben.
"""

from __future__ import annotations

import datetime as dt
import hashlib
from collections.abc import Iterable
from typing import Any, Final

from django.db import models
from django.urls import reverse
from django.utils import timezone

from apps.common.feldverschluesselung import pks_wo
from hub.commands import auch_bei_ablehnung

from .models import Freigabezaehler, Koalition, KoalitionMitglied, Motion, OrganizationShare

#: Mindestlänge und Trefferzahl der Suche im Verzeichnis
SUCHE_MINDESTENS: Final = 3
VERZEICHNIS_TREFFER: Final = 8

#: Beschreibung im Prüfprotokoll der empfangenden Organisation (ohne Titel)
SPIEGEL_EINGANG: Final = "Eingehende Freigabe einer anderen Organisation"
#: Dasselbe bei einer persönlichen Freigabe: Die Organisation der Person erfährt nicht, wer sie bekommen hat
SPIEGEL_PERSOENLICH: Final = "Persönliche Freigabe an ein Mitglied"

#: Recht, mit dem geteilt wird (Dokumentrecht)
TEILEN: Final = "motions.share"
#: Zusammen mit ``TEILEN``: alle Freigaben der Organisation verwalten (ausgehend und eingehend) und benachrichtigt
#: werden; allein reicht es nicht
VERWALTEN: Final = "guests.manage"
#: Schlüssel in ``Organization.settings``: ``False`` trägt die Organisation aus der Suche ihrer Partei aus
IN_PARTEISUCHE: Final = "in_parteisuche"

#: Höchstens so viele neue Freigaben an Organisationen je Organisation in 24 Stunden (gegen Massenversand von
#: Mitteilungen über Kurznamen)
NEUE_JE_TAG: Final = 50
#: Höchstens so viele Suchen nach einer Person in einer anderen Organisation je Mitgliedschaft und Stunde: Eine Suche
#: verrät, ob die Adresse dort Mitglied ist (gegen Ausforschen)
PERSONENSUCHEN_JE_STUNDE: Final = 30
#: Höchstens so viele Einladungen in Koalitionen je Organisation in 24 Stunden
EINLADUNGEN_JE_TAG: Final = 20
#: Höchstens so viele abgelaufene Zählerzeilen löscht ein Aufruf von ``gedrosselt``
ALTE_JE_LAUF: Final = 500
#: Zeitfenster je Drossel (``gedrosselt``)
FENSTER: Final = {
    Freigabezaehler.NEUE_FREIGABE: dt.timedelta(hours=24),
    Freigabezaehler.EINLADUNG: dt.timedelta(hours=24),
    Freigabezaehler.PERSONENSUCHE: dt.timedelta(hours=1),
}


class _OhneAnfrage:
    """
    Anfrage ohne Angaben für Einträge über die Mandantengrenze: Das Prüfprotokoll der anderen Organisation erhält weder
    IP-Adresse noch Browserkennung der handelnden Person (``audit.log_event`` nähme sie sonst aus der Anfrage).
    """

    META: dict[str, str] = {}
    membership = None


OHNE_ANFRAGE: Final = _OhneAnfrage()


def verwaltet(membership: Any) -> bool:
    """Verwaltet die Person alle Freigaben ihrer Organisation an andere (``TEILEN`` und ``VERWALTEN``)?"""
    return (
        membership is not None
        and not getattr(membership, "is_guest", False)
        and bool(membership.has_permission(TEILEN))
        and bool(membership.has_permission(VERWALTEN))
    )


def in_parteisuche(organization: Any) -> bool:
    """Ist die Organisation in der Suche ihrer Partei zu finden (Standard: ja)?"""
    return _eingetragen(getattr(organization, "settings", None))


def _eingetragen(einstellungen: Any) -> bool:
    return (einstellungen or {}).get(IN_PARTEISUCHE, True) is not False


def _gezaehlt(art: str, schluessel: Any, jetzt: dt.datetime) -> int:
    """Vorgänge dieser Art und dieses Schlüssels im Zeitfenster (``FENSTER``)."""
    return Freigabezaehler.objects.filter(art=art, schluessel=schluessel, gezaehlt_am__gte=jetzt - FENSTER[art]).count()


def _nacheinander(art: str, schluessel: Any) -> None:
    """
    Zählen und Prüfen je Art und Schlüssel nacheinander, bis die Transaktion endet (``pg_advisory_xact_lock``): Sonst
    sähen gleichzeitige Anfragen (etwa Suchen über mehrere Dokumente) dieselbe Zahl und kämen alle unter der Grenze
    durch. Die Sperre nimmt nur ``gedrosselt``, auf oberster Ebene der Transaktion des Befehls und vor den Kettenköpfen
    (bei einer persönlichen Freigabe erst die Suche, dann die neue Freigabe). Sie endet erst, wenn die Zählung
    festgeschrieben ist, auch nach einer Ablehnung (``auch_bei_ablehnung``); ein Sicherungspunkt, in dem sie genommen
    wäre, gäbe sie beim Zurückrollen frei. Nur PostgreSQL; SQLite (Tests) läuft nicht nebenläufig.
    """
    from django.db import connection

    if connection.vendor != "postgresql":
        return
    with connection.cursor() as cursor:
        cursor.execute("SELECT pg_advisory_xact_lock(%s)", [_sperrkennung(art, schluessel)])


def _sperrkennung(art: str, schluessel: Any) -> int:
    """Schlüssel der Advisory-Sperre von ``_nacheinander`` (64 Bit mit Vorzeichen wie ``bigint``)."""
    kennung = hashlib.blake2b(f"work.freigabezaehler:{art}:{schluessel}".encode(), digest_size=8).digest()
    return int.from_bytes(kennung, "big", signed=True)


def _alte_vergessen(jetzt: dt.datetime) -> None:
    """
    Zeilen älter als das längste Fenster löschen, höchstens ``ALTE_JE_LAUF`` je Aufruf und nur solche, die gerade
    niemand sperrt (``SKIP LOCKED``): Das Aufräumen in der Transaktion eines Befehls wartet so nie auf einen anderen
    Befehl (sonst verklemmten sich zwei Befehle, die es vor bzw. nach ihren Kettenköpfen aufrufen).
    """
    alte = list(
        Freigabezaehler.objects.select_for_update(skip_locked=True)
        .filter(gezaehlt_am__lt=jetzt - max(FENSTER.values()))
        .values_list("pk", flat=True)[:ALTE_JE_LAUF]
    )
    if alte:
        Freigabezaehler.objects.filter(pk__in=alte).delete()


def gedrosselt(art: str, schluessel: Any, hoechstens: int) -> bool:
    """
    Einen Vorgang zählen (``Freigabezaehler``); ``True`` ohne zu zählen, wenn im Zeitfenster schon ``hoechstens``
    gezählt sind (dann unterbleibt der Vorgang).

    Gezählt wird in der Transaktion des Befehls, bevor er etwas tut: Lässt sich der Zähler nicht schreiben, scheitert
    der Befehl, eine Suche findet nicht statt. Scheitert der Befehl später, bleibt die Zählung trotzdem, sonst zählten
    gerade abgelehnte Suchen nicht (die verraten, ob eine Adresse Mitglied ist): Sie steht in einem Block
    ``auch_bei_ablehnung``, und der Dispatcher schreibt sie in derselben Transaktion fest, bevor die Sperre endet. Ein
    gleichzeitiger Vorgang derselben Art und desselben Schlüssels wartet so auf die Sperre und zählt den abgelehnten mit
    (``_nacheinander``). Alte Zeilen fallen nebenbei weg (``_alte_vergessen``).
    """
    with auch_bei_ablehnung():
        _nacheinander(art, schluessel)
        jetzt = timezone.now()
        _alte_vergessen(jetzt)
        if _gezaehlt(art, schluessel, jetzt) >= hoechstens:
            return True
        Freigabezaehler.objects.create(art=art, schluessel=schluessel, gezaehlt_am=jetzt)
        return False


def zu_viele_neue(organization: Any) -> bool:
    """
    Hat die Organisation in den letzten 24 Stunden schon ``NEUE_JE_TAG`` Freigaben angelegt (an Organisationen,
    Personen oder Koalitionen)? Nur nachsehen; gezählt wird beim Anlegen (``neue_gedrosselt``).
    """
    return _gezaehlt(Freigabezaehler.NEUE_FREIGABE, organization.pk, timezone.now()) >= NEUE_JE_TAG


def neue_gedrosselt(organization: Any) -> bool:
    """
    Eine neue Freigabe der Organisation zählen; ``True``, wenn es in 24 Stunden schon ``NEUE_JE_TAG`` waren. Jede
    erreicht die Verwaltung einer anderen Organisation: Ein Entziehen senkt den Zähler nicht, sonst ließe sich die
    Grenze mit Entziehen und erneutem Teilen umgehen (gegen Massenversand von Mitteilungen).
    """
    return gedrosselt(Freigabezaehler.NEUE_FREIGABE, organization.pk, NEUE_JE_TAG)


def parteien_zum_teilen(organization: Any) -> list[Any]:
    """
    Parteien, an die ``organization`` als Ganzes teilen kann (Issue #1820): ihre bestätigte Partei und alle
    übergeordneten, von unten nach oben; ohne bestätigte Partei keine.
    """
    from apps.tenants.models import PartyGroup, partei_kette, parteibaum

    if not organization.partei_bestaetigt:
        return []
    kette = partei_kette(organization.party_group_id, parteibaum())
    nach_kennung = PartyGroup.objects.in_bulk(kette)
    return [nach_kennung[kennung] for kennung in kette if kennung in nach_kennung]


def partei_wurzeln(organization: Any) -> set[Any]:
    """Kennungen der obersten Parteien (Wurzeln im Parteibaum) aller Parteien der Organisation."""
    from apps.tenants.models import PartyGroup

    eigene = set(organization.get_all_parties().values_list("pk", flat=True))
    if not eigene:
        return set()
    eltern = dict(PartyGroup.objects.values_list("pk", "parent_id"))
    wurzeln = set()
    for kennung in eigene:
        knoten, gesehen = kennung, set()
        while eltern.get(knoten) is not None and knoten not in gesehen:
            gesehen.add(knoten)
            knoten = eltern[knoten]
        wurzeln.add(knoten)
    return wurzeln


def _parteien_unter(wurzeln: set[Any]) -> set[Any]:
    """Alle Parteien (Knoten), deren Wurzel in ``wurzeln`` liegt."""
    from apps.tenants.models import PartyGroup

    eltern = dict(PartyGroup.objects.values_list("pk", "parent_id"))
    treffer = set()
    for kennung in eltern:
        knoten, gesehen = kennung, set()
        while eltern.get(knoten) is not None and knoten not in gesehen:
            gesehen.add(knoten)
            knoten = eltern[knoten]
        if knoten in wurzeln:
            treffer.add(kennung)
    return treffer


def _verzeichnis_q(organization: Any) -> models.Q | None:
    wurzeln = partei_wurzeln(organization)
    if not wurzeln:
        return None
    parteien = _parteien_unter(wurzeln)
    return models.Q(party_group_id__in=parteien) | models.Q(parties__in=parteien)


def _kandidaten(organization: Any) -> Any:
    """Aktive andere Organisationen."""
    from apps.tenants.models import Organization

    return Organization.objects.filter(is_active=True).exclude(pk=organization.pk)


def _auffindbare(kandidaten: Any) -> Any:
    """
    Die ``kandidaten``, die sich nicht aus der Suche ihrer Partei ausgetragen haben (ohne Schlüssel: auffindbar).

    ``Organization.settings`` ist verschlüsselt (#1695), die Datenbank kann nicht darin suchen: geprüft wird nach dem
    Entschlüsseln. Deshalb erst in der Datenbank eingrenzen (Partei, Name, Kennung), dann diese Funktion.
    """
    ausgetragen = pks_wo(kandidaten, "settings", lambda einstellungen: not _eingetragen(einstellungen))
    return kandidaten.exclude(pk__in=ausgetragen)


def verzeichnis(organization: Any, suche: str) -> list[Any]:
    """
    Organisationen derselben Partei, deren Name die Suche enthält (mindestens ``SUCHE_MINDESTENS`` Zeichen),
    höchstens ``VERZEICHNIS_TREFFER``, nach Name. Ohne Partei oder mit zu kurzer Suche: keine.
    """
    suche = (suche or "").strip()
    bedingung = _verzeichnis_q(organization)
    if len(suche) < SUCHE_MINDESTENS or bedingung is None:
        return []
    treffer = _kandidaten(organization).filter(bedingung).filter(name__icontains=suche)
    return list(_auffindbare(treffer).distinct().order_by("name")[:VERZEICHNIS_TREFFER])


def im_verzeichnis(organization: Any, kandidat: Any) -> bool:
    """Gehört ``kandidat`` zur selben Partei wie ``organization`` (aktiv und nicht aus der Suche ausgetragen)?"""
    bedingung = _verzeichnis_q(organization)
    if bedingung is None:
        return False
    return bool(_auffindbare(_kandidaten(organization).filter(bedingung, pk=kandidat.pk)).exists())


def per_kurzname(organization: Any, kurzname: str) -> Any:
    """
    Aktive Organisation mit genau diesem Kurznamen (außer der eigenen) oder ``None``; auch eine, die sich aus der Suche
    ihrer Partei ausgetragen hat (wer den Kurznamen kennt, meint sie ausdrücklich).
    """
    kurzname = (kurzname or "").strip().strip("/").lower()
    if not kurzname:
        return None
    return _kandidaten(organization).filter(slug=kurzname).first()


def personensuche_gedrosselt(membership: Any) -> bool:
    """
    Zählt eine Suche nach einer Person (``gedrosselt``); ``True``, wenn das Konto diese Stunde schon zu oft gesucht hat
    (je Konto, nicht je Mitgliedschaft: mehrere Mitgliedschaften vervielfachen die Grenze nicht).
    """
    return gedrosselt(Freigabezaehler.PERSONENSUCHE, membership.user_id, PERSONENSUCHEN_JE_STUNDE)


def _eindeutig(mitglieder: list[Any], email: str) -> Any:
    """
    Die Mitgliedschaft zur Adresse unter ``mitglieder`` (Konten zu ``User.objects.mit_email``, mit ``user`` geladen)
    oder ``None``. Mehrere gibt es nur, wenn Altkonten ohne Blind-Index dabei sind, deren Adressen sich in der
    Schreibweise unterscheiden (auch neben einem Konto mit Index): Dann gilt nur das Konto genau dieser Schreibweise,
    sonst keins, statt zu raten. Anders als bei der Anmeldung (``find_by_email``) bekommt das Konto mit Index keinen
    Vorrang: Eine Freigabe an die falsche Person wäre nicht mehr zurückzuholen.
    """
    if len(mitglieder) <= 1:
        return mitglieder[0] if mitglieder else None
    genau = [m for m in mitglieder if m.user.email == email]
    return genau[0] if len(genau) == 1 else None


def person_in(organization: Any, email: str) -> Any:
    """
    Aktive Mitgliedschaft (kein Gast) mit genau dieser E-Mail-Adresse in ``organization`` oder ``None``. Nur über die
    ganze Adresse (Blind-Index), nie über Namen oder Teile: Wer die Adresse nicht kennt, findet niemanden. Mehrdeutige
    Altkonten: ``_eindeutig``.
    """
    from apps.accounts.models import User
    from apps.tenants.models import Membership

    email = (email or "").strip()
    if "@" not in email:
        return None
    konten = User.objects.mit_email(email).filter(is_active=True)
    mitglieder = list(
        Membership.objects.filter(
            organization=organization, user__in=konten, is_active=True, is_guest=False
        ).select_related("user", "organization")
    )
    return _eindeutig(mitglieder, email)


def persoenliche_freigabe(freigaben: Any, organization: Any, email: str) -> OrganizationShare | None:
    """
    Unter ``freigaben`` (der eigenen Organisation, gesperrt) die persönliche Freigabe an die Person mit genau dieser
    E-Mail-Adresse in ``organization`` oder ``None``. Sucht nur in den eigenen Freigaben, nicht unter den aktiven
    Mitgliedern; der Aufrufer zählt die Anfrage trotzdem zur Drossel (``personensuche_gedrosselt``). Mehrdeutige
    Altkonten wie bei ``person_in`` (``_eindeutig``): Gemeint ist das Konto der genauen Schreibweise, nie eine Freigabe
    an ein anderes Konto.
    """
    from apps.accounts.models import User
    from apps.tenants.models import Membership

    email = (email or "").strip()
    if "@" not in email:
        return None
    person = _eindeutig(
        list(
            Membership.objects.filter(organization=organization, user__in=User.objects.mit_email(email)).select_related(
                "user"
            )
        ),
        email,
    )
    if person is None:
        return None
    gefunden: OrganizationShare | None = freigaben.filter(
        recipient=organization, koalition__isnull=True, person_id=person.pk
    ).first()
    return gefunden


def koalitionen(organization: Any) -> list[Koalition]:
    """Koalitionen, denen die Organisation angehört (beigetreten), nach Gründung."""
    return list(
        Koalition.objects.filter(
            mitglieder__organization=organization, mitglieder__status=KoalitionMitglied.AKTIV
        ).order_by("created_at")
    )


def einladungen(organization: Any) -> list[KoalitionMitglied]:
    """Offene Einladungen der Organisation in Koalitionen."""
    return list(
        KoalitionMitglied.objects.filter(organization=organization, status=KoalitionMitglied.EINGELADEN)
        .select_related("koalition", "eingeladen_von")
        .order_by("created_at")
    )


def zu_viele_einladungen(organization: Any) -> bool:
    """
    Zählt eine Gründung oder Einladung der Organisation (``gedrosselt``); ``True``, wenn es in 24 Stunden schon
    ``EINLADUNGEN_JE_TAG`` waren. Ein eigener Zähler statt der bestehenden Einladungen: Austreten oder Ablehnen setzt
    ihn nicht zurück (jede Einladung erreicht die Verwaltung einer anderen Organisation, gegen Massenversand).
    """
    return gedrosselt(Freigabezaehler.EINLADUNG, organization.pk, EINLADUNGEN_JE_TAG)


class NachfolgeUngeklaertError(Exception):
    """
    Die Nachfolge in der Pflege einer Koalition lässt sich gerade nicht sicher bestimmen (``nachfolge``): Eine
    dienstältere Organisation ist in diesem Moment gesperrt. Wiederholbar (409).
    """


def nachfolge(koalition: Koalition, ausser: Any, *, entfallend: Iterable[Any] = (), sperren: bool = False) -> Any:
    """
    Organisation, die die Pflege einer Koalition übernimmt, wenn ``ausser`` geht (ADR 2026-12-03, Abschnitt 8): unter
    den aktiven (nicht gesperrten) Mitgliedern das, das am längsten dabei ist; gibt es keines, das dienstälteste
    gesperrte. ``None`` ohne weitere Mitglieder. Organisationen aus ``entfallend`` kommen nicht in Frage (Löschung,
    ``vor_dem_loeschen``).

    Mit ``sperren`` (Austritt) zählt der Status unter einer Sperre der Organisationszeilen: Eine Sperrung, die danach
    beginnt, wartet auf den Austritt; die Pflege geht nie an eine Organisation, die schon gesperrt ist, während eine
    aktive bleibt. Ist eine Zeile gerade gesperrt (die Organisation wird in diesem Moment gesperrt, gelöscht oder
    geändert), wartet der Austritt nicht (``SKIP LOCKED``): Eine Löschung sperrt erst die Organisation und dann die
    Koalition, der Austritt umgekehrt, Warten verklemmte beide. Kommt eine solche Organisation in der Reihenfolge vor
    der ersten, deren aktiven Status die Sperre bestätigt hat, könnte gerade sie die Nachfolgerin sein: Dann übernimmt
    keine jüngere, sondern ``NachfolgeUngeklaertError`` (wiederholbar, der Austritt rollt zurück und gibt die Koalition
    frei). ``FOR NO KEY UPDATE`` lässt Einträge mit Fremdschlüssel auf die Organisation weiterlaufen. Der Aufrufer
    sperrt vorher die Koalition und danach erst die Kettenköpfe.
    """
    from apps.tenants.models import Organization

    mitglieder = list(
        KoalitionMitglied.objects.filter(koalition=koalition, status=KoalitionMitglied.AKTIV)
        .exclude(organization_id__in={getattr(ausser, "pk", ausser), *entfallend})
        .select_related("organization")
        .order_by("beigetreten_am", "created_at")
    )
    if not mitglieder:
        return None
    if not sperren:
        return next((m.organization for m in mitglieder if m.organization.is_active), mitglieder[0].organization)
    aktiv = dict(
        Organization.objects.select_for_update(no_key=True, skip_locked=True)
        .filter(pk__in=[m.organization_id for m in mitglieder])
        .order_by("slug")
        .values_list("pk", "is_active")
    )
    # Dienstälteste zuerst: Die erste bestätigt aktive übernimmt, eine gerade gesperrte davor lässt sich nicht übergehen
    for mitglied in mitglieder:
        if mitglied.organization_id not in aktiv:
            raise NachfolgeUngeklaertError
        if aktiv[mitglied.organization_id]:
            return mitglied.organization
    # Keine aktive: die dienstälteste (alle unter der Sperre als gesperrt bestätigt)
    return mitglieder[0].organization


def pflege_uebergeben(koalition: Koalition, organisation: Any) -> None:
    """Pflege übergeben und den Namen mit dem Schlüssel der neuen pflegenden Organisation neu verschlüsseln."""
    name = koalition.name
    koalition.organization = organisation
    koalition.name = name
    koalition.save(update_fields=["organization", "name"])


def entfallende_organisationen(organization: Any, origin: Any = None) -> set[Any]:
    """
    Kennungen der Organisationen, die mit ``organization`` in derselben Löschung entfallen: sie selbst und, wenn die
    Löschung von einer Abfrage über Organisationen ausgeht (``origin`` des Signals, etwa
    ``tenants.schreiben.organisationen_mit_praefix_loeschen``), alle Treffer dieser Abfrage. Vor den SQL-Löschungen
    (``pre_delete``) liefert die Abfrage noch alle.
    """
    from apps.tenants.models import Organization

    ergebnis = {organization.pk}
    if isinstance(origin, models.QuerySet) and origin.model is Organization:
        ergebnis |= set(origin.values_list("pk", flat=True))
    return ergebnis


def vor_dem_loeschen(organization: Any, origin: Any = None) -> None:
    """
    Eine Organisation wird gelöscht (``pre_delete``): Koalitionen, die sie pflegt, gehen an ein anderes Mitglied, statt
    mit ihr zu verschwinden (samt den Mitgliedschaften und Freigaben der anderen); ohne weitere Mitglieder enden sie
    hier (``Koalition.organization`` kaskadiert nicht). Ihre Freigaben enden mit der Kaskade, wie beim Austritt; die
    übrigen Organisationen sehen die Übergabe im Protokoll.

    Nachfolgerin wird nie eine Organisation derselben Löschung: weder eine aus der Abfrage, von der die Löschung ausgeht
    (``entfallende_organisationen``), noch eine, für die dieses Signal in der Löschung schon lief. Deren Mitgliedschaften
    enden nämlich hier sofort (die Kaskade nähme sie ohnehin mit): Wer schon geht, steht so in der Datenbank, in der
    Transaktion der Löschung, und rollt mit ihr zurück (wie ``audit.is_organization_deleting``, das an die Transaktion
    gebunden ist): Nach einer abgebrochenen Löschung gilt nichts davon weiter, und eine spätere Löschung beendet keine
    Koalition samt den Freigaben der anderen. Sonst zeigte die Koalition am Ende auf eine gelöschte Organisation, und die ganze Löschung scheiterte.

    Gesperrt wird wie beim Austritt (``work.coalition.leave``) erst die Koalition, dann die Mitgliedschaft, mehrere
    Koalitionen nach Kennung: Ein gleichzeitiger Austritt wartet und sieht danach die neue pflegende Organisation, ein
    vorher abgeschlossener fehlt schon in der Auswahl. Die Kettenköpfe der Protokolle sperrt die Übergabe vorab in fester
    Reihenfolge (``audit.kettenkoepfe_sperren``).
    """
    from apps.work.faction import audit

    entfallend = entfallende_organisationen(organization, origin)
    betroffen = set(KoalitionMitglied.objects.filter(organization=organization).values_list("koalition_id", flat=True))
    betroffen |= set(Koalition.objects.filter(organization=organization).values_list("pk", flat=True))
    if not betroffen:
        return
    gesperrt = list(Koalition.objects.select_for_update().filter(pk__in=betroffen).order_by("pk"))
    KoalitionMitglied.objects.filter(organization=organization).delete()
    uebergaben: list[tuple[Koalition, Any, list[Any]]] = []
    for koalition in gesperrt:
        if koalition.organization_id != organization.pk:
            continue
        neu = nachfolge(koalition, organization, entfallend=entfallend)
        if neu is None:
            koalition.delete()
            continue
        pflege_uebergeben(koalition, neu)
        uebrige = [o for o in koalition.aktive_organisationen() if o.pk not in entfallend]
        uebergaben.append((koalition, neu, uebrige))
    audit.kettenkoepfe_sperren(o for _, _, uebrige in uebergaben for o in uebrige)
    for koalition, neu, uebrige in uebergaben:
        for organisation in uebrige:
            audit.log_event(
                "update",
                koalition,
                organization=organisation,
                membership=None,
                changes={"grund": "organisation_geloescht", "pflege": neu.name, "koalition": str(koalition.pk)},
                request=OHNE_ANFRAGE,
            )


def ablauf_aus_datum(datum: dt.date | None) -> dt.datetime | None:
    """Ende des genannten Tages (Ortszeit) als Ablauf; ``None`` = ohne Ablauf."""
    if datum is None:
        return None
    ende = dt.datetime.combine(datum, dt.time(23, 59, 59))
    return timezone.make_aware(ende) if timezone.is_naive(ende) else ende


# =============================================================================
# Listen
# =============================================================================


def ausgehende(organization: Any, *, motion: Motion | None = None, folder: Any = None) -> list[OrganizationShare]:
    """Freigaben der Organisation an andere, wahlweise nur eines Dokuments oder Ordners, neueste zuerst."""
    abfrage = OrganizationShare.objects.filter(organization=organization)
    if motion is not None:
        abfrage = abfrage.filter(motion=motion)
    if folder is not None:
        abfrage = abfrage.filter(folder=folder)
    return list(
        abfrage.select_related(
            "recipient", "person__user", "koalition", "partei", "motion", "folder", "created_by__user"
        ).order_by("-created_at")
    )


def eingehende(membership: Any) -> list[OrganizationShare]:
    """
    Wirksame Freigaben anderer Organisationen, die ``membership`` erreichen (an ihre Organisation, an sie persönlich,
    an eine Koalition ihrer Organisation oder an ihre ganze Partei), nach Eigentümerin und Datum.
    """
    return list(
        OrganizationShare.objects.active()
        .fuer(membership)
        .select_related("organization", "motion", "folder", "koalition", "partei", "person")
        .order_by("organization__name", "-created_at")
    )


def geteilte_ordner(membership: Any) -> dict[Any, OrganizationShare]:
    """
    Je Ordner einer anderen Organisation, den ``membership`` über eine Ordner-Freigabe öffnet (samt Unterordnern):
    die wirksame Freigabe. Grundlage für das Blättern unter „Mit uns geteilt“.
    """
    from .models import _folder_subtrees, external_reader

    if not external_reader(membership):
        return {}
    freigaben = [
        share
        for share in OrganizationShare.objects.active()
        .fuer(membership)
        .filter(folder__isnull=False)
        .select_related("folder", "organization")
        if share.folder is not None and not share.folder.is_sworn_in_only()
    ]
    nach_org: dict[Any, list[OrganizationShare]] = {}
    for share in freigaben:
        nach_org.setdefault(share.organization_id, []).append(share)
    ergebnis: dict[Any, OrganizationShare] = {}
    for org_id, liste in nach_org.items():
        baeume = _folder_subtrees(org_id, [share.folder_id for share in liste])
        for share in liste:
            for folder_id in baeume[share.folder_id]:
                ergebnis.setdefault(folder_id, share)
    return ergebnis


# =============================================================================
# Benachrichtigung und Spiegel im Prüfprotokoll
# =============================================================================


def oeffnet(membership: Any, share_id: Any) -> bool:
    """
    Öffnet ``membership`` heute Dokument bzw. Ordner dieser Freigabe, auf welchem Weg auch immer (``can_access``,
    ``geteilte_ordner``)? Für die Weiterleitung einer Mitteilung über die Freigabe an eine Vertretung
    (``NotificationHub._deputy_may_see``): Eine persönliche Freigabe erreicht die Vertretung nicht, ihr Titel auch nicht.
    Unbekannte Freigabe: nein.
    """
    share = OrganizationShare.objects.filter(pk=share_id).select_related("motion", "folder").first()
    if share is None:
        return False
    if share.motion is not None:
        return bool(share.motion.can_access(membership))
    return share.folder_id is not None and share.folder_id in geteilte_ordner(membership)


def benachrichtigte(recipient: Any) -> Iterable[Any]:
    """Mitglieder der empfangenden Organisation, die über neue Freigaben informiert werden (``verwaltet``)."""
    from apps.tenants.models import Membership

    mitglieder = Membership.objects.filter(
        organization=recipient, is_active=True, is_guest=False, user__is_active=True
    ).select_related("user", "organization")
    return [m for m in mitglieder if verwaltet(m)]


def benachrichtigen(share: OrganizationShare) -> None:
    """
    Über eine neue Freigabe informieren: bei einer persönlichen Freigabe die Person, sonst die verwaltenden Mitglieder
    der empfangenden Organisation bzw. jeder Organisation der Koalition. Eine Freigabe an die ganze Partei meldet
    niemandem etwas (``empfangende_organisationen`` ist leer): Sie erreicht viele Organisationen, eine Mitteilung an
    jede wäre Massenversand.
    """
    from apps.work.notifications.models import NotificationType
    from apps.work.notifications.services import NotificationHub

    ziel = share.motion if share.motion_id else share.folder
    art = "Dokument" if share.motion_id else "Ordner"
    titel = getattr(ziel, "title", None) or getattr(ziel, "name", "")
    stufe = share.get_level_display()
    person = share.person if share.person_id else None
    if person is not None:
        # Den Titel erfährt die Person nur, wenn sie Dokument bzw. Ordner auch öffnen darf (ihre Rolle deckelt die
        # Freigabe, etwa ohne „Anträge sehen“), wie ihre Vertretung (``oeffnet``)
        if person.is_active and not person.is_guest and person.user.is_active and oeffnet(person, share.pk):
            NotificationHub.send(
                recipient=person,
                notification_type=NotificationType.MOTION_SHARED,
                title=f"{art} mit Ihnen geteilt",
                message=f"{share.organization.name} hat „{titel}“ mit Ihnen geteilt (Stufe: {stufe}).",
                link=reverse("work:organisationsfreigaben", kwargs={"org_slug": person.organization.slug}),
                metadata={"organization_share_id": str(share.pk)},
            )
        return
    an = f"der Koalition „{share.koalition.name}“" if share.koalition is not None else None
    # Gesperrte Organisationen erfahren keine Titel
    for organisation in share.empfangende_organisationen(nur_aktive=True):
        link = reverse("work:organisationsfreigaben", kwargs={"org_slug": organisation.slug})
        for mitglied in benachrichtigte(organisation):
            NotificationHub.send(
                recipient=mitglied,
                notification_type=NotificationType.MOTION_SHARED,
                title=f"{art} mit Ihrer Organisation geteilt",
                message=f"{share.organization.name} hat „{titel}“ mit {an or organisation.name} geteilt (Stufe: {stufe}).",
                link=link,
                metadata={"organization_share_id": str(share.pk)},
            )


def beteiligte(share: OrganizationShare) -> list[Any]:
    """
    Organisationen, in deren Prüfprotokoll ein Befehl zu dieser Freigabe schreibt: die Eigentümerin und jede
    empfangende Organisation (für ``audit.kettenkoepfe_sperren``); bei einer Freigabe an die ganze Partei nur die
    Eigentümerin.
    """
    return [share.organization, *share.empfangende_organisationen()]


def spiegel(share: OrganizationShare, aktion: str, *, rueckzug: bool = False, **angaben: Any) -> None:
    """
    Eintrag ohne Titel im Prüfprotokoll jeder empfangenden Organisation (Spiegel der Freigabe): der Organisation der
    Person bzw. jeder Organisation, die der Koalition gerade angehört.

    Eine persönliche Freigabe sieht in ihrer Organisation nur die Person (ADR 2026-12-03, Abschnitt 8). Ihr Spiegel
    nennt deshalb nur, dass ein Mitglied eine bekommen hat, mit Stufe (und beim Ende den Grund): keine Kennung der
    Person, keinen Titel, keine Eigentümerin und auch keine handelnde Person, selbst wenn die Person sie selbst entfernt
    (``work.organization_share.decline``: dort ist dieser Spiegel der eigene Pflichteintrag der handelnden
    Organisation, ohne ``rueckzug``). Die Eigentümerin protokolliert die Kennung der Person wie bisher.

    Eine Freigabe an die ganze Partei spiegelt nichts (``empfangende_organisationen`` ist leer, Issue #1820).

    Pflichteinträge (``audit.spiegeln``); die Kettenköpfe sperrt der Befehl vorab (``beteiligte``). Mit ``rueckzug``
    (die Eigentümerin entzieht, stellt privat oder tritt aus) scheitert der Befehl nicht am Protokoll der Empfängerin;
    dann steht ein Vermerk bei der Eigentümerin, der handelnden Organisation.
    """
    from apps.work.faction import audit

    if share.person_id:
        if share.recipient_id is None:
            return
        # Ohne handelnde Person: Im Befehl der Person nähme ``log_event`` sonst ihre Mitgliedschaft (``im_befehl``)
        with audit.im_befehl(None):
            audit.spiegeln(
                aktion,
                share,
                organization=share.recipient,
                vermerk_bei=share.organization,
                rueckzug=rueckzug,
                changes={"stufe": share.level, **({"grund": angaben["grund"]} if "grund" in angaben else {})},
                request=OHNE_ANFRAGE,
                object_repr=SPIEGEL_PERSOENLICH,
            )
        return
    # Koalitionen nur mit Kennung (das Protokoll ist eine Hash-Kette, Namen ließen sich nicht bereinigen)
    an: dict[str, str] = {}
    if share.koalition_id:
        an["koalition"] = str(share.koalition_id)
    for organisation in share.empfangende_organisationen():
        audit.spiegeln(
            aktion,
            share,
            organization=organisation,
            vermerk_bei=share.organization,
            rueckzug=rueckzug,
            changes={
                "von": share.organization.name,
                "art": "Ordner" if share.folder_id else "Dokument",
                **an,
                **angaben,
            },
            request=OHNE_ANFRAGE,
            object_repr=SPIEGEL_EINGANG,
        )


def bei_eigentuemerin(
    aktion: str, objekt: Any, motion: Motion, organisation: Any, beschreibung: str, **angaben: Any
) -> None:
    """
    Eintrag im Prüfprotokoll der Eigentümerin von ``motion`` für eine Handlung eines Mitglieds von ``organisation``
    über eine Freigabe (Issue #582), etwa einen Kommentar. Ohne Inhalt, ohne Titel, ohne IP-Adresse und Browserkennung;
    die Person steht am Objekt selbst (Kommentar), das Protokoll nennt ihre Organisation.

    Pflichteintrag (``audit.ProtokollGescheitertError``); die Kettenköpfe beider Organisationen sperrt der Befehl vorab
    (``audit.kettenkoepfe_sperren``).
    """
    from apps.work.faction import audit

    audit.log_event(
        aktion,
        objekt,
        organization=motion.organization,
        membership=None,
        changes={"organisation": organisation.name, "dokument_id": str(motion.pk), **angaben},
        request=OHNE_ANFRAGE,
        object_repr=beschreibung,
        pflicht=True,
    )


def angaben(share: OrganizationShare) -> dict[str, Any]:
    """
    Angaben einer Freigabe für das Prüfprotokoll der Eigentümerin (ohne Titel; Person, Koalition und Partei nur mit
    Kennung, das Protokoll ist eine Hash-Kette und ließe sich nicht bereinigen).
    """
    art = "Partei" if share.partei_id else "Koalition"
    ergebnis: dict[str, Any] = {
        "empfaenger": share.recipient.name if share.recipient is not None else art,
        "stufe": share.level,
        "herunterladen": share.allow_download,
        "gilt_bis": timezone.localdate(share.expires_at).isoformat() if share.expires_at else "",
    }
    if share.person_id:
        ergebnis["person"] = str(share.person_id)
    if share.koalition_id:
        ergebnis["koalition"] = str(share.koalition_id)
    if share.partei_id:
        ergebnis["partei"] = str(share.partei_id)
    return ergebnis
