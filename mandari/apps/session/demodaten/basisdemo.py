# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Mandant „Stadtverwaltung Musterstadt (Demo)“ der Basisdemo (``setup_demo_environment``, Issue #1588).

Gremien, Personen (verschlüsselte Kontaktdaten), Sitzungen, Vorlagen, Anträge der Musterfraktion und ein
Verwaltungsnutzer je Rolle. Alle Objekte entstehen über natürliche Schlüssel (Slug, Namen im Mandanten, Aktenzeichen)
per ``update_or_create``; ein wiederholter Lauf aktualisiert statt zu duplizieren. Termine liegen relativ zum
Aufbautag, immer an einem Werktag um 17 Uhr Ortszeit.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from datetime import date, datetime, timedelta
from datetime import time as dt_time
from typing import Any, cast

from django.utils import timezone

from apps.common.demo_daten import (
    DEMO_ANTRAG_TRINKBRUNNEN,
    DEMO_EMAIL_DOMAIN,
    DEMO_SESSION_SLUG,
    DEMO_START_DATE,
    DEMO_USERS,
    termin_am_sitzungstag,
)
from apps.common.feldverschluesselung import aktualisieren_oder_anlegen, erster_mit
from apps.session.models import (
    SessionAgendaItem,
    SessionApplication,
    SessionApplicationProgress,
    SessionApplicationStation,
    SessionAttendance,
    SessionConsultation,
    SessionCosignatureRule,
    SessionMeeting,
    SessionOrganization,
    SessionOrganizationMembership,
    SessionPaper,
    SessionPerson,
    SessionProtocol,
    SessionResponsePeriod,
    SessionRole,
    SessionTenant,
    SessionUser,
)

#: Kommende Ratssitzung des Demo-Mandanten; der Antrag der Musterfraktion steht als TOP 4 darauf
DEMO_RATSSITZUNG = "Ratssitzung (Demo, kommend)"

#: Zuordnung Demo-Nutzer -> Name der Session-Standardrolle (create_default_roles).
DEMO_SESSION_ROLE_BY_USER = {
    "verwaltung": "Administrator",
    "sachbearbeitung": "Sachbearbeiter",
    "protokoll": "Protokollant",
    "lesezugriff": "Lesezugriff",
}

#: Zähler der Ausgabe: Bezeichnung und Anzahl (``Command._count`` des Befehls)
Zaehlen = Callable[[str, int], None]


