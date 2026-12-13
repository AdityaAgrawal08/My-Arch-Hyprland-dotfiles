from __future__ import annotations

import math
import re
import uuid
from dataclasses import asdict, dataclass, field
from datetime import date
from typing import Any

# Every persisted ID is a uuid4 hex string. Validating it on load keeps
# attacker-controlled state from reaching systemd unit names and argv.
ID_PATTERN = re.compile(r"^[0-9a-f]{32}$")
# 2100-01-01T00:00:00Z: anything outside the epoch..2100 window is corruption.
MAX_TIMESTAMP = 4_102_444_800.0


def new_id() -> str:
    return uuid.uuid4().hex


def valid_id(value: Any) -> bool:
    return isinstance(value, str) and ID_PATTERN.fullmatch(value) is not None


def _as_id(value: Any) -> str:
    return value if valid_id(value) else new_id()


def _as_str(value: Any) -> str:
    return "" if value is None else str(value)


def _as_float(value: Any) -> float:
    try:
        result = float(value)
    except (TypeError, ValueError):
        return 0.0
    return result if math.isfinite(result) else 0.0


def _as_timestamp(value: Any) -> float:
    """Parse a wall-clock timestamp, mapping NaN/inf/out-of-range to 0."""
    result = _as_float(value)
    return result if 0.0 <= result <= MAX_TIMESTAMP else 0.0


@dataclass
class Subtask:
    id: str = field(default_factory=new_id)
    name: str = ""
    completed: bool = False

    @classmethod
    def from_dict(cls, data: Any) -> "Subtask":
        data = data if isinstance(data, dict) else {}
        return cls(
            id=_as_id(data.get("id")),
            name=_as_str(data.get("name")),
            completed=bool(data.get("completed", False)),
        )


@dataclass
class Todo:
    id: str = field(default_factory=new_id)
    name: str = ""
    description: str = ""
    completed: bool = False
    subtasks: list[Subtask] = field(default_factory=list)

    @classmethod
    def from_dict(cls, data: Any) -> "Todo":
        data = data if isinstance(data, dict) else {}
        return cls(
            id=_as_id(data.get("id")),
            name=_as_str(data.get("name")),
            description=_as_str(data.get("description")),
            completed=bool(data.get("completed", False)),
            subtasks=[
                Subtask.from_dict(item) for item in _as_list(data.get("subtasks"))
            ],
        )

    def sync_completion(self) -> None:
        """A task with subtasks is complete only when all subtasks are."""
        if self.subtasks:
            self.completed = all(subtask.completed for subtask in self.subtasks)


@dataclass
class Event:
    id: str = field(default_factory=new_id)
    name: str = ""
    description: str = ""
    end_at: float = 0.0
    notify_at: float = 0.0
    completed: bool = False
    notified: bool = False
    dismissed: bool = False
    snoozed: bool = False

    @classmethod
    def from_dict(cls, data: Any) -> "Event":
        data = data if isinstance(data, dict) else {}
        return cls(
            id=_as_id(data.get("id")),
            name=_as_str(data.get("name")),
            description=_as_str(data.get("description")),
            end_at=_as_timestamp(data.get("end_at")),
            notify_at=_as_timestamp(data.get("notify_at")),
            completed=bool(data.get("completed", False)),
            notified=bool(data.get("notified", False)),
            dismissed=bool(data.get("dismissed", False)),
            snoozed=bool(data.get("snoozed", False)),
        )


@dataclass
class CalendarSelection:
    selected: str = ""
    year: int = 0
    month: int = 0

    @classmethod
    def from_dict(cls, data: Any) -> "CalendarSelection":
        data = data if isinstance(data, dict) else {}
        today = date.today()
        try:
            year = int(data.get("year") or today.year)
        except (TypeError, ValueError):
            year = today.year
        try:
            month = int(data.get("month") or today.month)
        except (TypeError, ValueError):
            month = today.month
        if not 1 <= month <= 12:
            month = today.month
        if not 1900 <= year <= 2200:
            year = today.year
        return cls(
            selected=_as_str(data.get("selected")) or today.isoformat(),
            year=year,
            month=month,
        )


@dataclass
class DashboardState:
    version: int = 1
    todos: list[Todo] = field(default_factory=list)
    events: list[Event] = field(default_factory=list)
    calendar: CalendarSelection = field(default_factory=CalendarSelection)

    @property
    def active_todos(self) -> int:
        return sum(1 for todo in self.todos if not todo.completed)

    def to_dict(self) -> dict[str, Any]:
        return {
            "version": self.version,
            "todos": [asdict(todo) for todo in self.todos],
            "events": [asdict(event) for event in self.events],
            "calendar": asdict(self.calendar),
        }

    @classmethod
    def from_dict(cls, data: Any) -> "DashboardState":
        data = data if isinstance(data, dict) else {}
        try:
            version = int(data.get("version") or 1)
        except (TypeError, ValueError):
            version = 1
        return cls(
            version=version if version > 0 else 1,
            todos=[Todo.from_dict(item) for item in _as_list(data.get("todos"))],
            events=[Event.from_dict(item) for item in _as_list(data.get("events"))],
            calendar=CalendarSelection.from_dict(data.get("calendar")),
        )


def _as_list(value: Any) -> list[Any]:
    return value if isinstance(value, list) else []
