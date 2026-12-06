# CHoCH -> OB -> FVG event study (pre-gate, spec §5)

- family: choch-ob-fvg_15m_10sym_IS-2025-06-01_2026-06-08
- spec: docs/research/2026-12-06-choch-ob-fvg-event-study-spec.md
- git_sha: 11161993f2e199303ed20a79ecc738a2ac1926e9
- config: configs/config.phase2_1k.yaml
- cost: canonical (backtest/costs.py): commission 0.07%/leg (also 0.05%), funding 0.01%/8h, slip entry 0.02% SL 0.1% TP 0.05%; gross = zero cost model
- window: break bar in [2025-06-01 00:00, 2026-06-08 00:00) UTC
- symbols: ['ADA/USDT', 'BCH/USDT', 'BNB/USDT', 'BTC/USDT', 'DOGE/USDT', 'ETH/USDT', 'LINK/USDT', 'SOL/USDT', 'TRX/USDT', 'XRP/USDT']
- end_semantics: date-only --end = that UTC midnight, exclusive; bars closing after it are never read
- holdout_opened: False

**Family verdict: CLOSED (no variant passed the pre-gate; spec §5)**

## Variant A: pre-gate FAIL

- mean_gross_r: -0.03821024729447348 (rule >= 0.25) -> FAIL
- n: 734 (rule >= 200 (UNRESOLVED excluded)) -> ok
- positive_symbols: 4 (rule >= 6 of 10 symbols with gross mean R > 0) -> FAIL
- beats_control: {'variant': -0.03821024729447348, 'control': -0.018991232357209273} (rule variant gross mean > control gross mean) -> FAIL
- bootstrap_lb: -0.2020761311236161 (rule > 0 (one-sided 0.05/4, entry-day clusters, seed 20261205)) -> FAIL

funnel: choch 11165 -> events 10683 -> valid_ob 2455 -> has_target 2337 -> filled 734 | invalid_ob 8228, not_aligned 0, no_target 118, ran_away 1270, expired 331, pending_at_end 2 | exits {'SL': 577, 'TIMEOUT': 27, 'TP': 130} | overlap 17%

| n | win | mean gross R | median gross R | NET R 0.07 | NET R 0.05 | maker NET R | PF gross | boot LB |
|---|---|---|---|---|---|---|---|---|
| 734 | 21% | -0.038 | -1.000 | -0.397 | -0.342 | -0.311 | 0.95 | -0.202 |

- MFE R {'p25': 0.23599074011599383, 'p50': 0.9345134801991664, 'p75': 2.640588271902293, 'p90': 4.214549287630252}
- MAE R {'p25': 1.0164253663901721, 'p50': 1.198938005314944, 'p75': 1.5084212395074652, 'p90': 1.8829601262097144}
- per-symbol gross mean: ADA/USDT -0.166, BCH/USDT -0.448, BNB/USDT +0.054, BTC/USDT -0.321, DOGE/USDT -0.244, ETH/USDT +0.404, LINK/USDT -0.153, SOL/USDT +0.115, TRX/USDT -0.063, XRP/USDT +0.368

| tag | value | n | mean gross R | mean NET R |
|---|---|---|---|---|
| internal | False | 47 | +0.135 | -0.227 |
| internal | True | 687 | -0.050 | -0.409 |
| htf | aligned | 327 | +0.140 | -0.224 |
| htf | counter | 396 | -0.186 | -0.540 |
| htf | none | 11 | -0.014 | -0.416 |
| sweep | False | 460 | +0.039 | -0.320 |
| sweep | True | 274 | -0.168 | -0.528 |
| session | asia | 200 | -0.089 | -0.436 |
| session | late | 94 | +0.305 | -0.062 |
| session | london | 112 | -0.084 | -0.459 |
| session | ny | 328 | -0.090 | -0.449 |
| cost_bucket | 0.10-0.15 | 14 | -0.491 | -0.625 |
| cost_bucket | 0.15-0.30 | 276 | +0.041 | -0.196 |
| cost_bucket | >=0.30 | 444 | -0.073 | -0.515 |

## Variant B: pre-gate FAIL

- mean_gross_r: -0.10917088690515575 (rule >= 0.25) -> FAIL
- n: 463 (rule >= 200 (UNRESOLVED excluded)) -> ok
- positive_symbols: 3 (rule >= 6 of 10 symbols with gross mean R > 0) -> FAIL
- beats_control: {'variant': -0.10917088690515575, 'control': -0.018991232357209273} (rule variant gross mean > control gross mean) -> FAIL
- bootstrap_lb: -0.3820800145340037 (rule > 0 (one-sided 0.05/4, entry-day clusters, seed 20261205)) -> FAIL

