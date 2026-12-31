# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Sitzungen als Befehle (Issue #1589, Befehlsschicht #1588): anlegen, ändern, verschieben, absagen, Jahresplanung und die
Einstellungen, von denen das Sitzungsformat abhängt.

- **Sitzungen:** ``session.meeting.create`` (Recht „Sitzungen anlegen“) und ``session.meeting.update`` (Recht
  „Sitzungen bearbeiten“; ein neuer Beginn verschiebt die Sitzung, Status oder Häkchen sagen sie ab). Geprüft wird
  hier, nicht im Formular: gemeinsame Sitzung nur mit Gremien derselben Körperschaft, Öffentlichkeit nach Landesrecht
  (stets nichtöffentliche Gremien), Sitzungsformat gegen das Landesprofil (``meeting_format_service.check``) und die
  Felder samt „Ende nach Beginn“ wie im Modell. Verstöße kommen als 422 ``unzulaessig`` mit dem Satz am Feld.
- **Jahresplanung:** ``session.meeting.create_series`` legt die Termine einer Serie als Entwürfe an, je Termin mit den
  Standard-Tagesordnungspunkten des Gremiums (Recht „Sitzungen bearbeiten“, wie die Seite).
- **Einstellungen** (Recht „Einstellungen verwalten“): ``session.tenant.save_meeting_formats`` (Landesprofil und
  Nachweis der örtlichen Rechtsgrundlage) und ``session.body.save_local_rules`` (Ortsrecht einer Körperschaft).

Ereignisse für die Drehscheibe entstehen wie bisher über ``hub_events.track`` in der Transaktion des Befehls; das
Prüfprotokoll der Sitzung schreiben die Signale des Modells, ``@befehl`` nennt darin die Person. Hinweise der
Formatprüfung, die das Speichern nicht verhindern, nennt die Quittung (``hinweise``).
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from datetime import date, datetime, time
from typing import Any, Final

from django.core.exceptions import ValidationError
from django.utils import timezone

from apps.common import local_time
from apps.common.feldverschluesselung import fuer_update
from hub.commands import CommandError, HandlerResult

from .. import hub_events
from ..models import SessionBody, SessionMeeting, SessionOrganization, SessionStateProfile, SessionTenant
from ..rechte.bereiche import GREMIUM
from ..services import body_service, calendar_service, joint_meeting_service, meeting_format_service, state_law_service
from ..services.state_law_service import LocalRules
from . import Kontext, befehl

ANLEGEN: Final = "session.meeting.create"
AENDERN: Final = "session.meeting.update"
SERIE: Final = "session.meeting.create_series"
SITZUNGSFORMATE: Final = "session.tenant.save_meeting_formats"
ORTSRECHT: Final = "session.body.save_local_rules"
EINSTELLUNGEN: Final = "manage_settings"

SITZUNG_UNBEKANNT: Final = "Die Sitzung ist nicht bekannt."
ABSAGE_OHNE_RECHT: Final = "Eine Sitzung absagen oder die Absage zurücknehmen darf nur, wer das Recht dazu hat."
GREMIUM_UNBEKANNT: Final = "Das Gremium ist nicht bekannt oder nicht aktiv."
WEITERES_UNBEKANNT: Final = "Ein weiteres Gremium ist nicht bekannt oder nicht aktiv."
GREMIUM_AUSSERHALB: Final = "Sitzungen planen Sie nur für Gremien in Ihrem Geltungsbereich."
FEDERFUEHREND_DOPPELT: Final = "Das federführende Gremium ist bereits beteiligt – bitte abwählen."
ANDERE_KOERPERSCHAFT: Final = "Gemeinsame Sitzungen sind nur mit Gremien derselben Körperschaft möglich."
KOERPERSCHAFT_UNBEKANNT: Final = "Die Körperschaft ist nicht bekannt."
LANDESPROFIL_UNBEKANNT: Final = "Das Landesprofil ist nicht bekannt."
NACHWEIS_UNVOLLSTAENDIG: Final = "Für den Nachweis bitte Art, Datum und Fundstelle angeben."
ENDE_VOR_BEGINN: Final = "Das Enddatum liegt vor dem Startdatum."
ZU_LANG: Final = "Der Planungszeitraum darf höchstens ein Jahr umfassen."
KEINE_TERMINE: Final = "Im gewählten Zeitraum ergibt die Serie keine Termine."

