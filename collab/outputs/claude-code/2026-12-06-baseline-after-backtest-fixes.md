# Baseline — düzeltilmiş backtest ile canlı config (2026-12-06)

- Kod: master = backtest fix serisi #356, #366 (=#357), #367 (=#358), #359–#365 (stack ucu `e710f33`).
- Config: `configs/config.phase2_1k.yaml` (mid, smc_v2 + LuxAlgo, canlı ayarlar). Maliyet: komisyon 0.07 %/bacak, funding 0.01 %/8h damga başına, slipaj giriş 0.02 / SL 0.10 / TP 0.05 %.
- Koşu: `python -m backtest.cli single --symbol <S> --period-days 180 --end 2026-12-05` × 10 sembol (BTC ETH XRP DOGE SOL BNB TRX LINK BCH ADA), bakiye = `safety.starting_balance`. Veri: `scripts.prefetch_data --days 570`, 0 gap.
- Kapı: `scripts/edge_gate.py`, spec family `smc-v2-lux_10sym_180d_end-2026-12-05`, `oos_start 2026-09-06`, k=1.

## Sonuç: NO-GO (her iki komisyon oranında, ADR-0011 yazıldığı haliyle de)

| Metrik | 0.05 %/bacak | 0.07 %/bacak |
|---|---|---|
| n işlem (IS / OOS) | 541 (266 / 275) | 541 (266 / 275) |
| IS ortalama NET R | −0.351 | −0.427 |
| OOS ortalama NET R | −0.504 | −0.576 |
| OOS PF (R) | 0.49 | 0.45 |
| Pozitif sembol oranı | %20 | %10 |
| OOS gün-bootstrap alt sınır | −0.69 | −0.76 |

- Komisyon + funding öncesi (slipaj dahil) ortalama R: **−0.23** → brüt edge yok.
- Win rate %28.5; çıkışlar: SL 407, TP2 134.
- Sembol başına PF 0.30 (SOL) – 0.93 (XRP); hiçbir sembol pozitif değil (0.07 %'de).
- LONG n=288 R −0.61, SHORT n=253 R −0.38 (0.07 %).

## Yorum

Düzeltilmiş ve kalibre edilmiş backtest, canlı stratejinin (SMC v2 + LuxAlgo) 180 günlük pencerede NET negatif olduğunu
2026-11 ölçümünden (−0.35R, 41 gün) daha güçlü biçimde doğruluyor; kayıp maliyetten değil sinyalin kendisinden geliyor.
Yeni girişler durdurulmuş kalmalı. Sonraki adım: SMC tuning değil, önceden kayıtlı yeni hipotez (audit raporu §6).

Ham sonuçlar: `docs/research/outputs/2026-12-06-baseline-after-backtest-fixes/` (10 sembol result/provenance + `gate.json` + `spec.yaml`).
