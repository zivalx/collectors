"""Strip secrets from text before it reaches a log line or an exception message.

httpx exceptions embed the full request URL, and keyed providers put their key
in it, either in the query string or in the path.
"""

import re
from collections.abc import Iterable

_URL_QUERY = re.compile(
    r"(?i)\b([a-z][a-z0-9+.-]*://)([^\s?#'\"<>]+)\?([^\s#'\"<>]*)"
)
_KEY_PARAM = re.compile(
    r"(?i)\b(token|api_?key|api_token|access_token|refresh_token|client_secret|secret)"
    r"=[^&\s'\"<>]+"
)
# Greedy up to the LAST "@" of the token: a password may itself hold "/" or "@".
_URL_USERINFO = re.compile(r"(?i)\b([a-z][a-z0-9+.-]*://)[^\s'\"<>]*@")
_REDACTED = "<redacted>"


def _mask_query(match: re.Match[str]) -> str:
    scheme, location, query = match.groups()
    # "user:pa?ss@host": that "?" sits inside a password, not before a query.
    if "@" in query and ":" in location and "/" not in location:
        return f"{scheme}{_REDACTED}"
    return f"{scheme}{location}?{_REDACTED}"


def redact(value: object, secrets: Iterable[str] = ()) -> str:
    """`str(value)` with URL userinfo masked, and URL query strings, key-like
    params and the given literal secrets replaced by <redacted>."""
    text = str(value)
    if isinstance(secrets, str):
        secrets = (secrets,)
    # Literals first, longest first: a pattern below, or a shorter secret, could
    # otherwise mask only part of one and leave the rest behind.
    for secret in sorted(filter(None, secrets), key=len, reverse=True):
        text = text.replace(secret, _REDACTED)
    # Userinfo last: it runs up to an "@", so query and param values that hold
    # one must already be gone.
    text = _URL_QUERY.sub(_mask_query, text)
    text = _KEY_PARAM.sub(rf"\1={_REDACTED}", text)
    return _URL_USERINFO.sub(r"\1***@", text)
