# Runbook — NET-cost backtest kapısı (ADR-0011 offline adımı)

> **Ne zaman:** setup / edge / scoring / kapı değeri değişikliği canlıya önerilmeden önce. Sonuç
> `docs/adr/0011-edge-go-criteria.md` kriterine göre raporlanır; kapı geçilmeden canlı emir yolu açılmaz.
> **Araç:** `python -m backtest.cli` (`backtest/cli.py`). Canlı trade mantığını (`SafeOrchestrator.run_cycle`) bar bar
> koşar; çıkışlar borsadaki gibidir (TP1 %50 → BE → TP2).

## 1. Ön koşullar

1. **Temiz git ağacı.** Her koşu `provenance.json` yazar (`git_sha`, `git_dirty`; `backtest/reproducibility.py:29-56`).
   `grid` kirli ağaçta reddeder (`backtest/cli.py: cmd_grid`); `single` / `portfolio` koşar ama `git_dirty: true`
   işaretler (`provenance.json` ve `result.json` → `provenance.git.dirty`) — kirli ağaçtan çıkan sonuç kapı kanıtı
   sayılmaz. CLI'da ayrı bir "kapı modu" bayrağı yoktur; bu kural rapor kontrolüyle uygulanır (`git.dirty: false`
   olmayan `result.json` kapıya girmez).
2. **Config.** Canlı mid profil: `configs/config.phase2_1k.yaml`. Varyant için config'in bir kopyası veya `grid`
   spec'i kullanılır; canlı config dosyası değiştirilmez. **v2 tuzağı (bt-10, audit 2026-12-05 L12):**
   `engine.smc_version: v2` iken `engine.smc_v2_shadow` açıkça `false` değilse ya da koşulan bir sembol
   `engine.smc_v2_symbols` listesinde açıkça yoksa (`'*'` sayılmaz) canlı o sembolde v1 girişi açar; CLI
   (`single` / `portfolio` / her `grid` config'i) bu durumda veri yüklemeden önce hata verir
   (`backtest/cli.py: _require_live_v2_path`). `smc_version: v1` bilinçli seçimdir, denetlenmez.
3. **Maliyet bloğu.** Config'te `backtest:` bloğu olmalı (`commission_pct`, `funding_pct_per_8h`; isteğe bağlı
   `entry_slip_pct` / `sl_slip_pct` / `exit_slip_pct`). bt-06'dan beri **blok (ya da iki oranın biri) yoksa
   `run_backtest` hata verir** (`backtest/engine.py: _resolve_cost_rates`), brüt koşmaz; bilinçli brüt koşu
   yalnız `commission_pct=0.0, funding_pct_per_8h=0.0` açıkça verilerek yapılır. Slipaj bloktan okunur
   (`backtest/slippage.py: slippage_from_config`; olmayan anahtar `SlippageConfig` varsayılanı). Kalibrasyon:
   `docs/research/2026-12-05-live-fill-calibration.md`. `configs/config.testnet.yaml` ve
   `configs/config.aggressive_v1.yaml` bu bloğu içermez → backtest'te hata verir, kapı için kullanılmaz.
   Bakiye: `--balance` verilmezse config'in `safety.starting_balance` değeri (canlı hesap büyüklüğü) kullanılır.
