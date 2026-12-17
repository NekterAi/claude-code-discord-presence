# Changelog

## 2.0.0 (2026-12-16)

First public release.

- Four states: Working, Thinking, Waiting, Idle, worked out from the kind of the last line in each session file. No hooks.
- A picture per state and a small round badge, by address or by uploaded asset name. Pictures given by address can move.
- A second line that rotates: all time, today, messages today, sessions active now.
- Optional: buttons, a session count, a countdown while idle, the activity type, clickable links.
- `init` command: writes a working config in one step and never changes an existing one.
- An edited `config.json` is picked up without a restart. A bad optional value is dropped with a warning and cannot stop the card.
- Original pixel art: four stills, four animations, seven badges.

## 1.0.0 (2026-12-16)

Private first version, never published.

- A card with a plan label, Working or Idle, all time tokens and hours, and a timer.
- Totals that survive Claude Code deleting old session files, with each message counted once.
- One running copy at a time, start at sign-in on Windows, and a test suite.
