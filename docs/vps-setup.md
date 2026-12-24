# Настройка студии на VPS с Telegram

Сначала проверьте бесплатную сборку. Затем подключайте по одному внешнему генератору. Внешние вызовы зависят от доступа к API, региона, модели и тарифа вашего аккаунта. Подключать все сервисы одновременно необязательно.

## 1. Защитить уже загруженные материалы

В каталоге действующей установки, под тем же именем Compose-проекта и с тем же томом, сохраните копию БД. Скопируйте её и файлы проектов и референсов на отдельный диск. Проверьте свободное место перед рендером.

```bash
sudo docker compose exec api python scripts/backup.py /studio/data/backups
df -h .
umask 077
if [ -f .env ]; then
    cp .env ".env.backup-$(date +%Y%m%d-%H%M%S)"
else
    cp .env.example .env
fi
chmod 600 .env
nano .env
```

Держите резервные копии окружения вне Git и Docker build context. При наличии действующего .env перенесите в него недостающие строки из .env.example, сохранив токены, ID и пути. Одна переменная — одна строка. Лишние имена настроек игнорируются. Не публикуйте .env и вывод Compose с раскрытыми значениями.

## 2. Проверить доступ и хранилище

Для стандартного тома Compose оставьте `DATABASE_URL=sqlite:///data/studio.db` и `DATA_DIR=data`. Это пути внутри контейнера. Переключение БД, имени проекта Compose или тома может открыть пустую библиотеку.

