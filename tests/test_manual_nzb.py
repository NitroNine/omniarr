"""Uploading an .nzb by hand: it's matched to a library title and goes through NZBGet + import like a grab."""
import asyncio
import base64

import pytest
from fastapi.testclient import TestClient

from app import db, library, manual_nzb
from app.services import metadata, nzbget

NZB = (b'<?xml version="1.0"?><nzb xmlns="http://www.newzbin.com/DTD/2003/nzb"><head>'
       b'<meta type="name">Heat.1995.1080p.BluRay.x264-AMIABLE</meta></head>'
       b'<file><segments><segment bytes="700000000" number="1">a@b</segment>'
       b'<segment bytes="300000000" number="2">c@d</segment></segments></file></nzb>')


@pytest.fixture()
def sent(monkeypatch):
    out = []

    async def call(method, *params):
        if method == "append":
            out.append({"name": params[0], "cat": params[2], "nzb": base64.b64decode(params[1])})
            return 100 + len(out)
        return [] if method in ("listgroups", "history") else None
    monkeypatch.setattr(nzbget, "call", call)
    return out


def _movies():
    db.ex("INSERT INTO movies (tmdb_id, title, year, tier) VALUES (949, 'Heat', 1995, 'hd')")
    db.ex("INSERT INTO movies (tmdb_id, title, year, tier) VALUES (949, 'Heat', 1995, 'uhd')")
    db.ex("INSERT INTO movies (tmdb_id, title, year, tier) VALUES (1, 'Heat', 1972, 'hd')")
    return {(r["year"], r["tier"]): r["id"] for r in db.q("SELECT * FROM movies")}


def test_guess_picks_title_year_and_version(env):
    ids = _movies()
    assert manual_nzb.guess("movie", "Heat.1995.1080p.BluRay.x264-AMIABLE")["id"] == ids[(1995, "hd")]
    assert manual_nzb.guess("movie", "Heat.1995.2160p.UHD.BluRay.x265-W4NK3R")["id"] == ids[(1995, "uhd")]
    assert manual_nzb.guess("movie", "Heat.1972.1080p.WEB-DL-GRP")["id"] == ids[(1972, "hd")]
    assert manual_nzb.guess("movie", "Ronin.1998.1080p.BluRay-GRP") is None


def test_movie_upload(env, sent):
    ids = _movies()
    r = asyncio.run(manual_nzb.add("whatever.nzb", NZB, "movie"))
    assert r["title"] == "Heat" and r["tier"] == "hd" and r["quality"] == "Bluray-1080p"
    assert sent[0]["cat"] == "movies" and sent[0]["nzb"] == NZB
    dl = db.one("SELECT * FROM downloads")
    assert dl["movie_id"] == ids[(1995, "hd")] and dl["indexer"] == "Manual upload" and dl["size"] == 10 ** 9
    assert dl["release_title"] == "Heat.1995.1080p.BluRay.x264-AMIABLE" and dl["status"] == "queued"
    # an explicit choice wins over the name
    asyncio.run(manual_nzb.add("x.nzb", NZB, "movie", ids[(1972, "hd")]))
    assert db.q("SELECT movie_id FROM downloads ORDER BY id")[1]["movie_id"] == ids[(1972, "hd")]


def test_rejects_unknown_and_non_nzb(env, sent):
    _movies()
    with pytest.raises(ValueError, match="Pick it from the list"):
        asyncio.run(manual_nzb.add("Ronin.1998.1080p.BluRay-GRP.nzb", b"<nzb></nzb>", "movie"))
    with pytest.raises(ValueError, match="isn't an .nzb"):
        asyncio.run(manual_nzb.add("a.nzb", b"PK\x03\x04zip", "movie"))
    assert not sent


