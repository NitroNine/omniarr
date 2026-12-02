"""Nothing passes TRaSH's score minimum: grab the best release that fails only that (2026-12-02, the owner)."""
import pytest

from app import db, decision, trash
from app.services.newznab import Release

GB = 1024 ** 3


def _rel(title, size=3 * GB):
    return Release(title=title, guid=title, link="http://x/" + title, size=size, indexer="T", indexer_id=1)


@pytest.fixture(autouse=True)
def _scores(monkeypatch):
    """The test TRaSH data has no x265 / 3D formats: score them as TRaSH does."""
    def score(profile, p):
        t = p.title if hasattr(p, "title") else ""
        names = (["x265 (HD)"] if "x265" in t or "HEVC" in t else []) + (["3D"] if "3D" in t else [])
        return (-10000 if names else 0), names
    monkeypatch.setattr(trash, "score_release", score)


X265 = "Charmed.2018.S02E01.Pilot.1080p.10bit.AMZN.WEB-DL.AAC5.1.HEVC-Vyndros"
GOOD = "Charmed.2018.S02E01.1080p.WEB.H264-CAKES"


def _show(eps=2):
    sid = db.insert("series", {"tvdb_id": 1, "tmdb_id": 1, "title": "Charmed", "year": 2018, "tier": "hd",
                               "monitored": 1, "runtime": 42, "profile": "web-1080p"})
    for e in range(1, eps + 1):
        db.insert("episodes", {"series_id": sid, "season": 2, "episode": e, "air_date": "2019-10-11", "monitored": 1})
    return db.one("SELECT * FROM series WHERE id=?", (sid,)), db.q("SELECT * FROM episodes WHERE series_id=?", (sid,))


def test_x265_taken_when_nothing_else(env):
    s, eps = _show()
    ds = decision.decide_episodes(s, eps, [_rel(X265)])
    assert ds[0].accepted and ds[0].fallback and "Below TRaSH" in ds[0].reasons[0]
    assert not decision.decide_episodes(s, eps, [_rel(X265)], fallback=False)[0].accepted  # RSS waits


def test_a_passing_release_wins(env):
    s, eps = _show()
    ds = decision.decide_episodes(s, eps, [_rel(X265), _rel(GOOD)])
    assert [(d.release.title, d.accepted) for d in ds] == [(GOOD, True), (X265, False)]


def test_only_for_episodes_nothing_else_covers(env):
    s, eps = _show()
    e2 = "Charmed.2018.S02E02.1080p.10bit.AMZN.WEB-DL.AAC5.1.HEVC-Vyndros"
    ds = {d.release.title: d for d in decision.decide_episodes(s, eps, [_rel(X265), _rel(GOOD), _rel(e2)])}
    assert ds[GOOD].accepted and not ds[X265].accepted and ds[e2].accepted and ds[e2].fallback


def test_other_faults_still_reject(env):
    s, eps = _show()
    for t in ("Charmed.2018.S02E01.720p.10bit.AMZN.WEB-DL.AAC5.1.HEVC-Vyndros",      # quality not allowed
              "Charmed.2018.S02E01.MULTi.1080p.10bit.WEB-DL.HEVC-Vyndros",            # not English
              "Charmed.S02E01.1080p.10bit.AMZN.WEB-DL.AAC5.1.HEVC-Vyndros"):          # (name clash below)
        db.ex("UPDATE series SET name_clash='remake'")
        s = db.one("SELECT * FROM series WHERE id=?", (s["id"],))
        assert not decision.decide_episodes(s, eps, [_rel(t)])[0].accepted, t


def test_movie_fallback(env):
    mid = db.insert("movies", {"tmdb_id": 1, "title": "Heat", "year": 1995, "tier": "hd", "monitored": 1, "runtime": 170})
    m = db.one("SELECT * FROM movies WHERE id=?", (mid,))
    r = _rel("Heat.1995.1080p.BluRay.10bit.x265-GRP", size=14 * GB)
    assert decision.decide_movie(m, [r])[0].accepted
    assert not decision.decide_movie(m, [r], dual_fallback=False)[0].accepted
    three_d = _rel("Heat.1995.3D.1080p.BluRay.Half-SBS.x265-GRP", size=14 * GB)
    assert not decision.decide_movie(m, [three_d])[0].accepted
