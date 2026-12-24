# Sonuç — 1H yön → 15M bölge → 5M/3M CHoCH → FVG geri çekilme girişi (IS ön kapı, 2026-12-24)

> Ön kayıt: `docs/research/2026-12-24-mtf-choch-fvg-spec.md` (`aed7ffa`, koşudan önce push'landı).
> Araç: `tools/mtf_choch_fvg_event_study.py` (`a8f1cee`, 20 test).
> Family: `mtf-choch-fvg_1h-15m-5m_10sym_IS-2024-06-01_2025-06-01`, k = 4, her varyantın kendi kontrolü.
> Pencere: CHoCH barı 2024-06-01 → 2025-06-01, 10 sembol. Holdout ve saklı doğrulama dönemi **açılmadı**.
> Ham çıktı: `docs/research/outputs/2026-12-24-mtf-choch-fvg-is/` (işlem satırları hariç özet).

## Karar

**FAMILY KAPANDI** — hiçbir varyant spec §5 ön kapısını geçmedi. Strateji kodu yazılmadı.

| Varyant | n | kazanma | brüt R | NET R (0.07) | maker NET R | PF brüt | boot LB (α 0.05/4) | + sembol | medyan stop |
|---|---|---|---|---|---|---|---|---|---|
| A 5m, 15m bölge, 2R | 1 811 | 36 % | −0.044 | −0.259 | −0.204 | 0.93 | −0.129 | 3/10 | 1.33 % |
| B 5m, 15m likidite hedefi | 1 783 | 30 % | −0.051 | −0.280 | −0.224 | 0.92 | −0.166 | 5/10 | 1.29 % |
| C 3m, 15m bölge, 2R | 2 899 | 35 % | −0.028 | −0.287 | −0.221 | 0.95 | −0.105 | 5/10 | 1.06 % |
| D 5m, bölge şartı yok, 2R | 4 981 | 36 % | −0.019 | −0.245 | −0.186 | 0.97 | −0.076 | 3/10 | 1.20 % |

Huni (A): 31 911 5m CHoCH → 16 252'si 1h yönüne ters (atıldı) → 15 015 tekil olay → 10 099'unda 15m bölge
yok → 2 668'inde giriş FVG'si yok → 252 emir dolmadan hedefe kaçtı, 185 süre doldu → 1 811 dolan
(1 054 SL, 439 TP, 318 süre aşımı).

## Okuma

1. **Maliyet öncesi beklenti sıfır.** 2R hedefte başabaş kazanma oranı ≈ %33; ölçülen %36, süre aşımları
   dahil brüt ortalama −0.02…−0.05R. Dört varyant da aynı yerde: kurulum yönü tahmin etmiyor.
2. **Maliyet sonucu belirliyor.** İşlem başı maliyet ≈ 0.22–0.26R (taker), maker girişle ≈ 0.17–0.19R.
   Brüt sıfırken NET ≈ −0.25R. Stoplar beklenenden geniş (medyan ≈ %1.3) çıktı; maliyet/R bu yüzden
   15m ailesinden (0.36R) düşük, ama yine de kapatılamıyor.
3. **15M bölge şartı katkı vermedi.** A (bölgeli) −0.044R, D (bölgesiz) −0.019R; bölge işlem sayısını
   %64 azaltıyor, sonucu iyileştirmiyor. 3m (C) ile 5m (A) arasında da fark yok.
4. **Yapısal hedef (B) fark yaratmadı.** Medyan hedef 4.0R, kazanma %30, brüt −0.05R.
5. **Ters seçilim bu ailede ana etken değil.** Dolmadan kaçan emir azınlıkta (252'ye karşı 1 811 dolum);
   sorun dolan işlemlerin kendisinde: MFE medyanı 0.8R, işlemlerin %44'ü +1R'yi, %24'ü +2R'yi görüyor.
6. **Kontrol kolu bu çalışmada yanlı — ölçüt 4 geçersiz sayılmalı.** Kontrol brüt +0.12…+0.17R çıktı.
   Kontrol girişi 7 gün öncedir ama yönü, 7 gün **sonraki** 1h trendinden alır; trend yukarıysa bir hafta
   önce fiyat büyük olasılıkla daha aşağıdaydı. Bu ileriye bakış kontrolü şişirir. Karar bu ölçüte
   dayanmıyor: varyantlar ölçüt 1, 3, 5 ve 6'dan bağımsız olarak kalıyor. Aynı kusur yön filtresi olan
   önceki ailelerin (`htf-aligned`) kontrol kıyasında da vardır; oradaki "kontrolün gerisinde" okuması
   bu notla birlikte değerlendirilmelidir.
7. **Alt kırılımlar (keşif, karar değil):** tek brüt pozitif gruplar küçük ve tutarsız (A'da OB+FVG
   n=93 +0.08R ama C'de −0.08R; londra seansı +0.04R). Hiçbiri NET pozitif değil; bunlardan yeni varyant
   türetilmedi.

## Sınırlar

- Olaylar bağımsız ölçüldü (üst üste binme ≈ %27–33); portföy/eşzamanlı pozisyon sınırı yok.
- Tespitler LuxAlgo portundan (swing 50 / internal 5). "CHoCH" ağırlıkla internal yapıdır (A'da 1 517 /
  1 811); elle çizilen yapı ile birebir aynı olmayabilir.
- Operatör tarifindeki takdir payı (hangi bölge "iyi", hangi CHoCH "temiz") kurala dökülemedi; ölçülen,
  tarifin mekanik hâlidir.
- Tek pencere (12 ay). Saklı `[2025-06-01, 2026-06-08)` ve holdout okunmadı; geçen varyant olmadığı için
  açılmaları gerekmedi.
