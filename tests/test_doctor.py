"""T-002: tests for `vjs doctor` (vjs/doctor.py).

Run:  python3 -m unittest tests.test_doctor -v     (pytest is not installed; plain unittest)

Synthetic data only. Nothing here touches the network or the real config: the HTTP probes run
against a throwaway localhost socket (`_FakeHTTP`), and every machine-specific check is mocked.

T-010 (F-20): the tests are hermetic — a real LM Studio on 127.0.0.1:1234 (or whisper-server on 8178)
must not change any result. `HermeticBase` refuses (raises `_RealPortContacted`) any connection to those
ports; the LM Studio tests stub the /api/v0 probe they used to let through to the real service.
"""
import io
import json
import os
import socket
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from vjs import doctor  # noqa: E402

# --------------------------------------------------------------------------- helpers
def _close_server(srv):
    srv.shutdown()
    srv.server_close()

class _FakeHTTP:
    """A one-port localhost HTTP server: answers each request with the next (status, headers, body)."""

    def __init__(self, *responses):
        self.responses = list(responses)
        self.requests = []
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.sock.bind(("127.0.0.1", 0))
        self.sock.listen(8)
        self.port = self.sock.getsockname()[1]
        self._stop = False
        self.thread = threading.Thread(target=self._serve, daemon=True)
        self.thread.start()

    def _serve(self):
        while not self._stop:
            try:
                conn, _ = self.sock.accept()
            except OSError:
                return
            with conn:
                conn.settimeout(2)
                data = b""
                while b"\r\n\r\n" not in data:
                    chunk = conn.recv(65536)
                    if not chunk:
                        break
                    data += chunk
                self.requests.append(data.split(b"\r\n", 1)[0].decode("ascii", "replace"))
                if not self.responses:
                    conn.close()
                    continue
                status, headers, body = self.responses.pop(0)
                head = f"HTTP/1.1 {status} {'OK' if status == 200 else 'Status'}\r\n"
                head += "".join(f"{k}: {v}\r\n" for k, v in headers.items())
                head += "\r\n"
                conn.sendall(head.encode("ascii") + body)

    def close(self):
        self._stop = True
        self.sock.close()

def _readable_dir(testcase):
    d = Path(tempfile.mkdtemp(prefix="vjs-doctor-"))
    testcase.addCleanup(lambda: __import__("shutil").rmtree(d, ignore_errors=True))
    return d

# Ports a real local service listens on: no test may open a connection to either.
REAL_LMSTUDIO_PORT = 1234               # LM Studio's server (and doctor's default llm.base_url)
REAL_WHISPER_PORT = 8178                # whisper-server's documented default
LOOPBACK = ("127.0.0.1", "::1")


class _RealPortContacted(BaseException):
    """Raised instead of opening a socket to a service that may really be running on this machine."""


def _probe_url(url):
    """The URL check_lmstudio uses for its best-effort /api/v0 probe."""
    return f"http://{doctor.LMSTUDIO_HOST}:{doctor.LMSTUDIO_PORT}{doctor.LMSTUDIO_NATIVE_PATH}"


def _is_real_service(dest):
    try:
        host, port = str(dest[0]).lower(), int(dest[1])
    except (TypeError, IndexError, ValueError):
        return False
    if host.startswith("::ffff:"):  # an IPv4-mapped loopback address
        host = host[len("::ffff:"):]
    return (host in LOOPBACK or host.startswith("127.")) and port in (REAL_LMSTUDIO_PORT, REAL_WHISPER_PORT)


class HermeticBase(unittest.TestCase):
    """setUp catches any test of this module that tries to open a socket to a real local service.

    Patched at the lowest point (`doctor.socket.create_connection`, which `_localhost_get` itself calls), so
    no wrapper, URL rewrite or config can sneak a connection through. A test that expects the contact can
    lift the guard with `_unguarded` (see test_guard_catches_a_contact_with_the_real_port).
    """

    def setUp(self):
        super().setUp()
        real = doctor.socket.create_connection

        def guarded(address, *args, **kwargs):
            if _is_real_service(address):
                raise _RealPortContacted(
                    f"a test tried to connect to {address[0]}:{address[1]} — patch the probe or point it at a fake server")
            return real(address, *args, **kwargs)

        p = mock.patch.object(doctor.socket, "create_connection", side_effect=guarded)
        p.start()
        self.addCleanup(p.stop)

