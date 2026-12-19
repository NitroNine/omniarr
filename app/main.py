"""Omniarr web app: REST API + background scheduler + static UI."""
from __future__ import annotations

import asyncio
import httpx
import base64
import json
import logging
import os
import time
from contextlib import asynccontextmanager

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from . import audiobooks, auth, music, torrents, backup, collections_, db, hallmark, requests_, decision, importer, library, manual_nzb, scanner, search, stats, trash, wanted
from .services import audible, bluray, downloader, metadata, newznab, nzbget
from .services import mediaserver
from .services import qbittorrent as qbt
from .services import deemix, deezer

logging.basicConfig(level=os.environ.get("LOG_LEVEL", "INFO"), format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("omniarr")
logging.getLogger("httpx").setLevel(logging.WARNING)  # its INFO lines print full URLs, indexer API keys included
STATIC = os.path.join(os.path.dirname(__file__), "static")


# ------------------------------------------------------------- scheduler --
_running: dict[str, bool] = {}
_last_run: dict[str, float] = {}

# Standby copy (2026-12-16, the owner: a copy of Tower's Omniarr on Ultra.cc): with OMNIARR_STANDBY=1 nothing is
# searched for, grabbed or added on its own (no RSS, backlog search, music, Hallmark). What you add, search or upload
# by hand still downloads (the owner, 2026-12-16, option 1): the built-in NZBGet (and qBittorrent, torrents being by hand
# anyway, 2026-12-17) run and finished downloads are imported. Metadata refreshes, TRaSH sync and the daily database backup still run.
STANDBY = os.environ.get("OMNIARR_STANDBY", "").strip().lower() in ("1", "true", "yes", "on")
STANDBY_SKIP = {"rss", "missing", "music", "music_refresh", "hallmark"}


async def _job(name: str, coro_fn):
    if _running.get(name):
        return
    _running[name] = True
    try:
        await coro_fn()
    except search.HOLD:
        pass  # disk full or indexer paused: already logged, and the item stays wanted for the next search
    except Exception as e:  # noqa: BLE001
        db.log(f"Task {name} failed: {e}", "error")
    finally:
        _running[name] = False
        _last_run[name] = time.time()


async def _auto_backup():
    await asyncio.to_thread(backup.auto_backup)


async def _refresh_all_series():
    for s in db.q("SELECT id FROM series WHERE last_refresh IS NULL OR last_refresh < datetime('now', ?)",
                  (f"-{int(db.setting('series_refresh_hours'))} hours",)):
        await library.refresh_series(s["id"])


async def _trash_auto():
    synced = db.one("SELECT value FROM settings WHERE key='_trash_synced'")
    hours = int(db.setting("trash_auto_sync_hours") or 0)
    if not synced or (hours and db.one("SELECT ? < datetime('now', ?) old", (synced["value"], f"-{hours} hours"))["old"]):
        await trash.sync()


async def scheduler():
    await asyncio.sleep(3)
    while True:
        s = db.get_settings()
        now = time.time()
        jobs = [
            ("downloader", 30, downloader.ensure),  # keeps the built-in NZBGet running
            ("torrent", 30, qbt.ensure),  # keeps the built-in qBittorrent running
            ("downloads", 15, importer.process_downloads),  # import soon after NZBGet finishes
            ("speed", 30, downloader.record_speed),  # hourly speed log (Activity)
            ("trash", 3600, _trash_auto),
            ("series_refresh", 3600, _refresh_all_series),
            ("collections", 3600, collections_.refresh_due),
            ("movie_refresh", 3600, library.refresh_due_movies),
            ("rss", int(s["rss_interval_minutes"]) * 60, search.rss_sync),
            ("missing", int(s["search_interval_minutes"]) * 60, search.missing_search),
            ("backup", 3600, _auto_backup),
            ("bluray", 6 * 3600, bluray.sync),  # 4K disc release dates (Add → New releases → 4K disc)
            ("music", 30, music.process),  # starts the next wanted album (built-in deemix, one at a time)
            ("music_refresh", 3600, music.refresh_due),  # new releases of followed artists (each every 12 h)
            ("hallmark", 3600, hallmark.sync_due),  # every 6 h while Hallmark auto-add is on  # makes one a day (backup.auto_backup skips if the last is recent)
        ]
        if backup.restoring:  # the database is being swapped
            await asyncio.sleep(2)
            continue
        for name, every, fn in jobs:
            if STANDBY and name in STANDBY_SKIP:
                continue
            resume = name == "missing" and newznab.resume_at and now >= newznab.resume_at  # held searches go now
            if resume:
                newznab.resume_at = 0.0
            if resume or (every > 0 and now - _last_run.get(name, 0) >= every):
                if name in ("rss", "missing") and not trash.ensure_loaded().loaded:
                    continue
                asyncio.create_task(_job(name, fn))
        await asyncio.sleep(10)


@asynccontextmanager
async def lifespan(_app: FastAPI):
    db.connect()
    auth.bootstrap_from_env()
    trash.ensure_loaded()
    try:
        await downloader.ensure()
    except Exception as e:  # noqa: BLE001
        log.warning("Built-in downloader didn't start: %s", e)
    mediaserver.set_loop(asyncio.get_running_loop())
    task = asyncio.create_task(scheduler())
    log.info("Omniarr started — config dir %s%s", db.CONFIG_DIR, " (standby: only what is added by hand downloads)" if STANDBY else "")
    yield
    task.cancel()
    await asyncio.to_thread(downloader.stop)
    await asyncio.to_thread(qbt.stop)


app = FastAPI(title="Omniarr", lifespan=lifespan)


# ------------------------------------------------------------------ auth --
@app.middleware("http")
async def require_login(request: Request, call_next):
    """Every /api call needs a logged-in user; non-admins only get the routes in auth.USER_ROUTES."""
    path = request.url.path
    request.state.user = None
    if path.startswith("/api/") and not path.startswith("/api/auth/") or path in ("/api/auth/me", "/api/auth/logout",
                                                                                   "/api/auth/password"):
        user = auth.user_for_token(request.cookies.get(auth.SESSION_COOKIE))
        if not user and request.headers.get(auth.THEREMIN_HEADER):  # Theremin Web's server: music routes only
            user = auth.user_for_theremin_key(request.headers.get(auth.THEREMIN_HEADER), path)
            if not user:
                return JSONResponse({"detail": "Wrong Omniarr key, or not a music route"}, status_code=401)
        if not user:
            return JSONResponse({"detail": "Please log in", "login": True}, status_code=401)
        if user["role"] != "admin" and not auth.user_may(request.method, path):
            return JSONResponse({"detail": "Only an admin can do that"}, status_code=403)
        request.state.user = user
    resp = await call_next(request)
    if not path.startswith("/api/") and not path.endswith((".png", ".svg", ".ico")):
        # the UI has no build step / versioned file names: make browsers re-check it, so updates show at once
        resp.headers["Cache-Control"] = "no-cache"
    return resp


def _user(request: Request) -> dict:
    return request.state.user


def _is_admin(request: Request) -> bool:
    u = getattr(request.state, "user", None)
    return bool(u and u["role"] == "admin")


@app.exception_handler(PermissionError)
async def forbidden(_req, exc):
    return JSONResponse({"detail": str(exc)}, status_code=403)


@app.exception_handler(search.NoSpace)
async def no_space(_req, exc):
    return JSONResponse({"detail": str(exc)}, status_code=507)


@app.exception_handler(newznab.IndexerBusy)
async def indexer_busy(_req, exc):
    return JSONResponse({"detail": str(exc)}, status_code=429)


@app.exception_handler(newznab.IndexerError)
async def indexer_error(_req, exc):  # e.g. the indexer refused that release's .nzb (409, 404, 410 …)
    return JSONResponse({"detail": f"{exc}. Try another release."}, status_code=502)


@app.exception_handler(metadata.MetadataError)
@app.exception_handler(audible.AudibleError)
@app.exception_handler(nzbget.NZBGetError)
@app.exception_handler(ValueError)
@app.exception_handler(KeyError)
async def friendly_errors(_req, exc):
    msg = exc.args[0] if isinstance(exc, KeyError) and exc.args else str(exc)
    return JSONResponse({"detail": msg}, status_code=400)


@app.get("/health")
def health():
    return {"ok": True}


# ------------------------------------------------------------------ auth --
class LoginIn(BaseModel):
    username: str
    password: str


def _from_local_proxy(request: Request) -> bool:
    """True when the connection comes from this machine or the home network, e.g. Caddy or
    another reverse proxy on the server. Only then are its X-Forwarded-* headers believed."""
    import ipaddress
    try:
        ip = ipaddress.ip_address(request.client.host if request.client else "")
    except ValueError:
        return False
    return ip.is_private or ip.is_loopback


def client_ip(request: Request) -> str:
    """The visitor's address. Behind a reverse proxy (Caddy, Nginx…) it's the address the proxy
    adds last to X-Forwarded-For; otherwise the address connecting to us."""
    direct = request.client.host if request.client else "?"
    fwd = request.headers.get("x-forwarded-for", "")
    if fwd and _from_local_proxy(request):
        last = fwd.split(",")[-1].strip()
        if last:
            return last
    return direct


def _is_https(request: Request) -> bool:
    if os.environ.get("OMNIARR_SECURE_COOKIES", "").lower() in ("1", "true", "yes"):
        return True
    if request.url.scheme == "https":
        return True
    return _from_local_proxy(request) and request.headers.get("x-forwarded-proto", "").split(",")[0].strip() == "https"


def _set_session(resp: JSONResponse, token: str, request: Request) -> JSONResponse:
    # HTTPS-only cookie when reached over HTTPS (e.g. through Caddy); plain http on the LAN keeps working
    resp.set_cookie(auth.SESSION_COOKIE, token, max_age=auth.SESSION_DAYS * 86400, httponly=True, samesite="lax",
                    secure=_is_https(request))
    return resp


@app.get("/api/auth/status")
def auth_status(request: Request):
    return {"setup_needed": auth.user_count() == 0,
            "user": auth.user_for_token(request.cookies.get(auth.SESSION_COOKIE))}


@app.post("/api/auth/setup")
def auth_setup(body: LoginIn, request: Request):
    """First run only: create the admin account."""
    if auth.user_count() > 0:
        raise PermissionError("Setup is already done")
    auth.create_user(body.username, body.password, role="admin")
    token, user = auth.login(body.username, body.password, "setup")
    return _set_session(JSONResponse({"user": user}), token, request)


@app.post("/api/auth/login")
def auth_login(body: LoginIn, request: Request):
    token, user = auth.login(body.username, body.password, client_ip(request))
    return _set_session(JSONResponse({"user": user}), token, request)


@app.post("/api/auth/logout")
def auth_logout(request: Request):
    auth.logout(request.cookies.get(auth.SESSION_COOKIE))
    resp = JSONResponse({"ok": True})
    resp.delete_cookie(auth.SESSION_COOKIE)
    return resp


@app.get("/api/auth/me")
def auth_me(request: Request):
    u = dict(_user(request))
    if u["role"] == "admin":
        u["pending_requests"] = requests_.pending_count()
    return u


@app.post("/api/auth/password")
def auth_password(body: dict, request: Request):
    auth.change_own_password(_user(request), body.get("current", ""), body.get("new", ""))
    return {"ok": True}


# ----------------------------------------------------------------- users --
class UserIn(BaseModel):
    username: str
    password: str
    role: str = "user"
    auto_approve: bool = False
    allow_uhd: bool = False


@app.get("/api/users")
def users_list():
    return auth.list_users()


@app.post("/api/users")
def users_create(body: UserIn):
    return auth.create_user(body.username, body.password, body.role, body.auto_approve, body.allow_uhd)


@app.put("/api/users/{uid}")
def users_update(uid: int, body: dict, request: Request):
    return auth.update_user(uid, body, _user(request))


@app.delete("/api/users/{uid}")
def users_delete(uid: int, request: Request):
    auth.delete_user(uid, _user(request))
    return {"ok": True}


# -------------------------------------------------------------- requests --
@app.get("/api/requests")
def requests_list(request: Request, status: str | None = None):
    return requests_.list_for(_user(request), status)


@app.post("/api/requests")
async def requests_create(body: dict, request: Request):
    return await requests_.create(_user(request), body)


@app.post("/api/requests/{rid}/approve")
async def requests_approve(rid: int, request: Request, body: dict | None = None):
    return await requests_.approve(rid, _user(request), tier=(body or {}).get("tier"))


@app.post("/api/requests/{rid}/decline")
def requests_decline(rid: int, request: Request, body: dict | None = None):
    return requests_.decline(rid, _user(request), (body or {}).get("note"))


@app.delete("/api/requests/{rid}")
def requests_cancel(rid: int, request: Request):
    requests_.cancel(rid, _user(request))
    return {"ok": True}


# -------------------------------------------------------------- settings --
SECRET_KEYS = {"tmdb_api_key", "nzbget_password", "media_server_api_key", "deezer_arl", "theremin_key"}


@app.get("/api/settings/theremin-key")
def get_theremin_key(request: Request):
    """Settings → Music: the key Theremin Web uses (admin login only; the key itself can't read it)."""
    if not _is_admin(request) or not request.cookies.get(auth.SESSION_COOKIE):
        raise PermissionError("Only an admin can do that")
    return {"key": auth.theremin_key()}


@app.post("/api/settings/theremin-key")
def new_theremin_key(request: Request):
    if not _is_admin(request) or not request.cookies.get(auth.SESSION_COOKIE):
        raise PermissionError("Only an admin can do that")
    key = auth.theremin_key(new=True)
    db.log("Music: made a new Theremin Web key (the old one no longer works)")
    return {"key": key}


@app.get("/api/settings")
def get_settings():
    s = db.get_settings()
    out = {k: v for k, v in s.items() if not k.startswith("_")}
    for k in SECRET_KEYS:
        out[k] = "********" if out.get(k) else ""
    out["_trash_synced"] = s.get("_trash_synced")
    return out


@app.put("/api/settings")
async def put_settings(values: dict):
    values = {k: v for k, v in values.items() if not (k in SECRET_KEYS and v == "********") and not k.startswith("_")
              and k != "theremin_key"}  # only made by POST /api/settings/theremin-key
    old_xmas = db.setting("christmas_folder") or ""
    mp3_was = bool(db.setting("music_mp3_fallback"))
    if "christmas_folder" in values:
        v = (values["christmas_folder"] or "").strip()
        if v.startswith("/") and os.path.normpath(v) == os.path.normpath(db.setting("root_movies") or ""):
            raise ValueError("The Christmas folder can't be the movies folder itself")
    db.save_settings(values)
    if "christmas_folder" in values and (values["christmas_folder"] or "") != old_xmas:
        r = await asyncio.to_thread(library.relocate_christmas, old_xmas, values["christmas_folder"] or "")
        if r["errors"]:
            db.log("Some Christmas movies weren't moved: " + "; ".join(r["errors"][:5]), "warn")
    if values.get("music_mp3_fallback") and not mp3_was:  # turned on: fill the gaps of albums short of FLAC tracks
        n = music.fill_with_mp3()
        if n:
            db.log(f"Music: MP3 320 fallback on: {n} album(s) short of FLAC tracks will be tried again")
            asyncio.create_task(_job("music", music.process))
    asyncio.create_task(_job("downloader", downloader.ensure))
    asyncio.create_task(_job("torrent", qbt.ensure))
    return get_settings()


@app.get("/api/trash/profiles")
def trash_profiles():
    st = trash.ensure_loaded()
    return {"movie": st.list_profiles("movie"), "tv": st.list_profiles("tv"),
            "naming": {"movie": st.naming["radarr"], "tv": st.naming["sonarr"]}, "loaded": st.loaded}


@app.post("/api/trash/sync")
async def trash_sync():
    return await trash.sync()


@app.get("/api/trash/profile/{kind}/{tier}")
def trash_profile_detail(kind: str, tier: str):
    p = decision.profile_for(kind, tier)
    st = trash.ensure_loaded()
    app_ = "radarr" if kind == "movie" else "sonarr"
    return {"name": p.name, "cutoff": p.cutoff, "min_format_score": p.min_format_score,
            "cutoff_format_score": p.cutoff_format_score,
            "qualities": [{"name": i["name"], "allowed": i.get("allowed")} for i in p.items],
            "formats": sorted(({"name": st.cfs[app_][t].name, "score": s} for t, s in p.format_scores.items()),
                              key=lambda x: -x["score"])}


# --------------------------------------------------------- quality limits --
@app.get("/api/quality-limits")
def get_quality_limits():
    """Per library: the TRaSH defaults plus the user's overrides."""
    ov = db.setting("quality_overrides") or {}
    out = {}
    for kind in ("movie", "tv"):
        for tier in library.TIERS:
            key = decision.library_key(kind, tier)
            try:
                base = decision.profile_for(kind, tier, apply_overrides=False)
                eff = decision.profile_for(kind, tier)
            except KeyError as e:
                out[key] = {"error": str(e.args[0])}
                continue
            out[key] = {
                "profile": base.name,
                "qualities": [{"name": it["name"], "items": it.get("items", []),
                               "trash_allowed": bool(it.get("allowed")),
                               "allowed": bool(eff_it.get("allowed"))}
                              for it, eff_it in zip(base.items, eff.items)],
                "trash": {"cutoff": base.cutoff, "cutoff_score": base.cutoff_format_score,
                          "upgrades": base.upgrade_allowed, "min_upgrade_score": base.min_upgrade_format_score},
                "effective": {"cutoff": eff.cutoff, "cutoff_score": eff.cutoff_format_score,
                              "upgrades": eff.upgrade_allowed},
                "override": ov.get(key) or {},
            }
    return out


@app.put("/api/quality-limits/{key}")
def put_quality_limits(key: str, body: dict):
    if key not in {decision.library_key(k, t) for k in ("movie", "tv") for t in library.TIERS}:
        raise HTTPException(404)
    ov = dict(db.setting("quality_overrides") or {})
    if body.get("reset"):
        ov.pop(key, None)
    else:
        clean = {}
        if isinstance(body.get("allowed"), list):
            if not body["allowed"]:
                raise ValueError("Allow at least one quality")
            clean["allowed"] = [str(x) for x in body["allowed"]]
        if body.get("cutoff"):
            if "allowed" in clean and body["cutoff"] not in clean["allowed"]:
                raise ValueError("The 'upgrade until' quality must be one of the allowed qualities")
            clean["cutoff"] = str(body["cutoff"])
        if "upgrades" in body:
            clean["upgrades"] = bool(body["upgrades"])
        if body.get("cutoff_score") not in (None, ""):
            clean["cutoff_score"] = int(body["cutoff_score"])
        ov[key] = clean
    db.save_settings({"quality_overrides": ov})
    return get_quality_limits()[key]


# ----------------------------------------------------------- folder picker --
# Admin only (not in auth.USER_ROUTES). Paths are as the container sees them:
# /data is the Data share from the Unraid template.
def _existing_dir(path: str) -> str:
    base = os.path.abspath(path or ("/data" if os.path.isdir("/data") else "/"))
    while not os.path.isdir(base) and base != "/":  # a folder that doesn't exist yet: start at its parent
        base = os.path.dirname(base)
    return base


@app.get("/api/fs/browse")
def browse_folders(path: str = ""):
    base = _existing_dir(path)
    try:
        folders = sorted((e.name for e in os.scandir(base)
                          if e.is_dir(follow_symlinks=True) and not e.name.startswith((".", "@"))), key=str.lower)
    except PermissionError:
        raise HTTPException(403, f"No permission to read {base}")
    return {"path": base, "parent": None if base == "/" else os.path.dirname(base), "folders": folders[:2000]}


@app.post("/api/fs/mkdir")
def make_folder(body: dict):
    parent, name = _existing_dir(body.get("path", "")), (body.get("name") or "").strip()
    if not name or "/" in name or name in (".", ".."):
        raise ValueError("Give the new folder a name (no slashes)")
    new = os.path.join(parent, name)
    os.makedirs(new, exist_ok=True)
    return {"path": new}


# --------------------------------------------------------- library import --
@app.get("/api/import/scan")
def import_scan(kind: str = "movie"):
    if kind not in ("movie", "tv"):
        raise HTTPException(400)
    return scanner.scan(kind)


@app.post("/api/import/match")
async def import_match(body: dict):
    return await scanner.match_many(body.get("items", [])[:50])


@app.post("/api/import")
async def import_start(body: dict):
    if scanner.JOB["running"]:
        raise ValueError("An import is already running")
    items = [i for i in body.get("items", []) if i.get("id")]
    if not items:
        raise ValueError("Nothing selected")
    asyncio.create_task(scanner.run_import(items))
    return {"started": len(items)}


@app.get("/api/import/status")
def import_status():
    return scanner.JOB


@app.post("/api/movies/{mid}/rescan")
async def rescan_movie(mid: int, rename: bool = False):
    return await scanner.rescan_movie(mid, rename=rename)


@app.post("/api/series/{sid}/rescan")
async def rescan_series(sid: int, rename: bool = False):
    return await scanner.rescan_series(sid, rename=rename)


# -------------------------------------------------------------- indexers --
class IndexerIn(BaseModel):
    name: str
    url: str
    apikey: str
    movie_categories: str = "2000"
    tv_categories: str = "5000"
    audio_categories: str = "3030"
    enabled: bool = True
    priority: int = 25


@app.get("/api/indexers")
def list_indexers():
    rows = db.q("SELECT * FROM indexers ORDER BY priority, id")
    for r in rows:
        r["apikey"] = r["apikey"][:4] + "…" if r["apikey"] else ""
        until = newznab.paused_until(r["url"])
        r["paused_for"] = round(until - time.time()) if until else 0
    return rows


@app.post("/api/indexers")
def add_indexer(ix: IndexerIn):
    return {"id": db.insert("indexers", {**ix.model_dump(), "enabled": int(ix.enabled)})}


@app.put("/api/indexers/{iid}")
def edit_indexer(iid: int, ix: dict):
    # an empty or masked ("abcd…") API key means "keep the saved one"
    allowed = {k: v for k, v in ix.items() if k in IndexerIn.model_fields
               and not (k == "apikey" and ("…" in str(v) or not str(v).strip()))}
    for k in ("name", "url"):
        if k in allowed:
            allowed[k] = str(allowed[k]).strip()
            if not allowed[k]:
                raise HTTPException(400, f"The indexer {k} can't be empty")
    if "priority" in allowed:
        allowed["priority"] = int(allowed["priority"])
    if not db.one("SELECT 1 FROM indexers WHERE id=?", (iid,)):
        raise HTTPException(404)
    if "enabled" in allowed:
        allowed["enabled"] = int(bool(allowed["enabled"]))
    db.update("indexers", iid, allowed)
    return {"ok": True}


@app.delete("/api/indexers/{iid}")
def delete_indexer(iid: int):
    db.ex("DELETE FROM indexers WHERE id=?", (iid,))
    return {"ok": True}


@app.post("/api/indexers/caps")
async def indexer_caps(body: dict):
    """Categories offered by an indexer: from the URL and key typed in the form, or a saved
    indexer (id) using its stored key when the key field was left empty."""
    url, key = (body.get("url") or "").strip(), (body.get("apikey") or "").strip()
    if body.get("id") and (not key or "…" in key):
        saved = db.one("SELECT url, apikey FROM indexers WHERE id=?", (int(body["id"]),))
        if not saved:
            raise HTTPException(404)
        url, key = url or saved["url"], saved["apikey"]
    if not url or not key:
        raise HTTPException(400, "Enter the URL and API key first")
    try:
        return await newznab.caps(url, key)
    except Exception as e:  # noqa: BLE001
        raise HTTPException(400, f"Couldn't load categories: {e}") from e


@app.post("/api/indexers/{iid}/test")
async def test_indexer(iid: int):
    ix = db.one("SELECT * FROM indexers WHERE id=?", (iid,))
    if not ix:
        raise HTTPException(404)
    try:
        return {"ok": True, "message": await newznab.test(ix)}
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "message": str(e)}


