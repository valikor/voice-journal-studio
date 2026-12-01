# Contributing

Issues and pull requests are welcome, especially: Linux/Windows paths, other language pairs, a GGML conversion of the LoRA adapter, and docs.

## Before you start

Do the README Quick start once (tools, `.venv`, `config.local.json`, `python3 -m vjs.doctor` says `Ready.`), so you can run the app as well as the tests. If it doesn't get that far, [`docs/TROUBLESHOOTING.md`](docs/TROUBLESHOOTING.md) covers the usual blockers.

## Tests

Python 3.10+ (stdlib `unittest`; pytest is not required). From the project folder:

```bash
python3 -m unittest tests.test_textutil tests.test_notes_pure tests.test_doctor -v
./.venv/bin/python tests/test_notes.py        # note-vs-card consistency examples (plain script)
node tests/test_notation.js                   # needs Node; reads the parser out of web/app.js
```

- `tests/test_idempotent_edits.py` needs a **populated** `data/studio.db` (it copies it and starts a server on port 8791 to apply the same edit twice). On a fresh checkout it fails at the first query. Don't run it against real data if you care about the copy.

## Privacy rules for contributions

- Never commit recordings, transcripts, `data/`, `config.local.json` or real names. Use the synthetic demo data (`scripts/make_demo_audio.py`) or invented names.
- Before you push, run the release gate: `python3 scripts/pii_gate.py . --deny your-denylist.json`. It fails on home-directory paths, email addresses, phone numbers, IP addresses, key-like strings, and any name on *your* private denylist list (a JSON array of strings; keep it out of the repo). Without `--deny` it checks only the generic patterns and says so.
- Processing stays local: no network calls except `localhost` (whisper-server, LM Studio).

## Code

- Keep the review app dependency-free (no build step).
- Never let `vjs` talk to anything but `localhost` (whisper-server, LM Studio): `doctor` skips, rather than contacts, a non-local `whisper.host` or `llm.base_url`, and that check assumes the rest of the code keeps the same rule.
- Keep `config.example.json` free of real names; anything personal belongs in the gitignored `config.local.json`.
- Update the docs when a command, flag or check changes: `README.md`, this file, and `docs/TROUBLESHOOTING.md` for anything a user can trip on.
