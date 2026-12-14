"""Service-level tests for "remind later" (D105–D115): bounds, rights, coming back, the next
occurrence winning, undo, check-off while put off, recovery and upcoming."""

from datetime import UTC, date, datetime, time, timedelta

import pytest
from sqlalchemy import select

from sidequest.core.enums import OccurrenceStatus, TodoStatus
from sidequest.core.errors import Forbidden, InPast, InvalidOperation, InvalidTime
from sidequest.core.limits import UNDO_WINDOW
from sidequest.core.recurrence import every_day
from sidequest.db.models import Occurrence
from sidequest.services import lists, occurrences, put_off, settings, subtasks, todos, undo
from sidequest.services.actor import Actor
from sidequest.services.dto import DueInput, TodoPatch
from sidequest.services.effects import DeleteMessage
from sidequest.services.uow import Uow
from tests.support.clock import FixedClock

GUILD = 100
OWNER = 1
OTHER = 2
MANAGER = 9
CHANNEL = 555
MESSAGE = 777


def member(user_id: int, manage: bool = False) -> Actor:
    return Actor(user_id=user_id, guild_id=GUILD, can_manage_guild=manage, origin="discord")


ACTOR = member(OWNER)
OTHER_ACTOR = member(OTHER)
MANAGER_ACTOR = member(MANAGER, True)


def utc(day: int, hour: int, minute: int = 0, month: int = 1, year: int = 2030) -> datetime:
    return datetime(year, month, day, hour, minute, tzinfo=UTC)


def at(hh: int, mm: int = 0, d: date | None = None) -> DueInput:
    return DueInput(date=d, time=time(hh, mm))


async def _occ(uow: Uow, occ_id: int) -> Occurrence:
    occ = await uow.session.get(Occurrence, occ_id, populate_existing=True)
    assert occ is not None
    return occ


async def _sent_daily(
    uow: Uow, clock: FixedClock, title: str = "stretch", list_id: int | None = None
) -> tuple[int, int]:
    """A daily 09:30 to-do whose reminder went out Mon 2030-01-07 09:30 and was posted.
    Returns (todo id, sent occurrence id); the next one is Tue 09:30."""
    await settings.set_reminder_channel(uow, MANAGER_ACTOR, CHANNEL)
    out = await todos.create_recurring(
        uow, ACTOR, list_id=list_id, title=title, rule=every_day(["09:30"])
    )
    clock.set(utc(7, 9, 30))
    [reminder] = await occurrences.claim_due(uow, clock.now())
    await occurrences.attach_message(uow, reminder.occurrence.id, CHANNEL, MESSAGE)
    return out.value.id, reminder.occurrence.id


async def _sent_once(uow: Uow, clock: FixedClock) -> tuple[int, int]:
    """A one-time to-do due Mon 10:00 whose reminder was claimed but not yet posted (it
    has no next occurrence)."""
    await settings.set_reminder_channel(uow, MANAGER_ACTOR, CHANNEL)
    out = await todos.create_once(uow, ACTOR, title="water", due=at(10))
    clock.set(utc(7, 10))
    [reminder] = await occurrences.claim_due(uow, clock.now())
    return out.value.id, reminder.occurrence.id


# --- putting off -------------------------------------------------------------------------


async def test_put_off_deletes_the_message_and_records_the_time(
    uow: Uow, clock: FixedClock
) -> None:
    _, occ_id = await _sent_daily(uow, clock)
    out = await put_off.put_off(uow, ACTOR, occ_id, at(12))

    assert out.effects == [DeleteMessage(channel_id=CHANNEL, message_id=MESSAGE)]
    assert out.changed_schedule is True
    assert out.value.remind_at == utc(7, 12)
    assert out.value.todo.put_off_until == utc(7, 12)
    occ = await _occ(uow, occ_id)
    assert occ.status == OccurrenceStatus.SENT
    assert (occ.channel_id, occ.message_id) == (None, None)
    assert occ.remind_at == utc(7, 12)
    assert occ.put_off_count == 1
    token = out.value.undo
    assert (token.occurrence_id, token.put_off_count, token.by) == (occ_id, 1, OWNER)


