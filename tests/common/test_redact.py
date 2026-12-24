"""Secret redaction."""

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
