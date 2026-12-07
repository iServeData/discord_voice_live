# Changelog

## 1.3.0 (2026-12-07)

- One counter per group: `VOICE_DEFER` names groups another counter owns (QuestersBoard's
  `/<game>/quester/voice.json`). While it answers with `"counted_by": "questersboard"`, the collector
  passes its counts on with `counted_by` and the group's own `observed_at`, and doesn't read the widget
  for that group. Quiet longer than `VOICE_DEFER_HOLD_SECONDS` (900), the group is counted here again.
- The announcer skips a group with `counted_by` (QuestersBoard posts its own kick-off notices) and edits a
  post still live for it to "ended" once.
- Posts read "Event details:" with the event's link on its own line, instead of "info:" and "Info:".
- CONTRIBUTING.md: how to run the tests and what must never be committed.

## 1.2.0 (2026-10-23)

- Shared schedule file: `events.json` can name a `schedule_file` that holds the schedule keys
  (timezone, slots, windows, channels, link, seed goal), so a website and the announcer read the
  same days and times. A key set in both files is an error. `--check` shows each event's slots and
  where they came from.
- The voice collector can take its groups from the same file with `VOICE_SCHEDULE_FILE`. If the
  file is briefly missing or broken it keeps the groups from the last `voice.json`.
- `seed_goal` is checked to be a whole number.

## 1.1.0 (2026-10-18)

- First public version of two jobs that have run in production since October 2026.
- Settings use generic names (`VOICE_GUILD_ID`, `VOICE_GROUPS`, `VOICE_OUT`, `VOICE_GRACE_SECONDS`).
- The announcer's events (schedule, windows, links, optional player count) moved from the code to
  `events.json`, with validation and a `--check` mode. Posting behavior is unchanged.
- One installer for both jobs, `deploy/announce_check.sh` for checks and test posts, example settings.