# ------------------------------------------------- built-in downloader --
class ServerIn(BaseModel):
    name: str = ""
    host: str
    port: int = 563
    ssl: bool = True
    username: str = ""
    password: str = ""
    connections: int = 8
    level: int = 0
    retention: int = 0
    active: bool = True


MASK = "********"


def _server_row(body: dict) -> dict:
    row = {k: v for k, v in body.items() if k in ServerIn.model_fields}
    for k in ("ssl", "active"):
        if k in row:
            row[k] = int(bool(row[k]))
    if row.get("password") == MASK:
        row.pop("password")
    if "host" in row:
        row["host"] = str(row["host"]).strip()
        if not row["host"]:
            raise HTTPException(400, "Server address is required")
    return row


def _reconfigure():
    asyncio.create_task(_job("downloader", downloader.ensure))


@app.get("/api/usenet-servers")
def list_servers():
    return [{**s, "password": MASK if s["password"] else ""} for s in downloader.servers()]


@app.post("/api/usenet-servers")
async def add_server(body: ServerIn):
    sid = db.insert("usenet_servers", _server_row(body.model_dump()))
    _reconfigure()
    return {"id": sid}


@app.put("/api/usenet-servers/{sid}")
async def edit_server(sid: int, body: dict):
    db.update("usenet_servers", sid, _server_row(body))
    _reconfigure()
    return {"ok": True}


