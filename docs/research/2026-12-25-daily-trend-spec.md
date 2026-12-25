# Ön kayıt — günlük barla trend takibi (2026-12-25)

> Durum: **ÖN KAYIT**. Koşudan ÖNCE commit + push'lanır; koşu sonrası değiştirilmez.
> Kaynak: `docs/research/2026-12-25-six-classic-strategies-result.md` — 1h'te trend kuralları maliyet öncesi
> +89…+116 %, maliyet sonrası ≈ 0; operatör 2026-12-25'te "Günlük trendi sına" dedi.
> Hipotez: aynı etki günlük barla (çok daha az işlem) maliyetten sonra da ayakta kalır.
> Canlı trade mantığı değişmez.

## 0. Family ve pencereler

- **family:** `daily-trend_1d_10sym_OOS-2021_2025-06-01_2026-06-08`
- **Semboller:** `engine.smc_v2_symbols` (10 sembol). **Veri:** Binance USD-M arşivi 1d barları, 2020-07'den.
- **Hipotezin doğduğu pencere (kapı DEĞİL, yalnız betimsel):** `[2022-01-01, 2025-06-01)`. Trend etkisinin
  burada brüt pozitif olduğu biliniyor; burada alınan sonuç kanıt sayılmaz.
- **Kapı pencereleri (hipotez için görülmemiş):**
  - **A:** `[2021-01-01, 2022-01-01)` — 2021-03'ten sonrası `trend-donchian-atr` ailesinde 1d/4h Donchian +
    ATR stop + 3R hedef kuralıyla okundu ve kapandı; buradaki kurallar (stopsuz, hep pozisyonda) okunmadı.
  - **B:** `[2025-06-01, 2026-06-08)` — altı-strateji ailesinin saklı doğrulama dönemi; ilk kez açılıyor.
- **Holdout:** `[2026-06-08, 2026-12-05]`, kapalı.

## 1. Kurallar

1. Karar her gün 00:00 UTC'de, kapanan günlük barın kapanışıyla verilir ve o fiyattan işlem görür;
   pozisyon ertesi günün getirisini alır. Sembol başına ağırlık ±1/10 (brüt ≤ 1).
2. Maliyet: el değiştiren birim başına bacak başı 0.12 % (komisyon 0.07 % + kayma 0.05 %); funding
   0.03 %/gün (3 × 0.01 %), açık brüt pozisyon üzerinden, yönden bağımsız.
3. Stop yok; pozisyon yalnız sinyal değişince çevrilir.

## 2. Varyantlar (k = 2)

| id | Kural |
|---|---|
| **D1 (ana)** | Zaman serisi momentumu: `sign(P_t / P_{t−30} − 1)` (30 günlük getiri işareti) |
| **D2** | `sign(EMA_10 − EMA_50)` (günlük) |

## 3. Kapı (A ∪ B birleşik günlük net getiri serisi)

PASS ⇔ hepsi: (1) net getiri A'da > 0 **ve** B'de > 0; (2) günlük ortalamanın gün-bootstrap tek yönlü alt
sınırı > 0, α = **0.05 / 2**; (3) yıllıklandırılmış net Sharpe ≥ **1.0**; (4) takvim çeyreklerinin ≥ %60'ı
net pozitif; (5) giriş sayısı ≥ 50; (6) ≥ 6/10 sembol net pozitif.

Hiçbiri geçmezse family kapanır. Geçen olursa sıra: gölge modül (default OFF, emir yok) → ADR-0011
holdout kapısı → ADR-0003 (risk-ops + operatör onayı). Betimsel pencere ve eşit ağırlıklı al-tut
kıyası raporlanır, karara girmez.
