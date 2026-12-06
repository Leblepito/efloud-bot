# Sonraki iş — CHoCH → OB retest girişi, FVG hedefi (plan + öneriler, 2026-12-06)

> Durum: PLAN (kod yok). Önceki adım: backtest düzeltme serisi master'da (#356, #366, #367, #359–#365, `459487d`);
> düzeltilmiş baseline NO-GO (`collab/outputs/claude-code/2026-12-06-baseline-after-backtest-fixes.md`).
> Canlı V1 yeni girişleri durdurulmuş kalır (ADR-0012). Her canlı emir yolu değişikliği: ADR-0003 + risk-ops + operatör onayı.

## 1. Operatörün istediği setup (2026-12-06)

1. **Tetik:** CHoCH kırılımı.
2. **Giriş:** kırılımı yapan Order Block bölgesine **geri çekilmede** işleme gir.
3. **Hedef (TP):** FVG bölgesi.
4. **Stop:** giriş yapılan OB'nin dip (LONG) / tepe (SHORT) noktasının **biraz ötesi**; stop emri borsaya iletilir.

## 2. Dürüst bağlam — bunun ne kadarı daha önce ölçüldü

| Parça | Daha önce ölçülen en yakın varyant | Sonuç |
|---|---|---|
| CHoCH/BOS → kırılımın OB'si, engulfing teyidi, market giriş | Canlı LuxAlgo modu | NET −0.35R (41 g), düzeltilmiş baseline OOS NET −0.58R, brüt −0.23R (180 g) |
| Mitige-OB / breaker retest + engulfing | R2, 180 g, n=974 | brüt −0.20R, NET −0.34R |
| SL = OB dış fitili ∓ %0.2 | FVG modeli varyant B, 180 g, n=588 | brüt −0.005R, NET −0.20R |
| OB'ye teyitsiz limit dokunuş | T-09 karşı-olgusal, n=407 (60 g, eski maliyet) | NET −0.04R, PF 0.95 — ölçülenlerin en iyisi |
| **Hedef = FVG** | **ölçülmedi** | — |

Kaynaklar: `docs/STRATEGY_INTENT.md`, `docs/research/2026-11-14-fvg-offline-gate.md`,
`collab/outputs/claude-code/2026-11-04-lux-gate-counterfactual.md`.
Sonuç: yeni olan iki şey **FVG hedefi** ve **OB'de teyitsiz limit giriş** (maker → daha düşük maliyet).
Beklenti düşük tutulmalı; önce brüt edge var mı, ucuz yoldan ölçülür.

## 3. Önerilerim (Claude) — price action

Sıra önemlidir: önce **olay çalışması** (event study), sonra strateji kodu.

1. **Önce olay çalışması, sonra strateji.** CHoCH + OB retest olaylarını tespit et; her olay için ileriye dönük
   MFE/MAE'yi R cinsinden (R = giriş − stop mesafesi) ve "önce FVG hedefi mi, önce stop mu" sırasını ölç.
   Çıkış kuralı tasarlamadan önce sinyalde brüt avantaj olup olmadığını gösterir. **Ön kapı: brüt ortalama
   R ≥ +0.25** (maliyet bugün ~0.2–0.4R/işlem). Geçmezse strateji kodlanmaz.
2. **Geçerli OB tanımı = displacement.** OB yalnız kırılımı güçlü bir hareketle (gövde ≥ k·ATR) yapmış ve arkasında
   FVG bırakmışsa geçerli say. Zayıf kırılımların OB'leri gürültü.
3. **OB'ye limit (maker) giriş, teyit yok.** Giriş fiyatı OB'nin yakın kenarı (LONG: OB üstü, SHORT: OB altı) veya
   OB'nin %50'si (mean threshold). Maker komisyon + sıfır giriş kayması → maliyet/R belirgin düşer. Dolmayan emir
   timeout (ör. 48 bar) veya fiyat hedefe kaçarsa iptal.
