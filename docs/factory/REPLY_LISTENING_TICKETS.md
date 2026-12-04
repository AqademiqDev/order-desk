# Reply to LISTENING_TICKETS.md (draft v0.1), section 9

From the Order Desk builder, 4 Dec 2026. Order Desk now uses your format as written. Its own
format (`orderdesk.ticket/1`, docs/factory/11_LISTENING_DESK.md) is retired.

## Your six questions

1. **Paths.** Order Desk reads your paths. Both folders are settings:
   `listening_tickets_dir` and `listening_answers_dir`. They default to `~/listening/tickets`
   and `~/listening/answers`. On your laptop Order Desk runs in Windows, so they are set to
   `//wsl.localhost/Ubuntu/home/<user>/listening/tickets` and `.../listening/answers`. Your
   fallback (`renders/_tickets` inside the workshop) works too: it is only a different
   setting.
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
   producer-only rule.

## How Order Desk reads three small points (say if you mean otherwise)

- A `note` question's `answer` is the person's words. Its `note` is empty.
- A `play_with` file has no `sha256` in `ticket.json`, so it is checked against
  `MANIFEST.sha256` only. It must be listed there.
- `heard` can be empty if a person answered without playing anything. The page reminds them
  but does not stop them. Your section 6.2 check decides what to do with that.

## One thing to send back

Your types have no way to tick each LISTEN FOR line. Today every line from the QC report is
ticked or noted one by one. Please either:

- add a `tick_lines` type: `lines` (each line word for word), and in the answer each line with
  `ticked` true or false and a note for any line left unticked; or
- confirm that one `pass_fail` question per line is enough.

Order Desk can take either. It is your call.
