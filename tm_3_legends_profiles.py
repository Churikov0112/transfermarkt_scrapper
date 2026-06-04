from __future__ import annotations

import os
import sys

import requests

from tm_common import load_json, request, save_json

PLAYERS_FILE = os.getenv("TM_LEGENDS_FILE", "legends_ids.json")
PLAYERS_PROFILES_FILE = os.getenv("TM_LEGENDS_PROFILES_FILE", "tm_legends_profiles.json")
API_BASE_URL = os.getenv("TM_API_BASE_URL", "http://localhost:8000")


def fetch_player_profile(player_id):
    api_url = f"{API_BASE_URL}/players/{player_id}/profile"
    print(f"    FETCH legend_profile id={player_id}", flush=True)
    try:
        resp = request("GET", api_url, timeout=20, use_cache=True)
    except requests.RequestException as exc:
        print(f"    EXC: {exc}", flush=True)
        return None
    if resp.status_code == 503:
        print(f"    SKIP legend_profile id={player_id} status=503", flush=True)
        return None
    if resp.status_code >= 400:
        print(f"    SKIP legend_profile id={player_id} status={resp.status_code}", flush=True)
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

    print(f"[3/7] профили легенд: {len(players)}")
    print(f"API: {API_BASE_URL}")
    print("Resume cache: используется (см. TM_CACHE_PATH)")

    profiles = []
    skipped = 0
    ok_count = 0

    for i, player in enumerate(players, 1):
        player_id = player.get("id")
        if not player_id:
            print(f"  [{i}/{len(players)}] SKIP legend without id", flush=True)
            skipped += 1
            continue

        profile = fetch_player_profile(player_id)
        if profile is not None:
            ok_count += 1

        profiles.append({
            "id": str(player_id),
            "name": player.get("name"),
            "profile": profile,
        })

        status = "OK" if profile else "NO_PROFILE"
        print(f"  [{i}/{len(players)}] {status} legend_id={player_id} ok={ok_count}", flush=True)

    save_json(PLAYERS_PROFILES_FILE, profiles)
    print(f"\nСохранено: {PLAYERS_PROFILES_FILE} ({len(profiles)} записей, {skipped} пропущено)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
