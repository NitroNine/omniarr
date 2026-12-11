"""Music: artists and albums from Deezer, downloaded by the built-in deemix (services/deemix.py) into the music folder
as <root>/<Letter>/<Artist>/<Album>/NN- Title.flac (the owner's layout: a letter folder per artist, "The" ignored,
"#" for anything not A-Z).

- Following an artist (`monitored`) grabs every new album / EP it releases (types in setting `music_types`).
  Adding an artist can also want its whole back catalogue ("all") or nothing ("none").
- Albums already in the music folder, or in a sibling format folder (FLAC next to Compressed, MP3...), count as owned.
- One album downloads at a time; a download row (kind 'music') shows it in Activity. An album that didn't fully come
  down is tried again 6 hours later (deemix skips the tracks it already has)."""
from __future__ import annotations

import asyncio
import os
import re
import shutil
import time

from . import db
from .services import deemix, deezer

ROOT_GUESSES = ["/music", "/data/music/FLAC", "/data/media/music/FLAC", "/data/music", "/data/media/music", "/data/Music"]
_FORMAT_DIR = re.compile(r"^(flac|lossless|hi-?res|compressed|lossy|mp3|opus|aac|m4a|ogg|vorbis)$", re.I)
AUDIO = (".flac", ".mp3", ".m4a", ".opus", ".ogg", ".aac", ".wav", ".alac", ".wma")
RETRY_HOURS = 6
REFRESH_HOURS = 12
TYPES = ("album", "ep", "single", "compile")


def root() -> str:
    r = (db.setting("root_music") or "").strip()
    if r:
        return r.rstrip("/")
    return next((g for g in ROOT_GUESSES if os.path.isdir(g)), ROOT_GUESSES[0])


def mp3_fallback(quality: str) -> bool:
    """Setting `music_mp3_fallback` (2026-12-10, the owner): tracks Deezer has no FLAC of come down as MP3 320 instead of
    being skipped (only 320: never 128). Off by default: the library stays FLAC-only."""
    return quality == "flac" and bool(db.setting("music_mp3_fallback"))


def fill_with_mp3() -> int:
    """The setting was just turned on: try again the albums that were short of FLAC tracks. Albums with no FLAC at all
    are wanted again; complete-but-short ones are re-run too (deemix only fetches the missing tracks). Returns how many."""
    rows = db.q("SELECT id, folder FROM music_albums WHERE NOT IFNULL(ignored, 0) AND ("
                "(folder IS NULL AND message = 'Not in FLAC on Deezer') OR "
                "(folder IS NOT NULL AND message LIKE '%not in FLAC on Deezer%'))")
    for r in rows:
        db.update("music_albums", r["id"], {"wanted": 1, "folder": None, "last_try": None, "message": None})
    return len(rows)


def wanted_types() -> set[str]:
    return {t.strip().lower() for t in (db.setting("music_types") or "album,ep").split(",") if t.strip()}


def letter(artist: str) -> str:
    name = re.sub(r"^the\s+", "", (artist or "").strip(), flags=re.I)
    first = next((c for c in name if c.isalnum()), "#")
    first = first.upper()
    return first if "A" <= first <= "Z" else "#"


def norm(s: str) -> str:
    s = (s or "").lower().replace("&", "and").replace("․", ".")
    s = re.sub(r"^the\s+|,\s*the$", "", s.strip())
    return re.sub(r"[\W_]+", "", s)


def base(s: str) -> str:
    """An album title without its edition: 'Album (Deluxe Edition)' / 'Album - 20th Anniversary Edition' → album."""
    s = re.sub(r"\s*[(\[][^)\]]*[)\]]", "", s or "")
    s = re.sub(r"\s+-\s+.*$", "", s)
    return norm(s) or norm(s or "")


# ------------------------------------------------------------- the folder --
_index: dict = {"at": 0.0, "key": None, "artists": {}}


def library_folders() -> list[str]:
    """The music folder, plus sibling format folders (e.g. root …/music/FLAC → also …/music/Compressed)."""
    r = root()
    out = [r]
    parent = os.path.dirname(r)
    if _FORMAT_DIR.match(os.path.basename(r)) and os.path.isdir(parent):
        out += sorted(os.path.join(parent, d) for d in os.listdir(parent)
                      if d != os.path.basename(r) and _FORMAT_DIR.match(d) and os.path.isdir(os.path.join(parent, d)))
    return out


def _scan() -> dict[str, list[tuple[str, str]]]:
    artists: dict[str, list[tuple[str, str]]] = {}

    def add_artist(path: str, name: str):
        try:
            albums = [(d, os.path.join(path, d)) for d in os.listdir(path) if os.path.isdir(os.path.join(path, d))]
        except OSError:
            return
        artists.setdefault(norm(name), []).extend(albums)
    for top in library_folders():
        try:
            entries = [e for e in os.listdir(top) if os.path.isdir(os.path.join(top, e))]
        except OSError:
            continue
        for e in entries:
            p = os.path.join(top, e)
            if len(e) == 1 or e in ("#", "0-9"):  # a letter folder
                try:
                    for a in os.listdir(p):
                        if os.path.isdir(os.path.join(p, a)):
                            add_artist(os.path.join(p, a), a)
                except OSError:
                    pass
            else:
                add_artist(p, e)
    return artists


def index(fresh: bool = False) -> dict[str, list[tuple[str, str]]]:
    key = tuple(library_folders())
    if fresh or _index["key"] != key or time.time() - _index["at"] > 600:
        _index.update(at=time.time(), key=key, artists=_scan())
    return _index["artists"]


def forget_index() -> None:
    _index["at"] = 0.0


def find_album(artist: str, title: str, fresh: bool = False) -> str | None:
    """The folder of an album already in the music folders, matched by artist and title (edition ignored)."""
    albums = index(fresh).get(norm(artist)) or []
    n, b = norm(title), base(title)
    for name, path in albums:
        if norm(name) == n:
            return path
    for name, path in albums:
        if b and base(name) == b:
            return path
    return None


def artist_dir(artist: str) -> str | None:
    """The artist's existing folder in the music folder (root/Letter/Artist or root/Artist), matched loosely
    ("The", case, punctuation), so a new album goes next to the ones already there even if the spelling differs."""
    r, n = root(), norm(artist)
    if not n:
        return None
    for top in (os.path.join(r, letter(artist)), r):
        try:
            names = os.listdir(top)
        except OSError:
            continue
        for e in sorted(names):
            p = os.path.join(top, e)
            if len(e) > 1 and e != "0-9" and norm(e) == n and os.path.isdir(p):
                return p
    return None


def tidy_names(folder: str) -> None:
    """Track names like the rest of the library: "NN- Title", underscores as spaces, no double or trailing spaces
    (deemix puts a space where a title has a character a file name can't hold, e.g. "Where's My Legs?").
    Only once an album is complete: deemix skips files by its own names, so renaming earlier would fetch them again."""
    for d, _sub, files in os.walk(folder):
        for f in files:
            stem, ext = os.path.splitext(f)
            if ext.lower() not in AUDIO and ext.lower() != ".lrc":
                continue
            new = re.sub(r"\s+", " ", stem.replace("_", " ")).strip()
            if new and new + ext != f and not os.path.exists(os.path.join(d, new + ext)):
                os.rename(os.path.join(d, f), os.path.join(d, new + ext))


CD_DIR = re.compile(r"^(?:cd|disc|disk)\s*(\d+)$", re.I)
_LEAD = re.compile(r"^(\d{1,3})\s*[-.]?\s*(.*)$")


def _retag(path: str, track: int | None) -> None:
    """Set the track number (when given) and drop the disc number/total. Best effort: a file mutagen can't read is
    left as it is."""
    try:
        import mutagen
        t = mutagen.File(path, easy=True)
        if t is None:
            return
        if t.tags is None:
            t.add_tags()
        if track is not None:
            t["tracknumber"] = str(track)
        for k in ("discnumber", "disctotal", "totaldiscs"):
            if k in t:
                del t[k]
        t.save()
    except Exception:  # noqa: BLE001
        pass


