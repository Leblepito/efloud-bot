# Dilim 2: portföy düzeyinde trend — ön kayıt (2026-12-24)

> Durum: **ÖN KAYIT.** Operatör §4 B seçeneğini ve §5'i 2026-12-24'te onayladı. Koşulardan ÖNCE commit + push'lanır;
> koşu sonrası değiştirilmez. Family: `trend-portfolio-daily_top30_2026-12-24`, varyant P1.
> Üst belge: `2026-12-24-four-repo-synthesis-design.md` §6. Yalnız offline araştırma: canlı bot, `engine/`,
> `exchange/` ve `configs/` değişmez.

## 1. Soru

Likit 30 coin'e yayılmış, volatiliteye göre ölçekli long/short trend portföyü masraf sonrası para kazanıyor mu?
Birim, işlem değil portföyün **günlük NET getirisidir**. Tek kural, k = 1.

## 2. Kural (sabit)

| Parça | Değer |
|---|---|
| Sinyal | `sign(close / close[-L] - 1)` ortalaması, L = 20, 60, 120 gün |
| Ağırlık | sinyal / 60 günlük volatilite; portföy %20 yıllık volatiliteye ölçeklenir |
| Tavan | brüt pozisyon en çok 2 × sermaye |
| Karar | pazar kapanışı; uygulama ertesi açılış; hafta içi hedef ağırlık korunur, düzeltmenin masrafı yazılır |
| Evren | her ayın ilk günü, son 30 günün medyan USDT hacmine göre ilk 30; ≥ 121 gün kesintisiz geçmiş |
| Alt sınır | < 20 uygun coin varsa nakit |
| Hariç | stablecoin, itibari para, endeks, hisse/emtia token'ı ve kaldıraçlı token; liste: `docs/research/portfolio_trend_excluded.txt`, fiyat okunmadan yazıldı |
| Delist | arşivdeki tüm semboller dahil; verisi biten coin son kapanışta, masrafla kapanır; hacimsiz gün "veri yok" sayılır |
| Masraf | bacak başına %0.07 komisyon + %0.05 kayma; ayrıca iki kat masrafla rapor |
| Funding | futures: gerçekleşen oranlar; spot dönemi ve arşivde funding dosyası olmayan aylar: 8 saatte %0.01, iki yönde de masraf |

Üç lookback'in ortalaması, "en iyi periyodu seçme" serbestliğini kaldırmak içindir. Değerler yaygın trend
ayarlarıdır; bu veride denenip seçilmemiştir.

> **Koşudan önceki ek (2026-12-24):** funding dosyası eksik aylar (IS'te 4 901 sembol-ayın 48'i) ve delist sonrası
> hacimsiz donmuş mumlar yalnız dosya adlarından fark edildi; tablodaki iki satır hiçbir getiri okunmadan eklendi.
> Aylık arşivde 48 sembolde eksik olan 5 gün (2022-02-26…28, 2022-04-01…02) günlük arşivden tamamlanır.

## 3. Dönemler

| Dönem | Puanlanan günler | Kullanım |
|---|---|---|
| IS (okunmuş) | 2021-03-01 → 2023-08-30, futures | Kod sağlaması ve eleme |
| Spot (trend için okunmamış) | 2019-07-01 → 2021-02-28 | Tek açılış |
| Futures (trend için okunmamış) | 2023-09-01 → 2026-05-31 | Tek açılış |
| Kilitli holdout | 2026-06-08 → 2026-12-05 | Bu dilimde **açılmaz**; indirici 2026-06 ve sonrasını reddeder |

Futures dönemi SMC olayları için daha önce okundu. Kripto fiyat tarihinin genel seyri (2020-21 boğası, 2022
düşüşü) herkesçe biliniyor; "okunmamış" yalnız bu projede trend kuralının orada ölçülmediği anlamına gelir.
Spot dönemi neden var: testin gücü. O dönemde short gerçekte uygulanamazdı, bu yüzden tek başına yetmez (§5.2).

