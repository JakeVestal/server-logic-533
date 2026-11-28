#!/usr/bin/env python3
"""
Probe what the headless LSEG platform session can return for Sanji.
Read-only. Writes nothing to Robin or to disk. Roughly ten requests.

Questions it answers:
  1. Daily option fields (the options_seeder FIELDS): which come back, and
     under what column names.
  2. Intraday 1-minute BID/ASK for an option at the 09:30 open.
     "lmt_prc": "mid" at ref=open needs this.
  3. Intraday 1-minute bars for the underlying at the open.
  4. The chain: listed expiries and strikes via discovery search.
  5. Whether options_seeder's RIC rule matches LSEG, and the RIC of an
     option that has already expired (plain vs ^ suffix).
  6. Ticker -> RIC lookup, for mapping IB conids to RICs.

Run on Luffy:
  /opt/trading/lseg-venv/bin/python3 /opt/server-logic-533/host_files/lseg_quote_probe.py
  ... --session 2026-11-27     probe that session instead of the last weekday
  ... --take                   take the LSEG login from any other session

Without --take it opens with signon_control=False, so it does not kick an
options seeder or any other job that holds the login. If another session
holds it, the open fails and the message says so.
"""

import argparse
import sys
import traceback
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import lseg.data as ld
import pandas as pd

ET = ZoneInfo("America/New_York")
UNDERLYING = "AAPL.O"
ROOT = "AAPL"
RESULTS = []

DAILY_OPTION_FIELDS = [
    "TR.CLOSEPRICE.DATE",
    "TR.OPENPRICE", "TR.HIGHPRICE", "TR.LOWPRICE", "TR.CLOSEPRICE",
    "TR.ACCUMULATEDVOLUME",
    "TR.IMPLIEDVOLATILITY", "TR.OPENINTEREST",
    "TR.DELTA", "TR.GAMMA", "TR.THETA", "TR.VEGA", "TR.RHO",
    "TR.BIDPRICE", "TR.ASKPRICE", "TR.MIDPRICE",
]


def opra_ric(root, expiry, strike, right):
    """Same rule as construct_opra_ric in options_seeder.py, so this checks it."""
    codes = {1: ("A", "M"), 2: ("B", "N"), 3: ("C", "O"), 4: ("D", "P"),
             5: ("E", "Q"), 6: ("F", "R"), 7: ("G", "S"), 8: ("H", "T"),
             9: ("I", "U"), 10: ("J", "V"), 11: ("K", "W"), 12: ("L", "X")}
    exp = pd.to_datetime(expiry)
    letter = codes[exp.month][0 if right.upper().startswith("C") else 1]
    if strike >= 1000:
        letter = letter.lower()
        strike_str = f"{int(round(strike * 10)):05d}"
        if len(strike_str) > 5:
            strike_str = f"{int(round(strike)):05d}"[:5]
    else:
        strike_str = f"{int(round(strike * 100)):05d}"
    return f"{root}{letter}{exp.day:02d}{exp.year % 100:02d}{strike_str}.U"


def record(name, ok, note):
    RESULTS.append((name, ok, note))
    print(f"  => {ok}: {note}")


def show(df, rows=5):
    if df is None:
        print("  (None)")
        return
    print(f"  shape {df.shape}")
    print(f"  columns {list(df.columns)}")
    if df.index.name or not isinstance(df.index, pd.RangeIndex):
        print(f"  index {df.index.name!r} {df.index.dtype}")
    with pd.option_context("display.width", 200, "display.max_columns", 30):
        print(df.head(rows).to_string())


def last_weekday(before: date) -> date:
    d = before - timedelta(days=1)
    while d.weekday() >= 5:
        d -= timedelta(days=1)
    return d


def open_session(take: bool):
    app_key = Path("/opt/trading/lseg_app_key").read_text().strip()
    username = Path("/opt/trading/lseg_username").read_text().strip()
    password = Path("/opt/trading/lseg_password").read_text().strip()
    session = ld.session.platform.Definition(
        app_key=app_key,
        grant=ld.session.platform.GrantPassword(username=username, password=password),
        signon_control=take,
    ).get_session()
    session.open()
    ld.session.set_default(session)
    return session


