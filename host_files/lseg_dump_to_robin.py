#!/usr/bin/env python3
"""
Load LSEG seed CSVs from /opt/trading/data_dump into Robin.
Processes identifiers-seed-*.csv, equity-seed-*.csv, and options-seed-*.csv.
Moves each file to data_dump/processed/ once it wrote rows.

Missing values are written as NULL. pandas reads an empty CSV cell as NaN,
and Postgres NUMERIC accepts NaN as a value, so every cell goes through
val() before it reaches SQL. Null stays null.
"""

import sys
from pathlib import Path

import pandas as pd
import psycopg

DUMP_DIR = Path("/opt/trading/data_dump")
PROCESSED = DUMP_DIR / "processed"
ROBIN_HOST = "192.168.1.202"
ROBIN_PORT = 5432
ROBIN_DB = "robin"
ROBIN_USER = "robin_writer"
ROBIN_PASSWORD_FILE = "/opt/trading/robin_writer.password"


def get_conn():
    password = Path(ROBIN_PASSWORD_FILE).read_text().strip()
    return psycopg.connect(
        host=ROBIN_HOST, port=ROBIN_PORT, dbname=ROBIN_DB,
        user=ROBIN_USER, password=password, connect_timeout=10,
        application_name="lseg-dump-loader",
    )


def val(row, key):
    """Cell value, or None when the column is absent or the cell is empty/NaN."""
    v = row.get(key)
    if v is None:
        return None
    try:
        if pd.isna(v):
            return None
    except (TypeError, ValueError):
        pass
    return v


def text(row, key):
    """Cell as stripped text, or None. Never the string 'nan'."""
    v = val(row, key)
    if v is None:
        return None
    s = str(v).strip()
    return s or None


def as_int(row, key):
    v = val(row, key)
    return None if v is None else int(v)


def equity_instrument(cur, ric: str) -> int:
    """instrument_id for an LSEG equity RIC. Creates one row only if none exists.

    The lookup goes through vendor_ids first. instruments has no unique key
    that covers an equity (its UNIQUE includes NULL option columns, and NULLs
    never conflict), so an INSERT ... ON CONFLICT would add a duplicate row on
    every re-seed.
    """
    cur.execute(
        "SELECT instrument_id FROM vendor_ids WHERE vendor = 'lseg' AND vendor_id = %s",
        (ric,),
    )
    res = cur.fetchone()
    if res:
        return res[0]
    cur.execute(
        "SELECT instrument_id FROM instruments WHERE sec_type = 'STK' AND symbol = %s "
        "ORDER BY instrument_id LIMIT 1",
        (ric,),
    )
    res = cur.fetchone()
    if res:
        iid = res[0]
    else:
        # symbol = RIC for now; refine later
        cur.execute("""
            INSERT INTO instruments (sec_type, symbol, currency)
            VALUES ('STK', %s, 'USD')
            RETURNING instrument_id
        """, (ric,))
        iid = cur.fetchone()[0]
    cur.execute("""
        INSERT INTO vendor_ids (instrument_id, vendor, vendor_id)
        VALUES (%s, 'lseg', %s)
        ON CONFLICT (vendor, vendor_id) DO NOTHING
    """, (iid, ric))
    return iid


