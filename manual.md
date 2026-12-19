# Order Desk manual

How to run Order Desk and how one order becomes stems the Prism engine can play.

Order Desk is a small web app (R13 Labs) that runs on one laptop and opens in the browser. A
client's order comes in, and Order Desk carries it to a **package**: the factory's stems plus
any Gemini-made loops, one engine scene per zone, checked by the engine and by ear. A person
decides every sound. Order Desk suggests, measures and records, but it never keeps, ticks or
accepts a sound by itself. It never deletes a file, and it never sends anything to a client.

---

## 1. Who does what

Pick your name on the first screen; every decision is logged with that name and the time.
The people and their roles come from the settings file (section 2.2). There are two roles:

| Role | Can do |
|---|---|
| **Producer** | Everything. Only the producer can **keep** a loop (keeping puts it in the pool), and only the producer does the factory lane's steps: **Brief in place**, **Make overnight**, and **Resume** or **Start again** on a stopped stage. |
| **Operator** | Everything else: make orders, read sheets, ask for Gemini takes, audition takes, pick stems, toss or change loops, answer listening tickets, add recorded sounds, run engine checks, build packages. |

Some steps belong to the producer outside Order Desk: switching the factory's mode, moving
draft specs into `projects/`, promoting and accepting stems in the factory, and sending the
package. Order Desk never does those.

---

## 2. Setting up

### 2.1 Install and start

Order Desk needs Python 3.13 on Windows.

```powershell
cd <path>\order-desk\app
python -m venv .venv
.venv\Scripts\python -m pip install -r requirements.txt
copy settings.example.toml ..\settings.toml   # once, then edit it
.venv\Scripts\python -m orderdesk
```

Then open http://127.0.0.1:8765/ and pick your name. The window that runs the command must
stay open while Order Desk is working.

Code, settings and data are kept apart:

| What | Where |
|---|---|
| Code | `app/` (this repo) |
| Settings | `../settings.toml`, beside the repo (or the path in `$ORDERDESK_SETTINGS`) |
| Data | `data_dir` in the settings, by default `../data` |

Moving to another machine means copying the repo and the settings file, and changing
`data_dir` if needed.

### 2.2 The settings file

`settings.example.toml` explains every setting. The ones that choose how Order Desk works:

| Setting | Choices | What it means |
|---|---|---|
| `generator` | `fake`, `local`, `lyria` | Where Gemini-lane takes come from. `fake` makes synthetic test audio with no network. `local` plays back audio you already own from `stand_in_dir`. `lyria` makes real, paid takes with Google's Lyria. |
| `lyria_backend` | `vertex`, `gemini_api` | How Lyria is reached. `vertex` uses a Google Cloud sign-in (`gcloud auth application-default login`) and `gcp_project`; no key. `gemini_api` uses a key in a text file **outside the repo** (`gemini_key_file`). |
| `splitter` | `fake`, `demucs`, `http` | How a take is split into instrument stems. `http` is the Prism Stem Splitter on this machine (`splitter_url`, port 8000). `demucs` runs Demucs locally in its own environment (see the README). |
| `runner` | `off`, `wsl`, `direct` | Whether Order Desk drives Claude Code in the factory workshop. `off`: factory stages wait and nothing is sent. `wsl`: calls run in the workshop inside WSL. `direct` is for tests. |
| `listening_tickets_dir`, `listening_answers_dir` | folders | Where factory sessions leave listening tickets, and where Order Desk writes the answers. On a Windows laptop with the factory in WSL these are `//wsl.localhost/Ubuntu/home/<user>/listening/tickets` and `.../answers`. |
| `factory_workshop_dir` | folder | The factory workshop, read only (catalogue, specs, briefs). |
| `factory_deliveries_dir` | folder | Where the factory's deliveries are copied. Engine checks and packages pick from here. |
| `engine_dir` | folder | The release build of the engine: `prism_sweep.exe` and `prism_core.dll` (the README says how to build them). |
| `[[libraries]]` | list | Local sample libraries for recorded sounds, each with its licence. |
| `[[people]]` | list | Who can pick a name on the first screen: `name` and `role` (`producer` or `operator`). |