funnel: choch 11165 -> events 10683 -> valid_ob 2455 -> has_target 2374 -> filled 463 | invalid_ob 8228, not_aligned 0, no_target 81, ran_away 1649, expired 260, pending_at_end 2 | exits {'SL': 402, 'TIMEOUT': 6, 'TP': 55} | overlap 12%

| n | win | mean gross R | median gross R | NET R 0.07 | NET R 0.05 | maker NET R | PF gross | boot LB |
|---|---|---|---|---|---|---|---|---|
| 463 | 13% | -0.109 | -1.000 | -0.662 | -0.577 | -0.537 | 0.87 | -0.382 |

- MFE R {'p25': 0.0, 'p50': 0.8685957788122493, 'p75': 2.8036070799451167, 'p90': 5.754706420571944}
- MAE R {'p25': 1.0902088926834135, 'p50': 1.3663714576353003, 'p75': 1.8178502271053238, 'p90': 2.4800581612613213}
- per-symbol gross mean: ADA/USDT -0.253, BCH/USDT -0.604, BNB/USDT +0.560, BTC/USDT -0.207, DOGE/USDT -0.063, ETH/USDT +0.169, LINK/USDT +0.069, SOL/USDT -0.000, TRX/USDT -0.628, XRP/USDT -0.295

| tag | value | n | mean gross R | mean NET R |
|---|---|---|---|---|
| internal | False | 26 | -0.307 | -0.853 |
| internal | True | 437 | -0.097 | -0.651 |
| htf | aligned | 203 | +0.041 | -0.517 |
| htf | counter | 253 | -0.252 | -0.799 |
| htf | none | 7 | +0.689 | +0.067 |
| sweep | False | 302 | +0.009 | -0.552 |
| sweep | True | 161 | -0.331 | -0.869 |
| session | asia | 135 | +0.117 | -0.434 |
| session | late | 46 | +0.088 | -0.491 |
| session | london | 75 | -0.489 | -1.026 |
| session | ny | 207 | -0.162 | -0.717 |
| cost_bucket | 0.15-0.30 | 15 | +0.318 | +0.062 |
| cost_bucket | >=0.30 | 448 | -0.123 | -0.686 |

## Variant C: pre-gate FAIL

- mean_gross_r: 0.13975164307328938 (rule >= 0.25) -> FAIL
- n: 327 (rule >= 200 (UNRESOLVED excluded)) -> ok
- positive_symbols: 6 (rule >= 6 of 10 symbols with gross mean R > 0) -> ok
- beats_control: {'variant': 0.13975164307328938, 'control': -0.018991232357209273} (rule variant gross mean > control gross mean) -> ok
- bootstrap_lb: -0.13001437913905253 (rule > 0 (one-sided 0.05/4, entry-day clusters, seed 20261205)) -> FAIL

funnel: choch 11165 -> events 10683 -> valid_ob 2455 -> has_target 1007 -> filled 327 | invalid_ob 8228, not_aligned 1333, no_target 115, ran_away 540, expired 140, pending_at_end 0 | exits {'SL': 247, 'TIMEOUT': 10, 'TP': 70} | overlap 9%

| n | win | mean gross R | median gross R | NET R 0.07 | NET R 0.05 | maker NET R | PF gross | boot LB |
|---|---|---|---|---|---|---|---|---|
| 327 | 24% | +0.140 | -1.000 | -0.224 | -0.169 | -0.131 | 1.18 | -0.130 |

- MFE R {'p25': 0.40815890921064035, 'p50': 1.098567762774965, 'p75': 2.8893057760185954, 'p90': 4.487393697792978}
- MAE R {'p25': 1.0027853923496246, 'p50': 1.1788583303963396, 'p75': 1.4405679318814377, 'p90': 1.8467612265385052}
- per-symbol gross mean: ADA/USDT -0.124, BCH/USDT -0.210, BNB/USDT -0.073, BTC/USDT -0.052, DOGE/USDT +0.015, ETH/USDT +0.320, LINK/USDT +0.029, SOL/USDT +0.524, TRX/USDT +0.537, XRP/USDT +0.470

