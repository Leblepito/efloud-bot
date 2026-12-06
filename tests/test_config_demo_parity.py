"""Demo config = live V1 config except a whitelisted set of keys.

The demo bot (docker-compose.prod.yml `efloud-bot-demo`) runs the live strategy on
Binance Demo Trading so it can be compared trade-for-trade with V1. Any drift in
strategy / risk / safety between the two files defeats that, so it fails here.
"""
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
LIVE = ROOT / "configs" / "config.phase2_1k.yaml"
DEMO = ROOT / "configs" / "config.phase2_1k_demo.yaml"

ALLOWED_DIFF = {
    "exchange.testnet",
    "operation.log_file",
    "operation.state_dir",
    "operation.reports_dir",
}


def _flat(d, prefix=""):
    out = {}
    for k, v in d.items():
        key = f"{prefix}{k}"
        if isinstance(v, dict):
            out.update(_flat(v, key + "."))
        else:
            out[key] = v
    return out


def _load(p):
    return _flat(yaml.safe_load(p.read_text(encoding="utf-8")))


def test_demo_differs_from_live_only_in_whitelisted_keys():
    live, demo = _load(LIVE), _load(DEMO)
    assert set(live) == set(demo), set(live) ^ set(demo)
    diff = {k for k in live if live[k] != demo[k]}
    assert diff == ALLOWED_DIFF, diff


def test_demo_is_testnet_and_live_is_mainnet():
    live, demo = _load(LIVE), _load(DEMO)
    assert live["exchange.testnet"] is False
    assert demo["exchange.testnet"] is True


def test_demo_state_dirs_are_not_shared_with_any_other_config():
    demo = _load(DEMO)
    mine = {demo["operation.state_dir"], demo["operation.reports_dir"]}
    for other in (ROOT / "configs").glob("*.yaml"):
        if other == DEMO:
            continue
        o = _load(other)
        theirs = {o.get("operation.state_dir"), o.get("operation.reports_dir")}
        assert not (mine & theirs), (other.name, mine & theirs)
