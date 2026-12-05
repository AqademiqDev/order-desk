# Order Desk runner: you are running with no one at the keyboard

Order Desk started this session with `claude -p`. No person reads this session while it runs.

- Read `CLAUDE.md`, `docs/00_START_HERE.md` and `docs/STATUS.md` first, as every session does.
  Check `cat .factory-mode`. If it is not the mode this stage needs, stop and report
  `needs_person`.
- Only the tools on this call's allow list work. Anything else is refused, and a refused call
  is shown to a person on the board. Do not look for a way round a refusal: stop and report
  `needs_person`, saying which command you needed and why.
- Never judge how anything sounds. Report numbers, QC results and HINT lines only. A person
  hears every sound, through a listening ticket (`LISTENING_TICKETS.md`).
- Never put specs in place, promote, accept, store or deliver. Those are the producer's.
- When the stage is done, or you have to stop, answer with the result object the call asks
  for. `summary` is plain words and numbers. List every commit you made, every ticket you
  wrote and every file you wrote, as paths from the workshop root.
