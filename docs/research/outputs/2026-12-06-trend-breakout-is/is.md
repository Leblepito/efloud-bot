# Donchian trend breakout event study (pre-gate, spec §5)

- family: trend-donchian-atr_10sym_IS-2021-03-01_2023-08-31
- spec: docs/research/2026-12-06-trend-breakout-spec.md
- git_sha: b5e93c095076582fae3292e5e16b4ce1f4759767
- config: configs/config.phase2_1k.yaml
- cost: canonical (backtest/costs.py): commission 0.07%/leg (also 0.05%), funding 0.01%/8h, slip entry 0.02% SL 0.1% TP 0.05%; gross = zero cost model; taker entry, no maker
- window: signal bar in [2021-03-01 00:00, 2023-08-31 00:00) UTC
- symbols: ['ADA/USDT', 'BCH/USDT', 'BNB/USDT', 'BTC/USDT', 'DOGE/USDT', 'ETH/USDT', 'LINK/USDT', 'SOL/USDT', 'TRX/USDT', 'XRP/USDT']
- end_semantics: date-only --end = that UTC midnight, exclusive; bars closing after it are never read
- holdout_opened: False

**Family verdict: CLOSED (no variant passed the pre-gate; spec §5)**

## Variant T1 (1d, N 20, timeout 40): pre-gate FAIL

- mean_gross_r: 0.12633202079318875 (rule >= 0.25) -> FAIL
- n: 261 (rule >= 100 (UNRESOLVED excluded)) -> ok
- positive_symbols: 6 (rule >= 6 of 10 symbols with gross mean R > 0) -> ok
- beats_control: {'variant': 0.12633202079318875, 'control': 0.24069994465927824, 'margin': 0.1} (rule variant gross mean > control gross mean + 0.1) -> FAIL
- bootstrap_lb: -0.13674597655117057 (rule > 0 (one-sided 0.05/3, entry-day clusters, seed 20261205)) -> FAIL
- net_mean_r: 0.06590645995523955 (rule > 0.0 (NET at config commission 0.07 %)) -> ok

funnel: bars 9130 -> no_history 0 -> signals 784 -> skipped_open 513 -> trades 271 -> unresolved 10 | long 136, short 135 | exits {'SL': 159, 'TIMEOUT': 50, 'TP': 52, 'UNRESOLVED': 10}
holding bars: {'n': 261, 'mean': 17.54022988505747, 'min': 1, 'p25': 6.0, 'p50': 12.0, 'p75': 32.0, 'p90': 40.0, 'max': 40}

| n | win | mean gross R | median gross R | NET R 0.07 | NET R 0.05 | PF gross | boot LB |
|---|---|---|---|---|---|---|---|
| 261 | 35% | +0.126 | -1.000 | +0.066 | +0.069 | 1.20 | -0.137 |

- MFE R {'p25': 0.30488937106959507, 'p50': 0.8429863870325827, 'p75': 2.39329942539594, 'p90': 3.333112866825308}
- MAE R {'p25': 0.4796187470451928, 'p50': 1.0482151034732046, 'p75': 1.2347713961577125, 'p90': 1.6016353268136982}
- per-symbol gross mean: ADA/USDT -0.071, BCH/USDT -0.217, BNB/USDT +0.509, BTC/USDT +0.402, DOGE/USDT -0.107, ETH/USDT +0.372, LINK/USDT +0.055, SOL/USDT +0.269, TRX/USDT +0.235, XRP/USDT -0.154

| tag | value | n | mean gross R | mean NET R |
|---|---|---|---|---|
| direction | LONG | 136 | +0.313 | +0.251 |
| direction | SHORT | 125 | -0.077 | -0.135 |
| control_match | False | 134 | +0.047 | -0.012 |
| control_match | True | 127 | +0.210 | +0.148 |
| year | 2021 | 99 | +0.338 | +0.293 |
| year | 2022 | 97 | -0.080 | -0.141 |
| year | 2023 | 65 | +0.112 | +0.030 |
| exit_reason | SL | 159 | -1.000 | -1.044 |
| exit_reason | TIMEOUT | 50 | +0.719 | +0.622 |
| exit_reason | TP | 52 | +3.000 | +2.926 |

### Control T1 (spec §3)

- trades 271 (direction match 133, flip 138), unresolved 9

| n | win | mean gross R | median gross R | NET R 0.07 | NET R 0.05 | PF gross | boot LB |
|---|---|---|---|---|---|---|---|
| 262 | 39% | +0.241 | -1.000 | +0.176 | +0.179 | 1.41 | +0.010 |

