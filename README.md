# Vinyl Label Printer

Generates and prints sleeve labels from your Discogs collection. Each label
includes a QR code for the exact Discogs edition or its cover art, the record
label and release date, optional styles, and a track list with positions, titles,
durations, BPM, and Camelot keys.

Data sources, in order of priority:

1. **Discogs** — the master source: the record, label, catalog number,
   release date, styles, cover art (from the actual vinyl edition), and track list.
2. **Beatport** — BPM and key (tonality), the standard for electronic music.
   Consulted for every newly imported track: it's the BPM reference.
   No account or API key required.
3. **Own measurement (audio fallback)** — what Beatport doesn't have is
   searched on Bandcamp/YouTube/SoundCloud, downloaded temporarily, and
   measured locally. BPM and key each use two independent detectors.
4. **Bandcamp** — backup for missing data (cover, durations), ideal for
   underground music and small labels. No account needed.
5. **Spotify** — final fallback (cover, durations, ISRC). Optional, requires
   free credentials.

Each track's BPM **records which source it came from**, and the editor
(step 6) displays all sources side by side. A track found independently in both
Discogs and Beatport is **confirmed automatically in the database**; unmatched
fallback measurements remain for manual review in the editor.

Designed to print on a **Brother QL** with a continuous 62mm roll: monochrome
DK-22205 or black/red-on-white DK-2251.

## Which printer to buy

- **Brother QL-800** (recommended): fast, affordable, and fully supported
  by this software. The safe choice.
- **Brother QL-600 / QL-600B**: also works with this project (slower and
  slightly cheaper). If you choose it, set `PRINTER_MODEL = "QL-600"`
  in `vinyl_labels/config.py`.

Both use the same DK rolls. For this project, a **continuous white 62mm roll**
is enough: DK-22205 for monochrome or DK-2251 for black/red. Set
`PRINTER_ROLL` in `vinyl_labels/config.py` to the installed roll; each label
comes out exactly as long as needed based on the number of tracks.

> Note: these are direct thermal printers with no ink. Prints last for years but fade
> with heat, sun, and direct contact with soft PVC sleeves. Paper/polyethylene
> sleeves have no problems.

## Installation (one time only)

1. Install Python 3 if you don't have it (on Mac: `brew install python`).
2. On Mac, to make USB connection work: `brew install libusb`
3. Open Terminal in this folder and run:
   ```
   make setup
   ```
   (installs the exact versions from `uv.lock` in a project-specific environment
   and creates `.env` and `config.json` if needed)
