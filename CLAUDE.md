# server-logic-533

Server logic for the Duke FINTECH 533 trading system. Luffy is the Proxmox host. Sanji (CT 200) runs IB Gateway, the price job, and, once built, order resolution. Robin (CT 201) is Postgres. Nami keeps the LSEG options shopping list.

Paths are in [LAYOUT.md](LAYOUT.md). The rebuild record is [SETUP.md](SETUP.md), and [docs/setup.html](docs/setup.html) is the same record as a web page. The student order spec is [docs/order.html](docs/order.html).

## How we work

- Claude edits the local working tree. Jacob reviews, commits, and pushes. Do not commit or push unless he asks.
- A push to `main` that touches `server_files/`, `host_files/`, or `robin/` deploys to Luffy right away: `git reset --hard origin/main` in `/opt/server-logic-533`, then `host_files/deploy-server-logic.sh`.
  - `server_files/` is copied into CT 200 `/opt/trading/`. The 4pm price job runs that copy.
  - The `host_files/` LSEG scripts (loader, seeder, Nami) run straight from the Luffy checkout. A change to them is live as soon as the deploy finishes.
  - So anything under those three directories must be correct before it is pushed.
- When a change alters how the system runs, update SETUP.md, docs/setup.html, and LAYOUT.md in the same change.
- Tests: `python3 -m unittest discover -s tests -v`. Standard library only. Code that runs in CT 200 must also run on Debian's system Python (3.9+ syntax).
- Commits 001–108 are named after the old Grok patch files. Their names are in `git show 5ba15a7:patch-record.txt`. That workflow is retired.

## Rules

- No secrets in git or in a diff: student PATs, the robin_writer password, the IB login, the status-dispatch token, LSEG credentials, Tailscale keys, `HOMELAB_SSH_KEY`. Do not add `student_repos.json`, `robin_writer.password`, `github_token`, `status_dispatch.token`, `lseg_*` credential files, or any venv.
- Null stays null. Never invent a price, a Greek, or a missing field. Missing data is a visible outcome (`unresolved`), not a guess.
- Student files are untrusted input. One student's malformed file must never stop the run for the others.
- One IB Gateway session (paper, port 4002). The 4pm job holds it with client id 1. Another collector must not start a second Gateway while that job runs.
- One LSEG login. A session opened with `signon_control=True` signs every other session on that login out, including the GitHub Actions OI refresh. Schedule LSEG jobs so they do not overlap.
- Schedule: the IB price job runs at 16:00 America/New_York on market days. Sanji's order run is at 22:00 America/New_York on market days, chosen to stay clear of students' scripts (they commit around 06:00-07:00 ET). Luffy's clock is America/New_York, so cron lines are written in ET and daylight saving needs no change. 22:00 ET is already the next day in UTC, so Sanji must take the session date in America/New_York, never from a UTC clock. The OI refresh is at 07:41 UTC on GitHub so it never overlaps Sanji.
- Robin: `robin/schema.sql` is the base record and is applied once by hand. A schema change is a new forward migration, `robin/NNN-name.sql`, applied by hand. Never add a `DROP TABLE` for a table that holds data.
