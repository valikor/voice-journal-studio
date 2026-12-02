"""T-008: the playback clip index (vjs/audio.py) and `wipe --recording` using it (vjs/wipe.py).

Run:  python3 -m unittest tests.test_clip_index -v     (plain unittest; pytest is not installed)

ffmpeg is never run: subprocess.run is patched, and the fake "ffmpeg" only writes the output file it is given.
Everything happens in a temp directory: the clip cache and the data directory are redirected there before any
test calls clip(), and no real audio is created or read.
"""
import atexit
import hashlib
import io
import multiprocessing
import os
import shutil
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

# vjs.config creates the checkout's data/ when imported; redirect it to a temp dir first so importing this module
# never touches the checkout. The module-level directory is switched again per test in setUp.
_boot = tempfile.mkdtemp(prefix="vjs-clip-index-")
atexit.register(shutil.rmtree, _boot, True)
import vjs.config as _config  # noqa: E402

_config.DATA = Path(_boot)
_config.DATA.mkdir(exist_ok=True)
from vjs import audio, cli, db, wipe  # noqa: E402


def setUpModule():
    """Names below look up AUDIO_MODULE.CLIP_INDEX when they run; if a module imported before this one took the
    vjs.config module slot, that name is missing and clip() would write the index into data/clips of the checkout."""
    if not hasattr(audio, "CLIP_INDEX"):
        raise unittest.SkipTest("vjs.audio was imported before vjs.config could be redirected (another test module's "
                                "import left its own vjs.config in sys.modules): not running here would touch data/")


def _append_lines(index, worker, n):
    """Child process (spawn: a fresh interpreter, no patched module): append n well-formed lines through the same
    writer clip() uses, pointed at `index` by the CLIP_INDEX name clip() looks up when it runs."""
    from pathlib import Path
    from vjs import audio as a
    a.CLIP_INDEX = Path(index)
    for i in range(n):
        a._index_clip(hashlib.sha1(f"{worker}{i}".encode()).hexdigest()[:20], f"/{worker}/{i}.m4a")


class _TTY(io.StringIO):
    def isatty(self):
        return True


class _Pipe(io.StringIO):
    def isatty(self):
        return False


def _sha(s):
    return hashlib.sha1(s.encode()).hexdigest()[:20]


class _Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name).resolve()
        self.data = self.root / "data"
        self.src = self.root / "recordings"
        for d in (self.data, self.src):
            d.mkdir(parents=True)
        self.clips = self.data / "clips"
        self.clips.mkdir()
        self.orig_a = self.src / "memo-a.m4a"
        self.orig_b = self.src / "memo-b.m4a"
        self.orig_a.write_bytes(b"original-a" * 50)
        self.orig_b.write_bytes(b"original-b" * 50)
        self.cfg = {"sources": [str(self.src)]}
        self.patches = [
            mock.patch.object(audio, "CLIP_CACHE", self.clips),
            mock.patch.object(audio, "CLIP_INDEX", self.clips / "index.tsv"),
            mock.patch.object(wipe, "CFG", self.cfg),
            mock.patch.object(wipe, "DATA", self.data),
            mock.patch.object(wipe, "DB_PATH", self.data / "studio.db"),
        ]
        for p in self.patches:
            p.start()
        self.ffmpeg_patchers = []

    def tearDown(self):
        for p in self.patches:
            p.stop()
        for p in self.ffmpeg_patchers:  # a make_clip that raised mid-way could leave the fake ffmpeg in place
            if getattr(p, "is_started", False):
                p.stop()
        self.tmp.cleanup()

    # ------------------------------------------------------------------ helpers
    @staticmethod
    def _fake_ffmpeg(args, **kw):
        """Stand-in for subprocess.run: write the output file the command names (the last argument)."""
        Path(args[-1]).write_bytes(b"fake-clip-bytes")
        return mock.Mock(returncode=0, stderr="", stdout="")

    def ffmpeg(self):
        """Patcher for audio's subprocess.run (the fake ffmpeg). Used only in short `with` blocks; an assertion made
        inside one that fails would leave the fake in place for every later test."""
        return mock.patch.object(audio.subprocess, "run", side_effect=self._fake_ffmpeg)

    def make_clip(self, path, start=0.0, end=1.0, fmt="m4a"):
        patcher = self.ffmpeg()
        self.ffmpeg_patchers.append(patcher)
        with patcher as run:
            out = audio.clip(path, start, end, fmt=fmt)
        return out, run

    def index_lines(self):
        p = self.clips / "index.tsv"
        return p.read_text(encoding="utf-8").splitlines() if p.exists() else []

    def seed_clip(self, key, src_text, body=b"clip"):
        """A clip file plus its index line, as if clip() had made it for a recording at src_text."""
        (self.clips / f"{key}.m4a").write_bytes(body)
        with open(self.clips / "index.tsv", "a", encoding="utf-8") as fh:
            fh.write(f"{key}\t{src_text}\n")

    def make_db(self):
        c = sqlite3.connect(self.data / "studio.db")
        c.executescript(db.SCHEMA)
        db._migrate(c)
        c.execute("INSERT INTO recordings(id, path, filename) VALUES('recA', ?, 'memo-a.m4a')", (str(self.orig_a),))
        c.execute("INSERT INTO recordings(id, path, filename) VALUES('recB', ?, 'memo-b.m4a')", (str(self.orig_b),))
        c.execute("INSERT INTO segments(id, rec_id, idx, start, end, text) VALUES(1, 'recA', 0, 0, 1, 'hi')")
        c.execute("INSERT INTO segments(id, rec_id, idx, start, end, text) VALUES(2, 'recB', 0, 0, 1, 'yo')")
        c.commit()
        c.close()

    def run_cli(self, *argv, stdin=None):
        out = io.StringIO()
        with mock.patch.object(sys, "stdin", stdin if stdin is not None else _Pipe()), \
                mock.patch.object(sys, "stdout", out):
            try:
                code = cli.main(list(argv))
            except SystemExit as e:
                code = e.code if isinstance(e.code, int) else 2
        return code, out.getvalue()