def test_tv_upload_maps_episodes(env, sent, monkeypatch):
    async def details(tvdb_id=None, tmdb_id=None):
        return {"tvdb_id": 403245, "title": "The Bear", "year": 2022, "overview": "", "poster": None,
                "imdb_id": None, "tmdb_id": 136315, "runtime": 30, "status": "Continuing", "series_type": "standard"}

    async def episodes(_id):
        return [{"tvdb_id": i, "season": 1, "episode": i, "absolute": i, "title": f"Ep {i}",
                 "air_date": f"2022-06-{i:02d}", "overview": ""} for i in range(1, 4)]
    monkeypatch.setattr(metadata, "series_details", details)
    monkeypatch.setattr(metadata, "series_episodes", episodes)
    s = asyncio.run(library.add_series(403245, "hd"))
    r = asyncio.run(manual_nzb.add("The.Bear.S01E02.1080p.WEB.h264-ETHEL.nzb", b"<nzb></nzb>", "tv"))
    assert r["title"] == "The Bear" and r["episodes"] == 1 and sent[0]["cat"] == "tv"
    r = asyncio.run(manual_nzb.add("The.Bear.S01.1080p.HULU.WEB-DL.DDP5.1.H.264-NTb.nzb", b"<nzb></nzb>", "tv"))
    assert r["episodes"] == 3
    assert {d["series_id"] for d in db.q("SELECT series_id FROM downloads")} == {s["id"]}
    with pytest.raises(ValueError, match="which episodes"):
        asyncio.run(manual_nzb.add("The.Bear.1080p.WEB-GRP.nzb", b"<nzb></nzb>", "tv"))


def test_api(env, sent):
    from app import auth
    from app.main import app
    _movies()
    auth._failures.clear()
    auth.create_user("boss", "bosspassword", role="admin")
    auth.create_user("kid", "kidpassword")
    kid = TestClient(app)
    kid.post("/api/auth/login", json={"username": "kid", "password": "kidpassword"})
    assert kid.post("/api/nzb", json={"name": "a.nzb", "data": "", "kind": "movie"}).status_code == 403  # admins only
    c = TestClient(app)
    c.post("/api/auth/login", json={"username": "boss", "password": "bosspassword"})
    r = c.post("/api/nzb", json={"name": "a.nzb", "data": base64.b64encode(NZB).decode(), "kind": "movie"})
    assert r.status_code == 200 and r.json()["title"] == "Heat"
    r = c.post("/api/nzb", json={"name": "Ronin.1998.nzb", "data": base64.b64encode(b"<nzb/>").decode(), "kind": "movie"})
    assert r.status_code == 400 and "Pick it" in r.json()["detail"]
    assert c.get("/api/nzb/guess", params={"kind": "movie", "name": "Heat.1995.2160p.WEB.nzb"}).json()["item_id"]


GAME = NZB.replace(b"Heat.1995.1080p.BluRay.x264-AMIABLE", b"Some.Game.v1.2-GRP")


def test_other_upload_downloads_and_leaves_files(env, sent, monkeypatch, tmp_path):
    """Other: any .nzb, no title needed; when NZBGet is done the files move loose into completed/other/
    (no import), the release folder goes, a clashing name gets " (2)"."""
    from app import importer
    r = asyncio.run(manual_nzb.add("game.nzb", GAME, "other"))
    assert r["title"] == "Some.Game.v1.2-GRP" and sent[0]["cat"] == "other" and sent[0]["nzb"] == GAME
    dl = db.one("SELECT * FROM downloads")
    assert dl["kind"] == "other" and dl["status"] == "queued" and dl["movie_id"] is None and dl["size"] == 10 ** 9

    done = tmp_path / "completed" / "other" / "Some.Game.v1.2-GRP"
    done.mkdir(parents=True)
    (done / "setup.exe").write_bytes(b"x")
    (done / "docs").mkdir()
    (done / "docs" / "readme.txt").write_bytes(b"r")
    other = done.parent
    (other / "setup.exe").write_bytes(b"older")  # an earlier download's file with the same name

    async def call(method, *params):
        if method == "listgroups":
            return []
        if method == "history":
            return [{"NZBID": dl["nzbget_id"], "Status": "SUCCESS/UNPACK", "DestDir": str(done), "FinalDir": "",
                     "NZBFilename": "game.nzb"}]
        return None
    monkeypatch.setattr(nzbget, "call", call)
    asyncio.run(importer.process_downloads())
    dl = db.one("SELECT * FROM downloads")
    assert dl["status"] == "completed" and dl["dest_dir"] == str(other) and str(other) in dl["message"]
    assert not done.exists() and (other / "setup.exe").read_bytes() == b"older"
    assert (other / "setup (2).exe").read_bytes() == b"x" and (other / "docs" / "readme.txt").exists()
    from app import importer as imp
    assert imp.flatten_other(str(tmp_path / "elsewhere")) == str(tmp_path / "elsewhere")  # not under other/
    with pytest.raises(ValueError):
        asyncio.run(importer.retry_import(dl["id"]))


