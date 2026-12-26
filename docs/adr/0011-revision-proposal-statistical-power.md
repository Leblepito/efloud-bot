# ADR-0011 revision: gate computed in code, statistical power safeguards

**Date**: 2026-12-05
**Status**: accepted (2026-12-26) with Option B. It amends step 1 (offline gate) and,
with item 8, step 2 (forward shadow) of `docs/adr/0011-edge-go-criteria.md`; the thresholds and the staged go-live
there are unchanged.
**Deciders**: operator (approved 2026-12-26), claude-code (proposal; audit 2026-12-05 bt-08)

> **Operatör notu (TR):** ADR-0011 kapısı artık elle değil `scripts/edge_gate.py` ile hesaplanıyor. Script ADR
> metnindeki serbest seçimleri sabitler (PF R cinsinden, havuzlanmış OOS, giriş zamanına göre önceden kayıtlı kesim
> tarihi, sembol pozitifliği R toplamıyla). Ayrıca iki güvence ekler: güne göre kümelenmiş bootstrap alt sınırı
> (OOS ortalama NET R > 0, tek yönlü %5/k) ve denenen varyant sayısı k ile düzeltme. Bu güvenceler kapıyı yalnız
> **sıkılaştırır**; script ADR'nin yazıldığı haliyle hükmü de ayrıca basar (`verdict_adr_as_written`).
> Operatör 2026-12-26'da revizyonu kabul etti; seçenek B geçerlidir. Açık kalan iki soru
> (piyasa dönemi, gölge izleme) aynı gün karara bağlandı: madde 7 ve 8.

## Context

Audit 2026-12-05 (`collab/outputs/claude-code/2026-12-05-backtest-correctness-audit.md`, findings H3, H4, M10,
M12, M13; raw evidence `reports/audit-2026-12-05/`):

- **H3 (MS-03)** — no code computed the ADR-0011 offline gate. The text leaves choices open that flip the
  verdict: on 3000 bootstrap datasets built from the saved trade timing, PF in $ instead of R flipped 251 verdicts,
  IS fraction 0.70 instead of 2/3 flipped 183, symbol positivity in $ instead of R flipped 64. Pooled vs
  per-symbol, which time splits (entry or close), and how single-symbol runs (each at full balance) are pooled
  are unspecified.
- **H4 (MS-04)** — observed NET R sd ≈ 1.40. SE of mean R: n=100 → 0.140, n=300 → 0.081. At zero edge the
  full gate as written passes 9.5 % (N=100), 8.5 % (N=150), 5.0 % (N=300) of variants; after k = 5 / 10 / 20
  variants on the same window the chance that at least one passes is 39 / 63 / 86 % (N=100) and 22 / 40 / 64 %
  (N=300). Power for a true +0.1 R edge is ~22 % at any N (true PF < 1.30); +0.2 R: 43 % (N=100), 54 % (N=300).
  Forward n ≥ 30 with NET > 0 passes ~50 % at zero edge.
- **M10 (MS-05)** — variant count understated (FVG gate reported 2 while 22–35 decision rows ran on overlapping
  history); no pre-registration artifact for the split.
- **M12 (MS-11)** — `backtest/` did not compute R; historical R numbers came from other harnesses and cost lines.
- **M13 (MS-09)** — trades on the same day are not independent (132/137 saved trades fall on days with > 1
  trade); the window was 87 % LONG; per-symbol n = 7–19.

## Decision

1. **The gate is `scripts/edge_gate.py`** (exit 0 GO / 1 NO-GO / 3 input error). Fixed choices:
   R = NET pnl / (|entry − initial sl| × size) (`backtest.metrics.net_r`; `result.json` `mean_net_R`); trades of
   all result files pooled; IS/OOS split by **entry time** at a cut **date** registered in a spec before the runs;
   OOS PF in R on pooled OOS; a symbol is positive when its window sum of R > 0; "better than baseline" = pooled
   OOS mean NET R strictly higher, both arms on the identical window; n ≥ 100 per arm (both arms); gross runs and
   zero-risk trades are input errors, and so are runs without funding,
   results with different commission / funding / slippage, a symbol in two files of one arm (double count) and
   trades without an entry time. ADR thresholds (180 d, 10 symbols, n ≥ 100, PF ≥ 1.30, ≥ 60 %) unchanged.
