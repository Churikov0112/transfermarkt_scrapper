from __future__ import annotations

import os
import sys

import requests

from tm_common import extract_id_from_url, load_json, request, save_json

CLUBS_URL_FILE = os.getenv("TM_CLUBS_URLS_FILE", "tm_clubs_urls.json")
CLUBS_FILE = os.getenv("TM_CLUBS_FILE", "tm_clubs.json")
API_BASE_URL = os.getenv("TM_API_BASE_URL", "http://localhost:8000")


def fetch_club_profile(club_id):
    api_url = f"{API_BASE_URL}/clubs/{club_id}/profile"
    print(f"    FETCH club_profile id={club_id}", flush=True)
    try:
        resp = request("GET", api_url, timeout=20, use_cache=True)
    except requests.RequestException as exc:
        print(f"    EXC: {exc}", flush=True)
        return None
    if resp.status_code == 503:
        print(f"    SKIP club_profile id={club_id} status=503", flush=True)
        return None
    if resp.status_code >= 400:
        print(f"    SKIP club_profile id={club_id} status={resp.status_code}", flush=True)
        return None
    try:
        return resp.json()
    except ValueError:
        return None


def main():
    clubs = load_json(CLUBS_URL_FILE, [])
    if not clubs:
        print(f"Файл {CLUBS_URL_FILE} пуст или не найден")
        return 1

    print(f"[5/7] профили клубов: {len(clubs)}")
    print(f"API: {API_BASE_URL}")
    print("Resume cache: используется (см. TM_CACHE_PATH)")

    rows = []
    skipped = 0
    ok_count = 0

    for i, club in enumerate(clubs, 1):
        club_url = club.get("url")
        club_id = club.get("id") or extract_id_from_url(club_url, "club")
        if not club_id:
            print(f"  [{i}/{len(clubs)}] SKIP club without id url={club_url}", flush=True)
            skipped += 1
            continue

        profile = fetch_club_profile(club_id)
        if profile is not None:
            ok_count += 1

        rows.append({
            "id": str(club_id),
            "name": club.get("name"),
            "url": club_url,
            "profile": profile,
        })

        status = "OK" if profile else "NO_PROFILE"
        print(f"  [{i}/{len(clubs)}] {status} club_id={club_id} ok={ok_count}", flush=True)

    save_json(CLUBS_FILE, rows)
    print(f"\nСохранено: {CLUBS_FILE} ({len(rows)} записей, {skipped} пропущено)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
