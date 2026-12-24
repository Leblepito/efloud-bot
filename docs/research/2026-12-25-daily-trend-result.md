# Sonuç — günlük barla trend takibi (2026-12-25)

> Ön kayıt: `docs/research/2026-12-25-daily-trend-spec.md` (`3a8497e`, koşudan önce push'landı).
> Araç: `tools/daily_trend_study.py` (`d073cf2`, 7 test). Family:
> `daily-trend_1d_10sym_OOS-2021_2025-06-01_2026-06-08`, k = 2. Holdout **açılmadı**.
> Ham çıktı: `docs/research/outputs/2026-12-25-daily-trend/`.

## Karar

**Biçimsel sonuç: PASS** (iki varyant da spec §3'ün altı ölçütünü geçti).
**Değerlendirme: bu geçiş avantaj kanıtı değildir; canlı ya da gölge kod için yeterli görülmemelidir.**
Geçişin tamamı 2021 boğa yılından geliyor; kapı tasarımı bunu ayıklayamadı (aşağıda).

| Kural | Pencere | Gün | Brüt | Net | Sharpe | En büyük düşüş |
|---|---|---|---|---|---|---|
| D1 momentum 30g | A: 2021 | 365 | +279 % | +263 % | +2.85 | −55 % |
| D1 | B: 2025-06 → 2026-06 | 372 | +24 % | +4 % | +0.08 | −42 % |
| D1 | 2022-01 → 2025-06 (betimsel) | 1 242 | +55 % | −8 % | −0.05 | −72 % |
| D2 EMA 10/50 | A: 2021 | 365 | +247 % | +235 % | +2.42 | −50 % |
| D2 | B: 2025-06 → 2026-06 | 372 | +48 % | +35 % | +0.72 | −33 % |
| D2 | 2022-01 → 2025-06 (betimsel) | 1 242 | +4 % | −41 % | −0.24 | −128 % |
| Eşit ağırlık al-tut | A: 2021 | 365 | +306 % | +295 % | +2.62 | −69 % |
| Eşit ağırlık al-tut | B | 372 | −34 % | −46 % | −0.80 | −93 % |
| Eşit ağırlık al-tut | 2022-01 → 2025-06 | 1 242 | +134 % | +96 % | +0.44 | −96 % |

Birleşik A + B (kapı): D1 net +267 %, Sharpe 1.82, 601 giriş, 10/10 sembol, 7/9 çeyrek pozitif;
D2 net +269 %, Sharpe 1.75, 144 giriş, 10/10 sembol, 9/9 çeyrek pozitif.

## Neden kanıt saymıyorum

1. **2021 çıkarılınca sonuç sıfır.** 2022-01-01 → 2026-06-07 (1 614 gün, 4.4 yıl; koşudan sonra hesaplanan
   betimsel sayı): D1 net −5 %, Sharpe −0.02; D2 net −7 %, Sharpe −0.03. Yıllık net: D1 2021 +263 %,
   2022 −7 %, 2023 +16 %, 2024 +27 %, 2025 −21 %, 2026 −20 %; D2 +235 %, −25 %, −15 %, +29 %, −8 %, +13 %.
2. **2021'deki kazanç trend becerisi değil, piyasa yönü.** O yıl kurallar zamanın %59–65'inde long'du ve
   al-tut +295 % yaptı (Sharpe 2.62); trend kuralları al-tut'un gerisinde kaldı.
3. **Kapı tasarımım zayıftı.** A ve B'yi birleştirip Sharpe ve bootstrap'e baktım; tek yıllık olağanüstü
   bir dönem birleşik seriyi taşıyabildi. "A'da ve B'de net > 0" koşulu bunu engellemeye yetmedi. Doğru
   tasarım her pencereyi ayrı ayrı eşikten geçirmek ve al-tut'u aşma şartı koymak olurdu.
4. **"Görülmüş" pencere hipotezle çelişiyor.** Hipotez 1h'teki brüt artıdan doğmuştu; aynı dönemde günlük
   kurallar brütte de zayıf (D1 +55 %, D2 +4 %) ve net eksi. Yani "günlük bar maliyeti çözer" varsayımı
   bu dönemde tutmadı; 1h'teki brüt artı günlüğe taşınmıyor.
5. **Olumlu tek gözlem:** B döneminde (piyasa −34 %) D2 +35 % net yaptı, yani düşüşte short tarafı çalıştı.
   Tek yıl, Sharpe 0.72; tek başına sonuç çıkarmaya yetmez.

## Sonraki adım (operatör kararı)

Ön kayda göre PASS sonrası sıra gölge modül → holdout kapısıdır. Değerlendirmem: kod yazmadan önce
holdout `[2026-06-08, 2026-12-05]` aynı kuralla okunmalı; orada da zayıfsa family kapatılmalı. Holdout
180 gündür ve günlük kuralda giriş sayısı ADR-0011'in n ≥ 100 şartını karşılamaz; bu yüzden holdout
sonucu ancak **olumsuz yönde** belirleyici olabilir. Holdout tek seferlik açılır; karar operatöründür.

## Sınırlar

- Ortak zaman ekseni SOL'un listelenmesiyle 2020-09-14'te başlar; arşivde eksik 5 gün düşüldü.
- Günlük kapanışta işlem; stop, likidasyon ve kaldıraç modellenmedi (en büyük düşüşler −33…−128 %).
- İki kural yüksek korelasyonludur; iki bağımsız kanıt değildir.
