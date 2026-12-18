"""Add an .nzb file by hand: send it to NZBGet as a movie or TV download for a library title, so it is
imported (renamed, moved, quality recorded) like a grab from an indexer. Kind "other" = any .nzb (a game,
software …): downloaded and unpacked into NZBGet's completed/<other category> folder and left there.
A .zip of .nzb files is opened and each .nzb in it is added on its own (`add_zip`)."""
from __future__ import annotations

import hashlib
import io
import os
import re
import zipfile

from . import db, decision, search
from .naming import strip_year
from .parser import normalize_title, parse
from .services import newznab, nzbget

MAX_NZB = 50 * 1024 * 1024
MAX_ZIP_NZBS = 500                # .nzb files taken from one .zip
MAX_ZIP_TOTAL = 500 * 1024 * 1024  # their unpacked size together (a zip bomb stops here)


def is_zip(data: bytes) -> bool:
    return data[:4] == b"PK\x03\x04"


def zip_nzbs(data: bytes) -> list[tuple[str, bytes]]:
    """The .nzb files inside a .zip (any folder depth), sorted by name. Other files are ignored."""
    try:
        zf = zipfile.ZipFile(io.BytesIO(data))
    except zipfile.BadZipFile:
        raise ValueError("That .zip can't be opened") from None
    entries = sorted((i for i in zf.infolist() if not i.is_dir() and i.filename.lower().endswith(".nzb")
                      and not i.filename.startswith("__MACOSX/") and not os.path.basename(i.filename).startswith("._")),
                     key=lambda i: i.filename.lower())
    if not entries:
        raise ValueError("No .nzb files in that .zip")
    if len(entries) > MAX_ZIP_NZBS:
        raise ValueError(f"That .zip has {len(entries)} .nzb files; at most {MAX_ZIP_NZBS} at once")
    out, total = [], 0
    for i in entries:
        if i.file_size > MAX_NZB:
            raise ValueError(f"{os.path.basename(i.filename)} in the .zip is too big for an .nzb")
        with zf.open(i) as f:
            nzb = f.read(MAX_NZB + 1)  # the header's size can lie; never read past the limit
        total += len(nzb)
        if len(nzb) > MAX_NZB or total > MAX_ZIP_TOTAL:
            raise ValueError("The .nzb files in that .zip are too big")
        out.append((os.path.basename(i.filename), nzb))
    return out


async def add_zip(data: bytes, kind: str, item_id: int | None = None) -> dict:
    """Each .nzb in the .zip goes through `add` on its own; one that fails doesn't stop the rest, except
    a full disk (search.HOLD), which stops the rest (they're listed as not sent)."""
    nzbs = zip_nzbs(data)
    items, errors = [], []
    for n, (name, nzb) in enumerate(nzbs):
        try:
            items.append(await add(name, nzb, kind, item_id))
        except search.HOLD as e:
            errors.append(f"{name}: {e}")
            errors += [f"{rest}: not sent" for rest, _ in nzbs[n + 1:]]
            break
        except ValueError as e:
            errors.append(f"{name}: {e}")
    return {"zip": True, "count": len(nzbs), "items": items, "errors": errors}


def nzb_size(nzb: bytes) -> int:
    """Total of the article sizes listed in the NZB (what NZBGet will download)."""
    return sum(int(b) for b in re.findall(rb'<segment[^>]*\bbytes="(\d+)"', nzb))


def release_name(filename: str, nzb: bytes) -> str:
    """The release name: the NZB's own <meta type="name">, else the file name without .nzb."""
    m = re.search(rb'<meta\s+type="name"\s*>([^<]{3,300})</meta>', nzb)
    if m:
        return m.group(1).decode("utf-8", "replace").strip()
    return re.sub(r"\.nzb$", "", os.path.basename(filename or ""), flags=re.I).strip()


def guess(kind: str, name: str) -> dict | None:
    """The library title (and version: 4K for 2160p releases) this release name belongs to."""
    p = parse(name)
    want = normalize_title(p.clean_name)
    if not want:
        return None
    tier = "uhd" if p.resolution >= 2160 else "hd"
    table = "movies" if kind == "movie" else "series"
    hits = []
    for r in db.q(f"SELECT * FROM {table}"):
        names = {r["title"], strip_year(r["title"]), r.get("original_title")}
        if r.get("year"):
            names.add(f"{strip_year(r['title'])} {r['year']}")
        if want not in {normalize_title(n) for n in names if n}:
            continue
        year_ok = not p.year or not r.get("year") or abs(p.year - r["year"]) <= 1
        hits.append((not year_ok, r["tier"] != tier, r["id"], r))
    return sorted(hits, key=lambda h: h[:3])[0][3] if hits else None


async def add(filename: str, nzb: bytes, kind: str, item_id: int | None = None) -> dict:
    if kind not in ("movie", "tv", "other"):
        raise ValueError("Choose Movie, TV or Other")
    if not nzb or len(nzb) > MAX_NZB or b"<nzb" not in nzb[:4096].lower():
        raise ValueError("That isn't an .nzb file")
    name = release_name(filename, nzb)
    if kind == "other":
        return await add_other(name, nzb)
    table = "movies" if kind == "movie" else "series"
    item = db.one(f"SELECT * FROM {table} WHERE id=?", (item_id,)) if item_id else guess(kind, name)
    if not item:
        what = "movie" if kind == "movie" else "show"
        raise ValueError(f"Couldn't tell which {what} '{name}' is. Pick it from the list "
                         f"(add it to the library first if it isn't there).")
    rel = newznab.Release(title=name, guid="manual-" + hashlib.sha1(nzb).hexdigest()[:16], link="",
                          size=nzb_size(nzb), indexer="Manual upload", indexer_id=0)
    if kind == "movie":
        d = decision.evaluate(rel, "movie", decision.profile_for("movie", item["tier"], item=item))
    else:
        all_eps = db.q("SELECT * FROM episodes WHERE series_id=?", (item["id"],))
        d = decision.decide_episodes(item, all_eps, [rel])[0]  # maps the release onto episodes
        if not d.episode_ids:
            raise ValueError(f"Couldn't tell which episodes '{name}' has (it needs S01E02 or S01 in the name)")
    dl_id = await search.grab(d, kind, movie_id=item["id"] if kind == "movie" else None,
                              series_id=item["id"] if kind == "tv" else None, nzb=nzb)
    return {"id": dl_id, "title": item["title"], "tier": item["tier"], "release": name,
            "quality": d.quality, "episodes": len(d.episode_ids)}


async def add_other(name: str, nzb: bytes) -> dict:
    """Any .nzb: no title, no import. NZBGet unpacks it into completed/<other category>/ and it stays there."""
    size = nzb_size(nzb)
    await search.check_space(size)
    cat = db.setting("nzbget_category_other") or "other"
    nzb_id = await nzbget.add(nzb, name, cat)
    dl_id = db.insert("downloads", {
        "kind": "other", "episode_ids": "[]", "release_title": name, "indexer": "Manual upload",
        "guid": "manual-" + hashlib.sha1(nzb).hexdigest()[:16], "size": size, "nzbget_id": nzb_id, "status": "queued",
    })
    db.log(f"Manual download {name} sent to the downloader (category {cat})")
    return {"id": dl_id, "title": name, "tier": None, "release": name, "quality": "", "episodes": 0}
