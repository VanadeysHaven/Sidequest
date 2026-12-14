"""Pure rendering: service DTOs → message text, embeds and select options.

No I/O here, so S6 (reminders) can reuse it and tests can check the output directly.
Points in time only via `core.discord_time` (C5). User text is escaped.
"""

import math
from collections.abc import Sequence

import discord

from sidequest.core.discord_time import ts, ts_due
from sidequest.core.enums import TodoKind, TodoStatus
from sidequest.core.limits import (
    EMBED_DESCRIPTION_MAX,
    EMBEDS_TOTAL_MAX,
    SELECT_LABEL_MAX,
    SELECT_OPTIONS_MAX,
    SUSPENSION_PAGE_SIZE,
)
from sidequest.core.text import plain_date
from sidequest.services.dto import (
    ListFilter,
    ListView,
    OccurrenceView,
    Page,
    PutOff,
    SubtaskView,
    SuspensionChange,
    SuspensionPreview,
    SuspensionView,
    TodoView,
    UpcomingItem,
)

EMBED_TITLE_MAX = 256
FOOTER_MAX = 2048
FIELD_VALUE_MAX = 1024
TEXT_INPUT_LABEL_MAX = 45
CONTINUED = "​"  # field name for continuation fields (names can't be empty)
DONE_MARK = "☑"
OPEN_MARK = "☐"
AUTOCOMPLETE_LIST_MAX = 30
"""List names in `[List] title` labels are cut to this many characters."""


# --- text helpers ------------------------------------------------------------------------


def cut(text: str, limit: int) -> str:
    return text if len(text) <= limit else f"{text[: limit - 1]}…"


def esc(text: str) -> str:
    """User text for inline use: no markdown, no mentions."""
    return discord.utils.escape_markdown(discord.utils.escape_mentions(text))


def mentions(user_ids: Sequence[int]) -> str:
    """Mentions render as names; command replies send them with no pings."""
    return ", ".join(f"<@{user_id}>" for user_id in user_ids)


LAST_UP = "Last reminder — nothing after this one"


def _next_is_last(todo: TodoView) -> bool:
    return todo.final_occurrence_id is not None and (
        todo.final_occurrence_id == todo.pending_occurrence_id
    )


def _last_is_up(todo: TodoView) -> bool:
    return (
        todo.pending_occurrence_id is None
        and todo.reminder is not None
        and todo.final_occurrence_id == todo.reminder.id
    )


def next_line(todo: TodoView) -> str:
    """A repeating to-do's next reminder ("Next (last)" for the final one, D80)."""
    if todo.next_due_at is not None:
        label = "Next (last)" if _next_is_last(todo) else "Next"
        return f"{label}: {ts_due(todo.next_due_at)}"
    if _last_is_up(todo):
        return LAST_UP
    return "Next: nothing scheduled"


def when(todo: TodoView) -> str:
    """Due time, repeat rule + next occurrence, or "No reminder"."""
    if todo.kind == TodoKind.RECURRING:
        return f"{todo.rule_description}\n{next_line(todo)}"
    if todo.due_at is not None:
        return f"Due {ts_due(todo.due_at)}"
    return "No reminder (untimed)"


def _short_next(todo: TodoView) -> str:
    if todo.next_due_at is not None:
        last = "last: " if _next_is_last(todo) else ""
        return f"🔁 {last}{ts(todo.next_due_at, 'f')} ({ts(todo.next_due_at, 'R')})"
    if _last_is_up(todo) and todo.reminder is not None:
        due = todo.reminder.due_at
        return f"🔁 last: {ts(due, 'f')} ({ts(due, 'R')})"
    return "🔁 nothing scheduled"


def short_when(todo: TodoView) -> str:
    """One-line timing for list rows; "⏸️ until …" while a suspension runs (D87)."""
    if todo.kind == TodoKind.RECURRING:
        if todo.suspended_until is not None:
            return f"{_short_next(todo)} · ⏸️ until {plain_date(todo.suspended_until)}"
        return _short_next(todo)
    if todo.due_at is not None:
        return f"{ts(todo.due_at, 'f')} ({ts(todo.due_at, 'R')})"
    return "no reminder"


def autocomplete_label(title: str, list_name: str) -> str:
    """`[List name] title`: the list name cut to 30 chars, the whole label to Discord's
    100-char choice name limit (the same title can be on two lists)."""
    return cut(f"[{cut(list_name, AUTOCOMPLETE_LIST_MAX)}] {title}", SELECT_LABEL_MAX)


