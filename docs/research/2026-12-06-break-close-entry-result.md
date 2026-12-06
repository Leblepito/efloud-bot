# Sonuç — kırılım kapanışında giriş → FVG hedefi (IS ön kapı, 2026-12-06)

> Ön kayıt: `docs/research/2026-12-06-break-close-entry-spec.md` (`e56bac8`, koşudan önce push'landı).
> Araç: `tools/break_close_event_study.py` (`3147a5b`; Opus TDD, Fable review onaylı, bağımsız
> brute-force yeniden simülasyonda 0 uyuşmazlık). Family: `break-close-ob-fvg_1h-4h_10sym_IS-2021-03-01_2023-08-31`, k = 3.
> Pencere: 2021-03-01 → 2023-08-31 (hiçbir önceki koşuda okunmadı). Holdout **açılmadı**.
> Ham çıktı: `docs/research/outputs/2026-12-06-break-close-is/`.

## Karar (spec §5'e göre önceden bağlanmış)

**FAMILY KAPANDI** — hiçbir varyant ön kapıyı geçmedi; strateji kodu yazılmaz, holdout açılmaz.

| Varyant | n | kazanma | brüt R | NET R (0.07) | NET R (0.05) | PF brüt | boot LB (α 0.05/3) | + sembol | kendi kontrolü brüt R |
|---|---|---|---|---|---|---|---|---|---|
| F1 4h-hizalı, FVG ≥ 1.8R | 509 | 37 % | −0.052 | −0.102 | −0.097 | 0.91 | −0.210 | 2/10 | +0.151 (*) |
| F2 filtresiz, FVG ≥ 1.8R | 1 256 | 36 % | −0.027 | −0.078 | −0.072 | 0.95 | −0.145 | 4/10 | −0.027 |
| F3 4h-hizalı, sabit 2R | 681 | 41 % | +0.020 | −0.025 | −0.020 | 1.04 | −0.111 | 7/10 | +0.239 (*) |

Huni: 12 801 kırılım → 12 247 tekil olay → 1 455 geçerli (displacement) OB → F1 509 / F2 1 256 / F3 681 işlem.

## Okuma

1. **Ters seçilim kalktı, avantaj gelmedi.** Kırılım kapanışında girişte kazanma oranı %36–41'e çıktı
   (OB limit girişte %14–24 idi) ve maliyet düştü (NET − brüt ≈ 0.05R; geniş stop). Ama brüt R ≈ 0:
   −0.05 / −0.03 / +0.02. Kırılım anında girmek de, OB'ye dönüşü beklemek de piyasaya karşı avantaj vermiyor.
2. **4h hizası yine bir şey katmadı** (F1 −0.05 vs. F2 −0.03; F2 içinde hizalı −0.05, karşı −0.01).
3. **(*) Kontrol kolu tasarım hatası — hizalı varyantlarda yukarı yanlı.** Kontrol, yönünü işlemden
   alır; hizalı varyantlarda bu yön **672 bar (28 gün) SONRAKİ** 4h trendidir. "28 gün sonra 4h trendi
   yukarı" bilgisi aradaki fiyatın yükseldiğini büyük olasılıkla ima eder → kontrol geleceğe bakar.
   Kanıt: yön filtresi olmayan F2'nin kontrolü −0.03R iken hizalı F1/F3 kontrolleri +0.15/+0.24R
   (önceki family 2'de de E2/E3 kontrolleri +0.21/+0.46R). Bu kontroller **bir trend avantajı değildir**
   ve strateji gerekçesi olarak kullanılmamalıdır. Karar etkilenmez: F1 ve F3 kriter 1 (brüt ≥ 0.25) ve
   kriter 5 (bootstrap LB > 0) ile kontrolden bağımsız olarak kaldı. Sonraki ön kayıtlarda kontrol kolu
   yönü giriş anında bilinen bilgiden (ör. kontrol anındaki 4h yönü) alınmalı.

## Üç family'nin toplamı (2026-12-06)

| Family | Pencere | Giriş | En iyi varyant brüt R | Sonuç |
|---|---|---|---|---|
| 15m CHoCH → OB limit | 2025-06 → 2026-06 | OB'ye limit | +0.14 (4h-hizalı) | KAPANDI |
| 1h/4h hizalı → OB limit | 2023-09 → 2025-05 | OB'ye limit | −0.06 | KAPANDI |
| 1h/4h kırılım kapanışı | 2021-03 → 2023-08 | market, kırılım kapanışı | +0.02 | KAPANDI |

Üç bağımsız pencere (2021–2026), üç zaman dilimi, iki giriş mekanizması, 10 varyant: LuxAlgo
CHoCH/BOS + OB + FVG yapısı bu 10 sembolde **maliyet öncesi bile** avantaj göstermiyor. Canlı V1 yeni
girişleri durdurulmuş kalmalı (ADR-0012). Holdout (2026-06-08 → 2026-12-05) hâlâ hiç açılmadı.