4. **Veri.** `python -m scripts.prefetch_data --config <config> --symbols <S1,S2,…> --days <N>`
   (`scripts/prefetch_data.py:43-65`). CLI her TF için periyot başlangıcından önce `timeframes.kline_limit` bar geçmişi
   yükler (`backtest/cli.py:22-30`, `:81-83`; mid'de `configs/config.phase2_1k.yaml:252`); bu geçmiş cache'te yoksa
   HTF LuxAlgo trendi oluşmaz ve v2 işlem açmaz. Bu yüzden `--days` ≥ periyot + `kline_limit` × HTF bar süresi
   (mid: 750 × 12h = 375 gün). Prefetch zaten cache'te olan sembol/TF çiftini **atlar** (`scripts/prefetch_data.py:83-88`).

## 2. Sabit pencere ucu

Her koşu komutu `--end` (UTC; saat dilimsiz değer UTC sayılır, ör. `2026-11-20` veya `2026-11-20T00:00`) alır;
pencere `[end − period-days, end]`'dir (`backtest/cli.py: _end_ms`, `_window`). Yalnız `end`'e kadar **kapanmış**
barlar yüklenir, yani cache sonradan tazelense de aynı `--end` aynı veriyi verir. `--end` verilmezse uç duvar
saatidir (eski davranış); kapı koşusunda `--end` **zorunlu kabul edilir** ve bütün kollar aynı `--end` ile koşulur.
Cache `--end`'e kadar uzanmıyorsa `STALE CACHE` uyarısı basılır (koşu durmaz); bu durumda gerçek uç
`result.json` → `provenance.data.<sembol>.<tf>.max_ts`'dir ve rapor bunu yazar.

`result.json` deterministik bir `provenance` bloğu taşır (`backtest/reproducibility.py: run_manifest`; bt-07,
audit 2026-12-05 M11): `window` (start/end/period_days), `config` (yol + sha256), `data` (sembol/TF başına motora
verilen çerçevenin ilk/son barı, satır sayısı, sha256), `costs` (komisyon, funding, slipaj), `git` (kodun
repo'sunun sha/dirty'si; cwd değil) ve CLI `args`. Aynı kod + config + cache içeriği + `--end` → bayt-bayt aynı
`result.json` (işlem `id`'si sıralı `bt-00001…`, `opened_at`/`closed_at` sim zamanı). Duvar saati / host / pip
kaydı `provenance.json`'da kalır. `grid` aynı bloğu koşu başına bir `manifest.json`'a yazar (config = `base`,
veri = base config'in TF'leri; `grid` dosyasının sha256'sı ek `grid` alanında; `costs` yok — config başına
değişebilir, her sonuç satırı kendi `commission_pct` / `slippage`'ını taşır). `compare` bloğu
`comparison.json`'da `provenance` olarak taşır. Kanıt: `tests/backtest/test_reproducibility.py`.

Simülasyon saati (bt-07 / L5): `run_cycle`'a `now` olarak karar barının **kapanışı** verilir (canlı, mum kapandıktan
~2 sn sonra koşar); `run_cycle` içinde açılan pozisyonun `sim_opened_at`'i de bu kapanıştır. Backtest rejim
modelini repo'daki `state/regime_model_weights.json`'a yazmaz ve ondan okumaz; koşunun geçici state dizinini
kullanır (bt-07 / L4).

## 3. Koşu

```bash
# Sembol başına ayrı koşu (hızlı; semboller arası guard'ları modellemez); her biri ayrı süreç
python -m backtest.cli single --symbol BTC/USDT --period-days 180 --end <YYYY-MM-DD> \
  --config configs/config.phase2_1k.yaml --balance <bakiye>
# Portföy koşusu (bt-03'ten beri kapıda geçerli; canlının semboller arası guard'larını modeller)
python -m backtest.cli portfolio --symbols BTC/USDT,ETH/USDT,… --period-days 180 --end <YYYY-MM-DD> \
  --config configs/config.phase2_1k.yaml --balance <bakiye>
# Parametre taraması (seri; varsayılan --workers 1)
python -m backtest.cli grid --grid <grid.yaml> --symbols BTC/USDT,… --period-days 180 --end <YYYY-MM-DD>
```

- **`single` mı `portfolio` mu:** bt-03'ten (audit 2026-12-05 H2) beri `portfolio` her sembolü zaman damgasıyla
  dilimler, yani kapı koşusu olarak geçerlidir ve canlıya en yakın koldur: `max_open_positions`, exposure tavanı ve
  breaker bütün sembollerin pozisyonlarını birlikte görür. `single` bunları sembol başına ayrı görür (hızlıdır ama
  semboller arası reddi modellemez; raporda bu yazılır). `portfolio` seri koşar ve uzun pencerede yavaştır;
  `single` her sembol için ayrı bir süreçte (ayrı terminal / arka plan işi) başlatılır. Kapı scripti bir kolda aynı
  sembolü iki dosyada reddeder (§6), yani bir kol ya tek `portfolio` dosyası ya da sembol başına `single`
  dosyalarıdır. `grid` çok-süreçli yolu Windows/py3.14'te askıda kalır; varsayılan bu yüzden seri — `--workers N`
  Windows'ta açılmaz.
- **`grid` keşiftir, kapı değildir (audit 2026-12-05 L13):** `ranking.json` en az n ve OOS olmadan `sharpe_like`
  ile sıralar (az işlemli şansı öne çıkarır); devam (resume) yolu CLI'dan ulaşılamaz ve hata sonuçlarını tamamlanmış
  sayar (`backtest/grid.py` işaretli). Seçilen varyant §6 kapısından ayrıca geçer ve defterde sayılır.
  `backtest/montecarlo.py` kullanılmıyor, testsiz (işaretli); kapıda yeri yok.
- **Laptop uyku modu:** Windows Modern Standby uzun arka plan işlerini dondurur. Uzun koşu öncesi, operatör onayıyla
  `powercfg /change standby-timeout-ac 0` + kapak açık; koşu bitince eski değere dönülür.
- **`--balance`:** varsayılan config `safety.starting_balance` (`backtest/cli.py:136-148`,
  `configs/config.phase2_1k.yaml:378`; bt-06). Exposure tavanı bakiyeyle ölçeklenir
  (`engine/safety/position_guard.py:289-300`); başka bir bakiye (ör. o günkü) verilirse raporda yazılır.
- **`compare` alt komutu** v1 ↔ v2 karşılaştırmasıdır, kendi kapı seti var (`backtest/comparison.py:26-32`); ADR-0011
  kapısı için kullanılmaz.
- **Çıkış kodu:** döngülerin > %1'i hata verdiyse koşu `exit 3` ile düşer (`backtest/cli.py:69-78`); sonuç geçersizdir.

Çıktı: `reports/backtests/<tarih>_<sembol>_<N>d_<id>/result.json` + `provenance.json`; `grid`:
`reports/backtests/grid_<tarih>_<id>/manifest.json` + `ranking.json` + `configs/` (`reports/` gitignore'da;
rapor özeti PR'a `collab/outputs/<model>/` altında girer). Grid raporunda §5'teki `provenance.*` alanları
`manifest.json`'dan okunur.

## 4. Metrikler

- `result.json`: `profit_factor`, `total_trades`, `commission_pct`, `total_commission`, `funding_pct_per_8h`,
  `total_funding` (`backtest/engine.py:450-468`; `backtest/metrics.py:109-140`). `commission_pct > 0` iken işlem `pnl`'i ve PF NET'tir
  (`backtest/metrics.py:43-73`).
- **Bakiye = defter (audit 2026-12-05 H1/L2):** `final_balance == initial_balance + sum(trade pnl)`; `run_cycle`
  içindeki çıkışlar da bakiyeye yazılır. Veri sonunda açık kalan pozisyon son kapanıştan SL-bacağı slipajıyla
  `exit_reason: END_OF_DATA` olarak kapatılır; sayısı `end_of_data_exits`. Organik çıkışları ölçerken bu trade'ler
  ayrıca raporlanır (kanıt: `tests/backtest/test_balance_ledger.py`).
- **Tek çıkış otoritesi (audit 2026-12-05 M1/M3/L1):** fiyat çıkışlarını (SL/TP1/TP2) yalnız intrabar tarama
  (`backtest/intrabar.py:resolve_exits`) verir; TP1 ve TP2'yi aynı barda geçen bar ikisini de o barda doldurur
  (SL de dokunduysa yalnız SL). **Modelleme varsayımı (iyimser sapma):** canlıda reconcile her
  `operation.check_interval_sec` = 30 sn'de koşar (`configs/config.phase2_1k.yaml:314`; `backend/bot_runner.py`
  `_run_loop` → `OrderManager.reconcile` → `_move_sl_to_breakeven`, `exchange/__init__.py:2109`), yani break-even
  stop TP1 barının İÇİNDE bekliyor olabilir. TP1'i dolduran, girişe geri dönüp sonra TP2'ye ulaşan bar canlıda
  kalanı break-even'da kapatır; backtest TP2'yi doldurur. OHLC ikisinin sırasını veremez: orijinal stop'a
  dokunmadan TP1+TP2'yi geçen barda TP2'nin break-even'a dönüşten ÖNCE dolduğu varsayılır; barın low'u (LONG) /
  high'ı (SHORT) giriş seviyesine ulaştığında bu küçük bir iyimser sapmadır (kanıt:
  `test_tp1_and_tp2_bar_dipping_to_entry_assumes_tp2_before_break_even`). `run_cycle` STEP 5 `on_tick` bar-kapanışı çıkışları ve WEAKNESS kısmileri backtest'te
  kapalıdır: canlıda bunların borsa emri yoktur, WEAKNESS cooldown'u duvar saatine bağlıydı (kanıt:
  `tests/backtest/test_exit_authority.py`).
