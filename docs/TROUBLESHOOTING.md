# Troubleshooting

Start here:

```bash
python3 -m vjs.doctor        # works before the venv exists (stdlib only)
./vjs.sh doctor              # the same checks through the launcher; needs .venv (step 2 of the README)
```

Every check prints `✓` or `✗` followed by the fix. Exit code `0` = ready, `1` = something required failed. This page explains the failures you are most likely to hit, in the order `doctor` checks them.

## `./vjs.sh doctor` (or any `./vjs.sh …`) fails with "No such file or directory"

The launcher runs `./.venv/bin/python`, which doesn't exist yet. Create it first (README step 2):

```bash
python3 -m venv .venv && ./.venv/bin/pip install -r requirements.txt
```

Until then use `python3 -m vjs.doctor`, which only needs the standard library. If the venv exists but is broken, delete and recreate it: `rm -rf .venv && python3 -m venv .venv && ./.venv/bin/pip install -r requirements.txt`.

## Full Disk Access / Terminal

`✗ recordings folder: can't read …` or `! no permission to read …` during `run`.

- macOS withholds `~/Documents`, `~/Desktop`, `~/Downloads` and the Voice Memos library from Terminal until you allow it. Go to **System Settings → Privacy & Security → Full Disk Access**, add **Terminal** (or iTerm), then **quit and reopen** the terminal app. The setting applies to the app you type in, not to `vjs`.
- Then run `python3 -m vjs.doctor` (or `./vjs.sh doctor`) again. It opens a file from the recordings folder to prove access is actually granted.
- If you don't want to grant access at all, put your recordings somewhere outside those folders (for example `~/VoiceMemosInbox`, which the example config reads) and point `sources` at it.
- If a *recording* is unreadable rather than the folder (an iCloud-only file, an external drive that isn't mounted, a file owned by another account), `doctor` names it. Download it from iCloud / plug the drive in, or move it out of `sources`.

## LM Studio: server not started / model not loaded

`✗ LM Studio server + model: LM Studio is not answering at http://localhost:1234/v1/models …`

1. Open LM Studio → **Developer** tab → **Start Server**. Leave it running.
2. If it is running: check the port. LM Studio's default is `1234`; if yours listens somewhere else, change `llm.base_url` in `config.local.json` to `http://localhost:<port>/v1`. LM Studio must be reachable over `localhost` or `127.0.0.1`: `doctor` deliberately never contacts another machine, and reports a non-local `llm.base_url` as skipped.
3. If it answers with an HTTP error instead, restart the server in LM Studio, then rerun `doctor`.

`…no model is loaded…` — a model is downloaded but not in memory. Download the model id that `llm.model` names (Qwen3-30B-A3B by default) in LM Studio, or just run `./vjs.sh run`: it loads the model from `llm.model` via LM Studio's CLI (change `llm.model` in `config.local.json` to use a different model).

`✓` with `loaded: <some other model>` — reachable, but not the model `vjs` expects. `./vjs.sh run` unloads what's loaded and loads the configured one if memory allows.

If LM Studio is closed, `./vjs.sh run` tries `lms server start` (LM Studio's CLI at `~/.lmstudio/bin/lms`; `llm.lms_bin` in config if yours is elsewhere). Without the CLI, start the server by hand.

Once LM Studio is up, `run` can nominate moments and `serve` can suggest translations and Polish work.

## Whisper model paths

`✗ whisper models: model file(s) missing: …` — the two model files aren't where `whisper.model` and `whisper.vad_model` say (by default `~/whisper-models/`):

| File | What it is | Where to get it |
|---|---|---|
| `ggml-large-v3.bin` | the speech-to-text model (~3 GB) | `curl -LO https://huggingface.co/ggerganov/whisper.cpp/resolve/main/ggml-large-v3.bin` |
| `ggml-silero-v5.1.2.bin` | the voice-activity model that splits speech from silence (~2 MB) | `curl -LO https://huggingface.co/ggml-org/whisper-vad/resolve/main/ggml-silero-v5.1.2.bin` |

Put both in `~/whisper-models`, or set `whisper.model` / `whisper.vad_model` in `config.local.json` to where they are (a `~/…` path or a full path). `doctor` checks that the files you point it at exist; it does not check that a download finished, so if `run` fails at transcription, confirm the file sizes and re-download.

`whisper-server` itself is installed by `brew install whisper-cpp`; `doctor` says if it's not on your `PATH`, or if `whisper.server_bin` points at something that isn't executable, or if the VAD helper `whisper-vad-speech-segments` is missing (the same `brew` formula installs it).

`– whisper server running` with the note "not running …" is **normal and not an error** (`doctor` deliberately prints a `–`, not a `✓`, next to it): `./vjs.sh run` starts whisper-server itself and waits up to ~3 minutes for it. If `run` fails with `whisper-server did not come up`, read `data/whisper-server.log` for the reason. If it fails with `whisper model not found: …`, that path is your `whisper.model`.

## Port 8765 in use

`./vjs.sh serve` fails with `OSError: [Errno 48] Address already in use` (port `8765` is the default, `review_port` in `vjs/config.py`).

- You probably already have the review app open in another Terminal window. Use it (http://localhost:8765), or close the other window and start again.
- To find what holds the port: `lsof -nP -iTCP:8765 -sTCP:LISTEN`.
- To use another port instead: `./vjs.sh serve --port 8766` (any free port; the server always opens it in your browser unless you pass `--no-open`). To make it permanent, set `review_port` in `config.local.json`.
- `serve` binds to `127.0.0.1` only: it is reachable from this Mac alone, never from another device on your network.

## Nothing found in the inbox

`./vjs.sh run` prints `ingest: 0 new recording(s)`, or `doctor` fails with `recordings folder not found` / `no audio files in …`.

1. **Is the path right?** `sources` in `config.local.json` must be absolute or `~/…` paths to folders that exist. Run `python3 -m vjs.doctor` — the recordings folder check names the folder it looked at. Voice Memos stores recordings in its own library; either export/share them into a folder and point `sources` there, or add the export location.
2. **Are the files the right type and size?** Only `m4a`, `wav`, `mp3`, `aac`, `caf`, `qta`, `mp4`, `mov` at least 20 KB are picked up (the full list is `audio_exts` in `vjs/config.py`; files directly inside the `sources` folders, not in subfolders).
3. **Are they new enough?** Files dated before `min_date` in `config.local.json` (default `2019-01-01`) are registered as `skipped`, not processed. The date comes from the filename (e.g. `20260302 191500.m4a`) or the file's modified time.
4. **Were they already processed?** `run` skips anything already in the database, and also skips a file whose audio is identical to one already ingested (`= … is the same recording as …`). Check with `./vjs.sh status`.
5. **Is a run still going?** Only one `run` at a time; a second one prints `pipeline already running`. `data/pipeline.lock` holds the pid of the running one; if a run was killed, delete the lock file and start again.
6. **Orange Finder label?** A recording with an orange Finder tag (in the `~/Desktop/Voice Memos Inbox` folder, or still waiting to be processed) is treated as work: it is skipped, not transcribed (`ingest` prints `🟠 … orange label`). This is meant for the owner's own workflow; a label you didn't add on purpose should be removed.

## Other

- **`run` says `LLM unavailable`**: it transcribes only. Start LM Studio (above) and run `./vjs.sh run` again; transcribed recordings are picked up where they stop.
- **A recording errored**: `./vjs.sh status` shows `recordings error N`; `./vjs.sh retry` resets them to `new` so the next `run` tries again.
- **Publishing**: `./vjs.sh publish` writes markdown into `journal_repo` at `src/content/entries/<year>/<date>.md`, one block per published moment. It writes nothing until you mark moments for the journal (keep → ready) in the review app.
- **Python is too old** (`✗ Python 3.10+`): `brew install python@3.12`, then recreate the venv with it.
- **Intel Mac or "Open using Rosetta" shell** (`✗ Apple Silicon macOS`): `vjs` needs Apple Silicon. Open a native terminal (Finder → Applications → Utilities → Terminal, not a Rosetta-copied one) and try again.
