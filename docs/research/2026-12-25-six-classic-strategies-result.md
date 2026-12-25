# Sonuç — altı klasik algoritmik strateji ve iki sentez (IS ön kapı, 2026-12-25)

> Ön kayıt: `docs/research/2026-12-25-six-classic-strategies-spec.md` (`75e4bdb`, koşudan önce push'landı).
> Araç: `tools/six_strategy_study.py` (`4add5a7`, 15 test).
> Family: `six-classic_1h_10sym_IS-2022-01-01_2025-06-01`, k = 8.
> Pencere: 2022-01-01 → 2025-06-01 (1 247 gün), 10 sembol, 1h kapanışları. Saklı dönem ve holdout **açılmadı**.
> Ham çıktı: `docs/research/outputs/2026-12-25-six-classic-is/`.

## Karar

**FAMILY KAPANDI** — hiçbir varyant spec §3 ön kapısını geçmedi. Bota kod yazılmadı.

Getiriler birim sermaye üzerinden günlük getirilerin toplamıdır (brüt maruziyet ≤ 1, 41 ay).

| id | Strateji | Brüt | Net | 1. yarı | 2. yarı | Sharpe | En büyük düşüş | + çeyrek | Giriş |
|---|---|---|---|---|---|---|---|---|---|
| S1 | Momentum (kesitsel, 7 gün) | +107 % | −10 % | +8 % | −18 % | −0.11 | −41 % | 8/14 | 1 993 |
| S2 | Mean reversion (z, 20 bar) | +3 % | −356 % | −194 % | −161 % | −2.99 | −358 % | 0/14 | 14 211 |
| S3 | Trend following (EMA 50/200) | +116 % | +36 % | +20 % | +17 % | +0.21 | −58 % | 8/14 | 1 778 |
| S4 | Pairs (45 çift) | −3 % | −27 % | −16 % | −10 % | −1.76 | −27 % | 2/14 | 3 932 |
| S5 | Breakout (96 / 48) | +89 % | −4 % | −32 % | +28 % | −0.02 | −80 % | 6/14 | 2 737 |
| S6 | Grid & martingale | +16 % | −60 % | −41 % | −19 % | −1.26 | −64 % | 6/14 | 25 273 |
| K1 | Eşit ağırlık S1–S5 | +63 % | −72 % | −43 % | −29 % | −1.09 | −81 % | 4/14 | 24 651 |
| K2 | Rejim anahtarı S3 / S2 | −29 % | −422 % | −232 % | −190 % | −3.81 | −423 % | 0/14 | 15 621 |

## Okuma

1. **Maliyet öncesi avantajı olan tek grup trend ailesi; maliyet onu siliyor.** S1, S3, S5 brüt
   +89…+116 %; net −10 %, +36 %, −4 %. Üçü aynı şeyi ölçüyor (günlük getiri korelasyonu 0.36–0.71),
   yani üç bağımsız kanıt değil, tek bir trend etkisi.
2. **S3 (trend) tek net pozitif, ama kapıdan uzak.** Sharpe 0.21 (eşik 1.0), bootstrap alt sınırı negatif,
   en büyük düşüş −58 %, 14 çeyreğin 6'sı zararda (2022Q3 −31 %, 2025Q1 −40 %). Kazanç dört sembolden
   geliyor (SOL, DOGE, ADA, LINK); altı sembol zararda. Şanstan ayırt edilemiyor.
3. **Ortalamaya dönüş 1h'te maliyet öncesi sıfır.** S2 brüt +3 %; 14 211 giriş × 0.24 % gidiş-dönüş
   maliyeti sonucu −356 %'ya çekiyor. Hiçbir çeyrek pozitif değil.
4. **Pairs brüt negatif (−3 %), 45 çiftin 10'u net pozitif.** Kayan β ile kurulan spread bu sembollerde
   ortalamaya dönmüyor; kripto çiftleri ortak faktörle birlikte hareket edip kalıcı ayrışıyor.
5. **Martingale beklenen biçimde davrandı.** 30 402 döngünün medyanı +0.04 %, 712'si stopla bitti, en
   kötü tek döngü −18.8 % (birim sermaye). Çok sayıda küçük kazanç, az sayıda büyük kayıp; net −60 %.
   Peşin karar geçerli: canlı adayı değil.
6. **Sentezler bileşenlerinden iyi değil.** K1, kaybeden S2'yi beşte bir ağırlıkla taşıdığı için −72 %.
   K2 rejim anahtarı en kötüsü (−422 %): verimlilik oranı eşiği pozisyonu sık sık trend ↔ ortalamaya
   dönüş arasında çevirip devri artırıyor, brütü bile negatife çekiyor (−29 %). Kaybeden kuralları
   birleştirmek kazanan üretmiyor; negatif korelasyon (S2–S5 −0.51) da burada yardımcı olmuyor çünkü
   S2'nin beklentisi maliyet sonrası derin negatif.

## Sınırlar

- Kapanış bazlı işlem ve stop; bar içi yol, kısmi dolum, likidasyon modellenmedi (S6 için iyimser).
- Parametreler tek set (ders kitabı varsayılanı); ayar yapılmadı. Başka parametreyle sonuç değişebilir,
  ama her yeni set yeni bir ön kayıt ve çoklu test düzeltmesi gerektirir.
- Ortak zaman ekseni iç birleşimdir: arşivde XRP, SOL ve TRX için eksik 120 saat (5 gün) tüm
  sembollerden düşüldü.
- Maliyet taker varsayımıdır (bacak başına 0.12 %). Düşük devirli S1/S3/S5 maliyete en duyarlı olanlar;
  bu, daha yavaş (günlük) bir trend kuralının ayrı bir hipotez olarak sınanabileceğini düşündürür —
  ancak 1d/4h Donchian ailesi (`trend-donchian-atr`) aynı yönde zaten kapanmıştı.
