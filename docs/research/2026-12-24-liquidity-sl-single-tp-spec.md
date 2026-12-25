# Ön kayıt — likidite SL'si + tek TP + taze onay (2026-12-24)

Koşudan önce yazıldı. Operatör isteği (2026-12-24): SL likidite bölgesinin biraz ötesinde olsun; TP1/TP2 çok yakın
olduğundan tek TP kullanılsın.

- Pencere: 180 gün, `--end 2026-12-05`, 10 sembol (BTC ETH XRP DOGE SOL BNB TRX LINK BCH ADA), `oos_start 2026-09-06`.
  **Bu pencere daha önce görüldü** (baseline ve aşağıdaki keşif); GO çıksa bile bağımsız kanıt sayılmaz.
- Taban: `configs/config.phase2_1k.yaml`, değişiklik yok. Kollar yalnız şu anahtarları değiştirir:

| Kol | `luxalgo.sl_beyond_liquidity` | `luxalgo.single_tp` | `smc_v2.confirm_last_bar_only` |
|---|---|---|---|
| B0 (taban) | – | – | false |
| L1 | true | true | false |
| L2 | – | – | true |
| **L3 (birincil)** | true | true | true |

- Maliyet: config `backtest:` bloğu (0.07 %/bacak, funding 0.01 %/8h, slipaj 0.02/0.10/0.05).
- Kapı: `scripts/edge_gate.py`, k = 39 (3 kol + aynı penceredeki 36 keşif kombinasyonu: 541 baseline girişi üzerinde
  8 TP ve 7×4 SL/TP replay'i).
- Karar: yalnız L3 GO ise ileri gölge adımı önerilir; L1 ve L2 etki ayrıştırması içindir.
