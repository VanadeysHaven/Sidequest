"""Occurrences: upcoming list, checking off, and the scheduler API (BRIEF §5.5)."""

from collections.abc import Sequence
from datetime import datetime, timedelta

from sqlalchemy import and_, func, or_, select

from sidequest.core.enums import OccurrenceStatus, TodoKind, TodoStatus
from sidequest.core.errors import InvalidOperation, NotFound
from sidequest.db.models import GuildSettings, Occurrence, Todo
from sidequest.services import _common as c
from sidequest.services import lists, subtasks
from sidequest.services.actor import Actor
from sidequest.services.dto import CheckedOff, DueReminder, TodoView, UpcomingItem
from sidequest.services.effects import DeleteMessage, Effect, Outcome
from sidequest.services.uow import Uow

LATE_AFTER = timedelta(minutes=2)
"""A reminder posted more than this after its due time is marked late."""

# `mark_failed` reasons.
FAILURE_NO_CHANNEL = "no_channel"
"""The server never set a reminder channel."""
FAILURE_FORBIDDEN = "forbidden"
"""The bot may not post in the reminder channel."""
FAILURE_CHANNEL_GONE = "channel_gone"
"""The reminder channel was deleted."""
FAILURE_ERROR = "error"
"""Anything else (Discord error, bug); details are in the log."""

OCCURRENCE_NOT_FOUND = "That reminder doesn't exist (or isn't on a list you can see here)."
REMINDER_CLOSED = "That reminder is closed."
_SYSTEM = Actor.system()


# --- user-facing -------------------------------------------------------------------------


async def list_upcoming(
    uow: Uow, actor: Actor, list_id: int, until: datetime, limit: int = 25
) -> list[UpcomingItem]:
    """Pending occurrences of one list due before `until`, and put-off reminders coming
    back before it (D113), soonest first (D49)."""
    lst = await lists.resolve(uow, actor, list_id)
    posts_at = func.coalesce(Occurrence.remind_at, Occurrence.due_at)
    rows = (
        await uow.session.execute(
            select(Occurrence, Todo)
            .join(Todo, Todo.id == Occurrence.todo_id)
            .where(
                Todo.list_id == lst.id,
                Todo.status == TodoStatus.OPEN,
                or_(
                    and_(
                        Occurrence.status == OccurrenceStatus.PENDING,
                        Occurrence.due_at <= until,
                    ),
                    and_(
                        Occurrence.status == OccurrenceStatus.SENT,
                        Occurrence.remind_at <= until,
                    ),
                ),
            )
            .options(*c.todo_load())
            .order_by(posts_at, Occurrence.id)
            .limit(limit)
        )
    ).all()
    occs = await c.open_occurrences(uow, [todo.id for _, todo in rows])
    items = [
        UpcomingItem(
            occurrence_id=occ.id,
            due_at=occ.remind_at or occ.due_at,
            was_due_at=occ.due_at if occ.remind_at is not None else None,
            todo=c.todo_view(actor, todo, occs[todo.id], uow.clock.now()),
        )
        for occ, todo in rows
    ]
    await uow.session.commit()  # resolve may have created the server's fallback list
    return items


async def lock_occurrence(
    uow: Uow, actor: Actor, occurrence_id: int
) -> tuple[Todo, Occurrence, list[Occurrence]]:
    """Lock the parent to-do, then return it, the fresh occurrence and its open siblings."""
    todo_id = await uow.session.scalar(
        select(Occurrence.todo_id).where(Occurrence.id == occurrence_id)
    )
    if todo_id is None:
        raise NotFound(OCCURRENCE_NOT_FOUND)
    try:
        todo = await c.load_todo(uow, actor, todo_id, lock=True)
    except NotFound:
        raise NotFound(OCCURRENCE_NOT_FOUND) from None
    occ = await uow.session.get(Occurrence, occurrence_id, populate_existing=True)
    if occ is None:
        raise NotFound(OCCURRENCE_NOT_FOUND)
    open_occs = (await c.open_occurrences(uow, [todo.id]))[todo.id]
    return todo, occ, open_occs


