"""
Transfermarkt scraper — устойчивый HTTP-слой.

Заменяет старый tm_common.py на production-grade rate limiter:
  - глобальный token-bucket (общий для всех потоков, не per-worker)
  - AIMD adaptive concurrency (после 429 — режем concurrency пополам)
  - circuit breaker (после серии ошибок — глобальная пауза)
  - уважает заголовок Retry-After
  - ротация User-Agent из пула актуальных Chrome / Firefox
  - curl_cffi (имитация TLS fingerprint Chrome) с fallback на requests
  - SQLite resume cache: успешные ответы кэшируются по URL,
    повторный запуск пропускает уже сделанное

Все параметры читаются из ENV — см. README.
"""

from __future__ import annotations

import json
import logging
import os
import random
import re
import sqlite3
import threading
import time
from contextlib import contextmanager
from typing import Any, Iterable
from urllib.parse import urljoin, urlsplit

logger = logging.getLogger("tm_common")
if not logger.handlers:
    h = logging.StreamHandler()
    h.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s",
                                     datefmt="%H:%M:%S"))
    logger.addHandler(h)
    logger.setLevel(os.getenv("TM_LOG_LEVEL", "INFO"))

# --- HTTP backend: curl_cffi (TLS fingerprint Chrome) с fallback на requests ---
try:
    from curl_cffi import requests as _cffi_requests
    _BACKEND = "curl_cffi"
except ImportError:
    import requests as _cffi_requests
    _BACKEND = "requests"

import requests  # для исключений

# ============================== ENV / параметры ==============================
BASE_URL = "https://www.transfermarkt.com"
NATIONAL_TEAMS_URL = f"{BASE_URL}/statistik/weltrangliste"

HTTP_TIMEOUT = float(os.getenv("TM_HTTP_TIMEOUT", "30"))
HTTP_MAX_RETRIES = int(os.getenv("TM_HTTP_MAX_RETRIES", "4"))
RATE_LIMIT_RPS = float(os.getenv("TM_RATE_LIMIT_RPS", "2.0"))
RATE_LIMIT_BURST = int(os.getenv("TM_RATE_LIMIT_BURST", "3"))

CONCURRENCY_INIT = int(os.getenv("TM_CONCURRENCY_INIT", "1"))
CONCURRENCY_MIN = int(os.getenv("TM_CONCURRENCY_MIN", "1"))
CONCURRENCY_MAX = int(os.getenv("TM_CONCURRENCY_MAX", "2"))
CONCURRENCY_AI_AFTER_OK = int(os.getenv("TM_CONCURRENCY_AI_AFTER_OK", "50"))

CIRCUIT_FAILS = int(os.getenv("TM_CIRCUIT_FAILS", "3"))
CIRCUIT_PAUSE = float(os.getenv("TM_CIRCUIT_PAUSE", "60"))

RESPECT_RETRY_AFTER = os.getenv("TM_RESPECT_RETRY_AFTER", "1") == "1"
RETRY_STATUSES = {429, 500, 502, 503, 504, 520, 522, 524}

CACHE_PATH = os.getenv("TM_CACHE_PATH", "tm_cache.sqlite3")
CACHE_TTL = int(os.getenv("TM_CACHE_TTL", str(7 * 24 * 3600)))  # 7 дней
CACHE_ENABLED = os.getenv("TM_CACHE_ENABLED", "1") == "1"

# Пул реалистичных User-Agent (Chrome/Firefox 2024-2025).
USER_AGENTS = [
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/130.0.0.0 Safari/537.36",
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/130.0.0.0 Safari/537.36",
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:131.0) Gecko/20100101 Firefox/131.0",
    "Mozilla/5.0 (X11; Linux x86_64; rv:131.0) Gecko/20100101 Firefox/131.0",
]

DEFAULT_HEADERS = {
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "en-US,en;q=0.9,ru;q=0.8",
    "Accept-Encoding": "gzip, deflate, br",
    "Connection": "keep-alive",
    "Upgrade-Insecure-Requests": "1",
    "Sec-Fetch-Dest": "document",
    "Sec-Fetch-Mode": "navigate",
    "Sec-Fetch-Site": "none",
    "Sec-Fetch-User": "?1",
}


