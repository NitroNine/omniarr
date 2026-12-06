"""Wanted page (missing / cutoff unmet) and the Calendar (Sonarr v5-style; 2026-12-02, the owner).

Wanted lists what the backlog search works on: monitored movies that are out at home with no file, monitored
aired episodes with no file, and files below their library's goal quality. Calendar lists episode air dates
and movie cinema / digital / disc dates for everything in the library.
"""
from __future__ import annotations

import json
from collections import defaultdict
from datetime import date, timedelta

from . import db, decision, library

MAX_CAL_DAYS = 62
WHICH = ("missing", "cutoff")


def _active() -> tuple[dict, dict]:
    """Running downloads by movie id and by episode id."""
    movies, eps = {}, {}
    for r in db.q("SELECT kind, movie_id, episode_ids, status, progress FROM downloads "
                  "WHERE status IN ('queued','downloading','importing') AND kind IN ('movie','tv')"):
        st = {"status": r["status"], "progress": r["progress"] or 0}
        if r["kind"] == "movie" and r["movie_id"]:
            movies[r["movie_id"]] = st
        else:
            for eid in json.loads(r["episode_ids"] or "[]"):
                eps[eid] = st
    return movies, eps


class _Profiles:
    def __init__(self):
        self.cache: dict = {}

    def get(self, kind: str, row: dict):
        key = (kind, row["tier"], row.get("profile"))
        if key not in self.cache:
            self.cache[key] = decision.profile_for(kind, row["tier"], item=row)
        return self.cache[key]


def items(which: str, kind: str = "", tier: str = "", q: str = "") -> list[dict]:
    """Every wanted item, newest first. which: missing | cutoff; kind: '' | movie | tv; tier: '' | hd | uhd."""
    if which not in WHICH:
        raise ValueError("which must be missing or cutoff")
    missing = which == "missing"
    have = "IS NULL" if missing else "IS NOT NULL"
    profiles = _Profiles()
    dl_movies, dl_eps = _active()
    q = (q or "").strip().lower()
    out: list[dict] = []
    if kind in ("", "movie"):
        for m in db.q(f"SELECT id, tmdb_id, title, year, tier, profile, file_quality, file_score, release_date, "
                      f"digital_release, physical_release, last_search FROM movies WHERE monitored=1 AND file_path {have}"):
            if (tier and m["tier"] != tier) or (q and q not in (m["title"] or "").lower()):
                continue
            goal = None
            if missing:
                if not library.movie_available(m):
                    continue  # not out at home yet: the Calendar shows those
            else:
                p = profiles.get("movie", m)
                if library.cutoff_met(p, m["file_quality"], m["file_score"]):
                    continue
                goal = _goal(p, m["file_quality"], m["file_score"])
            out.append({"kind": "movie", "id": m["id"], "title": m["title"], "year": m["year"], "label": "",
                        "date": library.available_date(m), "tier": m["tier"], "quality": m["file_quality"],
                        "goal": goal, "last_search": m["last_search"], "download": dl_movies.get(m["id"]),
                        "href": f"#/movie/{m['id']}"})
    if kind in ("", "tv"):
        rows = db.q("SELECT e.id, e.season, e.episode, e.title AS ep_title, e.air_date, e.file_quality, e.file_score, "
                    "e.last_search, s.id AS series_id, s.title, s.year, s.tier, s.profile FROM episodes e "
                    "JOIN series s ON s.id=e.series_id WHERE s.monitored=1 AND e.monitored=1 "
                    f"AND e.air_date IS NOT NULL AND e.air_date <= date('now') AND e.file_path {have}")
        for e in rows:
            if (tier and e["tier"] != tier) or (q and q not in (e["title"] or "").lower()):
                continue
            goal = None
            if not missing:
                p = profiles.get("tv", e)
                if library.cutoff_met(p, e["file_quality"], e["file_score"]):
                    continue
                goal = _goal(p, e["file_quality"], e["file_score"])
            out.append({"kind": "tv", "id": e["id"], "series_id": e["series_id"], "title": e["title"], "year": e["year"],
                        "label": f"S{e['season']:02d}E{e['episode']:02d}" + (f" · {e['ep_title']}" if e["ep_title"] else ""),
                        "season": e["season"], "date": e["air_date"], "tier": e["tier"], "quality": e["file_quality"],
                        "goal": goal, "last_search": e["last_search"], "download": dl_eps.get(e["id"]),
                        "href": f"#/show/{e['series_id']}"})
    out.sort(key=lambda x: (x["date"] or "", x["title"] or ""), reverse=True)
    return out


