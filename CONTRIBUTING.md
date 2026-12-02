# Contributing

Issues and pull requests are welcome, especially: Linux/Windows paths, other language pairs, a GGML conversion of the LoRA adapter, and docs.

## Before you start

Do the README Quick start once (tools, `.venv`, `config.local.json`, `python3 -m vjs.doctor` says `Ready.`), so you can run the app as well as the tests. If it doesn't get that far, [`docs/TROUBLESHOOTING.md`](docs/TROUBLESHOOTING.md) covers the usual blockers.

## Tests

Python 3.10+ (stdlib `unittest`; pytest is not required). From the project folder:

```bash
python3 -m unittest tests.test_textutil tests.test_notes_pure tests.test_doctor tests.test_wipe tests.test_setup_sh -v
python3 -m unittest tests.test_idempotent_edits -v   # starts the review app on port 8791; skips if it cannot
./.venv/bin/python tests/test_notes.py        # note-vs-card consistency examples (plain script)
node tests/test_notation.js                   # needs Node; reads the parser out of web/app.js
```

- `tests/test_setup_sh.py` runs `scripts/setup.sh` inside throwaway copies of the checkout with a fake HOME and stub tools (pip, brew, ffmpeg, whisper-server, curl), so it takes seconds and never downloads or installs anything. Its one test that has to hide a real Homebrew tool from `setup.sh` skips on a Mac where that cannot be done.
- `tests/test_idempotent_edits.py` applies the same split / added line / hide twice through the app and checks nothing changed. It runs against a copy of `data/studio.db` when that has a card to edit, and otherwise against a synthetic fixture it writes itself (a few lines, one moment, all invented). It needs an interpreter with `requirements.txt` installed (yours, or `.venv` from `setup.sh`) and port 8791 free; without those it skips. Run it as the plain script (`./.venv/bin/python tests/test_idempotent_edits.py`) to get one PASS/FAIL line per check.
- GitHub Actions runs the same commands on macOS (`.github/workflows/ci.yml`).

## Privacy rules for contributions

- Never commit recordings, transcripts, `data/`, `config.local.json` or real names. Use the synthetic demo data (`scripts/make_demo_audio.py`) or invented names.
- Before you push, run the release gate: `python3 scripts/pii_gate.py . --deny your-denylist.json`. It fails on home-directory paths, email addresses, phone numbers, IP addresses, key-like strings, and any name on *your* private denylist list (a JSON array of strings; keep it out of the repo). Without `--deny` it checks only the generic patterns and says so.
- Processing stays local: no network calls except `localhost` (whisper-server, LM Studio).

## Code

- Keep the review app dependency-free (no build step).
- Never let `vjs` talk to anything but `localhost` (whisper-server, LM Studio): `doctor` skips, rather than contacts, a non-local `whisper.host` or `llm.base_url`, and that check assumes the rest of the code keeps the same rule.
- Keep `config.example.json` free of real names; anything personal belongs in the gitignored `config.local.json`.
- Update the docs when a command, flag or check changes: `README.md`, this file, and `docs/TROUBLESHOOTING.md` for anything a user can trip on.
