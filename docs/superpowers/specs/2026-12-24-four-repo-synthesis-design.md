# Dört repo sentezi: trade botu için hedef tasarım (2026-12-24)

> **Durum:** Dilim 1 (kapı güvenceleri) bu PR'da kodlandı. Dilim 2 ve sonrası operatör kararı bekler.
> **Girdi:** `efloud-bot` `bf6e149`, `u2Algo-Trade` `7fb03d9`, `u2Algo` `478ca62`, `smc-engine` `90d1670`.
> **Canlı etki:** yok. `engine/`, `exchange/`, `configs/` ve canlı emir yolu değişmedi.

## 1. Sonuç

Dört repoda da kendi dışarıda-tutulan testini geçmiş bir strateji yok. Bu yüzden "en iyi stratejiyi taşıma"
seçeneği bugün yoktur. Taşınmaya değer olan, sahte edge'i yakalayan doğrulama yöntemidir. Hedef tasarım:
efloud-bot'un motoru ve guard'ları kalır, kapı güçlenir, strateji yuvası bir aday kapıyı geçene kadar boş kabul edilir.

Entegrasyon hedefi `efloud-bot`'tur: dört repo içinde son commit'i en yeni olan (2026-12-07 17:56 +03) ve canlı
emir yolu ile guard'ları taşıyan repodur.

## 2. Ölçülmüş strateji sonuçları

| Repo | Aday | Sonuç | Kaynak |
|---|---|---|---|
| efloud-bot | Canlı SMC v2 + LuxAlgo | OOS NET −0.50 / −0.58 R (komisyon %0.05 / %0.07, n=275); komisyon ve funding öncesi OOS −0.31 R, tüm pencere −0.23 R (n=541) | `collab/outputs/claude-code/2026-12-06-baseline-after-backtest-fixes.md`; OOS −0.31 aynı raporun `result.json` dosyalarından hesaplandı |
| efloud-bot | CHoCH/OB/FVG, 3 family, 10 varyant | Hepsi ön kapıda kaldı | `docs/research/2026-12-06-*-result.md` |
| efloud-bot | T3: 4h Donchian 120 | Brüt +0.117 R, NET +0.041 R, alt sınır −0.078 (n=557); ön kapı FAIL | `docs/research/2026-12-06-trend-breakout-result.md` |
| u2Algo-Trade | e1 5m şampiyonu | Validation +0.125 R → holdout **−0.499 R** (n=51) | `research/holdout/e1-selection.md` |
| u2Algo-Trade | e3 5m şampiyonu | Search +0.463, validation +0.282 → holdout **−0.847 R** (n=19) | `research/holdout/e3-selection.md` |
| smc-engine | 6 dedektörlü SMC, 18 kombinasyon | Pencereler arası ölçütü geçen 0/18; ATR filtresi ve D1 EMA50 bias bunu değiştirmedi (bias: P3 iyileşti, P2 bozuldu) | `docs/superpowers/specs/2026-05-23-atr-volatility-regime-filter-design.md`; commit `90d1670` |
| u2Algo | EW-SMC, efloud portu | Repoda NET-cost OOS ölçümü bulunamadı | — |

## 3. Her repodan ne alınır

| Repo | Alınan | Alınmayan ve nedeni |
|---|---|---|
| efloud-bot | Motor, breaker, position guard, orphan koruması, kanonik maliyet, backtest, varyant defteri: **temel** | — |
| u2Algo-Trade | Eşli hafta-blok bootstrap; küçük alt-küme kesimi kuralı; holdout açılış defteri: **Dilim 1** | Reçeteler (holdout negatif); reçete motoru (ikinci motor = ikinci parite sorunu); executor (canlı `OrderManager` zaten var) |
| smc-engine | Pencereler arası tutarlılık okuması: **Dilim 1**, OOS ay kırılımı (yalnız rapor) | 6 dedektör (aynı SMC tezi, 0/18); `MainnetGuard` (efloud-bot'ta kendi `MainnetGuard`'ı var, `engine/safety/guard.py`); `KillSwitch` (ikinci durum makinesi). **Kapsanmayan farklar aşağıda** |
| u2Algo | Şimdilik kod yok | `bot/efloud/*` bu motorun eski portudur; `PortfolioRiskManager` tahsisleri ölçümsüz sabitlerdir. Web/ürün katmanı ayrı bir iştir |

