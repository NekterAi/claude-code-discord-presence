# What a Discord Rich Presence card can do

Researched 2026-12-16 from Discord's own docs (the `discord/discord-api-docs` repo, which is what docs.discord.com serves) and from the code and docs of three presence projects.

How to read the marks:

- **CONFIRMED (docs)**: Discord's documentation says so in plain words.
- **CONFIRMED (project)**: a well known open source project does it in shipped code.
- **NOT CONFIRMED**: the docs are silent and nobody was seen doing it.

"Confirmed" means written down by Discord or shipped by others. Since this was written, the starter setup of this tool (a GIF given by address as the large picture, a badge, hover text, the rotating line) has been reported working on a real profile on Windows. Nothing else here has been looked at on a real profile.

## 1. Fields a local client may set

A local program talks to the Discord desktop app over a pipe and sends one command, `SET_ACTIVITY`, with an activity object. No login, no token, only the application id. This is what `presence.py` already does.

| Field | Limit | What a viewer sees | Mark | Source |
| --- | --- | --- | --- | --- |
| `details` | 2 to 128 characters | First line under the app name | CONFIRMED (docs) | [1] [6] |
| `state` | 2 to 128 characters | Second line | CONFIRMED (docs) | [1] [6] |
| `timestamps.start` | Unix time | "12:34 elapsed", counting up | CONFIRMED (docs) | [4] |
| `timestamps.end` | Unix time | "12:34 left", counting down. With both set it still counts down | CONFIRMED (docs) | [4] |
| `assets.large_image` | 1 to 300 characters. An uploaded asset key or an image URL | The big picture | CONFIRMED (docs) | [2] [7] |
| `assets.large_text` | 2 to 128 characters | Tooltip when hovering the big picture | CONFIRMED (docs) | [2] [7] |
| `assets.small_image` | 1 to 300 characters. Key or URL | A small circle over the corner of the big picture | CONFIRMED (docs) | [2] [7] |
| `assets.small_text` | 2 to 128 characters | Tooltip when hovering the small circle | CONFIRMED (docs) | [2] [7] |
| `assets.large_url`, `assets.small_url` | 1 to 256 characters | Clicking the picture opens the link | CONFIRMED (docs), added July 2025 | [2] [7] [8] |
| `details_url`, `state_url` | 2 to 256 characters | Clicking the line of text opens the link | CONFIRMED (docs), added July 2025 | [1] [6] [8] |
| `party.size` | two whole numbers, current and maximum | "(2 of 3)" after the second line | CONFIRMED (docs) | [2] [3] |
| `party.id` | 2 to 128 characters | Nothing by itself; groups players | CONFIRMED (docs) | [6] |
| `buttons` | at most 2. Label 1 to 32 characters, URL 1 to 512 | Buttons under the card. You cannot see your own buttons; other people can | CONFIRMED (docs) | [2] [4] |
| `type` | only 0 Playing, 2 Listening, 3 Watching, 5 Competing | The header: "Playing Claude Code", "Watching Claude Code" and so on | CONFIRMED (docs), three types added July 2024 | [1] [8] |
| `status_display_type` | 0 name, 1 state, 2 details | Which text shows in the member list: the app name or one of the two lines | CONFIRMED (docs), added July 2025 | [2] [4] [8] |
| `name` | text | Replaces the app name on the top line | CONFIRMED (docs) for the Social SDK since October 2025, CONFIRMED (project) over the raw pipe (claude-rpc sends it). Not used here: the title comes from the application's own name | [4] [8] [10] |
| `instance`, `secrets` | | Join and spectate invites for games. No use here | CONFIRMED (docs) | [1] |

Things a local client cannot set: the app name's spelling rules and the app icon (both live in the Developer Portal), a custom status (type 4) and Streaming (type 1).

**Rate limit.** Discord's docs say a client may update its status 5 times per 20 seconds [2]. The old Rich Presence docs said one update per 15 seconds, and a Discord engineer confirmed in 2018 that a burst used to blank the card [9]. claude-rpc holds itself to 4 writes per 20 seconds and its change log describes the card going empty when it wrote faster [10]. PreMiD refuses to switch slides faster than every 5 seconds [13]. **CONFIRMED (docs and projects).** This tool keeps its existing floor of one write per 15 seconds, which is at most 2 writes in any 20 second window.

**A bad field sinks the whole update.** claude-rpc's change log: Discord rejects the entire update if one field is invalid, for example text shorter than 2 characters or a button without an http(s) link [10]. **CONFIRMED (project).** So every optional value is checked here before it is sent, and dropped if it is bad.

## 2. Animation

