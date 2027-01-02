# SPDX-License-Identifier: AGPL-3.0-or-later
"""Formular- und Kopfzeilenwerte mit Zufallsdaten (Issue #2076): ungültig heißt ``None``, nie eine Ausnahme."""

from __future__ import annotations

from decimal import Decimal
from typing import Any

from hypothesis import given
from hypothesis import strategies as st
from zufallsdaten import json_werte, texte, veraenderter_text

from apps.common.api.idempotency import parse_idempotency_key, valid_idempotency_key
from apps.common.formatting import format_money, parse_iso_date, parse_money
from apps.session.services.allowance_service import MAX_AMOUNT, parse_amount, parse_period, parse_year

zahlen = st.one_of(
    texte(),
    veraenderter_text(
        ("1.234,56", "1234.5", "300,00 €", "-0", "1e3"), (".", ",", "€", "+", "e", "sNaN", "Infinity", "٣")
    ),
    st.decimals().map(str),
    st.integers().map(str),
)


@given(wert=zahlen)
def test_betraege(wert: str) -> None:
    betrag = parse_money(wert)
    if betrag is not None:
        assert betrag >= 0 and parse_money(format_money(betrag)) == betrag
    begrenzt = parse_amount(wert)
    assert begrenzt is None or Decimal(0) <= begrenzt <= MAX_AMOUNT


@given(von=st.one_of(texte(), st.dates().map(str)), bis=st.one_of(texte(), st.dates().map(str)), jahr=json_werte(3))
def test_zeitraeume(von: str, bis: str, jahr: Any) -> None:
    parse_iso_date(von)
    parse_period(von, bis)
    parse_year(jahr)


@given(schluessel=texte(300))
def test_idempotenzschluessel(schluessel: str) -> None:
    wert = parse_idempotency_key(schluessel)
    if valid_idempotency_key(wert):
        assert wert is not None and wert.isascii() and wert.isprintable()