def _disc_track(path: str) -> tuple[int, int]:
    try:
        import mutagen
        t = mutagen.File(path, easy=True) or {}
        num = lambda k: int(str((t.get(k) or ["0"])[0]).split("/")[0] or 0)  # noqa: E731
        return num("discnumber"), num("tracknumber")
    except Exception:  # noqa: BLE001
        return 0, 0


def flatten_discs(folder: str) -> list[tuple[str, str]]:
    """One folder and one continuous track list for a multi-disc album (the owner, 2026-11-27): CD1/01- A … CD2/01- X
    become 01- A … 13- X in the album folder, track number tags renumbered the same way, disc tags removed.
    Works from CD folders, or from disc tags when every disc is in one folder. Returns the (old, new) moves."""
    subs = []
    try:
        for e in os.listdir(folder):
            m = CD_DIR.match(e)
            if m and os.path.isdir(os.path.join(folder, e)):
                subs.append((int(m.group(1)), os.path.join(folder, e)))
    except OSError:
        return []
    items = []  # (disc, track, path)
    if subs:
        for disc, d in sorted(subs):
            for f in os.listdir(d):
                if f.lower().endswith(AUDIO):
                    m = _LEAD.match(os.path.splitext(f)[0])
                    items.append((disc, int(m.group(1)) if m and m.group(2) else _disc_track(os.path.join(d, f))[1],
                                  os.path.join(d, f)))
    else:
        files = [os.path.join(folder, f) for f in os.listdir(folder) if f.lower().endswith(AUDIO)]
        tagged = [(*_disc_track(p), p) for p in files]
        if len({dt[0] for dt in tagged if dt[0]}) < 2:
            return []
        items = tagged
    items.sort(key=lambda x: (x[0], x[1], os.path.basename(x[2]).lower()))
    plan = []
    for n, (_disc, _track, src) in enumerate(items, 1):
        stem, ext = os.path.splitext(os.path.basename(src))
        m = _LEAD.match(stem)
        title = m.group(2) if m and m.group(2) else stem
        plan.append((src, os.path.join(folder, f"{n:02d}- {title}{ext}"), n))
    srcs = {p[0] for p in plan}
    if any(os.path.exists(new) and new not in srcs for _src, new, _n in plan):
        return []  # a name is taken by something else: leave the album alone
    moves = []
    staged = []
    for i, (src, new, n) in enumerate(plan):  # two steps, so a new name can't clash with a file not moved yet
        tmp = os.path.join(folder, f".flatten-{i}{os.path.splitext(src)[1]}")
        os.rename(src, tmp)
        staged.append((src, tmp, new, n))
    for src, tmp, new, n in staged:
        os.rename(tmp, new)
        _retag(new, n)
        if src != new:
            moves.append((src, new))
        lrc = os.path.splitext(src)[0] + ".lrc"
        if os.path.exists(lrc):
            os.rename(lrc, os.path.splitext(new)[0] + ".lrc")
    for _disc, d in subs:  # cover art etc. moves up; the CD folder goes once it's empty
        for f in os.listdir(d):
            src, dst = os.path.join(d, f), os.path.join(folder, f)
            if not os.path.exists(dst):
                os.rename(src, dst)
            elif os.path.isfile(src) and f.lower().endswith((".jpg", ".jpeg", ".png")):
                os.remove(src)  # the same cover again
        try:
            os.rmdir(d)
        except OSError:
            pass
    return moves


def strip_discs(folder: str) -> None:
    """Remove disc number tags from every track of a (single-disc) album."""
    for d, _sub, files in os.walk(folder):
        for f in files:
            if f.lower().endswith(AUDIO):
                _retag(os.path.join(d, f), None)


def _tidy(folder: str, done: bool) -> None:
    """After a download: drop deemix's errors.txt once the album is complete; remove the album folder again when a
    try brought down no audio at all (only errors.txt / cover art), so the library has no empty albums."""
    try:
        if done:
            p = os.path.join(folder, "errors.txt")
            if os.path.isfile(p):
                os.remove(p)
            tidy_names(folder)
            if not flatten_discs(folder):
                strip_discs(folder)
        elif not count_audio(folder):
            shutil.rmtree(folder, ignore_errors=True)
    except OSError:
        pass


def count_ext(folder: str, ext: str) -> int:
    return sum(1 for _d, _s, fs in os.walk(folder) for f in fs if f.lower().endswith(ext)) if folder else 0


def count_audio(folder: str) -> int:
    n = 0
    for _dir, _sub, files in os.walk(folder):
        n += sum(1 for f in files if f.lower().endswith(AUDIO))
    return n


MIN_FLAC_BPS = 160_000  # real FLAC never gets this low; a file that does was cut off mid-download


def flac_cut_off(path: str) -> bool:
    """A FLAC whose size is far too small for the length its header promises and that ends on one of Deezer's 2048-byte
    blocks: deemix was stopped while writing it (Omniarr restarted, download cancelled). Its header and tags are there,
    so it looks fine but plays only part of the track."""
    try:
        with open(path, "rb") as f:
            if f.read(4) != b"fLaC":
                return False
            head = f.read(4)
            if len(head) < 4 or head[0] & 0x7F != 0:  # STREAMINFO is always the first block
                return False
            info = f.read(18)
        rate = int.from_bytes(info[10:13], "big") >> 4
        samples = int.from_bytes(info[13:18], "big") & 0xFFFFFFFFF
        if not rate or not samples:
            return False
        size = os.path.getsize(path)
        # Deezer streams in 2048-byte blocks, so a cut-off file ends on a block; a finished (tagged) file almost never
        # does. Both checks together keep tracks that are mostly silence (hidden tracks) from counting as cut off.
        return size % 2048 == 0 and size * 8 / (samples / rate) < MIN_FLAC_BPS
    except OSError:
        return False


def remove_cut_off(folder: str) -> list[str]:
    """Delete cut-off FLACs in an album folder so the next deemix run fetches them again (it skips existing files)."""
    gone = []
    for d, _sub, files in os.walk(folder):
        for f in files:
            p = os.path.join(d, f)
            if f.lower().endswith(".flac") and flac_cut_off(p):
                try:
                    os.remove(p)
                    gone.append(f)
                except OSError:
                    pass
    return gone


# ------------------------------------------------------------- the database --
def _artist_row(deezer_id: int) -> dict | None:
    return db.one("SELECT * FROM music_artists WHERE deezer_id=?", (deezer_id,))


def only_songs(folder: str | None) -> bool:
    """True when every track in the folder was downloaded as a single song: the album itself isn't in the library."""
    if not folder:
        return False
    n = db.one("SELECT COUNT(DISTINCT music_track_id) c FROM downloads WHERE music_track_id IS NOT NULL "
               "AND status='imported' AND dest_dir=?", (folder,))["c"]
    return bool(n) and n >= count_audio(folder)


