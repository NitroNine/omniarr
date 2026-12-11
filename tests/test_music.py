import asyncio
import json
import os
import stat

from app import db, music
from app.services import deemix, deezer

ART = {"deezer_id": 10, "name": "The Zutons", "picture": None, "albums": 4, "fans": 1}
ALBUMS = [
    {"deezer_id": 101, "title": "Big Black Hole", "record_type": "album", "release_date": "2030-05-01", "explicit": False, "tracks": 2},
    {"deezer_id": 102, "title": "Tired of Hanging Around (Deluxe)", "record_type": "album", "release_date": "2006-04-17", "explicit": True, "tracks": 3},
    {"deezer_id": 103, "title": "Tired of Hanging Around", "record_type": "album", "release_date": "2006-04-17", "explicit": False, "tracks": 3},
    {"deezer_id": 104, "title": "Who Killed... The Zutons", "record_type": "album", "release_date": "2004-04-19", "explicit": False, "tracks": 2},
    {"deezer_id": 105, "title": "Valerie", "record_type": "single", "release_date": "2006-06-01", "explicit": False, "tracks": 1},
]


def _fake(monkeypatch, albums):
    async def artist(_id):
        return dict(ART)

    async def artist_albums(_id):
        return [{**a, "artist_id": 10, "artist": "The Zutons", "cover": None} for a in albums]

    async def album(aid):
        a = next(x for x in albums if x["deezer_id"] == aid)
        return {**a, "artist_id": 10, "artist": "The Zutons", "cover": None}
    monkeypatch.setattr(deezer, "artist", artist)
    monkeypatch.setattr(deezer, "artist_albums", artist_albums)
    monkeypatch.setattr(deezer, "album", album)


def _roots(env):
    music_dir = env["data"] / "music"
    flac, comp = music_dir / "FLAC", music_dir / "Compressed"
    old = comp / "Z" / "The Zutons" / "Who Killed․․․ The Zutons"  # in the lossy folder already
    old.mkdir(parents=True)
    (old / "01- Zuton Fever.opus").write_bytes(b"x")
    flac.mkdir(parents=True)
    db.save_settings({"root_music": str(flac)})
    music.forget_index()
    return flac, comp


def test_letters_and_titles():
    assert music.letter("The Zutons") == "Z" and music.letter("POLYSICS") == "P" and music.letter("+44") == "#"
    assert music.letter("éclair") == "#" or music.letter("éclair") == "E"
    assert music.base("Tired of Hanging Around (Deluxe)") == music.base("Tired of Hanging Around")
    assert music.base("Open Up And Say...Ahh! - 20th Anniversary Edition") == music.base("Open Up And Say... Ahh!")


def test_existing_albums_found_in_sibling_folder(env):
    flac, comp = _roots(env)
    assert music.library_folders() == [str(flac), str(comp)]
    assert music.find_album("The Zutons", "Who Killed... The Zutons")
    assert music.find_album("Zutons", "Who Killed... The Zutons")  # "The" ignored
    assert not music.find_album("The Zutons", "Big Black Hole")


def test_add_artist_all_wants_missing_albums_once(env, monkeypatch):
    _roots(env)
    _fake(monkeypatch, ALBUMS)
    st = asyncio.run(music.add_artist(10, "all"))
    by = {a["deezer_id"]: a for a in st["albums"]}
    assert by[104]["state"] == "have"  # already in Compressed
    assert by[102]["state"] == "wanted" and by[103]["state"] == ""  # explicit edition only
    assert by[101]["state"] == "wanted" and by[101]["upcoming"]  # not out yet: waits
    assert by[105]["state"] == ""  # singles aren't in music_types
    assert music.next_album()["deezer_id"] == 102  # 101 isn't released


def test_follow_new_releases_only(env, monkeypatch):
    _roots(env)
    _fake(monkeypatch, ALBUMS[1:])
    st = asyncio.run(music.add_artist(10, "new"))
    assert not [a for a in st["albums"] if a["state"] == "wanted"]
    new = [{"deezer_id": 106, "title": "The Big Decider", "record_type": "album", "release_date": "2008-01-01", "explicit": False, "tracks": 2},
           {"deezer_id": 107, "title": "The Big Decider (Deluxe)", "record_type": "album", "release_date": "2008-01-01", "explicit": True, "tracks": 3},
           {"deezer_id": 108, "title": "Tired of Hanging Around (Remastered)", "record_type": "album", "release_date": "2020-01-01", "explicit": False, "tracks": 3}]
    _fake(monkeypatch, ALBUMS[1:] + new)
    art = db.one("SELECT id FROM music_artists")["id"]
    assert asyncio.run(music.refresh_artist(art)) == ["The Big Decider (Deluxe)"]  # one edition; a reissue isn't new
    db.update("music_artists", art, {"monitored": 0})
    _fake(monkeypatch, ALBUMS[1:] + new + [{**new[0], "deezer_id": 109, "title": "Another One"}])
    assert asyncio.run(music.refresh_artist(art)) == []  # not followed