2. **Statistical safeguard — Option B:**
   - Option A (not chosen) — n ≥ 300 pooled OOS trades. Per-variant false GO 5 % at zero edge, but it does not control
     the k-variant family: 22 / 40 / 64 % at k = 5 / 10 / 20. Simple, but weak once more than one variant is tried.
   - **Option B (chosen) — day-clustered bootstrap lower bound of pooled OOS mean NET R > 0 at
     one-sided level 0.05 / k** (Bonferroni over the k variants of the family). Days are resampled whole (entry
     UTC day), so same-day trades count as one cluster (M13). In the test simulation (zero edge, N = 150,
     10 symbols, k = 5, 300 families; `tests/backtest/test_edge_gate.py`) the family-wise false GO is 2–3 %
     with the safeguard against ~25 % for the ADR text alone. Plan for n ≥ 300 pooled OOS when the expected edge
     is +0.2 R; smaller samples will mostly fail the bound.
3. **Variant ledger (M10).** Every variant evaluated on a window / cache snapshot gets one row in
   `docs/research/variant_ledger.jsonl` before it runs. A family = one window + data snapshot. k = max(spec
   `variants_tried`, distinct ledger variants of the family). The spec (family, `oos_start`, `registered_at`,
   `variants_tried`, `ledger`) is committed before the runs; the report prints it next to the runs' git SHA.
4. **Commission sensitivity.** Every result is re-costed at 0.05 and 0.07 %/leg (operator-stated rate 0.07) and at
   its recorded rate; GO only if GO at every rate.

5. **Overfit safeguards from u2Algo-Trade (added 2026-12-24).** Its gate passed two champions on search and
   validation that then lost on the locked holdout (−0.50 R, −0.85 R). Three stricter-only checks are implemented:
   the paired weekly-block bootstrap lower bound of candidate − baseline OOS mean NET R > 0 at 0.05 / k; a candidate
   that is the baseline minus 1–29 in-sample trades (≤ 5 % new) is not promoted; a spec that registers
   `holdout_start` cannot read that holdout without its opening in `holdout_ledger`, and k is at least the number of
   families that opened it. Design: `docs/superpowers/specs/2026-12-24-four-repo-synthesis-design.md`.

6. **Both directions (M13; accepted 2026-12-26).** The candidate needs n ≥ 30 LONG and n ≥ 30 SHORT trades over the
   whole window. A strategy that trades one direction by design cannot pass; that needs its own operator decision.

7. **Market phase (M13; accepted 2026-12-26).** The candidate window needs at least 30 up days and 30 down days. A day
   is up / down when the BTC/USDT daily close is more than 5 % above / below its close 30 days before. The spec names
   the price file (`regime_prices`); results by phase are report only. The remedy is a longer window: every 270-day
   window from 2020 to 2026 qualifies, and 77 % of the 180-day ones.
8. **Forward step (ADR-0011 step 2; accepted 2026-12-26).** `scripts/forward_gate.py` gives one verdict on the first
   100 trades opened after a registered start, with the same pass condition as before. A candidate with zero edge then
   passes 16 % / 9 % of the time (k = 1 / 5), against 29 % / 23 % at n = 30; a true +0.3 R edge passes 72 % / 65 %,
   against 63 % / 58 %. Correction: the "~50 %" in the Context above is NET > 0 alone, without the "half of the offline
   average" condition. Design and alternatives for items 7 and 8:
   `docs/superpowers/specs/2026-12-26-forward-and-regime-gate-design.md`.

## Consequences

- **Positive:** one reproducible verdict per result set; analyst choices cannot move it; the k-variant false GO is
  bounded near 5 % instead of 40–60 %.
- **Negative:** fewer variants pass. A real +0.1 R edge is not detectable on 180 days × 10 symbols at all
  (already true under the ADR text: true PF < 1.30).
- The script's exit code is the verdict. A result that is GO under the original ADR text but fails a safeguard is
  NO-GO; `verdict_adr_as_written` stays in the report for information.
