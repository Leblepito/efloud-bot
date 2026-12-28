# Ön kayıt — strateji merdiveni (2026-12-27)

> Durum: **ÖN KAYIT**. Hiçbir sonuç görülmeden commit + push'lanır; koşudan sonra değiştirilmez.
> İstek (operatör): dört dış repodan yararlanarak farklı algoritmaları sırayla dene, her kurulumu öncekiyle
> karşılaştır, işe yarayan parçayı sonrakine ekle; hedef backtest'te aylık %7–10.
> Family: `strategy-ladder_1d_top30_DEV-2021-03-01_2023-08-30`.

## 1. "Hedefe ulaşana kadar dene" neden durma kuralı değil

Yeterince deneme yapılırsa her hedef geçmişte tutturulur; bu, geleceği değil geçmişi ezberlemektir. Bu yüzden
deneme listesi ve kabul kuralı önceden sabittir, liste bitince durulur. %7–10 hedefi **sonuç olarak ölçülür**
(§6): bulunan kurulum o getiriye hangi kaldıraç ve hangi düşüşle ulaşır.

## 2. Veri ve dönemler

- Binance USD-M günlük arşiv, delist olanlar dahil; evren `backtest/portfolio_trend.py::universe` (aylık, ilk 30).
- **Geliştirme (DEV):** 2021-03-01 → 2023-08-30. Trend kuralı (S0) bu dönemde daha önce görüldü (Sharpe 0.14).
  Yarılar: 2022-05-31'e kadar / sonrası.
- **Saklı:** 2023-09-01 → 2026-05-31. Bu çalışmada açılmaz; araç 2023-08-30 sonrasını reddeder.
- Dürüstlük notu: 10 canlı coin'in 2023-09 sonrası günlük seyri önceki çalışmalarda görüldü. Saklı dönem bu
  evren ve bu kurallar için okunmadı, ama hiç bilinmiyor sayılmaz.

## 3. Hesap

Karar pazar kapanışında, işlem pazartesi açılışında. Ağırlık = skor / 60 günlük oynaklık, portföy oynaklığı
yıllık %20'ye ölçeklenir, brüt ≤ 2. Yalnız karar gününde işlem yapılır. Masraf bacak başına %0.12, stop
çıkışında ek %0.10, gerçekleşen funding (bilinmiyorsa 0.03 %/gün gider). Stop ve hedef gün içi en yüksek/en
düşükle sınanır; ikisi aynı gün değerse **stop sayılır**, açılış seviyeyi geçtiyse açılıştan çıkılır.
Çıkan coin sonraki karara kadar boştur.

## 4. Merdiven (en çok 24 deneme)

**Kabul kuralı:** yeni kurulum, mevcut kuruluma göre NET Sharpe'ı DEV'de ≥ 0.10 **ve** iki yarının her birinde
> 0 artırırsa kabul edilir; yoksa atılır.

| Aşama | Denemeler |
|---|---|
| 1. Tek sinyaller | S0 trend 20/60/120 · S1 kesitsel momentum 30g · S2 funding taşıma 7g · S3 kısa dönüş 7g · S4 düşük oynaklık · S5 Donchian 55/20 · M1 ridge · M2 LightGBM |
| 2. Birleştirme | Kalan sinyaller, tek başına Sharpe sırasıyla, birer kez skor ortalamasına eklenir (≤ 7) |
| 3. SL / TP | Stop 2, 3, 4 × ATR20; seçilen stopla TP 2R, 4R; seçilen stop iz süren (6). Hiçbir stop kabul edilmezse TP/iz süren denemeleri 3 × ATR ile koşulur |
| 4. Koruma | Düşüş freni (zirveden %10 altında yarım boyut) · BTC 200g ortalama yön filtresi · ağırlık değişimi < %25 ise işlem yok |

Başlangıç: iki yarısı da pozitif olan sinyallerden en yüksek Sharpe; yoksa zayıf yarısı en iyi olan.
S1–S4 evren içinde sıraya çevrilir ([-1, 1]). M1/M2: hedef sonraki 7 günlük getirinin kesitsel sırası; her ay,
yalnız etiketi kapanmış geçmiş günlerle yeniden eğitilir. Hiperparametre araması yoktur.

## 5. Dört repodan alınan fikirler (kod kopyalanmaz)

| Repo | Alınan | Neden sınırlı |
|---|---|---|
| nautilus_trader | Gün içi mum sırası ve boşlukla dolum kuralı (§3) | Motoru taşımak edge üretmez |
| qlib | Alpha158 türü özellikler, kayan eğitim, sıra hedefi (M1, M2), devir sınırı | Hisse senedi verisi/ayarları taşınmaz |
| freqtrade | Stop, iz süren stop, hedef, MaxDrawdown koruması | GPL-3: yalnız fikir |
| TradingAgents | Denenmez | LLM geçmişi eğitim verisinden bilir, backtest'i ileriye bakar; ayrıca model emir vermez (ADR-0002) |

## 6. Rapor

Her deneme: NET Sharpe, yarılar, aylık ortalama, en büyük düşüş, devir. Final kurulum için: deneme sayısına göre
düzeltilmiş Sharpe olasılığı (DSR), iki kat masraf, aylık %7 ve %10 için gereken çarpan ve o çarpandaki düşüş.
Kontrol: aynı motorla 200 rastgele haftalık sinyal; 24 rastgele denemenin en iyisinin beklenen Sharpe'ı.

## 7. Saklı dönem (ayrı operatör kararı, tek okuma)

Yalnız **tek final kurulum** okunur ve ancak DSR ≥ 0.90 ise önerilir. PASS ⇔ hepsi: günlük NET ortalamanın %95
tek yönlü alt sınırı > 0; en iyi 2 coin ve sonra en iyi ay çıkarılınca toplam NET > 0; Sharpe ≥ DEV Sharpe'ının
yarısı. PASS canlı izni değildir: ADR-0011 ve ADR-0003 yolu geçerlidir.
