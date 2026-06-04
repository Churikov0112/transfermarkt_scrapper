from __future__ import annotations

import os
import sys

import requests

from tm_common import load_json, request, save_json

PLAYERS_FILE = os.getenv("TM_PLAYERS_FILE", "tm_players_urls.json")
MARKET_VALUES_FILE = os.getenv("TM_MARKET_VALUES_FILE", "tm_players_market_values.json")
API_BASE_URL = os.getenv("TM_API_BASE_URL", "http://localhost:8000")


def fetch_market_value(player_id):
    api_url = f"{API_BASE_URL}/players/{player_id}/market_value"
    print(f"    FETCH market_value id={player_id}", flush=True)
    try:
        resp = request("GET", api_url, timeout=20, use_cache=True)
    except requests.RequestException as exc:
        print(f"    EXC: {exc}", flush=True)
        return None
    if resp.status_code == 503:
        print(f"    SKIP market_value id={player_id} status=503", flush=True)
        return None
    if resp.status_code >= 400:
        print(f"    SKIP market_value id={player_id} status={resp.status_code}", flush=True)
        return None
    try:
        return resp.json()
    except ValueError:
        return None


def main():
    players = load_json(PLAYERS_FILE, [])
    if not players:
        print(f"Файл {PLAYERS_FILE} пуст или не найден")
        return 1

    print(f"[4/7] market values игроков: {len(players)}")
    print(f"API: {API_BASE_URL}")
    print("Resume cache: используется (см. TM_CACHE_PATH)")

    market_values = []
    skipped = 0

    for i, player in enumerate(players, 1):
        player_id = player.get("id")
        if not player_id:
            print(f"  [{i}/{len(players)}] SKIP player without id", flush=True)
            skipped += 1
            continue

        market_value = fetch_market_value(player_id)
        if market_value is not None:
            market_values.append(market_value)

        status = "OK" if market_value else "NO_VALUE"
        print(f"  [{i}/{len(players)}] {status} player_id={player_id} ok={len(market_values)}", flush=True)

    save_json(MARKET_VALUES_FILE, market_values)
    print(f"\nСохранено: {MARKET_VALUES_FILE} ({len(market_values)} записей, {skipped} пропущено)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
