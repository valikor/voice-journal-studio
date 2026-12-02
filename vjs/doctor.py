"""`vjs doctor`: is this Mac ready to run Voice Journal Studio?

Prints one line per check — `✓ name`, `– name (and why it is neither a pass nor a failure)`, or
`✗ name: how to fix` — plus one indented note line under a `–` check (e.g. "whisper server not running").
Exit code 1 if any required check fails.

Rules (T-002):
  * every check is a small function returning (ok, message) — message is the fix line when ok is False;
  * a failed check never raises: run() wraps each one and turns any exception into a failed check;
  * only localhost is contacted (the whisper server and LM Studio, on their configured URLs).

Statuses: ok | fail (required) | warn (optional, does not fail the run) | skip (cannot run yet).
Run it directly to see what this machine reports:  python3 -m vjs.doctor
"""
import argparse
import importlib
import json
import os
import platform
import shutil
import socket
import sys
from pathlib import Path
from urllib.parse import urlparse

CHECK_MARK = "✓"
CROSS_MARK = "✗"
SKIP_MARK = "–"  # "not a failure, and not something a tick should claim" — e.g. a server that isn't running yet

MIN_PYTHON = (3, 10)
LMSTUDIO_HOST = "127.0.0.1"
LMSTUDIO_PORT = 1234
LMSTUDIO_NATIVE_PATH = "/api/v0/models"  # lists which models are actually loaded; kept here so tests can patch it

# Everything the app imports from requirements.txt. (numpy/soundfile/requests are pulled in by
# pip as well, but they are listed here explicitly so a broken install shows the culprit.)
REQUIRED_PACKAGES = ["jieba", "librosa", "numpy", "pypinyin", "requests", "soundfile"]

# Same list as config.DEFAULTS["audio_exts"]; duplicated so doctor works even if the config won't load.
AUDIO_EXTENSIONS = {".m4a", ".wav", ".mp3", ".aac", ".caf", ".qta", ".mp4", ".mov"}
MAX_SCAN = 50_000  # files walked per recordings folder (big archives stay fast)


# --------------------------------------------------------------------------- small result type
class Result:
    """(status, message) with a name: status is ok | fail | warn | skip."""

    __slots__ = ("ok", "status", "message")

    def __init__(self, ok, message="", status=None):
        self.ok = bool(ok)
        self.status = status or ("ok" if ok else "fail")
        self.message = message or ""

    def __repr__(self):
        return f"Result({self.status!r}, {self.message!r})"


def _expand(v):
    return os.path.expanduser(str(v)).strip() if v is not None else ""


def _model_name(path):
    return Path(_expand(path)).name


# --------------------------------------------------------------------------- checks
# Each check takes the loaded config as its only argument. None of them may raise; run() guards
# anyway. Messages say what to do, not what went wrong internally.

def _machine():
    return platform.machine()


def check_macos_apple_silicon(cfg):
    if not sys.platform.startswith("darwin"):
        return Result(False, "vjs needs macOS on Apple Silicon — run it on a supported Mac.")
    rel = platform.mac_ver()[0] or "unknown"
    if _machine() != "arm64":
        return Result(False, f"this Mac reports {_machine()} (Intel, or a Rosetta shell) — vjs needs Apple Silicon: open a native terminal (not 'Open using Rosetta') and re-run.")
    return Result(True, f"macOS {rel}, {_machine()}")


def check_python(cfg):
    v = sys.version_info
    if (v.major, v.minor) < MIN_PYTHON:
        return Result(False, f"Python {v.major}.{v.minor} is too old — install Python 3.10+ ('brew install python@3.12'), create the venv with it, then re-run doctor.")
    return Result(True, f"Python {v.major}.{v.minor}.{v.micro}")


def check_requirements(cfg):
    missing = []
    for mod in REQUIRED_PACKAGES:
        try:
            importlib.import_module(mod)
        except Exception:  # ImportError, or a broken install that raises something else
            missing.append(mod)
    if missing:
        return Result(False, "missing " + ", ".join(missing) + " — from the project folder run: .venv/bin/pip install -r requirements.txt (or: python3 -m pip install -r requirements.txt).")
    return Result(True, "all requirements import")


def check_tool(name):
    def _check(cfg):
        found = shutil.which(name) or ""
        if not found:
            return Result(False, f"{name} not on PATH — install it: brew install {name} (then open a new terminal so /opt/homebrew/bin is on PATH).")
        return Result(True, found)
    return _check


def check_ffmpeg(cfg):
    return check_tool("ffmpeg")(cfg)


