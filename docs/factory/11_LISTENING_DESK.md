> **Replaced (4 Dec 2026).** This format (`orderdesk.ticket/1`) is retired. Order Desk now reads the producer's listening tickets, LISTENING_TICKETS.md (`r13.listening-ticket/1` and `r13.listening-answers/1`). See REPLY_LISTENING_TICKETS.md. Kept for the record only: do not copy this file into the factory.

# The listening desk

**Proposed for the stem factory by Order Desk, step 2 stop 2 (3 Dec 2026).** The human copies
this file to `docs/11_LISTENING_DESK.md` in the workshop, adds the line in
`CLAUDE_md_line.txt` to `CLAUDE.md`, commits, reviews and promotes as usual (workflow H).
Nothing in `core/`, `scripts/` or `config/` changes.

## Why

Today a listening check is a relay of hand steps:
1. Claude writes a copy command.
2. The human runs it into Downloads.
3. Claude writes a checklist in chat.
4. The human listens and pastes the answers back.
5. Claude records them.

With the desk, Claude writes one ticket with its audio into a folder. The human hears it on
Order Desk's Listen screen and answers with clicks. Claude reads the answers from a file. The
answers stay word for word, as today.

## Folders

All inside the workshop, under `renders/`, so they are never committed (`renders/` is in
`.gitignore`). Claude may write here in build and make mode.

| Folder | Who writes it | What it holds |
|---|---|---|
| `renders/_desk/inbox/<ticket_id>/audio/` | Claude | Copies of the files to judge (never moved, never edited after the ticket is written) |
| `renders/_desk/inbox/<ticket_id>/ticket.json` | Claude, last | The questions. Its presence tells the desk the ticket is ready |
| `renders/_desk/answers/<ticket_id>.json` | Order Desk only | The human's answers, written once |
| `renders/_desk/done/<ticket_id>/` | Claude | The ticket, moved here after its answers are recorded |

Claude never writes in `answers/`. Order Desk never writes anywhere but `answers/`.

## Making a ticket (Claude)

1. Render what the human must hear, at the stem's real length, as for any listening check.
2. Choose a ticket id: letters, digits, dot, dash and underscore, for example
   `hotel-2-ear-stop-1`. A new round of questions gets a new id. A ticket is never rewritten.
3. Copy each file into `renders/_desk/inbox/<ticket_id>/audio/`. Then take each copy's SHA-256.
4. Write the ticket as `ticket.json.part`, then rename it to `ticket.json`. The rename comes
   last, so the desk never sees half a ticket.
5. Tell the human: "Ticket `<ticket_id>` is on the listening desk." Then stop and wait, as at
   any listening check.
6. When the human says it is answered:
   - read `renders/_desk/answers/<ticket_id>.json`;
   - check that its `ticket_sha256` equals the SHA-256 of your `ticket.json`;
   - record every answer and note word for word where you would record pasted answers today
     (the plan's "Answered" section).
7. Move `inbox/<ticket_id>/` to `done/<ticket_id>/`.

Copy LISTEN FOR lines and deferred lines word for word from the QC report. As always,
describe no sound: the ticket's text says what to judge, never how something sounds.

## The ticket

```json
{
  "schema": "orderdesk.ticket/1",
  "id": "hotel-2-ear-stop-1",
  "from": "factory",
  "project": "hotel-lobby",
  "kind": "instrument_check",
  "title": "Recorded piano: which take set",
  "context": "Demos at the stem's real length, alone.",
  "questions": [
    {"id": "q1", "type": "pick_one", "text": "Which set sounds most like a soft felt piano?",
     "options": [
       {"id": "grand", "label": "Grand, felt", "audio": "audio/grand_felt.wav", "sha256": "<64 hex>"},
       {"id": "upright", "label": "Upright, soft", "audio": "audio/upright_soft.wav", "sha256": "<64 hex>"}]},
    {"id": "q2", "type": "tick_lines", "text": "LISTEN FOR, on the pad",
     "audio": "audio/HTL_Z1_R1_seed_1.wav", "sha256": "<64 hex>",
     "lines": ["Must not sound like rain, wind, sea, hiss or static", "No join can be heard"],
     "listen_at_s": [0, 85.5]}
  ]
}
```

| Field | Rule |
|---|---|
| `schema` | `orderdesk.ticket/1` |
| `id` | The folder's name |
| `kind` | `instrument_check`, `source_audition`, `order_picks`, `finals`, `check_mix` or `other` |
| `title`, `context` | Plain words: what this check settles |
| `questions` | One or more, each with a unique `id`, a `type`, a `text` and its audio |
| `audio`, `sha256` | A path under `audio/` in the ticket folder (`.wav` or `.flac`) and its SHA-256. The desk refuses a ticket whose audio changed |
| `default` | Optional. The answer if the human leaves the question as it is |
| `listen_at_s` | Optional. Seconds to listen at, for example the join |

### Question types

| `type` | Asks | The answer's `value` |
|---|---|---|
| `keep_toss_change` | Keep, toss or change one sound | `keep`, `toss` or `change`. A change adds `{"tags", "text", "time_s"}` |
| `pick_one` | Pick one of several (`options`, each with its audio) | The option id |
| `tick_any` | Tick any of several | A list of option ids |
| `pass_fail` | Pass or fail; a fail needs a note | `pass` or `fail` |
| `pick_level` | Pick a level from stepped versions (`options`) | The option id |
| `tick_lines` | Tick each listening line (`lines`); an unticked line needs a note | Each line word for word with `ticked` true or false |

Change tags are brighter, darker, softer, louder, slower, less busy, longer, shorter, warmer
and too noisy. A change in a factory ticket is an instruction to Claude, like a pasted note
today: Claude changes the generator, never the audio, and writes a new ticket.

## The answers

```json
{
  "schema": "orderdesk.answers/1",
  "ticket": "hotel-2-ear-stop-1",
  "ticket_sha256": "<the SHA-256 of ticket.json when it was answered>",
  "by": "Producer",
  "role": "producer",
  "at": "2026-12-04T10:12:00+00:00",
  "answers": [
    {"question": "q1", "type": "pick_one", "value": "grand", "note": "the upright buzzes"},
    {"question": "q2", "type": "tick_lines",
     "value": [{"line": "Must not sound like rain, wind, sea, hiss or static", "ticked": true},
               {"line": "No join can be heard", "ticked": true}], "note": ""}
  ]
}
```

## What the desk never does

- It never accepts, stores or delivers a stem. Acceptance stays in production, by the human
  (`scripts/accept.sh`), and its LISTEN FOR ticks stay there too.
- It never writes into the workshop outside `renders/_desk/answers/`, and never into
  production.
- It never judges a sound. Readings may sit beside a player; the human's click decides.
