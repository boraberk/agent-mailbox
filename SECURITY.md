# Security Policy

[Türkçe](#güvenlik-politikası)

## Report a vulnerability

Use GitHub's [private vulnerability reporting form](https://github.com/boraberk/agent-mailbox/security/advisories/new).
You can also select **Report a vulnerability** on the [Security tab](https://github.com/boraberk/agent-mailbox/security).
If the form is unavailable, open a public issue asking for a private contact method.
Keep the details of the vulnerability private.

Include the affected commit or version, your operating system and Python version, a minimal reproduction using synthetic data, the observed result, and the security impact. Do not include real mailbox contents, credentials, session identifiers, or other people's personal information.

## Scope and trust boundaries

This project coordinates agents through local files. It does not provide a hosted service or a security boundary against a malicious process already running with the same user's file permissions. Useful reports include unintended mailbox or shared-memory disclosure, unauthorized local writes, path or link redirection, unsafe process invocation, and leaks through logs or examples.

Test only systems and data you control. We review reports through GitHub's private advisory workflow.
There is no guaranteed response or fix timeline.

## Güvenlik politikası

Bir güvenlik açığı bulursanız [GitHub'ın özel bildirim formunu](https://github.com/boraberk/agent-mailbox/security/advisories/new)
kullanın. [Security sekmesinde](https://github.com/boraberk/agent-mailbox/security) **Report a vulnerability** seçeneğini de kullanabilirsiniz.
Forma erişemiyorsanız herkese açık bir issue'da yalnızca özel iletişim kanalı isteyin.
Açığın ayrıntılarını oraya yazmayın.

Etkilenen sürümü veya commit'i, işletim sisteminizi, Python sürümünü, yapay verilerle örnek adımları,
gözleminizi ve güvenlik etkisini belirtin. Gerçek posta içeriğini, giriş bilgilerini, oturum
kimliklerini veya başka kişilerin özel bilgilerini eklemeyin.

Araçlar yerel dosyalarla çalışır. Aynı kullanıcı yetkisiyle çalışan süreçler bu dosyalara erişebilir.
İstenmeyen veri paylaşımlarını, yanlış konuma yazmayı, güvensiz işlem başlatmayı ve günlüklerdeki
veri sızıntılarını bildirebilirsiniz. Yalnızca denetiminizdeki sistemlerle ve verilerle test yapın.
Bildirimleri GitHub üzerinden özel olarak inceliyoruz. Belirli bir yanıt veya düzeltme süresi taahhüt etmiyoruz.
