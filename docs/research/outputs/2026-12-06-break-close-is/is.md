# Break-close entry -> FVG target event study (pre-gate, spec §4)

- family: break-close-ob-fvg_1h-4h_10sym_IS-2021-03-01_2023-08-31
- spec: docs/research/2026-12-06-break-close-entry-spec.md
- shared_spec: docs/research/2026-12-06-choch-ob-fvg-event-study-spec.md
- git_sha: c681f8f54a2964e212e1e038ef416cbbab10ae58
- config: configs/config.phase2_1k.yaml
- cost: canonical (backtest/costs.py): commission 0.07%/leg (also 0.05%), funding 0.01%/8h, slip entry 0.02% SL 0.1% TP 0.05%; gross = zero cost model; taker entry, no maker line
- window: break bar in [2021-03-01 00:00, 2023-08-31 00:00) UTC
- symbols: ['ADA/USDT', 'BCH/USDT', 'BNB/USDT', 'BTC/USDT', 'DOGE/USDT', 'ETH/USDT', 'LINK/USDT', 'SOL/USDT', 'TRX/USDT', 'XRP/USDT']
- end_semantics: date-only --end = that UTC midnight, exclusive; bars closing after it are never read
- holdout_opened: False

**Family verdict: CLOSED (no variant passed the pre-gate; spec §5)**

## Variant F1 (4h-aligned, FVG target >= 1.8R): pre-gate FAIL

- mean_gross_r: -0.052126784602688776 (rule >= 0.25) -> FAIL
- n: 509 (rule >= 100 (UNRESOLVED excluded)) -> ok
- positive_symbols: 2 (rule >= 6 of 10 symbols with gross mean R > 0) -> FAIL
- beats_control: {'variant': -0.052126784602688776, 'control': 0.15130997632116772} (rule variant gross mean > control gross mean) -> FAIL
- bootstrap_lb: -0.2098739822092628 (rule > 0 (one-sided 0.05/3, entry-day clusters, seed 20261205)) -> FAIL

funnel: breaks 12801 -> events 12247 -> valid_ob 1455 -> valid_geometry 1455 -> aligned_or_unfiltered 681 -> has_target 509 -> filled 509 | no_ob 0, duplicate 554, invalid_ob 10792, invalid_geometry 0, not_aligned 774 (counter 774, none 0), no_target 172 | events by kind {'BOS': 5460, 'CHoCH': 6787}, fills by kind {'BOS': 225, 'CHoCH': 284}, fills by htf {'aligned': 509} | exits {'SL': 269, 'TIMEOUT': 171, 'TP': 69} | overlap 52%

| n | win | mean gross R | median gross R | NET R 0.07 | NET R 0.05 | PF gross | boot LB |
|---|---|---|---|---|---|---|---|
| 509 | 37% | -0.052 | -1.000 | -0.102 | -0.097 | 0.91 | -0.210 |

- MFE R {'p25': 0.27558125147632856, 'p50': 0.8263700167658764, 'p75': 1.6864384368780296, 'p90': 2.506415967753855}
- MAE R {'p25': 0.4525049580565638, 'p50': 1.0116022099447513, 'p75': 1.115600682197459, 'p90': 1.2652001137555555}
- per-symbol gross mean: ADA/USDT -0.131, BCH/USDT -0.286, BNB/USDT -0.057, BTC/USDT -0.061, DOGE/USDT -0.102, ETH/USDT -0.011, LINK/USDT -0.057, SOL/USDT +0.097, TRX/USDT -0.057, XRP/USDT +0.226

| tag | value | n | mean gross R | mean NET R |
|---|---|---|---|---|
| internal | False | 163 | +0.019 | -0.023 |
| internal | True | 346 | -0.086 | -0.139 |
| htf | aligned | 509 | -0.052 | -0.102 |
| sweep | False | 378 | -0.052 | -0.102 |
| sweep | True | 131 | -0.052 | -0.101 |
| session | asia | 157 | +0.030 | -0.017 |
| session | late | 81 | -0.266 | -0.315 |
| session | london | 103 | -0.143 | -0.191 |
| session | ny | 168 | +0.030 | -0.024 |
| cost_bucket | 0.10-0.15 | 4 | -1.000 | -1.125 |
| cost_bucket | <0.10 | 505 | -0.045 | -0.094 |
| break_kind | BOS | 225 | +0.006 | -0.043 |
| break_kind | CHoCH | 284 | -0.098 | -0.149 |
| ob_dist | 0-0.5 | 22 | -0.118 | -0.193 |
| ob_dist | 0.5-1 | 487 | -0.049 | -0.098 |

### Control F1 (spec §3)

- skipped (before data start): 0, unresolved: 0

