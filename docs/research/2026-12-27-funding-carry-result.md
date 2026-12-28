# Sonuç — funding taşıma: spot long + futures short (2026-12-27)

**ADAY: dört varyant da ön kayıtlı beş ölçütü geçti; kurala göre F1 (BTC + ETH, hep açık) seçildi.** Kazanç gerçek
görünüyor ama küçük: yıllık +7.2 %, aylık +0.58 %. Aylık %7–10 hedefiyle ilgisi yoktur. Canlıya bir şey
eklenmedi; saklı dönem açılmadı.

> Ön kayıt: `docs/research/2026-12-27-funding-carry-spec.md` (`a42ecda`, koşudan önce push'landı).
> Araç: `tools/funding_carry_study.py`, `backtest/funding_carry.py`. Family: `funding-carry_1d_DEV-2021-03-01_2023-08-30`, k = 4.
> Ham çıktı: `docs/research/outputs/2026-12-27-funding-carry/dev.json`.

| id | Kural | Yıllık NET | Aylık NET | 1. / 2. yarı (toplam) | En büyük düşüş | İki kat masraf, yıllık | Likidasyon | Karar |
|---|---|---|---|---|---|---|---|---|
| F1 | BTC + ETH, hep açık | +7.2 % | +0.58 % | +14.9 % / +3.5 % | -0.6 % | +6.8 % | 0 | ADAY |
| F2 | BTC + ETH, funding eşikli | +5.4 % | +0.44 % | +12.5 % / +1.3 % | -0.6 % | +4.2 % | 0 | ADAY |
| F3 | İlk 30, 7g funding | +6.2 % | +0.50 % | +14.6 % / +1.5 % | -1.6 % | +3.5 % | 12 | ADAY |
| F4 | İlk 30, 30g funding | +6.6 % | +0.53 % | +15.9 % / +1.2 % | -2.5 % | +5.1 % | 12 | ADAY |

F1 çeyrekler: 2021Q1 +2.5 % · 2021Q2 +5.6 % · 2021Q3 +1.9 % · 2021Q4 +3.2 % · 2022Q1 +0.6 % · 2022Q2 +0.3 % · 2022Q3 -0.1 % · 2022Q4 +0.4 % · 2023Q1 +1.5 % · 2023Q2 +1.0 % · 2023Q3 +0.7 %.

## Okuma

1. **En basit kural en iyisi.** Eşikle girip çıkmak (F2) ve altcoin seçmek (F3, F4) masrafı artırdı, getiriyi değil.
   F3 ve F4'te 12'şer kez short likide oldu; F1'de hiç olmadı.
2. **Kazancın çoğu 2021'den.** F1'in ilk yarısı +14.9 %, ikinci yarısı +3.5 % (yıllık ≈ +2.8 %). BTC funding'i 2021 ilk
   çeyrekte yıllık %37 iken 2022'de %3–5 idi. Bugünkü oran bu sonucu belirler; geçmiş ortalama değil.
3. **Sağlama:** ham funding toplamı × 2/3 sermaye = %17.4 brüt; motorun bileşik NET sonucu +18.9 %. İkisi uyumlu.

## Tabloda görünmeyen riskler

- **Sharpe (8.5) aldatıcıdır.** Borsa iflası, para çekme durması, USDT'nin değer kaybı ve API kesintisi modelde yok.
  Bu stratejide kayıp günlük dalgalanmadan değil, böyle bir tek olaydan gelir.
- İki bacağın aynı anda dolduğu varsayıldı. Günlük en yüksek ile likidasyon sınandı; mark price kullanılmadı.
- İkinci yarının getirisi, aynı dönemin kısa vadeli dolar faizinin altında olabilir (faiz burada ölçülmedi).
- DEV'in funding'i S2 çalışmasında görülmüştü; bu sonuç bağımsız kanıt değildir.

## Ölçek

$270 bakiyede yıllık kazanç ≈ $19. Coin başına ≈ $90 düşer; BTC futures'ın asgari emir büyüklüğü sınırda kalabilir.
Bot yalnız futures işler; spot bacağı, iki bacağı eşleyen emir mantığı ve yeni guard'lar gerekir.

## Sonraki adım (operatör kararı; ölçütler şimdiden sabit)

Saklı dönem 2023-09-01 → 2026-05-31 yalnız **F1** için, tek kez, aynı masrafla okunur. **PASS** ⇔ hepsi: NET yıllık ≥ %5;
günlük ortalamanın %95 tek yönlü alt sınırı > 0; en büyük düşüş ≤ %10; iki kat masrafta NET > 0. FAIL olursa family
kapanır. PASS canlı izni değildir (ADR-0003, ADR-0011).

## Ek — saklı dönem okuması (2026-12-27): FAIL, family kapandı

Yalnız BTC ve ETH, 2023-09-01 → 2026-05-31, tek okuma (`6d0fcc0`). Yetki: operatörün "önerdiğin şekilde devam et, sorma"
talimatı. NET yıllık **+4.94 %** (eşik %5), en büyük düşüş -0.5 %, alt sınır > 0, iki kat masrafta pozitif. Dört ölçütten
üçü geçti, getiri ölçütü 0.06 puanla kaldı. Eşik sonradan değiştirilmedi. 2026'nın ilk iki çeyreğinde getiri sıfır (-0.01 %,
+0.01 %): bugün için pratik değeri de yok. Diğer coin'lerin saklı dönemi kapalı kaldı.
