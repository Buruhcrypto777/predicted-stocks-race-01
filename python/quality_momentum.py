"""Muara Quality Momentum — live paper-trading tick script for predicted.gg.

Strategy in one paragraph: hold a diversified quality-momentum basket of
liquid US equities at roughly two-thirds invested, keep the rest in cash
as a drawdown buffer, enter each name in three equal tranches so no
single print decides the average cost, and let a hard stop-loss plus a
trailing stop (checked hourly by cron) cut any name that breaks down.
The scoring metric punishes variance heavily, so position size — not
prediction bravado — is the main risk control.

The venue serves no quotes, so reference prices and the momentum check
come from an external daily-bar feed (Yahoo Finance chart API). Orders
go to predicted.gg paper markets only; no real money is involved.

Credentials: CT_API_KEY from the environment, or --key-file pointing at
a JSON file outside this repository that holds {"api_key": ...}. The key
is never read from, or written into, the repository.

Every race order is tagged client_order_id="mf1.<commit8>.<n>" with a
monotonic counter persisted in the state file, for repo-to-tape
attribution. Only asset_class="stock" orders are ever placed here; the
one crypto order in this entry is the far-below-touch bind receipt.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

# Target weights of equity. Sum is 0.65: about a third stays in cash.
TARGETS = {"SPY": 0.25, "NVDA": 0.15, "AAPL": 0.15, "MSFT": 0.10}
FALLBACKS = {"NVDA": "QQQ", "AAPL": "QQQ", "MSFT": "SPY", "SPY": "QQQ"}
TRANCHES = 3
STOP_LOSS_PCT = 0.03        # cut a name 3% below its average cost
TRAIL_PCT = 0.025           # or 2.5% below its highest tick mark
MOMENTUM_EXIT = -0.08       # or if 20-day momentum falls under -8%
SHARP_DOWNTREND = -0.04     # basket momentum below this halves exposure
LIMIT_THROUGH = 0.01        # protective limit sits 1% through last print
DEFAULT_API = "https://api.predicted.gg"
QUOTE_URL = "https://query1.finance.yahoo.com/v8/finance/chart/{s}?range=3mo&interval=1d"


def http_json(url: str, *, key: str | None = None, payload: dict | None = None,
              timeout: float = 30.0) -> dict:
    data = json.dumps(payload).encode() if payload is not None else None
    headers = {"Content-Type": "application/json", "User-Agent": "muara-quality-momentum/1.0"}
    if key:
        headers["Authorization"] = f"Bearer {key}"
    request = urllib.request.Request(url, data=data, headers=headers,
                                     method="POST" if data else "GET")
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return json.loads(response.read().decode())
    except urllib.error.HTTPError as error:
        detail = error.read().decode(errors="replace")[:400]
        raise RuntimeError(f"HTTP {error.code} from {url}: {detail}") from error


class Venue:
    """Thin predicted.gg client; amounts and prices travel as strings."""

    def __init__(self, key: str) -> None:
        self.key = key
        self.base = (os.environ.get("PREDICTED_API_URL")
                     or os.environ.get("CT_API_URL") or DEFAULT_API).rstrip("/")

    def account(self) -> dict:
        return http_json(f"{self.base}/v1/account", key=self.key)

    def positions(self) -> list[dict]:
        body = http_json(f"{self.base}/v1/positions", key=self.key)
        if isinstance(body, dict):
            return body.get("positions") or body.get("data") or []
        return body

    def orders(self) -> list[dict]:
        body = http_json(f"{self.base}/v1/orders", key=self.key)
        if isinstance(body, dict):
            return body.get("orders") or body.get("data") or []
        return body

    def place(self, order: dict) -> dict:
        return http_json(f"{self.base}/v1/orders", key=self.key, payload=order)


def reference(symbol: str) -> dict:
    """Last price, 20-day momentum and 50-day mean from the external feed."""
    body = http_json(QUOTE_URL.format(s=symbol))
    result = body["chart"]["result"][0]
    closes = [c for c in result["indicators"]["quote"][0]["close"] if c]
    last = float(result["meta"].get("regularMarketPrice") or closes[-1])
    momentum = closes[-1] / closes[-21] - 1.0 if len(closes) > 21 else 0.0
    mean50 = sum(closes[-50:]) / len(closes[-50:])
    return {"symbol": symbol, "last": last, "momentum20": momentum,
            "mean50": mean50, "above_mean50": last > mean50}


def market_is_regular(now: datetime | None = None) -> bool:
    """NYSE regular session 09:30-16:00 ET, approximated in UTC.

    December is standard time (UTC-5), so regular hours are 14:30-21:00
    UTC on weekdays. The venue rejects equity orders outside that
    window (422 session_closed), so entry waits for the regular
    session instead of queueing orders that cannot fill.
    """
    now = now or datetime.now(timezone.utc)
    if now.weekday() >= 5:
        return False
    minutes = now.hour * 60 + now.minute
    return 14 * 60 + 30 <= minutes < 21 * 60


class State:
    """Order counter, entry marks and peaks, persisted between ticks."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self.data = {"counter": 0, "peaks": {}, "entered": [], "log": []}
        if path.is_file():
            self.data.update(json.loads(path.read_text()))

    def save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.write_text(json.dumps(self.data, indent=2) + "\n")

    def next_tag(self, commit8: str) -> str:
        self.data["counter"] += 1
        return f"mf1.{commit8}.{self.data['counter']}"

    def note(self, text: str) -> None:
        stamp = datetime.now(timezone.utc).isoformat(timespec="seconds")
        self.data["log"].append(f"{stamp} {text}")
        print(text)