def test_download_lands_in_letter_folder(env, monkeypatch):
    flac, _ = _roots(env)
    _fake(monkeypatch, ALBUMS)
    db.save_settings({"deezer_arl": "secret-arl"})
    monkeypatch.setattr(deemix, "available", lambda: None)
    calls = []

    async def fake_download(url, dest, quality, on_progress, key="", artist_folder=True):
        calls.append((url, dest, quality))
        d = os.path.join(dest, *(["The Zutons"] if artist_folder else []), "Tired of Hanging Around (Deluxe)")
        os.makedirs(d, exist_ok=True)
        for i in range(1, 4 if len(calls) > 1 else 3):  # first try: 2 of 3 tracks
            open(os.path.join(d, f"0{i}- Track.flac" if i < 3 else "03- Track _Why .flac"), "wb").close()
        open(os.path.join(d, "errors.txt"), "w").close()
        on_progress(100)
        return [] if len(calls) > 1 else ["The Zutons - Track 3 :: ECONNRESET: socket hang up"]
    monkeypatch.setattr(deemix, "download", fake_download)
    asyncio.run(music.add_album(102))

    async def run():
        await music.process()
        await music._task
    asyncio.run(run())
    assert calls[0] == ("https://www.deezer.com/album/102", str(flac / "Z"), "flac")
    dl = db.one("SELECT * FROM downloads")
    assert dl["status"] == "failed" and dl["message"].startswith("2 of 3 tracks")
    assert music.next_album() is None  # waits RETRY_HOURS
    db.ex("UPDATE music_albums SET last_try=datetime('now','-7 hours')")
    asyncio.run(run())
    assert calls[1][1] == str(flac / "Z" / "The Zutons")  # the retry goes into the folder the first try made
    a = db.one("SELECT * FROM music_albums WHERE deezer_id=102")
    assert a["folder"] == str(flac / "Z" / "The Zutons" / "Tired of Hanging Around (Deluxe)")
    assert db.one("SELECT status FROM downloads ORDER BY id DESC")["status"] == "imported"
    assert not os.path.exists(os.path.join(a["folder"], "errors.txt"))
    assert sorted(os.listdir(a["folder"])) == ["01- Track.flac", "02- Track.flac", "03- Track Why.flac"]


def test_restart_leftovers_retry(env):
    aid = db.insert("music_artists", {"deezer_id": 1, "name": "X"})
    alb = db.insert("music_albums", {"deezer_id": 2, "artist_id": aid, "title": "Y", "wanted": 1, "last_try": "2099-01-01"})
    db.insert("downloads", {"kind": "music", "music_album_id": alb, "release_title": "X - Y", "status": "downloading"})
    asyncio.run(music.process())  # no ARL: nothing starts, but the stale row is closed
    assert db.one("SELECT status FROM downloads")["status"] == "failed"
    assert db.one("SELECT last_try FROM music_albums")["last_try"] is None


def test_parse_lines():
    assert deemix.parse_line("[Super Sonic Rock Saga] Downloading: 52%") == (52.0, None)
    assert deemix.parse_line("[Album] A - B :: Track downloaded.") == (None, None)
    assert deemix.parse_line("[Album] A - B :: Track not yet encoded and no alternative found")[1] == \
        "A - B :: Track not yet encoded and no alternative found"
    assert "Deezer login failed" in deemix.parse_line("No valid ARL found. Log in through…")[1]


def test_config_written_with_private_login(env):
    db.save_settings({"deezer_arl": "secret-arl"})
    deemix._write_config("320")
    d = deemix.config_dir()
    cfg = json.load(open(os.path.join(d, "config.json")))
    assert cfg["maxBitrate"] == 3 and cfg["albumTracknameTemplate"] == "%tracknumber%- %title%" and cfg["createArtistFolder"]
    login = os.path.join(d, "login.json")
    assert json.load(open(login)) == {"arl": "secret-arl"}
    assert stat.S_IMODE(os.stat(login).st_mode) == 0o600


def test_api(client, monkeypatch):
    _fake(monkeypatch, ALBUMS)
    client.put("/api/settings", json={"deezer_arl": "secret-arl"})
    assert client.get("/api/settings").json()["deezer_arl"] == "********"
    client.put("/api/settings", json={"deezer_arl": "********"})  # the mask doesn't overwrite it
    assert db.setting("deezer_arl") == "secret-arl"
    r = client.post("/api/music/artists", json={"deezer_id": 10, "monitor": "none"})
    assert r.status_code == 200 and r.json()["artist"]["monitored"] == 0
    assert client.post("/api/music/artists", json={"deezer_id": 10, "monitor": "sometimes"}).status_code == 400
    lib = client.get("/api/music").json()
    assert lib["artists"][0]["name"] == "The Zutons"
    alb = client.post("/api/music/albums", json={"deezer_id": 104}).json()
    assert alb["state"] == "wanted"
    did = db.insert("downloads", {"kind": "music", "music_album_id": alb["id"], "release_title": "The Zutons - Who Killed",
                                  "status": "downloading"})
    q = client.get("/api/queue").json()
    assert q[0]["music_title"] == "Who Killed... The Zutons"
    assert client.delete(f"/api/queue/{did}").status_code == 200
    assert db.one("SELECT status FROM downloads WHERE id=?", (did,))["status"] == "removed"
    assert db.one("SELECT wanted FROM music_albums WHERE id=?", (alb["id"],))["wanted"] == 0


def test_want_missing_skips_titles_owned_in_any_edition(env, monkeypatch):
    flac, _ = _roots(env)
    owned = flac / "Z" / "The Zutons" / "Tired of Hanging Around"  # the clean edition is already here
    owned.mkdir(parents=True)
    (owned / "01- Why Won't You Give Me Your Love.flac").write_bytes(b"x")
    music.forget_index()
    _fake(monkeypatch, ALBUMS)
    st = asyncio.run(music.add_artist(10, "new"))
    by = {a["deezer_id"]: a for a in st["albums"]}
    assert by[103]["state"] == "have" and by[102]["state"] == "have"  # owning one edition covers the Deluxe too
    art = db.one("SELECT id FROM music_artists")["id"]
    assert [r["deezer_id"] for r in music.missing_editions(art)] == [101]
    assert music.want_missing(art) == 1 and music.missing_editions(art) == []


