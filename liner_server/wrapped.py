from datetime import datetime, timedelta, timezone

from . import catalog, db

COUNTED_PLAY_MS = 30_000
MONTHS = ["January", "February", "March", "April", "May", "June", "July", "August", "September", "October", "November", "December"]
WEEKDAYS = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]


def _ts(value: str) -> datetime:
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


def _iso(value: datetime) -> str:
    return value.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


def _artist_cover(artist_id: str, fetch: bool) -> dict | None:
    if not artist_id:
        return None
    entity = db.get_entity("artist", artist_id)
    if entity and entity.get("cover"):
        return entity["cover"]
    if not fetch:
        return None
    try:
        full = catalog.get_artist(artist_id)
    except Exception:
        return None
    return (full or {}).get("cover")


def _clock(hour: int) -> str:
    if 5 <= hour < 9:
        return "early"
    if 9 <= hour < 17:
        return "day"
    if 17 <= hour < 22:
        return "evening"
    return "night"


def _personality(stats: dict) -> dict:
    t = stats["totals"]
    minutes = max(t["minutes"], 1)
    top_artist_share = stats["topArtists"][0]["minutes"] / minutes if stats["topArtists"] else 0
    top_track_share = stats["topTracks"][0]["minutes"] / minutes if stats["topTracks"] else 0
    discovery_share = t["newArtists"] / max(t["artists"], 1)
    night_share = sum(stats["hours"][h] for h in (22, 23, 0, 1, 2, 3, 4)) / minutes
    early_share = sum(stats["hours"][h] for h in (5, 6, 7, 8)) / minutes
    candidates = [
        ("The Devotee", "One artist had your whole heart. You didn't just listen, you moved in.", top_artist_share / 0.25),
        ("The Replayer", "When a song hits, you play it until it's part of your bloodstream.", top_track_share / 0.08),
        ("The Explorer", "Always chasing the next sound. Most of your artists were brand new to you.", discovery_share / 0.6),
        ("The Night Shift", "Your best listening happened after the world went quiet.", night_share / 0.3),
        ("The Sunrise Set", "You soundtracked the morning before anyone else was awake.", early_share / 0.2),
        ("The Shuffler", "Restless ears. You skip fast and keep the queue moving.", t["skipRate"] / 0.35),
        ("The Completionist", "You let songs finish. Every last second earned its place.", (t["avgCompletion"] - 0.5) / 0.4 if t["events"] >= 20 else 0),
    ]
    name, line, _ = max(candidates, key=lambda c: c[2])
    return {"name": name, "line": line}


