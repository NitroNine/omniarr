from fastapi.testclient import TestClient

from app import auth, db
from app.main import app
from app.services import metadata

CREDITS = {
    "cast": [
        {"media_type": "movie", "id": 1, "title": "Directed And Acted", "release_date": "2010-05-01", "character": "Hero",
         "vote_average": 7.0, "vote_count": 100, "popularity": 5, "poster_path": "/a.jpg"},
        {"media_type": "tv", "id": 2, "name": "Late Night Talk", "first_air_date": "1990-01-01", "character": "Self - Guest",
         "genre_ids": [10767], "episode_count": 4},
        {"media_type": "movie", "id": 3, "title": "Award Show", "release_date": "2015-02-01", "character": "Himself"},
        {"media_type": "tv", "id": 4, "name": "A Drama", "first_air_date": "2020-01-01", "character": "Detective",
         "episode_count": 10, "genre_ids": [18]},
        {"media_type": "tv", "id": 4, "name": "A Drama", "first_air_date": "2020-01-01", "character": "Detective (voice)",
         "episode_count": 2, "genre_ids": [18]},
    ],
    "crew": [
        {"media_type": "movie", "id": 1, "title": "Directed And Acted", "release_date": "2010-05-01", "job": "Director", "department": "Directing"},
        {"media_type": "movie", "id": 1, "title": "Directed And Acted", "release_date": "2010-05-01", "job": "Writer", "department": "Writing"},
        {"media_type": "movie", "id": 5, "title": "Coming Soon", "job": "Director", "department": "Directing"},
        {"media_type": "person", "id": 9, "job": "x"},  # not a title
    ],
}


def test_person_credits_merge_and_flags():
    by = {(c["kind"], c["tmdb_id"]): c for c in metadata.person_credits(CREDITS)}
    assert len(by) == 5
    both = by[("movie", 1)]
    assert both["roles"] == ["Hero", "Director", "Writer"] and both["departments"] == ["Acting", "Directing", "Writing"]
    assert both["rating"] == 7.0 and both["year"] == 2010 and not both["self"]
    assert by[("tv", 2)]["talk"] and by[("tv", 2)]["self"]
    assert by[("movie", 3)]["self"] and not by[("movie", 3)]["talk"]
    drama = by[("tv", 4)]
    assert drama["episodes"] == 12 and not drama["self"] and not drama["talk"]
    assert by[("movie", 5)]["date"] is None and by[("movie", 5)]["year"] is None


def _fake(monkeypatch):
    async def tmdb(path, **params):
        if path == "/search/person":
            assert params["query"] == "keanu"
            return {"results": [{"id": 6384, "name": "Keanu Reeves", "known_for_department": "Acting", "profile_path": "/k.jpg",
                                 "known_for": [{"title": "The Matrix"}, {"name": "Some Show"}]}]}
        if path == "/person/6384":
            return {"id": 6384, "name": "Keanu Reeves", "birthday": "1964-09-02", "known_for_department": "Acting",
                    "external_ids": {"imdb_id": "nm0000206"}, "combined_credits": CREDITS}
        raise AssertionError(path)
    monkeypatch.setattr(metadata, "_tmdb", tmdb)
    metadata._info_cache.clear()


def test_people_endpoints(client, monkeypatch):
    _fake(monkeypatch)
    r = client.get("/api/people?q=keanu").json()
    assert r[0]["id"] == 6384 and r[0]["known_for"] == ["The Matrix", "Some Show"]
    assert client.get("/api/people?q=%20").json() == []
    mid = db.insert("movies", {"tmdb_id": 1, "title": "Directed And Acted", "tier": "uhd", "folder": "/x"})
    db.insert("requests", {"user_id": None, "kind": "tv", "source": "tmdb", "target_id": 4, "tier": "hd", "title": "A Drama"})
    p = client.get("/api/people/6384").json()
    assert p["name"] == "Keanu Reeves" and p["imdb_id"] == "nm0000206"
    by = {(c["kind"], c["tmdb_id"]): c for c in p["credits"]}
    assert by[("movie", 1)]["library"] == [{"id": mid, "tier": "uhd"}]
    assert by[("tv", 4)]["requested"] and not by[("movie", 1)]["requested"]
    assert by[("movie", 5)]["library"] == []


def test_people_open_to_requesters(client, monkeypatch):
    _fake(monkeypatch)
    auth._failures.clear()
    auth.create_user("kid", "kidpassword")
    kid = TestClient(app)
    kid.post("/api/auth/login", json={"username": "kid", "password": "kidpassword"})
    assert kid.get("/api/people?q=keanu").status_code == 200
    assert kid.get("/api/people/6384").status_code == 200


def test_both_tiers_get_only_a_fitting_profile(client, monkeypatch):
    """1080p + 4K with Remux only 2160p picked: the 4K version gets it, the 1080p version keeps its library's."""
    from app import library, main
    assert main._profile_fits("remux-only-2160p", "uhd") and not main._profile_fits("remux-only-2160p", "hd")
    assert main._profile_fits("web-1080p", "hd") and not main._profile_fits("web-1080p", "uhd")
    assert main._profile_fits("anime", "hd") and main._profile_fits(None, "uhd")

    async def add(tmdb_id, tier, monitored=True, christmas=False):
        return [db.one("SELECT * FROM movies WHERE id=?", (db.insert("movies", {"tmdb_id": tmdb_id, "title": "X", "tier": t, "folder": "/x"}),))
                for t in (["hd", "uhd"] if tier == "both" else [tier])]
    monkeypatch.setattr(library, "add_movie_tiers", add)
    monkeypatch.setattr(main, "_check_profile", lambda kind, key: key)
    client.post("/api/movies", json={"tmdb_id": 77, "tier": "both", "search": False, "profile": "remux-only-2160p"})
    assert {r["tier"]: r["profile"] for r in db.q("SELECT tier, profile FROM movies WHERE tmdb_id=77")} == {"hd": None, "uhd": "remux-only-2160p"}
