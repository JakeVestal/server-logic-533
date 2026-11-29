# Trading stack layout

Where things are. How to rebuild and how a market afternoon runs is [SETUP.md](SETUP.md) and [docs/setup.html](docs/setup.html). How we work on the repo is [CLAUDE.md](CLAUDE.md).

## Host (Luffy)

- Proxmox host. GitHub Actions reaches it over Tailscale, as root.
- Repo checkout: `/opt/server-logic-533`. Actions resets this checkout to `origin/main` on deploy.
- Stable host scripts, installed by deploy: `/opt/trading`
- Dispatch token, not in git: `/opt/trading/status_dispatch.token` (mode 600)
- Afternoon log: `/var/log/update-price-history.log`
- Cron is not in git. The line is in SETUP.md.

## Container 200 (Sanji)

- Unprivileged LXC, hostname `sanji`, on `vmbr0`. Nesting is on.
- Runs the price program, IB Gateway through IBC, and Xvfb.

### `/opt/trading` inside CT 200

| Path | What it is |
|---|---|
| `update_prices.py` | Deployed copy of `server_files/update_prices.py`. Daily IB bars to student repos. Does not touch Robin. |
| `onboard.py` | Deployed copy of `server_files/onboard.py`. IB-based onboarding into Robin. Run by hand. |
| `sanji/` | Deployed copy of `server_files/sanji/`. Order grammar. Nothing runs it yet. |
| `student_repos.json` | Live subscription list. Mode 600. Not in git. |
| `robin_writer.password` | Password for the Robin writer. Mode 600. Not in git. |
| `price_run.json` | Last run summary. Not published. |
| `venv/` | Python virtualenv. Packages used by the job: `ib_insync`, `requests`, `psycopg[binary]`, `exchange_calendars`. |
| `github_token` | Legacy single token. Used only if `student_repos.json` is missing. Not the live path. |
| `subscribed_repos.txt` | Legacy repo list for that same fallback. A copy is in git at `server_files/subscribed_repos.txt`. |

### `/opt/ibc`

IB Controller. `gatewaystart.sh` starts Gateway. The paper login and API settings are in the IBC config on this container. They are not in git. Gateway listens on port 4002 when it is running.

### `/home/ibgateway`

Gateway settings, `Jts/`, and IBC logs. The user is `ibgateway`.

## Container 201 (Robin)

- Postgres database `robin`.
- Address `192.168.1.202:5432`, user `robin_writer`. The `ROBIN_HOST` and `ROBIN_PORT` constants are in `server_files/onboard.py` and the LSEG scripts in `host_files/`.
- `robin_writer` can SELECT, INSERT, and UPDATE.
- `student_ro` can SELECT. It has no login password yet.
- Schema record: `robin/schema.sql`. Apply once, by hand, with `/opt/trading/apply_robin_schema.sh`. Deploy does not apply it. Later changes are migrations `robin/NNN-*.sql`, applied by hand with psql.
- Tables today: `instruments`, `vendor_ids` (IB conid or LSEG RIC to instrument), `instrument_details`, `daily_bars`, `equity_volatilities`, `option_greeks` (empty), `tracked_underlyings`, `admission_events`, `options_shopping_list`, and `option_bars`. The legacy `assets` and `price_bars` tables remain, and nothing writes to them now.
- `schema.sql` drops nothing. The apply script still refuses when `price_bars` has rows unless `--force` is passed.

## Luffy host: LSEG pipeline

These run on Luffy itself, not in a container, straight from the checkout at `/opt/server-logic-533/host_files/`. How the watcher, the options seeder, and Nami are started (systemd, cron, or by hand) is not recorded yet.

| Path | What it is |
|---|---|
| `/opt/trading/lseg-venv/` | Python venv for the LSEG scripts: `lseg-data`, `pandas`, `psycopg`, `pytz`. |
| `/opt/trading/lseg_app_key`, `lseg_username`, `lseg_password` | LSEG platform login, one value per file. Not in git. |
| `/opt/trading/data_dump/` | Seed CSVs waiting to load. `processed/` holds the ones that loaded. |
| `lseg-dump-watcher.service` | systemd unit from `host_files/`. Runs `watch_data_dump.sh`, which runs the loader when a seed CSV lands. |