def _goal(p, quality: str | None, score: int | None) -> str:
    """What the file falls short of: the goal quality, or (quality reached) the TRaSH score goal."""
    r = p.quality_rank(quality) if quality else None
    if r is not None and r <= p.cutoff_rank():
        return f"score {score or 0} → {p.cutoff_format_score}"
    return f"{quality or '?'} → {p.cutoff}"


def page(which: str, kind: str = "", tier: str = "", q: str = "", page_no: int = 1, size: int = 50) -> dict:
    rows = items(which, kind, tier, q)
    size = max(10, min(int(size or 50), 200))
    pages = max(1, -(-len(rows) // size))
    page_no = max(1, min(int(page_no or 1), pages))
    counts = {"movie": sum(1 for r in rows if r["kind"] == "movie"), "tv": sum(1 for r in rows if r["kind"] == "tv")}
    return {"items": rows[(page_no - 1) * size:page_no * size], "total": len(rows), "page": page_no, "pages": pages,
            "size": size, "counts": counts, "upgrades": bool(db.setting("upgrades_enabled"))}


# ------------------------------------------------------------- search all --
search_running = False


async def search_all(which: str, kind: str = "", tier: str = "", q: str = "") -> None:
    """Search everything on the list: each movie, and each show's season once (it covers all its episodes).
    Stops when the disk is full or every indexer is paused (the backlog search carries on later)."""
    global search_running
    if search_running:
        return
    search_running = True
    from . import search
    decision.UPGRADE_REQUESTED.set(which == "cutoff")  # "Search all" on Cutoff unmet is a request to upgrade
    done = 0
    try:
        rows = [r for r in items(which, kind, tier, q) if not r["download"]]
        seasons: dict = defaultdict(int)
        for r in rows:
            if r["kind"] == "tv":
                seasons[(r["series_id"], r["season"])] += 1
        for r in [r for r in rows if r["kind"] == "movie"]:
            try:
                await search.search_movie(r["id"])
            except search.HOLD:
                db.log(f"Wanted: search all stopped after {done} searches (disk full or indexers paused)", "warn")
                return
            except Exception as e:  # noqa: BLE001
                db.log(f"Wanted: search for {r['title']} failed: {e}", "warn")
            done += 1
        for (sid, sn), _n in seasons.items():
            try:
                await search.search_series(sid, season=sn)
            except search.HOLD:
                db.log(f"Wanted: search all stopped after {done} searches (disk full or indexers paused)", "warn")
                return
            except Exception as e:  # noqa: BLE001
                db.log(f"Wanted: season search failed: {e}", "warn")
            done += 1
        db.log(f"Wanted: searched {done} item(s) from the {'Missing' if which == 'missing' else 'Cutoff unmet'} list")
    finally:
        search_running = False


# --------------------------------------------------------------- calendar --
def calendar(start: str, end: str) -> list[dict]:
    """Episodes airing and movies coming out (cinema / digital / disc) between start and end (inclusive)."""
    s, e = date.fromisoformat(start[:10]), date.fromisoformat(end[:10])
    if e < s:
        s, e = e, s
    e = min(e, s + timedelta(days=MAX_CAL_DAYS - 1))
    a, b = s.isoformat(), e.isoformat()
    today = date.today().isoformat()
    dl_movies, dl_eps = _active()
    events: dict = {}
    for r in db.q("SELECT e.id, e.season, e.episode, e.title AS ep_title, e.air_date, e.monitored, e.file_path, "
                  "e.file_quality, s.id AS series_id, s.tmdb_id, s.tvdb_id, s.title, s.tier, s.monitored AS s_mon "
                  "FROM episodes e JOIN series s ON s.id=e.series_id WHERE e.air_date BETWEEN ? AND ? "
                  "ORDER BY e.air_date, s.title, e.season, e.episode", (a, b)):
        key = ("tv", r["tmdb_id"] or f"tvdb{r['tvdb_id']}", r["season"], r["episode"])
        st = _ep_state(r, today, dl_eps.get(r["id"]))
        ver = {"tier": r["tier"], "state": st, "quality": r["file_quality"], "series_id": r["series_id"]}
        if key in events:
            events[key]["versions"].append(ver)
            continue
        events[key] = {"type": "episode", "date": r["air_date"], "title": r["title"], "season": r["season"],
                       "episode": r["episode"], "ep_title": r["ep_title"], "href": f"#/show/{r['series_id']}",
                       "versions": [ver]}
    for m in db.q("SELECT id, tmdb_id, title, year, tier, monitored, file_path, file_quality, release_date, "
                  "cinema_release, tv_release, digital_release, physical_release FROM movies "
                  "WHERE substr(release_date,1,10) BETWEEN ? AND ? "
                  "OR substr(digital_release,1,10) BETWEEN ? AND ? OR substr(physical_release,1,10) BETWEEN ? AND ?",
                  (a, b, a, b, a, b)):
        dates = {"release_date": _cinema_date(m), "digital_release": m["digital_release"],
                 "physical_release": m["physical_release"]}
        tv = bool(m["tv_release"]) and (m["digital_release"] or "")[:10] == m["tv_release"][:10]
        for col, what in (("release_date", "In cinemas"), ("digital_release", "TV premiere" if tv else "Digital"),
                          ("physical_release", "Disc")):
            d = (dates[col] or "")[:10]
            if not d or not (a <= d <= b):
                continue
            key = ("movie", m["tmdb_id"], col)
            st = "have" if m["file_path"] else "downloading" if dl_movies.get(m["id"]) else \
                "unmonitored" if not m["monitored"] else "wanted" if d <= today else "upcoming"
            ver = {"tier": m["tier"], "state": st, "quality": m["file_quality"], "movie_id": m["id"]}
            if key in events:
                events[key]["versions"].append(ver)
                continue
            events[key] = {"type": "movie", "date": d, "title": m["title"], "year": m["year"], "release": what,
                           "href": f"#/movie/{m['id']}", "versions": [ver]}
    out = list(events.values())
    for ev in out:
        ev["versions"].sort(key=lambda v: v["tier"])
    out.sort(key=lambda ev: (ev["date"], ev["type"] != "movie", ev["title"] or "", ev.get("season") or 0,
                             ev.get("episode") or 0))
    return out


def _cinema_date(m: dict) -> str | None:
    """A real cinema release only (2026-12-05, the owner: no Hallmark movie is in cinemas). TMDB's release_date is
    a TV movie's premiere, so rows read before cinema_release existed only count it when no other date matches it."""
    if m.get("cinema_release") or m.get("tv_release"):
        return m.get("cinema_release")
    rd = (m.get("release_date") or "")[:10]
    return rd if rd and rd not in ((m.get("digital_release") or "")[:10], (m.get("physical_release") or "")[:10]) else None


def _ep_state(r: dict, today: str, dl: dict | None) -> str:
    if r["file_path"]:
        return "have"
    if dl:
        return "downloading"
    if not (r["monitored"] and r["s_mon"]):
        return "unmonitored"
    return "wanted" if r["air_date"] <= today else "upcoming"
