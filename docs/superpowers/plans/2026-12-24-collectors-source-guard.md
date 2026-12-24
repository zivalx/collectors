# Collectors Source Guard (v0.2.0) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Give `connectors.common` a source guard: one error vocabulary, one guarded HTTP client, a circuit breaker per source, a completeness check and status snapshots. Port every outside source used by Navigator, trender and the Arctic Shift scripts into connectors that use it. Fix the existing connectors whose retries never run. Release v0.2.0.

**Architecture:** Every outbound read goes through `SourceClient` (async httpx). A call first passes the source's `CircuitBreaker`, then waits its turn at the per-host `HostPacer`. The response is then classified into the error vocabulary, and only `RateLimited`/`SourceDown` are retried. Non-HTTP sources (yfinance, edgartools, SDKs) use `guarded()`, which applies the same breaker and error mapping. New connectors are `connectors/<source>/{__init__,client,models}.py` and return typed records or raise typed errors. They have no Collector/Result wrapper. Breaker state lives behind an async `StatusStore`, so each app can plug in a DB store.

**Tech Stack:** Python ≥3.10, httpx (async), pydantic v2, pytest + pytest-asyncio (`asyncio_mode=auto`), and `httpx.MockTransport` for recorded responses (no new test dependency). Optional extras: yfinance+pandas, edgartools, pypdf.

**Spec:** `docs/superpowers/specs/2026-12-24-shared-source-layer-design.md`. This plan covers "Order of work" step 1 only.

## Global Constraints

- **Scope:** only this repo (`/Users/ziv.a/repos_/_wt/collectors-source-layer`). No changes to apps or to `_local-stack`. Provider fallback order stays in the apps.
- **No live network in any new or modified test.** Every HTTP test uses `httpx.MockTransport` with recorded or constructed responses. Existing env-gated live tests stay as they are.
- **Never read or print `.env` files.** Test credentials are literal fakes such as `"KEY123"`.
- **Python floor:** `requires-python = ">=3.10"`. Do not use `datetime.UTC`, `typing.Self`, `enum.StrEnum`, `except*` or `tomllib`. Write `timezone.utc` when porting trender code. Develop in a Python 3.11 venv.
- **Runtime dependencies stay** `pydantic`, `tenacity`, `httpx`. New optional extras only: `yahoo-bulk = ["yfinance>=0.2.66", "pandas>=2.0.0"]`, `sec = ["edgartools>=3.0.0"]`, `congress = ["pypdf>=5.0"]`. Import them lazily. A missing extra raises `InvalidConfigError("install connectors[<extra>]")`.
- **Compatibility:** the legacy exception classes (`ConnectorError`, `RateLimitError`, `DataFetchError`, `AuthenticationError`, `InvalidConfigError`) keep working. The new classes subclass them. Existing collectors keep their public signatures and `status`/`error` result shape; new keyword arguments are optional.
- **Records:** pydantic v2 models with `model_config = ConfigDict(frozen=True)` (the repo convention). Ported trender parsers keep their frozen dataclasses unchanged.
- **Secrets** (API keys, tokens, client secrets, keys in URL paths) never appear in an exception message, a log line or an exception's printed context.
- **Logging:** stdlib `logging.getLogger(__name__)`. Log lines name the source, host, status and attempt, never a full URL with its query.
- **Run tests with** `.venv/bin/pytest`. pyproject `addopts` already adds `-v --cov`.
- **Every commit message ends with** a blank line and then `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`. Commit on branch `design/shared-source-layer`. Do not push and do not tag; the controller does that.

## Review Focus