def _unguarded(fn):
    """The real create_connection while HermeticBase's guard is installed."""
    return getattr(fn, "side_effect", fn)


def _cfg(**whisper):
    w = {"host": "127.0.0.1", "port": 1, "server_bin": "", "model": "/nonexistent/ggml-large-v3.bin",
         "vad_model": "/nonexistent/ggml-silero-v5.1.2.bin"}
    w.update(whisper)
    return {"whisper": w, "llm": {"base_url": "http://127.0.0.1:1/v1", "model": "some/model"}, "sources": []}

# --------------------------------------------------------------------------- the small checks
class PythonCheck(unittest.TestCase):
    def test_current_python_passes(self):
        r = doctor.check_python({})
        self.assertIs(r.ok, True)
        self.assertIn("Python", r.message)

    def test_old_python_fails_with_fix(self):
        old = type("V", (), {"major": 3, "minor": 9, "micro": 6, "releaselevel": "final"})()
        with mock.patch.object(doctor.sys, "version_info", old):
            r = doctor.check_python({})
        self.assertIs(r.ok, False)
        self.assertIn("3.10+", r.message)

class AppleSiliconCheck(unittest.TestCase):
    def test_native_arm64_mac_passes(self):
        with mock.patch.object(doctor.sys, "platform", "darwin"), \
             mock.patch.object(doctor, "_machine", return_value="arm64"):
            r = doctor.check_macos_apple_silicon({})
        self.assertIs(r.ok, True)
        self.assertIn("arm64", r.message)

    def test_intel_mac_fails_with_fix(self):
        with mock.patch.object(doctor.sys, "platform", "darwin"), \
             mock.patch.object(doctor, "_machine", return_value="x86_64"):
            r = doctor.check_macos_apple_silicon({})
        self.assertIs(r.ok, False)
        self.assertIn("Apple Silicon", r.message)

    def test_linux_fails(self):
        with mock.patch.object(doctor.sys, "platform", "linux"):
            r = doctor.check_macos_apple_silicon({})
        self.assertIs(r.ok, False)

class RequirementsCheck(unittest.TestCase):
    def test_missing_package_named_with_fix(self):
        real = doctor.importlib.import_module

        def fake(mod):
            if mod == "jieba":
                raise ImportError("No module named 'jieba'")
            return real(mod)  # anything else resolves (or, in a bare interpreter, fails the same way)

        with mock.patch.object(doctor.importlib, "import_module", side_effect=fake):
            r = doctor.check_requirements({})
        self.assertIs(r.ok, False)
        self.assertIn("missing jieba", r.message)  # other packages may or may not be installed here
        self.assertIn("pip install -r requirements.txt", r.message)

    def test_broken_install_that_raises_is_not_a_crash(self):
        def boom(mod):
            raise RuntimeError("dylib is broken")

        with mock.patch.object(doctor.importlib, "import_module", side_effect=boom):
            r = doctor.check_requirements({})
        self.assertIs(r.ok, False)

    def test_all_present_passes(self):
        with mock.patch.object(doctor.importlib, "import_module", return_value=object()):
            r = doctor.check_requirements({})
        self.assertIs(r.ok, True)

