"""`./vjs.sh wipe` — delete what the app DERIVED from recordings, never the recordings themselves.

  ./vjs.sh wipe                         dry run: what --all would delete (paths, sizes, totals)
  ./vjs.sh wipe --yes                   delete it (asks you to type the word "wipe" first)
  ./vjs.sh wipe --recording <id>        dry run for ONE recording: its rows + voiceprint / cached audio
  ./vjs.sh wipe --recording <id> --yes  delete those (same prompt)

Defaults are the privacy defaults: a dry run unless --yes, and the scope that removes everything this app
made unless you name one recording. Paths come from the code that writes them (vjs/config.py DATA,
vjs/db.py, and the same relative names as vjs/audio.py, vjs/voice.py, vjs/publish.py, vjs/ft_whisper.py,
vjs/asr.py, vjs/server.py, vjs/audit.py, vjs/spotcheck.py, vjs/pipeline.py, vjs/clean.py).

Safety rules (all enforced, also under --yes):
  * never delete anything inside the configured `sources` folders (nor ~ when it lies inside a source);
  * refuse the whole run if any target resolves outside the project data directory
    (symlinks are resolved; a target that is itself a symlink is refused, not followed);
  * only the project data directory itself is ever removed as a whole — never its parent or an ancestor;
  * `--yes` needs the word "wipe" typed at a prompt, unless stdin is not a TTY and --force is given.
"""
import os
import shutil
import sqlite3
import sys
from pathlib import Path

from . import db
from .config import CFG, DATA

DB_PATH = db.DB_PATH  # honours VJS_DB, like the rest of the app
DB_SIDECARS = ("-wal", "-shm", "-journal")  # SQLite's own files next to the database

# What the app writes under the project data directory (vjs/config.py DATA), with the module that writes it.
LAYOUT = {
    "clips": "vjs/audio.py — playback clip cache (hash-named)",
    "wav": "vjs/audio.py — 16 kHz cache while a recording is processed",
    "emb": "vjs/voice.py — voiceprints, one .npz per recording",
    "exports": "vjs/publish.py, vjs/autopolish.py, vjs/compare.py — export files",
    "ft": "vjs/ft_whisper.py — fine-tuning data, LoRA adapter, held-out outputs",
    "whisper-server.log": "vjs/asr.py — whisper-server's log",
    "pipeline.log": "vjs/server.py — the pipeline's log",
    "audit_state.json": "vjs/audit.py — run state",
    "spotcheck.tsv": "vjs/spotcheck.py — listening verdicts",
    "pipeline.lock": "vjs/pipeline.py — run lock",
    "studio.db": "vjs/db.py — the database (recordings, segments, moments, log)",
}
# --all deletes the whole project data directory: every entry above is derived, so no name list is needed.
# "" = the data directory itself; other entries would be paths relative to it, re-validated at run time.
ALL_TARGETS = ("",)
CONFIRM_WORD = "wipe"


def data_root():
    """The project data directory (vjs/config.py DATA), as the module has it now."""
    return os.path.realpath(os.path.abspath(str(DATA)))


# Tables with a `rec_id` column pointing at recordings(id); asked from the live schema, so a table added
# later is covered as long as it keeps the column.
SCOPED_TABLES = ("recordings", "segments", "moments", "recording_summary", "recording_label", "recording_moves")


class Refused(Exception):
    """A target is not safe to touch. Nothing is deleted."""


# --------------------------------------------------------------------------- paths
def _expand(p):
    return os.path.expanduser(str(p))


def source_roots(cfg=None):
    """The configured `sources` folders, fully resolved. Nothing in or under them is ever deleted."""
    roots = set()
    for s in (cfg or CFG).get("sources") or []:
        p = _expand(s).strip()
        if p:
            try:
                roots.add(os.path.realpath(os.path.abspath(p)))
            except OSError:
                pass
    home = os.path.realpath(os.path.expanduser("~"))
    for r in list(roots):  # a source at or above ~ protects all of ~
        if _inside(home, r):
            roots.add(home)
    return roots


