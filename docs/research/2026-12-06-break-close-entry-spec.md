# Ön kayıt — kırılım kapanışında giriş (ters seçilimsiz) → FVG hedefi (2026-12-06)

> Durum: **ÖN KAYIT**. Koşudan ÖNCE commit + push'lanır; koşu sonrası değiştirilmez.
> Gerekçe: iki kapanan family (`docs/research/2026-12-06-choch-ob-fvg-event-study-result.md`,
> `docs/research/2026-12-06-htf-aligned-ob-fvg-result.md`) OB'ye limit girişte **ters seçilim** gösterdi
> (güçlü hareketler dolmuyor, dolanlar OB'yi deliyor; sinyal kendi kontrolünün gerisinde). Bu family
> yalnız **giriş mekanizmasını** değiştirir: OB'ye geri çekilme beklenmez, kırılım barı kapanışında
> market giriş yapılır. Stop ve hedef kuralları önceki family'lerle aynıdır.
> Canlı trade mantığı değişmez.

## 0. Family ve pencereler

- **family:** `break-close-ob-fvg_1h-4h_10sym_IS-2021-03-01_2023-08-31`
- **Semboller:** önceki family'lerle aynı 10 sembol (`smc_v2_symbols`).
- **Veri:** OHLCVCache 1h (giriş), 4h (yön), 2020-11'den itibaren (ayrı önbellek).
- **Ön kapı (IS) penceresi:** kırılım barı `[2021-03-01, 2023-08-31)` UTC; veri `--end 2023-08-31`'de
  kesilir. Bu pencere hiçbir önceki family koşusunda okunmadı.
- **Kullanılmayan (görülmüş) dönem:** `[2023-08-31, 2026-06-08)`.
- **Holdout:** `[2026-06-08, 2026-12-05]` kapalı (`--open-holdout`); yalnız ön kapıyı geçen varyant için,
  bir kez, `scripts/edge_gate.py` yolu ile açılır.

## 1. Olay ve işlem kuralları

`docs/research/2026-12-06-choch-ob-fvg-event-study-spec.md` §1.1–§1.5 ve §1.7–§1.8 (tespitin salt-okur
nedensel kullanımı, tekilleştirme, displacement-geçerli OB, SL = OB distal ∓ %0.2, muhafazakâr intrabar,
192 bar TIMEOUT = SL bacağı) **aynen**, şu farklarla:

1. Giriş zaman dilimi **1h**, yön **4h** (ATR14, 192 bar TIMEOUT, 672 bar kontrol geri bakışı 1h barıdır).
2. **Giriş (§1.4 + §1.6 yerine):** kırılım barı `t`'nin **kapanışında market** giriş, fiyat
   `E = close[t]`. Dolum penceresi, iptal (`ran_away`) ve `expired` yoktur; her geçerli ve hedefli olay
   işlemdir. Risk `d = |E − SL|`; `d ≤ 0` (kapanış stopun ötesinde) → `invalid_geometry`, işlem yok.
3. **Hedef:** §1.5 aynı kural, referans `L` yerine `E` (FVG yakın kenarı, `≥ 1.8 × d`, `t` anında bilinen
   ve mitige olmamış, iki yön). Yoksa `no_target`. **F3** hariç (aşağıda).
4. **Çıkış:** `t+1`'den itibaren muhafazakâr intrabar (aynı barda SL ve TP → SL önce); dolum barı kuralı
   yoktur (giriş bar kapanışında).
5. Maliyet: kanonik `backtest/costs.py`; market giriş taker + giriş kayması (maker duyarlılığı raporlanmaz).

## 2. Varyantlar (k = 3)

| id | Tetik | Yön filtresi | Hedef |
|---|---|---|---|
| **F1 (ana)** | `CHoCH` veya `BOS` (internal + swing) | 4h hizalı (son 4h swing kırılımı, 4h kapanış ≤ `t` kapanışı) | en yakın uygun FVG yakın kenarı ≥ 1.8R |
| **F2** | F1 ile aynı | **yok** (tüm kırılımlar) | F1 ile aynı |
| **F3** | F1 ile aynı | 4h hizalı | sabit **2.0R** (`E ± 2d`), FVG gerekmez |

## 3. Kontrol kolu

Her varyant için kendi işlemlerinden: işlemin giriş barından **672 bar önceki** barın kapanışında market,
aynı yön, aynı % risk (`d/E`) ve aynı hedef R'si; aynı çıkış kuralları. Veri başlangıcından önce → atlanır.

## 4. Ön kapı (her varyant, yalnız IS) — önceki family 2 ile aynı eşikler

PASS ⇔ hepsi: (1) brüt ortalama R ≥ +0.25; (2) n ≥ 100 (UNRESOLVED hariç); (3) ≥ 6/10 sembolde brüt
ortalama > 0; (4) brüt ortalama > kendi kontrolünün brüt ortalaması; (5) gün-kümeli bootstrap tek yönlü
alt sınır, α = 0.05 / 3, > 0. Ek olarak NET R (0.07 % ve 0.05 %) raporlanır.

## 5. Sonuca göre uygulama (önceden bağlanmış karar)

- **Hiçbir varyant PASS değil →** family kapanır, sonuç raporu yazılır, strateji kodu yazılmaz.
- **≥ 1 varyant PASS →** en yüksek bootstrap alt sınırlı PASS varyantı (tek) için:
  1. `engine/smc_v2/` altında yeni modül, **default OFF**, yalnız gölge log (emir yok), backtest
     entegrasyonu; mevcut guard'lar değişmez;
  2. aynı kuralların holdout'ta `scripts/edge_gate.py` (spec `variants_tried: 3`, bu ledger) ile
     ADR-0011 kapısı, 0.05 ve 0.07 komisyonla, **bir kez**;
  3. GO ise forward gölge ≥ 30 kapanış; canlı emir yolu ayrı PR: ADR-0003 + risk-ops + operatör onayı
     (stop borsaya `STOP_MARKET`).

## 6. Raporlanan etiketler

Önceki family'lerle aynı (internal/swing, kırılım türü, 4h hizalı/karşı, sweep, seans, maliyet kovası,
MFE/MAE, huni) + giriş ile OB yakın kenarı arası uzaklık (R cinsinden) kovası.
