#!/bin/bash
# Voice Journal Studio — one-command setup for a fresh Apple Silicon Mac (T-004).
#
#   ./scripts/setup.sh            # asks before the ~3 GB whisper model download
#   ./scripts/setup.sh --yes      # no questions
#   ./scripts/setup.sh --dry-run  # print what it would do; change nothing, no network
#
# It: checks Homebrew, installs whisper-cpp and ffmpeg only if missing, creates .venv and installs
# requirements.txt, copies config.example.json to config.local.json (never over an existing one),
# downloads the two whisper models into ~/whisper-models (skips files that are already there), runs
# the vjs doctor checks, and prints what to do next. Safe to run twice. Network use is limited to
# Homebrew, PyPI (pip) and the two huggingface.co model URLs the README lists. Works from any directory.
#
# Exit code: 0 when everything is done (or --dry-run / --help), 1 when a step is unfinished (doctor's
# ✗ lines or a failed download), 2 on a bad option.

set -euo pipefail

ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
VENV="$ROOT/.venv"
VENV_PY="$VENV/bin/python"
VENV_PIP="$VENV/bin/pip"
EXAMPLE="$ROOT/config.example.json"
LOCAL="$ROOT/config.local.json"
REQUIREMENTS="$ROOT/requirements.txt"
MODEL_DIR="$HOME/whisper-models"
LARGE_MODEL="ggml-large-v3.bin"          # ~3 GB
VAD_MODEL="ggml-silero-v5.1.2.bin"       # ~2 MB
LARGE_URL="https://huggingface.co/ggerganov/whisper.cpp/resolve/main/$LARGE_MODEL"
VAD_URL="https://huggingface.co/ggml-org/whisper-vad/resolve/main/$VAD_MODEL"
BREW_INSTALL="brew install whisper-cpp ffmpeg"
export PATH="/opt/homebrew/bin:/usr/local/bin:$PATH"   # same as vjs.sh, so brew/ffmpeg are found
[ -n "${HOMEBREW_PREFIX:-}" ] && [ -x "$HOMEBREW_PREFIX/bin/brew" ] && BREW="$HOMEBREW_PREFIX/bin/brew" || BREW="brew"

ASSUME_YES=0
DRY_RUN=0
FAILED=0        # non-fatal failures: report them and keep going (a rerun picks them up)

# --------------------------------------------------------------------------- output
say()  { printf '%s\n' "$*"; }
step() { printf '\n==> %s\n' "$*"; }
ok()   { printf '    ✓ %s\n' "$*"; }
info() { printf '    %s\n' "$*"; }
warn() { printf '    ! %s\n' "$*" >&2; FAILED=$((FAILED + 1)); }
fail() { printf '\n✗ %s\n' "$*" >&2; exit 1; }
run()  { printf '    $ %s\n' "$*"; "$@"; }   # echo a command, then run it

usage() {
    sed -n '2,12p' "${BASH_SOURCE[0]}" | sed 's/^# \{0,1\}//'   # the header comment, minus the shebang
}

# --------------------------------------------------------------------------- arguments
for arg in "$@"; do
    case "$arg" in
        --yes|-y)  ASSUME_YES=1 ;;
        --dry-run) DRY_RUN=1 ;;
        -h|--help) usage; exit 0 ;;
        *) printf 'setup.sh: unknown option: %s\n\n' "$arg" >&2; usage >&2; exit 2 ;;
    esac
done
if [ "$DRY_RUN" = 1 ]; then
    say "(dry run: nothing will be changed, nothing will be downloaded)"
fi

# --------------------------------------------------------------------------- 0. is this the right Mac?
step "Checking this Mac"
if [ "$(uname -s)" != "Darwin" ]; then
    fail "setup.sh is for macOS on Apple Silicon only; this is $(uname -s). See README → manual setup."
fi
if [ "$(uname -m)" != "arm64" ]; then
    fail "this Mac reports $(uname -m) — Voice Journal Studio needs Apple Silicon. On an Intel Mac or inside a Rosetta shell ('Open using Rosetta'), use a native arm64 Terminal and run setup.sh again."
fi
ok "macOS $(sw_vers -productVersion 2>/dev/null || echo '?'), $(uname -m)"
info "project folder: $ROOT"

# --------------------------------------------------------------------------- 1. Homebrew
step "Homebrew"
if command -v "$BREW" >/dev/null 2>&1; then
    ok "brew found: $(command -v "$BREW")"
else
    fail "Homebrew is not installed. Install it (https://brew.sh), then run ./scripts/setup.sh again:
        /bin/bash -c \"\$(curl -fsSL https://raw.githubusercontent.com/Homebrew/install/HEAD/install.sh)\""
