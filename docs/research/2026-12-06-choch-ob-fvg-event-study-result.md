# Sonuç — CHoCH → OB retest → FVG hedefi olay çalışması (IS ön kapı, 2026-12-06)

> Ön kayıt: `docs/research/2026-12-06-choch-ob-fvg-event-study-spec.md` (`788769b`, koşudan önce push'landı).
> Araç: `tools/choch_ob_event_study.py` (`1116199`; Opus TDD, Fable review onaylı, 53 test).
> Family: `choch-ob-fvg_15m_10sym_IS-2025-06-01_2026-06-08`, k = 4 + kontrol kolu.
> Holdout (2026-06-08 → 2026-12-05) **açılmadı**.

## Karar

**FAMILY KAPANDI** — hiçbir varyant spec §5 ön kapısını geçmedi. Strateji modülü (plan §4 adım 4)
yazılmaz. Spec gereği bu pencerede parametre oynayıp yeniden koşulmaz.

Komut: `python tools/choch_ob_event_study.py run --config configs/config.phase2_1k.yaml
--cache-dir cache/ohlcv --start 2025-06-01 --end 2026-06-08 --out <prefix>`

## Sonuçlar (dolan işlemler, IS)

| Varyant | n | kazanma | brüt R | NET R (0.07) | NET R (0.05) | maker NET R | PF brüt | boot LB (α 0.05/4) | + sembol | Ön kapı |
|---|---|---|---|---|---|---|---|---|---|---|
| A (OB yakın kenar) | 734 | 21 % | −0.038 | −0.397 | −0.342 | −0.311 | 0.95 | −0.202 | 4/10 | FAIL |
| B (OB %50) | 463 | 13 % | −0.109 | −0.662 | −0.577 | −0.537 | 0.87 | −0.382 | 3/10 | FAIL |
| C (A + 4h hizalı) | 327 | 24 % | **+0.140** | −0.224 | −0.169 | −0.131 | 1.18 | −0.130 | 6/10 | FAIL (brüt < 0.25, LB < 0) |
| D (A + TP1 %50/BE) | 734 | 21 % | −0.020 | −0.385 | −0.329 | −0.298 | 0.98 | −0.194 | 4/10 | FAIL |
| Kontrol (SMC'siz, aynı geometri) | — | — | −0.019 | — | — | — | — | — | — | — |

Huni (A): 11 165 CHoCH → 10 683 tekil olay → 2 455 geçerli (displacement) OB → 2 337 hedefli →
734 dolan. 1 270 emir hedefe kaçtı (dolmadan), 331 süresi doldu. Çıkışlar: SL 577, TP 130, TIMEOUT 27.
MFE medyanı 0.93R, hedef ise ≥ 1.8R.

## Okuma (hipotez üretir, karar değildir — bu pencere artık "görüldü")

1. **Sinyalde brüt avantaj yok.** A brüt −0.04R; aynı stop/hedef geometrisiyle 7 gün önce rastgele
   girmek (kontrol) −0.02R. CHoCH + OB retest zamanlaması, rastgele zamanlamadan iyi değil.
2. **Tek tutarlı ayrışma 4h yön hizası:** hizalı +0.14R brüt, karşı −0.19R (A, D ve B'de aynı yön).
   Ama NET'te −0.22R; maliyet çok büyük.
3. **Maliyet yapısal:** 15m OB stopları dar; A'da ortalama maliyet ≈ 0.36R/işlem, işlemlerin %60'ı
   ≥ 0.30R maliyet kovasında. Maker giriş bile NET'i yalnız ~0.09R iyileştiriyor.
4. Likidite süpürmesi etiketi yine negatif (A: sweep −0.17R vs. yok +0.04R) — önceki bulguyla tutarlı.
5. Limit giriş seçilim yanlılığı: hedefe kaçan 1 270 emir (en güçlü hareketler) hiç dolmuyor;
   dolanlar orantısız biçimde OB'yi delip geçenler.

## Bundan sonrası için not

Yeni bir deneme **yeni family + yeni ön kayıt** ister ve bu IS penceresi artık temiz değildir.
Bulgular bir sonraki hipotezi yalnızca yönlendirir: (a) daha yüksek giriş zaman dilimi (stop/maliyet
oranını düşürmek için), (b) 4h yön hizasını zorunlu çekirdek olarak almak. Holdout (son 180 gün) hâlâ
dokunulmamış tek temiz test penceresidir.

## Ham çıktı

`docs/research/outputs/2026-12-06-choch-ob-fvg-is/is.json` (meta + varyant metrikleri + her işlem satırı) ve
`is.md`. Yalnız yerel önbellek yolu `cache/ohlcv` olarak genelleştirildi; başka değişiklik yok.
