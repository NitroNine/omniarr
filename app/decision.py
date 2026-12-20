"""Decides which releases are acceptable for a movie / episode set and ranks them,
following the same rules Radarr/Sonarr use with TRaSH quality profiles."""
from __future__ import annotations

import contextvars
import datetime
import json
from dataclasses import dataclass, field

from . import db, trash
from .parser import ParsedRelease, audio_rank, dual_audio, normalize_title, not_english, parse
from .services.newznab import Release


# Set while a search was asked for by hand (a title's Search button, interactive search, Wanted → Cutoff unmet
# "Search all"). Without it, an existing file is only upgraded when setting `upgrades_automatic` is on
# (2026-12-02, the owner: "only upgrade the quality if requested on existing TV shows or movies").
UPGRADE_REQUESTED: contextvars.ContextVar[bool] = contextvars.ContextVar("upgrade_requested", default=False)


def upgrades_now() -> bool:
    return bool(db.setting("upgrades_automatic") or UPGRADE_REQUESTED.get())


@dataclass
class Decision:
    release: Release
    parsed: ParsedRelease
    quality: str
    rank: int | None
    score: int
    custom_formats: list[str]
    accepted: bool = True
    reasons: list[str] = field(default_factory=list)
    episode_ids: list[int] = field(default_factory=list)
    dual_reason: str | None = None  # rejected as dual audio: allowed when nothing English-only is acceptable
    fallback: bool = False  # accepted only because nothing passed TRaSH's score minimum (see _allow_low_score)
    step: int = 0  # quality chain: 0 = the movie's own profile, 1.. = QUALITY_CHAIN[step-1] (see _quality_chain)
    audio: int = 0  # setting `audio_first`: parser.audio_rank, ranks right after the video quality (0 = setting off)

    def other_reasons(self) -> list[str]:
        return [r for r in self.reasons if r != self.dual_reason]

    def reject(self, why: str):
        self.accepted = False
        self.reasons.append(why)

    def sort_key(self):
        return (self.fallback, self.step, self.rank if self.rank is not None else 999, -self.audio, -self.score,
                -(self.parsed.revision), -(self.release.size or 0))

    def to_dict(self) -> dict:
        r = self.release
        return {
            "title": r.title, "guid": r.guid, "link": r.link, "indexer": r.indexer, "indexer_id": r.indexer_id,
            "size": r.size, "age_days": round(r.age_days, 1) if r.age_days is not None else None,
            "grabs": r.grabs, "quality": self.quality, "score": self.score,
            "custom_formats": self.custom_formats, "accepted": self.accepted, "reasons": self.reasons,
            "episode_ids": self.episode_ids,
        }


def library_key(kind: str, tier: str) -> str:
    return f"{'movies' if kind == 'movie' else 'tv'}_{tier}"


def profile_for(kind: str, tier: str, apply_overrides: bool = True, item: dict | None = None) -> trash.Profile:
    """The TRaSH profile for a library, with the user's quality limits applied:
    which qualities are allowed (floor/ceiling), the upgrade-until cutoff,
    whether upgrades happen at all, and the custom-format score cutoff.

    `item` (a movies / series row) with its own `profile` uses that TRaSH profile instead; of the library's
    limits only "upgrades on/off" and the score cutoff carry over (the quality lists belong to the library's profile)."""
    s = db.get_settings()
    own = (item or {}).get("profile")
    key = own or s[f"profile_{library_key(kind, tier)}"]
    st = trash.ensure_loaded()
    if own and own not in st.profiles[trash._app(kind)]:
        key = s[f"profile_{library_key(kind, tier)}"]  # that profile is gone from TRaSH: back to the library's
        own = None
    p = st.build_profile(kind, key, s.get("trash_score_set") or "default")
    if kind == "tv" and (item or {}).get("prefer_x265"):
        p = _prefer_x265(p, st)
    ov = (s.get("quality_overrides") or {}).get(library_key(kind, tier)) or {}
    if own:
        ov = {k: v for k, v in ov.items() if k in ("upgrades", "cutoff_score")}
    if not apply_overrides or not ov:
        return p
    import copy
    p.items = copy.deepcopy(p.items)
    if ov.get("allowed"):
        allowed = set(ov["allowed"])
        for it in p.items:
            it["allowed"] = it["name"] in allowed
    if ov.get("cutoff"):
        p.cutoff = ov["cutoff"]
    allowed_items = [it for it in p.items if it.get("allowed")]
    if allowed_items and not any(it["name"] == p.cutoff and it.get("allowed") for it in p.items) \
            and not any(p.cutoff in it.get("items", []) and it.get("allowed") for it in p.items):
        p.cutoff = allowed_items[0]["name"]  # cutoff must be an allowed quality: use the best allowed
    if ov.get("upgrades") is False:
        p.upgrade_allowed = False
    if ov.get("cutoff_score") not in (None, ""):
        p.cutoff_format_score = int(ov["cutoff_score"])
    return p


