"""Tests for server_files/sanji/orders.py. Run from the repo root:

    python3 -m unittest discover -s tests -v

Standard library only, so it runs anywhere, including CT 200.
"""

import sys
import unittest
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "server_files"))

from sanji.orders import (  # noqa: E402
    Fill, Rejected, Unresolved, check_position, fill, parse_expiry, parse_limit,
    parse_order, parse_strike, resolve_expiry, resolve_limit, resolve_strike, third_friday,
)

D = date.fromisoformat

# Copied from student open_orders.json files on 2026-11-28. These are the
# shapes Sanji will see first, so every one must parse.
REAL_ORDERS = [
    {"id": "googl-csp-2026-11-30", "action": "SHT", "contract": "put", "strike": "pct:-3.3",
     "for": "2026-11-30", "order_type": "lmt", "qty": 1, "underlying": 208813720,
     "expiry": "5DTE+", "ref": "open", "lmt_prc": "mid"},
    {"id": "amzn-csp-2026-11-23", "for": "2026-11-23", "order_type": "lmt", "action": "SHT",
     "qty": 1, "underlying": 3691937, "contract": "put", "expiry": "2026-11-27", "strike": 240,
     "ref": "open", "lmt_prc": 2.93},
    {"id": "amzn-csp-2026-11-30", "for": "2026-11-30", "order_type": "lmt", "action": "SHT",
     "qty": 1, "underlying": 3691937, "contract": "put", "expiry": "2026-12-04", "strike": 247.5,
     "ref": "open", "lmt_prc": 1.94},
    {"id": "wheel-2026-11-30-P-pct-7", "for": "2026-11-30", "order_type": "lmt", "action": "SHT",
     "qty": 1, "underlying": 4815747, "contract": "put", "expiry": "2026-12-04", "strike": "pct:-7",
     "ref": "open", "lmt_prc": "mid"},
    {"id": "aapl-csp-2026-11-30", "for": "2026-11-30", "order_type": "lmt", "action": "SHT",
     "qty": 1, "underlying": 265598, "contract": "put", "expiry": "2026-12-04", "strike": "pct:-5",
     "ref": "open", "lmt_prc": "mid"},
    {"id": "wheel-final-v1-272093-2026-11-17-put-ed2a53fa26", "for": "2026-11-17",
     "order_type": "lmt", "action": "SHT", "qty": 1, "underlying": 272093, "contract": "put",
     "expiry": "21DTE+", "strike": 445.0, "ref": "prev_close", "lmt_prc": 2.62},
]

SPEC_PUT = {
    "id": "tsla-csp-2026-11-05", "for": "2026-11-05", "order_type": "lmt", "action": "SHT",
    "qty": 1, "underlying": 76792991, "contract": "put", "expiry": "5DTE+", "strike": "otm:1",
    "ref": "open", "lmt_prc": "mid",
}
SPEC_SHARES = {
    "id": "tsla-shares-2026-11-05", "for": "2026-11-05", "order_type": "mkt", "action": "BUY",
    "qty": 100, "underlying": 76792991, "contract": "underlying", "ref": "open",
}

# A December 2026 listing: Mon/Wed/Fri weeklies, Christmas (Fri 12-25) and
# New Year's Day (Fri 2027-01-01) moving those weeklies to Thursday.
LISTED = [D(s) for s in (
    "2026-11-27", "2026-11-30", "2026-12-02", "2026-12-04", "2026-12-07", "2026-12-09",
    "2026-12-11", "2026-12-18", "2026-12-24", "2026-12-31", "2027-01-08", "2027-01-15",
)]


def order(**over):
    o = dict(SPEC_PUT)
    o.update(over)
    for k, v in list(o.items()):
        if v is DROP:
            del o[k]
    return o


DROP = object()


