# CLAUDE.md

Guidance for Claude Code working in this repository: what Order Desk is, how it is built,
the rules it must keep, and how to debug it. `manual.md` is the user's view (how to run an
order end to end); `README.md` has setup details and the module table. Read `manual.md` once
before changing behaviour.

## What this is

Order Desk (R13 Labs) is a local web app (FastAPI + Jinja2, SQLite) that runs on one Windows
laptop and opens at http://127.0.0.1:8765. It takes a client's order for background music
stems and carries it to a **package** that the **Prism engine** (R13's adaptive audio engine,
the separate `prism-core` repo) can load: one scene per zone, five stem roles
(`bed`, `sub`, `pulse`, `lead`, `air`), pools of up to 4 loops per role.

Stems come from three places:

1. **The factory lane.** The stem factory is a separate repo the producer runs in WSL Ubuntu
   (workshop `~/stem-factory-dev`, production `~/stem-factory`). It synthesises stems from
   approved instruments. Order Desk's **runner** drives Claude Code there with `claude -p`,
   one call per stage, for **catalogue orders** (orders that use only already approved
   instruments).
2. **The Gemini lane.** Google's Lyria makes takes; a splitter (Demucs 6-stem, or the Prism
   Stem Splitter over HTTP on port 8000) splits them; `conform.py` turns a picked stem into
   an exact, seamless loop.
3. **Recorded sounds.** Licensed files (freesound downloads, local libraries) bundled for the
   factory in its trial format.

Then an **engine check** per zone (the engine's own stem check plus four check mixes heard by a
person) and a **package**. People: a **producer** and an **operator** (roles in
`../settings.toml`). A person decides every sound; the app suggests and measures.

## Commands

All from the repo root, on Windows, in PowerShell:

```powershell
python -m venv .venv
.venv\Scripts\python -m pip install -r requirements.txt
.venv\Scripts\python -m orderdesk                 # the server, reads ..\settings.toml
.venv\Scripts\python -m pytest -q                 # the whole suite (a few minutes)
.venv\Scripts\python -m pytest -q tests\test_runner.py -k resume   # one area
```

- Settings: `../settings.toml` beside the repo, or `$env:ORDERDESK_SETTINGS`. Template:
  `settings.example.toml` (every setting is explained there).
- Data: `data_dir` in the settings (default `../data`). Never inside the repo.
- Python 3.13. Demucs runs in its own environment (`../demucs-env`), never in `.venv`.
- Tests make **no real calls**: `tests/conftest.py` makes any real Gemini/Vertex client or
  Google sign-in read fail the test, and runner tests use `tools/fake_claude.py`. Tests that
  need the engine build are skipped without it.
- Run a test server against throwaway data by pointing `ORDERDESK_SETTINGS` at a copy of the
  settings with another `data_dir`, `generator = "fake"`, `splitter = "fake"`,
  `runner = "off"`.

## Code map