#: Felder des Vertrags, die eine Sitzung unmittelbar speichert (Texte ohne Leerraum am Rand)
TEXTE: Final = (
    "name",
    "location",
    "room",
    "format_reason",
    "public_access_url",
    "public_access_note",
    "invitation_text",
    "cancellation_reason",
)
WERTE: Final = ("is_public", "date_public", "format", "meeting_state", "cancelled")
#: Felder des Modells, die die Prüfung wie im Sitzungsformular umfasst (Länge, Auswahl, Adresse, Ende nach Beginn)
GEPRUEFT: Final = frozenset({*TEXTE, *WERTE, "start", "end"})
#: Felder, von denen die Zulässigkeit des Sitzungsformats abhängt (Öffentlichkeit seit Issue #757)
FORMAT_FELDER: Final = frozenset({"format", "format_reason", "organization", "joint_organizations", "is_public"})
#: Nachweis der örtlichen Rechtsgrundlage: nur vollständig
NACHWEIS: Final = ("hybrid_basis_kind", "hybrid_basis_date", "hybrid_basis_reference")
SITZUNGSFORMAT_FELDER: Final = ("state_profile", *NACHWEIS, "digital_public_registration_days")


# =============================================================================
# Sitzungen
# =============================================================================


@befehl(ANLEGEN, recht="create_meetings", im_bereich=True)
def anlegen(kontext: Kontext) -> HandlerResult:
    """Sitzung anlegen, auf Wunsch als gemeinsame Sitzung; die Standard-TOPs des Gremiums kommen dazu."""
    inhalt = kontext.inhalt
    sitzung = SessionMeeting(tenant=kontext.tenant, created_by=kontext.session_user, meeting_state="draft")
    sitzung.organization = _gremium(kontext, inhalt["organization"])
    weitere = _weitere(kontext, inhalt.get("joint_organizations") or ())
    # Gemeinsame Sitzung (Issue #773): Ein eigenes Gremium öffnet nicht den Weg in fremde
    kontext.nur_eigene("sitzung.anlegen", GREMIUM, [g.pk for g in (sitzung.organization, *weitere)], GREMIUM_AUSSERHALB)
    _uebernehmen(sitzung, inhalt)
    # Termin veröffentlichen: genannt gilt die Angabe, sonst die Vorgabe des Gremiums (SessionMeeting.save)
    sitzung._publicity_from_form = "date_public" in inhalt  # type: ignore[attr-defined]
    hinweise = _pruefen(sitzung, weitere, format_pruefen=True)
    _zugangsweg(sitzung, inhalt, neu=True)
    from ..services import textblock_service

    # Drehscheibe (Issue #533): erst die Sitzung, dann ihre Standard-TOPs
    with hub_events.track(kontext.tenant) as tracked:
        tracked.meeting(sitzung, created=True)
        tracked.agenda(sitzung)
        sitzung.save()
        sitzung.joint_organizations.set(weitere)
        # Standard-TOPs des Gremiums automatisch übernehmen (Issue #85)
        uebernommen = textblock_service.apply_standard_items(sitzung)
    return kontext.quittung(sitzung, standard_tops=uebernommen, hinweise=hinweise)


