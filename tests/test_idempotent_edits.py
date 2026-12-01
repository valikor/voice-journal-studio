"""Applying the same edit twice must change nothing (the 2026-10-24 duplicate-lines bug: one split saved twice).

Two ways to run it, both against a COPY of the DB served on port 8791 (never your real one):

* as a unittest:          python3 -m unittest tests.test_idempotent_edits -v  (what CI runs; synthetic fixture; skips when the app cannot be served)
* as a file:              ./.venv/bin/python tests/test_idempotent_edits.py    (copies data/studio.db if it has a card to edit, else uses the fixture too)

Nothing runs at import any more (T-006 / F-5): the checks live in `main()` / `_EndToEnd`. The fixture is synthetic
(one recording, five lines, one pending moment) written through vjs.db, so it works on a fresh clone where data/ is
gitignored and needs no whisper model, LLM or network. The review server runs on whichever interpreter has
requirements.txt (this one, or ./.venv from setup.sh).
"""
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
PORT = 8791
BASE = f"http://localhost:{PORT}"
COPY_TIMEOUT = 20  # s: a split/addline the server rejects (400) would look like a count mismatch forever


# --------------------------------------------------------------------------- fixture (synthetic only)
def _insert_fixture(rec="synthetic-one", rows=None, moment=None):
    """One recording + segments + one pending moment, written through the app's own schema (vjs.db).
    Writes to an empty file at `vjs.db.DB_PATH` (set db.DB_PATH yourself first: it is read when the connection opens).
    rows/moment can be overridden for other fixtures."""
    from vjs import db
    if Path(db.DB_PATH).exists() and Path(db.DB_PATH).stat().st_size:
        raise RuntimeError(f"refusing to touch a non-empty database: {db.DB_PATH}")  # never the real one
    rows = rows or [
        ("warm up first", "dad", 2.0, 1.0),
        ("the dragon is sleeping and my sock is a dragon too", "kid", 4.0, 1.0),
        ("no, your sock is a sock", "dad", 4.0, 1.0),
        ("it is a dragon", "kid", 2.0, 1.0),
        ("it breathes fire at people", "kid", 3.0, 1.0),
    ]
    # the checks split/addline on the moment's FIRST line and need seg_to - seg_from >= 3, so: lines 1..4
    moment = moment or {"seg_from": 1, "seg_to": 4, "status": "pending"}
    c = db.conn()  # creates the schema + migrations
    with db.tx() as c:
        c.execute("INSERT INTO recordings(id, path, filename, recorded_at, duration, status) VALUES(?,?,?,?,?,?)",
                  (rec, f"{rec}.m4a", f"{rec}.m4a", "2026-01-01T20:00:00", 20.0, "mined"))
        t = 5.0
        for i, (text, spk, dur, conf) in enumerate(rows):
            c.execute("INSERT INTO segments(rec_id, idx, start, end, text, lang, spk_guess, spk_conf, spk) VALUES(?,?,?,?,?,'en',?,?,?)",
                      (rec, i, t, t + dur, text, spk, conf, spk))
            t += dur + 0.5
        c.execute("INSERT INTO moments(rec_id, seg_from, seg_to, status, score) VALUES(?,?,?,?,?)",
                  (rec, moment["seg_from"], moment["seg_to"], moment["status"], 9))
    return rec


# --------------------------------------------------------------------------- checked logic (shared by main() and _EndToEnd)
def _post(p, body, quiet=False):
    def go():
        return urllib.request.urlopen(urllib.request.Request(BASE + p, data=json.dumps(body).encode(),
                                                             headers={"Content-Type": "application/json"}), timeout=COPY_TIMEOUT)
    try:
        return json.load(go())
    except urllib.error.HTTPError as e:
        if not quiet:
            print(f"  (server said {e.code} for {p}: {e.read()[:200]!r})")
    except urllib.error.URLError:  # the copy is being made: retry once, then give up
        time.sleep(3)
        try:
            return json.load(go())
        except Exception as e:
            if not quiet:
                print(f"  (no answer for {p}: {e})")
    return None


