#!/usr/bin/env python3
"""
Generate Open Interest cluster plots for several near AAPL expiries.

Uses LSEG discovery search to find real option contracts, fetches recent
open interest with TR.OPENINTEREST, and writes interactive Plotly charts
to docs/ so GitHub Pages can display them:
  - 2D grouped bars for the nearest expiry
  - horizontal top walls for the nearest expiry
  - 3D scatter across several near expiries (strike × expiry × OI)
"""

import os
import sys
import time
from datetime import datetime, timedelta

import lseg.data as ld
import pandas as pd
import plotly.graph_objects as go


def open_lseg_session():
    app_key = os.environ.get("LSEG_APP_KEY")
    username = os.environ.get("LSEG_USERNAME")
    password = os.environ.get("LSEG_PASSWORD")
    if not all([app_key, username, password]):
        raise RuntimeError("Missing LSEG_APP_KEY, LSEG_USERNAME, or LSEG_PASSWORD")

    session = ld.session.platform.Definition(
        app_key=app_key,
        grant=ld.session.platform.GrantPassword(
            username=username,
            password=password,
        ),
        signon_control=True,
    ).get_session()
    session.open()
    ld.session.set_default(session)
    print("LSEG platform session opened")
    return session


def _first_numeric(df: pd.DataFrame, candidates: list[str]) -> float | None:
    """Return the first usable numeric value from the candidate columns."""
    if df is None or df.empty:
        return None
    for field in candidates:
        if field in df.columns:
            series = pd.to_numeric(df[field], errors="coerce").dropna()
            if not series.empty:
                return float(series.iloc[0])
    # any non-Instrument numeric column
    for col in df.columns:
        if col == "Instrument":
            continue
        series = pd.to_numeric(df[col], errors="coerce").dropna()
        if not series.empty:
            return float(series.iloc[0])
    return None


def get_spot(ric: str = "AAPL.O") -> float:
    """
    Fetch a usable last/close price.

    Platform sessions often lack real-time entitlements. When that happens
    ld.get_data on TRDPRC_1 / BID / ASK returns an empty DataFrame.
    We therefore try several fallbacks.
    """
    realtime_fields = ["TRDPRC_1", "CF_LAST", "BID", "ASK", "HST_CLOSE", "CF_CLOSE"]
    ref_fields = ["TR.PriceClose", "TR.CLOSEPRICE", "TR.PriceClose.date"]

    # 1. Real-time snapshot on the normal RIC
    print(f"Trying real-time snapshot for {ric}...")
    try:
        spot_df = ld.get_data(ric, realtime_fields)
        print("  columns:", list(spot_df.columns), "shape:", spot_df.shape)
        spot = _first_numeric(spot_df, realtime_fields)
        if spot is not None:
            print(f"Spot (realtime {ric}): {spot:.2f}")
            return spot
    except Exception as e:
        print(f"  realtime failed: {e}")

    # 2. Delayed RIC (prefix /)
    delayed = f"/{ric}"
    print(f"Trying delayed RIC {delayed}...")
    try:
        spot_df = ld.get_data(delayed, realtime_fields)
        print("  columns:", list(spot_df.columns), "shape:", spot_df.shape)
        spot = _first_numeric(spot_df, realtime_fields)
        if spot is not None:
            print(f"Spot (delayed {delayed}): {spot:.2f}")
            return spot
    except Exception as e:
        print(f"  delayed failed: {e}")

    # 3. get_history (daily, last few bars) — often works without real-time entitlement
    print(f"Trying ld.get_history for {ric}...")
    try:
        hist = ld.get_history(
            ric,
            interval="1D",
            count=5,
        )
        print("  columns:", list(hist.columns), "shape:", hist.shape)
        print(hist.tail(2).to_string())
        spot = _first_numeric(hist, ["TRDPRC_1", "CLOSE", "Close", "Price"])
        if spot is not None:
            print(f"Spot (history {ric}): {spot:.2f}")
            return spot
    except Exception as e:
        print(f"  get_history failed: {e}")

    # 4. Reference / fundamental close
    print(f"Trying reference fields for {ric}...")
    try:
        spot_df = ld.get_data(ric, ref_fields)
        print("  columns:", list(spot_df.columns), "shape:", spot_df.shape)
        print(spot_df.head().to_string())
        spot = _first_numeric(spot_df, ref_fields)
        if spot is not None:
            print(f"Spot (reference {ric}): {spot:.2f}")
            return spot
    except Exception as e:
        print(f"  reference failed: {e}")

    raise RuntimeError(
        f"Could not extract a spot price for {ric} "
        "(tried realtime, delayed RIC, get_history, and TR.PriceClose)."
    )


