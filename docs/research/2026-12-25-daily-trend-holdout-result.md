# Sonuç — günlük trend, holdout okuması (2026-12-25)

> Ön kayıt eki: `docs/research/2026-12-25-daily-trend-holdout-spec.md` (`2fce70a`, okumadan önce push'landı).
> Araç: `tools/daily_trend_study.py --open-holdout` (`bc476b8`, 10 test). Holdout bu family için **açıldı**
> (tek okuma). Ham çıktı: `docs/research/outputs/2026-12-25-daily-trend/holdout.{md,json}`.
> Düzeltme: ek "180 gün" diyordu; 2026-06-08 … 2026-12-05 aralığı **181** gündür. Tarihler esas alındı.

## Karar

**İki varyant da AYAKTA** (ek'in üç ölçütü). Ek'e göre sonuç: canlı adayı **değil**; yalnız ileriye dönük
gölge izleme (emir yok) önerilebilir, o da ayrı operatör kararı ve ayrı PR.

| Kural | Gün | Brüt | Net | Sharpe | En büyük düşüş | + sembol | Giriş |
|---|---|---|---|---|---|---|---|
| D1 momentum 30g | 181 | +37.2 % | +29.3 % | +1.34 | −28.4 % | 7/10 | 102 |
| D2 EMA 10/50 | 181 | +42.1 % | +35.9 % | +1.70 | −21.8 % | 8/10 | 34 |
| Eşit ağırlık al-tut | 181 | −23.4 % | −28.8 % | −1.15 | −65.7 % | — | — |

## Okuma

1. **Kazanç short taraftan ve dönemin son beş haftasından geliyor.** Brüt katkı: D2'de short +32.7 %,
   long +9.4 %; D1'de short +30.3 %, long +6.9 %. Aylık net (D2): Haz +7 %, Tem −12 %, Ağu −6 %, Eyl +11 %,
   Eki −7 %, Kas +21 %, Ara (5 gün) +23 %. Ekim sonuna kadar D2 −7.5 %, D1 −15.8 % idi; sonucu Kasım–Aralık
   düşüşü belirledi.
2. **Tutarlı olan şey:** 2025-06'dan beri iki ayrı görülmemiş dönemde (B: 372 gün, H: 181 gün) piyasa
   düşerken D2 net pozitif kaldı (+35 %, +36 %) ve iki dönemde de al-tut'u aştı.
3. **Tutarsız olan şey:** 2022 de düşüş yılıydı ve D2 o yıl −25 % yaptı. 2022-01-01 → 2026-12-05'in tamamında
   (1 795 gün) D2 net +29 %, Sharpe 0.12; D1 +25 %, Sharpe 0.10. Uzun dönemde bu, sıfırdan ayırt edilemez.
4. **Güç düşük.** 181 gün, D2'de 34 giriş; ADR-0011'in n ≥ 100 ve R tabanlı ölçütleri karşılanmıyor.
   Bu okuma "kazandırıyor" demez; yalnız "holdout'ta çürümedi" der.

## Önerilen sonraki adım (operatör kararı)

Canlı emir yok. İstenirse D2 (EMA 10/50, günlük) için gölge kayıt: her gün 00:00 UTC'de sinyal ve kâğıt
PnL loglanır, emir açılmaz; en az 6 ay sonra aynı ölçütlerle yeniden bakılır. Bu ayrı bir PR'dır
(default OFF, additive, mevcut guard'lara dokunmaz) ve ADR-0003 kapısından geçer.