# A show set to "Prefer x265 1080p" (2026-12-02, the owner: small HEVC WEB releases like Vyndros's are fine for
# some shows): TRaSH's x265 (HD) penalty (-10000) becomes a bonus above any other release's score, so x265 wins.
X265_BONUS = 5000


def _prefer_x265(p: trash.Profile, st) -> trash.Profile:
    import copy
    p = copy.copy(p)
    cfs = st.cfs[trash._app(p.kind)]
    p.format_scores = {tid: (X265_BONUS if (cfs.get(tid) and cfs[tid].name.lower().startswith("x265")) else sc)
                       for tid, sc in p.format_scores.items()}
    return p


def _blocklisted(rel: Release) -> bool:
    return bool(db.one("SELECT 1 FROM blocklist WHERE release_title=? OR (guid IS NOT NULL AND guid=?)",
                       (rel.title, rel.guid)))


def _size_ok(d: Decision, profile: trash.Profile, runtime: int, n_eps: int = 1) -> None:
    lim = profile.quality_size.get(d.quality)
    if not lim or not runtime or not d.release.size:
        return
    mb_per_min = d.release.size / 1024 / 1024 / max(n_eps, 1) / runtime
    if mb_per_min < float(lim.get("min", 0)):
        d.reject(f"Too small ({mb_per_min:.1f} MB/min < {lim['min']})")
    mx = float(lim.get("max", 0) or 0)
    if mx and mx < 1000 and mb_per_min > mx:
        d.reject(f"Too large ({mb_per_min:.1f} MB/min > {mx})")


# Best to worst, whatever a profile allows (TRaSH profiles list the qualities they don't allow in no useful order).
# Movie and TV names for the same thing share a rank.
_ORDER = [["Remux-2160p", "Bluray-2160p Remux"], ["Bluray-2160p"], ["WEBDL-2160p"], ["WEBRip-2160p"], ["HDTV-2160p"],
          ["Remux-1080p", "Bluray-1080p Remux"], ["Bluray-1080p"], ["WEBDL-1080p"], ["WEBRip-1080p"], ["HDTV-1080p"],
          ["Bluray-720p"], ["WEBDL-720p"], ["WEBRip-720p"], ["HDTV-720p"], ["Bluray-576p"], ["Bluray-480p"],
          ["WEBDL-480p"], ["WEBRip-480p"], ["DVD-R"], ["DVD"], ["SDTV"], ["DVDSCR"], ["REGIONAL"], ["TELECINE"],
          ["TELESYNC"], ["CAM"], ["WORKPRINT"]]
_GLOBAL = {name: i for i, names in enumerate(_ORDER) for name in names}


