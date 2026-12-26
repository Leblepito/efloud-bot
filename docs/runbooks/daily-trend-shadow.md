# Günlük trend gölge kaydı (emir yok)

`scripts/daily_trend_shadow.py` günlük EMA 10/50 kuralının **yalnız sinyalini ve kâğıt PnL'ini** loglar.
Emir açmaz, motoru ya da borsa adaptörünü import etmez, API anahtarı okumaz; yalnız Binance'in herkese
açık günlük mum uç noktasını çağırır. Gerekçe ve sınırlar:
`docs/research/2026-12-25-daily-trend-holdout-result.md`.

Zamanlanmadıkça çalışmaz. Kurmak operatör işidir. Kurulum bloğu sahte `docker` / `crontab` ile, sinyal kodu
gerçek günlük veriyle sınandı; VPS'te 2026-12-26'da kuruldu (ilk kayıt günü 2026-12-25, 10 satır).

## Kurulum (tek blok)

Yeni imaj kurulmaz: çalışan V1 imajı ayrı etiketle (`efloud-shadow:20261226`) sabitlenir, sonraki deploy'lar
gölgeyi değiştirmez. Botun konteyneri, ayarı ve `/opt/efloud-bot` ağacı değişmez; env dosyası ve state volume'u
bağlanmaz. Blok önce elle deneme yapar; deneme başarısızsa cron eklemez. Tekrar çalıştırmak güvenlidir.

```bash
ssh -o ServerAliveInterval=15 efloud-bot 'bash -s' <<'EOF'
main() {
set -eu
D="$HOME/efloud-shadow"; IMG=efloud-shadow:20261226; JOB=daily_trend_shadow.py
dur() { echo "DUR: $1"; exit 1; }
[ "$(date +%z)" = "+0000" ] || dur "sunucu saati UTC degil"
SRC=$(docker inspect -f '{{.Image}}' efloud-bot) || dur "efloud-bot konteyneri bulunamadi"
docker tag "$SRC" "$IMG"
mkdir -p "$D"
RUN="docker run --rm --name efloud-shadow --memory 512m --cpus 0.5 -v $D:/app/shadow_logs $IMG python scripts/$JOB run --log shadow_logs/daily_trend_shadow.jsonl"
$RUN </dev/null || dur "deneme calismadi, cron eklenmedi"
N=$(wc -l < "$D/daily_trend_shadow.jsonl")
[ "$N" -ge 10 ] || dur "10 satir bekleniyordu, $N var; cron eklenmedi"
if ! OLD=$(crontab -l 2>"$D/crontab.err"); then
  grep -qi "no crontab" "$D/crontab.err" || dur "crontab okunamadi, degistirilmedi"
  OLD=""
fi
if printf '%s\n' "$OLD" | grep -q "$JOB"; then echo "cron zaten var, degistirilmedi"
else
  printf '%s\n' "$OLD" > "$D/crontab.before"
  { [ -z "$OLD" ] || printf '%s\n' "$OLD"; echo "10 0 * * * $RUN >> $D/cron.log 2>&1"; } | crontab -
fi
echo "--- cron"; crontab -l | grep "$JOB"
echo "--- son satirlar"; tail -n 10 "$D/daily_trend_shadow.jsonl" | cut -c1-110
echo "--- bot"; docker ps --filter name=^efloud-bot$ --format '{{.Names}} {{.Status}}'
echo "KURULUM TAMAM"
}
main
EOF
```

Beklenen: `appended 10 rows`, 10 satır ve `KURULUM TAMAM`. Aynı gün ikinci çalıştırma `appended 0 rows` yazar.
Cron her gün 00:10 UTC'de çalışır.

Bir gün kaçarsa sonraki çalıştırma eksik günleri geriye dönük doldurur (en çok ~200 gün).
Çıktı ve hatalar: `~/efloud-shadow/cron.log`.

## Okuma

```bash
docker run --rm -v ~/efloud-shadow:/app/shadow_logs efloud-shadow:20261226 python scripts/daily_trend_shadow.py report --log shadow_logs/daily_trend_shadow.jsonl
```

`enough_days: true` olmadan (≥ 180 gün) sonuçtan karar çıkarılmaz. O tarihte bakılacaklar, holdout
ölçütleriyle aynı: `net_total > 0`, `beats_buy_and_hold`, `enough_symbols_positive`. Üçü de sağlansa bile
canlıya geçiş ayrı bir karardır (ADR-0011 + ADR-0003).

## Durdurma

Cron satırını silmek yeterlidir; log dosyası kalır. İmajı kaldırmak için `docker rmi efloud-shadow:20261226`.
