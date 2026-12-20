# Nizya Studio

Система управляемого режиссёром производства YouTube Shorts для VPN-бренда. Python 3.12+, SQLAlchemy/SQLite, Alembic, FastAPI, Aiogram 3, OpenAI Responses API. Первая итерация позволяет пройти от идеи до утверждённого структурированного сценария с версионными правками. Mock включён по умолчанию и работает без сетевых запросов к генеративным сервисам.

[Архитектура](docs/architecture.md) · [Roadmap](ROADMAP.md) · [Правила проекта](AGENTS.md)

## Локальный запуск (Ubuntu)

```bash
python3 --version  # >= 3.12
python3 -m venv .venv
source .venv/bin/activate
pip install -e '.[dev]'
cp .env.example .env
alembic upgrade head
python -m app.cli demo
pytest -q
```

Команда `demo` создаёт отдельный проект, генерирует концепцию и сценарий из 12 сцен на 48 секунд, правит сцену 3, сохраняет историю и утверждает сценарий v2. Она печатает JSON с результатом и работает только в mock-режиме.

### Ручной сценарий через CLI

```bash
nizya new 'Первый Shorts'
nizya chat 'Низя и Можна попадают в неожиданную ситуацию с VPN'
nizya approve concept 1
nizya next
nizya chat 'Переделай третью сцену. Низя должна выглядеть удивлённой'
nizya history
nizya storyboard --version 1
nizya storyboard --version 2
nizya approve script 2
nizya status
```

CLI сохраняет активный проект для владельца (локальный ID по умолчанию `1`). Чтобы использовать тот же каталог проектов, что Telegram, передайте `--owner TELEGRAM_USER_ID` перед командой. `nizya projects`, `nizya select PROJECT_ID`, `nizya --project PROJECT_ID status` позволяют работать с несколькими проектами. `nizya restore 3 --version 1` создаст новую версию сцены с содержимым v1. `nizya stop` / `nizya resume` приостанавливают и возобновляют workflow.

Mock создаёт предсказуемый демонстрационный сценарий и распознаёт типовые команды и номера сцен. Творческое понимание разнообразных формулировок доступно через OpenAI. Для осмысленной правки на одной сцене укажите её номер и цель.

### Telegram

Заполните `.env` на своей машине:

```dotenv
TELEGRAM_BOT_TOKEN=<token_from_BotFather>
TELEGRAM_ALLOWED_USER_IDS=[123456789]
AGENT_MODE=mock
```

```bash
python -m app.bot.main
```

Работа в личном чате с ботом. `/new Название`, затем идея обычным текстом. После согласования концепции нажмите «Следующий этап». `/status`, `/projects`, `/concept`, `/storyboard`, `/scene 3`, `/history`, `/stop`, `/resume`, `/library`, `/help`. Сценарий присылается текстом и JSON. Версии можно сравнить командами `/scene 3 1` и `/scene 3 2`. Кнопка «Предыдущая версия» появляется при просмотре актуальной отредактированной сцены.

Фото или файл с подписью `/reference nizya` либо `/reference mozhna` добавляется в библиотеку только после нажатия кнопки утверждения. Для локальной загрузки используйте `nizya reference nizya /path/to/image.png` и `nizya approve-reference REFERENCE_ID`. Паспорта пока содержат только переданные владельцем сведения; голосовые ID и другие поля заполнятся в следующих итерациях вместе с интеграцией озвучки. Бот обрабатывает сообщения параллельно; поздний результат правки после паузы или изменения проекта отклоняется. Устойчивая очередь длительных медиазадач запланирована в итерации 3.

### FastAPI

```bash
uvicorn app.api.main:app --host 127.0.0.1 --port 8000
```

Swagger UI — `http://127.0.0.1:8000/docs`. `/health` открыт. Все операции с проектами требуют индивидуального Bearer token. Сгенерируйте случайный токен локально `python -c 'import secrets; print(secrets.token_urlsafe(32))'` и добавьте в `.env` `API_USER_TOKENS={"123456789":"<токен>"}`. Число — ID владельца. Токены должны быть уникальны, минимум 32 символа. Без настроенных токенов API проекта закрыт. Пример запроса с токеном из локального окружения:

