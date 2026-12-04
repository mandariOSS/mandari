# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Session-API v1 (django-ninja, Issue #163): Sichtbarkeit, Auth-Wege, RFC-9457-Fehler, OpenAPI,
Deprecation der alten Pfade.
"""

from __future__ import annotations

from typing import Any, cast

import pytest
from django.test import Client
from django.utils import timezone

from apps.accounts.models import User
from apps.common.feldverschluesselung import filtern
from apps.common.tests.factories import UserFactory
from apps.session.models import (
    SessionAPIToken,
    SessionApplication,
    SessionAuditLog,
    SessionMeeting,
    SessionOrganization,
    SessionPaper,
    SessionRole,
    SessionTenant,
    SessionUser,
)

pytestmark = pytest.mark.django_db

BASE = "/api/v1/session"


@pytest.fixture
def tenant() -> SessionTenant:
    tenant = SessionTenant.objects.create(
        name="Stadt Musterstadt", slug="musterstadt", oparl_public_since=timezone.now()
    )
    org = SessionOrganization.objects.create(tenant=tenant, name="Hauptausschuss")
    now = timezone.now()
    SessionMeeting.objects.create(tenant=tenant, name="OEFFENTLICH", organization=org, start=now, is_public=True)
    SessionMeeting.objects.create(tenant=tenant, name="GEHEIM", organization=org, start=now, is_public=False)
    SessionPaper.objects.create(
        tenant=tenant, reference="V/1", name="OEFFENTLICHE-VORLAGE", is_public=True, status="approved"
    )
    SessionPaper.objects.create(tenant=tenant, reference="V/2", name="GEHEIME-VORLAGE", is_public=False)
    return tenant


@pytest.fixture
def other_tenant() -> SessionTenant:
    tenant = SessionTenant.objects.create(name="Fremdstadt", slug="fremdstadt", oparl_public_since=timezone.now())
    org = SessionOrganization.objects.create(tenant=tenant, name="Rat")
    SessionMeeting.objects.create(tenant=tenant, name="FREMD", organization=org, start=timezone.now(), is_public=True)
    return tenant


def make_session_client(tenant: SessionTenant, **role_flags: bool) -> Client:
    user = cast(User, UserFactory())  # type: ignore[no-untyped-call]
    role = SessionRole.objects.create(tenant=tenant, name=f"Testrolle-{SessionRole.objects.count() + 1}", **role_flags)
    session_user = SessionUser.objects.create(user=user, tenant=tenant, is_active=True)
    session_user.roles.add(role)
    client = Client()
    client.force_login(user)
    return client


def make_token(tenant: SessionTenant, **flags: Any) -> str:
    _token, raw = SessionAPIToken.create_token(tenant, "Integration", **flags)
    return str(raw)


def bearer(raw: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {raw}"}


def names(payload: dict[str, Any]) -> set[str]:
    return {row["name"] for row in payload["data"]}


# ---------------------------------------------------------------------------


class TestRoot:
    def test_root_links(self, client: Client, tenant: SessionTenant) -> None:
        response = client.get(f"{BASE}/{tenant.slug}/")
        assert response.status_code == 200
        body = response.json()
        assert body["version"] == "1"
        assert body["meetings"].endswith(f"{BASE}/{tenant.slug}/meetings/")
        assert body["openapi"].endswith(f"{BASE}/openapi.json")
        assert body["oparl"].endswith(f"/session/{tenant.slug}/api/oparl/")

    def test_unknown_tenant_is_problem_json(self, client: Client) -> None:
        response = client.get(f"{BASE}/gibt-es-nicht/")
        assert response.status_code == 404
        assert response["Content-Type"].startswith("application/problem+json")
        body = response.json()
        assert body["status"] == 404
        assert body["title"] == "Nicht gefunden"
        assert body["instance"] == f"{BASE}/gibt-es-nicht/"
        assert "request_id" in body


class TestVisibility:
    def test_anonymous_sees_only_public(
        self, client: Client, tenant: SessionTenant, other_tenant: SessionTenant
    ) -> None:
        meetings = client.get(f"{BASE}/{tenant.slug}/meetings/").json()
        assert names(meetings) == {"OEFFENTLICH"}
        assert meetings["meta"] == {"total": 1, "limit": 100, "offset": 0, "authenticated": False}
        papers = client.get(f"{BASE}/{tenant.slug}/papers/").json()
        assert names(papers) == {"OEFFENTLICHE-VORLAGE"}
        assert "main_text" not in papers["data"][0] or papers["data"][0]["main_text"] is None

    def test_session_user_with_permission_sees_non_public(self, tenant: SessionTenant) -> None:
        client = make_session_client(
            tenant, can_view_non_public_meetings=True, can_view_non_public_papers=True, can_access_api=True
        )
        meetings = client.get(f"{BASE}/{tenant.slug}/meetings/").json()
        assert names(meetings) == {"OEFFENTLICH", "GEHEIM"}
        assert meetings["meta"]["authenticated"] is True
        papers = client.get(f"{BASE}/{tenant.slug}/papers/").json()
        assert names(papers) == {"OEFFENTLICHE-VORLAGE", "GEHEIME-VORLAGE"}
        assert papers["data"][0]["main_text"] is not None

    def test_session_user_without_permission_sees_only_public(self, tenant: SessionTenant) -> None:
        client = make_session_client(tenant)
        assert names(client.get(f"{BASE}/{tenant.slug}/meetings/").json()) == {"OEFFENTLICH"}

    def test_token_flags_grant_only_public_reads(self, client: Client, tenant: SessionTenant) -> None:
        # „Öffentliche Sitzungen/Vorlagen lesen“: Ein Token erhält nie Nichtöffentliches, auch mit allen Häkchen
        geheim = filtern(SessionMeeting.objects, tenant=tenant, name="GEHEIM").get()
        cast(Any, geheim).set_internal_notes_encrypted("INTERNE-NOTIZ")
        geheim.save()
        auth = bearer(make_token(tenant, can_read_meetings=True, can_read_papers=True, can_submit_applications=True))
        meetings = client.get(f"{BASE}/{tenant.slug}/meetings/", headers=auth)
        assert meetings.status_code == 200
        assert "GEHEIM" not in names(meetings.json())
        assert b"INTERNE-NOTIZ" not in meetings.content
        papers = client.get(f"{BASE}/{tenant.slug}/papers/", headers=auth).json()
        assert "GEHEIME-VORLAGE" not in names(papers)
        assert all(row.get("main_text") is None for row in papers["data"])

    def test_default_token_reads_nothing_non_public(self, client: Client, tenant: SessionTenant) -> None:
        # Bestehende Tokens mit den bisherigen Standardwerten
        auth = bearer(make_token(tenant))
        assert "GEHEIM" not in names(client.get(f"{BASE}/{tenant.slug}/meetings/", headers=auth).json())
        assert "GEHEIME-VORLAGE" not in names(client.get(f"{BASE}/{tenant.slug}/papers/", headers=auth).json())

    def test_token_of_other_tenant_is_rejected(
        self, client: Client, tenant: SessionTenant, other_tenant: SessionTenant
    ) -> None:
        raw = make_token(other_tenant, can_read_meetings=True)
        response = client.get(f"{BASE}/{tenant.slug}/meetings/", headers=bearer(raw))
        assert response.status_code == 401
        assert response["Content-Type"].startswith("application/problem+json")

    def test_pagination(self, client: Client, tenant: SessionTenant) -> None:
        org = SessionOrganization.objects.get(tenant=tenant)
        for i in range(3):
            SessionMeeting.objects.create(
                tenant=tenant, name=f"S{i}", organization=org, start=timezone.now(), is_public=True
            )
        body = client.get(f"{BASE}/{tenant.slug}/meetings/?limit=2&offset=1").json()
        assert body["meta"]["total"] == 4
        assert len(body["data"]) == 2
        assert body["meta"]["limit"] == 2 and body["meta"]["offset"] == 1

    def test_invalid_query_is_validation_problem(self, client: Client, tenant: SessionTenant) -> None:
        response = client.get(f"{BASE}/{tenant.slug}/meetings/?limit=0")
        assert response.status_code == 422
        body = response.json()
        assert body["type"].endswith("/validierung")
        assert body["errors"]


class TestApplications:
    def test_list_requires_permission(self, client: Client, tenant: SessionTenant) -> None:
        anonymous = client.get(f"{BASE}/{tenant.slug}/applications/")
        assert anonymous.status_code == 401
        assert anonymous.json()["type"].endswith("/nicht-authentifiziert")
        forbidden = make_session_client(tenant, can_view_applications=False, can_access_api=True).get(
            f"{BASE}/{tenant.slug}/applications/"
        )
        assert forbidden.status_code == 403
        allowed = make_session_client(tenant, can_view_applications=True, can_access_api=True).get(
            f"{BASE}/{tenant.slug}/applications/"
        )
        assert allowed.status_code == 200
        assert allowed.json()["meta"]["total"] == 0

    def test_submit_requires_token_with_flag(self, client: Client, tenant: SessionTenant) -> None:
        payload = {
            "title": "Spielplatz",
            "justification": "Weil.",
            "resolution_proposal": "Bauen.",
            "submitter_name": "Fraktion A",
            "submitter_email": "a@example.org",
        }
        url = f"{BASE}/{tenant.slug}/applications/submit/"
        assert client.post(url, payload, content_type="application/json").status_code == 401
        raw_no_flag = make_token(tenant, can_submit_applications=False)
        response = client.post(url, payload, content_type="application/json", headers=bearer(raw_no_flag))
        assert response.status_code == 403
        raw = make_token(tenant, can_submit_applications=True)
        response = client.post(url, payload, content_type="application/json", headers=bearer(raw))
        assert response.status_code == 201, response.content
        body = response.json()
        application = SessionApplication.objects.get(id=body["id"])
        assert application.title == "Spielplatz"
        assert application.tenant == tenant
        assert body["reference"] == application.reference
        token = SessionAPIToken.objects.get(tenant=tenant, token_prefix=raw[:8])
        assert token.usage_count == 1

    def test_submit_validation_and_legacy_alias(self, client: Client, tenant: SessionTenant) -> None:
        raw = make_token(tenant, can_submit_applications=True)
        auth = bearer(raw)
        url = f"{BASE}/{tenant.slug}/applications/submit/"
        bad = client.post(url, {"title": "x"}, content_type="application/json", headers=auth)
        assert bad.status_code == 422
        errors = bad.json()["errors"]
        assert any("justification" in str(err["loc"]) for err in errors)
        bad_mail = client.post(
            url,
            {
                "title": "x",
                "justification": "y",
                "resolution_proposal": "z",
                "submitter_name": "n",
                "submitter_email": "kein-mail",
            },
            content_type="application/json",
            headers=auth,
        )
        assert bad_mail.status_code == 422
        ok = client.post(
            url,
            {
                "title": "x",
                "justification": "y",
                "resolution_proposal": "z",
                "submitter_name": "n",
                "submitter_email": "n@example.org",
                "application_type": "urgent_motion",
            },
            content_type="application/json",
            headers=auth,
        )
        assert ok.status_code == 201
        assert SessionApplication.objects.get(id=ok.json()["id"]).application_type == "urgent"

    def test_rate_limit_per_token(self, client: Client, tenant: SessionTenant) -> None:
        raw = make_token(tenant, can_read_meetings=True, rate_limit_per_minute=2)
        auth = bearer(raw)
        url = f"{BASE}/{tenant.slug}/meetings/"
        assert client.get(url, headers=auth).status_code == 200
        assert client.get(url, headers=auth).status_code == 200
        limited = client.get(url, headers=auth)
        assert limited.status_code == 429
        assert limited["Retry-After"] == "60"


class TestOpenApi:
    def test_schema_and_docs(self, client: Client) -> None:
        schema = client.get(f"{BASE}/openapi.json")
        assert schema.status_code == 200
        body = schema.json()
        assert body["info"]["title"] == "mandari Session-API"
        paths = body["paths"]
        assert f"{BASE}/{{tenant_slug}}/applications/submit/" in paths
        assert "ApplicationIn" in body["components"]["schemas"]
        docs = client.get(f"{BASE}/docs")
        assert docs.status_code == 200
        html = docs.content.decode()
        assert "swagger-ui" in html
        assert "cdn.jsdelivr.net" not in html


class TestDeprecatedPaths:
    def test_old_session_api_announces_successor(self, client: Client, tenant: SessionTenant) -> None:
        response = client.get(f"/session/{tenant.slug}/api/session/meetings/")
        assert response.status_code == 200
        # RFC 9745: Zeitpunkt der Abkündigung (27.09.2026, Release 0.11.0) als Structured-Field-Date
        assert response["Deprecation"] == "@1790467200"
        # Dasselbe Datum steht im CHANGELOG („Abgekündigt“) und in docs/SCHNITTSTELLE.md#session-api-v1
        assert response["Sunset"] == "Mon, 31 May 2027 00:00:00 GMT"
        assert response["Link"] == f'</api/v1/session/{tenant.slug}/meetings/>; rel="successor-version"'
        root = client.get(f"/session/{tenant.slug}/api/").json()
        assert root["v1"].endswith(f"{BASE}/{tenant.slug}/")

    def test_sunset_is_valid_http_date(self) -> None:
        """Wochentag und Format des Sunset-Headers passen zum Datum (RFC 9110 IMF-fixdate)."""
        from email.utils import format_datetime, parsedate_to_datetime

        from apps.session.api.views import SESSION_API_SUNSET

        assert format_datetime(parsedate_to_datetime(SESSION_API_SUNSET), usegmt=True) == SESSION_API_SUNSET

    def test_deprecation_is_structured_field_date_before_sunset(self) -> None:
        """RFC 9745: ``@`` und ganzzahlige Unix-Sekunden; die Abkündigung liegt vor der Abschaltung."""
        import re
        from datetime import UTC, datetime
        from email.utils import parsedate_to_datetime

        from apps.session.api.views import SESSION_API_DEPRECATION, SESSION_API_SUNSET

        assert re.fullmatch(r"@-?\d{1,15}", SESSION_API_DEPRECATION)
        abgekuendigt = datetime.fromtimestamp(int(SESSION_API_DEPRECATION[1:]), tz=UTC)
        assert abgekuendigt == datetime(2026, 9, 27, tzinfo=UTC)
        assert abgekuendigt < parsedate_to_datetime(SESSION_API_SUNSET)


class TestLesezugriffe:
    """
    Lesezugriffe auf Nichtöffentliches über die Session-API stehen im Protokoll des Mandanten (Issue #366):
    ein Eintrag je Abruf mit den Referenzen, zusammengefasst wie in der Oberfläche.
    """

    @staticmethod
    def reads(tenant: SessionTenant) -> list[SessionAuditLog]:
        return list(SessionAuditLog.objects.filter(tenant=tenant, action="view").order_by("seq"))

    @staticmethod
    def noe_client(tenant: SessionTenant) -> Client:
        return make_session_client(
            tenant, can_view_non_public_meetings=True, can_view_non_public_papers=True, can_access_api=True
        )

    @staticmethod
    def geheime_vorlagen(tenant: SessionTenant, anzahl: int) -> None:
        SessionPaper.objects.bulk_create(
            SessionPaper(tenant=tenant, reference=f"NÖ/{n:04d}", name=f"GEHEIM-{n}", is_public=False)
            for n in range(anzahl)
        )

    def test_abruf_einer_nichtoeffentlichen_vorlage_wird_protokolliert(self, tenant: SessionTenant) -> None:
        client = self.noe_client(tenant)
        assert client.get(f"{BASE}/{tenant.slug}/papers/").status_code == 200
        geheim = SessionPaper.objects.get(tenant=tenant, reference="V/2")
        (eintrag,) = self.reads(tenant)
        assert (eintrag.model_name, eintrag.object_id) == ("SessionTenant", tenant.id)
        assert eintrag.object_repr == "Vorlagen (Session-API v1)"
        # Nur Referenzen und Kennungen, nie Betreff oder Text; die öffentliche Vorlage fehlt
        assert eintrag.changes == {
            "umfang": "nichtöffentliche Vorlagen",
            "zugriff": "Session-API v1",
            "anzahl": 1,
            "objekte": ["Vorlage V/2"],
            "kennungen": [str(geheim.id)],
        }
        assert "GEHEIME-VORLAGE" not in str(eintrag.changes)
        assert eintrag.user is not None and eintrag.user.tenant_id == tenant.pk

        # Zusammengefasst wie in der Oberfläche: derselbe Abruf kurz darauf schreibt nichts Neues
        client.get(f"{BASE}/{tenant.slug}/papers/")
        assert len(self.reads(tenant)) == 1

        client.get(f"{BASE}/{tenant.slug}/meetings/")
        meeting = filtern(SessionMeeting.objects, tenant=tenant, name="GEHEIM").get()
        sitzungen = self.reads(tenant)[-1]
        assert sitzungen.object_repr == "Sitzungen (Session-API v1)"
        assert sitzungen.changes["kennungen"] == [str(meeting.id)]

    def test_fehler_beim_aufbau_des_eintrags_laesst_die_antwort_nicht_scheitern(
        self, tenant: SessionTenant, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        from apps.session import audit

        def kaputt(_instance: object) -> str:
            raise RuntimeError("Referenz nicht lesbar")

        monkeypatch.setattr(audit, "read_reference", kaputt)
        antwort = self.noe_client(tenant).get(f"{BASE}/{tenant.slug}/papers/")
        assert antwort.status_code == 200
        assert self.reads(tenant) == []

    def test_abfragen_haengen_nicht_von_der_zahl_der_objekte_ab(self, tenant: SessionTenant) -> None:
        """Ein Eintrag je Abruf: 3 oder 150 nichtöffentliche Vorlagen kosten gleich viele Abfragen."""
        from django.db import connection
        from django.test.utils import CaptureQueriesContext

        def queries(anzahl: int) -> int:
            SessionPaper.objects.filter(tenant=tenant, reference__startswith="NÖ/").delete()
            self.geheime_vorlagen(tenant, anzahl)
            client = self.noe_client(tenant)
            with CaptureQueriesContext(connection) as captured:
                assert client.get(f"{BASE}/{tenant.slug}/papers/?limit=200").status_code == 200
            return len(captured.captured_queries)

        wenige, viele = queries(3), queries(150)
        assert wenige == viele
        assert [e.changes["anzahl"] for e in self.reads(tenant)] == [4, 151]

    def test_blaettern_ueber_200_objekte_bleibt_zusammengefasst(self, tenant: SessionTenant) -> None:
        """Je Seite ein Eintrag; der zweite Durchlauf schreibt nichts, der Merker der Oberfläche bleibt unberührt."""
        self.geheime_vorlagen(tenant, 250)
        client = self.noe_client(tenant)
        for _durchlauf in range(2):
            for offset in (0, 200):
                assert client.get(f"{BASE}/{tenant.slug}/papers/?limit=200&offset={offset}").status_code == 200
        anzahlen = [e.changes["anzahl"] for e in self.reads(tenant)]
        assert len(anzahlen) == 2
        assert sum(anzahlen) == 251
        assert "audit_read_seen" not in client.session
        assert len(client.session["audit_read_seen_api"]) == 2

    def test_ohne_nichtoeffentliches_kein_eintrag(self, client: Client, tenant: SessionTenant) -> None:
        # Anonym, ohne NÖ-Recht und mit Token gibt es nichts Nichtöffentliches und damit keinen Lesezugriff
        client.get(f"{BASE}/{tenant.slug}/papers/")
        make_session_client(tenant, can_access_api=True).get(f"{BASE}/{tenant.slug}/papers/")
        auth = bearer(make_token(tenant, can_read_meetings=True, can_read_papers=True))
        client.get(f"{BASE}/{tenant.slug}/meetings/", headers=auth)
        assert self.reads(tenant) == []

    def test_schalter_des_mandanten_gilt_auch_fuer_die_schnittstelle(self, tenant: SessionTenant) -> None:
        tenant.settings = {"privacy": {"read_logging": False}}
        tenant.save()
        client = make_session_client(tenant, can_view_non_public_papers=True, can_access_api=True)
        assert client.get(f"{BASE}/{tenant.slug}/papers/").status_code == 200
        assert self.reads(tenant) == []

    def test_abgekuendigter_pfad_protokolliert_ebenso(self, tenant: SessionTenant) -> None:
        client = self.noe_client(tenant)
        assert client.get(f"/session/{tenant.slug}/api/session/papers/").status_code == 200
        assert client.get(f"/session/{tenant.slug}/api/session/meetings/").status_code == 200
        assert [(e.object_repr, e.changes["anzahl"]) for e in self.reads(tenant)] == [
            ("Vorlagen (Session-API, abgekündigter Pfad)", 1),
            ("Sitzungen (Session-API, abgekündigter Pfad)", 1),
        ]