## Repo

| Path | What it is |
|---|---|
| `server_files/update_prices.py` | Price program. Deploy copies `server_files/` into CT 200 `/opt/trading/`. |
| `server_files/subscribed_repos.txt` | Legacy fallback list. The live list is `student_repos.json` on CT 200. |
| `host_files/update_price_history.sh` | Afternoon job. Installed to `/opt/trading/update_price_history.sh`. |
| `host_files/deploy-server-logic.sh` | What the deploy workflow runs after it updates the checkout. |
| `host_files/apply_robin_schema.sh` | Applies `robin/schema.sql`. |
| `host_files/publish_status.sh` | Asks GitHub to run the Luffy status workflow. |
| `host_files/dashboard_status.sh` | Builds the dashboard JSON. Run on Luffy by that workflow. |
| `host_files/add_repo.sh` | Add one student repo and PAT. |
| `host_files/update_pat.sh` | Replace one student PAT, then print it masked. |
| `host_files/view_repos.sh` | List subscribed URLs with tokens masked. |
| `host_files/remove_repo.sh` | Remove one URL. |
| `host_files/delete_repo.sh` | Remove every URL containing a search string. |
| `robin/schema.sql` | Database record. |
| `docs/index.html` | Dashboard. |
| `docs/order.html` | Student spec for `positions.json` and `open_orders.json`. Not executed yet. |
| `docs/status.json` | Written by the Luffy status workflow. Do not edit it by hand. |
| `docs/setup.html` | Same recreation record as SETUP.md. |
| `docs/site.js` | Nav bar. |
| `docs/.nojekyll` | Pages serves the files as they are. |
| `.github/workflows/deploy.yml` | Deploy to Luffy. |
| `.github/workflows/status.yml` | Luffy status. SSH action is `appleboy/ssh-action@v1.2.5`. |
| `server_files/onboard.py` | IB-based onboarding into Robin. Writes `daily_bars.adj_close` and `adj_factor`, which no migration creates. |
| `server_files/sanji/orders.py` | Order grammar from `docs/order.html`: parse, validate, resolve expiry, strike, and limit, and the fill rule. Pure functions. |
| `tests/` | Unit tests. `python3 -m unittest discover -s tests -v`. |
| `host_files/lseg_dump_to_robin.py` | Loads seed CSVs from `data_dump` into Robin. |
| `host_files/watch_data_dump.sh`, `host_files/lseg-dump-watcher.service` | Watcher that runs the loader. |
| `host_files/seed_equity_and_identifiers.sh`, `.py` | LSEG equity seed. Writes CSVs to `data_dump`. |
| `host_files/nami_shopping_list.py`, `.sh` | Nami. Builds `options_shopping_list` from LSEG chains. |
| `host_files/options_seeder.py` | Loops over the shopping list and writes options CSVs to `data_dump`. |
| `host_files/lseg_diag.py`, `host_files/lseg_quote_probe.py` | LSEG diagnostics. Read-only. |
| `host_files/luffy_audit.sh` | Read-only snapshot of Luffy, CT 200, and Robin. |
| `host_files/ibgateway_session.sh` | Gateway start and stop helpers. The afternoon job does not use them. |
| `robin/NNN-*.sql` | Forward migrations, applied by hand. |
| `nightly_refresh.py` | AAPL open-interest plots. Runs on GitHub Actions, not Luffy. |
| `.github/workflows/oi-plots.yml` | Nightly OI refresh at 07:41 UTC, often hours late. Uses the LSEG Actions secrets. |
| `.github/workflows/pages.yml` | Pages deploy. |
| `CLAUDE.md` | How we work on this repo. |

## Not in git

`student_repos.json`, `robin_writer.password`, `github_token`, `status_dispatch.token`, the LSEG credential files, both venvs, `data_dump/`, the IBC config, and the cron line.