def test_download_goes_into_existing_artist_folder(env, monkeypatch):
    flac, _ = _roots(env)
    mine = flac / "Z" / "Zutons, The"  # spelled differently from Deezer's "The Zutons"
    (mine / "Big Black Hole").mkdir(parents=True)
    _fake(monkeypatch, ALBUMS)
    db.save_settings({"deezer_arl": "secret-arl"})
    monkeypatch.setattr(deemix, "available", lambda: None)
    calls = []

    async def fake_download(url, dest, quality, on_progress, key="", artist_folder=True):
        calls.append((dest, artist_folder))
        d = os.path.join(dest, "Tired of Hanging Around (Deluxe)")
        os.makedirs(d, exist_ok=True)
        for i in range(1, 4):
            open(os.path.join(d, f"0{i}- Track.flac"), "wb").close()
        return []
    monkeypatch.setattr(deemix, "download", fake_download)
    asyncio.run(music.add_album(102))

    async def run():
        await music.process()
        await music._task
    asyncio.run(run())
    assert calls == [(str(mine), False)]
    assert db.one("SELECT folder FROM music_albums WHERE deezer_id=102")["folder"] == str(mine / "Tired of Hanging Around (Deluxe)")
    assert sorted(os.listdir(flac / "Z")) == ["Zutons, The"]  # no second artist folder


def test_try_with_no_tracks_leaves_no_empty_album(env, monkeypatch):
    flac, _ = _roots(env)
    _fake(monkeypatch, ALBUMS)
    db.save_settings({"deezer_arl": "secret-arl"})
    monkeypatch.setattr(deemix, "available", lambda: None)

    async def fake_download(url, dest, quality, on_progress, key="", artist_folder=True):
        d = os.path.join(dest, "The Zutons", "Tired of Hanging Around (Deluxe)")
        os.makedirs(d, exist_ok=True)
        with open(os.path.join(d, "errors.txt"), "w") as f:
            f.write("1 | x | ENOENT")
        return ["The Zutons - x :: ENOENT"]
    monkeypatch.setattr(deemix, "download", fake_download)
    asyncio.run(music.add_album(102))

    async def run():
        await music.process()
        await music._task
    asyncio.run(run())
    assert db.one("SELECT status FROM downloads")["status"] == "failed"
    assert not os.path.exists(flac / "Z" / "The Zutons" / "Tired of Hanging Around (Deluxe)")


def _run_album(monkeypatch, files, errors):
    db.save_settings({"deezer_arl": "secret-arl"})
    monkeypatch.setattr(deemix, "available", lambda: None)

    async def fake_download(url, dest, quality, on_progress, key="", artist_folder=True):
        d = os.path.join(dest, "The Zutons", "Tired of Hanging Around (Deluxe)")
        os.makedirs(d, exist_ok=True)
        for i in range(1, files + 1):
            open(os.path.join(d, f"0{i}- Track.flac"), "wb").close()
        return errors
    monkeypatch.setattr(deemix, "download", fake_download)
    asyncio.run(music.add_album(102))

    async def run():
        await music.process()
        await music._task
    asyncio.run(run())
    return db.one("SELECT * FROM music_albums WHERE deezer_id=102"), db.one("SELECT * FROM downloads ORDER BY id DESC")


def test_tracks_without_flac_dont_keep_the_album_wanted(env, monkeypatch):
    _roots(env)
    _fake(monkeypatch, ALBUMS)
    a, dl = _run_album(monkeypatch, 2, ["The Zutons - Track 3 :: Track not found at desired bitrate and no alternative found!"])
    assert dl["status"] == "imported" and a["folder"] and a["message"] == "1 track not in FLAC on Deezer"
    assert music.next_album() is None


def test_album_without_flac_is_not_retried(env, monkeypatch):
    flac, _ = _roots(env)
    _fake(monkeypatch, ALBUMS)
    errs = [f"The Zutons - Track {i} :: Track not found at desired bitrate." for i in (1, 2, 3)]
    a, dl = _run_album(monkeypatch, 0, errs)
    assert dl["status"] == "failed" and a["wanted"] == 0 and a["message"] == "Not in FLAC on Deezer"
    assert music.album_state(a["id"])["state"] == "unavailable"
    assert not os.path.exists(flac / "Z" / "The Zutons" / "Tired of Hanging Around (Deluxe)")
    art = db.one("SELECT id FROM music_artists")["id"]
    assert 102 not in [r["deezer_id"] for r in music.missing_editions(art)]  # "download all missing" leaves it
    assert deemix.unavailable("A - B :: Your account can't stream the track at the desired bitrate.")
    assert not deemix.unavailable("A - B :: ENOENT: no such file or directory")


def _flac(path, seconds, size):
    rate, samples = 44100, 44100 * seconds
    info = bytearray(18)
    info[10:13] = (rate << 4 | 1 << 1).to_bytes(3, "big")  # rate, 2 channels
    info[13:18] = ((15 << 36) | samples).to_bytes(5, "big")  # 16 bit, total samples
    data = b"fLaC" + bytes([0x80, 0, 0, 34]) + bytes(info) + bytes(16)
    with open(path, "wb") as f:
        f.write(data + bytes(max(0, size - len(data))))


def test_cut_off_flac_is_fetched_again(env, monkeypatch):
    flac, _ = _roots(env)
    _fake(monkeypatch, ALBUMS)
    asyncio.run(music.add_album(102))  # wanted; then a first try is cut off after two tracks
    album = flac / "Z" / "The Zutons" / "Tired of Hanging Around (Deluxe)"
    album.mkdir(parents=True)
    _flac(album / "01- Track.flac", 150, 20_000_000)  # ~1 Mbit/s: fine
    _flac(album / "02- Track.flac", 150, 2048 * 977)  # ~107 kbit/s, ends on a 2048-byte block: cut off
    assert not music.flac_cut_off(str(album / "01- Track.flac")) and music.flac_cut_off(str(album / "02- Track.flac"))
    _flac(album / "silent.flac", 300, 52_013)  # a hidden "silent track": tiny but not cut off
    assert not music.flac_cut_off(str(album / "silent.flac"))
    os.remove(album / "silent.flac")
    music.forget_index()
    seen = []

    async def fake_download(url, dest, quality, on_progress, key="", artist_folder=True):
        d = os.path.join(dest, "Tired of Hanging Around (Deluxe)")
        seen.append(sorted(os.listdir(d)))
        for i in (2, 3):
            _flac(os.path.join(d, f"0{i}- Track.flac"), 150, 20_000_000)
        return []
    db.save_settings({"deezer_arl": "secret-arl"})
    monkeypatch.setattr(deemix, "available", lambda: None)
    monkeypatch.setattr(deemix, "download", fake_download)

    async def run():
        await music.process()
        await music._task
    asyncio.run(run())
    assert seen == [["01- Track.flac"]]  # the cut-off track was removed before deemix ran
    assert db.one("SELECT status FROM downloads")["status"] == "imported"


