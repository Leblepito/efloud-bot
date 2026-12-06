# Ön kayıt — CHoCH → OB retest → FVG hedefi olay çalışması (2026-12-06)

> Durum: **ÖN KAYIT (pre-registration)**. Bu dosya, olay çalışması koşulmadan ÖNCE commit'lenir ve
> push'lanır; koşu sonrası bu dosyadaki tanım/eşik değiştirilmez (değişirse yeni family + yeni ledger
> satırı). Plan ve gerekçe: `docs/research/2026-12-06-next-choch-ob-fvg-plan.md`.
> Ledger: `docs/research/variant_ledger.jsonl` (family aşağıda). Canlı trade mantığı değişmez.

## 0. Family ve pencereler

- **family:** `choch-ob-fvg_15m_10sym_IS-2025-06-01_2026-06-08`
- **Semboller:** `configs/config.phase2_1k.yaml` `engine.smc_v2_symbols` (10 sembol).
- **Veri:** OHLCVCache (`cache/ohlcv`, prefetch ile; 15m giriş, 4h bias). Sonu 2026-12-05.
- **Pre-gate (IS) penceresi:** kırılım barı `[2025-06-01, 2026-06-08)` UTC. Veri `--end 2026-06-08`'de
  KESİLİR (bu tarihten sonraki hiçbir bar okunmaz; o ana kadar kapanmamış işlem `UNRESOLVED` sayılır ve
  metriklere girmez, sayısı raporlanır).
- **Saklı test (holdout):** `[2026-06-08, 2026-12-05]` (180 gün, baseline ile aynı pencere,
  `oos_start 2026-09-06`). Pre-gate'te AÇILMAZ; araç `--end` > 2026-06-08 için `--open-holdout` ister.
  Holdout yalnız pre-gate'i geçen varyant(lar) için, bir kez, `scripts/edge_gate.py` ile açılır.

## 1. Olay tanımı (tüm varyantlar ortak)

Tespitler `engine/smc_v2/luxalgo.py` `analyze()`'dan **salt okunur** (config `engine.luxalgo` parametreleri,
`LuxConfig.from_dict`). `analyze` bar bar nedensel durum makinesidir; tek geçişte koşulur ve her nesne
yalnız bilindiği bardan itibaren kullanılır (kırılım/OB: `brk.idx` kapanışı; FVG: `f.idx + 1` kapanışı;
mitigasyon: `mitigated_idx` ≤ karar barı ise mitige sayılır).

1. **Tetik:** `kind == "CHoCH"` olan her `LuxBreak` (internal ve swing; `internal` etiket olarak
   raporlanır). `t = brk.idx` (kırılım barı). OB = `brk.order_block` (yoksa olay yok).
   Aynı `(direction, ob.idx, ob.top, ob.bot)` tekrarında ilk olay tutulur.
2. **Geçerli OB = displacement:** `(ob.idx, t]` aralığında en az bir bar `|close − open| ≥ 1.0 × ATR14`
   (Wilder/RMA, 15m) **ve** `ob.idx < f.idx ≤ t − 1` olan, kırılım yönünde (`f.bias == brk.direction`)
   en az bir `LuxFVG`. Sağlamayan olay `invalid_ob` sayılır, işlem yok.
