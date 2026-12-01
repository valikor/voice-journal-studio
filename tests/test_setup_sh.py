"""T-004: tests for scripts/setup.sh (the one-command setup).

Run:  python3 -m unittest tests.test_setup_sh -v     (pytest is not installed; plain unittest)

Nothing here touches the network, Homebrew, the real HOME or the real checkout:

* every run gets a fake HOME in a temp dir;
* `--dry-run` / `--help` / bad options run in place (they change nothing) with a PATH of recording no-ops
  for brew, ffmpeg, whisper-server and curl;
* the tests that execute the setup steps write into a throwaway copy of the checkout, run there through a
  small PATH sandbox: the fakes, then a fake `<sandbox>/opt/homebrew/bin` (setup.sh puts /opt/homebrew/bin
  first on PATH), then an empty `<HOME>/bin` so `command -v python3` fails and the venv step is never run,
  then `/bin`/`/usr/bin` for sh and cp;
* on a platform with user namespaces (Linux: `unshare -r -m`) every real Homebrew directory is also
  covered by an empty tmpfs, so the real brew/ffmpeg/whisper-server can never be reached. macOS has no
  user namespaces: the real tools below the fake /opt/homebrew/bin stay visible, so the tests that
  depend on hiding them are skipped there.

The execution tests are skipped on anything other than macOS arm64, which setup.sh refuses to run on.
"""
import hashlib
import os
import shlex
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "scripts" / "setup.sh"

LARGE = "ggml-large-v3.bin"
VAD = "ggml-silero-v5.1.2.bin"
LARGE_URL = "https://huggingface.co/ggerganov/whisper.cpp/resolve/main/" + LARGE
VAD_URL = "https://huggingface.co/ggml-org/whisper-vad/resolve/main/" + VAD
FAKE_TOOLS = ("brew", "ffmpeg", "whisper-server", "curl")
REAL_HOMEBREW = "/opt/homebrew/bin"

CAN_RUN = sys.platform == "darwin" and os.uname().machine == "arm64"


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


def _env(home, path):
    env = {k: v for k, v in os.environ.items() if k not in ("HOME", "HOMEBREW_PREFIX", "PIP_CACHE_DIR", "VIRTUAL_ENV")}
    env.update({"HOME": str(home), "PATH": path, "HEADLESS": "1", "PIP_NO_INPUT": "1"})
    return env


def _guard_copy(script, args):
    """setup.sh works on its own folder: a run that may change things (--yes, no --dry-run) only from a copy."""
    if any(a in args for a in ("--yes", "-y")) and "--dry-run" not in args:
        folder = Path(script).resolve().parent
        assert folder != (ROOT / "scripts").resolve(), f"refusing to run setup.sh in the real checkout ({folder})"
        assert not (folder.parent / ".venv").exists(), f"refusing: {folder.parent} already has a .venv"


def _run(script, home, args):
    _guard_copy(script, args)
    path = ":".join([str(Path(home) / ".test-bin"), "/usr/bin", "/bin"])   # the fakes' PATH, no Homebrew
    return subprocess.run(["bash", str(script)] + list(args), cwd=tempfile.gettempdir(),
                          env=_env(home, path), stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=120)


