# Live fill calibration — backtest cost block (bt-06, 2026-12-05)

Purpose: give the `backtest:` cost block in the live profile configs
(`configs/config.phase2_1k.yaml`, `config.phase2_long_1k.yaml`,
`config.phase2_scalp_1k.yaml`) a measured basis instead of hard-coded constants
(audit 2026-12-05 H5 / M4: `collab/outputs/claude-code/2026-12-05-backtest-correctness-audit.md`).

Source: the operator's Binance USD-M Futures trade-history export (6 months of
entries, 2026-06-21 → 2026-11-12). **Only the aggregates below are recorded.**
The raw export (orders, prices, sizes, account data) is not committed and must
not be.

## Aggregates

| Item | Value |
|---|---|
| fills / orders / symbols | 783 / 386 / 10 |
| maker fills | 0 (every fill is taker) |
| fee rate on USDT-paid fills | 0.05 % per leg (n = 221, std ≈ 0); the other 562 fills paid in BNB (BNB discount) |
| operator-stated canonical commission | **0.07 % per leg** |
| entry slippage vs the decision 15m bar close (market entries ≤ 120 s after the bar boundary, n = 155; + = adverse) | mean −0.0012 %, median 0.0000 %, **p75 0.0183 %**, p90 0.0511 % |
| median latency, bar close → fill | 25 s |
| SL / TP exit slippage vs trigger price | **not measurable** from this export (trigger prices absent) |

## Values set in the `backtest:` block

| Key | Value | Basis |
|---|---|---|
| `commission_pct` | 0.07 | operator-stated canonical rate; conservative against the observed 0.05 % taker (was 0.04, below the observed rate — audit M4) |
| `funding_pct_per_8h` | 0.01 | unchanged; now charged per real 00/08/16 UTC stamp on the notional still open (audit L3) |
| `entry_slip_pct` | 0.02 | calibrated: ≈ p75 of the measured entry slippage (was a hard-coded 0.05) |
| `sl_slip_pct` | 0.10 | **assumption** (unchanged default) — not measurable from the export |
| `exit_slip_pct` (TP leg) | 0.05 | **assumption** (unchanged default) — not measurable from the export |

Notes:

- Every live leg is taker (market entry, `STOP_MARKET` / `TAKE_PROFIT_MARKET`
  exits), which the 0 maker fills confirm; the commission applies to both legs.
- Entry slippage is measured against the decision-bar close, which is the price
  the backtest fills v2 entries at (bt-05); p75 rather than the median keeps the
  entry leg mildly pessimistic. The tail (p90 0.05 %) equals the old constant.
- SL / TP slippage stays at the old defaults until a source with trigger prices
  exists (e.g. journal `stopPrice` vs fill). Gate reports should state these two
  as assumptions and, where the verdict is close, show a sensitivity run
  (e.g. `sl_slip_pct` 0.05 and 0.20).

## Code behaviour (bt-06)

- `run_backtest` fails closed: a config without `backtest.commission_pct` and
  `backtest.funding_pct_per_8h` (and no explicit arguments) raises instead of
  running gross (audit M5).
- Slippage is read from the block (`backtest/slippage.py: slippage_from_config`);
  an absent key keeps the `SlippageConfig` default. The run result records the
  effective values under `slippage`.
- The CLI default `--balance` is the config's `safety.starting_balance` (audit M8).