def musterstadt_anlegen(
    *,
    body: Any,
    work_org: Any,
    gremien: Mapping[str, Any],
    personen: Mapping[str, Any],
    konten: Mapping[str, Any],
    aufbautag: date,
    zaehlen: Zaehlen,
) -> SessionTenant:
    """
    Mandanten der Basisdemo anlegen bzw. aktualisieren.

    ``body``, ``gremien`` und ``personen`` sind Kommune, Gremien und Personen der Musterstadt im RIS (je Demo-Schlüssel),
    ``work_org`` die Musterfraktion, ``konten`` die Demo-Konten je Schlüssel aus ``DEMO_SESSION_ROLE_BY_USER``.
    """
    now = timezone.now()
    today = timezone.localdate(now)

    tenant, _ = SessionTenant.objects.update_or_create(
        slug=DEMO_SESSION_SLUG,
        defaults={
            "name": "Stadtverwaltung Musterstadt (Demo)",
            "short_name": "Musterstadt (Demo)",
            "description": "Demo-Mandant des Verwaltungs-RIS. Alle Daten sind synthetisch.",
            "oparl_body": body,
            "is_active": True,
        },
    )
    # Die Demo zeigt offene Daten: OParl-Schnittstelle freigeschaltet (Issue #319), Datum bleibt beim Neuaufbau
    if tenant.oparl_public_since is None:
        tenant.oparl_public_since = now
        tenant.save(update_fields=["oparl_public_since", "updated_at"])
    zaehlen("Session: Mandant", 1)

    # Wie beim Anlegen eines Mandanten (Issue #317): fehlende Standardrollen ergänzen, auch Revision/Datenschutz
    SessionRole.ensure_default_roles(tenant)
    zaehlen("Session: Rollen", tenant.roles.count())

    # --- Demo-Verwaltungsnutzer (ein Login je Rolle) --------------
    roles_by_name = {r.name: r for r in tenant.roles.all()}
    session_users: dict[str, SessionUser] = {}
    for user_key, role_name in DEMO_SESSION_ROLE_BY_USER.items():
        s_user, _ = SessionUser.objects.update_or_create(
            user=konten[user_key],
            tenant=tenant,
            defaults={"is_active": True},
        )
        role = roles_by_name.get(role_name)
        if role:
            s_user.roles.set([role])
        session_users[user_key] = s_user
    session_user = session_users["verwaltung"]
    # Protokoll einsehen und exportieren gehört nicht zur Administrator-Vollmacht (Issue #221);
    # in der Demo bekommt die Verwaltung zusätzlich die Rolle „Revision“, damit es vorführbar ist
    if revision_role := roles_by_name.get("Revision"):
        session_user.roles.add(revision_role)
    zaehlen("Session: Verwaltungsnutzer", len(session_users))

    # --- Gremien --------------------------------------------------
    s_orgs: dict[str, SessionOrganization] = {}
    session_org_def = [
        ("rat", "Rat der Stadt Musterstadt", "council"),
        ("hauptausschuss", "Hauptausschuss", "committee"),
        ("bauausschuss", "Ausschuss für Bauen und Verkehr", "committee"),
    ]
    for key, name, org_type in session_org_def:
        s_orgs[key], _ = aktualisieren_oder_anlegen(
            SessionOrganization.objects,
            "name",
            name,
            tenant=tenant,
            defaults={
                "organization_type": org_type,
                "oparl_organization": gremien[key],
                "default_meeting_location": "Rathaus Musterstadt",
                "default_meeting_start_time": dt_time(17, 0),
                "is_active": True,
            },
        )
    zaehlen("Session: Gremien", len(session_org_def))

    # --- Personen (verschlüsselte Kontaktdaten über Accessoren) ---
    s_persons: dict[str, SessionPerson] = {}
    person_keys = list(personen.keys())
    for idx, key in enumerate(person_keys):
        oparl_person = personen[key]
        # Namen verschlüsselt (#1696): gefunden wird über die OParl-Person
        person, _ = SessionPerson.objects.update_or_create(
            tenant=tenant,
            oparl_person=oparl_person,
            defaults={
                "given_name": oparl_person.given_name,
                "family_name": oparl_person.family_name,
                "email": f"{key}@{DEMO_EMAIL_DOMAIN}",
                "is_active": True,
                "start_date": DEMO_START_DATE,
            },
        )
        # Verschlüsselte Felder ausschließlich über die Accessoren setzen
        cast(Any, person).set_phone_encrypted(f"+49 1234 5678-{idx + 10:02d}")
        cast(Any, person).set_address_encrypted(f"Musterweg {idx + 1}, 12345 Musterstadt")
        person.save()
        s_persons[key] = person
    zaehlen("Session: Personen", len(person_keys))

    # --- Besetzung passend zur Kommune ----------------------------
    membership_count = 0
    for key in person_keys:
        SessionOrganizationMembership.objects.update_or_create(
            organization=s_orgs["rat"],
            person=s_persons[key],
            start_date=DEMO_START_DATE,
            defaults={"role": "member", "has_voting_rights": True},
        )
        membership_count += 1
    for person_key, org_key, role_key in [
        ("anna-amberg", "hauptausschuss", "chair"),
        ("elif-erden", "hauptausschuss", "deputy_chair"),
        ("bernd-birkholz", "hauptausschuss", "member"),
        ("frank-feldmann", "bauausschuss", "chair"),
        ("clara-cornelsen", "bauausschuss", "deputy_chair"),
        ("hakan-heller", "bauausschuss", "member"),
    ]:
        SessionOrganizationMembership.objects.update_or_create(
            organization=s_orgs[org_key],
            person=s_persons[person_key],
            start_date=DEMO_START_DATE,
            defaults={"role": role_key, "has_voting_rights": True},
        )
        membership_count += 1
    zaehlen("Session: Gremienbesetzungen", membership_count)

    # --- Vorlagen -------------------------------------------------
    s_papers: dict[str, SessionPaper] = {}
    session_papers_def = [
        (
            "SV/2026/D-001",
            "Sanierung des Spielplatzes am Stadtpark",
            "proposal",
            "approved",
            "rat",
            "Der Spielplatz am Stadtpark wird vollständig saniert (Kosten: 180.000 Euro brutto).",
            "Der Rat beauftragt die Verwaltung mit der Sanierung im Haushaltsjahr 2026.",
        ),
        (
            "SV/2026/D-002",
            "Feuerwehrbedarfsplan 2026-2031",
            "proposal",
            "review",
            "hauptausschuss",
            "Fortschreibung des Feuerwehrbedarfsplans für die Jahre 2026 bis 2031.",
            "Der Rat beschließt den Feuerwehrbedarfsplan 2026-2031.",
        ),
        (
            "SV/2026/D-003",
            "Mitteilung: Fortschreibung des Lärmaktionsplans",
            "report",
            "completed",
            "hauptausschuss",
            "Die Verwaltung informiert über den Stand der Fortschreibung des Lärmaktionsplans.",
            "Die Mitteilung wird zur Kenntnis genommen.",
        ),
        (
            "SV/2026/D-004",
            "Neufassung der Straßenreinigungssatzung",
            "bylaw",
            "draft",
            "rat",
            "Die Straßenreinigungssatzung wird redaktionell und gebührenseitig angepasst.",
            "Der Rat beschließt die Neufassung der Straßenreinigungssatzung.",
        ),
    ]
    # Finanzielle Auswirkungen (Issue #81): Pflichtangabe je Vorlage
    financial_by_reference = {
        "SV/2026/D-001": (True, "180.000 € brutto, Haushaltsstelle 5410.9500"),
        "SV/2026/D-002": (True, "Investitionen gemäß Bedarfsplan, ca. 420.000 € über 5 Jahre"),
        "SV/2026/D-003": (False, ""),
        "SV/2026/D-004": (False, ""),
    }
    for reference, name, ptype, status, org_key, main_text, resolution in session_papers_def:
        has_impact, impact_note = financial_by_reference.get(reference, (False, ""))
        paper, _ = SessionPaper.objects.update_or_create(
            tenant=tenant,
            reference=reference,
            defaults={
                "name": name,
                "paper_type": ptype,
                "status": status,
                "main_text": main_text,
                "resolution_text": resolution,
                "is_public": True,
                "date": today - timedelta(days=20),
                "main_organization": s_orgs[org_key],
                "created_by": session_user,
                "has_financial_impact": has_impact,
                "financial_impact_note": impact_note,
            },
        )
        s_papers[reference] = paper

    # Ämterstruktur + Mitzeichnung (Issue #81): Kämmerei als Amt,
    # Mitzeichnungsregel „nur bei finanziellen Auswirkungen"
    kaemmerei, _ = aktualisieren_oder_anlegen(
        SessionOrganization.objects,
        "name",
        "Kämmerei (Demo)",
        tenant=tenant,
        defaults={"organization_type": "department", "is_active": True},
    )
    SessionCosignatureRule.objects.update_or_create(
        tenant=tenant,
        department=kaemmerei,
        paper_type="",
        defaults={"order": 1, "only_financial": True},
    )
    session_user.departments.add(kaemmerei)
    # Ein Beispiel für vertraulichen (verschlüsselten) Inhalt
    vertraulich = s_papers["SV/2026/D-004"]
    cast(Any, vertraulich).set_confidential_text_encrypted(
        "Demo: Interner Vermerk zur Gebührenkalkulation (nicht öffentlich)."
    )
    vertraulich.save()
    zaehlen("Session: Vorlagen", len(session_papers_def))

    # --- Anträge von Fraktionen -----------------------------------
    applications_def = [
        (
            DEMO_ANTRAG_TRINKBRUNNEN,
            "motion",
            "converted",
            "Angesichts zunehmender Hitzetage verbessert kostenloses Trinkwasser die "
            "Aufenthaltsqualität und die Gesundheitsvorsorge in der Innenstadt.",
            "Die Verwaltung errichtet bis Sommer 2026 drei öffentliche Trinkwasserbrunnen "
            "(Marktplatz, Stadtpark, Bahnhofsvorplatz).",
            "Kosten: ca. 45.000 Euro brutto, Deckung aus dem Klimafolgenanpassungs-Budget.",
        ),
        (
            "Antrag: Einrichtung eines Jugendbeirats (Demo)",
            "motion",
            "submitted",
            "Junge Menschen sollen frühzeitig und verbindlich an kommunalen Entscheidungen beteiligt werden.",
            "Der Rat beschließt die Einrichtung eines Jugendbeirats zum Schuljahr 2026/27.",
            "",
        ),
    ]
    applications: dict[str, SessionApplication] = {}
    for title, app_type, status, justification, resolution, financial in applications_def:
        application, _ = aktualisieren_oder_anlegen(
            SessionApplication.objects,
            "title",
            title,
            tenant=tenant,
            defaults={
                "application_type": app_type,
                "status": status,
                "justification": justification,
                "resolution_proposal": resolution,
                "financial_impact": financial,
                "submitting_organization": work_org,
                "submitter_name": "Vera Beispiel (Demo)",
                "submitter_email": DEMO_USERS["vorsitz"]["email"],
                "target_organization": s_orgs["rat"],
                "received_at": now - timedelta(days=10) if status != "submitted" else None,
                "received_by": session_user if status != "submitted" else None,
            },
        )
        if status != "submitted":
            cast(Any, application).set_additional_info_encrypted(
                "Demo: Vertrauliche Anmerkung der Fraktion zur Standortabstimmung."
            )
            cast(Any, application).save()
        applications[title] = application
    zaehlen("Session: Anträge", len(applications_def))

    _anfrage_im_geschaeftsgang(tenant, work_org, session_user, now)
    zaehlen("Session: Anfragen im Geschäftsgang", 1)

    # --- Antrag → Vorlage für die kommende Ratssitzung ------------
    # Stand nach der Antragsbearbeitung: umgewandelt wie application_service.convert_to_paper (Antragsart
    # „motion“, Texte aus dem Antrag, Ursprungsantrag), dann freigegeben und terminiert. Als Demo-Datenpflege
    # direkt angelegt (natürlicher Schlüssel: Ursprungsantrag); die Nummer vergibt der Nummernkreis.
    trinkbrunnen = applications[DEMO_ANTRAG_TRINKBRUNNEN]
    antrag_vorlage, _ = SessionPaper.objects.update_or_create(
        tenant=tenant,
        source_application=trinkbrunnen,
        defaults={
            "name": trinkbrunnen.title,
            "paper_type": "motion",
            "status": "scheduled",
            "main_text": trinkbrunnen.justification,
            "resolution_text": trinkbrunnen.resolution_proposal,
            "has_financial_impact": True,
            "financial_impact_note": trinkbrunnen.financial_impact,
            "is_public": True,
            "date": today - timedelta(days=7),
            "main_organization": s_orgs["rat"],
            "created_by": session_user,
            "approved_by": session_user,
            "approved_at": now - timedelta(days=5),
        },
    )
    s_papers["antrag-trinkbrunnen"] = antrag_vorlage

    # --- Sitzungen mit Tagesordnung -------------------------------
    # Namen sind der natürliche Schlüssel je (tenant, organization) — daher eindeutig
    session_meetings_def: list[tuple[str, str, int, str, list[tuple[str, str, str | None]]]] = [
        (
            DEMO_RATSSITZUNG,
            "rat",
            14,
            "scheduled",
            [
                ("1", "Eröffnung und Feststellung der Tagesordnung", None),
                ("2", "Sanierung des Spielplatzes am Stadtpark", "SV/2026/D-001"),
                ("3", "Neufassung der Straßenreinigungssatzung", "SV/2026/D-004"),
                ("4", "Antrag: Öffentliche Trinkwasserbrunnen in der Innenstadt", "antrag-trinkbrunnen"),
            ],
        ),
        (
            "Hauptausschuss (Demo, kommend)",
            "hauptausschuss",
            7,
            "invitation_sent",
            [("1", "Eröffnung", None), ("2", "Feuerwehrbedarfsplan 2026-2031 (Vorberatung)", "SV/2026/D-002")],
        ),
        (
            "Hauptausschuss (Demo, vergangen)",
            "hauptausschuss",
            -28,
            "completed",
            [("1", "Eröffnung", None), ("2", "Mitteilung: Fortschreibung des Lärmaktionsplans", "SV/2026/D-003")],
        ),
    ]
    top_count = 0
    s_tops: dict[str, SessionAgendaItem] = {}
    for name, org_key, day_offset, state, tops in session_meetings_def:
        start = termin_am_sitzungstag(aufbautag, day_offset)
        meeting, _ = aktualisieren_oder_anlegen(
            SessionMeeting.objects,
            "name",
            name,
            tenant=tenant,
            organization=s_orgs[org_key],
            defaults={
                "start": start,
                "end": start + timedelta(hours=3),
                "location": "Rathaus Musterstadt",
                "room": "Ratssaal" if org_key == "rat" else "Sitzungssaal 1",
                "street_address": "Rathausplatz 1",
                "postal_code": "12345",
                "locality": "Musterstadt",
                "meeting_state": state,
                "is_public": True,
                "created_by": session_user,
            },
        )
        for order, (number, title, paper_ref) in enumerate(tops, start=1):
            s_tops[f"{name}/{number}"], _ = SessionAgendaItem.objects.update_or_create(
                meeting=meeting,
                number=number,
                defaults={
                    "name": title,
                    "order": order,
                    "is_public": True,
                    "paper": s_papers.get(paper_ref) if paper_ref else None,
                    "vote_result": "approved" if state == "completed" and paper_ref else "pending",
                },
            )
            top_count += 1
    zaehlen("Session: Sitzungen", len(session_meetings_def))
    zaehlen("Session: Tagesordnungspunkte", top_count)

    # Beratungsfolge des Antrags: Entscheidung im Rat, terminiert auf den TOP der kommenden Ratssitzung
    top_antrag = s_tops[f"{DEMO_RATSSITZUNG}/4"]
    SessionConsultation.objects.update_or_create(
        paper=antrag_vorlage,
        organization=s_orgs["rat"],
        defaults={
            "role": "decision",
            "authoritative": True,
            "order": 1,
            "meeting": top_antrag.meeting,
            "agenda_item": top_antrag,
            "result": "pending",
        },
    )
    zaehlen("Session: Beratungen", 1)

    _vergangene_sitzung(tenant, s_orgs["hauptausschuss"], s_persons, session_users, now, zaehlen)
    return tenant


