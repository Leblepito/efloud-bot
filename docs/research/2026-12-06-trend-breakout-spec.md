# Ön kayıt — SMC'siz trend takibi: Donchian kırılımı, ATR stop (2026-12-06)

> Durum: **ÖN KAYIT**. Koşudan ÖNCE commit + push'lanır; koşu sonrası değiştirilmez.
> Gerekçe: üç SMC family'si kapandı (`docs/research/2026-12-06-break-close-entry-result.md` §"Üç
> family'nin toplamı"). Operatör 2026-12-06'da SMC dışı trend takibi hipotezinin ön kayıtla ölçülmesini
> onayladı. Kronos bu family'de KULLANILMAZ (geçmiş veride eğitim örtüşmesi; yalnız ileriye dönük test).
> Canlı trade mantığı değişmez.

## 0. Family ve pencereler

- **family:** `trend-donchian-atr_10sym_IS-2021-03-01_2023-08-31`
- **Semboller:** önceki family'lerle aynı 10 sembol (`smc_v2_symbols`).
- **Veri:** OHLCVCache 1d ve 4h (2020-10-28'den itibaren).
- **Ön kapı (IS) penceresi:** giriş barı `[2021-03-01, 2023-08-31)` UTC; veri `--end 2023-08-31`'de kesilir.
- **Pencere beyanı:** bu pencere family 3'te yalnız SMC kırılım olayları için okundu; Donchian/trend
  olayları için hiç okunmadı. Family 3'ün hizalı kontrol kollarındaki geleceğe-bakma etkisi bu
  pencerede trendle ilgili dolaylı bir bilgi verdi; bu yüzden eşikler aşağıda sıkı tutuldu.
- **Kullanılmayan dönem:** `[2023-08-31, 2026-06-08)`. **Holdout:** `[2026-06-08, 2026-12-05]`, kapalı.

## 1. Sinyal ve işlem kuralları (tüm varyantlar)

1. **Kırılım (nedensel):** bar `t` kapanışında `close[t] > max(high[t−N … t−1])` → LONG;
   `close[t] < min(low[t−N … t−1])` → SHORT (kanal `t` barını İÇERMEZ). `N` varyanta göre.
2. **Giriş:** `t` kapanışında market, `E = close[t]` (taker + giriş kayması).
3. **Stop:** `SL = E ∓ 2.0 × ATR14[t]` (Wilder/RMA, aynı zaman dilimi, `t` dahil bilinen). `d = |E − SL|`.
4. **Hedef:** `TP = E ± 3.0 × d` (sabit 3R).
5. **Çıkış:** `t+1`'den itibaren muhafazakâr intrabar (aynı barda SL ve TP → SL önce); TIMEOUT
   varyanta göre, o barın kapanışında, SL bacağı.
6. **Tekrar giriş:** sembol başına varyant başına **aynı anda tek işlem**; açık işlem varken gelen
   sinyaller atlanır (sayılır). İşlem kapandığı barda yeni sinyal değerlendirilmez (sonraki bardan itibaren).
7. **UNRESOLVED:** `--end`'e kadar kapanmayan işlem metriklere girmez, sayısı raporlanır.

## 2. Varyantlar (k = 3)

| id | Zaman dilimi | Kanal N | TIMEOUT |
|---|---|---|---|
| **T1 (ana)** | 1d | 20 bar | 40 bar |
| **T2** | 1d | 55 bar | 60 bar |
| **T3** | 4h | 120 bar (≈ 20 gün) | 240 bar (≈ 40 gün) |

## 3. Kontrol kolu (geleceğe bakmaz)

Her işlem için: **aynı giriş barı, aynı E, aynı d ve 3R hedef, aynı çıkış kuralları**; yön sinyalden
değil, deterministik sözde-rastgele bir bitten: `sha256(f"{family}|{symbol}|{entry_ts_ms}")` ilk baytının
paritesi (çift → LONG, tek → SHORT). Kontrol yalnız giriş anında bilinen bilgiyi kullanır; sinyalin
**yön bilgisini** ölçer. (Family 3'teki hata: kontrol yönünü 672 bar sonraki trendden almıştı.)

## 4. Maliyet ve R

Kanonik `backtest/costs.py` `trade_net_r`; brüt = sıfır maliyet modeli; NET = config `backtest:` bloğu
(0.07 %/bacak, funding 0.01 %/8h her zaman maliyet, kaymalar) ve 0.05 % komisyonla. Uzun tutuşlarda
funding'in hep maliyet sayılması muhafazakârdır.

## 5. Ön kapı (her varyant, yalnız IS)

PASS ⇔ hepsi: (1) brüt ortalama R ≥ +0.25; (2) n ≥ 100 (UNRESOLVED hariç); (3) ≥ 6/10 sembolde brüt
ortalama > 0; (4) brüt ortalama > kendi kontrolünün brüt ortalaması **+ 0.10R**; (5) gün-kümeli bootstrap
tek yönlü alt sınır, α = 0.05 / 3, > 0. Ek: **NET ortalama R (0.07 %) > 0** (trend takibinde maliyet
brütün büyük kısmını yiyebilir; NET'i negatif bir varyant ilerletilmez).

## 6. Sonuca göre uygulama (önceden bağlanmış karar)

- **Hiçbir varyant PASS değil →** family kapanır, rapor yazılır, strateji kodu yazılmaz.
- **≥ 1 varyant PASS →** en yüksek bootstrap alt sınırlı PASS varyantı (tek) için:
  1. yeni, SMC'den bağımsız strateji modülü, **default OFF**, yalnız gölge log (emir yok) + backtest
     entegrasyonu; mevcut guard'lar değişmez;
  2. holdout'ta `scripts/edge_gate.py` (spec `variants_tried: 3`, bu ledger) ile ADR-0011 kapısı, 0.05 ve
     0.07 komisyonla, **bir kez**;
  3. GO ise forward gölge ≥ 30 kapanış; canlı emir yolu ayrı PR: ADR-0003 + risk-ops + operatör onayı
     (stop borsaya `STOP_MARKET`).

## 7. Raporlanan etiketler

Yön (LONG/SHORT), kontrol yönü eşleşmesi, seans (giriş saati, yalnız 4h), yıl (2021 / 2022 / 2023),
çıkış nedeni, tutuş süresi (bar) dağılımı, MFE/MAE (R), atlanan (açık işlem varken) sinyal sayısı.
