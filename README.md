# Transfermarkt scraper — устойчивая версия

Замена `tm_common.py` плюс мигрированный пример `tm_2_players_profiles_2.py` и
probe-скрипт `tm_probe.py`. Цель — собрать те же данные, что и старая версия,
но без банов: правильный rate limit, AIMD-конкурентность, circuit breaker,
respect `Retry-After`, ротация UA, TLS-fingerprint Chrome через curl_cffi
и SQLite-resume-кэш.

---

## Что внутри

| Файл | Роль |
|---|---|
| `tm_common.py` | HTTP-слой: token-bucket, AIMD-семафор, circuit breaker, кэш |
| `tm_probe.py` | Эмпирический замер потолка RPS на твоём IP |
| `tm_2_players_profiles_2.py` | Образец миграции (других скриптов) |
| `requirements.txt` | curl_cffi + bs4 + requests |

---

## Установка

```bash
py -3.13 -m venv .venv
.venv\Scripts\activate
py -3.13 -m pip install -r requirements.txt
```

Локальный `transfermarkt-api` (твой форк) поднимаешь как раньше:
```bash
uvicorn app.main:app --host 0.0.0.0 --port 8000
```

---

## 1. Сначала — probe (10-15 минут)

Замеряем реальный потолок RPS на текущем IP:
```bash
py -3.13 tm_probe.py
```
Дефолт пробует уровни `0.5, 1, 2, 3, 5 rps` по 30 запросов.
В конце увидишь рекомендованное значение `TM_RATE_LIMIT_RPS`.

Если IP сейчас под баном — все уровни покажут 403 / 429: подожди 24-48 часов
или сходи в probe с мобильного hotspot для ориентира на «чистом» IP.

---

## 2. Запуск парсинга

```bash
# из вывода probe
set TM_RATE_LIMIT_RPS=2.0
set TM_CONCURRENCY_INIT=4
set TM_CONCURRENCY_MAX=8

py -3.13 tm_1_teams_2.py
py -3.13 tm_2_players_profiles_2.py
py -3.13 tm_3_legends_profiles.py
py -3.13 tm_4_market_values_2.py
py -3.13 tm_5_clubs_2.py
py -3.13 tm_6_load_images_2.py
py -3.13 tm_7_compress_images_2.py
py -3.13 tm_999_prepare_data.py
```

Перезапуск любого шага — безопасный: успешные ответы закэшированы в
`tm_cache.sqlite3` и пропускаются.

---

## 3. ENV-параметры (все опциональны)

| ENV | Default | Что делает |
|---|---|---|
| `TM_RATE_LIMIT_RPS` | `2.0` | Глобальный потолок rps на весь процесс |
| `TM_RATE_LIMIT_BURST` | `3` | Размер ведра — короткие пики допустимы |
| `TM_CONCURRENCY_INIT` | `4` | Стартовое число одновременных воркеров |
| `TM_CONCURRENCY_MIN` | `1` | Нижняя граница AIMD |
| `TM_CONCURRENCY_MAX` | `8` | Верхняя граница AIMD |
| `TM_CONCURRENCY_AI_AFTER_OK` | `50` | После N успехов — concurrency +1 |
| `TM_HTTP_MAX_RETRIES` | `4` | Попыток на запрос |
| `TM_HTTP_TIMEOUT` | `30` | Таймаут одной попытки |
| `TM_RESPECT_RETRY_AFTER` | `1` | Уважать заголовок при 429/503 |
| `TM_CIRCUIT_FAILS` | `3` | Подряд ошибок до открытия предохранителя |
| `TM_CIRCUIT_PAUSE` | `60` | Пауза при открытом предохранителе, сек |
| `TM_CACHE_ENABLED` | `1` | SQLite-resume-кэш |
| `TM_CACHE_PATH` | `tm_cache.sqlite3` | Путь к кэшу |
| `TM_CACHE_TTL` | `604800` (7д) | TTL записей кэша |
| `TM_LOG_LEVEL` | `INFO` | Подробность логов |

---

## 4. Как мигрировать остальные скрипты

Старый код:
```python
from tm_common import create_session, request_with_retries

session = create_session()
resp = request_with_retries(session, "GET", url, ...)
```
Уже работает as-is — старая сигнатура сохранена и делегирует в новый стек.

Чтобы убрать ручные `MAX_WORKERS` / `ThreadPoolExecutor`:
1. Удали `ThreadPoolExecutor` и пиши обычный цикл.
2. Используй `tm_common.request("GET", url)` напрямую — параллелизм
   и rate-limit делает сам tm_common (за счёт adaptive semaphore + bucket).

Если хочется параллелизм всё равно — можно `ThreadPoolExecutor`, но **число
воркеров должно равняться `TM_CONCURRENCY_MAX`**, иначе бесполезно (запросы
всё равно встанут в семафор).

Образец полностью мигрированного скрипта — `tm_2_players_profiles_2.py`.

---

## 5. Что делать, если бан вернулся

1. Глянь `tm_probe.py` — он в начале покажет, что у тебя всё в 403/429.
2. Опусти `TM_RATE_LIMIT_RPS` до `1.0` или `0.5`.
3. Опусти `TM_CONCURRENCY_MAX` до `2`.
4. Если совсем плохо — всё-таки прокси. Через `curl_cffi.Session(proxies=...)`,
   передаётся через стандартный `proxies={"http": "...", "https": "..."}`
   в `request(...)` (нужно прокинуть kwargs).

---

## 6. Что улучшено относительно старой версии

| Было | Стало |
|---|---|
| `MAX_WORKERS=12` × 5 скриптов = 60 параллельных запросов | Один глобальный AIMD-семафор 1..8 |
| `REQUEST_DELAY=0` — ноль задержек | Token-bucket 2 rps, ведро 3 |
| Backoff локальный — 12 потоков ретраят независимо | Глобальный circuit breaker на серию ошибок |
| `Retry-After` не читался | Уважается явно |
| Один древний UA (Chrome 91) | Пул из 5 актуальных UA, ротация по запросу |
| TLS fingerprint = python-requests (легко детектится) | curl_cffi impersonates Chrome 131 |
| Падение в середине = старт с нуля | SQLite-resume: успешные ответы переживают перезапуск |
