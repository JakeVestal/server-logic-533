"""
Sanji's order grammar. The spec is docs/order.html.

Pure functions: parse and validate one order from open_orders.json, then
resolve its expiry, strike, limit price, and fill from data the caller
supplies. No network, no database, no clock, so every rule can be tested
on fixtures.

The four outcomes in the spec map to:
  rejected    the order itself is not legal              -> raise Rejected
  unresolved  the print or chain needed is missing       -> raise Unresolved
  filled      a contract Sanji could name traded through -> Fill("filled", price)
  unfilled    it could name the contract; never through  -> Fill("unfilled", None)

Choices the spec leaves open, made here so the code can run, are marked
"Reading:" and are listed for confirmation in the Sanji design notes.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Iterable, Mapping, Optional

ACTIONS = ("BUY", "SEL", "SHT", "BTC")
BUY_SIDE = ("BUY", "BTC")
SELL_SIDE = ("SEL", "SHT")
ORDER_TYPES = ("mkt", "lmt")
CONTRACTS = ("put", "call", "underlying")
REFS = ("open", "prev_close")

FIELDS = {
    "id", "for", "order_type", "action", "qty", "underlying",
    "contract", "expiry", "strike", "ref", "lmt_prc",
}
REQUIRED = ("id", "for", "order_type", "action", "qty", "underlying", "contract")

# delta and premium strikes need a chain snapshot taken at ref. Until Robin
# has one, the spec says Sanji rejects them. Flip this when it does.
CHAIN_SNAPSHOT_AVAILABLE = False

_NUM = r"\d+(?:\.\d+)?"
_DATE_RE = re.compile(r"\d{4}-\d{2}-\d{2}")
_NUMBER_RE = re.compile(rf"[+-]?{_NUM}")
_DTE_RE = re.compile(r"(\d+)DTE([+-]?)")
_STEPS_RE = re.compile(r"(otm|itm):(\d+)")
_PCT_RE = re.compile(rf"pct:([+-]?{_NUM})")
_DELTA_RE = re.compile(rf"delta:({_NUM})")
_PREMIUM_RE = re.compile(rf"premium:({_NUM})")
_VEGA_RE = re.compile(rf"vega:([+-]?{_NUM})")
_QUOTE_RE = re.compile(rf"(mid|bid|ask)(?:([+-])({_NUM}))?")

# Two strikes closer than this are the same strike.
_STRIKE_TOL = 1e-6


class Rejected(ValueError):
    """The order is not legal. The message is the reason for the blotter."""


class Unresolved(LookupError):
    """The order is legal, but the print or chain needed is missing."""


@dataclass(frozen=True)
class Expiry:
    kind: str                 # dte_plus | dte_minus | dte | date | weekly | monthly
    days: Optional[int] = None
    on: Optional[date] = None


@dataclass(frozen=True)
class Strike:
    kind: str                 # number | atm | otm | itm | pct | delta | premium
    value: Optional[float] = None


@dataclass(frozen=True)
class Limit:
    kind: str                 # number | quote
    value: Optional[float] = None
    quote: Optional[str] = None   # mid | bid | ask
    offset: float = 0.0


@dataclass(frozen=True)
class Order:
    id: str
    session: date             # the "for" field
    order_type: str
    action: str
    qty: int
    underlying: int           # IB conid
    contract: str
    expiry: Optional[Expiry]
    strike: Optional[Strike]
    ref: str
    lmt_prc: Optional[Limit]

    @property
    def is_option(self) -> bool:
        return self.contract in ("put", "call")


@dataclass(frozen=True)
class Fill:
    outcome: str              # filled | unfilled
    price: Optional[float]


# ---------------------------------------------------------------------------
# Parsing
# ---------------------------------------------------------------------------

def _is_int(v) -> bool:
    return isinstance(v, int) and not isinstance(v, bool)


def _number(v) -> Optional[float]:
    """A JSON number or a numeric string, else None. bool is not a number.

    Reading: the spec writes bare numbers ("250", "3.50") in its token
    tables, and students already send JSON numbers (247.5, 2.93). Both
    are accepted.
    """
    if isinstance(v, bool):
        return None
    if isinstance(v, (int, float)):
        f = float(v)
        return f if f == f and f not in (float("inf"), float("-inf")) else None
    if isinstance(v, str) and _NUMBER_RE.fullmatch(v):
        return float(v)
    return None


def _parse_date(v, field: str) -> date:
    if not isinstance(v, str) or not _DATE_RE.fullmatch(v):
        raise Rejected(f"{field} must be a YYYY-MM-DD date, got {v!r}")
    try:
        return date.fromisoformat(v)
    except ValueError:
        raise Rejected(f"{field} {v!r} is not a real date") from None


def parse_expiry(v) -> Expiry:
    if not isinstance(v, str):
        raise Rejected(f"expiry must be a token string, got {v!r}")
    if v == "W+":
        return Expiry("weekly")
    if v == "M+":
        return Expiry("monthly")
    m = _DTE_RE.fullmatch(v)
    if m:
        kind = {"+": "dte_plus", "-": "dte_minus", "": "dte"}[m.group(2)]
        return Expiry(kind, days=int(m.group(1)))
    if _DATE_RE.fullmatch(v):
        return Expiry("date", on=_parse_date(v, "expiry"))
    raise Rejected(f"unknown expiry token {v!r}")


def parse_strike(v) -> Strike:
    n = _number(v)
    if n is not None:
        if n <= 0:
            raise Rejected(f"strike must be positive, got {v!r}")
        return Strike("number", n)
    if not isinstance(v, str):
        raise Rejected(f"strike must be a number or a token, got {v!r}")
    if v == "atm":
        return Strike("atm")
    m = _STEPS_RE.fullmatch(v)
    if m:
        return Strike(m.group(1), int(m.group(2)))
    m = _PCT_RE.fullmatch(v)
    if m:
        pct = float(m.group(1))
        if pct <= -100:
            raise Rejected(f"pct strike must be above -100, got {v!r}")
        return Strike("pct", pct)
    m = _DELTA_RE.fullmatch(v)
    if m:
        d = float(m.group(1))
        if not 0 < d < 100:
            raise Rejected(f"delta strike is absolute delta x 100, between 0 and 100; got {v!r}")
        return Strike("delta", d)
    m = _PREMIUM_RE.fullmatch(v)
    if m:
        p = float(m.group(1))
        if p <= 0:
            raise Rejected(f"premium strike must be positive, got {v!r}")
        return Strike("premium", p)
    if _VEGA_RE.fullmatch(v):
        raise Rejected("vega strikes are reserved and not turned on yet")
    raise Rejected(f"unknown strike token {v!r}")


def parse_limit(v) -> Limit:
    n = _number(v)
    if n is not None:
        if n <= 0:
            raise Rejected(f"lmt_prc must be positive, got {v!r}")
        return Limit("number", value=n)
    if isinstance(v, str):
        m = _QUOTE_RE.fullmatch(v)
        if m:
            offset = 0.0
            if m.group(2):
                offset = float(m.group(3)) * (1 if m.group(2) == "+" else -1)
            return Limit("quote", quote=m.group(1), offset=offset)
    raise Rejected(f"unknown lmt_prc token {v!r}")


def parse_order(raw) -> Order:
    """Validate one entry of open_orders.json. Raises Rejected with the reason."""
    if not isinstance(raw, dict):
        raise Rejected("order is not a JSON object")

    unknown = sorted(set(raw) - FIELDS)
    if unknown:
        raise Rejected(f"unknown field(s): {', '.join(unknown)}")

    # Reading: a field set to JSON null counts as omitted.
    def present(key):
        return raw.get(key) is not None

    missing = [k for k in REQUIRED if not present(k)]
    if missing:
        raise Rejected(f"missing required field(s): {', '.join(missing)}")

    oid = raw["id"]
    if not isinstance(oid, str) or not oid.strip():
        raise Rejected("id must be a non-empty string")

    session = _parse_date(raw["for"], "for")

    order_type = raw["order_type"]
    if order_type not in ORDER_TYPES:
        raise Rejected(f"order_type must be mkt or lmt, got {order_type!r}")

    action = raw["action"]
    if action not in ACTIONS:
        raise Rejected(f"action must be one of {', '.join(ACTIONS)}, got {action!r}")

    qty = raw["qty"]
    if not _is_int(qty) or qty < 1:
        raise Rejected(f"qty must be an integer of at least 1, got {qty!r}")

    underlying = raw["underlying"]
    if not _is_int(underlying) or underlying < 1:
        raise Rejected(f"underlying must be an integer IB conid, got {underlying!r}")

    contract = raw["contract"]
    if contract not in CONTRACTS:
        raise Rejected(f"contract must be put, call, or underlying, got {contract!r}")

    expiry = strike = None
    if contract == "underlying":
        for k in ("expiry", "strike"):
            if present(k):
                raise Rejected(f"{k} is only for a put or a call; omit it for the underlying")
    else:
        for k in ("expiry", "strike"):
            if not present(k):
                raise Rejected(f"{k} is required for a {contract}")
        expiry = parse_expiry(raw["expiry"])
        strike = parse_strike(raw["strike"])
        if strike.kind in ("delta", "premium") and not CHAIN_SNAPSHOT_AVAILABLE:
            raise Rejected(f"{strike.kind} strikes need a chain snapshot at ref, which Robin does not have yet")

    ref = raw.get("ref") if present("ref") else "open"
    if ref not in REFS:
        raise Rejected(f"ref must be open or prev_close, got {ref!r}")

    lmt = None
    if order_type == "lmt":
        if not present("lmt_prc"):
            raise Rejected("lmt_prc is required for a lmt order")
        lmt = parse_limit(raw["lmt_prc"])
    elif present("lmt_prc"):
        raise Rejected("lmt_prc is not allowed on a mkt order")

    return Order(
        id=oid, session=session, order_type=order_type, action=action, qty=qty,
        underlying=underlying, contract=contract, expiry=expiry, strike=strike,
        ref=ref, lmt_prc=lmt,
    )


# ---------------------------------------------------------------------------
# Expiry
# ---------------------------------------------------------------------------

def third_friday(year: int, month: int) -> date:
    first = date(year, month, 1)
    first_friday = first + timedelta(days=(4 - first.weekday()) % 7)
    return first_friday + timedelta(days=14)


def _is_weekly(e: date, live: set) -> bool:
    """Friday, or the Thursday before a Friday that is not listed (a holiday)."""
    if e.weekday() == 4:
        return True
    return e.weekday() == 3 and (e + timedelta(days=1)) not in live


def _is_monthly(e: date, live: set) -> bool:
    tf = third_friday(e.year, e.month)
    return e == tf or (e == tf - timedelta(days=1) and tf not in live)


def resolve_expiry(exp: Expiry, session: date, listed: Iterable[date]) -> date:
    """Pick the listed expiry the token names, counted in calendar days from session."""
    live_set = {e for e in listed if e >= session}
    live = sorted(live_set)
    if not live:
        raise Unresolved(f"no listed expiries on or after {session}")

    if exp.kind in ("dte_plus", "dte_minus", "dte"):
        target = session + timedelta(days=exp.days)
        if exp.kind == "dte_plus":
            hits = [e for e in live if e >= target]
            if hits:
                return hits[0]
        elif exp.kind == "dte_minus":
            hits = [e for e in live if e <= target]
            if hits:
                return hits[-1]
        elif target in live_set:
            return target
        raise Unresolved(f"no listed expiry for {exp.days}DTE{'+' if exp.kind == 'dte_plus' else '-' if exp.kind == 'dte_minus' else ''} from {session}")

    if exp.kind == "date":
        if exp.on in live_set:
            return exp.on
        raise Unresolved(f"{exp.on} is not a listed expiry on {session}")

    # Reading: W+ and M+ are the first one strictly after the session.
    if exp.kind == "weekly":
        for e in live:
            if e > session and _is_weekly(e, live_set):
                return e
        raise Unresolved(f"no listed weekly after {session}")
    if exp.kind == "monthly":
        for e in live:
            if e > session and _is_monthly(e, live_set):
                return e
        raise Unresolved(f"no listed monthly after {session}")

    raise AssertionError(f"unhandled expiry kind {exp.kind}")


# ---------------------------------------------------------------------------
# Strike
# ---------------------------------------------------------------------------

def resolve_strike(
    strike: Strike,
    right: str,
    ref_price: Optional[float],
    listed: Optional[Iterable[float]],
) -> float:
    """Snap the token to a listed strike for the already-resolved expiry.

    right is "put" or "call". listed is the strikes for that expiry, or None
    when no chain was fetched (only a bare number works then).
    """
    if right not in ("put", "call"):
        raise ValueError(f"right must be put or call, got {right!r}")
    strikes = sorted(set(float(s) for s in listed)) if listed is not None else None

    if strike.kind == "number":
        if strikes is None:
            return strike.value
        for s in strikes:
            if abs(s - strike.value) < _STRIKE_TOL:
                return s
        raise Unresolved(f"strike {strike.value:g} is not listed for this expiry")

    if strike.kind in ("delta", "premium"):
        raise Unresolved(f"{strike.kind} strikes need a chain snapshot at ref")
    if ref_price is None:
        raise Unresolved("no reference print for the underlying")
    if not strikes:
        raise Unresolved("no listed strikes for this expiry")

    # ATM: closest to ref. A tie goes to the lower strike.
    atm = min(range(len(strikes)), key=lambda i: (round(abs(strikes[i] - ref_price), 9), strikes[i]))

    if strike.kind == "atm":
        return strikes[atm]

    if strike.kind in ("otm", "itm"):
        out = -1 if right == "put" else 1     # a put's OTM direction is down
        step = out if strike.kind == "otm" else -out
        i = atm + step * int(strike.value)
        if not 0 <= i < len(strikes):
            raise Unresolved(f"{strike.kind}:{int(strike.value)} runs off the listed strikes")
        return strikes[i]

    if strike.kind == "pct":
        target = ref_price * (1 + strike.value / 100.0)
        # A tie goes further out of the money: lower for a put, higher for a call.
        sign = 1 if right == "put" else -1
        return min(strikes, key=lambda s: (round(abs(s - target), 9), sign * s))

    raise AssertionError(f"unhandled strike kind {strike.kind}")


# ---------------------------------------------------------------------------
# Limit price and fill
# ---------------------------------------------------------------------------

def resolve_limit(limit: Limit, quote: Optional[Mapping[str, Optional[float]]] = None) -> float:
    """The limit as a price. quote is {"bid": .., "ask": ..} for the contract at ref."""
    if limit.kind == "number":
        return limit.value
    bid = quote.get("bid") if quote else None
    ask = quote.get("ask") if quote else None
    if bid is None or ask is None:
        raise Unresolved(f"no {limit.quote} quote at ref for the contract")
    if bid < 0 or ask <= 0 or ask < bid:
        raise Unresolved(f"quote at ref is not usable (bid {bid}, ask {ask})")
    base = {"bid": bid, "ask": ask, "mid": (bid + ask) / 2.0}[limit.quote]
    price = round(base + limit.offset, 4)
    if price <= 0:
        raise Unresolved(f"{limit.quote}{limit.offset:+g} comes to {price}, not a positive price")
    return price


def fill(order: Order, bar: Mapping[str, Optional[float]], limit_price: Optional[float] = None) -> Fill:
    """Decide the fill from the resolved contract's bar for the session.

    bar has open, high, low. A market order fills at the open. A limit buy
    or cover fills at the open if the open is already through the limit,
    otherwise at the limit if the low trades through it. A sell or short is
    the mirror image on the high. All or nothing.
    """
    def need(k):
        v = bar.get(k)
        if v is None:
            raise Unresolved(f"no {k} print for the contract on {order.session}")
        return float(v)

    opn = need("open")
    if order.order_type == "mkt":
        return Fill("filled", opn)

    if limit_price is None:
        raise ValueError("a lmt order needs limit_price")
    if order.action in BUY_SIDE:
        low = need("low")
        if opn <= limit_price:
            return Fill("filled", opn)
        if low <= limit_price:
            return Fill("filled", limit_price)
        return Fill("unfilled", None)

    high = need("high")
    if opn >= limit_price:
        return Fill("filled", opn)
    if high >= limit_price:
        return Fill("filled", limit_price)
    return Fill("unfilled", None)


def check_position(action: str, qty: int, held: int) -> None:
    """Reject an order the book cannot take. held is the signed quantity of
    this exact contract (shares, or contracts) before the order.

    Reading: BUY and SHT only open or add, so BUY against a short and SHT
    against a long are rejected the same way an over-sized SEL or BTC is.
    """
    if action == "BUY" and held < 0:
        raise Rejected(f"BUY against a short of {-held}; use BTC to cover")
    if action == "SHT" and held > 0:
        raise Rejected(f"SHT against a long of {held}; use SEL to close")
    if action == "SEL":
        if held <= 0:
            raise Rejected("SEL with no long to sell")
        if qty > held:
            raise Rejected(f"SEL {qty} is more than the long {held}; one order cannot flip a long into a short")
    if action == "BTC":
        if held >= 0:
            raise Rejected("BTC with no short to cover")
        if qty > -held:
            raise Rejected(f"BTC {qty} is more than the short {-held}; one order cannot flip a short into a long")
