"""Statistics page."""
from app import db, stats

GB = 1024 ** 3


def _seed():
    for i, (tier, q, sz, xmas) in enumerate([("hd", "WEBDL-1080p", 8, 1), ("hd", "Bluray-1080p", 12, 0),
                                              ("hd", None, None, 0), ("uhd", "Remux-2160p", 60, 0)], 1):
        db.insert("movies", {"tmdb_id": i, "title": f"Movie {i}", "year": 2020, "tier": tier, "monitored": 1,
                             "christmas": xmas, "file_path": f"/m/{i}.mkv" if q else None, "file_quality": q,
                             "file_size": sz * GB if sz else None})
    sid = db.insert("series", {"tmdb_id": 50, "tvdb_id": 50, "title": "Show", "year": 2020, "tier": "hd", "monitored": 1})
    for e in range(1, 5):
        path = "/t/S01E01-E02.mkv" if e <= 2 else f"/t/S01E0{e}.mkv" if e == 3 else None  # E01-E02 = one file
        db.insert("episodes", {"series_id": sid, "season": 1, "episode": e, "air_date": "2020-01-0%d" % e,
                               "file_path": path, "file_quality": "WEBDL-1080p" if path else None,
                               "file_size": (3 * GB if e <= 2 else 2 * GB) if path else None})
    db.insert("episodes", {"series_id": sid, "season": 1, "episode": 5, "air_date": "2099-01-01"})


def test_libraries(env):
    _seed()
    libs = {lib["name"]: lib for lib in stats.libraries()}
    hd = libs["Movies 1080p"]
    assert (hd["titles"], hd["files"], hd["size"], hd["christmas"], hd["avg"]) == (3, 2, 20 * GB, 1, 10 * GB)
    assert [q["quality"] for q in hd["qualities"]] in (["WEBDL-1080p", "Bluray-1080p"], ["Bluray-1080p", "WEBDL-1080p"])
    assert libs["Movies 4K"]["qualities"] == [{"quality": "Remux-2160p", "count": 1, "size": 60 * GB}]
    tv = libs["TV 1080p"]
    assert (tv["titles"], tv["episodes"], tv["aired"], tv["files"]) == (1, 3, 4, 2)
    assert tv["size"] == 5 * GB  # the two-episode file counts once
    assert tv["qualities"] == [{"quality": "WEBDL-1080p", "count": 2, "size": 5 * GB}]
    assert "TV 4K" not in libs  # empty libraries are left out


def test_biggest_and_activity(env):
    _seed()
    b = stats.biggest()
    assert b["movies"][0]["title"] == "Movie 4" and b["shows"][0]["size"] == 5 * GB and b["shows"][0]["files"] == 2
    db.insert("downloads", {"kind": "movie", "release_title": "a", "status": "imported", "size": GB})
    db.insert("downloads", {"kind": "movie", "release_title": "b", "status": "failed", "size": GB})
    db.insert("downloads", {"kind": "tv", "release_title": "c", "status": "queued", "size": GB})
    db.insert("downloads", {"kind": "music", "release_title": "d", "status": "imported", "music_album_id": 1})
    db.insert("blocklist", {"release_title": "b", "reason": "x"})
    a = stats.activity()
    k = {r["kind"]: r for r in a["kinds"]}
    assert (k["Movies"]["grabbed"], k["Movies"]["imported"], k["Movies"]["failed"], k["Movies"]["size"]) == (2, 1, 1, GB)
    assert k["TV"]["grabbed"] == 1 and a["music"] == 1 and a["blocklisted"] == 1


def test_disks_listed_once_per_filesystem(env):
    import os
    for k in ("root_movies", "root_tv"):
        os.makedirs(db.setting(k), exist_ok=True)
    d = stats.disks()
    names = [n for x in d for n in x["names"]]
    assert "Movies" in names and "TV" in names
    assert len(d) == len({(x["total"], x["path"]) for x in d})
    assert all(x["total"] >= x["free"] for x in d)


def test_api(client):
    _seed()
    r = client.get("/api/stats")
    assert r.status_code == 200 and {"libraries", "biggest", "other", "activity", "disks"} <= set(r.json())