# --------------------------------------------------------------------------- --dry-run in place
class DryRunTest(unittest.TestCase):
    """`scripts/setup.sh --dry-run` with a fake HOME: the right lines in the right order, exit 0, no files."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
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
        self.assertEqual(_tree(Path(self._tmp.name) / "nowhere" if False else self.home / ".test-bin"), [])

    def test_help_exits_0(self):
        r = _run(SCRIPT, self.home, ["--help"])
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("--dry-run", r.stdout)
        self.assertIn("--yes", r.stdout)


# --------------------------------------------------------------------------- executing the setup steps
@unittest.skipUnless(CAN_RUN, "setup.sh only runs on macOS arm64")
class RunTest(unittest.TestCase):
    """Runs the setup steps for real, in a throwaway copy of the checkout, against fake tools."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.sandbox = Path(self._tmp.name) / "sandbox"
        self.home = self.sandbox / "home"
        self.home.mkdir(parents=True)
        self.calls = self.sandbox / "calls.log"
        self.fakes = _fakes(self.sandbox / "fakebin", self.calls)
        # a throwaway copy so config.local.json / .venv are never written in the real checkout; vjs/ is
        # linked (doctor reads the real folder, which has no config.local.json while these tests run)
        self.copy = self.sandbox / "checkout"
        (self.copy / "scripts").mkdir(parents=True)
        (self.copy / "scripts" / "setup.sh").write_bytes(SCRIPT.read_bytes())
        (self.copy / "scripts" / "setup.sh").chmod(0o755)
        for name in ("config.example.json", "requirements.txt"):
            (self.copy / name).write_bytes((ROOT / name).read_bytes())
        (self.copy / "vjs").symlink_to(ROOT / "vjs")
        (self.home / "bin").mkdir()
        (self.sandbox / "bin").mkdir()
        # every /usr/bin and /bin tool (dirname, cp, mkdir, mv, sw_vers, ...) but nothing from Homebrew
        binaries = {}
        for d in ("/bin", "/usr/bin"):
            for p in sorted(Path(d).iterdir()):
                binaries.setdefault(p.name, p)
        for name, src in binaries.items():
            (self.sandbox / "bin" / name).symlink_to(src)
        self.fake_homebrew = _fakes(self.sandbox / "opt" / "homebrew" / "bin", self.calls)
        self.isolated = (self.sandbox / "bin" / "unshare").is_symlink() and Path(REAL_HOMEBREW).is_dir()

    def tearDown(self):
        for d in [Path(self._tmp.name), *Path(self._tmp.name).rglob("*")]:   # pip makes dirs read-only
            try:
                d.chmod(0o755)
            except OSError:
                pass
        self._tmp.cleanup()

    def _path(self):
        # fakes are only reachable as the fake /opt/homebrew/bin (setup.sh puts it first): with an extra fake
        # dir ahead of it, a tool "uninstalled" from /opt/homebrew/bin would still be found
        return ":".join([str(self.fake_homebrew), str(self.home / "bin"), str(self.sandbox / "bin")])

    def _calls(self):
        return self.calls.read_text().splitlines() if self.calls.exists() else []

    def _run_setup(self, args=()):
        """setup.sh from the copy. With user namespaces, the real Homebrew dirs are covered by empty tmpfs."""
        restore = "".join(f"mount -t tmpfs -o size=1m tmpfs {d} 2>/dev/null || true; "
                          for d in (REAL_HOMEBREW, "/opt/homebrew/sbin", "/usr/local/bin", "/usr/local/sbin")
                          if Path(d).is_dir())
        run = "exec /bin/bash " + shlex.quote(str(self.copy / "scripts" / "setup.sh")) + " " + " ".join(shlex.quote(a) for a in args)
        if self.isolated:
            r = subprocess.run([str(self.sandbox / "bin" / "unshare"), "-r", "-m", "/bin/sh", "-c", restore + run],
                               env=_env(self.home, self._path()), cwd=str(self.copy), stdin=subprocess.DEVNULL,
                               capture_output=True, text=True, timeout=120)
            if r.returncode not in (126, 127):
                return r
        return subprocess.run(["/bin/bash", str(self.copy / "scripts" / "setup.sh")] + list(args), cwd=str(self.copy),
                              env=_env(self.home, self._path()), stdin=subprocess.DEVNULL,
                              capture_output=True, text=True, timeout=120)

    # -- tests
    def test_copies_config_but_never_overwrites_it(self):
        local = self.copy / "config.local.json"
        r = self._run_setup()
        out = r.stdout + r.stderr
        self.assertTrue(local.exists(), out)
        self.assertEqual(local.read_bytes(), (ROOT / "config.example.json").read_bytes())
        self.assertIn("config.local.json created from config.example.json", out)
        local.write_text('{"mine": true}\n')
        r = self._run_setup()
        self.assertIn("config.local.json already exists — left untouched", r.stdout + r.stderr)
        self.assertEqual(local.read_text(), '{"mine": true}\n')

    def test_without_a_terminal_and_without_yes_it_asks_nothing_and_downloads_nothing(self):
        r = self._run_setup()
        out = r.stdout + r.stderr
        self.assertIn("skipped the whisper model download", out)
        self.assertFalse((self.home / "whisper-models").exists())
        self.assertEqual([c for c in self._calls() if c.startswith(("curl ", "brew "))], [])
        self.assertNotEqual(r.returncode, 0, "doctor finds problems in this setup, so success would be wrong")

    def test_yes_downloads_both_models_into_the_fake_home(self):
        r = self._run_setup(["--yes"])
        out = r.stdout + r.stderr
        curls = [c for c in self._calls() if c.startswith("curl ")]
        models = self.home / "whisper-models"
        self.assertEqual(len(curls), 2, out)
        self.assertIn(LARGE_URL, curls[0])
        self.assertIn(str(models / (LARGE + ".part")), curls[0])
        self.assertIn(VAD_URL, curls[1])
        # the fake curl writes nothing, so <model>.part never becomes <model>
        self.assertIn(f"! {LARGE} did not finish downloading", out)
        self.assertIn("Some steps are not finished yet", out)
        self.assertNotEqual(r.returncode, 0)

    def test_existing_models_are_not_downloaded_again(self):
        models = self.home / "whisper-models"
        models.mkdir()
        (models / LARGE).write_bytes(b"x")
        (models / VAD).write_bytes(b"y")
        r = self._run_setup(["--yes"])
        out = r.stdout + r.stderr
        self.assertIn(f"✓ {LARGE} already there", out)
        self.assertIn(f"✓ {VAD} already there", out)
        self.assertNotIn("downloading", out)
        self.assertEqual([c for c in self._calls() if c.startswith("curl ")], [])

    def test_refuses_a_folder_that_is_not_a_checkout(self):
        (self.copy / "vjs").unlink()
        r = self._run_setup(["--yes"])
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn("does not look like a Voice Journal Studio checkout", r.stderr)

    def test_brew_installs_only_when_a_tool_is_missing(self):
        r = self._run_setup()
        self.assertIn("ffmpeg and whisper-server are already installed", r.stdout + r.stderr)
        self.assertFalse(self.calls.exists(), "brew was called although both tools are installed")
        if not self.isolated:
            self.skipTest("no user namespaces here: the real /opt/homebrew/bin fills in for a missing fake")
        (self.fake_homebrew / "ffmpeg").unlink()
        r = self._run_setup()
        out = r.stdout + r.stderr
        self.assertIn("missing: ffmpeg", out)
        self.assertEqual(self._calls(), ["brew install whisper-cpp ffmpeg"], out)
        for name in ("ffmpeg", "whisper-server"):   # pretend brew installed both into /opt/homebrew/bin
            (self.fake_homebrew / name).unlink()
            (self.fake_homebrew / name).write_bytes((self.fakes / name).read_bytes())
            (self.fake_homebrew / name).chmod(0o755)
        self.calls.unlink()
        r = self._run_setup()
        self.assertIn("ffmpeg and whisper-server are already installed", r.stdout + r.stderr)
        self.assertFalse(self.calls.exists(), "brew was called although both tools are installed")


if __name__ == "__main__":
    unittest.main()
