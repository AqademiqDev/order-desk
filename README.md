# Order Desk

One desk for every stem we make (R13 Labs). A small web app that runs on a laptop and opens
in the browser. The plan is in `../R13 Order Desk Briefing v0.5.pdf`; the build plans are
`../step-1-plan.md` and `../step-2-plan.md`.

**How to use it:** `manual.md` (the whole pipeline, step by step). **For Claude Code:**
`CLAUDE.md` (how it is built, the rules it keeps, and how to debug it).

**Status, 5 Dec 2026:** step 1 is done (a real Lyria run on 2 Dec gave five accepted loops).
Step 2's five stops are built and committed:
1. the house format (mono unless the order says stereo, the order's high-pass and an optional
   speech pocket, all run round the loop), Keep, Toss and Change with the A and B listen, our
   Prism Stem Splitter over HTTP (`splitter = "http"`), and `_to_delete`;
2. listening tickets with the factory, now in the producer's format (`../LISTENING_TICKETS.md`);
   an answer given without playing anything is flagged;
3. recorded sounds, trial bundles in the factory's format, and the catalogue;
4. engine checks and check mixes;
5. the package.

Still to come:
- the producer puts LISTENING_TICKETS.md in force in the factory;
- step 2's last check: one catalogue order in one sitting on the producer's laptop, with a
  real workshop session, the splitter on port 8000 and the engine build beside Order Desk;
- step 3, the runner (`../step-3-plan.md`). Stop 1 (the runner core) and stop 2 (reading a
  spec sheet) are built and tested against a fake `claude`. One real sheet reading was made on
  6 Dec 2026, on a made-up test sheet, signed in with this machine's Claude Code sign-in. Stop
  2's done check was accepted on 7 Dec 2026 on a sample hotel lobby brief made from the
  values the factory's notes quote (the issued PDF could not be had): two readings, USD 0.20
  and 0.21, each matching the approved project except the three levels changed later
  (P-21/D-107). Stop 3 is built and was run on the test bench; stop 4, the producer's
  overnight run, is to come (`docs/stop-4-overnight-run.md`).

Producer findings of 15 Dec 2026 (`../Some_Changes_to_Order_Desk.docx`, `../R11-intake.patch`),
taken in on 19 Dec 2026: R11 (a bed or sub over 180 s with a pool of 1 may start with generative
audio on: it has no Gemini place, so no Lyria take is ever made for it); the Gemini page names
layers with no instrument, and Lyria's copyright block is explained in plain words and stops
only that take; one volume slider on every player; what to do when a check mix fails; drag and
drop for the spec sheet.

## Run it

```powershell
cd D:\prism-engine\order-desk\app
python -m venv .venv
.venv\Scripts\python -m pip install -r requirements.txt
copy settings.example.toml ..\settings.toml   # once; edit names and caps
.venv\Scripts\python -m orderdesk
```

Then open http://127.0.0.1:8765/ and pick your name.

Settings are read from `../settings.toml` (beside the repo), or from the path in
`$ORDERDESK_SETTINGS`. Data goes where `data_dir` says, by default `../data`.

Code, settings and data are kept apart, so moving to another machine means copying the repo
and changing one setting.

## The Demucs environment (stop 2)

Demucs runs in its own Python environment, as a separate process, so PyTorch never loads
into the app. It lives beside the repo, not in it:

```powershell
cd D:\prism-engine\order-desk
python -m venv demucs-env
demucs-env\Scripts\python -m pip install torch torchaudio --index-url https://download.pytorch.org/whl/cpu
demucs-env\Scripts\python -m pip install --no-deps demucs==4.0.1
demucs-env\Scripts\python -m pip install dora-search einops "julius>=0.2.3" openunmix pyyaml tqdm soundfile numpy
```

Demucs 4.0.1 pins torchaudio below 2.1, which has no build for Python 3.13, so it is
installed without its pins. `orderdesk/lanes/demucs_runner.py` uses only Demucs's model
code and reads and writes audio with soundfile, so torchaudio's audio I/O is never used.
The model weights (about 80 MB) download on the first split into `demucs_models_dir`.
Demucs checks each file's hash.

In `settings.toml`, set `splitter = "demucs"` and `demucs_python`. For stand-in takes, also
set `generator = "local"` and `stand_in_dir`.

## Signing in to Lyria (stop 3)

