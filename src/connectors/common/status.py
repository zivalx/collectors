"""Per-source health snapshots and the places they are kept."""

import json
import logging
import os
import re
import tempfile
import threading
from collections.abc import Mapping
from dataclasses import asdict, dataclass, fields, replace
from datetime import datetime, timezone
from enum import Enum
from pathlib import Path
from typing import Any, Protocol

logger = logging.getLogger(__name__)

_DATETIME_FIELDS = ("last_success_at", "last_failure_at", "cooldown_until")
# A UTC "Z", or an offset of hours only such as Postgres's "+00", after the time.
_SHORT_OFFSET = re.compile(r"(?:Z|([+-]\d{2}))$")


def _parse_datetime(value: Any) -> Any:
    """A datetime from a database or JSON. Datetimes pass; strings are parsed.

    Python 3.10's `fromisoformat` reads only its own `isoformat()` output, so a
    trailing "Z" or "+HH" is spelt out as "+HH:00" first.
    """
    if not isinstance(value, str):
        return value
    match = _SHORT_OFFSET.search(value, 10)  # not the date's own "-24"
    if match:
        value = value[: match.start()] + f"{match.group(1) or '+00'}:00"
    return datetime.fromisoformat(value)


class SourceState(str, Enum):
    OK = "ok"
    COOLING_DOWN = "cooling_down"
    DOWN = "down"


@dataclass(frozen=True)
class SourceStatus:
    source: str
    state: SourceState = SourceState.OK
    last_success_at: datetime | None = None
    last_failure_class: str | None = None
    last_failure_at: datetime | None = None
    last_error: str | None = None  # redacted, at most 300 characters
    consecutive_failures: int = 0
    cooldown_until: datetime | None = None

    def __post_init__(self) -> None:
        # A database may hand back naive datetimes; they are UTC.
        for name in _DATETIME_FIELDS:
            value = getattr(self, name)
            if value is None:
                continue
            if value.tzinfo is None:
                value = value.replace(tzinfo=timezone.utc)
            object.__setattr__(self, name, value.astimezone(timezone.utc))

    def refreshed(self, now: datetime) -> "SourceStatus":
        """A copy whose state is right for `now`."""
        if self.cooldown_until is not None and self.cooldown_until > now:
            state = SourceState.COOLING_DOWN
        elif self.consecutive_failures > 0:
            state = SourceState.DOWN
        else:
            state = SourceState.OK
        return replace(self, state=state)

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data["state"] = self.state.value
        for name in _DATETIME_FIELDS:
            if data[name] is not None:
                data[name] = data[name].isoformat()
        return data

    @classmethod
    def from_dict(cls, data: Mapping[str, Any]) -> "SourceStatus":
        # Unknown keys are skipped: a newer version may have written them.
        known = {field.name for field in fields(cls)}
        values = {key: value for key, value in data.items() if key in known}
        values["state"] = SourceState(values.get("state", SourceState.OK))
        for name in _DATETIME_FIELDS:
            if values.get(name) is not None:
                values[name] = _parse_datetime(values[name])
        return cls(**values)


class StatusStore(Protocol):
    """Where statuses live. Apps back this with their database."""

    async def load(self, source: str) -> SourceStatus | None: ...

    async def save(self, status: SourceStatus) -> None: ...

    async def load_all(self) -> list[SourceStatus]: ...


class InMemoryStatusStore:
    def __init__(self) -> None:
        self._statuses: dict[str, SourceStatus] = {}

    async def load(self, source: str) -> SourceStatus | None:
        return self._statuses.get(source)

    async def save(self, status: SourceStatus) -> None:
        self._statuses[status.source] = status

    async def load_all(self) -> list[SourceStatus]:
        return [self._statuses[name] for name in sorted(self._statuses)]


class JsonFileStatusStore:
    """One JSON object `{source: status}` in a file, for the local scripts.

    Writes are atomic. Two processes writing at once may lose an update.
    """

    def __init__(self, path: str | os.PathLike):
        self._path = Path(path)
        self._lock = threading.Lock()

    def _read(self) -> dict[str, Any]:
        try:
            data = json.loads(self._path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return {}
        except ValueError:  # bad JSON or bad encoding
            data = None
        if not isinstance(data, dict):
            logger.warning("ignoring unreadable status file %s", self._path)
            return {}
        return data

    async def load(self, source: str) -> SourceStatus | None:
        data = self._read().get(source)
        return None if data is None else SourceStatus.from_dict(data)

    async def save(self, status: SourceStatus) -> None:
        with self._lock:
            data = self._read()
            data[status.source] = status.to_dict()
            self._path.parent.mkdir(parents=True, exist_ok=True)
            handle, tmp = tempfile.mkstemp(dir=self._path.parent, suffix=".tmp")
            try:
                with os.fdopen(handle, "w", encoding="utf-8") as file:
                    json.dump(data, file)
                os.replace(tmp, self._path)
            except BaseException:
                os.unlink(tmp)
                raise

    async def load_all(self) -> list[SourceStatus]:
        data = self._read()
        return [SourceStatus.from_dict(data[name]) for name in sorted(data)]