**Spend caps.** The Gemini lane has `cap_order_usd` and `cap_day_usd`; the runner has
`runner_caps_usd` per call, `runner_cap_order_usd` and `runner_cap_day_usd`. A request that
could pass a cap is refused before anything is sent. Simulated takes count too.

Order Desk refuses to start if a setting is wrong (an unknown runner mode, a key file inside
the repo, a retired setting such as `runner_key_file`). The message says what to fix.

### 2.3 What each lane needs

| To use | You need |
|---|---|
| The Gemini lane for real | `generator = "lyria"` and a Google sign-in or key; the splitter running (`splitter = "http"`) or the Demucs environment. |
| The factory lane (runner) | WSL Ubuntu with the workshop (`~/stem-factory-dev`) and production (`~/stem-factory`); `bubblewrap` and `socat` installed (the factory sandbox refuses to start without them); Claude Code in WSL, signed in once with R13's plan (`claude` in a WSL terminal); `~/listening/tickets` and `~/listening/answers` created; the runner settings filled in (see `docs/stop-4-overnight-run.md`). **No API key is used anywhere.** |
| Engine checks and packages | The engine build in `engine_dir`, and the factory delivery in `factory_deliveries_dir`. |
| The catalogue | `factory_workshop_dir`. |

---

## 3. The screens

The tabs at the top:

- **Orders:** every order, what each one waits for, and the runner's pause switch.
- **Listen:** every ticket that waits for an ear, from both lanes. A ticket holds up only
  its own sounds; everything else carries on.
- **Library:** every accepted loop, with its ledger row (where it came from and who approved
  it). The ledger downloads as `ledger.jsonl`.
- **Catalogue:** instruments the factory has already approved, read from the workshop's
  `voices.yaml` files (approved, demo and draft).

Every order page shows its **path** (Order, Factory lane, Gemini takes, Listen, Recorded
sounds, Engine check, Package), the state of each step (done, now, waiting for the machine,
later, skipped, optional) and **the one next thing to do**, with a button. When in doubt,
follow that button.

The theme button at the top right switches dark and light. Pages update by themselves while
the machine works; you can leave them open.

---

## 4. The pipeline, step by step

```
 spec sheet ─► ORDER ─┬─► FACTORY LANE (runner + producer) ─► factory tickets ─► factory delivery ─┐
                      │                                                                          │
                      ├─► GEMINI LANE: takes ─► split ─► stem pick ─► conform ─► loop review ─► Library
                      │                                                                          │
                      └─► RECORDED SOUNDS (optional) ─► trial bundle ─► the factory              │
                                                                                                 ▼
                                             ENGINE CHECK (per zone, engine + 4 check mixes by ear)
                                                                                                 ▼
                                                                   PACKAGE ─► the producer sends it
```

### Step 1. Make the order

There are two ways in, both from **Orders → New order**.

#### 1a. From the client's spec sheet (the usual way)

1. Drop the spec sheet on the dashed box (or choose it): **PDF, Word (`.docx`) or plain
   text**. Dropping only fills the field; nothing is read until you press **Read the sheet**.
   Order Desk keeps it under `data/sheets/<n>/` with its SHA-256.
2. Claude reads it (one call, read-only, capped at USD 1, signed in with the plan, about a
   minute). The call can do nothing but read the sheet.
3. The **summary page** shows the order as read. Every value has the sheet's own words and
   page beside it. A value with no quote behind it is flagged. The sheet's stems are mapped
   onto the engine's role cards: old role names are translated (section 4.1), there is one
   card per role and one length per card (the length most of that role's stems share; the
   others are flagged), and "matches a factory stem" is ticked, because the factory makes a
   catalogue order's stems.
4. Answer every **question** the sheet leaves open. Each comes with a suggested answer, which
   counts only when you choose it.
5. Edit anything that is wrong, then press **Start**. That makes the order. Nothing starts
   before Start. If the reading went wrong, **Read again** makes a new call.

A sheet is client text and may contain words that try to steer the reading. The call can only
read, its answer has a fixed shape that the engine rules check, and a person checks the order
before it starts.