| n | win | mean gross R | median gross R | NET R 0.07 | NET R 0.05 | PF gross | boot LB |
|---|---|---|---|---|---|---|---|
| 509 | 49% | +0.151 | -0.063 | +0.099 | +0.104 | 1.33 | +0.004 |

- MFE R {'p25': 0.36191828328489195, 'p50': 0.8071842467997007, 'p75': 1.69342213951606, 'p90': 2.5541403995586376}
- MAE R {'p25': 0.2833480927613606, 'p50': 0.7547564991519643, 'p75': 1.0796224340737717, 'p90': 1.2300972236049137}
- per-symbol gross mean: ADA/USDT +0.085, BCH/USDT +0.226, BNB/USDT +0.199, BTC/USDT +0.112, DOGE/USDT +0.121, ETH/USDT +0.306, LINK/USDT +0.024, SOL/USDT +0.166, TRX/USDT -0.121, XRP/USDT +0.383

## Variant F2 (no bias filter, FVG target >= 1.8R): pre-gate FAIL

- mean_gross_r: -0.026579060750520626 (rule >= 0.25) -> FAIL
- n: 1256 (rule >= 100 (UNRESOLVED excluded)) -> ok
- positive_symbols: 4 (rule >= 6 of 10 symbols with gross mean R > 0) -> FAIL
- beats_control: {'variant': -0.026579060750520626, 'control': -0.027220920870658014} (rule variant gross mean > control gross mean) -> ok
- bootstrap_lb: -0.14452758278949018 (rule > 0 (one-sided 0.05/3, entry-day clusters, seed 20261205)) -> FAIL

funnel: breaks 12801 -> events 12247 -> valid_ob 1455 -> valid_geometry 1455 -> aligned_or_unfiltered 1455 -> has_target 1257 -> filled 1257 | no_ob 0, duplicate 554, invalid_ob 10792, invalid_geometry 0, not_aligned 0 (counter 0, none 0), no_target 198 | events by kind {'BOS': 5460, 'CHoCH': 6787}, fills by kind {'BOS': 461, 'CHoCH': 796}, fills by htf {'aligned': 509, 'counter': 748} | exits {'SL': 654, 'TIMEOUT': 424, 'TP': 178, 'UNRESOLVED': 1} | overlap 73%

| n | win | mean gross R | median gross R | NET R 0.07 | NET R 0.05 | PF gross | boot LB |
|---|---|---|---|---|---|---|---|
| 1256 | 36% | -0.027 | -1.000 | -0.078 | -0.072 | 0.95 | -0.145 |

- MFE R {'p25': 0.2714274037019507, 'p50': 0.7595191898795699, 'p75': 1.712517669260364, 'p90': 2.5658347943702315}
- MAE R {'p25': 0.45441443378087265, 'p50': 1.0088150298506342, 'p75': 1.1108196486570339, 'p90': 1.276107240285202}
- per-symbol gross mean: ADA/USDT -0.162, BCH/USDT -0.187, BNB/USDT +0.074, BTC/USDT -0.094, DOGE/USDT -0.131, ETH/USDT -0.107, LINK/USDT -0.003, SOL/USDT +0.163, TRX/USDT +0.098, XRP/USDT +0.239

| tag | value | n | mean gross R | mean NET R |
|---|---|---|---|---|
| internal | False | 397 | +0.019 | -0.022 |
| internal | True | 859 | -0.048 | -0.104 |
| htf | aligned | 509 | -0.052 | -0.102 |
| htf | counter | 747 | -0.009 | -0.062 |
| sweep | False | 811 | -0.016 | -0.068 |
| sweep | True | 445 | -0.045 | -0.096 |
| session | asia | 362 | +0.084 | +0.035 |
| session | late | 214 | -0.259 | -0.310 |
| session | london | 253 | -0.143 | -0.193 |
| session | ny | 427 | +0.065 | +0.010 |
| cost_bucket | 0.10-0.15 | 10 | -0.331 | -0.456 |
| cost_bucket | <0.10 | 1246 | -0.024 | -0.075 |
| break_kind | BOS | 461 | +0.044 | -0.008 |
| break_kind | CHoCH | 795 | -0.067 | -0.119 |
| ob_dist | 0-0.5 | 53 | +0.137 | +0.065 |
| ob_dist | 0.5-1 | 1203 | -0.034 | -0.084 |

### Control F2 (spec §3)

- skipped (before data start): 0, unresolved: 0

| n | win | mean gross R | median gross R | NET R 0.07 | NET R 0.05 | PF gross | boot LB |
|---|---|---|---|---|---|---|---|
| 1257 | 39% | -0.027 | -1.000 | -0.080 | -0.074 | 0.95 | -0.127 |