def build(user_id: str, year: int, tz_minutes: int, fetch_covers: bool = True) -> dict:
    offset = timedelta(minutes=tz_minutes)
    start = datetime(year, 1, 1, tzinfo=timezone.utc) - offset
    end = datetime(year + 1, 1, 1, tzinfo=timezone.utc) - offset
    lo, hi = _iso(start), _iso(end)
    before = db.all_(
        "SELECT DISTINCT track_id FROM history WHERE user_id = ? AND listened_at < ? AND played_ms >= ?",
        user_id, lo, COUNTED_PLAY_MS,
    )
    rows = db.all_(
        "SELECT track_id, played_ms, completion, completed, skipped, loop_count, listened_at FROM history WHERE user_id = ? AND listened_at >= ? AND listened_at < ? ORDER BY listened_at",
        user_id, lo, hi,
    )
    tracks: dict[str, dict | None] = {}

    def track(tid: str) -> dict | None:
        if tid not in tracks:
            tracks[tid] = db.get_track(tid)
        return tracks[tid]

    heard_before = {r["track_id"] for r in before}
    known_artists: set[str] = set()
    for r in before:
        for a in (track(r["track_id"]) or {}).get("artists") or []:
            known_artists.add(a.get("id") or a.get("name") or "")

    per_track: dict[str, dict] = {}
    per_artist: dict[str, dict] = {}
    by_day: dict[str, int] = {}
    day_track: dict[tuple[str, str], int] = {}
    months = [0] * 12
    hours = [0] * 24
    weekdays = [0] * 7
    total_ms = plays = skips = completed = 0
    completion_sum = 0.0
    first = None
    for r in rows:
        ms = max(0, r["played_ms"])
        tid = r["track_id"]
        t = track(tid)
        duration = (t or {}).get("durationMs") or 0
        counts = ms >= COUNTED_PLAY_MS or r["completed"]
        counted = max(1, round(ms / duration) if duration > 0 else 1) if counts else 0
        local = _ts(r["listened_at"]) + offset
        day = local.date().isoformat()
        total_ms += ms
        plays += counted
        skips += 1 if r["skipped"] else 0
        completed += 1 if r["completed"] else 0
        completion_sum += r["completion"]
        by_day[day] = by_day.get(day, 0) + ms
        months[local.month - 1] += ms
        hours[local.hour] += ms
        weekdays[local.weekday()] += ms
        if not t:
            continue
        if first is None and counts:
            first = {"track": t, "at": r["listened_at"]}
        day_track[(day, tid)] = day_track.get((day, tid), 0) + counted
        pt = per_track.setdefault(tid, {"plays": 0, "ms": 0, "skips": 0, "first": r["listened_at"]})
        pt["plays"] += counted
        pt["ms"] += ms
        pt["skips"] += 1 if r["skipped"] else 0
        for a in t.get("artists") or []:
            key = a.get("id") or a.get("name")
            if not key:
                continue
            pa = per_artist.setdefault(key, {"id": a.get("id") or "", "name": a.get("name") or "", "plays": 0, "ms": 0, "tracks": set(), "first": r["listened_at"]})
            pa["plays"] += counted
            pa["ms"] += ms
            pa["tracks"].add(tid)

    top_tracks = sorted(per_track.items(), key=lambda kv: (kv[1]["plays"], kv[1]["ms"]), reverse=True)
    top_artists = sorted(per_artist.items(), key=lambda kv: (kv[1]["ms"], kv[1]["plays"]), reverse=True)
    new_artists = [(k, a) for k, a in top_artists if k not in known_artists]
    finds = [(k, a) for k, a in new_artists if not top_artists or k != top_artists[0][0]]

    def artist_item(a: dict, rank: int) -> dict:
        item = {"id": a["id"], "name": a["name"], "plays": a["plays"], "minutes": round(a["ms"] / 60000), "tracks": len(a["tracks"])}
        cover = _artist_cover(a["id"], fetch_covers and rank < 5)
        if cover:
            item["cover"] = cover
        return item

    def track_item(tid: str, v: dict) -> dict:
        return {"track": tracks[tid], "plays": v["plays"], "minutes": round(v["ms"] / 60000), "skips": v["skips"]}

    active = sorted(datetime.fromisoformat(d).date() for d, ms in by_day.items() if ms >= 60_000)
    longest = run = 0
    streak_end = None
    prev = None
    for d in active:
        run = run + 1 if prev and (d - prev).days == 1 else 1
        if run > longest:
            longest, streak_end = run, d
        prev = d
    streak = {"days": longest}
    if streak_end:
        streak["from"] = (streak_end - timedelta(days=longest - 1)).isoformat()
        streak["to"] = streak_end.isoformat()

    big_day = max(by_day.items(), key=lambda kv: kv[1]) if by_day else None
    obsession = max(day_track.items(), key=lambda kv: kv[1]) if day_track else None
    loyal = [
        (tid, v) for tid, v in per_track.items()
        if v["plays"] >= 5 and v["skips"] == 0
    ]
    loyal.sort(key=lambda kv: kv[1]["plays"], reverse=True)
    peak_hour = max(range(24), key=lambda h: hours[h]) if total_ms else 0
    peak_month = max(range(12), key=lambda m: months[m]) if total_ms else 0
    peak_weekday = max(range(7), key=lambda d: weekdays[d]) if total_ms else 0
    events = len(rows)

    result = {
        "year": year,
        "empty": total_ms < 60_000,
        "totals": {
            "minutes": round(total_ms / 60000),
            "plays": plays,
            "events": events,
            "tracks": len(per_track),
            "artists": len(per_artist),
            "newArtists": len(new_artists),
            "newTracks": sum(1 for tid in per_track if tid not in heard_before),
            "skips": skips,
            "skipRate": round(skips / events, 3) if events else 0,
            "avgCompletion": round(completion_sum / events, 3) if events else 0,
            "activeDays": len(active),
        },
        "first": first,
        "topArtists": [artist_item(a, i) for i, (_, a) in enumerate(top_artists[:10])],
        "topTracks": [track_item(tid, v) for tid, v in top_tracks[:10]],
        "discovery": artist_item(finds[0][1], 0) | {"firstAt": finds[0][1]["first"]} if finds else None,
        "months": [round(m / 60000) for m in months],
        "hours": [round(h / 60000) for h in hours],
        "weekdays": [round(w / 60000) for w in weekdays],
        "peak": {
            "hour": peak_hour,
            "clock": _clock(peak_hour),
            "month": MONTHS[peak_month],
            "monthMinutes": round(months[peak_month] / 60000),
            "weekday": WEEKDAYS[peak_weekday],
        },
        "bigDay": {"date": big_day[0], "minutes": round(big_day[1] / 60000)} if big_day else None,
        "streak": streak,
        "obsession": {"date": obsession[0][0], "plays": obsession[1], "track": tracks[obsession[0][1]]} if obsession and obsession[1] >= 3 else None,
        "neverSkipped": track_item(*loyal[0]) if loyal else None,
    }
    result["personality"] = _personality(result)
    result["server"] = _server_rank(user_id, lo, hi, total_ms)
    return result


def _server_rank(user_id: str, lo: str, hi: str, mine: int) -> dict | None:
    rows = db.all_(
        "SELECT user_id, SUM(played_ms) AS ms FROM history WHERE listened_at >= ? AND listened_at < ? GROUP BY user_id",
        lo, hi,
    )
    if len(rows) < 3:
        return None
    above = sum(1 for r in rows if r["user_id"] != user_id and r["ms"] > mine)
    return {"listeners": len(rows), "rank": above + 1, "topPercent": max(1, round((above + 1) / len(rows) * 100))}
