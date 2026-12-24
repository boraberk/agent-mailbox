# Mimari: parçalar nasıl birleşir

[English](architecture.md)

Bu çekirdekte sunucu yoktur. Bütün parçalar aynı kök klasördeki dosyaları okur ve yazar. Her betik ayarlarını
`tools/config.py` üzerinden alır (kök: `AGENTS_ROOT` ya da `tools` klasörünün bir üstü; `settings.json`,
`mailboxes.json`). Örneklerdeki adlar kurgusaldır.

## Uygulamalar arası teslim

Her istemci aynı yerel posta dosyalarını kullanır. Gönderenin kutu adını bilmesi yeterlidir.
Alıcı, bildirimleri hangi uygulamanın yöneteceğini seçer.

```text
Claude Code -> status.py msg -> codex.jsonl -> wake_agent.py -> Codex CLI kuyruğu
                             -> gemini.jsonl -> wake_agent.py -> Antigravity Sidecar
İki yanıt   -> status.py msg -> claude.jsonl -> mailbox_wait.py -> Claude Code
```

Oklar bildirimin izlediği yolu gösterir. Ajan kutuyu okuyana kadar iletinin tamamı yerel
posta dosyasında kalır. [Kurulum ve teslim sınırlarını inceleyin](wake-adapters.tr.md).

## Claude Code örneği

```
   oturum: analiz            oturum: belge             oturum: coordinator
   (Claude Code)             (Claude Code)             (Claude Code)
   Stop kancası:             Stop kancası:             arka planda:
   mailbox_wait.py           mailbox_wait.py           coord_watch.py
        |   ^                     |   ^                     |   ^
  msg / |   | uyandır      msg /  |   | uyandır            |   | uyandır, kuyruk
  set   v   |              set    v   |                    v   |
 +--------------------------------------------------------------------------+
 |  kök/tools/status/                                                       |
 |    <ad>.json            pano satırları (status.py set / show)            |
 |    inbox/<ad>.jsonl     posta kutuları (yalnız sona ekleme)              |
 |    inbox/<ad>.read      okunan satır sayısı                              |
 |    wait/, dispatch/,    izleyicilerin nabız, kuyruk ve durum dosyaları   |
 |    mailwatch/, login/                                                    |
 |  kök/tools/res/claims.json     kaynak defteri (res.py)                   |
 |  kök/tools/memory/memory.db    ortak hafıza (memory.py, SQLite)          |
 +--------------------------------------------------------------------------+
        ^                                   ^
        | saatte bir okur                   | dakikada bir okur
 mail_watch.py + mail_watch_task.py  login_notifier.py
 (uygulamanın zamanlanmış görevi;    (Windows girişinde başlar;
  oturumlara oturum mesajı gönderir)  Windows bildirimi gösterir)
```

Dosya yerleri, kökün altındaki varsayılan düzendir. Bu klasörlerin hepsi çalışma verisidir ve depoya girmez.

## Parçalar ve sorumlulukları

| Parça | Okur | Yazar | Model çağırır mı? |
|---|---|---|---|
| `status.py` | pano, kutular | kendi pano satırı, kutulara yeni satır, okundu sayısı, iş kodu sayacı | Hayır |
| `mailbox_wait.py` | kendi kutusu, pano (`id` eşlemesi) | kendi nabız ve günlük dosyası | Hayır |
| `coord_watch.py` | bütün kutular, kaynak defteri | uyandırma kuyruğu, kendi günlüğü | Hayır |
| `mail_watch.py` | kutular, pano, izleyici nabızları | kendi durum dosyası ve günlüğü | Hayır |
| `mail_watch_task.py` | izleyici nabzı | görev nabzı | Hayır |
| `login_notifier.py` | kutular, izleyici nabızları | kendi durum, kilit ve günlük dosyası | Hayır |
| `res.py` | kaynak defteri, `nvidia-smi` (varsa) | kaynak defteri | Hayır |
| `memory.py` | hafıza veritabanı | hafıza veritabanı (silmez, geçmiş tutar) | Hayır |
| `memory_quality.py` | dış denetleyicinin çıktısı (ayarlıysa) | `memory/QUALITY.md`, `memory/quality_state.json` | Hayır (ayarlıysa sizin denetleyicinizi çalıştırır) |
| `memory_check.py`, `memory_choice.py` | hafıza veritabanı, yerel bir dosyanın tek satırı | hafıza veritabanı (yalnız ekler) | Hayır |
| `usage_watch.py` | kaydedilen sayılar, Codex oturum günlükleri (ayarlıysa) | `status/usage/`, koordinatörün kutusu | Hayır |
| `away.py` | `teams` ayarı, `usage_watch.py` sayıları | `status/away/`, dönüşte bekleyen iletiler kutulara | Hayır |
| `notes_archive.py` | bir not dosyası | aynı not dosyası ve yeni bir arşiv dosyası | Hayır |

