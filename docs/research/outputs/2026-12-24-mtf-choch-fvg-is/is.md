# MTF CHoCH -> FVG event study: CLOSED (no variant passed the pre-gate; spec §5)

- family `mtf-choch-fvg_1h-15m-5m_10sym_IS-2024-06-01_2025-06-01`, spec `docs/research/2026-12-24-mtf-choch-fvg-spec.md`, git `a8f1cee8f0daa21f64faab3e285d63ad51330eb5`
- window: CHoCH bar in [2024-06-01 00:00, 2025-06-01 00:00) UTC; symbols: ADA/USDT, BCH/USDT, BNB/USDT, BTC/USDT, DOGE/USDT, ETH/USDT, LINK/USDT, SOL/USDT, TRX/USDT, XRP/USDT
- cost: canonical (backtest/costs.py): commission 0.07%/leg (also 0.05%), funding 0.01%/8h, slip entry 0.02% SL 0.1% TP 0.05%; gross = zero cost model

| variant | n | win | gross R | NET R | NET 0.05 | maker NET | boot LB | + symbols | control gross R | risk % | verdict |
|---|---|---|---|---|---|---|---|---|---|---|---|
| A | 1811 | 36% | -0.044 | -0.259 | -0.225 | -0.204 | -0.129 | 3/10 | +0.116 | 1.33 | FAIL |
| B | 1783 | 30% | -0.051 | -0.280 | -0.245 | -0.224 | -0.166 | 5/10 | +0.170 | 1.29 | FAIL |
| C | 2899 | 35% | -0.028 | -0.287 | -0.246 | -0.221 | -0.105 | 5/10 | +0.134 | 1.06 | FAIL |
| D | 4981 | 36% | -0.019 | -0.245 | -0.209 | -0.186 | -0.076 | 3/10 | +0.120 | 1.20 | FAIL |

## A

funnel: `{"choch": 31911, "not_aligned": 16252, "duplicate": 644, "events": 15015, "no_zone": 10099, "no_fvg": 2668, "no_target": 0, "ran_away": 252, "expired": 185, "pending": 0, "filled": 1811, "exits": {"SL": 1054, "TIMEOUT": 318, "TP": 439}, "overlap_rate": 0.2694643843180563}`

- mean_gross_r: -0.0437260110494464 (>= 0.25) -> FAIL
- n: 1811 (>= 200 (UNRESOLVED excluded)) -> PASS
- positive_symbols: 3 (>= 6 of 10 symbols with gross mean R > 0) -> FAIL
- beats_control: {'variant': -0.0437260110494464, 'control': 0.11584044525687534} (variant gross mean > control gross mean) -> FAIL
- bootstrap_lb: -0.12942714741969155 (> 0 (one-sided 0.05/4, entry-day clusters, seed 20261205)) -> FAIL
- mean_net_r: -0.25857943552897156 (> 0 (config costs)) -> FAIL
- by internal: False n=294 gross -0.022 net -0.139; True n=1517 gross -0.048 net -0.282
- by zone: FVG n=760 gross -0.018 net -0.237; OB n=958 gross -0.077 net -0.288; OB+FVG n=93 gross +0.083 net -0.128
- by session: asia n=471 gross -0.010 net -0.226; late n=255 gross +0.011 net -0.208; london n=307 gross +0.043 net -0.184; ny n=778 gross -0.117 net -0.324
- by cost_bucket: 0.10-0.15 n=347 gross -0.120 net -0.243; 0.15-0.30 n=773 gross -0.066 net -0.272; <0.10 n=266 gross +0.064 net -0.009; >=0.30 n=425 gross -0.009 net -0.403

## B

funnel: `{"choch": 31911, "not_aligned": 16252, "duplicate": 644, "events": 15015, "no_zone": 10099, "no_fvg": 2668, "no_target": 92, "ran_away": 58, "expired": 315, "pending": 0, "filled": 1783, "exits": {"SL": 1127, "TIMEOUT": 493, "TP": 163}, "overlap_rate": 0.32697700504767246}`