def quality_order(quality: str | None, profile: trash.Profile | None = None) -> int | None:
    """Overall rank of a quality (lower is better), or of a profile group such as "WEB 2160p" (its best member)."""
    if not quality:
        return None
    if quality in _GLOBAL:
        return _GLOBAL[quality]
    for item in (profile.items if profile else []):
        if item["name"] == quality:
            ranks = [_GLOBAL[q] for q in item.get("items", []) if q in _GLOBAL]
            return min(ranks) if ranks else None
    return None


def worse_quality(kind: str, item: dict, new: str | None, old: str | None) -> bool:
    """True when a download of quality `new` is a step down from the existing `old` file. Qualities in the same
    profile group (TRaSH's "WEB 1080p" = WEBDL + WEBRip) are equal, as in the search, where the custom-format
    score decides between them; the overall order is only used when the profile doesn't rank both."""
    if not new or not old:
        return False
    try:
        p = profile_for(kind, item["tier"], item=item)
        rn, ro = p.quality_rank(new), p.quality_rank(old)
    except Exception:  # noqa: BLE001 - no profile: fall back to the overall order
        rn = ro = None
    if rn is not None and ro is not None:
        return rn > ro
    gn, go = quality_order(new), quality_order(old)
    return gn is not None and go is not None and gn > go


def _upgrade_check(d: Decision, profile: trash.Profile, quality: str | None, score: int | None) -> None:
    """Existing file present: only accept real upgrades, until cutoff is reached."""
    if not quality:
        return
    if not (profile.upgrade_allowed and db.setting("upgrades_enabled")):
        d.reject("Already have a file (upgrades disabled)")
        return
    if profile.quality_rank(quality) is None:
        # The file is a quality this profile doesn't allow (e.g. a Remux kept in a "Bluray + WEB" library).
        # Only replace it with something better overall, and never once it's at or above the profile's cutoff.
        g_cur, g_cut, g_new = quality_order(quality), quality_order(profile.cutoff, profile), quality_order(d.quality)
        if g_cur is not None:
            if g_cut is not None and g_cur <= g_cut:
                d.reject(f"Existing {quality} is already as good as this library's goal ({profile.cutoff})")
                return
            if g_new is None or g_new >= g_cur:
                d.reject(f"Not better than the existing {quality}")
                return
    cur_rank = profile.quality_rank(quality)
    cur_rank = 999 if cur_rank is None else cur_rank
    cur_score = score or 0
    cutoff_rank = profile.cutoff_rank()
    quality_met = cur_rank <= cutoff_rank
    if quality_met and cur_score >= profile.cutoff_format_score:
        d.reject("Existing file already meets cutoff")
        return
    if d.rank is None:
        return
    if (d.rank < cur_rank and not quality_met) or \
            (d.rank <= cur_rank and d.score >= cur_score + profile.min_upgrade_format_score):
        if not upgrades_now():  # a real upgrade, but only grabbed when asked for
            d.reject("Would upgrade the existing file: only when you search this title")
        return
    d.reject(f"Not an upgrade over existing {quality} ({cur_score})")


def evaluate(rel: Release, kind: str, profile: trash.Profile) -> Decision:
    p = parse(rel.title)
    quality = p.quality_name(kind)
    score, cfs = trash.score_release(profile, p)
    d = Decision(rel, p, quality, profile.quality_rank(quality), score, cfs)
    if d.rank is None:
        d.reject(f"Quality {quality} not allowed in {profile.name}")
    if score < profile.min_format_score:
        d.reject(f"Custom format score {score} below minimum {profile.min_format_score}")
    if _blocklisted(rel):
        d.reject("Blocklisted")
    if db.setting("english_only"):
        why = not_english(rel.title)
        if why:
            d.reject(f"Not English-only ('{why}')")
            if dual_audio(rel.title):
                d.dual_reason = d.reasons[-1]
    return d


def _allow_dual(out: list[Decision]) -> None:
    """Movies: accept dual-audio releases that fail nothing else, when no English-only release is acceptable."""
    for d in out:
        if not d.accepted and d.dual_reason and not d.other_reasons():
            d.accepted = True
            d.reasons = []
            d.dual_reason = None


