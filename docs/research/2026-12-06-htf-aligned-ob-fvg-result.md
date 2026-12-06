# Sonuç — 1h giriş / 4h yön: hizalı kırılım → OB retest → FVG (IS ön kapı, 2026-12-06)

> Ön kayıt: `docs/research/2026-12-06-htf-aligned-ob-fvg-spec.md` (`de3ed88`, koşudan önce push'landı).
> Araç: `tools/htf_aligned_event_study.py` (`3c32b9f`; Opus TDD, Fable review onaylı, 26 + 53 test).
> Family: `htf-aligned-ob-fvg_1h-4h_10sym_IS-2023-09-01_2025-05-14`, k = 3, her varyantın kendi kontrolü.
> Pencere: 2023-09-01 → 2025-05-14 (önceki family'nin hiç okumadığı dönem). Holdout **açılmadı**.
> Ham çıktı: `docs/research/outputs/2026-12-06-htf-aligned-ob-fvg-is/`.

## Karar

**FAMILY KAPANDI** — hiçbir varyant spec §5 ön kapısını geçmedi.

| Varyant | n | kazanma | brüt R | NET R (0.07) | maker NET R | PF brüt | boot LB (α 0.05/3) | + sembol | kendi kontrolü brüt R |
|---|---|---|---|---|---|---|---|---|---|
| E1 hizalı CHoCH | 121 | 19 % | −0.075 | −0.274 | −0.227 | 0.91 | −0.448 | 4/10 | +0.036 |
| E2 hizalı CHoCH + BOS | 233 | 17 % | −0.056 | −0.257 | −0.210 | 0.93 | −0.375 | 3/10 | +0.213 |
| E3 E2 + maliyet ≤ 0.15R | 86 | 14 % | −0.272 | −0.388 | −0.362 | 0.68 | −0.679 | 1/10 | +0.457 |

Huni (E2): 8 512 kırılım → 8 127 tekil olay → 2 010 geçerli OB → 1 046 hizasız (atıldı) → 810 hedefli →
234 dolan; 481 emir dolmadan hedefe kaçtı.

## Okuma

1. **İlk family'nin tek olumlu gözlemi tekrarlamadı.** 15m'de 4h-hizalı CHoCH brüt +0.14R idi; temiz
   pencerede 1h'te hizalı CHoCH brüt −0.08R. O gözlem şans/rejim kaynaklıydı.
2. **Sinyal, kontrolün gerisinde (her üç varyantta).** Aynı yön, aynı % stop ve aynı hedef R'si ile
   rastgele bir zamanda (672 bar önce) girmek daha iyi sonuç verdi. OB retest'inde limit giriş
   **ters seçilim** üretiyor: güçlü hareketler OB'ye dönmeden hedefe kaçıyor (dolmuyor), dolanlar
   orantısız biçimde OB'yi delip stop oluyor (kazanma %14–19, MFE medyanı ~0.8R, hedef ≥ 1.8R).
3. **Daha yüksek zaman dilimi maliyeti düşürdü ama brüt avantaj yaratmadı.** Ortalama maliyet ≈ 0.20R
   (15m'de ≈ 0.36R). Maliyet filtresi (E3) dar stopları değil geniş stopları bırakıyor ve sonuç daha kötü.
4. İki family, iki pencere, iki zaman dilimi, 7 varyant: **CHoCH/BOS → OB retest → FVG hedefi** yapısında
   brüt avantaj yok. Bu, önceki SMC ölçümleriyle (canlı LuxAlgo, R2, FVG modeli) tutarlı.

## Bundan sonrası için not

Aynı aileyi (OB retest girişli SMC) başka parametrelerle denemek artık "veri kazıma" olur. Holdout hâlâ
temiz. Bir sonraki hipotez **farklı bir giriş mekanizması** olmalı (ters seçilimi olmayan: ör. kırılım
anında / kapanışta giriş, ya da SMC dışı) ve yine önce ön kayıt + ucuz olay çalışmasıyla ölçülmeli.