`KillSwitch`'in iki davranışı efloud-bot'ta yoktur: ardışık kayıpta elle sıfırlanana kadar kilit (burada 120 dk
duraklama) ve reconcile uyumsuzluğunda kilit (burada orphan için log + koruma SL'i). Mutlak bakiye tabanı kodda var,
canlı config'te kapalı (0). 2026-12-26'da varsayılan kapalı olarak eklendi (§9).

u2Algo-Trade'den Dilim 2 ön kaydına yazılacak üç kural (kod değil, süreç):

- **Yoğunlaşma testi:** en iyi 2 sembol, sonra en iyi ay çıkarılınca kazanç kayboluyorsa aday geçmez.
- **Eşik kaynağı:** filtre eşiği kayıp tablosundan okunmaz; koşudan önce sabitlenmiş bir kaynaktan gelir.
- **Limit dolumu:** fiyat seviyeyi *geçince* dolmuş sayılır. `tools/choch_ob_event_study.py` dokunuşta doldurur, yani
  iyimserdir. O family iyimser dolumla bile ön kapıda kalmıştı.

## 4. Seçenekler

| | Yaklaşım | Artı | Eksi |
|---|---|---|---|
| **A (seçilen)** | efloud-bot'u koru, doğrulama yöntemini taşı | Küçük diff, canlı risk yok, sahte GO azalır | Tek başına kâr üretmez |
| B | u2Algo-Trade reçete motorunu efloud'a göm | Hızlı varyant üretimi | İki motor; hızlı varyant üretimi tam da iki holdout'u kaybettiren süreç |
| C | Sıfırdan yeni birleşik bot | Temiz mimari | Test edilmiş guard ve olay geçmişi kaybolur, edge sorunu aynen kalır |

## 5. Dilim 1: `scripts/edge_gate.py`

İlk üçü kapıyı yalnız sıkılaştırır, dördüncüsü yalnız rapordur. `verdict_adr_as_written` ve ADR-0011 eşikleri değişmez.

1. **Eşli fark (`oos_paired_baseline_lb`).** Aday ve baz aynı hafta çekilişiyle puanlanır; ortalama NET R farkının
   tek yönlü 0.05/k alt sınırı > 0 olmalıdır. Eskiden yalnız nokta tahmini karşılaştırılıyordu, yani tek şanslı
   hafta "bazdan iyi" demeye yetiyordu. Bir kolda OOS işlem yoksa FAIL.
2. **Alt-küme kesimi (`not_small_subset_cut`).** IS işlemlerinin en çok %5'i yeni ve bazdan 1–29 işlem çıkarılmışsa
   FAIL. Eşleme (sembol, yön, giriş zamanı) iledir. Çıkış değişikliği (0 çıkarma) ve yeni setup ailesi etkilenmez.
   Kural tek başına yeterli değildir: u2Algo-Trade'in e3 şampiyonundaki dört kesimden yalnız birini engellerdi.
3. **Holdout kilidi.** Spec `holdout_start` ve `holdout_ledger` verirse, holdout'a uzanan pencere defterde bu
   family'nin açılış satırı yoksa girdi hatasıdır (çıkış 3). Aynı `holdout_start` tarihini açan farklı family sayısı
   k'ye alt sınır olur; family başına varyant defteri bu tekrarı görmüyordu. Sınır: eşleşme birebir tarihtir. Bir gün
   kaydırılmış bir holdout neredeyse aynı veriyi okur ama k'yi artırmaz; tarih bu yüzden family'ler arasında sabit tutulur.
4. **`info.oos_by_month`.** Yalnız rapor; eşik yoktur.

Kanıt: `tests/backtest/test_edge_gate.py`.

**Sınır:** `holdout_start` isteğe bağlıdır; yazmayan spec kilitlenmez. Zorunlu yapmak kayıtlı eski spec'leri
bozardı; bu, ADR-0011 revizyonuyla birlikte operatör kararıdır. Olay çalışması araçları (`tools/*_event_study.py`)
kendi pencere kesimini kullanır ve bu kilitten geçmez.

## 6. Sonraki hipotez: T3'ü aynen tekrarlamak önerilmez

Kayıttaki öneri, T3'ü değiştirmeden `[2023-09-01, 2026-06-08)` penceresinde tekrarlamaktı. IS işlemlerinden
(gün kümeli bootstrap, n=557, sd 1.78 R) hesaplanan standart hata bu pencere için ≈ 0.089 R'dir (işlem sıklığı ve
oynaklık aynı kalırsa). Normal yaklaşımla geçme olasılıkları:

| Gerçek brüt etki | Mevcut ön kapı koşulu (brüt ≥ +0.25 R) | Yalnız %95 alt sınır > 0 |
|---|---|---|
| +0.117 R (ölçülen) | %7 | %37 |
| +0.15 R | %13 | %52 |
| +0.25 R | %50 | %88 |

Etki gerçek olsa bile test büyük olasılıkla "hayır" der ve Donchian olayları için hiç okunmamış pencere (SMC olayları için okundu) harcanır. NET etki (+0.041 R)
daha da küçüktür: alt sınırın sıfırı geçme olasılığı %12. Tablo iyimserdir: işlemler 40 güne kadar açık kalabilir ve
haftalık/aylık kümelemede standart hata ≈ 0.10 R olur; orta sütun da ön kapının yalnız bir koşuludur.

**Öneri (Dilim 2):** önce testin gücü artırılır, sonra pencere bir kez açılır.