async def complete_occurrence(uow: Uow, actor: Actor, occurrence_id: int) -> Outcome[CheckedOff]:
    """Check off one occurrence (Done button, or early from /todo upcoming).

    pending → done (the reminder is never sent); sent → done + delete its message.
    One-time: the to-do is done. Repeating: subtasks reset, next occurrence scheduled.
    Only the list's owner and collaborators (any member on the fallback list, D50/D51).
    The value carries the token to undo it (D60).
    """
    todo, occ, open_occs = await lock_occurrence(uow, actor, occurrence_id)
    if occ.status not in c.OPEN_OCCURRENCE or todo.status != TodoStatus.OPEN:
        raise InvalidOperation("That one is already checked off.")
    c.require_complete(actor, todo)
    effects, changed, token = await c.finish_occurrence(uow, actor, todo, occ, open_occs)
    view = await c.view_of(uow, actor, todo)
    await uow.session.commit()
    return Outcome(
        value=CheckedOff(todo=view, undo=token), effects=effects, changed_schedule=changed
    )


async def todo_for(uow: Uow, actor: Actor, occurrence_id: int) -> TodoView:
    """The to-do of one occurrence, as the actor sees it (for the non-assignee
    confirmation on a reminder's Done, D67). No lock."""
    todo_id = await uow.session.scalar(
        select(Occurrence.todo_id).where(Occurrence.id == occurrence_id)
    )
    if todo_id is None:
        raise NotFound(OCCURRENCE_NOT_FOUND)
    try:
        todo = await c.load_todo(uow, actor, todo_id)
    except NotFound:
        raise NotFound(OCCURRENCE_NOT_FOUND) from None
    if todo.status == TodoStatus.CANCELLED:
        raise NotFound(OCCURRENCE_NOT_FOUND)
    view = await c.view_of(uow, actor, todo)
    await uow.session.commit()
    return view


async def tick_subtasks(
    uow: Uow, actor: Actor, occurrence_id: int, done_ids: set[int], within: set[int]
) -> Outcome[TodoView]:
    """Subtask select on a reminder: tick exactly `done_ids` among `within` (one select page).

    Only while that reminder is the current one (sent, not yet checked off or missed).
    """
    todo, occ, _ = await lock_occurrence(uow, actor, occurrence_id)
    if occ.status != OccurrenceStatus.SENT or todo.status != TodoStatus.OPEN:
        raise InvalidOperation(REMINDER_CLOSED)
    return await subtasks.set_done(uow, actor, todo.id, done_ids, within)


async def is_live(uow: Uow, occurrence_id: int) -> bool:
    """Whether a reminder message for this occurrence should still be up: it was sent and
    is neither checked off nor missed, and its to-do is open."""
    status = await uow.session.scalar(
        select(Occurrence.status)
        .join(Todo, Todo.id == Occurrence.todo_id)
        .where(Occurrence.id == occurrence_id, Todo.status == TodoStatus.OPEN)
    )
    return status == OccurrenceStatus.SENT


# --- scheduler ---------------------------------------------------------------------------