def _vergangene_sitzung(
    tenant: SessionTenant,
    hauptausschuss: SessionOrganization,
    s_persons: dict[str, SessionPerson],
    session_users: dict[str, SessionUser],
    now: datetime,
    zaehlen: Zaehlen,
) -> None:
    """Anwesenheit und genehmigtes Protokoll der vergangenen Sitzung des Hauptausschusses."""
    past_meeting = erster_mit(
        SessionMeeting.objects.filter(tenant=tenant, organization=hauptausschuss),
        "name",
        "Hauptausschuss (Demo, vergangen)",
    )
    if past_meeting is None:
        return
    attendance_def = [
        ("anna-amberg", "present", "chair"),
        ("elif-erden", "present", "deputy_chair"),
        ("bernd-birkholz", "excused", "member"),
    ]
    for person_key, att_status, att_role in attendance_def:
        SessionAttendance.objects.update_or_create(
            meeting=past_meeting,
            person=s_persons[person_key],
            defaults={"status": att_status, "role": att_role, "has_voting_rights": True},
        )
    zaehlen("Session: Anwesenheiten", len(attendance_def))

    recorder = s_persons["elif-erden"]
    chair = s_persons["anna-amberg"]
    SessionProtocol.objects.update_or_create(
        meeting=past_meeting,
        defaults={
            "content": (
                "Sitzung des Hauptausschusses (Demo).\n\n"
                "TOP 1 – Eröffnung: Der Vorsitz begrüßt die Anwesenden und stellt die "
                "ordnungsgemäße Ladung sowie die Beschlussfähigkeit fest.\n\n"
                "TOP 2 – Mitteilung: Fortschreibung des Lärmaktionsplans: Die Verwaltung "
                "berichtet über den Sachstand. Der Ausschuss nimmt die Mitteilung zur Kenntnis."
            ),
            "status": "approved",
            "created_by": session_users["protokoll"],
            "approved_by": session_users["verwaltung"],
            "approved_at": now - timedelta(days=21),
            "chair_name": f"{chair.given_name} {chair.family_name}",
            "recorder_name": f"{recorder.given_name} {recorder.family_name}",
        },
    )
    zaehlen("Session: Protokolle", 1)