def check_whisper_server_bin(cfg):
    """whisper.server_bin from config, else whisper-server on PATH. The VAD helper comes with it."""
    w = (cfg or {}).get("whisper") or {}
    configured = _expand(w.get("server_bin"))
    if configured and os.path.isfile(configured) and os.access(configured, os.X_OK):
        exe = configured
    else:
        exe = shutil.which("whisper-server") or ""
    if not exe:
        hint = f" (configured path {configured} doesn't exist)" if configured else ""
        return Result(False, f"whisper-server not found{hint} — install it: brew install whisper-cpp (fix whisper.server_bin in config.local.json if yours lives elsewhere).")
    if not shutil.which("whisper-vad-speech-segments"):
        return Result(True, f"{exe} (whisper-vad-speech-segments not on PATH — 'brew install whisper-cpp' installs both)")
    return Result(True, exe)


def check_config_local(root=None):
    root = Path(root) if root else Path(__file__).resolve().parent.parent
    p = root / "config.local.json"
    if not p.exists():
        return Result(False, "config.local.json is missing — copy config.example.json to config.local.json and fill in your names, folders and shorthand.")
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
    except json.JSONDecodeError as e:
        return Result(False, f"config.local.json is not valid JSON (line {e.lineno}, column {e.colno}: {e.msg}) — fix that spot (a missing comma or quote is the usual cause).")
    except OSError as e:
        return Result(False, f"config.local.json can't be read ({e.strerror or e}) — check its permissions (chmod 600 config.local.json).")
    if not isinstance(data, dict):
        return Result(False, "config.local.json must contain a JSON object '{ ... }' — see config.example.json.")
    try:
        from .config import load  # the merged config the app will actually run with
        load()
    except json.JSONDecodeError as e:  # e.g. a broken config.json next to it
        return Result(False, f"a config file next to it is not valid JSON ({e.msg}, line {e.lineno}) — fix it or remove it.")
    except Exception as e:
        return Result(False, f"config.local.json parses but the merged config fails to load ({type(e).__name__}: {e}) — check the file against config.example.json.")
    return Result(True, str(p))


def check_whisper_models(cfg):
    w = (cfg or {}).get("whisper") or {}
    model = _expand(w.get("model")) or "~/whisper-models/ggml-large-v3.bin"
    vad = _expand(w.get("vad_model")) or "~/whisper-models/ggml-silero-v5.1.2.bin"
    bad = [p for p in (model, vad) if not os.path.isfile(p)]
    if not bad:
        return Result(True, f"{_model_name(model)}, {_model_name(vad)}")
    folder = os.path.dirname(bad[0])
    names = ", ".join(_model_name(p) for p in bad)
    return Result(False, f"model file(s) missing: {names} — mkdir -p {folder}, then download the missing file(s) "
                         "from huggingface.co/ggerganov/whisper.cpp (ggml-large-v3.bin) and huggingface.co/ggml-org/whisper-vad "
                         "(ggml-silero-v5.1.2.bin) into it, or point whisper.model / whisper.vad_model in config.local.json elsewhere.")


def _localhost_get(url, timeout=2.0):
    """GET a localhost URL with the stdlib (works before requirements are installed). Never leaves the Mac."""
    u = urlparse(url)
    if u.hostname not in ("127.0.0.1", "localhost", "::1"):
        raise ValueError(f"refusing non-localhost URL: {url}")
    port = u.port or (443 if u.scheme == "https" else 80)
    path = u.path or "/"
    if u.query:
        path += "?" + u.query
    conn = socket.create_connection((u.hostname, port), timeout=timeout)
    try:
        req = f"GET {path} HTTP/1.1\r\nHost: {u.hostname}:{port}\r\nAccept: application/json, */*\r\nConnection: close\r\n\r\n"
        conn.sendall(req.encode("ascii"))
        chunks, size = [], 0
        while size < 4_000_000:
            b = conn.recv(65536)
            if not b:
                break
            chunks.append(b)
            size += len(b)
    finally:
        conn.close()
    raw = b"".join(chunks)
    head, _, body = raw.partition(b"\r\n\r\n")
    status = 0
    first = head.split(b"\r\n", 1)[0].split()
    if len(first) >= 2 and first[1].isdigit():
        status = int(first[1])
    headers = {}
    for line in head.split(b"\r\n")[1:]:
        k, sep, v = line.partition(b":")
        if sep:
            headers[k.strip().lower()] = v.strip().lower()
    if b"chunked" in headers.get(b"transfer-encoding", b""):
        body = _dechunk(body)
    elif headers.get(b"content-length", b"").isdigit():
        body = body[:int(headers[b"content-length"])]
    return status, body


def _dechunk(body):
    out, rest = [], body
    while rest:
        line, sep, rest = rest.partition(b"\r\n")
        if not sep:
            break
        try:
            n = int(line.split(b";")[0].strip() or b"0", 16)
        except ValueError:
            return b"".join(out) + line + sep + rest
        if n == 0:
            break
        out.append(rest[:n])
        rest = rest[n + 2:]
    return b"".join(out)


