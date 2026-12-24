"""Form 4 ownership XML parser, on trimmed real filings (see fixtures/README.md)."""

from datetime import date

import pytest

from connectors.common.exceptions import BadData
from connectors.sec.form4 import Form4ParseError, parse_form4
from tests.support import fixture_bytes


def _parse(name: str):
    return parse_form4(fixture_bytes(f"sec/{name}"))


def test_director_buy_with_two_joint_owners():
    f = _parse("form4_buy_director_multi_owner.xml")
    assert f.document_type == "4" and not f.is_amendment
    assert f.issuer_cik == "0001980088" and f.symbol == "MNR"
    assert f.issuer_name == "MACH NATURAL RESOURCES LP"
    assert [o.cik for o in f.owners] == ["0001730172", "0001742941"]
    first = f.owners[0]
    assert first.name == "McMullen William Wallace"
    assert first.is_director and first.is_ten_percent_owner and not first.is_officer
    assert f.owners[1].is_ten_percent_owner and not f.owners[1].is_director
    rel = f.relationship  # union over joint owners
    assert rel.is_director and rel.is_ten_percent_owner and not rel.is_officer
    assert len(f.transactions) == 2  # the two holding rows are not transactions
    t0, t1 = f.transactions
    assert (t0.row_index, t0.code, t0.acquired_disposed) == (0, "P", "A")
    assert t0.transaction_date == date(2026, 11, 20)
    assert t0.shares == 12300 and t0.price == 8.16
    assert t0.shares_owned_after == 34424 and t0.direct_indirect == "D"
    assert t0.security_title == "Common Units"
    assert t0.is_10b5_1 is False  # aff10b5One=0
    assert (t1.row_index, t1.transaction_date, t1.price) == (1, date(2026, 11, 23), 7.91)
    assert f.skipped_rows == 0


def test_owner_group_member_buy_relationship_is_other():
    f = _parse("form4_buy_other_owner_group.xml")
    assert f.symbol == "MNTS" and len(f.owners) == 2
    rel = f.relationship
    assert rel.is_other and not (rel.is_director or rel.is_officer or rel.is_ten_percent_owner)
    assert [t.code for t in f.transactions] == ["P", "P"]
    assert f.transactions[0].direct_indirect == "I"


def test_amended_sale_under_10b5_1_plan():
    f = _parse("form4a_sale_10b5_1.xml")
    assert f.document_type == "4/A" and f.is_amendment
    assert f.symbol == "PB"
    assert f.relationship.is_director
    assert len(f.transactions) == 6
    assert {t.code for t in f.transactions} == {"S"}
    assert {t.acquired_disposed for t in f.transactions} == {"D"}
    assert all(t.is_10b5_1 is True for t in f.transactions)  # aff10b5One=true


def test_multirow_officer_mixed_codes_and_derivatives_ignored():
    f = _parse("form4_multirow_officer.xml")
    assert f.symbol == "AMZN"
    o = f.owners[0]
    assert o.is_officer and o.officer_title == "Vice President"
    assert [t.code for t in f.transactions] == ["M", "M", "S", "S", "S"]
    assert [t.row_index for t in f.transactions] == [0, 1, 2, 3, 4]
    assert f.transactions[0].price == 0.0  # option exercise at zero, not missing


def test_missing_and_footnote_only_prices_old_schema_footnote_plan():
    f = _parse("form4_derived_edge_cases.xml")
    assert f.symbol == "MNR"  # trimmed and upper-cased
    assert f.relationship.is_officer and f.owners[0].officer_title == "Chief Executive Officer"
    assert len(f.transactions) == 2 and f.skipped_rows == 1  # malformed row skipped, counted
    footnote_price, no_price = f.transactions
    assert footnote_price.price is None and footnote_price.shares == 12300
    assert footnote_price.is_10b5_1 is True  # stated only in a footnote
    assert no_price.price is None
    assert no_price.is_10b5_1 is None  # no aff10b5One element and no footnote: unknown
    assert no_price.row_index == 1


@pytest.mark.parametrize(
    "payload",
    [b"", b"<html><body>not xml", b"<?xml version='1.0'?><someOtherDoc/>"],
)
def test_non_ownership_documents_raise(payload):
    with pytest.raises(Form4ParseError):
        parse_form4(payload)


def test_symbol_none_placeholders_become_none():
    xml = fixture_bytes("sec/form4_buy_director_multi_owner.xml").decode().replace(
        "<issuerTradingSymbol>MNR</issuerTradingSymbol>", "<issuerTradingSymbol>NONE</issuerTradingSymbol>"
    )
    assert parse_form4(xml.encode()).symbol is None


def test_parse_error_is_bad_data():
    with pytest.raises(BadData):
        parse_form4("<someOtherDoc/>")


def test_document_type_declarations_are_refused():
    with pytest.raises(Form4ParseError):
        parse_form4(b"<!DOCTYPE x [<!ENTITY a 'b'>]><ownershipDocument/>")
