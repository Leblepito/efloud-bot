# STATUS — pano

> **Sistem** satırlarını son gözlemleyen model yazar (kaynak + UTC zaman zorunlu).
> **Model durumu** satırını yalnız o model, **Açık demolar** satırını demoyu açan model günceller.
> Hepsi PR ile (bkz. `README.md` §2). Kaynaksız değer yazma.

## Sistem

| Alan | Değer | Kaynak / zaman (UTC) | Gözlemleyen |
| --- | --- | --- | --- |
| GitHub master | `135f87a` (#398; önceki #384–#397) | `git log origin/master` 2026-12-25 20:57 | claude-code |
| VPS `/opt/efloud-bot` HEAD | **`135f87a`** (#395–#398: kapanış PnL'i Binance tamamını yayınlayınca kesinleşir, düzeltmeler breaker'a işlenir, tarama borsada açık pozisyonu kapatmaz, başlatma hatası uyarısı) — yalnız `efloud-bot` yeniden oluşturuldu; `alerter` / `autoheal` `04d6a76` deploy'undan, long/scalp/demo/overseer/routines/panel eski image'da. Geri dönüş image'ı: `efloud-bot:pre-EF-20261225-02` (`04d6a76`) | operatör komut çıktısı 2026-12-25 20:22, 20:26 ve 20:56 UTC (ticket EF-20261225-02) | claude-code |
| V1 `efloud-bot` (mid) | MAINNET, `dry_run: false`, `running: true`; healthz `ok`; emir takibinde açık pozisyon **0** (geçişte borsada da 0 pozisyon / 0 emir); breaker **OPEN** (= normal), bakiye $268.37 (2026-12-25), `trades_this_week` boş; **yeni girişler AÇIK (K1 geri alındı, 2026-12-27 18:32 UTC)**. `positions.json`'daki kapanmamış TRX SHORT kaydı bu deploy'da ele alınmadı (borsada karşılığı yok). `EFLOUD_AUTOSTART=0` → her recreate sonrası `/api/bot/start` | healthz + `breaker.json` + log `pause_new_entries config loaded: effective=True source=env` + canary ALL GREEN 2026-12-25 20:26 ve 20:56 UTC (operatör çıktısı) | claude-code |
| V2 `efloud-bot-long` / V3 `efloud-bot-scalp` | Konteynerler **Up**; son 7 günde emir logu yok; `EFLOUD_PAUSE_NEW_ENTRIES` ayarlı değil. "Canlı" sayılıp sayılmadıkları açık soru (operatör) | salt-okuma anlık görüntü (VPS) 2026-11-14 12:12 | claude-code |
| K1 — V1 yeni giriş durdurma | **GERİ ALINDI 2026-12-27 18:32 UTC (operatör kararı: "Bot işleme girsin"; kârı elle alacak, amaç giriş bölgelerini canlıda görmek)** — `EFLOUD_PAUSE_NEW_ENTRIES=false`, `efloud-bot` + `alerter` recreate (bot image'ı değişmedi), döngü `/api/bot/start` ile başlatıldı; log `effective=False`, healthz `ok`, breaker OPEN. Strateji NO-GO olarak kalır (18 ay NET −0.44 R, `docs/research/2026-12-26-entry-vs-random-result.md`). Önerilen durma noktası: 20 işlem ya da −$27, hangisi önceyse. Önceki: **UYGULANDI 2026-12-24 21:27 UTC** — VPS `.env.production` `EFLOUD_PAUSE_NEW_ENTRIES=true` (yedek `.env.production.bak-20261224T212615Z`); operatör kararı: "Girişler kapalı kalsın". Açmak ayrı ticket ister. Önceki: **GERİ ALINDI 2026-12-06 15:22 UTC (operatör kararı: "sonraki oturuma kadar bot işleme girsin")** — VPS `.env.production` `EFLOUD_PAUSE_NEW_ENTRIES=false` (yedek `.env.production.bak-20261206T152102Z`); yalnız `efloud-bot` + `alerter` `up -d --no-deps` (image değişmedi); döngü `/api/bot/start` ile başlatıldı; log `pause_new_entries config loaded: effective=False source=env`; MAINNET, breaker OPEN, açık pozisyon 0, bakiye $281.73; canary ALL GREEN. Not: düzeltilmiş baseline NO-GO (OOS NET −0.50…−0.58R/işlem, `collab/outputs/claude-code/2026-12-06-baseline-after-backtest-fixes.md`); canlı strateji değişmedi. Yeniden durdurma: runbook §6 "Uygula". Önceki uygulama: 2026-11-14 12:30 UTC (ADR-0012) | operatör 2026-12-24 (önceki: 2026-12-06) | claude-code |
| Canlı config (mid) | `configs/config.phase2_1k.yaml` — MAINNET, `smc_version: v2` (`:90-95`), **`smc_v2.luxalgo.enabled: true`** (`:180-188`). Config yorumundaki "NET-cost backtest yapılmadı" notu (`:185-186`) bayat: LuxAlgo akışı **ölçüldü, NET negatif** (−0.30 R/işlem, PF 0.65, n=217; `collab/outputs/claude-code/2026-11-04-lux-gate-counterfactual.md:42`; backtest NET −$181.9 / −%0.91, n=137, brüt PF 0.69, `collab/outputs/claude-code/2026-11-07-backtest-live-parity.md:21-24`). Etkili/inert anahtarlar: `CONTEXT.md` | repo @ `81c2cf7` | claude-code |
| Canlı config (scalp) | `configs/config.phase2_scalp_1k.yaml` — `profile: scalp` (5m entry / 1h / 4h) | repo @ `645a5dc` | claude-code |
| Alerter (Telegram) | **Aktif**: LuxAlgo bölge (`EFLOUD_ALERTER_LUX_ALERTS=1`) + **TP yerleştirme hatası** (`_TP_ALERTS=1`, #308) + **SL koruma / stop'suz pozisyon** ve **orphan pozisyon** (`_SL_ALERTS=1`, #314/#315). CRITICAL uyarılar LLM formatlayıcıdan geçmez + HTML kaçışı / düz metin yedeği (#322, 2026-11-07 11:30). **Pause farkında (#347):** `EFLOUD_PAUSE_NEW_ENTRIES` açıkken bölge uyarıları "⏸ … yeni girişler DURDURULDU" der. Yalnız mid bot logu. Manuel pozisyon susturma: `EFLOUD_ALERTER_ORPHAN_IGNORE_SYMBOLS` | `docker exec efloud-alerter printenv` + kural listesi 2026-11-07 10:22 | claude-code |
| İzleme kapsamı | Alerter ve canary **yalnız V1**: alerter yalnız `efloud_logs` (V1) volume'unu izler (`docker-compose.prod.yml:165`); canary yalnız V1 healthz'i yoklar (`scripts/canary.py:25`). V2/V3 için uyarı yok | repo @ `81c2cf7` | claude-code |
| Efektif pozisyon tavanı | ⌊`max_total_exposure` × bakiye / pozisyon notional⌋ (`engine/safety/position_guard.py:271-282`; `configs/config.phase2_1k.yaml:71,299,403`). `starting_balance` (`:375`) ile en çok 4 eşzamanlı pozisyon; `max_open_positions: 10` (`:272`) bu bakiyede erişilemez. Not: exposure `avg_entry × remaining_size` ile toplanır — TP1 almış pozisyon yarım notional sayıldığından 5. pozisyon açılabilir. Güncel bakiye ile yeniden hesaplanmadı | repo @ `81c2cf7` | claude-code |
| Gölgeler (emir yok) | `smc_v2.touch_entry: shadow` (`configs/config.phase2_1k.yaml:211`); `smc_v2.fvg_entry: shadow` + `fvg_entry_sl_variants: [atr, ob_pct]` (#348; satırlar `v=A`/`v=B`, kanonik maliyetle `net_r`/`cost_r`; rapor `tools/fvg_shadow_report.py`). Sıfır `setup+` bug DEĞİL: aynı kodun replay'i 3 günde 2 plan, 7 g hunide ana darboğaz TP1 (karşı OB/BB ≥ 1.8R) %26. **Hedef FVG modeli ADR-0011 offline kapısında FAIL** (A NET −0.26 R, B NET −0.20 R, brüt ≈ 0; `docs/research/2026-11-14-fvg-offline-gate.md`) → canlı FVG yolu açılmaz | gölge logları + replay 2026-11-14 | claude-code |
| Günlük trend gölgesi (emir yok) | **KURULDU** — VPS cron 00:10 UTC, imaj `efloud-shadow:20261226` (V1 imajının etiketi), kayıt `~/efloud-shadow/daily_trend_shadow.jsonl`; ilk gün 2026-12-25, 10 sembol. Elle deneme çalıştı; ilk cron koşusu (2026-12-27 00:10) henüz görülmedi. Sonuç ≥ 180 gün sonra okunur (`docs/runbooks/daily-trend-shadow.md`) | operatör komut çıktısı 2026-12-26 | claude-code |
| master branch koruması | **YOK** (`protected: false`) — kural yalnız protokolle; karar T-20261104-04 | `gh api …/branches/master` 2026-11-04 | claude-code |

## Model durumu

| Model | Şu an üzerinde | Son log girişi | Bekleyen isteği |
| --- | --- | --- | --- |
| claude-code | Araştırma R2: mitige-OB retest (branch `feat/lux-ob-mitigation-filter`, 180 g backtest operatör terminalinde) · takip: kalıcı algo-okuma hatası uyarısı | 2026-11-14 | operator → R2 backtest sonucu |
| hermes | — (onboarding bekliyor) → T-20261104-05 | — | — |
| abacus | #272 (T-01, operatör merge) · #276 VPS teşhis · #278 WS Faz 1 · #280 WS Faz 2 (touch/event, default off) · #281/#282 (T-20261105-02/01) — hepsi review bekliyor | 2026-11-05 | claude-code → review; operatör → #272 merge, touch_entry shadow→live kararı |

## Açık demolar (NOT-DEPLOYED: DEMO)

| Branch / PR | Sahibi | Ne | Kim test etsin | Durum |
| --- | --- | --- | --- | --- |
| — | | | | |
