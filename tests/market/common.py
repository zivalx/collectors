"""Builds a market client on test doubles, keeping the connector's own HTTP settings."""

import traceback

import httpx

from connectors.common.breaker import CircuitBreaker
from connectors.common.pacing import HostPacer
from connectors.common.status import InMemoryStatusStore
from tests.support import FakeClock, RecordingSleep, fixture_json, mock_transport


def make(client_class, build_http, config, source, handler, **overrides):
    """The client, the requests it sent and its breaker."""
    clock = FakeClock()
    seen = []

    def recording(request):
        seen.append(request)
        return handler(request)

    breaker = CircuitBreaker(source, store=InMemoryStatusStore(), now=clock.now)
    http = build_http(
        config,
        transport=mock_transport(recording),
        sleep=RecordingSleep(clock),
        rng=lambda: 0.0,
        clock_epoch=clock.epoch,
        pacer=HostPacer(clock=clock.monotonic),
        breaker=breaker,
        **overrides,
    )
    return client_class(config, http=http), seen, breaker


def serve(body, status=200):
    return lambda request: httpx.Response(status, json=body)


def fixture(rel):
    return serve(fixture_json(rel))


def unreachable(request):
    """A transport failure that quotes the keyed URL, and the bare key too.

    The URL's query is masked by pattern; the bare key only if it is a secret.
    """
    raise httpx.ConnectError(f"cannot reach {request.url} (key KEY123)", request=request)


def assert_key_hidden(error):
    assert "KEY123" not in str(error)
    assert "KEY123" not in "".join(traceback.format_exception(error))