@app.delete("/api/usenet-servers/{sid}")
async def delete_server(sid: int):
    db.ex("DELETE FROM usenet_servers WHERE id=?", (sid,))
    _reconfigure()
    return {"ok": True}


@app.post("/api/usenet-servers/test")
async def test_server(body: dict):
    """Test a server as typed in the form, or a saved one (id) with its stored password."""
    if body.get("id"):
        saved = db.one("SELECT * FROM usenet_servers WHERE id=?", (int(body["id"]),)) or {}
        body = {**saved, **{k: v for k, v in body.items() if v != MASK}}
    if not body.get("host"):
        return {"ok": False, "message": "Enter the server address first"}
    try:
        err = await nzbget.test_server(body["host"], body.get("port") or 563, body.get("username", ""),
                                       body.get("password", ""), bool(body.get("ssl")))
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "message": str(e)}
    return {"ok": not err, "message": err or "Connected and logged in"}


@app.post("/api/usenet-servers/copy")
async def copy_servers():
    """One-time move from a separate NZBGet: copy its news servers (using the external
    NZBGet address and login saved in settings)."""
    try:
        found = downloader.parse_servers(await nzbget.call("config", external=True))
    except Exception as e:  # noqa: BLE001
        raise HTTPException(400, f"Couldn't read the other NZBGet's settings: {e}") from e
    have = {(s["host"].lower(), s["username"] or "") for s in downloader.servers()}
    added = [s for s in found if (s["host"].lower(), s["username"] or "") not in have]
    for s in added:
        db.insert("usenet_servers", s)
    _reconfigure()
    return {"found": len(found), "added": len(added)}


@app.get("/api/downloader/status")
async def downloader_status():
    s = db.get_settings()
    out = {"client": s["download_client"], "installed": downloader.installed(), "running": downloader.running(),
           "servers": len(downloader.servers()), "download_dir": downloader.download_dir(),
           "downloads_mapped": os.path.isdir(downloader.DOWNLOADS_MOUNT), "ok": False}
    try:
        st = await nzbget.status()
        out.update(ok=True, version=await nzbget.version(), speed=st.get("DownloadRate", 0),
                   paused=bool(st.get("DownloadPaused")), remaining_mb=st.get("RemainingSizeMB", 0),
                   speed_limit=st.get("DownloadLimit", 0))
    except Exception as e:  # noqa: BLE001
        out["message"] = str(e)
    if s["download_client"] == "builtin":
        out["free"] = downloader.disk_free(downloader.download_dir())
    out["speeds"] = downloader.speed_history()
    return out


@app.get("/api/downloader/speed")
async def downloader_speed():
    """Just the live numbers, for the Activity speed meter (polled every 2 s)."""
    try:
        st = await nzbget.status()
    except Exception:  # noqa: BLE001
        return {"ok": False}
    return {"ok": True, "speed": st.get("DownloadRate", 0), "paused": bool(st.get("DownloadPaused")),
            "remaining_mb": st.get("RemainingSizeMB", 0)}