- **Portföy zaman hizası (audit 2026-12-05 H2/L9):** `portfolio` / `grid` her sembolün entry TF'ini zaman damgasıyla
  dilimler; saat, bütün sembollerin entry zaman damgalarının birleşimidir. O anda barı olmayan sembol (geç listeleme,
  eksik bar) o cycle'ı atlar; çıkış taraması, max-hold ve funding süresi zaman damgasıyla hesaplanır. Cache periyot
  başlangıcından önce `kline_limit` bar (1d: 100) tutmuyorsa CLI `Shallow cache` hatasıyla durur; sembol/TF
  silinip `--days` büyütülerek yeniden prefetch edilir (kanıt: `tests/backtest/test_portfolio_alignment.py`).
- **v2 giriş dolumu (audit 2026-12-05 M2):** v2 girişi karar barının kapanışından dolar (canlı market emrinin
  vekili; ardından giriş slippage'ı), sinyal girişinden değil (`confirm_last_bar_only: false` iken bu birkaç bar
  eski bir engulfing kapanışı olabilir). SL/TP/boyut canlıdaki gibi sinyal girişinden hesaplanır. Canlı
  `OrderManager` kuralı aynen uygulanır: kapanış sinyal girişinden `safety.max_entry_drift_pct`'ten fazla saptıysa
  ya da TP1'i geçtiyse giriş reddedilir; sayı sonuçta `entry_drift_rejects`. Onay mantığı değişmedi; v1 yolu
  değişmedi (kanıt: `tests/backtest/test_entry_fill.py`).