def _save_album(a: dict, artist_row: dict, wanted: bool = False) -> dict:
    row = db.one("SELECT * FROM music_albums WHERE deezer_id=?", (a["deezer_id"],))
    folder = find_album(artist_row["name"], a["title"])
    if only_songs(folder):
        folder = None
    if row:
        upd = {"title": a["title"], "release_date": a.get("release_date"), "record_type": a.get("record_type"),
               "cover": a.get("cover") or row["cover"], "explicit": int(bool(a.get("explicit")))}
        if a.get("tracks"):
            upd["tracks"] = a["tracks"]
        if a.get("genre_id"):
            upd["genre_id"] = a["genre_id"]
        if folder and not row["folder"] and not row.get("ignored") and not db.one(
                "SELECT 1 FROM music_albums WHERE folder=? AND ignored=1", (folder,)):
            upd["folder"] = folder
        db.update("music_albums", row["id"], upd)
        return db.one("SELECT * FROM music_albums WHERE id=?", (row["id"],))
    aid = db.insert("music_albums", {
        "deezer_id": a["deezer_id"], "artist_id": artist_row["id"], "title": a["title"],
        "record_type": a.get("record_type") or "album", "release_date": a.get("release_date"),
        "explicit": int(bool(a.get("explicit"))), "cover": a.get("cover"), "tracks": a.get("tracks"),
        "genre_id": a.get("genre_id"), "wanted": int(wanted and not folder), "folder": folder})
    return db.one("SELECT * FROM music_albums WHERE id=?", (aid,))


_LIVE = re.compile(r"[(\[]\s*live\b|\blive\s*[)\]]|\blive (?:at|in|from|on|@)\b|\s[-–:]\s*live\b|\bunplugged\b|"
                   r"\bin concert\b|\blive (?:album|recording|session)s?\b|\bthe live\b|^live$|[&+]\s*live\b", re.I)


def is_live(title: str) -> bool:
    """A live album by its title ("Scream Real Loud (Live)", "Live at River Plate", "MTV Unplugged"): never grabbed
    by Follow or Download all missing (the owner doesn't want live albums, 2026-11-27). "Long Live…" / "Live Fast…"
    aren't live albums. Downloading one by hand still works."""
    return bool(_LIVE.search(title or ""))


def _pick_editions(albums: list[dict]) -> list[dict]:
    """One edition per title and type: explicit over clean, then the first Deezer lists."""
    best: dict[tuple, dict] = {}
    for a in albums:
        k = (a.get("record_type"), base(a["title"]))
        if k not in best or (a.get("explicit") and not best[k].get("explicit")):
            best[k] = a
    return list(best.values())


async def _ensure_artist(deezer_id: int, monitored: bool | None = None) -> dict:
    row = _artist_row(deezer_id)
    if row:
        if monitored is not None:
            db.update("music_artists", row["id"], {"monitored": int(monitored)})
        return _artist_row(deezer_id)
    a = await deezer.artist(deezer_id)
    db.insert("music_artists", {"deezer_id": deezer_id, "name": a["name"], "picture": a.get("picture"),
                                "monitored": int(bool(monitored))})
    return _artist_row(deezer_id)


def missing_editions(artist_id: int) -> list[dict]:
    """The albums "download all missing" would want: one edition per title of the wanted types, none of whose
    editions is in the library or already wanted."""
    rows = db.q("SELECT * FROM music_albums WHERE artist_id=? AND NOT IFNULL(ignored, 0)", (artist_id,))
    types = wanted_types()
    covered = {(r["record_type"], base(r["title"])) for r in rows if r["folder"] or r["wanted"] or r["message"]}
    todo = [{**r, "explicit": bool(r["explicit"])} for r in rows
            if r["record_type"] in types and (r["record_type"], base(r["title"])) not in covered and not is_live(r["title"])]
    return _pick_editions(todo)


def want_missing(artist_id: int) -> int:
    rows = missing_editions(artist_id)
    for r in rows:
        db.update("music_albums", r["id"], {"wanted": 1, "last_try": None, "message": None})
    return len(rows)


async def add_artist(deezer_id: int, monitor: str = "new") -> dict:
    """Track an artist. monitor: 'new' = grab future releases, 'all' = also every missing album now, 'none' = neither,
    'missing' = every missing album now without following (Omniarr's own UI: the owner doesn't follow artists, 2026-12-11)."""
    if monitor not in ("new", "all", "none", "missing"):
        raise ValueError("monitor must be new, all, none or missing")
    art = await _ensure_artist(deezer_id, monitored=monitor in ("new", "all"))
    albums = await deezer.artist_albums(deezer_id)
    index(fresh=True)
    for a in albums:
        _save_album(a, art)
    db.update("music_artists", art["id"], {"last_refresh": db.one("SELECT datetime('now') t")["t"]})
    n = want_missing(art["id"]) if monitor in ("all", "missing") else 0
    have = db.one("SELECT COUNT(*) c FROM music_albums WHERE artist_id=? AND folder IS NOT NULL", (art["id"],))["c"]
    db.log(f"Music: added {art['name']}" + (f", {n} album(s) wanted" if n else "") + (f", {have} already in the music folder" if have else ""))
    return artist_state(art["id"])


async def refresh_artist(artist_id: int) -> list[str]:
    """Pick up an artist's new releases; on a followed artist the wanted types are grabbed. Returns new titles."""
    art = db.one("SELECT * FROM music_artists WHERE id=?", (artist_id,))
    if not art:
        return []
    albums = await deezer.artist_albums(art["deezer_id"])
    known = {r["deezer_id"] for r in db.q("SELECT deezer_id FROM music_albums WHERE artist_id=?", (artist_id,))}
    have_titles = {(r["record_type"], base(r["title"])) for r in
                   db.q("SELECT record_type, title FROM music_albums WHERE artist_id=?", (artist_id,))}
    types = wanted_types()
    new_titles = []
    fresh = [a for a in albums if a["deezer_id"] not in known]
    for a in _pick_editions(fresh) if fresh else []:
        dup = (a.get("record_type"), base(a["title"])) in have_titles  # another edition of something known
        row = _save_album(a, art)
        if art["monitored"] and not dup and a.get("record_type") in types and not row["folder"] and not is_live(a["title"]):
            if other_band(row):
                db.log(f"Music: {art['name']} - {a['title']} not downloaded: same genre as albums you removed "
                       "(another artist with this name?). Download it by hand if it's theirs.")
                continue
            db.update("music_albums", row["id"], {"wanted": 1})
            new_titles.append(a["title"])
    for a in fresh:  # the other editions, not wanted
        if not db.one("SELECT 1 FROM music_albums WHERE deezer_id=?", (a["deezer_id"],)):
            _save_album(a, art)
    removed_dirs = {r["folder"] for r in db.q("SELECT folder FROM music_albums WHERE artist_id=? AND ignored=1 "
                                              "AND folder IS NOT NULL", (artist_id,))}
    for r in db.q("SELECT * FROM music_albums WHERE artist_id=? AND folder IS NULL AND NOT IFNULL(ignored, 0)", (artist_id,)):
        f = find_album(art["name"], r["title"])
        if f and not only_songs(f) and f not in removed_dirs:
            db.update("music_albums", r["id"], {"folder": f})
    db.update("music_artists", artist_id, {"last_refresh": db.one("SELECT datetime('now') t")["t"]})
    if new_titles:
        db.log(f"Music: new from {art['name']}: {', '.join(new_titles)}")
    return new_titles


async def refresh_due() -> None:
    index(fresh=True)
    for a in db.q("SELECT id FROM music_artists WHERE last_refresh IS NULL OR last_refresh < datetime('now', ?)",
                  (f"-{REFRESH_HOURS} hours",)):
        try:
            await refresh_artist(a["id"])
        except Exception as e:  # noqa: BLE001
            db.log(f"Music: couldn't refresh artist {a['id']}: {e}", "warn")


async def add_album(deezer_id: int, download: bool = True) -> dict:
    a = await deezer.album(deezer_id)
    art = await _ensure_artist(a["artist_id"])
    row = _save_album(a, art)
    if download:
        db.update("music_albums", row["id"], {"ignored": 0})
        if not row["folder"]:
            db.update("music_albums", row["id"], {"wanted": 1, "last_try": None, "message": None})
    return album_state(row["id"])


def set_album(album_id: int, wanted: bool) -> dict:
    db.update("music_albums", album_id, {"wanted": int(wanted), "last_try": None, "message": None,
                                         **({"ignored": 0} if wanted else {})})
    return album_state(album_id)