@app.post("/api/downloader/{action}")
async def downloader_pause(action: str):
    if action not in ("pause", "resume"):
        raise HTTPException(404)
    await nzbget.pause(action == "pause")
    return {"ok": True}


@app.post("/api/nzbget/test")
async def test_nzbget():
    try:
        return {"ok": True, "message": f"NZBGet {await nzbget.version()}"}
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "message": str(e)}


# ---------------------------------------------------------------- movies --
@app.get("/api/lookup/movie")
async def lookup_movie(term: str):
    res = await metadata.search_movies(term)
    have: dict[int, list[str]] = {}
    for r in db.q("SELECT tmdb_id, tier FROM movies ORDER BY tier"):
        have.setdefault(r["tmdb_id"], []).append(r["tier"])
    for r in res:
        r["library_tiers"] = have.get(r["tmdb_id"], [])
        r["in_library"] = len(r["library_tiers"]) == len(library.TIERS)

    # say which of the top results belong to a collection, so the UI can offer "add whole collection"
    async def coll(r):
        try:
            d = await metadata.movie_details(r["tmdb_id"])
            r["collection"] = {"id": d["collection_id"], "name": d["collection_name"]} if d.get("collection_id") else None
        except Exception:  # noqa: BLE001
            r["collection"] = None
    await asyncio.gather(*(coll(r) for r in res[:10]))
    return res


# ------------------------------------------------------------ title pages --
@app.get("/api/info/{kind}/{tmdb_id}")
async def title_info(kind: str, tmdb_id: int, request: Request):
    """TMDB details for a title page (cast, release dates, trailer, …) plus its library state."""
    if kind not in ("movie", "tv"):
        raise HTTPException(400)
    info = dict(await (metadata.movie_info(tmdb_id) if kind == "movie" else metadata.tv_info(tmdb_id)))
    if kind == "movie":
        rows = db.q("SELECT id, tier FROM movies WHERE tmdb_id=? ORDER BY tier", (tmdb_id,))
        d = info["dates"]
        info["available_date"] = library.available_date({"release_date": d.get("theatrical") or d.get("premiere"),
                                                         "digital_release": metadata.home_date(d),
                                                         "physical_release": d.get("physical")})
        match = ("target_id=?", (tmdb_id,))
    else:
        tvdb = info.get("tvdb_id") or -1
        rows = db.q("SELECT id, tier FROM series WHERE tmdb_id=? OR tvdb_id=? ORDER BY tier", (tmdb_id, tvdb))
        match = ("((source='tmdb' AND target_id=?) OR (source='tvdb' AND target_id=?))", (tmdb_id, tvdb))
    info["library"] = rows
    user = _user(request)
    info["requested"] = [r["tier"] for r in db.q(
        f"SELECT tier FROM requests WHERE kind=? AND status='pending' AND {match[0]} AND (? OR user_id=?)",
        (kind, *match[1], user["role"] == "admin", user["id"]))]
    return info


# ------------------------------------------------------------------ people --
@app.get("/api/people")
async def people_search(q: str):
    """People tab: TMDB person search (actors, directors, writers, …)."""
    if not q.strip():
        return []
    return await metadata.search_people(q.strip())


@app.get("/api/people/{pid}")
async def person_page(pid: int, request: Request):
    """A person and every movie / show they're credited on, each with its library state (and pending requests)."""
    data = dict(await metadata.person(pid))
    have = {"movie": {}, "tv": {}}
    for kind, table in (("movie", "movies"), ("tv", "series")):
        for r in db.q(f"SELECT id, tmdb_id, tier FROM {table} WHERE tmdb_id IS NOT NULL ORDER BY tier"):
            have[kind].setdefault(r["tmdb_id"], []).append({"id": r["id"], "tier": r["tier"]})
    user = _user(request)
    asked = {(r["kind"], r["target_id"]) for r in db.q(
        "SELECT kind, target_id FROM requests WHERE status='pending' AND kind IN ('movie','tv') AND IFNULL(source,'tmdb')='tmdb' AND (? OR user_id=?)",
        (user["role"] == "admin", user["id"]))}
    data["credits"] = [{**c, "library": have[c["kind"]].get(c["tmdb_id"], []),
                        "requested": (c["kind"], c["tmdb_id"]) in asked} for c in data["credits"]]
    return data


# --------------------------------------------- discover (streaming services) --
@app.get("/api/providers")
async def providers():
    return {"region": db.setting("streaming_region") or "US", "providers": await metadata.watch_providers()}


@app.get("/api/new/{kind}")
async def new_releases(kind: str, page: int = 1, where: str = "streaming", provider: int | None = None):
    """Add page → New releases: recent movies (streaming / in cinemas / 4K disc) or new TV shows, with library state.
    provider (a streaming service) applies to TV and to streaming movies."""
    if kind not in ("movie", "tv") or where not in (*metadata.MOVIE_WHERE, "home"):
        raise HTTPException(400)
    data = dict(await metadata.new_releases(kind, max(1, page), where, provider))
    table = "movies" if kind == "movie" else "series"
    have: dict[int, list[str]] = {}
    for r in db.q(f"SELECT tmdb_id, tier FROM {table} WHERE tmdb_id IS NOT NULL ORDER BY tier"):
        have.setdefault(r["tmdb_id"], []).append(r["tier"])
    data["results"] = [{**r, "library_tiers": have.get(r["tmdb_id"], [])} for r in data["results"]]
    return data


@app.get("/api/providers/{pid}/{kind}")
async def provider_titles(pid: int, kind: str, page: int = 1, sort: str = "popular", originals: bool = False,
                          released: bool = False, christmas: bool = False):
    if kind not in ("movie", "tv"):
        raise HTTPException(400)
    prov = next((p for p in await metadata.watch_providers() if p["id"] == pid), None)
    if pid == 0 and kind == "movie":  # the Christmas tab: every service
        data = await metadata.discover_christmas_all(released)
    elif christmas and kind == "movie":
        data = await metadata.discover_christmas(pid, prov["name"] if prov else "", sort, released)
    else:
        data = await metadata.discover(kind, pid, page, sort, prov["name"] if (originals and prov) else None, released)
    if kind == "movie":
        have = {r["tmdb_id"]: r["id"] for r in db.q("SELECT id, tmdb_id FROM movies")}
    else:
        have = {r["tmdb_id"]: r["id"] for r in db.q("SELECT id, tmdb_id FROM series WHERE tmdb_id IS NOT NULL")}
    hm = set(json.loads(db.setting("hallmark_seen") or "[]")) if pid == 0 else set()
    for r in data["results"]:
        r["library_id"] = have.get(r["tmdb_id"])
        if pid == 0:  # Christmas tab: what the Hallmark tab covers
            r["hallmark"] = r["tmdb_id"] in hm or any("hallmark" in s.lower() for s in r.get("services", []))
    data["provider"] = prov
    return data


class AddSeriesTmdb(BaseModel):
    tmdb_id: int
    tier: str = "hd"
    monitor: str = "all"
    search: bool = True


@app.post("/api/series/from-tmdb")
async def add_series_from_tmdb(body: AddSeriesTmdb):
    return await add_series(AddSeries(tmdb_id=body.tmdb_id, tier=body.tier, monitor=body.monitor, search=body.search))


# ------------------------------------------------------------ collections --
@app.get("/api/lookup/collection")
async def lookup_collection(term: str):
    res = await metadata.search_collections(term)
    saved = {(c["source"], c["tmdb_id"]) for c in db.q("SELECT source, tmdb_id FROM collections")}
    for r in res:
        r["saved"] = (r["source"], r["id"]) in saved
    return res


@app.get("/api/collection/{source}/{cid}")
async def collection_details(source: str, cid: int):
    return await collections_.details(source, cid)


class AddCollection(BaseModel):
    source: str = "collection"
    tmdb_id: int
    tier: str = "hd"
    tmdb_ids: list[int] | None = None
    monitor: bool = True
    search: bool = True


@app.post("/api/collections")
async def add_collection(body: AddCollection):
    return await collections_.add(body.source, body.tmdb_id, body.tier, body.tmdb_ids, body.monitor, body.search)


@app.get("/api/collections")
def list_collections():
    return collections_.list_all()


@app.put("/api/collections/{cid}")
def edit_collection(cid: int, body: dict):
    data = {}
    if "monitored" in body:
        data["monitored"] = int(bool(body["monitored"]))
    if body.get("tier") in (*library.TIERS, "both"):
        data["tier"] = body["tier"]  # applies to movies added from now on
    db.update("collections", cid, data)
    return {"ok": True}


@app.post("/api/collections/{cid}/refresh")
async def refresh_collection(cid: int):
    return {"added": await collections_.refresh(cid)}


@app.delete("/api/collections/{cid}")
def delete_collection(cid: int):
    db.ex("DELETE FROM collections WHERE id=?", (cid,))  # movies stay in the library
    return {"ok": True}


# --------------------------------------------------------- Hallmark tab --
class HallmarkIn(BaseModel):
    auto: bool | None = None
    tier: str | None = None


@app.get("/api/hallmark")
async def hallmark_page():
    return await hallmark.page()


@app.put("/api/hallmark")
async def hallmark_settings(body: HallmarkIn):
    upd = {}
    if body.tier is not None:
        library.tiers_of(body.tier)
        upd["hallmark_tier"] = body.tier
    if body.auto is not None:
        upd["hallmark_auto"] = body.auto
    db.save_settings(upd)
    if body.auto:  # turning it on adds what's there now
        return await hallmark.sync()
    return {"added": []}