class ParseRealOrders(unittest.TestCase):
    def test_every_student_order_parses(self):
        for raw in REAL_ORDERS:
            with self.subTest(raw["id"]):
                parse_order(raw)

    def test_spec_examples_parse(self):
        o = parse_order(SPEC_PUT)
        self.assertEqual(o.session, D("2026-11-05"))
        self.assertEqual(o.expiry.kind, "dte_plus")
        self.assertEqual(o.expiry.days, 5)
        self.assertEqual((o.strike.kind, o.strike.value), ("otm", 1))
        self.assertEqual((o.lmt_prc.kind, o.lmt_prc.quote), ("quote", "mid"))
        s = parse_order(SPEC_SHARES)
        self.assertIsNone(s.expiry)
        self.assertIsNone(s.lmt_prc)

    def test_shapes_students_use(self):
        self.assertEqual(parse_order(REAL_ORDERS[2]).strike.value, 247.5)      # JSON number strike
        self.assertEqual(parse_order(REAL_ORDERS[2]).lmt_prc.value, 1.94)      # JSON number limit
        self.assertEqual(parse_order(REAL_ORDERS[5]).expiry.days, 21)          # 21DTE+
        self.assertAlmostEqual(parse_order(REAL_ORDERS[0]).strike.value, -3.3)  # decimal pct

    def test_ref_defaults_to_open(self):
        self.assertEqual(parse_order(order(ref=DROP)).ref, "open")

    def test_null_counts_as_omitted(self):
        self.assertEqual(parse_order(dict(SPEC_SHARES, expiry=None, strike=None)).contract, "underlying")


class Rejections(unittest.TestCase):
    CASES = {
        "not an object": [SPEC_PUT],
        "unknown field": order(note="hi"),
        "missing id": order(id=DROP),
        "blank id": order(id="  "),
        "for is next": order(**{"for": "next"}),
        "for not a date": order(**{"for": "2026-02-30"}),
        "bad order_type": order(order_type="limit"),
        "lowercase action": order(action="sht"),
        "unknown action": order(action="SELL"),
        "qty zero": order(qty=0),
        "qty float": order(qty=1.0),
        "qty string": order(qty="1"),
        "qty bool": order(qty=True),
        "ticker underlying": order(underlying="TSLA"),
        "blank contract": order(contract=""),
        "put without expiry": order(expiry=DROP),
        "put without strike": order(strike=DROP),
        "strike on shares": dict(SPEC_SHARES, strike=250),
        "expiry on shares": dict(SPEC_SHARES, expiry="5DTE+"),
        "bad ref": order(ref="close"),
        "lmt without price": order(lmt_prc=DROP),
        "mkt with price": order(order_type="mkt"),
        "unknown expiry": order(expiry="next-friday"),
        "lowercase dte": order(expiry="5dte+"),
        "unknown strike": order(strike="otm"),
        "negative strike": order(strike=-250),
        "vega reserved": order(strike="vega:0.15"),
        "delta needs snapshot": order(strike="delta:30"),
        "premium needs snapshot": order(strike="premium:2"),
        "signed delta": order(strike="delta:-30"),
        "unknown limit": order(lmt_prc="last"),
        "zero limit": order(lmt_prc=0),
        "limit offset without sign": order(lmt_prc="mid0.05"),
    }

    def test_rejections(self):
        for name, raw in self.CASES.items():
            with self.subTest(name):
                with self.assertRaises(Rejected):
                    parse_order(raw)


class Tokens(unittest.TestCase):
    def test_limit_offsets(self):
        self.assertEqual(parse_limit("mid-0.05").offset, -0.05)
        self.assertEqual(parse_limit("bid+0.10").offset, 0.10)
        self.assertEqual(parse_limit("3.50").value, 3.5)

    def test_strike_forms(self):
        self.assertEqual(parse_strike("250").value, 250.0)
        self.assertEqual(parse_strike("pct:+2").value, 2.0)
        self.assertEqual(parse_strike("itm:2").kind, "itm")

    def test_expiry_forms(self):
        self.assertEqual(parse_expiry("5DTE-").kind, "dte_minus")
        self.assertEqual(parse_expiry("5DTE").kind, "dte")
        self.assertEqual(parse_expiry("2026-11-20").on, D("2026-11-20"))