- Birim işlem yerine **portföyün günlük NET getirisi**; volatiliteye ölçekli pozisyon, sabit 3R hedef yok.
- 10 yerine ≥ 30 likit sembol; seçim giriş tarihindeki hacimle yapılır (hayatta kalma yanlılığı olmasın,
  delist olanlar dahil).
- Tek ön kayıtlı kural (k = 1). Güç hesabı spec'e yazılır; beklenen etkide güç < %80 ise pencere açılmaz.
  **(Güncelleme: bu eşik eldeki veriyle Sharpe ≥ 1.18–1.5 ister; yerine önerilen kural ve gerekçesi
  `2026-12-24-portfolio-trend-design.md` §4'te.)**
- Geliştirme yalnız zaten okunmuş IS penceresinde (`2021-03-01 → 2023-08-31`).

Bu bir hipotezdir; edge vaat etmez. Veri `data.binance.vision` arşivindedir ve bulut ortamından
`s3-ap-northeast-1.amazonaws.com` üzerinden listelenebildiği 2026-12-24'te doğrulandı.

## 7. Yol haritası

| Dilim | İş | Kapı |
|---|---|---|
| 1 | Kapı güvenceleri (bu PR) | Operatör merge |
| 2 | Portföy-trend ön kaydı + güç hesabı, ardından tek koşu | Operatör onayı; kural: `2026-12-24-portfolio-trend-design.md` §4–5 |
| 3 | Geçerse: ayrı strateji modülü, default OFF, gölge | ADR-0011 offline + ≥ 30 forward kapanış |
| 4 | Kademeli canlı ($25 → $50) | ADR-0003: risk-ops + operatör |

Dilim 2 kalırsa sonuç "bu sinyalle bot işletilmez"dir; motor ve guard'lar bir sonraki hipotez için hazır bekler.

## 8. Açık operatör kararları

1. **V1 yeni girişleri.** Son kayıt (`collab/STATUS.md`, K1): 2026-12-06 15:22 UTC'de operatör kararıyla "sonraki
   oturuma kadar" yeniden açıldı. Aynı günün düzeltilmiş ölçümü NO-GO. Öneri: yeniden durdurmak (runbook §6).
2. ~~**Dilim 2** başlasın mı?~~ Koştu ve 2026-12-24'te kapandı: `docs/research/2026-12-24-portfolio-trend-is-result.md`.
3. ~~ADR-0011 revizyonu (bu güvenceler dahil) kabul edilsin mi?~~ Operatör 2026-12-26'da kabul etti (seçenek B).

## 9. Kalan parçaların entegrasyonu (2026-12-26)

Operatör kararı: dört repo analizinin sonucu `efloud-bot` içine alınır, geliştirme yalnız burada yapılır.

| Kaynak | Eklenen | Davranış |
|---|---|---|
| smc-engine `KillSwitch` | `safety.consecutive_loss_halt_limit` | Son 7 günde bu kadar ardışık kayıp yeni girişleri kilitler. 120 dk'lık duraklama aynen kalır ve seriyi sıfırlamaz; seriyi yalnız onaylı kayıpsız işlem ya da elle sıfırlama bitirir |
| smc-engine `ReconcileLoop` | `safety.halt_on_unknown_position` | Botun tanımadığı borsa pozisyonu art arda iki reconcile'da görülürse yeni girişler kilitlenir. Açık pozisyonlara ve orphan korumasına dokunmaz |
| u2Algo-Trade yoğunlaşma kuralı | `info.oos_concentration` (`scripts/edge_gate.py`) | En iyi 2 sembol ve en iyi ay çıkarılınca kalan OOS ortalama NET R; yalnız rapor |

İki kilit **varsayılan kapalıdır** ve canlı config'te yoktur; `configs/risk_profile.new_bot.yaml` açar (10 kayıp / açık).
Kilit `POST /breaker/reset` ile kalkar; tanınmayan pozisyon hâlâ duruyorsa sonraki reconcile yeniden kilitler.

smc-engine'den farklar ve nedeni:

- Orada 3 kayıp kilitler. %35 kazanan bir stratejide 3 kayıplık seri sıradandır; 10 kayıplık seri ortalama ≈ 210 işlemde bir gelir.
- Orada her uyumsuzluk ilk görüşte kilitler. Burada borsada TP/SL ile kapanan pozisyon ve eksik koruma emri zaten otomatik
  işlenir; ilk görüşte kilit, henüz kayda geçmemiş girişi yanlış alarm sayardı.

Sınırlar: 7 günden eski kayıplar sayılmaz (az işlem açan stratejide kilit geç gelir); tanınmayan pozisyon sembol
bazında bulunur, yani bilinen sembolde elle artırılmış miktar ya da ters yön görülmez (`reconcile()`'ın eski sınırı).

Bundan sonra taşınacak kod kalmadı: kalan maddeler (§3) ölçümde kaybeden stratejiler ya da burada zaten olan işlevlerdir.
Yoğunlaşmayı kapıda **şart** yapmak ADR-0011 değişikliğidir ve operatör kararı ister.
