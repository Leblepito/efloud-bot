# Sonuç — strateji merdiveni (2026-12-27)

**NO-GO: 24 denemenin hiçbiri aylık %7–10'a yaklaşmadı ve final kurulum şanstan ayırt edilemiyor.**
Bota kod eklenmedi, canlı ayar değişmedi, saklı dönem (2023-09 → 2026-05) **açılmadı**.

> Ön kayıt: `docs/research/2026-12-27-strategy-ladder-spec.md` (`09cd5b8`, koşudan önce push'landı).
> Araç: `tools/strategy_ladder_study.py`, `backtest/strategy_ladder.py`. Family: `strategy-ladder_1d_top30_DEV-2021-03-01_2023-08-30`, k = 24.
> Pencere: 2021-03-01 → 2023-08-30, aylık ilk 30 coin (delist olanlar dahil, 215 sembol).
> Ham çıktı: `docs/research/outputs/2026-12-27-strategy-ladder/dev.json`.

## Final kurulum

Düşük oynaklık sıralaması (sakin coin'lerde long, oynaklarda short) + 2 ATR stop. NET Sharpe 0.52, aylık
+0.79 %, en büyük düşüş -26 %; iki kat masrafta Sharpe 0.38, aylık +0.53 %.

| Şans kontrolü | Değer |
|---|---|
| Düzeltilmiş Sharpe olasılığı (DSR; saklı dönem için eşik 0.90) | **0.43** |
| Günlük ortalamanın %95 alt sınırı (> 0 olmalı) | -0.032 % |
| 24 rastgele sinyalin en iyisi, ortalama Sharpe | 0.65 |
| Final kurulumun Sharpe'ı | 0.52 |

Yani yazı tura ile üretilen 24 sinyalin en iyisi ortalama olarak bizim finalden **daha iyi** görünüyor.

## Aşama 1 — tek sinyaller

| Kurulum | NET Sharpe | 1. / 2. yarı | Aylık NET | En büyük düşüş | Karar |
|---|---|---|---|---|---|
| Trend 20/60/120 | +0.18 | +0.58 / -0.26 | +0.13 % | -29 % | — |
| Kesitsel momentum 30g | +0.05 | -0.18 / +0.27 | -0.10 % | -29 % | — |
| Funding taşıma 7g | +0.52 | +2.20 / -0.95 | +0.74 % | -37 % | — |
| Kısa dönüş 7g | -0.63 | -0.73 / -0.52 | -1.22 % | -39 % | — |
| Düşük oynaklık | +0.40 | +0.15 / +0.60 | +0.56 % | -27 % | **başlangıç** |
| Donchian 55/20 | +0.23 | +0.84 / -0.44 | +0.22 % | -20 % | — |
| ML ridge (qlib tarzı) | -0.04 | +0.01 / -0.09 | -0.31 % | -41 % | — |
| ML LightGBM (qlib tarzı) | -0.08 | -0.12 / -0.05 | -0.38 % | -40 % | — |

## Aşama 2–4 — eklenen parçalar (kabul: Sharpe ≥ +0.10 ve iki yarı da daha iyi)

Birleştirmeler başlangıç sinyaline tek tek eklendi; TP ve sonrası, kabul edilen 2 ATR stopla koşuldu.

| Kurulum | NET Sharpe | 1. / 2. yarı | Aylık NET | En büyük düşüş | Karar |
|---|---|---|---|---|---|
| + Funding taşıma 7g | +0.64 | +1.20 / +0.11 | +0.99 % | -25 % | ret |
| + Donchian 55/20 | +0.48 | +0.71 / +0.24 | +0.69 % | -19 % | ret |
| + Trend 20/60/120 | +0.31 | +0.49 / +0.14 | +0.37 % | -26 % | ret |
| + Kesitsel momentum 30g | +0.42 | +0.33 / +0.51 | +0.56 % | -25 % | ret |
| + ML ridge (qlib tarzı) | +0.22 | +0.12 / +0.32 | +0.21 % | -31 % | ret |
| + ML LightGBM (qlib tarzı) | +0.21 | +0.03 / +0.36 | +0.19 % | -31 % | ret |
| + Kısa dönüş 7g | -0.07 | -0.24 / +0.12 | -0.35 % | -31 % | ret |
| Stop 2 ATR | +0.52 | +0.36 / +0.65 | +0.79 % | -26 % | **kabul** |
| Stop 3 ATR | +0.41 | +0.43 / +0.39 | +0.57 % | -26 % | ret |
| Stop 4 ATR | +0.36 | +0.34 / +0.38 | +0.48 % | -29 % | ret |
| Hedef 2R | +0.61 | +0.47 / +0.74 | +0.85 % | -24 % | ret |
| Hedef 4R | +0.57 | +0.40 / +0.72 | +0.84 % | -26 % | ret |
| İz süren stop | -0.31 | -0.09 / -0.52 | -0.82 % | -38 % | ret |
| Düşüş freni | +0.36 | +0.47 / +0.23 | +0.39 % | -20 % | ret |
| BTC 200g yön filtresi | -0.04 | -0.38 / +0.27 | -0.73 % | -54 % | ret |
| Küçük değişimde işlem yok | +0.52 | +0.51 / +0.53 | +0.78 % | -23 % | ret |

## Aylık %7–10 hedefi

| Boyut çarpanı | Aylık NET | En kötü ay | En büyük düşüş |
|---|---|---|---|
| 1× | +0.79 % | -9 % | -26 % |
| 2× | +1.12 % | -18 % | -48 % |
| 3× | +1.00 % | -27 % | -64 % |
| 4× | +0.39 % | -36 % | -77 % |
| 6× | -2.47 % | -60 % | -92 % |
| 8× | -9.02 % | -88 % | -99 % |
| 10× | hesap sıfırlanır | — | — |
| 15× | hesap sıfırlanır | — | — |
| 20× | hesap sıfırlanır | — | — |

- En yüksek aylık getiri yaklaşık %1.1 (2×), bedeli yaklaşık %48 düşüş. Boyut arttıkça getiri artmıyor, azalıyor.
- Teori aynı şeyi söylüyor: ulaşılabilecek en yüksek yıllık büyüme ≈ Sharpe²/2. Aylık %7 için en az 1.27, %10 için
  en az 1.51 **gerçek** Sharpe gerekir; bu alt sınırda bile hesap yarıdan fazla düşebilir. Bizdeki ölçüm 0.52.

## Okuma

1. **2 ATR stop tek kabul edilen parça.** 2R hedef de iki yarıda iyileştirdi ama eşiğin altında kaldı (+0.09).
   Aylık getiriyi %0.79'dan %0.85'e taşırdı; sonucu değiştirmez.
2. **İz süren stop ve BTC yön filtresi zarar verdi.** İz süren stop Sharpe'ı 0.52'den −0.31'e indirdi.
3. **ML (qlib tarzı) maliyet sonrası sıfırın altında.** Bu veride günlük fiyat özellikleri yeterli bilgi taşımıyor.
4. **Funding taşıma tek yarıda çalıştı** (+2.20 / −0.95). Tek dönemin kazancı kural sayılmadı.

## Sınırlar

- DEV 30 ay ve S0 daha önce görülmüştü. Günlük barda gün içi sıra bilinmez; stop ve hedef aynı
  gün değdiyse stop (kötü durum) sayıldı.
- Likidasyon ve emir derinliği modellenmedi; büyük çarpanların gerçeği tablodan kötüdür.
- 30 coin'lik portföy yaklaşık $270 bakiyeyle rahat işletilemez (coin başına ≈ $9–18).
- LightGBM ve ridge ayarları tek settir, aranmadı.

## Karar

Family kapandı. Aynı dönemde eşik veya parametre değiştirip yeniden denemek yok. Saklı dönem sonraki, gerçekten
farklı bir hipotez için temiz duruyor.