| Question | Answer | Mark | Source |
| --- | --- | --- | --- |
| Can an image uploaded as an Art Asset in the Developer Portal be animated? | No. Uploaded assets take PNG, JPEG and WebP. "Animated images are not supported for uploaded assets." | CONFIRMED (docs) | [2] [3] |
| Is an https image URL accepted in `large_image` and `small_image`? | Yes. Send the URL as the value. Discord fetches it through its media proxy and other people receive an `mp:` id, not your URL. | CONFIRMED (docs) | [2] [3] |
| Does an animated GIF at such a URL animate? | The docs say external URLs "support GIF, animated WebP, and AVIF", in contrast to uploaded assets. Written into the docs in April 2026 [5]. claude-rpc ships four GIF URLs as its card states and shows them moving in its README [10]. | CONFIRMED (docs and project) | [2] [3] [4] [5] [10] |
| Does that work over the raw local pipe, not only through Discord's SDKs? | Yes. claude-rpc and vscord both send image URLs over the pipe with no SDK. | CONFIRMED (project) | [10] [11] |
| APNG? | Not mentioned anywhere. | NOT CONFIRMED | |
| Size rules for a URL image | The docs only say it must have "the proper dimensions and size" and recommend 1024 x 1024 for all Rich Presence art. No byte limit is written down. | NOT CONFIRMED (no number exists) | [4] |
| How long Discord caches a URL | Not documented. Assume it caches by address: when the art changes, give the file a new name. | NOT CONFIRMED | |
| Where the animation plays (profile pop-out, full profile, member list, phone) and whether it plays all the time or only on hover | Not documented. | NOT CONFIRMED | |
| Does a GIF animate in the small round image too? | The docs treat both fields the same. Nobody was seen doing it. | NOT CONFIRMED | [2] |

**Short version:** a moving picture has to be a GIF (or an animated WebP) at a public https address. It cannot be done with art uploaded to the Discord application. Uploaded art can still change with the state (a different still picture per state), it just does not move.

## 3. How the well known projects make a card feel alive

**claude-rpc** (`rar-file/claude-rpc`) [10]. Driven by Claude Code hooks, which this tool does not use.

- One picture per state, all GIFs on a public host: working, thinking, compacting, shipped, idle, stale, notification ("waiting on you").
- Thinking starts when a prompt is submitted (UserPromptSubmit hook). Working starts when a tool starts (PreToolUse hook). Waiting means Claude Code raised a notification, for example a permission prompt (Notification hook). Idle when the turn ends (Stop hook).
- The small image is a status icon, uploaded to its own Discord application.
- Text lines are templates. While idle the two lines rotate through a list every 12 seconds: week hours, streak, lifetime tokens, model split, cost. A frame is skipped when its numbers are empty.
- Two or more live sessions show as a party, "(2 of 2)".
- A button under the card. A "just shipped" frame for 60 seconds after a git push.
- Writes are coalesced: never closer than 4 seconds, never more than 4 in 20 seconds.
- It also talks to the network (usage numbers, community totals, updates), which this tool does not do.

**vscord** (`leonardssh/vscord`, the VS Code presence) [11].

- A large and a small image per state: editing, viewing, debugging, idle, not in a file. All are https URLs to PNG files in its GitHub repo. No animation.
- The picture also changes with the language of the open file (130 of them).
- Idle after 300 seconds without input, with its own text ("Idling", "zZz") and an option to remove the card when idle.
- Up to two buttons, different per state. A privacy mode that hides file and workspace names.

**PreMiD** (browser extension, hundreds of site presences) [12] [13] [14].

- Images by URL, logo 512 x 512.
- A slideshow: alternate between sets of card data on a timer, at least 5 seconds per slide. Its docs warn that many slides or short intervals distract.
- The small image carries secondary context, for example playing or paused.
- Elapsed and remaining timers, party size, buttons, the activity type and the status display type are all exposed.

**The techniques, in one list**

1. Swap the large image when the state changes.
2. Make that image a GIF so it moves between swaps (URL only).
3. Use the small round image as a badge (plan, status).
4. Put the less important words in the two tooltips.
5. Rotate the second line through a few numbers, slowly.
6. Show a running timer, or a countdown.
7. Show several sessions as a party count.
8. One or two buttons.
9. Have a real idle state, then remove the card.
10. Never write faster than Discord allows, and never send a bad field.

## 4. What needs hosting and what does not

| Feature | Upload to the Discord application | Public https hosting | Neither |
| --- | --- | --- | --- |
| A still picture per state | yes (Rich Presence, Art Assets) | or this | |
| A moving picture per state (GIF) | not possible | required | |
| The round plan badge | yes | or this | |
| Tooltips, rotating line, extra states, timer, countdown, party count, activity type | | | yes |
| Buttons and clickable links | | | yes, but each needs a destination URL |

Up to 300 assets can be uploaded per application. Keys are forced to lower case. A new upload can take some minutes before the Discord app shows it (common experience, **NOT CONFIRMED** by the docs).

## 5. What this tool can tell without hooks

Checked on one Windows PC on 2026-12-16, by reading only line types, stop reasons and timestamps. No text was read. Claude Code's session file format is not a public interface, so a later version may behave differently.

**How lines reach the disk.** A watcher followed three live session files for four minutes (34 assistant lines). All lines of one assistant message arrived together, in the same quarter second, when the message was complete. A thinking block stamped up to 71 seconds earlier (median 8 seconds) landed in the same instant as the tool call that followed it. So while the model is writing, the file is quiet and its last message line is a user line (a prompt or a tool result).

