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

## Ek — P1 saklı dönem okuması (2026-12-27): PASS, hedef yine tutmuyor

İstisna ve ölçütler okumadan önce push'landı (`4f42721`; `2026-12-27-combined-portfolio-spec.md` eki). Pencere 2023-09-01 →
2026-05-31, 653 coin, 430 yeni listelenme. Ham çıktı: `outputs/2026-12-27-combined-portfolio/sealed.json`.

| | NET Sharpe | Aylık NET | En büyük düşüş | En iyi 2 coin + ay çıkınca |
|---|---|---|---|---|
| **P1** | **1.06** (DEV 1.42) | **+1.91 %** | **−30 %** | +5 % |
| N3 — alıcı payı | 1.70 (DEV 0.76) | +2.85 % | −23 % | +46 % |
| S4 + 2 ATR | 0.77 (DEV 0.52) | +1.23 % | −28 % | −7 % |
| N1 — listelenme short | 0.37 (DEV 1.14) | +0.22 % | **−81 %** | −70 % |

Üç ölçüt de geçti: %95 alt sınır > 0 (0.0018 %/gün, sınırda), Sharpe ≥ 0.71, en iyiler çıkınca > 0. İki kat masrafta da pozitif.

1. **PASS dar.** Alt sınır sıfıra çok yakın; 33 ayın 20'si pozitif; pencere sonunda eğri zirvesinin %25 altında.
2. **N1 tek başına çöktü.** 2023 sonrası listelenme sayısı katlandı, pozisyon üst sınıra dayandı ve tek coin'ler (COAI) büyük
   zarar yazdı. DEV'in en güçlü parçası en zayıf parça oldu.
3. **N3 taşıyıcı parça.** Motordan bağımsız haftalık hesap (kaldıraç hedefi yok): Sharpe 1.54, t = 2.6; işlem 1 ve 2 gün
   geciktirilince 1.34 ve 1.59. Yine de N3'ü seçmek artık sonucu gördükten sonra yapılan seçimdir.

**Aylık %7–10 (tanımlayıcı, sonradan hesaplandı):**

| Boyut | P1 saklı dönem | N3 saklı dönem | N3 DEV |
|---|---|---|---|
| 1× | 1.9 % / −30 % | 2.9 % / −23 % | 1.2 % / −19 % |
| 2× | 3.3 % / −53 % | 5.4 % / −41 % | 2.0 % / −36 % |
| 3× | 4.3 % / −70 % | 7.6 % / −55 % | 2.4 % / −51 % |
| 4× | 4.7 % / −82 % | 9.4 % / −67 % | 2.4 % / −63 % |

P1 hiçbir boyutta %7'ye çıkmıyor: 4×'ten sonra büyütmek getiriyi azaltıyor. N3 yalnız iki dönemin iyisinde, hesabın
yarısından fazlasını kaybederek çıkıyor. Yıllık %30 oynaklıkta aylık %7 için NET Sharpe ≈ 2.9 gerekir; ölçülen en iyi
birleşik değer 1.06–1.42.

**Karar:** canlıya geçiş yok. Emirsiz ileri kayıt: `2026-12-27-portfolio-shadow-spec.md`. Bu pencerede başka varyant denenmez;
futures arşivi (2021-03 → 2026-05) artık tamamen görülmüş veridir. 2026-06 ve sonrası
hâlâ saklıdır (`2026-12-27-portfolio-shadow-spec.md` eki).
