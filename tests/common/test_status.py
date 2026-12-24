from datetime import datetime, timedelta, timezone

import pytest

from connectors.common import guard
from connectors.common.breaker import CircuitBreaker
from connectors.common.exceptions import SourceDown
from connectors.common.status import (
    InMemoryStatusStore,
    JsonFileStatusStore,
    SourceState,
    SourceStatus,
)
from tests.support import FakeClock


@pytest.fixture
def clock():
    return FakeClock()


async def ok():
    return "ok"


async def test_snapshot_fields_after_failure(clock):
    b = CircuitBreaker("s", store=InMemoryStatusStore(), now=clock.now)

    async def down():
        raise SourceDown("HTTP 530")

    with pytest.raises(SourceDown):
        await b.run(down)
    s = await b.status()
    assert (s.source, s.last_failure_class, s.last_failure_at, s.consecutive_failures) == (
        "s",
        "SourceDown",
        clock.now(),
        1,
    )
    assert s.last_error == "HTTP 530"
    assert s.state is SourceState.DOWN


def test_status_round_trips_dict(clock):
    s = SourceStatus(
        "s", SourceState.COOLING_DOWN, consecutive_failures=4, cooldown_until=clock.now()
    )
    assert SourceStatus.from_dict(s.to_dict()) == s
    assert s.to_dict()["state"] == "cooling_down"
    assert s.to_dict()["cooldown_until"] == clock.now().isoformat()


async def test_json_file_store_round_trip(tmp_path):
    st = JsonFileStatusStore(tmp_path / "status.json")
    assert await st.load_all() == [] and await st.load("a") is None
    await st.save(SourceStatus("a"))
    await st.save(SourceStatus("b"))
    again = JsonFileStatusStore(tmp_path / "status.json")
    assert [x.source for x in await again.load_all()] == ["a", "b"]
    assert await again.load("a") == SourceStatus("a")
    assert [p.name for p in tmp_path.iterdir()] == ["status.json"]


def test_from_dict_ignores_unknown_keys():
    data = {**SourceStatus("s").to_dict(), "added_later": 1}
    assert SourceStatus.from_dict(data) == SourceStatus("s")


def test_naive_datetimes_become_utc():
    data = {**SourceStatus("s").to_dict(), "cooldown_until": "2026-12-24T12:00:00"}
    expected = datetime(2026, 12, 24, 12, tzinfo=timezone.utc)
    assert SourceStatus.from_dict(data).cooldown_until == expected
    built = SourceStatus("s", last_success_at=datetime(2026, 12, 24, 12))
    assert built.last_success_at == expected


@pytest.mark.parametrize("content", [b"", b"{not json", b"[1]", b"\xff\xfe"])
async def test_json_file_store_treats_unreadable_file_as_empty(tmp_path, caplog, content):
    path = tmp_path / "status.json"
    path.write_bytes(content)
    store = JsonFileStatusStore(path)
    assert await store.load_all() == [] and await store.load("a") is None
    assert "status.json" in caplog.text
    await store.save(SourceStatus("a"))
    assert await store.load_all() == [SourceStatus("a")]


async def test_source_statuses_lists_registry_sources():
    guard.configure(store=InMemoryStatusStore())
    await guard.breaker_for("yahoo").run(ok)
    assert [s.source for s in await guard.source_statuses()] == ["yahoo"]


async def test_source_statuses_merges_store_sorted_and_refreshed(clock):
    store = InMemoryStatusStore()
    await store.save(
        SourceStatus("z", SourceState.COOLING_DOWN, cooldown_until=clock.now())
    )
    guard.configure(store=store, now=clock.now)
    await guard.breaker_for("a").run(ok)
    statuses = await guard.source_statuses()
    assert [(s.source, s.state) for s in statuses] == [
        ("a", SourceState.OK),
        ("z", SourceState.OK),
    ]


async def test_source_statuses_survives_broken_store(caplog):
    class Broken(InMemoryStatusStore):
        async def load_all(self):
            raise RuntimeError("db down")

    guard.configure(store=Broken())
    await guard.breaker_for("yahoo").run(ok)
    assert [s.source for s in await guard.source_statuses()] == ["yahoo"]
    assert "db down" in caplog.text


def test_configure_rebuilds_breakers_and_reset_restores_defaults():
    before, pacer = guard.breaker_for("s"), guard.default_pacer()
    assert guard.breaker_for("s") is before
    guard.configure(store=InMemoryStatusStore())
    assert guard.breaker_for("s") is not before
    guard.reset_registry()
    assert guard.default_pacer() is not pacer


def test_from_dict_keeps_datetime_values():
    # asyncpg, psycopg and SQLAlchemy hand back datetimes for timestamptz columns.
    aware = datetime(2026, 12, 24, 14, tzinfo=timezone(timedelta(hours=2)))
    naive = datetime(2026, 12, 24, 12)
    data = {
        **SourceStatus("s").to_dict(),
        "last_success_at": aware,
        "cooldown_until": naive,
    }
    expected = datetime(2026, 12, 24, 12, tzinfo=timezone.utc)
    status = SourceStatus.from_dict(data)
    assert status.last_success_at == expected and status.cooldown_until == expected
    assert status.cooldown_until.tzinfo is timezone.utc


@pytest.mark.parametrize(
    "text",
    [
        "2026-12-24T12:00:00Z",
        "2026-12-24T12:00:00.250000Z",
        "2026-12-24 12:00:00+00",
        "2026-12-24T14:00:00+02",
        "2026-12-24T12:00:00+00:00",
    ],
)
def test_from_dict_parses_z_and_short_offsets(text):
    data = {**SourceStatus("s").to_dict(), "last_failure_at": text}
    parsed = SourceStatus.from_dict(data).last_failure_at
    assert parsed.replace(microsecond=0) == datetime(2026, 12, 24, 12, tzinfo=timezone.utc)


def test_from_dict_date_only_string_is_midnight_utc():
    data = {**SourceStatus("s").to_dict(), "last_failure_at": "2026-12-24"}
    expected = datetime(2026, 12, 24, tzinfo=timezone.utc)
    assert SourceStatus.from_dict(data).last_failure_at == expected


async def test_readme_database_store_example_round_trips(clock):
    rows = {}

    class FakeDb:
        """Hands back datetimes, as a database driver does for timestamptz."""

        async def get_status(self, source):
            return rows.get(source)

        async def upsert_status(self, source, data):
            rows[source] = {
                key: datetime.fromisoformat(value) if key.endswith(("_at", "_until")) and value else value
                for key, value in data.items()
            }

        async def all_statuses(self):
            return list(rows.values())

    db = FakeDb()

    class DbStatusStore:  # as in README "StatusStore"
        async def load(self, source):
            row = await db.get_status(source)
            return None if row is None else SourceStatus.from_dict(row)

        async def save(self, status):
            await db.upsert_status(status.source, status.to_dict())

        async def load_all(self):
            return [SourceStatus.from_dict(row) for row in await db.all_statuses()]

    async def down():
        raise SourceDown("HTTP 503")

    guard.configure(store=DbStatusStore(), now=clock.now)
    with pytest.raises(SourceDown):
        await guard.breaker_for("s").run(down)
    assert isinstance(rows["s"]["last_failure_at"], datetime)
    # A fresh process: the stored row loads and is listed.
    guard.configure(store=DbStatusStore(), now=clock.now)
    [status] = await guard.source_statuses()
    assert (status.source, status.consecutive_failures, status.last_failure_at) == (
        "s",
        1,
        clock.now(),
    )