# Custom formats that mean the file isn't the plain movie / episode at all: never grabbed, even as a fallback.
NEVER_CFS = {"BR-DISK", "3D", "Extras", "Upscaled", "AV1"}


def _low_score_only(d: Decision) -> bool:
    return (not d.accepted and bool(d.reasons) and all(r.startswith("Custom format score") for r in d.reasons)
            and not NEVER_CFS.intersection(d.custom_formats or []))


def _allow_low_score(out: list[Decision]) -> None:
    """Nothing acceptable for an item: take a release whose only fault is TRaSH's custom-format score (x265 at
    1080p, a group TRaSH ranks low...) rather than nothing (2026-12-02, the owner: "grab it anyway"). It still has to
    be an allowed quality, English, the right title, not blocklisted and a sensible size. Episodes: only for
    episodes no acceptable release covers. Such a file is replaced only when you search the title again."""
    covered = {eid for d in out if d.accepted for eid in (d.episode_ids or [0])}
    for d in out:
        if _low_score_only(d) and not covered.intersection(d.episode_ids or [0]):
            d.accepted, d.fallback = True, True
            d.reasons = [f"Below TRaSH's score minimum ({d.score}), taken because nothing better was found"]


def _title_matches(parsed_name: str, *titles: str | None) -> bool:
    n = normalize_title(parsed_name)
    if not n:
        return False
    for t in titles:
        if t and normalize_title(t) == n:
            return True
    return False


# ----------------------------------------------------------------- movies --
# Quality chain (2026-12-06, the owner: "look for each quality until it finds it"): a 4K movie on Remux only 2160p
# whose search finds no acceptable 4K Remux takes the first of these that has an acceptable release, each judged
# by TRaSH's profile for that quality (its scores and size limits). Such a movie's file is below Remux, so it is
# upgraded automatically (RSS + the daily search) until the Remux arrives, whatever `upgrades_automatic` says.
CHAIN_PROFILE = "remux-only-2160p"
QUALITY_CHAIN = [("Bluray-2160p", "uhd-bluray-web"), ("WEB 2160p", "uhd-bluray-web"), ("Remux-1080p", "remux-only-1080p"),
                 ("Bluray-1080p", "hd-bluray-web"), ("WEB 1080p", "hd-bluray-web")]
CHAIN_LABEL = {"Bluray-2160p": "4K Bluray", "WEB 2160p": "4K WEB", "Remux-1080p": "1080p Remux",
               "Bluray-1080p": "1080p Bluray", "WEB 1080p": "1080p WEB"}


def chain_applies(movie: dict) -> bool:
    if movie.get("tier") != "uhd":
        return False
    return (movie.get("profile") or db.setting("profile_movies_uhd")) == CHAIN_PROFILE


def chain_upgrade(movie: dict) -> bool:
    """A Remux-only 4K movie holding a lower file (a quality-chain grab): keep upgrading it automatically."""
    if not (chain_applies(movie) and movie.get("file_quality")):
        return False
    p = profile_for("movie", "uhd", item=movie)  # quality only: a Remux below TRaSH's score goal isn't a chain file
    have, goal = quality_order(movie["file_quality"], p), quality_order(p.cutoff, p)
    return have is not None and goal is not None and have > goal


def _step_profile(quality: str, key: str) -> trash.Profile | None:
    import copy
    st = trash.ensure_loaded()
    if key not in st.profiles[trash._app("movie")]:
        return None
    p = st.build_profile("movie", key, db.setting("trash_score_set") or "default")
    p.items = copy.deepcopy(p.items)
    for it in p.items:
        it["allowed"] = it["name"] == quality
    if not any(it["allowed"] for it in p.items):
        return None
    p.cutoff = quality
    return p


