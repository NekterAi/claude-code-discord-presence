# Claude Code Discord presence

[![tests](https://github.com/NekterAi/claude-code-discord-presence/actions/workflows/tests.yml/badge.svg)](https://github.com/NekterAi/claude-code-discord-presence/actions/workflows/tests.yml)

<img src="art/claude_working.gif" width="160" alt="A small orange pixel mascot typing behind a laptop">

Shows what your Claude Code is doing as a Rich Presence card on your Discord profile, with a pixel mascot that moves.

```
ClaudeCode
Max 20x · Working                  (or Thinking, Waiting, Idle)
1.25B+ tokens · 300h+ all time     (this line rotates)
12:34 elapsed
```

One Python file. Standard library only. No hooks, no changes to Claude Code, no network calls. License: MIT.

**Unofficial. Not affiliated with or endorsed by Anthropic or Discord. Claude and Claude Code are trademarks of Anthropic.**

Tested on Windows 11 with Python 3.13 and 3.14, where it runs every day. On macOS and Linux the test suite passes on every change, but nobody has yet watched it drive a real Discord card there.

## Set it up with Claude Code

Open the Discord desktop app, then paste this into Claude Code:

```
Set up https://github.com/NekterAi/claude-code-discord-presence for me. Clone it into my home folder, read its README.md and SECURITY.md, run "python -m unittest test_presence" inside it (python3 on macOS and Linux) and stop if any test fails, ask me for my plan label (for example "Max 20x", or none), run "python presence.py init" with --plan if I gave one, then follow the README steps for my operating system to start it in the background and to start it at login, wait 30 seconds, run "python presence.py status" and tell me what it printed and what to check in Discord.
```

## Set it up by hand (Windows)

You need Python 3 from python.org, the Discord desktop app (the browser version cannot show a card), and Claude Code used at least once.

1. In Discord: User Settings, Activity Privacy, switch on sharing your activity with others.
2. In PowerShell:

   ```powershell
   git clone https://github.com/NekterAi/claude-code-discord-presence.git
   cd claude-code-discord-presence
   python -m unittest test_presence
   python presence.py init --plan "Max 20x"
   python presence.py run
   ```

   Leave out `--plan` for no plan label. The first run reads every Claude Code session file once, which can take a minute or two. Use Claude Code, then look at your Discord profile. Ctrl+C stops it and clears the card.
3. To run it hidden and start it at every sign-in:

   ```powershell
   powershell -ExecutionPolicy Bypass -File .\install-autostart.ps1
   ```

   This puts one shortcut in your Startup folder and starts it now. It does not touch the registry, Task Scheduler or Claude Code. Do not move the folder afterwards; the shortcut points at it.

## macOS and Linux (untested)

The test suite passes on macOS and Linux, but nobody has yet run it against a real Discord app there. The steps should be the same with `python3`:

```
git clone https://github.com/NekterAi/claude-code-discord-presence.git
cd claude-code-discord-presence
python3 -m unittest test_presence
python3 presence.py init --plan "Max 20x"
python3 presence.py run
```

There is no install script for start at login. On macOS a LaunchAgent that runs `python3 /full/path/presence.py run` at load will do it; on Linux, a systemd user service or your desktop's autostart. If the tests fail or the card does not show, please open an issue with the output of `python3 presence.py status`.

## What it shows

- First line: your plan label (optional) and the state: Working, Thinking, Waiting or Idle.
- Second line, changing every 30 seconds: tokens and hours all time, tokens and active time today, messages today, sessions active now.
- A timer for the current working streak.
- A large picture per state (the mascot typing, thinking, waving, asleep) and a small round badge.
- Fifteen minutes after Claude Code goes quiet, the card disappears.

Everyone who can see your Discord activity sees these numbers. Nothing on the card says what you are working on.

## What it reads, and what it never does

- It reads Claude Code's local session files (`projects/**/*.jsonl` in the Claude Code folder), read only. From each line it takes the token counts, the message and request ids (to count each message once), the timestamp, the line type and the stop reason. It never reads the text of prompts or replies.
- It adds no hooks and changes nothing in Claude Code. It never opens Claude Code's settings or credentials files.
- It makes no network calls. It talks only to the Discord desktop app on your computer, through Discord's local pipe (a local socket on macOS and Linux). No telemetry, no update check.
- Discord itself loads the pictures, by URL, from this repo's `art/` folder.
- It writes only in its own folder, `~/.claude-presence/` (on Windows `%USERPROFILE%\.claude-presence\`).

`SECURITY.md` has the exact paths and fields, and the tests and greps that prove each of these.

## Your plan label and badge

`init --plan "Max 20x"` sets the label and picks the 20x badge. `--plan "Max 5x"` picks the 5x badge. Any other plan, or none, gets the plain mascot badge.

To change it later, edit `config.json` in `~/.claude-presence/`:

- `plan_label`: the text before the dot, or empty for none.
- `small_image`: change the file name at the end of the address to `badge_20x.png`, `badge_5x.png` or `badge_claude.png`.

A running copy picks up the edit within 15 seconds. `init` never changes a config that already exists.

## Use your own Discord application

The starter config uses a shared Discord application id, so you can skip the Discord Developer Portal. An application id is public, like a username. It only decides the card's title ("ClaudeCode"). It gives nobody access to your account.

If you want your own title, or do not want to depend on the shared application:

1. Open discord.com/developers/applications, choose New Application and give it the name you want on the card.
2. Copy its Application ID from the General Information page.
3. Run `python presence.py init --client-id YOUR_ID`, or put the id in `client_id` in an existing `config.json`.

The pictures still work, because they are addresses, not uploads. If you would rather not load pictures from this repo, upload the PNG files from `art/` to your application (Rich Presence, Art Assets) and use the asset names in the config in place of the addresses. Uploaded pictures do not move; Discord only animates pictures given by address.

## Stop and uninstall

- Running in a terminal: Ctrl+C.
- Started by the install script: `powershell -ExecutionPolicy Bypass -File .\uninstall-autostart.ps1` removes the Startup shortcut and stops the running copy, found by the process id in its lock file, never by name. Add `-StopOnly` to stop it and keep the shortcut.
- To remove everything: stop it, delete `~/.claude-presence`, delete this folder.

## Commands

| Command | What it does |
| --- | --- |
| `python presence.py init` | Writes a first `config.json`. Options: `--plan "Max 20x"`, `--client-id YOUR_ID`. Never changes an existing one. |
| `python presence.py run` | Runs in the foreground and keeps the card up to date. Only one copy runs at a time. |
| `python presence.py status` | Totals, today's numbers, the current state, whether a copy is running, whether Discord can be reached, and any config warnings. |
| `python presence.py preview` | Prints exactly what would be sent to Discord right now. Does not touch Discord. |
| `python presence.py scan` | Updates the totals from the session files and exits. |

## Config

`~/.claude-presence/config.json`. Only `client_id` is required. A value that cannot be used is dropped and named in `status` and in `presence.log`; the rest of the card carries on. Edits are picked up without a restart.

| Key | Default | Meaning |
| --- | --- | --- |
| `client_id` | none | The Discord Application ID. |
| `plan_label` | empty | Text before the dot on the first line. |
| `states` | `basic` | `basic`: Working and Idle. `detailed`: adds Thinking and Waiting. |
| `state_images` | none | Large picture for `working`, `thinking`, `waiting`, `idle`. An `https://` address or an uploaded asset name. |
| `state_texts` | none | Hover text of the large picture, per state. |
| `large_image`, `large_text` | empty | Picture and hover text for any state that has none of its own. |
| `small_image` | empty | The small round badge. |
| `small_text` | the plan label | Hover text of the badge. |
| `state_small_images` | none | A different badge per state. |
| `rotate` | none | The lines the second line steps through: `all_time`, `today`, `messages_today`, `sessions`. A line with nothing to say is skipped. |
| `rotate_seconds` | 30 | How long each of those lines stays. Never less than 15. |
| `working_seconds` | 90 | A session counts as active if its file changed this recently. |
| `thinking_seconds` | 10 | How long the model must have been writing before the card says Thinking. |
| `waiting_minutes` | 5 | How long the card says Waiting after a finished turn, before Idle. |
| `idle_minutes` | 15 | How long after the last activity the card is removed. |
| `update_seconds` | 15 | How often it checks, and the fastest it updates Discord. 15 is the minimum. |
| `hours_mode` | `clock` | `clock`: time during which at least one session was active. `per_file`: every session and subagent added up. |
| `buttons` | none | Up to two: `[{"label": "...", "url": "https://..."}]`. Other people see them. You cannot see your own. |
| `party` | false | `true` shows "(2 of 3)" when several sessions are open. |
| `activity_type` | `playing` | The header: `playing`, `listening`, `watching` or `competing`. |
| `status_display` | empty | What shows next to your name in the member list: `name`, `details` or `state`. |
| `idle_countdown` | false | `true` turns the timer into a countdown to the card's removal while Idle or Waiting. |
| `large_url`, `small_url`, `details_url`, `state_url` | empty | Makes the picture, the badge or a line of text a link. |

`init` writes `client_id`, `plan_label`, `states`, `state_images`, `state_texts`, `small_image`, `small_text`, `rotate` and `rotate_seconds`. `config.example.json` is that same file with no plan label.

## The four states

| State | When |
| --- | --- |
| Working | A session changed in the last 90 seconds and a tool call is open, or the model has only just been handed its turn. |
| Thinking | The model has been writing for 10 seconds or more. |
| Waiting | The newest session finished its turn in the last 5 minutes. It is your move. |
| Idle | The finished turn is older than that, or a session went quiet in the middle of a turn. |

It works these out from the kind of the last line in each session file and from when the file last changed. Limits:

- A permission prompt writes nothing to the session file. A tool that runs silently for more than 90 seconds and a question left unanswered look the same, so both show as Idle. Raise `working_seconds` if you run long builds.
- After an interrupt (Esc) or a slash command, the card can say Thinking for up to 90 seconds when nothing is happening.
- The card is checked every 15 seconds, so a shorter state can be missed.
- Claude Code's session file format is not a public interface. If it changes, the states can go wrong until this tool is updated. The totals depend only on the usage numbers.

## How the numbers are counted

- **Tokens**: input, output, cache creation and cache read, from the usage numbers on assistant lines. Each message is counted once, even when Claude Code copies it into another session file (resumed and forked sessions do that).
- **Hours**: time during which at least one session was active, where active means lines less than 5 minutes apart. Two sessions at once count once.
- **All time**: Claude Code deletes old session files after a while, so the tool keeps its own running totals in `state.json`. All time means since the tool first ran, plus whatever was still on disk then.
- **Today**: your local calendar day. Messages are assistant messages, subagents included.
- **Sessions active now**: sessions whose files changed in the last 90 seconds. A session's subagents count as that session.

## The art

The mascot and badges in `art/` are original pixel art in the Claude Code style, drawn by `art/make_art.py` on a 32 by 32 grid. They are not Anthropic's artwork and not an official logo. `art/contact_sheet.png` shows all of it. To draw it again: `pip install pillow`, then `python art/make_art.py`. The tool itself never needs Pillow.

## Troubleshooting

Start with `python presence.py status`.

- **"Discord pipe: could not be opened"**: the Discord desktop app is not running.
- **"client_id: not set"**: run `python presence.py init`.
- **State is "none"**: no session file changed in the last 15 minutes, so there is no card. Use Claude Code and look again.
- **Status looks right but there is no card**: check Activity Privacy in Discord, then read `presence.log` in `~/.claude-presence/`. "rejected the activity" means Discord refused a value; `code 4000` means it does not know the `client_id`.
- **The picture is missing**: an address must start with `https://` and be reachable from the internet; an asset name must match an upload in your own application.
- **"config warning" in `status`**: an optional value was dropped. The line names the key.

## Tests

```
python -m unittest test_presence
```

They use made-up session files in temp folders and a local stand-in for Discord. They never touch your real session files, your `~/.claude-presence` folder or the real Discord pipe.

## More

- `SECURITY.md`: what it reads and writes, and how to check that yourself.
- `RESEARCH.md`: what a Discord card can and cannot do, with sources.
- `CONTRIBUTING.md`, `CHANGELOG.md`.

## License

MIT. See `LICENSE`.
