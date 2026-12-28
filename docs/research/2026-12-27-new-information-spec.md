# Ön kayıt — fiyat dışı bilgi: listelenme, emir akışı, açık pozisyon (2026-12-27)

> Durum: **ÖN KAYIT**. Getiri görülmeden push'lanır; yalnız listelenme sayısı (116) ve veri alanları görüldü.
> Family: `new-information_1d_DEV-2021-03-01_2023-08-30`, k = 5. Merdiven ve funding ile toplam deneme **33**.
> Operatör: "sonuca ulaşana kadar denemeye devam et, sorma".

## Hipotezler (neden farklı)

Önceki 24 deneme aynı günlük fiyatı farklı biçimde okudu. Buradaki beşi başka bilgi kullanır.

| id | Kural | Beklenen neden |
|---|---|---|
| N1 | Yeni listelenen her perpetual'da short, eşit tutarda BTC long; listelenme gününden sonraki 2. açılışta gir, 30 gün tut | Listelenme heyecanı ve kilit açılışları sonrası satış |
| N2 | N1, 90 gün | aynı, daha yavaş |
| N3 | Kesitsel: 7 günlük alıcı (taker buy) payı yüksek olan long, düşük olan short | Agresif akış devam eder |
| N4 | Kesitsel: 7 günlük açık pozisyon artışı yüksek olan short, düşük olan long | Kalabalık kaldıraç geri çözülür |
| N5 | Kesitsel: long/short hesap oranı yüksek olan short, düşük olan long | Küçük yatırımcı kalabalığına ters |

## Hesap

- N3–N5: merdivenin motoru ve ayarları aynen (`backtest/strategy_ladder.py`: pazar kararı, %20 oynaklık hedefi, brüt ≤ 2,
  bacak başına %0.12, gerçekleşen funding, ilk 30 coin). Stop yok.
- N1–N2: aynı motor. Coin başına sermayenin 1/20'si; brüt (short + BTC) ≤ 2. 2'yi aşarsa hepsi orantılı küçülür. Ağırlık
  sapması %25'i geçmedikçe yeniden işlem yok. Arşivin ilk ayında zaten var olan coin'ler listelenme sayılmaz.
- N4–N5 verisi 2021-12'de başlar: pazar gününün son kaydı. Dönem 2021-12-19 → 2023-08-30, yarı sınırı 2022-10-31.
  Diğerlerinde merdivenin yarıları.

## Karar

**ADAY** ⇔ hepsi: NET Sharpe ≥ 1.0; iki yarı da > 0; DSR ≥ 0.90 (deneme sayısı 33, deneme yayılımı merdivendeki 24 + bu
5'in standart sapması); iki kat masrafta NET > 0; en iyi 2 coin ve en iyi ay çıkarılınca NET > 0.

Birden çok aday varsa eşit ağırlıkla **birleştirilir** ve tek kural sayılır. Aday için aylık %7–10'un gerektirdiği boyut ve
düşüş raporlanır. Saklı dönem (2023-09 → 2026-05) yalnız aday kural için, tek kez okunur; PASS ⇔ NET ortalamanın %95 alt
sınırı > 0, Sharpe ≥ DEV'in yarısı ve en iyi 2 coin + en iyi ay çıkarılınca NET > 0.

**Beyan:** 2023 sonrası yeni listelenen coin'lerin çoğunun değer kaybettiği genel bilgidir; N1/N2 hipotezi bu bilgiden
bağımsız değildir ve saklı dönem onlar için zayıf bir sınavdır.

**Durma kuralı:** aday çıkmazsa family kapanır. Aylık %7–10 şartı gevşetilen eşikle ya da kaldıraçla "tutturulmaz".
