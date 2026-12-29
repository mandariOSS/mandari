# SPDX-License-Identifier: AGPL-3.0-or-later
"""
Treffer der RIS-Suche werden maskiert ausgegeben; nur die Such-Markierung bleibt HTML.

Namen und OCR-Volltexte kommen aus fremden Ratsinformationssystemen und PDFs. Elasticsearch
liefert die Hervorhebung als Rohtext mit eingefügten ``<mark>``-Tags – ohne Maskierung.
"""

from __future__ import annotations

import uuid
from typing import Any

import pytest
from django.urls import reverse

from insight_core.models import OParlBody, OParlSource
from insight_core.services import search_service
from insight_core.services.search_service import HIGHLIGHT_POST, HIGHLIGHT_PRE

BOESER_NAME = f'<img src=x onerror="alert(1)">{HIGHLIGHT_PRE}Radweg{HIGHLIGHT_POST}'
BOESER_TEXT = f"…<script>alert(2)</script> der {HIGHLIGHT_PRE}Radweg{HIGHLIGHT_POST} wird…"


def _gruppe(art: str, eintrag: dict[str, Any], datei: dict[str, Any] | None = None) -> dict[str, Any]:
    return {"kind": art, "key": eintrag["id"], art: eintrag, "file": datei, "others": []}


@pytest.fixture
def boeser_dienst(monkeypatch: Any) -> None:
    """Suchdienst, dessen Namen und Ausschnitte aus fremden Systemen HTML enthalten."""
    vorgang = {
        "id": str(uuid.uuid4()),
        "name": '<img src=x onerror="alert(1)">Radweg',
        "reference": "<b onmouseover=alert(3)>V/1</b>",
        "paper_type": "<b onmouseover=alert(3)>Antrag</b>",
        "organization_names": ["<b onmouseover=alert(3)>Rat</b>"],
        "_formatted": {"name": BOESER_NAME},
    }
    datei = {
        "id": str(uuid.uuid4()),
        "name": "<b onmouseover=alert(3)>Anlage</b>",
        "text_content": "roh",
        "_formatted": {"text_content": BOESER_TEXT},
    }

    class FakeService:
        def facet_counts(self, query: str, **kwargs: Any) -> dict[str, Any]:
            return {"paper_types": {}, "periods": {}}

        def search_grouped(self, query: str, **kwargs: Any) -> dict[str, Any]:
            return {
                "groups": [_gruppe("paper", vorgang, datei)],
                "counts": {"vorgaenge": 1, "unterlagen": 0, "meetings": 0},
                "page": 1,
                "pages": 1,
                "has_more": False,
                "similar_spelling": False,
                "totals_by_index": {"papers": 1, "files": 1, "meetings": 0, "persons": 0, "organizations": 0},
            }

    monkeypatch.setattr(search_service, "get_search_service", lambda: FakeService())


@pytest.mark.django_db
def test_suchtreffer_sind_maskiert_nur_markierung_bleibt(
    org: Any, make_member: Any, client_for: Any, boeser_dienst: None
) -> None:
    source = OParlSource.objects.create(name="Test-RIS", url="https://ris.example.org/system")
    body = OParlBody.objects.create(external_id="https://ris.example.org/body/1", source=source, name="Stadt Test")
    org.body = body
    org.save(update_fields=["body"])
    member = make_member(org, ["ris.view"], email="suche@example.org")

    response = client_for(member.user).get(reverse("work:ris_search", kwargs={"org_slug": org.slug}), {"q": "Radweg"})

    assert response.status_code == 200
    html = response.content.decode()
    assert "<img src=x" not in html
    assert "<script>alert(2)" not in html
    assert "<b onmouseover" not in html
    assert "&lt;img src=x onerror=&quot;alert(1)&quot;&gt;" in html
    assert f"{HIGHLIGHT_PRE}Radweg{HIGHLIGHT_POST}" in html
