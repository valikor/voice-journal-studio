# Voice Journal Studio

Turn the voice memos you already record of your family into a private, searchable, shareable **journal of moments** — with the child's exact words, English and Mandarin side by side, and the real audio clip beside each quote.

Everything runs **on your own Mac**: [whisper.cpp](https://github.com/ggml-org/whisper.cpp) for transcription, a local LLM in [LM Studio](https://lmstudio.ai) for nominating moments and translating, and a small browser app for review. **No audio, no transcript and no name ever leaves the machine.** The code makes no network calls except to `localhost`; privacy gate for releases: [`scripts/pii_gate.py`](scripts/pii_gate.py). See [`docs/PRIVACY.md`](docs/PRIVACY.md).

> Built by a parent for a bilingual household (see [`docs/WHY.md`](docs/WHY.md)). The same pipeline works for any language pair, or for one language.

## What it does

```
Voice Memos ─▶ intake ─▶ VAD + whisper ─▶ pitch + voice model → who spoke ─▶ local LLM nominates moments
                                                                          │
      ┌───────────────────────── review app (localhost) ─────────────────┘
      ▼
  TRIAGE  keep / log / skip in seconds, audio auto-plays
      ▼
  POLISH  fix words and speakers, re-listen in 2 languages, pinyin + translation suggested
      ▼
  PUBLISH → markdown entries (+ audio clips) for a static site you control
```

- **Review designed for tired parents.** One moment at a time, keyboard-first. You only spend effort where it matters.
- **Learns from your corrections.** Speaker identification, vocabulary hints and ranking improve from what you fix. An optional **Whisper LoRA fine-tune** on your own corrections beat stock Whisper by ~13–16% (character error rate) on held-out recordings in our tests — see [`docs/FINE_TUNING.md`](docs/FINE_TUNING.md).
- **Private by construction.** Local-only processing, a PII gate for releases, family-only audio on the published site. See [`docs/PRIVACY.md`](docs/PRIVACY.md).
- **Idle-GPU jobs.** Report-only, resumable background jobs (second-opinion QA, re-listen, gloss check) that use the hours your Mac would otherwise waste.

## Quick start (macOS, Apple Silicon)

Needs an Apple Silicon Mac and macOS (Intel Macs and Rosetta shells are refused; `vjs doctor` says so). Time: mostly downloads (the ~3 GB whisper model and a ~30B LM Studio model), so allow an hour or more on a first install; we have not timed a clean-machine run yet.

### Setup in one command

Clone the repo, open **Terminal**, and run:

```bash
./scripts/setup.sh
```

It checks that this is an Apple Silicon Mac with Homebrew (stop and tell you otherwise), installs `whisper-cpp` and `ffmpeg` (only if they are missing), creates `.venv` and installs `requirements.txt`, copies `config.example.json` to `config.local.json` (never over an existing one), downloads the two whisper models into `~/whisper-models` (~3 GB and ~2 MB; it asks first), runs `python3 -m vjs.doctor`, and prints the next steps. Safe to run twice: it skips what is already done.

- `./scripts/setup.sh --yes` does the same without asking before the ~3 GB download.
- `./scripts/setup.sh --dry-run` prints what it would do and changes nothing (nothing is downloaded).
- It needs Homebrew already installed ([brew.sh](https://brew.sh)). It only contacts Homebrew, PyPI (for the Python packages) and huggingface.co (the two model files); nothing about you is sent anywhere.
- Stop it and run it again if a download is cut off: it resumes.
- **Extra downloads:** the first Python install pulls in ~200 MB of packages (librosa, numpy) from PyPI, beyond the models and Homebrew.
- `doctor` will end with some `✗` lines: LM Studio is not installed yet (next step) and `config.local.json` still points at a sample recordings folder. Fix each `✗` and run `./vjs.sh doctor` again.

### Next: LM Studio, then configure, then the demo

- **[LM Studio](https://lmstudio.ai)**: install it, download a ~30B instruct model (we use Qwen3-30B-A3B), then **Developer** tab → **Start Server** (it listens on `:1234`). Turn on "Run at login" if you want it always there. A model that is downloaded but not loaded is fine: `./vjs.sh run` loads it (the id it loads is `llm.model` in `vjs/config.py`, overridable in `config.local.json` — a different model is fine as long as you set it there).
- Then [configure `config.local.json`](#4-configure) and [try the demo](#5-try-the-synthetic-demo-no-real-people-no-real-audio).

<details>
<summary><b>Manual setup</b> (what the script does, step by step)</summary>

#### 1. Install the tools

```bash
brew install whisper-cpp ffmpeg
```

- **LM Studio**: see above.
- **Whisper models** in `~/whisper-models`:

  ```bash
  mkdir -p ~/whisper-models && cd ~/whisper-models
  curl -LO https://huggingface.co/ggerganov/whisper.cpp/resolve/main/ggml-large-v3.bin
  curl -LO https://huggingface.co/ggml-org/whisper-vad/resolve/main/ggml-silero-v5.1.2.bin
  ```

  (They are ~3 GB and ~2 MB. Already have them elsewhere? Point `whisper.model` and `whisper.vad_model` in `config.local.json` at them. See [`docs/ARCHITECTURE.md`](docs/ARCHITECTURE.md) for what each one is for.)

#### 2. Install the Python side

Python 3.10 or newer (`brew install python@3.12` if `python3 --version` is older):

```bash
python3 -m venv .venv && ./.venv/bin/pip install -r requirements.txt
```

#### 3. Check the machine

```bash
python3 -m vjs.doctor
```

One line per check: `✓` passes, `✗` failed (with the fix right there), and `–` is something neither — e.g. whisper-server, which vjs starts on demand. Exit code `0` means ready; exit code `1` means at least one required check failed. Fix each `✗` and run it again. Notes:

- Everyone can run `python3 -m vjs.doctor` from a fresh checkout: it is **stdlib only**.
- **Only after step 2** the launcher wrapper `./vjs.sh doctor` works too — `vjs.sh` runs `.venv/bin/python`, so before the venv exists it fails with "No such file or directory".
- `– whisper server running` (with "not running …") is normal and **not** a failure. `./vjs.sh run` starts whisper-server itself.
- A failed "config.local.json" check is expected until step 4, and a failed "recordings folder" check until `sources` points at a folder that has audio in it (step 4, or step 5's demo).

The checks are listed with fixes in [`docs/TROUBLESHOOTING.md`](docs/TROUBLESHOOTING.md).

</details>

### 4. Configure

`setup.sh` already copied `config.example.json` to `config.local.json` (skipping this if you had one); all that is left is to edit it:

```bash
cp config.example.json config.local.json   # gitignored; then edit it
```

`config.local.json` is the only file that holds your names (`name_groups`), display labels (`speakers`), your typing `shorthand`, and `sources`: the folders where your recordings live. The example points `sources` at `~/VoiceMemosInbox`; change it to wherever your memos are. It accepts `m4a`, `wav`, `mp3`, `aac`, `caf`, `qta`, `mp4` and `mov` files (at least 20 KB) directly inside those folders, dated on or after `min_date`. If a folder is inside `~/Documents`, `~/Desktop` or `~/Downloads`, Terminal can't read it until you grant Full Disk Access: **System Settings → Privacy & Security → Full Disk Access**, add **Terminal**, quit and reopen Terminal, and rerun the commands.

### 5. Try the synthetic demo (no real people, no real audio)

```bash
# the python3 line uses the .venv setup.sh made: first run  source .venv/bin/activate
python3 scripts/make_demo_audio.py demo/inbox  # three fictional scenes, rendered with the macOS `say` voices
cp demo/config.demo.json config.local.json      # demo settings (keep a copy of your real one first)
./vjs.sh doctor                                 # everything should now be ✓
./vjs.sh run                                    # ingest + transcribe + nominate moments (starts whisper-server itself)
./vjs.sh serve                                  # review app → http://localhost:8765
```

`demo/config.demo.json` uses a synthetic child voice with a lower pitch than the defaults expect, which is why it sets its own `pitch` bands, and it points `journal_repo` at `demo/journal` so the demo never writes into your real journal. It overwrites `config.local.json`, so keep a copy of your own first (`cp config.local.json config.mine.json`) and copy it back when you are done.

The first `./vjs.sh run` starts whisper-server (watch `data/whisper-server.log` if it stalls) and loads the LLM in LM Studio (a few minutes on the first load). It prints progress line by line and picks up where it stopped — if it is interrupted, just run it again. If the LLM can't be reached, `run` still transcribes and says so; run it again once LM Studio is up to get the moments. In the review app's **Triage**, act on one moment at a time with the keyboard: <kbd>J</kbd> Journal (keep it), <kbd>L</kbd> Log only, <kbd>N</kbd> Later (park it), <kbd>X</kbd> Reject, <kbd>U</kbd> undo, <kbd>Space</kbd> play/pause. Moments you mark Journal appear in **Polish**, where you fix words and speakers and accept the suggested translation; `./vjs.sh publish` then writes them as markdown into `journal_repo`.

## Troubleshooting

Full Disk Access, LM Studio not answering, whisper model paths, port 8765 in use, "nothing found in the inbox": see [`docs/TROUBLESHOOTING.md`](docs/TROUBLESHOOTING.md).

## Layout

| | |
|---|---|
| `vjs/` | the pipeline and the review server (Python, stdlib HTTP + SQLite) |
| `web/` | the review app (plain HTML/JS/CSS, no build step — opened by `vjs/server.py`) |
| `scripts/` | one-command setup (`setup.sh`), demo audio generator, PII gate |
| `tests/` | unit tests (see [`CONTRIBUTING.md`](CONTRIBUTING.md) for how to run them) |
| `docs/` | architecture, privacy model, fine-tuning recipe, why, troubleshooting |
| `config.example.json` | template for `config.local.json` (names, folders, model paths) |
| `vjs.sh` | launcher for `python3 -m vjs.cli` inside `.venv`: `./vjs.sh --help` lists every command. The everyday ones: `doctor`, `run`, `serve`, `status`, `publish`, `retry` |
| `demo/` | three synthetic scenes and the demo config (step 5) |

## Status

[![CI](https://github.com/valikor/voice-journal-studio/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/valikor/voice-journal-studio/actions/workflows/ci.yml)

Real-world use since 2026 on ~640 recordings / ~75,000 child lines. It is a personal tool made public: expect rough edges, macOS-specific paths and opinions. Issues and ideas welcome; see [`CONTRIBUTING.md`](CONTRIBUTING.md) for how to run the tests.

## License

MIT © 2026 David Pritts. See [`LICENSE`](LICENSE).
