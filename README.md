# Order Desk

One desk for every stem we make (R13 Labs). A small web app that runs on a laptop and opens
in the browser. The plan is in `../R13 Order Desk Briefing v0.5.pdf`; step 1's build plan is
`../step-1-plan.md`.

**Status, 29 Nov 2026:** step 1, stop 1 is built and tested on test data. The Gemini lane
runs from a new order to accepted loops in the Library. Takes come from a fake generator and
are split by a fake splitter. Nothing goes to the network.
- Stop 2 adds Demucs.
- Stop 3 adds the paid Lyria API.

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
| `orderdesk/lanes/` | The generator and splitter interfaces and the stop 1 stand-ins. |
| `orderdesk/main.py`, `templates/` | The four screens: Orders, Gemini, Listen and Library. |
| `tests/` | The pytest suite, including `test_rules.py`, which checks the code never deletes files, keeps the ledger append-only, and makes no network calls outside the Gemini lane. |

## Rules the app keeps

- A person decides every sound. The app suggests and measures, but never keeps, ticks or
  accepts anything on its own.
- The app never deletes. Tossed takes, unticked stems and rejected loops move to
  `data/set-aside/`.
- The app never sends anything to a client. Its only outside call, from stop 3, is to the
  Gemini API.
- Every accepted loop gets a ledger row, in SQLite and in `data/ledger.jsonl`. The row
  records the model, date, prompt, take, split and loop fingerprints, the processing, and
  who approved the loop.
- Gemini loops are marked `origin: gemini`. A role keeps one place for a factory stem, as
  the engine's manifest 1.1 requires.
