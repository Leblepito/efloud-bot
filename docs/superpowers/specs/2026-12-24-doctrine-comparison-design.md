# Doktrin karşılaştırması — operatör belgeleri ile mevcut doktrin

> Durum: karşılaştırma ve ölçüm bitti. §4 operatör onayıyla (2026-12-24) kodlandı, varsayılan kapalı; canlı bot değişmez.
> Belgeler: ajan ekibi, referans videolar (u2Algo-Trade `docs/reference/` ile birebir aynı), house edge sentezi, "complete trading system".

## 1. Sonuç

İşlem fikri büyük ölçüde aynıdır: üst zaman dilimi yönü, likidite süpürme, OB/FVG girişi, yapı stopu, TP1'de yarım
kâr + başa baş. Ayrıldıkları yer risk ve kabul ölçütüdür. **Hiçbir taraf kârlılığı kanıtlanmış bir setup sunmuyor**;
bu yüzden sisteme yeni giriş stratejisi alınmaz. Belgelerin riski **azaltan** üç kuralı yeni bot için adaydır.

## 2. Giriş setup'ları

u2Algo-Trade defteri: reçete × zaman dilimi tekil, search n ≥ 30 ve validation n ≥ 15. Değerler medyan NET R / işlem.

| Belge fikri | Koşu | Search | Validation | İkisi de pozitif |
|---|---|---|---|---|
| Po3 / Asya aralığı | 9 | −0.140 | −0.124 | 0 |
| Kırılım + geri test | 10 | −0.104 | −0.160 | 0 |
| Üst zaman dilimi süpürme | 6 | −0.219 | −0.130 | 0 |
| Haftalık / aylık açılış geri alımı | 6 | −0.154 | −0.004 | 0 |
| Önceki gün aralığı sapması | 5 | −0.251 | −0.273 | 0 |
| Sıkışma kırılımı | 5 | −0.171 | −0.106 | 0 |
| 4h fitil reddi | 112 | −0.042 | −0.091 | 19 |
| Pin + süpürme | 162 | −0.024 | +0.042 | 47 |

- Pin + süpürmenin açılan iki holdout'u: −0.50 R (n=51) ve −0.85 R (n=19).
- 4h fitilin kalan şampiyonu 2021–2022'de **FAIL**: −0.099 R, n=120 (`docs/research/2026-12-24-wick-4h-replication-result.md`).
- Yeterli örneklemli 315 koşuda medyan kazanma oranı %32'dir (belge %45 varsayar). Search ve validation'ın ikisinde de
  +0.35 R'ye ulaşan koşu yoktur.
- Mevcut doktrin (15m CHoCH/BOS → FVG) da offline kapıda kaldı: NET −0.20 / −0.26 R (`docs/STRATEGY_INTENT.md`).

## 3. Kural kural

| Konu | Belgeler | Bugün efloud-bot | Karar |
|---|---|---|---|
| Üst zaman dilimi yönü, kapanmış mum, yapı stopu, TP1 %50 + başa baş | var | var | Aynı |
| Runner (50/25/25, iz süren stop) | var | TP2'de kapanır | Alma: yönsüz fiyatta katkısı +0.008 R ± 0.006; iz süren stop validation'da 2/2 kötü |
| İşlem başına risk | %2 | sabit $500 notional (`config:46`) | Alma: +0.35 R avantajla bile 200 işlemde %76 olasılıkla %15'i aşan düşüş (belgenin boyut küçültme kuralı uygulanmadan). Yeni bot için %0.25 |
| Aynı yönde en çok 2 pozisyon, korelasyonlu coinler tek bahis | var | portföy genelinde sınır yok; `engine/risk/correlation.py` bağlı değil | **Aday** |
| Aynı anda en çok 3 pozisyon | 3 | 10 (`config:275`) | **Aday** (yeni bot config'i) |
| Düşüşte yarım boyut | %15'te | haftalık %25'te durur (`config:375`) | **Aday** |
| Günlük zarar durdurma | %6 | %10 (`config:374`) | Yeni bot config'inde %6 |
| Q3 0.3x / Q4 1.5x | var | yok | Alma: ölçümde NET'i kötüleştirdi; Q4 büyütmesi riski artırır |
| Kabul ölçütü: 20 işlemde > +0.2 R | var | ADR-0011 | Alma: avantajsız setup %19 geçer, 7 setup'tan en az biri %77 geçer. +0.10 R'yi görmek ≈ 1300 işlem ister |
| Haftalık kazanana ağırlık, genetik ayar | var | yok | Alma: overfit üretir |
| LLM'in emir onaylaması / TradingView'den emir | var | yasak (ADR-0002) | Alma. TradingView + Claude yalnız analiz için |
| Yıllık %200–300 | iddia | — | Dayanak yok |

Belgelerde düzeltilmesi gerekenler: FVG tanımı ters yazılmış; Po3 yön eşlemesi kendi süpürme kuralıyla çelişiyor;
Pine v5 geçiyor (repo v6 ister).

## 4. Kodlanan kurallar

Yeni bot için, `safety:` altında, **varsayılan kapalı** ve yalnız **sıkılaştıran** üç kontrol:

1. `max_same_direction`: tüm semboller genelinde aynı yöndeki açık pozisyon sınırı (girişler piyasa emri). Öneri 2.
2. `drawdown_half_size_pct`: tepe bakiyeden bu kadar düşünce yeni giriş boyutu yarıya iner. Öneri 15.
3. Yeni bot profili `configs/risk_profile.new_bot.yaml`: risk %0.25, en çok 3 pozisyon, günlük %6. V1 config'i değişmez.

Tepe bakiye haftalık tabanlamadan ve manuel reset'ten etkilenmez. PubSub yolu bu kuralları uygulayamadığı için, kurallar
açıkken oradan gelen girişler reddedilir. Risk incelemesi: APPROVE. Bilinen sınırlar: tepe yalnız `breaker.json`'da
tutulur (dosya kaybolursa `starting_balance`'tan başlar); para çekme düşüş sayılır; bot'un tanımadığı borsa pozisyonları
sayılmaz (`max_open_positions` ile aynı eski boşluk).

Mevcut breaker, position guard ve orphan koruması aynen kalır; bakiye okunamazsa yeni giriş reddedilir. Bir botta
açmak ayrı operatör kararıdır (ADR-0003). Bu kontroller zararı küçültür, **avantaj üretmez**: 4h fitil ailesi ve diğerlerinde
yön başına sınırın NET etkisi ortalama +0.01 R'dir (17 eşleşme).

**Yeni bot ne zaman açılır:** ancak bir strateji ADR-0011 kapısını geçince. Bugün böyle bir strateji yok.

## 5. Elenen seçenekler

- *Belgeleri olduğu gibi almak:* setup'lar ölçümde negatif, risk 8 kat fazla.
- *Hiçbir şey almamak:* aynı yöne 10 korelasyonlu pozisyon açabilen boşluk yeni bota da taşınır.