#### 1b. The short form

Fill the same fields by hand. Use it for a small or internal order without a sheet.

#### The order's fields

| Field | What to give | Rules |
|---|---|---|
| **Zone** | The zone's name, for example `Lobby` | Required. |
| **Key** | For example `D major` | Optional; goes into the Gemini prompt. |
| **Tempo (BPM)** | For example `72` | Needed when lengths are in beats. |
| **Loop lengths in** | Whole seconds, or beats at the tempo | One unit per order. In beats, a beat must be a whole number of samples at 48 kHz: 2,880,000 ÷ BPM must be whole (60, 64, 72, 75, 80, 90, 96, 120 work; 70 does not). |
| **Vibe** | A sentence about the space | Goes into the Gemini prompt. |
| **Target** | Venue or Phone app | A phone app has a 50 MB memory budget for the decoded pools; going over is warned. |
| **Generative audio** | On or off | **Off closes the Gemini lane** for this order: no Lyria take is ever made. Some clients forbid generated audio (the phone-app spec does); a phone order with it on is warned. |
| **Client name, Venue name** | As the client says | They stay on this laptop. A Gemini prompt that contains either is refused. |

**House format** (how every loop is finished):

| Field | Default | Rules |
|---|---|---|
| Channels | Mono for venues | Mono or stereo. The sub is always mono. |
| High-pass | On, 90 Hz, 12 dB/oct | 20 to 500 Hz, 12 or 24 dB/oct, or off. |
| Speech pocket | Off | A gentle dip so speech stays clear: 200 to 8000 Hz, −12 to 0 dB, Q 0.3 to 4. The house pocket is 2500 Hz, −3 dB, Q 0.7. A sheet turns it on only when it asks for it outright. |

The high-pass and the pocket run round the loop, so their start is never heard at the join.

**The factory zone this adds to:**

| Field | What to give |
|---|---|
| Factory project | The factory's project folder, for example `hotel-lobby`. |
| Factory zone | For example `Z1`. |
| Lengths the factory already uses | The zone's factory loop lengths, in the order's unit, for example `97, 113, 151, 29`. |

**Stem cards:** one card per engine role.

| Column | What to give | Rules |
|---|---|---|
| Role | `bed`, `sub`, `pulse`, `lead`, `air` | `bed` and `sub` are always there (they always play). The others are ticked on when used. One card per role. |
| Length | The loop length | Whole seconds or whole beats. **30 s or shorter**, unless the role joins a factory stem's pool (see the next row). Lengths must be **coprime** across the zone (no shared factor; distinct primes such as 29, 23, 19, 17, 13 are easiest), so the mix repeats only after a very long time. A role that is not joining a factory pool must not reuse a factory length. |
| Matches a factory stem | Tick when the role joins a factory stem's pool | The loop then takes that stem's length, which may be over 30 s (up to 180 s, the most a Lyria take can loop; longer only with generative audio off, or with a pool of 1, which has no Gemini place). Shared factors with factory lengths only warn. |
| Pool | 1 to 4 | How many stems the role holds. One place always stays for a factory stem, so a pool of 1 leaves no room for a Gemini loop (warned). |
| Target LUFS | Defaults: bed −20, sub −24, pulse −23, lead −22, air −25 | Balance targets between roles at the neutral state. The engine sets the room's overall level itself, and its stem check has the final word. |
| Instruments, Notes | Free text | Carried with the card. |

Errors stop the order; warnings are shown and the order can go ahead. Every rule here comes
from the Prism engine's stem rules, so a finished set loads and plays as designed.

### 4.1 Role names

The engine has five roles. Older briefs use other words, which Order Desk translates:

| Brief says | Engine role | Plays |
|---|---|---|
| pad | **bed** | always: the steady harmonic bed |
| foundation | **sub** | always: the low foundation |
| — | **pulse** | when the engine brings it in: a gentle rhythm |
| movement, accent | **lead** | when the engine brings it in: a sparse melodic line |
| texture | **air** | when the engine brings it in: light, high texture |

