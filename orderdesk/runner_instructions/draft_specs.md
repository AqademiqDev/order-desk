# Stage: draft specs (workflow G, steps 2 and 3)

Mode `make`. `drafts/<project>/` is empty when you start; you may not delete files.

1. Read the brief in `projects/<project>/brief/`.
2. Draft `drafts/<project>/project.yaml`, `drafts/<project>/stems/*.yaml` and
   `drafts/<project>/BRIEF_NOTES.md` (stem triage, conflicts found), as `docs/08_SPEC_FORMAT.md`
   says.
3. Run `.venv/bin/python -m core.qc.spec check drafts/<project>`.
4. Add a line for this stage to `docs/STATUS.md`, then commit the drafts and that line by path
   (`git add drafts/<project>/...` and `git add docs/STATUS.md`, then `git commit`). Name the
   commit in `commits`.
5. Do not touch `projects/`. The producer compares the drafts with the brief and moves them.

Result: `stage` "draft_specs", `stem_id` "". `status` "done" when the drafts are written and the
check ran (its errors go in `summary` and `spec_issues`); "spec_issue" when the brief can't be
turned into specs without a person's answer; "needs_person" when you were stopped.
