# Sonuç — canlı giriş mantığı rastgele girişe karşı (2026-12-26)

**NO-GO: canlı girişin rastgele girişe üstünlüğü ölçülemedi; L3 adayı da bağımsız dönemde geçmedi.**
Canlı giriş (SMC v2 + LuxAlgo) üzerinde filtre, stop veya hedef ayarı önerilmez. Canlıya dokunulmadı.

- Kod: `3c05bec`, `configs/config.phase2_1k.yaml`, 10 sembol, sembol başına ayrı koşu, atlanan döngü 0.
- Dönemler: daha önce koşulmamış iki 180 günlük pencere (2025-06-13 → 2025-12-10 → 2026-06-08). İlk bakış, bilinen
  2026-06-08 → 2026-12-05 tabanında yapıldı.
- Veri: Binance genel 15m kline arşivi, boşluk 0; üst zaman dilimleri buradan üretildi.
- Ölçütler sonuçlar okunmadan yazıldı: `outputs/2026-12-26-entry-vs-random/prereg.md`.
- Maliyet: 0.07 %/bacak, funding 0.01 %/8h, slipaj 0.02/0.10/0.05 %.
- **Rastgele kontrol:** aynı sembol, yön ve yüzde SL/TP mesafesi; giriş, gerçek girişten 1–10 gün önce veya sonra
  rastgele 100 bar. "Brüt" hiçbir maliyet (slipaj dahil) içermez. Aralıklar gün kümeli bootstrap %95.

## Canlı giriş

| Dönem | n | Brüt R | Rastgele brüt R | Fark [%95] | NET R [%95] |
|---|---|---|---|---|---|
| 2025-06 → 2025-12 | 437 | −0.080 | +0.071 | −0.15 [−0.33, +0.04] | −0.43 [−0.60, −0.24] |
| 2025-12 → 2026-06 | 475 | +0.026 | +0.063 | −0.04 [−0.18, +0.12] | −0.38 [−0.53, −0.22] |
| **İki yeni dönem** | 912 | −0.025 | +0.067 | **−0.09 [−0.21, +0.03]** | **−0.40 [−0.51, −0.28]** |
| 2026-06 → 2026-12 (ilk bakış) | 541 | −0.032 | +0.029 | −0.06 [−0.24, +0.12] | −0.50 [−0.66, −0.34] |
| 18 ay | 1453 | −0.028 | +0.053 | −0.08 [−0.18, +0.02] | −0.44 [−0.54, −0.34] |

| Ön kayıtlı ölçüt | Sonuç |
|---|---|
| H1: rastgeleye fark > 0, aralık sıfırın üstünde | **Geçmedi** |
| H2: ilk bakışta iyi görünen gruplar iki yeni dönemde de > 0 ve NET > 0 | **Geçmedi** — dar stop (≤ 0.4 %) NET −0.87, yakın hedef (≤ 1.9R) −0.38, BCH −0.38, XRP −0.53, TRX −0.83 |
| H3: 4s / 24s sonraki yönlü getiri rastgeleden büyük | **Geçmedi** — 4s −0.04 % [−0.13, +0.05], 24s −0.01 % [−0.34, +0.31] |

18 ayda 10 sembolün 10'u da NET negatif (en iyi DOGE −0.13R).

## L3 — likidite SL'si + tek TP + taze onay

Ayarlar `2026-12-24-liquidity-sl-single-tp` ile aynı; bu dönemler L3 için ilk kez koşuldu (H4).

| Ölçüt | Eşik | Sonuç | |
|---|---|---|---|
| NET R (n = 363) | > 0 | −0.115 [−0.29, +0.06] | Geçmedi |
| PF (R) | ≥ 1.30 | 0.86 | Geçmedi |
| İki dönemde de NET > 0 | evet | −0.094 / −0.133 | Geçmedi |
| Pozitif sembol | ≥ 6/10 | 3/10 | Geçmedi |
| Rastgeleye fark | aralık > 0 | +0.01 [−0.17, +0.19] | Geçmedi |

## Yorum

- Zarar, sıfır civarı brüt sonuca eklenen maliyettir: 18 ayda işlem başına yaklaşık 0.41R. Bu, 2026-12-06 taban
  raporundaki "komisyon öncesi −0.23R, sorun sinyalde" okumasını netleştirir: o değer slipajı içeriyordu.
- Aralığın üst ucu +0.02R. Küçük bir üstünlük varsa bile maliyetin çok altındadır.
- L3 kaybı azaltıyor, çünkü stop genişleyince maliyet daha büyük riske bölünüyor. Girişe üstünlük katmıyor.
- Ön kayıtta olmayan tek olumlu iz: 72s getirisi 2025-12 → 2026-06'da +0.98 % [+0.38, +1.56]. Diğer iki dönemde
  işareti ters (−0.32, −0.30); kanıt sayılmaz.

## Sınırlar

- Semboller arası guard'lar modellenmedi. Kontrol tek pozisyon kuralına uymaz ve maliyetsizdir.
- Veri yalnız bu 18 ayı ve 10 sembolü kapsar.
- Koşulan ayarlar daha önce kayıtlı varyantlardır; yeni ayar denenmedi, bu yüzden varyant defterine satır eklenmedi.

## Karar önerisi (operatör 2026-12-26'da 1 ve 3'ü seçti)

1. SMC v2 girişini ayarlama işi kapatılsın; yeni giriş fikri aynı rastgele kontrolü geçmeden motora taşınmasın.
2. V1 yeni girişleri kapalı kalsın (K1).
3. Günlük EMA 10/50 gölge kaydı (emir yok) başlasın: holdout'ta çürümeyen iki kuraldan biri. Avantajı kanıtlı
   değil (`2026-12-25-daily-trend-holdout-result.md`).

Yeniden üretim (veri: 15m parquet, `OHLCVCache` düzeni):
`python -m tools.entry_vs_random_study --data <cache> --trades docs/research/outputs/2026-12-26-entry-vs-random/live/2025-12-10 docs/research/outputs/2026-12-26-entry-vs-random/live/2026-06-08`
