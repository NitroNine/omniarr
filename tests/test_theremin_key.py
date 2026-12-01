"""Theremin Web's server calls Omniarr's music routes with X-Omniarr-Key instead of a login cookie."""
from fastapi.testclient import TestClient

from app import db
from app.main import app


def test_key_opens_music_routes_only(client):
    key = client.get("/api/settings/theremin-key").json()["key"]
    assert len(key) >= 40 and client.get("/api/settings/theremin-key").json()["key"] == key  # made once, kept
    th = TestClient(app)  # no cookie
    h = {"X-Omniarr-Key": key}
    assert th.get("/api/music", headers=h).status_code == 200
    assert th.get("/api/music/search", headers=h, params={"term": ""}).status_code != 401
    for path in ("/api/settings", "/api/movies", "/api/queue", "/api/settings/theremin-key", "/api/musicx"):
        assert th.get(path, headers=h).status_code in (401, 404), path
    assert th.post("/api/settings/theremin-key", headers=h).status_code == 401  # the key can't make a new key
    assert th.get("/api/music", headers={"X-Omniarr-Key": key + "x"}).status_code == 401
    assert th.get("/api/music", headers={"X-Omniarr-Key": ""}).status_code == 401
    assert th.get("/api/music").status_code == 401


def test_key_is_secret_and_can_be_replaced(client):
    key = client.get("/api/settings/theremin-key").json()["key"]
    assert client.get("/api/settings").json()["theremin_key"] == "********"
    client.put("/api/settings", json={"theremin_key": "chosen-by-someone"})  # can't be set through settings
    assert db.setting("theremin_key") == key
    new = client.post("/api/settings/theremin-key").json()["key"]
    assert new != key
    th = TestClient(app)
    assert th.get("/api/music", headers={"X-Omniarr-Key": key}).status_code == 401
    assert th.get("/api/music", headers={"X-Omniarr-Key": new}).status_code == 200


def test_no_key_until_asked(env):
    th = TestClient(app)
    assert not db.setting("theremin_key")
    assert th.get("/api/music", headers={"X-Omniarr-Key": "anything"}).status_code == 401


def test_non_admin_cant_read_key(client):
    from app import auth
    auth.create_user("kid", "kidpassword")
    kid = TestClient(app)
    kid.post("/api/auth/login", json={"username": "kid", "password": "kidpassword"})
    assert kid.get("/api/settings/theremin-key").status_code == 403