def test_multi_disc_album_becomes_one_numbered_list(tmp_path):
    album = tmp_path / "Rebel Yell (Expanded Edition)"
    for disc, names in (("CD1", ["01- Rebel Yell", "02- Daytime Drama"]), ("CD2", ["01- Best Way Out Of Here", "02- Love Don't Live Here Anymore", "03- Daytime Drama (Demo)"])):
        (album / disc).mkdir(parents=True)
        for n in names:
            _flac(album / disc / f"{n}.flac", 100, 10_000_000)
        (album / disc / "cover.jpg").write_bytes(b"jpg")
    moves = music.flatten_discs(str(album))
    assert sorted(os.listdir(album)) == ["01- Rebel Yell.flac", "02- Daytime Drama.flac", "03- Best Way Out Of Here.flac",
                                         "04- Love Don't Live Here Anymore.flac", "05- Daytime Drama (Demo).flac", "cover.jpg"]
    assert len(moves) == 5
    from mutagen.flac import FLAC
    t = FLAC(str(album / "04- Love Don't Live Here Anymore.flac"))
    assert t["tracknumber"] == ["4"] and "discnumber" not in t
    assert music.flatten_discs(str(album)) == []  # single folder, no discs: nothing to do


def test_two_discs_in_one_folder_by_tags(tmp_path):
    from mutagen.flac import FLAC
    album = tmp_path / "Best Of"
    album.mkdir()
    for disc, track, name in ((1, 1, "01- A"), (1, 2, "02- B"), (2, 1, "01- C"), (2, 2, "02- D")):
        p = album / f"{name}.flac"
        _flac(p, 100, 10_000_000)
        t = FLAC(str(p)); t["discnumber"] = str(disc); t["tracknumber"] = str(track); t.save()
    music.flatten_discs(str(album))
    assert sorted(os.listdir(album)) == ["01- A.flac", "02- B.flac", "03- C.flac", "04- D.flac"]
    assert FLAC(str(album / "03- C.flac"))["tracknumber"] == ["3"] and "discnumber" not in FLAC(str(album / "03- C.flac"))


def test_deemix_config_has_no_disc_tags(env):
    db.save_settings({"deezer_arl": "x"})
    deemix._write_config("flac")
    cfg = json.load(open(os.path.join(deemix.config_dir(), "config.json")))
    assert cfg["tags"]["discNumber"] is False and cfg["createCDFolder"] is True


def test_live_albums_are_never_wanted():
    live = ["Scream Real Loud (Live)", "Live at River Plate", "Live On The Internet", "MTV Unplugged in New York",
            "Restless & Live", "Symphonic Terror (Live at Wacken 2017)", "At the Garage - Live", "Live in Chicago 2019",
            "Truth or Consequence (Live from El Coyote)", "Live"]
    not_live = ["Long Live Heavy Metal", "LIVE.LOVE.A$AP", "Live Fast Diarrhea", "Live Forever", "Livin' on a Prayer",
                "Alive", "Love Songs for Your Dad", "Oliver's Army"]
    assert [t for t in live if not music.is_live(t)] == []
    assert [t for t in not_live if music.is_live(t)] == []


def test_follow_and_download_all_skip_live(env, monkeypatch):
    _roots(env)
    albums = ALBUMS + [{"deezer_id": 110, "title": "Live at the Liverpool Academy", "record_type": "album",
                        "release_date": "2007-01-01", "explicit": False, "tracks": 9}]
    _fake(monkeypatch, albums)
    st = asyncio.run(music.add_artist(10, "all"))
    assert {a["deezer_id"]: a for a in st["albums"]}[110]["state"] == ""


# ------------------------------------------------------------- single songs --
SONG_ALBUM = {"deezer_id": 201, "title": "Tired of Hanging Around", "record_type": "album", "release_date": "2006-04-17",
              "explicit": False, "tracks": 3, "artist_id": 10, "artist": "The Zutons", "cover": None,
              "track_list": [{"id": 901, "n": 1, "disc": 1, "title": "Valerie"}, {"id": 902, "n": 1, "disc": 2, "title": "Why Won't You Give Me Your Love?"},
                             {"id": 903, "n": 2, "disc": 2, "title": "Hello Conscience"}]}


def _fake_songs(monkeypatch, env, fail=None):
    flac, _ = _roots(env)
    db.save_settings({"deezer_arl": "secret-arl"})
    monkeypatch.setattr(deemix, "available", lambda: None)

    async def track(tid):
        t = next(x for x in SONG_ALBUM["track_list"] if x["id"] == tid)
        return {"deezer_id": tid, "title": t["title"], "artist": "The Zutons", "artist_id": 10, "album": SONG_ALBUM["title"],
                "album_id": 201, "duration": 200, "cover": None, "explicit": False}

    async def album(aid):
        return json.loads(json.dumps(SONG_ALBUM))

    async def artist(_id):
        return dict(ART)
    calls = []

    async def fake_download(url, dest, quality, on_progress, key="", artist_folder=True, song=False):
        calls.append((url, dest, song))
        if fail:
            return [fail]
        os.makedirs(dest, exist_ok=True)
        if song:  # deemix's own name, straight into the staging folder
            open(os.path.join(dest, "01- Why Won't You Give Me Your Love .flac"), "wb").close()
            open(os.path.join(dest, "cover.jpg"), "wb").close()
        else:
            d = os.path.join(dest, *(["The Zutons"] if artist_folder else []), "Tired of Hanging Around")
            os.makedirs(d, exist_ok=True)
            for i, t in enumerate(SONG_ALBUM["track_list"], 1):
                open(os.path.join(d, f"0{i}- {t['title'].replace('?', ' ')}.flac"), "wb").close()
        on_progress(100)
        return []
    monkeypatch.setattr(deezer, "track", track)
    monkeypatch.setattr(deezer, "album", album)
    monkeypatch.setattr(deezer, "artist", artist)
    monkeypatch.setattr(deezer, "artist_albums", lambda _id: asyncio.sleep(0, [SONG_ALBUM]))
    monkeypatch.setattr(deemix, "download", fake_download)
    return flac, calls


