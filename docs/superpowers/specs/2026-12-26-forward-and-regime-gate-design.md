# ADR-0011: gölge izleme şartı ve piyasa dönemi şartı (tasarım, 2026-12-26)

> **Durum:** operatör 2026-12-26'da iki öneriyi de (A ve A) kabul etti; uygulandı: `scripts/edge_gate.py`,
> `scripts/forward_gate.py`, ADR-0011 revizyonu madde 7 ve 8. Aşağıdaki "bugün" öneri öncesi kuraldır.
> **Canlı etki:** yok. İki öneri de yalnız araştırma kapısını değiştirir; bot, config ve emir yolu değişmez.
> **Kanıt:** `docs/research/outputs/2026-12-26-forward-regime-power/` (betikler ve çıktıları).

## 1. Sonuç

| Konu | Bugün | Öneri |
|---|---|---|
| Gölge izleme (ADR-0011 adım 2) | n ≥ 30 kapanış, NET > 0, ortalama ≥ çevrimdışı ortalamanın yarısı | Aynı ölçüt, ama **ilk 100 işlem** üzerinden ve **tek kez** |
| Piyasa dönemi (M13) | şart yok | Test penceresinde en az **30 yükseliş günü ve 30 düşüş günü** |

**Düzeltme:** ADR-0011 revizyonu gölge adımı için "sıfır avantajda yazı-tura (~%50)" diyordu. Bu, yalnız NET > 0 şartı
içindir. "Çevrimdışı ortalamanın yarısı" şartı da sayılınca bugünkü kural %23–29 yanlış geçirir. Sorun var, ama
yazıldığından küçük.

## 2. Gölge izleme şartı

### Ölçüm

Varsayım: işlem başına sd 1.4 R (ölçülen), aynı gün kümelenmesi için varyans × 1.3; aday çevrimdışı kapıyı n = 100 OOS
işlemle geçmiş. k = denenen varyant sayısı. Değerler geçme olasılığıdır.

| Adayın gerçek durumu | n=30 (bugün) k=1 / k=5 | n=60 | **n=100** | n=150 |
|---|---|---|---|---|
| Avantaj yok | %29 / %23 | %21 / %15 | **%16 / %9** | %11 / %5 |
| Çevrimdışı +0.3 R, canlıda sıfır | %25 / %21 | %17 / %13 | **%11 / %7** | %7 / %4 |
| Gerçek +0.2 R | %52 / %46 | %53 / %45 | **%54 / %44** | %55 / %42 |
| Gerçek +0.3 R | %63 / %58 | %68 / %62 | **%72 / %65** | %76 / %68 |
| Gerçek +0.4 R | %72 / %69 | %79 / %75 | **%84 / %81** | %88 / %85 |

Her işlemden sonra bakıp ilk uygun anda "geçti" demek kazancı siler: avantajsız aday 30 ile 100 işlem arasında sürekli
bakılırsa %50 / %41, 100 ile 300 arasında bakılırsa %29 / %17 geçer.

### Kural

1. Gölge başlamadan başlangıç tarihi, kural sürümü ve çevrimdışı hüküm dosyası kaydedilir.
2. Örneklem: başlangıçtan sonra **açılan ilk 100 işlem**, giriş sırasıyla. Hepsi kapanmadan hüküm yoktur (`WAIT`). İlk
   100 *kapanış* alınmaz: uzun süren kazananlar dışarıda kalırdı.
3. PASS: ortalama NET R > 0 **ve** ≥ çevrimdışı OOS ortalama NET R'nin yarısı, aynı kanonik maliyetle.
4. Hüküm tektir. FAIL olan aday aynı kuralla devam ettirilip yeniden değerlendirilmez; değişen kural yeni varyanttır.
5. PASS canlı izin değildir: ADR-0011 adım 3 ($25, ilk 30 işlem) ve ADR-0003 onayı aynen kalır.

### Seçenekler

- **A (öneri): n = 100, aynı ölçüt.** Avantajsız adayı daha az, gerçek +0.3 R ve üstünü daha çok geçirir.
- **B: ek olarak gölge verisinde güven sınırı (tek yönlü %5).** Yanlış geçiş %5'e iner, ama gerçek +0.3 R'nin n = 100'de
  yalnız %57–58'i geçer. Gölge sağlama adımıdır, asıl kapı çevrimdışıdır; bedeli fazla.
- **C: n = 150.** Biraz daha iyi, ama %50 daha uzun.

