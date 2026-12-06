# 1h/4h aligned break -> OB -> FVG event study (pre-gate, spec §5)

- family: htf-aligned-ob-fvg_1h-4h_10sym_IS-2023-09-01_2025-05-14
- spec: docs/research/2026-12-06-htf-aligned-ob-fvg-spec.md
- shared_spec: docs/research/2026-12-06-choch-ob-fvg-event-study-spec.md
- git_sha: 3c32b9fd876c4bb2209f14eb4ab50dc68cd48075
- config: configs/config.phase2_1k.yaml
- cost: canonical (backtest/costs.py): commission 0.07%/leg (also 0.05%), funding 0.01%/8h, slip entry 0.02% SL 0.1% TP 0.05%; gross = zero cost model
- window: break bar in [2023-09-01 00:00, 2025-05-14 00:00) UTC
- symbols: ['ADA/USDT', 'BCH/USDT', 'BNB/USDT', 'BTC/USDT', 'DOGE/USDT', 'ETH/USDT', 'LINK/USDT', 'SOL/USDT', 'TRX/USDT', 'XRP/USDT']
- end_semantics: date-only --end = that UTC midnight, exclusive; bars closing after it are never read
- holdout_opened: False

**Family verdict: CLOSED (no variant passed the pre-gate; spec §5)**

## Variant E1 (CHoCH): pre-gate FAIL

- mean_gross_r: -0.07535431516946081 (rule >= 0.25) -> FAIL
- n: 121 (rule >= 100 (UNRESOLVED excluded)) -> ok
- positive_symbols: 4 (rule >= 6 of 10 symbols with gross mean R > 0) -> FAIL
- beats_control: {'variant': -0.07535431516946081, 'control': 0.0361454605438939} (rule variant gross mean > control gross mean) -> FAIL
- bootstrap_lb: -0.44759527356483936 (rule > 0 (one-sided 0.05/3, entry-day clusters, seed 20261205)) -> FAIL

funnel: breaks 4621 -> events 4414 -> valid_ob 1187 -> has_target 463 -> filled 121 | invalid_ob 3227, not_aligned 672 (counter 672, none 0), no_target 52, cost_filtered 0, ran_away 282, expired 58, pending_at_end 2 | events by kind {'CHoCH': 4414}, fills by kind {'CHoCH': 121} | exits {'SL': 98, 'TIMEOUT': 1, 'TP': 22} | overlap 3%

| n | win | mean gross R | median gross R | NET R 0.07 | NET R 0.05 | maker NET R | PF gross | boot LB |
|---|---|---|---|---|---|---|---|---|
| 121 | 19% | -0.075 | -1.000 | -0.274 | -0.244 | -0.227 | 0.91 | -0.448 |

- MFE R {'p25': 0.19068751516832602, 'p50': 0.8114117286264478, 'p75': 1.7459847130754433, 'p90': 4.090780512217951}
- MAE R {'p25': 1.0458291708291716, 'p50': 1.2368983160300042, 'p75': 1.7056598786950359, 'p90': 2.411775627831992}
- per-symbol gross mean: ADA/USDT +0.778, BCH/USDT -0.155, BNB/USDT +0.151, BTC/USDT -0.720, DOGE/USDT -1.000, ETH/USDT +0.281, LINK/USDT -0.538, SOL/USDT -0.190, TRX/USDT -0.092, XRP/USDT +0.547

| tag | value | n | mean gross R | mean NET R |
|---|---|---|---|---|
| internal | False | 5 | -0.230 | -0.443 |
| internal | True | 116 | -0.069 | -0.266 |
| htf | aligned | 121 | -0.075 | -0.274 |
| sweep | False | 88 | -0.130 | -0.327 |
| sweep | True | 33 | +0.069 | -0.131 |
| session | asia | 36 | +0.003 | -0.191 |
| session | late | 15 | +0.545 | +0.338 |
| session | london | 23 | -0.287 | -0.479 |
| session | ny | 47 | -0.229 | -0.432 |
| cost_bucket | 0.10-0.15 | 28 | -0.205 | -0.340 |
| cost_bucket | 0.15-0.30 | 61 | +0.115 | -0.105 |
| cost_bucket | <0.10 | 18 | +0.012 | -0.077 |
| cost_bucket | >=0.30 | 14 | -0.760 | -1.128 |
| break_kind | CHoCH | 121 | -0.075 | -0.274 |

### Control E1 (spec §3)

- skipped (before data start): 0, unresolved: 0