async def claim_due(uow: Uow, now: datetime, limit: int = 20) -> list[DueReminder]:
    """Claim due pending occurrences and mark them sent, in one transaction.

    Rows locked by another transaction (a concurrent claim or a user editing the to-do)
    are skipped and picked up next round. Repeating to-dos: the previous unchecked
    reminder becomes missed (its message is returned for deletion, D7), subtasks reset,
    and the next occurrence after `now` is scheduled, so an outage yields one catch-up
    reminder, not a flood. Past the rule's `end` nothing is scheduled: that reminder is the
    last and stays up until it is checked off (D76).
    """
    rows = (
        await uow.session.execute(
            select(Occurrence, Todo)
            .join(Todo, Todo.id == Occurrence.todo_id)
            .where(
                Occurrence.status == OccurrenceStatus.PENDING,
                Occurrence.due_at <= now,
                Todo.status == TodoStatus.OPEN,
            )
            .order_by(Occurrence.due_at, Occurrence.id)
            .limit(limit)
            .with_for_update(skip_locked=True, of=[Occurrence, Todo])
            .execution_options(populate_existing=True)
        )
    ).all()
    if not rows:
        await uow.session.commit()
        return []

    todos = await _load_todos(uow, [todo.id for _, todo in rows])
    open_occs = await c.open_occurrences(uow, todos.keys())
    claimed: list[tuple[Occurrence, Todo, list[Effect]]] = []
    for occ, _ in rows:
        todo = todos[occ.todo_id]
        effects: list[Effect] = []
        if todo.kind == TodoKind.RECURRING:
            previous = c.find(open_occs[todo.id], OccurrenceStatus.SENT)
            if previous is not None:
                effects = c.close(previous, OccurrenceStatus.MISSED, now)
                c.reset_subtasks(todo)
                await uow.session.flush()  # free the one-sent-per-to-do slot
        occ.status = OccurrenceStatus.SENT
        occ.sent_at = now
        occ.late = now - occ.due_at > LATE_AFTER
        await uow.session.flush()  # free the one-pending-per-to-do slot
        if todo.kind == TodoKind.RECURRING:
            c.add_next_pending(uow, todo, after=now)
        claimed.append((occ, todo, effects))

    await uow.session.flush()
    reminders = await _reminders(uow, claimed)
    await uow.session.commit()
    return reminders


async def attach_message(
    uow: Uow, occurrence_id: int, channel_id: int, message_id: int
) -> Outcome[None]:
    """Store where a reminder was posted. If it was checked off or cancelled while being
    posted (or put off, D108), the new message is returned for deletion instead."""
    _, occ, _ = await lock_occurrence(uow, _SYSTEM, occurrence_id)
    if occ.status == OccurrenceStatus.SENT and occ.message_id is None and occ.remind_at is None:
        occ.channel_id = channel_id
        occ.message_id = message_id
        await uow.session.commit()
        return Outcome(value=None)
    await uow.session.commit()
    return Outcome(
        value=None, effects=[DeleteMessage(channel_id=channel_id, message_id=message_id)]
    )


async def mark_failed(uow: Uow, occurrence_id: int, reason: str) -> None:
    """The reminder could not be posted."""
    _, occ, _ = await lock_occurrence(uow, _SYSTEM, occurrence_id)
    if occ.status != OccurrenceStatus.SENT or occ.remind_at is not None:
        await uow.session.commit()  # closed, or put off meanwhile (it comes back later)
        return
    occ.status = OccurrenceStatus.FAILED
    occ.failure_reason = reason[:64]
    await uow.session.commit()


async def unposted_sent(uow: Uow, older_than: datetime) -> list[DueReminder]:
    """Crash recovery: reminders marked sent before `older_than` but never posted (put-off
    ones have no message on purpose and wait for `claim_put_off`, D108)."""
    rows = (
        await uow.session.execute(
            select(Occurrence)
            .join(Todo, Todo.id == Occurrence.todo_id)
            .where(
                Occurrence.status == OccurrenceStatus.SENT,
                Occurrence.message_id.is_(None),
                Occurrence.remind_at.is_(None),
                Occurrence.sent_at <= older_than,
                Todo.status == TodoStatus.OPEN,
            )
            .order_by(Occurrence.due_at, Occurrence.id)
        )
    ).scalars()
    occs = list(rows)
    todos = await _load_todos(uow, {o.todo_id for o in occs})
    return await _reminders(uow, [(o, todos[o.todo_id], []) for o in occs])


