"""T-004: tests for scripts/setup.sh (the one-command setup).

Run:  python3 -m unittest tests.test_setup_sh -v     (pytest is not installed; plain unittest)

Nothing here touches the network, Homebrew, the real HOME, the real checkout or PyPI, and the whole file runs
in a few seconds (F-15):

* every run gets a fake HOME in a temp dir;
* `--dry-run` / `--help` / bad options run in place (they change nothing) with a PATH of recording no-ops;
* the tests that execute the setup steps write into a throwaway copy of the checkout and run there, with a
  PATH on which only stubs and the system's tools answer (`_Copy`):
  - `cmd/` and `house/` hold stubs for brew, ffmpeg, whisper-server, curl, uname and sw_vers -- what a fake
    /opt/homebrew/bin holds, and its copy at the front of PATH, where setup.sh puts Homebrew;
  - the copy's `.venv` is what `python3 -m venv` would leave: `bin/python` (and python3, python3.<n>, see
    _Copy._venv_and_vjs) starts the Mac's interpreter with a *copy* of its standard library (`pythonlib/`)
    whose site.py keeps this Mac's site-packages out of the way, and with the copy on PYTHONPATH; `bin/pip`
    records "pip ..." and installs nothing. No python creates a venv: `python3 -m venv` is refused;
  - setup.sh's doctor step runs the copy's `vjs/run.py`, doctor's requirements check passed as after an
    install of requirements.txt (a Mac may not have the packages; CI has them), so the sandbox's missing
    whisper models or LM Studio never make a step the tests look at fail.
"""
import atexit
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "scripts" / "setup.sh"

LARGE = "ggml-large-v3.bin"
VAD = "ggml-silero-v5.1.2.bin"
LARGE_URL = "https://huggingface.co/ggerganov/whisper.cpp/resolve/main/" + LARGE
VAD_URL = "https://huggingface.co/ggml-org/whisper-vad/resolve/main/" + VAD
FAKE_TOOLS = ("brew", "ffmpeg", "whisper-server", "curl")

# What a copy's python starts with: the standard library packages setup.sh's interpreter needs, as links (see
# _stdlib_override); sitecustomize and site.py are copies, since they get a line each.
_STDLIB_MODULES = ("encodings", "json", "re", "types", "os", "platform", "pathlib", "hashlib", "shutil",
                   "tempfile", "argparse", "importlib", "ipaddress", "socket", "urllib", "configparser")


# --------------------------------------------------------------------------- a python's stdlib folder
def _stdlib_override(folder):
    """Put the standard library pieces above into `folder`, with a site.py that ends in _PLAIN_SITE (which
    takes the Mac's site-packages back out, and gives `sys.modules["site"]` back to the system's)."""
    Path(folder).mkdir(parents=True, exist_ok=True)
    for name in _STDLIB_MODULES:
        module = __import__(name)
        path = Path(getattr(module, "__file__", "") or "")
        if path.name == "__init__.py":
            os.symlink(os.path.realpath(path.parent), os.path.join(str(folder), path.parent.name))
        elif path.name:
            shutil.copyfile(path, os.path.join(str(folder), path.name))
    Path(folder, "sitecustomize.py").write_text("")   # a Mac's sitecustomize must not run (see _PLAIN_SITE)
    site_py = Path(getattr(__import__("site"), "__file__")).read_text()
    Path(folder, "site.py").write_text(site_py + "\n\n\n" + _PLAIN_SITE)


_PLAIN_SITE = '''
def __vjs_plain_site__():
    # site.main()'s last call (see _stdlib_override). A copy's python sees the copy's packages only: the
    # Mac's site-packages, which the system sitecustomize may have put on its path, go unless they are the
    # copy's venv (VJS_TEST_SITE). Then `site' is put back -- the system's -- and its names saved: a copy of
    # site.py cannot carry what setuptools' and distutils' import machinery looks for, and every program a
    # check starts comes up with the system site module, as if this copy were not there.
    import os, sys
    mine = os.path.realpath(os.environ.get('VJS_TEST_SITE', '') or os.path.sep)
    keep = []
    for p in sys.path:
        real = os.path.realpath(p or os.getcwd())
        if ('site-packages' in real or 'dist-packages' in real) and not (
                real == mine or real.startswith(mine + os.sep)):
            continue
        keep.append(p)
    sys.path[:] = keep
    used = sys.modules.pop('site')
    for n in ('main', 'getsitepackages', 'getusersitepackages', 'ENABLE_USER_SITE', 'PREFIXES', 'USER_SITE',
              'USER_BASE'):
        if hasattr(used, n):
            setattr(sys, '_vjs_site_' + n, getattr(used, n))


__vjs_plain_site()
'''


