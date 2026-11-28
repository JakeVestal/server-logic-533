#!/usr/bin/env bash
# Read-only snapshot of Luffy, Sanji (CT 200), and Robin (CT 201).
# Changes nothing: Robin queries run in a read-only transaction.
# Prints no secret values. Credential files are listed by name, mode, and
# size only, and anything that looks like a GitHub token is masked.
#
# Run on Luffy as root:
#   bash /opt/server-logic-533/host_files/luffy_audit.sh 2>&1 | tee /tmp/luffy_audit.txt
#
# No set -e: one failed check should not hide the rest.
set -uo pipefail

mask() { sed -E 's/(github_pat_|ghp_|gho_|ghs_)[A-Za-z0-9_]+/\1***MASKED***/g'; }
section() { echo; echo "===== $* ====="; }

section "host"
hostname
date
timedatectl 2>/dev/null | grep -i 'time zone' || cat /etc/timezone 2>/dev/null
uptime

section "repo checkout on Luffy"
git -C /opt/server-logic-533 log --oneline -3
git -C /opt/server-logic-533 status --short | head -20

section "root crontab and /etc/cron.d"
crontab -l 2>&1 | mask
for f in /etc/cron.d/*; do
  [ -f "$f" ] || continue
  echo "--- $f"
  grep -vE '^\s*(#|$)' "$f" | mask
done

section "systemd units and timers for this stack"
systemctl list-unit-files --no-pager 2>/dev/null | grep -Ei 'lseg|nami|seeder|robin|sanji|trading' || echo "(none)"
systemctl list-timers --all --no-pager 2>/dev/null | grep -Ei 'lseg|nami|seeder|robin|sanji' || echo "(no timers)"
systemctl status lseg-dump-watcher --no-pager 2>&1 | head -12

section "lseg-dump-watcher journal (last 40)"
journalctl -u lseg-dump-watcher --no-pager -n 40 2>&1 | mask

section "LSEG-related processes"
ps -eo pid,etime,args | grep -Ei 'options_seeder|nami|seed_equity|lseg|watch_data_dump|inotifywait' | grep -v grep || echo "(none running)"

section "tmux / screen sessions"
tmux ls 2>&1
screen -ls 2>&1 | head

section "/opt/trading on host (names, modes, sizes only)"
ls -la /opt/trading

section "lseg venv"
/opt/trading/lseg-venv/bin/python3 -V 2>&1
/opt/trading/lseg-venv/bin/pip list 2>/dev/null | grep -Ei '^(lseg|pandas|numpy|psycopg|pytz|plotly|exchange)' || echo "(pip list failed)"

section "data_dump"
ls -la /opt/trading/data_dump 2>&1 | head -40
echo "processed/: $(ls /opt/trading/data_dump/processed 2>/dev/null | wc -l) files; newest:"
ls -t /opt/trading/data_dump/processed 2>/dev/null | head -5

section "newest options CSV (header + 2 rows, 600 chars each)"
f=$(ls -t /opt/trading/data_dump/options-seed-*.csv /opt/trading/data_dump/processed/options-seed-*.csv 2>/dev/null | head -1)
if [ -n "$f" ]; then
  echo "$f ($(wc -l < "$f") lines)"
  head -3 "$f" | cut -c1-600
else
  echo "(no options CSV found)"
fi

section "price job log: run starts, errors, results (last 80 matching lines)"
ls -la /var/log/update-price-history.log 2>&1
grep -nE 'Waiting for CT|ERROR|did not|closed today|Result:|Total:' /var/log/update-price-history.log 2>/dev/null | tail -80 | mask

section "CT 200 (Sanji)"
pct status 200
pct exec 200 -- bash -c '
  echo "timezone: $(cat /etc/timezone 2>/dev/null)   now: $(date)"
  echo "system python: $(python3 -V 2>&1)"
  echo "venv python:   $(/opt/trading/venv/bin/python -V 2>&1)"
  /opt/trading/venv/bin/pip list 2>/dev/null | grep -Ei "^(ib.insync|requests|psycopg|exchange.calendars|lseg|pandas|numpy)"
  echo
  ls -la /opt/trading
  echo
  echo "price_run.json:"
  cat /opt/trading/price_run.json 2>&1
  echo
  python3 -c "import json; print(len(json.load(open(\"/opt/trading/student_repos.json\"))), \"entries in student_repos.json\")" 2>&1
  echo "disk: $(df -h /opt | tail -1)"
  free -m | head -2
  printf "Robin 192.168.1.202:5432 reachable: "
  timeout 3 bash -c "</dev/tcp/192.168.1.202/5432" 2>/dev/null && echo yes || echo no
  echo "IBC settings (non-secret keys only):"
  grep -E "^(ExistingSessionDetectedAction|TradingMode|OverrideTwsApiPort|ReadOnlyApi|AcceptIncomingConnectionAction)=" /opt/ibc/config.ini 2>&1
'

section "CT 201 (Robin)"
pct status 201
pct exec 201 -- su - postgres -c "psql -X -d robin -P pager=off" << 'SQL'
SET default_transaction_read_only = on;
\pset footer off

\echo '--- encoding'
SELECT current_setting('server_encoding') AS server_encoding,
       pg_encoding_to_char(encoding) AS robin_db_encoding
FROM pg_database WHERE datname = 'robin';

\echo '--- which hand-applied migrations are in place'
SELECT m.item, m.present FROM (VALUES
  ('072 instrument_details.primary_ric', EXISTS (SELECT 1 FROM information_schema.columns WHERE table_name = 'instrument_details' AND column_name = 'primary_ric')),
  ('072 daily_bars.vwap',                EXISTS (SELECT 1 FROM information_schema.columns WHERE table_name = 'daily_bars' AND column_name = 'vwap')),
  ('081 view duplicate_bar_dates',       to_regclass('public.duplicate_bar_dates') IS NOT NULL),
  ('086 coverage_gaps dropped',          to_regclass('public.coverage_gaps') IS NULL),
  ('087 table option_bars',              to_regclass('public.option_bars') IS NOT NULL),
  ('087 table options_shopping_list',    to_regclass('public.options_shopping_list') IS NOT NULL),
  ('daily_bars.adj_close (onboard.py)',  EXISTS (SELECT 1 FROM information_schema.columns WHERE table_name = 'daily_bars' AND column_name = 'adj_close'))
) AS m(item, present);

\echo '--- instruments and vendor ids'
SELECT sec_type, count(*) FROM instruments GROUP BY sec_type ORDER BY sec_type;
SELECT vendor, count(*) FROM vendor_ids GROUP BY vendor ORDER BY vendor;

\echo '--- daily bars by vendor'
SELECT vendor, count(*) AS bars, count(DISTINCT instrument_id) AS instruments,
       min(bar_date) AS first, max(bar_date) AS last
FROM daily_bars GROUP BY vendor;

\echo '--- option bars'
SELECT count(*) AS option_bars, count(DISTINCT instrument_id) AS contracts,
       min(bar_date) AS first, max(bar_date) AS last,
       count(*) FILTER (WHERE open IS NOT NULL) AS with_open,
       count(*) FILTER (WHERE bid IS NOT NULL) AS with_bid
FROM option_bars;

\echo '--- options shopping list'
SELECT count(*) AS rows, count(DISTINCT underlying) AS underlyings,
       count(*) FILTER (WHERE p_untracked OR c_untracked) AS still_untracked,
       count(*) FILTER (WHERE NOT p_untracked AND NOT c_untracked) AS done
FROM options_shopping_list;

\echo '--- other tables'
SELECT (SELECT count(*) FROM assets) AS legacy_assets,
       (SELECT count(*) FROM price_bars) AS legacy_price_bars,
       (SELECT count(*) FROM equity_volatilities) AS equity_vols,
       (SELECT count(*) FROM tracked_underlyings) AS tracked_underlyings,
       (SELECT count(*) FROM admission_events) AS admission_events;

\echo '--- equities with no vendor id (duplicates left by re-seeds)'
SELECT count(*) AS stk_without_vendor_id,
       count(*) FILTER (WHERE EXISTS (SELECT 1 FROM daily_bars b WHERE b.instrument_id = i.instrument_id)) AS of_those_with_bars
FROM instruments i
WHERE i.sec_type = 'STK'
  AND NOT EXISTS (SELECT 1 FROM vendor_ids v WHERE v.instrument_id = i.instrument_id);
SELECT symbol, count(*) AS rows FROM instruments WHERE sec_type = 'STK'
GROUP BY symbol HAVING count(*) > 1 ORDER BY rows DESC, symbol LIMIT 20;

\echo '--- NaN stored as a value instead of NULL'
SELECT count(*) FILTER (WHERE open = 'NaN' OR high = 'NaN' OR low = 'NaN' OR close = 'NaN') AS ohlc_nan,
       count(*) FILTER (WHERE vwap = 'NaN') AS vwap_nan,
       count(*) FILTER (WHERE turnover = 'NaN') AS turnover_nan
FROM daily_bars;
SELECT count(*) FILTER (WHERE lower(short_name) = 'nan' OR lower(full_name) = 'nan' OR lower(industry) = 'nan'
                          OR lower(sector) = 'nan' OR lower(primary_exchange) = 'nan' OR lower(country) = 'nan'
                          OR lower(gics_industry_group) = 'nan' OR lower(trbc_industry_group) = 'nan') AS text_nan,
       count(*) FILTER (WHERE organization_id LIKE '%.0') AS permid_ending_dot0
FROM instrument_details;
SELECT count(*) FILTER (WHERE open = 'NaN' OR close = 'NaN' OR bid = 'NaN' OR ask = 'NaN' OR mid = 'NaN' OR delta = 'NaN') AS option_nan
FROM option_bars;

\echo '--- equities: symbol and vendor ids (for the IB conid <-> LSEG RIC map)'
SELECT i.instrument_id, i.symbol, d.short_name,
       string_agg(v.vendor || '=' || v.vendor_id, ', ' ORDER BY v.vendor) AS ids,
       (SELECT max(b.bar_date) FROM daily_bars b WHERE b.instrument_id = i.instrument_id) AS last_bar
FROM instruments i
LEFT JOIN vendor_ids v USING (instrument_id)
LEFT JOIN instrument_details d USING (instrument_id)
WHERE i.sec_type = 'STK'
GROUP BY i.instrument_id, i.symbol, d.short_name
ORDER BY i.symbol, i.instrument_id
LIMIT 150;

\echo '--- newest option instruments'
SELECT instrument_id, symbol, underlying_id, expiry, strike, contract_right, multiplier
FROM instruments WHERE sec_type = 'OPT' ORDER BY instrument_id DESC LIMIT 5;

\echo '--- roles'
SELECT rolname, rolcanlogin FROM pg_roles WHERE rolname IN ('robin_writer', 'student_ro');
SQL

echo
echo "===== done ====="
