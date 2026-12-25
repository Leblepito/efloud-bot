# Ön kayıt — 1H yön → 15M bölge → 5M/3M CHoCH → FVG geri çekilme girişi (2026-12-24)

> Durum: **ÖN KAYIT**. Koşudan ÖNCE commit + push'lanır; koşu sonrası değiştirilmez (değişirse yeni
> family + yeni ledger satırı). Canlı trade mantığı değişmez; bu bir olay çalışmasıdır, strateji kodu değil.
> Kaynak: operatör tarifi 2026-12-24 ("1H ana yön ve genel yapı; 15M işlem bölgesi ve setup; 5M/3M detay
> ve entry confirmation; CHoCH oluştuktan sonra FVG retracement ile giriş; market structure, CHoCH, FVG,
> retracement, entry, Stop Loss ve Risk/Reward planı birlikte").
> Önceki kapanan aileler (aynı semboller): `docs/research/DECISIONS.md`. Bu ailenin onlardan farkı: üç zaman
> dilimi iç içe, tetik alt zaman diliminde (5M/3M) ve stop CHoCH öncesi uçta (OB'de değil).

## 0. Family ve pencereler

- **family:** `mtf-choch-fvg_1h-15m-5m_10sym_IS-2024-06-01_2025-06-01`
- **Semboller:** `configs/config.phase2_1k.yaml` `engine.smc_v2_symbols` (10 sembol).
- **Veri:** Binance USD-M genel kline arşivi (`data.binance.vision`), OHLCVCache biçiminde; 1h, 15m, 5m, 3m;
  2024-02-01'den itibaren (ısınma), `--end 2025-06-01`'de kesilir.
- **Ön kapı (IS) penceresi:** CHoCH barı `[2024-06-01, 2025-06-01)` UTC. Bu pencerede 5m/3m veri hiçbir
  ailede okunmadı; 1h verisi `htf-aligned` ailesinde 2025-05-14'e kadar okundu (farklı kural).
- **Holdout:** depo standardı `[2026-06-08, 2026-12-05]`, kapalı (`--open-holdout`). Arada kalan
  `[2025-06-01, 2026-06-08)` bu ailede kullanılmaz (ikinci doğrulama için saklı).
- **Dürüstlük notu:** stopun "uç ∓ %0.2" olması operatör tarifidir (K3); aynı gün holdout penceresindeki
  canlı-config işlemlerinde likidite stopu incelendi (`2026-12-24-liquidity-sl-single-tp-result.md`).
  Bu ailenin kuralları o sonuçlara göre ayarlanmadı, ama holdout bu yüzden tam "görülmemiş" değildir.

## 1. Kurallar (tüm varyantlar; AZD = alt zaman dilimi, varyanta göre 5m ya da 3m)

Tespitler `engine/smc_v2/luxalgo.py` `analyze()`'dan salt okunur (config `smc_v2.luxalgo`), her zaman
diliminde tek nedensel geçiş; her nesne yalnız bilindiği andan itibaren kullanılır.

1. **Yön (1H):** kapanışı ≤ AZD tetik barı kapanışı olan son 1h **swing** kırılımının yönü
   (BULL → yalnız LONG, BEAR → yalnız SHORT). Yoksa işlem yok.
2. **Tetik (AZD):** yönle aynı yönde `CHoCH` (internal + swing). `t` = kırılım barı.
3. **Uç (likidite noktası):** LONG: `[brk.pivot_idx, t]` aralığındaki en düşük `low` (`ext`, ilk
   görüldüğü bar `ext_idx`); SHORT ayna (en yüksek `high`). Aynı `(yön, ext_idx)` tekrarında ilk olay.
4. **15M bölge:** `ext`, yönle aynı yönlü bir 15m order block'un (swing ya da internal) ya da 15m FVG'nin
   içinde olmalı: `bot ≤ ext ≤ top`. Bölge, `ext` barı açılmadan önce bilinmeli (OB: `created_idx` barı
   kapanışı; FVG: `idx + 1` barı kapanışı) ve karar anına kadar mitige olmamış olmalı.
5. **Giriş FVG'si (AZD):** yönle aynı yönlü, `ext_idx < f.idx ≤ t` olan ve karar barında mitige olmamış
   FVG'lerden **en yenisi**. Karar barı `t1 = t + 1` (FVG'nin üçüncü mumu kapanmış olur). Yoksa işlem yok.
6. **Giriş:** FVG yakın kenarına limit (LONG `f.top`, SHORT `f.bot`) = `L`; `t1` kapanışında yerleşir.
7. **Stop:** LONG `SL = ext × (1 − 0.002)`, SHORT `SL = ext × (1 + 0.002)`. Risk `d = |L − SL|`.
8. **Hedef:** varyanta göre (§2). Tek hedef, %100.
9. **Dolum:** `t1`'den sonraki 4 saat (5m: 48 bar, 3m: 80 bar). Fiyat `L`'ye değdiği ilk barda `L`'den
   dolar. Dolmadan hedefe değerse (aynı bar dahil) emir iptal (`ran_away`); süre dolarsa `expired`.
10. **Çıkış:** önceki ailelerle aynı muhafazakâr intrabar kuralı (dolum barında yalnız SL; aynı barda
    SL ve TP → SL). Dolumdan 16 saat sonra (5m: 192 bar, 3m: 320 bar) çıkış yoksa `TIMEOUT` (kapanıştan,
    SL bacağı maliyetiyle).
11. Olaylar bağımsız ölçülür (portföy değil); üst üste binme oranı raporlanır.

## 2. Varyantlar (k = 4)

| id | AZD | 15M bölge şartı | Hedef |
|---|---|---|---|
| **A (ana)** | 5m | var | sabit `L ± 2.0 × d` |
| **B** | 5m | var | işlem yönündeki en yakın **alınmamış 15m swing pivotu** (likidite), `≥ 1.8 × d` uzakta; yoksa işlem yok |
| **C** | 3m | var | sabit 2.0R |
| **D** | 5m | **yok** (bölgenin katkısını ölçer) | sabit 2.0R |

B'de pivot: 15m `swing_high_pivots` / `swing_low_pivots`; bilinme anı = `idx + swing_length` barı kapanışı
≤ karar anı; alınmamış = pivottan karar anına kadar hiçbir 15m bar o fiyatı aşmamış.

## 3. Kontrol kolu

Her varyantın **kendi** dolan işlemleri için: aynı sembol ve yön, dolumdan **7 gün önceki** AZD barının
kapanışında market giriş, aynı % risk ve aynı hedef R'si, aynı çıkış kuralları.

## 4. Maliyet ve R

`backtest/costs.py` `trade_net_r` (tek R tanımı). Brüt = sıfır maliyet. NET = config `backtest:` bloğu
(0.07 %/bacak, funding 0.01 %/8h, slipaj 0.02 / 0.10 / 0.05 %); ayrıca 0.05 % ve maker duyarlılığı (rapor).
**Beklenti notu (koşudan önce):** AZD stopları dar olacağından maliyet/R yüksek beklenir (15m ailesinde
≈ 0.36R/işlem). Bu yüzden ön kapıya NET şartı eklendi (§5.6).

## 5. Ön kapı (her varyant, yalnız IS)

PASS ⇔ hepsi: (1) brüt ortalama R ≥ **+0.25**; (2) dolan n ≥ **200**; (3) ≥ 6/10 sembolde brüt ortalama
> 0; (4) brüt ortalama > kendi kontrolünün brüt ortalaması; (5) gün-kümeli bootstrap tek yönlü alt sınır,
α = **0.05 / 4**, > 0; (6) ortalama **NET R (0.07 %) > 0**.
Hiçbiri PASS değilse family kapanır, strateji kodu yazılmaz. PASS olan için sonraki adım: saklı
`[2025-06-01, 2026-06-08)` doğrulaması, sonra gölge modül (default OFF) ve holdout'ta `scripts/edge_gate.py`.

## 6. Raporlanan etiketler (filtre değil)

internal/swing CHoCH; 15m bölge türü (OB / FVG / ikisi / yok); seans; maliyet kovası; MFE/MAE; huni.
