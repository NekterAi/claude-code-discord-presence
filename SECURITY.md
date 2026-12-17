# Security

This is a small local tool. This page says exactly what it touches, what it never does, and how to check both yourself.

## What it reads

| Where | What |
| --- | --- |
| `<Claude Code folder>/projects/**/*.jsonl` (the folder is `~/.claude`, or `CLAUDE_CONFIG_DIR` if that is set) | Claude Code's session files, opened read only. Folders reached through links are not followed. |
| `~/.claude-presence/` (or `CLAUDE_PRESENCE_HOME`) | Its own config, totals, log and lock. |

From each session line it looks at these keys and no others:

- top level: `timestamp`, `type`, `requestId`, and `uuid` (only as an id of last resort)
- inside `message`: `id`, `usage` (the four token counts) and `stop_reason`

It never looks at `message.content`, which is where prompts, replies, tool calls and file contents are.

## What it writes

Only inside `~/.claude-presence/`:

| File | Contents |
| --- | --- |
| `config.json` | Written once by `init`, and only if it does not exist. After that it is yours. |
| `state.json`, `state.json.bak` | Running totals. Per session file: its path relative to the projects folder, size, how far it was read, token and time totals, and one letter for how it ends. Per message: a hash of its ids and a token count. Per day: two totals. (`state.json.tmp` exists for a moment during each save. A damaged file is set aside as `state.json.unreadable`.) |
| `presence.log` | Start, stop, connect, state changes, config warnings. Capped at 256 KB. |
| `presence.lock` | The process id of the running copy. |

Note that `state.json` holds the relative paths of your session files, and Claude Code names project folders after the folders you work in. That file stays on your disk and is never sent anywhere. Do not attach it to an issue.

`install-autostart.ps1` writes one more thing, and only when you run it: a shortcut named `Claude Code Presence.lnk` in your Windows Startup folder.

## What it sends

One thing, to one place: a `SET_ACTIVITY` command to the Discord desktop app on the same computer, over Discord's local pipe (`\\?\pipe\discord-ipc-0` to `9` on Windows, a `discord-ipc-N` unix socket elsewhere). `python presence.py preview` prints that command exactly. It holds the text you put in `config.json`, a state name, numbers, picture addresses, the tool's own process id and a random id for matching Discord's reply.

## What it never does

- No hooks. It does not edit Claude Code's settings and does not run inside Claude Code.
- It never opens Claude Code's credentials or settings files, or anything in the Claude Code folder that is not a `.jsonl` file under `projects`.
- It never writes inside the Claude Code folder.
- No network calls: no HTTP, no DNS, no telemetry, no update check, no auto update.
- It starts no other programs.
- No third party packages. `art/make_art.py` uses Pillow, and the tool never imports or runs it.
- No transcript text, file path, folder name or project name is printed, logged or put on the card.

## Trust boundary

- **Discord.** Whatever is on the card is visible to everyone who can see your Discord activity. That is the point of the tool, so decide whether you want your token totals public.
- **The pictures.** The starter config gives Discord the addresses of pictures in this repo's `art/` folder, and Discord fetches them through its own image proxy. Your computer does not fetch them. Whoever controls this repo controls what those addresses show. To remove that dependency, upload the PNG files to your own Discord application and use asset names in `config.json`, or host the files yourself.
- **The shared application id.** The starter config uses a shared Discord application id. An application id is a public identifier. It sets the card's title. It is not a credential: it gives nobody access to your Discord account, and this tool never asks Discord for a login, a token or a permission. If the shared application is renamed or deleted, your card's title changes or the card stops; `init --client-id` switches you to your own.
- **Other users of your computer.** Anyone who can edit `~/.claude-presence/config.json` can change what your card says, and anyone who can read `state.json` can see the names of your project folders. On macOS and Linux the tool creates its folder for your user only (mode 700). On Windows it relies on your user profile's own protection. A folder that already existed keeps the permissions it had.

## Check it yourself

Tests (run `python -m unittest -v test_presence`):

| Claim | Test |
| --- | --- |
| No network code, no subprocesses, standard library only | `ConstraintTests.test_source_has_no_network_code_and_no_forbidden_references` |
| Only `.jsonl` files under `projects` are opened, read only; nothing is written in the Claude Code folder | `ConstraintTests.test_claude_folder_is_never_written_and_only_transcripts_are_opened` |
| Only the listed keys of a line are ever looked at | `LineKindTests.test_only_the_listed_keys_are_ever_looked_at` |
| `state.json` holds numbers and hashes, not text | `LedgerTests.test_state_file_holds_numbers_and_hashes_not_transcript_text` |
| Nothing private reaches Discord or the log | `DaemonTests.test_working_idle_clear_and_a_new_streak`, `OptionalDaemonTests.test_working_thinking_waiting_idle_and_gone` |
| `init` never changes an existing config and touches nothing else | `InitTests.test_init_never_changes_an_existing_config`, `InitTests.test_init_makes_the_folder_and_touches_nothing_else` |

Greps you can run in a minute:

```
grep -n -E "^\s*(import|from) " presence.py
grep -n -E "urllib|http\.client|requests|webbrowser|subprocess|os\.system|popen|AF_INET" presence.py
grep -n "socket" presence.py
```

The first lists standard library modules only. The second prints nothing. The third shows the one place a socket is used: the class that opens Discord's local unix socket (`AF_UNIX`), plus a few comments. The file is about 2,200 lines; the part that reads session lines is the function `parse_line`.

## Supported versions

| Version | Supported |
| --- | --- |
| 2.x (latest release) | Yes |
| 1.0.0 | No. It was never published. |

## Reporting a problem

Please use GitHub's private vulnerability reporting on this repo (the Security tab, "Report a vulnerability"). Do not open a public issue for a security problem. Never include your `state.json`, your session files or anything from them.