| n | win | mean gross R | median gross R | NET R 0.07 | NET R 0.05 | maker NET R | PF gross | boot LB |
|---|---|---|---|---|---|---|---|---|
| 121 | 23% | +0.036 | -1.000 | -0.171 | -0.142 | -0.123 | 1.05 | -0.390 |

- MFE R {'p25': 0.4799023856727525, 'p50': 1.3701757771931902, 'p75': 2.945981874464319, 'p90': 4.469233925854177}
- MAE R {'p25': 1.0138741121223331, 'p50': 1.1883972975355097, 'p75': 1.46945093051777, 'p90': 1.8327681035019978}
- per-symbol gross mean: ADA/USDT -0.031, BCH/USDT +0.526, BNB/USDT -0.756, BTC/USDT -0.430, DOGE/USDT +1.537, ETH/USDT +0.374, LINK/USDT -0.513, SOL/USDT -0.699, TRX/USDT -0.052, XRP/USDT +1.623

## Variant E2 (CHoCH + BOS): pre-gate FAIL

- mean_gross_r: -0.05616822930091206 (rule >= 0.25) -> FAIL
- n: 233 (rule >= 100 (UNRESOLVED excluded)) -> ok
- positive_symbols: 3 (rule >= 6 of 10 symbols with gross mean R > 0) -> FAIL
- beats_control: {'variant': -0.05616822930091206, 'control': 0.21265760662057748} (rule variant gross mean > control gross mean) -> FAIL
- bootstrap_lb: -0.3746297501892958 (rule > 0 (one-sided 0.05/3, entry-day clusters, seed 20261205)) -> FAIL

funnel: breaks 8512 -> events 8127 -> valid_ob 2010 -> has_target 810 -> filled 234 | invalid_ob 6117, not_aligned 1046 (counter 1046, none 0), no_target 154, cost_filtered 0, ran_away 481, expired 93, pending_at_end 2 | events by kind {'BOS': 3723, 'CHoCH': 4404}, fills by kind {'BOS': 113, 'CHoCH': 121} | exits {'SL': 193, 'TIMEOUT': 2, 'TP': 38, 'UNRESOLVED': 1} | overlap 7%

| n | win | mean gross R | median gross R | NET R 0.07 | NET R 0.05 | maker NET R | PF gross | boot LB |
|---|---|---|---|---|---|---|---|---|
| 233 | 17% | -0.056 | -1.000 | -0.257 | -0.228 | -0.210 | 0.93 | -0.375 |

- MFE R {'p25': 0.19217560729452993, 'p50': 0.8242294483991168, 'p75': 1.9643722081696344, 'p90': 4.479892065604172}
- MAE R {'p25': 1.0498687664042041, 'p50': 1.2368983160300042, 'p75': 1.6645764451031715, 'p90': 2.370462531999603}
- per-symbol gross mean: ADA/USDT +0.394, BCH/USDT -0.311, BNB/USDT -0.030, BTC/USDT -0.566, DOGE/USDT -0.798, ETH/USDT -0.032, LINK/USDT -0.598, SOL/USDT +0.410, TRX/USDT -0.455, XRP/USDT +1.133

| tag | value | n | mean gross R | mean NET R |
|---|---|---|---|---|
| internal | False | 20 | -0.094 | -0.319 |
| internal | True | 213 | -0.053 | -0.251 |
| htf | aligned | 233 | -0.056 | -0.257 |
| sweep | False | 194 | -0.066 | -0.265 |
| sweep | True | 39 | -0.007 | -0.218 |
| session | asia | 64 | +0.129 | -0.075 |
| session | late | 28 | +0.156 | -0.069 |
| session | london | 37 | -0.203 | -0.390 |
| session | ny | 104 | -0.175 | -0.372 |
| cost_bucket | 0.10-0.15 | 60 | -0.344 | -0.473 |
| cost_bucket | 0.15-0.30 | 114 | +0.300 | +0.079 |
| cost_bucket | <0.10 | 26 | -0.104 | -0.192 |
| cost_bucket | >=0.30 | 33 | -0.724 | -1.077 |
| break_kind | BOS | 112 | -0.035 | -0.239 |
| break_kind | CHoCH | 121 | -0.075 | -0.274 |

### Control E2 (spec §3)

- skipped (before data start): 0, unresolved: 0

| n | win | mean gross R | median gross R | NET R 0.07 | NET R 0.05 | maker NET R | PF gross | boot LB |
|---|---|---|---|---|---|---|---|---|
| 234 | 25% | +0.213 | -1.000 | +0.001 | +0.031 | +0.052 | 1.28 | -0.132 |