def _inside(path, root):
    p, r = os.path.realpath(path), os.path.realpath(root)
    return p == r or p.startswith(r.rstrip(os.sep) + os.sep)


def _check_target(raw, sources, root):
    """Resolve one target and enforce the safety rules. Returns the resolved path."""
    if os.path.islink(_expand(raw)):
        raise Refused(f"{raw} is a symlink — refusing to follow it")
    p = os.path.realpath(os.path.abspath(_expand(raw)))
    for s in sources:
        if _inside(p, s) or _inside(s, p):
            raise Refused(f"{raw} is inside (or contains) the recordings folder {s} — refusing to run")
    if not _inside(p, root):
        raise Refused(f"{raw} resolves outside the data directory {root} ({p}) — refusing to run")
    home = os.path.realpath(os.path.expanduser("~"))
    if p in (os.path.realpath(os.sep), home) or os.path.dirname(p) == p:
        raise Refused(f"{raw} resolves to {p} — refusing to run")
    return p


def _size_kb(path):
    try:
        if os.path.isfile(path):
            return os.path.getsize(path) / 1024.0
        total = 0
        for d, _, files in os.walk(path, followlinks=False):  # never count through symlinks it might contain
            for f in files:
                fp = os.path.join(d, f)
                try:
                    if not os.path.islink(fp):
                        total += os.path.getsize(fp)
                except OSError:
                    pass
        return total / 1024.0
    except OSError:
        return 0.0


def _fmt(kb):
    if kb >= 1024 * 1024:
        return f"{kb / 1024 / 1024:.1f} GB"
    if kb >= 1024:
        return f"{kb / 1024:.1f} MB"
    return f"{kb:.1f} KB"


# --------------------------------------------------------------------------- database (read-only)
def _query(sql, args=()):
    """Read-only query that does not create the database if it does not exist yet. An empty database (a size-0
    file from an interrupted first run) is read as if it did not exist — opening it would write the schema."""
    dbp = _expand(str(DB_PATH))
    if not os.path.exists(dbp) or os.path.getsize(dbp) == 0:
        return []
    c = sqlite3.connect(f"file:{dbp}?mode=ro", uri=True, timeout=30)
    try:
        c.row_factory = sqlite3.Row
        return [dict(r) for r in c.execute(sql, args).fetchall()]
    finally:
        c.close()


def _tables():
    return [r["name"] for r in _query("SELECT name FROM sqlite_master WHERE type='table'")]


def _has_col(table, col="rec_id"):
    return col in {r["name"] for r in _query(f"PRAGMA table_info({table})")}


def scoped_tables():
    return [t for t in _tables() if t in SCOPED_TABLES and (t == "recordings" or _has_col(t))]


def count_recording(rec_id):
    """Rows that belong to one recording."""
    return {t: _query(f"SELECT count(*) c FROM {t} WHERE {'id' if t == 'recordings' else 'rec_id'}=?", (rec_id,))[0]["c"]
            for t in scoped_tables()}


def count_all():
    out = {}
    for t in _tables():
        try:
            out[t] = _query(f"SELECT count(*) c FROM {t}")[0]["c"]
        except sqlite3.Error:
            pass
    return out


def recording_exists(rec_id):
    return bool(_query("SELECT 1 FROM recordings WHERE id=?", (rec_id,)))


def _check_db(db_path, sources, root):
    """The database is always deleted by --all, wherever it lives (VJS_DB); --recording only reads it.
    The one place it may never be is inside a recordings folder."""
    p = os.path.realpath(os.path.abspath(_expand(str(db_path))))
    if os.path.islink(_expand(str(db_path))):
        raise Refused(f"{db_path} is a symlink — refusing to follow it")
    for s in sources:
        if _inside(p, s) or _inside(s, p):
            raise Refused(f"the database {p} is inside (or contains) the recordings folder {s} — refusing to run")
    return p