# ------------------------------------------- albums that aren't this artist's --
# Deezer files every artist with the same name under one artist page, so a band's page can hold another band's
# albums. Removing one (`ignored`) keeps it off the page and out of Follow / Download all missing for good; its
# files can be deleted with it. Downloading it by hand again undoes that.

def other_band(row: dict) -> bool:
    """A new release in a genre that only the artist's removed albums have (likely the other band's)."""
    g = row.get("genre_id")
    if not g or g <= 0:
        return False
    rows = db.q("SELECT genre_id, ignored FROM music_albums WHERE artist_id=? AND genre_id > 0 AND id != ?",
                (row["artist_id"], row["id"]))
    return any(r["ignored"] and r["genre_id"] == g for r in rows) and not any(
        not r["ignored"] and r["genre_id"] == g for r in rows)


def _album_dir_ok(path: str) -> bool:
    """Only an album folder inside a music folder may be deleted: <lib>/<Letter>/<Artist>/<Album> or
    <lib>/<Artist>/<Album>, never a music folder, a letter folder or an artist folder."""
    real = os.path.realpath(path)
    for lib in library_folders():
        rel = os.path.relpath(real, os.path.realpath(lib))
        if rel == "." or rel.startswith(".."):
            continue
        parts = rel.split(os.sep)
        need = 3 if (len(parts[0]) == 1 or parts[0] in ("#", "0-9")) else 2
        return len(parts) >= need and os.path.isdir(real)
    return False


def delete_album_files(path: str) -> bool:
    if not path or not _album_dir_ok(path):
        return False
    shutil.rmtree(path)
    parent = os.path.dirname(path)
    try:
        if not os.listdir(parent):  # the artist folder held only this album
            os.rmdir(parent)
    except OSError:
        pass
    forget_index()
    from .services import mediaserver
    mediaserver.scan_soon([], [path])
    return True


async def album_titles(deezer_id: int) -> set[str]:
    """The normalised song titles of a Deezer album (as `songs_in` reads file names)."""
    return {norm(t["title"] or "") for t in (await deezer.album(deezer_id)).get("track_list", []) if t.get("title")}


def _shares(folder: str, aid: int) -> list[dict]:
    return db.q("SELECT * FROM music_albums WHERE folder=? AND id != ?", (folder, aid))


def _drop_songs(folder: str, titles: set[str]) -> int:
    """Delete the audio files in an album folder whose song title is in `titles`. Returns how many."""
    n = 0
    if not _album_dir_ok(folder):
        return 0
    for d, _s, files in os.walk(folder):
        for f in files:
            if f.lower().endswith(AUDIO) and _song_name(os.path.splitext(f)[0]) in titles:
                os.remove(os.path.join(d, f))
                n += 1
    return n


async def remove_albums(album_ids: list[int], delete_files: bool = False) -> dict:
    """Remove albums for good: not wanted, never grabbed by Follow / Download all missing; files deleted if asked.

    Two artists with one name can have albums with one title (Fuckface's "Fuckface", 1997 and 2013): both land in one
    folder. Then only the removed album's songs are deleted (none that the kept album also has), and the folder only
    if nothing is left; the kept album stops counting that folder as its own."""
    removed = deleted = 0
    kept: list[str] = []
    for aid in album_ids:
        r = db.one("SELECT a.*, ar.name artist FROM music_albums a JOIN music_artists ar ON ar.id=a.artist_id "
                   "WHERE a.id=?", (aid,))
        if not r:
            continue
        for d in db.q("SELECT id FROM downloads WHERE music_album_id=? AND status IN ('queued','downloading')", (aid,)):
            cancel(d["id"])
        upd = {"ignored": 1, "wanted": 0, "message": None, "last_try": None}
        folder = r["folder"]
        others = [o for o in _shares(folder, aid) if o["id"] not in album_ids and not o["ignored"]] if folder else []
        gone = False
        if delete_files and folder and not only_songs(folder):
            if not others:
                gone = await asyncio.to_thread(delete_album_files, folder)
                if not gone:
                    kept.append(folder)
            elif not _album_dir_ok(folder):
                kept.append(folder)
            else:
                try:
                    mine = await album_titles(r["deezer_id"])
                    theirs: set[str] = set()
                    for o in others:
                        theirs |= await album_titles(o["deezer_id"])
                except Exception as e:  # noqa: BLE001 - without the track lists nothing is deleted
                    db.log(f"Music: couldn't read {r['title']}'s songs from Deezer, files kept: {e}", "warn")
                    mine, theirs = set(), set()
                n = await asyncio.to_thread(_drop_songs, folder, mine - theirs)
                if n and not count_audio(folder):  # it held only the removed album
                    gone = await asyncio.to_thread(delete_album_files, folder)
                    for o in others:
                        db.update("music_albums", o["id"], {"folder": None})
                elif n:  # some songs went, the kept album's stay
                    deleted += 1
                    forget_index()
                    from .services import mediaserver
                    mediaserver.scan_soon([folder])
                else:
                    kept.append(folder)
        if gone:
            deleted += 1
            upd["folder"] = None
        db.update("music_albums", aid, upd)
        removed += 1
        db.log(f"Music: removed {r['artist']} - {r['title']}" + (" and its files" if gone else ""))
    return {"removed": removed, "deleted": deleted, "kept": kept}


def restore_album(album_id: int) -> dict:
    db.update("music_albums", album_id, {"ignored": 0})
    return album_state(album_id)


# ------------------------------------------------------------------ genre tag --
# Deezer (so deemix) tags a lot of rock & roll and punk as "Alternative". A genre picked for an album, or for the
# band (every album of theirs without its own), replaces the genre tag of its files: now if they're in the library,
# else once the download finishes. Clearing it leaves the files as they are.
GENRES = ["Rock & Roll", "Punk Rock", "Hardcore Punk", "Pop Punk", "Garage Rock", "Hard Rock", "Classic Rock",
          "Alternative", "Indie Rock", "Grunge", "Stoner Rock", "Psychobilly", "Rockabilly", "Blues Rock",
          "Heavy Metal", "Thrash Metal", "Metal", "Ska", "Pop", "Hip-Hop", "Electronic", "Country", "Folk", "Blues",
          "Jazz", "Soul", "Reggae", "Soundtrack"]


def _clean_genre(g) -> str | None:
    g = re.sub(r"\s+", " ", str(g or "")).strip()[:60]
    return g or None


def genre_of(album_row: dict | None, artist_id: int | None = None) -> str | None:
    """The genre tag an album gets: its own, else its band's, else none (deemix's stays)."""
    if album_row and album_row.get("genre"):
        return album_row["genre"]
    aid = (album_row or {}).get("artist_id") or artist_id
    art = db.one("SELECT genre FROM music_artists WHERE id=?", (aid,)) if aid else None
    return (art or {}).get("genre") or None


def genres() -> list[str]:
    """Suggestions: the ones already picked first, then common ones."""
    used = [r["g"] for r in db.q("SELECT genre g FROM music_albums WHERE genre IS NOT NULL UNION "
                                 "SELECT genre FROM music_artists WHERE genre IS NOT NULL")]
    return sorted(set(used), key=str.lower) + [g for g in GENRES if g not in used]


def write_genre(folder: str | None, genre: str, titles: set[str] | None = None) -> int:
    """Set the genre tag of every audio file in an album folder (only songs in `titles` when given: a folder two
    same-title albums share). Returns how many files were changed. Best effort per file."""
    if not folder or not genre or not os.path.isdir(folder):
        return 0
    import mutagen
    n = 0
    for d, _s, files in os.walk(folder):
        for f in files:
            if not f.lower().endswith(AUDIO) or (titles is not None and _song_name(os.path.splitext(f)[0]) not in titles):
                continue
            try:
                t = mutagen.File(os.path.join(d, f), easy=True)
                if t is None:
                    continue
                if t.tags is None:
                    t.add_tags()
                if list(t.get("genre") or []) == [genre]:
                    continue
                t["genre"] = [genre]
                t.save()
                n += 1
            except Exception:  # noqa: BLE001
                continue
    return n