def _rows(db, sql, *args):
    c = sqlite3.connect(db)
    try:
        return c.execute(sql, args).fetchall()
    finally:
        c.close()


def _has_deps(python):
    return os.path.exists(python) and subprocess.run([python, "-c", "import numpy, soundfile, requests"],
                                                     capture_output=True).returncode == 0


def _port_busy():
    for line in subprocess.run(["lsof", "-nP", f"-iTCP:{PORT}", "-sTCP:LISTEN"], capture_output=True, text=True).stdout.splitlines()[1:]:
        if "Python" in line:
            return line.split()[1]
    return None


# same server as `vjs.sh serve` without its sh wrapper: safe to start with sys.executable from anywhere
_SERVE = "import sys; from vjs.server import serve; serve(port=int(sys.argv[1]), open_browser=False)"


def _start(env):
    """Launch the app on a COPY's database; None when there is no engine to run it with (the test then skips)."""
    holder = _port_busy()
    if holder:  # e.g. the review app you have open, or an orphaned copy of this test: never speak to it
        print(f"SKIP  port {PORT} is already taken by another Python process (pid {holder}); close it and rerun")
        return None
    # The app imports numpy/librosa via vjs.server, so "an engine" = an interpreter with requirements.txt installed.
    # First one that has them wins: this interpreter (the CI runner's setup-python job), then ./.venv (setup.sh).
    candidates = [sys.executable, str(ROOT / ".venv" / "bin" / "python")]
    cmd = next(([p] for p in candidates if _has_deps(p)), None)
    if cmd is None:
        print(f"SKIP  no app engine: neither {sys.executable} nor ./.venv/bin/python has requirements.txt installed")
        return None
    log_path = Path(env["VJS_DB"]).with_name("server.log")
    with open(log_path, "w") as log:  # its stderr normally holds only tracebacks: show the last line if it dies
        srv = subprocess.Popen([*cmd, "-u", "-c", _SERVE, str(PORT)], cwd=ROOT, env=env, stdout=log, stderr=log)
    for _ in range(60):  # up to 30 s: libraries imported by the app take a moment
        if srv.poll() is not None:
            last = [l for l in log_path.read_text(errors="replace").splitlines() if l.strip() and not l.startswith("  ")]
            print(f"SKIP  the app exited at once (exit {srv.returncode}); is port {PORT} busy or a dependency missing?"
                  + (f" Last: {last[-1][:200]}" if last else ""))
            return None
        try:
            with urllib.request.urlopen(BASE + "/api/status", timeout=2):
                print(f"SERVER  {cmd[0]} on port {PORT}")
                return srv
        except Exception:
            time.sleep(0.5)
    srv.kill()  # a half-started server may have threads that never stop on terminate()
    srv.wait(timeout=10)
    last = [l for l in log_path.read_text(errors="replace").splitlines() if l.strip() and not l.startswith("  ")]
    print(f"SKIP  the app did not answer on port {PORT} within 30 s" + (f". Last: {last[-1][:200]}" if last else ""))
    return None