class ResolveExpiry(unittest.TestCase):
    MON = D("2026-11-30")

    def r(self, token, session=MON, listed=LISTED):
        return resolve_expiry(parse_expiry(token), session, listed)

    def test_dte_plus_is_first_on_or_after_target(self):
        self.assertEqual(self.r("5DTE+"), D("2026-12-07"))      # target Sat 12-05
        self.assertEqual(self.r("4DTE+"), D("2026-12-04"))      # target is listed

    def test_dte_minus_is_last_on_or_before_target(self):
        self.assertEqual(self.r("5DTE-"), D("2026-12-04"))
        self.assertEqual(self.r("0DTE-"), D("2026-11-30"))      # same-day expiry counts

    def test_dte_exact(self):
        self.assertEqual(self.r("4DTE"), D("2026-12-04"))
        with self.assertRaises(Unresolved):
            self.r("5DTE")                                    # Saturday, nothing listed

    def test_date(self):
        self.assertEqual(self.r("2026-12-04"), D("2026-12-04"))
        with self.assertRaises(Unresolved):
            self.r("2026-12-05")
        with self.assertRaises(Unresolved):
            self.r("2026-11-27")                              # expired before the session

    def test_weekly(self):
        self.assertEqual(self.r("W+"), D("2026-12-04"))         # Wed 12-02 is not a weekly
        self.assertEqual(self.r("W+", session=D("2026-12-04")), D("2026-12-11"))  # strictly after
        self.assertEqual(self.r("W+", session=D("2026-12-21")), D("2026-12-24"))  # holiday Friday

    def test_monthly(self):
        self.assertEqual(third_friday(2026, 12), D("2026-12-18"))
        self.assertEqual(self.r("M+"), D("2026-12-18"))
        self.assertEqual(self.r("M+", session=D("2026-12-18")), D("2027-01-15"))

    def test_nothing_listed(self):
        with self.assertRaises(Unresolved):
            self.r("5DTE+", listed=[])


class ResolveStrike(unittest.TestCase):
    STRIKES = [240, 242.5, 245, 247.5, 250, 252.5, 255]

    def r(self, token, right="put", ref=246.0, listed=STRIKES):
        return resolve_strike(parse_strike(token), right, ref, listed)

    def test_atm_is_closest_and_tie_goes_lower(self):
        self.assertEqual(self.r("atm"), 245)
        self.assertEqual(self.r("atm", ref=246.25), 245)        # 245 and 247.5 tie
        self.assertEqual(self.r("atm", right="call", ref=246.25), 245)

    def test_otm_itm_direction(self):
        self.assertEqual(self.r("otm:1"), 242.5)                # put OTM is down
        self.assertEqual(self.r("otm:1", right="call"), 247.5)  # call OTM is up
        self.assertEqual(self.r("itm:1"), 247.5)
        self.assertEqual(self.r("otm:0"), 245)
        with self.assertRaises(Unresolved):
            self.r("otm:5")

    def test_pct(self):
        self.assertEqual(self.r("pct:-5", ref=260.0), 247.5)    # target 247.0
        # target 246.25 ties 245 / 247.5: further OTM wins
        self.assertEqual(self.r("pct:-1.5", ref=250.0), 245)
        self.assertEqual(self.r("pct:-1.5", right="call", ref=250.0), 247.5)

    def test_number(self):
        self.assertEqual(self.r(247.5), 247.5)
        self.assertEqual(self.r("250"), 250)
        self.assertEqual(self.r(248, listed=None), 248)         # no chain needed
        with self.assertRaises(Unresolved):
            self.r(248)

    def test_missing_data_is_unresolved(self):
        with self.assertRaises(Unresolved):
            self.r("atm", ref=None)
        with self.assertRaises(Unresolved):
            self.r("atm", listed=[])


