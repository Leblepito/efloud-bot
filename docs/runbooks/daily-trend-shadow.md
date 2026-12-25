# Günlük trend gölge kaydı (emir yok)

`scripts/daily_trend_shadow.py` günlük EMA 10/50 kuralının **yalnız sinyalini ve kâğıt PnL'ini** loglar.
Emir açmaz, motoru ya da borsa adaptörünü import etmez, API anahtarı okumaz; yalnız Binance'in herkese
açık günlük mum uç noktasını çağırır. Gerekçe ve sınırlar:
`docs/research/2026-12-25-daily-trend-holdout-result.md`.

Zamanlanmadıkça çalışmaz. Kurmak operatör işidir; aşağıdaki komutlar VPS'te **doğrulanmadı**
(geliştirme ortamından Binance'e erişim yok), ilk çalıştırmayı elle yapıp çıktıyı kontrol edin.

## İmaj (botun imajına dokunmadan)

Ayrı etiketle, çalışma klonundan kurulur. `efloud-bot:latest` yeniden kurulmaz: o etiketi cron ile çalışan
servisler de kullanır ve master'daki henüz deploy edilmemiş kod onlara sızardı. Prod ağacında
(`/opt/efloud-bot`) `git pull` yapılmaz ve oraya dosya yazılmaz (deploy ön kontrolü `git status` boş ister).

```bash
cd ~/work/efloud-bot && git fetch origin && git checkout --detach origin/master
```

```bash
docker build -t efloud-shadow:latest .
```

```bash
mkdir -p ~/efloud-shadow
```

## Elle deneme

Env dosyası ve state volume'u **bağlanmaz**; konteyner yalnız log klasörünü görür:

```bash
docker run --rm -v ~/efloud-shadow:/app/shadow_logs efloud-shadow:latest python scripts/daily_trend_shadow.py run --log shadow_logs/daily_trend_shadow.jsonl
```

Beklenen çıktı: `[daily trend shadow] appended 10 rows …`. Hemen ikinci kez çalıştırınca `appended 0 rows`
(aynı gün iki kez yazılmaz).

## Cron (her gün 00:10 UTC)

Sunucu saati UTC olmalı (`timedatectl`). `crontab -e` ile, `$HOME` yerine tam yol yazarak:

```bash
10 0 * * * docker run --rm -v /home/KULLANICI/efloud-shadow:/app/shadow_logs efloud-shadow:latest python scripts/daily_trend_shadow.py run --log shadow_logs/daily_trend_shadow.jsonl >> /home/KULLANICI/efloud-shadow/cron.log 2>&1
```

Bir gün kaçarsa sonraki çalıştırma eksik günleri geriye dönük doldurur (en çok ~200 gün).

## Okuma

```bash
docker run --rm -v ~/efloud-shadow:/app/shadow_logs efloud-shadow:latest python scripts/daily_trend_shadow.py report --log shadow_logs/daily_trend_shadow.jsonl
```

`enough_days: true` olmadan (≥ 180 gün) sonuçtan karar çıkarılmaz. O tarihte bakılacaklar, holdout
ölçütleriyle aynı: `net_total > 0`, `beats_buy_and_hold`, `enough_symbols_positive`. Üçü de sağlansa bile
canlıya geçiş ayrı bir karardır (ADR-0011 + ADR-0003).

## Durdurma

Cron satırını silmek yeterlidir; log dosyası kalır. İmajı kaldırmak için `docker rmi efloud-shadow:latest`.