@befehl(AENDERN, recht="edit_meetings", im_bereich=True)
def aendern(kontext: Kontext) -> HandlerResult:
    """Sitzung ändern, verschieben oder absagen; nur die genannten Felder ändern sich."""
    inhalt = kontext.inhalt
    sitzung = kontext.hole(_sichtbar(kontext), inhalt["meeting"], meldung=SITZUNG_UNBEKANNT, sperren=True)
    vorher = {name: getattr(sitzung, name) for name in GEPRUEFT}
    vorher_gremien = {org.pk for org in sitzung.joint_organizations.all()}
    vorher_gremium, vorher_tag = sitzung.organization_id, state_law_service.local_day(sitzung.start)
    if "organization" in inhalt:
        sitzung.organization = _gremium(kontext, inhalt["organization"])
    weitere = (
        _weitere(kontext, inhalt["joint_organizations"])
        if "joint_organizations" in inhalt
        else list(sitzung.joint_organizations.all())
    )
    dazu = {org.pk for org in (sitzung.organization, *weitere)} - vorher_gremien - {vorher_gremium}
    kontext.nur_eigene("sitzung.bearbeiten", GREMIUM, dazu, GREMIUM_AUSSERHALB)
    _uebernehmen(sitzung, inhalt)
    geaendert = {name for name in GEPRUEFT if getattr(sitzung, name) != vorher[name]}
    if sitzung.organization_id != vorher_gremium:
        geaendert.add("organization")
    if {org.pk for org in weitere} != vorher_gremien:
        geaendert.add("joint_organizations")
    _absage_angleichen(sitzung, vorher, geaendert)
    if sitzung.is_cancelled != (bool(vorher["cancelled"]) or vorher["meeting_state"] == "cancelled"):
        kontext.verlange("sitzung.absagen", ABSAGE_OHNE_RECHT)
    # Format nur prüfen, wenn sich davon Abhängiges ändert: Eine gespeicherte Sitzung bleibt so absag- und
    # bearbeitbar, auch wenn sich das Landesprofil inzwischen geändert hat. Ein anderer Sitzungstag wählt eine
    # andere Fassung des Landesprofils (und prüft einen Notlagenbeschluss neu).
    relevant = bool(FORMAT_FELDER & geaendert) or state_law_service.local_day(sitzung.start) != vorher_tag
    hinweise = _pruefen(sitzung, weitere, format_pruefen=relevant)
    _zugangsweg(sitzung, inhalt, neu=False)
    # Öffentlichkeit und Termin stehen im Inhalt – die Vorgabe des Gremiums gilt hier nicht erneut (Issue #757)
    sitzung._publicity_from_form = True
    if "start" in geaendert:
        # Verschoben: Wahlperiode nachführen, wenn das neue Datum außerhalb der bisherigen liegt (Issue #39)
        sitzung.assign_legislative_term()
    # Drehscheibe (Issue #533): Änderung, Absage, Öffentlichkeit – mit der Folge für die Tagesordnung
    with hub_events.track(kontext.tenant) as tracked:
        tracked.meeting(sitzung)
        tracked.agenda(sitzung)
        sitzung.save()
        if "joint_organizations" in geaendert:
            sitzung.joint_organizations.set(weitere)
    return kontext.quittung(sitzung, status=sitzung.meeting_state, hinweise=hinweise)


def _sichtbar(kontext: Kontext) -> Any:
    """Sitzungen des Mandanten, nichtöffentliche nur mit dem NÖ-Recht (wie die Sitzungsseite)."""
    return SessionMeeting.objects.filter(tenant=kontext.tenant).visible_to(kontext.rechte).select_related("tenant")


def _gremium(kontext: Kontext, kennung: Any) -> SessionOrganization:
    """Federführendes Gremium: aktiv, des Mandanten, kein Amt (wie die Auswahl im Formular)."""
    gremium = joint_meeting_service.selectable_organizations(kontext.tenant).filter(pk=kennung).first()
    if gremium is None:
        raise CommandError.rule(GREMIUM_UNBEKANNT, "organization")
    return gremium


