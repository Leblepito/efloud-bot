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
