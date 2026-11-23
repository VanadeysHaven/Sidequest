"""Migration 0004: daily rules become weekly rules on every day (D99, D100).

Synchronous like test_migrations.py: Alembic's env.py runs its own event loop.
"""

import asyncio
import json
from collections.abc import Iterator, Sequence
from typing import Any

import pytest
from alembic import command
from sqlalchemy import Row, text
from sqlalchemy.ext.asyncio import create_async_engine
from sqlalchemy.pool import NullPool

from sidequest.core.recurrence import every_day, from_json
from sidequest.db.migrate import alembic_config

GUILD = 111
ALL_DAYS = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"]


def _run(url: str, sql: str, params: dict[str, Any] | None = None) -> Sequence[Row[Any]]:
    async def run() -> Sequence[Row[Any]]:
        engine = create_async_engine(url, poolclass=NullPool)
        try:
            async with engine.begin() as conn:
                result = await conn.execute(text(sql), params or {})
                return result.all() if result.returns_rows else []
        finally:
            await engine.dispose()

    return asyncio.run(run())


def _insert_list(url: str) -> int:
    row = _run(
        url,
        "INSERT INTO todo_lists (guild_id, name) VALUES (:g, 'Default List') RETURNING id",
        {"g": GUILD},
    )
    return int(row[0][0])


def _insert_todo(
    url: str,
    list_id: int,
    title: str,
    kind: str,
    recurrence: dict[str, Any] | None,
    status: str = "open",
) -> int:
    row = _run(
        url,
        "INSERT INTO todos "
        "(guild_id, list_id, owner_id, title, kind, timezone, recurrence, status) "
        "VALUES (:g, :l, 5, :title, :kind, 'UTC', CAST(:rec AS jsonb), :status) RETURNING id",
        {
            "g": GUILD,
            "l": list_id,
            "title": title,
            "kind": kind,
            "rec": None if recurrence is None else json.dumps(recurrence),
            "status": status,
        },
    )
    return int(row[0][0])


def _recurrences(url: str) -> dict[int, dict[str, Any] | None]:
    rows = _run(url, "SELECT id, recurrence::text FROM todos")
    return {int(r[0]): None if r[1] is None else json.loads(r[1]) for r in rows}


@pytest.fixture
def at_0003(migrated_database: str) -> Iterator[str]:
    """The test database downgraded to 0003 (a no-op for 0004); back at head and emptied after."""
    cfg = alembic_config(migrated_database)
    command.downgrade(cfg, "0003")
    try:
        yield migrated_database
    finally:
        command.upgrade(cfg, "head")
        _run(
            migrated_database,
            "TRUNCATE todos, todo_lists, user_settings, guild_settings, user_guild_settings "
            "RESTART IDENTITY CASCADE",
        )


def test_upgrade_converts_daily_rules_of_every_status(at_0003: str) -> None:
    url = at_0003
    list_id = _insert_list(url)
    daily = {"type": "daily", "times": ["08:00"]}
    open_id = _insert_todo(url, list_id, "Bins", "recurring", daily)
    done_id = _insert_todo(url, list_id, "Plants", "recurring", daily, status="done")
    cancelled_id = _insert_todo(url, list_id, "Post", "recurring", daily, status="cancelled")

    command.upgrade(alembic_config(url), "0004")

    expected = {"type": "weekly", "weekdays": ALL_DAYS, "times": ["08:00"]}
    recurrences = _recurrences(url)
    assert recurrences[open_id] == expected
    assert recurrences[done_id] == expected
    assert recurrences[cancelled_id] == expected


@pytest.mark.parametrize(
    "daily",
    [
        pytest.param(
            {
                "type": "daily",
                "times": ["08:00", "20:00"],
                "start": "2026-11-20",
                "end": "2026-12-31",
                "suspended": [{"start": "2026-11-25", "end": "2026-11-27"}],
            },
            id="all-keys-kept",
        ),
        pytest.param({"type": "daily", "times": ["07:30"], "start": "2026-11-20"}, id="start-only"),
    ],
)
def test_upgrade_keeps_the_other_keys(at_0003: str, daily: dict[str, Any]) -> None:
    url = at_0003
    list_id = _insert_list(url)
    todo_id = _insert_todo(url, list_id, "Bins", "recurring", daily)

    command.upgrade(alembic_config(url), "0004")

    assert _recurrences(url)[todo_id] == {**daily, "type": "weekly", "weekdays": ALL_DAYS}


@pytest.mark.parametrize(
    ("kind", "rule"),
    [
        pytest.param(
            "recurring",
            {
                "type": "weekly",
                "weekdays": ["mon"],
                "times": ["12:00"],
                "every": 2,
                "start": "2026-11-16",
            },
            id="weekly",
        ),
        pytest.param(
            "recurring",
            {"type": "monthly", "week": 1, "weekday": "sun", "times": ["12:00"]},
            id="monthly",
        ),
        pytest.param(
            "recurring",
            {"type": "monthly_day", "day": 15, "times": ["09:00"]},
            id="monthly-day",
        ),
        pytest.param("once", None, id="one-time-untimed"),
    ],
)
def test_upgrade_leaves_other_rules_untouched(
    at_0003: str, kind: str, rule: dict[str, Any] | None
) -> None:
    url = at_0003
    list_id = _insert_list(url)
    todo_id = _insert_todo(url, list_id, "Thing", kind, rule)

    command.upgrade(alembic_config(url), "0004")

    assert _recurrences(url)[todo_id] == rule


def test_converted_rows_load_as_every_day_rules(at_0003: str) -> None:
    url = at_0003
    list_id = _insert_list(url)
    todo_id = _insert_todo(url, list_id, "Bins", "recurring", {"type": "daily", "times": ["08:00"]})

    command.upgrade(alembic_config(url), "0004")

    converted = _recurrences(url)[todo_id]
    assert converted is not None
    assert from_json(converted) == every_day(["08:00"])


def test_downgrade_leaves_converted_rows_weekly(at_0003: str) -> None:
    url = at_0003
    cfg = alembic_config(url)
    list_id = _insert_list(url)
    _insert_todo(url, list_id, "Bins", "recurring", {"type": "daily", "times": ["08:00"]})
    command.upgrade(cfg, "0004")
    before = _recurrences(url)

    command.downgrade(cfg, "0003")

    assert _recurrences(url) == before
    assert all(rule is not None and rule["type"] == "weekly" for rule in before.values())
