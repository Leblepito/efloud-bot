# Sonuç — fiyat dışı bilgi ve birleşik portföy (2026-12-27)

**ADAY YOK, ama bugüne kadarki en iyi iz bu.** Birleşik portföy P1 beş ölçütün dördünü geçti; deneme sayısına göre
düzeltilmiş güven (DSR) 0.75, eşik 0.90. Ön kayda göre saklı dönem **açılmadı**, bota kod eklenmedi.

> Ön kayıtlar (ikisi de koşudan önce push'landı): `2026-12-27-new-information-spec.md` (`7f2b08b`),
> `2026-12-27-combined-portfolio-spec.md` (`03736c8`). Araç: `tools/new_information_study.py`,
> `backtest/new_information.py`. Toplam deneme 34. Pencere 2021-03-01 → 2023-08-30 (N4, N5: 2021-12-19'dan).

| Kural | NET Sharpe | 1. / 2. yarı | Aylık NET | En büyük düşüş | DSR (≥ 0.90) | Karar |
|---|---|---|---|---|---|---|
| N1 — Yeni listelenende short + BTC long, 30 gün | +1.14 | +0.69 / +1.64 | +1.90 % | -12 % | 0.65 | geçmedi |
| N2 — Aynı, 90 gün | +0.64 | -0.02 / +1.74 | +1.64 % | -41 % | 0.34 | geçmedi |
| N3 — Alıcı payı yüksek olan long | +0.76 | +1.36 / +0.18 | +1.20 % | -19 % | 0.42 | geçmedi |
| N4 — Açık pozisyonu artan short | -0.83 | -1.06 / -0.61 | -1.58 % | -34 % | 0.01 | geçmedi |
| N5 — Kalabalık long olan short | +0.90 | +1.27 / +0.53 | +1.50 % | -18 % | 0.50 | geçmedi |
| **P1 — N1 + N3 + S4/2 ATR, eşit pay** | +1.42 | +1.36 / +1.47 | +1.44 % | -10 % | 0.75 | geçmedi |

P1 iki kat masrafta da pozitif (toplam +36 %, normalde +45 %); en iyi 2 coin ve en iyi ay çıkarılınca
+26 %. Günlük ortalamanın %95 alt sınırı > 0 (tek deneme sayılırsa). Parçaların korelasyonu −0.08 … +0.09.

## Okuma

1. **N1 en güçlü parça.** Motordan bağımsız hesap: 122 işlem, %82'si kazançlı, ortalama +13 %, medyan +20 %, 11 çeyreğin
   10'u pozitif. Çeyrek başına yaklaşık 11 işlem.
2. **Kuyruk riski büyük.** GMT short'u 30 gün içinde %464 ters gitti. 1×'te coin başına pay 1/60 olduğu için kayıp ≈ 5 %;
   8×'te aynı olay hesabın ≈ %43'ünü siler. Günlük motor bunu görür ama likidasyonu modellemez.
3. **Birleştirme işe yaradı:** Sharpe'lar 1.14, 0.76, 0.52 iken birleşik 1.42 ve düşüş −10 %. Kazandıran, parçaların
   birbirinden bağımsız olması.
4. **N4 zarar etti, N2 ilk yarıda kaybetti, N5 2023'te kaybetti.**

## Aylık %7–10 hedefi

| Boyut | Aylık NET | En büyük düşüş |
|---|---|---|
| 1× | +1.4 % | -10 % |
| 2× | +2.8 % | -19 % |
| 3× | +4.0 % | -27 % |
| 4× | +5.0 % | -35 % |
| 5× | +6.0 % | -42 % |
| 6× | +6.8 % | -49 % |
| 8× | +8.0 % | -60 % |
| 10× | +8.7 % | -70 % |

DEV'de aylık %7 yaklaşık 6–7×, düşüş ≈ −50 %; aylık %10'a hiçbir boyutta ulaşılmadı. DEV sonucu iyimser olduğundan gerçek
sonuç daha düşük beklenir. Yönetilebilir aralık 2–3×: DEV'de aylık %2.8–4.0, düşüş −19 … −27 %.

## Sınırlar

- P1'in parçaları DEV'e bakılarak bulundu; DSR tam bunu ölçer. 2023 sonrası listelemelerin düştüğü genel bilgidir.
- Yeni coin'de günlük bar; kayma büyük coin'lerle aynı sayıldı, gerçekte daha yüksektir. Mark price ve likidasyon yok.
- ≈ $270 bakiyede 1×'te coin başına ≈ $4–5 düşer: asgari emir tutarının altında kalabilir. Bu bakiyeyle işletilemez.

## Karar

`new-information` ve `combined-portfolio` family'leri DEV'de kapandı. 0.90 eşiği bu sonuçtan sonra gevşetilmedi. Kalan tek
anlamlı sınav görülmemiş veridir: ya saklı dönemin P1 için bir kez okunması (ön kayda **istisna**, operatör kararı) ya da
ileriye dönük emirsiz gölge kayıt.