Order Desk reaches Lyria one of two ways, set by `lyria_backend` in `settings.toml`.

**Vertex AI (`lyria_backend = "vertex"`, what R13 uses).** No API key. Sign in once on the
machine with the Google Cloud CLI, using an account that has `roles/aiplatform.user` (or owner)
on the project, with the Vertex AI API enabled:

```powershell
gcloud auth application-default login
gcloud auth application-default set-quota-project PROJECT_ID
```

Then set `gcp_project` (its ID or number) and `gcp_location = "global"`. The app refuses to
start without a Google Cloud sign-in on the machine. The credentials stay in gcloud's own
folder; the app never reads them out or stores them.

**Gemini API (`lyria_backend = "gemini_api"`).** Put the API key alone on the first line of a
text file outside the repo, and point `gemini_key_file` at it. The app refuses to start if the
file is missing, empty or inside the repo. The key is never written to the database, the
ledger, a log or a page, and it is scrubbed from error messages.

Each take is one API call. The models are Lyria 3 Pro (`lyria-3-pro-preview`, a full take,
USD 0.08) and the 30 s clip (`lyria-3-clip-preview`, USD 0.04); the prices are the Gemini API's
and are used for the caps. On Vertex no output format is asked for, because Vertex refuses an
audio format without a bit rate, so takes come back as MP3. On the Gemini API the full take
is asked for WAV. A lossy take keeps its raw file and is decoded to
WAV for the lane; its source format says lossy. A failed request records no takes. Audio that
did come back is kept on disk and named in the order's log, and its cost still counts against
the caps. A request interrupted by the app stopping is marked failed and never sent again,
because it may already have been charged.

## The engine build (step 2, stop 4)

Engine checks run the Prism engine itself, as two release-build files from prism-core in
`engine_dir` (default `engine/` beside this folder, outside the repo):

- `prism_sweep.exe`, which runs the readiness balance check (`--stem-check`);
- `prism_core.dll`, the engine library, loaded through its public C header only, in a
  separate process (`orderdesk/engine_runner.py`), for the level calibration and the four
  check mixes.

Build them from `prism-core` with the Visual Studio x64 tools and Ninja:

```powershell
cmake --preset release
cmake --build --preset release --target prism_sweep
cmake -S . -B build/release-shared -G Ninja -DCMAKE_BUILD_TYPE=RelWithDebInfo -DPRISM_BUILD_SHARED=ON -DBUILD_TESTING=OFF
cmake --build build/release-shared --target prism_core_shared
```

Then copy `build/release/tools/prism_sweep.exe` and `build/release-shared/core/prism_core.dll`
into `engine_dir`, with a `VERSION.txt` naming the prism-core commit. The check page shows that
line with every result. Tests that need the engine are skipped without it.

## The package (step 2, stop 5)

A package is a factory delivery plus this order's Gemini loops, with one engine scene per
zone. Set `factory_deliveries_dir` in the settings to pick the delivery from a list; it is the
folder that holds the factory's `SHA256SUMS.txt` (or its `package/` folder).

- A zone goes in only through an engine check that passed and whose four check mixes were
  all passed by ear. The check must have recorded each stem's checksum.
- The delivery is checked against its own `SHA256SUMS.txt` first. Each factory stem must be
  the very file its check heard, and each Gemini loop must still be accepted, unchanged.
- `factory/` is the delivery byte for byte. `gemini/<Zone>/` holds the loops.
  `scenes.json` has one scene per zone, the factory stem first in each role, and
  `exclude_origins: ["gemini"]` when the order has generative audio off.
- Every scene is loaded in the engine twice before the package is kept: as packaged, and
  with its Gemini files left out.
- `record/` holds each zone's stem check, check mixes and who passed them, and
  `record/package.json` pins the factory delivery stamp, the Order Desk commit and the
  `prism_sweep` commit. `SHA256SUMS.txt` covers every file and is read back before the
  `.part` folder takes its final name.
- A package made from stand-in audio is marked `_TEST` in its name and its README.

Packages are written to `data/packages/order-NNNN/<stamp>/`. Order Desk never sends a
package. The producer does.

## The runner (step 3)

The runner drives Claude Code in the factory's workshop with no chat window, one `claude -p`
call per stage, for catalogue orders only. It is off by default (`runner = "off"`); the
settings are in `settings.example.toml`.

A factory lane goes stage by stage. The producer's steps are clicks; the runner's are calls:

