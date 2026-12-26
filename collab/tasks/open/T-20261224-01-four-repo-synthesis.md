---
id: T-20261224-01
title: Dört repo sentezi ve kapı güvenceleri (Dilim 1)
from: operator
to: claude-code
status: in-review
claimed_by: claude-code
reviewer: null
parent: null
created: 2026-12-24
touches_live: false
---

## Amaç
efloud-bot, u2Algo-Trade, u2Algo ve smc-engine incelenir; her birinin iyi yanı en güncel repoya (efloud-bot) alınır.

## Girdi
- `docs/superpowers/specs/2026-12-24-four-repo-synthesis-design.md`

## Beklenen çıktı (Definition of Done)
- [x] Karşılaştırma ve hedef tasarım (spec)
- [x] `scripts/edge_gate.py` güvenceleri + testler
- [ ] Operatör: spec §8 kararları

## Kısıtlar
- `engine/`, `exchange/`, `configs/` ve canlı emir yolu değişmez. İstisna (operatör onayı 2026-12-24): varsayılan kapalı risk kuralları.

## Log
- 2026-12-24 claude-code: spec + Dilim 1 hazır, operatör review bekliyor (PR 374).
- 2026-12-24 claude-code: operatör Dilim 2 planını istedi; ön kayıt taslağı + plan yazıldı, tasarım §8 onayı bekliyor.
- 2026-12-24 claude-code: operatör B kuralını onayladı; IS aşaması koştu: NET Sharpe 0.14, koşulu zayıf geçti. Okunmamış dönemler açılmadı; öneri açmamak, karar operatörde.
- 2026-12-24 claude-code: operatör trend family'sini kapattı; okunmamış dönemler açılmadı. Açık kalan: V1 pause, ADR-0011 revizyonu, PR 374 review/merge.
- 2026-12-24 claude-code: doktrin karşılaştırması bitti; 4h fitil tekrarı FAIL (NET −0.099 R). Riski azaltan 3 kural onay bekliyor. V1 operatör kararıyla çalışıyor.
- 2026-12-24 claude-code: operatör risk kurallarını onayladı; varsayılan kapalı kodlandı.
- 2026-12-26 claude-code: PR 374 merge edildi; operatör ADR-0011 revizyonunu kabul etti (seçenek B).
- 2026-12-26 claude-code: operatör kalan analiz sonuçlarının entegrasyonunu istedi; iki kilit (varsayılan kapalı) ve yoğunlaşma raporu eklendi (spec §9).
- 2026-12-26 claude-code: PR 402 merge edildi; operatör yön şartını (en az 30 LONG + 30 SHORT) ve ADR-0011 maliyet ekini kabul etti.
- 2026-12-26 claude-code: PR 403 merge edildi; gölge izleme ve piyasa dönemi şartının tasarımı yazıldı; operatör iki öneriyi kabul etti, `edge_gate.py` ve `forward_gate.py`'ye kodlandı.

## Review
<!-- reviewer buraya yazar: VERDICT: APPROVE | CHANGES | REJECT + gerekçe -->