# --------------------------------------------------------------------------- plans
def plan_all(cfg=None):
    sources, root = source_roots(cfg), data_root()
    db = _check_db(DB_PATH, sources, root)  # first: a database inside a recording folder refuses the whole run
    db_in_data = _inside(db, root)          # normally yes: data/studio.db is inside the directory that goes
    targets, seen = [], set()
    for rel in ALL_TARGETS:
        raw = os.path.join(root, rel) if rel else root
        p = _check_target(raw, sources, root)
        if p not in seen:
            seen.add(p)
            targets.append({"path": p, "exists": os.path.exists(p), "kb": _size_kb(p)})
    if not db_in_data and os.path.exists(db):  # a VJS_DB database elsewhere is still the app's own file
        targets.append({"path": db, "exists": True, "kb": _size_kb(db)})
    parts = _parts(root) if os.path.isdir(root) else []
    rows = count_all()  # read last: a read can extend the database's WAL after the sizes above were taken
    return {"scope": "all", "targets": targets, "sources": sorted(sources), "root": root, "parts": parts,
            "db_rows": rows, "db": db, "clip_count": _clip_count(), "db_in_data": db_in_data}


def _parts(root):
    """The derived categories found under the data directory, with their sizes (for the dry run)."""
    out, seen = [], set()
    for name in LAYOUT:
        for p in sorted(str(x) for x in Path(root).glob(name)):
            if p not in seen:
                seen.add(p)
                out.append({"name": os.path.relpath(p, root), "kb": _size_kb(p)})
    for p in sorted(Path(root).glob("studio_backup_*.db")):  # vjs/clean.py's database backups
        if str(p) not in seen:
            seen.add(str(p))
            out.append({"name": os.path.relpath(p, root), "kb": _size_kb(p)})
    if not out:  # an unexpected name at the top level: still derived, still goes
        for p in sorted(Path(root).iterdir()):
            if str(p) not in seen:
                out.append({"name": os.path.relpath(p, root) + " (not in the known layout)", "kb": _size_kb(p)})
    return out


def plan_recording(rec_id, cfg=None):
    """One recording's database rows and the files derived from it. The original file is never a target."""
    sources, root = source_roots(cfg), data_root()
    if not rec_id or not str(rec_id).strip():
        raise Refused("--recording needs an id")
    rec_id = str(rec_id).strip()
    if not recording_exists(rec_id):
        raise Refused(f"no recording {rec_id!r} in the database")
    rec = _query("SELECT id, filename, status FROM recordings WHERE id=?", (rec_id,))[0]
    targets = []
    for raw in (os.path.join(data_root(), "emb", f"{rec_id}.npz"), os.path.join(data_root(), "wav", f"{rec_id}.wav")):
        p = _check_target(raw, sources, root)
        if os.path.exists(p):
            targets.append({"path": p, "exists": True, "kb": _size_kb(p)})
    return {"scope": "recording", "rec_id": rec_id, "recording": rec, "targets": targets, "sources": sorted(sources),
            "root": root, "db": _check_db(DB_PATH, sources, root),
            "db_rows": count_recording(rec_id), "clip_count": _clip_count()}


def _clip_count():
    d = os.path.join(data_root(), "clips")
    try:
        return sum(1 for f in os.listdir(d) if os.path.isfile(os.path.join(d, f)))
    except OSError:
        return 0


# --------------------------------------------------------------------------- printing
def _categories(plan):
    covers = ("database (studio.db + WAL/SHM), playback clips, 16 kHz cache, voiceprints, exports, trained "
              "models (data/ft), logs and run state")
    if plan["scope"] != "all":
        return "this recording's rows and voiceprint / cached audio"
    if not plan.get("db_in_data", True) and plan.get("db"):
        covers += f"; the database is outside it and is removed as well ({plan['db']})"
    return covers


def _parts_lines(plan, out):
    parts = plan.get("parts") or []
    if not parts:
        return
    print("in it, by category:", file=out)
    for part in parts:
        print(f"  {_fmt(part['kb']):>9}  {part['name']}", file=out)


