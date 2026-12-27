# Ön kayıt — portföy ileri kaydı (emir yok, 2026-12-27)

> İlk kayıt gününden önce yazıldı. Araç `scripts/portfolio_shadow.py`, kurulum `docs/runbooks/portfolio-shadow.md`.

## Ne izlenir

- **Birincil: P1** — N1 + N3 + S4/2 ATR, eşit pay. Kural, masraf ve boyut araştırmadakiyle aynı.
- **İkincil: N3** tek başına. Saklı dönem görüldükten sonra seçildi, bu yüzden yalnız ileri veri sayılır.
- İki hipotez olduğu için güven düzeyi hipotez başına %97.5.

Kayıt kendi başlangıcından sonra listelenen coin'leri N1'e alır; N3 ve S4 ilk pazar kararıyla başlar. Yalnız
kripto perpetual'ları (`contractType = PERPETUAL`, `underlyingType = COIN`).

## Karar

- **≥ 180 gün** dolmadan sonuç çıkarılmaz. 180 günde Sharpe'ın standart hatası ≈ 1.4'tür: bu süre kötü kuralı eler, iyi
  kuralı kanıtlamaz. Kanıt için 365 günde ikinci bakış yapılır.
- **Ele:** NET toplam ≤ 0 (180. günde) ya da herhangi bir gün düşüş ≤ −35 %.
- **365 günde GO adayı:** NET Sharpe ≥ 0.75 ve günlük ortalamanın tek yönlü alt sınırı > 0.
- GO adayı canlı izni değildir: ADR-0011, ADR-0003, risk-ops ve operatör onayı ayrıca gerekir.
- Bu sürede kural, boyut ve parça değişmez. Aylık %7–10 bu kaydın ölçütü değildir.

## Ek — 180 günlük bakışın öne alınması (2026-12-27, getiri okunmadan push'lanır)

> **BEKLİYOR — pencere açılmadı.** 2026-06 ve sonrası deponun ortak saklı dönemidir; `tools/binance_archive_panel.py` indirmeyi
> reddeder. Açmak operatörün açık kararını ister. Veri indirilmedi, hiçbir getiri okunmadı.

Arşivde 2026-06-01 → 2026-11-30 (183 gün) var ve P1 / N3 bu dönemde hiç koşulmadı. Yukarıdaki 180 gün kuralı bu pencereye
**bir kez** uygulanır; VPS kaydı ayrıca sürer.

- Kurallar, masraf ve boyut aynı (1×). Isınma 2025-05'ten. N1 pencere içinde ve 30 gün öncesinde listelenenleri alır.
- **Ele** ⇔ NET toplam ≤ 0 ya da düşüş ≤ −35 %. Değilse kural **ayakta**; bu tek başına GO değildir. P1 ve N3 ayrı değerlendirilir.
- Pencere kısa: Sharpe'ın standart hatası ≈ 1.4.
- **Beyan:** 2026-06-08 → 2026-12-05'te 10 büyük coin SMC ve EMA çalışmalarında okundu; akış, listelenme ve kesitsel kurallar
  için okunmadı.

**Kripto ayrımı.** 2026-06 sonrası listelenen 202 sembolün çoğu hisse/ETF. Yeni sembol yalnız (a) adı bilinen bir hisse, ETF,
endeks, halka açılmamış şirket ya da sabit coin değilse **ve** (b) hafta sonu medyan hacmi hafta içi medyanının ≥ %35'i ise kripto
sayılır. Belirsiz olan dışarıda kalır. Yalnız ad ve hacim kullanılır, fiyat okunmaz. Liste koşudan önce commit'lenir.

**%7–10 ölçütü.** "Aylık %7 sistemi" ancak aynı boyut üç pencerenin (2021-03 → 2023-08, 2023-09 → 2026-05, 2026-06 → 2026-11)
**hepsinde** aylık NET ≥ %7 ve düşüş ≥ −35 % verirse denebilir. İlk iki pencerede bunu sağlayan boyut yok; bu okuma o sonucu
değiştiremez, yalnız kuralların yaşayıp yaşamadığını söyler.