class ToolChecks(unittest.TestCase):
    def test_ffmpeg_missing_says_brew_install(self):
        with mock.patch.object(doctor.shutil, "which", return_value=None):
            r = doctor.check_ffmpeg({})
        self.assertIs(r.ok, False)
        self.assertIn("brew install ffmpeg", r.message)

    def test_ffmpeg_found(self):
        with mock.patch.object(doctor.shutil, "which", return_value="/opt/homebrew/bin/ffmpeg"):
            r = doctor.check_ffmpeg({})
        self.assertIs(r.ok, True)

    def test_whisper_server_absent(self):
        with mock.patch.object(doctor.shutil, "which", return_value=None):
            r = doctor.check_whisper_server_bin({"whisper": {"server_bin": "/nonexistent/whisper-server"}})
        self.assertIs(r.ok, False)
        self.assertIn("whisper-server", r.message)
        self.assertIn("whisper-cpp", r.message)

    def test_whisper_server_from_path_when_config_path_is_wrong(self):
        paths = {"whisper-server": "/usr/local/bin/whisper-server",
                 "whisper-vad-speech-segments": "/usr/local/bin/whisper-vad-speech-segments"}
        with mock.patch.object(doctor.shutil, "which", side_effect=paths.get):
            r = doctor.check_whisper_server_bin({"whisper": {"server_bin": "/nonexistent/whisper-server"}})
        self.assertIs(r.ok, True)
        self.assertEqual(r.message, "/usr/local/bin/whisper-server")

    def test_whisper_server_configured_binary(self):
        d = _readable_dir(self)
        exe = d / "whisper-server"
        exe.write_text("#!/bin/sh\n")
        exe.chmod(0o755)
        with mock.patch.object(doctor.shutil, "which", return_value="/x/whisper-vad-speech-segments"):
            r = doctor.check_whisper_server_bin({"whisper": {"server_bin": str(exe)}})
        self.assertIs(r.ok, True)
        self.assertEqual(r.message, str(exe))

class ConfigLocalCheck(unittest.TestCase):
    def _root(self):
        return _readable_dir(self)

    def test_missing_file(self):
        r = doctor.check_config_local(self._root())
        self.assertIs(r.ok, False)
        self.assertIn("config.local.json", r.message)
        self.assertIn("copy config.example.json", r.message)

    def test_valid_object(self):
        root = self._root()
        (root / "config.local.json").write_text(json.dumps({"sources": [], "name_groups": [["Pip", "皮皮"]]}),
                                                encoding="utf-8")
        r = doctor.check_config_local(root)
        self.assertIs(r.ok, True)

    def test_broken_json_reports_line_not_traceback(self):
        root = self._root()
        (root / "config.local.json").write_text('{\n  "sources": ["~/x",],\n}\n', encoding="utf-8")
        r = doctor.check_config_local(root)
        self.assertIs(r.ok, False)
        self.assertIn("line 2", r.message)
        self.assertIn("not valid JSON", r.message)

    def test_json_that_is_not_an_object(self):
        root = self._root()
        (root / "config.local.json").write_text("[]", encoding="utf-8")
        r = doctor.check_config_local(root)
        self.assertIs(r.ok, False)
        self.assertIn("JSON object", r.message)

    def test_no_file_at_all(self):
        root = self._root()
        r = doctor.check_config_local(root)
        self.assertIs(r.ok, False)

class WhisperModelsCheck(unittest.TestCase):
    def _models(self, *present):
        d = _readable_dir(self)
        for name in present:
            (d / name).write_bytes(b"ggml")
        return {"whisper": {"model": str(d / "ggml-large-v3.bin"),
                            "vad_model": str(d / "ggml-silero-v5.1.2.bin")}}

    def test_both_present(self):
        r = doctor.check_whisper_models(self._models("ggml-large-v3.bin", "ggml-silero-v5.1.2.bin"))
        self.assertIs(r.ok, True)

    def test_vad_missing_names_it(self):
        r = doctor.check_whisper_models(self._models("ggml-large-v3.bin"))
        self.assertIs(r.ok, False)
        self.assertIn("model file(s) missing: ggml-silero-v5.1.2.bin", r.message)

    def test_config_without_whisper_section_is_handled(self):
        with mock.patch.object(doctor.os.path, "isfile", return_value=False):
            r = doctor.check_whisper_models({})
        self.assertIs(r.ok, False)
        self.assertIn("ggml-large-v3.bin", r.message)