### Step 2. The factory lane (catalogue orders)

A **catalogue order** uses only instruments the factory has already approved (see the
Catalogue tab), so no new instrument has to be built. The runner drives Claude Code in the
factory **workshop** (`~/stem-factory-dev`, never production), one call per stage. The
producer's steps are clicks; the runner's are calls. On the order page, start the lane with
the factory **project id** (a folder name under `projects/`).

| # | Stage | Who | What happens | Cap |
|---|---|---|---|---|
| 1 | **Brief in place** | Producer | Put the client's brief in `projects/<project>/brief/` in the workshop and commit it. Click **Brief in place**. Order Desk checks the folder is not empty. | — |
| 2 | **Draft specs** | Runner | Drafts the project's specs into `drafts/<project>/`, runs the factory's spec check, commits its drafts and its `docs/STATUS.md` line. It never touches `projects/` and never deletes. `drafts/<project>/` must be empty first. | USD 2 |
| 3 | **Specs in place** | Producer | The order page shows **the specs beside the order**: key, tempo, high-pass, channels, then each stem's role, length and level against the sheet (or the order's cards). Every difference is marked; a difference may be right, it is there to be seen. Move the drafts into `projects/`, commit, review. Tick the stems to make and click **Make overnight**. | — |
| 4 | **Make stem** | Runner, one stem at a time | Makes the stem and its variants in the factory (its workflow C), QCs them, and writes an **Order picks** listening ticket. | USD 3 a stem |
| 5 | **Listen** | Producer or operator | On the Listen screen, play the variants, answer, submit (section 4, step 4). | — |
| 6 | **Read answers** | Runner | Starts by itself when the answers arrive: it resumes the make session, checks the hashes, and drafts `reports/<project>/<stem>/picks.txt` and a STATUS.md line. If the answer was **Change**, a new make round starts in a new session. | USD 1 |
| 7 | **Promote and accept** | Producer, in the factory | As today: review the picks, promote, `accept.sh`. Order Desk never does this. | — |

Before stage 2 the workshop must be in **make mode** (`bash scripts/mode.sh make` in the
workshop). Only the producer switches modes. Every runner stage needs make mode and refuses
production.

**A typical day:** morning, drop the sheet and press Start; the runner drafts the specs in
minutes. Day, the producer reads the specs beside the order, puts them in place and presses
**Make overnight**. Night, the stems are made one at a time. Next morning, listen to the
Order picks tickets; the answers are read by themselves.

**Leaving it overnight:** laptop plugged in, lid open, Order Desk running. Order Desk keeps
the laptop awake while the runner has work. Don't start a split or conform meanwhile: heavy
jobs run one at a time.

**What every runner call is held to** (so a stage can be trusted):
- `dontAsk` mode with the stage's own allow list: anything not on the list is refused. The
  workshop's own deny rules and sandbox still hold, and `git push`, `sudo` and the factory's
  scripts are always refused. No mode that skips permission checks is ever used.
- A cost cap, a turn limit and a time limit, and one pinned model (`runner_model`).
- Signed in with Claude Code's own sign-in (the plan). No API key, and no `ANTHROPIC_` or
  `CLAUDE` variable reaches the call.
- Only the workshop's own settings and `CLAUDE.md` load. No MCP servers, skills, commands,
  memory or user settings. The call's start message and session record are checked; a call
  that loaded anything else is marked **not trusted** and moves nothing on.
- After the call, every commit, ticket and file it reports is checked against the workshop.

Costs shown are Claude Code's estimates, not a bill. On the plan they count against the
plan's usage limits; the caps count them all the same.

### Step 3. The Gemini lane

Open when the order has generative audio on. Gemini loops fill the places in each pool that
the factory stem doesn't take: a pool of 3 has 2 Gemini places.

