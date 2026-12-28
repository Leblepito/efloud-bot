# Sonuç — portföyün 180 günlük bakışı (2026-12-28): P1 ve N3 ELENDİ

> Operatör kararı: "Haziran-Kasım'ı aç". Kurallar (`04ce34b`) ve kripto listesi (`0e50b2b`) okumadan önce push'landı.
> Pencere 2026-06-01 → 2026-11-30, 183 gün, 658 coin (17'si yeni). Ham çıktı: `outputs/2026-12-28-portfolio-look/look.json`.

| | NET toplam (bileşik) | NET Sharpe | En büyük düşüş | Karar |
|---|---|---|---|---|
| **P1 — üçü birlikte** | **−1.1 %** | −0.13 | −9 % | **ELENDİ** |
| **N3 — alıcı payı** | **−0.7 %** | +0.03 | −15 % | **ELENDİ** |
| S4 + 2 ATR | −8.7 % | −0.67 | −18 % | (parça) |
| N1 — listelenme short | +3.9 % | +0.45 | −11 % | (parça) |

- Ölçüt "NET toplam ≤ 0" idi. N3 sınırda: bileşik −0.7 %, basit toplam +0.3 %. Koddaki tanım (bileşik) okumadan önce yazılmıştı ve değişmedi.
- P1 iki kat masrafta −2.7 %; en iyi 2 coin ve ay çıkınca −10.6 %. İlk 3 ay pozitif, son 3 ay negatif.
- 183 gün tek başına zayıf kanıttır (Sharpe standart hatası ≈ 1.4): "kural kesin çalışmıyor" demez, "para yatırmaya değer kanıt yok" der.

## Aylık %7–10

Boyutu büyütmek bu pencerede zararı büyüttü (P1 3×: aylık −0.9 %, düşüş −26 %). Üç pencerenin hepsinde aylık ≥ %7 ve düşüş ≥ −35 %
veren boyut yok. Hedef bu kural ailesiyle **karşılanamıyor**.

## Karar

P1 ve N3 family'si kapandı. İleri kayıt **kurulmaz** (`docs/runbooks/portfolio-shadow.md` başındaki not). N1'i bu sonuçtan sonra tek
başına seçmek yeni bir geriye dönük seçim olur; yapılmaz. Bu kurallar için görülmemiş geçmiş veri kalmadı.
