# Ön kayıt eki — günlük trend, holdout okuması (2026-12-25)

> Durum: **ÖN KAYIT**. Holdout okunmadan ÖNCE commit + push'lanır; sonra değiştirilmez.
> Bağlam: `docs/research/2026-12-25-daily-trend-result.md` (biçimsel PASS, değerlendirme: kanıt değil).
> Operatör 2026-12-25'te "Holdout aç" dedi. Family: `daily-trend_1d_10sym_OOS-2021_2025-06-01_2026-06-08`.

## Kurallar

- **Pencere H:** `[2026-06-08, 2026-12-05]` (180 gün; günlük getiriler 2026-06-08 … 2026-12-05). Tek okuma.
- Kurallar, maliyet ve hesap `2026-12-25-daily-trend-spec.md` §1–§2 ile aynı (D1, D2); parametre değişmez.
  Pozisyonlar tüm geçmişten nedensel hesaplanır, yalnız H günleri sayılır.
- **Beyan:** bu pencere 2026-12-24'te canlı-config işlemleri için okunmuştu
  (`2026-12-24-liquidity-sl-single-tp-result.md`); trend kuralları için okunmadı.

## Karar kuralı (varyant başına)

**AYAKTA** ⇔ hepsi: (1) H'de net getiri > 0; (2) H'de net getiri, eşit ağırlıklı al-tut'un (yalnız
funding maliyetli) net getirisinden büyük; (3) ≥ 6/10 sembol H'de net pozitif.

- Hiçbir varyant AYAKTA değilse **family kapanır**.
- AYAKTA kalan varyant canlı adayı **olmaz**: 180 gün ve az giriş ADR-0011 şartlarını (n ≥ 100, R tabanlı
  ölçütler) karşılamaz. Tek sonuç: ileriye dönük **gölge izleme** (emir yok) önerilebilir; o da ayrı bir
  operatör kararı ve ayrı bir PR'dır.