def _weitere(kontext: Kontext, kennungen: Iterable[Any]) -> list[SessionOrganization]:
    kennungen = list(dict.fromkeys(str(kennung) for kennung in kennungen))
    gremien = list(joint_meeting_service.selectable_organizations(kontext.tenant).filter(pk__in=kennungen))
    if len(gremien) != len(kennungen):
        raise CommandError.rule(WEITERES_UNBEKANNT, "joint_organizations")
    return gremien


def _uebernehmen(sitzung: SessionMeeting, inhalt: Mapping[str, Any]) -> None:
    """Genannte Felder des Inhalts an die Sitzung; Texte ohne Leerraum am Rand."""
    for name in TEXTE:
        if name in inhalt:
            setattr(sitzung, name, str(inhalt[name] or "").strip())
    for name in WERTE:
        if name in inhalt:
            setattr(sitzung, name, inhalt[name])
    if "format" in inhalt:
        sitzung.format = inhalt["format"] or SessionMeeting.FORMAT_PRESENCE
    for name in ("start", "end"):
        if name in inhalt:
            setattr(sitzung, name, _zeitpunkt(inhalt[name]))


def _zeitpunkt(wert: Any) -> datetime | None:
    if not wert:
        return None
    moment = datetime.fromisoformat(str(wert))
    return moment if timezone.is_aware(moment) else timezone.make_aware(moment)


def _absage_angleichen(sitzung: SessionMeeting, vorher: Mapping[str, Any], geaendert: set[str]) -> None:
    """Status „Abgesagt“ und das Häkchen beschreiben dasselbe: Wer nur eines ändert, ändert das andere mit."""
    werte: dict[str, Any] = {"meeting_state": sitzung.meeting_state, "cancelled": sitzung.cancelled}
    bisher = SessionMeeting(
        meeting_state=vorher["meeting_state"],
        cancelled=vorher["cancelled"],
        invitation_sent_at=sitzung.invitation_sent_at,
    )
    bisher.align_cancellation_input(werte, geaendert)
    sitzung.meeting_state, sitzung.cancelled = werte["meeting_state"], bool(werte["cancelled"])


def _pruefen(sitzung: SessionMeeting, weitere: list[SessionOrganization], *, format_pruefen: bool) -> list[str]:
    """Regeln der Sitzung; Verstöße als 422 am Feld, sonst die Hinweise der Formatprüfung."""
    fehler: list[tuple[str, str]] = []
    fehler += _modell_fehler(sitzung)
    leitung = sitzung.organization
    if leitung in weitere:
        fehler.append(("joint_organizations", FEDERFUEHREND_DOPPELT))
    elif weitere and not body_service.same_body(
        leitung, SessionOrganization.objects.filter(pk__in=[org.pk for org in weitere])
    ):
        fehler.append(("joint_organizations", ANDERE_KOERPERSCHAFT))
    tag = state_law_service.local_day(sitzung.start)
    if sitzung.is_public:
        # Stets nichtöffentliche Gremien (Issue #757, z. B. Hauptausschuss nach § 78 Abs. 2 NKomVG)
        for gremium in [leitung, *weitere]:
            oeffentlichkeit = state_law_service.publicity(gremium, tag)
            if oeffentlichkeit.locked:
                fehler.append(("is_public", oeffentlichkeit.reason))
                break
        sitzung.date_public = False
    hinweise: list[str] = []
    if format_pruefen:
        gremien = [leitung, *(org for org in weitere if org != leitung)]
        pruefung = meeting_format_service.check(
            sitzung.tenant,
            gremien,
            sitzung.format or SessionMeeting.FORMAT_PRESENCE,
            sitzung.format_reason or "",
            day=tag,
            is_public=bool(sitzung.is_public),
        )
        fehler += [("format", meldung) for meldung in pruefung.errors]
        hinweise = list(pruefung.warnings)
    if fehler:
        raise CommandError.rules(fehler)
    return hinweise