def _movie_checks(d: Decision, movie: dict, profile: trash.Profile) -> None:
    p, rel = d.parsed, d.release
    if p.season is not None and p.episodes:
        d.reject("Looks like a TV episode")
    if not _title_matches(p.clean_name, movie["title"], movie.get("original_title")) and not (
            rel.imdb_id and movie.get("imdb_id") and rel.imdb_id.lstrip("t") == movie["imdb_id"].lstrip("t")):
        d.reject(f"Title mismatch ('{p.clean_name}')")
    if p.year and movie.get("year") and abs(p.year - movie["year"]) > 1:
        d.reject(f"Year mismatch ({p.year})")
    _size_ok(d, profile, movie.get("runtime") or 0)


def _quality_chain(movie: dict, releases: list[Release], out: list[Decision], main: trash.Profile) -> None:
    """No acceptable 4K Remux: accept releases of the first lower quality in QUALITY_CHAIN that has any, and only
    ones better than the file already there."""
    cur = quality_order(movie.get("file_quality"))
    if movie.get("file_quality") and not (main.upgrade_allowed and db.setting("upgrades_enabled")):
        return
    for n, (quality, key) in enumerate(QUALITY_CHAIN, 1):
        prof = _step_profile(quality, key)
        if not prof:
            continue
        g = quality_order(quality, prof)
        if cur is not None and g is not None and g >= cur:
            return  # the file is already this good: nothing lower is worth grabbing
        found = {}
        for i, rel in enumerate(releases):
            d = evaluate(rel, "movie", prof)
            _movie_checks(d, movie, prof)
            if d.accepted:
                d.step = n
                d.reasons = [f"No 4K Remux found: {CHAIN_LABEL[quality]} is the best available"]
                found[i] = d
        if found:
            for i, d in found.items():
                out[i] = d
            return


def _audio_first(out: list[Decision]) -> None:
    """Setting `audio_first` (2026-12-20, the owner): among releases of the same video quality the best audio wins,
    before TRaSH's score (see parser.audio_rank). Off = 0 for all, the usual order."""
    if db.setting("audio_first"):
        for d in out:
            d.audio = audio_rank(d.release.title)


def decide_movie(movie: dict, releases: list[Release], dual_fallback: bool = True) -> list[Decision]:
    """dual_fallback: a dual-audio release may be grabbed when nothing English-only is acceptable (searches;
    RSS only sees a few releases, so it waits for English-only ones). The quality chain is also searches only."""
    chain = chain_applies(movie)
    token = UPGRADE_REQUESTED.set(True) if chain and chain_upgrade(movie) else None
    try:
        profile = profile_for("movie", movie["tier"], item=movie)
        out = []
        for rel in releases:
            d = evaluate(rel, "movie", profile)
            _movie_checks(d, movie, profile)
            _upgrade_check(d, profile, movie.get("file_quality"), movie.get("file_score"))
            out.append(d)
        if dual_fallback and chain and not any(d.accepted for d in out):
            _quality_chain(movie, releases, out, profile)
        if dual_fallback and not any(d.accepted for d in out):
            _allow_dual(out)
        if dual_fallback and not any(d.accepted for d in out):
            _allow_low_score(out)
        _audio_first(out)
    finally:
        if token is not None:
            UPGRADE_REQUESTED.reset(token)
    return sorted(out, key=lambda x: (not x.accepted, x.sort_key()))