def step(name):
    print()
    print(f"### {name}")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--session", help="YYYY-MM-DD; default is the last weekday before today")
    ap.add_argument("--take", action="store_true", help="signon_control=True: take the login")
    args = ap.parse_args()
    S = date.fromisoformat(args.session) if args.session else last_weekday(date.today())
    open_utc = datetime.combine(S, time(9, 30), ET).astimezone(timezone.utc)
    print(f"lseg-data {getattr(ld, '__version__', '?')}, pandas {pd.__version__}")
    print(f"session S = {S}; 09:30 ET = {open_utc:%Y-%m-%d %H:%M} UTC")

    try:
        session = open_session(args.take)
    except Exception as exc:
        print(f"Could not open the LSEG session: {exc}")
        if not args.take:
            print("If another job holds the login, stop it or rerun with --take.")
        return 1
    print(f"session open (signon_control={args.take})")

    try:
        # --- 4. chain via discovery search (the nightly_refresh.py query) ---
        step("4. chain via discovery search")
        chain = None
        try:
            raw = ld.discovery.search(
                view=ld.discovery.Views.SEARCH_ALL,
                top=1000,
                filter=f"SearchAllCategoryv2 eq 'Options' and UnderlyingQuoteRIC eq '{UNDERLYING}'",
                select="RIC,StrikePrice,ExpiryDate,CallPutOption",
            )
            chain = raw.dropna(subset=["RIC", "StrikePrice", "ExpiryDate"]).copy()
            chain = chain[~chain["RIC"].str.startswith("0#")]
            chain["ExpiryDate"] = pd.to_datetime(chain["ExpiryDate"]).dt.date
            chain["StrikePrice"] = pd.to_numeric(chain["StrikePrice"], errors="coerce")
            exps = sorted(chain["ExpiryDate"].unique())
            print(f"  {len(chain)} contracts, {len(exps)} expiries; first 12: {[str(e) for e in exps[:12]]}")
            print(f"  CallPutOption values: {sorted(chain['CallPutOption'].dropna().unique())}")
            record("chain via search", "OK" if len(chain) else "EMPTY",
                   f"{len(chain)} contracts / {len(exps)} expiries (top=1000 cap: {'HIT' if len(raw) >= 1000 else 'not hit'})")
        except Exception as exc:
            record("chain via search", "ERROR", str(exc)[:200])

        # underlying close on S, to pick a near-the-money contract
        spot = None
        try:
            px = ld.get_data(UNDERLYING, ["TR.PriceClose", "TR.OPENPRICE"], {"SDate": str(S), "EDate": str(S)})
            show(px)
            spot = float(pd.to_numeric(px.iloc[0, 1], errors="coerce"))
            if spot != spot:
                spot = None
        except Exception as exc:
            print(f"  underlying close failed: {exc}")

        ric = probe = None
        if chain is not None and len(chain) and spot:
            puts = chain[chain["CallPutOption"].astype(str).str.lower().str.startswith("p")]
            live = puts[puts["ExpiryDate"] > S]
            if len(live):
                e = min(live["ExpiryDate"])
                near = live[live["ExpiryDate"] == e]
                probe = near.iloc[(near["StrikePrice"] - spot).abs().argsort().iloc[0]]
                ric = probe["RIC"]
                print(f"  probe contract: {ric} (expiry {e}, strike {probe['StrikePrice']}, spot {spot:.2f})")

        # --- 1. daily option fields ---
        step("1. daily option fields (options_seeder FIELDS)")
        if ric:
            try:
                d1 = ld.get_data(universe=[ric], fields=DAILY_OPTION_FIELDS,
                                 parameters={"SDate": str(S - timedelta(days=6)), "EDate": str(S), "Frq": "D"})
                show(d1)
                filled = [c for c in d1.columns if c != "Instrument" and d1[c].notna().any()]
                record("daily option fields", "OK" if len(d1) else "EMPTY", f"non-empty columns: {filled}")
            except Exception as exc:
                record("daily option fields", "ERROR", str(exc)[:200])
        else:
            record("daily option fields", "SKIP", "no probe contract")

        # --- 2. option BID/ASK at the open, 1-minute ---
        step("2. option 1-minute BID/ASK at the open")
        if ric:
            try:
                h = ld.get_history(universe=ric, fields=["BID", "ASK", "TRDPRC_1"], interval="1min",
                                   start=open_utc - timedelta(minutes=1), end=open_utc + timedelta(minutes=10))
                show(h, rows=12)
                record("option 1min quote at open", "OK" if h is not None and len(h) else "EMPTY",
                       f"{0 if h is None else len(h)} rows")
            except Exception as exc:
                record("option 1min quote at open", "ERROR", str(exc)[:200])
            try:
                h = ld.get_history(universe=ric, interval="1min",
                                   start=open_utc, end=open_utc + timedelta(minutes=5))
                print("  default fields:")
                show(h)
            except Exception as exc:
                print(f"  default-field 1min failed: {exc}")
            try:
                h = ld.get_history(universe=ric, interval="1D", start=S - timedelta(days=6), end=S)
                print("  daily get_history, default fields:")
                show(h)
                record("option daily get_history", "OK" if h is not None and len(h) else "EMPTY",
                       f"columns: {list(h.columns) if h is not None else []}")
            except Exception as exc:
                record("option daily get_history", "ERROR", str(exc)[:200])
        else:
            record("option 1min quote at open", "SKIP", "no probe contract")

        # --- 3. underlying at the open, 1-minute ---
        step("3. underlying 1-minute bars at the open")
        try:
            h = ld.get_history(universe=UNDERLYING, interval="1min",
                               start=open_utc - timedelta(minutes=1), end=open_utc + timedelta(minutes=5))
            show(h)
            record("underlying 1min at open", "OK" if h is not None and len(h) else "EMPTY",
                   f"{0 if h is None else len(h)} rows")
        except Exception as exc:
            record("underlying 1min at open", "ERROR", str(exc)[:200])

        # --- 5. RIC construction, and an expired option's RIC ---
        step("5. RIC construction and expired option RIC")
        if probe is not None:
            built = opra_ric(ROOT, probe["ExpiryDate"], float(probe["StrikePrice"]), "P")
            same = built == ric
            record("construct_opra_ric vs search", "OK" if same else "MISMATCH", f"built {built}, search {ric}")
            # The most recent Friday on or before S has expired by tonight.
            exp = S - timedelta(days=(S.weekday() - 4) % 7)
            plain = opra_ric(ROOT, exp, float(probe["StrikePrice"]), "P")
            suffix = "^" + "ABCDEFGHIJKL"[exp.month - 1] + f"{exp.year % 100:02d}"
            for cand in (plain, plain + suffix):
                try:
                    x = ld.get_data(universe=[cand], fields=["TR.CLOSEPRICE.DATE", "TR.CLOSEPRICE", "TR.OPENPRICE"],
                                    parameters={"SDate": str(exp - timedelta(days=4)), "EDate": str(exp)})
                    show(x)
                    vals = x.drop(columns=["Instrument"], errors="ignore") if x is not None else None
                    ok = vals is not None and len(vals) and vals.notna().any().any()
                    record(f"expired RIC {cand}", "OK" if ok else "EMPTY", f"expiry {exp}")
                except Exception as exc:
                    record(f"expired RIC {cand}", "ERROR", str(exc)[:160])
        else:
            record("RIC construction", "SKIP", "no probe contract")

        # --- 6. ticker -> RIC ---
        step("6. ticker -> RIC lookup")
        for ticker in ("TSLA", "NVDA", "SPY"):
            try:
                r = ld.discovery.search(query=ticker, view=ld.discovery.Views.EQUITY_QUOTES, top=3,
                                        select="RIC,DTSubjectName,ExchangeName,IsPrimaryRIC")
                show(r, rows=3)
                record(f"lookup {ticker}", "OK" if len(r) else "EMPTY",
                       ", ".join(str(x) for x in r.get("RIC", pd.Series(dtype=str)).head(3)))
            except Exception as exc:
                record(f"lookup {ticker}", "ERROR", str(exc)[:160])
    except Exception:
        traceback.print_exc()
    finally:
        try:
            session.close()
            print("\nsession closed")
        except Exception as exc:
            print(f"\nclose failed: {exc}")

    print("\n===== SUMMARY =====")
    for name, ok, note in RESULTS:
        print(f"{ok:6} {name}: {note}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
