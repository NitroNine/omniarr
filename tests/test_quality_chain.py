"""4K Remux not found: step down 4K Bluray → 4K WEB → 1080p Remux → 1080p Bluray → 1080p WEB (2026-12-06, the owner),
then keep upgrading automatically until the Remux arrives. The test TRaSH data has only the "Bluray + WEB" profiles,
so the chain here starts from UHD Bluray + WEB and steps down to the 1080p qualities."""
import pytest

from app import db, decision
from app.services.newznab import Release

GB = 1024 ** 3
UHD_WEB = "Hook.1991.2160p.AMZN.WEB-DL.DDP5.1.H.265-FLUX"
HD_BLURAY = "Hook.1991.1080p.BluRay.x264-SPARKS"
HD_WEB = "Hook.1991.1080p.AMZN.WEB-DL.DDP5.1.H.264-FLUX"


def _rel(title):
    return Release(title=title, guid=title, link="http://x/" + title, size=10 * GB, indexer="T", indexer_id=1)


@pytest.fixture
def chain(env, monkeypatch):
    monkeypatch.setattr(decision, "CHAIN_PROFILE", "uhd-bluray-web")
    monkeypatch.setattr(decision, "QUALITY_CHAIN", [("Remux-1080p", "remux-only-1080p"),  # not in the test data: skipped
                                                    ("Bluray-1080p", "hd-bluray-web"), ("WEB 1080p", "hd-bluray-web")])
    db.save_settings({"upgrades_automatic": False})
    mid = db.insert("movies", {"tmdb_id": 879, "title": "Hook", "year": 1991, "tier": "uhd", "monitored": 1,
                               "folder": "Hook (1991)", "profile": "uhd-bluray-web"})
    return lambda: db.one("SELECT * FROM movies WHERE id=?", (mid,))


def test_steps_down_in_order(chain):
    ds = decision.decide_movie(chain(), [_rel(HD_WEB), _rel(HD_BLURAY)])
    assert [(d.release.title, d.accepted) for d in ds] == [(HD_BLURAY, True), (HD_WEB, False)]
    assert ds[0].step == 2 and "1080p Bluray is the best available" in ds[0].reasons[0]
    only_web = decision.decide_movie(chain(), [_rel(HD_WEB)])
    assert only_web[0].accepted and only_web[0].step == 3


def test_own_quality_wins_and_rss_waits(chain):
    ds = decision.decide_movie(chain(), [_rel(HD_BLURAY), _rel(UHD_WEB)])
    assert ds[0].release.title == UHD_WEB and ds[0].accepted and ds[0].step == 0 and not ds[1].accepted
    assert not decision.decide_movie(chain(), [_rel(HD_BLURAY)], dual_fallback=False)[0].accepted


def test_other_movies_untouched(chain):
    db.update("movies", chain()["id"], {"tier": "hd"})
    assert not decision.chain_applies(chain())
    db.update("movies", chain()["id"], {"tier": "uhd", "profile": "hd-bluray-web"})
    assert not decision.chain_applies(chain())


def test_fallback_file_upgrades_automatically(chain):
    db.update("movies", chain()["id"], {"file_path": "/m/Hook.mkv", "file_quality": "WEBDL-1080p", "file_score": 0})
    m = chain()
    assert decision.chain_upgrade(m)
    # RSS: the library quality replaces it although upgrades_automatic is off
    assert decision.decide_movie(m, [_rel(UHD_WEB)], dual_fallback=False)[0].accepted
    # a search: a better step is an upgrade, the same step isn't
    ds = {d.release.title: d for d in decision.decide_movie(m, [_rel(HD_BLURAY), _rel(HD_WEB)])}
    assert ds[HD_BLURAY].accepted and not ds[HD_WEB].accepted
    # once the goal quality is in, it's done
    db.update("movies", m["id"], {"file_quality": "Bluray-2160p"})
    assert not decision.chain_upgrade(chain())
    # a movie not on the chain keeps "upgrades only when you search"
    db.update("movies", m["id"], {"file_quality": "WEBDL-1080p", "profile": "hd-bluray-web"})
    assert not decision.chain_upgrade(chain())
