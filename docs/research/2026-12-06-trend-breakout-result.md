# Sonuç — SMC'siz trend takibi: Donchian kırılımı (IS ön kapı, 2026-12-06)

> Ön kayıt: `docs/research/2026-12-06-trend-breakout-spec.md` (`2836454`, koşudan önce push'landı).
> Araç: `tools/trend_breakout_event_study.py` (`b5e93c0`; Opus TDD, Fable review onaylı; bağımsız
> brute-force: 1 434 işlem + 1 434 kontrol birebir). Family: `trend-donchian-atr_10sym_IS-2021-03-01_2023-08-31`, k = 3.
> Pencere: 2021-03-01 → 2023-08-31. Holdout **açılmadı**. Ham çıktı: `docs/research/outputs/2026-12-06-trend-breakout-is/`.

## Karar (spec §6'ya göre önceden bağlanmış)

**FAMILY KAPANDI** — hiçbir varyant ön kapının tüm koşullarını sağlamadı; strateji kodu yazılmaz.

| Varyant | n | kazanma | brüt R | NET R (0.07) | PF brüt | boot LB | + sembol | kontrol brüt R | Geçemediği koşullar |
|---|---|---|---|---|---|---|---|---|---|
| T1 1d N20 | 261 | 35 % | +0.126 | **+0.066** | 1.20 | −0.137 | 6/10 | +0.241 | brüt < 0.25; kontrol +0.10 farkı; LB |
| T2 1d N55 | 159 | 29 % | +0.001 | −0.062 | 1.00 | −0.321 | 5/10 | +0.247 | hepsi |
| T3 4h N120 | 557 | 29 % | +0.117 | **+0.041** | 1.16 | −0.078 | 7/10 | −0.002 | brüt < 0.25; LB |

## Okuma

1. **Bugüne kadarki en iyi sonuç, ama kapının altında.** SMC family'lerinin hepsi NET'te −0.03R ile
   −0.66R arasındaydı; T1 ve T3 NET'te hafif pozitif (+0.07 / +0.04R). Ancak bootstrap alt sınırları
   negatif — bu büyüklükte bir ortalama 2.5 yılda şansla ayırt edilemiyor.
2. **T3 (4h, 20 günlük kanal) yön bilgisi taşıyor gibi:** aynı giriş/stop/hedefle rastgele yön kontrolü
   −0.002R, T3 +0.117R (fark +0.12R, kriter 4 geçti), 10 sembolün 7'si pozitif, 2021/2022/2023'ün üçünde
   de brüt pozitif. Bu, bu oturumdaki 13 varyantın içinde kendi kontrolünü anlamlı farkla yenen tek varyant.
3. **T1 (1d) kontrolü sinyalden iyi (+0.24 vs +0.13).** Rastgele yönün bu kadar iyi olması şans/geometri
   etkisi (geniş stop + 3R hedef + piyasanın 2021'deki büyük hareketleri); 1d'de sinyalin yön katkısı
   gösterilemedi. T1'in LONG'ları +0.31R, SHORT'ları −0.08R — asimetri 2021 boğa piyasasından.
4. **Rejim bağımlılığı:** T1/T2 2022'de (ayı) negatif, T3 2022'de bile hafif pozitif (+0.04R).

## Bundan sonrası için not (karar değil — operatör seçer)

T3 bu ön kapıyı geçmedi; kayda göre family kapalıdır. T3'ü yeniden denemek ancak **yeni bir ön kayıtla,
k = 1, değiştirilmeden** ve trend olayları için hiç okunmamış bir pencerede anlamlıdır:
`[2023-09-01, 2026-06-08)` bu family'de "kullanılmayan dönem" olarak ayrılmıştı ve Donchian olayları için
hiç okunmadı (yalnız SMC olayları için okundu). Böyle bir replikasyon geçerse holdout'a gidilir.
