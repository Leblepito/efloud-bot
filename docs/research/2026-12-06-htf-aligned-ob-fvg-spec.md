# Ön kayıt — 1h giriş / 4h yön: hizalı yapı kırılımı → OB retest → FVG hedefi (2026-12-06)

> Durum: **ÖN KAYIT**. Koşudan ÖNCE commit + push'lanır; koşu sonrası değiştirilmez.
> Önceki family (15m, KAPANDI): `docs/research/2026-12-06-choch-ob-fvg-event-study-result.md`.
> Bu family o sonuçtan **yönlendirildi** (iki gözlem: 4h hizası tek tutarlı ayrışma; 15m'de maliyet
> ≈ 0.36R/işlem). O pencere (2025-06-01 → 2026-06-08) görüldüğü için bu family **hiç bakılmamış
> daha eski bir pencerede** ölçülür. Canlı trade mantığı değişmez.

## 0. Family ve pencereler

- **family:** `htf-aligned-ob-fvg_1h-4h_10sym_IS-2023-09-01_2025-05-14`
- **Semboller:** önceki family ile aynı 10 sembol (`smc_v2_symbols`).
- **Veri:** OHLCVCache 1h (giriş), 4h (yön); 2023-01'den itibaren prefetch.
- **Ön kapı (IS) penceresi:** kırılım barı `[2023-09-01, 2025-05-14)` UTC. Veri `--end 2025-05-14`'te
  kesilir; önceki 4 ay ısınma. Bu pencere önceki family'nin hiçbir koşusunda okunmadı.
- **Holdout:** önceki ile aynı `[2026-06-08, 2026-12-05]`, kapalı (`--open-holdout`). Arada kalan
  `[2025-05-14, 2026-06-08)` bu family için **kullanılmaz** (görülmüş pencere).

## 1. Olay ve işlem kuralları

Önceki spec'in §1 kuralları (`docs/research/2026-12-06-choch-ob-fvg-event-study-spec.md` §1.2–§1.8:
displacement, SL = OB distal ∓ %0.2, hedef = en yakın mitige olmamış FVG yakın kenarı ≥ 1.8R,
dolum/iptal/süre, muhafazakâr intrabar, TIMEOUT SL bacağı) **aynen**, şu farklarla:

1. Giriş zaman dilimi **1h**, yön zaman dilimi **4h** (ATR14 ve tüm bar sayıları 1h barıdır:
   dolum penceresi 48 bar, TIMEOUT 192 bar, kontrol geri bakışı 672 bar).
2. **4h hizası zorunlu** (tüm varyantlar): 4h kapanışı ≤ 1h kırılım barı kapanışı olan son 4h
   **swing** kırılımının yönü = olay yönü. Hizasız ya da 4h yönü belirsiz olay işlem değildir.
3. Giriş = OB yakın kenarında limit (önceki A), tek hedef %100.

## 2. Varyantlar (k = 3)

| id | Tetik | Ek filtre |
|---|---|---|
| **E1** | `CHoCH` (internal + swing) | — |
| **E2** | `CHoCH` veya `BOS` (internal + swing) | — |
| **E3** | E2 ile aynı | tahmini gidiş-dönüş maliyet / risk ≤ 0.15R (önceki §6 kova formülü, config maliyetleri) |

## 3. Kontrol kolu

Her varyant için **kendi** dolan işlemlerinden, önceki spec §3 ile aynı kural (672 bar önceki barın
kapanışında market, aynı % risk ve hedef R'si). Kriter 4 her varyantı kendi kontrolüyle karşılaştırır.

## 4. Maliyet ve R

Önceki spec §4 ile aynı (kanonik `backtest/costs.py`, 0.07 % ve 0.05 %, maker duyarlılığı).

## 5. Ön kapı (her varyant, yalnız IS)

PASS ⇔ hepsi: (1) brüt ortalama R ≥ +0.25; (2) dolan n ≥ **100** (ADR-0011 `MIN_TRADES_PER_ARM`);
(3) ≥ 6/10 sembolde brüt ortalama > 0; (4) brüt ortalama > kendi kontrolünün brüt ortalaması;
(5) gün-kümeli bootstrap tek yönlü alt sınır, α = **0.05 / 3**, > 0.
Hiçbiri PASS değilse family kapanır. PASS olan(lar): holdout'ta `scripts/edge_gate.py` için
gölge/backtest yolu (plan §4 adım 4) — ayrı PR, ADR-0003 kapısı canlı yol için geçerli.

## 6. Raporlanan etiketler

Önceki spec §6 ile aynı (internal/swing, sweep, seans, maliyet kovası, MFE/MAE, huni) + kırılım türü
(CHoCH/BOS).
