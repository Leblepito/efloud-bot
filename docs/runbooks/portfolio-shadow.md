# Portföy ileri kaydı (emir yok)

> **KURMAYIN (2026-12-28).** Kurallar 180 günlük bakışta elendi: `docs/research/2026-12-28-portfolio-look-result.md`. Belge ve araç
> kayıt için duruyor.

`scripts/portfolio_shadow.py` P1 portföyünün (yeni listelenen short, alıcı payı, düşük oynaklık) **yalnız kâğıt sonucunu**
tutar. Emir açmaz, motoru ya da borsa adaptörünü import etmez, API anahtarı okumaz. Kurallar ve karar ölçütleri:
`docs/research/2026-12-27-portfolio-shadow-spec.md`.

## Kurulum (tek blok)

Botun konteyneri, ayarı ve `/opt/efloud-bot` ağacı değişmez; env dosyası bağlanmaz. Kod sabit bir commit'ten ayrı klasöre
iner, Python ortamı EMA gölgesinin imajından gelir (`efloud-shadow:20261226`). İlk çalıştırma ≈ 5 dakika sürer: istekler
botla aynı IP sınırını paylaştığı için yavaş gönderilir. Deneme başarısızsa cron eklenmez. Tekrar çalıştırmak güvenlidir.

```bash
ssh -o ServerAliveInterval=15 efloud-bot 'bash -s' <<'EOF'
main() {
set -eu
D="$HOME/portfolio-shadow"; IMG=efloud-shadow:20261226; JOB=portfolio_shadow.py
SHA=e8d1fe7904e2c6ab8d070c7bb5a6ae272c26540a
dur() { echo "DUR: $1"; exit 1; }
[ "$(date +%z)" = "+0000" ] || dur "sunucu saati UTC degil"
command -v git >/dev/null || dur "git yok"
docker image inspect "$IMG" >/dev/null 2>&1 || dur "$IMG imaji yok"
mkdir -p "$D/code" "$D/data"
git -C "$D/code" init -q
git -C "$D/code" fetch -q --depth 1 https://github.com/Leblepito/efloud-bot.git "$SHA" || dur "kod indirilemedi"
git -C "$D/code" checkout -q --detach "$SHA"
RUN="docker run --rm --name portfolio-shadow --memory 512m --cpus 0.5 -e PYTHONDONTWRITEBYTECODE=1 -v $D/code:/code:ro -v $D/data:/data -w /code $IMG python scripts/$JOB run --panel /data/panel.parquet"
echo "ilk calistirma, yaklasik 5 dakika..."
$RUN </dev/null >"$D/first.log" 2>&1 || { tail -n 3 "$D/first.log"; dur "deneme calismadi, cron eklenmedi"; }
cut -c1-400 "$D/first.log"
[ -s "$D/data/panel.parquet" ] || dur "kayit dosyasi olusmadi, cron eklenmedi"
if ! OLD=$(crontab -l 2>"$D/crontab.err"); then
  grep -qi "no crontab" "$D/crontab.err" || dur "crontab okunamadi, degistirilmedi"
  OLD=""
fi
if printf '%s\n' "$OLD" | grep -q "$JOB"; then echo "cron zaten var, degistirilmedi"
else
  printf '%s\n' "$OLD" > "$D/crontab.before"
  { [ -z "$OLD" ] || printf '%s\n' "$OLD"; echo "25 0 * * * $RUN >> $D/cron.log 2>&1"; } | crontab -
fi
echo "--- cron"; crontab -l | grep "$JOB" | cut -c1-60
echo "--- bot"; docker ps --filter name=^efloud-bot$ --format '{{.Names}} {{.Status}}'
echo "KURULUM TAMAM"
}
main
EOF
```

Beklenen: `added 200 days`, `"days": 0` ve `KURULUM TAMAM`. Cron her gün 00:25 UTC'de çalışır; kaçan günler sonraki çalıştırmada
tamamlanır. `missing days, nothing written` hatasında kayıt bozulmaz, ertesi gün yeniden denenir; üst üste 3 gün sürerse bakılır.

## Okuma

```bash
ssh efloud-bot 'tail -n 2 ~/portfolio-shadow/cron.log | cut -c1-900'
```

`enough_days: true` olmadan karar çıkarılmaz.

## Durdurma

`crontab -e` ile `portfolio_shadow.py` satırı silinir; kayıt `~/portfolio-shadow/data` içinde kalır.
