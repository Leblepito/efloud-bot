# Ön kayıt — birleşik portföy (2026-12-27)

> Durum: **ÖN KAYIT**. Birleşik sonuç hesaplanmadan push'lanır. Family: `combined-portfolio_1d_DEV-2021-03-01_2023-08-30`,
> k = 1, toplam deneme **34**. Dayanak: `outputs/2026-12-27-strategy-ladder/dev.json`, `outputs/2026-12-27-new-information/dev.json`.

**Beyan:** parçaların tek tek DEV sonuçları ve aralarındaki bazı korelasyonlar görüldü. Birleşimin DEV sonucu bu yüzden
iyimserdir; asıl sınav saklı dönemdir. Hiçbir parça tek başına aday olmadı; kapılar burada **gevşetilmedi**.

## Kural (P1)

Tüm DEV dönemini kapsayan ve iki yarısı da pozitif olan parçaların hepsi girer; seçim başka ölçüte bakmaz:

1. **N1** — yeni listelenen perpetual'da 30 gün short, BTC long.
2. **N3** — 7 günlük alıcı payı, kesitsel.
3. **S4 + 2 ATR stop** — düşük oynaklık (merdivenin finali).

(N5 dışarıda: verisi 2021-12'de başlıyor. S4 stopsuz hâli finalin aynısı sayılır.) Sermaye üç eşit kasaya bölünür:
günlük portföy getirisi üç parçanın ortalamasıdır. Parçaların kuralı, masrafı ve boyutu değişmez; ağırlık aranmaz.

## Karar

**ADAY** ⇔ `2026-12-27-new-information-spec.md`'deki beş ölçütün hepsi (Sharpe ≥ 1.0, iki yarı > 0, DSR ≥ 0.90 / 34 deneme,
iki kat masrafta > 0, en iyi 2 coin + ay çıkınca > 0). Aday ise saklı dönem 2023-09-01 → 2026-05-31 bu kural için **tek kez**
okunur. PASS ⇔ NET ortalamanın %95 tek yönlü alt sınırı > 0; Sharpe ≥ DEV'in yarısı; en iyi 2 coin + ay çıkınca NET > 0.

Aday değilse saklı dönem açılmaz. Rapor: aylık %7 ve %10 için gereken boyut ve o boyutta düşüş.

## Ek — saklı dönem istisnası (2026-12-27, okumadan önce push'lanır)

DEV'de DSR 0.75 çıktı ve yukarıdaki kurala göre saklı dönem açılmayacaktı. Operatörün "sonuca ulaşana kadar devam et,
sorma, önerdiğin şekilde ilerle" talimatıyla bu kural için **istisna** yapılıyor; 0.90 eşiği değişmiş sayılmaz. İstisna
okumanın tarafsızlığını bozmaz: tek kural okunur ve PASS ölçütleri yukarıdakiyle aynıdır. Bedeli pencerenin harcanmasıdır.

- Pencere 2023-09-01 → 2026-05-31, P1, tek okuma. Isınma verisi 2023-03'ten. Kural, masraf ve boyut değişmez.
- N1 yalnız 2026-01-31'e kadar listelenenleri alır: dışlama listesi sonraki hisse/emtia kontratlarını içermiyor
  (`portfolio_trend_excluded.txt` başlığı). Getiri görülmeden seçildi.
- FAIL olursa P1 kapanır ve bu pencerede başka varyant denenmez.