class Limits(unittest.TestCase):
    Q = {"bid": 1.90, "ask": 2.10}

    def test_number(self):
        self.assertEqual(resolve_limit(parse_limit(2.93)), 2.93)

    def test_quotes(self):
        self.assertAlmostEqual(resolve_limit(parse_limit("mid"), self.Q), 2.00)
        self.assertAlmostEqual(resolve_limit(parse_limit("mid-0.05"), self.Q), 1.95)
        self.assertAlmostEqual(resolve_limit(parse_limit("bid+0.10"), self.Q), 2.00)
        self.assertAlmostEqual(resolve_limit(parse_limit("ask"), self.Q), 2.10)

    def test_missing_or_bad_quote(self):
        for q in (None, {"bid": None, "ask": 2.1}, {"bid": 2.2, "ask": 2.1}, {"bid": 0.0, "ask": 0.0}):
            with self.subTest(q=q), self.assertRaises(Unresolved):
                resolve_limit(parse_limit("mid"), q)
        with self.assertRaises(Unresolved):
            resolve_limit(parse_limit("bid-0.10"), {"bid": 0.05, "ask": 0.15})


class Fills(unittest.TestCase):
    SHT = parse_order(SPEC_PUT)
    BTC = parse_order(order(action="BTC"))
    MKT = parse_order(dict(SPEC_SHARES))

    def test_market_fills_at_open(self):
        self.assertEqual(fill(self.MKT, {"open": 250.1, "high": 255, "low": 249}), Fill("filled", 250.1))
        with self.assertRaises(Unresolved):
            fill(self.MKT, {"open": None})

    def test_limit_sell(self):
        self.assertEqual(fill(self.SHT, {"open": 2.10, "high": 2.3, "low": 1.8}, 2.00), Fill("filled", 2.10))
        self.assertEqual(fill(self.SHT, {"open": 1.80, "high": 2.2, "low": 1.7}, 2.00), Fill("filled", 2.00))
        self.assertEqual(fill(self.SHT, {"open": 1.80, "high": 1.9, "low": 1.7}, 2.00), Fill("unfilled", None))

    def test_limit_buy(self):
        self.assertEqual(fill(self.BTC, {"open": 1.90, "high": 2.3, "low": 1.8}, 2.00), Fill("filled", 1.90))
        self.assertEqual(fill(self.BTC, {"open": 2.10, "high": 2.3, "low": 1.95}, 2.00), Fill("filled", 2.00))
        self.assertEqual(fill(self.BTC, {"open": 2.10, "high": 2.3, "low": 2.05}, 2.00), Fill("unfilled", None))

    def test_option_that_never_traded_is_unresolved(self):
        with self.assertRaises(Unresolved):
            fill(self.SHT, {"open": None, "high": None, "low": None}, 2.00)


class Positions(unittest.TestCase):
    def test_closing_needs_a_position(self):
        with self.assertRaises(Rejected):
            check_position("SEL", 1, 0)
        with self.assertRaises(Rejected):
            check_position("BTC", 1, 0)

    def test_no_flips(self):
        with self.assertRaises(Rejected):
            check_position("SEL", 2, 1)
        with self.assertRaises(Rejected):
            check_position("BTC", 2, -1)
        with self.assertRaises(Rejected):
            check_position("BUY", 1, -1)
        with self.assertRaises(Rejected):
            check_position("SHT", 1, 1)

    def test_legal(self):
        check_position("BUY", 100, 0)
        check_position("SHT", 1, 0)
        check_position("SHT", 1, -1)
        check_position("SEL", 100, 100)
        check_position("BTC", 1, -2)


class EndToEnd(unittest.TestCase):
    """One real order through every step, on made-up market data."""

    def test_nvda_csp(self):
        o = parse_order(REAL_ORDERS[3])                         # SHT put, pct:-7, 2026-12-04, mid
        expiry = resolve_expiry(o.expiry, o.session, LISTED)
        self.assertEqual(expiry, D("2026-12-04"))
        underlying_open = 180.00
        strike = resolve_strike(o.strike, o.contract, underlying_open, [160, 165, 167.5, 170, 172.5, 175])
        self.assertEqual(strike, 167.5)                         # target 167.40
        lim = resolve_limit(o.lmt_prc, {"bid": 0.80, "ask": 0.90})
        self.assertAlmostEqual(lim, 0.85)
        self.assertEqual(fill(o, {"open": 0.82, "high": 0.95, "low": 0.70}, lim), Fill("filled", 0.85))


if __name__ == "__main__":
    unittest.main()
