# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Management-Command: Präsentationsumgebung „Demo-Drehbuch“ aufsetzen.

Baut auf der Demo-Umgebung (``setup_demo_environment``) eine Präsentation auf, in der eine einzige
Drucksache ihren Weg nimmt – von der Fraktion (Work) über den Sitzungsdienst (Session) bis ins
Bürgerportal (Insight) und in die OParl-Schnittstelle:

1. Mandant A (der Demo-Mandant) bekommt Wahlperiode und Nummernkreis des Profils, veröffentlicht im
   Bürgerportal und zeigt dort den Umsetzungsstand seiner Beschlüsse.
2. Mandant B „Bezirksamt Musterstadt-Süd (Demo)“ zählt seine Drucksachen selbst (eigener Zähler).
3. Die Leitstelle ist Administrator in A und B – daran lässt sich der Mandantenwechsel zeigen. Im Profil
   stadtstaat bilden A und B zudem eine Mandantengruppe mit Leitstellen-Übersicht, und Haupt- und Bauausschuss
   tagen in einer gemeinsamen Sitzung (Issue #317).
4. Die Musterfraktion ist über einen Einreichungs-Token mit Mandant A verbunden.
5. Drehbuch-Daten in A: Antrag im Entwurf (Work), kommende Sitzung mit Ö- und NÖ-Teil,
   Beratungsfolge, vergangene Sitzung mit Anwesenheit, namentlicher Abstimmung, Protokoll und
   Beschlusskontrolle sowie offene Sitzungsgeld-Positionen für das Vier-Augen-Prinzip.
6. Mandant A wird synchron im Prozess ins Bürgerportal gespiegelt; die Kommune bleibt ungelistet.

Jedes Modul schreibt seine Daten selbst (Kennzahl K1, Issue #1588): der Sitzungsdienst über
``apps.session.demodaten.drehbuch``, Work über ``apps.work.demodaten.drehbuch``, der RIS-Bestand über
``insight_core.demodaten.drehbuch`` und das Konto der Leitstelle über ``apps.accounts.demokonten``. Dieser Befehl ruft
sie nur in der richtigen Reihenfolge auf.

Idempotenz: Feste Titel und Slugs sind natürliche Schlüssel, wiederholte Läufe aktualisieren statt zu
verdoppeln. Ein erneuter Lauf setzt zugleich die live gespielten Schritte zurück (Antrag wieder im
Entwurf, TOP wieder öffentlich, Sitzungsgeld wieder offen) – so lässt sich das Drehbuch proben.
Vergebene Vorlagennummern bleiben vergeben, Nummernkreise zählen nur aufwärts.

Die Basisdemo wird nur angelegt, wenn der Demo-Mandant fehlt; ihre Passwörter rotieren sonst nicht.
Das Passwort der Leitstelle wird beim Anlegen erzeugt und nur dann ausgegeben (niemals gespeichert).

Verwendung:
    python manage.py setup_demo_praesentation                    # Profil nrw
    python manage.py setup_demo_praesentation --profil stadtstaat
    python manage.py setup_demo_praesentation --reset
"""

from __future__ import annotations

import secrets
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, cast
from urllib.parse import urlsplit

from django.conf import settings
from django.core.management import call_command
from django.core.management.base import BaseCommand, CommandError, CommandParser
from django.db import transaction
from django.urls import reverse
from django.utils import timezone

from apps.accounts import demokonten
from apps.accounts.models import User
from apps.common.demo_daten import DEMO_LEITSTELLE_EMAIL
from apps.common.management.commands.setup_demo_environment import (
    DEMO_EMAIL_DOMAIN,
    DEMO_ORG_SLUG,
    DEMO_SESSION_SLUG,
    DEMO_USERS,
    sitzungstermin,
)
from apps.session.demodaten import drehbuch as session_drehbuch

# Profile, Kennungen und Drehbuch-Daten stehen bei ihren Modulen; Tests und E2E-Tests lesen sie von hier
from apps.session.demodaten.drehbuch import BESCHLUSS_HALTESTELLE as BESCHLUSS_HALTESTELLE
from apps.session.demodaten.drehbuch import BESCHLUSS_LASTENRAD as BESCHLUSS_LASTENRAD
from apps.session.demodaten.drehbuch import DREHBUCH_SITZUNGEN as DREHBUCH_SITZUNGEN
from apps.session.demodaten.drehbuch import GREMIUM_BAU as GREMIUM_BAU
from apps.session.demodaten.drehbuch import GREMIUM_HA as GREMIUM_HA
from apps.session.demodaten.drehbuch import GRUPPE_NAME as GRUPPE_NAME
from apps.session.demodaten.drehbuch import GRUPPE_SLUG as GRUPPE_SLUG
from apps.session.demodaten.drehbuch import MANDANT_B_NAME as MANDANT_B_NAME
from apps.session.demodaten.drehbuch import MANDANT_B_SLUG as MANDANT_B_SLUG
from apps.session.demodaten.drehbuch import PROFILE as PROFILE
from apps.session.demodaten.drehbuch import SITZUNG_GEMEINSAM as SITZUNG_GEMEINSAM
from apps.session.demodaten.drehbuch import SITZUNG_KOMMEND as SITZUNG_KOMMEND
from apps.session.demodaten.drehbuch import SITZUNG_VERGANGEN as SITZUNG_VERGANGEN
from apps.session.demodaten.drehbuch import TOKEN_NAME as TOKEN_NAME
from apps.session.demodaten.drehbuch import TOP_GRUNDSTUECK as TOP_GRUNDSTUECK
from apps.session.demodaten.drehbuch import TOP_JUGENDZENTRUM as TOP_JUGENDZENTRUM
from apps.session.demodaten.drehbuch import TOP_REINIGUNG as TOP_REINIGUNG
from apps.session.demodaten.drehbuch import TOP_SPORTHALLE as TOP_SPORTHALLE
from apps.session.demodaten.drehbuch import VORLAGE_LEITSTELLE as VORLAGE_LEITSTELLE
from apps.session.demodaten.drehbuch import VORLAGEN_A as VORLAGEN_A
from apps.session.demodaten.drehbuch import VORLAGEN_B as VORLAGEN_B
from apps.session.demodaten.drehbuch import Profil as Profil
from apps.session.demodaten.drehbuch import Vorlage as Vorlage
from apps.work.demodaten import drehbuch as work_drehbuch
from apps.work.demodaten.drehbuch import ANTRAG_TITEL as ANTRAG_TITEL
from insight_core.demodaten import drehbuch as ris_drehbuch

LEITSTELLE = {
    "email": DEMO_LEITSTELLE_EMAIL,
    "first_name": "Leo",
    "last_name": "Leitstelle",
}


@dataclass
class Welt:
    """Was die Ausgabe (Links, Spickzettel) und die Tests brauchen: Mandanten, Antrag und Drehbuch-Sitzungen."""

    mandant_a: Any
    mandant_b: Any
    antrag: Any
    sitzung_kommend: Any
    sitzung_vergangen: Any
    top_jugendzentrum: Any
    beschluss: Any
    #: Nur im Profil stadtstaat (Issue #317)
    gruppe: Any = None
    sitzung_gemeinsam: Any = None


def inprozess_abruf(basis_url: str) -> Callable[[str], dict[str, Any]]:
    """
    ``fetch`` für den Bürgerportal-Spiegel: OParl-URLs im eigenen Prozess abrufen.

    Der Django-Test-Client ruft die Session-OParl-API ohne HTTP und ohne laufenden Server ab. Als
    Host geht der Host der Quell-URL (``SITE_URL``) mit – die gespiegelten Kennungen sind damit
    dieselben, die auch der Ingestor beim Abruf von außen erzeugt.
    """
    from django.test import Client

    basis = urlsplit(basis_url)
    client = Client()

    def abruf(url: str) -> dict[str, Any]:
        ziel = urlsplit(url)
        pfad = f"{ziel.path}?{ziel.query}" if ziel.query else ziel.path
        antwort = client.get(
            pfad,
            headers={"host": basis.netloc or "localhost", "accept": "application/json"},
            secure=basis.scheme == "https",
        )
        if antwort.status_code != 200:
            raise CommandError(f"Spiegel: {url} lieferte HTTP {antwort.status_code}.")
        return cast(dict[str, Any], antwort.json())

    return abruf


class Command(BaseCommand):
    help = (
        "Setzt auf der Demo-Umgebung die Präsentation „Demo-Drehbuch“ auf: eine Drucksache von der "
        "Fraktion über den Sitzungsdienst bis ins Bürgerportal und die OParl-Schnittstelle."
    )

    def add_arguments(self, parser: CommandParser) -> None:
        parser.add_argument(
            "--profil",
            choices=sorted(PROFILE),
            default="nrw",
            help="Nummernkreis und Wahlperiode: stadtstaat (Drucksache 22-0001) oder nrw (0001/2026, AN/0001/2026).",
        )
        parser.add_argument(
            "--reset",
            action="store_true",
            help="Entfernt Mandant B, Leitstelle, Drehbuch-Daten, Verbindung, Token und Spiegel; die Basisdemo bleibt.",
        )

    # ------------------------------------------------------------------
    # Einstieg
    # ------------------------------------------------------------------

    def handle(self, *args: Any, **options: Any) -> None:
        if options["reset"]:
            with transaction.atomic():
                self._reset()
            return

        profil_name = str(options["profil"])
        profil = PROFILE[profil_name]
        # Mandantengruppe mit Leitstelle und gemeinsame Sitzung zeigt das Profil stadtstaat (Issue #317)
        self.mit_gruppe = profil_name == "stadtstaat"
        self.passwoerter: dict[str, str] = {}
        self.hinweise: list[str] = []

        if session_drehbuch.demo_mandant() is None:
            self.stdout.write("Demo-Mandant fehlt – die Basisdemo wird zuerst angelegt.")
            call_command("setup_demo_environment", stdout=self.stdout, stderr=self.stderr)

        with transaction.atomic():
            welt = self._aufbauen(profil)
        # Erst nach dem Commit spiegeln: Der Spiegel liest die OParl-API wie ein externer Client
        kommune = self._spiegeln(welt.mandant_a)
        self._ausgeben(welt, kommune, profil_name)

    # ------------------------------------------------------------------
    # Aufbau
    # ------------------------------------------------------------------

    def _aufbauen(self, profil: Profil) -> Welt:
        from apps.tenants.models import Membership, Organization

        mandant_a = session_drehbuch.demo_mandant()
        fraktion = Organization.objects.filter(slug=DEMO_ORG_SLUG).first()
        vorsitz = Membership.objects.filter(
            organization__slug=DEMO_ORG_SLUG, user__email_index=User.objects.email_index(DEMO_USERS["vorsitz"]["email"])
        ).first()
        if mandant_a is None or fraktion is None or vorsitz is None:
            raise CommandError(
                "Die Basisdemo ist unvollständig – bitte zuerst `python manage.py setup_demo_environment` ausführen."
            )
        verwaltung = session_drehbuch.zugang(mandant_a, "verwaltung")

        session_drehbuch.profil_anwenden(mandant_a, profil, self.hinweise)
        # Das Bürgerportal liest die OParl-Schnittstelle: erst freischalten (Issue #319), dann veröffentlichen
        session_drehbuch.im_buergerportal_veroeffentlichen(mandant_a)

        mandant_b = session_drehbuch.mandant_b_anlegen(profil, self.hinweise)
        zugaenge = self._leitstelle([mandant_a, mandant_b])
        session_drehbuch.inhalte_b(mandant_b, zugaenge[mandant_b.pk], sitzungstermin)
        gruppe = session_drehbuch.gruppe_einrichten(
            [mandant_a, mandant_b],
            zugaenge[mandant_a.pk].user,
            zugaenge[mandant_b.pk],
            mit_gruppe=self.mit_gruppe,
            hinweise=self.hinweise,
        )
        self._verbindung(mandant_a, fraktion, vorsitz, verwaltung)
        antrag = self._antrag(fraktion, vorsitz)
        drehbuch = session_drehbuch.drehbuch_anlegen(mandant_a, termin=sitzungstermin, mit_gruppe=self.mit_gruppe)
        return Welt(
            mandant_a=mandant_a,
            mandant_b=mandant_b,
            antrag=antrag,
            sitzung_kommend=drehbuch.sitzung_kommend,
            sitzung_vergangen=drehbuch.sitzung_vergangen,
            top_jugendzentrum=drehbuch.top_jugendzentrum,
            beschluss=drehbuch.beschluss,
            gruppe=gruppe,
            sitzung_gemeinsam=drehbuch.sitzung_gemeinsam,
        )

    def _leitstelle(self, mandanten: list[Any]) -> dict[Any, Any]:
        """Leitstellen-Nutzer mit Administratorrolle in allen genannten Mandanten."""
        from apps.common.demo import demo_passwort

        nutzer, angelegt = demokonten.konto_holen_oder_anlegen(
            LEITSTELLE["email"], first_name=LEITSTELLE["first_name"], last_name=LEITSTELLE["last_name"]
        )
        # Öffentliche Demo-Instanz: festes Passwort bei jedem Lauf (Issue #99); sonst nur bei Neuanlage
        fest = demo_passwort()
        if angelegt or fest:
            passwort = fest or secrets.token_urlsafe(14)
            demokonten.passwort_setzen(nutzer, passwort)
            self.passwoerter[nutzer.email] = passwort
        self._zweiten_faktor_pruefen(nutzer)
        return session_drehbuch.leitstellen_zugaenge(nutzer, mandanten)

    def _zweiten_faktor_pruefen(self, nutzer: Any) -> None:
        from apps.accounts.two_factor_policy import two_factor_required

        if two_factor_required(nutzer):
            self.hinweise.append(
                f"{nutzer.email} muss einen zweiten Faktor einrichten: Die Domain {DEMO_EMAIL_DOMAIN} fehlt in "
                "TWO_FACTOR_EXEMPT_EMAIL_DOMAINS."
            )

    def _verbindung(self, mandant: Any, fraktion: Any, vorsitz: Any, verwaltung: Any) -> None:
        """Einreichungs-Token für Mandant A ausstellen und die Musterfraktion damit verbinden."""
        if work_drehbuch.verbindung_nutzbar(fraktion, mandant):
            return  # bestehende, nutzbare Verbindung wiederverwenden
        roh = session_drehbuch.einreichungs_token(mandant, verwaltung)
        work_drehbuch.verbinden(fraktion, roh, vorsitz)

    def _antrag(self, fraktion: Any, vorsitz: Any) -> Any:
        """Work-Antrag im Entwurf – ein erneuter Lauf nimmt eine Einreichung aus der Probe zurück."""
        vorhanden = work_drehbuch.drehbuch_antrag(fraktion)
        if vorhanden is not None:
            self._einreichung_zuruecknehmen(vorhanden)
        return work_drehbuch.drehbuch_antrag_anlegen(fraktion, vorsitz)

    @staticmethod
    def _einreichung_zuruecknehmen(antrag: Any) -> None:
        """Rückmeldungen in Work und Eingang in Session samt daraus umgewandelter Vorlage löschen (Probe zurücksetzen)."""
        work_drehbuch.verwaltungsereignisse_entfernen(antrag)
        session_drehbuch.eingang_entfernen(antrag.session_application_id)

    # ------------------------------------------------------------------
    # Spiegel ins Bürgerportal
    # ------------------------------------------------------------------

    def _spiegeln(self, mandant: Any) -> Any:
        quelle = session_drehbuch.buergerportal_quelle(mandant)
        kommune, statistik = ris_drehbuch.spiegeln(quelle, inprozess_abruf(quelle.url), mandant.slug)
        if kommune is None:
            raise CommandError(f"Spiegel: Die Quelle {quelle.url} lieferte keine Kommune.")
        zusammenfassung = ", ".join(f"{k}={v}" for k, v in statistik.items() if v)
        self.stdout.write(f"Bürgerportal-Spiegel aktualisiert: {zusammenfassung}")
        return kommune

    # ------------------------------------------------------------------
    # Aufräumen
    # ------------------------------------------------------------------

    def _reset(self) -> None:
        from apps.tenants.models import Organization

        entfernt: list[str] = []
        mandant_a = session_drehbuch.demo_mandant()
        fraktion = Organization.objects.filter(slug=DEMO_ORG_SLUG).first()

        if fraktion is not None:
            antraege = work_drehbuch.drehbuch_antraege(fraktion)
            for antrag in antraege:
                self._einreichung_zuruecknehmen(antrag)
                work_drehbuch.antrag_entfernen(antrag)
            entfernt.append(f"Work-Antrag (samt Einreichung und umgewandelter Vorlage): {len(antraege)}")
            anzahl = work_drehbuch.verbindung_entfernen(fraktion, DEMO_SESSION_SLUG)
            entfernt.append(f"Verbindung Work ↔ Session: {anzahl}")

        if mandant_a is not None:
            token, sitzungen, vorlagen = session_drehbuch.drehbuch_entfernen(mandant_a)
            entfernt.append(f"Einreichungs-Token: {token}")
            entfernt.append(f"Drehbuch-Sitzungen (+abhängige Objekte): {sitzungen}")
            entfernt.append(f"Drehbuch-Vorlagen (+Beratungsfolge): {vorlagen}")

        # Geodaten, Abos und Ratsfragen zeigen mit PROTECT auf die Kommune (Issue #524): In der Demo gehen sie mit
        abgeleitet, anzahl = ris_drehbuch.spiegel_entfernen(DEMO_SESSION_SLUG)
        entfernt.append(f"Geodaten, Abos und Ratsfragen am Bürgerportal-Spiegel: {abgeleitet}")
        entfernt.append(f"Bürgerportal-Spiegel inkl. Kommune (+abhängige Objekte): {anzahl}")
        anzahl = session_drehbuch.gruppe_entfernen()
        entfernt.append(f"Mandantengruppe mit Leitstelle (+Zuordnungen): {anzahl}")
        anzahl = session_drehbuch.mandant_b_entfernen()
        entfernt.append(f"Mandant B (+abhängige Objekte): {anzahl}")
        anzahl = demokonten.konten_loeschen([LEITSTELLE["email"]])
        entfernt.append(f"Leitstellen-Nutzer (+Zugänge): {anzahl}")

        self.stdout.write(self.style.SUCCESS("Präsentationsumgebung entfernt (die Basisdemo bleibt):"))
        for zeile in entfernt:
            self.stdout.write(f"  - {zeile}")

    # ------------------------------------------------------------------
    # Ausgabe
    # ------------------------------------------------------------------

    def _ausgeben(self, welt: Welt, kommune: Any, profil_name: str) -> None:
        basis = str(getattr(settings, "SITE_URL", "http://localhost:8000")).rstrip("/")
        a, b = welt.mandant_a, welt.mandant_b
        oparl_sitzung = ris_drehbuch.gespiegelte_sitzung(a.slug, welt.sitzung_kommend.id)
        tag = timezone.localtime(welt.sitzung_vergangen.start).date().isoformat()

        def link(name: str, **kwargs: Any) -> str:
            return f"{basis}{reverse(name, kwargs=kwargs)}"

        self.stdout.write(self.style.SUCCESS(f"\nPräsentationsumgebung „Demo-Drehbuch“ bereit (Profil {profil_name})."))

        if self.passwoerter:
            self.stdout.write(self.style.WARNING("\nNeue Zugangsdaten (werden NICHT gespeichert – jetzt notieren!):"))
            for email, passwort in self.passwoerter.items():
                self.stdout.write(f"  {email}  ->  {passwort}")
        else:
            self.stdout.write(
                f"\nLeitstelle unverändert ({LEITSTELLE['email']}). Neues Passwort bei Bedarf: "
                f"python manage.py changepassword {LEITSTELLE['email']}"
            )
        self.stdout.write(
            f"Aus der Basisdemo: {DEMO_USERS['vorsitz']['email']} (Fraktionsvorsitz), "
            f"{DEMO_USERS['verwaltung']['email']} (Verwaltung, Administrator in A)"
        )

        einstiege = [
            ("Bürgerportal-Kommune", link("insight_core:insight:set_body", body_id=kommune.id)),
            (
                "Bürgerportal-Sitzung",
                link("insight_core:insight:meeting_detail", pk=oparl_sitzung.id) if oparl_sitzung else "–",
            ),
            ("Bürgerportal-Beschluss", link("insight_core:insight:decision_detail", pk=welt.beschluss.id)),
            ("OParl-System", link("session:oparl_system", tenant_slug=a.slug)),
            ("Work-Antrag", link("work:document_editor", org_slug=DEMO_ORG_SLUG, motion_id=welt.antrag.id)),
            ("Session A", link("session:dashboard", tenant_slug=a.slug)),
            ("Session B", link("session:dashboard", tenant_slug=b.slug)),
        ]
        if welt.gruppe is not None:
            einstiege.append(("Leitstelle", link("session:leitstelle", group_slug=welt.gruppe.slug)))
        self.stdout.write("\nEinstiegspunkte:")
        for bezeichnung, adresse in einstiege:
            self.stdout.write(f"  {bezeichnung + ':':<24}{adresse}")

        nummer = "Drucksache 22-…" if profil_name == "stadtstaat" else "Vorlagen-Nr. AN/…/<Jahr>"
        sitzung = link("session:meeting_detail", tenant_slug=a.slug, meeting_id=welt.sitzung_kommend.id)
        spickzettel = [
            f"1. Work – als {DEMO_USERS['vorsitz']['email']}: Work-Antrag öffnen → Menü „Ablauf“ → „Bei der "
            "Verwaltung einreichen“ → bestätigen → „Jetzt einreichen“. Zeigt die Eingangsnummer A/<Jahr>/… im Editor.",
            f"2. Session – als {DEMO_USERS['verwaltung']['email']}: Anträge → „{ANTRAG_TITEL}“ → „In Vorlage "
            f"umwandeln“ → Gremium prüfen → „In Vorlage umwandeln“. Zeigt die Vorlage mit {nummer}.",
            f"3. Session: {sitzung} → Beratungsfolge am TOP „{TOP_JUGENDZENTRUM}“ (Bauausschuss → "
            "Hauptausschuss) → Stift → „Öffentlicher Tagesordnungspunkt“ abwählen → Speichern. Die "
            "Bürgerportal-Sitzung zeigt den TOP nach dem Neuladen nicht mehr (zweites Fenster, abgemeldet).",
            f"4. OParl: {link('session:oparl_system', tenant_slug=a.slug)} – der TOP ist dort nur noch als "
            "gelöschtes Objekt (deleted) abrufbar.",
            f"5. Beschlusskontrolle: {link('session:resolutions', tenant_slug=a.slug)}?overdue=1 – überfällige "
            "Frist mit Erinnerung, Umsetzungsstand „In Umsetzung“; Niederschrift der vergangenen Sitzung mit "
            "Ö- und NÖ-Teil.",
            "6. Bürgerportal-Beschluss (Link oben): „Was wurde aus …?“ mit öffentlicher Statusmeldung, ohne "
            "internen Vermerk.",
            f"7. Sitzungsgeld: {link('session:allowances', tenant_slug=a.slug)}?from={tag}&to={tag} → „2. "
            "Genehmigen (Vier-Augen)“ – die Verwaltung wird abgewiesen, die Leitstelle genehmigt.",
            f"8. Leitstelle – als {LEITSTELLE['email']}: Seitenleiste „Mandant wechseln“ → "
            f"„{MANDANT_B_NAME}“. Mandant B zählt seine Drucksachen selbst.",
        ]
        if welt.gruppe is not None and welt.sitzung_gemeinsam is not None:
            gemeinsam = link("session:meeting_invitation", tenant_slug=a.slug, meeting_id=welt.sitzung_gemeinsam.id)
            spickzettel += [
                f"9. Leitstellen-Übersicht – als {LEITSTELLE['email']}: "
                f"{link('session:leitstelle', group_slug=welt.gruppe.slug)} – Vorlagen in Prüfung, Fristen und "
                f"Sitzungen beider Bezirke auf einer Seite („{VORLAGE_LEITSTELLE.name}“ wartet in B), dazu die "
                "Suche über alle Bezirke. Jeder Aufruf steht im Protokoll beider Mandanten.",
                f"10. Gemeinsame Sitzung: {gemeinsam} – Haupt- und Bauausschuss tagen gemeinsam; Hakan Heller "
                "gehört beiden an und steht im Empfängerkreis nur einmal (eine Ladung, eine Stimme).",
            ]
        self.stdout.write("\nDrehbuch-Spickzettel:")
        for zeile in spickzettel:
            self.stdout.write(f"  {zeile}")

        for hinweis in self.hinweise:
            self.stdout.write(self.style.WARNING(f"\nHinweis: {hinweis}"))
        self.stdout.write(
            "\nProbe zurücksetzen: Befehl erneut ausführen. Aufräumen: python manage.py setup_demo_praesentation --reset\n"
        )
