# Ön kayıt — funding taşıma: spot long + futures short (2026-12-27)

> Durum: **ÖN KAYIT**. Sonuç görülmeden commit + push'lanır; koşudan sonra değiştirilmez.
> Family: `funding-carry_1d_DEV-2021-03-01_2023-08-30`, k = 4. Operatör: "Funding testine başla".

## Fikir

Aynı coin spotta alınır, aynı miktar vadeli işlemde short açılır. Fiyat hareketi iki bacakta birbirini götürür;
kalan, short'un aldığı funding ile iki fiyat arasındaki farkın (basis) değişimidir. Merdiven çalışmasındaki S2
farklıydı: o yalnız futures ile yüksek/düşük funding'li coin'leri birbirine karşı oynuyordu ve fiyat riski taşıyordu.

## Dönem ve veri

DEV 2021-03-01 → 2023-08-30 (yarılar: 2022-05-31'e kadar / sonrası). Binance günlük spot ve USD-M arşivi, delist
olanlar dahil, gerçekleşen funding. 2023-09 → 2026-05 ve 2021-03 öncesi spot fiyatları kapalıdır. **Beyan:** bu
dönemin funding'i S2 içinde görüldü (ilk yarı güçlü, ikinci yarı zayıf); bu yüzden DEV sonucu bağımsız kanıt değildir.

## Kurallar

Karar günlük kapanışta, iki bacak ertesi açılışta. "Yıllık funding" = günlük toplamın ortalaması × 365.

| id | Coin'ler | Giriş | Çıkış |
|---|---|---|---|
| F1 | BTC, ETH | hep açık | — |
| F2 | BTC, ETH | 7g funding > %10/yıl | < %3/yıl |
| F3 | aylık ilk 30'un spotu olanları, en çok 10 çift, yüksek funding önce | 7g > %10/yıl | < %3/yıl ya da evrenden çıkış |
| F4 | F3 gibi | 30g > %10/yıl | F3 gibi, 30g |

- **Sermaye:** çift başına eşit pay (F1/F2 1/2, F3/F4 1/10). Payın 2/3'ü spot, 1/3'ü short teminatı (short 2×). Boş nakit
  getirisi 0. Teminat payı [1/6, 1/2] dışına çıkarsa çift ertesi açılışta yeniden dengelenir.
- **Likidasyon:** gün içi en yükseğe göre teminat, pozisyonun %2'sinin altına inerse short o fiyattan kapanır,
  teminat kaybedilir, spot günün kapanışında satılır.
- **Masraf (bacak başına):** spot %0.15 (0.10 + 0.05 kayma), futures %0.12. Bir çiftin aç-kapat bedeli ≈ %0.54.
  Funding'i bilinmeyen gün short %0.03 öder.
- **Veri kontrolü:** iki fiyat %5'ten fazla ayrışıyorsa yeni çift açılmaz (aynı adla başka coin'i ayıklar). Bacaklardan
  birinin verisi biterse çift son kapanışta kapanır.

## Karar

Varyant **ADAY** ⇔ hepsi: (1) NET yıllık getiri ≥ %5 (altı, iki borsa ayağının işletme riskine değmez); (2) iki yarı da
> 0; (3) günlük ortalamanın %95 / 4 tek yönlü alt sınırı > 0 (28 günlük blok bootstrap, k = 4 düzeltmesi); (4) en büyük
düşüş ≤ %10; (5) iki kat masrafta NET > 0. Birden çok aday varsa Sharpe'ı en yüksek olan seçilir.

ADAY çıkarsa saklı dönemin okunması ayrı operatör kararıdır. Çıkmazsa family kapanır; eşik değiştirip yeniden
denemek yok. ADAY canlı izni değildir: bot bugün yalnız futures işler, spot bacağı yeni bir sistem ister.
Rapor ayrıca aylık getiri, çeyreklik dağılım, çift sayısı, likidasyon ve ≈ $270 bakiyede dolar karşılığını verir.