def upsert_identifiers(conn, df: pd.DataFrame) -> int:
    n = 0
    with conn.cursor() as cur:
        for _, row in df.iterrows():
            ric = text(row, "Instrument")
            if not ric:
                continue
            iid = equity_instrument(cur, ric)
            cur.execute("""
                INSERT INTO instrument_details (
                    instrument_id, short_name, full_name, industry, sector,
                    primary_exchange, country, gics_industry_group,
                    trbc_industry_group, organization_id, primary_ric
                ) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
                ON CONFLICT (instrument_id) DO UPDATE SET
                    short_name = EXCLUDED.short_name,
                    full_name = EXCLUDED.full_name,
                    industry = EXCLUDED.industry,
                    sector = EXCLUDED.sector,
                    primary_exchange = EXCLUDED.primary_exchange,
                    country = EXCLUDED.country,
                    gics_industry_group = EXCLUDED.gics_industry_group,
                    trbc_industry_group = EXCLUDED.trbc_industry_group,
                    organization_id = EXCLUDED.organization_id,
                    primary_ric = EXCLUDED.primary_ric,
                    updated_at = now()
            """, (
                iid,
                text(row, "common_name"),
                text(row, "company_name"),
                text(row, "gics_industry"),
                text(row, "gics_sector"),
                text(row, "exchange_name"),
                text(row, "headquarters_country"),
                text(row, "gics_industry_group"),
                text(row, "trbc_industry_group"),
                text(row, "organization_id"),
                text(row, "primary_ric"),
            ))
            n += 1
    conn.commit()
    return n


def upsert_bars(conn, df: pd.DataFrame) -> int:
    if "date" not in df.columns:
        raise RuntimeError("equity CSV missing date column")
    # daily_bars needs a RIC, a date, and all four prices. Log and drop the rest.
    before = len(df)
    need = ["Instrument", "date"] + [c for c in ("open", "high", "low", "close") if c in df.columns]
    if len(need) < 6:
        raise RuntimeError(f"equity CSV missing price columns; has {list(df.columns)}")
    bad = df[df[need].isna().any(axis=1)]
    for _, r in bad.iterrows():
        print(f"  drop {val(r, 'Instrument')} {val(r, 'date')}: missing "
              + ", ".join(c for c in need if val(r, c) is None))
    df = df.drop(bad.index)
    if before - len(df):
        print(f"  dropped {before - len(df)} unwritable row(s)")
    n = 0
    with conn.cursor() as cur:
        for _, row in df.iterrows():
            ric = text(row, "Instrument")
            if not ric:
                continue
            iid = equity_instrument(cur, ric)
            cur.execute("""
                INSERT INTO daily_bars (
                    instrument_id, bar_date, open, high, low, close,
                    volume, vwap, trade_count, turnover, number_of_block_trades, vendor
                ) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,'lseg')
                ON CONFLICT (instrument_id, bar_date) DO UPDATE SET
                    open = EXCLUDED.open,
                    high = EXCLUDED.high,
                    low = EXCLUDED.low,
                    close = EXCLUDED.close,
                    volume = EXCLUDED.volume,
                    vwap = EXCLUDED.vwap,
                    trade_count = EXCLUDED.trade_count,
                    turnover = EXCLUDED.turnover,
                    number_of_block_trades = EXCLUDED.number_of_block_trades,
                    vendor = EXCLUDED.vendor
            """, (
                iid, val(row, "date"),
                val(row, "open"), val(row, "high"), val(row, "low"), val(row, "close"),
                as_int(row, "volume"),
                val(row, "ts_vwap"),
                as_int(row, "number_of_trades"),
                val(row, "turnover"),
                as_int(row, "number_of_block_trades"),
            ))
            n += 1
    conn.commit()
    return n