# --- replies -----------------------------------------------------------------------------


def created_text(todo: TodoView) -> str:
    lines = [f"✅ Added **{esc(todo.title)}** to **{esc(todo.list_name)}**.", when(todo)]
    if todo.assignee_ids:
        lines.append(f"Assigned to {mentions(todo.assignee_ids)}")
    return "\n".join(lines)


def moved_text(todo: TodoView) -> str:
    return f"📦 Moved **{esc(todo.title)}** to **{esc(todo.list_name)}**."


LAST_DONE = (
    "This was the last occurrence of this reminder, it will not appear again. "
    "You can still re-open it by clicking undo."
)


def done_text(todo: TodoView) -> str:
    """The reply after checking something off (same wording everywhere, D37). For a repeating
    to-do: "Next (last): …" when the next one is the final one, and the last check-off says
    so (D78, D80)."""
    text = f"✅ Checked off **{esc(todo.title)}**."
    if todo.kind == TodoKind.RECURRING:
        if todo.status == TodoStatus.DONE:
            text += f" {LAST_DONE}"
        elif todo.next_due_at is not None:
            label = "Next (last)" if _next_is_last(todo) else "Next"
            text += f" {label}: {ts_due(todo.next_due_at)}"
    return text


def undone_text(todo: TodoView, channel_id: int | None = None) -> str:
    """The reply after undoing a check-off (D68); `channel_id`: where the reminder is back."""
    text = f"↩️ Undone: **{esc(todo.title)}** is open again."
    if channel_id is not None:
        text += f" The reminder is back in <#{channel_id}>."
    return text


# --- remind later (D105–D115) -----------------------------------------------------------


def put_off_text(result: PutOff) -> str:
    """The reply after putting a reminder off (D111)."""
    at = result.remind_at
    return f"⏰ **{esc(result.todo.title)}** will be reminded again {ts(at, 'f')} ({ts(at, 'R')})."


def put_off_undone_text(todo: TodoView) -> str:
    """The reply after undoing a "remind later" (D111)."""
    return f"↩️ Undone: **{esc(todo.title)}** is back in the reminders channel."


def put_off_field(todo: TodoView) -> str | None:
    """The "Put off until" field of `/todo show` (D114), while put off."""
    if todo.reminder is None or todo.reminder.remind_at is None:
        return None
    return f"{ts(todo.reminder.remind_at, 'f')}, was due {ts(todo.reminder.due_at, 'f')}"


def remind_later_time_label(zone: str) -> str:
    """The form's time label with the to-do's zone (D105), within Discord's 45 chars."""
    return cut(f"Time ({zone})", TEXT_INPUT_LABEL_MAX)


UNDO_PUT_OFF_MARK = "⏰ "
"""Prefix of a "remind later" entry in `/todo upcoming`'s undo select."""


# --- suspensions (D84–D87) ---------------------------------------------------------------


def suspension_label(suspension: SuspensionView) -> str:
    """ "16-11-2026 – 22-11-2026", "today – 22-11-2026" (running), one day: "16-11-2026"."""
    first = "today" if suspension.running else plain_date(suspension.start)
    if suspension.start == suspension.end:
        return first
    return f"{first} – {plain_date(suspension.end)}"


def _span(suspension: SuspensionView) -> str:
    """ "from 16-11-2026 to 22-11-2026", "from today to …"; one day: "for 16-11-2026"."""
    first = "today" if suspension.running else plain_date(suspension.start)
    if suspension.start == suspension.end:
        return f"for {first}"
    return f"from {first} to {plain_date(suspension.end)}"


def suspend_preview_pages(preview: SuspensionPreview) -> int:
    return max(1, math.ceil(preview.total / SUSPENSION_PAGE_SIZE))


def suspend_preview_text(preview: SuspensionPreview, page: int = 0) -> str:
    """The confirmation of `/todo suspend` (D84, wording by Tim): the reminders it skips,
    oldest first with their relative time, `SUSPENSION_PAGE_SIZE` per page (0-based `page`,
    clamped), with "Page N/M" when there is more than one."""
    pages = suspend_preview_pages(preview)
    page = min(max(page, 0), pages - 1)
    first = page * SUSPENSION_PAGE_SIZE
    shown = preview.skipped[first : first + SUSPENSION_PAGE_SIZE]
    rng = preview.suspension
    noun = "occurrence" if preview.total == 1 else "occurrences"
    lines = [
        f"Are you sure you want to suspend **{esc(preview.title)}** from "
        f"{plain_date(rng.start)} to {plain_date(rng.end)}. "
        f"The following {preview.total} {noun} will be skipped:",
        *(f"• {ts(at, 'f')} ({ts(at, 'R')})" for at in shown),
    ]
    if pages > 1:
        lines.append(f"Page {page + 1}/{pages}")
    return "\n".join(lines)