async def test_must_be_strictly_before_the_next_occurrence(uow: Uow, clock: FixedClock) -> None:
    _, occ_id = await _sent_daily(uow, clock)
    with pytest.raises(InvalidOperation, match="before the next reminder"):
        await put_off.put_off(uow, ACTOR, occ_id, at(9, 30, date(2030, 1, 8)))
    out = await put_off.put_off(uow, ACTOR, occ_id, at(9, 29, date(2030, 1, 8)))
    assert out.value.remind_at == utc(8, 9, 29)


async def test_time_only_rolls_to_tomorrow(uow: Uow, clock: FixedClock) -> None:
    _, occ_id = await _sent_daily(uow, clock)
    out = await put_off.put_off(uow, ACTOR, occ_id, at(9, 15))  # passed today: tomorrow
    assert out.value.remind_at == utc(8, 9, 15)
    with pytest.raises(InvalidOperation, match="before the next reminder"):
        await put_off.put_off(uow, ACTOR, occ_id, at(9, 30))  # tomorrow 09:30 = the next one


async def test_past_moment_is_refused(uow: Uow, clock: FixedClock) -> None:
    _, occ_id = await _sent_daily(uow, clock)
    with pytest.raises(InPast):
        await put_off.put_off(uow, ACTOR, occ_id, at(9, 0, date(2030, 1, 7)))


async def test_time_is_required(uow: Uow, clock: FixedClock) -> None:
    _, occ_id = await _sent_daily(uow, clock)
    with pytest.raises(InvalidTime):
        await put_off.put_off(uow, ACTOR, occ_id, DueInput())


async def test_without_a_next_occurrence_up_to_a_year(uow: Uow, clock: FixedClock) -> None:
    _, occ_id = await _sent_once(uow, clock)
    with pytest.raises(InvalidOperation, match="more than a year"):
        await put_off.put_off(uow, ACTOR, occ_id, at(10, 0, date(2031, 1, 9)))
    out = await put_off.put_off(uow, ACTOR, occ_id, at(10, 0, date(2030, 12, 1)))
    assert out.value.remind_at == utc(1, 10, month=12)


async def test_pending_occurrence_cannot_be_put_off(uow: Uow, clock: FixedClock) -> None:
    todo_id, _ = await _sent_daily(uow, clock)
    pending_id = (await todos.get(uow, ACTOR, todo_id)).pending_occurrence_id
    assert pending_id is not None
    with pytest.raises(InvalidOperation, match="gone out"):
        await put_off.put_off(uow, ACTOR, pending_id, at(12))


async def test_checked_off_reminder_cannot_be_put_off(uow: Uow, clock: FixedClock) -> None:
    _, occ_id = await _sent_daily(uow, clock)
    await occurrences.complete_occurrence(uow, ACTOR, occ_id)
    with pytest.raises(InvalidOperation, match="already checked off"):
        await put_off.put_off(uow, ACTOR, occ_id, at(12))


async def test_same_rights_as_checking_off(uow: Uow, clock: FixedClock) -> None:
    lst = await lists.create(uow, ACTOR, "Work")
    _, occ_id = await _sent_daily(uow, clock, list_id=lst.id)
    with pytest.raises(Forbidden):
        await put_off.put_off(uow, OTHER_ACTOR, occ_id, at(12))
    assert (await _occ(uow, occ_id)).remind_at is None
    out = await put_off.put_off(uow, MANAGER_ACTOR, occ_id, at(12))
    assert out.value.remind_at == utc(7, 12)


async def test_put_off_again_moves_the_time(uow: Uow, clock: FixedClock) -> None:
    _, occ_id = await _sent_daily(uow, clock)
    await put_off.put_off(uow, ACTOR, occ_id, at(12))
    out = await put_off.put_off(uow, ACTOR, occ_id, at(13))
    assert out.effects == []  # no message while put off
    occ = await _occ(uow, occ_id)
    assert (occ.remind_at, occ.put_off_count) == (utc(7, 13), 2)


# --- coming back -------------------------------------------------------------------------