fi

# --------------------------------------------------------------------------- 2. whisper-cpp + ffmpeg
step "Tools: whisper-cpp, ffmpeg"
missing=()
command -v ffmpeg          >/dev/null 2>&1 || missing+=(ffmpeg)
command -v whisper-server  >/dev/null 2>&1 || missing+=(whisper-cpp)
if [ ${#missing[@]} -eq 0 ]; then
    ok "ffmpeg and whisper-server are already installed"
elif [ "$DRY_RUN" = 1 ]; then
    info "would run: $BREW_INSTALL   (missing: ${missing[*]})"
else
    info "missing: ${missing[*]}"
    run "$BREW" install "${missing[@]}" || fail "'$BREW_INSTALL' failed. Fix the Homebrew error above, then run ./scripts/setup.sh again."
    ok "installed: ${missing[*]}"
fi

# --------------------------------------------------------------------------- 3. Python + .venv + requirements
step "Python environment: .venv"
pick_python() {
    local p
    for p in python3 python3.14 python3.13 python3.12 python3.11 python3.10; do
        if command -v "$p" >/dev/null 2>&1 && "$p" -c 'import sys; raise SystemExit(0 if sys.version_info >= (3, 10) else 1)' 2>/dev/null; then
            command -v "$p"
            return 0
        fi
    done
    return 1
}
if [ -x "$VENV_PY" ] && "$VENV_PY" -c 'import sys; raise SystemExit(0 if sys.version_info >= (3, 10) else 1)' 2>/dev/null; then
    ok ".venv exists ($("$VENV_PY" -V 2>&1))"
    if [ "$DRY_RUN" = 1 ]; then
        info "would run in .venv: pip install --upgrade -r requirements.txt   (only if it is out of date)"
    fi
elif [ "$DRY_RUN" = 1 ]; then
    if PY="$(pick_python)"; then
        info "would create .venv with $PY"
    else
        info "no Python 3.10+ found on PATH — would stop and tell you to run: brew install python@3.12"
    fi
    info "would run in .venv: pip install --upgrade -r requirements.txt"
else
    if ! PY="$(pick_python)"; then
        fail "Python 3.10 or newer is needed and was not found on PATH. Run 'brew install python@3.12' (or install Python from python.org), then run ./scripts/setup.sh again."
    fi
    info "creating .venv with $PY"
    run "$PY" -m venv "$VENV" || fail "'$PY -m venv .venv' failed. Delete .venv and run ./scripts/setup.sh again."
    ok ".venv created"
fi

if [ "$DRY_RUN" != 1 ]; then
    # --root-user-action is ignored by older pip; the "new release of pip" notice it writes to stderr
    # even on success is harmless and left as pip prints it.
    run "$VENV_PY" -m pip install --quiet --disable-pip-version-check --upgrade pip --root-user-action=ignore \
        || fail "upgrading pip in .venv failed (network?). Run ./scripts/setup.sh again."
    run "$VENV_PIP" install --quiet --disable-pip-version-check --upgrade --root-user-action=ignore -r "$REQUIREMENTS" \
        || fail "installing requirements.txt into .venv failed. See the pip output above; often a network problem — run ./scripts/setup.sh again."
    ok "requirements.txt installed"
fi

# --------------------------------------------------------------------------- 4. config.local.json
step "config.local.json"
if [ -e "$LOCAL" ]; then
    ok "config.local.json already exists — left untouched"
elif [ "$DRY_RUN" = 1 ]; then
    info "would copy config.example.json -> config.local.json (it does not exist)"
else
    run cp "$EXAMPLE" "$LOCAL" || fail "could not copy config.example.json to config.local.json."
    ok "config.local.json created from config.example.json — edit name_groups, speakers, shorthand and sources"
fi

# --------------------------------------------------------------------------- 5. whisper models
step "Whisper models in $MODEL_DIR"
have() { [ -s "$MODEL_DIR/$1" ]; }   # non-empty = downloaded
missing_models=()
have "$LARGE_MODEL" || missing_models+=("$LARGE_MODEL")
have "$VAD_MODEL"   || missing_models+=("$VAD_MODEL")
for m in "$LARGE_MODEL" "$VAD_MODEL"; do
    have "$m" && ok "$m already there ($(du -h "$MODEL_DIR/$m" | cut -f1))"
done
if [ ${#missing_models[@]} -eq 0 ]; then
    : # nothing to download
elif [ "$DRY_RUN" = 1 ]; then
    info "would mkdir -p $MODEL_DIR"
    have "$LARGE_MODEL" || info "would download $LARGE_URL   (~3 GB) -> $MODEL_DIR/$LARGE_MODEL"
    have "$VAD_MODEL"   || info "would download $VAD_URL   (~2 MB) -> $MODEL_DIR/$VAD_MODEL"
    info "(--yes skips the confirmation question)"
else
    # Ask before the big download (unless --yes). Not a terminal: no question, nothing to download.
    fetch=1
    if [ "$ASSUME_YES" != 1 ]; then
        if [ -t 0 ]; then
            say ""
            say "    $LARGE_MODEL is about 3 GB ($VAD_MODEL is about 2 MB); both come from huggingface.co."
            printf '    Download the missing whisper model(s) into %s? [y/N] ' "$MODEL_DIR"
            answer=""
            read -r answer || answer=""
            case "$answer" in
                y|Y|yes|YES|Yes) ;;
                *) fetch=0 ;;
            esac
        else
            fetch=0
        fi
    fi
    if [ "$fetch" = 0 ]; then
        info "skipped the whisper model download; 'vjs doctor' will fail the whisper models check until they are there."
        info "run ./scripts/setup.sh --yes to download them without asking."
    else
        mkdir -p "$MODEL_DIR"
        for m in "${missing_models[@]}"; do
            if [ "$m" = "$LARGE_MODEL" ]; then url="$LARGE_URL"; else url="$VAD_URL"; fi
            info "downloading $m"
            # -L follows the huggingface redirect to the CDN. The download goes to <model>.part first, so a
            # cut-off download is never mistaken for a finished model; -C - resumes it on the next run.
            if curl -fL --retry 2 --progress-bar -C - -o "$MODEL_DIR/$m.part" "$url" \
               && mv -f "$MODEL_DIR/$m.part" "$MODEL_DIR/$m"; then
                ok "$m downloaded ($(du -h "$MODEL_DIR/$m" | cut -f1))"
            else
                warn "$m did not finish downloading (network?). Run ./scripts/setup.sh again to resume it."
            fi
        done
    fi
fi

# --------------------------------------------------------------------------- 6. doctor
step "Checking the machine (vjs doctor)"
doctor_py="python3 -m vjs.doctor"
if [ "$DRY_RUN" != 1 ] && [ ! -f "$ROOT/vjs/__init__.py" ]; then
    fail "$ROOT does not look like a Voice Journal Studio checkout (no vjs/ folder)."
fi
if [ "$DRY_RUN" != 1 ] && [ -x "$VENV_PY" ]; then
    doctor_py="$VENV_PY -m vjs.doctor"
fi
if [ "$DRY_RUN" = 1 ]; then
    info "would run: python3 -m vjs.doctor   (from $ROOT)"
else
    set +e
    # shellcheck disable=SC2086  # doctor_py is "<python> -m vjs.doctor"
    ( cd "$ROOT" && $doctor_py )
    doctor_rc=$?
    set -e
fi

# --------------------------------------------------------------------------- 7. next steps
step "Next steps"
say "  1. Install LM Studio (https://lmstudio.ai), download a ~30B instruct model (we use Qwen3-30B-A3B),"
say "     then Developer tab -> Start Server (it listens on :1234). Turn on \"Run at login\" if you like."
say "     The app talks only to LM Studio on localhost and to whisper-server."
say "  2. Edit config.local.json: name_groups, speakers, shorthand, and \"sources\" (the folders with your memos)."
say "  3. Try the synthetic demo (no real people, no real audio):"
say "       cd \"$ROOT\" && source .venv/bin/activate"
say "       python3 scripts/make_demo_audio.py demo/inbox"
say "       cp config.local.json config.local.json.bak   # the demo config replaces it"
say "       cp demo/config.demo.json config.local.json"
say "       ./vjs.sh doctor && ./vjs.sh run && ./vjs.sh serve    # app at http://localhost:8765"
if [ "$DRY_RUN" = 1 ]; then
    say "Dry run done — nothing was changed."
elif [ "$FAILED" -gt 0 ] || [ "${doctor_rc:-0}" -ne 0 ]; then
    say ""
    say "Some steps are not finished yet (see the ✗ lines above and doctor's problems)."
    say "Fix those, then run ./scripts/setup.sh again — it skips what is already done."
else
    say ""
    say "Setup is done. doctor is happy — run ./vjs.sh doctor any time."
fi

if [ "$DRY_RUN" != 1 ] && { [ "${doctor_rc:-0}" -ne 0 ] || [ "$FAILED" -gt 0 ]; }; then
    exit 1
fi
exit 0