def _run_checks(db, quiet=False):
    """The original three checks, unchanged in what they measure. Returns the count of failures."""
    bad = 0
    say = (lambda *a: None) if quiet else print

    def count(rec):
        return _rows(db, "select count(*) from segments where rec_id=?", rec)[0][0]

    m = _rows(db, "select id, rec_id, seg_from from moments where status='pending' and seg_to-seg_from>=3 limit 1")
    if not m:
        print("SKIP  no pending moment with at least 3 lines in the database")
        return 0
    mid, rec = m[0][0], m[0][1]
    seg = _rows(db, "select id from segments where rec_id=? and idx=?", rec, m[0][2])[0][0]
    parts = [{"text": "alpha one", "speaker": "dad"}, {"text": "beta two", "speaker": "kid"}, {"text": "gamma three", "speaker": "dad"}]
    n0 = count(rec); _post(f"/api/moment/{mid}/split", {"seg_id": seg, "parts": parts}, quiet); n1 = count(rec)
    _post(f"/api/moment/{mid}/split", {"seg_id": seg, "parts": parts}, quiet); n2 = count(rec)
    ok = (n1 == n0 + 2 and n2 == n1); bad += not ok; say("split twice   ", "PASS" if ok else "FAIL", n0, n1, n2)
    _post(f"/api/moment/{mid}/addline", {"after_seg_id": seg, "speaker": "kid", "text": "zeta missed line"}, quiet); n3 = count(rec)
    _post(f"/api/moment/{mid}/addline", {"after_seg_id": seg, "speaker": "kid", "text": "zeta missed line"}, quiet); n4 = count(rec)
    ok = (n3 == n2 + 1 and n4 == n3); bad += not ok; say("addline twice ", "PASS" if ok else "FAIL", n2, n3, n4)
    _post(f"/api/moment/{mid}/hide", {"seg_id": seg}, quiet); _post(f"/api/moment/{mid}/hide", {"seg_id": seg}, quiet)
    fl = _rows(db, "select flags from segments where id=?", seg)[0][0] or ""
    ok = fl.count("dup") <= 1; bad += not ok; say("hide twice    ", "PASS" if ok else "FAIL", repr(fl))
    return bad


def _drop_cached_conn(vdb):
    c = getattr(vdb._local, "c", None)
    if c is not None:
        try:
            c.close()
        except Exception:
            pass
        vdb._local.c = None
    vdb._schema_done = False   # schema is created once per process; the temp DB needs its own


# --------------------------------------------------------------------------- unittest entry
class _EndToEnd(unittest.TestCase):
    """The same three checks as one test, on the synthetic fixture."""

    def test_same_edit_twice_changes_nothing(self):
        tmp = tempfile.mkdtemp()
        db = os.path.join(tmp, "t.db")
        from vjs import db as vdb
        _drop_cached_conn(vdb)   # db.conn() caches one connection per thread; a test that ran earlier may hold the default DB
        try:
            with mock.patch.object(vdb, "DB_PATH", db):
                _insert_fixture()
        finally:
            _drop_cached_conn(vdb)
        srv = _start({**os.environ, "VJS_DB": db})
        if srv is None:
            self.skipTest(f"the review app could not be started on port {PORT}")
        try:
            bad = _run_checks(db, quiet=True)
            self.assertEqual(bad, 0, f"{bad} of the 3 idempotency checks failed (see the FAIL lines: python3 {__file__})")
        finally:
            srv.kill()
            srv.wait(timeout=10)
            shutil.rmtree(tmp, ignore_errors=True)


# --------------------------------------------------------------------------- file entry
def main():
    from vjs import db as vdb
    tmp = tempfile.mkdtemp(); db = os.path.join(tmp, "t.db")
    src = Path(vdb.DB_PATH)
    used_copy = False
    if src.is_file():
        try:
            c = sqlite3.connect(f"file:{src}?mode=ro", uri=True)
            have = bool(c.execute("select 1 from moments where status='pending' and seg_to-seg_from>=3 limit 1").fetchone())
            c.close()
        except sqlite3.Error:
            have = False
        if have:
            shutil.copy(src, db); used_copy = True
    if not used_copy:
        print(f"FIXTURE  {src} has no waiting card; using the synthetic fixture instead")
        vdb.DB_PATH = db
        _insert_fixture()
    srv = _start({**os.environ, "VJS_DB": db})
    if srv is None:  # no engine / port taken: not a verdict on the code
        shutil.rmtree(tmp, ignore_errors=True)
        print("SKIPPED")
        return 0
    bad = 3
    try:
        bad = _run_checks(db)
    finally:
        srv.kill()
        srv.wait(timeout=10)
        shutil.rmtree(tmp, ignore_errors=True)
    print("ALL OK" if not bad else f"{bad} FAILED")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())
