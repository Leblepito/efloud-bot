"""bt-10 / L12 (audit 2026-12-05 F8): the CLI must not silently test the v1 path.

With ``engine.smc_version: v2`` the live orchestrator only executes v2 (and
mutes v1) for a symbol that is explicitly in ``engine.smc_v2_symbols`` AND
when ``engine.smc_v2_shadow`` is ``false`` (engine/safe_orchestrator.py
``_v2_entry_active`` / ``_place_v2_entry_order``; the shadow key defaults to
``True`` = fail-closed). A dropped shadow key or a symbol outside the whitelist
therefore made the backtest trade v1 market entries without a word.
"""
from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml

import backtest.cli as cli

_LIVE = Path(__file__).resolve().parents[2] / "configs" / "config.phase2_1k.yaml"


def _live_cfg() -> dict:
    return yaml.safe_load(_LIVE.read_text(encoding="utf-8"))


def _write(tmp_path, cfg) -> str:
    p = tmp_path / "cfg.yaml"
    p.write_text(yaml.safe_dump(cfg), encoding="utf-8")
    return str(p)


@pytest.fixture
def no_data(monkeypatch):
    """Any data load means the trap check did not stop the run first."""
    def _boom(*a, **k):
        raise AssertionError("the run started: the v2 config trap was not caught")
    monkeypatch.setattr(cli, "_load_data_for_period", _boom)


class TestRequireLiveV2Path:
    def test_live_config_passes_for_whitelisted_symbols(self):
        cfg = _live_cfg()
        cli._require_live_v2_path(cfg, cfg["engine"]["smc_v2_symbols"][:2])

    def test_missing_shadow_key_fails(self):
        cfg = _live_cfg()
        del cfg["engine"]["smc_v2_shadow"]
        with pytest.raises(SystemExit, match="smc_v2_shadow"):
            cli._require_live_v2_path(cfg, ["BTC/USDT"])

    def test_shadow_true_fails(self):
        cfg = _live_cfg()
        cfg["engine"]["smc_v2_shadow"] = True
        with pytest.raises(SystemExit, match="smc_v2_shadow"):
            cli._require_live_v2_path(cfg, ["BTC/USDT"])

    def test_symbol_outside_whitelist_fails(self):
        cfg = _live_cfg()
        assert "AVAX/USDT" not in cfg["engine"]["smc_v2_symbols"]
        with pytest.raises(SystemExit, match="AVAX/USDT"):
            cli._require_live_v2_path(cfg, ["BTC/USDT", "AVAX/USDT"])

    def test_wildcard_is_not_membership(self):
        # live rejects '*' with shadow:false and leaves v1 un-muted
        cfg = _live_cfg()
        cfg["engine"]["smc_v2_symbols"] = ["*"]
        with pytest.raises(SystemExit, match="BTC/USDT"):
            cli._require_live_v2_path(cfg, ["BTC/USDT"])

    def test_non_list_whitelist_fails(self):
        cfg = _live_cfg()
        cfg["engine"]["smc_v2_symbols"] = "BTC/USDT"
        with pytest.raises(SystemExit, match="smc_v2_symbols"):
            cli._require_live_v2_path(cfg, ["BTC/USDT"])

    def test_v1_config_is_a_deliberate_choice(self):
        cfg = _live_cfg()
        cfg["engine"]["smc_version"] = "v1"
        del cfg["engine"]["smc_v2_shadow"]
        cli._require_live_v2_path(cfg, ["AVAX/USDT"])


class TestCommandsFailLoudly:
    def test_single_stops_before_loading_data(self, tmp_path, no_data):
        cfg = _live_cfg()
        del cfg["engine"]["smc_v2_shadow"]
        args = SimpleNamespace(config=_write(tmp_path, cfg), symbol="BTC/USDT",
                               period_days=30, balance=None, end=None)
        with pytest.raises(SystemExit, match="smc_v2_shadow"):
            cli.cmd_single(args)

    def test_portfolio_stops_on_a_symbol_outside_the_whitelist(self, tmp_path, no_data):
        args = SimpleNamespace(config=_write(tmp_path, _live_cfg()),
                               symbols="BTC/USDT,AVAX/USDT", period_days=30,
                               balance=None, end=None)
        with pytest.raises(SystemExit, match="AVAX/USDT"):
            cli.cmd_portfolio(args)

    def test_grid_checks_every_expanded_config(self, tmp_path, monkeypatch, no_data):
        base = tmp_path / "base.yaml"
        base.write_text(yaml.safe_dump(_live_cfg()), encoding="utf-8")
        grid = tmp_path / "grid.yaml"
        grid.write_text(yaml.safe_dump({"base": str(base),
                                        "overrides": {"engine.smc_v2_shadow": [False, True]}}),
                        encoding="utf-8")
        monkeypatch.setattr(cli, "capture_provenance",
                            lambda *a, **k: pytest.fail("grid started before the trap check"))
        args = SimpleNamespace(grid=str(grid), symbols="BTC/USDT", period_days=30,
                               balance=None, end=None, workers=1)
        with pytest.raises(SystemExit, match="smc_v2_shadow"):
            cli.cmd_grid(args)