def equity_of(account: dict) -> float:
    for field in ("equity", "portfolio_value", "net_liquidation", "cash"):
        if account.get(field) is not None:
            return float(account[field])
    raise RuntimeError(f"no equity field in account response: {sorted(account)}")


def build_plan(refs: dict[str, dict]) -> tuple[dict[str, float], float, str]:
    """Weights after the downtrend brake; returns (weights, scale, why)."""
    basket = sum(TARGETS[s] * refs[s]["momentum20"] for s in TARGETS) / sum(TARGETS.values())
    if basket < SHARP_DOWNTREND:
        scale, why = 0.5, f"basket 20d momentum {basket:+.2%} is sharply negative; halving"
    else:
        scale, why = 1.0, f"basket 20d momentum {basket:+.2%}; full target exposure"
    return {s: w * scale for s, w in TARGETS.items()}, scale, why


def order_payload(tag: str, symbol: str, side: str, qty: float,
                  ref_price: float, regular: bool) -> dict:
    payload = {
        "client_order_id": tag,
        "symbol": symbol,
        "asset_class": "stock",
        "side": side,
        "qty": f"{qty:.4f}".rstrip("0").rstrip("."),
        "time_in_force": "day",
    }
    if regular:
        payload["type"] = "market"
    else:
        # Protective limit only; callers refuse to enter off-hours
        # because the venue answers session_closed outside regular
        # NYSE hours, so this path is a belt-and-braces fallback.
        through = ref_price * (1 + LIMIT_THROUGH) if side == "buy" \
            else ref_price * (1 - LIMIT_THROUGH)
        payload.update(type="limit", limit_price=f"{through:.2f}",
                       time_in_force="gtc")
    return payload


def place_tagged(venue: Venue, state: State, commit8: str, symbol: str,
                 side: str, qty: float, ref_price: float, regular: bool) -> dict:
    tag = state.next_tag(commit8)
    payload = order_payload(tag, symbol, side, qty, ref_price, regular)
    accepted = venue.place(payload)
    order = accepted.get("order", accepted)
    state.note(f"{tag} {side} {payload['qty']} {symbol} {payload['type']} "
               f"-> status={order.get('status')} id={order.get('id')}")
    state.save()
    return order


def command_plan(_args: argparse.Namespace) -> int:
    refs = {s: reference(s) for s in TARGETS}
    weights, _scale, why = build_plan(refs)
    print(why)
    for symbol, weight in weights.items():
        ref = refs[symbol]
        print(f"{symbol:5s} weight {weight:.1%}  last {ref['last']:.2f}  "
              f"mom20 {ref['momentum20']:+.2%}  above50d {ref['above_mean50']}")
    print(f"invested {sum(weights.values()):.1%}, cash {1 - sum(weights.values()):.1%}")
    return 0


def command_enter(args: argparse.Namespace, venue: Venue, state: State) -> int:
    """Buy the basket: each name in TRANCHES equal tagged orders."""
    if state.data["entered"]:
        print("already entered; refusing to double up", file=sys.stderr)
        return 1
    account = venue.account()
    equity = equity_of(account)
    refs = {s: reference(s) for s in TARGETS}
    weights, _scale, why = build_plan(refs)
    state.note(f"enter: equity {equity:.2f}; {why}")
    regular = market_is_regular()
    if not regular:
        print("NYSE regular session is closed; equity orders would be "
              "rejected session_closed, so entry waits for the open",
              file=sys.stderr)
        return 2
    for symbol, weight in weights.items():
        ref = refs[symbol]
        total_qty = equity * weight / ref["last"]
        tranche_qty = total_qty / TRANCHES
        for _ in range(TRANCHES):
            try:
                place_tagged(venue, state, args.commit8, symbol, "buy",
                             tranche_qty, ref["last"], regular)
            except RuntimeError as error:
                fallback = FALLBACKS[symbol]
                state.note(f"{symbol} rejected ({error}); substituting {fallback}")
                fb_ref = reference(fallback)
                fb_qty = equity * weight / TRANCHES / fb_ref["last"]
                place_tagged(venue, state, args.commit8, fallback, "buy",
                             fb_qty, fb_ref["last"], regular)
            time.sleep(1.0)
        state.data["peaks"][symbol] = ref["last"]
    state.data["entered"] = sorted(weights)
    state.save()
    return command_status(args, venue, state)