- MFE R {'p25': 0.3325719457476916, 'p50': 1.0606084684383377, 'p75': 2.6066512168767315, 'p90': 3.2994961428556566}
- MAE R {'p25': 0.4836794985344648, 'p50': 1.0371501408708457, 'p75': 1.3025451319799901, 'p90': 1.7956992902664033}
- per-symbol gross mean: ADA/USDT -0.479, BCH/USDT +0.729, BNB/USDT -0.204, BTC/USDT +0.363, DOGE/USDT +0.507, ETH/USDT +0.633, LINK/USDT +0.376, SOL/USDT +0.303, TRX/USDT +0.084, XRP/USDT +0.060

## Variant T2 (1d, N 55, timeout 60): pre-gate FAIL

- mean_gross_r: 0.001227622826602535 (rule >= 0.25) -> FAIL
- n: 159 (rule >= 100 (UNRESOLVED excluded)) -> ok
- positive_symbols: 5 (rule >= 6 of 10 symbols with gross mean R > 0) -> FAIL
- beats_control: {'variant': 0.001227622826602535, 'control': 0.2470530547256211, 'margin': 0.1} (rule variant gross mean > control gross mean + 0.1) -> FAIL
- bootstrap_lb: -0.3210011449543954 (rule > 0 (one-sided 0.05/3, entry-day clusters, seed 20261205)) -> FAIL
- net_mean_r: -0.06237423864798691 (rule > 0.0 (NET at config commission 0.07 %)) -> FAIL

funnel: bars 9130 -> no_history 0 -> signals 381 -> skipped_open 220 -> trades 161 -> unresolved 2 | long 91, short 70 | exits {'SL': 111, 'TIMEOUT': 17, 'TP': 31, 'UNRESOLVED': 2}
holding bars: {'n': 159, 'mean': 18.761006289308177, 'min': 1, 'p25': 4.0, 'p50': 11.0, 'p75': 28.5, 'p90': 60.0, 'max': 60}

| n | win | mean gross R | median gross R | NET R 0.07 | NET R 0.05 | PF gross | boot LB |
|---|---|---|---|---|---|---|---|
| 159 | 29% | +0.001 | -1.000 | -0.062 | -0.059 | 1.00 | -0.321 |

- MFE R {'p25': 0.2603157365664863, 'p50': 0.773808780562437, 'p75': 2.417451174038493, 'p90': 3.3444652081764605}
- MAE R {'p25': 0.7709999206096982, 'p50': 1.0969517607484953, 'p75': 1.283536333733276, 'p90': 1.660292371525966}
- per-symbol gross mean: ADA/USDT -0.231, BCH/USDT -0.060, BNB/USDT +0.488, BTC/USDT -0.291, DOGE/USDT +0.118, ETH/USDT +0.147, LINK/USDT -0.678, SOL/USDT +0.504, TRX/USDT +0.163, XRP/USDT -0.204

| tag | value | n | mean gross R | mean NET R |
|---|---|---|---|---|
| direction | LONG | 91 | +0.001 | -0.060 |
| direction | SHORT | 68 | +0.001 | -0.065 |
| control_match | False | 82 | -0.062 | -0.120 |
| control_match | True | 77 | +0.069 | -0.001 |
| year | 2021 | 53 | +0.327 | +0.272 |
| year | 2022 | 58 | -0.056 | -0.118 |
| year | 2023 | 48 | -0.290 | -0.365 |
| exit_reason | SL | 111 | -1.000 | -1.053 |
| exit_reason | TIMEOUT | 17 | +1.070 | +0.941 |
| exit_reason | TP | 31 | +3.000 | +2.936 |

### Control T2 (spec §3)

- trades 161 (direction match 78, flip 83), unresolved 4

| n | win | mean gross R | median gross R | NET R 0.07 | NET R 0.05 | PF gross | boot LB |
|---|---|---|---|---|---|---|---|
| 157 | 39% | +0.247 | -1.000 | +0.169 | +0.173 | 1.42 | -0.019 |

- MFE R {'p25': 0.3111987203596021, 'p50': 1.08334004162313, 'p75': 2.490617898676237, 'p90': 3.346064460263154}
- MAE R {'p25': 0.6040021641424674, 'p50': 1.0526261151489682, 'p75': 1.344508164875311, 'p90': 1.8620062132330102}
- per-symbol gross mean: ADA/USDT -0.570, BCH/USDT +0.733, BNB/USDT +0.403, BTC/USDT +0.233, DOGE/USDT +0.760, ETH/USDT +0.948, LINK/USDT -0.060, SOL/USDT -0.303, TRX/USDT +0.296, XRP/USDT +0.088

