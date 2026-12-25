# Günlük trend gölge kaydı (emir yok)

`scripts/daily_trend_shadow.py` günlük EMA 10/50 kuralının **yalnız sinyalini ve kâğıt PnL'ini** loglar.
Emir açmaz, motoru ya da borsa adaptörünü import etmez, API anahtarı okumaz; yalnız Binance'in herkese
açık günlük mum uç noktasını çağırır. Gerekçe ve sınırlar:
`docs/research/2026-12-25-daily-trend-holdout-result.md`.

Zamanlanmadıkça çalışmaz. Kurmak operatör işidir; aşağıdaki komutlar VPS'te **doğrulanmadı**
(geliştirme ortamından Binance'e erişim yok), ilk çalıştırmayı elle yapıp çıktıyı kontrol edin.

## Elle deneme

Kod deploy edilip imaj yeniden kurulduktan sonra, bot konteynerlerine dokunmadan, env dosyası ve state
volume'u **bağlamadan** tek seferlik konteyner:

```bash
mkdir -p /opt/efloud-bot/shadow_logs
```

```bash
docker run --rm -v /opt/efloud-bot/shadow_logs:/app/shadow_logs efloud-bot:latest python scripts/daily_trend_shadow.py run --log shadow_logs/daily_trend_shadow.jsonl
```

Beklenen çıktı: `[daily trend shadow] appended 10 rows …`. Hemen ikinci kez çalıştırınca `appended 0 rows`
(aynı gün iki kez yazılmaz).

## Cron (her gün 00:10 UTC)

```bash
10 0 * * * docker run --rm -v /opt/efloud-bot/shadow_logs:/app/shadow_logs efloud-bot:latest python scripts/daily_trend_shadow.py run --log shadow_logs/daily_trend_shadow.jsonl >> /var/log/efloud-daily-trend-shadow.log 2>&1
```

Bir gün kaçarsa sonraki çalıştırma eksik günleri geriye dönük doldurur (en çok ~200 gün).

## Okuma

```bash
docker run --rm -v /opt/efloud-bot/shadow_logs:/app/shadow_logs efloud-bot:latest python scripts/daily_trend_shadow.py report --log shadow_logs/daily_trend_shadow.jsonl
```

`enough_days: true` olmadan (≥ 180 gün) sonuçtan karar çıkarılmaz. O tarihte bakılacaklar, holdout
ölçütleriyle aynı: `net_total > 0`, `beats_buy_and_hold`, `enough_symbols_positive`. Üçü de sağlansa bile
canlıya geçiş ayrı bir karardır (ADR-0011 + ADR-0003).

## Durdurma

Cron satırını silmek yeterlidir; log dosyası kalır.