def _drain():
    async def run():
        await music.process()
        if music._task:
            await music._task
    asyncio.run(run())


def test_song_goes_into_its_album_folder_numbered_straight_through(env, monkeypatch):
    flac, calls = _fake_songs(monkeypatch, env)
    r = asyncio.run(music.add_song(902))
    assert r["state"] == "queued"
    assert asyncio.run(music.add_song(902))["state"] == "queued"  # asking twice doesn't queue it twice
    assert db.one("SELECT COUNT(*) c FROM downloads WHERE music_track_id=902")["c"] == 1
    _drain()
    assert calls[0][0] == "https://www.deezer.com/track/902" and calls[0][2] is True
    folder = flac / "Z" / "The Zutons" / "Tired of Hanging Around"
    assert sorted(os.listdir(folder)) == ["02- Why Won't You Give Me Your Love.flac", "cover.jpg"]  # disc 2 track 1 = 02
    dl = db.one("SELECT * FROM downloads")
    assert dl["status"] == "imported" and dl["dest_dir"] == str(folder) and dl["message"] == "Track 2 of Tired of Hanging Around"
    assert not os.path.exists(os.path.join(deemix.config_dir(), "songs", str(dl["id"])))  # staging folder gone
    assert asyncio.run(music.add_song(902))["state"] == "have"
    # one song isn't the album: it still shows as not in the library and can be downloaded whole
    assert music.annotate([{"deezer_id": 201, "title": SONG_ALBUM["title"], "artist": "The Zutons"}])[0]["state"] == ""
    st = asyncio.run(music.add_album(201))
    assert st["state"] == "wanted"


def test_lone_song_gets_the_album_cover(env, monkeypatch):
    flac, _ = _fake_songs(monkeypatch, env)
    orig = deemix.download

    async def no_art(url, dest, *a, **k):  # like the real deemix: a lone track comes with no cover.jpg
        errs = await orig(url, dest, *a, **k)
        if os.path.exists(os.path.join(dest, "cover.jpg")):
            os.remove(os.path.join(dest, "cover.jpg"))
        return errs
    monkeypatch.setattr(deemix, "download", no_art)
    monkeypatch.setitem(SONG_ALBUM, "cover_big", "https://cdn/cover.jpg")
    got = []

    async def save(url, path):
        got.append(url)
        open(path, "wb").close()
    monkeypatch.setattr(music, "_save_cover", save)
    asyncio.run(music.add_song(901))
    _drain()
    assert got == ["https://cdn/cover.jpg"]
    assert "cover.jpg" in os.listdir(flac / "Z" / "The Zutons" / "Tired of Hanging Around")


def test_whole_album_after_a_song_replaces_it(env, monkeypatch):
    flac, calls = _fake_songs(monkeypatch, env)
    asyncio.run(music.add_song(902))
    _drain()
    asyncio.run(music.add_album(201))
    _drain()
    folder = flac / "Z" / "The Zutons" / "Tired of Hanging Around"
    assert sorted(os.listdir(folder)) == ["01- Valerie.flac", "02- Why Won't You Give Me Your Love.flac", "03- Hello Conscience.flac"]
    assert db.one("SELECT folder FROM music_albums WHERE deezer_id=201")["folder"] == str(folder)
    assert not [d for d in os.listdir(os.path.join(deemix.config_dir(), "songs")) if d.startswith("hold-")]


def test_failed_album_puts_the_songs_back(env, monkeypatch):
    flac, calls = _fake_songs(monkeypatch, env)
    asyncio.run(music.add_song(902))
    _drain()
    monkeypatch.setattr(deemix, "download", lambda *a, **k: asyncio.sleep(0, ["The Zutons - x :: ECONNRESET"]))
    asyncio.run(music.add_album(201))
    _drain()
    folder = flac / "Z" / "The Zutons" / "Tired of Hanging Around"
    assert sorted(os.listdir(folder)) == ["02- Why Won't You Give Me Your Love.flac", "cover.jpg"]


def test_song_not_in_flac(env, monkeypatch):
    _fake_songs(monkeypatch, env, fail="The Zutons - Valerie :: Track not found at desired bitrate.")
    asyncio.run(music.add_song(901))
    _drain()
    dl = db.one("SELECT * FROM downloads")
    assert dl["status"] == "failed" and dl["message"] == "Not in FLAC on Deezer"
    music.retry_song(dl["id"])
    assert db.one("SELECT status FROM downloads")["status"] == "queued"


def test_song_already_in_existing_album_folder(env, monkeypatch):
    flac, _ = _fake_songs(monkeypatch, env)
    have = flac / "Z" / "The Zutons" / "Tired of Hanging Around"
    have.mkdir(parents=True)
    (have / "01- Valerie.flac").write_bytes(b"x")
    music.forget_index()
    assert asyncio.run(music.add_song(901))["state"] == "have"
    asyncio.run(music.add_song(903))
    _drain()
    assert sorted(os.listdir(have)) == ["01- Valerie.flac", "03- Hello Conscience.flac", "cover.jpg"]
    assert music.songs_in(str(have)) == {music.norm("Valerie"), music.norm("Hello Conscience")}