class ClipIndexTest(_Base):
    """vjs/audio.py clip(): one index line when it cuts a clip, none when it reuses one."""

    def test_first_clip_writes_exactly_one_index_line(self):
        out, run = self.make_clip(self.orig_a, 1.0, 2.0)
        self.assertTrue(out.exists())
        self.assertEqual(out.read_bytes(), b"fake-clip-bytes")
        self.assertEqual(len(run.call_args_list), 1)
        self.assertEqual(self.index_lines(), [f"{out.stem}\t{self.orig_a}"])
        self.assertEqual(out.stem, _sha(f"{self.orig_a}|1.00|2.00|m4a"))  # the key is still the hash
        self.assertIn("ffmpeg", run.call_args_list[0].args[0][0])

    def test_reuse_writes_no_new_line(self):
        first, run1 = self.make_clip(self.orig_a, 1.0, 2.0)
        second, run2 = self.make_clip(self.orig_a, 1.0, 2.0)
        self.assertEqual(len(run1.call_args_list), 1)
        self.assertEqual(second, first)
        self.assertEqual(len(run2.call_args_list), 0, "ffmpeg should not run again for an existing clip")
        self.assertEqual(len(self.index_lines()), 1)

    def test_each_distinct_clip_appends_one_line(self):
        a, _ = self.make_clip(self.orig_a, 0.0, 1.0)
        b, _ = self.make_clip(self.orig_b, 0.0, 1.0)
        c, _ = self.make_clip(self.orig_a, 0.0, 1.0, fmt="wav")
        lines = self.index_lines()
        self.assertEqual(len(lines), 3)
        self.assertEqual(sorted(lines), sorted([f"{a.stem}\t{self.orig_a}", f"{b.stem}\t{self.orig_b}",
                                                f"{c.stem}\t{self.orig_a}"]))
        self.assertTrue((self.clips / f"{c.stem}.wav").exists())

    def test_concurrent_writers_append_whole_lines(self):
        # the index line is written with one O_APPEND write() per line, so two processes cannot interleave
        ctx = multiprocessing.get_context("spawn")
        procs = [ctx.Process(target=_append_lines, args=(str(self.clips / "index.tsv"), f"p{i}", 25))
                 for i in range(4)]
        for pr in procs:
            pr.start()
        for pr in procs:
            pr.join(60)
        self.assertEqual([pr.exitcode for pr in procs], [0, 0, 0, 0])
        lines = self.index_lines()
        self.assertEqual(len(lines), 100)  # 4 processes x 25 lines: none lost, none merged
        self.assertEqual(sorted(lines), sorted(f"{_sha(f'{w}{n}')}\t/{w}/{n}.m4a" for w in ("p0", "p1", "p2", "p3")
                                              for n in range(25)))
        self.assertTrue(all(len(l.split("\t")[0]) == 20 for l in lines))

    def test_no_line_when_ffmpeg_makes_no_file(self):
        with mock.patch.object(audio.subprocess, "run", return_value=mock.Mock(returncode=1, stderr="boom")):
            out = audio.clip(self.orig_a, 0, 1)
        self.assertFalse(out.exists())
        self.assertEqual(self.index_lines(), [])

    def test_index_failure_does_not_break_playback(self):
        with mock.patch.object(audio, "_index_clip", side_effect=OSError("disk full")), self.ffmpeg():
            out = audio.clip(self.orig_a, 0, 1)
        self.assertTrue(out.exists())