@app.post("/api/hallmark/sync")
async def hallmark_sync():
    return await hallmark.sync(force=True)


class AddMovie(BaseModel):
    tmdb_id: int
    tier: str = "hd"
    monitored: bool = True
    search: bool = True
    christmas: bool = False  # into the Christmas folder
    profile: str | None = None  # own quality profile; empty = the library's


@app.post("/api/movies")
async def add_movie(body: AddMovie):
    """tier: hd | uhd | both. Adds the versions that aren't in the library yet."""
    prof = _check_profile("movie", body.profile)
    added = await library.add_movie_tiers(body.tmdb_id, body.tier, body.monitored, christmas=body.christmas)
    for m in added:
        if prof and _profile_fits(prof, m["tier"]):
            db.update("movies", m["id"], {"profile": prof})
            m["profile"] = prof
    for m in added:
        if body.search and body.monitored:  # whatever TMDB's dates say: the indexers decide
            asyncio.create_task(_job(f"search-movie-{m['id']}", lambda mid=m["id"]: search.search_movie(mid)))
    return {**added[0], "added": [{"id": m["id"], "tier": m["tier"]} for m in added]}


@app.get("/api/movies")
def list_movies():
    rows = db.q("SELECT * FROM movies ORDER BY title")
    active = {r["movie_id"]: r for r in db.q(
        "SELECT movie_id, status, progress FROM downloads WHERE kind='movie' AND status IN ('queued','downloading','importing')")}
    got = {r["movie_id"]: r["t"] for r in db.q(
        "SELECT movie_id, MAX(updated) t FROM downloads WHERE kind='movie' AND status='imported' GROUP BY movie_id")}
    for r in rows:
        r["download"] = active.get(r["id"])
        r["available"] = library.movie_available(r)
        r["downloaded"] = got.get(r["id"])  # for "Recently downloaded"
    return rows


@app.get("/api/movies/{mid}")
def get_movie(mid: int, request: Request = None):
    m = db.one("SELECT * FROM movies WHERE id=?", (mid,))
    if not m:
        raise HTTPException(404)
    m["versions"] = _versions("movie", m)
    if request is not None and not _is_admin(request):
        m["file_path"] = bool(m["file_path"]) or None
        m["history"], m["path"] = [], ""
        return m
    m["history"] = db.q("SELECT * FROM downloads WHERE kind='movie' AND movie_id=? ORDER BY id DESC", (mid,))
    m["path"] = library.movie_dir(m)
    return m


def _versions(kind: str, item: dict) -> list[dict]:
    out = []
    for v in library.versions(kind, item):
        if kind == "movie":
            have, total = int(bool(v["file_path"])), 1
        else:
            c = db.one("SELECT SUM(file_path IS NOT NULL) have, SUM(season>0 AND air_date<=date('now')) aired "
                       "FROM episodes WHERE series_id=?", (v["id"],))
            have, total = c["have"] or 0, c["aired"] or 0
        out.append({"id": v["id"], "tier": v["tier"], "monitored": v["monitored"], "have": have, "total": total,
                    "file_quality": v.get("file_quality")})
    return out


@app.put("/api/movies/{mid}")
def edit_movie(mid: int, body: dict):
    if "tier" in body:
        library.change_tier("movie", mid, body["tier"])
    if "monitored" in body:
        db.update("movies", mid, {"monitored": int(bool(body["monitored"]))})
    if "christmas" in body:
        library.set_christmas(mid, bool(body["christmas"]))
    if "profile" in body:
        db.update("movies", mid, {"profile": _check_profile("movie", body["profile"])})
    return get_movie(mid)


def _profile_fits(key: str | None, tier: str) -> bool:
    """With tier 'both', one picked profile mustn't put a 2160p profile on the 1080p version (or the reverse)."""
    k = (key or "").lower()
    return not (("2160p" in k and tier != "uhd") or (("1080p" in k or "720p" in k) and tier == "uhd"))


def _check_profile(kind: str, key: str | None) -> str | None:
    """A title's own quality profile: a TRaSH profile key, or empty = the library's."""
    if not key:
        return None
    if key not in {p["key"] for p in trash.ensure_loaded().list_profiles(kind)}:
        raise HTTPException(400, f"Unknown quality profile '{key}'")
    return key


@app.get("/api/profiles/{kind}/{tier}")
def title_profiles(kind: str, tier: str):
    """The choices for a title's quality: the library's profile (the default) and every TRaSH profile."""
    kind = "movie" if kind == "movie" else "tv"
    lib = db.setting(f"profile_{decision.library_key(kind, tier)}")
    return {"library": lib, "profiles": trash.ensure_loaded().list_profiles(kind)}


@app.delete("/api/movies/{mid}")
def delete_movie(mid: int, delete_files: bool = False):
    """Removes this version; the other version (if any) and its files stay."""
    library.delete_version("movie", mid, delete_files)
    return {"ok": True}


@app.post("/api/movies/{mid}/search")
async def search_movie(mid: int, interactive: bool = False):
    decision.UPGRADE_REQUESTED.set(True)  # asked for by hand: may replace the existing file
    return await search.search_movie(mid, auto_grab=not interactive)


# ---------------------------------------------------------------- series --
@app.get("/api/lookup/series")
async def lookup_series(term: str):
    res = await metadata.search_series(term)
    rows = db.q("SELECT tvdb_id, tmdb_id, tier FROM series ORDER BY tier")
    for r in res:
        r["library_tiers"] = sorted({x["tier"] for x in rows if (r.get("tvdb_id") and x["tvdb_id"] == r["tvdb_id"])
                                     or (r.get("tmdb_id") and x["tmdb_id"] == r["tmdb_id"])})
        r["in_library"] = len(r["library_tiers"]) == len(library.TIERS)
    return res


class AddSeries(BaseModel):
    tvdb_id: int | None = None
    tmdb_id: int | None = None
    tier: str = "hd"
    monitor: str = "all"
    search: bool = True
    profile: str | None = None  # own quality profile; empty = the library's
    prefer_x265: bool = False  # take small x265 (HEVC) 1080p releases first


@app.post("/api/series")
async def add_series(body: AddSeries):
    """tier: hd | uhd | both. monitor 'same' copies episode monitoring from the other version."""
    prof = _check_profile("tv", body.profile)
    added = await library.add_series_tiers(body.tvdb_id, body.tier, body.monitor, tmdb_id=body.tmdb_id)
    for s in added:
        if prof and _profile_fits(prof, s["tier"]):
            db.update("series", s["id"], {"profile": prof})
        if body.prefer_x265:
            db.update("series", s["id"], {"prefer_x265": 1})
    for s in added:
        if body.search and body.monitor != "none":
            asyncio.create_task(_job(f"search-series-{s['id']}", lambda sid=s["id"]: search.search_series(sid)))
    return {**added[0], "added": [{"id": s["id"], "tier": s["tier"]} for s in added]}


@app.get("/api/series")
def list_series():
    rows = db.q("""SELECT s.*,
        (SELECT COUNT(*) FROM episodes e WHERE e.series_id=s.id AND e.season>0 AND e.air_date<=date('now')) AS aired,
        (SELECT COUNT(*) FROM episodes e WHERE e.series_id=s.id AND e.file_path IS NOT NULL) AS have,
        (SELECT MAX(air_date) FROM episodes e WHERE e.series_id=s.id AND e.air_date<=date('now')) AS last_aired,
        (SELECT MIN(air_date) FROM episodes e WHERE e.series_id=s.id AND e.air_date>date('now')) AS next_airing,
        (SELECT SUM(file_size) FROM episodes e WHERE e.series_id=s.id AND e.file_path IS NOT NULL) AS size,
        (SELECT MAX(d.updated) FROM downloads d WHERE d.kind='tv' AND d.series_id=s.id AND d.status='imported') AS downloaded
        FROM series s ORDER BY title""")
    return rows


@app.get("/api/series/{sid}")
def get_series(sid: int, request: Request = None):
    s = db.one("SELECT * FROM series WHERE id=?", (sid,))
    if not s:
        raise HTTPException(404)
    s["versions"] = _versions("tv", s)
    s["episodes"] = db.q("SELECT * FROM episodes WHERE series_id=? ORDER BY season DESC, episode DESC", (sid,))
    s["path"] = library.series_dir(s)
    active = {}
    for dl in db.q("SELECT * FROM downloads WHERE kind='tv' AND series_id=? AND status IN ('queued','downloading','importing')", (sid,)):
        import json
        for eid in json.loads(dl["episode_ids"] or "[]"):
            active[eid] = {"status": dl["status"], "progress": dl["progress"]}
    for e in s["episodes"]:
        e["download"] = active.get(e["id"])
    if request is not None and not _is_admin(request):
        s["path"] = ""
        for e in s["episodes"]:
            e["file_path"] = bool(e["file_path"]) or None
    return s


@app.put("/api/series/{sid}")
def edit_series(sid: int, body: dict):
    if "tier" in body:
        library.change_tier("tv", sid, body["tier"])
    if "monitored" in body:
        db.update("series", sid, {"monitored": int(bool(body["monitored"]))})
    if "series_type" in body:
        db.update("series", sid, {"series_type": body["series_type"]})
    if "profile" in body:
        db.update("series", sid, {"profile": _check_profile("tv", body["profile"])})
    if "prefer_x265" in body:
        db.update("series", sid, {"prefer_x265": int(bool(body["prefer_x265"]))})
    return {"ok": True}


