# Ön kayıt — altı klasik algoritmik strateji ve iki sentez (2026-12-25)

> Durum: **ÖN KAYIT**. Koşudan ÖNCE commit + push'lanır; koşu sonrası değiştirilmez (değişirse yeni
> family + yeni ledger satırı). Canlı trade mantığı değişmez; ölçüm aracıdır, strateji kodu değil.
> Kaynak: operatörün 2026-12-25'te paylaştığı görsel ("6 Popular Algorithmic Trading Strategies":
> Momentum, Mean Reversion, Trend Following, Pairs Trading, Breakout, Grid & Martingale) ve talebi:
> "görseldeki denklemlere göre … 6 stratejiyi sentezleyip bir algoritmik trade bot içerisine entegre edelim".
> Parametreler ders kitabı varsayılanlarıdır; hiçbiri veri görülerek seçilmedi, koşudan sonra ayarlanmaz.

## 0. Family ve pencereler

- **family:** `six-classic_1h_10sym_IS-2022-01-01_2025-06-01`
- **Semboller:** `configs/config.phase2_1k.yaml` `engine.smc_v2_symbols` (10 sembol).
- **Veri:** Binance USD-M genel kline arşivi, 1h kapanışları, 2021-07-01'den (ısınma) itibaren; 10 sembolün
  ortak zaman ekseni (iç birleşim). `--end 2025-06-01`'de kesilir.
- **IS penceresi:** bar kapanışı `[2022-01-01, 2025-06-01)` UTC (≈ 41 ay; ayı 2022, yatay 2023, boğa 2024).
- **Saklı doğrulama:** `[2025-06-01, 2026-06-08)`, bu ailede okunmaz. **Holdout:** `[2026-06-08, 2026-12-05]`, kapalı.
- **Pencere beyanı:** 2022-01 → 2023-08 arası 1d/4h Donchian ailesinde (`trend-donchian-atr`, kapandı),
  2023-09 → 2025-05 arası 1h SMC ailelerinde okundu; hiçbiri bu kuralları ölçmedi. Kırılım (S5) fikri
  Donchian ailesiyle akrabadır ve orada üç varyantta kapanmıştı.

## 1. Ortak ölçüm kuralları

1. Kararlar 1h bar **kapanışında** verilir ve o kapanış fiyatından işlem görür; pozisyon bir sonraki barın
   getirisini alır. Stoplar da kapanış bazlıdır (bar içi yol simüle edilmez).
2. Pozisyon ağırlıkları birim sermayeye göredir; her stratejinin brüt maruziyeti ≤ 1'dir (tek sembollü
   stratejiler 10 sembolün eşit ağırlıklı ortalamasıdır; S4, 45 çiftin ortalamasıdır).
3. **Maliyet** (`backtest/costs.py` config değerleri): el değiştiren her birim için bacak başına
   komisyon 0.07 % + kayma 0.05 % = **0.12 %**; funding 0.01 % / 8h, açık brüt pozisyon üzerinden, yönden
   bağımsız maliyet. Stratejiler arası netleştirme yapılmaz (muhafazakâr).
4. Ölçüt birimi R değil **birim sermaye getirisidir** (bu stratejilerin çoğunda sabit stop yok).
5. Çıkış barında aynı strateji aynı enstrümanda yeniden giriş yapmaz.

## 2. Varyantlar (k = 8)

| id | Görseldeki formül | Kural |
|---|---|---|
| **S1 Momentum** | `M = P_t / P_{t−k} − 1` | Kesitsel: her gün 00:00 UTC kapanışında `k = 168` bar (7 gün) getirisi sıralanır; en yüksek 3 sembol LONG (+1/6), en düşük 3 SHORT (−1/6); ertesi güne kadar tutulur |
| **S2 Mean Reversion** | `z = (P − μ) / σ` | `μ, σ` 20 bar. `z ≤ −2` LONG, `z ≥ +2` SHORT. Çıkış: `z` sıfırı geçince; ya da zarar ≥ 3 × giriş anındaki `σ`; ya da 48 bar |
| **S3 Trend Following** | `s = sign(EMA_f − EMA_s)` | EMA 50 / 200; her zaman pozisyonda (LONG/SHORT) |
| **S4 Pairs Trading** | `s = ln P^A − β ln P^B` | 45 çiftin hepsi. `β` = 720 barlık kayan regresyon eğimi; `z` = spread'in 720 barlık z-skoru. `|z| ≥ 2` → spread'e ters (A: `∓1/(1+β)`, B: `±β/(1+β)`), yalnız `0.2 ≤ β ≤ 5` ve `|z| < 4` iken. Çıkış: `z` sıfırı geçince; `|z| ≥ 4`; ya da 336 bar |
| **S5 Breakout** | `P > max(P_{t−n} … P_{t−1})` | `n = 96`: kapanış önceki 96 kapanışın üstünde → LONG, altında → SHORT. Çıkış: LONG için kapanış önceki 48 kapanışın altına inince (SHORT ayna) |
| **S6 Grid & Martingale** | `L_i = L_0 · m^i`, `BE = ΣL_iP_i / ΣL_i` | Yalnız LONG. `L_0 = 1/31`, `m = 2`, 5 kademe (1, 2, 4, 8, 16). Boşken girilir; son alımın %1.5 altına her inişte bir kademe eklenir; kapanış ≥ `BE × 1.005` → hepsi kapanır; 5. kademeden sonra %1.5 daha düşerse hepsi zararla kapanır |
| **K1 Eşit ağırlık** | — | S1–S5 net getirilerinin eşit ağırlıklı ortalaması (S6 hariç) |
| **K2 Rejim anahtarı** | — | Sembol başına verimlilik oranı `ER = |P_t − P_{t−96}| / Σ|ΔP|` (96 bar). `ER ≥ 0.30` → S3 pozisyonu (trend); değilse S2 pozisyonu (yatay) |

**S6 için peşin karar:** martingale sonuç ne olursa olsun canlı adayı **değildir**. Kayıpta pozisyonu
katlamak, motorun sabit pozisyon büyüklüğü ve risk korumalarıyla (`engine/risk/`, position guard,
breaker) bağdaşmaz; CLAUDE.md "mevcut safety guard'ı asla zayıflatma" kuralına aykırıdır. Yalnız
operatörün görmesi için ölçülür ve sentezlere katılmaz.

## 3. Ön kapı (her varyant, yalnız IS; günlük net getiri serisi üzerinden)

PASS ⇔ hepsi: (1) toplam net getiri > 0 **ve** IS'in iki yarısında ayrı ayrı > 0; (2) günlük net
getiri ortalamasının gün-bootstrap tek yönlü alt sınırı > 0, α = **0.05 / 8**; (3) takvim çeyreklerinin
≥ %60'ı net pozitif; (4) giriş sayısı ≥ 100; (5) yıllıklandırılmış net Sharpe ≥ **1.0**.

Hiçbiri PASS değilse family kapanır, bota kod yazılmaz. PASS olan (S6 hariç) için sıra: saklı dönemde
aynı kuralla doğrulama → gölge modül (default OFF, emir yok) → ADR-0011 holdout kapısı → ADR-0003
(risk-ops + operatör onayı).

## 4. Raporlananlar

Brüt ve net toplam getiri, Sharpe, en büyük düşüş, giriş sayısı, devir, giriş başına net (bps), yarılar,
çeyrekler, sembol/çift bazında net katkı, stratejiler arası günlük getiri korelasyonu; S6 için en kötü
tek döngü ve stopla biten döngü sayısı.