async def _tag_album(row: dict, genre: str) -> int:
    """Retag an album already in the library (its own songs only when the folder is shared)."""
    folder = row.get("folder")
    if not folder or not os.path.isdir(folder):
        return 0
    titles = await _own_titles(folder, row)
    return await asyncio.to_thread(write_genre, folder, genre, titles)


async def _own_titles(folder: str, row: dict) -> set[str] | None:
    """None = tag every song in the folder. When a removed album (another band's, same title) shares it: only this
    album's songs (none if Deezer can't say which). Two editions of one album sharing a folder are tagged whole."""
    if not any(r.get("ignored") for r in _shares(folder, row["id"])):
        return None
    try:
        return await album_titles(row["deezer_id"])
    except Exception:  # noqa: BLE001
        return set()


async def set_album_genre(deezer_id: int, genre) -> dict:
    row = db.one("SELECT * FROM music_albums WHERE deezer_id=?", (deezer_id,))
    if not row:
        await add_album(deezer_id, download=False)
        row = db.one("SELECT * FROM music_albums WHERE deezer_id=?", (deezer_id,))
    g = _clean_genre(genre)
    db.update("music_albums", row["id"], {"genre": g})
    row = db.one("SELECT * FROM music_albums WHERE id=?", (row["id"],))
    use = genre_of(row)
    n = await _tag_album(row, use) if use and not row.get("ignored") else 0
    if n:
        db.log(f"Music: genre of {row['title']} set to {use} ({n} files)")
        from .services import mediaserver
        mediaserver.scan_soon([row["folder"]])
    return {"genre": g, "uses": use, "tagged": n}


async def set_artist_genre(deezer_id: int, genre) -> dict:
    """The band's genre: every album of theirs in the library without a genre of its own is retagged."""
    art = await _ensure_artist(deezer_id)
    if not art["last_refresh"]:
        await refresh_artist(art["id"])  # albums already in the music folder get their rows (and folders)
    g = _clean_genre(genre)
    db.update("music_artists", art["id"], {"genre": g})
    n = albums = 0
    folders = []
    if g:
        for r in db.q("SELECT * FROM music_albums WHERE artist_id=? AND folder IS NOT NULL AND NOT IFNULL(ignored, 0) "
                      "AND genre IS NULL", (art["id"],)):
            if any(x.get("genre") and not x.get("ignored") for x in _shares(r["folder"], r["id"])):
                continue  # another edition in this folder has a genre of its own
            k = await _tag_album(r, g)
            if k:
                n += k
                albums += 1
                folders.append(r["folder"])
    if n:
        db.log(f"Music: genre of {art['name']} set to {g} ({albums} albums, {n} files)")
        from .services import mediaserver
        mediaserver.scan_soon(folders)
    return {"genre": g, "albums": albums, "tagged": n}


def _genre_dir(path: str) -> str | None:
    """'album' for <lib>/[Letter/]Artist/Album(/...), 'artist' for <lib>/[Letter/]Artist, else None (a music folder
    or a letter folder: never retag a whole library by mistake)."""
    real = os.path.realpath(path)
    if not os.path.isdir(real):
        return None
    for lib in library_folders():
        rel = os.path.relpath(real, os.path.realpath(lib))
        if rel == "." or rel.startswith(".."):
            continue
        parts = rel.split(os.sep)
        need = 3 if (len(parts[0]) == 1 or parts[0] in ("#", "0-9")) else 2
        return "album" if len(parts) >= need else "artist" if len(parts) == need - 1 else None
    return None


async def set_folder_genre(path: str, genre) -> dict:
    """Genre tag by folder, for albums Omniarr never downloaded (Theremin's long-press): an album folder is retagged
    whole; an artist folder = each album folder in it, except ones whose Omniarr album has a genre of its own.
    Omniarr rows for those folders get the genre too, so later downloads into them keep it."""
    kind = _genre_dir(path)
    if not kind:
        raise ValueError("Not an album or artist folder in the music folder")
    path = os.path.realpath(path)
    g = _clean_genre(genre)
    if kind == "album":
        for r in db.q("SELECT id FROM music_albums WHERE folder=?", (path,)):
            db.update("music_albums", r["id"], {"genre": g})
        n = await asyncio.to_thread(write_genre, path, g) if g else 0
        albums, folders = (1 if n else 0), [path]
    else:
        for r in db.q("SELECT id, name FROM music_artists"):
            if artist_dir(r["name"]) == path:
                db.update("music_artists", r["id"], {"genre": g})
        own = {r["folder"] for r in db.q("SELECT folder FROM music_albums WHERE genre IS NOT NULL AND folder IS NOT NULL")}
        n = albums = 0
        folders = []
        for sub in sorted(os.listdir(path)) if g else []:
            d = os.path.join(path, sub)
            if not os.path.isdir(d) or d in own:
                continue
            k = await asyncio.to_thread(write_genre, d, g)
            if k:
                n += k
                albums += 1
                folders.append(d)
        k = await asyncio.to_thread(lambda: write_genre_flat(path, g)) if g else 0  # loose songs in the artist folder
        n += k
    if n:
        db.log(f"Music: genre of {path} set to {g} ({n} files)")
        from .services import mediaserver
        mediaserver.scan_soon(folders)
    return {"kind": kind, "genre": g, "albums": albums, "tagged": n}


def write_genre_flat(folder: str, genre: str) -> int:
    """write_genre for the files directly in a folder, not its subfolders."""
    import mutagen
    n = 0
    for f in os.listdir(folder):
        p = os.path.join(folder, f)
        if not (os.path.isfile(p) and f.lower().endswith(AUDIO)):
            continue
        try:
            t = mutagen.File(p, easy=True)
            if t is None or list(t.get("genre") or []) == [genre]:
                continue
            if t.tags is None:
                t.add_tags()
            t["genre"] = [genre]
            t.save()
            n += 1
        except Exception:  # noqa: BLE001
            continue
    return n


def remove_artist(artist_id: int) -> None:
    for d in db.q("SELECT d.id FROM downloads d JOIN music_albums a ON a.id=d.music_album_id "
                  "WHERE a.artist_id=? AND d.status IN ('queued','downloading')", (artist_id,)):
        cancel(d["id"])
    db.ex("DELETE FROM music_albums WHERE artist_id=?", (artist_id,))
    db.ex("DELETE FROM music_artists WHERE id=?", (artist_id,))


# ------------------------------------------------------------- state for the UI --
def _active() -> dict[int, dict]:
    return {d["music_album_id"]: d for d in db.q(
        "SELECT id, music_album_id, status, progress, message FROM downloads WHERE music_album_id IS NOT NULL "
        "AND status IN ('queued','downloading')")}


def _state(row: dict | None, active: dict[int, dict], artist: str, title: str) -> dict:
    if row and row.get("ignored"):
        return {"state": "removed", "album_id": row["id"]}
    if row:
        d = active.get(row["id"])
        if d:
            return {"state": "downloading", "progress": d["progress"], "album_id": row["id"]}
        if row["folder"]:
            return {"state": "have", "folder": row["folder"], "album_id": row["id"], "message": row.get("message")}
        if row["wanted"]:
            return {"state": "wanted", "album_id": row["id"], "message": row.get("message"),
                    "upcoming": bool(row.get("release_date") and row["release_date"] > time.strftime("%Y-%m-%d"))}
        if row.get("message"):  # e.g. "Not in FLAC on Deezer": not retried until asked again
            return {"state": "unavailable", "album_id": row["id"], "message": row["message"]}
        return {"state": "", "album_id": row["id"]}
    f = find_album(artist, title)
    return {"state": "have", "folder": f} if f and not only_songs(f) else {"state": ""}