def suspended_text(change: SuspensionChange) -> str:
    """After Suspend (D84)."""
    todo = change.todo
    return f"⏸️ **{esc(todo.title)}** is suspended {_span(change.suspension)}. {next_line(todo)}"


def unsuspended_text(change: SuspensionChange) -> str:
    """After `/todo unsuspend` (D86)."""
    todo = change.todo
    return (
        f"▶️ Suspension of **{esc(todo.title)}** {_span(change.suspension)} cancelled. "
        f"{next_line(todo)}"
    )


def suspensions_field(todo: TodoView) -> str | None:
    """The "Suspended" field of `/todo show` (D87): current and upcoming ones."""
    if not todo.suspensions:
        return None
    return "\n".join(suspension_label(s) for s in todo.suspensions)


def and_join(parts: Sequence[str]) -> str:
    """ "A", "A and B", "A, B and C"."""
    if len(parts) <= 1:
        return "".join(parts)
    return f"{', '.join(parts[:-1])} and {parts[-1]}"


def _not_yours_prompt(todo: TodoView, question: str) -> str:
    who = and_join([f"<@{user_id}>" for user_id in todo.assignee_ids])
    if not who:
        return f"**{esc(todo.title)}** isn't assigned to you. {question}"
    return f"**{esc(todo.title)}** is assigned to {who}, not you. {question}"


def check_off_prompt(todo: TodoView) -> str:
    """Asked before someone who isn't an assignee checks it off (D67). Mentions render as
    names; the reply never pings."""
    return _not_yours_prompt(todo, "Check it off anyway?")


def remind_later_prompt(todo: TodoView) -> str:
    """Asked before someone who isn't an assignee puts it off (D106)."""
    return _not_yours_prompt(todo, "Remind later anyway?")


def undo_options(titles: Sequence[str]) -> list[discord.SelectOption]:
    """The undo select of `/todo upcoming` (D69): newest first as "N. title", value = the
    index in `titles` (oldest first)."""
    newest_first = list(enumerate(titles))[::-1][:SELECT_OPTIONS_MAX]
    return [
        discord.SelectOption(label=cut(f"{number}. {title}", SELECT_LABEL_MAX), value=str(index))
        for number, (index, title) in enumerate(newest_first, start=1)
    ]


# --- detail embed ------------------------------------------------------------------------


def subtask_line(number: int, sub: SubtaskView) -> str:
    return f"{DONE_MARK if sub.done else OPEN_MARK} {number}. {esc(sub.title)}"


def _subtask_fields(subtasks: Sequence[SubtaskView], budget: int) -> list[tuple[str, str]]:
    """As many subtask lines as fit in `budget` characters (field names included), packed
    into fields of ≤ 1024 chars, then "… and N more"."""
    if not subtasks:
        return []
    done = sum(s.done for s in subtasks)
    first_name = f"Subtasks ({done}/{len(subtasks)} done)"
    more_room = len(CONTINUED) + len(f"\n… and {len(subtasks)} more")
    budget -= more_room

    fields: list[list[str]] = []
    cost = len(first_name)
    for number, sub in enumerate(subtasks, start=1):
        line = subtask_line(number, sub)
        current = fields[-1] if fields else None
        fits_field = current is not None and len("\n".join([*current, line])) <= FIELD_VALUE_MAX
        extra = len(line) + 1 if fits_field else len(line) + (len(CONTINUED) if fields else 0)
        if cost + extra > budget:
            break
        if fits_field and current is not None:
            current.append(line)
        else:
            fields.append([line])
        cost += extra

    shown = sum(len(f) for f in fields)
    if shown < len(subtasks):
        more = f"… and {len(subtasks) - shown} more"
        if fields and len("\n".join([*fields[-1], more])) <= FIELD_VALUE_MAX:
            fields[-1].append(more)
        else:
            fields.append([more])
    return [
        (first_name if i == 0 else CONTINUED, "\n".join(lines)) for i, lines in enumerate(fields)
    ]