# --------------------------------------------------------------------------- a visitor for :1234
class _StudioServer(ThreadingHTTPServer):
    allow_reuse_address = True   # the next test's server may start while this one's port is in TIME_WAIT
    daemon_threads = True


class _StudioHandler(BaseHTTPRequestHandler):
    """http.server speaking for LM Studio: /v1/models lists a model, /api/v0/models says it is loaded."""

    def do_GET(self):   # noqa: N802 (the name http.server calls)
        model = {"id": "synthetic-model", "object": "model"}
        if self.path.startswith("/api/v0"):
            model["state"] = "loaded"
        body = json.dumps({"data": [model]}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass   # quiet


# --------------------------------------------------------------------------- helpers
def _tree(root):
    """Every path under root with its size and content hash (an empty list = nothing was created)."""
    out = []
    for p in sorted(Path(root).rglob("*")):
        rel = str(p.relative_to(root))
        if p.is_dir():
            out.append((rel + "/", "", ""))
        else:
            out.append((rel, p.stat().st_size, hashlib.sha256(p.read_bytes()).hexdigest()))
    return out


def _fakes(folder, log):
    """Recording no-ops: every call appends "<tool> <args>" to log and succeeds."""
    folder.mkdir(parents=True, exist_ok=True)
    for name in FAKE_TOOLS:
        p = folder / name
        p.write_text(f'#!/bin/sh\necho "{name} $*" >> "{log}"\nexit 0\n')
        p.chmod(0o755)
    return folder


def _env(home, path, extra=None):
    env = {k: v for k, v in os.environ.items() if k not in ("HOME", "HOMEBREW_PREFIX", "PIP_CACHE_DIR", "VIRTUAL_ENV",
                                                            "PYTHONPATH", "PYTHONHOME")}
    env.update({"HOME": str(home), "PATH": path, "HEADLESS": "1", "PIP_NO_INPUT": "1"})
    env.update(extra or {})
    return env


def _guard_copy(script, args):
    """setup.sh works on its own folder: a run that may change things (--yes, no --dry-run) only from a copy."""
    if any(a in args for a in ("--yes", "-y")) and "--dry-run" not in args:
        folder = Path(script).resolve().parent
        assert folder != (ROOT / "scripts").resolve(), f"refusing to run setup.sh in the real checkout ({folder})"
        assert "setup-test-" in str(folder.parent), f"refusing: {folder.parent} is not a test copy"


def _run(script, home, args):
    _guard_copy(script, args)
    path = ":".join([str(Path(home) / ".test-bin"), "/usr/bin", "/bin"])   # the fakes' PATH, no Homebrew
    return subprocess.run(["bash", str(script)] + list(args), cwd=tempfile.gettempdir(),
                          env=_env(home, path), stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=120)


def _copy_tree(src, dst):
    """Copy src into dst with plain calls, reading everything first.

    Doctor reads every .py of the copy, and on some Macs a link or a write under the temp dir right after
    other reads in the same tree can fail: so the whole copy is made in one sequence, before setup.sh runs.
    Pycache folders and .DS_Store are skipped."""
    data = []
    for p in sorted(Path(src).rglob("*")):
        if "__pycache__" in p.parts or p.name.startswith(".DS_Store"):
            continue
        rel = p.relative_to(src)
        if p.is_symlink():
            data.append((rel, "link", os.readlink(p)))
        elif p.is_file():
            data.append((rel, "file", p.read_bytes()))
    for rel, kind, value in data:
        target = Path(dst) / rel
        if kind == "link":
            os.symlink(value, str(target))
        else:
            fd = os.open(str(target), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o644)
            with os.fdopen(fd, "wb") as fh:
                fh.write(value)
    return dst


def _required_packages():
    """The modules vjs/doctor.py's requirements check imports."""
    source = (ROOT / "vjs" / "doctor.py").read_text()
    block = source.split("REQUIRED_PACKAGES", 1)[1].split("]", 1)[0]
    return [m.strip().strip("\"'") for m in block.split("[", 1)[1].split(",") if m.strip().strip("\"'")]


def _links_without(dirs, names):
    """One folder linking every tool of `dirs` except `names`: a PATH with no real tool of those names on it."""
    folder = tempfile.mkdtemp(prefix="vjs-setup-test-notools-")
    atexit.register(shutil.rmtree, folder, ignore_errors=True)
    seen = set()
    for d in dirs:
        for p in sorted(Path(d).iterdir()):
            if p.name in seen or p.name in names or p.name == "[":
                continue
            seen.add(p.name)
            os.symlink(str(p), os.path.join(folder, p.name))
    return folder


def _system_files():
    """/bin and /usr/bin tools by name (no Homebrew): what setup.sh may call (dirname, cp, mkdir, mv, sed...).

    "[" is left out: nothing here needs it, and a temp dir carrying a file named "[" is one plain
    TemporaryDirectory.cleanup() trips over."""
    binaries = {}
    for d in ("/bin", "/usr/bin"):
        for path in sorted(Path(d).iterdir()):
            binaries.setdefault(path.name, str(path))
    binaries.pop("[", None)
    return binaries


# --------------------------------------------------------------------------- the throwaway checkout
class _Copy:
    """A throwaway copy of the checkout, and the PATH the execution tests run setup.sh on.

    `tree/` has a link to every /bin and /usr/bin tool, made first, and is the PATH's `bin/`. `house/` and
    `cmd/` hold stubs for brew, ffmpeg, whisper-server, curl, python3, uname and sw_vers -- what a fake
    /opt/homebrew/bin holds, and its copy at the front of PATH, where setup.sh puts Homebrew.

    The copy's `.venv` is what `python3 -m venv` leaves: `bin/python` (and python3, python3.<n>, and `bin/
    python3` is a copy too) starts the Mac's interpreter with `pythonlib/`, a copy of its standard library
    whose site.py keeps this Mac's site-packages out, and with the copy on PYTHONPATH; `bin/pip` records
    "pip ..." and installs nothing, so setup.sh's two pip steps are checked without PyPI. Nothing creates a
    venv: the python3 stub refuses `-m venv`.

    setup.sh's last step is vjs doctor, run as the venv's `python3 -m vjs.doctor`: the venv's python3 (a file,
    not a link) records the call (`_doctor_calls`) and runs the copy's `vjs/run.py`, doctor's requirements
    check passed as an install of requirements.txt makes it (see _RUN).

    Files are written with plain os calls, links first: in some temp dirs on macOS a link can fail or go
    unreadable while other files under the same tree are created."""

    STUBS = ("brew", "ffmpeg", "whisper-server", "curl", "python3", "uname", "sw_vers")

    def __init__(self, root, calls):
        self.root = Path(root)
        self.calls_log = str(calls)
        self.calls = Path(calls)
        self.home = self.root / "home"
        self.copy = self.root / "checkout"
        self.venv = self.copy / ".venv"
        self.system_bin = self.root / "tree"   # the system's tools, in place
        self.cmds = self.root / "cmd"
        self.house = self.root / "house"
        self.real = os.path.realpath(sys.executable)
        self._mkdir(self.root)
        # 1. the system's tools as links, before anything else exists (one plain call each)
        self._mkdir(self.root / "tree")
        os.symlink(self.real, str(self.root / "python3-real"))
        for name, target in sorted(_system_files().items()):
            if name != "[":   # nothing needs it, and a temp dir with a file named "[" trips cleanup
                os.symlink(target, os.path.join(str(self.root / "tree"), name))
        # 2. the folders
        for rel in ("home/bin", "cmd", "house", "checkout/scripts", "checkout/.venv/bin"):
            self._mkdir(self.root / rel)
        # 3. the stubs
        for d in (self.cmds, self.house):
            for name in self.STUBS:
                self._put(d / name, None)
        # 4. the copy: vjs/, the venv, setup.sh, the two input files, `vjs.run`
        self._venv_and_vjs()
        # 5. the folders config.example.json names, under HOME
        self._sources()

    def _venv_and_vjs(self):
        self._mkdir(self.copy / "vjs")
        _copy_tree(ROOT / "vjs", self.copy / "vjs")
        _stdlib_override(str(self.root / "pythonlib"))
        for name in ("python", "python3", "python3.14", "python3.13", "python3.12", "python3.11", "python3.10"):
            self._put(self.venv / "bin" / name, self._PY)
        self._put(self.venv / "bin" / "pip", self._PIP)
        for name in ("config.example.json", "requirements.txt"):
            self._put(self.copy / name, (ROOT / name).read_bytes())
        self._put(self.copy / "scripts" / "setup.sh", SCRIPT.read_bytes())
        self._put(self.copy / "vjs" / "run.py", _RUN)
        self._put(self.copy / "vjs" / "requirements.py", _REQUIREMENTS % (
            "(" + "".join(repr(n) + ", " for n in _required_packages()) + ")").encode())

    _PY = b"""#!/bin/sh
# The copy's own python: the Mac's interpreter with a copy of its standard library (pythonlib/) and this venv
# on PYTHONPATH, like a venv's python. setup.sh's `-m pip ...` steps are recorded and install nothing; its
# `-m vjs.doctor` step is recorded too, and runs the copy's vjs.run (see _RUN).
# (@-names are filled in by _put; the interpreter and its library are absolute, since the PATH has no tools
# that a lookup could use.)
if [ "$1" = "-m" ] && [ "$2" = "pip" ]; then
  shift 2
  echo "pip $*" >> @CALLS@
  exit 0
fi
if [ "$1" = "-m" ] && [ "$2" = "vjs.doctor" ]; then
  echo "python3 -m vjs.doctor" >> @CALLS@
  exec "@REAL@" -c 'import runpy, sys; sys.argv = ["vjs.doctor"]; runpy.run_module("vjs.run", run_name="__main__")'
fi
VJS_TEST_SITE=@VENV@/lib/python%(version)s/site-packages
export VJS_TEST_SITE
PYTHONPATH=@COPY@:@LIB@ exec @REAL@ "$@"
"""


    _PIP = b"""#!/bin/sh
# The venv's pip, here a stub: `<venv>/bin/python -m pip <args>` records the args and installs nothing
if [ "$1" = "-m" ] && [ "$2" = "pip" ]; then
  shift 2
fi
echo "pip $*" >> @CALLS@
exit 0
"""

    def _sources(self):
        """config.example.json's "sources" as folders under (the copy's) HOME, each with a synthetic audio
        file -- a name and bytes only: doctor's recordings check wants them."""
        sources = (ROOT / "config.example.json").read_text().split('"sources": [', 1)[1].split("]", 1)[0]
        folders = [self.home / re.sub(r"^~/", "", raw) for raw in re.findall(r'"([^"]+)"', sources)]
        for d in folders:
            self._mkdir(d)
        for d in folders:
            self._put(d / "synthetic.m4a", b"\0" * 64)

    @staticmethod
    def _mkdir(path):
        try:
            os.makedirs(str(path))
        except FileExistsError:
            pass

    def _put(self, path, text):
        """Write one file (bytes; text None for a stub, see _stub_text) with plain os calls."""
        path = Path(path)
        self._mkdir(path.parent)
        if text is None:
            text = self._stub_text(path.name)
        text = (text.replace(b"@COPY@", str(self.copy).encode()).replace(b"@LIB@", str(self.root / "pythonlib").encode())
                .replace(b"@REAL@", self.real.encode()).replace(b"@CALLS@", self.calls_log.encode())
                .replace(b"%(version)s", ("%d.%d" % sys.version_info[:2]).encode()))
        fd = os.open(str(path), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o755)
        with os.fdopen(fd, "wb") as fh:
            fh.write(text)
        os.chmod(str(path), 0o755)

    def _stub_text(self, name):
        """What each stub answers. Two refuse what must not happen: python3 never makes a venv, and curl -C -
        (resume) of a file that is not there fails, as the real curl does against a server without ranges."""
        if name == "python3":
            return b"""#!/bin/sh
case "$1 $2" in
  "-m venv") echo "python3 -m venv $*" >> @CALLS@; exit 1 ;;   # setup.sh finds the .venv it "made" already
esac
exit 0
"""
        if name == "uname":
            return b"""#!/bin/sh
# setup.sh asks uname for the OS and the CPU: whatever this machine is, it is told macOS arm64
case " $* " in
  *" -m "*) echo arm64 ;;
  *) echo Darwin ;;
esac
"""
        if name == "sw_vers":
            return b"""#!/bin/sh
echo 'ProductVersion:  14.0'
"""
        if name == "curl":
            # The model download: write what -o names, as large as the model would have been (in a second),
            # and fail when asked to resume a missing file (-C -), as curl does without range support.
            return b"""#!/bin/sh
echo "curl $*" >> @CALLS@
out=""
resume=0
while [ $# -gt 0 ]; do
  case "$1" in
    -C) resume=1 ;;
    -o) out="$2"; shift ;;
  esac
  shift
done
if [ "$resume" = 1 ] && [ ! -e "$out" ]; then
  echo "curl: (33) HTTP server doesn't seem to support byte ranges. Cannot resume." >&2
  exit 33
fi
dd if=/dev/zero bs=1048576 count=3 of="$out" 2>/dev/null || exit 22
printf ' 100.0%%' >&2
exit 0
"""
        return b'#!/bin/sh\necho "' + name.encode() + b' $*" >> @CALLS@\nexit 0\n'

    def restore_tool(self, name):
        """Put the stub for a tool back in both stub folders."""
        self._put(self.cmds / name, None)
        self._put(self.house / name, None)

    def drop_tool(self, name):
        """A tool gone from both stub folders: nothing else of that name is on the tests' PATH."""
        (self.cmds / name).unlink(missing_ok=True)
        (self.house / name).unlink(missing_ok=True)

    hide_tools = False   # no real brew/ffmpeg/whisper-server on the PATH: see RunTest._path


# The copy's `vjs.run` (see the class docstring): doctor's requirements check, passed.
_RUN = b"""# vjs doctor's requirements check for a copy of the checkout whose requirements.txt was just "installed"
# (see the tests' _Copy): what a real install puts there, this copy has -- see vjs/requirements.py.
import sys


def main():
    from . import requirements

    names = requirements.present()
    missing = [name for name in requirements.NAMES if name not in names]
    if missing:
        print("\\u2717 requirements importable: missing " + ", ".join(missing))
        return 1
    print("\\u2713 requirements importable")
    return 0


if __name__ == "__main__":
    sys.exit(main())
"""

_REQUIREMENTS = b"""# The requirements this copy's venv has installed (see the tests' _Copy)
NAMES = %s


def present():
    # what `pip install -r requirements.txt` has put in this copy's venv
    return NAMES
"""


# --------------------------------------------------------------------------- --dry-run in place
class DryRunTest(unittest.TestCase):
    """`scripts/setup.sh --dry-run` with a fake HOME: the right lines in the right order, exit 0, no files."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="setup-test-")
        self.home = Path(self._tmp.name) / "home"
        self.home.mkdir()
        self.calls = Path(self._tmp.name) / "calls.log"
        (self.home / ".test-bin").mkdir()

    def tearDown(self):
        self._tmp.cleanup()

    def test_syntax(self):
        r = subprocess.run(["bash", "-n", str(SCRIPT)], capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)

    def test_dry_run_output_exit_code_and_no_files(self):
        before = _tree(self.home)
        r = _run(SCRIPT, self.home, ["--dry-run"])
        self.assertEqual(r.returncode, 0, r.stderr)
        out = r.stdout + r.stderr
        models = self.home / "whisper-models"
        expected = [
            "==> Checking this Mac",
            "✓ macOS",
            "==> Homebrew",
            "✓ brew found",
            "==> Tools: whisper-cpp, ffmpeg",
            "==> Python environment: .venv",
            "==> config.local.json",
            "would copy config.example.json -> config.local.json",
            f"==> Whisper models in {models}",
            f"would mkdir -p {models}",
            f"would download {LARGE_URL}",
            f"would download {VAD_URL}",
            "==> Checking the machine (vjs doctor)",
            "would run: python3 -m vjs.doctor",
            "==> Next steps",
            "LM Studio",
            "./vjs.sh run",
            "./vjs.sh serve",
            "Dry run done — nothing was changed.",
        ]
        positions = []
        for line in expected:
            self.assertIn(line, out, f"missing line: {line}\n--- output ---\n{out}")
            positions.append(out.index(line))
        self.assertEqual(positions, sorted(positions), "the steps are out of order")
        self.assertEqual(out.count("==> "), 8, "expected 8 step headers (a dry run does not run doctor)")
        # it changes nothing in the fake HOME ...
        self.assertEqual(_tree(self.home), before)
        self.assertFalse(models.exists())
        # ... nor in the checkout
        self.assertFalse((ROOT / ".venv").exists(), "a test run left a .venv in the checkout")

    def test_dry_run_never_downloads_or_installs_even_with_yes(self):
        binp = _fakes(Path(self._tmp.name) / "fakebin", self.calls)
        before = _tree(self.home)
        r = subprocess.run(["bash", str(SCRIPT), "--dry-run", "--yes"], cwd=tempfile.gettempdir(),
                           env=_env(self.home, str(binp) + os.pathsep + os.environ.get("PATH", "")),
                           stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=120)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn(f"would download {LARGE_URL}", r.stdout)
        self.assertFalse(self.calls.exists(), "a fake tool was called during --dry-run")
        self.assertEqual(_tree(self.home), before)

    def test_dry_run_skips_models_that_are_already_there(self):
        models = self.home / "whisper-models"
        models.mkdir()
        (models / VAD).write_bytes(b"vad" * 100)
        r = _run(SCRIPT, self.home, ["--dry-run"])
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn(f"✓ {VAD} already there", r.stdout)
        self.assertIn(f"would download {LARGE_URL}", r.stdout)
        self.assertNotIn(f"would download {VAD_URL}", r.stdout)

    def test_unknown_option_exits_2(self):
        r = _run(SCRIPT, self.home, ["--bogus"])
        self.assertEqual(r.returncode, 2, r.stdout + r.stderr)
        self.assertIn("unknown option: --bogus", r.stderr)
        self.assertEqual(_tree(self.home), [(".test-bin/", "", "")])   # only the empty PATH dir
        self.assertEqual(_tree(self.home / ".test-bin"), [])

    def test_help_exits_0(self):
        r = _run(SCRIPT, self.home, ["--help"])
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("--dry-run", r.stdout)
        self.assertIn("--yes", r.stdout)


# --------------------------------------------------------------------------- executing the setup steps
class RunTest(unittest.TestCase):
    """Runs the setup steps for real, in a throwaway copy of the checkout, against stubs only (see _Copy)."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory(prefix="setup-test-")
        self.calls = Path(self._tmp.name) / "sandbox" / "calls.log"
        self.c = _Copy(Path(self._tmp.name) / "sandbox", self.calls)
        self.home, self.copy, self.venv = self.c.home, self.c.copy, self.c.venv

    def tearDown(self):
        self._tmp.cleanup()

    def _calls(self):
        return self.calls.read_text().splitlines() if self.calls.exists() else []

    def _doctor_calls(self):
        """setup.sh's doctor step: `python3 -m vjs.doctor`, recorded by the venv's python3 (see _path)."""
        return [c for c in self._calls() if c.startswith("python3 -m vjs.doctor")]

    def _tool_calls(self):
        """Calls setup.sh made to a tool: not pip's steps, not the doctor run."""
        return [c for c in self._calls() if not c.startswith(("pip ", "python3 -m vjs.doctor"))]

    def _path(self):
        # The stubs first (house/) -- setup.sh puts /opt/homebrew/bin and /usr/local/bin at the front of PATH,
        # where house/ answers anyway -- then the copy's own python (a bare `python3 -m vjs.doctor` in the
        # doctor step runs it; so do the `-m pip` steps), then the system's tools, then HOME/bin. bash itself
        # is /bin/bash, so the venv's scripts can come before the system's tools.
        dirs = [str(self.c.house), str(self.c.cmds), str(self.venv / "bin"), str(self.c.system_bin), str(self.home / "bin")]
        if getattr(self.c, "hide_tools", False):   # the brew test: made afresh each time (one per copy is not enough)
            dirs = [_links_without(dirs, ("brew", "ffmpeg", "whisper-server"))]
        return ":".join(dirs)

    def _run_setup(self, args=()):
        _guard_copy(self.copy / "scripts" / "setup.sh", args)
        return subprocess.run(["/bin/bash", str(self.copy / "scripts" / "setup.sh"), *args], cwd=str(self.copy),
                              env=_env(self.home, self._path()), stdin=subprocess.DEVNULL, capture_output=True,
                              text=True, timeout=120)

    def _ready(self):
        """What doctor is to find: both whisper models (synthetic, non-empty) and LM Studio's server listening."""
        models = self.home / "whisper-models"
        models.mkdir(exist_ok=True)
        (models / LARGE).write_bytes(b"x")
        (models / VAD).write_bytes(b"y")
        try:
            srv = _StudioServer(("127.0.0.1", 1234), _StudioHandler)
        except OSError:
            return   # something already runs on that port: doctor asks it, and may like the answer or not
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)

    # -- tests
    def test_copies_config_but_never_overwrites_it(self):
        # bare: no whisper models in this sandbox (doctor would report that)
        local = self.copy / "config.local.json"
        r = self._run_setup()
        out = r.stdout + r.stderr
        self.assertIn("==> Checking the machine (vjs doctor)", out)
        self.assertTrue(local.exists(), out)
        self.assertEqual(local.read_bytes(), (ROOT / "config.example.json").read_bytes())
        self.assertIn("config.local.json created from config.example.json", out)
        local.write_text('{"mine": true}\n')
        r = self._run_setup()
        self.assertIn("config.local.json already exists — left untouched", r.stdout + r.stderr)
        self.assertEqual(local.read_text(), '{"mine": true}\n')

    def test_installs_requirements_through_the_venv_pip_and_never_recreates_the_venv(self):
        """F-15: the install steps run, against the pip stub only: setup.sh asks .venv's pip for requirements.txt."""
        self._ready()
        r = self._run_setup()
        out = r.stdout + r.stderr
        self.assertEqual(r.returncode, 0, out)          # no real pip, no network, nothing for doctor to report
        # the .venv's python answered with its real version: the copy counts as set up, not re-made
        self.assertRegex(out, r"✓ \.venv exists \(Python 3\.\d+\.\d+")
        python, pip, req = self.venv / "bin" / "python", self.venv / "bin" / "pip", self.copy / "requirements.txt"
        self.assertIn(f"    $ {python} -m pip install --quiet --disable-pip-version-check --upgrade pip --root-user-action=ignore", out)
        self.assertIn(f"    $ {pip} install --quiet --disable-pip-version-check --upgrade --root-user-action=ignore -r {req}", out)
        self.assertIn("✓ requirements.txt installed", out)
        self.assertEqual([c for c in self._calls() if c.startswith("pip ")], [
            "pip install --quiet --disable-pip-version-check --upgrade pip --root-user-action=ignore",
            f"pip install --quiet --disable-pip-version-check --upgrade --root-user-action=ignore -r {req}",
        ], "setup.sh upgraded pip and ran `pip install -r requirements.txt` through the pip of .venv")
        self.assertEqual(self._doctor_calls(), ["python3 -m vjs.doctor"], "doctor ran, through PATH's python3")
        self.assertEqual([c for c in self._tool_calls() if c.startswith(("curl ", "brew "))], [])
        # the .venv was not created again: no `python -m venv` anywhere on PATH, and no venv left by one
        self.assertEqual([c for c in self._calls() if "-m venv" in c], [])
        self.assertFalse(any((p / "pyvenv.cfg").exists() for p in self.venv.iterdir()), "a venv was made here")

    def test_without_a_terminal_and_without_yes_it_asks_nothing_and_downloads_nothing(self):
        r = self._run_setup()
        out = r.stdout + r.stderr
        self.assertIn("skipped the whisper model download", out)
        self.assertIn("'vjs doctor' will fail the whisper models check", out)
        self.assertFalse((self.home / "whisper-models").exists())
        self.assertEqual([c for c in self._tool_calls() if c.startswith(("curl ", "brew "))], [])
        self.assertIn("==> Checking the machine (vjs doctor)", out)

    def test_yes_downloads_both_models_into_the_fake_home(self):
        r = self._run_setup(["--yes"])
        out = r.stdout + r.stderr
        curls = [c for c in self._calls() if c.startswith("curl ")]
        models = self.home / "whisper-models"
        self.assertEqual(len(curls), 2, out)
        self.assertIn(LARGE_URL, curls[0])
        self.assertIn(str(models / (LARGE + ".part")), curls[0])
        self.assertIn(VAD_URL, curls[1])
        # the fake curl cannot resume a missing file (as curl -C - on a server without ranges), so <model>.part
        # never becomes <model>: setup.sh counts the unfinished download and says the steps are not finished
        self.assertIn(f"! {LARGE} did not finish downloading", out)
        self.assertIn(f"! {VAD} did not finish downloading", out)
        self.assertIn("Some steps are not finished yet", out)

    def test_yes_with_both_models_there_finishes_and_doctor_is_happy(self):
        # every check doctor runs passes once both models are in place and a model server answers
        self._ready()
        r = self._run_setup(["--yes"])
        out = r.stdout + r.stderr
        self.assertEqual(r.returncode, 0, out)
        self.assertIn(f"✓ {LARGE} already there", out)
        self.assertIn(f"✓ {VAD} already there", out)
        self.assertNotIn("downloading", out)
        self.assertEqual([c for c in self._tool_calls() if c.startswith("curl ")], [])
        self.assertIn("Setup is done.", out)

    def test_refuses_a_folder_that_is_not_a_checkout(self):
        shutil.rmtree(self.copy / "vjs")
        r = self._run_setup(["--yes"])
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn("does not look like a Voice Journal Studio checkout", r.stderr)

    def test_brew_installs_only_when_a_tool_is_missing(self):
        # The stubs are what /opt/homebrew/bin holds. A real brew/ffmpeg/whisper-server further down this machine's
        # PATH cannot be hidden from setup.sh (it puts /opt/homebrew/bin first itself) unless PATH has none of
        # them -- this sandbox, on a CI runner or a Mac with Homebrew installed, needs user namespaces to cover
        # /opt/homebrew: without them that run skips, and the first case below, which no real tool answers for,
        # still runs everywhere. Tools are counted from the calls log.
        self.c.hide_tools = True
        r = self._run_setup()
        self.assertEqual(self._tool_calls(), [], "brew was called although both tools are installed")
        if self._real_ffmpeg_visible():
            self.skipTest("this machine's real ffmpeg answers for the stub's: no way to hide it from setup.sh here")
        r = self._run_setup()
        self.assertIn("ffmpeg and whisper-server are already installed", r.stdout + r.stderr)
        self.c.drop_tool("ffmpeg")
        r = self._run_setup()
        out = r.stdout + r.stderr
        self.assertIn("missing: ffmpeg", out)
        self.assertEqual(self._tool_calls(), ["brew install ffmpeg"], out)
        for name in ("ffmpeg", "whisper-server"):   # pretend brew installed both into /opt/homebrew/bin
            self.c.restore_tool(name)
        r = self._run_setup()
        self.assertIn("ffmpeg and whisper-server are already installed", r.stdout + r.stderr)
        self.assertEqual(self._tool_calls(), [], "brew was called although both tools are installed")

    @staticmethod
    def _real_ffmpeg_visible():
        """True when a real ffmpeg is on this machine's PATH outside the test sandbox: setup.sh would find it."""
        found = shutil.which("ffmpeg")
        return found is not None and not found.startswith(tempfile.gettempdir())


if __name__ == "__main__":
    unittest.main()