## 4. Güç: önceki %80 kuralı bu veriyle uygulanamaz

Üst belgedeki öneri "güç < %80 ise pencere açılmaz" idi. Tek yönlü %5 testte gereken yıllık NET Sharpe
= 2.49 / √yıl'dır: yalnız futures dönemi (2.75 yıl) için **1.5**, spot ile birlikte (4.4 yıl) **1.18**.

Geçme olasılığı (normal yaklaşım, 200 bin çekiliş; §5'in 1, 2 ve IS koşulları dahil):

| Gerçek NET Sharpe | A: yalnız futures | **B: spot + futures (seçilen)** | C: B + IS Sharpe ≥ 1.18 şartı |
|---|---|---|---|
| 0 (edge yok) | %4.9 | **%2.2** | %0.1 |
| 0.5 | %21 | **%21** | %4 |
| 1.0 | %51 | **%62** | %26 |
| 1.25 | %67 | **%80** | %45 |
| 1.5 | %80 | **%91** | %64 |

**Seçim: B.** Düşük güç sahte GO üretmez (edge yoksa geçme olasılığı %2.2); iyi bir kuralı kaçırma riskini
artırır. C, %80 kuralını harfiyen uygular ama Sharpe'ı gerçekten 1.0 olan bir kuralı dört seferin üçünde eler.
Bedel açıkça kabul edilir: Sharpe 1.0 ise yaklaşık **%38 ihtimalle yanlış "hayır"** alınır ve pencere harcanır.
Tablo kabaca iyimserdir: getiriler normal değildir ve §5.3 dahil değildir.

## 5. Karar kuralı

**IS aşaması:** ortalama günlük NET getiri > 0. Değilse family kapanır, okunmamış dönemler açılmaz.

**Tek açılış, PASS ⇔ hepsi:**
1. İki dönem birlikte: ortalama günlük NET getirinin %95 tek yönlü alt sınırı > 0 (28 günlük blok bootstrap).
2. Her dönemin ortalaması ayrı ayrı > 0. Canlıda yalnız futures işlem görebilir.
3. En iyi 2 coin, sonra kalan getirinin en iyi ayı çıkarılınca toplam NET getiri hâlâ > 0.

Yalnız rapor: Sharpe, en büyük düşüş, yıllara göre getiri, nakitte geçen gün, iki kat masraf.

## 6. Sonuca göre (önceden bağlı)

- **FAIL:** family kapanır; parametre değiştirip aynı dönemlerde yeniden denemek yok.
- **PASS:** canlıya izin DEĞİLDİR. Sıra: ADR-0011 eki (operatör), kilitli holdout'ta tek koşu, default OFF
  gölge modül, sonra ADR-0003 yolu.

## 7. Bilinen sınırlar

1. **Sermaye.** Kayıtlı bakiye ≈ $282. 30 coin ve ≈ 1× brüt pozisyonda coin başına ≈ $9 düşer; ayar emirleri
   borsanın minimum emir tutarının altında kalır. PASS çıksa bile bu bakiyeyle tam portföy işletilemez. Gereken
   en az sermaye PASS sonrası `exchangeInfo` ile hesaplanır.
2. **ADR-0011 uyumu.** Kapı işlem başına R ve 10 canlı sembol ister; portföyde R yoktur. Bu yüzden
   `scripts/edge_gate.py` kullanılmaz ve PASS, ADR-0011 GO'su sayılmaz.
3. Emir defteri derinliği modellenmez; %0.05 kayma bir varsayımdır (iki kat masraf raporu bunun içindir).
4. Likidasyon ve teminat modellenmez; brüt 2× tavan bunun yerine geçer.

## 8. Operatör kararı

§4'teki **B** (güç %62, sahte GO %2.2) ve §5'teki karar kuralı 2026-12-24'te onaylandı. Okunmamış dönemlerin
açılışı (IS PASS sonrası) ayrıca sorulur.