- mean_gross_r: -0.05138190842485886 (>= 0.25) -> FAIL
- n: 1783 (>= 200 (UNRESOLVED excluded)) -> PASS
- positive_symbols: 5 (>= 6 of 10 symbols with gross mean R > 0) -> FAIL
- beats_control: {'variant': -0.05138190842485886, 'control': 0.16966530542142638} (variant gross mean > control gross mean) -> FAIL
- bootstrap_lb: -0.16583931050573666 (> 0 (one-sided 0.05/4, entry-day clusters, seed 20261205)) -> FAIL
- mean_net_r: -0.2799091406639258 (> 0 (config costs)) -> FAIL
- by internal: False n=278 gross -0.058 net -0.181; True n=1505 gross -0.050 net -0.298
- by zone: FVG n=741 gross -0.025 net -0.260; OB n=948 gross -0.095 net -0.318; OB+FVG n=94 gross +0.179 net -0.051
- by session: asia n=467 gross -0.013 net -0.242; late n=246 gross -0.052 net -0.283; london n=304 gross +0.105 net -0.142; ny n=766 gross -0.137 net -0.357
- by cost_bucket: 0.10-0.15 n=332 gross -0.186 net -0.312; 0.15-0.30 n=777 gross -0.062 net -0.276; <0.10 n=237 gross +0.058 net -0.017; >=0.30 n=437 gross +0.010 net -0.405

## C

funnel: `{"choch": 52541, "not_aligned": 26566, "duplicate": 1140, "events": 24835, "no_zone": 17296, "no_fvg": 4074, "no_target": 0, "ran_away": 390, "expired": 174, "pending": 0, "filled": 2901, "exits": {"SL": 1771, "TIMEOUT": 342, "TP": 786, "UNRESOLVED": 2}, "overlap_rate": 0.31528113142462916}`

- mean_gross_r: -0.028452188631865667 (>= 0.25) -> FAIL
- n: 2899 (>= 200 (UNRESOLVED excluded)) -> PASS
- positive_symbols: 5 (>= 6 of 10 symbols with gross mean R > 0) -> FAIL
- beats_control: {'variant': -0.028452188631865667, 'control': 0.13423087738954317} (variant gross mean > control gross mean) -> FAIL
- bootstrap_lb: -0.10510963572405288 (> 0 (one-sided 0.05/4, entry-day clusters, seed 20261205)) -> FAIL
- mean_net_r: -0.28736380791626803 (> 0 (config costs)) -> FAIL
- by internal: False n=432 gross -0.029 net -0.167; True n=2467 gross -0.028 net -0.308
- by zone: FVG n=1301 gross -0.004 net -0.266; OB n=1458 gross -0.045 net -0.304; OB+FVG n=140 gross -0.082 net -0.317
- by session: asia n=747 gross -0.034 net -0.298; late n=405 gross -0.052 net -0.324; london n=490 gross +0.021 net -0.258; ny n=1257 gross -0.037 net -0.281
- by cost_bucket: 0.10-0.15 n=385 gross -0.064 net -0.187; 0.15-0.30 n=1172 gross -0.020 net -0.229; <0.10 n=256 gross -0.030 net -0.103; >=0.30 n=1086 gross -0.024 net -0.429

## D

funnel: `{"choch": 31911, "not_aligned": 16252, "duplicate": 644, "events": 15015, "no_zone": 0, "no_fvg": 8828, "no_target": 0, "ran_away": 754, "expired": 451, "pending": 0, "filled": 4982, "exits": {"SL": 2936, "TIMEOUT": 724, "TP": 1321, "UNRESOLVED": 1}, "overlap_rate": 0.43023489259184905}`

- mean_gross_r: -0.018641848892105902 (>= 0.25) -> FAIL
- n: 4981 (>= 200 (UNRESOLVED excluded)) -> PASS
- positive_symbols: 3 (>= 6 of 10 symbols with gross mean R > 0) -> FAIL
- beats_control: {'variant': -0.018641848892105902, 'control': 0.11983389975785155} (variant gross mean > control gross mean) -> FAIL
- bootstrap_lb: -0.07588820393390895 (> 0 (one-sided 0.05/4, entry-day clusters, seed 20261205)) -> FAIL
- mean_net_r: -0.24520444132470973 (> 0 (config costs)) -> FAIL
- by internal: False n=645 gross -0.021 net -0.143; True n=4336 gross -0.018 net -0.260
- by zone: FVG n=760 gross -0.018 net -0.237; OB n=958 gross -0.077 net -0.288; OB+FVG n=93 gross +0.083 net -0.128; none n=3170 gross -0.004 net -0.238
- by session: asia n=1340 gross +0.034 net -0.196; late n=723 gross -0.025 net -0.259; london n=795 gross +0.014 net -0.219; ny n=2123 gross -0.062 net -0.282
- by cost_bucket: 0.10-0.15 n=815 gross -0.061 net -0.184; 0.15-0.30 n=2225 gross -0.011 net -0.219; <0.10 n=582 gross -0.047 net -0.120; >=0.30 n=1359 gross +0.007 net -0.379