- MFE R {'p25': 0.2590023644409403, 'p50': 0.6919341472272108, 'p75': 1.4820807065940416, 'p90': 2.4445142684327865}
- MAE R {'p25': 0.3937913761757191, 'p50': 1.0005316855601556, 'p75': 1.1071927313957917, 'p90': 1.2797623940152416}
- per-symbol gross mean: ADA/USDT -0.051, BCH/USDT -0.045, BNB/USDT -0.009, BTC/USDT -0.054, DOGE/USDT +0.019, ETH/USDT -0.004, LINK/USDT +0.076, SOL/USDT -0.260, TRX/USDT -0.047, XRP/USDT +0.097

## Variant F3 (4h-aligned, fixed 2.0R target): pre-gate FAIL

- mean_gross_r: 0.020497904315353387 (rule >= 0.25) -> FAIL
- n: 681 (rule >= 100 (UNRESOLVED excluded)) -> ok
- positive_symbols: 7 (rule >= 6 of 10 symbols with gross mean R > 0) -> ok
- beats_control: {'variant': 0.020497904315353387, 'control': 0.2394808575909934} (rule variant gross mean > control gross mean) -> FAIL
- bootstrap_lb: -0.11147244099363285 (rule > 0 (one-sided 0.05/3, entry-day clusters, seed 20261205)) -> FAIL

funnel: breaks 12801 -> events 12247 -> valid_ob 1455 -> valid_geometry 1455 -> aligned_or_unfiltered 681 -> has_target 681 -> filled 681 | no_ob 0, duplicate 554, invalid_ob 10792, invalid_geometry 0, not_aligned 774 (counter 774, none 0), no_target 0 | events by kind {'BOS': 5460, 'CHoCH': 6787}, fills by kind {'BOS': 314, 'CHoCH': 367}, fills by htf {'aligned': 681} | exits {'SL': 336, 'TIMEOUT': 196, 'TP': 149} | overlap 55%

| n | win | mean gross R | median gross R | NET R 0.07 | NET R 0.05 | PF gross | boot LB |
|---|---|---|---|---|---|---|---|
| 681 | 41% | +0.020 | -0.675 | -0.025 | -0.020 | 1.04 | -0.111 |

- MFE R {'p25': 0.2804946597138426, 'p50': 0.863969795311475, 'p75': 1.7845542237900898, 'p90': 2.1445997990917176}
- MAE R {'p25': 0.3847131405300544, 'p50': 0.9848047601916299, 'p75': 1.1086013110914665, 'p90': 1.2774995245038978}
- per-symbol gross mean: ADA/USDT +0.002, BCH/USDT +0.031, BNB/USDT -0.030, BTC/USDT -0.080, DOGE/USDT +0.082, ETH/USDT +0.024, LINK/USDT -0.120, SOL/USDT +0.175, TRX/USDT +0.056, XRP/USDT +0.120

| tag | value | n | mean gross R | mean NET R |
|---|---|---|---|---|
| internal | False | 230 | +0.075 | +0.037 |
| internal | True | 451 | -0.007 | -0.056 |
| htf | aligned | 681 | +0.020 | -0.025 |
| sweep | False | 514 | +0.028 | -0.017 |
| sweep | True | 167 | -0.003 | -0.049 |
| session | asia | 210 | +0.149 | +0.106 |
| session | late | 106 | -0.263 | -0.309 |
| session | london | 134 | -0.049 | -0.093 |
| session | ny | 231 | +0.074 | +0.026 |
| cost_bucket | 0.10-0.15 | 5 | -0.400 | -0.514 |
| cost_bucket | <0.10 | 676 | +0.024 | -0.021 |
| break_kind | BOS | 314 | +0.046 | +0.002 |
| break_kind | CHoCH | 367 | -0.001 | -0.048 |
| ob_dist | 0-0.5 | 32 | -0.148 | -0.217 |
| ob_dist | 0.5-1 | 649 | +0.029 | -0.016 |

### Control F3 (spec §3)

- skipped (before data start): 0, unresolved: 0

| n | win | mean gross R | median gross R | NET R 0.07 | NET R 0.05 | PF gross | boot LB |
|---|---|---|---|---|---|---|---|
| 681 | 53% | +0.239 | +0.104 | +0.191 | +0.197 | 1.58 | +0.107 |

- MFE R {'p25': 0.369391622229592, 'p50': 0.8922652350345597, 'p75': 1.948023196289553, 'p90': 2.140202061868753}
- MAE R {'p25': 0.25780222645803835, 'p50': 0.6861350713199956, 'p75': 1.0693668916934898, 'p90': 1.2203829360856036}
- per-symbol gross mean: ADA/USDT +0.331, BCH/USDT +0.202, BNB/USDT +0.223, BTC/USDT +0.146, DOGE/USDT +0.185, ETH/USDT +0.355, LINK/USDT +0.135, SOL/USDT +0.368, TRX/USDT +0.041, XRP/USDT +0.379