| tag | value | n | mean gross R | mean NET R |
|---|---|---|---|---|
| internal | False | 23 | +0.223 | -0.165 |
| internal | True | 304 | +0.133 | -0.228 |
| htf | aligned | 327 | +0.140 | -0.224 |
| sweep | False | 212 | +0.190 | -0.176 |
| sweep | True | 115 | +0.046 | -0.311 |
| session | asia | 94 | +0.171 | -0.193 |
| session | late | 44 | +0.455 | +0.063 |
| session | london | 43 | +0.341 | -0.029 |
| session | ny | 146 | -0.035 | -0.387 |
| cost_bucket | 0.10-0.15 | 9 | -1.000 | -1.131 |
| cost_bucket | 0.15-0.30 | 125 | +0.169 | -0.073 |
| cost_bucket | >=0.30 | 193 | +0.174 | -0.279 |

## Variant D: pre-gate FAIL

- mean_gross_r: -0.01965879704422238 (rule >= 0.25) -> FAIL
- n: 734 (rule >= 200 (UNRESOLVED excluded)) -> ok
- positive_symbols: 4 (rule >= 6 of 10 symbols with gross mean R > 0) -> FAIL
- beats_control: {'variant': -0.01965879704422238, 'control': -0.018991232357209273} (rule variant gross mean > control gross mean) -> FAIL
- bootstrap_lb: -0.19445631142968944 (rule > 0 (one-sided 0.05/4, entry-day clusters, seed 20261205)) -> FAIL

funnel: choch 11165 -> events 10683 -> valid_ob 2455 -> has_target 2337 -> filled 734 | invalid_ob 8228, not_aligned 0, no_target 118, ran_away 1270, expired 331, pending_at_end 2 | exits {'BE': 34, 'SL': 577, 'TIMEOUT': 44, 'TP': 6, 'TP2': 73} | overlap 20%

| n | win | mean gross R | median gross R | NET R 0.07 | NET R 0.05 | maker NET R | PF gross | boot LB |
|---|---|---|---|---|---|---|---|---|
| 734 | 21% | -0.020 | -1.000 | -0.385 | -0.329 | -0.298 | 0.98 | -0.194 |

- MFE R {'p25': 0.23599074011599383, 'p50': 0.9345134801991664, 'p75': 2.801164607790404, 'p90': 5.5258671060140605}
- MAE R {'p25': 1.0206992982172334, 'p50': 1.2005111109932687, 'p75': 1.5098206470807138, 'p90': 1.8835757165062434}
- per-symbol gross mean: ADA/USDT -0.083, BCH/USDT -0.508, BNB/USDT +0.172, BTC/USDT -0.334, DOGE/USDT -0.328, ETH/USDT +0.397, LINK/USDT -0.116, SOL/USDT +0.188, TRX/USDT -0.044, XRP/USDT +0.333

| tag | value | n | mean gross R | mean NET R |
|---|---|---|---|---|
| internal | False | 47 | +0.098 | -0.269 |
| internal | True | 687 | -0.028 | -0.392 |
| htf | aligned | 327 | +0.143 | -0.227 |
| htf | counter | 396 | -0.159 | -0.519 |
| htf | none | 11 | +0.154 | -0.250 |
| sweep | False | 460 | +0.067 | -0.297 |
| sweep | True | 274 | -0.165 | -0.531 |
| session | asia | 200 | -0.068 | -0.421 |
| session | late | 94 | +0.269 | -0.104 |
| session | london | 112 | -0.160 | -0.539 |
| session | ny | 328 | -0.025 | -0.390 |
| cost_bucket | 0.10-0.15 | 14 | -0.560 | -0.694 |
| cost_bucket | 0.15-0.30 | 276 | +0.065 | -0.176 |
| cost_bucket | >=0.30 | 444 | -0.056 | -0.504 |

## Control arm (spec §3)

- skipped (before data start): 0, unresolved: 0

| n | win | mean gross R | median gross R | NET R 0.07 | NET R 0.05 | maker NET R | PF gross | boot LB |
|---|---|---|---|---|---|---|---|---|
| 734 | 21% | -0.019 | -1.000 | -0.378 | -0.322 | -0.290 | 0.98 | -0.191 |

- MFE R {'p25': 0.28816662394503834, 'p50': 0.8558816694298127, 'p75': 2.5200974214773675, 'p90': 4.08555073367337}
- MAE R {'p25': 1.0111947000651724, 'p50': 1.150201805974143, 'p75': 1.3797805193663064, 'p90': 1.733182631019034}
- per-symbol gross mean: ADA/USDT -0.035, BCH/USDT +0.022, BNB/USDT -0.072, BTC/USDT -0.010, DOGE/USDT -0.105, ETH/USDT +0.104, LINK/USDT -0.133, SOL/USDT +0.262, TRX/USDT -0.023, XRP/USDT -0.173