1. **Ask for takes** (the order's **Gemini takes** page).
   - Pick the model: **Full take** (`lyria-3-pro-preview`, about two minutes, USD 0.08) or a
     **30 second clip** (`lyria-3-clip-preview`, USD 0.04). Full takes give conform more to
     choose from.
   - Pick how many (1 to `max_takes_per_request`, 4 by default).
   - Check the prompt. It is drafted from the order (vibe, key, tempo, the role's words, each
     card's instruments, and "Instrumental only, no vocals"). Edit it freely. A prompt that
     names the client or venue is refused. If a card names no instrument, the page says which
     layers are left in general words: name an instrument for each. A draft like that was
     stopped by Lyria's copyright check on 10 Dec 2026, and went through once instruments
     were named.
   - **Lyria's copyright check** can stop a take ("blocked due to copyright/recitation
     content"): what it was making came too close to existing music. Nothing comes back for
     that take and it is counted as not charged; the request's other takes are still made.
     The take audition (or the failed request, if every take was stopped) says so in plain
     words. Change the prompt and ask again.
   - The cost is shown before anything is sent, and the caps are checked.
2. **Take audition** (a Listen ticket). Hear each take and choose one of four. Every player has
   a volume slider; it is one volume for all players, kept between pages, so sounds are
   always compared at the same level. It changes only how loud the browser plays.
   - **Split:** keep it and split it into instrument stems.
   - **Use whole:** keep it and use the whole take as one stem, with no split (for a
     solo-instrument prompt).
   - **Change:** "not this, but close". The take is kept but not split; your tags and note go
     onto the next prompt. New takes are paid, with the cost shown first.
   - **Toss:** moved to `_to_delete`.
3. **Split** (the machine). The splitter separates the take into stems (drums, bass, other,
   vocals, guitar, piano). Near-silent stems (below −35 dBFS, usually bleed) are tucked away
   but can still be opened. A split needs free disk space; it is refused below `min_free_gb`.
4. **Stem pick** (a Listen ticket). Tick the stems worth a loop and give each a role (a
   suggested role is shown). A ticked stem with no role is refused. Unticked stems are moved
   to `_to_delete`.
5. **Conform** (the machine) turns each ticked stem into a loop in house format:
   resampled to 48 kHz; the best-matching stretch found (skipping each take's first and last
   2 s, which tend to swell in and fade out); cut to exactly the role's length in samples;
   joined with a 0.5 s equal-power crossfade; high-pass and pocket run round the loop;
   levelled to the role's target with true peak at or below −1 dBTP; written as 24-bit WAV
   and measured.
6. **Loop review** (a Listen ticket). For each loop: hear the join (the last seconds into the
   first) and three times round, read the measurements beside the player (length, loudness,
   true peak, peak-to-loudness, channels and mono fold loss, tone, join match, attacks per
   second, where in the stem it came from), and the flags. Then:
   - **Keep** (producer only): the loop goes into the pool, the Library and the ledger.
   - **Keep A:** after a Change, keep the earlier version instead.
   - **Toss:** moved to `_to_delete`.
   - **Change:** see below.
7. **Change.** Tick what should change, add a note (kept word for word) and, if useful, a
   time mark in the loop.
   - **brighter, darker, softer, louder, warmer, too noisy** are remade by conform, at no
     cost. The next page says in plain words what will change before anything runs, and the
     new version comes back beside the old one as an **A and B** listen, with every
     measurement that differs marked.
   - **slower, less busy, longer, shorter** change the music itself: they need new takes, with
     the cost shown first.
   - After **3** Change rounds on one sound, the ticket suggests keeping, tossing or trying
     another source.

Every kept loop gets a **ledger row** (in the database and in `data/ledger.jsonl`): the model,
date, prompt, take, split and loop fingerprints, the processing, and who approved it. Ledger
rows are never changed; a mistake is answered by a later correction row that names it.
Gemini loops are marked `origin: gemini`.

### Step 4. Listening tickets from the factory

Factory sessions write tickets in the producer's format (`LISTENING_TICKETS.md`) into
`listening_tickets_dir`. They appear on the Listen screen beside Order Desk's own tickets.

1. Open the ticket. Order Desk checks every audio file against the ticket's
   `MANIFEST.sha256` before playing it. A file that doesn't match is not played.
2. Play the sounds. Files play as they are: one step of a stepped file, or a file in sync
   with its `play_with` file.
3. Answer each question. The types are **pick one**, **pick any**, **pass or fail**, **keep or
   toss**, **pick a step** and **write a note**. Nothing is ticked for you.
4. Submit. Order Desk writes one answers file, `<ticket_id>.json`, in
   `listening_answers_dir`, once, and never changes it. An answer given without playing
   anything is flagged in the file.

Readings on a ticket are printed for you to read; they never decide anything.

### Step 5. Recorded sounds (optional)

Only if a role needs a recorded sound the factory doesn't have. On the order's **Recorded
sounds** page:

1. **Add a sound.** Either search freesound.org in your own browser, download the file, and
   paste its link with the file; or pick a file from a local sample library in the settings.
   Give it a set name.
2. **The licence** is checked against the factory's list. Allowed: **CC0**, **CC BY 3.0**,
   **CC BY 4.0** (these two need a credit), and **Iowa MIS terms**. Refused, with the reason:
   non-commercial (CC BY-NC), share-alike, Sampling+ and anything else. Attach the saved
   licence page where there is one. The file is pinned by its SHA-256 and kept byte for byte.
3. **Listen** opens a source audition ticket: tick the sounds worth trying.
4. **Make a trial bundle** for a set of ticked sounds. Order Desk writes it under
   `data/sources/bundles/` in the factory's format: the files, the licences, the lines for
   `assets/trial/MANIFEST.sha256` and `ledger-trial.csv`, and `copy-into-trial.sh`. **The
   producer runs that command in the workshop.** Order Desk never writes into the factory.

### Step 6. Engine check

Once the factory's delivery is in `factory_deliveries_dir` (and, with generative audio on,
some loops are accepted), open the order's **Engine check** page.

1. Pick the delivery's **Zone** folder. Order Desk lists its stems with the role each seems to
   be (from the factory's file names); fix any role that is wrong. Tick the accepted Gemini
   loops to put in.
2. Order Desk checks the zone against the engine's pool rules in plain words first: every role
   has a factory stem, at most 4 stems a role, one length a role, one sample rate.
3. The engine runs (the machine): a trial `scenes.json`, the engine's **stem check**
   (`prism_sweep --stem-check`: the readiness balance on every pool slice), the level
   calibration, and **four check mixes**:
   - Neutral: every dimension 0.5
   - Arousal 1.0, the rest neutral
   - Cognitive load 1.0, the rest neutral
   - Readiness 0, the rest neutral
4. **Check mix ticket** (Listen): pass or fail each mix, with a note.

**When a mix fails.** The check page says what to do next. It names the layers that mix
brings up (from the engine's own mapping), and the zone's stems in them, so the note can be
matched to a stem:

| Mix | What it moves | Look first at |
|---|---|---|
| Neutral | every layer at its resting level | any layer |
| Arousal 1.0 | pulse, lead and air come up, the sound gets brighter | pulse, lead, air |
| Cognitive load 1.0 | the bed comes up; pulse, lead and air drop back or out | bed |
| Readiness 0 | the sub comes up; the other layers come down | sub |

Then fix the stem where it was made: a **factory** stem (recorded sounds included) is changed
in the factory (for a level, lower its target level in its spec and make it again) and comes
back in a new delivery. An accepted **Gemini** loop can't be changed or taken out in Order
Desk yet: ask the developer. Then run a new engine check on the new zone folder and hear its
four mixes again. The failed check stays on record and can't go into a package.

A zone is ready for the package only when the stem check **passed** and **all four mixes were
passed by ear**. Nothing in the delivery or the engine is changed.

### Step 7. Package

On the order's **Package** page, pick the factory delivery. Each zone shows its passed and
heard check; pick the check for each zone and build.

Order Desk:
- checks the delivery against its own `SHA256SUMS.txt`, and that each factory stem is the very
  file its check heard and each Gemini loop is still accepted and unchanged;
- builds the package in a `.part` folder and gives it its final name only when every file has
  been read back against its checksum and every scene has loaded in the engine twice (as
  packaged, and with its Gemini files left out). It is whole or not at all.

```
data/packages/order-NNNN/<stamp>/
  factory/          the factory's delivery, byte for byte
  gemini/Zone N/    the Gemini loops, named by role, take and loop
  scenes.json       one engine scene per zone, the factory stem first in each role
  README.txt        zones, roles, which stems are Gemini-made, models and prompt dates
  record/           each zone's engine check, the mixes heard and who passed them; package.json with every pin
  SHA256SUMS.txt    every file above
```

With generative audio off, `scenes.json` excludes Gemini stems. A package made from stand-in
(test) audio is marked `_TEST`. **Verify** reads the package back at any time. **The producer
sends the package. Order Desk never does.**

---

## 5. When something stops

**A step failed.** The Orders screen lists **Failed steps** with the error, and the order page
lists **Failed requests** to Gemini with what each was charged. Fix the cause first (free disk
space, start the splitter, put the engine build in place, ...). Then:
- a failed Gemini request: ask for takes again. Audio that did come back is kept in the
  order's `takes/` folder and named in the order's log. A request cut off by a stop is never
  sent again by itself, because it may already have been charged;
- a failed engine check or package: ask for it again from its page;
- a failed split or conform: there is no button for it yet. It needs the job queued again,
  which is a debugging step (see `CLAUDE.md`, "A failed job").

**A runner stage stopped.** It shows one of these, with its reason:

| Status | Means |
|---|---|
| waits for the producer | A producer step: Brief in place, or Specs in place. |
| refused | Refused before it started. The reason says what to fix: the mode, a non-empty drafts folder, a missing listening folder, a cap. |
| needs a person | The call ended but something didn't hold up: a refused tool call, a limit reached, a result that doesn't match the workshop. |
| not trusted | The call loaded or signed in with something it shouldn't have. Nothing it reported is used. |
| interrupted | Order Desk or the laptop stopped during the call. Nothing runs again by itself. |
| spec issue, blocked, failed | As the factory session reported it. |

Open the stage: its calls, costs, turns and refused tool calls are listed there. Then the
producer chooses:
- **Resume** continues the same session. It is told that what was refused before may be
  allowed now, so it tries once more.
- **Start again** starts a new session.

Write down every stop (the stage, its reason, the refused commands). A refused command may
mean an allow list is too narrow; `docs/runner-allow-lists.md` lists the current lists.

**Pause.** The Orders screen has a switch that pauses the runner: no new call starts.

**After a restart** everything resumes where it stopped: every state change is saved as it
happens. A heavy job that was running runs again; a stage that was running is "interrupted"
and waits.

---

## 6. Rules the app keeps

- A person decides every sound. The app suggests and measures; it never keeps, ticks or
  accepts on its own.
- It never deletes. Tossed takes, unticked stems and rejected loops move to
  `data/_to_delete/`, for a person to remove.
- It never sends anything to a client. Its outside calls are Lyria (the Gemini lane) and the
  Claude Code sessions it starts. No client or venue name goes into a prompt.
- One heavy job at a time (split, conform, engine check, package), so the laptop stays usable.
- Every accepted loop has a ledger row. The ledger is append-only.
- It only reads the factory workshop. The sessions it starts work there under the workshop's
  own settings and sandbox; the producer's steps stay the producer's.

---

## 7. Where things are on disk

```
<data_dir>/
  orderdesk.sqlite            every order, ticket, job, stage, call and decision
  ledger.jsonl                the ledger, readable without the app
  orders/order-NNNN/
    takes/                    Lyria takes (and the raw file when it came lossy)
    splits/<take>/            the stems of each split
    loops/                    conformed loops (loop-takeNNN-<stem>-<role>[-rN].wav)
  sheets/<n>/                 a spec sheet (sheet.pdf, .docx or .txt), where its reading call runs
  sources/order-NNNN/         recorded sounds and their licences
  sources/bundles/            trial bundles for the factory
  checks/check-NNNN/          engine checks: scenes.json, results, check mixes
  packages/order-NNNN/<stamp>/  packages
  runner/                     the instructions each runner stage was given
  _to_delete/                 everything set aside, for a person to remove
```
