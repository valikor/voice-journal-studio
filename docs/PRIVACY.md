# Privacy model

The recordings are of children. Treat the whole tool as a privacy product.

1. **Local only.** Whisper, the LLM and the review app run on your Mac. The code makes no network calls except to `localhost`.
2. **Names live in `config.local.json`** (gitignored), never in code. `name_groups` lists every spelling of a person so ASR is biased towards them and checks treat them as one.
3. **Sensitive screening.** A local LLM pass flags cards that mention health, school, location or other private detail so they are not published by default.
4. **Published site, defence in depth** (what we run, adapt to taste): every page `noindex` + `robots.txt` deny-all; gated pages carry no link-preview metadata; no `og:image`; audio is family-tier only (a post-build gate fails the build otherwise); unlisted public pages use unguessable tokens with no index page.
5. **Release gate.** `scripts/pii_gate.py <dir> --deny your-denylist.json` fails on home paths, emails, phone numbers, IPs, key patterns and any word on *your private* denylist. Run it before every release; keep the denylist out of the repo.
6. **No history.** Publish from a fresh tree (`git init`), never from a repo whose history ever held `data/`, exports or names.

## Deleting your data

`./vjs.sh wipe` deletes what the app made *from* the recordings, never the recordings. One recording can stay in your library while everything derived from it goes.

| Command | What it does |
|---|---|
| `./vjs.sh wipe` | **Dry run (the default):** lists everything `--all` would remove — paths, sizes, row counts, a total. Deletes nothing. |
| `./vjs.sh wipe --yes` | Deletes all of it. You must type the word `wipe` at the prompt; anything else cancels. |
| `./vjs.sh wipe --recording <id>` | Dry run for one recording: its database rows and the files derived from it, including its cached playback clips. |
| `./vjs.sh wipe --recording <id> --yes` | Deletes those (same prompt). |

* `--all` (the default scope) removes the project's `data/` directory: the database, playback clips and their index (`data/clips/index.tsv`), the 16 kHz cache, voiceprints, exports, trained models (`data/ft`), logs and run state.
* `--recording <id>` removes that recording's rows (segments, moments and their lines, usage flags, listening verdicts, history) and its files: the voiceprint, the cached audio and its cached playback clips. The database file itself stays. The original file is never deleted.
  * Clips are matched through `data/clips/index.tsv`: every time the app cuts a playback clip it appends one line, `<clip key>` + tab + `<path of the recording file the clip was cut from>`. The recording's file path is looked up in the database (its current path and any path the file had before it was moved) and only lines naming it are matched. The dry run lists every clip it will delete; after a deletion those lines are removed from the index.
  * Clips with no line in the index were made before this version recorded it. They cannot be matched to a recording, so they are counted in the dry run and kept; `--all` removes them.
  * The index is only ever used as a list of names inside `data/clips` (`<key>.m4a` / `<key>.wav`): a line whose key is not exactly that shape (for example `../x`) is ignored, and nothing inside the configured `sources` folders is ever deleted, whatever a line says.
* Confirmation: `--yes` asks you to type `wipe`. If stdin is not a terminal (a script, CI), `--yes` refuses unless `--force` is also given.
* Safety: nothing inside the configured `sources` folders is ever deleted (and if a source folder contains the project, the run is refused). A run is refused before anything is deleted if a target resolves outside the project data directory or through a symlink. Each target is checked again immediately before deletion.
* After it finishes, `wipe` prints what was removed and confirms the original recordings were kept.

Deleting is permanent: `wipe` removes files rather than moving them to the Trash. If you want to keep a copy, copy `data/` somewhere else first.
