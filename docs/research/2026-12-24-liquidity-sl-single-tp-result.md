# Sonuç — likidite SL'si + tek TP + taze onay (2026-12-24)

**NO-GO: üç kol da ADR-0011 offline kapısını geçmedi (iki komisyon oranında da).** Ayarlar canlıda açılmamalı.
Ön kayıt: `docs/research/2026-12-24-liquidity-sl-single-tp-spec.md`.

- Kod: `e36e48a` (temiz ağaç); kapı k = 39. Pencere 2026-06-08 → 2026-12-05, OOS 2026-09-06'dan itibaren, 10 sembol,
  sembol başına `single` koşu (semboller arası guard'lar modellenmez).
- Veri: Binance'in genel kline arşivi. Taban, `2026-12-06-baseline-after-backtest-fixes`; bu kodla yeniden koşulan
  XRP'de 43 işlemin 43'ü kayıtla aynı.
- Maliyet: 0.07 %/bacak, funding 0.01 %/8h, slipaj 0.02/0.10/0.05 %.

| 0.07 %/bacak | B0 taban | L1 likidite SL + tek TP | L2 taze onay | L3 hepsi (birincil) |
|---|---|---|---|---|
| n (IS / OOS) | 541 (266 / 275) | 323 (154 / 169) | 388 (189 / 199) | 242 (113 / 129) |
| Ortalama NET R | −0.503 | −0.218 | −0.543 | **−0.094** |
| IS / OOS NET R | −0.427 / −0.576 | −0.108 / −0.317 | −0.497 / −0.586 | −0.069 / −0.116 |
| OOS PF (R) | 0.45 | 0.64 | 0.43 | 0.86 |
| Komisyon + funding öncesi R (slipaj dahil) | −0.232 | −0.073 | −0.276 | +0.049 |
| Kazanma oranı | %28.5 | %30.7 | %27.8 | %34.3 |
| Pozitif sembol | 1/10 | 2/10 | 0/10 | 5/10 |
| Toplam PnL (sabit $500 notional) | −$931 | −$388 | −$749 | −$127 |
| Kaybeden işlem ortalaması | −$5.13 | −$8.22 | −$5.24 | −$8.43 |

Ortalama R farkı, gün kümeli bootstrap %95 aralığı (çoklu deneme düzeltmesi yok):

| Karşılaştırma | Fark | Aralık |
|---|---|---|
| L1 − B0 | +0.29 | [+0.12, +0.45] |
| L2 − B0 | −0.04 | [−0.15, +0.06] |
| L3 − B0 | +0.41 | [+0.23, +0.60] |
| L3 − L1 | +0.12 | [−0.01, +0.25] |

## Yorum

- Likidite SL'si + tek TP zararı belirgin azaltıyor. İkisi birlikte koşuldu; ayrı etkileri ölçülmedi. Aynı girişler
  üzerindeki keşif replay'inde tek TP'nin etkisi yaklaşık sıfırdı, yani kazanç büyük olasılıkla SL'den geliyor.
- Taze onay tek başına fayda göstermedi; L3'teki ek iyileşme gürültüden ayırt edilemiyor.
- R kısmen stop genişlediği için de küçülür (sabit maliyet daha büyük riske bölünür). Dolar zararı da azaldı, ama
  bunun bir kısmı işlem sayısının düşmesinden.
- Pencere daha önce görüldüğü için L3 bile bağımsız kanıt değildir.