async def test_comes_back_at_its_time_with_ticks_kept(uow: Uow, clock: FixedClock) -> None:
    todo_id, occ_id = await _sent_daily(uow, clock)
    added = await subtasks.add(uow, ACTOR, todo_id, ["arms", "toes"])
    await subtasks.toggle(uow, ACTOR, added.value.subtasks[0].id)
    await put_off.put_off(uow, ACTOR, occ_id, at(12))
    assert await occurrences.next_due_at(uow) == utc(7, 12)

    clock.set(utc(7, 11, 59))
    assert await occurrences.claim_put_off(uow, clock.now()) == []

    clock.set(utc(7, 12))
    [back] = await occurrences.claim_put_off(uow, clock.now())
    assert back.occurrence.id == occ_id
    assert back.occurrence.put_off_count == 1
    assert back.occurrence.remind_at is None
    assert back.channel_id == CHANNEL
    occ = await _occ(uow, occ_id)
    assert (occ.status, occ.remind_at, occ.sent_at) == (OccurrenceStatus.SENT, None, utc(7, 12))
    view = await todos.get(uow, ACTOR, todo_id)
    assert [s.done for s in view.subtasks] == [True, False]

    await occurrences.attach_message(uow, occ_id, CHANNEL, MESSAGE + 1)
    assert (await _occ(uow, occ_id)).message_id == MESSAGE + 1


async def test_next_occurrence_wins(uow: Uow, clock: FixedClock) -> None:
    todo_id, occ_id = await _sent_daily(uow, clock)
    await put_off.put_off(uow, ACTOR, occ_id, at(9, 0, date(2030, 1, 8)))
    await todos.edit(uow, ACTOR, todo_id, TodoPatch(rule=every_day(["08:00"])))

    clock.set(utc(8, 8))
    [fired] = await occurrences.claim_due(uow, clock.now())
    assert fired.occurrence.id != occ_id
    assert fired.effects == []  # the put-off one has no message
    occ = await _occ(uow, occ_id)
    assert (occ.status, occ.remind_at) == (OccurrenceStatus.MISSED, None)

    clock.set(utc(8, 9))
    assert await occurrences.claim_put_off(uow, clock.now()) == []


async def test_recovery_ignores_put_off_reminders(uow: Uow, clock: FixedClock) -> None:
    _, occ_id = await _sent_daily(uow, clock)
    await put_off.put_off(uow, ACTOR, occ_id, at(12))
    clock.set(utc(7, 11))
    assert await occurrences.unposted_sent(uow, clock.now()) == []


async def test_message_posted_while_put_off_is_deleted(uow: Uow, clock: FixedClock) -> None:
    _, occ_id = await _sent_once(uow, clock)
    await put_off.put_off(uow, ACTOR, occ_id, at(12))
    out = await occurrences.attach_message(uow, occ_id, CHANNEL, MESSAGE)
    assert out.effects == [DeleteMessage(channel_id=CHANNEL, message_id=MESSAGE)]
    assert (await _occ(uow, occ_id)).message_id is None


async def test_failed_post_does_not_fail_a_put_off_reminder(uow: Uow, clock: FixedClock) -> None:
    _, occ_id = await _sent_once(uow, clock)
    await put_off.put_off(uow, ACTOR, occ_id, at(12))
    await occurrences.mark_failed(uow, occ_id, occurrences.FAILURE_ERROR)
    occ = await _occ(uow, occ_id)
    assert (occ.status, occ.remind_at) == (OccurrenceStatus.SENT, utc(7, 12))


# --- undo --------------------------------------------------------------------------------


async def test_undo_brings_it_back_now(uow: Uow, clock: FixedClock) -> None:
    _, occ_id = await _sent_daily(uow, clock)
    token = (await put_off.put_off(uow, ACTOR, occ_id, at(12))).value.undo
    clock.set(utc(7, 10))

    out = await put_off.undo_put_off(uow, ACTOR, token)
    assert out.value.repost is not None
    assert out.value.repost.occurrence.id == occ_id
    occ = await _occ(uow, occ_id)
    assert (occ.status, occ.remind_at, occ.sent_at) == (OccurrenceStatus.SENT, None, utc(7, 10))

    with pytest.raises(InvalidOperation, match="already back"):
        await put_off.undo_put_off(uow, ACTOR, token)


async def test_undo_only_by_the_person_who_put_it_off(uow: Uow, clock: FixedClock) -> None:
    _, occ_id = await _sent_daily(uow, clock)
    token = (await put_off.put_off(uow, ACTOR, occ_id, at(12))).value.undo
    with pytest.raises(Forbidden):
        await put_off.undo_put_off(uow, MANAGER_ACTOR, token)


