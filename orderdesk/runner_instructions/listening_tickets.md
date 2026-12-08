# LISTENING_TICKETS.md (the producer's ticket rules, as Order Desk gives them to you)

Order Desk adds this file to the instructions of the stages that write or read listening
tickets. It is sections 2 to 8 of the producer's `LISTENING_TICKETS.md` (draft v0.1,
4 Dec 2026), word for word. The producer said yes to its section 10, questions 1 to 3.
Where it says `~/listening/tickets/` or `~/listening/answers/`, use the folders the note
after it names.

## 2. The two folders (the whole contract)

| Folder | Written by | Read by |
|---|---|---|
| `~/listening/tickets/` | Factory sessions only | Order Desk |
| `~/listening/answers/` | Order Desk only | Factory sessions |

`~/listening` is in WSL on the producer's laptop, outside both repos. Order Desk reads its path from its settings. Each side writes only its own folder and never changes or deletes a file the other side wrote.

## 3. A ticket

```
~/listening/tickets/<ticket_id>/
    ticket.json
    MANIFEST.sha256      one line per audio file: sha256, two spaces, path
    audio/<files>.wav
```

1. **Ticket id:** `<project>-<step>-<YYYYMMDD>-<HHMM>-<n>`, lower case ASCII, for example `lnl-brio-b7-20261204-1530-1`.
2. **Written whole or not at all:** the session writes into `~/listening/tickets/.tmp-<ticket_id>/` and renames it to `<ticket_id>/` as its last step. Order Desk ignores any name that starts with a dot.
3. **Audio is a copy, byte for byte:** WAV exactly as rendered or as the take is committed (48 kHz, 24-bit, mono or stereo as the stem). Never re-encoded, never a listening gain baked in. The copy's SHA-256 must equal the source's, and both go in `ticket.json`.
4. **A choice between sounds** comes as one stepped file where the factory already works that way (for example a level at -8, -10.5 and -13 LU in one file), with the times of each step in the ticket.
5. **Disk:** the session prints the ticket's total size and refuses to write it if less than 2 GB would be left free.

## 4. ticket.json (schema `r13.listening-ticket/1`)

| Field | Meaning |
|---|---|
| `schema` | Always `r13.listening-ticket/1` |
| `ticket_id` | As section 3 |
| `created` | ISO 8601 time with offset |
| `source` | `lane` (`factory`), `project`, `step`, `plan_section`, `workshop_head` (full commit), `mode` (`build` or `make`) |
| `title` | One line, plain words |
| `kind` | `instrument_check`, `source_audition`, `order_picks` or `general` |
| `waiting` | The stems that wait on this ticket. Nothing else waits |
| `notes` | How to listen: device, level, context. Plain words |
| `questions` | List, in the order to answer them. Must-listens first |

Each question:

| Field | Meaning |
|---|---|
| `id` | `q1`, `q2` and so on |
| `type` | `pick_one`, `pick_any`, `pass_fail`, `keep_toss`, `pick_step` or `note` |
| `prompt` | The question in plain words |
| `files` | Each file: `file` (path inside the ticket), `label`, `sha256`, `source_path` (path in the workshop), `listen_at` (times or joins to check, may be empty), `play_with` (an optional context file in the same ticket) |
| `options` | The labels to choose from. For `pick_step`: each step's `label`, `start` and `end` in the one stepped file |
| `default` | The suggested answer, already ticked on screen. Only a suggestion |
| `allow_change` | `true` if Change is offered. Default `true` |
| `readings` | Machine readings per label, printed beside the player (LUFS, true peak, joins and so on). Never used to decide |

## 5. The answers file (schema `r13.listening-answers/1`)

`~/listening/answers/<ticket_id>.json`, written by Order Desk through a temporary name and a rename, once per ticket. A second round is a new ticket, never a second answers file.

| Field | Meaning |
|---|---|
| `schema` | Always `r13.listening-answers/1` |
| `ticket_id` | Same as the ticket |
| `ticket_sha256` | SHA-256 of the `ticket.json` that was shown |
| `answered_by`, `role`, `answered_at` | Who listened (`producer` or `operator`), and when |
| `device` | Optional, what they listened on, in their words |
| `answers` | One per question: `id`; `answer` (a label, a list of labels, `pass`, `fail`, `keep`, `toss` or `change`); `note` (their words, may be empty); `heard` (each file played, with its `sha256`); `change` (only for `change`: `tags`, `text`, `time_marks`) |

Change tags: brighter, darker, softer, louder, slower, less busy, longer, shorter, warmer, too noisy.

## 6. What the session does

