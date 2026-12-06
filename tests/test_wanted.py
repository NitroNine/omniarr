"""Wanted page (missing / cutoff unmet) and Calendar."""
import asyncio
import datetime

from app import db, library, wanted
from app.services import metadata

TODAY = datetime.date.today()
PAST = (TODAY - datetime.timedelta(days=10)).isoformat()
SOON = (TODAY + datetime.timedelta(days=5)).isoformat()


def _setup(monkeypatch):
    async def movie(tmdb_id):
        m = {1: ("Heat", "1995-12-15", "1996-06-01"), 2: ("Future Film", SOON, None)}[tmdb_id]
        return {"tmdb_id": tmdb_id, "imdb_id": None, "title": m[0], "original_title": m[0], "year": 1995,
                "overview": "", "poster": None, "runtime": 120, "release_date": m[1], "digital_release": m[2]}

    async def details(tvdb_id=None, tmdb_id=None):
        return {"tvdb_id": 7, "title": "Show", "year": 2020, "overview": "", "poster": None, "imdb_id": None,
                "tmdb_id": 7, "runtime": 30, "status": "Continuing", "series_type": "standard"}

    async def episodes(_id):
        return [{"tvdb_id": i, "season": 1, "episode": i, "absolute": None, "title": f"Ep {i}",
                 "air_date": d, "overview": ""} for i, d in ((1, "2020-01-01"), (2, PAST), (3, SOON))] + \
               [{"tvdb_id": 9, "season": 0, "episode": 1, "absolute": None, "title": "Special", "air_date": SOON,
                 "overview": ""}]
    monkeypatch.setattr(metadata, "movie_details", movie)
    monkeypatch.setattr(metadata, "series_details", details)
    monkeypatch.setattr(metadata, "series_episodes", episodes)
    heat = asyncio.run(library.add_movie(1, "hd"))
    fut = asyncio.run(library.add_movie(2, "hd"))
    show = asyncio.run(library.add_series(7, "hd"))
    show4k = asyncio.run(library.add_series(7, "uhd"))
    return heat, fut, show, show4k


def test_missing_lists_out_movies_and_aired_episodes(env, monkeypatch):
    heat, fut, show, show4k = _setup(monkeypatch)
    rows = wanted.items("missing")
    assert [r["title"] for r in rows if r["kind"] == "movie"] == ["Heat"]  # Future Film isn't out yet
    eps = [(r["tier"], r["label"]) for r in rows if r["kind"] == "tv"]
    assert sorted(eps) == [("hd", "S01E01 · Ep 1"), ("hd", "S01E02 · Ep 2"),
                           ("uhd", "S01E01 · Ep 1"), ("uhd", "S01E02 · Ep 2")]  # no unaired, no files
    assert rows[0]["date"] >= rows[-1]["date"]  # newest first
    assert [r["kind"] for r in wanted.items("missing", kind="movie")] == ["movie"]
    assert {r["tier"] for r in wanted.items("missing", tier="uhd")} == {"uhd"}
    assert wanted.items("missing", q="hea")[0]["title"] == "Heat"
    db.ex("UPDATE episodes SET monitored=0 WHERE series_id=? AND season=1 AND episode=1", (show["id"],))
    assert len([r for r in wanted.items("missing", kind="tv", tier="hd")]) == 1


def test_cutoff_unmet(env, monkeypatch):
    heat, fut, show, show4k = _setup(monkeypatch)
    db.update("movies", heat["id"], {"file_path": "/x/heat.mkv", "file_quality": "WEBDL-720p", "file_score": 0})
    ep1 = db.one("SELECT id FROM episodes WHERE series_id=? AND season=1 AND episode=1", (show["id"],))["id"]
    ep2 = db.one("SELECT id FROM episodes WHERE series_id=? AND season=1 AND episode=2", (show["id"],))["id"]
    db.update("episodes", ep1, {"file_path": "/x/e1.mkv", "file_quality": "HDTV-720p", "file_score": 0})
    db.update("episodes", ep2, {"file_path": "/x/e2.mkv", "file_quality": "Bluray-1080p Remux", "file_score": 99999})
    rows = wanted.items("cutoff")
    assert {(r["kind"], r["title"], r["quality"]) for r in rows} == {("movie", "Heat", "WEBDL-720p"),
                                                                       ("tv", "Show", "HDTV-720p")}
    assert all(r["goal"] for r in rows)
    assert ("tv", "Show", "HDTV-720p") not in {(r["kind"], r["title"], r["quality"]) for r in wanted.items("missing")}