4. Copy `.env.example` as `.env` and fill in your personal data there
   (the `make setup` above already copies it for you):
   - Your Discogs token (`DISCOGS_USER_TOKEN`)
   - (Optional) credentials for a Spotify app
     (`SPOTIFY_CLIENT_ID` / `SPOTIFY_CLIENT_SECRET`, free at
     https://developer.spotify.com/dashboard) — used for step 4, the final
     fallback: cover, durations, and ISRC that no other source has. Note:
     Spotify **no longer** provides BPM to new apps (blocked since Nov 2024);
     that's what Beatport and audio analysis are for. Beatport and
     Bandcamp don't need credentials: those steps work unconfigured.

   The `.env` file is not uploaded to git, so your tokens stay only on your
   computer. Printer hardware settings live in
   `vinyl_labels/config.py`:
   edit `PRINTER_MODEL` there if your printer isn't the QL-800.

## Usage (each time you want to generate labels)

The easiest workflow is through `make`. Every automatic command is
**incremental by default**: after `make fetch` imports records you just added
to Discogs, the following steps operate only on those new records.

```
make fetch       # import new Discogs records
make beatport    # new tracks only
make bandcamp    # new records only
make spotify     # new records only (optional)
make analyze     # missing BPMs or keys on new records only
make edit        # Review and validate BPM/key
make render      # create/update labels after every track's BPM review
make render dry=1 # preview new/updated/unchanged/blocked decisions without changes
make print       # Print pending labels
```

`make todo` runs the selected stages in order and stops at the first
operational failure. To deliberately revisit the
whole collection, add `full=1` to any command—for example `make beatport
full=1`, `make render full=1`, or `make todo full=1`. Naming a render filter is
also explicit, so `make render d=aphex` regenerates the matching record even if
it is not new.

There is also one consistent command-line front door. For example,
`python -m vinyl_labels workflow --limit 20 --pace 8`,
`python -m vinyl_labels fetch --all`, or `python -m vinyl_labels render aphex`.
Run `make check` for software tests and `make print-test` for the printer dry run.
Run `make backup` whenever you want an additional manual database snapshot.

### Label and workflow configuration

Edit `config.json` in the project root. Setup creates it from
`config.example.json`, which also supplies defaults for omitted settings.
The example explains each option and workflow stage under `_comments`.

- Set `"label_visual"` to `"discogs_qr"` to link directly to the release page,
  or `"artwork"` to print the downloaded cover.
- Set `"show_styles"` to `true` to print up to four Discogs styles for the
  release, or `false` to hide them.
- Use the `"workflow_stages"` array to select which stages `make todo` runs.
  The default runs fetch, Beatport, Bandcamp, Spotify, audio analysis, and render. Add `edit`
  to pause for review, `print-test` to preview the print job, or `print`
  to send labels after the normal printer confirmation.

The next incremental fetch fills in styles for existing releases when styles
are enabled. Run `make render` after changing label settings to update eligible
labels. If you already have a local environment, run `make setup` once to install
the QR dependency.

For one run, supply the stages on the command line. This example reviews
existing data, renders approved labels, and tests their print conversion.

```sh
make todo steps=edit,render,print-test
```

Use `python -m vinyl_labels workflow --steps edit,render,print-test` for the
same run through the CLI. With `edit` selected, click **Finish review** in
the browser to continue. Releases with unresolved BPMs stay pending.

### Separate collections for friends

Your existing collection is the default profile, `mine` (shown as **My collection**).
Its database, covers, pending labels, and printed history keep their existing paths.
Commands without `--profile` continue to use your collection.

Add a friend with their Discogs **personal access token** (not an application consumer
key). On macOS, this command prompts privately for the token and saves it in Keychain:

```sh
.venv/bin/python -m vinyl_labels profiles add alex --name "Alex" --username THEIR_DISCOGS_USERNAME
```

The token is checked against the supplied username before the profile is created.
Never replace your own `DISCOGS_USER_TOKEN` to import a friend's collection.
To use a token from `.env` instead, add a separate variable such as
`DISCOGS_ALEX_TOKEN`, then reference its **name**:

```sh
.venv/bin/python -m vinyl_labels profiles add alex --name "Alex" --username THEIR_DISCOGS_USERNAME --token-env DISCOGS_ALEX_TOKEN
```

Run every stage against that collection using `profile=alex` with Make, or
`--profile alex` **before the command** in the CLI:

```sh
make profiles                    # list collections
make todo profile=alex           # fetch → enrich → analyze → render
make edit profile=alex           # review BPM and key
make print-test profile=alex     # preview the pending print job
make print profile=alex          # print Alex's pending labels
make backup profile=alex         # snapshot only Alex's database

.venv/bin/python -m vinyl_labels --profile alex fetch
.venv/bin/python -m vinyl_labels --profile alex render
.venv/bin/python -m vinyl_labels --profile alex export
```

Each friend's data lives in `collections/<profile>/`: `collection.db`, `covers/`,
`labels_output/` (including `printed/` and `obsolete/`), `backups/`, and
`bpm_pending.csv`. Analysis, manual approvals, progress, and print history are independent,
even when you both own the same release. All collection storage is excluded from Git.
`profile.json` stores the display name, Discogs username, and credential reference;
tokens are excluded from databases, profile files, CSV exports, and database backups.
Printer settings and label templates are shared.

The editor has a **Collection** selector. Each tab uses its own collection URL, and
switching waits for pending saves; changing tabs or collections cannot redirect a
save or an existing CLI workflow. Restart the editor to discover profiles added while
it was open. A stale tab after a server restart must be reloaded before saving.

Each database is bound to its profile and, on the first fetch, to its Discogs account.
Later syncs reject another account before importing or removing records. Optionally
set `DISCOGS_USERNAME` in `.env` to check your default account even on its first fetch.
Existing databases receive an automatic backup before the profile migration.
Unknown profile IDs fail instead of falling back to your collection. Exported CSVs
include a profile ID and are rejected by other collections; legacy CSVs without that
column remain usable only with `mine`.

Replace a Keychain token with:

```sh
.venv/bin/python -m vinyl_labels profiles token alex
```

For environment credentials, update the profile's token variable in `.env`.
Keychain credentials are scoped to this project directory and profile; if you move
the project, save the token again with `profiles token`. This version imports the
token owner's collection. OAuth connections and copying analysis between collections
are future enhancements.

The same workflow is available through the package CLI:

```
python -m vinyl_labels fetch      # 1. Collection + covers from Discogs
python -m vinyl_labels beatport   # 2. BPM and key from Beatport
python -m vinyl_labels bandcamp   # 3. Missing covers/durations
python -m vinyl_labels spotify    # 4. Final optional fallback
python -m vinyl_labels analyze    # 5. Local audio analysis fallback
python -m vinyl_labels edit       # 6. Review and validate BPM/key
python -m vinyl_labels render     # 7. Create validated labels
python -m vinyl_labels print      # 8. Print pending labels
```

Notes:

- Step 1 also downloads the cover of each new record directly from Discogs
  (the photo of the actual vinyl edition). In artwork mode it prints at the top
  of the label, halftoned to black and white. Covers are saved in `covers/`, one per record,
  and don't overwrite each other. To refresh existing Discogs data, run
  `make fetch full=1`. Very dark or photographic covers lose a lot in halftoning:
  thermal printing has no grays.
- Step 2 searches **every track on each new record** on Beatport — whether it has
  BPM or not: it's the reference source — and fetches
  the official BPM and key, which displays on the label in Camelot notation ("8A")
  for harmonic mixing. No account needed: it uses the same anonymous access as
  Beatport's embedded player. It only saves data if the candidate matches artist,
  title, and duration with what Discogs says. Each response is noted as the track's
  source (visible in the editor). Because the track was discovered on Discogs and
  independently matched on Beatport, a found Beatport BPM is saved as verified
  automatically. It replaces an unverified fallback measurement, while anything
  you entered or previously confirmed manually is never overwritten. Beatport's
  key is saved alongside the BPM whenever it is available.
- Step 3 (Bandcamp) fills in what Discogs is missing — cover and durations —
  by searching the album with Bandcamp search API, then searching individual
  tracks for durations still missing. Track matches require the complete title
  and a credited artist, including short words and numbers; conflicting durations
  are left blank. Cover art comes only from a matching album. An album miss means
  **no matching album found**, even if individual tracks are available. Use
  `make bandcamp full=1` to retry earlier misses. Bandcamp doesn't publish BPM or key.
  Album discovery also tries simplified titles and catalog numbers, then verifies
  the actual release page. Label-owned pages can credit the artist in their title;
  `EP`/`E.P.` and `&`/`and` differences are accepted for albums. Physical-only
  listings without track durations are reported explicitly and left unfilled.
  Requests are paced individually. HTTP 429 responses honor `Retry-After` and
  use bounded backoff retries; persistent rate limits stop the run with completed
  updates saved. Resume with `make bandcamp` without `full=1`: unfinished records
  remain pending even when the interrupted run was a full refresh.
- Step 4 (Spotify, optional) is the final fallback: cover, durations, and ISRC
  still missing. It checks the complete release first, then searches each track
  whose duration is still blank; this catches singles and compilation appearances
  even when the EP itself is absent. Track-level results require an exact normalized
  title and credited artist (or an existing ISRC), and ambiguous versions are left
  blank rather than guessed. `SPOTIFY_MARKET` in `.env` selects catalog availability
  and defaults to `ES`.
- Step 5 is the **audio-analysis fallback**: searches each track without BPM or key on
  Bandcamp, YouTube, or SoundCloud (in that order), verifying the duration matches
  Discogs', downloads the audio to a temp folder, measures it locally, and deletes
  it. The complete title and artist name must match; punctuation and spacing may
  differ, but one shared word is insufficient. Detector agreement confirms the
  audio measurement, not the identity of the song. Takes roughly 30s or more per
  track and can be stopped with Ctrl+C and
  resumed later. If
  YouTube enters anti-bot mode ("Sign in to confirm you're not a bot"), the script
  continues on SoundCloud only; YouTube unblocks itself in a few hours, or immediately
  if you set `YOUTUBE_COOKIES_BROWSER` in `vinyl_labels/config.py`. Avoid running two analyses
  at once, that's what triggers the anti-bot. To control one batch's size and
  delay between tracks, run `make analyze n=20 pace=8` (20 tracks, waiting 8
  seconds between them). The default pace is 3 seconds; use `pace=0` to disable
  the delay. The equivalent CLI command is
  `python -m vinyl_labels analyze 20 --pace 8`.
  Tempo is measured with **two detectors** (deeprhythm,
  a neural net very accurate for electronic music, and librosa): if they agree,
  the number is reliable; if not — the classic error of measuring 89 when the real
  tempo is 134 — the track is marked as *questionable* and in step 6 you resolve
  it with a click, with the other candidate right there as a button.
  Musical key is measured over the **complete track**, decoded to mono WAV with
  FFmpeg for Essentia's EDM-specific `bgate` profile and a separate librosa
  harmonic-chroma classifier. This supports downloaded WebM/M4A audio without
  librosa's removed `audioread` fallback. Exact agreement
  is accepted; disagreement or a single-detector result is highlighted for review,
  with both candidates and detector scores visible in `make edit`. Automatic key
  selection always uses Beatport first, then Essentia when Beatport has no key, and
  librosa only when neither is available. Manually entered keys are never overwritten.
- If you already had BPM measured with the old analysis version (single detector),
  run **once** `python -m vinyl_labels audit`: re-measures all old automatic BPMs, corrects
  ones that were measured wrong, and notes the re-measurement as source — everything
  is ready for step 6 validation.
- Step 6 (`make edit`) launches a local page (only you see it) with your whole
  collection: search bar, BPM and key fields per track, and each change auto-saves.
  You can write the key in Camelot ("8A") or musical notation ("Am", "f# minor").
  Anything you enter there is saved as `manual` and nothing overwrites it. If you
  prefer a spreadsheet, the CSV flow still works with
  `python -m vinyl_labels export` / `python -m vinyl_labels import`.
- Step 6 is where **remaining manual validation** happens: each track shows, as
  pills, all the BPM sources (for example, "beatport 128" · "bandcamp 127.9")
  with details of where
  each number came from. Successful Discogs + Beatport matches already show the
  green ✓. For fallback measurements, set it with the ✓ button (current value
  is good) or by clicking a source pill (that value becomes the track's BPM and is
  validated because you chose it seeing all options). Typing a BPM manually also
  counts as validating it. Questionable fallback measurements are highlighted with
  the alternate value one click away. Key candidates appear under the key field in
  the same editor. **Accept all suggestions** confirms the current unverified
  or doubtful BPMs and keys across the selected collection, regardless of search
  filters. Empty BPMs still require a value or explicit unknown approval.
  An empty key is allowed when printing.
- Step 1 can be repeated when you buy new records: it skips records already
  saved, adds only the delta without duplicating, and removes from the database
  records no longer in your collection. `make fetch full=1` refreshes all saved
  Discogs metadata while preserving BPM, key, and ISRC
  only when the refreshed title/artist still identifies the same track. Each
  full refresh—and any run that removes records—first creates a consistent
  timestamped database backup under `backups/`.
  Discogs rate-limits detailed imports, so those take ~1 second per new record.
- Step 7 can generate just some records and show them before printing:
  `python -m vinyl_labels render aphex --view`
  generates labels for records containing "aphex" and opens them in Preview to check.
  A record is rendered when every track has a validated BPM or an explicitly
  approved unknown BPM in `make edit`. If you cannot establish a track's BPM,
  leave it empty and click **BPM unknown — allow printing**. The label prints
  a dash for that BPM; no number is invented. **Undo** removes the approval,
  and entering a BPM replaces it with a validated value. Unreviewed empty BPMs
  still block printing. If automatic enrichment later finds a BPM, that value
  must satisfy the normal validation rule.
  Existing images are compared pixel-for-pixel with the current database data:
  unchanged labels are skipped, while changed labels are replaced. If the old
  label is already under `labels_output/printed/`, its changed replacement is
  created in `labels_output/` so it becomes pending for reprinting. Renamed,
  duplicate, removed, or no-longer-valid pending images are moved—not deleted—to
  `labels_output/obsolete/`; printed history is never removed automatically.
- Step 8 has a **test mode** that doesn't need a printer:
  `python -m vinyl_labels print --test`
  shows you what labels would print and how many centimeters of roll they'd use,
  without printing or wasting anything.
- Printing follows the layout from `Fantastic Man - The Axis of People.lbx`:
  62mm continuous media, 270° portrait rotation, fit to the printable width,
  error-diffusion monochrome conversion, and an automatic cut after each label.
- Step 8 only prints new labels. After every USB job, it asks you to confirm
  that the physical label printed and cut completely. Enter `a` (**yes to all**)
  at the initial prompt or after any label to automatically answer `y` for the
  rest of that run. Confirmed labels move to `labels_output/printed/`.
  To reprint safely after metadata changed,
  run `python -m vinyl_labels render FILTER --all` to create a current canonical copy.
  You can also print just some:
  `python -m vinyl_labels print aphex` prints those containing "aphex" in the filename.
  `make print` refreshes changed renders first, refuses labels that are not 100%
  approved (validated BPM or explicitly accepted unknown), and asks for physical
  confirmation after every print unless you choose `a`.
  To print every pending label continuously without per-label pauses, run
  `make print batch=1`. It still cuts after each label and stops on a reported
  printer fault. At the end, enter how many completed in order; only those are
  moved into `labels_output/printed/`. DK-2251 two-color printing is slower
  than DK-22205 monochrome printing, so a large two-color batch can take longer.

## Project structure

```
.env                -> your personal data (tokens) — not uploaded to git
pyproject.toml       -> direct dependencies and tool configuration
uv.lock              -> exact, reproducible dependency graph
vinyl_labels/       -> application package, core modules, and unified CLI
  commands/         -> fetch/enrichment/analysis/editor/render/print commands
  templates/        -> editor HTML resource
tests/              -> unit and integration-style regression tests
vinyl_labels.db     -> auto-created, stores your entire collection
backups/            -> automatic pre-migration/refresh SQLite backups
covers/             -> downloaded covers (one per record)
labels_output/      -> generated images pending printing
labels_output/printed/ -> already printed labels
labels_output/obsolete/ -> archived stale pending labels (never printed)
```

The database enables foreign-key checks, WAL concurrency, schema-versioned
migrations, and value guards automatically. Before a pending migration is
applied, it creates one SQLite-consistent backup in `backups/`. To restore one, stop the editor and all workflow commands, then use `make restore file=backups/SNAPSHOT.db`. Restore first saves the current database automatically.

## Common issues

- **"Font not found"**: open `vinyl_labels/config.py` and change `FONT_PATH` to the path
  of a .ttf font you actually have installed. The script still works, just
  looks less polished.

- **Printer won't print / not detected**: check it's plugged in and turned on,
  and on Mac that you've installed libusb. If it still doesn't show up, run
  `brother_ql discover`, copy the ID it shows and paste it in `vinyl_labels/config.py`,
  under `PRINTER_IDENTIFIER`.

- **Status light starts blinking red when a job is sent**: the QL-800 is
  rejecting the job because it sees no roll, the wrong roll or print-color
  mode, an open cover, or a feed/cutter/communication error. Set `PRINTER_ROLL`
  in `vinyl_labels/config.py` to the roll actually installed: `"DK-22205"` for
  monochrome or `"DK-2251"` for black/red. The status packet reports both as
  generic 62mm continuous DK media, so software cannot auto-detect the color
  mode. `make print` sends the matching raster mode and checks the model and
  media size before sending. It deliberately does not poll status
  after a job: Brother forbids sending status requests while printing, and doing
  so can itself cause the communication-error blink. Confirm each completed
  print at the prompt instead.
  Reseat the roll and its leading edge, close the cover firmly, and power-cycle
  the printer if the red light does not clear.

- **"Editor Lite" mode**: if your printer has that button turned on (light
  on), you need to turn it off by holding the button for a few seconds —
  it blocks USB printing.

- **Many tracks without BPM**: it's normal, especially for niche editions or
  old vinyls. Use `python -m vinyl_labels export` / `import` to fill them in yourself
  with Shazam, Tunebat, or your ear. Also watch out for automatic BPM in
  electronic music: sometimes they're double or half the real tempo (70
  instead of 140).

