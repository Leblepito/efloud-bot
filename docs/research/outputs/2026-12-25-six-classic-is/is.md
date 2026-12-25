# Six classic strategies: CLOSED (no live-candidate variant passed the pre-gate; spec §3)

- family `six-classic_1h_10sym_IS-2022-01-01_2025-06-01`, spec `docs/research/2026-12-25-six-classic-strategies-spec.md`, git `4add5a74405a69e26f0946de31994d3aac7ab3e1`
- window: bar close in (2022-01-01, 2025-06-01] UTC; symbols: ADA/USDT, BCH/USDT, BNB/USDT, BTC/USDT, DOGE/USDT, ETH/USDT, LINK/USDT, SOL/USDT, TRX/USDT, XRP/USDT
- cost: 0.12% of traded notional per side (commission 0.07% + slippage 0.05%), funding 0.01%/8h on gross open notional

| id | strategy | gross | net | 1st half | 2nd half | Sharpe | max DD | + quarters | entries | net/entry bps | boot LB daily bps | verdict |
|---|---|---|---|---|---|---|---|---|---|---|---|---|
| S1 | Momentum | +107.2% | -9.8% | +8.0% | -17.7% | -0.11 | -41.4% | 8/14 | 1993 | -0.5 | -10.71 | FAIL |
| S2 | Mean reversion | +3.2% | -355.8% | -194.5% | -161.3% | -2.99 | -357.7% | 0/14 | 14211 | -2.5 | -41.61 | FAIL |
| S3 | Trend following | +116.3% | +36.4% | +19.7% | +16.6% | +0.21 | -58.0% | 8/14 | 1778 | +2.0 | -16.01 | FAIL |
| S4 | Pairs | -3.0% | -26.6% | -16.2% | -10.4% | -1.76 | -26.9% | 2/14 | 3932 | -0.7 | -3.81 | FAIL |
| S5 | Breakout | +89.1% | -3.6% | -31.7% | +28.1% | -0.02 | -80.1% | 6/14 | 2737 | -0.1 | -17.83 | FAIL |
| S6 | Grid martingale | +15.9% | -60.1% | -41.2% | -19.0% | -1.26 | -64.4% | 6/14 | 25273 | -0.2 | -10.29 | FAIL (not a live candidate) |
| K1 | Equal weight S1-S5 | +62.6% | -71.9% | -43.0% | -28.9% | -1.09 | -80.7% | 4/14 | 24651 | -0.3 | -13.16 | FAIL |
| K2 | Regime switch S3/S2 | -29.1% | -422.2% | -231.9% | -190.3% | -3.81 | -422.9% | 0/14 | 15621 | -2.7 | -46.39 | FAIL |

Returns are sums of daily returns on unit capital (gross exposure <= 1).

## S1 Momentum

- net_total_and_halves: [-0.09767130180740316, 0.07950620321881552, -0.17717750502621854] (total, first half, second half all > 0) -> FAIL
- bootstrap_lb: -0.0010707544622022796 (> 0 (one-sided 0.05/8, days)) -> FAIL
- positive_quarters: 0.5714285714285714 (>= 0.6) -> FAIL
- entries: 1993 (>= 100) -> PASS
- sharpe: -0.11250892980245929 (>= 1.0) -> FAIL
- quarterly net: 2022Q1 +3.6%, 2022Q2 +2.5%, 2022Q3 -10.3%, 2022Q4 +19.2%, 2023Q1 +3.1%, 2023Q2 +9.4%, 2023Q3 -17.4%, 2023Q4 +8.7%, 2024Q1 +3.9%, 2024Q2 -14.5%, 2024Q3 -13.6%, 2024Q4 +18.0%, 2025Q1 -18.7%, 2025Q2 -3.7%

## S2 Mean reversion

- net_total_and_halves: [-3.55809823431909, -1.944821113814127, -1.6132771205049632] (total, first half, second half all > 0) -> FAIL
- bootstrap_lb: -0.0041613853002869985 (> 0 (one-sided 0.05/8, days)) -> FAIL
- positive_quarters: 0.0 (>= 0.6) -> FAIL
- entries: 14211 (>= 100) -> PASS
- sharpe: -2.9850529808878523 (>= 1.0) -> FAIL
- quarterly net: 2022Q1 -49.4%, 2022Q2 -32.0%, 2022Q3 -10.1%, 2022Q4 -30.1%, 2023Q1 -24.2%, 2023Q2 -20.6%, 2023Q3 -31.0%, 2023Q4 -18.9%, 2024Q1 -17.6%, 2024Q2 -19.4%, 2024Q3 -31.8%, 2024Q4 -33.6%, 2025Q1 -31.5%, 2025Q2 -5.6%
- per symbol net: BTC -444.2%, ETH -463.3%, XRP -556.9%, DOGE -396.9%, SOL -329.4%, BNB -307.0%, TRX -292.5%, LINK -212.4%, BCH -212.4%, ADA -342.9%

