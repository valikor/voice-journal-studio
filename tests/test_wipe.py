"""T-005 (and T-008: clip index) tests for `vjs wipe` (vjs/wipe.py).

Run:  python3 -m unittest tests.test_wipe -v     (pytest is not installed; plain unittest)

Every test runs against a throwaway project tree in a temp directory: DATA, DB_PATH and the `sources`
folders are all redirected there, nothing outside the temp dir is read or written, and the files are
fake (a few bytes). The originals in the fake `sources` folder must survive every wipe.
"""
import io
import json
import os
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from vjs import cli, db, wipe  # noqa: E402

ORIGINAL = b"fake-original-audio" * 1000  # bytes that must still be here after every wipe


class _TTY(io.StringIO):
    """stdin stand-in that claims to be a terminal (so the typed word is asked for)."""

    def __init__(self, text=""):
        super().__init__(text)

    def isatty(self):
        return True


def _sqlite_size():
    """bytes on disk of the test database and its side files, summed from st_blocks (actual disk use)."""
    total = 0
    for suf in ("", "-wal", "-shm", "-journal"):
        p = Path(str(wipe.DB_PATH) + suf)
        if p.exists():
            st = p.stat()
            total += getattr(st, "st_blocks", 0) * 512 or st.st_size
    return total


class _Pipe(io.StringIO):
    def isatty(self):
        return False


class WipeTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name).resolve()
        self.data = self.root / "data"
        self.src = self.root / "recordings"          # the fake `sources` folder
        self.other = self.root / "elsewhere-folder"  # must survive --all too (outside data/)
        for d in (self.data, self.src, self.other):
            d.mkdir(parents=True)
        self.src = self.src.resolve()  # macOS temp dirs are symlinks (/private/var/...): compare resolved paths
        # fake originals under sources: the files whose data the app derived things from
        self.orig = self.src / "memo1.m4a"
        self.orig.write_bytes(ORIGINAL)
        (self.src / "by-month" / "2024-05").mkdir(parents=True)
        self.orig2 = self.src / "by-month" / "2024-05" / "memo2.m4a"
        self.orig2.write_bytes(ORIGINAL + b"2")
        # derived data in the project data directory
        self.derived = [self.data / "clips" / "abc.m4a", self.data / "wav" / "a.wav", self.data / "emb" / "a.npz",
                        self.data / "exports" / "x.json", self.data / "ft" / "lora" / "adapter.bin",
                        self.data / "whisper-server.log", self.data / "pipeline.log", self.data / "audit_state.json",
                        self.data / "spotcheck.tsv", self.data / "studio_backup_1.db"]
        for f in self.derived:
            f.parent.mkdir(parents=True, exist_ok=True)
            f.write_bytes(b"derived" * 10)
        self.cfg = {"sources": [str(self.src)]}
        self.patches = [
            mock.patch.object(wipe, "cfg", None, create=True),  # validated below: CFG is only read when cfg=None
            mock.patch.object(wipe, "CFG", self.cfg),
            mock.patch.object(wipe, "DATA", self.data),
            mock.patch.object(wipe, "DB_PATH", self.data / "studio.db"),
        ]
        for p in self.patches:
            p.start()
        self._make_db()

    def tearDown(self):
        for p in self.patches:
            p.stop()
        self.tmp.cleanup()

    def _make_db(self):
        c = sqlite3.connect(self.data / "studio.db")
        c.executescript(db.SCHEMA)
        db._migrate(c)  # the extra tables (edits, spot_checks, …) live there, exactly as the app creates them
        c.execute("INSERT INTO recordings(id, path, filename) VALUES('recA', ?, 'memo1.m4a')", (str(self.orig),))
        c.execute("INSERT INTO recordings(id, path, filename) VALUES('recB', ?, 'memo2.m4a')", (str(self.orig2),))
        c.execute("INSERT INTO segments(id, rec_id, idx, start, end, text) VALUES(1, 'recA', 0, 0, 1, 'hi')")
        c.execute("INSERT INTO segments(id, rec_id, idx, start, end, text) VALUES(2, 'recA', 1, 1, 2, 'there')")
        c.execute("INSERT INTO segments(id, rec_id, idx, start, end, text) VALUES(3, 'recB', 0, 0, 1, 'yo')")
        c.execute("INSERT INTO moments(id, rec_id, seg_from, seg_to) VALUES(10, 'recA', 0, 1)")
        c.execute("INSERT INTO moment_lines(moment_id, ord, seg_id, text) VALUES(10, 0, 1, 'hi')")
        c.execute("INSERT INTO usage_flags(seg_id, span, kind) VALUES(1, 'hi', 'grammar')")
        c.execute("INSERT INTO usage_checked(seg_id) VALUES(1)")
        c.execute("INSERT INTO spot_checks(seg_id, mode, verdict) VALUES(2, 'kid', 'ok')")
        c.execute("INSERT INTO edits(kind, seg_id) VALUES('x', 1)")
        c.commit()
        c.close()
        (self.data / "emb" / "recA.npz").write_bytes(b"vec")
        (self.data / "wav" / "recA.wav").write_bytes(b"pcm")

    # ------------------------------------------------------------------ helpers
    def run_cli(self, *argv, stdin=None):
        out = io.StringIO()
        stdin = stdin if stdin is not None else _Pipe()
        with mock.patch.object(sys, "stdin", stdin), mock.patch.object(sys, "stdout", out):
            try:
                code = cli.main(list(argv))
            except SystemExit as e:  # argparse errors
                code = e.code if isinstance(e.code, int) else 2
        return code, out.getvalue()

    def assert_originals_alive(self):
        self.assertTrue(self.orig.exists(), "original recording under sources was deleted")
        self.assertEqual(self.orig.read_bytes(), ORIGINAL)
        self.assertTrue(self.orig2.exists(), "original recording under sources was deleted")

    def db_counts(self):
        c = sqlite3.connect(self.data / "studio.db")
        try:
            return {t: c.execute(f"SELECT count(*) FROM {t}").fetchone()[0]
                    for t in ("recordings", "segments", "moments", "moment_lines", "usage_flags", "usage_checked",
                              "spot_checks", "edits")}
        finally:
            c.close()

    # ------------------------------------------------------------------ dry run is the default
    def test_default_is_a_dry_run_and_deletes_nothing(self):
        code, out = self.run_cli("wipe")
        self.assertEqual(code, 0)
        self.assertIn("dry run", out)
        self.assertIn(str(self.data), out)                      # paths are listed
        self.assertIn("KB", out) and self.assertIn("MB", out)  # sizes are listed
        self.assertIn("total", out)
        self.assertIn("recordings", out)                        # row counts
        for f in self.derived:
            self.assertTrue(f.exists(), f"{f} deleted by a dry run")
        self.assertTrue((self.data / "studio.db").exists())
        self.assertEqual(self.db_counts()["recordings"], 2)
        self.assert_originals_alive()

    def test_dry_run_does_not_modify_the_database(self):
        before = _sqlite_size()
        snapshot = {p.name: (p.read_bytes() if p.suffix != "-wal" else None) for p in self.data.rglob("*") if p.is_file()}
        code, out = self.run_cli("wipe")
        self.assertEqual(code, 0, out)
        self.assertIn("clips", out)
        self.assertIn("recordings 2", out)  # row counts from the database
        self.assertIn("total", out)
        for name, content in snapshot.items():
            if content is not None:
                p = next(self.data.rglob(name))
                self.assertEqual(p.read_bytes(), content, f"a dry run rewrote {name}")
        self.assertFalse((self.data / "new.db").exists())

    # ------------------------------------------------------------------ confirmation
    def test_yes_without_tty_and_without_force_refuses(self):
        code, out = self.run_cli("wipe", "--yes", stdin=_Pipe("wipe\n"))
        self.assertEqual(code, 2)
        self.assertIn("not a terminal", out)
        self.assertTrue((self.data / "studio.db").exists())
        self.assert_originals_alive()

    def test_yes_wrong_word_cancels_and_deletes_nothing(self):
        code, out = self.run_cli("wipe", "--yes", stdin=_TTY("yes please\n"))
        self.assertEqual(code, 1)
        self.assertIn("cancelled", out)
        self.assertTrue((self.data / "studio.db").exists())
        for f in self.derived:
            self.assertTrue(f.exists())
        self.assert_originals_alive()

    def test_yes_eof_cancels(self):
        code, out = self.run_cli("wipe", "--yes", stdin=_TTY(""))
        self.assertEqual(code, 1)
        self.assertTrue((self.data / "studio.db").exists())

    def test_typed_word_deletes_everything_derived_and_keeps_originals(self):
        code, out = self.run_cli("wipe", "--yes", stdin=_TTY("wipe\n"))
        self.assertEqual(code, 0, out)
        self.assertIn("Type 'wipe'", out)
        self.assertIn("wipe: done.", out)  # final summary
        self.assertIn("kept: the original recordings", out)
        self.assertFalse(self.data.exists(), "the project data directory should be gone")
        self.assert_originals_alive()
        self.assertTrue(self.other.exists())

    def test_force_with_piped_stdin_deletes(self):
        code, out = self.run_cli("wipe", "--yes", "--force", stdin=_Pipe())
        self.assertEqual(code, 0, out)
        self.assertFalse(self.data.exists())
        self.assert_originals_alive()

    def test_all_flag_is_the_same_scope(self):
        code, out = self.run_cli("wipe", "--all", "--yes", stdin=_TTY("wipe"))
        self.assertEqual(code, 0, out)
        self.assertFalse(self.data.exists())
        self.assert_originals_alive()

    def test_all_and_recording_are_exclusive(self):
        code, out = self.run_cli("wipe", "--all", "--recording", "recA")
        self.assertEqual(code, 2)
        self.assertTrue((self.data / "studio.db").exists())

    # ------------------------------------------------------------------ per recording
    def test_recording_dry_run_lists_only_that_recording(self):
        code, out = self.run_cli("wipe", "--recording", "recA")
        self.assertEqual(code, 0, out)
        self.assertIn("recA", out)
        self.assertIn("recordings 1", out)
        self.assertIn("segments 2", out)
        self.assertNotIn("recB", out)
        self.assertEqual(self.db_counts()["segments"], 3)

    def test_recording_deletes_its_rows_and_files_only(self):
        code, out = self.run_cli("wipe", "--recording", "recA", "--yes", stdin=_TTY("wipe\n"))
        self.assertEqual(code, 0, out)
        n = self.db_counts()
        self.assertEqual(n["recordings"], 1)
        self.assertEqual(n["segments"], 1)        # recB's segment stays
        self.assertEqual(n["moments"], 0)         # recA's moment, with its line
        self.assertEqual(n["moment_lines"], 0)
        self.assertEqual(n["usage_flags"], 0)     # re-flagged on recA's segment
        self.assertEqual(n["usage_checked"], 0)
        self.assertEqual(n["spot_checks"], 0)
        self.assertEqual(n["edits"], 0)
        self.assertFalse((self.data / "emb" / "recA.npz").exists())
        self.assertFalse((self.data / "wav" / "recA.wav").exists())
        self.assertTrue((self.data / "clips" / "abc.m4a").exists())   # unattributable clips stay
        self.assertTrue((self.data / "exports" / "x.json").exists())
        self.assert_originals_alive()

    def test_recording_counts_legacy_clips_and_says_all_removes_them(self):
        # data/clips/index.tsv does not exist here (clips made before T-008): none can be matched
        legacy = self.data / "clips" / ("0" * 20 + ".m4a")
        legacy.write_bytes(b"old clip")
        code, out = self.run_cli("wipe", "--recording", "recA")
        self.assertEqual(code, 0, out)
        self.assertIn("left alone: 1 cached playback clip(s) have no entry", out)  # abc.m4a, the only clip
        self.assertIn("`wipe --all` removes them", out)  # named in both the dry run and the result
        code, out = self.run_cli("wipe", "--recording", "recA", "--yes", stdin=_TTY("wipe\n"))
        self.assertEqual(code, 0, out)
        self.assertIn("checked, not deleted: 1 cached playback clip(s)", out)
        self.assertTrue(legacy.exists(), "a clip that cannot be matched must never be guessed at")
        self.assertTrue((self.data / "clips" / "abc.m4a").exists())

    def test_all_removes_the_clip_index_with_the_clips(self):
        idx = self.data / "clips" / "index.tsv"
        idx.write_text(f"{'0' * 20}\t/somewhere/memo1.m4a\n", encoding="utf-8")
        code, out = self.run_cli("wipe", "--yes", stdin=_TTY("wipe\n"))
        self.assertEqual(code, 0, out)
        self.assertFalse(idx.exists())
        self.assert_originals_alive()

    def test_recording_unknown_id_refuses(self):
        code, out = self.run_cli("wipe", "--recording", "nope", "--yes", stdin=_TTY("wipe\n"))
        self.assertEqual(code, 2)
        self.assertIn("no recording", out)
        self.assertEqual(self.db_counts()["recordings"], 2)

    def test_recording_empty_does_not_create_a_database(self):
        os.remove(self.data / "studio.db")
        code, out = wipe.run(scope="recording", rec_id="", yes=False, stdout=io.StringIO(), cfg=self.cfg)
        self.assertEqual(code, 2, out)
        self.assertFalse((self.data / "studio.db").exists(), "a dry run created the database")

    # ------------------------------------------------------------------ safety rules
    def test_refuses_when_a_target_resolves_outside_data(self):
        outside = self.root / "outside.txt"
        outside.write_text("keep me")
        outside = outside.resolve()
        with mock.patch.object(wipe, "ALL_TARGETS", ("", str(outside))), \
                mock.patch.object(wipe, "DATA", self.data):
            code, out = self.run_cli("wipe", "--yes", stdin=_TTY("wipe\n"))
        self.assertEqual(code, 2)
        self.assertIn("outside the data directory", out)
        self.assertTrue(outside.exists())
        self.assertTrue((self.data / "studio.db").exists(), "refused run must not delete anything")

    def test_refuses_when_target_is_inside_sources(self):
        with mock.patch.object(wipe, "ALL_TARGETS", ("..",)):  # .. = the parent of data/, i.e. the sources folder
            code, out = self.run_cli("wipe", "--yes", stdin=_TTY("wipe\n"))
        self.assertEqual(code, 2)
        self.assertIn("recordings folder", out)
        self.assert_originals_alive()

    def test_refuses_when_data_contains_a_source_folder(self):
        # a misconfiguration: data/ configured as the recordings folder -> nothing in it may go
        self.cfg["sources"] = [str(self.data)]
        code, out = self.run_cli("wipe", "--yes", stdin=_TTY("wipe\n"))
        self.assertEqual(code, 2)
        self.assertTrue((self.data / "studio.db").exists())

    def test_refuses_a_symlinked_target(self):
        link = self.root / "link-to-sources"
        link.symlink_to(self.src, target_is_directory=True)
        with mock.patch.object(wipe, "ALL_TARGETS", ("", "../link-to-sources")):
            code, out = self.run_cli("wipe", "--yes", stdin=_TTY("wipe\n"))
        self.assertEqual(code, 2)
        self.assertIn("symlink", out)
        self.assert_originals_alive()
        self.assertTrue((self.data / "studio.db").exists())

    def test_refuses_data_pointing_at_home_or_root(self):
        for bad in (Path.home(), Path(os.sep)):
            cfg = {"sources": []}
            with mock.patch.object(wipe, "DATA", bad):
                with self.assertRaises(wipe.Refused, msg=str(bad)):
                    wipe.plan_all(cfg)

    def test_apply_rechecks_targets_before_deleting(self):
        plan = wipe.plan_all(self.cfg)
        plan["targets"][0]["path"] = str(self.src)  # a stale/edited plan: point it at the originals
        with self.assertRaises(wipe.Refused):
            wipe.apply(plan)
        self.assertTrue((self.data / "studio.db").exists())
        self.assert_originals_alive()

    def test_sizes_never_count_through_symlinks(self):
        big = self.root / "big.bin"
        big.write_bytes(b"x" * 100_000)
        (self.data / "wav" / "link.bin").symlink_to(big)
        only = wipe._size_kb(self.data / "wav")
        self.assertLess(only, 50, f"size {only} KB counted a symlinked file")

    def test_parts_recognise_every_layout_entry(self):
        for name in wipe.LAYOUT:  # each documented name is a real target of --all
            p = self.data / name
            if p.suffix:  # a file
                p.write_bytes(b"x")
            else:
                p.mkdir(exist_ok=True)
        names = {x["name"] for x in wipe.plan_all(self.cfg)["parts"]}
        for name in wipe.LAYOUT:
            self.assertIn(name, names, f"{name} is in LAYOUT but not reported")
        self.assertIn("studio_backup_1.db", names)  # clean.py's backups are covered too
        self.assertFalse(any("not in the known layout" in n for n in names))

    def test_confirm_accepts_only_the_word(self):
        for answer, expected in (("wipe\n", True), ("  wipe  \n", True), ("WIPE\n", False), ("yes\n", False), ("", False)):
            out = io.StringIO()
            self.assertEqual(wipe.confirm(_TTY(answer), out), expected, answer)
            self.assertIn("Type 'wipe'", out.getvalue())

    def test_database_outside_data_is_listed_and_removed(self):
        # VJS_DB can put the database anywhere; --all still removes it (it is the app's own file)
        moved = self.root / "custom" / "studio.db"
        moved.parent.mkdir()
        os.replace(self.data / "studio.db", moved)
        with mock.patch.object(wipe, "DB_PATH", moved):
            plan = wipe.plan_all(self.cfg)
            self.assertTrue(any(t["path"] == str(moved) for t in plan["targets"]), plan["targets"])
            self.assertFalse(plan["db_in_data"])
            self.assertEqual(wipe.count_all()["recordings"], 2)  # it still reads the right database
            code, out = self.run_cli("wipe", "--yes", stdin=_TTY("wipe\n"))
        self.assertEqual(code, 0, out)
        self.assertFalse(moved.exists())
        self.assertFalse(self.data.exists())
        self.assert_originals_alive()

    def test_missing_data_directory_is_a_clean_noop(self):
        import shutil
        shutil.rmtree(self.data)
        code, out = self.run_cli("wipe")
        self.assertEqual(code, 0)
        self.assertIn("(absent)", out)
        code, out = self.run_cli("wipe", "--yes", stdin=_TTY("wipe\n"))
        self.assertEqual(code, 0, out)
        self.assert_originals_alive()


class PlanTest(unittest.TestCase):
    def test_formatting(self):
        self.assertEqual(wipe._fmt(0), "0.0 KB")
        self.assertEqual(wipe._fmt(2048), "2.0 MB")
        self.assertEqual(wipe._fmt(3 * 1024 * 1024), "3.0 GB")

    def test_source_above_home_protects_home(self):
        with tempfile.TemporaryDirectory() as t:
            roots = wipe.source_roots({"sources": [str(Path(t))]})
        self.assertIn(os.path.realpath(t), roots)


if __name__ == "__main__":
    unittest.main()