## Pipeline consistency

Beatport matching requires normalized artist and recording titles; ambiguous near-equal
candidates remain unmatched. Spotify album matches still validate each credited track
artist. Audio searches reject longer song-title suffixes such as “Make Me Feel” for
“Make Me”. Conservative misses can be reviewed manually.

Audio measurements cannot replace BPM/key values entered while analysis was running.
Confirmation requests include the displayed value and reject a changed value. Keys
selected or confirmed by a person retain that approval independently of the detector
source, so a later Beatport run preserves the choice. Old detector-source approvals
cannot reliably be distinguished from automatic agreement; select them again to record
an explicit human preference after upgrading.

Full Beatport, Spotify and audio refreshes retain unfinished work across failures;
resume using the ordinary command. Partial audio measurements save the successful
field and leave the remaining field eligible for retry. Such runs return a nonzero
status so the workflow does not hide unfinished analysis.

Rendering and printing share a per-collection lock, held through physical confirmation.
Finish or cancel a print run before rendering again. Direct CLI printing checks PNG
pixels against current database-backed rendering, including another check before each
job. Stale images are rejected; regenerate them with `make render`. A question mark
after a Camelot key means the detectors disagreed and the key still needs review.
The editor defers table redraws while a track input has focus.

The next normal database-opening command automatically backs up and migrates to schema
10. Printed history is retained. These changes do not retroactively validate metadata
or resolve the collection's missing durations and keys.