1. **Brief in place** (the producer): the brief goes into `projects/<project>/brief/`.
2. **Draft specs** (the runner): workflow G steps 2 and 3, drafts only. It commits its drafts
   and its line in `docs/STATUS.md` by path; it never touches `projects/` or deletes a file.
3. **Specs in place** (the producer): the order page shows the specs beside the order, read
   only from `drafts/<project>/` and, once he has moved them, `projects/<project>/`: key,
   tempo, high-pass, channels, then each stem's role, length and level against the spec
   sheet as read (or, with no sheet, the order's card for its engine role). Every difference
   is marked; a difference may be right, it is there to be seen. He moves the drafts into
   `projects/`, commits, ticks the stems and clicks "Make overnight".
4. **Make stem** (the runner, one stem at a time): workflow C, then an Order picks ticket.
5. **Read answers** (the runner): when the answers file arrives, the make session is resumed
   with "answers ready: <ticket_id>". A Change starts a new make round in a new session.

Every call:
- runs in `dontAsk` mode with the stage's allow list, so anything not on it is refused; the
  workshop's own deny rules and sandbox still hold. No mode that skips permission checks is
  ever asked for;
- has a cost cap (`--max-budget-usd`), a turn limit, a time limit kept here, and the pinned
  model; its session id is chosen before it starts, so it can be resumed after a crash;
- signs in with the workshop claude's own Claude Code sign-in (R13's plan); no API key is
  used anywhere. No `ANTHROPIC_` or `CLAUDE` variable reaches it: they are dropped from its
  environment and from `WSLENV`, and inside WSL the login shell unsets any its profile set;