def _modell_fehler(sitzung: SessionMeeting) -> list[tuple[str, str]]:
    """Prüfung der Felder wie im Sitzungsformular (Länge, Auswahl, Adresse) und „Ende nach Beginn“ des Modells."""
    ausser = [feld.name for feld in SessionMeeting._meta.fields if feld.name not in GEPRUEFT]
    try:
        sitzung.clean_fields(exclude=ausser)
        sitzung.clean()
    except ValidationError as exc:
        return [(feld, str(meldung)) for feld, meldungen in exc.message_dict.items() for meldung in meldungen]
    return []


def _zugangsweg(sitzung: SessionMeeting, inhalt: Mapping[str, Any], *, neu: bool) -> None:
    """Zugangsweg für Zugeschaltete nur verschlüsselt; bei Präsenzsitzungen verworfen."""
    praesenz = sitzung.format == SessionMeeting.FORMAT_PRESENCE
    if "remote_access" in inhalt or neu or praesenz:
        zugang = "" if praesenz else str(inhalt.get("remote_access") or "").strip()
        sitzung.set_remote_access_encrypted(zugang)  # type: ignore[attr-defined]


# =============================================================================
# Jahresplanung
# =============================================================================


@befehl(SERIE, recht="sitzung.planen", im_bereich=True)
def serie_anlegen(kontext: Kontext) -> HandlerResult:
    """Termine einer Serie als Sitzungs-Entwürfe anlegen, je Termin mit den Standard-TOPs des Gremiums."""
    inhalt = kontext.inhalt
    gremium = SessionOrganization.objects.filter(
        tenant=kontext.tenant, is_active=True, pk=inhalt["organization"]
    ).first()
    if gremium is None:
        raise CommandError.rule("Bitte ein Gremium auswählen.", "organization")
    von, bis = date.fromisoformat(inhalt["date_from"]), date.fromisoformat(inhalt["date_to"])
    if bis < von:
        raise CommandError.rule(ENDE_VOR_BEGINN, "date_to")
    if (bis - von).days > 400:
        raise CommandError.rule(ZU_LANG, "date_to")
    try:
        termine = calendar_service.generate_series(
            rhythm=inhalt["rhythm"],
            weekday=int(inhalt["weekday"]),
            start_time=time.fromisoformat(inhalt["time"]),
            date_from=von,
            date_to=bis,
        )
    except ValueError as exc:
        # Ein Termin fiele in die fehlende Stunde der Zeitumstellung (Issue #974), oder die Uhrzeit ist keine
        gueltig = isinstance(exc, local_time.NonexistentLocalTimeError)
        raise CommandError.rule(str(exc) if gueltig else "Bitte eine gültige Uhrzeit angeben.", "time") from None
    if not termine:
        raise CommandError.rule(KEINE_TERMINE)
    name = str(inhalt.get("name") or "").strip()[:500] or f"Sitzung: {gremium.name}"
    ort = str(inhalt.get("location") or "").strip()[:500] or gremium.default_meeting_location
    raum = str(inhalt.get("room") or "").strip()[:100]
    from ..services import textblock_service

    for nummer, beginn in enumerate(termine):
        # Drehscheibe (Issue #533): je Termin die Sitzung, dann ihre Standard-TOPs
        with hub_events.track(kontext.tenant) as tracked:
            # Wahlperiode wie bei der Einzelanlage aus dem Sitzungsdatum (SessionMeeting.save, Issue #39)
            sitzung = SessionMeeting.objects.create(
                tenant=kontext.tenant,
                name=name,
                organization=gremium,
                start=beginn,
                location=ort,
                room=raum,
                # Ein nicht genanntes Häkchen: nichtöffentlich, wie ein nicht angehaktes Feld im Formular
                is_public=bool(inhalt.get("is_public", False)),
                meeting_state="draft",
                created_by=kontext.session_user,
            )
            tracked.meeting(sitzung, created=True)
            tracked.agenda(sitzung)
            if nummer == 0:
                # Alle Termine gehören demselben Gremium: Das Recht mit Geltungsbereich gilt für alle oder keinen
                kontext.bezug(sitzung)
            # Standard-TOPs des Gremiums automatisch übernehmen (Issue #85)
            textblock_service.apply_standard_items(sitzung)
    kontext.protokoll(
        "create",
        gremium,
        sitzungsserie=name,
        gremium=gremium.name,
        anzahl=len(termine),
        zeitraum=f"{von.isoformat()} – {bis.isoformat()}",
    )
    return kontext.quittung(gremium, angelegt=len(termine))


