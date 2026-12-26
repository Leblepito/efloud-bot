#!/usr/bin/env python3
"""ADR-0011 step 2, the forward shadow check, computed in code (spec 2026-12-26).

One verdict on the first 100 shadow trades OPENED at or after the registered start:
PASS when their mean NET R is > 0 and at least half of the offline OOS mean NET R at
the same costs. Until all 100 are closed the answer is WAIT and shows only counts:
looking at the result after each trade and stopping at the first good moment would let
a candidate without an edge pass about half of the time. Later trades never change a
verdict. The sample goes by entry, not by close, so slow winners are not left out.

PASS is not a permission to trade: ADR-0011 step 3 and ADR-0003 still apply.

Registration (yaml, committed before the shadow starts):
    family: <family of the offline spec>
    variant: <rule version>
    registered_at: 2027-01-01
    start: 2027-01-02T00:00:00
    offline_verdict: <edge_gate.py --json file>
    offline_verdict_sha256: <its SHA-256>

Trades (json): {"cost": {"commission_pct", "funding_pct_per_8h", "slippage"},
    "trades": [{"symbol", "direction", "opened_at", "closed_at" or null, "net_r"}]}
Times are UTC. List every shadow trade, the open ones too.

Exit codes: 0 PASS, 1 FAIL, 2 WAIT, 3 usage / input error.

Usage:
    python scripts/forward_gate.py --registration reg.yaml --trades trades.json [--json out.json]
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import sys
from pathlib import Path

import pandas as pd
import yaml

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts.edge_gate import GateError  # noqa: E402

N_TRADES = 100
MIN_SHARE_OF_OFFLINE = 0.5
EXIT = {"PASS": 0, "FAIL": 1, "WAIT": 2}
EXIT_ERROR = 3


def _utc(value, what: str) -> pd.Timestamp:
    try:
        ts = pd.Timestamp(value)
    except (ValueError, TypeError) as e:
        raise GateError(f"{what} is not a time: {value!r}") from e
    if pd.isna(ts):
        raise GateError(f"{what} is missing")
    return ts.tz_convert("UTC").tz_localize(None) if ts.tzinfo is not None else ts


def _offline_mean(registration: dict, offline: dict, cost: dict) -> float:
    """OOS mean NET R of the offline GO, at the cost model the shadow uses."""
    if offline["verdict"] != "GO":
        raise GateError(f"offline verdict is {offline['verdict']}, not GO")
    if offline["family"] != registration["family"]:
        raise GateError(f"offline verdict is for family {offline['family']!r}")
    recorded = offline["cost"]
    pct = recorded["recorded_commission_pct"]
    if (cost["commission_pct"] != pct or recorded["funding_pct_per_8h"] != [cost["funding_pct_per_8h"]]
            or recorded["slippage"] != cost["slippage"]):
        raise GateError(f"shadow costs {cost} differ from the offline costs {recorded}")
    mean = next(x["criteria"]["oos_mean_net_r"]["value"] for x in offline["by_commission"]
                if x["commission_pct"] == pct)
    if not mean or not mean > 0:
        raise GateError(f"offline OOS mean NET R is {mean}")
    return float(mean)


def _sample(trades: list[dict], start: pd.Timestamp) -> list[tuple]:
    """(opened, symbol, direction, net R or None while open) of the first trades by entry."""
    rows, seen = [], set()
    for t in trades:
        opened = _utc(t["opened_at"], "opened_at")
        key = (opened, t["symbol"], t["direction"])
        if key in seen:
            raise GateError(f"trade listed twice: {key}")
        seen.add(key)
        if opened < start:
            continue
        r = None
        if t["closed_at"] is not None:
            r = t["net_r"]
            if isinstance(r, bool) or not isinstance(r, (int, float)) or not math.isfinite(r):
                raise GateError(f"closed trade without a NET R: {key}")
            if _utc(t["closed_at"], "closed_at") < opened:
                raise GateError(f"trade closed before it opened: {key}")
        rows.append((*key, r))
    return sorted(rows, key=lambda row: row[:3])[:N_TRADES]


def evaluate_forward(registration: dict, offline: dict, shadow: dict) -> dict:
    for key in ("family", "variant", "registered_at", "start"):
        if registration.get(key) in (None, ""):
            raise GateError(f"registration needs '{key}'")
    start = _utc(registration["start"], "start")
    if _utc(registration["registered_at"], "registered_at") > start:
        raise GateError("the shadow was registered after its start")
    offline_mean = _offline_mean(registration, offline, shadow["cost"])
    sample = _sample(shadow["trades"], start)
    closed = [row[3] for row in sample if row[3] is not None]
    out = {"verdict": "WAIT", "family": registration["family"], "variant": registration["variant"],
           "start": str(start), "n_needed": N_TRADES, "n_opened": len(sample),
           "n_closed": len(closed)}
    if len(closed) < N_TRADES:
        return out
    mean = math.fsum(closed) / N_TRADES
    needed = MIN_SHARE_OF_OFFLINE * offline_mean
    # tolerance: a mean of exactly half must not fail on a float hair
    passed = mean > 0 and mean >= needed - 1e-12
    return {**out, "verdict": "PASS" if passed else "FAIL", "mean_net_r": mean,
            "mean_net_r_needed": needed, "offline_oos_mean_net_r": offline_mean,
            "last_entry": str(sample[-1][0])}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--registration", required=True, help="registration yaml, committed before the start")
    ap.add_argument("--trades", required=True, help="shadow trades json")
    ap.add_argument("--json", help="write the verdict JSON here")
    args = ap.parse_args(argv)
    try:
        registration = yaml.safe_load(Path(args.registration).read_text(encoding="utf-8")) or {}
        offline = Path(registration["offline_verdict"]).read_bytes()
        if hashlib.sha256(offline).hexdigest() != registration["offline_verdict_sha256"]:
            raise GateError("the offline verdict file changed after the registration")
        out = evaluate_forward(registration, json.loads(offline),
                               json.loads(Path(args.trades).read_text(encoding="utf-8")))
    except (GateError, OSError, ValueError, KeyError, TypeError) as e:
        print(f"forward_gate: error: {type(e).__name__}: {e}", file=sys.stderr)
        return EXIT_ERROR
    text = json.dumps(out, indent=2)
    print(text)
    if args.json:
        Path(args.json).write_text(text + "\n", encoding="utf-8")
    return EXIT[out["verdict"]]


if __name__ == "__main__":
    sys.exit(main())