**What the last message line means**, measured over 68 recent session files (roughly 28,000 assistant lines and 16,000 user lines):

| The transcript ends on | What comes next | So the state is |
| --- | --- | --- |
| a user line (prompt or tool result) | an assistant line in about 95 percent of cases (and 95 percent of the time, counting at most 90 seconds per gap) | the model is writing |
| an assistant line with stop reason `tool_use` (or none) | a tool result or more of the same message in more than 99.9 percent of cases | a tool call is open |
| an assistant line with stop reason `end_turn` | a new prompt, or the rest of the same final message. An unprompted tool call followed in about 1 percent of cases, usually minutes later | the turn is over, Claude Code is waiting for the user |

**Detectable, and built:**

- **Working**: a transcript changed inside the working window and a tool call is open.
- **Thinking**: every busy transcript ends on a user line and has been quiet for at least `thinking_seconds` (default 10). Wrong for at most the working window (90 seconds) after an interrupt or a slash command, which also leave a user line last.
- **Waiting**: the newest session file ends on a finished turn.
- **Idle**: nothing in flight and the last finished turn is more than `waiting_minutes` old, or the transcript went quiet mid turn.
- **Sessions active now**, counted with their subagents.
- **Today's tokens, messages and active time.**

**Not detectable from transcripts, so not built:**

- A permission prompt. It writes nothing. A tool that runs for five silent minutes and a question nobody answered look exactly the same, so both fall to Idle after the working window.
- Which tool is running, which file, which project, which model: the tool is forbidden to read those, by design.
- Subscription usage (the percent of the weekly limit). That needs a network call with the login token. Forbidden.
- Whether Claude Code is open at all when it is silent. That needs a process list.

## 6. The design this tool ships with

This is what `python presence.py init` sets up, and why.

1. **Large picture: the mascot at the laptop, one GIF per state, given by address.** That is the only way a picture on a card can move. The same pictures exist as stills for anyone who prefers to upload them to their own Discord application.
2. **Small picture: a badge.** A plan badge when the plan is known, the mascot's face otherwise. Its tooltip is the plan label.
3. **First line: plan and state**, with the four states (`"states": "detailed"`).
4. **Second line rotates** every 30 seconds: all time, today, messages today, sessions active now. One Discord write per change, never closer than 15 seconds.
5. **Timer** is the elapsed time of the working streak. A countdown while idle is available but off: a card that counts down to its own disappearance is more odd than lively.
6. **Party count off**: "(2 of 3)" after a rotating line reads badly. Turn it on if the second line is not rotating.
7. **Buttons off**: each needs a destination, and you cannot see your own.
8. **Activity type stays Playing.** "Watching ClaudeCode" or "Competing in ClaudeCode" are available as a joke.

## Sources

1. Discord docs, RPC, SET_ACTIVITY: https://docs.discord.com/developers/topics/rpc#setactivity
2. Discord docs, Gateway Events, Activity Object (fields, types, status display types, assets, asset image formats, buttons, the 5 per 20 seconds warning): https://docs.discord.com/developers/events/gateway-events#activity-object
3. Discord docs, Setting a User's Rich Presence (Embedded App SDK), "Using External Custom Assets": https://docs.discord.com/developers/rich-presence/using-with-the-embedded-app-sdk
4. Discord docs, Setting Rich Presence (Social SDK): timestamps, field URLs, buttons, status text, Rich Presence without authentication: https://docs.discord.com/developers/discord-social-sdk/development-guides/setting-rich-presence
5. Pull request "Document supported image formats for Rich Presence assets", merged 2026-04-07: https://github.com/discord/discord-api-docs/pull/8280
6. Social SDK reference, Activity (length limits of details, state and their URLs): https://discord.com/developers/docs/social-sdk/classdiscordpp_1_1Activity.html
7. Social SDK reference, ActivityAssets (length limits; "rendered as a small circle over the largeImage"): https://discord.com/developers/docs/social-sdk/classdiscordpp_1_1ActivityAssets.html
8. Discord change log (2024-07-25 activity types for SET_ACTIVITY; 2025-07-17 clickable links and status text; 2025-08-11 URL fields; 2025-10-15 custom activity name): https://docs.discord.com/developers/change-log
9. Issue "Discord Rich Presence SDK rate limit is incorrect", with a Discord engineer's answers: https://github.com/discord/discord-api-docs/issues/668
10. claude-rpc: README, `src/default-config.js` (states, GIF URLs, rotation, rate limits), `CHANGELOG.md`: https://github.com/rar-file/claude-rpc
11. vscord: README and the settings in `package.json`: https://github.com/leonardssh/vscord
12. PreMiD, PresenceData: https://docs.premid.app/v1/api/presence-data.html
13. PreMiD, Slideshow (5000 ms minimum): https://docs.premid.app/v1/api/slideshow.html
14. PreMiD, guidelines (images, small image, buttons): https://docs.premid.app/v1/guide/guidelines.html
15. Discord docs, Best Practices for Rich Presence (keep it short, use the tooltips, 1024 x 1024 art, art for every state): https://docs.discord.com/developers/rich-presence/best-practices
