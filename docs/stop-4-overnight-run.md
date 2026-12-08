# The producer's run: one catalogue order overnight (step 3, stop 4, with step 2's last check)

One sitting on the producer's laptop: an evening to set up and start, and the next morning to
listen. Everything left for the producer is in this one run. Order Desk was built and tested
against a fake `claude`, then run for real on a test bench (WSL Ubuntu, a copy of the
workshop from export d146756). See `runner-allow-lists.md` for what the test bench found.

Order Desk never promotes, accepts, stores or delivers, never switches the factory's mode, and
never works in production. Those stay the producer's.

## A. Once, before the evening

1. **WSL Ubuntu and the workshop.** The workshop copy is `~/stem-factory-dev` and production
   is `~/stem-factory`, as today. The factory's sandbox needs `bubblewrap` and `socat`
   (`sudo apt install bubblewrap socat`); without them every call is refused before it
   starts (the sandbox fails closed).
2. **Claude Code in WSL.** `claude` at `~/.local/bin/claude`, signed in once with R13's plan
   (run `claude` in a WSL terminal). No API key anywhere. Order Desk drops every
   `ANTHROPIC_` and `CLAUDE` variable from its calls, and the login shell unsets any the
   profile sets.
3. **The listening folders,** in WSL:
   ```bash
   mkdir -p ~/listening/tickets ~/listening/answers
   ```
   `LISTENING_TICKETS.md` in force in the factory (the producer's draft v0.1, with his yes to
   section 10, questions 1 to 3).
4. **Order Desk on Windows,** as the README's "Run it" says, with `..\settings.toml` holding
   at least the following. `<user>` is the WSL user name.
   ```toml
   listening_tickets_dir = "//wsl.localhost/Ubuntu/home/<user>/listening/tickets"
   listening_answers_dir = "//wsl.localhost/Ubuntu/home/<user>/listening/answers"
   factory_workshop_dir = "//wsl.localhost/Ubuntu/home/<user>/stem-factory-dev"
   runner = "wsl"
   runner_wsl_distro = "Ubuntu"
   runner_workshop_wsl = "/home/<user>/stem-factory-dev"
   runner_production_dir = "/home/<user>/stem-factory"
   runner_model = "claude-opus-5-5"

   [[people]]
   name = "Producer"
   role = "producer"
   ```
   Keep the caps as `settings.example.toml` has them: USD 1 a sheet, 2 to draft specs, 3 a
   stem, 1 to read answers, 30 an order, 40 a day.
5. **For step 2's check** in the same sitting: the splitter on port 8000
   (`splitter = "http"`), and `prism_sweep.exe` with `prism_core.dll` in `engine_dir`.
6. **Read `runner-allow-lists.md`** and answer its three review points.

## B. The evening

1. **Make mode:** `bash scripts/mode.sh make` in the workshop. Every runner stage needs it.
2. **Start Order Desk** and pick your name.
3. **Spec sheet:** upload the client's sheet (PDF, Word or text). The reading runs by itself
   (cap USD 1). Check that each value has its quote from the sheet, answer its questions, and
   press Start. That makes the order.
4. **Factory lane:** on the order, start the lane with the project's id. Put the brief in
   `projects/<project>/brief/` in the workshop and commit it, then click **Brief in place**.
5. **Draft specs** runs by itself (cap USD 2). `drafts/<project>/` must be empty first. It
   drafts the project, runs the spec check, and commits its drafts and its STATUS.md line.
6. **Specs in place:** read "The specs beside the order" on the order page (every difference
   is marked), move the drafts into `projects/`, commit, review. Then tick
   the stems to make and click **Make overnight**.
7. **Leave it running:** laptop plugged in, lid open, Order Desk open. Start no split or
   conform: one heavy job at a time. Stems are made one at a time, each capped at USD 3, and
   each ends with an Order picks ticket.

## C. The next morning

1. **Listen:** on the Listen screen, open each factory ticket, play the variants, pick and
   submit.
2. **Read answers** runs by itself for each ticket (cap USD 1). It checks the hashes and drafts
   `reports/<project>/<stem>/picks.txt` and a STATUS.md line.
3. **Your own steps,** as today: review the picks, promote, `accept.sh`.

## D. If a stage stops

A stage shows **needs a person**, **refused**, **interrupted** or **not trusted** with its
reason. Open the stage: its calls, costs and refused tool calls are listed there. Nothing runs
again on its own.

- **Resume** continues the same session. It is told that what was refused before may be
  allowed now, so it tries once more.
- **Start again** starts a new session.
- **Refused before it started:** the reason says what to fix (the mode, an empty drafts
  folder, a listening folder, a cap).

Please write down every stop: the stage, its reason, and the refused commands as the stage
page shows them. A refused command may mean an allow list is too narrow; that is how the lists
were found.

## E. What to send back

- Each stage's cost and turns (on the stage pages) and the order's total.
- Every stop from D, and what you did.
- Your answers to the three points in `runner-allow-lists.md`.
- `claude --version` in WSL.
- Step 2's check: did the bridge, the splitter and the engine check work in the same sitting?

No client file, brief or audio needs to be sent.
