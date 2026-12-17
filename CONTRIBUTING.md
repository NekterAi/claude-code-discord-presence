# Contributing

Thanks for looking. A few rules keep this tool what it says it is.

1. Run the tests before you open a pull request: `python -m unittest test_presence`. They must all pass.
2. A change must keep every promise in `SECURITY.md`: no hooks, no network calls, no new third party packages, nothing written outside `~/.claude-presence/`, and no reading of message content. The tests enforce most of this; do not weaken them.
3. New behavior needs a test that fails when the behavior is broken.
4. Anything new on the card must be off by default and must not break an existing `config.json`.
5. Never put personal data in an issue or a pull request: no `state.json`, no `config.json`, no session files, no log lines with paths. The output of `python presence.py status` is safe to share; it is numbers and counts only.
6. macOS and Linux reports are very welcome. Say which system and Python version, and paste the test output.
7. Art changes go through `art/make_art.py`, so the pictures can always be drawn again from source. Do not add copied or traced artwork.