async def test_undo_window(uow: Uow, clock: FixedClock) -> None:
    _, occ_id = await _sent_daily(uow, clock)
    token = (await put_off.put_off(uow, ACTOR, occ_id, at(9, 0, date(2030, 1, 8)))).value.undo
    clock.set(utc(7, 9, 30) + UNDO_WINDOW + timedelta(minutes=1))
    with pytest.raises(InvalidOperation, match="2 hours"):
        await put_off.undo_put_off(uow, ACTOR, token)


async def test_undo_refused_after_put_off_again(uow: Uow, clock: FixedClock) -> None:
    _, occ_id = await _sent_daily(uow, clock)
    token = (await put_off.put_off(uow, ACTOR, occ_id, at(12))).value.undo
    await put_off.put_off(uow, ACTOR, occ_id, at(12))  # same time, put off again
    with pytest.raises(InvalidOperation, match="put off again"):
        await put_off.undo_put_off(uow, ACTOR, token)


async def test_undo_refused_after_check_off(uow: Uow, clock: FixedClock) -> None:
    _, occ_id = await _sent_daily(uow, clock)
    token = (await put_off.put_off(uow, ACTOR, occ_id, at(12))).value.undo
    await occurrences.complete_occurrence(uow, ACTOR, occ_id)
    with pytest.raises(InvalidOperation, match="already checked off"):
        await put_off.undo_put_off(uow, ACTOR, token)


# --- check-off while put off (D115) ------------------------------------------------------


async def test_check_off_while_put_off_and_undo_reposts_now(uow: Uow, clock: FixedClock) -> None:
    todo_id, occ_id = await _sent_daily(uow, clock)
    await put_off.put_off(uow, ACTOR, occ_id, at(12))
    checked = await todos.complete(uow, ACTOR, todo_id)
    assert checked.effects == []
    occ = await _occ(uow, occ_id)
    assert (occ.status, occ.remind_at) == (OccurrenceStatus.DONE, None)

    clock.set(utc(7, 10))
    undone = await undo.undo(uow, ACTOR, checked.value.undo)
    assert undone.value.repost is not None
    occ = await _occ(uow, occ_id)
    assert (occ.status, occ.remind_at) == (OccurrenceStatus.SENT, None)


async def test_one_time_check_off_while_put_off_marks_it_done(uow: Uow, clock: FixedClock) -> None:
    todo_id, occ_id = await _sent_once(uow, clock)
    await put_off.put_off(uow, ACTOR, occ_id, at(12))
    await occurrences.complete_occurrence(uow, ACTOR, occ_id)
    assert (await todos.get(uow, ACTOR, todo_id)).status == TodoStatus.DONE


# --- upcoming (D113) ---------------------------------------------------------------------


async def test_upcoming_lists_put_off_reminders_at_their_new_time(
    uow: Uow, clock: FixedClock
) -> None:
    todo_id, occ_id = await _sent_daily(uow, clock)
    await put_off.put_off(uow, ACTOR, occ_id, at(12))
    view = await todos.get(uow, ACTOR, todo_id)

    items = await occurrences.list_upcoming(uow, ACTOR, view.list_id, utc(9, 0))
    assert [(i.occurrence_id, i.due_at, i.was_due_at) for i in items] == [
        (occ_id, utc(7, 12), utc(7, 9, 30)),
        (view.pending_occurrence_id, utc(8, 9, 30), None),
    ]
    assert items[0].put_off
    assert not items[1].put_off

    # Coming back after the window: left out.
    assert await occurrences.list_upcoming(uow, ACTOR, view.list_id, utc(7, 11)) == []


async def test_only_the_put_off_row_matches_the_index_predicate(
    uow: Uow, clock: FixedClock
) -> None:
    _, occ_id = await _sent_daily(uow, clock)
    await put_off.put_off(uow, ACTOR, occ_id, at(12))
    ids = await uow.session.scalars(
        select(Occurrence.id).where(
            Occurrence.status == OccurrenceStatus.SENT, Occurrence.remind_at.is_not(None)
        )
    )
    assert list(ids) == [occ_id]