async def claim_put_off(uow: Uow, now: datetime, limit: int = 20) -> list[DueReminder]:
    """Claim put-off reminders whose time has come (D109), in one transaction.

    They stay sent: `remind_at` is cleared and `sent_at` set to now (so crash recovery
    re-posts one that never gets posted). `late` is left alone; the "Reminded later" note
    comes from `put_off_count`. Locked rows are skipped and picked up next round.
    """
    rows = (
        await uow.session.execute(
            select(Occurrence)
            .join(Todo, Todo.id == Occurrence.todo_id)
            .where(
                Occurrence.status == OccurrenceStatus.SENT,
                Occurrence.remind_at <= now,
                Todo.status == TodoStatus.OPEN,
            )
            .order_by(Occurrence.remind_at, Occurrence.id)
            .limit(limit)
            .with_for_update(skip_locked=True, of=[Occurrence, Todo])
            .execution_options(populate_existing=True)
        )
    ).scalars()
    occs = list(rows)
    if not occs:
        await uow.session.commit()
        return []
    for occ in occs:
        occ.remind_at = None
        occ.sent_at = now
    await uow.session.flush()
    todos = await _load_todos(uow, {o.todo_id for o in occs})
    reminders = await _reminders(uow, [(o, todos[o.todo_id], []) for o in occs])
    await uow.session.commit()
    return reminders


async def due_reminder(uow: Uow, occ: Occurrence, todo: Todo) -> DueReminder:
    """One sent occurrence as a reminder to post (an undone check-off, D64). `todo` must
    be loaded with `c.todo_load()`."""
    (reminder,) = await _reminders(uow, [(occ, todo, [])])
    return reminder


async def next_due_at(uow: Uow) -> datetime | None:
    """When the scheduler should next wake up (None: nothing scheduled): the soonest pending
    occurrence or put-off reminder (D109)."""
    pending = await uow.session.scalar(
        select(func.min(Occurrence.due_at))
        .join(Todo, Todo.id == Occurrence.todo_id)
        .where(Occurrence.status == OccurrenceStatus.PENDING, Todo.status == TodoStatus.OPEN)
    )
    put_off = await uow.session.scalar(
        select(func.min(Occurrence.remind_at))
        .join(Todo, Todo.id == Occurrence.todo_id)
        .where(Occurrence.status == OccurrenceStatus.SENT, Todo.status == TodoStatus.OPEN)
    )
    times = [t for t in (pending, put_off) if t is not None]
    return min(times) if times else None


# --- helpers -----------------------------------------------------------------------------


async def _load_todos(uow: Uow, ids: Sequence[int] | set[int]) -> dict[int, Todo]:
    if not ids:
        return {}
    todos = await uow.session.scalars(
        select(Todo)
        .where(Todo.id.in_(list(ids)))
        .options(*c.todo_load())
        .execution_options(populate_existing=True)
    )
    return {t.id: t for t in todos}


async def _reminders(
    uow: Uow, items: Sequence[tuple[Occurrence, Todo, list[Effect]]]
) -> list[DueReminder]:
    guild_ids = {todo.guild_id for _, todo, _ in items}
    channels: dict[int, int | None] = {}
    if guild_ids:
        result = await uow.session.execute(
            select(GuildSettings.guild_id, GuildSettings.reminder_channel_id).where(
                GuildSettings.guild_id.in_(guild_ids)
            )
        )
        channels = {guild_id: channel_id for guild_id, channel_id in result}
    open_occs = await c.open_occurrences(uow, {todo.id for _, todo, _ in items})
    reminders: list[DueReminder] = []
    for occ, todo, effects in items:
        reminders.append(
            DueReminder(
                occurrence=c.occurrence_view(occ),
                todo=c.todo_view(_SYSTEM, todo, open_occs[todo.id], uow.clock.now()),
                channel_id=channels.get(todo.guild_id),
                effects=effects,
            )
        )
    return reminders