- TELEGRAM_BOT_TOKEN — токен существующего бота из [BotFather](https://t.me/BotFather). Запускайте один процесс опроса на токен.
- TELEGRAM_ALLOWED_USER_IDS — числовые ID владельцев в JSON, например `[123456789]`. Выберите тот же ID, под которым загружены референсы. Каждый ID получает свою библиотеку. Бот принимает только личные сообщения.
- API_USER_TOKENS — для работы только через Telegram оставьте `{}`. Для REST сгенерируйте локально отдельный секрет `openssl rand -hex 32`. Формат — JSON-словарь, например `{"123456789":"ВСТАВЬТЕ_СЮДА_СГЕНЕРИРОВАННЫЙ_ТОКЕН"}`. Замените ID и значение. Минимум 32 символа, каждый токен уникален. Заголовок HTTP — Authorization: Bearer ТОКЕН. Порт 8000 привязан к localhost.

## 3. Все настройки генерации

Сначала оставьте AGENT_MODE, IMAGE_PROVIDER, AUDIO_PROVIDER и VIDEO_PROVIDER в mock. Все ключи можно оставить пустыми, бюджеты и оценки равными нулю. Выбранные имена моделей ниже — примеры для проверки в кабинете провайдера. Работа с реальными аккаунтами требует пробного запроса. Для первого платного теста активируйте только один этап.

| Задача | Что включить и где взять доступ | Что задать |
|---|---|---|
| Чат, концепция, сценарий | AGENT_MODE=openai, OPENAI_API_KEY из [OpenAI Platform](https://platform.openai.com/api-keys) | OPENAI_MODEL=gpt-5.4-mini, OPENAI_MAX_OUTPUT_TOKENS=6000, OPENAI_TEXT_ESTIMATE_CENTS > 0. Требуется Responses API со структурированным выводом. При обрыве длинного сценария проверьте лимит токенов. |
| Кадры OpenAI | IMAGE_PROVIDER=openai, тот же OPENAI_API_KEY | OPENAI_IMAGE_MODEL=gpt-image-2.5-flare, OPENAI_IMAGE_SIZE=1024x1536, OPENAI_IMAGE_QUALITY=medium, OPENAI_IMAGE_ESTIMATE_CENTS > 0. Размер 2:3. Проверьте композицию под 9:16. При наличии референсов применяется images.edit. |
| Кадры Gemini | IMAGE_PROVIDER=gemini, GEMINI_API_KEY из [Google AI Studio](https://aistudio.google.com/apikey) | GEMINI_IMAGE_MODEL=gemini-3.1-flash-image, GEMINI_IMAGE_SIZE=1K, GEMINI_IMAGE_ESTIMATE_CENTS > 0. Проверяйте поддержку Interactions API с изображениями и доступность модели. |
| Реплики | AUDIO_PROVIDER=elevenlabs, ELEVENLABS_API_KEY из кабинета ElevenLabs с правом Text to Speech | ELEVENLABS_MODEL=eleven_multilingual_v2, ELEVENLABS_ESTIMATE_CENTS_PER_1000_CHARS > 0. ID голосов задаются отдельно через /voice_set. |
| Видео | VIDEO_PROVIDER=kling, KLING_API_KEY из кабинета API Kling | KLING_MODEL=kling-3.0 или kling-2.6. KLING_RESOLUTION=1080p для двух кадров. KLING_ESTIMATE_CENTS_PER_SECOND > 0. Адаптер передаёт значение как Bearer без префикса в переменной. Уточните совместимость авторизации и региона api-singapore.klingai.com. Если выданы только Access Key и Secret Key, текущий адаптер не формирует из них токен и не обновляет его. |

Проверьте доступность и цены в своих кабинетах. Используйте ключи с доступом к нужным операциям. Не передавайте ключи в Telegram или в память режиссёра. Подключённый OpenAI-агент может выполнить несколько оплачиваемых вызовов на одно сообщение, включая распознавание намерения. Отдельная кнопка перед каждым текстовым вызовом отсутствует. Явный выбор провайдера в /frame_gen переопределяет IMAGE_PROVIDER. Для полностью бесплатного теста держите ключи отключёнными и оценки нулевыми.

**Официальные справочники** — [OpenAI, текст](https://developers.openai.com/api/docs/models/gpt-5.4-mini), [OpenAI, изображения](https://developers.openai.com/api/docs/guides/image-generation), [Gemini](https://ai.google.dev/gemini-api/docs/image-generation), [ElevenLabs](https://elevenlabs.io/docs/api-reference/text-to-speech/convert-with-timestamps), [Kling](https://kling.ai/document-api/api/get-started/authentication).

## 4. Оценки расходов и ограничения

Все денежные поля заполняйте целыми центами USD. Оценка — сумма, которую студия резервирует перед вызовом. Возьмите цену по своему тарифу и округлите вверх с запасом. Фактический счёт сверяйте с кабинетом провайдера.

- OPENAI_TEXT_ESTIMATE_CENTS — один текстовый запрос, включая входной контекст и выходные токены.
- OPENAI_IMAGE_ESTIMATE_CENTS и GEMINI_IMAGE_ESTIMATE_CENTS — один вариант изображения с учётом входных референсов и редактирования. Два варианта расходуют две оценки.
- ELEVENLABS_ESTIMATE_CENTS_PER_1000_CHARS — 1000 символов. Расчёт для каждой реплики округляется вверх.
- KLING_ESTIMATE_CENTS_PER_SECOND — секунда оплачиваемого видео. При 12 сценах по 4 секунды и 12 запросах по 5 секунд заложите 60 оплачиваемых секунд, даже если итоговый монтаж займёт 48 секунд. Повторные версии учитывайте отдельно.

Пример **самостоятельно выбранных** ограничений для пробного проекта и всей установки за календарный месяц UTC. Замените значения своим бюджетом. Если строки в .env начинаются с #, уберите # для активации. У изображений действуют и общие, и собственные лимиты.

```dotenv
PROJECT_BUDGET_CENTS=1000
MONTHLY_BUDGET_CENTS=5000
IMAGE_PROJECT_BUDGET_CENTS=300
IMAGE_MONTHLY_BUDGET_CENTS=1500
```

Это $10 на проект и $50 на месяц, в том числе до $3 и $15 на изображения соответственно. Общий месячный расход учитывается по всем владельцам. Пример арифметики при условном тарифе $0.125 в секунду — задайте как минимум 13 центов за секунду, тогда резерв на клип 5 секунд составит 65 центов. Установите лимиты также на стороне провайдеров, если эта возможность доступна. В Telegram сверяйте /costs и /image_costs.

## 5. Сервер 4 vCPU, 8 ГБ ОЗУ

Начните со значений из .env.example. IMAGE_MAX_REFERENCES=6 ограничивает набор на запрос суммарно по персонажам. IMAGE_TIMEOUT_SECONDS=240 и MEDIA_TIMEOUT_SECONDS=240 — таймауты запросов. Для CPU-монтажа оставьте FINAL_RENDER_CRF=19, FINAL_RENDER_MAXRATE_KBPS=5000, FINAL_RENDER_THREADS=2, FINAL_RENDER_TIMEOUT_SECONDS=600. При высокой загрузке уменьшите WORKER_CONCURRENCY с 2 до 1. WORKER_POLL_SECONDS=10 и WORKER_MAX_POLL_ATTEMPTS=180 управляют опросом внешних заданий. WORKER_MAX_MOCK_ATTEMPTS=2 задаёт максимум попыток для восстанавливаемых локальных и тестовых операций.

После изменения окружения пересоздайте сервисы. Команда config -q проверяет конфигурацию без печати секретов.

```bash
sudo docker compose --profile telegram config -q
sudo docker compose --profile telegram up -d --build
sudo docker compose --profile telegram ps -a
curl -fsS http://127.0.0.1:8000/health
```

У migrate ожидается завершение с кодом 0. У api, worker и bot ожидается статус Up. Проверка /health не подтверждает доступ к внешним провайдерам.

### Как проверить настройки внутри контейнера

Эта проверка скрывает значения ключей и работает локально. При ошибке типа переменной проверьте JSON, целые числа и имена настроек в .env. Для стандартного профиля Telegram оба поля доступа обязательны.

```bash
sudo docker compose exec -T api python - <<'PY'
from app.config.settings import Settings
from app.providers.images.factory import image_config
from app.providers.media.kling import SUPPORTED_MODELS

s = Settings()
def check(condition, message):
    if not condition:
        raise SystemExit(message)
check(s.telegram_bot_token.get_secret_value() and s.telegram_allowed_user_ids,
      "Check TELEGRAM_BOT_TOKEN and TELEGRAM_ALLOWED_USER_IDS")
modes = (s.agent_mode, s.image_provider, s.audio_provider, s.video_provider)
if any(value != "mock" for value in modes):
    check(s.project_budget_cents and s.monthly_budget_cents, "Check shared budgets")
if s.agent_mode == "openai":
    check(s.openai_text_estimate_cents, "Check OPENAI_TEXT_ESTIMATE_CENTS")
if s.image_provider != "mock":
    check(s.image_project_budget_cents and s.image_monthly_budget_cents, "Check image budgets")
    image_config(s, s.image_provider)
if s.audio_provider == "elevenlabs":
    check(s.elevenlabs_api_key.get_secret_value() and s.elevenlabs_model.strip()
          and s.elevenlabs_estimate_cents_per_1000_chars, "Check ElevenLabs settings")
if s.video_provider == "kling":
    check(s.kling_api_key.get_secret_value() and s.kling_model in SUPPORTED_MODELS
          and s.kling_estimate_cents_per_second, "Check Kling settings")
print("Local settings OK (agent, images, audio, video):", *modes)
PY
```

## 6. Исходные данные режиссёра

Библиотека привязана к владельцу. Откройте /library и найдите точные id в characters. Используйте эти значения вместо ПЕРСОНАЖ. library.json — экспорт. Редактирование скачанного файла не меняет базу.

1. Для каждого участника подготовьте чистые одиночные изображения без посторонних героев, надписей и водяных знаков. Удобный набор — полный рост, лицо крупно, ракурс три четверти. Отправьте каждое отдельно с подписью `/reference ПЕРСОНАЖ` до 10 МБ на изображение. Утвердите каждую загрузку и повторно проверьте reference_ids. Для платных кадров требуется минимум один утверждённый референс на каждого персонажа сцены. Если готова только Низя, начните с неё одной.
2. Скопируйте voice_id каждого говорящего персонажа из ElevenLabs и выполните `/voice_set ПЕРСОНАЖ VOICE_ID ПОДТВЕРЖДАЮ`. Ключ ElevenLabs остаётся в .env. Проверьте поле voice_id в новой выгрузке /library. Замена действующего голоса потребует согласовать зависимые материалы снова.
3. Подготовьте отдельно описание продукта, проверенные свойства, разрешённые формулировки, ограничения, палитру HEX, графический стиль, внешность и речевые особенности каждого героя. В этой версии паспорта создаются при первой инициализации из app/services/library.py. Полноценный импорт этих полей через library.json отсутствует. Сверьте исходные сведения с каноном. Для текущего проекта передайте подтверждённые факты в идее или правке концепции. Не меняйте SQLite вручную.
4. После создания проекта используйте /remember для коротких творческих замечаний. Подтвердите каждое кнопкой до создания следующего проекта. Проверьте /memory. Замечания не обновляют паспорта. В mock тексты присутствуют в промптах изображений и видео сценария, полноценное смысловое применение требует управляющей модели.
5. В каждом новом проекте загрузите собственные материалы при необходимости. Прикрепите файл с подписью /music Название для фоновой музыки, /sfx Название для эффекта и /logo Название для логотипа. Для фона и эффектов используйте MP3/WAV, для логотипа — прозрачный PNG. Файл логотипа лучше отправить документом. Для автоматической расстановки эффектов имя должно совпасть с названием в сценарии. Проверьте /montage_media. Эти файлы относятся к конкретному проекту.

### Шаблон первой идеи

```text
Тема и ситуация: …
Зритель: …
Что должно произойти в первые 2 секунды: …
Участники: только Низя.
Подтверждённые факты о продукте: …
Допустимая фраза о бренде: …
Какие обещания и визуальные изменения исключить: …
Финал и действие зрителя: …
Длительность 45–55 секунд, вертикальный формат 9:16, язык русский.
```

## 7. Проверка без платной генерации

При четырёх mock-провайдерах можно выполнить полный тест в отдельном пользовательском пространстве. Выберите свободный числовой ID, отличный от Telegram ID владельцев. Он используется только внутри базы студии.

```bash
sudo docker compose exec api python -m app.cli --owner 7 render-demo
```

Для просмотра именно своей библиотеки замените 123456789 на ID из Telegram

```bash
sudo docker compose exec api python -m app.cli --owner 123456789 library
```

Для первого реального прогона включите сначала текст, затем один кадр (/frame_gen 1 1), одну реплику (/audio_gen 1 1 при наличии реплики), один клип (/video_gen 1) и финал (/render). Соблюдайте этапы согласования, включая все обязательные кадры, озвучку и черновик. Проверяйте /jobs и /costs после каждого шага. При сомнительном результате платного запроса проверьте кабинет и идентификатор задания у провайдера перед любым повтором.