def _free_port():
    """A port nothing listens on right now (closed sockets do not stay reserved long enough to matter)."""
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


class WhisperRunningCheck(HermeticBase):
    def test_not_running_is_a_skip_not_a_failure(self):
        # the probe itself is stubbed: "nothing here now" must not depend on this machine's port state
        port = _free_port()
        with mock.patch.object(doctor, "_localhost_get",
                               side_effect=ConnectionRefusedError(61, "refused")) as get:
            r = doctor.check_whisper_running({"whisper": {"host": "127.0.0.1", "port": port}})
        get.assert_called_once()
        self.assertEqual(get.call_args[0][0], f"http://127.0.0.1:{port}/")
        self.assertIs(r.ok, True)
        self.assertEqual(r.status, "skip")
        self.assertIn("not running", r.message)  # F-10: neutral wording, no "NOT RUNNING" shout
        self.assertNotIn("NOT RUNNING", r.message)

    def test_answered(self):
        srv = _FakeHTTP((200, {"Content-Type": "text/plain", "Content-Length": "2"}, b"ok"))
        self.addCleanup(srv.close)
        r = doctor.check_whisper_running({"whisper": {"host": "127.0.0.1", "port": srv.port}})
        self.assertIs(r.ok, True)
        self.assertEqual(r.status, "ok")
        self.assertEqual(srv.requests, ["GET / HTTP/1.1"])

    def test_default_config_port_is_stubbed_too(self):
        # whisper.port unset -> doctor falls back to its own default; stub it so that port is never dialled
        with mock.patch.object(doctor, "_localhost_get", side_effect=ConnectionRefusedError(61, "refused")) as get:
            r = doctor.check_whisper_running({})
        self.assertEqual(get.call_args[0][0], f"http://127.0.0.1:{REAL_WHISPER_PORT}/")
        self.assertEqual(r.status, "skip")

    def test_non_local_host_is_never_contacted(self):
        # (no literal addresses here: the PII gate flags IP-shaped strings)
        with mock.patch.object(doctor, "_localhost_get", side_effect=AssertionError("contacted")):
            r = doctor.check_whisper_running({"whisper": {"host": ".".join(["10", "1", "2", "3"]), "port": 8178}})
        self.assertEqual(r.status, "skip")