- MFE R {'p25': 0.3730149474015329, 'p50': 1.2997025109395295, 'p75': 3.1374964720095564, 'p90': 4.986481635412807}
- MAE R {'p25': 1.0023117663753214, 'p50': 1.2000498826129882, 'p75': 1.584182542386684, 'p90': 2.100241433027401}
- per-symbol gross mean: ADA/USDT -0.081, BCH/USDT +0.027, BNB/USDT -0.428, BTC/USDT -0.155, DOGE/USDT +0.638, ETH/USDT +0.449, LINK/USDT +0.134, SOL/USDT +0.789, TRX/USDT +0.469, XRP/USDT +0.477

## Variant E3 (CHoCH + BOS): pre-gate FAIL

- mean_gross_r: -0.27151299129443734 (rule >= 0.25) -> FAIL
- n: 86 (rule >= 100 (UNRESOLVED excluded)) -> FAIL
- positive_symbols: 1 (rule >= 6 of 10 symbols with gross mean R > 0) -> FAIL
- beats_control: {'variant': -0.27151299129443734, 'control': 0.45658004381416756} (rule variant gross mean > control gross mean) -> FAIL
- bootstrap_lb: -0.6794699562198562 (rule > 0 (one-sided 0.05/3, entry-day clusters, seed 20261205)) -> FAIL

funnel: breaks 8512 -> events 8127 -> valid_ob 2010 -> has_target 810 -> filled 86 | invalid_ob 6117, not_aligned 1046 (counter 1046, none 0), no_target 154, cost_filtered 517, ran_away 173, expired 33, pending_at_end 1 | events by kind {'BOS': 3723, 'CHoCH': 4404}, fills by kind {'BOS': 40, 'CHoCH': 46} | exits {'SL': 74, 'TIMEOUT': 1, 'TP': 11} | overlap 7%

| n | win | mean gross R | median gross R | NET R 0.07 | NET R 0.05 | maker NET R | PF gross | boot LB |
|---|---|---|---|---|---|---|---|---|
| 86 | 14% | -0.272 | -1.000 | -0.388 | -0.371 | -0.362 | 0.68 | -0.679 |

- MFE R {'p25': 0.18988195325332966, 'p50': 0.8000334067800519, 'p75': 1.5507270154551438, 'p90': 3.3891193133274533}
- MAE R {'p25': 1.0493551253975335, 'p50': 1.1769510785879755, 'p75': 1.4493680940009237, 'p90': 2.2382990858438867}
- per-symbol gross mean: ADA/USDT -0.316, BCH/USDT -0.509, BNB/USDT -0.358, BTC/USDT -1.000, DOGE/USDT -1.000, ETH/USDT -0.608, LINK/USDT -1.000, SOL/USDT -0.428, TRX/USDT -0.008, XRP/USDT +4.090

| tag | value | n | mean gross R | mean NET R |
|---|---|---|---|---|
| internal | False | 6 | -0.358 | -0.470 |
| internal | True | 80 | -0.265 | -0.382 |
| htf | aligned | 86 | -0.272 | -0.388 |
| sweep | False | 71 | -0.332 | -0.448 |
| sweep | True | 15 | +0.016 | -0.104 |
| session | asia | 23 | -0.190 | -0.307 |
| session | late | 7 | +0.065 | -0.050 |
| session | london | 16 | +0.362 | +0.230 |
| session | ny | 40 | -0.631 | -0.741 |
| cost_bucket | 0.10-0.15 | 60 | -0.344 | -0.473 |
| cost_bucket | <0.10 | 26 | -0.104 | -0.192 |
| break_kind | BOS | 40 | -0.446 | -0.562 |
| break_kind | CHoCH | 46 | -0.120 | -0.237 |

### Control E3 (spec §3)

- skipped (before data start): 0, unresolved: 0

| n | win | mean gross R | median gross R | NET R 0.07 | NET R 0.05 | maker NET R | PF gross | boot LB |
|---|---|---|---|---|---|---|---|---|
| 86 | 35% | +0.457 | -1.000 | +0.327 | +0.344 | +0.360 | 1.70 | -0.060 |

- MFE R {'p25': 0.39334325433786327, 'p50': 1.6200144348281706, 'p75': 3.1231651356797605, 'p90': 4.471586139160955}
- MAE R {'p25': 0.5614914601381962, 'p50': 1.084802920303841, 'p75': 1.3701589954438678, 'p90': 1.722311308553118}
- per-symbol gross mean: ADA/USDT +0.050, BCH/USDT -0.033, BNB/USDT -0.368, BTC/USDT +0.752, DOGE/USDT +2.094, ETH/USDT +0.423, LINK/USDT +0.075, SOL/USDT +0.963, TRX/USDT +1.442, XRP/USDT -0.494