def upsert_options(conn, df: pd.DataFrame) -> int:
    """Upsert option bars. Expects columns matching option_bars plus Instrument (RIC).

    Known gap: options_seeder.py writes LSEG's display column names ("Date",
    "Open Price", ...) and drops expiry/strike/right, so these files are not
    yet in the shape this function reads. That fix waits for a real header
    from Luffy.
    """
    if "date" not in df.columns:
        raise RuntimeError(f"options CSV missing date column; has {list(df.columns)}")
    n = 0
    with conn.cursor() as cur:
        for _, row in df.iterrows():
            ric = text(row, "Instrument")
            if not ric or val(row, "date") is None:
                continue
            # Resolve or create instrument
            cur.execute("""
                SELECT i.instrument_id FROM instruments i
                JOIN vendor_ids v ON v.instrument_id = i.instrument_id
                WHERE v.vendor='lseg' AND v.vendor_id=%s
            """, (ric,))
            res = cur.fetchone()
            if res:
                iid = res[0]
            else:
                cur.execute("""
                    INSERT INTO instruments (sec_type, symbol, currency)
                    VALUES ('OPT', %s, 'USD')
                    RETURNING instrument_id
                """, (ric,))
                iid = cur.fetchone()[0]
                cur.execute("""
                    INSERT INTO vendor_ids (instrument_id, vendor, vendor_id)
                    VALUES (%s, 'lseg', %s)
                    ON CONFLICT (vendor, vendor_id) DO NOTHING
                """, (iid, ric))
            cur.execute("""
                INSERT INTO option_bars (
                    instrument_id, bar_date, open, high, low, close,
                    volume, open_interest, implied_vol, delta, gamma,
                    theta, vega, rho, bid, ask, mid, vendor
                ) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,'lseg')
                ON CONFLICT (instrument_id, bar_date) DO UPDATE SET
                    open=EXCLUDED.open, high=EXCLUDED.high, low=EXCLUDED.low,
                    close=EXCLUDED.close, volume=EXCLUDED.volume,
                    open_interest=EXCLUDED.open_interest, implied_vol=EXCLUDED.implied_vol,
                    delta=EXCLUDED.delta, gamma=EXCLUDED.gamma, theta=EXCLUDED.theta,
                    vega=EXCLUDED.vega, rho=EXCLUDED.rho, bid=EXCLUDED.bid,
                    ask=EXCLUDED.ask, mid=EXCLUDED.mid, vendor=EXCLUDED.vendor
            """, (
                iid, val(row, "date"),
                val(row, "open"), val(row, "high"), val(row, "low"), val(row, "close"),
                as_int(row, "volume"),
                as_int(row, "open_interest"),
                val(row, "implied_vol"), val(row, "delta"), val(row, "gamma"),
                val(row, "theta"), val(row, "vega"), val(row, "rho"),
                val(row, "bid"), val(row, "ask"), val(row, "mid"),
            ))
            n += 1
    conn.commit()
    return n


def read_csv(f: Path) -> pd.DataFrame:
    if f.name.startswith("identifiers-seed-"):
        # Every identifier column is text. Read it as text so a PermID with a
        # blank cell in the same file does not come back as "4295905573.0".
        return pd.read_csv(f, dtype=str)
    return pd.read_csv(f)


def main():
    PROCESSED.mkdir(exist_ok=True)
    # Identifiers first so instruments exist before bars are loaded
    id_files = sorted(DUMP_DIR.glob("identifiers-seed-*.csv"))
    eq_files = sorted(DUMP_DIR.glob("equity-seed-*.csv"))
    opt_files = sorted(DUMP_DIR.glob("options-seed-*.csv"))
    files = id_files + eq_files + opt_files
    if not files:
        print("No seed CSVs found")
        return 0
    failed = []
    with get_conn() as conn:
        for f in files:
            print(f"Processing {f.name}")
            # One bad file is rolled back and left in place. The others still load.
            try:
                df = read_csv(f)
                if f.name.startswith("identifiers-seed-"):
                    n = upsert_identifiers(conn, df)
                    print(f"  {n} identifiers")
                elif f.name.startswith("equity-seed-"):
                    n = upsert_bars(conn, df)
                    print(f"  {n} bars")
                elif f.name.startswith("options-seed-"):
                    n = upsert_options(conn, df)
                    print(f"  {n} option bars")
                else:
                    continue
            except Exception as exc:
                conn.rollback()
                failed.append(f.name)
                print(f"  ERROR {f.name}: {exc} — rolled back, leaving in place")
                continue
            # Move if we wrote rows and did not raise.
            if n > 0:
                f.rename(PROCESSED / f.name)
            else:
                print(f"  {f.name}: nothing written — leaving in place")
    if failed:
        print(f"{len(failed)} file(s) failed: {', '.join(failed)}")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