class WipeRecordingClipsTest(_Base):
    """`wipe --recording A` deletes A's indexed clips, keeps B's, the legacy ones and the originals."""

    def setUp(self):
        super().setUp()
        self.make_db()
        # clips made by this version (indexed): two for A, one for B
        self.a1, _ = self.make_clip(self.orig_a, 0.0, 1.0)
        self.a2, _ = self.make_clip(self.orig_a, 1.0, 2.0, fmt="wav")
        self.b1, _ = self.make_clip(self.orig_b, 0.0, 1.0)
        # a legacy clip (made before the index existed) and one for a recording no longer in the database
        self.legacy = self.clips / f"{_sha('/old/legacy.m4a|0.00|1.00|m4a')}.m4a"
        self.legacy.write_bytes(b"legacy")
        self.gone = self.clips / f"{_sha('/old/gone.m4a|0.00|1.00|m4a')}.m4a"
        self.gone.write_bytes(b"gone")
        with open(self.clips / "index.tsv", "a", encoding="utf-8") as fh:
            fh.write(f"{self.gone.stem}\t/old/gone.m4a\n")

    def wipe_a(self, yes=False):
        return self.run_cli("wipe", "--recording", "recA", *(["--yes"] if yes else []), stdin=_TTY("wipe\n"))

    def test_dry_run_lists_a_clips_and_deletes_nothing(self):
        code, out = self.wipe_a()
        self.assertEqual(code, 0, out)
        self.assertIn(str(self.a1), out)
        self.assertIn(str(self.a2), out)
        self.assertIn("cached playback clips deleted by this run: 2", out)
        # a1, a2, b1 and gone.m4a have a live index line; legacy.m4a was made before the index and cannot be matched
        self.assertIn("left alone: 1 cached playback clip(s) have no entry", out)
        self.assertIn("`wipe --all` removes them", out)
        for f in (self.a1, self.a2, self.b1, self.legacy, self.gone):
            self.assertTrue(f.exists(), f"{f} deleted by a dry run")
        self.assertEqual(len(self.index_lines()), 4)  # a1, a2, b1 and gone.m4a

    def test_yes_removes_only_a_clips(self):
        code, out = self.wipe_a(yes=True)
        self.assertEqual(code, 0, out)
        self.assertIn("wipe: done.", out)
        self.assertIn("removed 2 cached playback clip(s)", out)
        self.assertFalse(self.a1.exists())
        self.assertFalse(self.a2.exists())
        self.assertTrue(self.b1.exists(), "another recording's clip was deleted")
        self.assertTrue(self.legacy.exists(), "a legacy clip cannot be matched, so it must stay")
        self.assertTrue(self.gone.exists())
        self.assertTrue(self.orig_a.exists() and self.orig_b.exists())
        self.assertEqual(self.orig_a.read_bytes(), b"original-a" * 50)
        # the index keeps only B's line: A's two lines (the .m4a and the .wav) are gone, formatting untouched
        self.assertEqual([l for l in self.index_lines() if l.startswith(f"{self.b1.stem}\t")],
                         [f"{self.b1.stem}\t{self.orig_b}"])

    def test_after_wipe_a_the_same_clip_can_be_readded_and_indexed(self):
        self.wipe_a(yes=True)
        again, run = self.make_clip(self.orig_a, 0.0, 1.0)
        self.assertEqual(len(run.call_args_list), 1)
        self.assertIn(f"{again.stem}\t{self.orig_a}", self.index_lines())
        self.assertIn(f"{self.b1.stem}\t{self.orig_b}", self.index_lines())

    def test_wipe_b_keeps_a_clips(self):
        code, out = self.run_cli("wipe", "--recording", "recB", "--yes", stdin=_TTY("wipe\n"))
        self.assertEqual(code, 0, out)
        self.assertFalse(self.b1.exists())
        self.assertTrue(self.a1.exists() and self.a2.exists())

    def test_a_moved_recording_is_matched_through_its_previous_path(self):
        # clips were cut when the file was at another path; the recording row now points at the new one
        new_path = self.src / "renamed.m4a"
        self.orig_a.rename(new_path)
        c = sqlite3.connect(self.data / "studio.db")
        c.execute("INSERT INTO recording_moves(rec_id, from_path, to_path) VALUES('recA', ?, ?)",
                  (str(self.orig_a), str(new_path)))
        c.execute("UPDATE recordings SET path=? WHERE id='recA'", (str(new_path),))
        c.commit()
        c.close()
        code, out = self.wipe_a(yes=True)
        self.assertEqual(code, 0, out)
        self.assertFalse(self.a1.exists())
        self.assertFalse(self.a2.exists())
        self.assertTrue(self.b1.exists())
        self.assertTrue(new_path.exists())

    def test_hostile_index_lines_are_ignored(self):
        outside = self.root / "outside.txt"
        outside.write_bytes(b"must survive")
        target = self.src / "keep.txt"
        target.write_bytes(b"under sources")
        # "../x": a key with a separator; an absolute path as the key; a key naming a symlink out of data/clips;
        # and ordinary lines whose source text is hostile but whose keys are fine.
        link = self.clips / f"{_sha('link|0.00|1.00|m4a')}.m4a"
        link.symlink_to(outside)
        with open(self.clips / "index.tsv", "a", encoding="utf-8") as fh:
            fh.write(f"../x\t{self.orig_a}\n")
            fh.write(f"{outside}\t{self.orig_a}\n")
            fh.write(f"{link.stem}\t{self.orig_a}\n")
            fh.write(f".\t{self.orig_a}\n")
            fh.write(f"..\t{self.orig_a}\n")
            fh.write(f"{_sha('y|0.00|1.00|m4a')}\t../../../etc/passwd\n")
            fh.write(f"{_sha('z|0.00|1.00|m4a')}\t{self.src / '..' / 'recordings' / 'memo-a.m4a'}\n")
        code, out = self.wipe_a(yes=True)
        self.assertEqual(code, 0, out)
        self.assertTrue(outside.exists(), "a path outside data/clips was deleted")
        self.assertTrue(link.is_symlink(), "a symlink was followed")
        self.assertTrue(target.exists())
        self.assertTrue(self.orig_a.exists() and self.orig_b.exists())
        self.assertIn(f"../x\t{self.orig_a}", self.index_lines(), "an unknown line must be left as it was")
        self.assertIn(f"{link.stem}\t{self.orig_a}", self.index_lines())
        # the two well-formed-but-wrong-source lines are for clips that do not exist: they stay unclaimed
        self.assertTrue(any(l.endswith("\t../../../etc/passwd") for l in self.index_lines()))
        self.assertTrue(os.path.exists(self.clips / ".."), "a parent directory was removed")
        for line in ("../x", f"{link.stem}", "..", "."):
            self.assertTrue(any(l.startswith(line + "\t") for l in self.index_lines()), f"line {line!r} was dropped")

    def test_recording_without_clips_says_so(self):
        (self.data / "clips" / "index.tsv").write_text("", encoding="utf-8")
        for f in (self.a1, self.a2, self.b1, self.legacy, self.gone):
            f.unlink()
        code, out = self.wipe_a()
        self.assertEqual(code, 0, out)
        self.assertIn("cached playback clips deleted by this run: 0", out)
        self.assertIn("left alone: no clip without a data/clips/index.tsv entry", out)

    def test_stale_index_line_for_a_deleted_clip_is_not_listed(self):
        self.b1.unlink()  # e.g. removed by `vjs clean`
        code, out = self.wipe_a()
        self.assertEqual(code, 0, out)
        self.assertIn(str(self.a1), out)
        self.assertNotIn(str(self.b1), out)


if __name__ == "__main__":
    unittest.main()
