# Daily trend following: PASS

- family `daily-trend_1d_10sym_OOS-2021_2025-06-01_2026-06-08`, spec `docs/research/2026-12-25-daily-trend-spec.md`, git `bc476b8c39e1ce4e734e8e2dd4128c5c8cecb413`
- symbols: ADA/USDT, BCH/USDT, BNB/USDT, BTC/USDT, DOGE/USDT, ETH/USDT, LINK/USDT, SOL/USDT, TRX/USDT, XRP/USDT; first bar 2020-09-14 00:00:00, last bar 2026-12-05 00:00:00
- cost: 0.12% of traded notional per side, funding 0.03%/day on gross open notional

| id | rule | window | days | gross | net | Sharpe | max DD |
|---|---|---|---|---|---|---|---|
| D1 | Time-series momentum 30d | A | 365 | +279.4% | +262.8% | +2.85 | -54.6% |
| D1 | Time-series momentum 30d | B | 372 | +23.7% | +3.7% | +0.08 | -42.1% |
| D1 | Time-series momentum 30d | seen (descriptive) | 1242 | +54.9% | -8.4% | -0.05 | -72.0% |
| D2 | EMA 10/50 | A | 365 | +247.1% | +234.5% | +2.42 | -50.3% |
| D2 | EMA 10/50 | B | 372 | +47.6% | +34.6% | +0.72 | -32.8% |
| D2 | EMA 10/50 | seen (descriptive) | 1242 | +4.3% | -41.4% | -0.24 | -127.9% |
| - | Equal-weight buy and hold (funding only) | A | 365 | +306.1% | +295.2% | +2.62 | -68.6% |
| - | Equal-weight buy and hold (funding only) | B | 372 | -34.4% | -45.5% | -0.80 | -92.8% |
| - | Equal-weight buy and hold (funding only) | seen (descriptive) | 1242 | +133.5% | +96.3% | +0.44 | -96.0% |

## D1 Time-series momentum 30d: PASS

- pooled A + B: 737 days, net +266.6%, Sharpe +1.82
- net_a_and_b: [2.6284985075224805, 0.03709482511652104] (net > 0 in window A and in window B) -> PASS
- bootstrap_lb: 0.0009754512101761436 (> 0 (one-sided 0.05/2, days)) -> PASS
- sharpe: 1.818032020625136 (>= 1.0) -> PASS
- positive_quarters: 0.7777777777777778 (>= 0.6 of 9 quarters) -> PASS
- entries: 601 (>= 50) -> PASS
- positive_symbols: 10 (>= 6 of 10) -> PASS
- quarterly net: 2021Q1 +162.9%, 2021Q2 +49.4%, 2021Q3 +47.4%, 2021Q4 +3.1%, 2025Q2 -5.2%, 2025Q3 +8.5%, 2025Q4 +20.6%, 2026Q1 -26.8%, 2026Q2 +6.6%
- per symbol net (A + B): BTC +6.5%, ETH +23.1%, XRP +11.0%, DOGE +73.3%, SOL +35.4%, BNB +37.7%, TRX +15.9%, LINK +8.1%, BCH +24.4%, ADA +31.0%

## D2 EMA 10/50: PASS

- pooled A + B: 737 days, net +269.2%, Sharpe +1.75
- net_a_and_b: [2.345296459240787, 0.34628132604012307] (net > 0 in window A and in window B) -> PASS
- bootstrap_lb: 0.0008716647681406529 (> 0 (one-sided 0.05/2, days)) -> PASS
- sharpe: 1.7510163154340996 (>= 1.0) -> PASS
- positive_quarters: 1.0 (>= 0.6 of 9 quarters) -> PASS
- entries: 144 (>= 50) -> PASS
- positive_symbols: 10 (>= 6 of 10) -> PASS
- quarterly net: 2021Q1 +150.5%, 2021Q2 +50.5%, 2021Q3 +21.4%, 2021Q4 +12.1%, 2025Q2 +1.9%, 2025Q3 +11.4%, 2025Q4 +8.4%, 2026Q1 +7.2%, 2026Q2 +5.7%
- per symbol net (A + B): BTC +7.2%, ETH +18.7%, XRP +4.4%, DOGE +82.4%, SOL +40.0%, BNB +33.6%, TRX +13.4%, LINK +10.2%, BCH +14.2%, ADA +45.1%

## Holdout 2026-06-08 .. 2026-12-06 (exclusive): STANDS (D1, D2): shadow observation only, not a live candidate

| id | days | gross | net | Sharpe | max DD | verdict |
|---|---|---|---|---|---|---|
| D1 | 181 | +37.2% | +29.3% | +1.34 | -28.4% | STANDS |
| D2 | 181 | +42.1% | +35.9% | +1.70 | -21.8% | STANDS |
| buy and hold | 181 | -23.4% | -28.8% | -1.15 | -65.7% | - |

- D1: net_positive 0.2930469523333901 -> PASS; beats_buy_and_hold [0.2930469523333901, -0.28782995613921664] -> PASS; positive_symbols 7 -> PASS
- D1 per symbol net: BTC +5.6%, ETH +7.0%, XRP -0.9%, DOGE +4.3%, SOL +4.7%, BNB +6.9%, TRX -0.8%, LINK +6.9%, BCH -8.1%, ADA +3.6%

- D2: net_positive 0.3589238825343146 -> PASS; beats_buy_and_hold [0.3589238825343146, -0.28782995613921664] -> PASS; positive_symbols 8 -> PASS
- D2 per symbol net: BTC +5.4%, ETH +6.4%, XRP +1.7%, DOGE +4.1%, SOL +4.4%, BNB +6.2%, TRX -1.8%, LINK +6.1%, BCH -1.9%, ADA +5.2%