3. **Stop:** LONG `SL = ob.bot × (1 − 0.002)`, SHORT `SL = ob.top × (1 + 0.002)` (OB distal ucu ∓ %0.2).
4. **Limit giriş** (`t` kapanışında yerleşir, `t+1`'den itibaren aktif): varyanta göre fiyat `L`
   (§2). Risk `d = |L − SL|`.
5. **Hedef (FVG):** `t` anında bilinen (`f.idx + 1 ≤ t`) ve `t` anında mitige olmamış
   (`f.mitigated_idx < 0` veya `> t`) **her iki yöndeki** FVG'lerden; LONG: `f.bot > L` olanlar `f.bot`
   artan sırada, hedef = ilk `f.bot` ki `f.bot − L ≥ 1.8 × d`; SHORT ayna (`f.top < L`, `f.top` azalan,
   `L − f.top ≥ 1.8 × d`). Hedef = FVG'nin **yakın kenarı**. Yoksa `no_target`, işlem yok.
   (1.8 = config `risk.min_rr`.)
6. **Dolum:** `j ∈ [t+1, t+48]` (48 = config `luxalgo.pullback_timeout_bars`); LONG `low[j] ≤ L`
   (SHORT `high[j] ≥ L`) ilk barda **L fiyatından** dolar (fiyat iyileştirmesi yok). Dolumdan önce
   hedefe dokunulursa (`high[j] ≥ TP` LONG) emir iptal (`ran_away`); aynı barda hem L hem TP
   dokunuşu → iptal (muhafazakâr). 48 bar içinde dolmazsa `expired`.
7. **Çıkış** (intrabar, muhafazakâr): dolum barında yalnız SL kontrol edilir (TP sayılmaz).
   Sonraki barlarda aynı barda SL ve TP → **SL önce**. SL fiyatı = SL, TP fiyatı = TP.
   Dolumdan sonra 192 bar (48 saat) içinde çıkış yoksa `TIMEOUT`: 192. barın kapanışından çıkış,
   maliyet modelinde **SL bacağı** (taker, muhafazakâr).
8. **Eşzamanlılık:** olaylar bağımsız ölçülür (olay çalışması, portföy değil); aynı sembolde üst
   üste binen olaylar ayrı sayılır, üst üste binme oranı raporlanır.

## 2. Varyantlar (k = 4, hepsi önceden kayıtlı)

| id | Giriş `L` | Çıkış | Filtre |
|---|---|---|---|
| **A (ana)** | OB yakın kenarı (LONG `ob.top`, SHORT `ob.bot`) | tek hedef %100 | — |
| **B** | OB orta noktası `(ob.top + ob.bot) / 2` | tek hedef %100 | — |
| **C** | A ile aynı | tek hedef %100 | yalnız 4h ile hizalı CHoCH |
| **D** | A ile aynı | TP1 = hedef %50, stop → BE (dolan giriş); TP2 = TP1'in ötesindeki sonraki uygun FVG yakın kenarı (yoksa %100 TP1) | — |

- **4h hizası (C ve etiket):** 4h veride `analyze` (aynı LuxConfig); 4h kapanışı ≤ 15m kırılım barı
  kapanışı olan son **swing** (`internal == False`) kırılımın yönü. LONG hizalı ⇔ BULL.
- **D, TP1 barı:** TP1 barı BE seviyesine de değiyorsa kalan %50 BE'den çıkar (muhafazakâr).

## 3. Kontrol kolu (SMC'siz, aynı geometri)

Her dolan A işlemi için: aynı sembol, aynı yön, dolum barından **672 bar (7 gün) önceki** barın
kapanışında market giriş `C`; `SL = C ∓ C·(d/L)`, `TP = C ± m·C·(d/L)` (`m` = A işleminin hedef R'si);
aynı 192 bar ve intrabar kuralları (giriş barından sonraki bardan itibaren). Veri başlangıcından önceye
düşerse atlanır (sayısı raporlanır).

## 4. Maliyet ve R

- **R** = `backtest/costs.py` `trade_net_r` (tek R tanımı). **Brüt R** = sıfır maliyet modeliyle aynı
  fonksiyon. **NET R** = config `backtest:` bloğu (0.07 %/bacak, funding 0.01 %/8h, slip 0.02/0.10/0.05)
  — limit giriş de taker + giriş kayması öder (muhafazakâr). Ek olarak 0.05 % komisyonla NET.
- **Maker duyarlılığı (yalnız rapor):** giriş kayması 0 ve giriş bacağı komisyonu 0.02 %:
  `trade_net_r` (giriş slip = 0) + `(0.07 − 0.02)/100 × fill / |fill − SL|`.

## 5. Ön kapı (pre-gate) — her varyant için, yalnız IS penceresi

Bir varyant **PASS** ⇔ aşağıdakilerin **hepsi**:

1. Dolan işlemlerin ortalama **brüt R ≥ +0.25**;
2. dolan işlem sayısı **n ≥ 200** (UNRESOLVED hariç);
3. **≥ 6 / 10** sembolde brüt ortalama R > 0;
4. varyantın brüt ortalaması **kontrol kolunun brüt ortalamasından büyük**;
5. gün-kümeli bootstrap (`scripts/edge_gate.py` `day_bootstrap_lb`, giriş günü kümeleri, sabit seed)
   ile brüt ortalama R'nin tek yönlü alt sınırı, seviye **α = 0.05 / 4**'te **> 0**.

Hiçbir varyant PASS değilse family **kapatılır**, rapor yazılır, strateji kodu yazılmaz.
PASS olan(lar) için sonraki adım: plan §4 adım 4 (gölge modül, default OFF) → holdout'ta
`edge_gate.py` (spec `variants_tried: 4`, bu ledger).

## 6. Raporlanan etiket kırılımları (filtre DEĞİL, yalnız bilgi)

`internal` / swing; 4h hizalı / karşı; likidite süpürmesi (LONG: `ob.bot` < `ob.idx`'ten önce
onaylanmış (`pivot_idx + swing_length ≤ ob.idx`) son swing-low pivot fiyatı; SHORT ayna); seans
(dolum saati UTC: Asya 00–07, Londra 07–12, NY 12–20, geç 20–24); maliyet bütçesi kovası
(tahmini gidiş-dönüş maliyet / risk: < 0.10, 0.10–0.15, 0.15–0.30, ≥ 0.30 R). MFE / MAE (R)
dağılımı (p25/p50/p75/p90). Olay hunisi: CHoCH → geçerli OB → hedefli → dolan → çıkış nedenleri.

## 7. Plandan sapmalar (gerekçeli)

- Plan öneri 4'teki "maliyet / stop > 0.15R ise alma" kuralı filtre yerine **rapor kovası** yapıldı:
  ön kapı brüt R üzerindendir ve k = 4 bütçesi doluydu; kova sonucu ayrı görülür.
- Premium/discount filtresi ve zorunlu sweep varyantı **koşulmuyor** (k bütçesi; ikisi önceden
  NET negatif ölçüldü). Sweep yalnız etiket.