**Süre:** 180 günde 300 işlem açan aday için ≈ 60 gün, 100 işlem açan için ≈ 180 gün. Bugünkü kuralda 18 ve 54 gündü.
Bu öneri canlıya geçişi yavaşlatır; bedeli budur.

**Günlük EMA 10/50 gölgesi** bu kuralla ölçülmez: işlem başına R değil portföy günlük getirisi kaydeder. Kendi ölçütü
geçerlidir (`docs/runbooks/daily-trend-shadow.md`) ve sonucu ADR-0011 GO'su sayılmaz.

## 3. Piyasa dönemi şartı

### Tanım ve ölçüm

Bir günün dönemi BTC/USDT günlük kapanışının 30 gün önceye göre değişimidir: > +%5 yükseliş, < −%5 düşüş, arası yatay.
Aşağısı, 2020–2026'daki tüm pencerelerden iki dönemden de yeterli gün içerenlerin payıdır.

| Tanım | 180 gün | 270 gün | 365 gün |
|---|---|---|---|
| **±%5, en az 30'ar gün** | **%77** | **%100** | **%100** |
| ±%5, en az 45'er gün | %42 | %90 | %100 |
| ±%10, en az 30'ar gün | %28 | %67 | %96 |
| 200 günlük ortalamanın üstü / altı, en az 30'ar gün | %53 | %78 | %94 |

Son üç 180 günlük pencere şartı karşılar (yükseliş / düşüş günü): 2025-06-13 → 12-10 38 / 58; 2025-12-10 → 2026-06-08
45 / 56; 2026-06-08 → 11-30 65 / 60. 200 günlük ortalama tanımı ikinci pencerede 0 / 181 verir, yani çoğu zaman pencereyi
bir yıla uzatmayı dayatırdı.

### Kural

1. `scripts/edge_gate.py`: aday penceresinin tamamında (IS + OOS) en az 30 yükseliş ve 30 düşüş günü yoksa NO-GO.
   Çözüm pencereyi uzatmaktır; 270 gün geçmişte hep yetti.
2. Rapor her dönem için n ve ortalama NET R basar. **Yalnız bilgi.**

### Seçenekler

- **A (öneri): kapsama şartı + dönem raporu.**
- **B: her dönemde NET > 0 şartı.** Alma: dönem başına 50 işlemde gerçek +0.2 R avantajı olan aday %34 olasılıkla
  yalnız şansla elenir (+0.3 R'de %18).
- **C: hiçbir şey ekleme.** Yön şartı (≥ 30 LONG + 30 SHORT) sorunun bir kısmını zaten çözer. Fakat tek yönlü piyasada da
  iki yönde işlem açılabilir; A'nın maliyeti düşüktür.

**Sınır:** şart, stratejinin iki dönemde de iyi olduğunu göstermez; yalnız iki dönemi de gördüğünü garanti eder.

## 4. Uygulama (onaydan sonra, tek PR, önce test)

| Dosya | İş |
|---|---|
| `scripts/edge_gate.py` | Spec'e zorunlu `regime_prices` (BTC günlük kapanış CSV'si; pencereden 30 gün önce başlar). Eksik gün girdi hatasıdır (çıkış 3). Rapora dosyanın SHA-256'sı ve dönem kırılımı girer |
| `scripts/forward_gate.py` (yeni) | Girdi: çevrimdışı hüküm JSON'u, kayıt dosyası, gölge işlemleri. Çıkış: 0 PASS, 1 FAIL, 2 WAIT, 3 girdi hatası. Çevrimdışı hüküm GO değilse, maliyetler farklıysa ya da R'si olmayan işlem varsa girdi hatası |
| ADR-0011, revizyon metni, backtest kapısı runbook'u, `TESTS.md` | Metin; "yazı-tura" cümlesi düzeltilir |

Fiyat dosyası repoya konmaz (ham veri kuralı). Zorunlu `regime_prices` eski spec'leri yeniden koşarken hata verdirir;
eski hükümler değişmez, yeniden koşmak isteyen alanı ekler.

Testler: 99 işlem → WAIT; 100. işlem açık → WAIT; 101. işlem hükmü değiştirmez; ortalama tam yarıda PASS, altında FAIL;
29 / 30 yükseliş günü sınırı; eksik BTC günü → çıkış 3.

## 5. Operatör kararı (2026-12-26)

1. Gölge şartı: A (100 işlem, tek hüküm) **kabul**.
2. Piyasa dönemi: A (30 + 30 gün, ±%5) **kabul**.

Acil değildir: bugün çevrimdışı kapıyı geçmiş aday yok.