# =============================================================================
# Einstellungen: Sitzungsformate und Ortsrecht
# =============================================================================


@befehl(SITZUNGSFORMATE, recht=EINSTELLUNGEN)
def sitzungsformate_speichern(kontext: Kontext) -> HandlerResult:
    """Landesprofil und Nachweis der örtlichen Rechtsgrundlage; Art, Datum und Fundstelle nur gemeinsam."""
    inhalt = kontext.inhalt
    mandant = SessionTenant.objects.select_for_update(of=("self",)).get(pk=kontext.tenant.pk)
    vorher = _stand(mandant)
    if "state_profile" in inhalt:
        code = inhalt["state_profile"]
        profil = SessionStateProfile.objects.filter(pk=code).first() if code else None
        if code and profil is None:
            raise CommandError.rule(LANDESPROFIL_UNBEKANNT, "state_profile")
        mandant.state_profile = profil
    if "hybrid_basis_kind" in inhalt:
        mandant.hybrid_basis_kind = inhalt["hybrid_basis_kind"] or ""
    if "hybrid_basis_date" in inhalt:
        mandant.hybrid_basis_date = (
            date.fromisoformat(inhalt["hybrid_basis_date"]) if inhalt["hybrid_basis_date"] else None
        )
    if "hybrid_basis_reference" in inhalt:
        mandant.hybrid_basis_reference = str(inhalt["hybrid_basis_reference"] or "").strip()
    if "digital_public_registration_days" in inhalt:
        mandant.digital_public_registration_days = inhalt["digital_public_registration_days"]
    if any(getattr(mandant, name) for name in NACHWEIS):
        fehlend = [name for name in NACHWEIS if not getattr(mandant, name)]
        if fehlend:
            raise CommandError.rules([(name, NACHWEIS_UNVOLLSTAENDIG) for name in fehlend])
    # Angaben der Körperschaft für die Schnittstelle melden ihre Änderung (Änderungsfeed, Issue #1229)
    with hub_events.track(mandant) as tracked:
        tracked.body()
        mandant.save()
    nachher = _stand(mandant)
    aenderungen = {
        name: {"alt": vorher[name], "neu": nachher[name]}
        for name in SITZUNGSFORMAT_FELDER
        if vorher[name] != nachher[name]
    }
    if aenderungen:
        kontext.protokoll("update", mandant, sitzungsformate=aenderungen)
    return kontext.quittung(mandant, geaendert=sorted(aenderungen))


def _stand(mandant: SessionTenant) -> dict[str, str]:
    return {
        name: "" if getattr(mandant, name) is None else str(getattr(mandant, name)) for name in SITZUNGSFORMAT_FELDER
    }


