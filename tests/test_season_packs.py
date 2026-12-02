"""Multi-season and complete-series packs, and season packs that haven't finished airing."""
import asyncio
import datetime
import os

import pytest

from app import db, decision, importer, library, search
from app.parser import parse
from app.services import metadata, newznab, nzbget

GB = 1024 ** 3
FUTURE = (datetime.date.today() + datetime.timedelta(days=30)).isoformat()


@pytest.mark.parametrize("title, season, seasons, complete", [
    ("Show.S01-S03.1080p.WEB-DL.DDP5.1.H.264-GRP", 1, [1, 2, 3], False),
    ("Show.S01-03.1080p.WEB-DL-GRP", 1, [1, 2, 3], False),
    ("Show.S01.S02.1080p.WEB-DL-GRP", 1, [1, 2], False),
    ("Show.Season.1-4.1080p.BluRay.x264-GRP", 1, [1, 2, 3, 4], False),
    ("Show.Seasons.1.to.3.720p.HDTV.x264-GRP", 1, [1, 2, 3], False),
    ("Show.2019.S01-S02.1080p.WEB-DL-GRP", 1, [1, 2], False),
    ("Show.Complete.Series.1080p.BluRay.x264-GRP", None, [], True),
    ("Show.The.Complete.Series.720p.WEB-DL-GRP", None, [], True),
    ("Show.S02.1080p.WEB-DL-GRP", 2, [], False),  # ordinary season pack is unchanged
])
def test_parse_multi_season(title, season, seasons, complete):
    p = parse(title)
    assert (p.season, p.seasons, p.complete_series, p.full_season) == (season, seasons, complete, True)
    assert p.clean_name == "Show"


def test_parse_episodes_unchanged():
    p = parse("Show.S01E01-E03.1080p.WEB-DL-GRP")
    assert (p.season, p.episodes, p.full_season, p.seasons) == (1, [1, 2, 3], False, [])


def _show(monkeypatch, last_air=FUTURE):
    async def details(tvdb_id=None, tmdb_id=None):
        return {"tvdb_id": 5000, "title": "Show", "year": 2019, "overview": "", "poster": None, "imdb_id": None,
                "tmdb_id": 5000, "runtime": 30, "status": "Continuing", "series_type": "standard"}

    async def episodes(_id):
        eps = []
        for s, n in ((1, 3), (2, 2)):
            eps += [{"tvdb_id": s * 100 + i, "season": s, "episode": i, "absolute": None, "title": f"E{i}",
                     "air_date": f"2020-0{s}-{i:02d}", "overview": ""} for i in range(1, n + 1)]
        eps += [{"tvdb_id": 301, "season": 3, "episode": 1, "absolute": None, "title": "E1",
                 "air_date": "2021-01-01", "overview": ""},
                {"tvdb_id": 302, "season": 3, "episode": 2, "absolute": None, "title": "E2",  # dated, not aired
                 "air_date": last_air, "overview": ""},
                {"tvdb_id": 1, "season": 0, "episode": 1, "absolute": None, "title": "Special",
                 "air_date": "2020-12-25", "overview": ""}]
        return eps
    monkeypatch.setattr(metadata, "series_details", details)
    monkeypatch.setattr(metadata, "series_episodes", episodes)
    return asyncio.run(library.add_series(5000, "hd"))


def _rel(title, eps):
    return newznab.Release(title=title, guid=title, link="http://idx/get/" + title, size=int(1.5 * GB * eps),
                           indexer="FakeIdx", indexer_id=1)


def _decide(series, title, eps):
    wanted = library.wanted_episodes(series["id"])
    return decision.decide_episodes(series, wanted, [_rel(title, eps)])[0]


def test_multi_season_pack_covers_every_season(env, monkeypatch):
    s = _show(monkeypatch)
    d = _decide(s, "Show.S01-S02.1080p.WEB-DL.DDP5.1.H.264-GRP", 5)
    assert d.accepted, d.reasons
    got = db.q(f"SELECT season, episode FROM episodes WHERE id IN ({','.join('?' * len(d.episode_ids))}) "
               "ORDER BY season, episode", tuple(d.episode_ids))
    assert [(e["season"], e["episode"]) for e in got] == [(1, 1), (1, 2), (1, 3), (2, 1), (2, 2)]


def test_pack_with_unaired_episode_rejected(env, monkeypatch):
    s = _show(monkeypatch)
    d = _decide(s, "Show.S03.1080p.WEB-DL.DDP5.1.H.264-GRP", 2)  # S03E02 has a date, but it's in the future
    assert not d.accepted and "hasn't finished airing" in " ".join(d.reasons)
    d = _decide(s, "Show.S01-S03.1080p.WEB-DL.DDP5.1.H.264-GRP", 7)
    assert not d.accepted and "haven't aired" in " ".join(d.reasons)
    d = _decide(s, "Show.Complete.Series.1080p.WEB-DL.DDP5.1.H.264-GRP", 7)
    assert not d.accepted and "haven't aired" in " ".join(d.reasons)


def test_complete_series_once_everything_aired(env, monkeypatch):
    s = _show(monkeypatch, last_air="2021-01-08")
    d = _decide(s, "Show.Complete.Series.1080p.WEB-DL.DDP5.1.H.264-GRP", 7)
    assert d.accepted, d.reasons
    seasons = {e["season"] for e in db.q(f"SELECT season FROM episodes WHERE id IN "
                                          f"({','.join('?' * len(d.episode_ids))})", tuple(d.episode_ids))}
    assert seasons == {1, 2, 3}  # no specials


def test_multi_season_pack_grabbed_and_imported(env, monkeypatch):
    s = _show(monkeypatch)
    title = "Show.S01-S02.1080p.WEB-DL.DDP5.1.H.264-GRP"

    async def fake_search(_s, season, ep=None, enough=None):
        return [_rel(title, 5)] if season in (1, 2) else []
    hist = []

    async def fake_call(method, *params):
        if method == "append":
            return 9
        if method == "history":
            return hist
        return []

    async def fake_fetch(link):
        return b"<nzb/>"
    monkeypatch.setattr(newznab, "search_episodes", fake_search)
    monkeypatch.setattr(newznab, "fetch_nzb", fake_fetch)
    monkeypatch.setattr(nzbget, "call", fake_call)
    asyncio.run(search.search_series(s["id"]))
    dls = db.q("SELECT * FROM downloads")
    assert len(dls) == 1 and dls[0]["release_title"] == title  # one grab, not once per season

    d = env["tmp"] / "usenet" / title
    d.mkdir(parents=True)
    for sn, n in ((1, 3), (2, 2)):
        for i in range(1, n + 1):
            (d / f"Show.S0{sn}E0{i}.1080p.WEB-DL.DDP5.1.H.264-GRP.mkv").write_bytes(b"x")
    hist.append({"NZBID": 9, "Status": "SUCCESS/ALL", "DestDir": str(d)})
    asyncio.run(importer.process_downloads())
    eps = db.q("SELECT season, file_path FROM episodes WHERE season IN (1, 2) ORDER BY season, episode")
    assert all(e["file_path"] for e in eps)
    assert {os.path.basename(os.path.dirname(e["file_path"])) for e in eps} == {"Season 01", "Season 02"}