@app.put("/api/episodes/monitor")
def monitor_episodes(body: dict):
    ids = body.get("ids", [])
    for i in ids:
        db.update("episodes", int(i), {"monitored": int(bool(body.get("monitored")))})
    return {"ok": True}


class BulkDelete(BaseModel):
    ids: list[int]  # any version's id: the whole title (1080p and 4K) is removed
    delete_files: bool = False


async def _bulk_delete(kind: str, body: BulkDelete) -> dict:
    table = "movies" if kind == "movie" else "series"
    col = "movie_id" if kind == "movie" else "series_id"
    ids: set[int] = set()
    for i in body.ids:
        item = db.one(f"SELECT * FROM {table} WHERE id=?", (i,))
        if item:
            ids |= {v["id"] for v in library.versions(kind, item)}
    for dl in db.q(f"SELECT * FROM downloads WHERE {col} IN ({','.join('?' * len(ids))}) "
                   "AND status IN ('queued','downloading','importing','import_failed')", tuple(ids)) if ids else []:
        try:
            await nzbget.delete(dl["nzbget_id"])
        except Exception:  # noqa: BLE001
            pass
        db.ex("UPDATE downloads SET status='failed', message='Removed with the title', updated=datetime('now') "
              "WHERE id=?", (dl["id"],))
    titles = set()
    # 4K first: with a shared folder, the last version removed takes the folder with it
    for i in sorted(ids, key=lambda x: (db.one(f"SELECT tier FROM {table} WHERE id=?", (x,)) or {}).get("tier") != "uhd"):
        row = db.one(f"SELECT title FROM {table} WHERE id=?", (i,))
        if row:
            titles.add(row["title"])
            await asyncio.to_thread(library.delete_version, kind, i, body.delete_files)
    return {"removed": len(titles), "versions": len(ids)}


class BulkMonitor(BaseModel):
    ids: list[int]  # any version's id: every version of the title changes
    monitored: bool


def _bulk_monitor(kind: str, body: BulkMonitor) -> dict:
    table = "movies" if kind == "movie" else "series"
    ids: set[int] = set()
    for i in body.ids:
        item = db.one(f"SELECT * FROM {table} WHERE id=?", (i,))
        if item:
            ids |= {v["id"] for v in library.versions(kind, item)}
    for i in ids:
        db.update(table, i, {"monitored": int(body.monitored)})
    return {"changed": len(ids)}


class BulkProfile(BaseModel):
    ids: list[int]  # any version's id
    profile: str | None = None  # TRaSH profile key; empty = each library's own
    tier: str | None = None  # only the 1080p (hd) or 4K (uhd) versions; empty = every version


def _bulk_profile(kind: str, body: BulkProfile) -> dict:
    table = "movies" if kind == "movie" else "series"
    key = _check_profile(kind, body.profile)
    ids: set[int] = set()
    for i in body.ids:
        item = db.one(f"SELECT * FROM {table} WHERE id=?", (i,))
        if item:
            ids |= {v["id"] for v in library.versions(kind, item) if not body.tier or v["tier"] == body.tier}
    for i in ids:
        db.update(table, i, {"profile": key})
    return {"changed": len(ids)}


@app.post("/api/movies/profile")
def profile_movies(body: BulkProfile):
    return _bulk_profile("movie", body)


@app.post("/api/series/profile")
def profile_series_bulk(body: BulkProfile):
    return _bulk_profile("tv", body)


@app.post("/api/movies/monitor")
def monitor_movies(body: BulkMonitor):
    return _bulk_monitor("movie", body)


@app.post("/api/series/monitor")
def monitor_series_bulk(body: BulkMonitor):
    return _bulk_monitor("tv", body)


@app.post("/api/movies/delete")
async def delete_movies(body: BulkDelete):
    return await _bulk_delete("movie", body)


@app.post("/api/series/delete")
async def delete_series_bulk(body: BulkDelete):
    return await _bulk_delete("tv", body)


@app.delete("/api/series/{sid}")
def delete_series(sid: int, delete_files: bool = False):
    """Removes this version; the other version (if any) and its files stay."""
    library.delete_version("tv", sid, delete_files)
    return {"ok": True}


@app.post("/api/series/{sid}/refresh")
async def refresh_series(sid: int):
    await library.refresh_series(sid)
    return {"ok": True}


@app.post("/api/series/{sid}/search")
async def search_series(sid: int, season: int | None = None, episode_id: int | None = None, interactive: bool = False):
    decision.UPGRADE_REQUESTED.set(True)
    return await search.search_series(sid, season=season, episode_id=episode_id, auto_grab=not interactive)


# ----------------------------------------------------- manual grab / queue --
class GrabIn(BaseModel):
    kind: str
    item_id: int
    guid: str
    title: str
    link: str
    indexer: str = ""
    indexer_id: int = 0
    size: int = 0
    episode_ids: list[int] = []


@app.post("/api/grab")
async def manual_grab(body: GrabIn):
    rel = newznab.Release(title=body.title, guid=body.guid, link=body.link, size=body.size,
                          indexer=body.indexer, indexer_id=body.indexer_id)
    it = db.one(f"SELECT tier, profile FROM {'movies' if body.kind == 'movie' else 'series'} WHERE id=?", (body.item_id,)) or {}
    prof = decision.profile_for(body.kind, it["tier"], item=it)
    d = decision.evaluate(rel, body.kind, prof)
    d.episode_ids = body.episode_ids
    if body.kind == "movie":
        return {"id": await search.grab(d, "movie", movie_id=body.item_id)}
    return {"id": await search.grab(d, "tv", series_id=body.item_id)}


# ------------------------------------------------------------ audiobooks --
def _with_state(books: list[dict]) -> list[dict]:
    """Search results: is the book tracked in Omniarr, already in the audiobooks folder, or requested?"""
    state = audiobooks.library_state([b["asin"] for b in books])
    pending = {r["source"] for r in db.q("SELECT source FROM requests WHERE kind='audiobook' AND status='pending'")}
    for b in books:
        st = state.get(b["asin"])
        b["library"] = st
        b["in_folder"] = bool(st and st["have"]) or (not st and bool(audiobooks.found_in_folder(b)))
        b["requested"] = b["asin"] in pending
    return books


@app.get("/api/audiobooks/lookup")
async def audiobook_lookup(term: str):
    return _with_state(await audible.search(term))


@app.get("/api/audiobooks/genres")
def audiobook_genres():
    return [{"key": k, "label": label} for k, label, _path in audible.GENRES]


@app.get("/api/audiobooks/discover")
async def audiobook_discover(genre: str = ""):
    if genre and genre not in {g[0] for g in audible.GENRES}:
        raise HTTPException(400, "Unknown genre")
    rows = await audible.discover(genre or None)
    return [{**r, "items": _with_state([dict(b) for b in r["items"]])} for r in rows]


@app.get("/api/audiobooks/book/{asin}")
async def audiobook_info(asin: str):
    return _with_state([dict(await audible.get_book(asin.upper()))])[0]


@app.get("/api/audiobooks")
def audiobook_list():
    return {"books": audiobooks.list_all(), "root": audiobooks.root(), "region": audible.region()}


@app.post("/api/audiobooks")
async def audiobook_add(body: dict):
    return await audiobooks.add(str(body.get("asin") or ""), search=bool(body.get("search", True)))


@app.get("/api/audiobooks/{bid}")
def audiobook_get(bid: int):
    b = audiobooks.get(bid)
    if not b:
        raise HTTPException(404)
    b["history"] = db.q("SELECT * FROM downloads WHERE kind='audiobook' AND audiobook_id=? ORDER BY id DESC LIMIT 20", (bid,))
    b["path"] = os.path.join(audiobooks.root(), b["folder"]) if b["folder"] else None
    return b


@app.put("/api/audiobooks/{bid}")
def audiobook_edit(bid: int, body: dict):
    if not audiobooks.get(bid):
        raise HTTPException(404)
    if "monitored" in body:
        db.update("audiobooks", bid, {"monitored": int(bool(body["monitored"]))})
    if body.get("missing"):  # files gone or wanted again: forget the folder so it's searched for
        db.update("audiobooks", bid, {"folder": None, "last_search": None})
    return audiobooks.get(bid)


@app.delete("/api/audiobooks/{bid}")
def audiobook_delete(bid: int, files: bool = False):
    audiobooks.remove(bid, delete_files=files)
    return {"ok": True}


@app.post("/api/audiobooks/{bid}/search")
async def audiobook_search(bid: int, auto: bool = True):
    """auto=true: search and grab the best match; auto=false: just list the releases (pick one by hand)."""
    return await audiobooks.search_book(bid, auto_grab=auto)


@app.post("/api/audiobooks/{bid}/grab")
async def audiobook_grab(bid: int, body: dict):
    b = audiobooks.get(bid)
    if not b:
        raise HTTPException(404)
    if not body.get("link") or not body.get("title"):
        raise HTTPException(400, "Missing release")
    return {"id": await audiobooks.grab(b, body)}


# ------------------------------------------------------- backup / restore --
@app.get("/api/backup")
async def download_backup():
    name, data = await asyncio.to_thread(backup.make_backup)
    return Response(data, media_type="application/zip", headers={"Content-Disposition": f'attachment; filename="{name}"'})


@app.get("/api/backups")
def list_backups():
    return backup.list_backups()


@app.get("/api/backups/{name}")
def get_stored_backup(name: str):
    try:
        data = backup.stored(name)
    except ValueError as e:
        raise HTTPException(404, str(e)) from None
    return Response(data, media_type="application/zip", headers={"Content-Disposition": f'attachment; filename="{name}"'})