def todo_embed(todo: TodoView) -> discord.Embed:
    """Full view of one to-do (`/todo show`, reminders): details first, then as many
    subtasks as fit in Discord's 6000-char embed budget."""
    embed = discord.Embed(
        title=cut(esc(todo.title), EMBED_TITLE_MAX),
        description=(
            cut(discord.utils.escape_mentions(todo.details), EMBED_DESCRIPTION_MAX)
            if todo.details
            else None
        ),
    )
    embed.add_field(name="When", value=when(todo), inline=False)
    suspended = suspensions_field(todo)
    if suspended is not None:
        embed.add_field(name="Suspended", value=suspended, inline=False)
    put_off = put_off_field(todo)
    if put_off is not None:
        embed.add_field(name="Put off until", value=put_off, inline=False)
    elif todo.reminder is not None and todo.reminder.sent_at is not None:
        embed.add_field(
            name="Reminder",
            value=f"Sent {ts(todo.reminder.sent_at, 'R')}, waiting to be checked off",
            inline=False,
        )
    if todo.status == TodoStatus.DONE and todo.completed_at is not None:
        by = f" by <@{todo.completed_by}>" if todo.completed_by else ""
        embed.add_field(name="Done", value=f"{ts(todo.completed_at, 'f')}{by}", inline=False)
    if todo.assignee_ids:
        embed.add_field(name="Assignees", value=mentions(todo.assignee_ids), inline=False)
    embed.set_footer(text=cut(f"List: {todo.list_name}", FOOTER_MAX))

    for name, value in _subtask_fields(todo.subtasks, EMBEDS_TOTAL_MAX - len(embed)):
        embed.add_field(name=name, value=value, inline=False)
    return embed


# --- reminders ---------------------------------------------------------------------------


def reminder_pings(todo: TodoView) -> str | None:
    """Message content of a reminder: the assignees' mentions (they do ping)."""
    if not todo.assignee_ids:
        return None
    return " ".join(f"<@{user_id}>" for user_id in todo.assignee_ids)


def reminder_embed(todo: TodoView, occurrence: OccurrenceView) -> discord.Embed:
    """The reminder message: details first, due time (late note), repeat rule, then as many
    subtasks as fit in Discord's 6000-char embed budget."""
    embed = discord.Embed(
        title=cut(f"⏰ {esc(todo.title)}", EMBED_TITLE_MAX),
        description=(
            cut(discord.utils.escape_mentions(todo.details), EMBED_DESCRIPTION_MAX)
            if todo.details
            else None
        ),
    )
    due = occurrence.due_at
    if occurrence.put_off_count > 0:
        # D109: back after "remind later" (also after downtime: the same note).
        embed.add_field(name="Due", value=f"Reminded later — was due {ts(due, 'f')}", inline=False)
    elif occurrence.late:
        embed.add_field(
            name="Due", value=f"{ts(due, 'F')}\nLate — was due {ts(due, 'R')}", inline=False
        )
    else:
        embed.add_field(name="Due", value=ts_due(due), inline=False)
    if todo.kind == TodoKind.RECURRING and todo.rule_description:
        embed.add_field(name="Repeats", value=todo.rule_description, inline=False)
    embed.set_footer(text=f"{cut(todo.list_name, 60)} · press Done when it's done")

    for name, value in _subtask_fields(todo.subtasks, EMBEDS_TOTAL_MAX - len(embed)):
        embed.add_field(name=name, value=value, inline=False)
    return embed


def subtask_option_pages(todo: TodoView) -> list[list[discord.SelectOption]]:
    """Subtask select options, 25 per select (so 1–2 selects for ≤ 50 subtasks)."""
    options = [
        discord.SelectOption(
            label=cut(f"{number}. {sub.title}", SELECT_LABEL_MAX),
            value=str(sub.id),
            default=sub.done,
        )
        for number, sub in enumerate(todo.subtasks, start=1)
    ]
    return [options[i : i + SELECT_OPTIONS_MAX] for i in range(0, len(options), SELECT_OPTIONS_MAX)]


# --- list and upcoming -------------------------------------------------------------------

_FILTER_NAMES: dict[ListFilter, str] = {"all": "", "timed": " · timed", "untimed": " · untimed"}