## Variant T3 (4h, N 120, timeout 240): pre-gate FAIL

- mean_gross_r: 0.11744771357750731 (rule >= 0.25) -> FAIL
- n: 557 (rule >= 100 (UNRESOLVED excluded)) -> ok
- positive_symbols: 7 (rule >= 6 of 10 symbols with gross mean R > 0) -> ok
- beats_control: {'variant': 0.11744771357750731, 'control': -0.002255571769009131, 'margin': 0.1} (rule variant gross mean > control gross mean + 0.1) -> ok
- bootstrap_lb: -0.07843796521315084 (rule > 0 (one-sided 0.05/3, entry-day clusters, seed 20261205)) -> FAIL
- net_mean_r: 0.04089730668896861 (rule > 0.0 (NET at config commission 0.07 %)) -> ok

funnel: bars 54780 -> no_history 0 -> signals 1508 -> skipped_open 949 -> trades 559 -> unresolved 2 | long 303, short 256 | exits {'SL': 397, 'TIMEOUT': 11, 'TP': 149, 'UNRESOLVED': 2}
holding bars: {'n': 557, 'mean': 28.639138240574507, 'min': 1, 'p25': 5.0, 'p50': 12.0, 'p75': 29.0, 'p90': 71.40000000000003, 'max': 240}

| n | win | mean gross R | median gross R | NET R 0.07 | NET R 0.05 | PF gross | boot LB |
|---|---|---|---|---|---|---|---|
| 557 | 29% | +0.117 | -1.000 | +0.041 | +0.049 | 1.16 | -0.078 |

- MFE R {'p25': 0.3608291341116643, 'p50': 1.2047865763223746, 'p75': 3.031408940645545, 'p90': 3.629506682857766}
- MAE R {'p25': 0.7729917343379185, 'p50': 1.0976239428895895, 'p75': 1.294504338176368, 'p90': 1.6171061540837062}
- per-symbol gross mean: ADA/USDT -0.055, BCH/USDT +0.342, BNB/USDT +0.063, BTC/USDT +0.352, DOGE/USDT +0.174, ETH/USDT +0.103, LINK/USDT -0.108, SOL/USDT +0.393, TRX/USDT +0.015, XRP/USDT -0.035

| tag | value | n | mean gross R | mean NET R |
|---|---|---|---|---|
| direction | LONG | 303 | +0.090 | +0.017 |
| direction | SHORT | 254 | +0.150 | +0.070 |
| control_match | False | 276 | +0.103 | +0.026 |
| control_match | True | 281 | +0.132 | +0.056 |
| year | 2021 | 190 | +0.200 | +0.143 |
| year | 2022 | 212 | +0.038 | -0.039 |
| year | 2023 | 155 | +0.125 | +0.026 |
| exit_reason | SL | 397 | -1.000 | -1.069 |
| exit_reason | TIMEOUT | 11 | +1.402 | +1.268 |
| exit_reason | TP | 149 | +3.000 | +2.908 |
| session | asia | 198 | +0.030 | -0.047 |
| session | late | 81 | +0.486 | +0.405 |
| session | london | 91 | +0.017 | -0.056 |
| session | ny | 187 | +0.099 | +0.024 |

### Control T3 (spec §3)

- trades 559 (direction match 281, flip 278), unresolved 2

| n | win | mean gross R | median gross R | NET R 0.07 | NET R 0.05 | PF gross | boot LB |
|---|---|---|---|---|---|---|---|
| 557 | 25% | -0.002 | -1.000 | -0.082 | -0.073 | 1.00 | -0.166 |

- MFE R {'p25': 0.3257246648784662, 'p50': 1.031189590978478, 'p75': 2.910617127609251, 'p90': 3.3614112698163363}
- MAE R {'p25': 0.9524576197456656, 'p50': 1.12451950919645, 'p75': 1.2994388564742154, 'p90': 1.745044855855475}
- per-symbol gross mean: ADA/USDT -0.055, BCH/USDT -0.200, BNB/USDT -0.036, BTC/USDT +0.224, DOGE/USDT +0.333, ETH/USDT -0.241, LINK/USDT -0.321, SOL/USDT -0.068, TRX/USDT +0.313, XRP/USDT +0.018