def annotate(albums: list[dict]) -> list[dict]:
    """Deezer albums with what Omniarr has of each (have / wanted / downloading)."""
    ids = [a["deezer_id"] for a in albums]
    rows = {r["deezer_id"]: r for r in db.q(
        f"SELECT * FROM music_albums WHERE deezer_id IN ({','.join('?' * len(ids))})", tuple(ids))} if ids else {}
    active = _active()
    for a in albums:
        a.update(_state(rows.get(a["deezer_id"]), active, a.get("artist") or "", a["title"]))
    return albums


def recent_releases(days: int = 90) -> list[dict]:
    """Albums and EPs of your artists released in the last `days` days or coming out, newest first."""
    rows = db.q("""SELECT a.*, ar.name artist, ar.deezer_id artist_deezer_id FROM music_albums a
        JOIN music_artists ar ON ar.id=a.artist_id
        WHERE a.release_date >= date('now', ?) AND a.record_type IN ('album','ep') AND NOT IFNULL(a.ignored, 0)
        ORDER BY a.release_date DESC LIMIT 60""", (f"-{days} days",))
    active = _active()
    return [{"deezer_id": r["deezer_id"], "title": r["title"], "cover": r["cover"], "release_date": r["release_date"],
             "record_type": r["record_type"], "artist": r["artist"], "artist_id": r["artist_deezer_id"],
             **_state(r, active, r["artist"], r["title"])} for r in rows]


def artists() -> list[dict]:
    return db.q("""SELECT ar.*, (SELECT COUNT(*) FROM music_albums a WHERE a.artist_id=ar.id AND a.folder IS NOT NULL AND NOT IFNULL(a.ignored, 0)) have,
        (SELECT COUNT(*) FROM music_albums a WHERE a.artist_id=ar.id AND a.folder IS NULL AND a.wanted=1) wanted
        FROM music_artists ar ORDER BY ar.name COLLATE NOCASE""")


def artist_state(artist_id: int) -> dict:
    art = db.one("SELECT * FROM music_artists WHERE id=?", (artist_id,))
    if not art:
        raise ValueError("Artist not found")
    active = _active()
    albums = db.q("SELECT * FROM music_albums WHERE artist_id=? ORDER BY release_date DESC", (artist_id,))
    out = []
    gone = [{"album_id": r["id"], "deezer_id": r["deezer_id"], "title": r["title"], "release_date": r["release_date"],
             "record_type": r["record_type"]} for r in albums if r["ignored"]]
    for r in (r for r in albums if not r["ignored"]):
        out.append({"deezer_id": r["deezer_id"], "title": r["title"], "cover": r["cover"], "release_date": r["release_date"],
                    "record_type": r["record_type"], "explicit": bool(r["explicit"]), "tracks": r["tracks"],
                    "artist": art["name"], "artist_id": art["deezer_id"], **_state(r, active, art["name"], r["title"])})
    return {"artist": art, "albums": out, "removed": gone}


def album_state(album_id: int) -> dict:
    r = db.one("SELECT a.*, ar.name artist, ar.deezer_id artist_deezer_id FROM music_albums a "
               "JOIN music_artists ar ON ar.id=a.artist_id WHERE a.id=?", (album_id,))
    if not r:
        raise ValueError("Album not found")
    return {**r, **_state(r, _active(), r["artist"], r["title"])}


async def artist_page(deezer_id: int) -> dict:
    """An artist as Deezer has it, with what Omniarr / the music folder has of each album."""
    row = _artist_row(deezer_id)
    if row:
        if not row["last_refresh"] or not db.one("SELECT 1 FROM music_albums WHERE artist_id=?", (row["id"],)):
            await refresh_artist(row["id"])
        st = artist_state(row["id"])
        return {"artist": {**(await deezer.artist(deezer_id)), **{k: row[k] for k in ("id", "monitored", "genre")}},
                "genre_choices": genres(),
                "tracked": True, "albums": st["albums"], "removed": st["removed"], "types": sorted(wanted_types()), "missing": len(missing_editions(row["id"]))}
    art = await deezer.artist(deezer_id)
    albums = annotate(await deezer.artist_albums(deezer_id))
    albums.sort(key=lambda a: a.get("release_date") or "", reverse=True)
    return {"artist": art, "tracked": False, "albums": albums, "genre_choices": genres()}


# ------------------------------------------------------------- downloading --
_task: asyncio.Task | None = None


def cancel(download_id: int) -> None:
    deemix.cancel(str(download_id))
    db.ex("UPDATE downloads SET status='removed', message='Cancelled', updated=datetime('now') WHERE id=?", (download_id,))


def next_album() -> dict | None:
    return db.one("""SELECT a.*, ar.name artist FROM music_albums a JOIN music_artists ar ON ar.id=a.artist_id
        WHERE a.wanted=1 AND a.folder IS NULL AND NOT IFNULL(a.ignored, 0) AND (a.release_date IS NULL OR a.release_date <= date('now', 'localtime'))
          AND (a.last_try IS NULL OR a.last_try < datetime('now', ?))
        ORDER BY a.last_try IS NOT NULL, a.added, a.id LIMIT 1""", (f"-{RETRY_HOURS} hours",))


async def process() -> None:
    """Scheduler job: start the next wanted album when nothing is downloading."""
    global _task
    if _task and not _task.done():
        return
    # left 'downloading' by a restart: try again
    for d in db.q("SELECT id, music_album_id FROM downloads WHERE music_album_id IS NOT NULL AND status IN ('queued','downloading')"):
        db.ex("UPDATE downloads SET status='failed', message='Interrupted (Omniarr restarted)' WHERE id=?", (d["id"],))
        db.ex("UPDATE music_albums SET last_try=NULL WHERE id=?", (d["music_album_id"],))
    db.ex("UPDATE downloads SET status='queued', progress=0 WHERE music_track_id IS NOT NULL AND status='downloading'")
    if not (db.setting("deezer_arl") or "").strip() or deemix.available():
        return
    song = db.one("SELECT * FROM downloads WHERE music_track_id IS NOT NULL AND status='queued' ORDER BY id LIMIT 1")
    if song:  # songs asked for by hand go before the album backlog
        db.ex("UPDATE downloads SET status='downloading', progress=0, updated=datetime('now') WHERE id=?", (song["id"],))
        _task = asyncio.create_task(_run_song(song["id"], song["music_track_id"], db.setting("music_quality") or "flac"))
        return
    a = next_album()
    if not a:
        return
    q = db.setting("music_quality") or "flac"
    dl_id = db.insert("downloads", {"kind": "music", "music_album_id": a["id"], "release_title": f"{a['artist']} - {a['title']}",
                                    "indexer": "Deezer", "quality": {"flac": "FLAC", "320": "MP3 320", "128": "MP3 128"}.get(q, q),
                                    "status": "downloading", "progress": 0})
    db.update("music_albums", a["id"], {"last_try": db.one("SELECT datetime('now') t")["t"]})
    _task = asyncio.create_task(_run(dl_id, a, q))