def test_paging(env, monkeypatch):
    _setup(monkeypatch)
    p = wanted.page("missing", size=10)
    assert p["total"] == 5 and p["pages"] == 1 and p["counts"] == {"movie": 1, "tv": 4}
    p = wanted.page("missing", page_no=99, size=10)
    assert p["page"] == 1  # clamped


def test_calendar(env, monkeypatch):
    heat, fut, show, show4k = _setup(monkeypatch)
    evs = wanted.calendar(PAST, SOON)
    eps = [e for e in evs if e["type"] == "episode"]
    assert [(e["season"], e["episode"]) for e in eps] == [(1, 2), (0, 1), (1, 3)] or \
        [(e["season"], e["episode"]) for e in eps] == [(1, 2), (1, 3), (0, 1)]
    e2 = next(e for e in eps if e["episode"] == 2 and e["season"] == 1)
    assert [v["tier"] for v in e2["versions"]] == ["hd", "uhd"]  # one entry, both versions
    assert {v["state"] for v in e2["versions"]} == {"wanted"}
    e3 = next(e for e in eps if e["episode"] == 3)
    assert e3["versions"][0]["state"] == "upcoming"
    mv = [e for e in evs if e["type"] == "movie"]
    assert [(m["title"], m["release"]) for m in mv] == [("Future Film", "In cinemas")]
    assert wanted.calendar("1996-06-01", "1996-06-01")[0]["release"] == "Digital"


def test_calendar_range_capped(env, monkeypatch):
    _setup(monkeypatch)
    evs = wanted.calendar("2020-01-01", "2030-01-01")  # only the first 62 days are read
    assert all(e["date"] <= "2020-03-02" for e in evs)


def test_api(client, monkeypatch):
    _setup(monkeypatch)
    r = client.get("/api/wanted/missing?kind=movie")
    assert r.status_code == 200 and r.json()["total"] == 1
    assert client.get("/api/wanted/nonsense").status_code == 400
    calls = []

    async def fake_search_all(which, kind, tier, q):
        calls.append((which, kind, tier, q))
    monkeypatch.setattr(wanted, "search_all", fake_search_all)
    r = client.post("/api/wanted/missing/search", json={"kind": "tv"})
    assert r.json() == {"started": True, "count": 4}
    assert client.get(f"/api/calendar?start={PAST}&end={SOON}").status_code == 200


def test_calendar_open_to_users_wanted_is_not(client, monkeypatch):
    from fastapi.testclient import TestClient

    from app import auth
    from app.main import app
    auth.create_user("viewer", "password123", role="user")
    c = TestClient(app)
    assert c.post("/api/auth/login", json={"username": "viewer", "password": "password123"}).status_code == 200
    assert c.get(f"/api/calendar?start={PAST}&end={SOON}").status_code == 200
    assert c.get("/api/wanted/missing").status_code == 403


def test_search_all_runs_each_season_once(env, monkeypatch):
    heat, fut, show, show4k = _setup(monkeypatch)
    from app import search
    seen = []

    async def sm(mid, auto_grab=True):
        seen.append(("movie", mid))
        return []

    async def ss(sid, season=None, episode_id=None, auto_grab=True):
        seen.append(("tv", sid, season))
        return []
    monkeypatch.setattr(search, "search_movie", sm)
    monkeypatch.setattr(search, "search_series", ss)
    asyncio.run(wanted.search_all("missing"))
    assert sorted(seen, key=str) == sorted([("movie", heat["id"]), ("tv", show["id"], 1), ("tv", show4k["id"], 1)],
                                           key=str)
    assert not wanted.search_running


def test_calendar_tv_movie_once(env):
    """A Hallmark TV movie: TMDB's release_date is its TV premiere, not a cinema date (2026-12-05, the owner)."""
    db.insert("movies", {"tmdb_id": 900, "title": "Snow Globe Town", "year": 2026, "tier": "hd", "monitored": 1,
                         "release_date": "2026-12-12", "digital_release": "2026-12-12", "tv_release": "2026-12-12"})
    db.insert("movies", {"tmdb_id": 901, "title": "Old Row", "year": 2026, "tier": "hd", "monitored": 1,  # not re-read yet
                         "release_date": "2026-12-13", "digital_release": "2026-12-13"})
    db.insert("movies", {"tmdb_id": 902, "title": "Big Film", "year": 2026, "tier": "hd", "monitored": 1,
                         "release_date": "2026-12-14", "cinema_release": "2026-12-14", "digital_release": "2027-01-20"})
    evs = [(e["title"], e["release"]) for e in wanted.calendar("2026-12-10", "2026-12-20")]
    assert evs == [("Snow Globe Town", "TV premiere"), ("Old Row", "Digital"), ("Big Film", "In cinemas")]
