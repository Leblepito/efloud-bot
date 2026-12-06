# Backtest doğruluk denetimi: operatör karar raporu

Kapsam: `backtest/` (HEAD 9cc844d), beş boyut (lookahead-data, fills-exits, costs, live-parity, metrics-stats). Her boyutta bir worker denetledi, bir doğrulayıcı kod okuyarak ve seçili scriptleri yeniden koşarak hüküm verdi. Bu rapor o hükümlerin sentezidir; ben bu adımda yeni koşu yapmadım. Canlı sisteme, config'e ve repo'ya dokunulmadı.

## 1. Özet

**Backtest GO kapısı olarak güvenilir mi?** Henüz değil. NO-GO kararlarını taşımaya yeter, GO kararını taşımaya yetmez.

- **Çekirdek sağlam.** Tek-sembol modunda v2 LuxAlgo yolunda look-ahead bulunmadı (kesme/çöp-veri testi, 5 trade byte-identical). Backtest canlıyla aynı `SafeOrchestrator.run_cycle` v2 giriş kodunu koşuyor. Metrik formülleri (win rate, PF) kayıtlı koşuları birebir yeniden üretiyor.
- **Çevresi sağlam değil.** İki ayrı çıkış çözücüsü var, bakiye trade defteriyle tutmuyor, portföy modu zaman hizasını bozuyor, ADR-0011 kapısını hesaplayan kod yok, kapının istatistik gücü düşük, koşular artefaktlardan yeniden üretilemiyor.

**Net bias yönü:** karışık ve küçük.

| Katman | Yön | Büyüklük |
|---|---|---|
| Yayınlanan başlık (`final_balance`, `total_return_pct`) | fazla kötümser | -$181.9 yerine -$134.4 (zararın %26'sı fazla yazılmış; XRP işaret değiştiriyor) |
| "gross PF 0.69" etiketi | fazla kötümser | bu NET PF; gross PF 0.81 |
| Slipaj sabitleri 5/10/5 bp | muhtemelen kötümser, kanıt zayıf | en büyük maliyet kalemi, yaklaşık 0.24R/trade |
| Komisyon 0.04%/leg | iyimser (hesap VIP0 ise) | yaklaşık -0.04R/trade |
| Tek-sembol koşusu = portföy varsayımı | bu örnekte iyimser | replay: $403.55 bakiyede -134.4 yerine -162.3 |
| Funding `floor(saat/8)` | iyimser | 0.01R/trade altı |
| on_tick TP2 bar kapanışında, slipajsız | iyimser | yaklaşık +0.013R/trade |
| TP1 barında geçilen TP2'nin ertelenmesi | kötümser | yaklaşık 0.02R/trade |

**Önceki NET-negatif sonuçlar geçerli mi?**

- **LuxAlgo akışı (`backtest.cli`, 137 trade, 41 gün): evet.** NET PF 0.687, ortalama NET -0.348R. Slipaj yarıya inse -0.228R, sıfırlansa -0.108R. Slipaj öncesi gross yaklaşık +0.05R, yani sıfır. Bulunan hataların hiçbiri işareti çevirmiyor.
- **Uyarı:** bu 137 trade `max_holding_hours=36` ile üretilmiş; HEAD config'de 0 (`configs/config.phase2_1k.yaml:410`). Baseline bugünkü canlı config'i temsil etmiyor, yeniden üretilmesi gerekiyor.
- **FVG (-0.20/-0.26R) ve T-09 (-0.30R): bu denetimde doğrulanmadı.** Bunlar başka harness'lerden geliyor (`tools/fvg_offline_replay.py`, repo dışı T-09 harness'i) ve farklı maliyet modeli kullanıyor. Rakamlar birbiriyle doğrudan karşılaştırılamaz.

Bir tutarsızlık: fills-exits worker'ı ortalama NET'i -0.402R, costs worker'ı -0.348R verdi. İki doğrulayıcı da -0.348R'ı yeniden üretti; raporda bunu kullanıyorum.