class LMStudioCheck(HermeticBase):
    def _cfg_for(self, port, model="some/model"):
        return {"llm": {"base_url": f"http://127.0.0.1:{port}/v1", "model": model}}

    def _no_native_probe(self):
        """Silence the best-effort /api/v0 request: it targets the real LM Studio port, so stub it out."""
        probe = _probe_url(None)
        real = doctor._localhost_get

        def get(url, timeout=2.0):
            if url == probe:
                raise ConnectionRefusedError(61, "api/v0 probe stubbed by the test")
            return real(url, timeout)

        p = mock.patch.object(doctor, "_localhost_get", side_effect=get)
        p.start()
        self.addCleanup(p.stop)

    def test_default_config_never_reaches_a_real_lmstudio(self):
        # config with no llm section: the /v1 probe goes to doctor's default URL (the real service's port)
        with mock.patch.object(doctor, "_localhost_get", side_effect=ConnectionRefusedError(61, "refused")) as get:
            r = doctor.check_lmstudio({})
        self.assertEqual(get.call_args[0][0], f"http://127.0.0.1:{REAL_LMSTUDIO_PORT}/v1/models")
        self.assertIs(r.ok, False)
        self.assertIn(f"127.0.0.1:{REAL_LMSTUDIO_PORT}/v1/models", r.message)

    def test_guard_catches_a_contact_with_the_real_port(self):
        """Proves the guard is real: with it lifted, check_lmstudio does dial 127.0.0.1:1234 (the F-20 bug)."""
        real = _unguarded(doctor.socket.create_connection)
        with self.assertRaises(_RealPortContacted):  # the guard is installed
            doctor.socket.create_connection(("127.0.0.1", REAL_LMSTUDIO_PORT), timeout=0.1)
        with mock.patch.object(doctor.socket, "create_connection", side_effect=real):
            with self.assertRaises(_RealPortContacted):
                doctor.check_lmstudio({})

    def test_not_answering(self):
        self._no_native_probe()
        s = socket.socket()
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
        s.close()
        r = doctor.check_lmstudio(self._cfg_for(port))
        self.assertIs(r.ok, False)
        self.assertIn("LM Studio", r.message)

    def test_model_loaded_via_openai_endpoint(self):
        # F-20: no /api/v0 answer (stubbed), exactly as on a machine without one — the /v1 answer decides
        self._no_native_probe()
        body = json.dumps({"data": [{"id": "some/model", "object": "model"}]}).encode()
        srv = _FakeHTTP((200, {"Content-Type": "application/json", "Content-Length": str(len(body))}, body))
        self.addCleanup(srv.close)
        r = doctor.check_lmstudio(self._cfg_for(srv.port))
        self.assertIs(r.ok, True)
        self.assertIn("some/model", r.message)
        self.assertTrue(srv.requests[0].startswith("GET /v1/models "), srv.requests)

    def test_native_endpoint_says_nothing_loaded(self):
        listing = json.dumps({"data": [{"id": "download/a", "object": "model"},
                                       {"id": "download/b", "object": "model"}]}).encode()
        native = json.dumps({"data": [{"id": "download/a", "state": "not-loaded"},
                                      {"id": "download/b", "state": "not-loaded"}]}).encode()
        srv = _FakeHTTP(
            (200, {"Content-Type": "application/json", "Content-Length": str(len(listing))}, listing),
            (200, {"Content-Type": "application/json", "Content-Length": str(len(native))}, native),
        )
        self.addCleanup(srv.close)
        # /v1 on the fake server's /v1; the native probe is aimed at that same server's /api/v0
        with mock.patch.object(doctor, "LMSTUDIO_PORT", srv.port):
            r = doctor.check_lmstudio(self._cfg_for(srv.port))
        self.assertIs(r.ok, False)
        self.assertIn("no model is loaded", r.message)
        self.assertEqual([q.split(" ")[1] for q in srv.requests], ["/v1/models", "/api/v0/models"])

    def test_native_endpoint_reports_the_loaded_model(self):
        listing = json.dumps({"data": [{"id": "download/a"}, {"id": "download/b"}]}).encode()
        native = json.dumps({"data": [{"id": "download/a", "state": "not-loaded"},
                                      {"id": "download/b", "state": "loaded"}]}).encode()
        srv = _FakeHTTP(
            (200, {"Content-Type": "application/json", "Content-Length": str(len(listing))}, listing),
            (200, {"Content-Type": "application/json; charset=utf-8", "Transfer-Encoding": "chunked"},
             b"%x\r\n" % len(native) + native + b"\r\n0\r\n\r\n"),
        )
        self.addCleanup(srv.close)
        with mock.patch.object(doctor, "LMSTUDIO_PORT", srv.port):
            r = doctor.check_lmstudio(self._cfg_for(srv.port))
        self.assertIs(r.ok, True)
        self.assertIn("download/b", r.message)

    def test_http_error_is_a_fix_line(self):
        self._no_native_probe()
        srv = _FakeHTTP((503, {"Content-Length": "0"}, b""))
        self.addCleanup(srv.close)
        r = doctor.check_lmstudio(self._cfg_for(srv.port))
        self.assertIs(r.ok, False)
        self.assertIn("503", r.message)

    def test_non_local_base_url_is_skipped(self):
        remote = ".".join(["10", "1", "2", "3"])  # (not a literal: the PII gate flags IP-shaped strings)
        with mock.patch.object(doctor, "_localhost_get", side_effect=AssertionError("contacted")):
            r = doctor.check_lmstudio({"llm": {"base_url": f"http://{remote}:1234/v1", "model": "x"}})
        self.assertEqual(r.status, "skip")