| Path | Role |
|---|---|
| `orderdesk/__main__.py`, `main.py` | Entry point and every route (`create_app`). The person is a cookie (`od_person`) naming someone in `[[people]]`; `need_person` redirects to the picker. |
| `orderdesk/desk.py` | The core: orders, the Gemini lane's steps, tickets, the job queue, set-aside, the ledger calls. Pages and tests both drive `Desk`. |
| `orderdesk/db.py` | SQLite schema and helpers (`Db.run/one/all/conn`, `now()`). Each module adds its own tables (`checks.py`, `packaging.py`, `runner.py`, `sheets.py`, `sourcing.py`). |
| `orderdesk/intake.py` | The order's rules, mirrored from prism-core's stem spec (`docs/gate2/stem-spec-requirements.md`, `pgae/src/scene.cpp`, manifest 1.1). Roles, old role names, 48 kHz, ≤ 30 s loops, coprime lengths, pools 1–4, bed and sub required, phone budget, house format ranges. |
| `orderdesk/prompts.py` | Drafts the Lyria prompt; refuses a prompt naming the client or venue; model ids and prices. |
| `orderdesk/lanes/` | Generators (`fake.py`, `local.py`, `lyria.py`) and splitters (`fake.py`, `demucs_splitter.py` → `demucs_runner.py` in the Demucs env, `splitter_http.py`). `base.py`: the six stem names and suggested roles. |
| `orderdesk/conform.py` | Stem → loop: resample to 48 kHz, best loop start, exact length in samples, 0.5 s equal-power join, high-pass and pocket run round the loop, level to target with true peak ≤ −1 dBTP, 24-bit WAV, readings and flags. |
| `orderdesk/changes.py` | Change tags → a conform plan (free) or a music note (new paid takes); 3 rounds max. |
| `orderdesk/ledger.py` | Append-only ledger: SQLite row in the accepting transaction, then `ledger.jsonl` mirror; corrections are new rows. |
| `orderdesk/files.py` | `set_aside`: rename into `data/_to_delete/`, never delete; a busy Windows file raises `SetAsideBusy` and is retried. |
| `orderdesk/guide.py` | The order's path and the one next step, read only from what the desk records. |
| `orderdesk/bridge.py`, `static/listening.js` | Factory listening tickets (`r13.listening-ticket/1` in, `r13.listening-answers/1` out), per `docs/factory/` and the producer's `LISTENING_TICKETS.md`. |
| `orderdesk/sources.py`, `sourcing.py` | Recorded sounds: licence list, pins, source audition, trial bundles with `copy-into-trial.sh`. |
| `orderdesk/catalogue.py` | Approved instruments from the workshop's `voices.yaml` files, read only. |
| `orderdesk/engine.py`, `checks.py`, `engine_runner.py` | Engine checks: zone rules, trial `scenes.json`, `prism_sweep --stem-check`, then `engine_runner.py` in its own process loads `prism_core.dll` through the public C ABI (calibration, four check mixes). |
| `orderdesk/packaging.py` | The package: delivery verified against its `SHA256SUMS.txt`, Gemini loops added, `scenes.json`, record, sums, built in `.part` and renamed when whole. |
| `orderdesk/sheets.py` | Spec sheet upload, the read-only reading call (`--json-schema` answer), mapping onto role cards with provenance, questions, Start; `compare_order` for Specs in place. |
| `orderdesk/runner.py` | The factory lane: lanes, stages, calls, preflight, judging results, caps, pause, keep-awake, `Workshop` (read only). |
| `orderdesk/claude_cli.py` | Building and running one `claude -p` call: args, environment scrubbing, WSL launch, stream-json parsing, start-message and `CLAUDE.md` checks, time limit and gentle stop. |
| `orderdesk/runner_instructions/` | The prompt each stage is given (`_common.md` + the stage's file; `listening_tickets.md` is the producer's ticket rules, sections 2–8 word for word). The text actually sent is written to `data/runner/<kind>.md`. |
| `tools/` | `fake_claude.py` (the runner's test double), `fake_factory_session.py` (writes tickets the factory's way), `compare_sheet.py` (a sheet's reading vs a factory project's approved specs). |
| `docs/` | `runner-allow-lists.md` (every allow list and the refusals behind it), `stop-4-overnight-run.md` (the producer's checklist), `factory/` (the ticket format as the factory sees it). |
| `tests/` | pytest. `test_rules.py` enforces the invariants below. |

## How the pieces move

**Jobs.** `Desk.enqueue(kind, **payload)` writes a `jobs` row; two worker threads claim them:
one for light jobs (`generate`, `use_whole`, `set_aside`), one for **heavy** jobs (`split`,
`conform_take`, `reconform`, `engine_check`, `package`). Heavy jobs share one lock, so two
never overlap. Runner `make_stem` and `read_answers` take the same lock.
`HEAVY_KINDS` in `desk.py` and `HEAVY` in `runner.py` define this. Handlers are idempotent
across restarts (they skip work already recorded). On start-up, `running` jobs go back to
`queued`, except `generate`, which is marked failed because it may already have been charged.

**Tickets** (the Listen screen) are rows in `tickets` with a `kind` and a `ref_id`:

| kind | ref_id | Opened by | Closed by |
|---|---|---|---|
| `take_audition` | batch | `_generate` | `decide_takes` (split / whole / change / toss) |
| `stem_pick` | take | `_split`, `_use_whole` | `pick_stems` |
| `loop_review` | take | `_conform_take`, `_reconform` | `review_loops` (keep / keep_a / toss / change) |
| `source_audition` | order | `sourcing.ask_listen` | the audition submit |
| `check_mix` | engine check | `checks.run` | the mixes' verdicts |

Factory tickets are not rows here: `bridge.py` reads them from `listening_tickets_dir` and
writes the answers file; the runner watches for answers.

**The Gemini lane's states:** `batches` (queued, done, failed) → `takes` (new, kept,
kept_whole, change, tossed) → `splits` (new, ticked with a role, unticked) → `loops` (review,
accepted, rejected, changed, failed; `parent_id` and `round` link Change versions) → `ledger`.

