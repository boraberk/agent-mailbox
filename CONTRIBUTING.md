# Contributing to agent-mailbox

[Türkçe](#katkı-rehberi) · [Code of conduct](CODE_OF_CONDUCT.md)

For suspected vulnerabilities, use the [private reporting process](SECURITY.md).
For other problems, [open a bug report or feature request](https://github.com/boraberk/agent-mailbox/issues/new/choose).

## Try a change locally

1. Install [Python 3 for Windows](https://www.python.org/downloads/windows/). The tools use the standard library. Shared memory needs SQLite with FTS5 support.
2. Open a fresh PowerShell window in your copy of [agent-mailbox](https://github.com/boraberk/agent-mailbox), in the folder containing `run_tests.py`.
3. Follow [Try a local mailbox](README.md#try-a-local-mailbox). It sets `AGENTS_ROOT` to a temporary folder. Use fictional messages only. Close that window when finished.

## Submit a change

Keep the change focused. Add a regression test for a bug and update both [English](README.md) and [Turkish](README.tr.md) instructions when behavior changes.

From the repository root, run:

```powershell
python run_tests.py
python scan.py
```

Summarize the results and note any skipped checks. Review the diff yourself. Never share real mail, session IDs, private paths, credentials, local settings, databases or raw logs.

Fork the repository, commit your changes on a branch and open a pull request against `main`.
If you used a coding assistant, check its output and explain which parts you verified.

## Katkı rehberi

[Davranış kurallarını](CODE_OF_CONDUCT.md#davranış-kuralları) okuyun. Olası güvenlik açıklarını
[özel olarak bildirin](SECURITY.md#güvenlik-politikası). Diğer konularda
[hata bildirimi veya özellik isteği](https://github.com/boraberk/agent-mailbox/issues/new/choose) açabilirsiniz.

1. Depoyu kendi hesabınıza çatallayın (fork) ve değişiklik için bir dal açın.
2. Python 3 kurulu bir bilgisayarda [geçici kutu örneğini](README.tr.md#yerel-posta-kutusunu-deneyin) deneyin.
   Ortak hafıza için SQLite'ın FTS5 desteği gerekir.
3. Hataları düzelttiğinizde hatayı yeniden üreten bir test ekleyin. Davranış değişikliklerini
   [İngilizce](README.md) ve [Türkçe](README.tr.md) belgelere yansıtın.
4. Depo kökünde `python run_tests.py` ve `python scan.py` çalıştırın. Değişiklikleri kendiniz inceleyin.
5. `main` dalına bir değişiklik önerisi (pull request) açın. Sonuçları, atladığınız kontrolleri ve
   varsa yapay zekâ çıktısının hangi bölümlerini doğruladığınızı özetleyin.

Gerçek iletileri, oturum kimliklerini, kişisel yolları, giriş bilgilerini, yerel ayarları,
veritabanlarını ve ham günlükleri paylaşmayın.