def _show(plan, out):
    print("wipe: dry run — nothing will be deleted", file=out)
    print("scope: " + (f"one recording ({plan['rec_id']}) — {plan['recording'].get('filename', '')}".rstrip()
                       if plan["scope"] == "recording" else "everything this app derived from your recordings"), file=out)
    print(f"data directory: {plan['root']}", file=out)
    if plan["db_rows"]:
        print("database rows to delete: " + ", ".join(f"{k} {v}" for k, v in plan["db_rows"].items()), file=out)
    else:
        print("database rows to delete: none", file=out)
    total = 0.0
    if plan["targets"]:
        print("files/folders:", file=out)
        for t in plan["targets"]:
            if t["exists"]:
                total += t["kb"]
            print(f"  {_fmt(t['kb']):>9}  {t['path']}" + ("" if t["exists"] else "  (absent)"), file=out)
    else:
        print("files/folders: none", file=out)
    print(f"  {_fmt(total):>9}  total", file=out)
    if plan["scope"] == "all":
        _parts_lines(plan, out)
    print("covers: " + _categories(plan), file=out)
    if plan["scope"] == "recording":
        print(f"left alone: the {plan['clip_count']} cached playback clip(s) — their names are hashes of the source path "
              "and times, so they cannot be matched to one recording; `wipe --all` removes them", file=out)
    print("never touched: the original recordings themselves, in " +
          (", ".join(plan["sources"]) or "(no sources configured)"), file=out)


# --------------------------------------------------------------------------- deletion
def _delete_db(rec_id=None):
    """--all removes the database file and its WAL/SHM; a recording removes only its rows."""
    if not os.path.exists(_expand(str(DB_PATH))):
        return {}
    if rec_id is None:
        n = 0
        for suf in ("",) + DB_SIDECARS:
            p = _expand(str(DB_PATH)) + suf
            if os.path.exists(p):
                os.remove(p)
                n += 1
        return {"database files": n}
    counts = {}
    c = sqlite3.connect(_expand(str(DB_PATH)), timeout=30)
    try:
        c.execute("PRAGMA foreign_keys=ON")
        tables = [r[0] for r in c.execute("SELECT name FROM sqlite_master WHERE type='table'")]
        seg_ids = [r[0] for r in c.execute("SELECT id FROM segments WHERE rec_id=?", (rec_id,))] if "segments" in tables else []
        mom_ids = [r[0] for r in c.execute("SELECT id FROM moments WHERE rec_id=?", (rec_id,))] if "moments" in tables else []

        def in_sql(ids):
            return "(" + ",".join("?" for _ in ids) + ")"

        # (table, where, args) in an order that respects foreign keys: children before parents.
        # used_* / spot_checks point at segments; moment_lines and edits point at segments or moments.
        steps = []
        for t in ("usage_flags", "usage_checked", "spot_checks", "moment_lines", "edits"):
            if t not in tables:
                continue
            for col, ids in (("seg_id", seg_ids), ("moment_id", mom_ids)):
                if not ids:
                    continue
                cols = {r[1] for r in c.execute(f"PRAGMA table_info({t})")}
                if col in cols:  # only where that column exists (edits has both, usage_flags only seg_id)
                    steps.append((t, f"{col} IN " + in_sql(ids), ids))
        for t in scoped_tables():
            if t != "recordings":
                steps.append((t, "rec_id=?", [rec_id]))
        steps.append(("recordings", "id=?", [rec_id]))
        for t, where, args in steps:
            try:
                n = c.execute(f"DELETE FROM {t} WHERE {where}", args).rowcount or 0
            except sqlite3.Error as e:
                raise RuntimeError(f"could not delete from {t}: {e} — database left as it was") from e
            if n:
                counts[t] = counts.get(t, 0) + n
        c.commit()
    except Exception:
        c.rollback()
        raise
    finally:
        c.close()
    return counts


def _checked(plan, path):
    """Re-validate one plan target at delete time: the database by its own rule, everything else as a data target."""
    if plan.get("db") and os.path.realpath(os.path.abspath(_expand(path))) == plan["db"]:
        return _check_db(path, plan["sources"], plan["root"])
    return _check_target(path, plan["sources"], plan["root"])