# --------------------------------------------------------------- episodes --
def decide_episodes(series: dict, episodes: list[dict], releases: list[Release], fallback: bool = True) -> list[Decision]:
    """`episodes` = the episodes we're looking for (wanted). Releases are mapped
    onto them; a release covering any non-wanted / already-good episode is
    only accepted if every covered episode benefits."""
    profile = profile_for("tv", series["tier"], item=series)
    all_eps = db.q("SELECT * FROM episodes WHERE series_id=?", (series["id"],))
    by_se = {(e["season"], e["episode"]): e for e in all_eps}
    by_date = {e["air_date"]: e for e in all_eps if e.get("air_date")}
    by_abs = {e["absolute"]: e for e in all_eps if e.get("absolute")}
    wanted_ids = {e["id"] for e in episodes}
    today = datetime.datetime.now(datetime.timezone.utc).date().isoformat()  # same clock as wanted_episodes
    from .naming import strip_year
    out = []
    for rel in releases:
        d = evaluate(rel, "tv", profile)
        p = d.parsed
        if not (_title_matches(p.clean_name, series["title"], strip_year(series["title"]),
                               f"{strip_year(series['title'])} {series.get('year') or ''}")
                or (rel.tvdb_id and rel.tvdb_id == series["tvdb_id"])):
            d.reject(f"Series mismatch ('{p.clean_name}')")
        _name_clash_check(d, rel, series)
        covered: list[dict] = []
        if p.full_season and (p.season is not None or p.complete_series):
            if p.complete_series:  # every season of the show (specials aren't in these packs)
                covered = [e for e in all_eps if e["season"] > 0]
            else:
                seasons = set(p.seasons or [p.season])
                covered = [e for e in all_eps if e["season"] in seasons]
            # An episode counts as aired only once its date has come, not merely because it has one.
            if covered and any(not e.get("air_date") or e["air_date"] > today for e in covered):
                d.reject("Pack covers episodes that haven't aired yet" if p.seasons or p.complete_series
                         else "Season pack for a season that hasn't finished airing")
        elif p.season is not None and p.episodes:
            covered = [by_se[(p.season, n)] for n in p.episodes if (p.season, n) in by_se]
        elif p.air_date and p.air_date in by_date:
            covered = [by_date[p.air_date]]
        elif series.get("series_type") == "anime":
            import re
            m = re.search(r"(?:^|[ ._-])(\d{2,4})(?:v\d)?(?:[ ._-]|$)", p.title)
            if m and int(m.group(1)) in by_abs:
                covered = [by_abs[int(m.group(1))]]
        if not covered:
            d.reject("Could not map release to any episode")
        elif not wanted_ids.intersection(e["id"] for e in covered):
            d.reject("Doesn't contain a wanted episode")
        else:
            d.episode_ids = [e["id"] for e in covered]
            for e in covered:
                if e["file_quality"]:
                    _upgrade_check(d, profile, e["file_quality"], e["file_score"])
                    if not d.accepted:
                        break
            _size_ok(d, profile, series.get("runtime") or 0, len(covered))
        out.append(d)
    if fallback:  # searches; RSS waits for releases that pass (it only sees a few)
        _allow_low_score(out)
    _audio_first(out)
    return sorted(out, key=lambda x: (not x.accepted, x.sort_key()))


def _name_clash_check(d: Decision, rel: Release, series: dict) -> None:
    """Another show has the same name (library.name_clash): the release's year (or indexer show id) must say
    which one it is."""
    if rel.tvdb_id and series.get("tvdb_id"):
        if rel.tvdb_id != series["tvdb_id"]:
            d.reject("Indexer says this is a different show")
        return
    clash, year, ry = series.get("name_clash") or "", series.get("year"), d.parsed.year
    if not year:
        return
    if clash == "remake" and (not ry or abs(ry - year) > 1):
        d.reject(f"Another show is also called {series['title']}: the release must say {year}")
    elif clash == "original" and ry and abs(ry - year) > 1:
        d.reject(f"Year mismatch ({ry}): that's the other show called {series['title']}")


def active_download_for(kind: str, item_id: int) -> dict | None:
    if kind == "movie":
        return db.one("SELECT * FROM downloads WHERE kind='movie' AND movie_id=? AND status IN ('queued','downloading','importing')", (item_id,))
    for dl in db.q("SELECT * FROM downloads WHERE kind='tv' AND status IN ('queued','downloading','importing')"):
        if item_id in json.loads(dl["episode_ids"] or "[]"):
            return dl
    return None