## Database backup and restore

```sh
make backup                         # create a consistent snapshot
make backup list=1                  # list snapshots, newest first
make backup dir="/path/to/backup"   # optionally save on another drive
make restore file="backups/SNAPSHOT.db"

# Friends use their own database and backup directory:
make backup profile=alex
make backup list=1 profile=alex
make restore profile=alex file="collections/alex/backups/SNAPSHOT.db"
```

Stop the editor and other collection commands before restoring. Restore validates
SQLite integrity, foreign keys, supported schema, collection ID and known Discogs
account before changing data. It creates a safety snapshot of the current database,
then restores using a SQLite transaction that handles WAL files. Render/print jobs
are locked out during restoration. A missing database can be recreated from a valid
snapshot. If the current database is corrupt enough that its safety backup fails,
restore stops without replacing it; preserve the damaged files separately first.
Restart the editor afterwards and run `make render` before printing.

Older snapshots without collection identity require explicit trust and are accepted
only for the default collection: `make restore file="backups/OLD.db" legacy=1`.
Use this only for a snapshot you know belongs to your collection.

Equivalent CLI commands:

```sh
.venv/bin/python -m vinyl_labels backup
.venv/bin/python -m vinyl_labels backup --list
.venv/bin/python -m vinyl_labels backup --output-dir "/path/to/backup"
.venv/bin/python -m vinyl_labels restore "backups/SNAPSHOT.db"
```

These snapshots contain database records, approvals, provenance and workflow state.
Covers, rendered labels, physical print history, `.env`, and Keychain credentials
are separate files/settings and are not included or rolled back. Keep an off-device
copy of the collection folder as well if you need complete disaster recovery.