- loads the workshop's own settings and `CLAUDE.md`, and nothing of the user's or the
  account's: `--setting-sources project` (no user settings), `--strict-mcp-config` (no MCP
  servers, the account's claude.ai connectors included), `--disable-slash-commands` (no skills
  or commands), `--tools Read,Glob,Grep,Write,Edit,Bash` (no other tool exists), and
  `--settings` that turn auto-memory off and exclude every `CLAUDE.md` outside the workshop
  (the user's `~/.claude`, and any in a folder above the workshop). `--setting-sources` alone
  does not keep the user's `CLAUDE.md` out (found in a dry run of Claude Code 2.1.337);
- writes nothing outside the workshop, except a make-stem or read-answers call, which may
  write its listening ticket into the tickets folder (`listening_tickets_dir`, `~/listening/
  tickets` in WSL, as `LISTENING_TICKETS.md` says). That call's `--settings` add the folder to
  the workshop's sandbox (`sandbox.filesystem.allowWrite`, with the sandbox switches restated
  as strict as the factory's own, so it stays on and fails closed), and its allow list names
  the exact commands that build a ticket in `.tmp-<id>/` and rename it into place. The
  tickets folder is a working folder of that session too (`--add-dir`), because in `dontAsk`
  mode a command that reads a path outside the working folders is refused whatever the allow
  rule says (`sha256sum` on the ticket's copies, 7 Dec 2026). The answers folder is never
  added: the session reads it with the Read tool only, and the sandbox does not let it write
  there. Its instructions carry the producer's ticket rules (sections 2 to 8, word for word)
  and this machine's two folders. Without both folders it is refused before it starts;
- names file writes with `Edit(path)` rules only: Claude Code matches no `Write(path)` rule
  (2.1.337 says so in its debug log), and an `Edit` rule covers the Write tool too. Draft
  specs writes `drafts/<project>/` and `docs/STATUS.md`; make stem `generators/<project>/` and
  `docs/STATUS.md`; read answers `drafts/<project>/`, `reports/<project>/` (the picks file
  beside the stem's QC reports) and `docs/STATUS.md`. A call the producer resumes is told
  that what was refused before may be allowed now, so it tries once more. The refusals behind
  these lists, and the lists for the producer's review, are in `docs/runner-allow-lists.md`;
  his overnight run (stop 4, with step 2's last check) is `docs/stop-4-overnight-run.md`;
- streams its messages (`stream-json`); its start message is kept with the call and checked:
  signed in with no key, `dontAsk`, only the stage tools, no MCP servers, skills, commands or
  memory, no plugin but those built into Claude Code. The start message does not list
  `CLAUDE.md` files, so after the call Order Desk reads them from the session's own record
  (in WSL, `~/.claude/projects/`, only its "instructions" entries): the workshop's own must be
  there and none from outside. A call that fails either check waits for a person, marked "not
  trusted", and nothing it reports moves the order on. A call claude refuses to start (the
  factory's sandbox fails closed, say) waits for a person with claude's reason;
- is checked first: the workshop, not production; make mode in `.factory-mode` (catalogue
  orders only, draft specs included); for draft specs, an empty `drafts/<project>/` (no call
  may delete files, so the producer clears or archives old drafts first); room under the
  order's and the day's caps (a call whose cost is not known counts as its cap);
- is checked after: the result's shape, refused tool calls, and every commit, ticket and file
  it names. Anything that does not hold up waits for a person, with the reason.

Every stage and call is a row, written before and after the call. After a restart a stage that
was running is "interrupted" and waits for the producer to press Resume or Start again;
nothing runs again on its own. On Windows a call ends when Order Desk ends. The runner holds
the laptop awake while it has work, and can be paused from the Orders screen.

Costs shown are Claude Code's estimates, not the bill. On the plan sign-in they count against
the plan's usage limits; the caps still count them.

### Reading a spec sheet (step 3, stop 2)

On New order, drop the client's spec sheet (PDF, Word `.docx` or text). Order Desk keeps it
under `data/sheets/<n>/` as `sheet.pdf`, `sheet.docx` or `sheet.txt` with its SHA-256 (the
uploaded name, often the client's, stays in the database), and the runner reads it with one
call:

- in that folder, with `--tools Read` and `--allowedTools Read`, in `dontAsk` mode: reading
  is all it can do;
- signed in with this machine's Claude Code sign-in (the plan), not an API key: no
  `ANTHROPIC_` or `CLAUDE` variable from Order Desk's own environment reaches the call, so no
  key, proxy or parent session can sign it in;
- sealed with `--safe-mode --setting-sources project --disable-slash-commands
  --strict-mcp-config`: no `CLAUDE.md` (not even `D:\prism-engine\CLAUDE.md` above the
  folder), auto-memory, hooks, plugins, skills, MCP servers, or user and local settings. The
  folder has no `.claude` of its own. Checked on Claude Code 2.1.258 against its debug log and
  session record, 6 Dec 2026, and again on 2.1.334. Plugins that ship inside Claude Code (path
  "builtin": telemetry, privacy and verbs in 2.1.334) load even in safe mode and are accepted;
  any plugin someone installed is refused;
- streaming its messages (`stream-json`), so its start message is kept with the call and
  checked: a call that signed in some other way, had other tools, or loaded any of the above
  waits for a person, marked "not trusted";
- capped at USD 1 (`runner_caps_usd.sheet`), counted against the day's cap and, once
  started, the order's;
- answering in a fixed shape: each value with the sheet's own words and page, the sheet's
  stems as it lists them, the client's rules, and every open question with a suggested answer.

A Word sheet's text is read here with the standard library, and the call reads that text; for
a Word or text sheet, Order Desk also checks each quote is in it. The summary page maps the
sheet's stems onto the engine's cards: old role names as decided (pad, foundation, texture,
movement, accent), one card per role, one length per card (the length most of a role's stems
share; the rest are flagged), "matches a factory stem" ticked, because the factory makes a
catalogue order's stems. Every value with no quote behind it is flagged, and the engine's rules
run on the values as they stand. The person edits, answers each question (a suggested answer
counts only when chosen) and presses Start, which makes the order. Nothing starts before that.
The order shows the sheet's SHA-256, the call's session and model, and the reading's cost.

`tools/compare_sheet.py` sets a sheet's reading beside a factory project's approved specs
(key, tempo, high-pass, channels, and each stem's role, length and level) and lists every
difference as it is.

With the factory's sessions in WSL, a sheet is read through WSL too, unless
`runner_sheet_claude` names a `claude` on Windows.

## Test it

```powershell
.venv\Scripts\python -m pytest -q
```

## What is where

| Path | What it does |
|---|---|
| `orderdesk/intake.py` | Checks an order against the Prism engine's stem rules. These cover the five roles, bed and sub being required, loops of 30 s or less, lengths that are whole samples at 48 kHz, coprime lengths, pools of 1 to 4, and the phone memory budget. |
| `orderdesk/prompts.py` | Drafts the Gemini prompt from the order, refuses a prompt that names the client or venue, and holds the prices. |
| `orderdesk/conform.py` | Turns a stem into a loop: resampled to 48 kHz, cut at the best-matching stretch, given an equal-power join at exactly the role's length, levelled to the role target with peaks at or below −1 dBTP, saved as 24-bit WAV, and measured. |
| `orderdesk/desk.py` | Runs orders, the lane's steps, tickets, the ledger and the job queue (one heavy job at a time). |
| `orderdesk/lanes/` | The generator and splitter interfaces: the fake ones (stop 1), the stand-in generator (`local.py`), the Demucs splitter (`demucs_splitter.py`, which calls `demucs_runner.py` in the Demucs environment), and the Lyria generator (`lyria.py`, the only module that talks to the network). |
| `orderdesk/engine.py`, `checks.py`, `engine_runner.py` | Engine checks: the zone's rules in plain words, the trial `scenes.json`, `prism_sweep --stem-check`, the calibration and check mixes through the engine's C ABI, and the Check mix ticket. |
| `orderdesk/packaging.py` | The package: a factory delivery byte for byte plus accepted Gemini loops, `scenes.json`, the engine loads, the record, the pins and `SHA256SUMS.txt`, built only through passed, heard engine checks. |
| `orderdesk/bridge.py`, `static/listening.js`, `tools/fake_factory_session.py` | Listening tickets in the producer's format (LISTENING_TICKETS.md): reads tickets from `listening_tickets_dir`, checks each WAV against `MANIFEST.sha256` and `ticket.json`, plays WAVs as they are (one step of a stepped file, or a file with its `play_with` file in sync), and writes one `r13.listening-answers/1` file per ticket in `listening_answers_dir`. The fake session writes tickets his way, for tests. |
| `orderdesk/guide.py` | The path of an order (order, Gemini takes, Listen, recorded sounds, engine check, package) and the one next step, shown on the order and its screens. It reads what the desk records and decides nothing about sound. |
| `orderdesk/main.py`, `templates/`, `static/od.css` | The screens: Orders, Listen, Library and Catalogue, in the R13 Labs look (the colours, type and spacing of r13labs.com), dark or light (the button at the top right; the choice is kept in the browser). |
| `static/od.js` | The page side: the theme, the sliding tab capsule, Keep/Toss/Change as one control, the bar that holds Submit with how many choices are made, and the players. A player draws the file's own waveform, marks the joins, seeks by click, drag or arrow keys, and plays one sound at a time. The plain audio element stays underneath, so a page still works without it. |
| `static/fonts/`, `static/r13-mark.svg` | IBM Plex Sans, IBM Plex Mono and Newsreader, from r13labs.com, under the SIL Open Font License (the licences are in the folder), and the R13 Labs logo. All served from here: no page loads anything from outside. |
| `orderdesk/runner.py`, `claude_cli.py`, `runner_instructions/`, `tools/fake_claude.py` | The runner (step 3): the factory lane's stages and calls, the checks before and after each call, caps, the pause switch and keep-awake (`runner.py`); building and running one `claude -p` call (`claude_cli.py`); each stage's instructions; and a fake `claude` for the tests. |
| `orderdesk/sheets.py`, `tools/compare_sheet.py` | Reading a spec sheet (step 3, stop 2): the upload, the call's answer shape, the mapping onto role cards with each value's source, the questions, Start; and the comparison with a factory project's approved specs. |
| `tests/` | The pytest suite, including `test_rules.py`, which checks the code never deletes files, keeps the ledger append-only, makes no network calls outside the Gemini lane, never asks Claude Code to skip its permission checks, and only reads the workshop. |

## Rules the app keeps

- A person decides every sound. The app suggests and measures, but never keeps, ticks or
  accepts anything on its own.
- The app never deletes. Tossed takes, unticked stems and rejected loops move to
  `data/_to_delete/`.
- The app never sends anything to a client. Its only outside call, from stop 3, is to the
  Gemini API. From step 3 the runner also starts Claude Code sessions in the workshop, which
  reach Anthropic themselves; Order Desk itself only reads the workshop.
- Every accepted loop gets a ledger row, in SQLite and in `data/ledger.jsonl`. The row
  records the model, date, prompt, take, split and loop fingerprints, the processing, and
  who approved the loop.
- Gemini loops are marked `origin: gemini`. A role keeps one place for a factory stem, as
  the engine's manifest 1.1 requires.
