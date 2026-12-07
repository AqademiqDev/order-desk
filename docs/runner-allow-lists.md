# Runner allow lists: the refusals from the test bench, and the lists for review

Written 7 Dec 2026 from the real calls on the test bench (WSL Ubuntu, `~/stem-factory-dev`,
Claude Code 2.1.337, order "Airport Lounge (test)", project `airport-lounge`). The producer
reviews these lists in the final run on his laptop. Nothing here is from the producer's own
factory.

## Every refusal, and what was done

| Call | Stage | Refused | What was done |
|---|---|---|---|
| 6 Dec, 1 | draft specs | `sed ...; git rm ... && ls ...` (one compound command, deleting old drafts) | Nothing. No call may delete files; draft specs now needs an empty `drafts/<project>/`. |
| 6 Dec, 2 | draft specs | a `for` loop of `grep` and `cat` over the accepted airport specs | Nothing. Compound commands stay refused; the Read tool does the same. |
| 6 Dec, 2 | draft specs | Edit `docs/STATUS.md` | Allowed since 98477e7. |
| 6 Dec, 2 | draft specs | `git add <drafts> docs/STATUS.md && git commit ...` | `git add drafts/<project>/*`, `git add docs/STATUS.md` and `git commit *` allowed since 98477e7, each as a command of its own. |
| 7 Dec, 4 | make stem | a `for` loop of renders and QC with pipes | Nothing. It then ran each command on its own. |
| 7 Dec, 4 to 6 | make stem | `sha256sum` on the ticket's copies in `~/listening/tickets/.tmp-<id>/audio/` (7 times over 3 calls) | The tickets folder is added with `--add-dir`, and `sha256sum` rules naming the tickets folder are in the list. Both came in together and the next call passed; which one was needed is not known, so both stay. |
| 7 Dec, 7 | make stem | Edit `docs/STATUS.md` | Allowed now: the factory updates STATUS.md at the end of every task. |
| 7 Dec, 9 | read answers | Write `reports/<project>/<stem>/picks.txt` | `Edit(./reports/<project>/**)` allowed now. |
| 7 Dec, 10 | read answers | `sha256sum` on the answers file and the ticket's `ticket.json` | The ticket's files: as above. The answers file is not hashed: the ticket rules ask for the hashes of the ticket's files only. The session reads the answers file with the Read tool, which works without adding the folder. |

The answers folder is never added with `--add-dir` (decided 7 Dec 2026, after the side chat
had added it): an added folder may widen what the sandbox lets a session write, and the
answers are the producer's ears. Only the Listen screen writes there.

## Changes from the same runs

- Claude Code matches no `Write(path)` allow rule (2.1.337 says so in its debug log); an
  `Edit(path)` rule covers the Write tool too. Every `Write(...)` rule is gone.
- A factory stem id keeps its case (`LNG_Z1_R1_pad`). Make overnight had refused every
  upper-case id.
- Draft specs, resumed on 7 Dec, made no commit: it remembered that the commit had been
  refused the day before and did not try again, although it was allowed by then. A call the
  producer resumes is now told that what was refused may be allowed now, and to try once more,
  as a command of its own. The drafts of 6 Dec are still uncommitted on the test bench.

## The lists, as Order Desk passes them

`<project>` is the order's project, `<tickets>` the tickets folder as the session sees it
(`/home/<user>/listening/tickets`). Every call also has the deny list (`git push`, `sudo`,
`bash scripts/*`, `pip`, `apt`, `apt-get`, `npm`, `curl`, `wget`, WebFetch, WebSearch), the
workshop's own deny rules, and the workshop's sandbox.

Every stage: `Read`, `Glob`, `Grep`, `Bash(cat .factory-mode)`, `Bash(git status)`,
`Bash(git status *)`, `Bash(git log *)`, `Bash(git diff *)`.

**Draft specs:** `Edit(./drafts/<project>/**)`, `Edit(./docs/STATUS.md)`,
`Bash(.venv/bin/python -m core.qc.spec check *)`, `Bash(git add drafts/<project>/*)`,
`Bash(git add docs/STATUS.md)`, `Bash(git commit *)`.

**Make stem:** the ticket rules below, and `Edit(./generators/<project>/**)`,
`Edit(./docs/STATUS.md)`, `Bash(.venv/bin/python -m core.qc.spec show *)`,
`Bash(.venv/bin/python -m core.qc.run *)`, `Bash(.venv/bin/python generators/<project>/*)`,
`Bash(git add generators/<project>/*)`, `Bash(git commit *)`.

**Read answers:** the ticket rules below (an answer may go on to the producer as a new ticket),
and `Edit(./drafts/<project>/**)`, `Edit(./reports/<project>/**)`, `Edit(./docs/STATUS.md)`.

**Ticket rules (make stem and read answers):** `Edit(//<tickets>/.tmp-*/**)`,
`Bash(df -k <tickets>)`, `Bash(mkdir -p <tickets>/.tmp-*)`,
`Bash(cp renders/<project>/* <tickets>/.tmp-*)`, `Bash(sha256sum *)`,
`Bash(sha256sum <tickets>/.tmp-*)`, `Bash(sha256sum <tickets>/*)`,
`Bash(du -sb <tickets>/.tmp-*)`, `Bash(mv <tickets>/.tmp-* <tickets>/*)`. The session's sandbox
may write the tickets folder (`sandbox.filesystem.allowWrite`) and nowhere else outside the
workshop.

## For the producer's review

1. Make stem may run its own generator code (`generators/<project>/*`), which it may also
   write. So for make stem the real limit on writes is the sandbox (the workshop and the
   tickets folder), not the allow list. A `*` in a rule also matches spaces, so `cp` and `mv`
   could name more than one path; the sandbox bounds them the same way.
2. `git commit *` lets draft specs and make stem commit whatever they have staged. They stage
   only by the paths above.
3. Should make stem commit its STATUS.md line? Today it may edit it but not `git add` it; read
   answers left its line uncommitted for the producer's review.

## Costs on the test bench (Claude Code's estimates, not the bill)

| Stage | Calls | USD per call | USD in all |
|---|---|---|---|
| Draft specs, 6 Dec | 2 (one refused at `git rm`, one drafted) | 0.58, 0.75 | 1.33 |
| Draft specs, resumed 7 Dec | 1 | 0.54 | 0.54 |
| Make stem `LNG_Z1_R1_pad` | 5 (1 first, 4 resumed after refusals) | 0.78, 0.11, 0.06, 0.29, 0.12 | 1.35 |
| Read answers | 3 (1 first, 2 resumed after refusals) | 0.73, 0.14, 0.12 | 0.99 |

The make stem call designed nothing new: the generator was already there from the export, so
USD 0.78 is not the cost of a stem that needs a new generator. The first read answers call
cost USD 0.73 in 6 turns, because it resumes the whole make session.

Caps (item 3, 7 Dec 2026): make stem stays at USD 3 until a stem with a new generator has been
measured; read answers stays at USD 1, since a cap of USD 0.50 would have stopped its first
call; draft specs USD 2, the order USD 30, the day USD 40, unchanged.