def test_other_failure_isnt_blocklisted_or_searched(env, sent, monkeypatch):
    from app import importer, search
    asyncio.run(manual_nzb.add("game.nzb", GAME, "other"))
    dl = db.one("SELECT * FROM downloads")

    async def call(method, *params):
        if method == "history":
            return [{"NZBID": dl["nzbget_id"], "Status": "FAILURE/HEALTH", "DestDir": ""}]
        return [] if method == "listgroups" else {"FreeDiskSpaceMB": 10 ** 6}

    async def no_search(*a, **k):
        raise AssertionError("searched")
    monkeypatch.setattr(nzbget, "call", call)
    monkeypatch.setattr(search, "search_movie", no_search)
    monkeypatch.setattr(search, "search_series", no_search)
    asyncio.run(importer.process_downloads())
    dl = db.one("SELECT * FROM downloads")
    assert dl["status"] == "failed" and "FAILURE/HEALTH" in dl["message"]
    assert not db.q("SELECT * FROM blocklist")
    asyncio.run(importer.fail_download(dl, "Removed by user"))  # Activity → Remove + blocklist
    assert not db.q("SELECT * FROM blocklist")


def test_other_category_in_builtin_config(env):
    from app.services import downloader
    names = [v for k, v in downloader.options().items() if k.endswith(".Name") and k.startswith("Category")]
    assert "other" in names and "movies" in names


def _zip(files):
    import io
    import zipfile
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for name, data in files:
            z.writestr(name, data)
    return buf.getvalue()


def test_zip_of_nzbs_adds_each_one(env, sent):
    _movies()
    other = NZB.replace(b"Heat.1995.1080p.BluRay.x264-AMIABLE", b"Some.Game-GRP")
    data = _zip([("pack/b.nzb", other), ("a.nzb", NZB), ("readme.txt", b"hi"), ("__MACOSX/._a.nzb", b"x"),
                 ("bad.nzb", b"not an nzb")])
    r = asyncio.run(manual_nzb.add_zip(data, "other"))
    assert r["zip"] and r["count"] == 3 and len(r["items"]) == 2
    assert [s["name"] for s in sent] == ["Heat.1995.1080p.BluRay.x264-AMIABLE.nzb", "Some.Game-GRP.nzb"]
    assert r["errors"] == ["bad.nzb: That isn't an .nzb file"]
    assert db.one("SELECT COUNT(*) c FROM downloads WHERE kind='other'")["c"] == 2
    with pytest.raises(ValueError, match="No .nzb files"):
        manual_nzb.zip_nzbs(_zip([("x.txt", b"x")]))
    with pytest.raises(ValueError, match="can't be opened"):
        manual_nzb.zip_nzbs(b"PK\x03\x04broken")


def test_zip_upload_through_api_matches_movies(env, sent):
    from app import auth
    from app.main import app
    _movies()
    auth._failures.clear()
    auth.create_user("boss", "bosspassword", role="admin")
    c = TestClient(app)
    c.post("/api/auth/login", json={"username": "boss", "password": "bosspassword"})
    data = base64.b64encode(_zip([("Heat.nzb", NZB)])).decode()
    r = c.post("/api/nzb", json={"name": "pack.zip", "data": data, "kind": "movie"})
    assert r.status_code == 200, r.text
    assert r.json()["items"][0]["title"] == "Heat" and sent[0]["cat"] == "movies"
