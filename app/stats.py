"""Statistics page (Sonarr v5-style; 2026-12-02, the owner): library sizes, qualities, disks and recent activity.

Everything comes from the database (file sizes recorded at import / scan) plus one statvfs per folder,
so it stays quick at any library size.
"""
from __future__ import annotations

import os
import shutil

from . import audiobooks, db, music
from .services import downloader

TIERS = (("hd", "1080p"), ("uhd", "4K"))


def _qualities(sql: str, params: tuple) -> list[dict]:
    return [{"quality": r["q"] or "Unknown", "count": r["n"], "size": r["size"] or 0}
            for r in db.q(sql, params)]


def libraries() -> list[dict]:
    out = []
    for tier, label in TIERS:
        m = db.one("SELECT COUNT(*) titles, COALESCE(SUM(monitored), 0) monitored, "
                   "COALESCE(SUM(file_path IS NOT NULL), 0) files, COALESCE(SUM(file_size), 0) size, "
                   "COALESCE(SUM(christmas), 0) christmas FROM movies WHERE tier=?", (tier,))
        if m["titles"]:
            out.append({"kind": "movie", "tier": tier, "name": f"Movies {label}", **m,
                        "avg": m["size"] // m["files"] if m["files"] else 0,
                        "qualities": _qualities("SELECT file_quality q, COUNT(*) n, SUM(file_size) size FROM movies "
                                                "WHERE tier=? AND file_path IS NOT NULL GROUP BY 1 ORDER BY 2 DESC", (tier,))})
        s = db.one("SELECT COUNT(*) titles, COALESCE(SUM(monitored), 0) monitored FROM series WHERE tier=?", (tier,))
        if s["titles"]:
            size = _tv_size(tier)
            e = db.one("SELECT COALESCE(SUM(e.file_path IS NOT NULL), 0) files, "
                       "COALESCE(SUM(e.season > 0 AND e.air_date <= date('now')), 0) aired, "
                       "COUNT(DISTINCT CASE WHEN e.file_path IS NOT NULL THEN e.file_path END) file_count "
                       "FROM episodes e JOIN series s ON s.id=e.series_id WHERE s.tier=?", (tier,))
            out.append({"kind": "tv", "tier": tier, "name": f"TV {label}", **s, "episodes": e["files"],
                        "aired": e["aired"], "files": e["file_count"], "size": size,
                        "avg": size // e["files"] if e["files"] else 0,  # per episode (Sonarr v5's "Average Size per Episode")
                        "qualities": _qualities(
                            "SELECT q, COUNT(*) n, SUM(sz) size FROM (SELECT e.file_path, MAX(e.file_quality) q, "
                            "MAX(e.file_size) sz FROM episodes e JOIN series s ON s.id=e.series_id "
                            "WHERE s.tier=? AND e.file_path IS NOT NULL GROUP BY e.file_path) GROUP BY q ORDER BY 2 DESC",
                            (tier,))})
    return out


def _tv_size(tier: str) -> int:
    """A multi-episode file is one file on disk however many episodes point at it."""
    r = db.one("SELECT COALESCE(SUM(sz), 0) s FROM (SELECT MAX(e.file_size) sz FROM episodes e JOIN series s "
               "ON s.id=e.series_id WHERE s.tier=? AND e.file_path IS NOT NULL GROUP BY e.file_path)", (tier,))
    return r["s"]


def biggest(limit: int = 8) -> dict:
    movies = db.q("SELECT id, title, year, tier, file_size size, file_quality quality FROM movies "
                  "WHERE file_size IS NOT NULL ORDER BY file_size DESC LIMIT ?", (limit,))
    shows = db.q("SELECT s.id, s.title, s.year, s.tier, SUM(sz) size, COUNT(*) files FROM (SELECT e.series_id, "
                 "MAX(e.file_size) sz FROM episodes e WHERE e.file_path IS NOT NULL GROUP BY e.series_id, e.file_path) f "
                 "JOIN series s ON s.id=f.series_id GROUP BY s.id ORDER BY size DESC LIMIT ?", (limit,))
    return {"movies": movies, "shows": shows}


def other() -> dict:
    a = db.one("SELECT COUNT(*) tracked, COALESCE(SUM(folder IS NOT NULL), 0) have, COALESCE(SUM(file_size), 0) size, "
               "COALESCE(SUM(folder IS NULL AND monitored=1), 0) wanted FROM audiobooks")
    ar = db.one("SELECT COUNT(*) n, COALESCE(SUM(monitored), 0) following FROM music_artists")
    al = db.one("SELECT COUNT(*) n, COALESCE(SUM(folder IS NOT NULL), 0) have, "
                "COALESCE(SUM(wanted=1 AND folder IS NULL), 0) wanted FROM music_albums")
    return {"audiobooks": a, "music": {"artists": ar["n"], "following": ar["following"], "albums": al["have"],
                                       "albums_wanted": al["wanted"]}}


def activity(days: int = 30) -> dict:
    since = f"-{int(days)} day"
    rows = db.q("SELECT kind, status, COUNT(*) n, COALESCE(SUM(size), 0) size FROM downloads "
                "WHERE added >= datetime('now', ?) GROUP BY kind, status", (since,))
    by_kind: dict = {}
    for r in rows:
        k = {"movie": "Movies", "tv": "TV", "audiobook": "Audiobooks", "other": "Manual"}.get(r["kind"], r["kind"])
        d = by_kind.setdefault(k, {"kind": k, "grabbed": 0, "imported": 0, "failed": 0, "size": 0})
        d["grabbed"] += r["n"]
        if r["status"] in ("imported", "completed"):
            d["imported"] += r["n"]
            d["size"] += r["size"]
        elif r["status"] in ("failed", "import_failed"):
            d["failed"] += r["n"]
    music_rows = db.one("SELECT COUNT(*) n FROM downloads WHERE (music_album_id IS NOT NULL OR music_track_id IS NOT NULL) "
                        "AND added >= datetime('now', ?)", (since,))
    for k in list(by_kind):
        if k not in ("Movies", "TV", "Audiobooks", "Manual"):
            del by_kind[k]  # music rows: counted on their own below
    blocked = db.one("SELECT COUNT(*) n FROM blocklist WHERE added >= datetime('now', ?)", (since,))["n"]
    return {"days": days, "kinds": list(by_kind.values()), "music": music_rows["n"], "blocklisted": blocked}


def disks() -> list[dict]:
    """Space on each library folder's disk (folders on the same filesystem are listed once)."""
    folders = [("Movies", db.setting("root_movies")), ("TV", db.setting("root_tv")),
               ("Audiobooks", audiobooks.root()), ("Music", music.root()), ("Downloads", downloader.download_dir())]
    xmas = (db.setting("christmas_folder") or "").strip()
    if xmas.startswith("/"):
        folders.insert(1, ("Christmas movies", xmas))
    seen: dict = {}
    out = []
    for name, path in folders:
        if not path or not os.path.isdir(path):
            continue
        try:
            st = os.stat(path)
            du = shutil.disk_usage(path)
        except OSError:
            continue
        key = (st.st_dev, du.total)
        if key in seen:
            seen[key]["names"].append(name)
            continue
        seen[key] = {"names": [name], "path": path, "total": du.total, "used": du.used, "free": du.free}
        out.append(seen[key])
    return out


def summary() -> dict:
    return {"libraries": libraries(), "biggest": biggest(), "other": other(), "activity": activity(), "disks": disks()}
