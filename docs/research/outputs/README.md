# Araştırma ham çıktıları

Ön kayıtlı araştırma koşularının makine çıktıları (türetilmiş sonuçlar; ham borsa verisi, kişisel
işlem geçmişi veya secret İÇERMEZ). Commit'lemeden önce yerel yollar genelleştirilir.

| Klasör | Kaynak | Rapor |
|---|---|---|
| `2026-12-06-baseline-after-backtest-fixes/` | `python -m backtest.cli` 10 sembol × 180 g + `scripts/edge_gate.py` | `collab/outputs/claude-code/2026-12-06-baseline-after-backtest-fixes.md` |
| `2026-12-06-choch-ob-fvg-is/` | `tools/choch_ob_event_study.py` IS ön kapı | `docs/research/2026-12-06-choch-ob-fvg-event-study-result.md` |
| `2026-12-06-htf-aligned-ob-fvg-is/` | `tools/htf_aligned_event_study.py` IS ön kapı | `docs/research/2026-12-06-htf-aligned-ob-fvg-result.md` |
| `2026-12-06-break-close-is/` | `tools/break_close_event_study.py` IS ön kapı | `docs/research/2026-12-06-break-close-entry-result.md` |
| `2026-12-06-trend-breakout-is/` | `tools/trend_breakout_event_study.py` IS ön kapı | `docs/research/2026-12-06-trend-breakout-result.md` |
| `portfolio-trend/` | `tools/portfolio_trend_study.py` IS aşaması | `docs/research/2026-12-24-portfolio-trend-is-result.md` |
| `2026-12-24-liquidity-sl-single-tp/` | `python -m backtest.cli` 3 kol × 10 sembol × 180 g + `scripts/edge_gate.py` | `docs/research/2026-12-24-liquidity-sl-single-tp-result.md` |
| `2026-12-24-mtf-choch-fvg-is/` | `tools/mtf_choch_fvg_event_study.py` IS ön kapı (işlem satırları hariç) | `docs/research/2026-12-24-mtf-choch-fvg-result.md` |
| `2026-12-25-six-classic-is/` | `tools/six_strategy_study.py` IS ön kapı | `docs/research/2026-12-25-six-classic-strategies-result.md` |
| `2026-12-25-daily-trend/` | `tools/daily_trend_study.py` kapı (2021 + 2025-06→2026-06) | `docs/research/2026-12-25-daily-trend-result.md` |
| `2026-12-26-entry-vs-random/` | canlı config ve L3, 10 sembol × 2 × 180 g (işlem satırları) + `tools/entry_vs_random_study.py` | `docs/research/2026-12-26-entry-vs-random-result.md` |
| `2026-12-26-forward-regime-power/` | klasördeki üç betik (simülasyon + BTC günlük kapanışından gün sayımı; strateji koşusu yok) | `docs/superpowers/specs/2026-12-26-forward-and-regime-gate-design.md` |
| `2026-12-26-ema-agreement/` | klasördeki betik; `2026-12-26-entry-vs-random/` işlem satırları + USD-M günlük kapanış | `docs/research/2026-12-26-ema-agreement-result.md` |
| `2026-12-27-strategy-ladder/` | `tools/strategy_ladder_study.py`, 24 deneme, yalnız geliştirme dönemi | `docs/research/2026-12-27-strategy-ladder-result.md` |
| `2026-12-27-funding-carry/` | `tools/funding_carry_study.py`, 4 varyant, yalnız geliştirme dönemi | `docs/research/2026-12-27-funding-carry-result.md` |
| `2026-12-27-new-information/`, `2026-12-27-combined-portfolio/` | `tools/new_information_study.py`, 5 + 1 deneme, yalnız geliştirme dönemi | `docs/research/2026-12-27-new-information-result.md` |
| `2026-12-28-portfolio-look/` | `tools/new_information_study.py look`, tek okuma, 2026-06 → 2026-11 | `docs/research/2026-12-28-portfolio-look-result.md` |
