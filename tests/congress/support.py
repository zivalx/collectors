"""A chamber's SourceClient, built by `congress_http`, with test doubles."""

from connectors.common.breaker import BreakerPolicy, CircuitBreaker
from connectors.common.pacing import HostPacer
from connectors.common.status import InMemoryStatusStore
from connectors.congress.http import congress_http, user_agent
from tests.support import FakeClock, RecordingSleep, mock_transport


def make_http(chamber, handler, *, threshold=5, per_second=1.0):
    """The client, the requests it sends and its recorded sleeps."""
    clock = FakeClock()
    sleep = RecordingSleep(clock)
    seen = []

    def recording(request):
        seen.append(request)
        return handler(request)

    http = congress_http(
        chamber,
        user_agent=user_agent("Test Reader test@example.com"),
        per_second=per_second,
        transport=mock_transport(recording),
        sleep=sleep,
        rng=lambda: 0.0,
        clock_epoch=clock.epoch,
        pacer=HostPacer(clock=clock.monotonic),
        breaker=CircuitBreaker(
            f"congress_{chamber}",
            store=InMemoryStatusStore(),
            policy=BreakerPolicy(failure_threshold=threshold),
            now=clock.now,
        ),
    )
    return http, seen, sleep