@befehl(ORTSRECHT, recht="koerperschaft.verwalten")
def ortsrecht_speichern(kontext: Kontext) -> HandlerResult:
    """Ortsrecht einer Körperschaft ersetzen; Änderungen einzeln im Prüfprotokoll."""
    inhalt = kontext.inhalt
    koerperschaft = kontext.hole(SessionBody, inhalt["body"], meldung=KOERPERSCHAFT_UNBEKANNT, sperren=True)
    werte = ortsrecht_werte(inhalt)
    profil = kontext.tenant.state_profile
    fehler = ortsrecht_fehler(werte, state_law_service.effective(profil) if profil is not None else None)
    if fehler:
        raise CommandError.rules(fehler)
    vorher = LocalRules.of(koerperschaft).to_json()
    nachher = LocalRules.from_json({name: wert for name, wert in werte.items() if wert not in (None, "")}).to_json()
    if vorher != nachher:
        # Ohne Speichersignal: Der Eintrag unten nennt die geänderten Regeln einzeln; das Signal des Prüfprotokolls
        # schriebe sonst einen zweiten Eintrag für dieselbe Änderung
        jetzt = timezone.now()
        # Ortsrecht verschlüsselt (#1695): ``fuer_update`` schreibt den Geheimtext und setzt das Ortsrecht an der
        # Instanz, den Änderungszeitpunkt setzen wir selbst
        SessionBody.objects.filter(pk=koerperschaft.pk).update(
            **fuer_update(koerperschaft, {"local_rules": nachher, "updated_at": jetzt})
        )
        koerperschaft.updated_at = jetzt
        aenderungen = {
            name: {"alt": vorher.get(name, ""), "neu": nachher.get(name, "")}
            for name in sorted(set(vorher) | set(nachher))
            if vorher.get(name) != nachher.get(name)
        }
        kontext.protokoll("update", koerperschaft, ortsrecht=aenderungen)
    return kontext.quittung(koerperschaft, geaendert=vorher != nachher)


def ortsrecht_werte(inhalt: Mapping[str, Any]) -> dict[str, Any]:
    """Regeln des Inhalts in der Form von ``LocalRules``: Datumsangaben als Datum, Texte ohne Leerraum am Rand."""
    werte: dict[str, Any] = {}
    for name in LocalRules.BOOL_FIELDS:
        werte[name] = bool(inhalt.get(name, False))
    for name in LocalRules.DATE_FIELDS:
        werte[name] = date.fromisoformat(inhalt[name]) if inhalt.get(name) else None
    for name in LocalRules.INT_FIELDS:
        werte[name] = inhalt.get(name)
    for name in (*LocalRules.TEXT_FIELDS, "invitation_day_kind", "deadline_start", "committees_public"):
        werte[name] = str(inhalt.get(name) or "").strip()
    return werte


def ortsrecht_fehler(werte: Mapping[str, Any], law: Any) -> list[tuple[str, str]]:
    """
    Regeln des Ortsrechts: Nachweise der Hauptsatzung nur mit Datum und Fundstelle, die Geschäftsordnung mit Datum,
    der Notlagenbeschluss mit Datum und Ablauf, höchstens so lange, wie das Landesrecht erlaubt.
    """
    fehler: list[tuple[str, str]] = []
    for tag, fundstelle in (("recording_date", "recording_reference"), ("video_public_date", "video_public_reference")):
        if bool(werte.get(tag)) != bool(werte.get(fundstelle)):
            fehler.append((tag, "Für den Nachweis bitte Datum und Fundstelle angeben."))
    if werte.get("rules_reference") and not werte.get("rules_date"):
        fehler.append(("rules_date", "Bitte das Datum der Geschäftsordnung angeben."))
    beginn, ablauf = werte.get("emergency_date"), werte.get("emergency_until")
    if (beginn or ablauf or werte.get("emergency_reference")) and not (beginn and ablauf):
        fehler.append(("emergency_until", "Für den Notlagenbeschluss bitte Datum und Ablauf angeben."))
    elif beginn and ablauf:
        if ablauf < beginn:
            fehler.append(("emergency_until", "Der Ablauf liegt vor dem Beschluss."))
        elif law is not None:
            monate = law.value("emergency_max_months")
            if monate and ablauf > state_law_service.add_months(beginn, int(monate)):
                norm = law.norm("emergency_resolution")
                fehler.append(
                    (
                        "emergency_until",
                        f"Ein Notlagenbeschluss gilt höchstens {monate} Monate{f' ({norm})' if norm else ''}.",
                    )
                )
    return fehler
