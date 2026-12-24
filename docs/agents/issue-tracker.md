# Issue tracker

Work items live in this repo as markdown files, not in GitHub Issues. `collab/README.md` is the full protocol.

- **Create a ticket:** copy `collab/tasks/_TEMPLATE.md` to `collab/tasks/open/T-YYYYMMDD-NN-slug.md`. A ticket that
  is blocked by, or derived from, another one names it in `parent:`.
- **Claim:** set `status: claimed` and `claimed_by:`, and open a draft PR.
- **Close:** set `status: done` and `git mv` the file to `collab/tasks/done/`.
- **Publish a spec:** `docs/superpowers/specs/YYYY-MM-DD-<topic>-design.md`, linked from the ticket.
- **Triage labels:** none. The `status:` values in the template are the only states.
- Every PR also appends an entry to `collab/log/<model>.md` (`collab/README.md` §4).

This repo is public: no secrets, personal data or raw data in a ticket.
