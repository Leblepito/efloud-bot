# Sonuç — 15m "4h fitil" reçetesinin 2021–2022 tekrarı: **FAIL**

Kural: `2026-12-24-wick-4h-replication-spec.md` (koşudan önce `9533e9b`, veri düzeltmesi `46750c6`). Ham çıktı:
`outputs/2026-12-24-wick-4h/result.json`. Tek koşu, k = 1.

| | Değer |
|---|---|
| İşlem | 120 (güç hesabındaki varsayım ≈ 105) |
| Brüt ort. | −0.019 R |
| **NET ort.** | **−0.099 R** (haftalık blok %95 alt sınır −0.262) |
| En iyi 2 sembol hariç | −0.173 R |
| 2021 / 2022 | +0.010 R (n=70) / −0.253 R (n=50) |
| u2Algo-Trade'in daha ucuz maliyet modeliyle | −0.046 R |

**Okuma:** 2023–2025 search'teki +0.260 R tekrarlanmadı. Zarar yalnız maliyetten değil; maliyet öncesi de avantaj yok.
Örneklem küçük bir pozitif etkiyi dışlamaz, ama geçme koşulu tutmadı. Reçete kapanır, parametresi değiştirilip aynı pencerede yeniden denenmez.

**Mevsim (yalnız rapor):** Q3 +0.035 R, Q4 −0.080 R; belgedeki beklentinin tersi (çeyrek başına ≈ 30 işlem, sonuç değil).
Q3 0.3x / Q4 1.5x çarpanı birim risk başına NET'i −0.099 R'den −0.118 R'ye düşürürdü.