def test_song_rows_arent_nzbget_downloads(env, monkeypatch):
    from app import importer, search
    from app.services import nzbget
    db.insert("downloads", {"kind": "music", "music_track_id": 5, "release_title": "x", "status": "queued", "size": 10 ** 12})
    asked = []

    async def call(method, *params):
        asked.append(method)
        return []
    monkeypatch.setattr(nzbget, "call", call)
    asyncio.run(importer.process_downloads())
    assert "listgroups" not in asked and search._queued_bytes() == 0


def test_song_api(client, env, monkeypatch):
    flac, _ = _fake_songs(monkeypatch, env)

    async def search_tracks(term, limit=25):
        return [{"deezer_id": 901, "title": "Valerie", "artist": "The Zutons", "artist_id": 10, "album": SONG_ALBUM["title"],
                 "album_id": 201, "duration": 200, "cover": None, "explicit": False}]
    monkeypatch.setattr(deezer, "search_artists", lambda term, limit=12: asyncio.sleep(0, []))
    monkeypatch.setattr(deezer, "search_albums", lambda term, limit=24: asyncio.sleep(0, []))
    monkeypatch.setattr(deezer, "search_tracks", search_tracks)
    monkeypatch.setattr(music, "process", lambda: asyncio.sleep(0))  # don't start deemix from the request
    assert client.get("/api/music/search", params={"term": "valerie"}).json()["songs"][0]["state"] == ""
    r = client.post("/api/music/songs", json={"deezer_id": 901})
    assert r.status_code == 200 and r.json()["state"] == "queued"
    assert client.get("/api/music/search", params={"term": "valerie"}).json()["songs"][0]["state"] == "queued"
    tl = client.get("/api/music/album/201").json()["track_list"]
    assert [t["state"] for t in tl] == ["queued", "", ""] and tl[0]["id"] == 901
    q = client.get("/api/queue").json()
    assert q[0]["music_track_id"] == 901 and q[0]["status"] == "queued"
    assert client.delete(f"/api/queue/{q[0]['id']}").status_code == 200
    assert db.one("SELECT status FROM downloads")["status"] == "removed"
    have = flac / "Z" / "The Zutons" / "Tired of Hanging Around"
    have.mkdir(parents=True)
    (have / "01- Valerie.flac").write_bytes(b"x")
    music.forget_index()
    tl = client.get("/api/music/album/201").json()["track_list"]
    assert [t["state"] for t in tl] == ["have", "", ""]


def test_remove_albums_of_another_band(env, monkeypatch):
    """Deezer mixes same-name artists: removed albums are never wanted again, their files can go, a new release in
    the removed albums' genre isn't grabbed by Follow."""
    flac, _ = _roots(env)
    albums = [{**a, "genre_id": 152} for a in ALBUMS[1:4]] + \
             [{"deezer_id": 120, "title": "Gospel Hour", "record_type": "album", "release_date": "1999-01-01",
               "explicit": False, "tracks": 2, "genre_id": 7}]
    other = flac / "Z" / "The Zutons" / "Gospel Hour"  # the other band's album, already downloaded
    other.mkdir(parents=True)
    (other / "01- Amen.flac").write_bytes(b"x")
    music.forget_index()
    _fake(monkeypatch, albums)
    st = asyncio.run(music.add_artist(10, "new"))
    aid = {a["deezer_id"]: a["album_id"] for a in st["albums"]}
    assert {a["deezer_id"]: a["state"] for a in st["albums"]}[120] == "have"

    r = asyncio.run(music.remove_albums([aid[120]], delete_files=True))
    assert r == {"removed": 1, "deleted": 1, "kept": []}
    assert not other.exists() and (flac / "Z").exists()  # artist folder emptied → gone, letter folder kept
    st = music.artist_state(1)
    assert 120 not in {a["deezer_id"] for a in st["albums"]} and st["removed"][0]["deezer_id"] == 120
    assert music.want_missing(1) == 1  # the Zutons' own missing album; Gospel Hour isn't wanted again
    assert music.next_album()["deezer_id"] != 120
    assert music.artists()[0]["have"] == 1

    # Follow: a new Zutons-genre album is grabbed, a new album in the removed one's genre is not
    _fake(monkeypatch, albums + [
        {"deezer_id": 130, "title": "Psalms", "record_type": "album", "release_date": "2001-01-01", "explicit": False, "tracks": 2, "genre_id": 7},
        {"deezer_id": 131, "title": "The Big Decider", "record_type": "album", "release_date": "2008-01-01", "explicit": False, "tracks": 2, "genre_id": 152}])
    assert asyncio.run(music.refresh_artist(1)) == ["The Big Decider"]

    # downloading a removed album by hand brings it back
    st = asyncio.run(music.add_album(120))
    assert st["state"] == "wanted"


def test_album_folder_delete_is_guarded(env):
    flac, _ = _roots(env)
    (flac / "Z" / "The Zutons" / "X").mkdir(parents=True)
    assert not music._album_dir_ok(str(flac)) and not music._album_dir_ok(str(flac / "Z"))
    assert not music._album_dir_ok(str(flac / "Z" / "The Zutons"))  # the artist folder
    assert not music._album_dir_ok(str(env["tmp"]))
    assert music._album_dir_ok(str(flac / "Z" / "The Zutons" / "X"))
    assert not music.delete_album_files(str(flac / "Z" / "The Zutons")) and (flac / "Z" / "The Zutons").exists()


def test_remove_keeps_folder_shared_with_kept_album(env, monkeypatch):
    flac, _ = _roots(env)
    own = flac / "Z" / "The Zutons" / "Greatest Hits"
    own.mkdir(parents=True)
    (own / "01- Valerie.flac").write_bytes(b"x")
    music.forget_index()
    _fake(monkeypatch, [{"deezer_id": 140, "title": "Greatest Hits", "record_type": "album", "release_date": "2010-01-01", "explicit": False, "tracks": 1},
                        {"deezer_id": 141, "title": "Greatest Hits", "record_type": "album", "release_date": "1990-01-01", "explicit": False, "tracks": 1}])
    st = asyncio.run(music.add_artist(10, "none"))
    other = next(a for a in st["albums"] if a["deezer_id"] == 141)
    r = asyncio.run(music.remove_albums([other["album_id"]], delete_files=True))
    assert r["deleted"] == 0 and r["kept"] == [str(own)] and own.exists()