1. **At a listening stop:** write the ticket, then stop with `WAITING FOR TICKET <ticket_id>` and the usual stop message. No polling, no reminders, no wakeups.
2. **When told "answers ready: <ticket_id>":** read the answers file and refuse, changing nothing, if `ticket_sha256` does not match the ticket, if any `heard` SHA-256 does not match, or if a question has no answer.
3. **Record the answers word for word** where the plan records ear lines today, as `ear (<answered_by>, <date>): <answer>; <note>`.
4. **An operator's answer is a first pass.** Picks that lead to acceptance need `role: producer`. If an `order_picks` ticket was answered by an operator, the session writes a new ticket for the producer.
5. **On Change:** write in the stop message what will change, in plain words and numbers (for example "high-pass 90 Hz to 120 Hz"). Make the new version and write a new ticket with old and new side by side. A change that would touch a test, threshold, tolerance or house default stops for the producer's yes, as today. After 3 change rounds on one sound, propose another source instead of a fourth round.
6. **From picks:** the session drafts the picks file in today's form, `stem_id seed file sha256` one per line. Acceptance stays the producer's: review, promote, `accept.sh`.

## 7. What does not change

- The session never accepts, promotes or sends anything. The producer's guarded commands stay as they are.
- Nothing is deleted. Old tickets and answers stay until a person moves them to `_to_delete`.
- The old routine (copy command plus checklist in chat) still works when Order Desk is not running. Tickets are an extra way, not the only way.
- Stops that carry a command for the producer still go to the reviewer first.

## 8. Example

A make session picks between three pad seeds, then a level from a stepped file.

`~/listening/tickets/lnl-brio-b7-20261204-1530-1/ticket.json`:

```json
{
  "schema": "r13.listening-ticket/1",
  "ticket_id": "lnl-brio-b7-20261204-1530-1",
  "created": "2026-12-04T15:30:00+04:00",
  "source": {
    "lane": "factory",
    "project": "lobo-listone",
    "step": "B7",
    "plan_section": "notes/plan-brio.md section 31",
    "workshop_head": "0000000000000000000000000000000000000000",
    "mode": "make"
  },
  "title": "Brio Host pad: pick the seed, then its level",
  "kind": "order_picks",
  "waiting": ["LNL_Z3_HOST_pad"],
  "notes": "Headphones. Play q1 alone first, then with the zone mix.",
  "questions": [
    {
      "id": "q1",
      "type": "pick_one",
      "prompt": "Which pad sounds most even and real?",
      "files": [
        {"file": "audio/HOST_pad_seed0.wav", "label": "seed 0", "sha256": "<64 hex>", "source_path": "renders/brio-host/HOST_pad_seed0.wav", "listen_at": ["1:52 join"], "play_with": "audio/HOST_zone_mix.wav"},
        {"file": "audio/HOST_pad_seed1.wav", "label": "seed 1", "sha256": "<64 hex>", "source_path": "renders/brio-host/HOST_pad_seed1.wav", "listen_at": ["1:52 join"], "play_with": "audio/HOST_zone_mix.wav"},
        {"file": "audio/HOST_pad_seed2.wav", "label": "seed 2", "sha256": "<64 hex>", "source_path": "renders/brio-host/HOST_pad_seed2.wav", "listen_at": ["1:52 join"], "play_with": "audio/HOST_zone_mix.wav"}
      ],
      "options": ["seed 0", "seed 1", "seed 2"],
      "default": "seed 0",
      "allow_change": true,
      "readings": {
        "seed 0": "-22.0 LUFS, -3.4 dBTP, worst join -0.8 dB",
        "seed 1": "-22.0 LUFS, -3.1 dBTP, worst join -1.2 dB",
        "seed 2": "-22.0 LUFS, -3.6 dBTP, worst join -0.6 dB"
      }
    },
    {
      "id": "q2",
      "type": "pick_step",
      "prompt": "Which level sits best under the zone mix?",
      "files": [
        {"file": "audio/HOST_pad_levels.wav", "label": "stepped file", "sha256": "<64 hex>", "source_path": "renders/brio-host/HOST_pad_levels.wav", "listen_at": [], "play_with": ""}
      ],
      "options": [
        {"label": "-20 LUFS", "start": "0:00", "end": "0:40"},
        {"label": "-22 LUFS", "start": "0:40", "end": "1:20"},
        {"label": "-24 LUFS", "start": "1:20", "end": "2:00"}
      ],
      "default": "-22 LUFS",
      "allow_change": false,
      "readings": {}
    }
  ]
}
```

`~/listening/answers/lnl-brio-b7-20261204-1530-1.json`:

```json
{
  "schema": "r13.listening-answers/1",
  "ticket_id": "lnl-brio-b7-20261204-1530-1",
  "ticket_sha256": "<64 hex>",
  "answered_by": "Producer",
  "role": "producer",
  "answered_at": "2026-12-04T16:05:00+04:00",
  "device": "AirPods",
  "answers": [
    {
      "id": "q1",
      "answer": "change",
      "note": "seed 2 is closest but too bright next to the mix",
      "heard": [{"file": "audio/HOST_pad_seed2.wav", "sha256": "<64 hex>"}],
      "change": {"tags": ["darker"], "text": "seed 2, a little less top", "time_marks": ["0:42"]}
    },
    {
      "id": "q2",
      "answer": "-22 LUFS",
      "note": "",
      "heard": [{"file": "audio/HOST_pad_levels.wav", "sha256": "<64 hex>"}]
    }
  ]
}
```