async def _run(dl_id: int, a: dict, quality: str) -> None:
    last = {"p": -10.0}

    def progress(p: float):
        if p - last["p"] >= 2 or p >= 100:
            last["p"] = p
            db.ex("UPDATE downloads SET progress=?, updated=datetime('now') WHERE id=? AND status='downloading'",
                  (round(p, 1), dl_id))
    existing = await asyncio.to_thread(artist_dir, a["artist"])
    dest = existing or os.path.join(root(), letter(a["artist"]))
    before = await asyncio.to_thread(find_album, a["artist"], a["title"], True)
    held = None
    if before and before.startswith(root()) and only_songs(before):
        # songs downloaded one by one: set them aside so the album comes down whole (deemix may name the folder or
        # the files a little differently); they go back if the album doesn't
        held = os.path.join(deemix.config_dir(), "songs", f"hold-{dl_id}")
        await asyncio.to_thread(shutil.rmtree, held, True)
        os.makedirs(os.path.dirname(held), exist_ok=True)
        await asyncio.to_thread(shutil.move, before, held)
        forget_index()
        held = (held, before)
        before = None
    if before and before.startswith(root()):  # a try that was cut off left half-written files
        gone = await asyncio.to_thread(remove_cut_off, before)
        if gone:
            db.log(f"Music: {a['artist']} - {a['title']}: fetching {len(gone)} cut-off track(s) again")
    try:
        await _run_album(dl_id, a, quality, dest, existing, progress)
    finally:
        if held:
            await asyncio.to_thread(_restore_songs, held[0], held[1], a, dl_id)


def _restore_songs(held: str, orig: str, a: dict, dl_id: int) -> None:
    """After an album download that started from single songs (set aside in `held`, taken from `orig`): drop them
    if the album came down, else put back the ones the album folder doesn't have."""
    done = (db.one("SELECT status FROM downloads WHERE id=?", (dl_id,)) or {}).get("status") == "imported"
    if not done:
        forget_index()
        folder = find_album(a["artist"], a["title"], True)
        if not folder or not folder.startswith(root()):
            folder = orig
        os.makedirs(folder, exist_ok=True)
        have = songs_in(folder)
        for f in os.listdir(held):
            src = os.path.join(held, f)
            if os.path.isfile(src) and (not f.lower().endswith(AUDIO) or _song_name(os.path.splitext(f)[0]) not in have) \
                    and not os.path.exists(os.path.join(folder, f)):
                shutil.move(src, os.path.join(folder, f))
        if not count_audio(folder):
            shutil.rmtree(folder, ignore_errors=True)
        forget_index()
    shutil.rmtree(held, ignore_errors=True)


async def _run_album(dl_id: int, a: dict, quality: str, dest: str, existing: str | None, progress) -> None:
    try:
        url = f"https://www.deezer.com/album/{a['deezer_id']}"
        errors = await deemix.download(url, dest, quality, progress, key=str(dl_id), artist_folder=not existing)
        if (db.one("SELECT status FROM downloads WHERE id=?", (dl_id,)) or {}).get("status") == "removed":
            return  # cancelled
        mp3 = 0
        if mp3_fallback(quality) and any(deemix.unavailable(e) for e in errors):
            # the tracks with no FLAC, as MP3 320; deemix skips every track already there in any format
            gaps = sum(1 for e in errors if deemix.unavailable(e))
            db.ex("UPDATE downloads SET message=?, updated=datetime('now') WHERE id=?",
                  (f"{gaps} track{'s' if gaps != 1 else ''} not in FLAC: getting MP3 320", dl_id))
            errors = [e for e in errors if not deemix.unavailable(e)] + await deemix.download(
                url, dest, "320", progress, key=str(dl_id), artist_folder=not existing)
            if (db.one("SELECT status FROM downloads WHERE id=?", (dl_id,)) or {}).get("status") == "removed":
                return
            mp3 = -1  # counted below, once the folder is known
        expected = a.get("tracks")
        if not expected:
            try:
                expected = (await deezer.album(a["deezer_id"])).get("tracks")
                if expected:
                    db.update("music_albums", a["id"], {"tracks": expected})
            except Exception:  # noqa: BLE001
                expected = None
        forget_index()
        folder = await asyncio.to_thread(find_album, a["artist"], a["title"], True)
        if folder and folder.startswith(root()):
            await asyncio.to_thread(remove_cut_off, folder)  # never count (or keep) a half-written track
        got = await asyncio.to_thread(count_audio, folder) if folder and folder.startswith(root()) else 0
        if got and _shares(folder, a["id"]):
            # another album with this title (another artist with this name) has this folder: its songs aren't ours
            try:
                got = len(await album_titles(a["deezer_id"]) & await asyncio.to_thread(songs_in, folder))
            except Exception:  # noqa: BLE001
                pass
        missing = sum(1 for e in errors if deemix.unavailable(e))  # tracks Deezer doesn't have at this quality
        others = [e for e in errors if not deemix.unavailable(e)]
        label = deemix.LABEL.get(quality, quality)
        if mp3 and not (folder and folder.startswith(root())):
            label = f"{label} or MP3 320"
        elif mp3:
            mp3 = await asyncio.to_thread(count_ext, folder, ".mp3")
            if missing:
                label = f"{label} or MP3 320"
        mp3 = max(mp3, 0)
        complete = (got + missing >= expected) if expected else not others
        if folder and folder.startswith(root()) and got and complete:
            await asyncio.to_thread(_tidy, folder, True)
            notes = ([f"{mp3} track{'s' if mp3 != 1 else ''} in MP3 320 (no FLAC on Deezer)"] if mp3 else []) + \
                ([f"{missing} track{'s' if missing != 1 else ''} not in {label} on Deezer"] if missing else [])
            note = "; ".join(notes) or None
            g = genre_of(db.one("SELECT * FROM music_albums WHERE id=?", (a["id"],)))
            if g:  # the genre picked by hand instead of Deezer's
                await asyncio.to_thread(write_genre, folder, g, await _own_titles(folder, a))
            db.update("music_albums", a["id"], {"folder": folder, "message": note})
            db.ex("UPDATE downloads SET status='imported', progress=100, dest_dir=?, message=?, updated=datetime('now') WHERE id=?",
                  (folder, f"{got} tracks" + (f" ({note})" if note else ""), dl_id))
            db.log(f"Music: downloaded {a['artist']} - {a['title']} ({got} tracks{', ' + note if note else ''})")
            from .services import mediaserver
            mediaserver.scan_soon([folder])
            return
        if folder and folder.startswith(root()) and not got:
            await asyncio.to_thread(_tidy, folder, False)
            folder = None
        if not got and missing and not others:  # nothing at this quality: a retry won't help
            msg = f"Not in {label} on Deezer"
            db.update("music_albums", a["id"], {"wanted": 0, "message": msg})
            db.ex("UPDATE downloads SET status='failed', message=?, updated=datetime('now') WHERE id=?", (msg, dl_id))
            db.log(f"Music: {a['artist']} - {a['title']}: {msg} (not retried)", "warn")
            return
        why = (others or errors)[0] if errors else "no files came down"
        msg = f"{got} of {expected or '?'} tracks" + (f": {why}" if why else "")
        db.update("music_albums", a["id"], {"message": msg})
        db.ex("UPDATE downloads SET status='failed', message=?, dest_dir=?, updated=datetime('now') WHERE id=?",
              (msg, folder, dl_id))
        db.log(f"Music: {a['artist']} - {a['title']}: {msg} (tries again in {RETRY_HOURS} h)", "warn")
    except Exception as e:  # noqa: BLE001
        db.update("music_albums", a["id"], {"message": str(e)})
        db.ex("UPDATE downloads SET status='failed', message=?, updated=datetime('now') WHERE id=?", (str(e), dl_id))
        db.log(f"Music: {a['artist']} - {a['title']} failed: {e}", "warn")


# ------------------------------------------------------------ single songs --
# A song goes into its album's folder (the one already in the library, else Letter/Artist/Album) as "NN- Title",
# NN = its place on the album counted straight through (no disc numbers), like the rest of the library.

def _safe(name: str) -> str:
    """A file or folder name: characters a file name can't hold become a space (like deemix), spaces closed up."""
    s = re.sub(r"\s+", " ", re.sub(r'[\\/:*?"<>|\x00-\x1f]', " ", name or "")).strip().rstrip(".").strip()
    return s or "Unknown"