## 2. Bulgular (yalnız CONFIRMED / PLAUSIBLE)

Aynı kusur birden fazla boyutta çıktığında tek satırda birleştirdim. C8 (max-hold çıkışları slipajsız) REFUTED olduğu için tabloda yok.

### Yüksek

| # | Bulgu (kaynak ID) | Hüküm | Konum | Etki yönü | Düzeltme | Önce yazılacak failing test |
|---|---|---|---|---|---|---|
| H1 | Bakiye, `run_cycle` içindeki çıkışları (on_tick TP2/SL, WEAKNESS) içermiyor (FE-1, MS-01, F4) | CONFIRMED | `backtest/engine.py:372,386`; `engine/safe_orchestrator.py:1408`; `engine/lifecycle.py:505-557`; `backtest/metrics.py:140` | bakiye/return/drawdown kötümser; genelde iki yönlü | her `run_cycle` öncesi-sonrası realized PnL farkını bakiyeye yaz | gerçek `run_cycle` STEP 5 ile koşan test: `abs(final - initial - sum(pnl) - açık_kısmi) < 1e-6` |
| H2 | Portföy/grid modu: entry TF pozisyonla, HTF zaman damgasıyla dilimleniyor (LA-1, F6) | CONFIRMED | `backtest/engine.py:232,256,309,331,392,407`; `backtest/cli.py:64-65` | iki yönlü; etkilenen sembolde gerçek look-ahead (repro: 25 saat ileride, 0.25 saatlik trade'e 25.25 saat funding) | her sembolü `df.loc[:current_ts]` ile dilimle; hizasız sembolü atla | 3 sembollü repro: her cycle'da `entry_offset_h == 0`, BBB trade süresi 0.25 saat |
| H3 | ADR-0011 kapısını hesaplayan kod yok; metindeki belirsizlikler hükmü değiştiriyor (MS-03) | CONFIRMED (çevirme sayıları worker'ın) | `docs/adr/0011-edge-go-criteria.md`; `docs/runbooks/backtest-gate.md:69-71`; `backtest/cli.py` | iki yönlü, pratikte yanlış GO'ya eğilimli | tek kapı scripti: R cinsinden PF, havuzlanmış OOS, önceden kayıtlı kesim tarihi, giriş zamanına göre bölme | seçimin hükmü çevirdiği fixture'lar (R vs $, 2/3 vs 0.70) |
| H4 | Kapının gücü düşük, yanlış-GO riski yüksek (MS-04) | CONFIRMED (power.py yeniden koşuldu) | ADR-0011 (n>=100, forward n>=30) | sıfır edge'li varyant %5-10 geçer; 5-10 varyanttan sonra %39-63; forward n>=30 NET>0 yazı-tura | n>=300 havuzlanmış OOS veya bootstrap alt sınır > 0; varyant sayısı k ile düzeltme | sıfır-edge simülasyonu: k varyant sonrası yanlış geçiş < %5 |
| H5 | Slipaj sabit, sembolden bağımsız, config'ten ayarlanamıyor; en büyük maliyet kalemi (FE-5, C6) | PLAUSIBLE (sabit-kodlama doğrulandı; "kötümser" yönü kanıtlanmadı) | `backtest/slippage.py:6-10`; `backtest/engine.py:204` | muhtemelen kötümser, en çok yaklaşık 0.2R/trade | `backtest:` bloğundan okunan slipaj; canlı fill'lerden kalibrasyon; en az iki varsayımla raporla | config'teki slipaj değeri fill fiyatına yansımalı; blok eksikse fail |

### Orta

| # | Bulgu (kaynak ID) | Hüküm | Konum | Etki yönü | Düzeltme | Önce yazılacak failing test |
|---|---|---|---|---|---|---|
| M1 | TP1 barında geçilen TP2 sonraki bara erteleniyor (FE-3) | CONFIRMED | `backtest/intrabar.py:112-118` | kötümser (1/51 trade'de TP2 yerine BE, yaklaşık -1R) | intrabar tarama TP1 barında TP2'yi de doldursun | bar TP1 ve TP2'yi geçip TP2 altında kapanır: iki çıkış beklenir |
| M2 | Stale engulfing kapanışından giriş; canlı market emri + %1 drift guard (LA-2, FE-4, F3) | CONFIRMED | `engine/smc_v2/confirmation.py:71-100`; `engine/safe_orchestrator.py:3181-3191`; `configs/config.phase2_1k.yaml:117` | iki yönlü; 137 trade'in 66'sı stale (1-87 bar), ortalama -0.007R; 1 kazanan trade canlıda reddedilirdi | backtest'te karar barı kapanışından doldur, drift ve TP1-geçti reddini uygula | 3 bar eski engulfing: giriş `close[i]`; drift > %1 ise red |
| M3 | WEAKNESS %25 kısmi çıkışları: wall-clock cooldown, slipajsız, canlıda borsa emri yok (LA-3, FE-6) | CONFIRMED / PLAUSIBLE | `engine/lifecycle.py:536-557`; `engine/safe_orchestrator.py:1402-1408` | iki yönlü, küçük; sonuç koşu hızına bağlı (canlı tempoda 3, backtest'te 1 çıkış) | backtest'te kapat veya cooldown'u sim bar ile say | iki saat hızında aynı `weakness_exit_count` |
| M4 | Komisyon 0.04%, standart VIP0 taker 0.05%; tüm bacaklar taker (C3, FE-10) | PLAUSIBLE (hesap kademesi doğrulanmadı) | `configs/config.phase2_1k.yaml:484` | iyimser, 0.018-0.036R/trade | operatör gerçek oranı versin; kapı 0.04 ve 0.05'te koşulsun | yok (config); kapı scripti iki oranı da raporlasın |
| M5 | Dört config'te `backtest:` bloğu yok, sessizce gross koşuyor (C5) | CONFIRMED | `backtest/engine.py:423-426,441-444`; `configs/candidate_opt*.yaml`, `config.aggressive_v1.yaml`, `config.testnet.yaml` | iyimser, yaklaşık +0.15R/trade | fail-closed: blok yoksa CLI hata versin | bloksuz config ile `run_backtest` hata vermeli |
| M6 | Forward shadow NET'i farklı maliyet modeliyle hesaplanıyor: sabit 0.05R slipaj (C12) | PLAUSIBLE | `engine/edge_costs.py`; `scripts/routines/resolve_signals.py:114,172` | forward bacak, backtest'e göre 0.15-0.2R/trade iyimser | tek kanonik maliyet fonksiyonu | aynı trade için iki yol aynı NET R vermeli |
| M7 | 10 tek-sembol koşusu portföyün yerine geçmez (F2) | CONFIRMED (replay yeniden koşuldu) | `backtest/engine.py:190`; parity raporu "How it was run" | bu örnekte iyimser, $16-28 | kapıyı portföy modunda koş (H2 sonrası) veya breaker/exposure replay | 3 sembollü portföyde ardışık-zarar duraklaması semboller arası tetiklenmeli |
| M8 | Bakiye: backtest $2000/sembol, canlı yaklaşık $403.55 (F1, FE-9) | CONFIRMED / PLAUSIBLE | `engine/safe_orchestrator.py:3073-3076`; `engine/safety/position_guard.py:266-282,353-356` | iki yönlü, küçük; return tabanı yanlış (-%0.91 değil, canlı hesapta yaklaşık -%45) | CLI varsayılanı `safety.starting_balance`; NET'i R ve canlı bakiyeye göre raporla | $403.55'te 5. eşzamanlı setup reddedilmeli |
| M9 | Gerçek `run_cycle`'ı kayıtlı canlı kararlara karşı koşan test yok; `compare_live` NET backtest'i gross canlıyla kıyaslıyor (F7) | CONFIRMED | `tests/backtest/test_live_parity.py:66-79`; `backtest/compare_live.py:131-141` | bilinmiyor (kapsam açığı) | golden replay testi; `compare_live`'da aynı bazda PnL | 1-2 günlük kayıtlı kline + journal: aynı girişler, tick hassasiyetinde aynı SL/TP |
| M10 | Varyant sayısı eksik beyan (MS-05) | PLAUSIBLE (satırlar sayılmadı) | `docs/research/2026-11-14-fvg-offline-gate.md:11` | gelecekteki GO için iyimser | cache snapshot başına varyant kayıt defteri | yok (süreç) |
| M11 | Koşular artefaktlardan yeniden üretilemiyor (MS-06) | CONFIRMED | `backtest/cli.py:34-35`; `backtest/reproducibility.py:29,53-63` | bias yok; denetimi engelliyor | `--end`; pencere, config hash, cache manifest, slipaj sabitleri `result.json`'a | iki koşu aynı `--end` ile aynı sonucu ve aynı provenance'ı vermeli |
| M12 | R-multiple backtest'te hesaplanmıyor; harness'ler farklı maliyet modelinde (MS-11) | PLAUSIBLE | `backtest/metrics.py`; `tools/fvg_offline_replay.py` | bilinmiyor | `mean_net_R` alanı; tek maliyet fonksiyonu | `result.json` `mean_net_R` içermeli |
| M13 | Etkin örneklem n'den küçük; pencere %87 LONG (MS-09) | CONFIRMED | kayıtlı 137 trade | iki yönlü; sembol başı n=7-19 gürültü | güne göre cluster bootstrap; iki yön ve birden çok rejim şartı | kapı scriptinde |

### Düşük

| # | Bulgu (kaynak ID) | Hüküm | Konum | Etki yönü |
|---|---|---|---|---|
| L1 | on_tick, TP2 kalanını bar kapanışında slipajsız kapatıyor (FE-2); H1/M1 ile aynı PR'da çözülür | CONFIRMED | `engine/lifecycle.py:510-514` | iyimser, yaklaşık +0.013R/trade |
| L2 | Veri sonunda açık pozisyonlar trade listesinden düşüyor, TP1 kısmisi bakiyede kalıyor (FE-7, C10) | CONFIRMED | `backtest/engine.py:413` | bilinmiyor, küçük |
| L3 | Funding `floor(saat/8)`: 72 periyot sayılmış, gerçek damga 125 (C1); her zaman maliyet ve tam notional (C2) | CONFIRMED | `backtest/metrics.py:83-100`; `backtest/engine.py:440` | iyimser, 0.01R altı |
| L4 | Backtest/test koşuları `state/regime_model_weights.json` dosyasını eziyor (LA-4, F10) | CONFIRMED / PLAUSIBLE | `engine/safe_orchestrator.py:1001-1019`; `engine/regimes/__init__.py:80` | bugün trade etkisi yok; hijyen |
| L5 | `now` bar açılışı, karar bar kapanışı (LA-5, C13) | CONFIRMED | `backtest/engine.py:243-257,407` | çok hafif kötümser |
| L6 | v1 dedup wall-clock 1 saat (LA-6) | PLAUSIBLE | `engine/safe_orchestrator.py:1538-1546` | yalnız v1 backtest'leri |
| L7 | Geçmiş penceresi 750 vs canlı 749 (LA-7) | CONFIRMED | `backtest/engine.py:262-269` | ihmal edilebilir |
| L8 | Fetcher gap tespiti çalışmıyor (LA-8); H2'yi besler | PLAUSIBLE | `data/fetcher.py:37-94`; `scripts/prefetch_data.py:69-93` | dolaylı |
| L9 | CLI HTF geçmiş derinliğini doğrulamıyor (LA-9) | CONFIRMED | `backtest/cli.py:63-65` | bilinmiyor |
| L10 | Breaker ve drawdown gross bakiye görüyor (F5, C9, MS-10) | CONFIRMED / PLAUSIBLE | `backtest/engine.py:274-275,394-399` | drawdown hafif iyimser |
| L11 | Parity raporu ve ADR-0011 etiket hataları (MS-02, C7) | CONFIRMED | `collab/outputs/claude-code/2026-11-07-backtest-live-parity.md:21-24,46`; `docs/adr/0011-edge-go-criteria.md:21` | yalnız rapor; kötümser |
| L12 | Config tuzakları: `smc_v2_shadow` eksikse veya sembol whitelist dışındaysa sessizce v1 (F8) | CONFIRMED | `engine/safe_orchestrator.py:2444-2453,3166` | canlı config'te tetiklenmiyor |
| L13 | Grid: resume ölü kod, hata sonuçları cache'leniyor, `sharpe_like` sıralaması şansı ödüllendiriyor (MS-07); `montecarlo.py` kullanılmıyor, testsiz (MS-08) | CONFIRMED | `backtest/grid.py:56-117`; `backtest/cli.py:188-214`; `backtest/montecarlo.py:23-29` | grid kullanılırsa iyimser |
| L14 | Canlıya özgü redler ve kesintiler modellenmiyor (F9) | PLAUSIBLE | `exchange/__init__.py:1094-1157` | iki yönlü; drift guard payı %1 altı |
| L15 | Stop genişliği kısıtı: TRX'te maliyet yaklaşık 1R (C11). Backtest hatası değil, strateji kısıtı: yaklaşık 50 bp altı stop yapısal olarak kârsız | PLAUSIBLE | `backtest/slippage.py` + sabit $500 notional | doğruluk etkisi yok |

Etkisiz bulunanlar: C4 (komisyon formülü yaklaşıklığı, toplam $0.014), FE-8 (step/tick yuvarlama, R değişmiyor).

## 3. Doğrulanmış doğru kısımlar ve doğrulanamayanlar

**Doğrulayıcının yeniden koştuğu veya bağımsız hesapladığı:**

- Bakiye-defter farkı: toplam $47.44; bunun $44.16'sı on_tick TP2 kalanları (BCH, LINK, SOL kuruşu kuruşuna tutuyor).
- 137 trade: NET PF 0.687, gross PF 0.806, ortalama NET -0.348R, komisyon $54.81, funding $3.60.
- Komisyon duyarlılığı: 0.04% -0.348R, 0.045% -0.366R, 0.05% -0.384R.
- Breaker/exposure replay: $20k'da 130/137, $403.55'te 123/137 kabul; NET -162.34.
- Güç analizi (`power.py`) rakamlarının tamamı.
- Stale fill ölçümü: 66/137, ortalama -0.007R.
- Tüm SL çıkışları tam 10 bp slipajlı; 4 MANUAL çıkış da slipajlı (C8'i çürüten kanıt).
- `tests/backtest`: 49 passed.

**Yalnız worker kanıtına dayananlar (yeniden koşulmadı):**

- Kesme değişmezliği, determinizm, wall-clock bağımsızlığı. Sonuncusu genel bir iddia olarak yanlış: WEAKNESS cooldown'u wall-clock okuyor.
- `_closed_higher_tf_bars` 17/17 sınır kontrolü; indikatör nedenselliği (`luxalgo.py`, `smc.py`, `liquidity.py`).
- Config yükleme parity'si; `agent_team` ve FVG shadow kapatmanın nötr olması; v1'in whitelist sembollerde susturulması.
- Memo açık/kapalı aynı sonuç (hibrit orchestrator ile; gerçek v2 trade'leriyle gösterilmedi).
- Breaker sim-time ve haftalık peak rebase (kod okundu; küçük bir açık not edildi: `record_trade` peak'i damgalamadan yükseltiyor).

**Doğrulanamayanlar:**

- Gerçek veride yeniden koşu yok: lokalde `cache/ohlcv` yok. Hiçbir tarihsel başlık rakamı yeniden üretilemedi.
- Look-ahead testi sentetik veride, HTF `swing_length` 50 yerine 10 ile, 5 trade üzerinde. Canlı parametreli gerçek veri yolu, reverse ve force-close kapsanmadı.
- Hesabın gerçek komisyon kademesi, sembol başı gerçek slipaj ve funding oranları. Journal'da `commission_paid=0.0`, `slippage_pct=0.0` yer tutucu; repoda gözlenmiş canlı maliyet verisi yok.
- Parity raporundaki canlı PnL sütununun gerçekten gross olduğu (H5'in yönü buna bağlı).
- Tarihsel koşuların arkasındaki 12h geçmiş derinliği.
- FVG ve T-09 harness'lerinin look-ahead ve maliyet doğruluğu.
- Canlıda WEAKNESS mantıksal kapanışının borsa pozisyonuyla ayrışıp ayrışmadığı. Bu bir canlı-güvenlik sorusudur, risk-ops'un ayrıca bakması gerekir.

**Yan etki bildirimi:** Worker'ların zorunlu pytest koşusu, lokal ve gitignore'lu `state/regime_model_weights.json` dosyasını üç kez ezdi; önceki içerik geri getirilemedi. İzlenen hiçbir dosya değişmedi, `git status` temiz. Model yalnız danışma amaçlı (`regime_ml_can_override_gate: false`).

## 4. Düzeltme sırası (atomik PR'lar)

Hepsi branch + PR, TDD (önce failing test), `python scripts/regression_ledger.py run --base origin/master`. PR-1 ile PR-9 yalnız `backtest/`, `scripts/`, `tests/`, `docs/` altında kalacak şekilde tasarlanmalı. Bir düzeltme `engine/lifecycle.py`, `engine/safe_orchestrator.py` veya `exchange/` dosyasına dokunmayı gerektirirse ADR-0003 kapısı + risk-ops review + operatör onayı devreye girer.

| PR | Kapsam | Failing test | Kapı |
|---|---|---|---|
| 1 | Bakiye değişmezliği (H1) | gerçek `run_cycle` ile `final == initial + sum(pnl) + açık kısmi` | code review; backtest yeniden koşu |
| 2 | Tek çıkış otoritesi: intrabar tarama TP1+TP2'yi aynı barda doldurur; backtest'te on_tick fiyat çıkışları ve WEAKNESS devre dışı (M1, M3, L1) | TP1+TP2 aynı bar (iki senaryo); weakness zorlanınca çıkış yok | engine dosyasına dokunursa ADR-0003; backtest yeniden koşu |
| 3 | Veri sonu: açık pozisyonu `END_OF_DATA` ile kapat veya ayrı raporla (L2) | trade + açık pozisyon bakiyeyle uzlaşmalı | code review |
| 4 | Portföy zaman hizası (H2) + HTF derinlik kontrolü (L9) | hizasız 3 sembol reprosu; sığ cache hata vermeli | code review; portföy modu bu PR'a kadar kapıda yasak |
| 5 | Fetcher gap tespiti (L8) | tek eksik bar tam bir gap vermeli | code review |
| 6 | Giriş fill'i karar barı kapanışından + drift/TP1-geçti reddi, yalnız backtest tarafında (M2) | stale engulfing reprosu | code review; backtest yeniden koşu. `confirm_last_bar_only` değişikliği ayrı konu: edge değişikliği, ADR-0011 + ADR-0003 |
| 7 | Maliyet: `backtest:` bloğu yoksa fail-closed (M5); ayarlanabilir slipaj (H5); funding damga sayımı (L3); CLI bakiye varsayılanı (M8) | bloksuz config hata; 2 saatlik trade 08:00'i geçince funding > 0 | ADR-0011 güncellemesi + operatör onayı (kanonik maliyet değişiyor) |
| 8 | Yeniden üretilebilirlik: `--end`, provenance alanları, kapıda kirli ağaç reddi (M11); sim-time `now` (L5); backtest'te rejim eğitimi yazmasın (L4) | BTC koşusu sonrası `state/` hash'i değişmemeli | L4 `engine/` dosyasına dokunursa ADR-0003 |
| 9 | Kapı scripti: ADR-0011'i kodla (H3), `mean_net_R` (M12), cluster bootstrap ve varyant düzeltmesi (H4, M13), varyant defteri (M10) | hüküm çeviren fixture'lar; sıfır-edge yanlış geçiş < %5 | ADR-0011 revizyonu + operatör onayı |
| 10 | Tek maliyet modeli: `resolve_signals` ve FVG shadow kanonik fonksiyonu kullansın (M6); `compare_live` aynı bazda kıyaslasın (M9) | aynı trade, aynı NET R | forward shadow rakamları değişir; operatöre bildirilir |
| 11 | Golden replay parity testi + CLI tuzak kontrolleri (M9, L12); parity raporu ve ADR etiket düzeltmeleri (L11) | kayıtlı kline + journal ile aynı girişler | canlı journal'dan veri gerekir (operatör sağlar; ham veri repo'ya girmez) |

**PR'lardan sonra:** cache'i yeniden çek, HEAD config ile baseline'ı yeniden üret (tek-sembol ve portföy, $403.55 bakiye, komisyon 0.04 ve 0.05, iki slipaj varsayımı). Bu, bundan sonraki her karşılaştırmanın referans koludur.

Ertelenebilir: L6, L7, L13 (grid ve montecarlo kullanılmıyor; CLAUDE.md gereği ölü kod silinmez, işaretlenir).

Plan-eng-review yöntemine göre not: bu liste 8 dosya eşiğini aşıyor; bu yüzden tek bir büyük PR değil, 11 küçük PR. Yapısal ve davranışsal değişiklik aynı PR'da karışmamalı.

## 5. Yeniden inşa yol haritası

Graphify ve gstack skill'lerinin komutlarını bu adımda çalıştırmadım; aşağıdaki eşleme görev tanımındaki rollere dayanır. `plan-eng-review`'ün yalnız yöntemini okudum.

**Aşama 0: Ölçüm zemini (kod değişikliği yok).**
- Operatör: gerçek taker komisyon kademesini ve son canlı fill'leri (sinyal fiyatı vs gerçek fill, stopPrice vs SL fill) sağlar. Slipaj kalibrasyonu en ucuz ve en değerli bilinmeyen.
- Graphify: `backtest/` ve `engine/` için kod grafiği; her PR öncesi etki alanı.
- Kapı: operatör bu raporu ve PR sırasını onaylar.

**Aşama 1: Backtest'i onar (PR 1-11).**
- Her PR: graphify ile etki analizi, gstack `investigate` ile kök neden, TDD, gstack `review` + repo `/review` (risk yoluna dokunursa `efloud-risk-ops-reviewer` otomatik devreye girer).
- Tasarım gerektirenler (PR 2, 7, 9) için gstack `plan-eng-review`. Bu skill ilk adımda operatöre kapsam sorusu sorar; otomatik koşmaz.
- Kapı: tüm testler yeşil, regresyon defteri temiz.

**Aşama 2: Baseline'ı yeniden üret.**
- `backtest-runner` ajanı: `python -m scripts.prefetch_data`, sonra `python -m backtest.cli single|portfolio --config configs/config.phase2_1k.yaml`.
- Kapı: defter-bakiye değişmezliği tutuyor; golden replay canlı kararlarla eşleşiyor; provenance tam.

**Aşama 3: Hipotez (re-tuning değil).**
- `quant-strategy-analyst` ajanı: tek hipotez, ekonomik gerekçe, beklenen gross R, önceden kayıtlı IS/OOS kesim tarihi ve varyant sayısı. Veri görülmeden commit'lenir.
- Ön eleme: beklenen gross edge, o stop genişliğindeki maliyetin (bugün ortalama 0.39R) üstünde değilse hiç koşma.

**Aşama 4: Offline kapı (ADR-0011).**
- Kapı scripti: IS NET > 0, OOS NET > 0, OOS PF >= 1.30, sembollerin >= %60'ı pozitif. PR-9 sonrası ek olarak bootstrap alt sınırı ve varyant düzeltmesi.
- Dokunulmamış holdout dönemi: bir kez bakılır, başarısızsa hipotez biter.
- Kapı: geçmezse NO-GO, parametre oynanmaz.

**Aşama 5: Forward shadow.**
- Default OFF / shadow-only toggle; canlı emir yok. >= 30 kapanış, kanonik maliyet modeliyle NET > 0. n=30 sıfır edge'de yaklaşık %50 geçer; bu yüzden tek başına yeterli sayılmamalı, offline kapıyla birlikte okunmalı.
- Kapı: ADR-0003 + `efloud-risk-ops-reviewer` + operatör onayı.

**Aşama 6: Canlı.**
- gstack `cso` deploy öncesi; `careful`/`guard` canlı işlemler sırasında; küçük boyutla başla; `python scripts/canary.py`; `compare_live` ile haftalık sapma takibi.
- Kapı: operatör imzası. Emri yalnız motor verir; breaker, position guard ve orphan koruması değişmez.

**Aşama 7:** gstack `retro` ve `docs/handoff/` kaydı.

## 6. Dürüst değerlendirme

**SMC ailesinin pozitif NET edge verme ihtimali düşük.** Bu bir yargı, ölçüm değil; dayanakları:

- Test edilen her varyantta gross yaklaşık sıfır: LuxAlgo slipaj öncesi +0.05R, FVG gross yaklaşık 0, R1 1h ve R2 mitigated-OB gross < 0 (son ikisi hafıza notundan, bu denetimde doğrulanmadı).
- Maliyet bugünkü stop genişliklerinde ortalama 0.39R/trade. NET sıfırı geçmek için yaklaşık +0.4R gross edge gerekiyor; gözlenen bunun onda biri.
- Backtest düzeltmelerinin toplam etkisi tahminen ±0.1R bandında. Slipaj tamamen sıfır varsayılsa bile LuxAlgo -0.108R.
- Aynı 2026 verisi üzerinde çok sayıda varyant denendi. Bundan sonra "geçen" bir SMC varyantının şans eseri geçmiş olma ihtimali, gerçek edge olma ihtimalinden yüksek (H4: 10 varyantta %59-63 yanlış geçiş).

**Re-tuning yerine sırayla test edilmesi gerekenler:**

1. **Slipajı canlı fill'lerden kalibre et.** Tek bir ölçüm, en büyük maliyet kalemini belirsizlikten çıkarır. Sonuç değişmese bile sonraki her stratejinin maliyet tabanını doğru kurar.
2. **Maliyet yapısını değiştiren tasarımlar, sinyal değil.** Maker/limit giriş, daha geniş stop ve daha yüksek zaman dilimi (maliyet/R oranı stop genişliğiyle ters orantılı), daha az ama daha uzun trade. Ölçülmedi; maker girişin tek başına kazancı 0.03-0.04R düzeyinde, yani yalnız başına yetmez.
3. **SMC dışı, ekonomik gerekçesi olan hipotezler.** Örneğin HTF trend/momentum, funding taşıma, kesitsel göreli güç. Bunların edge'i bu repoda ölçülmedi; öneri, aynı sabit harness ve aynı kapıdan geçirilmeleridir.
4. **Yön ve rejim çeşitliliği.** Mevcut pencere %87 LONG ve 41 gün. Yeni her hipotez en az iki rejimi ve iki yönü kapsayan pencerede ölçülmeli.

**Karar önerisi:** girişler duraklatılmış kalsın. Aşama 0-2 (backtest onarımı ve baseline) koşulsuz yapılmaya değer, çünkü hangi strateji gelirse gelsin aynı kapıdan geçecek. SMC varyantlarına yeni tuning turu önermiyorum; onarılmış baseline gross'u hâlâ sıfır gösterirse aile kapatılmalı.