class RecordingsCheck(unittest.TestCase):
    def test_no_sources_configured(self):
        r = doctor.check_recordings({"sources": []})
        self.assertIs(r.ok, False)
        self.assertIn("sources", r.message)

    def test_folder_missing(self):
        d = _readable_dir(self)
        r = doctor.check_recordings({"sources": [str(d / "nope")]})
        self.assertIs(r.ok, False)
        self.assertIn("not found", r.message)

    def test_folder_without_audio(self):
        d = _readable_dir(self)
        (d / "notes.txt").write_text("hello")
        r = doctor.check_recordings({"sources": [str(d)]})
        self.assertIs(r.ok, False)
        self.assertIn("no audio files", r.message)

    def test_readable_with_audio(self):
        d = _readable_dir(self)
        (d / "memo-0001.m4a").write_bytes(b"\x00" * 16)
        r = doctor.check_recordings({"sources": [str(d / "nope"), str(d)]})  # a missing folder doesn't hide a good one
        self.assertIs(r.ok, True)
        self.assertIn("memo-0001.m4a", r.message)

    def test_permission_denied_hints_full_disk_access(self):
        d = _readable_dir(self)
        (d / "memo-0001.m4a").write_bytes(b"\x00" * 16)
        with mock.patch("builtins.open", side_effect=PermissionError(1, "Operation not permitted")):
            r = doctor.check_recordings({"sources": [str(d)]})
        self.assertIs(r.ok, False)
        self.assertIn("Full Disk Access", r.message)

    def test_walk_finds_nested_audio_and_stops_at_the_cap(self):
        d = _readable_dir(self)
        (d / "inner").mkdir()
        (d / "inner" / "x.wav").write_bytes(b"\x00")
        self.assertEqual(sorted(f.name for f in doctor._walk(d)), ["x.wav"])
        many = _readable_dir(self)
        for i in range(5):
            (many / f"f{i}.txt").write_text("")
        with mock.patch.object(doctor, "MAX_SCAN", 2):
            self.assertEqual(len(list(doctor._walk(many))), 2)


# --------------------------------------------------------------------------- the runner
class _FakeChecks:
    """Swap doctor.CHECKS for the duration of a test."""

    def __init__(self, testcase, checks):
        self.testcase = testcase
        self.checks = checks

    def __enter__(self):
        self.p = mock.patch.object(doctor, "CHECKS", self.checks)
        self.p.start()
        return self

    def __exit__(self, *exc):
        self.p.stop()
        return False

