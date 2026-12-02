"""The importer's "keep the better file" check agrees with the search (2026-12-02: Silicon Valley's PROPER WEBRip,
score 1780, was grabbed every day as an upgrade over a WEBDL file, score 1775, and thrown away at import)."""
import asyncio

from app import db, decision, importer
from app.services import mediainfo


def _show(env, monkeypatch):
    async def probe(_p):
        return None
    monkeypatch.setattr(mediainfo, "probe", probe)
    db.save_settings({"root_tv": str(env["data"] / "media" / "TV")})
    sid = db.insert("series", {"tvdb_id": 1, "tmdb_id": 9, "title": "Show", "tier": "hd", "folder": "Show (2020)"})
    old = env["tmp"] / "old.mkv"
    old.write_bytes(b"old")
    eid = db.insert("episodes", {"series_id": sid, "season": 1, "episode": 1, "file_path": str(old),
                                 "file_quality": "WEBDL-1080p", "file_score": 1775})
    return sid, eid, old


def _import(env, sid, eid, title, quality, score):
    src = env["tmp"] / "dl" / title
    src.mkdir(parents=True)
    (src / f"{title}.mkv").write_bytes(b"new")
    dl = {"series_id": sid, "episode_ids": f"[{eid}]", "release_title": title, "guid": "g-" + title,
          "quality": quality, "score": score, "custom_formats": "[]"}
    asyncio.run(importer.import_episodes(dl, str(src)))


def test_same_group_higher_score_replaces(env, monkeypatch):
    sid, eid, old = _show(env, monkeypatch)
    series = db.one("SELECT * FROM series WHERE id=?", (sid,))
    assert not decision.worse_quality("tv", series, "WEBRip-1080p", "WEBDL-1080p")  # one "WEB 1080p" group
    _import(env, sid, eid, "Show.S01E01.1080p.PROPER.AMZN.WEBRip.DD5.1.x264-NTb", "WEBRip-1080p", 1780)
    ep = db.one("SELECT * FROM episodes WHERE id=?", (eid,))
    assert ep["file_quality"] == "WEBRip-1080p" and ep["file_score"] == 1780
    assert not old.exists()
    assert not db.q("SELECT * FROM blocklist")


def test_worse_quality_kept_and_blocklisted(env, monkeypatch):
    sid, eid, old = _show(env, monkeypatch)
    series = db.one("SELECT * FROM series WHERE id=?", (sid,))
    assert decision.worse_quality("tv", series, "HDTV-720p", "WEBDL-1080p")
    _import(env, sid, eid, "Show.S01E01.720p.HDTV.x264-GRP", "HDTV-720p", 5000)
    ep = db.one("SELECT * FROM episodes WHERE id=?", (eid,))
    assert ep["file_quality"] == "WEBDL-1080p" and old.exists()
    assert [b["release_title"] for b in db.q("SELECT * FROM blocklist")] == ["Show.S01E01.720p.HDTV.x264-GRP"]


def test_movie_check_uses_profile_groups(env):
    m = {"tier": "hd", "profile": None}
    assert not decision.worse_quality("movie", m, "WEBRip-1080p", "WEBDL-1080p")
    assert decision.worse_quality("movie", m, "WEBDL-720p", "Bluray-1080p")
    assert not decision.worse_quality("movie", m, None, "Bluray-1080p")
