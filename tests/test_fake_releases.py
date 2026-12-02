"""Releases whose .nzb (or finished download) holds programs are refused, blocklisted and replaced."""
import asyncio
import os

from app import db, importer, library, nzbfiles, search
from app.services import metadata, newznab, nzbget

GB = 1024 ** 3


def _nzb(*names, quoted=True):
    files = "".join(
        f'<file poster="x" date="1" subject="[{i}/{len(names)}] - {"&quot;" + n + "&quot;" if quoted else n} '
        f'yEnc (1/10)"><segments/></file>' for i, n in enumerate(names, 1))
    return f'<?xml version="1.0"?><nzb xmlns="http://www.newzbin.com/DTD/2003/nzb">{files}</nzb>'.encode()


def test_file_names_and_dangerous():
    assert nzbfiles.file_names(_nzb("Movie.2024.1080p.mkv", "Movie.2024.1080p.par2")) == \
        ["Movie.2024.1080p.mkv", "Movie.2024.1080p.par2"]
    assert nzbfiles.file_names(_nzb("Movie.mkv", "Codec.exe", quoted=False)) == ["Movie.mkv", "Codec.exe"]
    names = nzbfiles.file_names(_nzb("Movie.mkv", "Movie.exe", "Play Me.lnk", "Movie.exe.par2", "info.url"))
    assert nzbfiles.dangerous(names) == ["Movie.exe", "Play Me.lnk"]  # .par2 / .url are fine
    assert nzbfiles.dangerous(nzbfiles.file_names(b"<nzb/>")) == []  # nothing listed, nothing refused
    # obfuscated posts name nothing useful: they're left to the import-time check
    assert nzbfiles.dangerous(nzbfiles.file_names(_nzb("a8f3c9d1e2b7", quoted=False))) == []


def _movie(monkeypatch):
    async def details(_):
        return {"tmdb_id": 1, "imdb_id": None, "title": "Heat", "original_title": "Heat", "year": 1995,
                "overview": "", "poster": None, "runtime": 170, "release_date": "1995-12-15"}
    monkeypatch.setattr(metadata, "movie_details", details)
    return asyncio.run(library.add_movie(1, "hd"))


def _rels(*titles):
    return [newznab.Release(title=t, guid=t, link="http://idx/get/" + t, size=12 * GB, indexer="FakeIdx",
                            indexer_id=1) for t in titles]


def test_fake_movie_refused_next_grabbed(env, monkeypatch):
    fake, good = "Heat.1995.1080p.BluRay.x264-AMIABLE", "Heat.1995.1080p.BluRay.x264-SPARKS"
    sent = []

    async def fake_search(_m, enough=None):
        return _rels(fake, good)

    async def fake_fetch(link):
        return _nzb("Heat.1995.mkv", "Heat.1995.exe") if link.endswith(fake) else _nzb("Heat.1995.mkv")

    async def fake_call(method, *params):
        if method == "append":
            sent.append(params[0])
            return 11
        return []
    monkeypatch.setattr(newznab, "search_movie", fake_search)
    monkeypatch.setattr(newznab, "fetch_nzb", fake_fetch)
    monkeypatch.setattr(nzbget, "call", fake_call)
    m = _movie(monkeypatch)
    # whichever of the two ranks first, the fake one never reaches NZBGet
    asyncio.run(search.search_movie(m["id"]))
    assert len(sent) == 1 and fake not in sent[0]
    assert db.one("SELECT release_title FROM downloads")["release_title"] == good
    bl = db.one("SELECT release_title, reason FROM blocklist")
    assert bl["release_title"] == fake and "Heat.1995.exe" in bl["reason"]


def test_all_fakes_is_not_an_error(env, monkeypatch):
    t = "Heat.1995.1080p.BluRay.x264-AMIABLE"

    async def fake_search(_m, enough=None):
        return _rels(t)

    async def fake_fetch(link):
        return _nzb("Heat.lnk")
    monkeypatch.setattr(newznab, "search_movie", fake_search)
    monkeypatch.setattr(newznab, "fetch_nzb", fake_fetch)
    m = _movie(monkeypatch)
    asyncio.run(search.search_movie(m["id"]))
    assert db.one("SELECT COUNT(*) c FROM downloads")["c"] == 0
    assert db.one("SELECT last_search FROM movies WHERE id=?", (m["id"],))["last_search"]


def test_programs_found_at_import(env, monkeypatch):
    """Programs hidden inside RARs only show up after the download: delete, blocklist, search again."""
    dl_root = env["tmp"] / "usenet"
    db.save_settings({"download_dir": str(dl_root)})
    t = "Heat.1995.1080p.BluRay.x264-AMIABLE"
    calls = {"search": 0}

    async def fake_search(_m, enough=None):
        calls["search"] += 1
        return _rels(t)

    async def fake_fetch(link):
        return _nzb("a1b2c3d4", quoted=False)  # obfuscated: nothing to see before the download
    folder = dl_root / "completed" / "movies" / t

    async def fake_call(method, *params):
        if method == "append":
            return 12
        if method == "history":
            return [{"NZBID": 12, "Status": "SUCCESS/ALL", "DestDir": str(folder)}]
        return []
    monkeypatch.setattr(newznab, "search_movie", fake_search)
    monkeypatch.setattr(newznab, "fetch_nzb", fake_fetch)
    monkeypatch.setattr(nzbget, "call", fake_call)
    m = _movie(monkeypatch)
    asyncio.run(search.search_movie(m["id"]))
    folder.mkdir(parents=True)
    (folder / "Heat.1995.1080p.mkv").write_bytes(b"x" * 100)
    (folder / "Setup.exe").write_bytes(b"MZ")
    asyncio.run(importer.process_downloads())
    dl = db.one("SELECT status, message FROM downloads")
    assert dl["status"] == "failed" and "Setup.exe" in dl["message"]
    assert db.one("SELECT release_title FROM blocklist")["release_title"] == t
    assert not folder.exists() and (dl_root / "completed" / "movies").exists()  # only the release folder went
    assert not db.one("SELECT file_path FROM movies")["file_path"]
    assert calls["search"] == 2  # searched again


def test_discard_never_removes_category_folder(env, tmp_path):
    root = tmp_path / "dl"
    db.save_settings({"download_dir": str(root)})
    cat = root / "completed" / "movies"
    cat.mkdir(parents=True)
    (cat / "keep.mkv").write_bytes(b"x")
    (cat / "bad.exe").write_bytes(b"x")
    importer.discard_fake(str(cat))
    assert (cat / "keep.mkv").exists() and not (cat / "bad.exe").exists()
    assert os.path.isdir(cat)
