"""
Сбор профилей игроков через локальный transfermarkt-api.

Изменения относительно старого скрипта:
  - убран ручной MAX_WORKERS / DELAY — concurrency и rate-limit
    управляются глобальным tm_common (AIMD + token-bucket)
  - sequential по списку, но фактический параллелизм даёт adaptive semaphore
    в tm_common (внутри request)
  - resume cache в SQLite — повторный запуск пропустит уже сделанное
  - 503 от локального API ретраится прозрачно
"""

from __future__ import annotations

import os
import sys

import requests

from tm_common import load_json, request, save_json

PLAYERS_FILE = os.getenv("TM_PLAYERS_FILE", "tm_players_urls.json")
PLAYERS_PROFILES_FILE = os.getenv("TM_PLAYERS_PROFILES_FILE", "tm_players_profiles.json")
CLUBS_URLS_FILE = os.getenv("TM_CLUBS_URLS_FILE", "tm_clubs_urls.json")
API_BASE_URL = os.getenv("TM_API_BASE_URL", "http://localhost:8000")


def fetch_player_profile(player_id):
    api_url = f"{API_BASE_URL}/players/{player_id}/profile"
    print(f"    FETCH player_profile id={player_id}", flush=True)
    try:
        resp = request("GET", api_url, timeout=20, use_cache=True)
    except requests.RequestException as exc:
        print(f"    EXC: {exc}", flush=True)
        return None
    if resp.status_code == 503:
        print(f"    SKIP player_profile id={player_id} status=503", flush=True)
        return None
    if resp.status_code >= 400:
        print(f"    SKIP player_profile id={player_id} status={resp.status_code}", flush=True)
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

    print(f"[2/7] профили игроков: {len(players)}")
    print(f"API: {API_BASE_URL}")
    print(f"Resume cache: используется (см. TM_CACHE_PATH)")

    profiles = []
    skipped = 0
    for i, player in enumerate(players, 1):
        player_id = player.get("id")
        if not player_id:
            print(f"  [{i}/{len(players)}] SKIP player without id", flush=True)
            skipped += 1
            continue

        profile = fetch_player_profile(player_id)
        item = {
            "id": str(player_id),
            "name": player.get("name"),
            "profile": profile,
        }
        profiles.append(item)
        status = "OK" if profile else "NO_PROFILE"
        print(f"  [{i}/{len(players)}] {status} player_id={player_id} ok={sum(1 for p in profiles if p['profile'])}",
              flush=True)

    # Сводим клубы из профилей
    clubs_by_id: dict[str, dict] = {}
    for item in profiles:
        profile = item.get("profile")
        if not isinstance(profile, dict):
            continue
        club = profile.get("club")
        if not isinstance(club, dict):
            continue
        cid = club.get("id")
        if not cid:
            continue
        cid = str(cid)
        clubs_by_id.setdefault(cid, {"id": cid, "name": club.get("name")})

    save_json(PLAYERS_PROFILES_FILE, profiles)
    save_json(CLUBS_URLS_FILE, list(clubs_by_id.values()))
    print(f"\nСохранено: {PLAYERS_PROFILES_FILE} ({len(profiles)} записей, {skipped} пропущено)")
    print(f"Сохранено: {CLUBS_URLS_FILE} ({len(clubs_by_id)} клубов)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
