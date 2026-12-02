"""Shows set to "Prefer x265 1080p" (2026-12-02, the owner): TRaSH's x265 penalty becomes a bonus."""
from types import SimpleNamespace

from app import db, decision, trash


def _store_with_x265(monkeypatch):
    st = trash.ensure_loaded()
    app = trash._app("tv")
    cfs = dict(st.cfs[app])
    cfs["x265tid"] = SimpleNamespace(name="x265 (HD)")
    monkeypatch.setattr(st, "cfs", {**st.cfs, app: cfs})
    real = st.build_profile

    def build(kind, key, score_set="default"):
        p = real(kind, key, score_set)
        p.format_scores = {**p.format_scores, "x265tid": -10000}
        return p
    monkeypatch.setattr(st, "build_profile", build)


def test_x265_penalty_becomes_bonus(env, monkeypatch):
    _store_with_x265(monkeypatch)
    plain = {"tier": "hd", "profile": None}
    assert decision.profile_for("tv", "hd", item=plain).format_scores["x265tid"] == -10000
    pref = decision.profile_for("tv", "hd", item={**plain, "prefer_x265": 1})
    assert pref.format_scores["x265tid"] == decision.X265_BONUS
    others = {k: v for k, v in pref.format_scores.items() if k != "x265tid"}
    assert others and max(others.values()) < decision.X265_BONUS  # beats every other format
    assert decision.profile_for("tv", "hd", item=plain).format_scores["x265tid"] == -10000  # cached profile untouched


def test_api_sets_flag(client):
    sid = db.insert("series", {"tvdb_id": 1, "tmdb_id": 1, "title": "Charmed", "tier": "hd"})
    assert client.put(f"/api/series/{sid}", json={"prefer_x265": True}).status_code == 200
    assert db.one("SELECT prefer_x265 FROM series WHERE id=?", (sid,))["prefer_x265"] == 1
    client.put(f"/api/series/{sid}", json={"prefer_x265": False})
    assert db.one("SELECT prefer_x265 FROM series WHERE id=?", (sid,))["prefer_x265"] == 0