@app.post("/api/backups/now")
async def backup_now():
    path = await asyncio.to_thread(backup.auto_backup, True)
    return {"name": os.path.basename(path)} if path else {"name": None}


@app.post("/api/restore")
async def restore_backup(request: Request):
    data = await request.body()
    if len(data) > 2 * 1024 ** 3:
        raise HTTPException(413, "That file is too big to be an Omniarr backup")
    try:
        return await backup.restore(data)
    except ValueError as e:
        raise HTTPException(400, str(e)) from None


class NzbIn(BaseModel):
    name: str
    data: str  # the .nzb file (or a .zip of .nzb files), base64
    kind: str
    item_id: int | None = None


@app.post("/api/nzb")
async def upload_nzb(body: NzbIn):
    try:
        nzb = base64.b64decode(body.data, validate=False)
        if manual_nzb.is_zip(nzb):
            return await manual_nzb.add_zip(nzb, body.kind, body.item_id)
        return await manual_nzb.add(body.name, nzb, body.kind, body.item_id)
    except ValueError as e:
        raise HTTPException(400, str(e)) from None


@app.get("/api/nzb/guess")
def guess_nzb(kind: str, name: str):
    item = manual_nzb.guess(kind, manual_nzb.release_name(name, b""))
    return {"item_id": item["id"] if item else None}


# ---------------------------------------------------------- media server --
@app.post("/api/media-server/test")
async def media_server_test():
    try:
        return await mediaserver.test()
    except mediaserver.MediaServerError as e:
        return {"ok": False, "message": str(e)}


@app.post("/api/media-server/scan")
async def media_server_scan_all():
    """Scan the movie and TV folders now (Settings button)."""
    roots = [r for r in (db.setting("root_movies"), db.setting("root_tv"), db.setting("christmas_folder")) if r and r.startswith("/")]
    sent = await mediaserver.scan(roots)
    return {"ok": bool(sent), "sent": sent}


# ----------------------------------------------------------------- music --
def _music_err(e: Exception):
    if isinstance(e, ValueError):
        raise HTTPException(404 if "not found" in str(e).lower() else 400, str(e))
    if isinstance(e, (deezer.DeezerError, httpx.HTTPError)):
        raise HTTPException(502, f"Deezer: {e}")
    raise e


@app.get("/api/music")
def music_library():
    return {"artists": music.artists(), "root": music.root(), "folders": music.library_folders(),
            "quality": db.setting("music_quality") or "flac", "types": sorted(music.wanted_types()),
            "ready": bool((db.setting("deezer_arl") or "").strip()) and not deemix.available(),
            "problem": deemix.available() or (None if (db.setting("deezer_arl") or "").strip() else "No Deezer ARL set (Settings → Music)")}


@app.get("/api/music/search")
async def music_search(term: str):
    try:
        artists, albums, songs = await asyncio.gather(deezer.search_artists(term), deezer.search_albums(term),
                                                      deezer.search_tracks(term))
    except Exception as e:  # noqa: BLE001
        _music_err(e)
    tracked = {r["deezer_id"]: r for r in db.q("SELECT deezer_id, id, monitored FROM music_artists")}
    for a in artists:
        t = tracked.get(a["deezer_id"])
        a["tracked"] = bool(t)
        a["monitored"] = bool(t and t["monitored"])
    busy = music.song_states([s["deezer_id"] for s in songs])
    for s in songs:
        d = busy.get(s["deezer_id"])
        s["state"] = d["status"] if d else ""
        s["progress"] = d["progress"] if d else 0
    return {"artists": artists, "albums": music.annotate(albums), "songs": songs}


@app.get("/api/music/discover")
async def music_discover():
    out = []
    for title, fn in (("Deezer editors' picks", deezer.editors_picks), ("Top albums on Deezer", deezer.chart_albums)):
        try:
            out.append({"title": title, "items": music.annotate(await fn())})
        except Exception as e:  # noqa: BLE001
            out.append({"title": title, "items": [], "error": str(e)})
    return out


@app.get("/api/music/artist/{deezer_id}")
async def music_artist(deezer_id: int):
    try:
        return await music.artist_page(deezer_id)
    except Exception as e:  # noqa: BLE001
        _music_err(e)


@app.get("/api/music/album/{deezer_id}")
async def music_album(deezer_id: int):
    try:
        a = await deezer.album(deezer_id)
    except Exception as e:  # noqa: BLE001
        _music_err(e)
    a = music.annotate([a])[0]
    # each song: in the album folder already, or waiting / downloading on its own
    folder = a.get("folder") or music.find_album(a.get("artist") or "", a["title"])
    have = await asyncio.to_thread(music.songs_in, folder)
    busy = music.song_states([t["id"] for t in a["track_list"] if t.get("id")])
    for t in a["track_list"]:
        d = busy.get(t.get("id"))
        t["state"] = d["status"] if d else "have" if music.norm(t["title"] or "") in have else ""
        t["progress"] = d["progress"] if d else 0
    row = db.one("SELECT * FROM music_albums WHERE deezer_id=?", (deezer_id,))
    art = music._artist_row(a.get("artist_id") or 0)
    a["genre_tag"] = (row or {}).get("genre")  # picked for this album
    a["artist_genre"] = (art or {}).get("genre")  # picked for the band
    a["genre_choices"] = music.genres()
    return a


class GenreIn(BaseModel):
    genre: str | None = None


@app.put("/api/music/album/{deezer_id}/genre")
async def music_album_genre(deezer_id: int, body: GenreIn):
    """The genre tag for an album (empty = the band's, else Deezer's); files in the library are retagged now."""
    try:
        return await music.set_album_genre(deezer_id, body.genre)
    except Exception as e:  # noqa: BLE001
        _music_err(e)


class FolderGenreIn(BaseModel):
    path: str
    genre: str | None = None


@app.put("/api/music/folder/genre")
async def music_folder_genre(body: FolderGenreIn):
    """Genre tag by folder (album or artist folder in the music folder), for albums Omniarr didn't download."""
    try:
        return await music.set_folder_genre(body.path, body.genre)
    except Exception as e:  # noqa: BLE001
        _music_err(e)


@app.put("/api/music/artist/{deezer_id}/genre")
async def music_artist_genre(deezer_id: int, body: GenreIn):
    """The band's genre tag: its albums without their own are retagged now, and new downloads get it."""
    try:
        return await music.set_artist_genre(deezer_id, body.genre)
    except Exception as e:  # noqa: BLE001
        _music_err(e)


class ArtistIn(BaseModel):
    deezer_id: int
    monitor: str = "new"  # new | all | none


@app.post("/api/music/artists")
async def music_add_artist(body: ArtistIn):
    try:
        r = await music.add_artist(body.deezer_id, body.monitor)
        if body.monitor in ("all", "missing"):
            asyncio.create_task(_job("music", music.process))
        return r
    except Exception as e:  # noqa: BLE001
        _music_err(e)


@app.put("/api/music/artists/{aid}")
async def music_edit_artist(aid: int, body: dict):
    if not db.one("SELECT 1 FROM music_artists WHERE id=?", (aid,)):
        raise HTTPException(404)
    if "monitored" in body:
        db.update("music_artists", aid, {"monitored": int(bool(body["monitored"]))})
    if body.get("want_all"):  # want every missing album of the wanted types (one edition each)
        music.want_missing(aid)
        asyncio.create_task(_job("music", music.process))
    return music.artist_state(aid)


@app.delete("/api/music/artists/{aid}")
def music_remove_artist(aid: int):
    music.remove_artist(aid)
    return {"ok": True}


class AlbumIn(BaseModel):
    deezer_id: int
    download: bool = True


@app.post("/api/music/albums")
async def music_add_album(body: AlbumIn):
    try:
        row = await music.add_album(body.deezer_id, body.download)
    except Exception as e:  # noqa: BLE001
        _music_err(e)
    asyncio.create_task(_job("music", music.process))
    return row


class SongIn(BaseModel):
    deezer_id: int


@app.post("/api/music/songs")
async def music_add_song(body: SongIn):
    try:
        r = await music.add_song(body.deezer_id)
    except Exception as e:  # noqa: BLE001
        _music_err(e)
    if r["state"] == "queued":
        asyncio.create_task(_job("music", music.process))
    return r


class AlbumsRemoveIn(BaseModel):
    deezer_ids: list[int]
    delete_files: bool = False


@app.post("/api/music/albums/remove")
async def music_remove_albums(body: AlbumsRemoveIn):
    """Albums that aren't this artist's (Deezer mixes same-name artists): never downloaded again, files deleted if asked."""
    ids = []
    for did in body.deezer_ids[:500]:
        row = db.one("SELECT id FROM music_albums WHERE deezer_id=?", (did,))
        if not row:  # an artist not in Omniarr yet: keep the album on record so it stays removed
            try:
                row = await music.add_album(did, download=False)
            except Exception as e:  # noqa: BLE001
                _music_err(e)
            row = {"id": row["id"]}
        ids.append(row["id"])
    return await music.remove_albums(ids, body.delete_files)


@app.post("/api/music/albums/{album_id}/restore")
def music_restore_album(album_id: int):
    if not db.one("SELECT 1 FROM music_albums WHERE id=?", (album_id,)):
        raise HTTPException(404)
    return music.restore_album(album_id)