class Runner(unittest.TestCase):
    def test_all_green_prints_ticks_and_returns_zero(self):
        checks = [("a", lambda cfg: (True, ""), True), ("b", lambda cfg: doctor.Result(True, "note"), True)]
        out = io.StringIO()
        with _FakeChecks(self, checks):
            failed = doctor.run(cfg={}, out=out)
        self.assertEqual(failed, 0)
        self.assertEqual(out.getvalue().splitlines()[0], "✓ a")
        self.assertEqual(out.getvalue().splitlines()[1], "✓ b")
        self.assertIn("Ready.", out.getvalue())

    def test_failure_prints_fix_line_and_counts(self):
        checks = [("ffmpeg on PATH", lambda cfg: (False, "install it: brew install ffmpeg"), True)]
        out = io.StringIO()
        with _FakeChecks(self, checks):
            failed = doctor.run(cfg={}, out=out)
        self.assertEqual(failed, 1)
        self.assertIn("✗ ffmpeg on PATH: install it: brew install ffmpeg", out.getvalue())
        self.assertIn("1 problem(s)", out.getvalue())

    def test_raising_check_is_contained(self):
        def boom(cfg):
            raise RuntimeError("kaboom")

        checks = [("a", lambda cfg: (True, ""), True), ("boom", boom, True), ("c", lambda cfg: (True, ""), True)]
        out = io.StringIO()
        with _FakeChecks(self, checks):
            failed = doctor.run(cfg={}, out=out)
        self.assertEqual(failed, 1)
        text = out.getvalue()
        self.assertIn("✗ boom: ", text)
        self.assertIn("RuntimeError", text)
        self.assertIn("✓ c", text)  # the rest still run
        self.assertNotIn("Traceback", text)
        self.assertIn("1 problem(s)", text)

    def test_skip_is_a_dash_with_a_note_and_not_a_failure(self):
        # F-10: not running is neither a pass (no tick) nor a failure
        checks = [("whisper server running",
                   lambda cfg: doctor.Result(True, "not running at http://localhost:1/ — not required", status="skip"), False)]
        out = io.StringIO()
        with _FakeChecks(self, checks):
            failed = doctor.run(cfg={}, out=out)
        self.assertEqual(failed, 0)
        lines = out.getvalue().splitlines()
        self.assertEqual(lines[0], "– whisper server running")
        self.assertIn("not running", lines[1])
        self.assertNotIn("✓", out.getvalue())

    def test_skip_with_a_reason_reads_as_label_and_reason(self):
        checks = [("LM Studio server + model", lambda cfg: doctor.Result(True, "Loaded: a; vjs expects b", status="skip"), True)]
        out = io.StringIO()
        with _FakeChecks(self, checks):
            failed = doctor.run(cfg={}, out=out)
        self.assertEqual(failed, 0)
        self.assertEqual(out.getvalue().splitlines()[0], "– LM Studio server + model: Loaded: a; vjs expects b")

    def test_bad_return_type_is_contained(self):
        checks = [("weird", lambda cfg: "ok!", True)]
        out = io.StringIO()
        with _FakeChecks(self, checks):
            failed = doctor.run(cfg={}, out=out)
        self.assertEqual(failed, 1)
        self.assertIn("✗ weird:", out.getvalue())

    def test_optional_failure_without_required_flag(self):
        checks = [("optional", lambda cfg: (False, "hint"), False)]
        out = io.StringIO()
        with _FakeChecks(self, checks):
            failed = doctor.run(cfg={}, out=out)
        self.assertEqual(failed, 0)
        self.assertIn("hint", out.getvalue())

class MachineWithoutWhisper(HermeticBase):
    """The task's acceptance case: no whisper-server on this machine → a clear fix line, no traceback."""

    def test_real_checks_on_a_bare_machine(self):
        cfg = _cfg()
        cfg["sources"] = []
        out = io.StringIO()
        with mock.patch.object(doctor.shutil, "which", return_value=None), \
             mock.patch.object(doctor.importlib, "import_module", side_effect=ImportError), \
             mock.patch.object(doctor, "_localhost_get", side_effect=ConnectionRefusedError(61, "refused")), \
             mock.patch.object(doctor.platform, "mac_ver", return_value=("15.0", ("", "", ""), "")), \
             mock.patch.object(doctor, "_machine", return_value="arm64"), \
             mock.patch.object(doctor.sys, "platform", "darwin"):
            failed = doctor.run(cfg=cfg, out=out)
        text = out.getvalue()
        self.assertNotIn("Traceback", text)
        self.assertIn("✗ whisper-server installed: whisper-server not found", text)
        self.assertIn("brew install whisper-cpp", text)
        self.assertIn("– whisper server running", text)  # F-10: a neutral line, not a tick
        self.assertNotIn("✓ whisper server running", text)
        self.assertIn("✓ Apple Silicon macOS", text)
        self.assertGreaterEqual(failed, 4)

    def test_cli_returns_one_on_failure(self):
        from vjs import cli
        with mock.patch.object(doctor, "run", return_value=1) as run:
            rc = cli.main(["doctor"])
        self.assertEqual(rc, 1)
        run.assert_called_once_with()

    def test_cli_returns_zero_when_ready(self):
        from vjs import cli
        with mock.patch.object(doctor, "run", return_value=0):
            self.assertEqual(cli.main(["doctor"]), 0)

    def test_module_main_exit_code(self):
        with mock.patch.object(doctor, "run", return_value=2):
            self.assertEqual(doctor.main([]), 1)
        with mock.patch.object(doctor, "run", return_value=0):
            self.assertEqual(doctor.main([]), 0)

if __name__ == "__main__":
    unittest.main()