```bash
curl -H "Authorization: Bearer $STUDIO_API_TOKEN" http://127.0.0.1:8000/projects
```

### OpenAI (опционально)

Задайте `AGENT_MODE=openai`, `OPENAI_API_KEY`, `OPENAI_MODEL` (доступная вам модель с поддержкой Responses Structured Outputs) в `.env`. Адаптер использует `responses.parse` и Pydantic, ограничение выходных токенов `OPENAI_MAX_OUTPUT_TOKENS`. Повтор SDK отключён; ошибка не приводит к автоматической повторной генерации. Реальные текстовые вызовы тарифицируются вашим аккаунтом OpenAI. Бюджетирование, оценка и журнал стоимости появятся в итерации 3. Для использования без платных вызовов оставьте mock.

Документация: [OpenAI Structured Outputs](https://developers.openai.com/api/docs/guides/structured-outputs).

## Docker Compose на отдельной VPS

На Ubuntu с Docker Engine и Docker Compose v2.24+ скопируйте репозиторий и настройте `.env`. По умолчанию Compose запускает миграции и API, привязанный к loopback. Для Telegram применяется long polling, входящий порт боту не требуется.

```bash
cp .env.example .env       # затем заполнить необходимые настройки
chmod 600 .env
docker compose config -q
docker compose up -d --build
docker compose ps
curl http://127.0.0.1:8000/health
```

Чтобы дополнительно запустить Telegram после настройки токена и списка ID:

```bash
docker compose --profile telegram up -d --build
docker compose --profile telegram logs -f bot
```

Пример CLI в контейнере с действующей SQLite базой: `docker compose exec api python -m app.cli demo`. При обновлении проекта сначала создайте резервную копию, затем выполните `docker compose --profile telegram up -d --build` (профиль нужен только при работе бота). Один polling-процесс на токен. Не публикуйте API без HTTPS и подходящего reverse proxy; доступ из другой машины возможен через SSH-туннель. Для PostgreSQL установить `.[postgres]` и задать `postgresql+psycopg://...` в `DATABASE_URL`; перенос существующих данных является отдельной операцией.

### Данные и резервная копия

SQLite, референсы и будущие проекты хранятся под `data/` (в Compose — именованный том `studio-data`). `python scripts/backup.py data/backups` создаёт согласованный SQLite snapshot с проверкой целостности. Для контейнера — `docker compose exec api python scripts/backup.py /studio/data/backups`; извлеките резервную копию и каталог референсов на отдельный диск. Перед восстановлением остановите процессы, сохраните текущий том, замените БД проверенной копией, восстановите файлы и запустите миграции. Не копируйте активный SQLite-файл отдельно от WAL. Секреты хранятся отдельно в окружении.

## Границы итерации 1

Готовы проекты, библиотека и подтверждение референсов, согласования концепций и сценариев, структурированный сценарий, правки отдельных сцен, восстановление и история, локальный CLI/API/Telegram, контур Responses API. Граф в итерации 1 фиксирует план инвалидации для будущих материалов; сами медиа и их версии начнут появляться в итерации 2.

Далее — GPT Image/Gemini, версионирование медиафайлов, ElevenLabs и Kling, долговечная очередь/стоимость, черновой и финальный FFmpeg-монтаж, Resolve FCPXML, затем MCP. Точные модели и параметры внешних сервисов будут выбраны после проверки актуальных официальных API соответствующей итерации.

## Проверки итерации 1

В среде разработки пройдены 15 тестов Pytest: создание проекта, переходы и пауза, согласование, точечная правка, история и откат, план зависимостей реплик и изображений, сохранение состояния при перезапуске, поздний результат генерации, изоляция владельцев, Telegram allowlist, загрузка и подтверждение референса, FastAPI и мок SDK OpenAI с отключёнными повторами. CLI `demo` завершает проект в `script_approved`. Миграция проверена на чистой базе с upgrade/downgrade/upgrade, `alembic check` подтверждает соответствие схемы, резервная копия проверена SQLite integrity_check. Compose-конфигурация валидна для API и Telegram-профиля. Сборка и запуск контейнеров не проверены из-за отсутствия доступа к Docker daemon на машине разработки. Live Telegram и реальные платные вызовы OpenAI не осуществлялись.