- **NET R / işlem:** `pnl / (|entry − sl| × size)`; `entry` slipajlı dolum, `sl` ilk stop'tur
  (`backtest/metrics.py: net_r`). `result.json` `mean_net_R` = R'si tanımlı işlemlerin ortalaması (bt-08 / M12).
- **IS / OOS:** CLI bölmez; bölmeyi kapı scripti yapar (§6): **giriş zamanına** (`sim_opened_at`) göre, sonuçlara
  bakmadan önce spec'e yazılmış bir **tarihte** (oran değil).

## 5. Rapor (zorunlu satırlar)

```text
Pencere: <provenance.window.start> → <provenance.window.end> (--end; UTC)   git SHA: <provenance.git.sha> (dirty: false)
Config sha256: <provenance.config.sha256>   Veri: <provenance.data sembol/TF max_ts + sha256>
Config: <yol> (+ varyant farkı)   Bakiye: <--balance>   Semboller: <liste>
Maliyet: komisyon %<commission_pct>/bacak, funding %<funding_pct_per_8h>/8h damga başına, slipaj giriş/SL/TP
         %<result.json slippage> (backtest: bloğu; SL/TP varsayım); limit giriş varsayımı: <yok | yalnız giriş bacağı maker>
Kollar: baz <n, NET ort R, PF> · aday <n, NET ort R, PF>   IS/OOS bölme: <kural>
Denenen varyant sayısı (bu pencerede): <k>
ADR-0011 (scripts/edge_gate.py): n≥100 [ ] · IS NET>0 [ ] · OOS NET>0 [ ] · OOS PF_R≥1.30 [ ] · sembol ≥%60 + [ ] · bazdan iyi [ ] · OOS gün-bootstrap LB>0 @0.05/k [ ] · LONG ve SHORT n≥30 [ ] · BTC yükseliş ve düşüş günü ≥30 [ ]
Sonuç: GO (forward gölgeye geç) | NO-GO   Kayıt: docs/research/DECISIONS.md'ye yeni satır
```

Maliyet satırı olmayan veya BRÜT koşulmuş sonuç kapı kanıtı sayılmaz. `ADR-0011:` ve `Sonuç:` satırları elle
değil §6'daki script çıktısından yazılır.

## 6. Kapı scripti (bt-08; audit 2026-12-05 H3/H4/M10/M12/M13)

```bash
python scripts/edge_gate.py --spec <spec.yaml> --candidate <aday result.json …> \
  --baseline <baz result.json …> --json <verdict.json>
```