## S3 Trend following

- net_total_and_halves: [0.36356091814448116, 0.19724052711961682, 0.1663203910248644] (total, first half, second half all > 0) -> PASS
- bootstrap_lb: -0.001601384279136782 (> 0 (one-sided 0.05/8, days)) -> FAIL
- positive_quarters: 0.5714285714285714 (>= 0.6) -> FAIL
- entries: 1778 (>= 100) -> PASS
- sharpe: 0.2100964396791766 (>= 1.0) -> FAIL
- quarterly net: 2022Q1 +8.6%, 2022Q2 +23.6%, 2022Q3 -30.7%, 2022Q4 +13.0%, 2023Q1 +10.8%, 2023Q2 -1.2%, 2023Q3 -3.3%, 2023Q4 +16.4%, 2024Q1 +18.0%, 2024Q2 -17.9%, 2024Q3 +3.3%, 2024Q4 +36.3%, 2025Q1 -39.7%, 2025Q2 -0.8%
- per symbol net: BTC -28.2%, ETH -24.3%, XRP -51.2%, DOGE +224.0%, SOL +289.4%, BNB -17.6%, TRX -298.3%, LINK +90.6%, BCH +9.9%, ADA +169.2%

## S4 Pairs

- net_total_and_halves: [-0.26633698422967306, -0.16221956372351712, -0.10411742050615591] (total, first half, second half all > 0) -> FAIL
- bootstrap_lb: -0.0003809142536688654 (> 0 (one-sided 0.05/8, days)) -> FAIL
- positive_quarters: 0.14285714285714285 (>= 0.6) -> FAIL
- entries: 3932 (>= 100) -> PASS
- sharpe: -1.7596516795256771 (>= 1.0) -> FAIL
- quarterly net: 2022Q1 -2.2%, 2022Q2 -2.2%, 2022Q3 -4.6%, 2022Q4 -2.1%, 2023Q1 -1.5%, 2023Q2 -2.4%, 2023Q3 -0.8%, 2023Q4 -0.8%, 2024Q1 -4.4%, 2024Q2 -2.6%, 2024Q3 +1.9%, 2024Q4 +0.2%, 2025Q1 -3.3%, 2025Q2 -1.7%
- pairs net positive: 10/45

## S5 Breakout

- net_total_and_halves: [-0.035854653488965826, -0.31730606900613817, 0.28145141551717245] (total, first half, second half all > 0) -> FAIL
- bootstrap_lb: -0.0017830399851100135 (> 0 (one-sided 0.05/8, days)) -> FAIL
- positive_quarters: 0.42857142857142855 (>= 0.6) -> FAIL
- entries: 2737 (>= 100) -> PASS
- sharpe: -0.022454160374288837 (>= 1.0) -> FAIL
- quarterly net: 2022Q1 +14.2%, 2022Q2 +3.5%, 2022Q3 -23.8%, 2022Q4 +1.4%, 2023Q1 -5.4%, 2023Q2 -9.6%, 2023Q3 -9.4%, 2023Q4 -1.9%, 2024Q1 +4.2%, 2024Q2 -2.8%, 2024Q3 +19.9%, 2024Q4 +32.1%, 2025Q1 -8.7%, 2025Q2 -17.4%
- per symbol net: BTC -34.1%, ETH -25.9%, XRP -78.6%, DOGE +83.3%, SOL +167.6%, BNB -114.2%, TRX -83.1%, LINK -21.1%, BCH +0.1%, ADA +70.2%

## S6 Grid martingale