def check_whisper_running(cfg):
    """Not running is not a failure — vjs starts it on demand — but the note says so explicitly."""
    w = (cfg or {}).get("whisper") or {}
    host, port = w.get("host") or "127.0.0.1", w.get("port") or 8178
    if host not in ("127.0.0.1", "localhost", "::1"):  # never ping another machine
        return Result(True, f"skipped: whisper.host is {host}, not this Mac", status="skip")
    url = f"http://{host}:{port}/"
    try:
        status, _ = _localhost_get(url)
    except Exception:
        # no tick here: a green check next to "NOT RUNNING" reads as a contradiction
        return Result(True, f"not running at {url} — not required, vjs starts whisper-server on demand ('vjs.sh run' starts it now)", status="skip")
    if 200 <= status < 500:
        return Result(True, f"answering on {url}")
    return Result(True, f"answered HTTP {status} on {url} — if that keeps happening, check data/whisper-server.log", status="skip")


def _is_loopback(url):
    try:
        return urlparse(url).hostname in ("127.0.0.1", "localhost", "::1")
    except ValueError:
        return False


def lmstudio_models_url(cfg):
    base = ((cfg or {}).get("llm") or {}).get("base_url") or f"http://{LMSTUDIO_HOST}:{LMSTUDIO_PORT}/v1"
    return base.rstrip("/") if "/api/" in base else base.rstrip("/") + "/models"


def _lm_model_ids(payload, loaded_only=False):
    """Model ids in a LM Studio /models payload (/v1 or /api/v0). loaded_only keeps state == 'loaded'."""
    data = payload.get("data") if isinstance(payload, dict) else None
    data = data if isinstance(data, list) else []
    out = []
    for m in data:
        if not isinstance(m, dict) or not m.get("id"):
            continue
        if loaded_only and str(m.get("state", "")).lower() != "loaded":
            continue
        out.append(m["id"])
    return out


def check_lmstudio(cfg):
    w_llm = (cfg or {}).get("llm") or {}
    url = lmstudio_models_url(cfg)
    want = w_llm.get("model")
    state = f"http://{LMSTUDIO_HOST}:{LMSTUDIO_PORT}{LMSTUDIO_NATIVE_PATH}"
    if not _is_loopback(url):
        return Result(True, f"skipped: llm.base_url ({url}) is not on this Mac — vjs only talks to LM Studio over localhost", status="skip")
    try:
        status, body = _localhost_get(url)
    except Exception:
        return Result(False, f"LM Studio is not answering at {url} — open LM Studio and start its local server (Developer tab → Start Server), and turn on 'Run at login'.")
    if status != 200:
        return Result(False, f"LM Studio answered HTTP {status} at {url} — restart the server in LM Studio (Developer tab).")
    try:
        payload = json.loads(body.decode("utf-8", "replace") or "{}")
    except Exception:
        return Result(False, f"LM Studio at {url} did not return JSON — open the Developer tab and check the server is the OpenAI-compatible one.")
    ids = _lm_model_ids(payload)
    if not ids:
        return Result(False, f"LM Studio is running but no model is loaded — load {want or 'a model'} in LM Studio, or run: vjs.sh run (which loads it).")
    loaded = ids
    # The OpenAI-compatible endpoint lists every model LM Studio can serve; the native one is the
    # only one that says which are actually loaded (see llm._loaded). Ask it, best-effort.
    try:
        nstatus, nbody = _localhost_get(state, timeout=1.0)
        if nstatus == 200:
            native = _lm_model_ids(json.loads(nbody.decode("utf-8", "replace") or "{}"), loaded_only=True)
            if native:
                loaded = native
            elif ids:  # nothing reports as loaded -> /v1/models merely lists downloadable models
                return Result(False, f"LM Studio answers but no model is loaded (it lists {len(ids)}) — load {want or 'a model'} in LM Studio, or run: vjs.sh run.")
    except Exception:
        pass  # older LM Studio without /api/v0: trust /v1/models
    shown = loaded[0]
    if want and not any(want == i or want in i for i in loaded):
        return Result(True, f"loaded: {shown} (vjs expects {want} — it will be loaded on demand by vjs.sh run)", status="skip")
    return Result(True, f"loaded: {shown}", status="skip")


def _audio_folders(cfg):
    srcs = [Path(_expand(s)) for s in ((cfg or {}).get("sources") or []) if _expand(s)]
    return srcs