def fetch_open_interest(rics: list[str], start: str, end: str,
                        chunk: int = 40, attempts: int = 3) -> pd.DataFrame:
    """TR.OPENINTEREST for many RICs, in small requests.

    One request for all ~150 contracts timed out ("The read operation timed
    out") on 10 of 12 nights in November. Smaller requests with a retry stay
    inside LSEG's server timeout. A chunk that still fails after the retries
    raises, so the run fails visibly rather than plotting a partial chain.
    """
    frames = []
    batches = [rics[i:i + chunk] for i in range(0, len(rics), chunk)]
    for n, part in enumerate(batches, 1):
        for attempt in range(1, attempts + 1):
            try:
                frames.append(ld.get_data(
                    universe=part,
                    fields=["TR.OPENINTEREST"],
                    parameters={"SDate": start, "EDate": end, "Frq": "D"},
                ))
                break
            except Exception as exc:
                print(f"  OI batch {n}/{len(batches)} attempt {attempt} failed: {exc}")
                if attempt == attempts:
                    raise
                time.sleep(10 * attempt)
        time.sleep(1)  # stay well under LSEG's 5 requests per second
    print(f"  OI fetched in {len(batches)} batch(es) of up to {chunk}")
    return pd.concat(frames, ignore_index=True)


def main() -> None:
    session = open_lseg_session()
    try:
        print("Searching options for AAPL.O...")
        raw = ld.discovery.search(
            view=ld.discovery.Views.SEARCH_ALL,
            top=800,
            filter="SearchAllCategoryv2 eq 'Options' and UnderlyingQuoteRIC eq 'AAPL.O'",
            select="RIC,StrikePrice,ExpiryDate,CallPutOption",
        )
        df = raw.dropna(subset=["RIC", "StrikePrice", "ExpiryDate"]).copy()
        df = df[~df["RIC"].str.startswith("0#")]
        df["ExpiryDate"] = pd.to_datetime(df["ExpiryDate"])
        df["StrikePrice"] = pd.to_numeric(df["StrikePrice"], errors="coerce")
        df = df.dropna(subset=["StrikePrice"])
        print(f"Real contracts: {len(df)}")

        # Take the soonest N unique expiries (typically weeklies + near monthlies)
        n_expiries = 5
        unique_expiries = sorted(df["ExpiryDate"].unique())
        selected_expiries = unique_expiries[:n_expiries]
        multi = df[df["ExpiryDate"].isin(selected_expiries)].copy()
        print(f"Selected expiries: {[e.date() for e in selected_expiries]} ({len(multi)} contracts)")

        nearest = selected_expiries[0]
        near = multi[multi["ExpiryDate"] == nearest].copy()
        print(f"Nearest expiry: {nearest.date()} ({len(near)} contracts)")

        spot = get_spot("AAPL.O")

        lo, hi = spot * 0.85, spot * 1.15
        multi = multi[(multi["StrikePrice"] >= lo) & (multi["StrikePrice"] <= hi)]
        near = multi[multi["ExpiryDate"] == nearest].copy()
        print(f"Contracts inside \u00b115% across selected expiries: {len(multi)}")
        print(f"Nearest-expiry contracts inside window: {len(near)}")

        if multi.empty:
            sys.exit("No contracts in strike window")

        end = (datetime.now() - timedelta(days=1)).strftime("%Y-%m-%d")
        start = (datetime.now() - timedelta(days=3)).strftime("%Y-%m-%d")
        print(f"Fetching OI {start} \u2192 {end}")

        oi = fetch_open_interest(multi["RIC"].tolist(), start, end)
        oi = oi.dropna(subset=["Open Interest"])
        latest = oi.groupby("Instrument", as_index=False).tail(1)

        merged = multi.merge(latest, left_on="RIC", right_on="Instrument", how="inner")
        merged = merged.sort_values(["ExpiryDate", "StrikePrice"])
        print(f"Contracts with OI: {len(merged)}")

        if merged.empty:
            sys.exit("No open interest data returned")

        # ----- Plot 1: OI by strike (nearest expiry only) -----
        nearest_merged = merged[merged["ExpiryDate"] == nearest].copy()
        fig1 = go.Figure()
        for side, color in [("Call", "#3ecbff"), ("Put", "#e8a317")]:
            sub = nearest_merged[nearest_merged["CallPutOption"] == side]
            fig1.add_trace(go.Bar(
                x=sub["StrikePrice"],
                y=sub["Open Interest"],
                name=side,
                marker_color=color,
            ))
        fig1.update_layout(
            title=f"AAPL OI by strike \u2014 {nearest.date()} (spot {spot:.2f})",
            xaxis_title="Strike",
            yaxis_title="Open Interest",
            barmode="group",
            template="plotly_dark",
            height=480,
        )
        fig1.write_html("docs/oi-by-strike.html", include_plotlyjs="cdn")

        # ----- Plot 2: top walls (nearest expiry) -----
        walls = []
        for side in ("Call", "Put"):
            top = (nearest_merged[nearest_merged["CallPutOption"] == side]
                   .nlargest(5, "Open Interest")[["StrikePrice", "Open Interest"]])
            top["side"] = side
            walls.append(top)
        walls = pd.concat(walls, ignore_index=True)

        fig2 = go.Figure(go.Bar(
            x=walls["Open Interest"],
            y=walls["StrikePrice"].astype(str) + " " + walls["side"],
            orientation="h",
            marker_color=["#3ecbff" if s == "Call" else "#e8a317" for s in walls["side"]],
        ))
        fig2.update_layout(
            title=f"Largest OI strikes \u2014 {nearest.date()}",
            xaxis_title="Open Interest",
            template="plotly_dark",
            height=420,
            margin=dict(l=120),
        )
        fig2.write_html("docs/oi-walls.html", include_plotlyjs="cdn")

        # ----- Plot 3: 3D scatter across selected expiries -----
        # x = strike, y = expiry (categorical string), z = OI
        fig3 = go.Figure()
        for side, color in [("Call", "#3ecbff"), ("Put", "#e8a317")]:
            sub = merged[merged["CallPutOption"] == side]
            fig3.add_trace(go.Scatter3d(
                x=sub["StrikePrice"],
                y=sub["ExpiryDate"].dt.strftime("%Y-%m-%d"),
                z=sub["Open Interest"],
                mode="markers",
                name=side,
                marker=dict(
                    size=4,
                    color=color,
                    opacity=0.85,
                ),
                text=sub["RIC"],
                hovertemplate="Strike %{x}<br>Expiry %{y}<br>OI %{z}<br>%{text}<extra></extra>",
            ))
        fig3.update_layout(
            title=f"AAPL OI clusters across near expiries (spot {spot:.2f})",
            scene=dict(
                xaxis_title="Strike",
                yaxis_title="Expiry",
                zaxis_title="Open Interest",
                yaxis=dict(type="category"),
            ),
            template="plotly_dark",
            height=640,
            margin=dict(l=0, r=0, b=0, t=40),
        )
        fig3.write_html("docs/oi-3d.html", include_plotlyjs="cdn")

        print("Wrote docs/oi-by-strike.html, docs/oi-walls.html, and docs/oi-3d.html")
    finally:
        try:
            session.close()
            print("LSEG session closed")
        except Exception as e:
            print(f"Warning: failed to close LSEG session: {e}")


if __name__ == "__main__":
    main()
