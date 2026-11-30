# Облачный запуск: текущий статус

Версия Windows не является готовым Cloudflare Worker. Облачный сервер пока не развёрнут; текущий бот работает на компьютере владельца.

GitHub хранит исходники и релизы. GitHub Pages размещает статические сайты, а задание GitHub Actions ограничено по времени (6 часов для hosted runner). Это не надёжный круглосуточный сервер для long polling.

Для варианта без банковской карты рассматривается отдельный webhook-обработчик Cloudflare Workers Free с очередью Queues и постоянной базой D1. Telegram будет отправлять сообщения по HTTPS; постоянно включённый Windows-компьютер для обработки таких сообщений не понадобится. Это требует отдельной реализации, аккаунта Cloudflare и проверки реального развёртывания. Бесплатные лимиты не являются гарантией доступности или бессрочным SLA.

Нельзя одновременно запустить независимые polling-копии с одним ботом. После перехода на webhook локальный polling необходимо отключить. Для общего состояния и безопасного обновления OAuth-токенов нужен один владелец активной сессии и одна постоянная база; копирование SQLite и вращающихся токенов на два сервера само по себе не создаёт отказоустойчивость.

Токены Telegram и OpenAI нельзя помещать в репозиторий, Dockerfile или публичный конфигурационный файл. Они должны передаваться в защищённое хранилище облачного аккаунта. Перенос авторизации требует соблюдения процедуры OpenAI для удалённого хоста. Без этого нельзя утверждать, что резервный сервер готов.

Источники, проверенные 30 ноября 2026:

- https://docs.github.com/en/pages/getting-started-with-github-pages/what-is-github-pages
- https://docs.github.com/en/actions/reference/limits
- https://www.cloudflare.com/products/workers/
- https://developers.cloudflare.com/workers/platform/pricing/
- https://developers.cloudflare.com/queues/platform/pricing/
- https://developers.cloudflare.com/d1/platform/pricing/
- https://developers.openai.com/siwc/token-sharing-open-source/self-hosted-vms
