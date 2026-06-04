"""
Probe-скрипт для эмпирического замера потолка transfermarkt.

Идея: бьём по простому endpoint'у с заданным RPS и фиксируем,
на какой попытке получили первый 429 / 403 / cloudflare-challenge.
По логам видно реальный потолок — production_rps = 0.7 * found_rps.

Запуск:
    py -3.13 tm_probe.py
ENV:
    TM_PROBE_URL          — URL для проб (default: главная)
    TM_PROBE_TOTAL        — сколько запросов на каждом уровне (default 30)
    TM_PROBE_LEVELS       — список RPS через запятую (default 0.5,1,2,3,5)
    TM_PROBE_COOLDOWN     — пауза между уровнями, сек (default 30)
"""

from __future__ import annotations

import os
import time

import requests

# отключаем кэш и circuit, чтобы probe был честным
os.environ["TM_CACHE_ENABLED"] = "0"
os.environ["TM_CIRCUIT_FAILS"] = "999"
os.environ["TM_RATE_LIMIT_RPS"] = "100"   # будем сами таймить
os.environ["TM_CONCURRENCY_INIT"] = "1"
os.environ["TM_CONCURRENCY_MAX"] = "1"
os.environ["TM_CONCURRENCY_MIN"] = "1"
os.environ["TM_HTTP_MAX_RETRIES"] = "1"

import tm_common  # после env

PROBE_URL = os.getenv("TM_PROBE_URL", "https://www.transfermarkt.com/")
TOTAL = int(os.getenv("TM_PROBE_TOTAL", "30"))
LEVELS = [float(x) for x in os.getenv("TM_PROBE_LEVELS", "0.5,1,2,3,5").split(",")]
COOLDOWN = float(os.getenv("TM_PROBE_COOLDOWN", "30"))

BLOCK_STATUSES = {403, 429, 503, 520, 522}


def _is_cf_challenge(resp) -> bool:
    text = (resp.text or "")[:5000].lower() if hasattr(resp, "text") else ""
    return "cf-chl" in text or "attention required" in text or "cloudflare" in text and "challenge" in text


def probe_level(rps: float) -> dict:
    interval = 1.0 / rps
    counts = {"ok": 0, "fail": 0, "blocked": 0, "first_block_at": None, "statuses": {}}
    print(f"\n=== probe @ {rps:.2f} rps × {TOTAL} requests (interval {interval:.2f}s) ===")
    t0 = time.monotonic()
    for i in range(1, TOTAL + 1):
        target = t0 + (i - 1) * interval
        delay = target - time.monotonic()
        if delay > 0:
            time.sleep(delay)
        try:
            resp = tm_common.request("GET", PROBE_URL, use_cache=False, max_retries=1)
            status = resp.status_code
            counts["statuses"][status] = counts["statuses"].get(status, 0) + 1
            if status in BLOCK_STATUSES or _is_cf_challenge(resp):
                counts["blocked"] += 1
                counts["first_block_at"] = counts["first_block_at"] or i
                marker = "🚫"
            elif 200 <= status < 400:
                counts["ok"] += 1
                marker = "✓"
            else:
                counts["fail"] += 1
                marker = "?"
            print(f"  [{i:>3}/{TOTAL}] {marker} HTTP {status}", flush=True)
            try: resp.close()
            except Exception: pass
        except requests.exceptions.RequestException as exc:
            counts["fail"] += 1
            print(f"  [{i:>3}/{TOTAL}] EXC {type(exc).__name__}: {exc}", flush=True)
    return counts


def main():
    print(f"Probe target: {PROBE_URL}")
    print(f"Levels (rps): {LEVELS}")
    print(f"Backend: {tm_common._BACKEND}")
    summary = []
    for rps in LEVELS:
        res = probe_level(rps)
        summary.append((rps, res))
        if res["blocked"] >= max(2, TOTAL // 10):
            print(f"  → блокировки начались на {rps} rps "
                  f"(первый бан на запросе #{res['first_block_at']})")
        else:
            print(f"  → чисто на {rps} rps "
                  f"(ok={res['ok']}, blocked={res['blocked']}, statuses={res['statuses']})")
        if rps != LEVELS[-1]:
            print(f"  cooldown {COOLDOWN}s …")
            time.sleep(COOLDOWN)

    # Итог
    print("\n=================== ИТОГ ===================")
    safe_rps = None
    for rps, res in summary:
        ok_ratio = res["ok"] / TOTAL if TOTAL else 0
        flag = "OK" if res["blocked"] == 0 else f"BLOCKED ({res['blocked']})"
        print(f"  {rps:>5.2f} rps · ok={ok_ratio:.0%} · {flag} · statuses={res['statuses']}")
        if res["blocked"] == 0:
            safe_rps = rps
    if safe_rps:
        recommended = safe_rps * 0.7
        print(f"\nРекомендация: TM_RATE_LIMIT_RPS={recommended:.2f} "
              f"(70% от найденного потолка {safe_rps} rps)")
    else:
        print("\nНа всех уровнях были блокировки — IP, возможно, уже под санкциями. "
              "Подожди 24-48ч или попробуй другой канал.")


if __name__ == "__main__":
    main()
