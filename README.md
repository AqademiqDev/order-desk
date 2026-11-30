# Order Desk

One desk for every stem we make (R13 Labs). A small web app that runs on a laptop and opens
in the browser. The plan is in `../R13 Order Desk Briefing v0.5.pdf`; step 1's build plan is
`../step-1-plan.md`.

**Status, 30 Nov 2026:** step 1, stops 1 and 2 are built.
- Stop 1 runs the Gemini lane on test data, with a fake generator and a fake splitter.
- Stop 2 adds the real splitter (Demucs `htdemucs_6s`, run locally) and a stand-in generator
  that plays back audio we already own in place of Gemini. Nothing goes to the network
  except the one-time download of the Demucs model weights.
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
| `orderdesk/lanes/` | The generator and splitter interfaces: the fake ones (stop 1), the stand-in generator (`local.py`) and the Demucs splitter (`demucs_splitter.py`, which calls `demucs_runner.py` in the Demucs environment). |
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
