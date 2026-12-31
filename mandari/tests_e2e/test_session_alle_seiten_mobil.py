# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Jede Seite des Sitzungsdienstes auf Smartphone und Tablet (Issue #944).

Die Seiten kommen aus den Routen der App: Eine neue Seite prüft dieser Test von selbst. Braucht ihre Adresse ein Objekt,
das ``_beispiele`` nicht kennt, schlägt er fehl und nennt die Route. Bei 360, 390 und 768 px gilt für jede Seite:

- Nichts läuft seitlich aus dem Bild oder in den Nachbarn. Breite Tabellen rollen in sich.
- Felder sind nicht zusammengedrückt, und der aktive Reiter ist zu sehen.
- Bedienelemente sind nach WCAG 2.2 (2.5.8) mindestens 24 × 24 px groß oder haben genug Abstand (axe ``target-size``).
- Der Browser meldet keinen Fehler.

Daten: die Demo-Umgebung und der Bestand aus ``test_session_rahmen_2b``.
"""

from __future__ import annotations

from collections.abc import Iterator
from datetime import timedelta
from typing import Any

import pytest
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import Client
from django.urls import URLPattern, reverse
from django.utils import timezone

from apps.common.demo_daten import DEMO_USERS
from tests_e2e.conftest import BrowserProblems, axe_einspielen, login_via_form, wait_for_bundle
from tests_e2e.test_session_rahmen import BREITEN, MANDANT, PASSWORT, demo  # noqa: F401
from tests_e2e.test_session_rahmen_2b import ablaeufe, bestand, werkzeuge  # noqa: F401

#: Der Lauf ist in Gruppen geteilt, damit er in der CI auf mehrere Prozesse passt
GRUPPEN = 3
#: Schnittstellen und Anmeldedienst: keine Seiten des Sitzungsdienstes
KEINE_SEITEN = ("api_", "oparl_", "dcat_", "sso_")

#: Routen, die Dateien liefern und dafür ein Beispiel brauchten; ohne Eintrag hier gilt eine Route als Seite
DATEIEN = frozenset(
    {
        "meeting_package_download",
        "meeting_serial_letter",
        "organization_ics_feed",
        "paper_document",
        "paper_version_file",
        "full_export_download",
        "device_handover_pdf",
        "resolutions_meeting_pdf",
        "resolution_extract_pdf",
        "allowance_notice_pdf",
        "allowance_certificate",
        "mandate_statement",
        "mandate_certificate",
        "mandate_claim_receipt",
        "allowance_claim_receipt",
        "settings_house_template_preview",
        "settings_document_template_file",
        "settings_document_template_preview",
    }
)

#: Was nicht passt: die Seite ist zu breit; ein Element ragt hinaus, ohne zu rollen oder absichtlich gekürzt zu sein; Text
#: läuft in den Nachbarn; ein Feld ist zusammengedrückt; der aktive Reiter ist nicht zu sehen
PASST_NICHT = """async () => {
    // Nach dem Ändern der Breite erst das Bild abwarten: Dann ist auch „resize“ verarbeitet
    await new Promise((fertig) => requestAnimationFrame(() => requestAnimationFrame(fertig)))
    const breite = window.innerWidth
    const seite = document.documentElement.scrollWidth
    const heraus = []
    const rollt = (el) => {
        for (let k = el.parentElement; k; k = k.parentElement) {
            const x = getComputedStyle(k).overflowX
            if (x === 'auto' || x === 'scroll') return true
            if ((x === 'hidden' || x === 'clip') && k !== document.body && k.getBoundingClientRect().right <= breite + 1)
                return true
        }
        return false
    }
    for (const el of document.querySelectorAll('main *')) {
        const r = el.getBoundingClientRect()
        if (r.width < 2 || r.height < 2 || !el.checkVisibility({ checkVisibilityCSS: true, checkOpacity: true })) continue
        const name = `${el.tagName.toLowerCase()} „${(el.innerText || el.name || '').trim().slice(0, 40)}“`
        if (r.right > breite + 1 && r.left >= 0 && !rollt(el)) heraus.push(`${name} ragt aus dem Bild`)
        // Text, der über den Rand seines Elements in das nächste läuft
        const stil = getComputedStyle(el)
        const eigen = [...el.childNodes].some((k) => k.nodeType === 3 && k.data.trim())
        if (eigen && stil.display !== 'inline' && stil.overflowX === 'visible' && el.scrollWidth > el.clientWidth + 2)
            heraus.push(`${name} läuft über den Nachbarn`)
        if (el.matches('input:not([type=checkbox], [type=radio], [type=hidden]), select, textarea') && r.height < 32)
            heraus.push(`${name} ist nur ${Math.round(r.height)} px hoch`)
    }
    for (const leiste of document.querySelectorAll('.umschalter, .unterpunkte > ul')) {
        const aktiv = leiste.querySelector('[aria-current], [aria-selected="true"]')
        if (!aktiv || !aktiv.checkVisibility()) continue
        const l = leiste.getBoundingClientRect(), a = aktiv.getBoundingClientRect()
        if (a.left < l.left - 1 || a.right > l.right + 1) heraus.push(`Reiter „${aktiv.innerText}“ ist verdeckt`)
    }
    return { zuBreit: seite > breite + 1 ? seite : 0, heraus: heraus.slice(0, 6) }
}"""

ZIELGROESSE = """async () => (await axe.run(document, { resultTypes: ['violations'], runOnly: ['target-size'] }))
    .violations.flatMap((v) => v.nodes.map((n) => n.html.slice(0, 140)))"""


def befunde_der_seite(page: Any, name: str, breite: int) -> list[str]:
    """Was auf der offenen Seite in dieser Breite nicht passt; ``axe_einspielen`` muss gelaufen sein."""
    # So hoch wie die Seite: Die festen Leisten oben und unten verdecken dann keine Knöpfe
    hoehe = max(844, page.evaluate("() => document.documentElement.scrollHeight"))
    page.set_viewport_size({"width": breite, "height": hoehe})
    masse = page.evaluate(PASST_NICHT)
    befunde = [f"{name} bei {breite} px: Seite {masse['zuBreit']} px breit"] if masse["zuBreit"] else []
    befunde += [f"{name} bei {breite} px: {teil}" for teil in masse["heraus"]]
    return befunde + [f"{name} bei {breite} px: Ziel zu klein {ziel}" for ziel in page.evaluate(ZIELGROESSE)]


def _beispiele(bestand: dict[str, Any]) -> dict[str, Any]:  # noqa: F811
    """Ein Wert je Platzhalter der Adressen; ``route:platzhalter`` gilt nur für diese Route."""
    from apps.session.models import (
        SessionAgendaItem,
        SessionAkte,
        SessionApplication,
        SessionBody,
        SessionCircularResolution,
        SessionEntschaedigungsregel,
        SessionFile,
        SessionHouseTemplate,
        SessionInvitation,
        SessionOrganization,
        SessionPaper,
        SessionPaperKind,
        SessionPerson,
        SessionTenant,
        SessionTenantGroup,
    )
    from apps.session.services import attendance_service, file_version_service, mandatskonten, vertraulichkeit

    tenant, konto, kommend = bestand["tenant"], bestand["konto"], bestand["kommend"]
    attendance_service.generate_attendance(kommend)
    offen = SessionApplication.objects.filter(
        tenant=tenant, status__in=("submitted", "received", "in_review", "accepted")
    )
    gremium = SessionOrganization.objects.filter(tenant=tenant, memberships__isnull=False).distinct().first()
    person = SessionPerson.objects.filter(tenant=tenant, memberships__isnull=False).distinct().first()
    # Vorlage und Anlage aus ``werkzeuge``: Beide haben mehrere Fassungen
    datei = SessionFile.objects.filter(tenant=tenant, paper__versions__isnull=False).first()
    fassung = datei.paper if datei is not None else None
    top = SessionAgendaItem.objects.filter(meeting=kommend).order_by("order").first()
    umlauf = SessionCircularResolution.objects.filter(tenant=tenant).first()
    koerperschaft = SessionBody.objects.filter(tenant=tenant).first()
    art = SessionPaperKind.objects.filter(tenant=tenant).first()
    hausvorlage, _neu = SessionHouseTemplate.objects.get_or_create(tenant=tenant, defaults={"name": "Beschlussvorlage"})
    akte = SessionAkte.objects.filter(tenant=tenant, art="vorgang").first()
    gruppe = SessionTenantGroup.objects.first()
    antrag = offen.first()
    assert gremium and person and fassung and top and datei and umlauf and koerperschaft and art and gruppe and antrag
    assert akte
    person.email = "ratsmitglied@example.org"
    person.save()
    einladung = SessionInvitation(tenant=tenant, email="neu@example.org", expires_at=timezone.now() + timedelta(days=7))
    einladung.issue_token()
    einladung.save()
    # Vertrauliches (Issue #774): Vorlage mit Anlage und ein TOP, mit dem Konto der Verwaltung im Kreis
    geheim = SessionPaper.objects.create(
        tenant=tenant, name="Verkauf der Alten Molkerei", is_public=False, is_confidential=True
    )
    anlage = SessionFile(tenant=tenant, name="Angebot.txt", mime_type="text/plain", paper=geheim, is_public=False)
    anlage.is_confidential = True
    file_version_service.attach_upload(anlage, SimpleUploadedFile("Angebot.txt", b"Angebot", "text/plain"), user=None)
    geheimer_top = SessionAgendaItem.objects.create(
        meeting=kommend,
        number="N 9",
        name="Verkauf der Alten Molkerei",
        order=99,
        is_public=False,
        is_confidential=True,
    )
    for objekt in (geheim, anlage, geheimer_top):
        vertraulichkeit.gespeichert(objekt, vorher=False, von=konto)
    # Mandate des Kontos bei zwei Verwaltungen (Issue #152): Die Einstiegsseite zeigt dann die Auswahl
    kreis = SessionTenant.objects.create(name="Kreisverwaltung Musterkreis", slug="musterkreis-mandat")
    for verwaltung in (tenant, kreis):
        SessionPerson.objects.create(tenant=verwaltung, given_name="Marta", family_name="Mandat", account=konto.user)
    # „Angaben einreichen“ gibt es nur mit einer Regel dafür
    SessionEntschaedigungsregel.objects.create(
        tenant=tenant, art="auslage", betrag=0, gueltig_ab=timezone.localdate() - timedelta(days=30)
    )
    return {
        "tenant_slug": MANDANT,
        "mandant": MANDANT,
        "paper_confidential:paper_id": geheim.pk,
        "file_confidential:file_id": anlage.pk,
        "agenda_item_confidential:item_id": geheimer_top.pk,
        "group_slug": gruppe.slug,
        "meeting_id": kommend.pk,
        "meeting_protocol_correction:meeting_id": bestand["vergangen"].pk,
        "paper_id": fassung.pk,
        "item_id": top.pk,
        "application_id": antrag.pk,
        "organization_id": gremium.pk,
        "person_id": person.pk,
        "file_id": datei.pk,
        "circular_id": umlauf.pk,
        "body_id": koerperschaft.pk,
        "kind_id": art.pk,
        "session_user_id": konto.pk,
        "attendance_id": kommend.attendances.first().pk,
        "akte_id": akte.pk,
        "template_id": hausvorlage.pk,
        "art": "einladung",
        "invitation_accept:token": einladung.plain_token,
        "mandate_accept:token": mandatskonten.token(mandatskonten.ausstellen(person, konto, None)),
        "number": 1,
    }


#: Angaben in der Adresse, ohne die eine Seite leer bliebe
ABFRAGEN = {
    "search": "?q=Spielplatz",
    "leitstelle_search": "?q=Demo",
    "paper_version_compare": "?a=1&b=2",
    "meeting_protocol_correction": "?teil=allgemein",
}


def _routen() -> Iterator[URLPattern]:
    """Routen des Sitzungsdienstes, die auf GET antworten."""
    from apps.session import urls

    for muster in urls.urlpatterns:
        assert isinstance(muster, URLPattern) and muster.name
        klasse = getattr(muster.callback, "view_class", None)
        # Reine Aktionen haben keine Seite, auch wenn sie ``get`` erben (``http_method_names = ["post"]``)
        liest = klasse is None or (hasattr(klasse, "get") and "get" in klasse.http_method_names)
        if muster.name.startswith(KEINE_SEITEN) or not liest:
            continue
        yield muster


def _seiten(bestand: dict[str, Any]) -> dict[str, str]:  # noqa: F811
    """Adresse je Route, die eine Seite liefert; Dateien und Teile einer Seite fallen weg."""
    werte, client = _beispiele(bestand), Client()
    client.force_login(bestand["nutzer"])
    seiten, fehlt = {}, []
    for muster in _routen():
        name = str(muster.name)
        platzhalter = muster.pattern.converters
        angaben = {p: werte.get(f"{name}:{p}", werte.get(p)) for p in platzhalter}
        if name in DATEIEN:
            continue
        if None in angaben.values():
            fehlt.append(f"{name}: kein Beispiel für {', '.join(p for p, wert in angaben.items() if wert is None)}")
            continue
        adresse = reverse(f"session:{name}", kwargs=angaben) + ABFRAGEN.get(name, "")
        antwort = client.get(adresse)
        if 300 <= antwort.status_code < 400:
            fehlt.append(f"{name}: leitet mit dem Beispiel weiter nach {antwort['Location']}")
        elif antwort.status_code == 405:
            continue  # Nimmt nur Formulare an
        elif antwort.status_code != 200:
            fehlt.append(f"{name}: Status {antwort.status_code}")
        elif (
            antwort["Content-Type"].startswith("text/html") and not antwort.streaming and b"</html>" in antwort.content
        ):
            seiten[name] = adresse
    assert not fehlt, "Für diese Routen fehlt ein Beispiel in _beispiele:\n" + "\n".join(fehlt)
    return seiten


@pytest.mark.parametrize("gruppe", range(GRUPPEN))
def test_jede_seite_passt_auf_handy_und_tablet(
    gruppe: int,
    page: Any,
    live_server: Any,
    bestand: dict[str, Any],  # noqa: F811
    ablaeufe: dict[str, str],  # noqa: F811
    werkzeuge: dict[str, str],  # noqa: F811
    problems: BrowserProblems,
    screenshot: Any,
    settings: Any,
) -> None:
    settings.OIDC_PROVIDER_ENABLED = True  # Einstellungen › Anwendungen
    seiten = _seiten(bestand)
    assert len(seiten) > 80, f"Nur {len(seiten)} Seiten gefunden"
    seiten = dict(list(seiten.items())[gruppe::GRUPPEN])
    login_via_form(page, live_server.url, DEMO_USERS["verwaltung"]["email"], PASSWORT)
    befunde: list[str] = []
    for name, adresse in seiten.items():
        page.set_viewport_size({"width": BREITEN[0], "height": 844})
        page.goto(f"{live_server.url}{adresse}")
        wait_for_bundle(page)
        axe_einspielen(page)
        for breite in (*BREITEN, 360):
            page.set_viewport_size({"width": breite, "height": 844 if breite < 768 else 1024})
            befunde += befunde_der_seite(page, name, breite)
            if breite == BREITEN[0]:
                screenshot(f"session-mobil-{name}")
    assert not befunde, f"{len(befunde)} Befunde auf {len(seiten)} Seiten:\n" + "\n".join(befunde)
    problems.assert_clean("Alle Seiten des Sitzungsdienstes")