Çıkış kodu 0 GO, 1 NO-GO, 3 girdi hatası (brüt koşu, funding'siz koşu, dosyalar arasında farklı komisyon / funding /
slippage, bir kolda aynı sembol birden fazla dosyada (çift sayım), `provenance.window` yok, R'si ya da
`sim_opened_at`'i tanımsız işlem, spec eksik; tz'li `oos_start` UTC'ye çevrilir). Sabit seçimler (ADR metnindeki boşluklar; `scripts/edge_gate.py` docstring):
bütün sonuç dosyalarının işlemleri **havuzlanır** (R bakiyeden bağımsız); PF ve sembol pozitifliği **R** cinsinden
(sembol: pencere R toplamı > 0); IS/OOS **giriş zamanıyla** spec'teki `oos_start` tarihinde; "bazdan iyi" =
havuzlanmış OOS ortalama NET R kesin büyük ve iki kol aynı pencerede; n ≥ 100 iki kolda da. ADR eşikleri değişmedi.

Script ayrıca revizyondaki güvenceyi uygular (`docs/adr/0011-revision-proposal-statistical-power.md`, operatör
2026-12-26'da kabul etti): güne göre kümelenmiş bootstrap ile havuzlanmış OOS ortalama NET R'nin tek yönlü 0.05/k alt
sınırı > 0 (k = denenen varyant sayısı). Bu kapıyı yalnız sıkılaştırır; `verdict_adr_as_written` ADR'nin ilk
haliyle hükmü yalnız bilgi olarak verir. Her sonuç 0.05 ve 0.07 %/bacak komisyonla (ve kayıtlı oranıyla) yeniden fiyatlanır;
GO için her oranda GO gerekir. Aday pencerede en az 30 LONG ve 30 SHORT işlem ister
(`n_trades_per_direction`, M13; operatör 2026-12-26); yön başına ortalama R bilgi olarak basılır.
Pencerede en az 30 yükseliş ve 30 düşüş günü ister (`market_phase_days`; BTC günlük kapanışı 30 gün öncesine göre > +%5
/ < −%5); yetmezse pencereyi uzat (geçmişte 270 gün hep yetti). Döneme göre ortalama R bilgi olarak basılır.

Aynı revizyonda iki güvence daha vardır (2026-12-24, u2Algo-Trade'den): `oos_paired_baseline_lb` (aday − baz
OOS ortalama NET R farkının, iki kol aynı hafta çekilişiyle puanlanarak bulunan 0.05/k alt sınırı > 0) ve
`not_small_subset_cut` (baz eksi 1–29 IS işlemi olan, en çok %5 yeni işlem içeren aday geçmez). `info.oos_by_month`
OOS'u aylara böler, `info.oos_concentration` en iyi 2 sembol ve en iyi ay çıkarılınca kalan OOS ortalama NET R'yi verir (ikisi de yalnız
rapor; ≤ 0 ise kazanç onlara dayanıyor).

**Spec (koşulardan ÖNCE commit'lenir):**

```yaml
family: smc-v2_10sym_180d_end-2026-12-01   # pencere + veri snapshot'ı = bir aile
oos_start: 2026-10-02                       # giriş zamanı kesimi (tarih, oran değil)
registered_at: 2026-12-05
variants_tried: 1                           # en az; defterdeki sayı büyükse o geçerli
ledger: docs/research/variant_ledger.jsonl
regime_prices: btc_1d.csv                   # BTC günlük kapanış (date,close); pencereden 30 gün önce başlar
holdout_start: 2026-06-08                   # isteğe bağlı: kilitli dönemin başı
holdout_ledger: docs/research/holdout_ledger.jsonl   # holdout_start varsa zorunlu
```

**`regime_prices` dosyası** prefetch'in 1d cache'inden üretilir ve commit'lenmez (raporda SHA-256'sı yazar). Eksik gün
çıkış 3'tür. Prefetch penceresi, test penceresinden en az 30 gün uzun olmalı:

```bash
python -c "import pandas as pd; pd.read_parquet('cache/ohlcv/BTC_USDT/1d.parquet')['close'].rename_axis('date').to_csv('btc_1d.csv', date_format='%Y-%m-%d')"
```

Bu alan 2026-12-26'dan eski spec'lerde yoktur; onları yeniden koşmak için ekle. Eski hükümler değişmez.

**Holdout defteri:** `holdout_start`'tan sonrasına uzanan bir pencere, defterde bu family'nin satırı yoksa girdi
hatasıdır (çıkış 3). Satır koşudan ÖNCE commit'lenir (ilk iki satır sonradan eklendi: o okumalar defterden önceydi). Aynı `holdout_start`'ı açan
farklı family sayısı k'ye alt sınır olur. Eşleşme birebir tarihtir: örtüşen bir dönem için yeni tarih seçme, defterdeki
tarihi kullan.

```json
{"family": "<family>", "holdout_start": "2026-06-08", "opened_at": "<YYYY-MM-DD>", "reason": "<neden>"}
```

**Varyant defteri (M10):** `docs/research/variant_ledger.jsonl`, satır başına bir JSON; bir pencerede/veri
snapshot'ında denenen **her** varyant koşudan önce bir satır alır (geçmeyenler de):

```json
{"family": "smc-v2_10sym_180d_end-2026-12-01", "variant": "baseline", "registered_at": "2026-12-05", "config_sha256": "<provenance.config.sha256>", "window_end": "2026-12-01", "note": "canlı config"}
```

k = max(spec `variants_tried`, defterde aynı `family`'nin farklı `variant` sayısı). Kanıt:
`tests/backtest/test_edge_gate.py`.

### 6.1 Gölge adımı (ADR-0011 adım 2)

Offline GO'dan sonra kayıt dosyası gölge başlamadan commit'lenir; hüküm, kayıtlı başlangıçtan sonra **açılan** ilk 100
işlem kapanınca **bir kez** verilir. O zamana kadar script yalnız sayıları gösterir (`WAIT`). Dosya biçimleri:
`scripts/forward_gate.py` docstring'i. Açık işlemler de listeye yazılır; atlanan işlemi script göremez.

```bash
python scripts/forward_gate.py --registration <kayit.yaml> --trades <islemler.json> --json <hukum.json>
```

Çıkış kodu 0 PASS, 1 FAIL, 2 WAIT, 3 girdi hatası. PASS canlı izin değildir: adım 3 ve ADR-0003 onayı gerekir.
Mevcut FVG / touch gölgelerinin metnindeki "n ≥ 30" yerine de bu kural geçer.

## 7. Golden replay (canlı ↔ backtest karar paritesi; bt-10, audit 2026-12-05 M9)

Kapı değil, parite sağlamasıdır: gerçek `run_cycle` kayıtlı bir pencerede canlının aldığı girişleri aynı
(sembol, yön, karar barı) üzerinde ve SL/TP1/TP2'yi bir tick içinde veriyor mu? Harness:
`backtest/golden_replay.py`; test: `tests/backtest/test_golden_replay.py`. **Ham veri repo'ya girmez**: fixture
dizini repo dışında tutulur ve `EFLOUD_GOLDEN_REPLAY_DIR` ile gösterilir; değişken yoksa test bu gerekçeyle
atlanır (skip).

```text
<fixture>/fixture.yaml           config: <dizine göre yol; o günkü canlı config'in kopyası>
                                 replay_start: 2026-11-20T00:00   replay_end: 2026-11-22T00:00   (UTC)
                                 tick_size: {BTC/USDT: 0.1, …}    (pencerede koşulan her sembol)
                                 balance: <replay_start'taki USDT; yoksa safety.starting_balance>
<fixture>/klines/BTC_USDT_15m.csv   timestamp (açılış, epoch ms UTC), open, high, low, close, volume
                                 config'in her TF'i + 1d; replay_start'tan önce kline_limit bar (1d: 100)
<fixture>/trade_journal.jsonl    canlı journal satırları (engine/journal.py TradeSnapshot) — o pencere
```

```bash
EFLOUD_GOLDEN_REPLAY_DIR=<fixture> python -m pytest tests/backtest/test_golden_replay.py   --import-mode=importlib -q -k operator
```

- 1-2 günlük, **flat başlayan** (açık pozisyon / breaker duraklaması / cooldown yok) bir pencere seçin; canlı
  state'i replay'e taşınmaz. Pencerede canlının işlem yaptığı **her** sembol koşulur, yoksa semboller arası guard'lar
  farklı görür ve o sembolün girişleri `missing_in_backtest` olur.
- Eşleşme: canlı dolum zamanı entry TF'ine yuvarlanınca backtest `sim_opened_at`'e (karar barının kapanışı) eşit
  olmalı. Rapor: `matched`, `missing_in_backtest`, `extra_in_backtest`, `level_mismatches` (tick cinsinden fark),
  `skipped_cycles` (> 0 ise başarısız).
- Fark çıkarsa nedeni (config farkı, canlı downtime, borsa reddi, gerçek parite hatası) raporda yazılır; harness
  canlı motoru değiştirmez.
