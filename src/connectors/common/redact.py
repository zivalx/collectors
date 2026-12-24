"""Strip secrets from text before it reaches a log line or an exception message.

httpx exceptions embed the full request URL, and keyed providers put their key
in it, either in the query string or in the path.
"""

import re
from collections.abc import Iterable

_URL_QUERY = re.compile(r"(https?://[^\s?#'\"<>]+)\?[^\s#'\"<>]*")
_KEY_PARAM = re.compile(
    r"(?i)\b(token|api_?key|api_token|access_token|secret)=[^&\s'\"<>]+"
)
# Greedy up to the LAST "@" of the token: a password may itself hold "/" or "@".
_URL_USERINFO = re.compile(r"(?i)\b([a-z][a-z0-9+.-]*://)[^\s'\"<>]*@")
_REDACTED = "<redacted>"


def redact(value: object, secrets: Iterable[str] = ()) -> str:
    """`str(value)` with URL userinfo masked, and URL query strings, key-like
    params and the given literal secrets replaced by <redacted>."""
    text = str(value)
    # Literals first, longest first: a pattern below, or a shorter secret, could
    # otherwise mask only part of one and leave the rest behind.
    for secret in sorted(filter(None, secrets), key=len, reverse=True):
        text = text.replace(secret, _REDACTED)
    text = _URL_USERINFO.sub(r"\1***@", text)
    text = _URL_QUERY.sub(rf"\1?{_REDACTED}", text)
    return _KEY_PARAM.sub(rf"\1={_REDACTED}", text)
