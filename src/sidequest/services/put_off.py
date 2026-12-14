"""Remind later: put off a reminder that went out, and undo that (D105–D115).

A put-off reminder stays `sent` (still the to-do's one sent occurrence); `remind_at` says
when it comes back and its message is deleted (D108). The scheduler brings it back with
`occurrences.claim_put_off` (D109). If the next occurrence fires first, `claim_due` closes
it as missed like any unchecked reminder (D110).
"""

from datetime import timedelta

from sidequest.core.discord_time import ts
from sidequest.core.enums import OccurrenceStatus, TodoStatus
from sidequest.core.errors import Forbidden, InvalidOperation, InvalidTime, NotFound
from sidequest.core.limits import PUT_OFF_AHEAD_MAX_DAYS, UNDO_WINDOW
from sidequest.core.text import bold
from sidequest.core.timeparse import Timed, resolve_due
from sidequest.core.tz import get_zone
from sidequest.db.models import Occurrence, Todo
from sidequest.services import _common as c
from sidequest.services import occurrences
from sidequest.services.actor import Actor
from sidequest.services.dto import DueInput, DueReminder, PutOff, PutOffToken, Undone
from sidequest.services.effects import DeleteMessage, Effect, Outcome
from sidequest.services.uow import Uow

NOT_SENT = "Only a reminder that has gone out can be put off."
ALREADY_DONE = "That one is already checked off."
NEEDS_TIME = "Enter a time, e.g. 14:30."
NOT_YOURS = "Only the person who put it off can undo it."
TOO_LATE = "Remind later can only be undone for 2 hours."
ALREADY_BACK = "It's already back in the reminders channel."


def before_next(title: str, next_at_text: str) -> InvalidOperation:
    return InvalidOperation(
        f"Pick a time before the next reminder of {bold(title)}, {next_at_text}."
    )


def too_far(at_text: str) -> InvalidOperation:
    return InvalidOperation(f"{at_text} is more than a year ahead. Pick an earlier date.")


def checked_off(title: str) -> InvalidOperation:
    return InvalidOperation(f"{bold(title)} was already checked off.")


def put_off_again(title: str) -> InvalidOperation:
    return InvalidOperation(f"{bold(title)} was put off again since.")


async def put_off(uow: Uow, actor: Actor, occurrence_id: int, when: DueInput) -> Outcome[PutOff]:
    """Put off a reminder that went out until `when` (D105–D108, D112).

    `when` is in the to-do's zone (D107): time only → the next time it comes round; with a
    date, D71 applies. It must be strictly before the to-do's next occurrence, or with none
    within a year. Same rights as checking off. Works again on a put-off reminder (new time).
    """
    todo, occ, open_occs = await occurrences.lock_occurrence(uow, actor, occurrence_id)
    _require_sent(todo, occ)
    c.require_complete(actor, todo)
    if when.time is None:
        raise InvalidTime(NEEDS_TIME)

    now = uow.clock.now()
    resolved = resolve_due(
        when.date, when.time, get_zone(todo.timezone), now, roll_week=when.roll_week
    )
    if not isinstance(resolved, Timed):  # can't happen: a time was given
        raise InvalidTime(NEEDS_TIME)
    at = resolved.at
    pending = c.find(open_occs, OccurrenceStatus.PENDING)
    if pending is not None:
        if at >= pending.due_at:
            raise before_next(todo.title, ts(pending.due_at, "f"))
    elif at - now > timedelta(days=PUT_OFF_AHEAD_MAX_DAYS):
        raise too_far(ts(at, "f"))

    effects: list[Effect] = []
    if occ.channel_id is not None and occ.message_id is not None:
        effects.append(DeleteMessage(channel_id=occ.channel_id, message_id=occ.message_id))
    occ.channel_id = None
    occ.message_id = None
    occ.remind_at = at
    occ.put_off_count = (occ.put_off_count or 0) + 1
    token = PutOffToken(
        todo_id=todo.id,
        occurrence_id=occ.id,
        remind_at=at,
        put_off_count=occ.put_off_count,
        by=actor.user_id,
        at=now,
    )
    view = await c.view_of(uow, actor, todo)
    await uow.session.commit()
    return Outcome(
        value=PutOff(todo=view, remind_at=at, undo=token), effects=effects, changed_schedule=True
    )


async def undo_put_off(uow: Uow, actor: Actor, token: PutOffToken) -> Outcome[Undone]:
    """Bring a put-off reminder back now (D111): only the person who put it off, within the
    undo window, while it is still put off at that time and they may still check off. The
    reminder is returned as `repost` (posted with pings, like D64)."""
    todo = await c.load_todo(uow, actor, token.todo_id, lock=True)
    if todo.status == TodoStatus.CANCELLED:
        raise NotFound(c.NOT_FOUND)
    occ = await uow.session.get(Occurrence, token.occurrence_id, populate_existing=True)
    if occ is None or occ.todo_id != todo.id:
        raise NotFound(c.NOT_FOUND)
    if token.by != actor.user_id:
        raise Forbidden(NOT_YOURS)
    if occ.status == OccurrenceStatus.DONE or todo.status == TodoStatus.DONE:
        raise checked_off(todo.title)
    if occ.status != OccurrenceStatus.SENT:
        raise InvalidOperation(occurrences.REMINDER_CLOSED)
    if (occ.put_off_count or 0) != token.put_off_count:
        raise put_off_again(todo.title)
    if occ.remind_at is None:
        raise InvalidOperation(ALREADY_BACK)
    now = uow.clock.now()
    if now - token.at > UNDO_WINDOW:
        raise InvalidOperation(TOO_LATE)
    c.require_complete(actor, todo)

    occ.remind_at = None
    occ.sent_at = now  # crash recovery waits its minute, so no second copy
    view = await c.view_of(uow, actor, todo)
    repost: DueReminder = await occurrences.due_reminder(uow, occ, todo)
    await uow.session.commit()
    return Outcome(value=Undone(todo=view, repost=repost))


def _require_sent(todo: Todo, occ: Occurrence) -> None:
    if todo.status == TodoStatus.CANCELLED:
        raise NotFound(occurrences.OCCURRENCE_NOT_FOUND)
    if todo.status != TodoStatus.OPEN or occ.status == OccurrenceStatus.DONE:
        raise InvalidOperation(ALREADY_DONE)
    if occ.status == OccurrenceStatus.PENDING:
        raise InvalidOperation(NOT_SENT)
    if occ.status != OccurrenceStatus.SENT:
        raise InvalidOperation(occurrences.REMINDER_CLOSED)