def check_recordings(cfg):
    folders = _audio_folders(cfg)
    if not folders:
        return Result(False, "no 'sources' folders are configured — add your recordings folder(s) to config.local.json (\"sources\": [\"~/Documents/Recordings\"]).")
    present = [p for p in folders if p.is_dir()]
    if not present:
        return Result(False, "recordings folder not found: " + ", ".join(str(p) for p in folders)
                      + " — create it or point \"sources\" in config.local.json at where your audio lives.")
    found = [(p, f) for p in present for f in _walk(p) if f.suffix.lower() in AUDIO_EXTENSIONS][:MAX_SCAN]
    if not found:
        return Result(False, "no audio files in " + ", ".join(str(p) for p in present)
                      + " — put recordings there, or point \"sources\" in config.local.json at your recordings folder.")
    p, sample = found[0]
    try:
        with open(sample, "rb") as fh:  # readable folder AND readable files
            fh.read(1)
    except PermissionError:
        return Result(False, f"can't read {sample.parent} — grant Full Disk Access to your terminal: System Settings → Privacy & Security → Full Disk Access → add Terminal (or iTerm), then quit and reopen it.")
    except OSError as e:
        return Result(False, f"can't read {sample} ({e.strerror or e}) — check the folder's permissions, and grant Full Disk Access to your terminal in System Settings → Privacy & Security.")
    return Result(True, f"{p} (audio file: {sample.name})")


def _walk(root):
    """Files under root (os.walk skips what it can't read)."""
    seen = 0
    for d, _subs, files in os.walk(root):
        for f in files:
            seen += 1
            if seen > MAX_SCAN:
                return
            yield Path(d) / f


# --------------------------------------------------------------------------- registry + runner
CONFIG_CHECK_NAME = "config.local.json"  # the only check that finds its own file instead of using cfg

# name, check, required?
CHECKS = [
    ("Apple Silicon macOS", check_macos_apple_silicon, True),
    ("ffmpeg on PATH", check_ffmpeg, True),
    ("whisper-server installed", check_whisper_server_bin, True),
    ("Python 3.10+", check_python, True),
    ("requirements importable", check_requirements, True),
    ("config.local.json", check_config_local, True),
    ("whisper models", check_whisper_models, True),
    ("whisper server running", check_whisper_running, False),
    ("LM Studio server + model", check_lmstudio, True),
    ("recordings folder", check_recordings, True),
]


def _as_result(value, required):
    """Accept a plain (ok, message) tuple or a Result."""
    if isinstance(value, Result):
        return value
    if isinstance(value, tuple) and len(value) == 2:
        ok, msg = value
        return Result(bool(ok), str(msg or ""), None if ok or required else "warn")
    raise TypeError(f"check returned {type(value).__name__}, expected (ok, message)")


def _run_one(name, fn, cfg, required):
    """Call one check; a check that raises becomes a failed result instead of a traceback."""
    try:
        return _as_result(fn() if name == CONFIG_CHECK_NAME else fn(cfg), required)
    except Exception as e:  # a failed check never raises
        return Result(False, f"the check itself broke ({type(e).__name__}: {e}) — this is a bug in doctor, not in your setup; please report it.")


def run(cfg=None, out=None):
    """Run every check and print the report. Returns the number of failed required checks (0 = ready).

    Output is one line per check (`✓ name` / `✗ name: fix`); a check that is neither a pass nor a failure
    prints `– name` plus an indented note (e.g. "whisper server not running" — vjs starts it on demand).
    The note line also carries extra detail, e.g. which LM Studio model is loaded.
    """
    out = out or sys.stdout
    plain = not getattr(out, "isatty", lambda: False)()  # piped output: drop the "  · " note mark
    if cfg is None:
        try:
            from .config import load
            cfg = load()
        except Exception:
            cfg = {}  # the config.local.json check will say what's wrong with it
    cfg = cfg if isinstance(cfg, dict) else {}
    failed = 0
    for name, fn, required in CHECKS:
        res = _run_one(name, fn, cfg, required)
        if res.status == "skip":
            # a plain "– name" when the message already reads as the reason ("not running at …")
            label = "" if res.message[:1].islower() else ": " + res.message.split(" (")[0].split(" — ")[0]
            out.write(f"{SKIP_MARK} {name}{label}\n")
            out.write(f"  {'· ' if not plain else ''}{res.message}\n")
        elif res.status == "ok":
            out.write(f"{CHECK_MARK} {name}\n")
        else:
            if required or res.status == "fail":
                failed += 1
            out.write(f"{CROSS_MARK} {name}: {res.message}\n")
    if failed:
        out.write(f"\n{failed} problem(s) — fix the ✗ lines above, then run ./vjs.sh doctor again.\n")
    else:
        out.write("\nReady.\n")
    return failed


def main(argv=None):
    ap = argparse.ArgumentParser(prog="vjs doctor", description="Check this Mac is ready for Voice Journal Studio")
    ap.parse_args(argv)
    return 1 if run() else 0


if __name__ == "__main__":
    sys.exit(main())