def test_same_title_albums_of_two_bands(env, monkeypatch):
    """Fuckface's "Fuckface" (2013, 16 songs) and the other Fuckface's "Fuckface" (1997, none in FLAC) share a folder:
    the 1997 one must not count the 2013 songs as its own, and removing the 2013 one deletes them."""
    flac, _ = _roots(env)
    songs = {150: ["Transmuter", "Blood River", "Why Don'tcha Do Me Right?"], 151: ["One to Zero", "Non-Entity"]}
    albums = [{"deezer_id": 150, "title": "Fuckface", "record_type": "album", "release_date": "2013-02-17", "explicit": False, "tracks": 3},
              {"deezer_id": 151, "title": "Fuckface", "record_type": "album", "release_date": "1997-03-24", "explicit": False, "tracks": 2}]
    _fake(monkeypatch, albums)

    async def album(aid):
        a = next(x for x in albums if x["deezer_id"] == aid)
        return {**a, "artist_id": 10, "artist": "The Zutons", "cover": None,
                "track_list": [{"id": i, "n": i, "title": t} for i, t in enumerate(songs[aid], 1)]}
    monkeypatch.setattr(deezer, "album", album)
    st = asyncio.run(music.add_artist(10, "none"))
    aid = {a["deezer_id"]: a["album_id"] for a in st["albums"]}
    folder = flac / "Z" / "The Zutons" / "Fuckface"
    folder.mkdir(parents=True)
    for i, t in enumerate(["Transmuter", "Blood River", "Why Don'tcha Do Me Right"], 1):
        (folder / f"{i:02d}- {t}.flac").write_bytes(b"x")
    (folder / "cover.jpg").write_bytes(b"x")
    db.update("music_albums", aid[150], {"folder": str(folder)})

    async def dl(url, dest, quality, progress, key=None, artist_folder=True):  # nothing at this quality
        return ["One to Zero :: Track not found at desired bitrate and no alternative found!", "Non-Entity :: Track not found at desired bitrate and no alternative found!"]
    monkeypatch.setattr(deemix, "download", dl)
    a = db.one("SELECT a.*, ar.name artist FROM music_albums a JOIN music_artists ar ON ar.id=a.artist_id WHERE a.id=?", (aid[151],))
    dl_id = db.insert("downloads", {"kind": "music", "music_album_id": aid[151], "release_title": "x", "status": "downloading"})
    monkeypatch.setattr(music, "only_songs", lambda f: False)
    asyncio.run(music._run_album(dl_id, a, "flac", str(flac / "Z"), str(flac / "Z" / "The Zutons"), lambda p: None))
    row = db.one("SELECT * FROM music_albums WHERE id=?", (aid[151],))
    assert row["folder"] is None and row["message"] == "Not in FLAC on Deezer"  # not "downloaded" off the 2013 songs

    db.update("music_albums", aid[151], {"folder": str(folder)})  # as an older Omniarr linked it
    r = asyncio.run(music.remove_albums([aid[150]], delete_files=True))
    assert r["deleted"] == 1 and not folder.exists()
    assert db.one("SELECT folder FROM music_albums WHERE id=?", (aid[151],))["folder"] is None


def test_mp3_320_fallback_fills_the_gaps(env, monkeypatch):
    """Setting music_mp3_fallback: tracks with no FLAC come down in a second pass as MP3 320 (never 128)."""
    flac, _ = _roots(env)
    _fake(monkeypatch, ALBUMS)
    db.save_settings({"deezer_arl": "secret-arl", "music_mp3_fallback": True})
    monkeypatch.setattr(deemix, "available", lambda: None)
    calls = []

    async def fake_download(url, dest, quality, on_progress, key="", artist_folder=True):
        calls.append(quality)
        d = os.path.join(dest, "The Zutons", "Tired of Hanging Around (Deluxe)")
        os.makedirs(d, exist_ok=True)
        if quality == "flac":
            for i in (1, 2):
                open(os.path.join(d, f"0{i}- Track.flac"), "wb").close()
            return ["The Zutons - Track 3 :: Track not found at desired bitrate and no alternative found!"]
        open(os.path.join(d, "03- Track.mp3"), "wb").close()
        return []
    monkeypatch.setattr(deemix, "download", fake_download)
    asyncio.run(music.add_album(102))

    async def run():
        await music.process()
        await music._task
    asyncio.run(run())
    a = db.one("SELECT * FROM music_albums WHERE deezer_id=102")
    assert calls == ["flac", "320"]
    assert a["folder"] and a["message"] == "1 track in MP3 320 (no FLAC on Deezer)"
    assert db.one("SELECT status FROM downloads")["status"] == "imported"
    assert deemix.settings_for("flac")["overwriteFile"] == "e" and not deemix.settings_for("flac")["fallbackBitrate"]


def test_mp3_fallback_off_and_turning_it_on_retries(env, monkeypatch):
    _roots(env)
    _fake(monkeypatch, ALBUMS)
    a, _dl = _run_album(monkeypatch, 2, ["The Zutons - Track 3 :: Track not found at desired bitrate and no alternative found!"])
    assert a["message"] == "1 track not in FLAC on Deezer"  # off: FLAC only, as before
    asyncio.run(music.add_album(104, download=False))
    db.update("music_albums", db.one("SELECT id FROM music_albums WHERE deezer_id=104")["id"],
              {"message": "Not in FLAC on Deezer", "wanted": 0, "folder": None})
    assert music.fill_with_mp3() == 2
    assert music.next_album() is not None