_SONG_NUM = re.compile(r"^\d{1,3}\s*[-.]\s*(.+)$")


def _song_name(stem: str) -> str:
    m = _SONG_NUM.match(stem)
    return norm(m.group(1) if m else stem)


def songs_in(folder: str | None) -> set[str]:
    """The normalised titles of the audio files in an album folder ("07- Song Title.flac" → "songtitle")."""
    out: set[str] = set()
    if folder and os.path.isdir(folder):
        for _d, _s, files in os.walk(folder):
            out |= {_song_name(os.path.splitext(f)[0]) for f in files if f.lower().endswith(AUDIO)}
    return out


def has_song(folder: str | None, title: str) -> bool:
    return bool(folder) and norm(title) in songs_in(folder)


def song_states(track_ids: list[int]) -> dict[int, dict]:
    """Songs waiting or downloading, by Deezer track id."""
    if not track_ids:
        return {}
    return {d["music_track_id"]: d for d in db.q(
        f"SELECT id, music_track_id, status, progress, message FROM downloads WHERE music_track_id IN "
        f"({','.join('?' * len(track_ids))}) AND status IN ('queued','downloading')", tuple(track_ids))}


async def add_song(track_id: int) -> dict:
    """Queue one song (Deezer track id). Already in the library or already queued: nothing new happens."""
    t = await deezer.track(track_id)
    alb = await deezer.album(t["album_id"]) if t.get("album_id") else {}
    artist = alb.get("artist") or t["artist"] or ""
    folder = find_album(artist, alb.get("title") or t.get("album") or "")
    if has_song(folder, t["title"]):
        return {"state": "have", "title": t["title"], "folder": folder}
    if song_states([track_id]):
        return {"state": "queued", "title": t["title"]}
    q = db.setting("music_quality") or "flac"
    db.insert("downloads", {"kind": "music", "music_track_id": track_id, "release_title": f"{t['artist']} - {t['title']}",
                            "indexer": "Deezer", "quality": deemix.LABEL.get(q, q), "status": "queued", "progress": 0})
    return {"state": "queued", "title": t["title"]}


def _song_target(artist: str, album: str) -> str:
    """The album's folder in the music root: the one already there, else (artist folder or Letter/Artist)/Album."""
    folder = find_album(artist, album, True)
    if folder and folder.startswith(root()):
        return folder
    base_dir = artist_dir(artist) or os.path.join(root(), letter(artist), _safe(artist))
    return os.path.join(base_dir, _safe(album))


async def _run_song(dl_id: int, track_id: int, quality: str) -> None:
    last = {"p": -10.0}

    def progress(p: float):
        if p - last["p"] >= 5 or p >= 100:
            last["p"] = p
            db.ex("UPDATE downloads SET progress=?, updated=datetime('now') WHERE id=? AND status='downloading'",
                  (round(p, 1), dl_id))

    def finish(status: str, msg: str, folder: str | None = None):
        db.ex("UPDATE downloads SET status=?, message=?, dest_dir=?, progress=?, updated=datetime('now') WHERE id=?",
              (status, msg, folder, 100 if status == "imported" else last["p"] if last["p"] > 0 else 0, dl_id))

    stage = os.path.join(deemix.config_dir(), "songs", str(dl_id))
    label = deemix.LABEL.get(quality, quality)
    try:
        t = await deezer.track(track_id)
        alb = await deezer.album(t["album_id"]) if t.get("album_id") else {}
        artist, album = alb.get("artist") or t["artist"] or "Unknown", alb.get("title") or t.get("album") or "Unknown"
        ids = [x["id"] for x in alb.get("track_list") or []]
        n = ids.index(track_id) + 1 if track_id in ids else 1  # straight through the album, discs ignored
        await asyncio.to_thread(shutil.rmtree, stage, True)
        errors = await deemix.download(f"https://www.deezer.com/track/{track_id}", stage, quality, progress,
                                       key=str(dl_id), artist_folder=False, song=True)
        if (db.one("SELECT status FROM downloads WHERE id=?", (dl_id,)) or {}).get("status") == "removed":
            return  # cancelled
        files = [os.path.join(d, f) for d, _s, fs in os.walk(stage) for f in fs if f.lower().endswith(AUDIO)]
        files = [f for f in files if not (f.lower().endswith(".flac") and flac_cut_off(f))]
        if not files and mp3_fallback(quality) and errors and all(deemix.unavailable(e) for e in errors):
            label = "FLAC or MP3 320"
            await asyncio.to_thread(shutil.rmtree, stage, True)
            errors = await deemix.download(f"https://www.deezer.com/track/{track_id}", stage, "320", progress,
                                           key=str(dl_id), artist_folder=False, song=True)
            files = [os.path.join(d, f) for d, _s, fs in os.walk(stage) for f in fs if f.lower().endswith(AUDIO)]
        if not files:
            if errors and all(deemix.unavailable(e) for e in errors):
                finish("failed", f"Not in {label} on Deezer")
            else:
                finish("failed", (errors or ["no file came down"])[0])
            db.log(f"Music: song {artist} - {t['title']} failed: {(errors or ['no file came down'])[0]}", "warn")
            return
        src = files[0]
        folder = await asyncio.to_thread(_song_target, artist, album)
        os.makedirs(folder, exist_ok=True)
        if await asyncio.to_thread(has_song, folder, t["title"]):
            finish("imported", f"Already in {folder}", folder)
            return
        target = os.path.join(folder, f"{n:02d}- {_safe(t['title'])}{os.path.splitext(src)[1].lower()}")
        await asyncio.to_thread(shutil.move, src, target)
        await asyncio.to_thread(_retag, target, n)
        g = genre_of(db.one("SELECT * FROM music_albums WHERE deezer_id=?", (t.get("album_id") or 0,)),
                     (_artist_row(alb.get("artist_id") or t.get("artist_id") or 0) or {}).get("id"))
        if g:
            await asyncio.to_thread(write_genre, folder, g, {_song_name(os.path.splitext(os.path.basename(target))[0])})
        covers = [os.path.join(d, f) for d, _s, fs in os.walk(stage) for f in fs if f.lower() == "cover.jpg"]
        if not any(os.path.exists(os.path.join(folder, c)) for c in ("cover.jpg", "folder.jpg", "cover.png", "folder.png")):
            if covers:
                await asyncio.to_thread(shutil.move, covers[0], os.path.join(folder, "cover.jpg"))
            elif alb.get("cover_big"):  # deemix saves no art for a lone track: take the album cover from Deezer
                await _save_cover(alb["cover_big"], os.path.join(folder, "cover.jpg"))
        forget_index()
        finish("imported", f"Track {n} of {album}", folder)
        db.log(f"Music: downloaded the song {artist} - {t['title']} into {folder}")
        from .services import mediaserver
        mediaserver.scan_soon([folder])
    except Exception as e:  # noqa: BLE001
        finish("failed", str(e))
        db.log(f"Music: song {track_id} failed: {e}", "warn")
    finally:
        await asyncio.to_thread(shutil.rmtree, stage, True)


async def _save_cover(url: str, path: str) -> None:
    try:
        import httpx
        async with httpx.AsyncClient(timeout=20, follow_redirects=True) as c:
            r = await c.get(url)
        if r.status_code == 200 and r.headers.get("content-type", "").startswith("image/") and len(r.content) > 1000:
            with open(path, "wb") as f:
                f.write(r.content)
    except Exception:  # noqa: BLE001
        pass  # no cover is fine


def retry_song(download_id: int) -> None:
    db.ex("UPDATE downloads SET status='queued', progress=0, message=NULL WHERE id=? AND music_track_id IS NOT NULL",
          (download_id,))


async def retry(album_id: int) -> None:
    db.update("music_albums", album_id, {"wanted": 1, "last_try": None, "message": None})
    await process()
