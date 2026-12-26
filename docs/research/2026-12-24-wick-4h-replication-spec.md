# Ön kayıt — 15m "4h fitil" reçetesinin 2021–2022 tekrarı (k = 1)

> Koşudan **önce** push'lanır. Araç: `tools/wick_replication.py`. Araştırma; emir göndermez, canlı bota dokunmaz.

## Neden bu reçete

Operatörün 2026-12-24'te verdiği doktrin belgelerinden ikisi (ajan ekibi, referans videolar) u2Algo-Trade'in
`docs/reference/` dosyalarıyla birebir aynıdır ve orada 528 koşuyla ölçülmüştür. İki holdout açılışı da negatiftir
(−0.50 R, −0.85 R). Hem search hem validation'da pozitif kalan ve holdout'u hiç açılmamış tek şampiyon
`e3-i10-e2-trade-mgmt-1` (`c8fafc7ec889`, 15m): 4h fitil reddi, 1d yön filtresi, OB/BB'ye limit giriş, yapı + %2
stop, 1.5R üstü hedef, TP1'de yarım kâr ve başa baş, yön başına tek pozisyon.
Search +0.260 R (n=132), validation +0.057 R (n=40). Yüzlerce denemenin içinden seçildiği için bu sayılar yukarı yanlıdır.

## Sabit kural

- Reçete değiştirilmez (hash kontrolü araçta). 10 sembol, `through` dolum.
- Pencere: 2021-01-01 → 2022-12-31'de açılan işlemler. Bu reçete ailesi 2022-10 öncesi hiçbir barı görmedi.
- Maliyet: `configs/config.phase2_1k.yaml` `backtest:` bloğu (bacak başına %0.07, stop kayması %0.10, diğer çıkış %0.05,
  funding 8 saatte %0.01). Limit girişte kayma yok. u2Algo-Trade'in kendi modelinden pahalıdır.

| Sonuç | Koşul | Anlamı |
|---|---|---|
| PASS | n ≥ 50, NET ort. R > 0, haftalık blok %95 alt sınır > 0, en iyi 2 sembol hariç ort. > 0 | Yeni bot için gölge adayı; ADR-0011 kapısı yine gerekir |
| WEAK | NET ort. R > 0 ama diğerlerinden biri tutmuyor | Alınmaz |
| FAIL | NET ort. R ≤ 0 | Reçete kapanır |

## Sınırlar

- **Güç:** ≈ 105 işlem ve 1.14 R sapma ile gerçek etki +0.26 R ise geçme olasılığı ≈ %75, +0.16 R ise ≈ %42, +0.10 R ise ≈ %23.
- Pencere bu reçete için yeni, dönem yeni değil: 2021-03 → 2023-08 başka kurallarla burada okundu.
- 10 sembol bugünün listesidir (hayatta kalma yanlılığı).
- Trend için temiz bırakılan dönemler (spot 2019-07 → 2021-02, futures 2023-09 → 2026-05) ve 2026-06+ holdout okunmaz.

> Ek (sonuç okunmadan): ilk koşu veri yüklerken durdu; listeleme öncesi aylar artık boş kaydediliyor. Kural aynı.

## Yalnız rapor (karar değil)

Belgelerdeki mevsim (Q3 0.3x, Q4 1.5x), seans ve yön iddiaları için çeyrek / seans / yön kırılımı.

## Koşudan önce yapılan kontrol

Araç, arşiv verisiyle reçetenin 2023'teki bilinen 41 işlemini birebir üretti (giriş, stop, çıkış, R).