def _anfrage_im_geschaeftsgang(
    tenant: SessionTenant, work_org: Any, session_user: SessionUser, now: datetime
) -> SessionApplication:
    """
    Anfrage in Bearbeitung (Issue #1769): Das Tiefbauamt führt, das Ordnungsamt hat Stellung genommen, die Kämmerei ist
    an der Reihe. Die Sachbearbeitung der Demo gehört zur Kämmerei und findet die Anfrage unter „Meine Ämter“.
    """
    aemter = {}
    for name in ("Tiefbauamt (Demo)", "Ordnungsamt (Demo)", "Kämmerei (Demo)"):
        aemter[name], _ = aktualisieren_oder_anlegen(
            SessionOrganization.objects,
            "name",
            name,
            tenant=tenant,
            defaults={"organization_type": "department", "is_active": True},
        )
    regel, _ = SessionResponsePeriod.objects.update_or_create(
        tenant=tenant,
        application_type="inquiry",
        organization_type="",
        defaults={"amount": 6, "unit": "weeks", "source": "§ 14 Abs. 2 Geschäftsordnung"},
    )
    heute = timezone.localdate(now)
    anfrage, _ = aktualisieren_oder_anlegen(
        SessionApplication.objects,
        "title",
        "Anfrage: Fahrradstellplätze am Bahnhof (Demo)",
        tenant=tenant,
        defaults={
            "application_type": "inquiry",
            "status": "in_review",
            "justification": "Die vorhandenen Bügel sind an Werktagen ab acht Uhr belegt.",
            "resolution_proposal": "Wann und mit welchen Mitteln baut die Stadt weitere Stellplätze?",
            "submitting_organization": work_org,
            "submitter_name": "Vera Beispiel (Demo)",
            "submitter_email": DEMO_USERS["vorsitz"]["email"],
            "received_at": now - timedelta(days=20),
            "received_by": session_user,
            "lead_department": aemter["Tiefbauamt (Demo)"],
            "lead_assigned_at": now - timedelta(days=19),
            "response_period": regel,
            "response_due": heute + timedelta(days=21),
            "expected_on": heute + timedelta(days=14),
        },
    )
    SessionApplication.objects.filter(pk=anfrage.pk).update(submitted_at=now - timedelta(days=21))
    stationen: list[tuple[str, dict[str, Any]]] = [
        (
            "Ordnungsamt (Demo)",
            {
                "status": SessionApplicationStation.GIVEN,
                "question": "Lässt sich die Fläche neben dem Taxistand nutzen?",
                "opinion": "Fläche ist frei, die Sondernutzung läuft Ende des Monats aus.",
                "result": "Die Fläche neben dem Taxistand steht ab dem nächsten Monat zur Verfügung.",
                "started_at": now - timedelta(days=18),
                "completed_at": now - timedelta(days=9),
                "completed_by": session_user,
            },
        ),
        (
            "Kämmerei (Demo)",
            {
                "status": SessionApplicationStation.REQUESTED,
                "question": "Sind Mittel aus der Stellplatzablöse frei?",
                "started_at": now - timedelta(days=8),
                "due_on": heute + timedelta(days=5),
            },
        ),
    ]
    for reihe, (name, angaben) in enumerate(stationen, start=1):
        SessionApplicationStation.objects.update_or_create(
            application=anfrage, department=aemter[name], defaults={"order": reihe, **angaben}
        )
    if not anfrage.progress.exists():
        SessionApplicationProgress.objects.create(
            application=anfrage,
            department=aemter["Tiefbauamt (Demo)"],
            message="Die Fläche ist gefunden. Jetzt wird geprüft, ob die Mittel in diesem Jahr reichen.",
            waiting_reason="budget",
            created_by=session_user,
        )
    return anfrage


def mandant_entfernen() -> int:
    """
    Mandanten der Basisdemo samt allem, was an ihm hängt, löschen; liefert die Zahl der gelöschten Objekte.

    Die Audit-Receiver erkennen die Mandanten-Kaskadenlöschung selbst und überspringen das Protokollieren (Issue #56).
    """
    anzahl, _ = SessionTenant.objects.filter(slug=DEMO_SESSION_SLUG).delete()
    return int(anzahl)
