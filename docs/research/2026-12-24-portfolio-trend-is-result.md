# Sonuç — portföy trend, IS aşaması (2026-12-24)

> Ön kayıt: `docs/superpowers/specs/2026-12-24-portfolio-trend-design.md` (`6d39437`; veri ekleri `beba0ba`, `b577834`;
> hepsi koşudan önce push'landı). Kod: `b577834`. Family `trend-portfolio-daily_top30_2026-12-24`, k = 1.
> Pencere: 2021-03-01 → 2023-08-30, 913 gün. Masraf: bacak başına %0.07 komisyon + %0.05 kayma, gerçekleşen funding.
> **Okunmamış dönemler ve holdout açılmadı.** Ham çıktı: `docs/research/outputs/portfolio-trend/is.json`.

## Karar

Ön kayıtlı IS koşulu (ortalama günlük NET > 0) **geçti, ama çok zayıf**. Bu bir edge kanıtı değildir.
**FAMILY KAPANDI (operatör kararı, 2026-12-24):** okunmamış dönemler açılmadı ve sonraki hipotez için temiz kaldı.

| Ölçü | Normal masraf | İki kat masraf |
|---|---|---|
| Yıllık NET getiri (ortalama × 365) | +%3.0 | −%0.1 |
| NET Sharpe (standart hata ≈ 0.63) | **0.14** | −0.01 |
| En büyük düşüş | −%29 | −%33 |
| 2021 / 2022 / 2023 | −%0.1 / −%0.9 / +%8.4 | −%2.1 / −%3.0 / +%4.7 |

## Okuma (aşağısı rapor; karar koşulu değil)

1. **Sinyal zayıf, masraf kalanın yarısını yiyor.** Komisyon ve kayma öncesi yıllık +%6.1, sonrası +%3.0.
2. **Kazanç yoğun.** En iyi 2 coin ve sonra en iyi ay çıkarılınca toplam −%13.8. Açılış aşamasının §5.3 koşulu
   IS'te uygulansaydı kalırdı.
3. **Anlamlı değil.** Ortalamanın %95 alt sınırı günde −%0.05.
4. **Long'lar kazandırmadı** (yıllık −%0.6), short'lar +%3.7. BTC ile korelasyon ≈ 0.
5. **IS koşulu zayıf bir elekti:** edge'i olmayan bir kural da onu yaklaşık yarı yarıya geçer. Yüksek eşik bilerek
   seçilmemişti (tasarım §4, seçenek C); bu yüzden "PASS" tek başına bilgi taşımıyor.

## Açılış geçer mi?

| Gerçek Sharpe varsayımı | Açılışı geçme olasılığı (§5.1–2, normal yaklaşım) |
|---|---|
| 0.14 (IS ölçümü) | %8 |
| Ön beklenti 0.5 ± 0.5, IS ile güncellenmiş (≈ 0.36) | %24 |
| Ön beklenti 0.75 ± 0.5, IS ile güncellenmiş (≈ 0.51) | %32 |

**Neden açmamak:** pencere bir kez kullanılır; büyük olasılıkla "hayır" için harcanır. PASS çıksa bile kayıtlı
bakiye (≈ $282) 30 coinlik portföyü taşımaz (tasarım §7.1). Açmamak ön kaydı gevşetmez, yalnız sıkılaştırır.
**Yapılmaması gereken:** kuralı bu sonuca bakıp değiştirerek (ör. yalnız short, başka lookback) aynı dönemlerde
yeniden denemek. Bu yeni bir family ve yeni bir ön kayıt gerektirir; k artar.

## Doğrulama

- Kurala göre ayrı yazılan döngü hesabı 913 günün hepsinde aynı sonucu verdi (en büyük fark 1.1e-16).
- Veri: 215 sembol, delist olanlar dahil (LUNA 2022-05-12'de biter); her ay 30 uygun coin; SHA-256 kontrollü.
  Ömür içi boşluk yalnız BNX, ICP ve TLM'de (arşivde hacimsiz/eksik günler). Funding'i bilinmeyen gün: evrendeki
  27 420 sembol-günün 213'ü; masraf sayıldı.
- Sınır: coin olmayan kontratların listesi isimlerden elle yazıldı; IS evrenine giren coin'ler listelenip kontrol edildi.