def test_download_all_missing_without_following(env, monkeypatch):
    _roots(env)
    _fake(monkeypatch, ALBUMS)
    st = asyncio.run(music.add_artist(10, "missing"))
    assert not st["artist"]["monitored"]
    assert {a["deezer_id"] for a in st["albums"] if a["state"] == "wanted"} == {101, 102}


def _genre(path):
    from mutagen.flac import FLAC
    return FLAC(str(path)).get("genre")


def test_genre_for_band_and_album(env, monkeypatch):
    """Deezer tags rock & roll as Alternative: a genre picked for the band retags its albums in the library and goes
    on new downloads; an album's own genre wins; a folder shared by two same-title albums only gets its own songs."""
    flac, _ = _roots(env)
    _fake(monkeypatch, ALBUMS + [{"deezer_id": 106, "title": "You Can Do Anything", "record_type": "album", "release_date": "2008-05-05", "explicit": False, "tracks": 2}])
    owned = flac / "Z" / "The Zutons" / "Tired of Hanging Around"
    owned.mkdir(parents=True)
    for n in ("01- Why Won't You Give Me Your Love", "02- Valerie"):
        _flac(owned / f"{n}.flac", 100, 10_000_000)
    from mutagen.flac import FLAC
    t = FLAC(str(owned / "02- Valerie.flac")); t["genre"] = "Alternative"; t.save()
    music.forget_index()
    r = asyncio.run(music.set_artist_genre(10, "Rock & Roll"))  # not in Omniarr yet: added, owned albums found
    assert r == {"genre": "Rock & Roll", "albums": 1, "tagged": 2}
    assert _genre(owned / "02- Valerie.flac") == ["Rock & Roll"] and _genre(owned / "01- Why Won't You Give Me Your Love.flac") == ["Rock & Roll"]
    assert asyncio.run(music.set_artist_genre(10, "Rock & Roll"))["tagged"] == 0  # already tagged: files left alone

    r = asyncio.run(music.set_album_genre(103, "Punk Rock"))  # the album's own wins
    assert r["uses"] == "Punk Rock" and r["tagged"] == 2 and _genre(owned / "02- Valerie.flac") == ["Punk Rock"]
    asyncio.run(music.set_artist_genre(10, "Garage Rock"))  # the band's genre skips albums with their own
    assert _genre(owned / "02- Valerie.flac") == ["Punk Rock"]
    assert music.genres()[:3] == ["Garage Rock", "Punk Rock", "Rock & Roll"]  # picked ones first

    # a new download gets the band's genre
    db.save_settings({"deezer_arl": "secret-arl"})
    monkeypatch.setattr(deemix, "available", lambda: None)

    async def fake_download(url, dest, quality, on_progress, key="", artist_folder=True):
        d = os.path.join(dest, *(["The Zutons"] if artist_folder else []), "You Can Do Anything")
        os.makedirs(d, exist_ok=True)
        for i in (1, 2):
            _flac(os.path.join(d, f"0{i}- Track {i}.flac"), 100, 10_000_000)
        return []
    monkeypatch.setattr(deemix, "download", fake_download)
    asyncio.run(music.add_album(106))
    _drain()
    row = db.one("SELECT * FROM music_albums WHERE deezer_id=106")
    assert row["folder"]
    assert _genre(os.path.join(row["folder"], "01- Track 1.flac")) == ["Garage Rock"]

    # clearing the album's genre falls back to the band's
    r = asyncio.run(music.set_album_genre(103, ""))
    assert r["genre"] is None and r["uses"] == "Garage Rock" and _genre(owned / "02- Valerie.flac") == ["Garage Rock"]


def test_genre_only_tags_own_songs_in_shared_folder(env, monkeypatch, tmp_path):
    folder = tmp_path / "Fuckface"
    folder.mkdir()
    for n in ("01- Transmuter", "02- One to Zero"):
        _flac(folder / f"{n}.flac", 100, 10_000_000)
    assert music.write_genre(str(folder), "Punk Rock", {"onetozero"}) == 1
    assert _genre(folder / "02- One to Zero.flac") == ["Punk Rock"] and not _genre(folder / "01- Transmuter.flac")
    assert music.write_genre(str(folder / "nope"), "Punk Rock") == 0


def test_genre_api(client, env, monkeypatch):
    _roots(env)
    _fake(monkeypatch, ALBUMS)
    r = client.put("/api/music/artist/10/genre", json={"genre": "  Punk   Rock "})
    assert r.status_code == 200 and r.json()["genre"] == "Punk Rock"
    r = client.put("/api/music/album/104/genre", json={"genre": "Rock & Roll"})
    assert r.status_code == 200 and r.json()["uses"] == "Rock & Roll"
    assert db.one("SELECT genre FROM music_albums WHERE deezer_id=104")["genre"] == "Rock & Roll"


def test_genre_by_folder(client, env):
    flac, _ = _roots(env)
    art = flac / "Q" / "The Queers"
    for alb, songs in (("Grow Up", ["01- Love Love Love", "02- Junk Freak"]), ("Move Back Home", ["01- Ursula Finally Has Tits"])):
        (art / alb).mkdir(parents=True)
        for n in songs:
            _flac(art / alb / f"{n}.flac", 100, 10_000_000)
    r = client.put("/api/music/folder/genre", json={"path": str(art / "Grow Up"), "genre": "Pop Punk"})
    assert r.status_code == 200 and r.json() == {"kind": "album", "genre": "Pop Punk", "albums": 1, "tagged": 2}
    r = client.put("/api/music/folder/genre", json={"path": str(art), "genre": "Punk Rock"}).json()
    assert r["kind"] == "artist" and r["tagged"] == 3 and _genre(art / "Grow Up" / "02- Junk Freak.flac") == ["Punk Rock"]
    for bad in (str(flac), str(flac / "Q"), "/etc", str(art / "nope")):  # never a whole library / letter / outside
        assert client.put("/api/music/folder/genre", json={"path": bad, "genre": "x"}).status_code == 400