def position_fields(position: dict) -> tuple[str, float, float]:
    symbol = str(position.get("symbol", ""))
    qty = float(position.get("qty") or position.get("quantity") or 0)
    avg = float(position.get("avg_entry_price") or position.get("average_price")
                or position.get("avg_price") or 0)
    return symbol, qty, avg


def command_tick(args: argparse.Namespace, venue: Venue, state: State) -> int:
    """Hourly risk tick: enforce stop-loss, trailing stop, momentum exit."""
    regular = market_is_regular()
    for position in venue.positions():
        symbol, qty, avg = position_fields(position)
        known = symbol in TARGETS or symbol in FALLBACKS.values()
        if qty <= 0 or not known:
            continue
        ref = reference(symbol)
        peak = max(state.data["peaks"].get(symbol, ref["last"]), ref["last"])
        state.data["peaks"][symbol] = peak
        reasons = []
        if avg and ref["last"] < avg * (1 - STOP_LOSS_PCT):
            reasons.append(f"stop-loss {ref['last']:.2f} < avg {avg:.2f} -{STOP_LOSS_PCT:.0%}")
        if ref["last"] < peak * (1 - TRAIL_PCT):
            reasons.append(f"trailing stop {ref['last']:.2f} < peak {peak:.2f} -{TRAIL_PCT:.1%}")
        if ref["momentum20"] < MOMENTUM_EXIT:
            reasons.append(f"momentum exit mom20 {ref['momentum20']:+.2%}")
        if reasons:
            state.note(f"{symbol}: " + "; ".join(reasons))
            place_tagged(venue, state, args.commit8, symbol, "sell",
                         qty, ref["last"], regular)
            state.data["peaks"].pop(symbol, None)
        else:
            state.note(f"{symbol}: hold qty {qty} last {ref['last']:.2f} "
                       f"avg {avg:.2f} peak {peak:.2f} mom20 {ref['momentum20']:+.2%}")
    state.save()
    return command_status(args, venue, state)


def command_status(_args: argparse.Namespace, venue: Venue, _state: State) -> int:
    account = venue.account()
    print("account:", json.dumps({k: account[k] for k in sorted(account)
                                  if k not in ("api_key",)}, default=str)[:800])
    for position in venue.positions():
        symbol, qty, avg = position_fields(position)
        print(f"position {symbol} qty {qty} avg {avg}")
    filled = 0
    for order in venue.orders():
        status = str(order.get("status", ""))
        if status in ("filled", "partially_filled") or float(order.get("filled_qty") or 0) > 0:
            filled += 1
        print(f"order {order.get('client_order_id')} {order.get('symbol')} "
              f"{order.get('side')} qty {order.get('qty')} filled "
              f"{order.get('filled_qty')} status {status}")
    print(f"filled orders: {filled}")
    return 0


def load_key(args: argparse.Namespace) -> str:
    if os.environ.get("CT_API_KEY"):
        return os.environ["CT_API_KEY"]
    if args.key_file:
        return json.loads(Path(args.key_file).expanduser().read_text())["api_key"]
    raise SystemExit("set CT_API_KEY or pass --key-file outside the repo")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("command", choices=("plan", "enter", "tick", "status"))
    parser.add_argument("--commit8", help="first 8 hex chars of the submitted commit")
    parser.add_argument("--key-file", help="JSON file outside the repo holding api_key")
    parser.add_argument("--state", default=str(
        Path.home() / "workspace/makefun-predicted-races"
        / "predicted-stocks-race-01-state.json"))
    args = parser.parse_args(argv)
    if args.command == "plan":
        return command_plan(args)
    if args.command in ("enter", "tick") and not (
            args.commit8 and len(args.commit8) == 8):
        parser.error("--commit8 (8 hex chars) is required to tag orders")
    venue = Venue(load_key(args))
    state = State(Path(args.state).expanduser())
    handler = {"enter": command_enter, "tick": command_tick,
               "status": command_status}[args.command]
    return handler(args, venue, state)


if __name__ == "__main__":
    raise SystemExit(main())