**Runner stages** (`runner_stages`), per lane (`runner_lanes`, one per order):
`brief_in_place` (person) → `draft_specs` → `specs_in_place` (person) → `make_stem` (one per
stem) → `needs_ear` (an Order picks ticket is out) → `read_answers` (resumes the make
session) → done, or `change` → a new `make_stem` round. Statuses: `waiting_person`,
`queued`, `running`, `done`, `needs_ear`, `answered`, `needs_person`, `blocked`,
`spec_issue`, `failed`, `interrupted`, `refused`. Retryable (by the producer, Resume or Start
again): `needs_person`, `blocked`, `spec_issue`, `failed`, `interrupted`, `refused`. Each
call is a `runner_calls` row written before and after the call.

**Every runner call** (`claude_cli.build_args`): `--permission-mode dontAsk` with the stage's
`--allowedTools` and always-denied rules (`git push`, `sudo`, `bash scripts/*`, ...);
`--max-budget-usd`, `--max-turns`, a time limit kept in Python; `--model` = `runner_model`;
`--session-id` chosen before the start (so it can be resumed); `--output-format stream-json
--verbose`; workshop calls are sealed with `--setting-sources project --strict-mcp-config
--disable-slash-commands --tools Read,Glob,Grep,Write,Edit,Bash` and `--settings` that turn
auto-memory off and exclude every `CLAUDE.md` outside the workshop; sheet calls with
`--safe-mode ... --tools Read`. The environment drops every `ANTHROPIC_*`/`CLAUDE*` variable
(also from `WSLENV`); in WSL a login shell unsets them again. After the call: `check_init`
(apiKeySource "none", dontAsk, only the stage's tools, no MCP servers, skills, commands or
memory, only "builtin" plugins) and `check_claude_md` (the session record's "instructions"
entries: the workshop's own `CLAUDE.md` present, none from outside). Then every commit,
ticket and file the result names is checked against the workshop.

## Rules that must hold

These are product decisions, several enforced by `tests/test_rules.py`. Don't weaken one to
make a feature work; raise it with the producer instead.

1. **A person decides every sound.** Nothing is pre-ticked, auto-kept or auto-accepted.
   Readings and flags inform; they never decide. Only a producer keeps a loop and does the
   factory lane's person steps.
2. **Never delete.** No `os.remove`, `unlink`, `rmtree`, `git rm`. Unused files go through
   `files.set_aside` to `data/_to_delete/`. A runner call may not delete either.
3. **The ledger is append-only.** No `UPDATE`/`DELETE` on `ledger`; corrections are new rows.
4. **Network only where allowed:** `lanes/lyria.py` (Lyria) and `lanes/splitter_http.py`
   (our splitter, on this machine). Nothing is ever sent to a client. No client or venue name
   in a prompt.
5. **No API keys for Claude, anywhere.** Every call signs in with Claude Code's own sign-in
   (the plan). No `ANTHROPIC_`/`CLAUDE` variable reaches a call. `runner_key_file` is refused
   at start-up. A Gemini key, if used, lives in a file outside the repo and is never logged.
6. **Never skip permission checks.** No `--dangerously-skip-permissions`, `bypassPermissions`
   or similar. Mode is always `dontAsk` with explicit allow lists.
7. **Order Desk only reads the workshop.** `Workshop` has no write, rename or git-writing
   code (tested). Only the sessions it starts write, under the workshop's own settings and
   sandbox. **Production is refused** (by path and by `.factory-mode`). Switching the
   factory's mode is the producer's (`bash scripts/mode.sh make`); never do it.
8. **Spend is capped before it is spent.** Gemini caps per order and per day; runner caps per
   call, order and day; an unknown cost counts as its cap. A cut-off generation is never
   re-sent.
9. **One heavy job at a time.**
10. **Engine rules come from prism-core.** The constants in `intake.py`, `conform.py`
    (48 kHz, −1 dBTP, equal-power joins) and `engine.py` mirror the engine. Change them only
    together with the engine's own spec.
11. **Settings and data never go in the repo** (`.gitignore` has `settings.toml`, `data/`).
    No client files, briefs, audio or keys in commits.

When you change behaviour, add or update a test, run the whole suite, and update `manual.md`
and `README.md` if a person would see the difference.

## Debugging

### Where to look first

1. **The page itself.** Refusals (`DeskError`, `RunnerError`, `CheckError`, ...) are shown in
   plain words on the page. Most problems are explained there.
2. **The server console.** uvicorn's log, and the start line `Order Desk: http://... data:
   ...` that tells you which data folder is in use.
3. **The Orders screen:** running jobs, **Failed steps** with their tracebacks, the runner's
   state and pause switch. `GET /api/status` gives open tickets, active jobs and the runner's
   change stamp as JSON.
4. **The database**, `<data_dir>/orderdesk.sqlite`. Open it read-only while the app runs:

```powershell
.venv\Scripts\python -c "import sqlite3,sys; c=sqlite3.connect('file:../data/orderdesk.sqlite?mode=ro',uri=True); [print(r) for r in c.execute(sys.argv[1])]" "SELECT id,kind,status,error FROM jobs ORDER BY id DESC LIMIT 10"
```

Useful queries:

| Question | SQL |
|---|---|
| What happened on order N, in order | `SELECT at, person, what, detail_json FROM events WHERE order_id=N ORDER BY id` |
| Failed jobs | `SELECT id, kind, payload_json, error FROM jobs WHERE status='failed' ORDER BY id DESC` |
| Open tickets | `SELECT id, order_id, kind, ref_id FROM tickets WHERE status='open'` |
| A lane's stages | `SELECT id, kind, stem_id, status, reason, session_id FROM runner_stages WHERE order_id=N ORDER BY id` |
| A stage's calls | `SELECT id, outcome, cost_usd, num_turns, claude_version, denials_json, output_tail FROM runner_calls WHERE stage_id=S` |
| What a call loaded and how it signed in | `SELECT init_json FROM runner_calls WHERE id=C` |
| Sheet readings | `SELECT id, status, reason FROM sheets ORDER BY id DESC` and `sheet_calls` |
| Spend today | `SELECT SUM(cost_usd) FROM batches WHERE created_at LIKE 'YYYY-MM-DD%'` (Gemini); `runner_calls` for the runner |

5. **A runner session's own record**, in WSL: `~/.claude/projects/<slug>/<session_id>.jsonl`,
   where the slug is the workshop path with every non-alphanumeric character as `-`
   (`claude_cli.record_slug`). It has every message and tool call, so it shows why a step was
   refused or what the session thought. `data/runner/<kind>.md` is the exact instructions the
   stage was given.

### A failed job

There is no retry button for a failed `split`, `conform_take` or `reconform`. Fix the cause,
then, **with the app stopped**, set the job back to queued; the worker picks it up on the next
start and the handler skips anything already done:

```sql
UPDATE jobs SET status='queued', error=NULL, started_at=NULL, finished_at=NULL WHERE id=J;
```

Never re-queue a `generate` job: it may already have been charged. Ask for new takes instead.
Engine checks and packages are simply asked for again from their pages. Tell the producer
before changing rows by hand, and never touch the `ledger` table.

### Known failures and their causes

| Symptom | Cause and fix |
|---|---|
| Every runner call is refused before it starts / "could not start" | The factory sandbox fails closed. In WSL: `sudo apt install bubblewrap socat`. |
| A stage is refused: mode | The workshop's `.factory-mode` isn't `make`. The producer runs `bash scripts/mode.sh make` in the workshop. |
| Draft specs refused: drafts not empty | `drafts/<project>/` must be empty (no call may delete). The producer clears or archives the old drafts. |
| Make stem / read answers refused: listening folders | `listening_tickets_dir` and `listening_answers_dir` must both be set and reachable (`//wsl.localhost/Ubuntu/home/<user>/listening/...`). |
| A call is "not trusted" | `init_json` shows what loaded: an API key (`apiKeySource` not "none"), an MCP server, a plugin someone installed, a `CLAUDE.md` from outside the workshop. Remove it from the WSL user's setup; don't loosen the check. |
| A file write is refused although "allowed" | Claude Code (2.1.33x) never matches `Write(path)` allow rules; only `Edit(path)` rules, which cover Write too. Allow lists use `Edit(...)` only. |
| A read-only Bash command is refused | In `dontAsk`, a compound command (`a && b`, pipes) or a command reading a path outside the session's working folders is refused whatever the allow rule. The instructions tell sessions to run one command at a time; the tickets folder is added with `--add-dir`. |
| A session used the user's own `CLAUDE.md` or memory | `--setting-sources project` alone doesn't keep them out. The `--settings` `claudeMdExcludes` and `autoMemoryEnabled: false` do; keep them. |
| Sheet reading "not trusted" for plugins | Claude Code ships built-in plugins (path "builtin") that load even in safe mode; those are accepted. Anything else is not. |
| Reading a sheet in WSL vs Windows | Sheets are read through WSL with `runner_claude` unless `runner_sheet_claude` names a Windows `claude` (the WinGet one). |
| "Order Desk can't read the workshop" | `factory_workshop_dir` must be the same folder as `runner_workshop_wsl`, seen from Windows (`//wsl.localhost/Ubuntu/...`), and WSL must be running. |
| A split is refused for disk space | `_disk_guard`: about 4.2 MB per second of take, and at least `min_free_gb`. |
| The HTTP splitter forgot a job after a restart | Set `splitter_outputs_dir` so the job can be recovered from its `outputs/` folder. |
| A tossed file stays in place | Windows can't move a file the browser is still streaming; `set_aside` retries every 30 s for about 15 minutes. |
| The app won't start: Google sign-in | `lyria_backend = "vertex"` needs `gcloud auth application-default login` on this machine. Vertex returns MP3 (lossy); the raw file is kept and decoded to WAV. |
| Engine check: engine missing | `prism_sweep.exe` and `prism_core.dll` (release build of prism-core, `PRISM_BUILD_SHARED=ON`) belong in `engine_dir`, with a `VERSION.txt` naming the commit (README, "The engine build"). |
| Demucs install fails on Python 3.13 | Demucs 4.0.1 pins torchaudio < 2.1; install with `--no-deps` as the README shows. `demucs_runner.py` uses soundfile, not torchaudio's I/O. |
| A loop's join clicks or the loop is too quiet | Look at the loop review readings: join mismatch, peak-to-loudness, "held under target by the peak ceiling". Conform constants are at the top of `conform.py`. |

### Free checks before a paid call

- A call with a model name Claude Code refuses fails before any tokens: a free way to see
  what a call would load (its start message is still recorded).
- `tools/compare_sheet.py` compares a sheet's reading with a project's approved specs offline.
- `fake_claude.py` and `fake_factory_session.py` reproduce most runner and ticket flows in
  tests.

## Working here

- Ask the producer before any real paid or plan-using call (a Lyria take, a runner stage, a
  sheet reading), before widening an allow list, and before changing an invariant above.
- Never run anything in the factory's production folder, never switch its mode, never push
  from the factory.
- Keep wording on screens plain and short; the UI says "instrument", not "voice".
- Commit small, with tests. Don't commit `settings.toml`, `data/`, audio, briefs or keys.
