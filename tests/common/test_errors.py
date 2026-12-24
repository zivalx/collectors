"""Source error vocabulary."""

from datetime import datetime, timezone

from connectors.common.exceptions import (
    RETRYABLE,
    AuthenticationError,
    AuthFailed,
    BadData,
    Blocked,
    ConnectorError,
    DataFetchError,
    Incomplete,
    NotFound,
    RateLimited,
    RateLimitError,
    SourceCoolingDown,
    SourceDown,
    SourceError,
)


def test_new_errors_subclass_legacy_classes():
    assert issubclass(RateLimited, RateLimitError) and issubclass(RateLimited, ConnectorError)
    assert issubclass(AuthFailed, AuthenticationError)
    for cls in (Blocked, SourceDown, NotFound, BadData, Incomplete, SourceCoolingDown):
        assert issubclass(cls, DataFetchError) and issubclass(cls, SourceError)


def test_rate_limited_carries_retry_after_and_source():
    e = RateLimited("slow down", source="yahoo", status=429, retry_after=7.0)
    assert (e.retry_after, e.source, e.status) == (7.0, "yahoo", 429)
    assert str(e) == "slow down"


def test_trips_breaker_flags():
    assert RateLimited.trips_breaker and Blocked.trips_breaker and SourceDown.trips_breaker
    assert AuthFailed.trips_breaker and BadData.trips_breaker
    assert not NotFound.trips_breaker and not Incomplete.trips_breaker and not SourceCoolingDown.trips_breaker


def test_incomplete_counts():
    e = Incomplete("thin", got=3, required=450, source="wikipedia")
    assert (e.got, e.required) == (3, 450)
    assert (str(e), e.source) == ("thin", "wikipedia")


def test_cooling_down_names_source_and_until():
    until = datetime(2026, 12, 24, 12, 0, tzinfo=timezone.utc)
    e = SourceCoolingDown("yahoo", until)
    assert (e.source, e.until) == ("yahoo", until)
    assert "yahoo" in str(e) and until.isoformat() in str(e)
    assert str(SourceCoolingDown("yahoo", None)) == "yahoo is cooling down"


def test_retryable_is_exactly_rate_limited_and_source_down():
    assert RETRYABLE == (RateLimited, SourceDown)