def apply(plan):
    """Run a plan. Re-checks every target first and raises Refused before deleting anything."""
    checked = {}  # resolved path -> as-written path; a repeated target is listed once
    for t in plan["targets"]:
        checked.setdefault(_checked(plan, t["path"]), t["path"])
    if plan.get("db"):
        _check_db(plan["db"], plan["sources"], plan["root"])
    removed_files = []
    if plan["scope"] == "all":
        for p in checked:
            if os.path.isdir(p) and not os.path.islink(p):
                shutil.rmtree(p)
                removed_files.append(p)
        removed_db = _delete_db()
    else:
        removed_db = _delete_db(rec_id=plan["rec_id"])
        for p in checked:
            if os.path.exists(p):
                os.remove(p)
                removed_files.append(p)
    return {"removed_files": removed_files, "removed_db": removed_db}


# --------------------------------------------------------------------------- entry point
def confirm(stdin=None, out=None):
    """The word "wipe" typed at a prompt. Anything else (or EOF / Ctrl-C) cancels."""
    stdin, out = stdin or sys.stdin, out or sys.stdout
    print(f"Type '{CONFIRM_WORD}' to delete this for good (anything else cancels): ", end="", file=out, flush=True)
    try:
        return stdin.readline().strip() == CONFIRM_WORD
    except (EOFError, KeyboardInterrupt):
        return False


def run(scope="all", rec_id=None, yes=False, force=False, stdin=None, stdout=None, cfg=None):
    """CLI entry point. Returns (exit_code, summary). Nothing is deleted unless yes."""
    out = stdout or sys.stdout
    try:
        plan = plan_recording(rec_id, cfg) if scope == "recording" else plan_all(cfg)
    except Refused as e:
        print(f"wipe: refused — {e}", file=out)
        print("wipe: nothing was deleted", file=out)
        return 2, {"refused": str(e)}
    if not yes:
        _show(plan, out)
        print("nothing was deleted. Re-run with --yes to delete (you will type 'wipe' to confirm).", file=out)
        return 0, {"dry_run": True}
    stdin = stdin or sys.stdin
    if not getattr(stdin, "isatty", lambda: False)():
        if not force:
            print("wipe: refused — --yes needs the word 'wipe' typed at a prompt, but stdin is not a terminal; "
                  "add --force if this is an unattended run", file=out)
            print("wipe: nothing was deleted", file=out)
            return 2, {"refused": "stdin is not a TTY (--force not given)"}
    elif not confirm(stdin, out):
        print("wipe: cancelled — nothing was deleted", file=out)
        return 1, {"cancelled": True}
    try:
        res = apply(plan)
    except Refused as e:
        print(f"wipe: refused — {e}", file=out)
        print("wipe: nothing was deleted", file=out)
        return 2, {"refused": str(e)}
    print("wipe: done.", file=out)
    if plan["scope"] == "all":
        print(f"  removed: {plan['root']} — database files: {res['removed_db'].get('database files', 0)}", file=out)
        for part in plan.get("parts") or []:
            print(f"    {_fmt(part['kb']):>9}  {part['name']}  (removed)", file=out)
        for p in res["removed_files"]:
            if os.path.dirname(p) != plan["root"]:  # a database kept outside the data directory
                print(f"    {p}  (removed)", file=out)
        if os.path.exists(plan["root"]):
            print(f"  WARNING: {plan['root']} still exists (something still running?) — check and remove it", file=out)
        else:
            print(f"  removed: {_fmt(plan['targets'][0]['kb'])} in total", file=out)
    else:
        print(f"  removed rows of recording {plan['rec_id']}: "
              + (", ".join(f"{k} {v}" for k, v in res["removed_db"].items()) or "none"), file=out)
        for p in res["removed_files"]:
            print(f"  removed: {p}", file=out)
        if not res["removed_files"]:
            print("  (no per-recording files: it had no voiceprint or cached audio)", file=out)
    print("  kept: the original recordings, in " + (", ".join(plan["sources"]) or "(no sources configured)"), file=out)
    return 0, res