def list_row(todo: TodoView) -> str:
    row = f"**{esc(cut(todo.title, 100))}** — {short_when(todo)}"
    if todo.subtasks:
        row += f" · {sum(s.done for s in todo.subtasks)}/{len(todo.subtasks)} subtasks"
    return row


def list_embed(page: Page[TodoView], list_name: str, filter: ListFilter = "all") -> discord.Embed:
    title = esc(list_name)
    first = page.page * page.page_size
    rows = [f"`{first + i}.` {list_row(todo)}" for i, todo in enumerate(page.items, start=1)]
    embed = discord.Embed(
        title=f"{title}{_FILTER_NAMES[filter]}",
        description="\n".join(rows) or "Nothing here. Add one with `/todo add`.",
    )
    embed.set_footer(text=f"Page {page.page + 1}/{page.page_count} · {page.total} open")
    return embed


def upcoming_when(item: UpcomingItem) -> str:
    """When an upcoming item posts; a put-off reminder says so (D113)."""
    if item.was_due_at is not None:
        return f"⏰ {ts(item.due_at, 'f')} (put off, was due {ts(item.was_due_at, 'f')})"
    return f"{ts(item.due_at, 'f')} ({ts(item.due_at, 'R')})"


def upcoming_embed(
    items: Sequence[UpcomingItem], list_name: str, days: int, limit: int
) -> discord.Embed:
    rows = [
        f"`{i}.` {upcoming_when(item)} — {esc(cut(item.todo.title, 100))}"
        for i, item in enumerate(items, start=1)
    ]
    period = "day" if days == 1 else f"{days} days"
    embed = discord.Embed(
        title=f"{esc(list_name)} · upcoming, next {period}",
        description="\n".join(rows) or f"Nothing due in the next {period}.",
    )
    if len(items) >= limit:
        embed.set_footer(text=f"Showing the first {limit}.")
    return embed


def upcoming_options(items: Sequence[UpcomingItem]) -> list[discord.SelectOption]:
    """Select options matching the numbered rows (labels can't hold Discord timestamps).
    Only the to-dos the viewer may check off (D50); the embed still shows all of them."""
    options = [
        discord.SelectOption(
            label=cut(f"{i}. {item.todo.title}", SELECT_LABEL_MAX), value=str(item.occurrence_id)
        )
        for i, item in enumerate(items, start=1)
        if item.todo.can_complete
    ]
    return options[:SELECT_OPTIONS_MAX]


def remind_later_options(items: Sequence[UpcomingItem]) -> list[discord.SelectOption]:
    """The "Remind later…" select of `/todo upcoming` (D113): only put-off reminders the
    viewer may check off, numbered like the rows."""
    options = [
        discord.SelectOption(
            label=cut(f"{i}. {item.todo.title}", SELECT_LABEL_MAX), value=str(item.occurrence_id)
        )
        for i, item in enumerate(items, start=1)
        if item.put_off and item.todo.can_complete
    ]
    return options[:SELECT_OPTIONS_MAX]


# --- lists -------------------------------------------------------------------------------


def list_owner(lst: ListView) -> str:
    return "open to everyone" if lst.owner_id is None else f"owner <@{lst.owner_id}>"


def lists_embed(lists: Sequence[ListView]) -> discord.Embed:
    """`/lists show`: every list of the server."""
    rows = []
    for lst in lists:
        marks = []
        if lst.is_fallback:
            marks.append("server default")
        if lst.is_my_default:
            marks.append("your default")
        mark = f" ({', '.join(marks)})" if marks else ""
        collaborators = (
            "" if lst.owner_id is None else f" · {len(lst.collaborator_ids)} collaborator(s)"
        )
        rows.append(
            f"**{esc(lst.name)}**{mark} — {list_owner(lst)}{collaborators} · {lst.open_count} open"
        )
    return discord.Embed(title="Lists", description="\n".join(rows) or "No lists yet.")


def collaborators_text(lst: ListView) -> str:
    names = mentions(lst.collaborator_ids) if lst.collaborator_ids else "nobody yet"
    count = len(lst.collaborator_ids)
    return f"👥 **{esc(lst.name)}** now has {count} collaborator(s): {names}"


def list_options(lists: Sequence[ListView]) -> list[discord.SelectOption]:
    """Select options for picking a list (the delete flow's "Move them to…")."""
    return [
        discord.SelectOption(label=cut(lst.name, SELECT_LABEL_MAX), value=str(lst.id))
        for lst in lists[:SELECT_OPTIONS_MAX]
    ]
