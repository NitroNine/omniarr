"""Two shows with one name (Charmed 1998 / Charmed 2018; 2026-12-02 the 1998 show's yearless packs were imported
as the 2018 one)."""
import asyncio

import pytest

from app import db, decision, importer, library
from app.services import mediainfo, metadata
from app.services.newznab import Release

GB = 1024 ** 3


def _rel(title, tvdb_id=None, size=2 * GB):
    return Release(title=title, guid=title, link="http://x/" + title, size=size, indexer="T", indexer_id=1,
                   tvdb_id=tvdb_id)


def _series(clash, year=2018):
    sid = db.insert("series", {"tvdb_id": 349317, "tmdb_id": 79611, "title": "Charmed", "year": year, "tier": "hd",
                               "monitored": 1, "runtime": 42, "folder": f"Charmed ({year})", "name_clash": clash})
    for e in range(1, 20):
        db.insert("episodes", {"series_id": sid, "season": 2, "episode": e, "air_date": "2019-10-11", "monitored": 1})
    s = db.one("SELECT * FROM series WHERE id=?", (sid,))
    return s, db.q("SELECT * FROM episodes WHERE series_id=?", (sid,))


def _ok(series, eps, rel):
    d = decision.decide_episodes(series, eps, [rel])[0]
    return d.accepted, " ".join(d.reasons)


def test_remake_needs_its_year(env):
    s, eps = _series("remake")
    assert not _ok(s, eps, _rel("Charmed.S02E01.1080p.AMZN.WEB-DL.DDP2.0.H.264-BurCyg"))[0]
    assert "must say 2018" in _ok(s, eps, _rel("Charmed.S02E01.1080p.AMZN.WEB-DL.DDP2.0.H.264-BurCyg"))[1]
    assert _ok(s, eps, _rel("Charmed.2018.S02E01.1080p.WEB.H264-CAKES"))[0]
    assert _ok(s, eps, _rel("Charmed.(2018).S02E01.1080p.WEB.H264-CAKES"))[0]
    assert _ok(s, eps, _rel("Charmed.S02E01.1080p.WEB.H264-CAKES", tvdb_id=349317))[0]  # indexer's show id wins
    assert not _ok(s, eps, _rel("Charmed.2018.S02E01.1080p.WEB.H264-CAKES", tvdb_id=70626))[0]


def test_original_rejects_the_remakes_year(env):
    s, eps = _series("original", year=1998)
    assert _ok(s, eps, _rel("Charmed.S02E01.1080p.WEB.H264-CAKES"))[0]
    assert not _ok(s, eps, _rel("Charmed.2018.S02E01.1080p.WEB.H264-CAKES"))[0]


def test_no_clash_unchanged(env):
    s, eps = _series("")
    assert _ok(s, eps, _rel("Charmed.S02E01.1080p.WEB.H264-CAKES"))[0]


def test_name_clash_from_tmdb(env, monkeypatch):
    async def search(term):
        return [{"tmdb_id": 1981, "title": "Charmed", "year": 1998}, {"tmdb_id": 79611, "title": "Charmed", "year": 2018},
                {"tmdb_id": 5, "title": "Charmed Nova Geração", "year": 2024}]
    monkeypatch.setattr(metadata, "search_series", search)
    assert asyncio.run(library.name_clash({"title": "Charmed", "year": 2018, "tmdb_id": 79611})) == "remake"
    assert asyncio.run(library.name_clash({"title": "Charmed", "year": 1998, "tmdb_id": 1981})) == "original"
    assert asyncio.run(library.name_clash({"title": "Charmed Nova Geração", "year": 2024, "tmdb_id": 5})) == ""

    async def clone(term):
        return [{"tmdb_id": 4194, "title": "Star Wars: The Clone Wars", "year": 2008},
                {"tmdb_id": 3122, "title": "Star Wars: Clone Wars", "year": 2003}]
    monkeypatch.setattr(metadata, "search_series", clone)
    assert asyncio.run(library.name_clash({"title": "Star Wars: The Clone Wars", "year": 2008, "tmdb_id": 4194})) == ""

    async def down(term):
        raise RuntimeError("TMDB down")
    monkeypatch.setattr(metadata, "search_series", down)
    assert asyncio.run(library.name_clash({"title": "Charmed", "year": 2018, "tmdb_id": 79611})) is None


def _pack(env, s, names):
    src = env["tmp"] / "dl" / "Charmed.S02.1080p.AMZN.WEB-DL.DDP2.0.H.264-BurCyg"
    src.mkdir(parents=True)
    for n in names:
        (src / n).write_bytes(b"x")
    dl = {"series_id": s["id"], "episode_ids": "[]", "release_title": src.name, "guid": "g", "quality": "WEBDL-1080p",
          "score": 0, "custom_formats": "[]"}
    return dl, src


def test_pack_with_episodes_the_show_lacks_is_refused(env, monkeypatch):
    async def probe(_p):
        return None
    monkeypatch.setattr(mediainfo, "probe", probe)
    db.save_settings({"root_tv": str(env["data"] / "TV")})
    s, _eps = _series("remake")
    names = [f"Charmed.S02E{e:02d}.1080p.AMZN.WEB-DL.DDP2.0.H.264-BurCyg.mkv" for e in range(1, 23)]
    dl, src = _pack(env, s, names)
    with pytest.raises(importer.WrongShow, match="S02E22"):
        asyncio.run(importer.import_episodes(dl, str(src)))
    assert not db.q("SELECT * FROM episodes WHERE file_path IS NOT NULL")


def test_extra_episodes_only_skipped_without_a_clash(env, monkeypatch):
    async def probe(_p):
        return None
    monkeypatch.setattr(mediainfo, "probe", probe)
    db.save_settings({"root_tv": str(env["data"] / "TV")})
    s, _eps = _series("")
    names = [f"Show.S02E{e:02d}.1080p.WEB.H264-GRP.mkv" for e in range(1, 21)]
    dl, src = _pack(env, s, names)
    asyncio.run(importer.import_episodes(dl, str(src)))  # TMDB numbering may differ: E20 skipped, rest imported
    assert db.one("SELECT COUNT(*) n FROM episodes WHERE file_path IS NOT NULL")["n"] == 19
