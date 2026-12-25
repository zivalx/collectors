"""Secret redaction."""

import pytest

from connectors.common.redact import redact


def test_redacts_query_string():
    assert "KEY123" not in redact("GET https://api.polygon.io/v2/x?apiKey=KEY123 failed")


def test_redacts_literal_secret_in_path():
    out = redact("https://v6.exchangerate-api.com/v6/KEY123/pair/USD/ILS", ["KEY123"])
    assert "KEY123" not in out and "<redacted>" in out


def test_redacts_userinfo_and_key_params():
    out = redact("postgres://u:p@h/db token=abc api_token=def")
    assert "u:p@" not in out and "abc" not in out and "def" not in out


def test_empty_secret_ignored():
    assert redact("plain text", ["", None]) == "plain text"


def test_accepts_non_string_values():
    assert "KEY123" not in redact(ValueError("apikey=KEY123"))


def test_literal_secret_holding_delimiters_is_masked_whole():
    assert "TAIL" not in redact("secret=HEAD&TAIL", ["HEAD&TAIL"])


def test_overlapping_secrets_leave_no_tail():
    assert "456" not in redact("/v6/KEY123456/pair", ["KEY123", "KEY123456"])


@pytest.mark.parametrize(
    "url",
    [
        "https://h.com/x?apiKey=AB@CDEF",
        "https://h.com/x?email=a@b.com&key=ZZ",
        "postgres://h.com/x?password=AB@CDEF",
    ],
)
def test_at_sign_in_query_does_not_leak(url):
    out = redact(url)
    assert out.endswith("://h.com/x?<redacted>")
    assert not any(part in out for part in ("AB", "CDEF", "ZZ"))


def test_at_sign_in_fragment_param_does_not_leak():
    out = redact("https://h.com/cb#access_token=AB@CDEF")
    assert "AB" not in out and "CDEF" not in out


@pytest.mark.parametrize("password", ["pa/ss", "pa@ss", "pa?ss", "pa#ss"])
def test_password_with_delimiters_is_masked(password):
    out = redact(f"postgres://user:{password}@host/db")
    assert "pa" not in out and "ss" not in out


def test_redacts_client_secret_and_refresh_token():
    out = redact("client_secret=abc&refresh_token=def")
    assert out == "client_secret=<redacted>&refresh_token=<redacted>"


def test_query_pattern_ignores_scheme_case():
    assert "ZZ" not in redact("HTTPS://h.com/x?key=ZZ")


def test_bare_string_secrets_is_one_secret():
    assert redact("path /v6/KEY123/pair", "KEY123") == "path /v6/<redacted>/pair"
