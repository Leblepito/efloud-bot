# Sonuç: canlı giriş + günlük EMA 10/50 aynı yöndeyse işlem (2026-12-26)

**NO-GO: EMA onayı zararı azaltıyor ama kâra çevirmiyor.** Birleşik emir mantığı kodlanmaz. Canlıya dokunulmadı.

- Soru (operatör): iki strateji tek bota bağlanıp ortak tek emir üretsin.
- Kural C1: işlem ancak yönü, bir önceki günün kapanışındaki günlük EMA 10/50 yönüyle aynıysa açılır. Tek kural, ayar
  denenmedi; sonuç okunmadan yazıldı: `outputs/2026-12-26-ema-agreement/prereg.md`.
- Veri: `outputs/2026-12-26-entry-vs-random` işlem satırları (10 sembol, 2025-06-13 → 2026-06-08) ve Binance USD-M
  günlük kapanışları. Maliyet: 0.07 %/bacak, funding 0.01 %/8h, slipaj 0.02/0.10/0.05 %.

| Giriş | İşlem | n | NET R | PF (R) | Toplam |
|---|---|---|---|---|---|
| Canlı | hepsi | 912 | −0.40 | 0.58 | −367R |
| Canlı | **EMA ile aynı yön** | 683 | **−0.34** [−0.47, −0.20] | 0.63 | −234R |
| Canlı | EMA'ya ters | 229 | −0.58 | 0.44 | −133R |
| L3 | **EMA ile aynı yön** | 264 | **−0.09** [−0.29, +0.13] | 0.89 | −23R |
| L3 | EMA'ya ters | 99 | −0.19 | 0.78 | −18R |

| Ön kayıtlı ölçüt | Canlı | L3 |
|---|---|---|
| H1: aynı yöndeki işlemler NET > 0 | Geçmedi (iki dönemde de zarar) | Geçmedi (iki dönemde de zarar) |
| H2: fark (aynı − ters), %95 aralık > 0 | +0.24 [−0.02, +0.48], geçmedi | +0.10 [−0.27, +0.48], geçmedi |

## Yorum

- Canlı işlemlerin %75'i zaten EMA yönünde; onay şartının eleyecek fazla işlemi yok.
- Aynı yöndeki canlı işlemler komisyon ve funding'den önce de zararda (−0.12R; slipaj dahil).
- "Yönü EMA versin, giriş anını price action seçsin" biçimi ayrıca koşulmadı: canlı girişin rastgele girişten iyi
  olduğu ölçülemedi (`2026-12-26-entry-vs-random-result.md`), yani zamanlamadan katkı beklemek için kanıt yok.

## Sınırlar

- İki strateji de bu dönemleri daha önce görmüştü; olumlu sonuç bile yalnız tam kapı koşusuna gerekçe olurdu.
- Kayıtlı işlemler süzüldü. Elenen işlemin yerine açılabilecek başka işlem modellenmedi.