4. **Stop: OB distal ucu ∓ tampon.** Tampon = %0.2 (operatörün 11-08 ifadesi; ATR'siz). Ek kural: tampon, o sembolün
   tipik spread + SL kaymasından küçük olmamalı. **Maliyet bütçesi:** tahmini gidiş-dönüş maliyet / stop mesafesi
   > 0.15R ise setup alınmaz (çok dar stoplar yapısal olarak kârsız, audit L15).
5. **Hedef = FVG — tanım net olmalı.** Varsayılan: işlem yönünde, girişin ötesindeki **en yakın doldurulmamış
   (mitige olmamış) FVG'nin yakın kenarı**; R:R ≥ `risk.min_rr` değilse sonraki FVG; hiçbiri yoksa işlem yok.
   Tek hedef (TP1/BE yok) ana varyant; TP1 %50 + BE ikincil varyant.
6. **HTF yön filtresi:** yalnız 4h yapı yönünde CHoCH (karşı-trend CHoCH'lar ayrı ölçülür, karıştırılmaz).
   Premium/discount: LONG yalnız 4h dalganın discount yarısında, SHORT premium yarısında (ölçülecek; koruyuculuğu
   kanıtsız).
7. **Likidite süpürmesi etiketi:** CHoCH'tan önce eşit dip/tepe veya swing likiditesi süpürüldü mü — zorunlu değil,
   **etiket** olarak kaydedilip ayrıca raporlanır (zorunlu-sweep varyantları önceden NET negatifti).
8. **Seans etiketi:** Londra/New York açılış pencereleri vs Asya — etiket olarak ölç, filtre yapma (önce veri).
9. **Kontrol kolu:** aynı harness'te basit bir SMC-dışı kontrol (ör. 4h trend yönünde rastgele/zaman-tabanlı giriş,
   aynı stop/hedef geometrisi). SMC sinyali kontrolü yenemiyorsa edge sinyalden değil geometriden gelir.
10. **Varyant disiplini:** hepsi koşulmadan önce spec'e yazılır (`scripts/edge_gate.py` spec +
    `docs/research/variant_ledger.jsonl`); k ≤ 4 varyant. Sonuca bakıp parametre oynanmaz; test dönemi bir kez açılır.

## 4. Sonraki iş — adımlar (compact sonrası buradan devam)

1. **Spec'i önceden kaydet** (koşudan önce commit): family, `oos_start`, varyantlar (ana: tek FVG hedefi, %0.2
   tampon, limit OB yakın kenarı; ikincil: TP1 %50+BE; ikincil: OB %50 giriş; kontrol kolu), ön kapı brüt ≥ +0.25R.
2. **Olay çalışması aracı** `tools/choch_ob_event_study.py` (+ test): `engine/smc_v2` tespitlerini **salt okur**
   (CHoCH, OB, FVG — `engine/smc_v2/luxalgo.py`'yi değiştirmez), limit dolumu bar bar, stop/hedef sırasını
   intrabar kuralıyla (SL-önce muhafazakâr) çözer, kanonik maliyeti `backtest/costs.py`'den alır. Veri: mevcut
   cache (`C:/tmp/wt-btfix/cache/ohlcv`, 570 gün, 10 sembol). Çıktı: brüt/NET R, MFE/MAE dağılımı, etiket kırılımları.
3. **Ön kapı kararı.** Brüt < +0.25R → aile kapatılır, rapor yazılır. Geçerse:
4. **Strateji modülü** `engine/smc_v2/choch_ob_fvg.py` — yeni dosya, **default OFF**, önce gölge (emir yok);
   backtest entegrasyonu backtest tarafından; ardından `edge_gate.py` ile ADR-0011 kapısı (0.05 ve 0.07 komisyon).
5. **Forward gölge** ≥ 30 kapanış, sonra canlı emir yolu ayrı PR: ADR-0003 + `efloud-risk-ops-reviewer` +
   operatör onayı. Stop emri borsaya `STOP_MARKET` olarak iletilir (mevcut guard'lar değişmez).

Orkestrasyon: Fable 5.2 orkestratör (spec + review), Opus worker (TDD uygulama), graphify ile etki analizi,
gstack `investigate`/`review`/`plan-eng-review` yöntemleri — önceki serideki gibi.

## 5. Operatörün netleştirebileceği (varsayılanlar yukarıda seçildi)

- "Hedef FVG": girişin ötesindeki en yakın doldurulmamış FVG mi (varsayılan), yoksa belirli bir zaman dilimindeki
  (ör. 4h) FVG mi?
- "Biraz uzak": %0.2 (varsayılan, 11-08 ifadesi) mı, başka bir değer mi?
- Giriş zaman dilimi 15m + bias 4h (varsayılan, K2) mı?
