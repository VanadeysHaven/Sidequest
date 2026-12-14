"""Unit tests for the "remind later" render functions (D106, D109, D111, D113, D114) and
their hooks in `todo_embed` and `upcoming_embed` (pure: DTOs in, text/embeds out)."""

from datetime import UTC, datetime, timedelta

import pytest

from sidequest.bot import render
from sidequest.core.discord_time import ts
from sidequest.core.enums import OccurrenceStatus, TodoKind, TodoStatus
from sidequest.services.dto import OccurrenceView, PutOff, PutOffToken, TodoView, UpcomingItem

DUE = datetime(2030, 1, 7, 9, 0, tzinfo=UTC)
LATER = DUE + timedelta(hours=5)


def make_occurrence(**overrides: object) -> OccurrenceView:
    defaults: dict[str, object] = {
        "id": 7,
        "todo_id": 1,
        "due_at": DUE,
        "status": OccurrenceStatus.SENT,
        "late": False,
        "sent_at": DUE,
        "channel_id": None,
        "message_id": None,
        "remind_at": LATER,
        "put_off_count": 1,
    }
    return OccurrenceView(**{**defaults, **overrides})


def make_todo(**overrides: object) -> TodoView:
    defaults: dict[str, object] = {
        "id": 1,
        "guild_id": 5,
        "list_id": 1,
        "list_name": "Chores",
        "owner_id": 10,
        "title": "Water plants",
        "details": None,
        "kind": TodoKind.ONCE,
        "status": TodoStatus.OPEN,
        "timezone": "UTC",
        "due_at": DUE,
        "rule": None,
        "rule_description": None,
        "next_due_at": None,
        "pending_occurrence_id": None,
        "reminder": make_occurrence(),
        "assignee_ids": (),
        "subtasks": (),
        "created_at": DUE,
        "completed_at": None,
        "completed_by": None,
        "can_edit": True,
        "can_complete": True,
    }
    return TodoView(**{**defaults, **overrides})


def make_put_off(todo: TodoView) -> PutOff:
    token = PutOffToken(
        todo_id=todo.id, occurrence_id=7, remind_at=LATER, put_off_count=1, by=10, at=DUE
    )
    return PutOff(todo=todo, remind_at=LATER, undo=token)


def field(todo: TodoView, name: str) -> str | None:
    return next((f.value for f in render.todo_embed(todo).fields if f.name == name), None)


# --- replies (D111) ----------------------------------------------------------------------


def test_put_off_text_gives_time_and_relative_time() -> None:
    text = render.put_off_text(make_put_off(make_todo()))

    assert text == (
        f"⏰ **Water plants** will be reminded again {ts(LATER, 'f')} ({ts(LATER, 'R')})."
    )


def test_put_off_text_escapes_the_title() -> None:
    text = render.put_off_text(make_put_off(make_todo(title="**big** @everyone")))

    assert "\\*\\*big\\*\\*" in text
    assert "@everyone" not in text


def test_put_off_undone_text() -> None:
    assert render.put_off_undone_text(make_todo()) == (
        "↩️ Undone: **Water plants** is back in the reminders channel."
    )


# --- non-assignee question (D106) --------------------------------------------------------


@pytest.mark.parametrize(
    ("assignees", "expected"),
    [
        ((), "**Water plants** isn't assigned to you. Remind later anyway?"),
        ((1,), "**Water plants** is assigned to <@1>, not you. Remind later anyway?"),
        (
            (1, 2),
            "**Water plants** is assigned to <@1> and <@2>, not you. Remind later anyway?",
        ),
    ],
)
def test_remind_later_prompt(assignees: tuple[int, ...], expected: str) -> None:
    assert render.remind_later_prompt(make_todo(assignee_ids=assignees)) == expected


def test_check_off_prompt_keeps_its_question() -> None:
    assert render.check_off_prompt(make_todo(assignee_ids=(1,))).endswith("Check it off anyway?")


# --- form (D105) -------------------------------------------------------------------------


def test_time_label_names_the_zone() -> None:
    assert render.remind_later_time_label("Europe/Amsterdam") == "Time (Europe/Amsterdam)"


def test_time_label_fits_discords_45_chars() -> None:
    label = render.remind_later_time_label("A" * 60)

    assert len(label) == 45
    assert label.endswith("…")


# --- /todo show (D114) -------------------------------------------------------------------


def test_show_has_put_off_until_field_instead_of_reminder() -> None:
    todo = make_todo()

    assert field(todo, "Put off until") == f"{ts(LATER, 'f')}, was due {ts(DUE, 'f')}"
    assert field(todo, "Reminder") is None


def test_show_without_put_off_keeps_reminder_field() -> None:
    todo = make_todo(reminder=make_occurrence(remind_at=None, put_off_count=1))

    assert field(todo, "Put off until") is None
    assert field(todo, "Reminder") is not None


def test_put_off_field_without_reminder_is_none() -> None:
    assert render.put_off_field(make_todo(reminder=None)) is None


# --- /todo upcoming (D113) ---------------------------------------------------------------


def pending_item(occurrence_id: int, title: str, **todo: object) -> UpcomingItem:
    return UpcomingItem(
        occurrence_id=occurrence_id, due_at=DUE, todo=make_todo(title=title, **todo)
    )


def put_off_item(occurrence_id: int, title: str, **todo: object) -> UpcomingItem:
    return UpcomingItem(
        occurrence_id=occurrence_id,
        due_at=LATER,
        was_due_at=DUE,
        todo=make_todo(title=title, **todo),
    )


def test_upcoming_row_for_put_off_item() -> None:
    assert render.upcoming_when(put_off_item(7, "A")) == (
        f"⏰ {ts(LATER, 'f')} (put off, was due {ts(DUE, 'f')})"
    )


def test_upcoming_row_for_pending_item_is_unchanged() -> None:
    assert render.upcoming_when(pending_item(8, "B")) == f"{ts(DUE, 'f')} ({ts(DUE, 'R')})"


def test_upcoming_embed_shows_put_off_rows() -> None:
    embed = render.upcoming_embed([put_off_item(7, "A"), pending_item(8, "B")], "Chores", 7, 25)

    lines = (embed.description or "").splitlines()
    assert lines[0].startswith("`1.` ⏰ ")
    assert "(put off, was due" in lines[0]
    assert "put off" not in lines[1]


def test_remind_later_options_only_put_off_items_the_viewer_may_check_off() -> None:
    items = [
        pending_item(1, "Pending"),
        put_off_item(2, "Mine"),
        put_off_item(3, "Not mine", can_complete=False),
        put_off_item(4, "Also mine"),
    ]

    options = render.remind_later_options(items)

    assert [(o.label, o.value) for o in options] == [("2. Mine", "2"), ("4. Also mine", "4")]


def test_undo_options_show_the_put_off_mark() -> None:
    options = render.undo_options(["Checked", f"{render.UNDO_PUT_OFF_MARK}Put off"])

    assert [o.label for o in options] == ["1. ⏰ Put off", "2. Checked"]
