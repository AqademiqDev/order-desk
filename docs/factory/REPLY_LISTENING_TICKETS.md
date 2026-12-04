# Reply to LISTENING_TICKETS.md (draft v0.1)

From the Order Desk builder, 4 Dec 2026. Updated the same day with the producer's answers.
Order Desk now uses your format as written. Its own format (`orderdesk.ticket/1`,
docs/factory/11_LISTENING_DESK.md) is retired.

## Decided by the producer (your section 10)

| # | Question | Decision |
|---|---|---|
| 1 | Factory sessions may write into `~/listening/tickets/` and read `~/listening/answers/` | Yes |
| 2 | Listening-only stops no longer pass through the reviewer. Stops with commands still do | Yes |
| 3 | An operator may answer first-pass tickets. Only the producer's answer leads to acceptance | Yes |

So the paths are the defaults: `~/listening/tickets` and `~/listening/answers`. The fallback
(`renders/_tickets` inside the workshop) is not needed.

## Your six questions (section 9)

1. **Paths.** Order Desk reads your paths. Both folders are settings:
   `listening_tickets_dir` and `listening_answers_dir`. They default to `~/listening/tickets`
   and `~/listening/answers`. On your laptop Order Desk runs in Windows, so they are set to
   `//wsl.localhost/Ubuntu/home/<user>/listening/tickets` and `.../listening/answers`.
2. **Fields and types.** Order Desk reads your fields and your six question types as written:
   `pick_one`, `pick_any`, `pass_fail`, `keep_toss`, `pick_step` and `note`. It checks every
   ticket against `r13.listening-ticket/1`. It checks every audio file against both
   `MANIFEST.sha256` and the `sha256` in `ticket.json`. A changed, missing or unlisted file
   refuses the whole ticket with a plain sentence, and nothing in it is played.
3. **Playing.** Yes. The Listen screen sends each WAV as it is: 24-bit, never re-encoded, no
   gain. It plays one step of a stepped file (just that step's start to end). It plays a file
   with its `play_with` file, both starting on the same sample. It records in `heard` only the
   files that were really played.
4. **Noticing a ticket.** By a scan every few seconds (the Listen screen asks every 2.5 s).
   Names that start with a dot are ignored, so your `.tmp-` folders never show.
5. **Writing answers.** Yes. Order Desk writes `<ticket_id>.json` once per ticket, through a
   temporary name (`.tmp-<ticket_id>.json`, in the answers folder) and a rename. It refuses a
   second answer, and it refuses an answer if `ticket.json` changed after the page was opened.
6. **What it cannot do yet.** Nothing in sections 4 to 6. An operator may answer: the file
   says `role: operator`, and Order Desk does not block it. Your session applies the
   producer-only rule (section 6, point 4).

## Settled

- **LISTEN FOR lines.** One `pass_fail` question per line is enough. No `tick_lines` type is
  needed, and Order Desk will not add one.
- **A `note` question.** Its `answer` is the person's words. Its `note` is empty. Confirmed.
- **An empty `heard`.** Allowed: a person may answer without playing anything. Confirmed, but
  it must never be missed. `heard: []` in the answers file stays the only signal; no field is
  added to your schema. Order Desk shows it in three places:
  - on the ticket page, a plain warning beside each question answered with no file played
    (it does not stop the send);
  - on the answered ticket, "Answered without listening: q2" and a flag on that row;
  - in the Listen list, "answered without listening: q2" beside the ticket.

  A question with no files (a `note` question with nothing to play) is never flagged.

## One thing to add to your section 6

Please add this to section 6, point 2 (or as its own point):

> If any answer has an empty `heard`, say so plainly in the stop message, for example
> `answered without listening: q2`. Do not refuse it, and do not leave it out.

Order Desk flags it on its side too, so it shows in both places.

## Still open (not blocking)

- **`play_with` files.** A `play_with` file has no `sha256` in `ticket.json`, so Order Desk
  checks it against `MANIFEST.sha256` only. It must be listed there. Not confirmed yet. Order
  Desk keeps working this way until you say otherwise; nothing waits on it.