# =============================== Token bucket ================================
class TokenBucket:
    """Thread-safe token-bucket: rps токенов в секунду, ёмкость = burst."""

    def __init__(self, rps: float, burst: int):
        self.rps = max(rps, 0.01)
        self.capacity = max(burst, 1)
        self.tokens = float(self.capacity)
        self.last = time.monotonic()
        self.lock = threading.Lock()

    def acquire(self) -> None:
        while True:
            with self.lock:
                now = time.monotonic()
                self.tokens = min(self.capacity, self.tokens + (now - self.last) * self.rps)
                self.last = now
                if self.tokens >= 1.0:
                    self.tokens -= 1.0
                    return
                wait = (1.0 - self.tokens) / self.rps
            time.sleep(wait)


# ============================ Adaptive concurrency ===========================
class AdaptiveSemaphore:
    """AIMD-семафор: после CONCURRENCY_AI_AFTER_OK успехов поднимает потолок,
    после любого 429/5xx — multiplicative decrease (// 2, не ниже MIN)."""

    def __init__(self, init: int, min_v: int, max_v: int, ai_after_ok: int):
        self.min_v = max(min_v, 1)
        self.max_v = max(max_v, self.min_v)
        self.permits = max(min(init, self.max_v), self.min_v)
        self.in_use = 0
        self.ok_streak = 0
        self.ai_after_ok = ai_after_ok
        self.cv = threading.Condition()

    @contextmanager
    def __call__(self):
        self._acquire()
        try:
            yield
        finally:
            self._release()

    def _acquire(self):
        with self.cv:
            while self.in_use >= self.permits:
                self.cv.wait()
            self.in_use += 1

    def _release(self):
        with self.cv:
            self.in_use -= 1
            self.cv.notify()

    def on_success(self):
        with self.cv:
            self.ok_streak += 1
            if self.ok_streak >= self.ai_after_ok and self.permits < self.max_v:
                self.permits += 1
                self.ok_streak = 0
                logger.info("AIMD: concurrency +1 → %d", self.permits)
                self.cv.notify_all()

    def on_throttle(self):
        with self.cv:
            self.ok_streak = 0
            new_permits = max(self.permits // 2, self.min_v)
            if new_permits < self.permits:
                logger.warning("AIMD: concurrency %d → %d (throttled)", self.permits, new_permits)
                self.permits = new_permits


# ============================== Circuit breaker ==============================
class CircuitBreaker:
    """После N последовательных ошибок — глобальная пауза для всех потоков."""

    def __init__(self, threshold: int, pause: float):
        self.threshold = max(threshold, 1)
        self.pause = pause
        self.fails = 0
        self.opened_at = 0.0
        self.lock = threading.Lock()

    def gate(self):
        with self.lock:
            if self.opened_at and time.monotonic() < self.opened_at:
                wait = self.opened_at - time.monotonic()
            else:
                wait = 0
        if wait > 0:
            logger.warning("Circuit breaker: pausing %.1fs", wait)
            time.sleep(wait)

    def on_success(self):
        with self.lock:
            self.fails = 0
            self.opened_at = 0.0

    def on_failure(self):
        with self.lock:
            self.fails += 1
            if self.fails >= self.threshold:
                self.opened_at = time.monotonic() + self.pause
                logger.error("Circuit breaker OPEN for %.1fs (%d consecutive fails)",
                             self.pause, self.fails)


# ============================== Resume cache =================================
class ResumeCache:
    """SQLite-кэш ответов. Ключ — URL+method. Значение — статус, тело, ts.
    Идемпотентность для GET; перезапуск парсинга не дублирует работу."""

    def __init__(self, path: str, ttl: int):
        self.path = path
        self.ttl = ttl
        self.lock = threading.Lock()
        self._init_db()

    def _init_db(self):
        with sqlite3.connect(self.path) as con:
            con.execute("""
                CREATE TABLE IF NOT EXISTS http_cache (
                    key   TEXT PRIMARY KEY,
                    status INTEGER,
                    body  BLOB,
                    ts    INTEGER
                )
            """)
            con.execute("PRAGMA journal_mode=WAL")

    @staticmethod
    def _key(method: str, url: str) -> str:
        return f"{method.upper()} {url}"

    def get(self, method: str, url: str) -> tuple[int, bytes] | None:
        key = self._key(method, url)
        with self.lock, sqlite3.connect(self.path) as con:
            row = con.execute("SELECT status, body, ts FROM http_cache WHERE key=?", (key,)).fetchone()
        if not row:
            return None
        status, body, ts = row
        if time.time() - ts > self.ttl:
            return None
        return status, body

    def put(self, method: str, url: str, status: int, body: bytes) -> None:
        key = self._key(method, url)
        with self.lock, sqlite3.connect(self.path) as con:
            con.execute(
                "INSERT OR REPLACE INTO http_cache (key, status, body, ts) VALUES (?, ?, ?, ?)",
                (key, status, body, int(time.time())),
            )


# ============================== Глобальные синглтоны =========================
_bucket = TokenBucket(RATE_LIMIT_RPS, RATE_LIMIT_BURST)
_concurrency = AdaptiveSemaphore(CONCURRENCY_INIT, CONCURRENCY_MIN, CONCURRENCY_MAX,
                                 CONCURRENCY_AI_AFTER_OK)
_circuit = CircuitBreaker(CIRCUIT_FAILS, CIRCUIT_PAUSE)
_cache: ResumeCache | None = ResumeCache(CACHE_PATH, CACHE_TTL) if CACHE_ENABLED else None

logger.info("HTTP backend: %s | rps=%.2f burst=%d | concurrency %d..%d | cache=%s",
            _BACKEND, RATE_LIMIT_RPS, RATE_LIMIT_BURST, CONCURRENCY_MIN,
            CONCURRENCY_MAX, "on" if _cache else "off")


# ============================== Сессия ========================================
_thread_local = threading.local()


def _build_session():
    """Создаёт нативную сессию backend'а (curl_cffi имитирует Chrome)."""
    if _BACKEND == "curl_cffi":
        s = _cffi_requests.Session(impersonate="chrome131")
    else:
        s = _cffi_requests.Session()
    s.headers.update(DEFAULT_HEADERS)
    return s


def get_session():
    s = getattr(_thread_local, "session", None)
    if s is None:
        s = _build_session()
        _thread_local.session = s
    return s


def _ua():
    return random.choice(USER_AGENTS)


def _parse_retry_after(value: str | None, default: float) -> float:
    if not value:
        return default
    value = value.strip()
    if value.isdigit():
        return float(value)
    # HTTP-date — не парсим, используем дефолт
    return default


def _backoff(attempt: int, base: float = 1.0, cap: float = 30.0) -> float:
    return min(cap, base * (2 ** attempt)) + random.uniform(0, base)


# ============================== Главный запрос ================================
def request(method: str, url: str, *, timeout: float = HTTP_TIMEOUT,
            max_retries: int = HTTP_MAX_RETRIES, use_cache: bool = True,
            **kwargs) -> Any:
    """Единая точка входа. Прозрачно делает:
       cache → circuit gate → token bucket → adaptive semaphore → retry."""
    method = method.upper()

    if use_cache and _cache and method == "GET":
        hit = _cache.get(method, url)
        if hit and 200 <= hit[0] < 300:
            return _CachedResponse(hit[0], hit[1], url)

    last_exc: Exception | None = None
    for attempt in range(max_retries):
        _circuit.gate()
        _bucket.acquire()

        with _concurrency():
            session = get_session()
            headers = dict(kwargs.pop("headers", {}) or {})
            headers.setdefault("User-Agent", _ua())
            try:
                resp = session.request(method, url, timeout=timeout, headers=headers, **kwargs)
            except (requests.exceptions.Timeout, requests.exceptions.ConnectionError) as exc:
                last_exc = exc
                _concurrency.on_throttle()
                _circuit.on_failure()
                if attempt == max_retries - 1:
                    raise
                time.sleep(_backoff(attempt))
                continue
            except Exception as exc:  # curl_cffi имеет свои исключения
                last_exc = exc
                _circuit.on_failure()
                if attempt == max_retries - 1:
                    raise
                time.sleep(_backoff(attempt))
                continue

        status = resp.status_code

        if status == 429 or status in RETRY_STATUSES:
            _concurrency.on_throttle()
            _circuit.on_failure()
            if attempt == max_retries - 1:
                return resp  # пусть caller сам решает
            wait = _backoff(attempt)
            if RESPECT_RETRY_AFTER:
                wait = max(wait, _parse_retry_after(resp.headers.get("Retry-After"), wait))
            logger.warning("HTTP %d on %s → sleep %.1fs (attempt %d/%d)",
                           status, url, wait, attempt + 1, max_retries)
            try:
                resp.close()
            except Exception:
                pass
            time.sleep(wait)
            continue

        # успех
        _concurrency.on_success()
        _circuit.on_success()
        if use_cache and _cache and method == "GET" and 200 <= status < 300:
            try:
                _cache.put(method, url, status, resp.content)
            except Exception as exc:
                logger.debug("cache put failed: %s", exc)
        return resp

    if last_exc:
        raise last_exc
    raise RuntimeError(f"request failed without explicit exception: {method} {url}")


class _CachedResponse:
    """Лёгкая обёртка под интерфейс requests.Response для кэш-хитов."""

    def __init__(self, status: int, body: bytes, url: str):
        self.status_code = status
        self.content = body
        self.url = url
        self.headers: dict[str, str] = {}

    @property
    def text(self) -> str:
        return self.content.decode("utf-8", errors="replace")

    def json(self) -> Any:
        return json.loads(self.text)

    def raise_for_status(self) -> None:
        if 400 <= self.status_code < 600:
            raise requests.HTTPError(f"{self.status_code} (cached)")

    def close(self) -> None:
        pass


# ============================== Совместимость со старым кодом =================
def create_session():
    """Совместимость со старым tm_common.create_session()."""
    return get_session()


def request_with_retries(session, method, url, *, timeout=HTTP_TIMEOUT,
                          max_retries=HTTP_MAX_RETRIES, retry_statuses=None, **kwargs):
    """Старая сигнатура — игнорируем session/retry_statuses, делегируем в новый request().

    Это позволяет старым скриптам импортироваться без правок логики."""
    return request(method, url, timeout=timeout, max_retries=max_retries, **kwargs)


def get_soup(session, url, timeout=HTTP_TIMEOUT, max_retries=HTTP_MAX_RETRIES):
    from bs4 import BeautifulSoup  # локальный импорт — bs4 нужен только парсерам
    resp = request("GET", url, timeout=timeout, max_retries=max_retries)
    resp.raise_for_status()
    return BeautifulSoup(resp.text, "html.parser")


def get_json(session, url, timeout=HTTP_TIMEOUT, max_retries=HTTP_MAX_RETRIES, retry_statuses=None):
    resp = request("GET", url, timeout=timeout, max_retries=max_retries)
    resp.raise_for_status()
    return resp.json()


# ============================== Утилиты =======================================
def extract_id_from_url(url: str | None, entity_type: str = "player") -> str | None:
    if not url:
        return None
    m = None
    if entity_type == "player":
        m = re.search(r"/spieler/(\d+)(?:$|\?)", url) or \
            re.search(r"/profil/spieler/(\d+)(?:$|\?)", url)
    elif entity_type in {"team", "club"}:
        m = re.search(r"/verein/(\d+)(?:$|/|\?)", url)
    return m.group(1) if m else None


def load_json(path: str, default: Any) -> Any:
    try:
        with open(path, "r", encoding="utf-8") as f:
            return json.load(f)
    except (FileNotFoundError, json.JSONDecodeError):
        return default


def save_json(path: str, data: Any) -> None:
    with open(path, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)


def build_absolute_url(url: str | None) -> str | None:
    if not url:
        return None
    if url.startswith("http"):
        return url
    return urljoin(BASE_URL, url)


def host_of(url: str) -> str:
    return urlsplit(url).netloc
