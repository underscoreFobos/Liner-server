import threading
import time

import httpx

API = "https://api.deezer.com"
CACHE_TTL = 24 * 3600

_client = httpx.Client(timeout=8.0, headers={"User-Agent": "liner-server"})
_cache: dict[str, tuple[float, object]] = {}
_lock = threading.Lock()
_gate = threading.Semaphore(4)


def _get(path: str, params: dict | None = None):
    key = path + "?" + "&".join(f"{k}={v}" for k, v in sorted((params or {}).items()))
    with _lock:
        hit = _cache.get(key)
        if hit and hit[0] > time.time():
            return hit[1]
    try:
        with _gate:
            r = _client.get(API + path, params=params)
        data = r.json()
    except Exception:
        return None
    if not isinstance(data, dict) or data.get("error"):
        return None
    with _lock:
        if len(_cache) > 2000:
            for k in list(_cache)[:1000]:
                _cache.pop(k, None)
        _cache[key] = (time.time() + CACHE_TTL, data)
    return data


def _track(raw: dict) -> dict | None:
    artist = (raw.get("artist") or {}).get("name")
    if not raw.get("title") or not artist:
        return None
    return {
        "id": raw.get("id"),
        "title": raw.get("title_short") or raw["title"],
        "fullTitle": raw["title"],
        "artist": artist,
        "artistId": (raw.get("artist") or {}).get("id"),
        "durationMs": int(raw.get("duration") or 0) * 1000,
        "rank": int(raw.get("rank") or 0),
    }


def _tracks(data) -> list[dict]:
    return [t for t in (_track(r) for r in (data or {}).get("data") or []) if t]


def find(artist: str, title: str) -> dict | None:
    strict = _tracks(_get("/search", {"q": f'artist:"{artist}" track:"{title}"', "limit": 5}))
    if strict:
        return strict[0]
    loose = _tracks(_get("/search", {"q": f"{artist} {title}", "limit": 5}))
    return loose[0] if loose else None


def artist_radio(artist_id: int, limit: int = 50) -> list[dict]:
    return _tracks(_get(f"/artist/{artist_id}/radio", {"limit": limit}))


def artist_top(artist_id: int, limit: int = 25) -> list[dict]:
    return _tracks(_get(f"/artist/{artist_id}/top", {"limit": limit}))
