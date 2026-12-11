# Friday Drop — ИИ-агент для еженедельных релизов в Spotify

Автоматический ИИ-агент, который каждую пятницу собирает в Spotify плейлист **`Friday Drop — DD.MM.YYYY`** из свежих синглов и альбомов за последние 6 дней (UTC) тех артистов, которых вы указали в четверг в комментариях к GitHub Issue.

## Как это работает

1. **Четверг, 15:32 МСК (резервный cron в 16:37 МСК / 13:37 UTC):** [`thursday_prompt.yml`](.github/workflows/thursday_prompt.yml) открывает Issue `Пятничный дроп: кого добавляем?` с лейблом `friday-drop`, отправляет пуш и заранее прогревает кэш артистов из «Любимых треков».
2. **Вечер четверга:** Вы отправляете в комментарии к Issue общий список свежих релизов (`Артист - Название`).
3. **Пятница, 09:45 МСК (резервный cron в 10:47 МСК / 07:47 UTC):** GitHub Actions запускает [`friday_release.yml`](.github/workflows/friday_release.yml):
   - Передает **только текст комментариев** в Gemini (`gemini-3.5-flash-lite` со Structured Outputs и цепочкой резервных моделей) — если вы отправили сразу несколько списков, они объединяются в один уникальный список без дубликатов (включая оба варианта написания для двуязычных имен, например `Хаски` / `Husky`).
   - Загружает артистов из кэша **«Любимых треков»** Spotify (обновленного в четверг, `LIKED_CACHE_TTL_HOURS=72`, минимум `MIN_LIKED_TRACKS=1` лайкнутый трек) и оставляет пересечение с четверговым списком.
   - Собирает свежие синглы (`include_groups="single"`, 1 страница; опционально `INCLUDE_ALBUMS=true` и `APPEARS_ON_MAX_PAGES=1`) за последние 6 дней (UTC), пропуская релизы, где больше 4 треков (`MAX_TRACKS_PER_RELEASE=4`). При достижении лимита `429` плейлист всё равно создаётся из уже собранных треков.
   - Локально фильтрует треки (убирает `sped up`, `slowed`, `reverb`, `instrumental`, `acapella` и дубликаты).
   - Создает плейлист в вашем аккаунте Spotify, публикует отчет со ссылкой в Issue и закрывает его.
   - Если комментариев с артистами нет, Issue закрывается с пометкой «Артисты не указаны».

> **Соответствие Spotify Developer Terms:** метаданные и названия треков из Spotify не передаются в Gemini API — ИИ используется исключительно для парсинга ваших текстовых комментариев из GitHub Issue.

## Архитектура

```mermaid
flowchart TD
    THU[Четверг 16:00 UTC<br/>thursday_prompt.yml] -->|Создает Issue<br/>label: friday-drop| ISSUE[(GitHub Issue)]
    USER[Пользователь] -->|Комментарии с артистами| ISSUE

    FRI[Пятница 09:00 UTC<br/>friday_release.yml] --> ORCH[pipeline.py<br/>Оркестратор]
    ISSUE -->|Сырой текст комментариев| GHC[github_client.py]
    GHC --> ORCH
    ORCH -->|Только текст комментариев| AI[ai_parser.py<br/>Gemini 3.8 Flash]
    AI -->|Список артистов| ORCH

    ORCH -->|Поиск и релизы за 6 дн. UTC| SP[spotify_client.py<br/>Spotipy]
    SP -->|Кандидаты| FLT[track_filter.py<br/>Regex + дедупликация]
    FLT -->|Очищенные URI| SP
    SP -->|Ссылка на плейлист| ORCH
    ORCH -->|Итоговый отчет + закрытие Issue| GHC
```

## Структура проекта

```text
.
├── .github/workflows/
│   ├── thursday_prompt.yml      # Создание еженедельного Issue по четвергам
│   └── friday_release.yml       # Сборка плейлиста по пятницам
├── scripts/
│   └── get_spotify_token.py     # Однократное получение SPOTIFY_REFRESH_TOKEN
├── src/friday_drop/
│   ├── config.py                # Настройки через pydantic-settings
│   ├── models.py                # Pydantic-модели
│   ├── github_client.py         # Работа с GitHub Issues (PyGithub)
│   ├── ai_parser.py             # Парсинг комментариев через Gemini
│   ├── spotify_client.py        # Работа со Spotify Web API (spotipy)
│   ├── track_filter.py          # Локальный regex-фильтр и дедупликация
│   └── pipeline.py              # Основной пайплайн и CLI friday-drop
├── tests/                       # Unit-тесты (pytest)
├── .env.example
├── .gitignore
└── pyproject.toml
```

## Пошаговая настройка

### 1. Приложение Spotify и `SPOTIFY_REFRESH_TOKEN`

1. Перейдите в [Spotify Developer Dashboard](https://developer.spotify.com/dashboard) и создайте новое приложение.
2. В настройках приложения добавьте Redirect URI:
   ```text
   http://127.0.0.1:8888/callback
   ```
3. Скопируйте **Client ID** и **Client Secret**.
4. Локально установите проект и получите refresh-токен:
   ```bash
   python3 -m venv .venv
   source .venv/bin/activate
   pip install -e ".[dev]"

   cp .env.example .env
   # Укажите SPOTIFY_CLIENT_ID и SPOTIFY_CLIENT_SECRET в .env

   python scripts/get_spotify_token.py
   ```
5. Подтвердите доступ в открывшемся браузере и скопируйте выведенный `SPOTIFY_REFRESH_TOKEN`.

### 2. Ключ Google Gemini API

1. Откройте [Google AI Studio](https://aistudio.google.com/).
2. Создайте API-ключ и сохраните его как `GEMINI_API_KEY`.

### 3. Настройка GitHub Secrets

В вашем репозитории на GitHub откройте **Settings → Secrets and variables → Actions → New repository secret** и добавьте:

| Secret | Описание |
| :--- | :--- |
| `GEMINI_API_KEY` | API-ключ Google Gemini |
| `SPOTIFY_CLIENT_ID` | Client ID приложения Spotify |
| `SPOTIFY_CLIENT_SECRET` | Client Secret приложения Spotify |
| `SPOTIFY_REFRESH_TOKEN` | Refresh-токен, полученный через `scripts/get_spotify_token.py` |
| `NTFY_TOPIC` | *(Опционально)* Название секретного топика в [ntfy.sh](https://ntfy.sh/) для push-уведомления в четверг |

> `GITHUB_TOKEN` и `GITHUB_REPOSITORY` передаются в GitHub Actions автоматически (права `issues: write` уже настроены в workflow-файлах).

## Локальный запуск и тестирование

Запуск пайплайна локально (использует переменные из `.env`):
```bash
friday-drop
```

Запуск тестов и линтера:
```bash
pytest
ruff check .
```
