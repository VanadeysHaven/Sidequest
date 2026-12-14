# Brief — Remind later

**Status:** done · **Branch:** `claude/remind-later` · **Migration:** `0005` (new columns)
· Written by Claude (Opus 5.5), 2026-12-14.

A reminder that has gone out can be put off: a second button, **Remind later**, opens a form for a
new time (and optionally a date). The reminder disappears from the reminders channel and comes back
at that time. It must come back before the to-do's next occurrence. Until then it shows in
`/todo upcoming`. Tim's request (2026-12-14), design answers the same day.

This lifts "snooze" from the out-of-scope list in `CLAUDE.md` §6 (only for reminders that have
gone out; putting off a reminder before it fires stays out of scope).

**Read first:** `CLAUDE.md` §3, §4 (occurrences and reminders, undo). Main code:
`services/occurrences.py`, `services/undo.py`, `services/_series.py`, `scheduler/loop.py`,
`bot/views/reminder.py`, `bot/views/confirm.py`, `bot/views/undo.py`, `bot/views/upcoming.py`,
`bot/views/show.py`, `bot/render.py`.

---

## Decisions (D105–D115)

| ID | Decision | Source |
|---|---|---|
| D105 | **Remind later button.** Every reminder message gets a second button, **Remind later** (⏰, secondary style, next to Done), a `DynamicItem` with custom_id `sq:occ:later:<occurrence_id>`. It opens a form "Remind later": **Time** (`HH:MM`, required, label shows the zone, e.g. "Time (Europe/Amsterdam)") and **Date** (optional, the usual date words, D70/D71). Submitting puts the reminder off: its message is deleted and it comes back at that time. | Tim |
| D106 | **Rights** are those of checking off (§4 table). Anyone who isn't an assignee confirms first (D67): "**title** is assigned to @A and @B, not you. Remind later anyway?"; **Yes** opens the form. Same everywhere (reminder, `/todo show`, `/todo upcoming`). | Tim |
| D107 | **The new time** is in the **to-do's zone**. Time only → the next time it comes round (today or tomorrow); with a date, D71 applies (`today` + a past time is refused). It must be in the future and **strictly before the to-do's next occurrence** (its pending one): "Pick a time before the next reminder of **title**, <t:…:f>." With no next occurrence (one-time to-do, the last occurrence, D76) it may be **up to a year ahead**. | Tim |
| D108 | **Storage.** The occurrence stays `sent` (still the to-do's one sent occurrence). New nullable `occurrences.remind_at` (when it comes back; set = put off) and `occurrences.put_off_count` (int, default 0; > 0 = it was put off at least once). Putting off sets `remind_at`, increments the count, clears `channel_id`/`message_id` and returns a `DeleteMessage` effect. Crash recovery (`unposted_sent`) skips rows with `remind_at` set. | Claude |
| D109 | **Coming back.** The scheduler claims sent occurrences with `remind_at ≤ now` (`FOR UPDATE SKIP LOCKED`, like `claim_due`), clears `remind_at`, sets `sent_at = now` and posts them as a normal reminder: pings the assignees, embed note "Reminded later — was due <t:due_at:f>", Done and Remind later again. After downtime it's posted once, with the same note. Subtask ticks are kept (same occurrence). `next_due_at` includes `remind_at` so the loop wakes for it. | Tim (note), Claude |
| D110 | **The next occurrence wins.** If the next occurrence fires while one is still put off (an edit, suspend or unsuspend moved it earlier), the put-off one is closed as `missed` (D7) and never comes back. Edits otherwise leave a put-off reminder alone, as they do a reminder that is up. | Tim |
| D111 | **Reply and undo.** The reply is "⏰ **title** will be reminded again <t:…:f> (<t:…:R>)." with an Undo button (2 h, in memory, gone after a restart; D60). Undo brings it back **now** with pings (re-posted like D64). Only the person who put it off, while they may still check off, and only while it's still put off at that same time; otherwise refused: "It's already back in the reminders channel." / "**title** was already checked off." / "**title** was put off again since." Undo reply: "↩️ Undone: **title** is back in the reminders channel." | Tim |
| D112 | **Again and again.** A reminder can be put off any number of times; each time D107 is checked against the next occurrence at that moment. While put off, it can be put off again from `/todo show` and `/todo upcoming` (it has no message). | Tim |
| D113 | **`/todo upcoming`** lists put-off reminders of the list next to pending ones, at their `remind_at` (within the same `until` window, soonest first), shown as "⏰ <t:remind_at:f> (put off, was due <t:due_at:f>)". They can be checked off there as usual (D67 applies), and a **Remind later…** select (only put-off items) opens the form for the chosen one. | Tim |
| D114 | **`/todo show`** has a **Remind later** button next to Done while a reminder is up or put off, and a "Put off until" field (<t:…:f>, was due <t:…:f>) while put off. | Tim |
| D115 | **Check-off while put off** (`/todo done`, `/todo show`, `/todo upcoming`) works like any check-off: clears `remind_at`; there is no message to delete. Undoing that check-off re-posts it now (D64), not at the old `remind_at`. | Claude |

### Notes for the implementer
- Discord needs the modal as the **first** response to the button, so the form can't follow a
  `defer`. Look up the to-do (one indexed query) to decide confirm vs. form, then respond. If the
  reminder is already closed, reply with the usual "already checked off/gone" message and delete
  the leftover message (as `DoneButton` does).
- The service re-checks everything on submit (rights, still `sent`, D107 bounds), since the form
  may be submitted minutes later.
- Service entry point: `occurrences.put_off(uow, actor, occurrence_id, remind_at)` →
  `Outcome[PutOff(todo, undo: PutOffToken)]`; `undo.undo_put_off(...)`. `changed_schedule=True` so
  the scheduler wakes.
- Parsing the form goes through `core.timeparse` / the existing `DueInput` path (D17, D70, D71),
  not a new parser.

---

## Segment 1 — Schema, services, scheduler

- [x] `db/models.py`: `remind_at`, `put_off_count` (D108); migration `0005_remind_later.py`
      (`alembic revision --rev-id 0005 -m "remind later"`); partial index on `remind_at`
      where `status = 'sent' AND remind_at IS NOT NULL`. `alembic check` clean.
- [x] `services/occurrences.py`: `put_off` (D105–D108, D112), `claim_put_off` (D109),
      `next_due_at` includes `remind_at`, `unposted_sent` skips put-off rows, `list_upcoming`
      includes put-off items (D113), check-off clears `remind_at` (D115). Keep the file under
      ~400 lines: move the put-off code to `services/put_off.py` if needed.
- [x] `services/undo.py`: `PutOffToken` + `undo_put_off` (D111).
- [x] `services/dto.py`: `TodoView.put_off_until`, `UpcomingItem.put_off` (was-due time);
      `DueReminder` carries whether it was put off (for the D109 note).
- [x] `scheduler/loop.py`: post put-off reminders that are due (D109); D110 via `claim_due`'s
      existing "close the previous sent one" path (no message → nothing to delete).
- [x] Tests (integration, real Postgres): bounds (before next, strictly; time-only roll; a year
      with no next; past refused), rights + non-collaborator refused, message deleted effect,
      comes back with ticks kept, next wins (edit moves next earlier → missed), put off again,
      undo (ok / already back / checked off / put off again / other user / after 2 h),
      check-off while put off + its undo, recovery ignores put-off rows, upcoming lists them.
      Migration `0005` up/down.

## Segment 2 — Bot and docs

- [x] `bot/views/reminder.py`: `RemindLaterButton` (D105, D106); register in
      `client.setup_hook`. Form in `bot/views/modals.py` (`RemindLaterModal`).
- [x] `bot/views/confirm.py`: "Remind later anyway?" variant of the D67 question.
- [x] `bot/views/undo.py`: undo for put-off replies (D111).
- [x] `bot/render.py`: reply/undo/error texts, "Reminded later — was due …" note (D109),
      upcoming line (D113), show field (D114).
- [x] `bot/views/show.py` (D114) and `bot/views/upcoming.py` (D113).
- [x] `bot/notifier.py`: the note on re-posted reminders.
- [x] Unit tests for render texts.
- [x] `README.md`, `RUNBOOK.md` ("Upgrading to remind-later": migration 0005), `CLAUDE.md`
      (§3 migrations + custom_ids, §4 occurrences and reminders, §6 decisions, out-of-scope list).

## Manual tests (dev bot)

1. Let a repeating reminder fire (next one ≥ 1 h away). **Remind later** → form shows the
   to-do's zone. Enter a time 2 min ahead → reply "⏰ … will be reminded again …"; the message is
   gone from the channel. `/todo upcoming` shows it as put off. After 2 min it's back with pings
   and "Reminded later — was due …".
2. **Remind later** with a time after the next occurrence → refused, names the next reminder.
   Time only, already past today → rolls to tomorrow (refused if that's after the next one).
3. One-time timed to-do: put off to a date next month → accepted; 2 years ahead → refused.
4. Put off, then **Undo** → back in the channel at once with pings. Undo again → "already back".
5. As a non-assignee: **Remind later** asks "Remind later anyway?" first. As a non-collaborator
   on an owned list: refused, the reminder stays.
6. Put off, tick a subtask in `/todo subtask`… then wait: it comes back with the tick kept.
7. Put off to 18:00, then `/todo edit` so the next occurrence is at 17:00 → at 17:00 the new
   reminder posts; the put-off one never comes back (it's marked missed).
8. Put off, then check off from `/todo upcoming` → done; Undo → re-posted now.
9. `/todo show` on a put-off to-do → "Put off until" field and Remind later button; change the time.
10. Restart the bot while a reminder is put off → it still comes back at its time, once.

---

## Handoff

### Segment 1 (2026-12-14)

**Built:** migration `0005` (`remind_at`, `put_off_count`, partial index
`ix_occurrences_remind_at`); `services/put_off.py` (`put_off`, `undo_put_off`);
`occurrences.claim_put_off`; `next_due_at`, `unposted_sent`, `attach_message`, `mark_failed`
and `list_upcoming` know about put-off reminders; `_common.close` clears `remind_at` (D110,
D115); the scheduler claims put-off reminders after due occurrences; DTOs `PutOff`,
`PutOffToken`, `OccurrenceView.remind_at`/`put_off_count`, `TodoView.put_off_until`,
`UpcomingItem.was_due_at`/`put_off`; limit `PUT_OFF_AHEAD_MAX_DAYS`.
24 integration tests in `tests/integration/test_services_put_off.py`.

**Checks:** `ruff check`, `ruff format --check`, `pytest tests/unit` (864),
`pytest tests/integration` (269, including the 24 new ones) and `alembic check` (no drift) all
pass. The existing `test_upgrade_downgrade_upgrade` covers `0005` up/down; there is no separate
`0005` test (it changes no data).

**Deviations:**
- The put-off code lives in `services/put_off.py`; `undo.py` is unchanged.
- `UpcomingItem` has `was_due_at` (+ a `put_off` property) instead of a `put_off` field.
- `PutOffToken` carries who put it off and when (`by`, `at`), so no `put_off_by`/`put_off_at`
  columns; "put off again since" is detected by comparing `put_off_count`.
- `occurrences._lock_occurrence` is now public (`lock_occurrence`), used by `put_off.py`.
- `mark_failed` leaves a reminder alone that was put off while it was being posted.

**For Segment 2:** errors are user-ready (`put_off.before_next`, `too_far`, `checked_off`,
`put_off_again`, `ALREADY_BACK`, …). `DueReminder.occurrence.put_off_count > 0` drives the
"Reminded later — was due …" note. `undo_put_off` returns `Undone` with `repost` set, so the
bot can reuse the D64 re-post path.

### Segment 2 (2026-12-14)

**Built:** `RemindLaterButton` (`sq:occ:later:<id>`, row 2 next to Done, registered in
`setup_hook`); `RemindLaterModal` (Time with the zone in its label, optional Date, parsed with
`adapter.due_input` in the to-do's zone); `remind_later_confirm` + `not_put_off` (D106);
`run_undo` takes either token type (D111); `/todo show` gets Remind later, an "Undo remind
later" button and the "Put off until" field; `/todo upcoming` gets put-off rows, a "Remind
later…" select (row 2) and put-off entries in the undo select; render texts
(`put_off_text`, `put_off_undone_text`, `remind_later_prompt`, `put_off_field`,
`upcoming_when`, `remind_later_options`, the D109 note in `reminder_embed`). Docs: `README.md`,
`RUNBOOK.md` ("Upgrading to remind-later"), `CLAUDE.md` (§3, §4, §5, §6).
Tests: `tests/unit/test_render_put_off.py` (17), reminder view/note tests updated.

**Checks:** `ruff check`, `ruff format --check`, `pytest tests/unit` (882) and
`pytest tests/integration` (269) pass. No model change, so no `alembic check` needed.

**Deviations:**
- `bot/notifier.py` is unchanged: the "Reminded later — was due …" note lives in
  `render.reminder_embed` (whenever `put_off_count > 0`), which the notifier already uses; it
  replaces the "Due" field's value, so it also survives subtask ticks on the re-posted message.
- `/todo show` edits its own message: after the form the reply text sits above the embed and
  an **Undo remind later** button joins Done / Remind later / Edit details (no second reply).
- `/todo upcoming`'s undo select is now "Undo a check-off or remind later…"; put-off entries
  read "N. ⏰ title".
- A non-collaborator pressing Remind later on a reminder is refused before the form
  ("Only the owner and collaborators of **list** can put this off."); the service checks again.
- The D106 confirm button is **Yes** (as the brief says), not "Remind later anyway".
- The D106 question stays usable after Yes (closing the form without submitting doesn't kill
  it); it stops once the form is submitted successfully.

**Open questions:** none.

**Upgrade note:** reminder messages posted before the upgrade have no Remind later button.