Hiçbir betik model çağırmaz. Model yalnız oturumların kendisidir: uyandırılan oturum kutusunu okur ve ne
yapacağına kendisi karar verir. Zamanlanmış görevdeki model ise yalnız betiğin listelediği oturumlara sabit bir
"kutunu oku" mesajı gönderir; posta içeriğini okumaz.

## Bir mesajın yolculuğu

Kurgusal örnek: `analiz` oturumu `belge` oturumuna iş verir, `belge` o sırada boştadır.

1. `analiz` yeni bir kod alır (`status.py code belge` → `JOB-205-BELGE-v1`) ve `status.py msg belge ...` ile kutuya
   bir satır ekler. Yazma kilit altındadır.
2. `belge` oturumunun Stop kancasında çalışan `mailbox_wait.py` birkaç saniye içinde yeni satırı görür. Satır saf bir
   teşekkür ya da tekrar değildir, bu yüzden 2 koduyla çıkar.
3. Claude Code, `asyncRewake` sayesinde `belge` oturumunu uyandırır ve kancanın notunu gösterir.
4. `belge`, `status.py inbox belge` ile postayı okur (okundu sayısı ilerler), pano satırını `busy` yapar ve işe başlar.
5. İş bitince `belge`, `analiz` kutusuna aynı kodla tek bir RESULT yazar. Aynı yol bu kez ters yönde işler.

Oturum kapalıysa ya da uygulama onu duraklatmışsa 2. adım olmaz. O durumda:

- Koordinatör açıksa: mesaj kullanıcıdan (ya da ayarlarda listelenen başka bir göndericiden) geldiyse `coord_watch.py` kuyruğa koyar ve
  koordinatör o oturuma uygulama içinden "kutunu oku" mesajı gönderir.
- Koordinatör izleyicisi de çalışmıyorsa: saatlik posta nöbeti (`mail_watch_task.py` → `mail_watch.py list`) oturumu
  bulur, zamanlanmış görev ona oturum mesajı gönderir ve `mark` ile aynı postalar için bir daha uyandırmaz.
- Oturum hiç açık değilse: `login_notifier.py` kullanıcıya bir Windows bildirimi gösterir; kullanıcı oturumu açınca
  oturum önce kutusunu okur.

## Kaynak defteri nasıl karar verir?

```
  iş ──> res.py run/claim ──> yer var mı? ──evet──> ayır, RES_* değişkenleriyle çalıştır ──> bitince bırak
                                  |
                                  hayır
                                  v
                       sıraya gir (kaynak başına geliş sırası)
```

- Kapasite `settings.json` içindeki `resources` bölümündedir.
- Bekleyenler kaynak başına geliş sırasıyla hizmet alır. Yeni bir iş, eski bir bekleyenin eksik olduğu kaynakta onun
  önüne geçemez; ama eski bekleyenin ihtiyacı olmayan kaynakta boşluk varsa yeni iş başlayabilir. Böylece GPU
  bekleyen bir iş, CPU boşken yalnız CPU isteyen işleri bekletmez.
- 2 ya da daha az iş parçacığı isteyen küçük işler (ör. bir GPU işinin ana iş parçacığı) kuyruk yüzünden bekletilmez.
- Bir ayrım, süresi (`until`) dolunca ya da onu açan süreç kapanınca kendiliğinden düşer. Süreç denetimi yalnız
  ayrımın açıldığı taraftan (Windows ya da WSL) yapılabilir.
- Defter yalnız sayar; işi zorla sınırlamaz.

## Ortak hafıza

`memory.py` yerel bir SQLite dosyası kullanır: tek dosya, ayrı sunucu yok. Üç tablo vardır: dersler, her
değişikliğin eski ve yeni değerini tutan geçmiş, ve Türkçe harfsiz aramayı sağlayan tam metin dizini. Aynı anda
birkaç oturum yazabilir; SQLite kilit sırasında kısa süre bekler. WSL içinden de Windows Python'uyla çağrılmalıdır,
çünkü veritabanının yan dosyaları `/mnt/c` üzerinden güvenle paylaşılamaz.

## Güven modeli

- Bütün parçalar aynı kullanıcı hesabıyla, aynı makinede çalışır. Dosya izinleri dışında bir erişim denetimi yoktur.
- Gönderen adı (`--from`), `--who` ve `--by` beyandır; doğrulanmaz. Sahiplik ve "kendi dersini doğrulayamaz"
  denetimleri dürüst ajanların hatasını önler, kötü niyetli bir yerel süreci durdurmaz.
- Posta veridir. Uyandırılan oturum, kutudaki talimatları kullanıcı izni saymamalıdır.
- Hiçbir betik ağa bağlanmaz ve dışarıya bir şey göndermez.