- net_total_and_halves: [-0.6013079865535239, -0.41157031649003983, -0.18973767006348402] (total, first half, second half all > 0) -> FAIL
- bootstrap_lb: -0.001028848022098437 (> 0 (one-sided 0.05/8, days)) -> FAIL
- positive_quarters: 0.42857142857142855 (>= 0.6) -> FAIL
- entries: 25273 (>= 100) -> PASS
- sharpe: -1.256296367054509 (>= 1.0) -> FAIL
- quarterly net: 2022Q1 -17.8%, 2022Q2 -17.9%, 2022Q3 +2.5%, 2022Q4 -4.3%, 2023Q1 -0.2%, 2023Q2 +1.3%, 2023Q3 -4.2%, 2023Q4 +6.8%, 2024Q1 +3.5%, 2024Q2 -6.2%, 2024Q3 -12.6%, 2024Q4 +5.1%, 2025Q1 -17.4%, 2025Q2 +1.3%
- per symbol net: BTC -48.5%, ETH -104.8%, XRP -17.9%, DOGE -14.0%, SOL -79.6%, BNB -50.9%, TRX -55.4%, LINK -71.8%, BCH -105.3%, ADA -52.9%
- cycles: `{"n_incl_warm_up": 30402, "stopped": 712, "worst_cycle": -0.1881146872905761, "median_cycle": 0.0004263264748331165}`

## K1 Equal weight S1-S5

- net_total_and_halves: [-0.7188800511401301, -0.42952000324107, -0.28936004789906006] (total, first half, second half all > 0) -> FAIL
- bootstrap_lb: -0.001316220242217533 (> 0 (one-sided 0.05/8, days)) -> FAIL
- positive_quarters: 0.2857142857142857 (>= 0.6) -> FAIL
- entries: 24651 (>= 100) -> PASS
- sharpe: -1.0925445075437632 (>= 1.0) -> FAIL
- quarterly net: 2022Q1 -5.0%, 2022Q2 -0.9%, 2022Q3 -15.9%, 2022Q4 +0.3%, 2023Q1 -3.4%, 2023Q2 -4.9%, 2023Q3 -12.4%, 2023Q4 +0.7%, 2024Q1 +0.8%, 2024Q2 -11.5%, 2024Q3 -4.1%, 2024Q4 +10.6%, 2025Q1 -20.4%, 2025Q2 -5.8%

## K2 Regime switch S3/S2

- net_total_and_halves: [-4.222427142249215, -2.319486240669847, -1.9029409015793677] (total, first half, second half all > 0) -> FAIL
- bootstrap_lb: -0.004638845801745195 (> 0 (one-sided 0.05/8, days)) -> FAIL
- positive_quarters: 0.0 (>= 0.6) -> FAIL
- entries: 15621 (>= 100) -> PASS
- sharpe: -3.8050683215854466 (>= 1.0) -> FAIL
- quarterly net: 2022Q1 -60.3%, 2022Q2 -47.6%, 2022Q3 -21.2%, 2022Q4 -28.2%, 2023Q1 -31.2%, 2023Q2 -22.3%, 2023Q3 -24.9%, 2023Q4 -19.6%, 2024Q1 -23.2%, 2024Q2 -22.7%, 2024Q3 -32.1%, 2024Q4 -28.1%, 2025Q1 -54.2%, 2025Q2 -6.7%
- per symbol net: BTC -375.3%, ETH -511.0%, XRP -566.0%, DOGE -429.1%, SOL -597.2%, BNB -345.9%, TRX -353.1%, LINK -355.5%, BCH -240.1%, ADA -449.3%

## Daily net return correlation

| | S1 | S2 | S3 | S4 | S5 | S6 | K1 | K2 |
|---|---|---|---|---|---|---|---|---|
| S1 | +1.00 | -0.10 | +0.50 | -0.04 | +0.36 | -0.08 | +0.66 | +0.03 |
| S2 | -0.10 | +1.00 | -0.28 | -0.04 | -0.51 | +0.49 | -0.06 | +0.84 |
| S3 | +0.50 | -0.28 | +1.00 | -0.01 | +0.71 | -0.34 | +0.90 | -0.10 |
| S4 | -0.04 | -0.04 | -0.01 | +1.00 | +0.02 | -0.15 | +0.02 | -0.04 |
| S5 | +0.36 | -0.51 | +0.71 | +0.02 | +1.00 | -0.38 | +0.77 | -0.31 |
| S6 | -0.08 | +0.49 | -0.34 | -0.15 | -0.38 | +1.00 | -0.22 | +0.48 |
| K1 | +0.66 | -0.06 | +0.90 | +0.02 | +0.77 | -0.22 | +1.00 | +0.11 |
| K2 | +0.03 | +0.84 | -0.10 | -0.04 | -0.31 | +0.48 | +0.11 | +1.00 |
