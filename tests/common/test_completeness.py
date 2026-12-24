import pytest

from connectors.common.completeness import expect
from connectors.common.exceptions import Incomplete


def test_empty_with_min_count_raises():
    with pytest.raises(Incomplete) as ei:
        expect([], min_count=1)
    assert (ei.value.got, ei.value.required) == (0, 1)


def test_fraction_gate():
    with pytest.raises(Incomplete):
        expect(list(range(89)), min_fraction_of=100, fraction=0.9)
    assert len(expect(list(range(90)), min_fraction_of=100, fraction=0.9)) == 90


def test_fraction_is_not_inflated_by_float_error():
    assert len(expect(list(range(7)), min_fraction_of=100, fraction=0.07)) == 7


def test_returns_rows_unchanged():
    rows = [1, 2]
    assert expect(rows, min_count=2) is rows


def test_error_names_source_and_what():
    with pytest.raises(Incomplete) as ei:
        expect([1], min_count=3, source="yf", what="bars")
    assert str(ei.value) == "yf: got 1 bars, required 3"
    assert ei.value.source == "yf"