1. **A Retry-After that is an HTTP-date, or longer than the retry budget (e.g. 3600 s).** Expected: no long sleep. `RateLimited(retry_after≈3600)` is raised at once, the breaker cool-down is at least the Retry-After, and the host pause is capped at 300 s. Pinned by Task 2 `test_parse_retry_after_http_date` and Task 4 `test_long_retry_after_raises_at_once_and_sets_cooldown`.
2. **The pacer and breaker used from different event loops or threads** (Navigator's `asyncio.to_thread`, scripts calling `asyncio.run` per run). Expected: no "bound to a different event loop" errors. Pinned by Task 2 `test_pacer_works_across_event_loops` and Task 3 `test_breaker_works_across_event_loops`.
3. **A StatusStore that is down or raises (DB outage).** Expected: the source call still returns or raises its own result, and the store failure is only logged. Pinned by Task 3 `test_store_failure_does_not_break_call`.
4. **Secrets leaking through exception chaining or `logger.exception`.** Expected: the formatted traceback has no key. Pinned by Task 4 `test_formatted_traceback_has_no_secret`.
5. **A Yahoo batch where some symbols fail or carry a null or zero price.** Expected: they show up in `QuoteBatch.failures`, and no 0 price is ever returned. Pinned by Task 5 `test_get_quotes_reports_failures_and_never_zero`.

---

### Task 1: Dev environment, error vocabulary, redaction

**Files:**
- Modify: `src/connectors/common/exceptions.py`
- Create: `src/connectors/common/redact.py`
- Test: `tests/common/test_errors.py`, `tests/common/test_redact.py`

**Interfaces:**
- Produces, in `connectors.common.exceptions`:
  - `class SourceError(ConnectorError)` with class attribute `trips_breaker: ClassVar[bool] = True` and `__init__(self, message: str = "", *, source: str | None = None, status: int | None = None, retry_after: float | None = None)`. Attributes: `.source`, `.status`, `.retry_after`.
  - `RateLimited(SourceError, RateLimitError)`, `Blocked(SourceError, DataFetchError)`, `SourceDown(SourceError, DataFetchError)`, `AuthFailed(SourceError, AuthenticationError)`, `BadData(SourceError, DataFetchError)`.
  - `NotFound(SourceError, DataFetchError)` with `trips_breaker = False`.
  - `Incomplete(SourceError, DataFetchError)` with `trips_breaker = False` and `__init__(self, message: str = "", *, got: int, required: int, source: str | None = None)`.
  - `SourceCoolingDown(SourceError, DataFetchError)` with `trips_breaker = False` and `__init__(self, source: str, until: datetime | None)`. Attribute `.until`.
  - `RETRYABLE: tuple[type[SourceError], ...] = (RateLimited, SourceDown)`.
- Produces `connectors.common.redact.redact(value: object, secrets: Iterable[str] = ()) -> str`. It masks URL userinfo, replaces URL query strings with `?<redacted>`, replaces `token|api_?key|api_token|access_token|apikey|secret=...` values with `<redacted>`, and replaces each non-empty literal secret (anywhere, including URL paths) with `<redacted>`. Port the regexes from Navigator `app/services/log_redaction.py` and drop the SQL part.

- [ ] **Step 1: Create the venv and record the baseline**

Run: `cd /Users/ziv.a/repos_/_wt/collectors-source-layer && python3.11 -m venv .venv && .venv/bin/pip install -e '.[dev,reddit,telegram,pytrends]' yt-dlp youtube-transcript-api 'pypdf>=5.0'`

Then run: `.venv/bin/pytest -m "not integration" -q`

Expected: it completes. Write the pass/fail/skip counts into the task report. Tests that need credentials skip. `tests/gnews/test_gnews.py::...::test_error_handling_invalid_key` makes a live call and may fail offline; Task 11 replaces it. Fix nothing else here.

- [ ] **Step 2: Write the failing tests**

```python
# tests/common/test_errors.py
def test_new_errors_subclass_legacy_classes():
    assert issubclass(RateLimited, RateLimitError) and issubclass(RateLimited, ConnectorError)
    assert issubclass(AuthFailed, AuthenticationError)
    for cls in (Blocked, SourceDown, NotFound, BadData, Incomplete, SourceCoolingDown):
        assert issubclass(cls, DataFetchError) and issubclass(cls, SourceError)

def test_rate_limited_carries_retry_after_and_source():
    e = RateLimited("slow down", source="yahoo", status=429, retry_after=7.0)
    assert (e.retry_after, e.source, e.status) == (7.0, "yahoo", 429)

def test_trips_breaker_flags():
    assert RateLimited.trips_breaker and Blocked.trips_breaker and SourceDown.trips_breaker
    assert AuthFailed.trips_breaker and BadData.trips_breaker
    assert not NotFound.trips_breaker and not Incomplete.trips_breaker and not SourceCoolingDown.trips_breaker

def test_incomplete_counts():
    e = Incomplete("thin", got=3, required=450, source="wikipedia")
    assert (e.got, e.required) == (3, 450)

def test_retryable_is_exactly_rate_limited_and_source_down():
    assert RETRYABLE == (RateLimited, SourceDown)

# tests/common/test_redact.py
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
```

- [ ] **Step 3: Run the tests to verify they fail**

Run: `.venv/bin/pytest tests/common/test_errors.py tests/common/test_redact.py -q`

Expected: FAIL with ImportError (`RateLimited`, `redact`).

- [ ] **Step 4: Implement the classes in `exceptions.py` and `redact()` in `redact.py`**

`str(exc)` is the message as given; callers pass messages that are already redacted.

- [ ] **Step 5: Run the tests to verify they pass**

Run: `.venv/bin/pytest tests/common -q`

Expected: PASS.

- [ ] **Step 6: Commit**

```bash
git add src/connectors/common/exceptions.py src/connectors/common/redact.py tests/common/test_errors.py tests/common/test_redact.py
git commit -m "feat(common): source error vocabulary and secret redaction" -m "Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>"
```

---

### Task 2: Per-host pacing and response classification

**Files:**
- Create: `src/connectors/common/pacing.py`, `src/connectors/common/classify.py`, `tests/support.py`
- Modify: `tests/conftest.py` (adds an autouse registry reset in Task 3; nothing here)
- Test: `tests/common/test_pacing.py`, `tests/common/test_classify.py`

**Interfaces:**
- Consumes: Task 1 errors and `redact`.
- Produces `connectors.common.pacing`:
  - `MAX_PAUSE = 300.0`
  - `class HostPacer:`
    - `__init__(self, clock: Callable[[], float] = time.monotonic)`
    - `set_rate(self, host: str, per_second: float) -> None`. If a rate is already set, the lower one wins. `per_second <= 0` raises `ValueError`.
    - `async acquire(self, host: str, sleep: Callable[[float], Awaitable[None]]) -> None`. A host with no rate returns at once.
    - `pause(self, host: str, seconds: float) -> None`. Capped at `MAX_PAUSE`; it never shortens an existing pause.
  - The pacer uses a `threading.Lock`, never an asyncio primitive, so it works across event loops and threads. Algorithm (it books a slot only when the slot is free, so a pause that arrives during a sleep is honoured):

    ```python
    async def acquire(self, host, sleep):
        while True:
            with self._lock:
                now = self._clock()
                ready_at = max(self._next_at.get(host, now), self._paused_until.get(host, now))
                if now >= ready_at:
                    self._next_at[host] = now + self._interval.get(host, 0.0)
                    return
                wait = ready_at - now
            await sleep(wait)
    ```

- Produces `connectors.common.classify`:
  - `CHALLENGE_MARKERS: tuple[str, ...] = ("cf-chl-", "challenge-platform", "<title>just a moment...</title>", "attention required! | cloudflare", "errors.edgesuite.net", "<title>access denied</title>")`. Matched case-insensitively on `text/html` bodies.
  - `parse_retry_after(headers: httpx.Headers, *, now_epoch: float) -> float | None`. `Retry-After` may be delta-seconds or an HTTP-date. Otherwise it reads the first of `x-ratelimit-reset`, `x-rate-limit-reset` or `ratelimit-reset`: a value above `1e9` is an epoch (subtract `now_epoch`), anything else is delta seconds. Negative results clamp to 0.0; unparseable gives None.
  - `error_for_response(response: httpx.Response, *, source: str, status_map: Mapping[int, type[SourceError]] | None = None, expect_json: bool = False, secrets: Sequence[str] = (), now_epoch: float | None = None) -> SourceError | None`. The `status_map` override is checked first. Otherwise:
    - 2xx and 304 return None, except that a `text/html` body with a challenge marker gives `Blocked`, and `expect_json` with a non-JSON body gives `BadData`.
    - 401 → `AuthFailed`.
    - 403, 418 and 451 → `Blocked`.
    - 404 and 410 → `NotFound`.
    - 408 → `SourceDown`.
    - 429 → `RateLimited`.
    - 500–599 (including 520–530) → `SourceDown`.
    - Other 4xx → `BadData`.
    - Leftover 3xx → `Blocked`.

    Every error carries `status` and `retry_after=parse_retry_after(...)`. The message is `f"{source}: HTTP {status} from {host}{path}"`, passed through `redact(..., secrets)`.
  - `error_for_exception(exc: BaseException, *, source: str, secrets: Sequence[str] = ()) -> SourceError | None`. `httpx.TooManyRedirects` → `Blocked("redirect loop")`. `httpx.TimeoutException` and `asyncio.TimeoutError` → `SourceDown("timeout")`. `httpx.TransportError`, `ConnectionError` and `OSError` → `SourceDown`. A `SourceError` is returned unchanged. Anything else gives None.
- Produces `tests/support.py`:
  - `class FakeClock` with `__init__(start: float = 1000.0, wall: datetime = datetime(2026, 12, 24, 12, tzinfo=timezone.utc))` and methods `monotonic() -> float`, `now() -> datetime`, `epoch() -> float`, `advance(seconds: float) -> None`. `advance` moves the monotonic and wall clocks together.
  - `class RecordingSleep` with `__init__(clock: FakeClock)`, an `async __call__(seconds)` that appends to `.calls` and advances the clock.
  - `def mock_transport(handler: Callable[[httpx.Request], httpx.Response]) -> httpx.MockTransport`.
  - `def fixture_bytes(rel: str) -> bytes` and `def fixture_json(rel: str) -> Any`, reading `tests/fixtures/<rel>`.

- [ ] **Step 1: Write the failing tests**

```python
# tests/common/test_pacing.py
async def test_two_per_second_spaces_calls():
    clock = FakeClock(); sleep = RecordingSleep(clock); p = HostPacer(clock=clock.monotonic)
    p.set_rate("h", 2.0)
    for _ in range(5): await p.acquire("h", sleep)
    assert clock.monotonic() - 1000.0 == pytest.approx(2.0)

async def test_unpaced_host_never_sleeps():
    clock = FakeClock(); sleep = RecordingSleep(clock); p = HostPacer(clock=clock.monotonic)
    await p.acquire("other", sleep); assert sleep.calls == []

async def test_lower_rate_wins():
    p = HostPacer(); p.set_rate("h", 5.0); p.set_rate("h", 1.0); p.set_rate("h", 3.0)
    assert p._interval["h"] == pytest.approx(1.0)

async def test_pause_during_sleep_is_not_lost():
    clock = FakeClock(); p = HostPacer(clock=clock.monotonic); p.set_rate("h", 1.0)
    async def sleep(s):  # a pause lands while the waiter sleeps
        p.pause("h", 10.0); clock.advance(s)
    await p.acquire("h", sleep); await p.acquire("h", sleep)
    assert clock.monotonic() - 1000.0 >= 10.0

def test_pause_capped_at_max_pause():
    clock = FakeClock(); p = HostPacer(clock=clock.monotonic); p.pause("h", 99999)
    assert p._paused_until["h"] - clock.monotonic() == MAX_PAUSE

def test_pacer_works_across_event_loops():
    p = HostPacer(); p.set_rate("h", 1000.0)
    asyncio.run(p.acquire("h", asyncio.sleep)); asyncio.run(p.acquire("h", asyncio.sleep))  # no RuntimeError

# tests/common/test_classify.py
def _resp(status, *, headers=None, text="", ctype="application/json", url="https://api.x.io/p?apiKey=KEY123"):
    return httpx.Response(status, headers={"content-type": ctype, **(headers or {})}, text=text, request=httpx.Request("GET", url))

@pytest.mark.parametrize("status,cls", [(401, AuthFailed), (403, Blocked), (418, Blocked), (404, NotFound),
    (408, SourceDown), (429, RateLimited), (500, SourceDown), (503, SourceDown), (530, SourceDown), (400, BadData)])
def test_status_classes(status, cls):
    assert isinstance(error_for_response(_resp(status), source="x"), cls)

def test_530_is_source_down():
    e = error_for_response(_resp(530), source="arctic_shift"); assert isinstance(e, SourceDown) and e.status == 530

def test_status_map_overrides():
    assert isinstance(error_for_response(_resp(422), source="a", status_map={422: RateLimited}), RateLimited)

def test_challenge_page_200_is_blocked():
    r = _resp(200, text="<html><title>Just a moment...</title>", ctype="text/html")
    assert isinstance(error_for_response(r, source="x"), Blocked)

def test_html_when_json_expected_is_bad_data():
    assert isinstance(error_for_response(_resp(200, text="<html>hi</html>", ctype="text/html"), source="x", expect_json=True), BadData)

def test_ok_and_304_are_none():
    assert error_for_response(_resp(200, text="{}"), source="x") is None
    assert error_for_response(_resp(304), source="x") is None

def test_message_has_no_secret():
    assert "KEY123" not in str(error_for_response(_resp(500), source="x", secrets=["KEY123"]))

def test_parse_retry_after_seconds_and_reset_headers():
    assert parse_retry_after(httpx.Headers({"Retry-After": "7"}), now_epoch=0) == 7.0
    assert parse_retry_after(httpx.Headers({"x-ratelimit-reset": "5"}), now_epoch=0) == 5.0
    assert parse_retry_after(httpx.Headers({"x-rate-limit-reset": "1766577630"}), now_epoch=1766577600) == 30.0
    assert parse_retry_after(httpx.Headers({}), now_epoch=0) is None

def test_parse_retry_after_http_date():
    h = httpx.Headers({"Retry-After": "Wed, 24 Dec 2026 13:00:00 GMT"})
    assert parse_retry_after(h, now_epoch=datetime(2026, 12, 24, 12, tzinfo=timezone.utc).timestamp()) == 3600.0

def test_exceptions_mapped():
    req = httpx.Request("GET", "https://h/x")
    assert isinstance(error_for_exception(httpx.TooManyRedirects("loop", request=req), source="x"), Blocked)
    assert isinstance(error_for_exception(httpx.ReadTimeout("t", request=req), source="x"), SourceDown)
    assert isinstance(error_for_exception(httpx.ConnectError("c", request=req), source="x"), SourceDown)
    assert error_for_exception(ValueError("bug"), source="x") is None
```

- [ ] **Step 2: Run the tests to verify they fail**

Run: `.venv/bin/pytest tests/common/test_pacing.py tests/common/test_classify.py -q`

Expected: FAIL with ImportError.

- [ ] **Step 3: Implement `HostPacer`, `parse_retry_after`, `error_for_response`, `error_for_exception` and `tests/support.py`**

- [ ] **Step 4: Run the tests to verify they pass**

Run: `.venv/bin/pytest tests/common -q`

Expected: PASS.

- [ ] **Step 5: Commit**

Run `git add src/connectors/common/pacing.py src/connectors/common/classify.py tests/support.py tests/common/test_pacing.py tests/common/test_classify.py`, then commit with message `feat(common): per-host pacing and response classification` plus the trailer.

---

### Task 3: Source status, StatusStore, CircuitBreaker, registry, `guarded()`, `expect()`

**Files:**
- Create: `src/connectors/common/status.py`, `src/connectors/common/breaker.py`, `src/connectors/common/guard.py`, `src/connectors/common/completeness.py`
- Modify: `tests/conftest.py` (autouse fixture `_fresh_guard` that calls `guard.reset_registry()` before and after each test)
- Test: `tests/common/test_status.py`, `tests/common/test_breaker.py`, `tests/common/test_completeness.py`, `tests/common/test_guarded.py`

**Interfaces:**
- Consumes: Task 1 errors and `redact`; Task 2 `error_for_exception` and `HostPacer`.
- Produces `connectors.common.status`:
  - `class SourceState(str, Enum)` with `OK = "ok"`, `COOLING_DOWN = "cooling_down"`, `DOWN = "down"`.
  - `@dataclass(frozen=True) class SourceStatus` with fields:
    - `source: str`
    - `state: SourceState = SourceState.OK`
    - `last_success_at: datetime | None = None`
    - `last_failure_class: str | None = None`
    - `last_failure_at: datetime | None = None`
    - `last_error: str | None = None` (redacted, at most 300 characters)
    - `consecutive_failures: int = 0`
    - `cooldown_until: datetime | None = None`
  - `SourceStatus` methods:
    - `refreshed(self, now: datetime) -> SourceStatus` recomputes the state: COOLING_DOWN if `cooldown_until` is later than now; else DOWN if `consecutive_failures > 0`; else OK.
    - `to_dict(self) -> dict[str, Any]` uses ISO strings and the state's value.
    - `@classmethod from_dict(cls, data: Mapping[str, Any]) -> SourceStatus`.
  - `class StatusStore(Protocol)` with `async def load(self, source: str) -> SourceStatus | None`, `async def save(self, status: SourceStatus) -> None` and `async def load_all(self) -> list[SourceStatus]`.
  - `class InMemoryStatusStore` implements the protocol.
  - `class JsonFileStatusStore(path: str | os.PathLike)` implements the protocol with one JSON object `{source: to_dict()}`, written atomically to a tmp file and then `os.replace`. A missing file means empty. It exists for the local scripts.
- Produces `connectors.common.breaker`:
  - `@dataclass(frozen=True) class BreakerPolicy` with `failure_threshold: int = 5`, `base_cooldown: float = 60.0`, `factor: float = 2.0`, `max_cooldown: float = 6 * 3600.0`, `persist_success_every: float = 60.0`, `refresh_every: float = 30.0`.
  - Cool-down rule: when `consecutive_failures >= failure_threshold`, set `cooldown_until = now + min(max(base * factor ** (consecutive_failures - failure_threshold), retry_after or 0), max_cooldown)`.
  - `class CircuitBreaker` with `__init__(self, source: str, *, store: StatusStore, policy: BreakerPolicy = BreakerPolicy(), now: Callable[[], datetime] = <utc now>)`. Methods:
    - `async before_call(self) -> bool` raises `SourceCoolingDown` with no network call, and returns True when this call is the half-open probe. Only one probe can be in flight per process; the flag is guarded by a `threading.Lock`.
    - `async record_success(self) -> None`
    - `async record_failure(self, error: BaseException) -> None`. A `NotFound` counts as success. Classes with `trips_breaker=False`, and non-vocabulary exceptions, update `last_failure_*` but not the count.
    - `async run(self, fn: Callable[[], Awaitable[T]]) -> T` does before_call, then fn, then records the outcome, and always releases the probe flag.
    - `async status(self) -> SourceStatus` returns a refreshed copy.
  - State is loaded from the store on the first call and re-read once `refresh_every` has passed. Successes are persisted only when they change state or `persist_success_every` has passed. Any store exception is logged as a warning and swallowed.
- Produces `connectors.common.guard`:
  - `configure(*, store: StatusStore | None = None, policy: BreakerPolicy | None = None, now: Callable[[], datetime] | None = None) -> None`
  - `breaker_for(source: str) -> CircuitBreaker`
  - `default_pacer() -> HostPacer`
  - `async source_statuses() -> list[SourceStatus]` returns every source in the store plus the registry, refreshed and sorted by name.
  - `reset_registry() -> None`
  - `async guarded(source: str, call: Callable[[], Awaitable[T]], *, classify: Callable[[BaseException], SourceError | None] | None = None, secrets: Sequence[str] = ()) -> T` runs `call` under the source's breaker. A foreign exception is mapped through `classify`, then `error_for_exception`. A mapped error is raised `from None`; an unmapped one is re-raised unchanged.
- Produces `connectors.common.completeness.expect(rows: Sequence[T], *, min_count: int | None = None, min_fraction_of: int | None = None, fraction: float = 0.9, source: str | None = None, what: str = "rows") -> Sequence[T]`. It returns `rows` unchanged, or raises `Incomplete(got=len(rows), required=...)` where `required = max(min_count or 0, ceil(fraction * min_fraction_of))`.

- [ ] **Step 1: Write the failing tests**

Each test builds `clock = FakeClock()` and a breaker with `policy=BreakerPolicy(failure_threshold=3)` unless noted.

```python
# tests/common/test_breaker.py
async def test_opens_after_threshold_and_refuses_without_call():
    b = CircuitBreaker("s", store=InMemoryStatusStore(), policy=BreakerPolicy(failure_threshold=3), now=clock.now)
    calls = 0
    async def boom():
        nonlocal calls; calls += 1; raise SourceDown("x")
    for _ in range(3):
        with pytest.raises(SourceDown): await b.run(boom)
    with pytest.raises(SourceCoolingDown) as ei: await b.run(boom)
    assert calls == 3 and ei.value.until == clock.now() + timedelta(seconds=60)
    assert (await b.status()).state is SourceState.COOLING_DOWN

async def test_half_open_single_probe_success_closes():  # after cooldown, one call goes through
    ...; clock.advance(61); assert await b.run(ok) == "ok"
    s = await b.status(); assert s.state is SourceState.OK and s.consecutive_failures == 0 and s.cooldown_until is None

async def test_failed_probe_doubles_cooldown():
    ...; clock.advance(61)
    with pytest.raises(SourceDown): await b.run(boom)
    assert (await b.status()).cooldown_until == clock.now() + timedelta(seconds=120)

async def test_cooldown_capped_at_six_hours():  # 12 consecutive failures, threshold 3
    assert (await b.status()).cooldown_until - clock.now() == timedelta(hours=6)

async def test_only_one_probe_in_flight():
    # Two concurrent calls after the cooldown: the probe blocks on an asyncio.Event; the second raises SourceCoolingDown.
    assert calls_during_probe == 1

async def test_retry_after_extends_cooldown():  # third failure is RateLimited(retry_after=900)
    assert (await b.status()).cooldown_until == clock.now() + timedelta(seconds=900)

async def test_not_found_counts_as_success():
    with pytest.raises(NotFound): await b.run(not_found)
    s = await b.status(); assert s.consecutive_failures == 0 and s.last_success_at == clock.now()

async def test_incomplete_recorded_but_does_not_trip():  # 5 Incomplete with threshold 3
    s = await b.status(); assert s.state is SourceState.OK and s.last_failure_class == "Incomplete"

async def test_state_survives_restart_via_store():
    store = InMemoryStatusStore(); ...  # trip b1
    b2 = CircuitBreaker("s", store=store, policy=..., now=clock.now)
    with pytest.raises(SourceCoolingDown): await b2.run(should_not_run)

async def test_store_failure_does_not_break_call(caplog):
    class Broken:
        async def load(self, s): raise RuntimeError("db down")
        async def save(self, st): raise RuntimeError("db down")
        async def load_all(self): raise RuntimeError("db down")
    b = CircuitBreaker("s", store=Broken(), now=clock.now)
    assert await b.run(ok) == "ok"; assert "db down" in caplog.text

def test_breaker_works_across_event_loops():
    b = CircuitBreaker("s", store=InMemoryStatusStore())
    asyncio.run(b.run(ok)); asyncio.run(b.run(ok))  # no RuntimeError

# tests/common/test_status.py
async def test_snapshot_fields_after_failure():  # SourceDown("HTTP 530")
    s = await b.status()
    assert (s.source, s.last_failure_class, s.last_failure_at, s.consecutive_failures) == ("s", "SourceDown", clock.now(), 1)
    assert s.state is SourceState.DOWN

def test_status_round_trips_dict():
    s = SourceStatus("s", SourceState.COOLING_DOWN, consecutive_failures=4, cooldown_until=clock.now())
    assert SourceStatus.from_dict(s.to_dict()) == s

async def test_json_file_store_round_trip(tmp_path):
    st = JsonFileStatusStore(tmp_path / "status.json"); await st.save(SourceStatus("a")); await st.save(SourceStatus("b"))
    assert [x.source for x in await JsonFileStatusStore(tmp_path / "status.json").load_all()] == ["a", "b"]

async def test_source_statuses_lists_registry_sources():
    guard.configure(store=InMemoryStatusStore()); await guard.breaker_for("yahoo").run(ok)
    assert [s.source for s in await guard.source_statuses()] == ["yahoo"]

# tests/common/test_completeness.py
def test_empty_with_min_count_raises():
    with pytest.raises(Incomplete) as ei: expect([], min_count=1)
    assert (ei.value.got, ei.value.required) == (0, 1)

def test_fraction_gate():
    with pytest.raises(Incomplete): expect(list(range(89)), min_fraction_of=100, fraction=0.9)
    assert len(expect(list(range(90)), min_fraction_of=100, fraction=0.9)) == 90

def test_returns_rows_unchanged():
    rows = [1, 2]; assert expect(rows, min_count=2) is rows

# tests/common/test_guarded.py
async def test_guarded_maps_foreign_errors_and_trips():
    guard.configure(store=InMemoryStatusStore(), policy=BreakerPolicy(failure_threshold=1), now=clock.now)
    async def call(): raise ConnectionError("reset")
    with pytest.raises(SourceDown): await guarded("yf", call)
    with pytest.raises(SourceCoolingDown): await guarded("yf", call)

async def test_guarded_custom_classify():
    with pytest.raises(RateLimited): await guarded("yf", raises_yf_rate_limit, classify=lambda e: RateLimited(str(e)))

async def test_guarded_reraises_unmapped_bug():
    with pytest.raises(TypeError): await guarded("yf", raises_type_error)
```

- [ ] **Step 2: Run the tests to verify they fail**

Run: `.venv/bin/pytest tests/common -q`

Expected: the new tests FAIL with ImportError.

- [ ] **Step 3: Implement `status.py`, `breaker.py`, `guard.py` and `completeness.py`, then add the autouse `_fresh_guard` fixture to `tests/conftest.py`**

- [ ] **Step 4: Run the tests to verify they pass**

Run: `.venv/bin/pytest tests/common -q`

Expected: PASS.

- [ ] **Step 5: Commit**

Commit message: `feat(common): circuit breaker, status store, completeness check`, plus the trailer.

---

### Task 4: `SourceClient`, `with_retry` fix, package exports

**Files:**
- Create: `src/connectors/common/source_client.py`
- Modify: `src/connectors/common/http.py` (`with_retry`), `src/connectors/common/__init__.py`, `src/connectors/__init__.py` (export the new names)
- Test: `tests/common/test_source_client.py`, `tests/common/test_with_retry.py`

**Interfaces:**
- Consumes: Tasks 1–3.
- Produces `connectors.common.source_client`:
  - `@dataclass(frozen=True) class RetryPolicy` with `max_attempts: int = 3`, `base_delay: float = 1.0`, `max_delay: float = 30.0`, `jitter: float = 0.2`, `max_retry_after: float = 120.0`.
  - Backoff for attempt n is `min(base_delay * 2 ** (n - 1), max_delay) * (1 + jitter * (2 * rng() - 1))`.
  - A Retry-After wait is `retry_after * (1 + jitter * rng())`, never shorter than the Retry-After itself.
  - A Retry-After above `max_retry_after` means: pause the host (`min(retry_after, MAX_PAUSE)`), record the failure, and raise at once.
  - On every `RateLimited` the host is also paused for the wait, so other callers back off too.
  - `class SourceClient` constructor:

    ```python
    def __init__(self, source: str, *, headers: Mapping[str, str] | None = None, timeout: float = 30.0,
                 per_second: float | None = None, retry: RetryPolicy = RetryPolicy(),
                 status_map: Mapping[int, type[SourceError]] | None = None, secrets: Sequence[str] = (),
                 follow_redirects: bool = True, max_redirects: int = 10,
                 breaker: CircuitBreaker | None = None, pacer: HostPacer | None = None,
                 transport: httpx.AsyncBaseTransport | None = None,
                 sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
                 rng: Callable[[], float] = random.random, clock_epoch: Callable[[], float] = time.time) -> None
    ```

  - Methods:
    - `async request(self, method: str, url: str, *, params: Mapping[str, Any] | None = None, headers: Mapping[str, str] | None = None, data: Mapping[str, Any] | None = None, content: bytes | None = None, pass_statuses: Collection[int] = (), expect_json: bool = False) -> httpx.Response`
    - `async get(self, url: str, **kw) -> httpx.Response` and `async post(self, url: str, **kw) -> httpx.Response`
    - `async get_json(self, url: str, **kw) -> Any`, which raises `BadData` on invalid JSON.
    - `cookies -> httpx.Cookies` (property), `async aclose()`, and async context manager support.
  - Defaults: `breaker = guard.breaker_for(source)` and `pacer = guard.default_pacer()`. When `per_second` is set, it calls `pacer.set_rate(host, per_second)` the first time it sees each host.
  - Flow: the whole retry loop runs inside `breaker.run`, which yields one outcome per logical call. Each attempt does `pacer.acquire(host)` and then `httpx` `request`. A status in `pass_statuses` is returned as-is and counts as a success. Every raised error is built `from None`.
  - Logging: one INFO line per attempt, `"source_request source=%s host=%s status=%s attempt=%d"`.
- Changes `connectors.common.http.with_retry`: same signature, now retrying on `(RateLimited, SourceDown, httpx.TransportError, asyncio.TimeoutError)` only.
- `connectors.common` and `connectors` now export `SourceError`, `RateLimited`, `Blocked`, `SourceDown`, `NotFound`, `AuthFailed`, `BadData`, `Incomplete`, `SourceCoolingDown`, `SourceClient`, `RetryPolicy`, `CircuitBreaker`, `BreakerPolicy`, `StatusStore`, `InMemoryStatusStore`, `JsonFileStatusStore`, `SourceStatus`, `SourceState`, `expect`, `guarded`, `configure`, `source_statuses`.

- [ ] **Step 1: Write the failing tests**

The helper `make(handler, **kw)` builds `SourceClient("t", transport=mock_transport(handler), sleep=RecordingSleep(clock), rng=lambda: 0.0, clock_epoch=clock.epoch, pacer=HostPacer(clock=clock.monotonic), breaker=CircuitBreaker("t", store=InMemoryStatusStore(), now=clock.now), **kw)`.

```python
async def test_retries_source_down_then_succeeds():  # 503, 503, 200
    r = await c.get("https://h/x"); assert r.status_code == 200 and len(seen) == 3
    assert sleep.calls == [pytest.approx(0.8), pytest.approx(1.6)]  # rng=0 -> -20% jitter

async def test_no_retry_on_blocked_auth_notfound_baddata():  # one test per status 403/401/404/400
    with pytest.raises(Blocked): await c.get("https://h/x")
    assert len(seen) == 1 and sleep.calls == []

async def test_retry_after_honoured():  # 429 Retry-After: 7, then 200
    await c.get("https://h/x"); assert sleep.calls[0] == 7.0

async def test_x_ratelimit_reset_honoured():  # 429 x-ratelimit-reset: 5, then 200
    await c.get("https://h/x"); assert sleep.calls[0] == 5.0

async def test_rate_limited_pauses_host_for_other_callers():
    # After a 429 with Retry-After 7 then a 200, the pacer's paused_until for "h" is >= now + 7 at the time of the 429.
    ...

async def test_long_retry_after_raises_at_once_and_sets_cooldown():  # Retry-After: 3600, breaker threshold=1
    with pytest.raises(RateLimited) as ei: await c.get("https://h/x")
    assert ei.value.retry_after == 3600 and sleep.calls == [] and len(seen) == 1
    assert (await c._breaker.status()).cooldown_until >= clock.now() + timedelta(seconds=3600)

async def test_530_is_source_down_and_retried_then_raises():
    with pytest.raises(SourceDown) as ei: await c.get("https://h/x")
    assert ei.value.status == 530 and len(seen) == 3

async def test_redirect_loop_is_blocked():  # /a -> 302 /b, /b -> 302 /a
    with pytest.raises(Blocked, match="redirect loop"): await c.get("https://h/a")
    assert len(seen) <= 11

async def test_challenge_page_is_blocked_not_retried():
    ...

async def test_transport_error_retried():  # ConnectError, then 200
    ...

async def test_breaker_refuses_without_network_call():  # threshold=2, two failed calls, third raises SourceCoolingDown
    assert len(seen) == 2 * 3

async def test_pass_statuses_returned():  # 304
    assert (await c.get("https://h/x", pass_statuses={304})).status_code == 304

async def test_secret_not_in_error_message():  # 500 on ...?apiKey=KEY123, secrets=["KEY123"]
    with pytest.raises(SourceDown) as ei: await c.get("https://h/x", params={"apiKey": "KEY123"})
    assert "KEY123" not in str(ei.value)

async def test_formatted_traceback_has_no_secret():  # ConnectError whose message embeds the keyed URL
    with pytest.raises(SourceDown) as ei: await c.get("https://h/v6/KEY123/pair")
    assert "KEY123" not in "".join(traceback.format_exception(ei.value))

async def test_get_json_bad_json_is_bad_data():
    ...

# tests/common/test_with_retry.py
async def test_with_retry_retries_source_down_not_blocked():
    # A decorated fn raising SourceDown twice then returning gives 3 calls; one raising Blocked gives 1 call.
    ...
```

- [ ] **Step 2: Run the tests to verify they fail**

Run: `.venv/bin/pytest tests/common/test_source_client.py tests/common/test_with_retry.py -q`

Expected: FAIL with ImportError.

- [ ] **Step 3: Implement `SourceClient` and `RetryPolicy`, update `with_retry`, and add the exports**

- [ ] **Step 4: Run all the tests**

Run: `.venv/bin/pytest -m "not integration" -q`

Expected: the new tests PASS, and everything else matches the Task 1 baseline.

- [ ] **Step 5: Commit**

Commit message: `feat(common): guarded SourceClient; with_retry retries only retryable errors`, plus the trailer.

---

### Task 5: Yahoo connector (chart, quotes, FX, search, screener, bulk closes)

**Files:**
- Create: `src/connectors/yahoo/__init__.py`, `client.py`, `models.py`, `units.py`, `bulk.py`
- Copy fixtures: run `cp /Users/ziv.a/repos_/_local-stack/src/trender/tests/test_market_data/fixtures/*.json tests/fixtures/yahoo/`. That copies `chart_ta`, `chart_us`, `chart_error`, `chart_empty`, `chart_meta_only` and `chart_split_div`. Also write a constructed `tests/fixtures/yahoo/chart_tnx.json` (meta currency USD, regularMarketPrice 42.5, chartPreviousClose 42.0), `search.json` (2 quotes) and `screener.json` (`finance.result[0].quotes`: 2 symbols).
- Modify: `pyproject.toml` (add the `yahoo-bulk` extra)
- Test: `tests/yahoo/test_yahoo.py`, `tests/yahoo/test_bulk.py`

**Interfaces:**
- Consumes: `SourceClient`, `RetryPolicy`, `guarded`, `expect`, and the errors.
- Produces `connectors.yahoo.units`:
  - `normalize_quote_currency(code: str | None) -> tuple[str | None, float]` maps ILA→(ILS, 0.01), GBp/GBX→(GBP, 0.01), ZAc→(ZAR, 0.01), with a case-insensitive fallback that excludes "GBP". Blank or None gives `(None, 1.0)`.
  - `YIELD_SCALES: Mapping[str, float] = {"^TNX": 0.1, "^TYX": 0.1}` and `value_scale(symbol: str) -> float`.
  - `yahoo_symbol(symbol: str, asset_type: str) -> str`: crypto without "-" becomes `f"{SYMBOL}-USD"`; anything else is upper-cased.
- Produces `connectors.yahoo.models` (frozen pydantic):
  - `Bar(date, open, high, low, close: float, adjclose, volume)`. All fields except `date` and `close` are `float | None`.
  - `ChartMeta(symbol, currency: str | None, unit_factor: float, value_scale: float, exchange_tz: str, exchange_name: str | None, full_exchange_name: str | None, instrument_type: str | None, long_name: str | None, regular_market_price: float | None, previous_close: float | None, regular_market_time: datetime | None)`
  - `Chart(symbol: str, meta: ChartMeta, bars: list[Bar])`
  - `Quote(symbol, price: float, previous_close: float | None, change: float | None, change_percent: float | None, currency: str | None, unit_factor: float, value_scale: float, market_time: datetime | None, exchange_tz: str | None, exchange: str | None)`
  - `QuoteBatch(quotes: dict[str, Quote], failures: dict[str, str])`. Each failure value is the error class name.
  - `FxPoint(date: date, rate: float)`
  - `SearchHit(symbol, short_name: str | None, long_name: str | None, exchange: str | None, exchange_name: str | None, quote_type: str, currency: str | None)`
  - `ScreenerQuote(symbol: str, short_name: str | None, change_percent: float | None)`
  - `BulkCloses(closes: dict[str, dict[date, float]], missing: list[str])`
- Produces `connectors.yahoo.client`:
  - `YahooClientConfig(BaseClientConfig)` with `user_agent: str = <desktop Mozilla UA>`, `requests_per_second: float = 2.0`, `timeout: int = 10`, `max_concurrency: int = 4`.
  - `class YahooClient` with `__init__(self, config: YahooClientConfig | None = None, *, http: SourceClient | None = None)`. It owns and closes only an `http` it created. The source is `"yahoo"`, with `RetryPolicy(max_attempts=3, base_delay=1.0)`.
  - `async get_chart(self, symbol: str, *, start: date | None = None, end: date | None = None, range_: str | None = None, interval: str = "1d") -> Chart`:
    - Exactly one of `start` and `range_` must be given, otherwise `InvalidConfigError`.
    - With `start`: `period1 = epoch(start) - 86400`, `period2 = epoch(end) + 86400` (or now when `end` is None), and `events = "div,splits"`.
    - Uses `pass_statuses={400, 404, 422}`.
    - `chart.error`, an empty result, or a 4xx body with `chart.error` → `NotFound`. A 4xx without `chart.error` → the classifier's error for that status. A non-dict `chart` → `BadData`.
    - Bars are dated in the exchange time zone; null closes are dropped; every price is multiplied by `unit_factor * value_scale` and rounded to 6 places when the factor is not 1.
  - `async get_quote(self, symbol: str) -> Quote` uses `range_="1d"`. The price is `regularMarketPrice`, else the last bar's close, else `BadData("no price")`; a price ≤ 0 is also `BadData`. `previous_close` is `chartPreviousClose`, else `previousClose`. The change is computed in raw units and then scaled; the change percent is computed from raw values.
  - `async get_quotes(self, symbols: Sequence[str]) -> QuoteBatch` runs concurrently, capped at `max_concurrency`.
  - `async get_fx_rate(self, currency: str) -> float` returns 1.0 for USD without a call; otherwise reads `{CCY}=X` `regularMarketPrice`, and a missing or non-positive price is `BadData`.
  - `async get_fx_history(self, currency: str, start: date, end: date) -> list[FxPoint]` keeps only positive closes, then applies `expect(min_count=1)`.
  - `async search(self, query: str, limit: int = 10) -> list[SearchHit]` returns raw, unfiltered hits.
  - `async screener(self, scr_id: str, count: int = 100) -> list[ScreenerQuote]`. A missing `finance.result[0].quotes` is `BadData`.
- Produces `connectors.yahoo.bulk`:
  - `async download_closes(symbols: Sequence[str], *, period: str = "1y", chunk_size: int = 100) -> BulkCloses` runs each chunk through `guarded("yahoo", ...)` around `asyncio.to_thread(_download_chunk, chunk, period)`.
  - `YFRateLimitError` (matched by class name) → `RateLimited`, which stops the run.
  - Any other chunk error marks that chunk's symbols missing and continues.
  - If every symbol is missing → `SourceDown("no price data for any symbol")`.
  - `_download_chunk(symbols: list[str], period: str) -> dict[str, dict[date, float]]` is the only code that imports yfinance and pandas (lazily). It uses the Navigator call `yf.download(symbols, period=..., interval="1d", group_by="ticker", progress=False, threads=True, auto_adjust=False)` and the MultiIndex handling.

- [ ] **Step 1: Write the failing tests** (MockTransport; the handler routes by `request.url.path`)

```python
async def test_chart_sends_period_with_start_and_range_otherwise():
    await y.get_chart("AAPL", start=date(2026, 12, 1)); q = seen[-1].url.params
    assert "period1" in q and "range" not in q and q["events"] == "div,splits"
    await y.get_chart("AAPL", range_="6mo"); assert seen[-1].url.params["range"] == "6mo"

async def test_chart_error_body_is_not_found():  # chart_error.json at 200 and at 404
    with pytest.raises(NotFound): await y.get_chart("ZZZZ", range_="1d")

async def test_ila_normalised_to_ils():  # chart_ta.json
    q = await y.get_quote("LUMI.TA"); assert (q.currency, q.unit_factor, q.price) == ("ILS", 0.01, 25.0)

@pytest.mark.parametrize("code,expected", [("ILA", ("ILS", 0.01)), ("GBp", ("GBP", 0.01)), ("GBX", ("GBP", 0.01)),
    ("ZAc", ("ZAR", 0.01)), ("GBP", ("GBP", 1.0)), ("", (None, 1.0)), (None, (None, 1.0)), ("usd", ("USD", 1.0))])
def test_normalize_quote_currency(code, expected):
    assert normalize_quote_currency(code) == expected

async def test_tnx_yield_scaled_by_tenth():  # chart_tnx.json
    q = await y.get_quote("^TNX")
    assert q.price == pytest.approx(4.25) and q.value_scale == 0.1
    assert q.change == pytest.approx(0.05) and q.change_percent == pytest.approx(1.19, abs=0.01)

async def test_quote_falls_back_to_last_bar_close():
    ...

async def test_quote_without_price_is_bad_data_never_zero():  # chart_empty.json, and a variant with regularMarketPrice 0
    with pytest.raises(BadData): await y.get_quote("X")

async def test_get_quotes_reports_failures_and_never_zero():  # AAPL ok, ZZZZ chart_error, NOP price null
    b = await y.get_quotes(["AAPL", "ZZZZ", "NOP"])
    assert list(b.quotes) == ["AAPL"] and b.failures == {"ZZZZ": "NotFound", "NOP": "BadData"}

async def test_bars_in_exchange_timezone_and_split_adjclose():
    # chart_ta.json and chart_split_div.json give the same expected dates and closes as trender test_yahoo.py
    ...

async def test_fx_rate_and_history():  # {CCY}=X routes; USD returns 1.0 without a call; an empty history raises Incomplete
    ...

async def test_search_and_screener_shapes():  # screener without finance.result raises BadData
    ...

def test_yahoo_symbol_crypto():
    assert yahoo_symbol("btc", "crypto") == "BTC-USD" and yahoo_symbol("BTC-USD", "crypto") == "BTC-USD"
    assert yahoo_symbol("aapl", "stock") == "AAPL"

# tests/yahoo/test_bulk.py (monkeypatch connectors.yahoo.bulk._download_chunk; no yfinance needed)
async def test_chunks_and_missing():  # 250 symbols, chunk_size=100: 3 calls; chunk 2 raises ValueError
    assert len(calls) == 3 and set(r.missing) == set(syms[100:200])

async def test_rate_limit_stops_run():  # a fake class named YFRateLimitError
    with pytest.raises(RateLimited): ...
    assert len(calls) == 1

async def test_all_missing_is_source_down():
    ...

def test_frame_conversion():
    pytest.importorskip("pandas")
    # a MultiIndex DataFrame of 2 symbols gives {sym: {date: close}}; an all-NaN symbol is omitted
```

- [ ] **Step 2: Run the tests to verify they fail**

Run: `.venv/bin/pytest tests/yahoo -q`

Expected: FAIL with ImportError.

- [ ] **Step 3: Implement `units.py`, `models.py`, `client.py` and `bulk.py`, and add the `yahoo-bulk` extra**

- [ ] **Step 4: Run the tests to verify they pass**

Run: `.venv/bin/pytest tests/yahoo -q`

Expected: PASS.

- [ ] **Step 5: Commit**

Commit message: `feat(yahoo): guarded Yahoo connector with unit and yield normalisation`, plus the trailer.

> Note for the Navigator step: once it adopts `Quote`, it must remove its own `"scale": 0.1` on ^TNX/^TYX in `services/indicators.py`, or yields get scaled twice. Say this in the CHANGELOG (Task 12).

---

### Task 6: CoinGecko, Polygon, Finnhub, Alpha Vantage, ExchangeRate-API

**Files:**
- Create: `src/connectors/{coingecko,polygon,finnhub,alphavantage,exchangerate}/{__init__,client,models}.py`
- Write constructed fixtures `tests/fixtures/<source>/*.json` with the shapes the Navigator providers read:
  - coingecko `simple_price.json`: `{"bitcoin": {"usd": 97000.5, "usd_24h_change": -1.23, "usd_24h_vol": 3.1e10}, "ethereum": {"usd_24h_change": 0.5}}`
  - polygon `prev.json`: `{"status": "OK", "results": [{"o": 1, "h": 2, "l": 0.5, "c": 1.5, "v": 100, "t": 1766534400000}]}`, plus `prev_empty.json`, `snapshot.json` and `gainers.json`
  - finnhub `quote.json` and `quote_unknown.json` (all zeros)
  - alphavantage `global_quote.json`, `top_movers.json` and `note_rate_limit.json` (`{"Information": "...rate limit..."}`)
  - exchangerate `v6_pair.json`, `v6_error_quota.json` (`{"result": "error", "error-type": "quota-reached"}`) and `v4_latest.json`
- Test: `tests/market/test_coingecko.py`, `test_polygon.py`, `test_finnhub.py`, `test_alphavantage.py`, `test_exchangerate.py`

**Interfaces:**
- Consumes: `SourceClient`, the errors and `BaseClientConfig`. Every client accepts `(config, *, http: SourceClient | None = None)` and owns only an `http` it created.
- Produces:
  - `coingecko`:
    - `CoinGeckoClientConfig(requests_per_second=0.5, timeout=10)`; source `"coingecko"`.
    - `COIN_IDS: dict[str, str]` (the 15 Navigator entries) and `coin_id(symbol: str) -> str`.
    - `async get_prices(coin_ids: Sequence[str], vs_currency: str = "usd") -> dict[str, CoinPrice]`. Ids without a price are left out.
    - `async get_price(coin_id: str) -> CoinPrice`. A missing id is `NotFound`.
    - `CoinPrice(coin_id, price: float, change_24h_pct: float | None, volume_24h: float | None)`.
  - `polygon`:
    - `PolygonClientConfig(api_key: str, requests_per_second=5 / 60)`; source `"polygon"`; `secrets=[api_key]`.
    - `get_previous_close(symbol) -> DailyAgg(symbol, open, high, low, close: float, volume, timestamp: datetime)`. A status other than OK, or no results, is `NotFound`.
    - `get_snapshot(symbol) -> TickerSnapshot(symbol, day: DayBar, prev_day: DayBar, updated: datetime | None)`.
    - `get_movers(direction: Literal["gainers", "losers"]) -> list[TickerSnapshot]`.
  - `finnhub`:
    - `FinnhubClientConfig(api_key, requests_per_second=1.0)`; source `"finnhub"`; `secrets=[api_key]`.
    - `get_quote(symbol) -> FinnhubQuote(symbol, price, change, change_percent, high, low, open, previous_close, timestamp: datetime)`. A `c` that is 0 or missing is `NotFound`, because Finnhub answers zeros for unknown symbols.
  - `alphavantage`:
    - `AlphaVantageClientConfig(api_key, requests_per_second=1 / 12)`; source `"alphavantage"`.
    - `get_quote(symbol) -> AVQuote(symbol, price, change, change_percent)`.
    - `get_top_movers() -> AVMovers(gainers: list[AVMover], losers: list[AVMover])`, where `AVMover(symbol, price, change, change_percent, volume: int)`.
    - Quirks: a 200 body with `"Note"` or `"Information"` is `RateLimited`; `"Error Message"` or an empty `"Global Quote"` is `NotFound`. Values like `"1.23%"` are parsed.
  - `exchangerate`:
    - `ExchangeRateClientConfig(api_key: str | None = None, requests_per_second=1.0)`; source `"exchangerate"`; `secrets=[api_key]`.
    - `get_rate(base: str, quote: str) -> float`. With a key it uses v6 `/pair/{base}/{quote}`; when `result != "success"`, it maps `error-type`: invalid-key and inactive-account → `AuthFailed`, quota-reached → `RateLimited`, unsupported-code → `NotFound`, anything else → `BadData`.
    - Without a key it uses v4 `/latest/{base}`, and a missing quote currency is `NotFound`.

- [ ] **Step 1: Write the failing tests** (at least these, one file per source)

```python
async def test_coingecko_prices_skip_missing_price():
    p = await cg.get_prices(["bitcoin", "ethereum"])
    assert list(p) == ["bitcoin"] and p["bitcoin"].price == 97000.5

async def test_coingecko_missing_coin_not_found():
    ...

async def test_polygon_prev_close_and_empty_not_found():
    ...

async def test_polygon_key_never_in_error():  # 500 response
    with pytest.raises(SourceDown) as ei: ...
    assert "KEY123" not in str(ei.value)

async def test_finnhub_zero_quote_not_found():
    ...

async def test_alphavantage_note_is_rate_limited():  # 200 note_rate_limit.json, RetryPolicy(max_attempts=1)
    with pytest.raises(RateLimited): ...

async def test_alphavantage_percent_strings_parsed():
    ...

async def test_exchangerate_v6_pair_and_quota():
    assert await ex.get_rate("USD", "ILS") == 3.61  # value from the fixture
    with pytest.raises(RateLimited): ...

async def test_exchangerate_key_in_path_redacted():  # 500 on the v6 path
    assert "KEY123" not in str(ei.value)

async def test_exchangerate_keyless_v4():
    ...
```

- [ ] **Step 2: Run the tests to verify they fail**

Run: `.venv/bin/pytest tests/market -q`

Expected: FAIL with ImportError.

- [ ] **Step 3: Implement the five connectors**

- [ ] **Step 4: Run the tests to verify they pass**

Run: `.venv/bin/pytest tests/market -q`

Expected: PASS.

- [ ] **Step 5: Commit**

Commit message: `feat: CoinGecko, Polygon, Finnhub, Alpha Vantage, ExchangeRate-API connectors`, plus the trailer.

---

### Task 7: Fear & Greed (CNN, alternative.me), S&P 500 constituents, MarketAux

**Files:**
- Create: `src/connectors/fear_greed/{__init__,models,cnn,alternative_me}.py`, `src/connectors/sp500/{__init__,client,models}.py`, `src/connectors/marketaux/{__init__,client,models}.py`
- Write constructed fixtures:
  - `tests/fixtures/fear_greed/cnn.json`: `{"fear_and_greed": {"score": 41.2, "rating": "Fear", "previous_close": 44.0}}`
  - `tests/fixtures/fear_greed/alternative_me.json`: 2 entries
  - `tests/fixtures/sp500/constituents_small.html`: `<table id="constituents">` with 3 rows including `BRK.B`
  - `tests/fixtures/marketaux/news.json`: 2 articles, one missing `url`
- Test: `tests/reference/test_fear_greed.py`, `test_sp500.py`, `test_marketaux.py`

**Interfaces:**
- Produces `connectors.fear_greed`:
  - `FearGreedReading(value: float, rating: str | None, previous_value: float | None, change: float | None)`. The rating is normalised as `strip().lower().replace(" ", "_")`.
  - `CnnFearGreedClient(config: CnnFearGreedConfig | None = None, *, http=None)`; source `"cnn_fear_greed"`; browser headers copied from Navigator `providers/cnn.py`; `status_map={418: Blocked}`. `async get_index() -> FearGreedReading`. A missing score is `BadData`.
  - `AlternativeMeClient(...)`; source `"alternative_me"`. `async get_index() -> FearGreedReading` with `limit=2`. No entries, or a non-numeric value, is `BadData`.
- Produces `connectors.sp500`:
  - `MIN_CONSTITUENTS = 450`
  - `Constituent(symbol: str, wiki_symbol: str, name: str, sector: str | None)`. `symbol` is `wiki_symbol` with "." replaced by "-".
  - `parse_constituents_html(html: str) -> list[Constituent]` uses stdlib `html.parser` on `table#constituents` (column 1 is the symbol, column 2 the security, column 3 the GICS sector). No pandas or lxml.
  - `async fetch_sp500_constituents(*, http: SourceClient | None = None, user_agent: str = "connectors/0.2 (+https://github.com/zivalx/collectors)") -> list[Constituent]`; source `"wikipedia"`. Ends with `expect(rows, min_count=MIN_CONSTITUENTS, source="wikipedia")`. The bundled fallback file stays in Navigator.
- Produces `connectors.marketaux`:
  - `MarketauxClientConfig(api_token: str, requests_per_second=1.0)`; source `"marketaux"`; `secrets=[api_token]`; `status_map={402: RateLimited}` (usage limit).
  - `async get_news(*, language="en", filter_entities=True, limit=50, symbols: Sequence[str] | None = None, published_after: datetime | None = None) -> list[MarketauxArticle]`. A missing `data` key is `BadData`; articles without `url`, `title` or `published_at` are skipped with a count logged.
  - `MarketauxArticle(uuid: str | None, title, description: str | None, snippet: str | None, url, source: str | None, published_at: datetime, sentiment_score: float | None, entities: list[MarketauxEntity])`. The sentiment is raw; Navigator's `/10` stays in the app.
  - `MarketauxEntity(symbol: str | None, name: str | None, sentiment_score: float | None, match_score: float | None)`.

- [ ] **Step 1: Write the failing tests**

```python
async def test_cnn_parse_and_browser_headers():
    r = await cnn.get_index(); assert (r.value, r.rating, r.change) == (41.2, "fear", -2.8)
    assert seen[0].headers["Referer"].startswith("https://www.cnn.com")

async def test_cnn_418_is_blocked():
    ...

async def test_cnn_missing_score_bad_data():
    ...

async def test_alternative_me_change_from_two_entries():
    ...

def test_parse_constituents_converts_dots():
    rows = parse_constituents_html(fixture_bytes("sp500/constituents_small.html").decode())
    assert [r.symbol for r in rows][-1] == "BRK-B" and rows[-1].wiki_symbol == "BRK.B"

async def test_too_few_constituents_is_incomplete():  # the 3-row fixture
    with pytest.raises(Incomplete) as ei: ...
    assert ei.value.required == 450

async def test_full_table_passes():  # HTML built in the test with 503 rows
    assert len(rows) == 503

async def test_marketaux_skips_incomplete_articles_and_keeps_raw_sentiment():
    ...

async def test_marketaux_402_rate_limited():
    ...

async def test_marketaux_token_redacted():
    ...
```

- [ ] **Step 2: Run the tests to verify they fail**

Run: `.venv/bin/pytest tests/reference -q`

Expected: FAIL with ImportError.

- [ ] **Step 3: Implement the connectors**

- [ ] **Step 4: Run the tests to verify they pass**

Run: `.venv/bin/pytest tests/reference -q`

Expected: PASS.

- [ ] **Step 5: Commit**

Commit message: `feat: fear & greed, S&P 500 constituents and MarketAux connectors`, plus the trailer.

---

### Task 8: SEC (ticker list, EFTS, Archives, Form 4 parsing, edgartools)

**Files:**
- Create: `src/connectors/sec/{__init__,client,models,form4,filings}.py`
- Copy fixtures: run `cp /Users/ziv.a/repos_/_local-stack/src/trender/tests/test_insider/fixtures/* tests/fixtures/sec/`. Write a constructed `tests/fixtures/sec/company_tickers_small.json` (3 entries).
- Port tests: read `/Users/ziv.a/repos_/_local-stack/src/trender/tests/test_insider/test_form4_parser.py` and `test_market_data/test_sec_client.py`, and keep their assertions with new imports.
- Modify: `pyproject.toml` (add the `sec` extra)
- Test: `tests/sec/test_sec_client.py`, `tests/sec/test_form4.py`, `tests/sec/test_filings.py`

**Interfaces:**
- Produces `connectors.sec.client`:
  - `MAX_PER_SECOND = 10.0`, `GENERIC_UA = "connectors/0.2 (SEC reader)"`, `EFTS_URL = "https://efts.sec.gov/LATEST/search-index"`, `ARCHIVES = "https://www.sec.gov/Archives/edgar/data"`.
  - `SecClientConfig(identity: str | None = None, requests_per_second: float = 4.0, timeout: int = 30)`.
  - `class SecClient(config, *, http=None)`:
    - `requests_per_second > 10` raises `InvalidConfigError`.
    - The User-Agent is the identity, or `GENERIC_UA` when the identity is empty.
    - Source `"sec"`, with `status_map={403: RateLimited}` (SEC answers 403 when the rate limit is exceeded) and `RetryPolicy(max_attempts=3, base_delay=5.0, max_delay=120.0)`.
  - Methods:
    - `async get_company_tickers() -> list[CompanyTicker]` is allowed without an identity. It upper-cases tickers and ends with `expect(min_count=1000)`.
    - `async search_filings(forms: Sequence[str], start: date, end: date, *, query: str | None = None, max_pages: int = 30) -> EftsResult` requires an identity, else `InvalidConfigError("SEC requests need an EDGAR identity")`. It pages with `from` in steps of 100; a bad shape is `BadData`.
    - `async search_form4_filings(start: date, end: date) -> list[Form4Ref]` keeps the trender `_ref` rules: an `.xml` file, digit CIKs, form `4` or `4/A`, de-duplicated by accession.
    - `async fetch_form4_xml(ref: Form4Ref) -> bytes`.
  - Models:
    - `CompanyTicker(cik: int, ticker: str, title: str)`
    - `EftsHit(accession_no: str, file_name: str, form: str, file_date: date | None, ciks: tuple[str, ...], tickers: tuple[str, ...], raw: dict)`
    - `EftsResult(hits: list[EftsHit], total: int, truncated: bool)`
    - `Form4Ref(accession_no, form, filed_on: date | None, xml_name, ciks: tuple[str, ...])` with an `xml_url` property.
- Produces `connectors.sec.form4`: `parse_form4(xml: bytes | str) -> Form4Filing`, ported verbatim from trender `app/insider/form4.py` (same dataclasses), with `class Form4ParseError(BadData)`.
- Produces `connectors.sec.filings`: `async recent_filings(symbol: str, *, identity: str, limit: int = 20) -> list[FilingSummary]`. It runs edgartools in `asyncio.to_thread` via `guarded("sec", ...)` and raises the classified error where trender returned `[]`. A missing edgartools is `InvalidConfigError`. `FilingSummary(form: str, filed: date | None, description: str, accession_no: str)`. The blocking part is `_edgar_recent_filings(symbol, identity, limit) -> list[dict]`, which the tests monkeypatch.

- [ ] **Step 1: Write the failing tests**

```python
async def test_user_agent_is_identity():
    await sec.get_company_tickers(); assert seen[0].headers["User-Agent"] == "Jane Doe jane@example.com"

async def test_tickers_without_identity_use_generic_ua():
    ...

async def test_efts_requires_identity():
    with pytest.raises(InvalidConfigError): ...

def test_rate_above_ten_rejected():
    with pytest.raises(InvalidConfigError): SecClient(SecClientConfig(identity="x", requests_per_second=11))

async def test_403_is_rate_limited_and_retried():  # 403, 403, 200
    assert len(seen) == 3

async def test_ticker_list_too_small_is_incomplete():  # the 3-entry fixture
    ...

async def test_form4_refs_from_efts_fixture():  # efts_form4_search.json; same expectations as trender's insider fetch tests
    ...

def test_parse_form4_fixtures():  # ported assertions from trender test_form4_parser.py
    ...

async def test_recent_filings_maps_errors(monkeypatch):  # _edgar_recent_filings raising ConnectionError gives SourceDown
    ...
```

- [ ] **Step 2: Run the tests to verify they fail**

Run: `.venv/bin/pytest tests/sec -q`

Expected: FAIL with ImportError.

- [ ] **Step 3: Implement the SEC connector, port `form4.py`, and add the `sec` extra**

- [ ] **Step 4: Run the tests to verify they pass**

Run: `.venv/bin/pytest tests/sec -q`

Expected: PASS.

- [ ] **Step 5: Commit**

Commit message: `feat(sec): SEC connector (tickers, EFTS, archives, Form 4, edgartools)`, plus the trailer.

---

### Task 9: Congress (House Clerk, Senate eFD, PTR parsing)

**Files:**
- Create: `src/connectors/congress/{__init__,common,http,house,senate}.py`
- Copy fixtures: run `cp /Users/ziv.a/repos_/_local-stack/src/trender/tests/test_congress/fixtures/* tests/fixtures/congress/`.
- Port tests: `/Users/ziv.a/repos_/_local-stack/src/trender/tests/test_congress/test_house_parser.py` and `test_senate.py`. Keep every assertion and change only the imports and the client construction.
- Modify: `pyproject.toml` (add the `congress` extra)
- Test: `tests/congress/test_house.py`, `tests/congress/test_senate.py`

**Interfaces:**
- Produces `connectors.congress.common`: a verbatim port of trender `app/congress/common.py` (`TradeRow`, `ParsedReport`, `parse_amount`, `parse_us_date`, `clean_ticker`, `squash` and the constants).
- Produces `connectors.congress.http`:
  - `GENERIC_UA = "connectors/0.2 (congress disclosures reader)"`.
  - `user_agent(identity: str | None, app: str = "trender/0.1") -> str` returns `f"{app} ({identity})"`, or `GENERIC_UA` when the identity is empty.
  - `congress_http(chamber: Literal["house", "senate"], *, user_agent: str, per_second: float = 1.0, transport=None, sleep=asyncio.sleep) -> SourceClient`:
    - source `f"congress_{chamber}"`, so each chamber has its own breaker;
    - `per_second=min(per_second, 1.0)`;
    - headers: User-Agent plus `Accept-Encoding: gzip, deflate`;
    - follows redirects;
    - `RetryPolicy(max_attempts=3, base_delay=5.0, max_delay=120.0)`.
- Produces `connectors.congress.house`:
  - Verbatim parsers: `parse_house_index`, `read_index_zip`, `pdf_text`, `parse_house_ptr_text`, `parse_house_ptr_pdf`, `index_years`, `HouseRef`, `PtrParseError(BadData)`, `index_url`, `pdf_url`.
  - `class HouseClient(http: SourceClient)` with:
    - `async fetch_index(year: int, *, etag: str | None = None, last_modified: str | None = None) -> HouseIndex`. It sends conditional headers. A 304 passes through as `not_modified=True` with `refs=[]`; a 404 raises `NotFound`.
    - `async fetch_ptr(url: str) -> ParsedReport`. A `PtrParseError` gives `ParsedReport(readable=False)`; a missing pypdf is `InvalidConfigError`.
  - `HouseIndex(refs: list[HouseRef], etag: str | None, last_modified: str | None, not_modified: bool)` is a frozen dataclass.
- Produces `connectors.congress.senate`:
  - Verbatim `parse_search_rows`, `parse_senate_ptr_html`, `SenateRef`, `SenateSession(http: SourceClient)` (`accept_agreement`, `search_ptrs`, `fetch_report`), and `class AgreementError(Blocked)`.
  - Also `async SenateSession.fetch_ptr(ref: SenateRef) -> ParsedReport`. A paper report gives `ParsedReport(readable=False)` without a request.

- [ ] **Step 1: Port the tests, then add these**

```python
async def test_house_index_304_not_modified():
    idx = await house.fetch_index(2026, etag='"abc"')
    assert idx.not_modified and seen[0].headers["If-None-Match"] == '"abc"'

async def test_house_index_404_not_found():
    ...

async def test_paper_pdf_unreadable():  # house_ptr_paper_9116361.pdf
    assert (await house.fetch_ptr(url)).readable is False

async def test_senate_akamai_403_is_blocked_and_trips_breaker():  # 403 HTML "Access Denied"; threshold=1
    with pytest.raises(Blocked): ...
    with pytest.raises(SourceCoolingDown): ...

async def test_senate_agreement_error_is_blocked():
    assert issubclass(AgreementError, Blocked)

async def test_chambers_have_separate_breakers():
    # tripping congress_senate leaves congress_house calls working
    ...
```

- [ ] **Step 2: Run the tests to verify they fail**

Run: `.venv/bin/pytest tests/congress -q`

Expected: FAIL with ImportError.

- [ ] **Step 3: Port the modules, wire them to `SourceClient`, and add the `congress` extra**

- [ ] **Step 4: Run the tests to verify they pass**

Run: `.venv/bin/pytest tests/congress -q`

Expected: PASS (the ported parser assertions unchanged).

- [ ] **Step 5: Commit**

Commit message: `feat(congress): House Clerk and Senate eFD connectors with PTR parsing`, plus the trailer.

---

### Task 10: Reddit sources: Arctic Shift archive and the Reddit OAuth listing client

**Files:**
- Create: `src/connectors/arctic_shift/{__init__,client,models}.py`, `src/connectors/reddit/oauth.py`
- Modify: `src/connectors/reddit/__init__.py` (export the OAuth names without importing asyncpraw at module import)
- Copy fixtures: run `cp /Users/ziv.a/repos_/_local-stack/src/trender/tests/test_discovery/fixtures/reddit_*.json tests/fixtures/reddit_oauth/`. Write constructed `tests/fixtures/arctic_shift/posts_page.json` (`{"data": [...]}`) and `comment_tree.json`.
- Test: `tests/arctic_shift/test_arctic_shift.py`, `tests/reddit/test_reddit_oauth.py`

**Interfaces:**
- Produces `connectors.arctic_shift`:
  - `API_ROOT = "https://arctic-shift.photon-reddit.com/api"`.
  - `ArcticShiftConfig(user_agent: str = "connectors/0.2 (arctic-shift reader)", requests_per_second: float = 0.125, timeout: int = 120, comments_timeout: int = 300)`.
  - `class ArcticShiftClient(config=None, *, http=None)`; source `"arctic_shift"`; `status_map={422: RateLimited}` (the archive answers 422 "Timeout. Maybe slow down a bit"); `RetryPolicy(max_attempts=6, base_delay=15.0, max_delay=300.0)`. Methods:
    - `async search_posts(subreddit: str, *, after: int, before: int, limit: int = 100, sort: str = "asc") -> list[ArchivePost]`. A missing `data` list is `BadData`.
    - `async iter_posts(subreddit: str, start: date, end: date, *, window_days: int = 7) -> AsyncIterator[ArchivePost]`. This is the `fetch_month` algorithm: walk windows of `window_days`; inside a window, set `after = int(max(created_utc)) - 1` and page again while the page is full and brought new ids; de-duplicate by id.
    - `async comment_tree(post_id: str, *, limit: int = 9999) -> dict`. A non-dict response is `BadData`.
  - `ArchivePost(id: str, created_utc: float, raw: dict)`. Scripts write `raw` exactly as returned.
  - `count_comments(nodes: list) -> tuple[int, int]` and `is_removed(post: Mapping) -> bool` are ported from the scripts. The thread-title filter stays in the scripts.
- Produces `connectors.reddit.oauth`:
  - `class RedditOAuthClient(client_id: str, client_secret: str, user_agent: str, *, http: SourceClient | None = None, min_interval: float = 1.0)`; source `"reddit"`; `per_second=1 / min_interval`; `secrets=[client_secret]` plus the token once known. Methods:
    - `async fetch_new(subreddit: str, after: str | None = None, limit: int = 100) -> RedditListingPage`.
    - `aclose()` and async context manager support.
  - Token handling: a 400/401/403 on the token request is `AuthFailed`. A 401 on the API refreshes the token once (`pass_statuses={401}`), then `AuthFailed`. When `X-Ratelimit-Remaining < 2`, the host is paused for `X-Ratelimit-Reset`.
  - `RedditListingPost(id, fullname, subreddit, title, text, created: datetime, url, score: int, num_comments: int, stickied: bool, raw: dict)` and `RedditListingPage(posts: list[RedditListingPost], after: str | None)`. Malformed children are skipped, as in trender's `_parse_post`.

- [ ] **Step 1: Write the failing tests**

```python
async def test_iter_posts_pages_within_window():  # page 1: 100 posts, page 2: 3 posts
    posts = [p async for p in a.iter_posts("stocks", date(2026, 11, 1), date(2026, 11, 8))]
    assert len(posts) == 103 and int(seen[1].url.params["after"]) == max_created_page1 - 1

async def test_422_is_rate_limited_and_retried_with_reset():  # 422 with x-ratelimit-reset: 5, then 200
    assert sleep.calls[0] == 5.0 and len(seen) == 2

async def test_530_retried_then_source_down():
    with pytest.raises(SourceDown): ...
    assert len(seen) == 6

async def test_comment_tree_bad_shape():
    ...

def test_count_and_removed():
    ...

async def test_reddit_oauth_fetch_new_parses_listing():  # reddit_token.json then reddit_wsb_new.json
    ...

async def test_reddit_oauth_token_rejected_is_auth_failed():
    ...

async def test_reddit_oauth_401_refreshes_token_once():
    assert token_requests == 2

async def test_reddit_oauth_secret_never_in_errors():
    ...
```

- [ ] **Step 2: Run the tests to verify they fail**

Run: `.venv/bin/pytest tests/arctic_shift tests/reddit/test_reddit_oauth.py -q`

Expected: FAIL with ImportError.

- [ ] **Step 3: Implement the Arctic Shift and Reddit OAuth clients**

- [ ] **Step 4: Run the tests to verify they pass**

Run: `.venv/bin/pytest tests/arctic_shift tests/reddit -q`

Expected: PASS.

- [ ] **Step 5: Commit**

Commit message: `feat: Arctic Shift archive and Reddit OAuth listing connectors`, plus the trailer.

---

### Task 11: Fix the existing connectors (retries that never ran, one error vocabulary)

**Files:**
- Modify: `src/connectors/polymarket/gamma_client.py`, `clob_client.py`; `src/connectors/gnews/client.py`, `collector.py`; `src/connectors/twitter/client.py`, `collector.py`; `src/connectors/youtube/client.py`, `utils.py`; `src/connectors/telegram/client.py`; `src/connectors/reddit/client.py`; `src/connectors/pytrends/client.py`
- Modify tests: `tests/polymarket/test_gamma_client.py` and `test_clob_client.py` (replace the `_get_client` patching with an injected `SourceClient` on `MockTransport`, keeping their assertions); `tests/gnews/test_gnews.py::test_error_handling_invalid_key` (replace the live call with a MockTransport 401)
- Test: `tests/common/test_existing_connectors_guard.py`

**Audit result (this is the bug being fixed):** each of the following catches httpx errors and re-raises `DataFetchError` inside a `@with_retry` function, and `with_retry` only retries httpx errors, so no retry ever ran:
- `polymarket/gamma_client.py`: all 4 methods.
- `polymarket/clob_client.py`: all 4 methods.
- `gnews/client.py::search`. It also wrongly maps 403 to `AuthenticationError`; GNews uses 403 for "daily quota reached".
- `twitter/client.py::search_recent`.
- `youtube/client.py`: the yt-dlp calls wrapped in `DataFetchError`, plus a stray `@with_retry` on the sync `_apply_cookies`.

`telegram`, `reddit` (asyncpraw) and `pytrends` don't use `with_retry`, but they flatten every SDK error into `DataFetchError`.

**Interfaces:**
- Consumes: `SourceClient`, `with_retry` (Task 4) and the errors.
- `GammaClient`, `CLOBClient`, `GNewsClient` and `TwitterClient` gain the optional keyword `http: SourceClient | None = None` and drop `@with_retry`; `SourceClient` retries instead.
  - Sources: `"polymarket"`; `"gnews"` with `secrets=[api_key]` and `status_map={403: RateLimited}`; `"twitter"` with `secrets=[bearer_token]`, which honours `x-rate-limit-reset` epochs through `parse_retry_after`.
  - A non-dict or `"errors"` body is `BadData`.
- `PolymarketCollector`, `GNewsCollector` and `TwitterCollector` gain the optional keyword `http: SourceClient | None = None`, passed down. Their results keep `status`/`error`.
- `connectors.youtube.utils.classify_ytdlp_error(exc: BaseException) -> ConnectorError`:
  - "HTTP Error 429" → `RateLimited`;
  - `is_block_error(...)` → `Blocked`;
  - "Video unavailable" / "Private video" → `NotFound`;
  - anything else → `DataFetchError`.

  It is used where `get_channel_videos` and `get_video_metadata` wrap errors today, so the updated `with_retry` retries only `RateLimited`. Remove `@with_retry` from `_apply_cookies`.
- SDK mapping, matched by exception class name so tests don't need private constructors:
  - telegram: `FloodWaitError` → `RateLimited(retry_after=exc.seconds)`; `ChannelPrivateError` → `Blocked`; `UsernameNotOccupiedError`/`UsernameInvalidError` → `NotFound`; `AuthKeyUnregisteredError` → `AuthFailed`.
  - asyncpraw: `TooManyRequests` → `RateLimited`; `Forbidden` → `Blocked`; `NotFound`/`Redirect` → `NotFound`; `ServerError` → `SourceDown`; `OAuthException`/`ResponseException` with status 401 → `AuthFailed`.
  - pytrends: `TooManyRequestsError` → `RateLimited`.

  Each lives in its client module as `_classify(exc: BaseException) -> ConnectorError`, keeping the original message (redacted).

- [ ] **Step 1: Write the failing tests**

```python
async def test_polymarket_gamma_retries_500_then_succeeds():  # 500, then [SAMPLE_MARKET]
    assert len(seen) == 2 and (await g.get_markets())[0]["id"] == "12345"  # data from the second response

async def test_polymarket_404_not_found_no_retry():
    ...

async def test_gnews_403_is_rate_limited():
    with pytest.raises(RateLimited): ...

async def test_gnews_401_auth_failed_and_key_redacted():
    ...

async def test_gnews_collector_invalid_key_fails_gracefully():  # replaces the live test: MockTransport 401
    r = await GNewsCollector(cfg, http=c).fetch(spec)
    assert r.status == "failed" and "KEY123" not in r.error

async def test_twitter_429_epoch_reset_honoured():  # x-rate-limit-reset = now + 30
    assert sleep.calls[0] == 30.0

def test_classify_ytdlp_errors():
    assert isinstance(classify_ytdlp_error(Exception("HTTP Error 429: Too Many Requests")), RateLimited)
    assert isinstance(classify_ytdlp_error(Exception("Sign in to confirm you're not a bot")), Blocked)

def test_telegram_flood_wait_maps_to_rate_limited():
    FloodWaitError = type("FloodWaitError", (Exception,), {}); e = FloodWaitError("wait"); e.seconds = 30
    assert _classify(e).retry_after == 30

def test_asyncpraw_and_pytrends_mapping():  # fake classes by name, as above
    ...
```

- [ ] **Step 2: Run the tests to verify they fail**

Run: `.venv/bin/pytest tests/common/test_existing_connectors_guard.py -q`

Expected: FAIL.

- [ ] **Step 3: Apply the fixes and update the existing tests' mocking**

Keep the existing tests' assertions unchanged.

- [ ] **Step 4: Run the whole suite**

Run: `.venv/bin/pytest -m "not integration" -q`

Expected: PASS. The only deviation from the Task 1 baseline is that the former live gnews test is now offline and passing.

- [ ] **Step 5: Commit**

Commit message: `fix: existing connectors retry through SourceClient and raise the shared errors`, plus the trailer.

---

### Task 12: Release 0.2.0 (version, CHANGELOG, README "Source guard", docs)

**Files:**
- Modify: `pyproject.toml` (`version = "0.2.0"`; add the new connector names to the description and keywords; check the extras `yahoo-bulk`, `sec` and `congress`), `src/connectors/__init__.py` (`__version__ = "0.2.0"`; fix the docstring list), `README.md` (new "Source guard" section and a connector list), `LOGGING_AND_ERRORS.md` and `API_REFERENCE.md` (the new exception table and `SourceClient`/breaker/`expect`/`source_statuses` API)
- Create: `CHANGELOG.md`
- Test: `tests/test_release.py`

**Interfaces:**
- Consumes: everything above.

- [ ] **Step 1: Write the failing test**

```python
def test_version_matches_pyproject():
    import tomllib if sys.version_info >= (3, 11) else pytest.skip("tomllib")
    assert connectors.__version__ == "0.2.0" == tomllib.loads(Path("pyproject.toml").read_text())["project"]["version"]

def test_changelog_has_release_entry():
    assert "## [0.2.0] - 2026-12-24" in Path("CHANGELOG.md").read_text()

def test_public_exports():
    for name in ("RateLimited", "Blocked", "SourceDown", "NotFound", "AuthFailed", "BadData", "Incomplete",
                 "SourceCoolingDown", "SourceClient", "CircuitBreaker", "StatusStore", "InMemoryStatusStore",
                 "SourceStatus", "expect", "guarded", "configure", "source_statuses"):
        assert hasattr(connectors, name)
```

(Write the `tomllib` import guard as a normal `if`/`import`; the line above only shows intent.)

- [ ] **Step 2: Run it to verify it fails**

Run: `.venv/bin/pytest tests/test_release.py -q`

Expected: FAIL (version 0.1.0, no CHANGELOG).

- [ ] **Step 3: Write the docs and bump the version**

- `CHANGELOG.md` (Keep a Changelog format) has these sections:
  - **Added:** the source guard parts and each new connector with its source name.
  - **Changed:** `with_retry` now retries only `RateLimited`/`SourceDown`/transport errors; GNews 403 is now `RateLimited` (was `AuthenticationError`); errors carry `.source`, `.status` and `.retry_after`; calls can raise `SourceCoolingDown`.
  - **Fixed:** retries never ran for Polymarket, GNews, Twitter and YouTube; the stray `@with_retry` on `_apply_cookies`.
  - **Upgrade notes for apps:** call `connectors.configure(store=...)` at startup with a DB `StatusStore`; Navigator must remove its own 0.1 scale for ^TNX/^TYX; Yahoo returns `currency=None` when Yahoo gives none (Navigator defaults it to USD itself); quotes without a price raise `BadData`, never 0.
- README "Source guard" section:
  - the error table (class → typical cause → retried? → trips breaker?);
  - a short `SourceClient` example;
  - the breaker defaults (5 failures, 60 s doubling, 6 h cap, one probe);
  - how to implement `StatusStore` (`load`, `save`, `load_all`, all async; `SourceStatus.to_dict`/`from_dict`);
  - `expect()`;
  - `source_statuses()` for `/health/deep`;
  - pinning: `pip install "connectors @ git+https://github.com/zivalx/collectors@v0.2.0"` plus extras.

- [ ] **Step 4: Run the full suite and the compatibility checks**

Run: `.venv/bin/pytest -m "not integration" -q`

Expected: PASS.

Run: `grep -rnE "from datetime import .*\bUTC\b|typing import .*\bSelf\b|StrEnum|except\*" src/connectors`

Expected: no output (Python 3.10 floor).

Run: `.venv/bin/ruff check src/connectors`

Expected: no new errors in files this plan created.

- [ ] **Step 5: Commit**

Run `git add pyproject.toml src/connectors/__init__.py README.md LOGGING_AND_ERRORS.md API_REFERENCE.md CHANGELOG.md tests/test_release.py`, then commit with message `release: connectors 0.2.0 (source guard)` plus the trailer.

- [ ] **Step 6: Tag command (controller runs this after review; do not run it here)**

```bash
git tag -a v0.2.0 -m "connectors 0.2.0: source guard and shared source connectors"
git push origin v0.2.0
```

---

## Self-review

1. **Spec coverage:**
   - Error vocabulary: T1.
   - HTTP client: timeouts, jittered retries only for RateLimited/SourceDown, Retry-After and x-ratelimit-reset, per-host pacing shared across the process, redirect loops, secrets: T2 and T4.
   - Breaker: N failures, growing cap at 6 h, no-network refusal, single probe, StatusStore with an in-memory default: T3 and T4.
   - `expect` and the status snapshot: T3.
   - Semver plus CHANGELOG: T12.
   - Market data: T5 and T6. Reference: T7. SEC and Congress: T8 and T9. Arctic Shift and Reddit OAuth: T10. GNews, Polymarket, Twitter, Telegram, YouTube, PyTrends: T11.
   - Quirks: minor units, ×10 yields and chart.error (T5); the SEC User-Agent rule (T8); the Senate agreement step (T9).
   - Recorded-response tests: in every task.
2. **Step scan:** every code step names its file, signatures and pinned values. The only algorithm shown is the pacer's.
3. **Type consistency:** `SourceClient(..., http=...)` injection is named the same in every connector; `QuoteBatch.failures`; `RETRYABLE`; `SourceStatus` fields match T3 throughout.
4. **Review Focus:** all 5 lines have pinning tests in T2, T3, T4 and T5.
5. **Proportion:** signatures and assertions only. Parser bodies are ported verbatim from the named source files rather than reproduced here.

---

## Task list

1. Dev venv and baseline; error vocabulary (`SourceError`, `RateLimited`, `Blocked`, `SourceDown`, `NotFound`, `AuthFailed`, `BadData`, `Incomplete`, `SourceCoolingDown`, all subclassing the legacy classes) and `redact()`.
2. `HostPacer` (thread-safe, works across event loops, honours pauses) and response/exception classification (`error_for_response`, `error_for_exception`, `parse_retry_after`, challenge markers); test support helpers.
3. `SourceStatus`/`SourceState`, async `StatusStore` with in-memory and JSON-file stores, `CircuitBreaker` (threshold 5, 60 s × 2, 6 h cap, one probe), registry plus `guarded()`, `expect()`.
4. `SourceClient` plus `RetryPolicy` (jittered retries for RateLimited/SourceDown only, Retry-After/x-ratelimit-reset, host pause, redirect loop → Blocked, 530 → SourceDown, redaction, breaker), the `with_retry` fix, package exports.
5. Yahoo connector: chart, daily bars, quote, quotes batch, FX rate and history, search, screener, ILA/GBp/ZAc and ^TNX/^TYX ×0.1, chart.error → NotFound, crypto symbol rule, yfinance bulk closes (`yahoo-bulk` extra).
6. CoinGecko, Polygon, Finnhub, Alpha Vantage (200 "Note" → RateLimited), ExchangeRate-API (v6/v4, key-in-path redaction).
7. CNN and alternative.me Fear & Greed, Wikipedia S&P 500 constituents (stdlib parser, ≥450 gate), MarketAux.
8. SEC: ticker list, EFTS search, Form 4 refs and XML, Form 4 parser port, edgartools `recent_filings` (`sec` extra), User-Agent rule, 403 → RateLimited.
9. Congress: House index (304/ETag) and PTR PDFs, Senate agreement/search/report, verbatim parser ports, one breaker per chamber (`congress` extra).
10. Arctic Shift (posts windows, comment trees, 422 → RateLimited, bounded retries) and the Reddit OAuth listing client.
11. Existing connector fixes: Polymarket, GNews, Twitter onto `SourceClient` (retries now run; GNews 403 → RateLimited), YouTube yt-dlp classification, Telegram/asyncpraw/pytrends error mapping, the live GNews test made offline.
12. Release 0.2.0: version bump, CHANGELOG, README "Source guard", API docs, compatibility checks, tag command for the controller.

## Spec ambiguities resolved

- **State "down":** `cooling_down` means the breaker is open; `down` means there are consecutive failures but no active cool-down (failing, or waiting for the probe); `ok` means no failures.
- **Async only:** there is no sync client. Every caller (Navigator, trender, the existing connectors) uses async httpx. The scripts become `asyncio.run` wrappers. Blocking libraries go through `asyncio.to_thread` under `guarded()`.
- **What trips the breaker:** RateLimited, Blocked, SourceDown, AuthFailed and BadData. NotFound counts as a success (the source answered). Incomplete and SourceCoolingDown are recorded but don't count.
- **Breaker defaults:** threshold 5, 60 s base doubling, cap 6 h. A long Retry-After extends the cool-down.
- **Legacy compatibility:** the new errors multiply-inherit the legacy classes (RateLimitError, DataFetchError, AuthenticationError) rather than replacing them through aliases.
- **403 overrides per source:** 403 is Blocked by default, but SEC 403 and GNews 403 are RateLimited (both sources use 403 to signal limits). Arctic Shift 422 and MarketAux 402 are RateLimited; CNN 418 is Blocked.
- **x-ratelimit-reset:** a value above 1e9 is an epoch; anything else is delta seconds. Retry-After also accepts an HTTP-date.
- **Yahoo blank currency:** returns `None` (trender's rule), not "USD"; Navigator applies its own default.
- **×10 yields:** the connector scales only ^TNX and ^TYX (the tickers Navigator scales today) and exposes `Quote.value_scale`. Navigator must drop its own scale.
- **Quote cache:** trender's 120 s chart-to-quote cache stays in the trender adapter (an app optimisation).
- **New connectors have no Collector/Result wrapper:** they return typed records or raise. Existing collectors keep their status results.
- **Form 4 XML parsing moves into the SEC connector.** It wasn't in the porting list, but the spec's Goal says connectors own decoding each source's format (same as Senate PTR parsing).
- **Reddit OAuth listing client added** (port of trender's httpx client) next to the asyncpraw collector, so trender's step 2 can move its Reddit reads.
- **`expect` signature:** `min_fraction_of=<expected total>` with `fraction=0.9` by default.
- **StatusStore:** async protocol (`load`, `save`, `load_all`). Success writes are throttled, and state is re-read every 30 s for multi-process apps. `JsonFileStatusStore` is included for the launchd scripts.
- **S&P 500:** parsed with the stdlib (no pandas/lxml) with a shape gate of at least 450 rows. The bundled fallback list stays in Navigator.
- **MarketAux sentiment** is returned raw; Navigator's `/10` stays in the app.
- **Arctic Shift retries:** at most 6 attempts with waits up to 300 s; the breaker handles long outages. This replaces the scripts' 20 tries (about an hour).
- **Test transport:** `httpx.MockTransport`, so no new dev dependency.

### Critical Files for Implementation
- /Users/ziv.a/repos_/_wt/collectors-source-layer/src/connectors/common/exceptions.py
- /Users/ziv.a/repos_/_wt/collectors-source-layer/src/connectors/common/http.py (existing `with_retry`; new siblings `source_client.py`, `breaker.py`, `pacing.py`, `classify.py`, `status.py`, `guard.py`)
- /Users/ziv.a/repos_/_wt/collectors-source-layer/src/connectors/polymarket/gamma_client.py
- /Users/ziv.a/repos_/_local-stack/src/trender/app/market_data/yahoo.py
- /Users/ziv.a/repos_/_local-stack/src/navigator/backend/app/providers/yahoo.py