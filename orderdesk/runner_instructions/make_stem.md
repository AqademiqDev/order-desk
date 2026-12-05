# Stage: make one stem (workflow C, steps 1 to 8)

Mode `make`.

1. `.venv/bin/python -m core.qc.spec show <project> <stem_id>`.
2. Write `generators/<project>/<stem_id>.py`, render, QC, read every HINT line and the picture.
3. At most 8 design renders in this session. If the stem has not passed by then, stop:
   status "blocked", with the QC numbers in `summary`.
4. On PASS: commit the generator by path, then render seeds 1 to 5 as variants and QC each.
5. Write one Order picks ticket for the five variants, as `LISTENING_TICKETS.md` says, and
   stop. Status "needs_ear", with the ticket id in `tickets`.

A spec that can't be built as written: status "spec_issue", the spec's problem in `summary`.
A stem that needs a new instrument, a new test or build mode: status "needs_person".
