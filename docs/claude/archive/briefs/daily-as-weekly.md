# Brief — Daily rules become weekly rules on every day

**Status:** done (Segments 1–2) · **Branch:** `claude/daily-as-weekly` · **Migration:** `0004` (data only)
· Written by Claude (Opus 5.5), 2026-11-17.

Since the week builder and `days:all` (D90–D98), a daily rule is just a weekly rule that happens to
pick all seven days. Keeping it a separate type only costs: a third `_matches` branch, its own edit
rules ("This to-do repeats daily, so `days` can't be changed"), and a type a daily to-do can never
leave without being deleted. Tim's request (2026-11-17):

- every daily reminder becomes a weekly reminder on every day of the week;
- `/todo repeat daily` is effectively a shortcut for `/todo repeat weekly days:all`.

Tim asked for both segments in one session.

**Read first:** `CLAUDE.md` §3, §4 (repeating rules). Main code: `core/recurrence.py`,
`bot/options.py`, `bot/commands/repeat.py`, `migrations/versions/0003_server_lists.py` (pattern).

---

## Decisions (D99–D104)

| ID | Decision | Source |
|---|---|---|
| D99 | **No daily rule type.** "Every day" is a weekly rule with `weekdays` = all seven days (`core.recurrence.every_day(times, …)` builds it). Times, `start`, `end` and suspensions carry over unchanged. `DailyRule` is removed. | Tim |
| D100 | **Migration `0004`** rewrites every stored `{"type": "daily"}` rule (open, done and deleted to-dos alike) to `{"type": "weekly", "weekdays": [mon…sun]}`, keeping every other key. Pending occurrences stay as they are (same schedule). Downgrade does nothing: 0003-era code reads weekly rules, so converted rows simply stay weekly. | Claude |
| D101 | **`/todo repeat daily` stays** with the same options (no `every`, no `custom-times`) and creates exactly what `/todo repeat weekly days:all` creates. Its description says so. | Tim |
| D102 | **Wording.** A weekly rule on all seven days with the same times reads "Every day at 08:00 (zone)" (as daily rules did); with `every` ≥ 2, "Every 2 weeks, every day at 08:00 (zone)". Weeks with per-day times keep the D97 grouping. | Claude |
| D103 | **Leftover payloads.** `from_json` still reads `{"type": "daily", …}` as the every-day weekly rule, in case the bot ever starts before `migrate`; nothing writes that shape any more. | Claude |
| D104 | **Edits.** Former daily to-dos are weekly to-dos: `/todo edit` accepts `days`, `every` and `custom-times` on them. The "repeats daily" error wording goes away. | Follows from D99 |

---

## Segment 1 — Core and migration

- [x] `core/recurrence.py`: drop `DailyRule` (union, `_matches`, `_describe_pattern`); add
      `every_day(times, *, start, end, suspended) -> WeeklyRule`; `from_json` maps a legacy daily
      payload (D103); description wording (D102); module docstring.
- [x] `migrations/versions/0004_daily_to_weekly.py` (D100), logs the number of rows converted.
- [x] Tests: replace `DailyRule(...)` with `every_day(...)` everywhere (Haiku, mechanical);
      new unit cases for D102/D103; `tests/integration/test_migration_0004.py` (daily rows of every
      status converted, other rules untouched, start/end/suspended kept, downgrade is a no-op).

## Segment 2 — Bot and docs

- [x] `bot/options.py`: `daily_rule` → `every_day`; drop `DailyRule` from `_RULE_FIELDS` / `_KIND_NAMES`.
- [x] `bot/commands/repeat.py`: `daily` description "Add a to-do that repeats every day (same as weekly days:all)".
- [x] Unit tests in `test_options.py`: `daily_rule` equals `weekly_rule("all", …)`; editing an
      every-day to-do's `days`/`every` works.
- [x] `README.md`, `RUNBOOK.md` ("Upgrading to daily-as-weekly"), `CLAUDE.md` (§3 migrations,
      §4 repeating rules, §6 decisions).

## Manual tests (dev bot)

1. Before updating: create `/todo repeat daily title:old times:08:00`. Update (`./update.sh`, which
   migrates). `/todo show old` → "Every day at 08:00 (zone)"; the next reminder is unchanged.
2. `/todo edit old days:weekdays` → now "Every Monday, Tuesday, Wednesday, Thursday and Friday at 08:00".
3. `/todo repeat daily title:new times:09:00, 21:00` and `/todo repeat weekly title:new2 days:all
   times:09:00, 21:00` → both show "Every day at 09:00 and 21:00 (zone)".
4. `/todo edit new custom-times:true` opens the week builder with all seven days filled in.
5. `/todo edit new every:2` → "Every 2 weeks, every day at 09:00 and 21:00 (zone)".

---

## Handoff

**Built (2026-11-17, both segments in one session):** `DailyRule` is gone; `every_day()` /
`ALL_DAYS` in `core/recurrence.py`, legacy payloads read via `_legacy_daily` in `from_json`,
"Every day …" wording for all-seven-day weekly rules. Migration `0004_daily_to_weekly.py`
(one `UPDATE … || jsonb_build_object(...)`, logs the count, no-op downgrade).
`options.daily_rule` returns `every_day(...)`; `/todo repeat daily` description updated.

**Tests:** every `DailyRule(times=…)` in the suites became `every_day(…)`; round-trip cases that
used daily payloads now use the weekly every-day shape; two "wrong option for this rule type"
cases moved to a monthly-day rule; `test_daily_rule_refuses_custom_times` became
`…_accepts_custom_times` (D104). New: `tests/unit/test_recurrence_every_day.py` (22) and
`tests/integration/test_migration_0004.py` (9). Checks: ruff clean, 1109 passed (was 1079),
`alembic check` clean. Integration tests ran against PostgreSQL 16 (Claude's sandbox, no Docker),
not the compose 17 image.

**Deviations:** none. **Open questions:** none.