@app.put("/api/music/albums/{album_id}")
async def music_edit_album(album_id: int, body: dict):
    if not db.one("SELECT 1 FROM music_albums WHERE id=?", (album_id,)):
        raise HTTPException(404)
    row = music.set_album(album_id, bool(body.get("wanted", True)))
    if row.get("wanted"):
        asyncio.create_task(_job("music", music.process))
    return row


@app.get("/api/music/login")
async def music_login():
    """Who the Deezer ARL in Settings logs in as (never returns the ARL)."""
    try:
        return await deezer.check_arl((db.setting("deezer_arl") or "").strip())
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "error": f"Couldn't reach Deezer: {e}"}


# -------------------------------------------------------------- torrents --
def _torrent_error(e: Exception):
    raise HTTPException(400 if isinstance(e, ValueError) else 503, str(e)) from None


@app.get("/api/torrents")
async def list_torrents():
    out = {"installed": qbt.installed(), "enabled": qbt.enabled(), "running": qbt.running(), "dir": qbt.save_dir(),
           "free": qbt.disk_free(), "torrents": [], "error": None}
    try:
        out["torrents"] = await torrents.listing()
        out["transfer"] = await qbt.transfer()
    except qbt.TorrentError as e:
        out["error"] = str(e)
    return out


class TorrentIn(BaseModel):
    magnet: str | None = None
    data: str | None = None  # a .torrent file, base64
    filename: str = ""
    kind: str | None = None  # movie | tv | None (link later)
    item_id: int | None = None


@app.post("/api/torrents")
async def add_torrent(body: TorrentIn):
    try:
        data = base64.b64decode(body.data, validate=False) if body.data else None
        return await torrents.add(body.magnet, data, body.filename, body.kind, body.item_id)
    except (ValueError, qbt.TorrentError) as e:
        _torrent_error(e)


@app.get("/api/torrents/guess")
def guess_torrent(kind: str, name: str = "", magnet: str = ""):
    name = name or qbt.magnet_name(magnet)
    item = torrents.guess(kind, name)
    return {"item_id": item["id"] if item else None, "name": name}


class LinkIn(BaseModel):
    kind: str
    item_id: int | None = None


@app.post("/api/torrents/{h}/link")
async def link_torrent(h: str, body: LinkIn):
    try:
        t = await qbt.get(h)
        if not t:
            raise ValueError("That torrent isn't in the torrent client")
        res = torrents.link(h, t.get("name") or h, t.get("total_size") or t.get("size") or 0, body.kind, body.item_id)
    except (ValueError, qbt.TorrentError) as e:
        _torrent_error(e)
    asyncio.create_task(_job("downloads", importer.process_downloads))  # already finished: import now
    return res


@app.delete("/api/torrents/{h}/link")
def unlink_torrent(h: str):
    torrents.unlink(h)
    return {"ok": True}


@app.post("/api/torrents/{h}/{action}")
async def torrent_action(h: str, action: str):
    if action not in ("stop", "start"):
        raise HTTPException(404)
    try:
        await qbt.pause(h, action == "stop")
    except qbt.TorrentError as e:
        _torrent_error(e)
    return {"ok": True}


@app.delete("/api/torrents/{h}")
async def delete_torrent(h: str, files: bool = False):
    try:
        await qbt.delete(h, files)
    except qbt.TorrentError as e:
        _torrent_error(e)
    torrents.unlink(h)
    return {"ok": True}


@app.get("/api/queue")
def get_queue(limit: int = 200):
    rows = db.q("""SELECT d.*, m.title AS movie_title, s.title AS series_title, a.title AS audiobook_title,
        ma.title AS music_title FROM downloads d
        LEFT JOIN movies m ON m.id=d.movie_id LEFT JOIN series s ON s.id=d.series_id
        LEFT JOIN audiobooks a ON a.id=d.audiobook_id LEFT JOIN music_albums ma ON ma.id=d.music_album_id
        ORDER BY d.id DESC LIMIT ?""", (limit,))
    return rows


@app.post("/api/queue/{did}/retry-import")
async def retry_import(did: int):
    dl = db.one("SELECT * FROM downloads WHERE id=?", (did,))
    if dl and dl.get("music_album_id"):  # music: download the album again (deemix keeps the tracks it has)
        await music.retry(dl["music_album_id"])
        return {"ok": True}
    if dl and dl.get("music_track_id"):  # a single song: queue it again
        music.retry_song(did)
        asyncio.create_task(_job("music", music.process))
        return {"ok": True}
    await importer.retry_import(did)
    return {"ok": True}


@app.delete("/api/queue/{did}")
async def remove_download(did: int, blocklist: bool = False):
    dl = db.one("SELECT * FROM downloads WHERE id=?", (did,))
    if not dl:
        raise HTTPException(404)
    if dl.get("torrent_hash"):  # a hand-added torrent: unlink only, the torrent itself stays (Activity → Torrents)
        db.ex("UPDATE downloads SET status='removed', message='Unlinked' WHERE id=?", (did,))
        return {"ok": True}
    if dl.get("music_album_id"):  # music: stop deemix and don't want the album any more
        music.cancel(did)
        db.update("music_albums", dl["music_album_id"], {"wanted": 0})
        return {"ok": True}
    if dl.get("music_track_id"):  # a single song: stop deemix / take it out of the line
        music.cancel(did)
        return {"ok": True}
    if dl["status"] in ("queued", "downloading"):
        try:
            await nzbget.delete(dl["nzbget_id"])
        except nzbget.NZBGetError:
            pass
    if blocklist:
        await importer.fail_download(dl, "Removed by user", research=True)
    else:
        db.ex("UPDATE downloads SET status='removed' WHERE id=?", (did,))
    return {"ok": True}


@app.get("/api/blocklist")
def get_blocklist():
    return db.q("SELECT * FROM blocklist ORDER BY id DESC")


@app.delete("/api/blocklist/{bid}")
def del_blocklist(bid: int):
    db.ex("DELETE FROM blocklist WHERE id=?", (bid,))
    return {"ok": True}


# ---------------------------------------------------------------- system --
@app.get("/api/status")
def status():
    return {
        "standby": STANDBY,
        "trash_loaded": trash.ensure_loaded().loaded,
        "trash_synced": (db.one("SELECT value FROM settings WHERE key='_trash_synced'") or {}).get("value"),
        "tasks": {k: {"running": _running.get(k, False), "last_run": v} for k, v in _last_run.items()},
        "counts": {
            "movies": db.one("SELECT COUNT(*) c FROM movies")["c"],
            "series": db.one("SELECT COUNT(*) c FROM series")["c"],
            "wanted_movies": db.one("SELECT COUNT(*) c FROM movies WHERE monitored=1 AND file_path IS NULL")["c"],
            "audiobooks": db.one("SELECT COUNT(*) c FROM audiobooks")["c"],
            "queue": db.one("SELECT COUNT(*) c FROM downloads WHERE status IN ('queued','downloading','importing')")["c"],
        },
    }


@app.get("/api/events")
def events(limit: int = 200):
    return db.q("SELECT * FROM events ORDER BY id DESC LIMIT ?", (limit,))


# ---------------------------------------------------------- wanted / calendar --
@app.get("/api/wanted/{which}")
def wanted_list(which: str, kind: str = "", tier: str = "", q: str = "", page: int = 1, size: int = 50):
    return {**wanted.page(which, kind, tier, q, page, size), "searching": wanted.search_running}


class WantedSearchIn(BaseModel):
    kind: str = ""
    tier: str = ""
    q: str = ""


@app.post("/api/wanted/{which}/search")
async def wanted_search(which: str, body: WantedSearchIn):
    if which not in wanted.WHICH:
        raise HTTPException(404)
    if wanted.search_running:
        return {"started": False, "message": "A search of the Wanted list is already running"}
    n = len([r for r in wanted.items(which, body.kind, body.tier, body.q) if not r["download"]])
    asyncio.create_task(wanted.search_all(which, body.kind, body.tier, body.q))
    return {"started": True, "count": n}


@app.get("/api/stats")
def statistics():
    return stats.summary()


@app.get("/api/calendar")
def calendar(start: str, end: str):
    return wanted.calendar(start, end)


@app.post("/api/tasks/{name}")
async def run_task(name: str):
    fns = {"rss": search.rss_sync, "missing": search.missing_search, "downloads": importer.process_downloads,
           "series_refresh": _refresh_all_series, "trash": trash.sync}
    if name not in fns:
        raise HTTPException(404)
    asyncio.create_task(_job(name, fns[name]))
    return {"started": name}


@app.get("/api/parse")
def parse_release(title: str, kind: str = "movie", tier: str = "hd"):
    """Debug helper: how would this release title be parsed and scored?"""
    from .parser import parse
    p = parse(title)
    prof = decision.profile_for(kind, tier)
    score, cfs = trash.score_release(prof, p)
    return {"parsed": p.__dict__, "quality": p.quality_name(kind), "allowed": prof.quality_rank(p.quality_name(kind)) is not None,
            "score": score, "custom_formats": cfs, "profile": prof.name}


app.mount("/static", StaticFiles(directory=STATIC), name="static")


@app.get("/{path:path}")
def spa(path: str):
    # The page's own links are relative (static/…, api/…) so it also works under a path (Ultra.cc's /omniarr/,
    # 2026-12-16); any other address goes back to the start page with a relative redirect (hash routes do the rest).
    if path.startswith("api/"):
        return JSONResponse({"detail": "Not found"}, status_code=404)
    if path:
        return Response(status_code=307, headers={"Location": "./" + "../" * path.count("/")})
    return FileResponse(os.path.join(STATIC, "index.html"))
