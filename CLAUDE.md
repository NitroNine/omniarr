# Omniarr — notes for Claude

Self-hosted app combining Sonarr + Radarr for the owner's Unraid server. Python 3.12,
FastAPI, SQLite, vanilla-JS UI (no build step). Started in a Claude Code web session and
moved to local; this file carries the context over.

## What it does
- Movies + TV from **TMDB** only (TheTVDB support was removed 2026-11-10; shows still store
  `tvdb_id` from TMDB's external ids for indexer searches and `{tvdb-…}` folder names).
- **TRaSH Guides** synced from GitHub (`app/trash/`): quality profiles, custom formats
  (.NET regexes via the `regex` module), scores, size limits, naming formats.
- **Versions:** each `movies`/`series` row is one version ("tier" hd/uhd); a title can have both
  rows (UNIQUE(tmdb_id, tier)), always sharing the title folder: one root per type, settings
  `root_movies` / `root_tv` (`library.versions/sibling/shares_folder`). Adding takes tier hd | uhd | both.
- **1080p vs 4K libraries** ("tier" hd/uhd) for movies and TV, each with its own root folder
  and TRaSH profile; per-library **quality limits** override (allowed qualities, upgrade-until
  cutoff, upgrades on/off, CF score cutoff) in setting `quality_overrides`.
  A title version can pick its own TRaSH profile (`movies.profile` / `series.profile`, title page Quality menu,
  `decision.profile_for(..., item=row)`); then only the library's upgrades on/off and score cutoff apply.
- **Newznab indexers** + **NZBGet** (JSON-RPC); import with TRaSH naming, blocklist + re-search.
  **Built-in downloader** (default, `download_client=builtin`): NZBGet's official Linux release is baked
  into the image at `/opt/nzbget` (pinned version + sha256 in the Dockerfile). Weekly workflow `nzbget-update.yml` (Mon 09:00 UTC + manual) bumps the pin to the latest stable nzbgetcom release, commits as github-actions[bot] and starts `docker.yml`; Unraid's nightly container auto-update installs it. Weekly `image-refresh.yml` (Mon 10:00 UTC + manual) builds fresh with no cache and compares Python, all Debian packages (MediaInfo, tini, security fixes), pip packages and NZBGet with the published :latest; any difference starts `docker.yml`. Stays on Python 3.12 and inside requirements.txt's ranges. `services/downloader.py`
  renders `/config/nzbget/nzbget.conf` from its template + Omniarr settings (table `usenet_servers`,
  `download_dir` empty = template's `/downloads` mount if present, else `/data/usenet`, speed limit), runs `nzbget -s` on 127.0.0.1:16789 with a
  generated password, restarts it if it dies, `reload`s on settings changes. Grabs are refused (`search.NoSpace`, HTTP 507) unless NZBGet's
  free space covers 2x (queue + release) + `download_min_free_gb`; Import unpacks a nested RAR set (release folder inside the outer archive) with the bundled unrar (`importer.unpack_nested`); disk-full failures (FAILURE/MOVE, WARNING/SPACE, or
  near-zero free) are not blocklisted (`importer.space_failure`). Indexer HTTP goes through `newznab._request`:
  one request at a time per host, 1 s apart; a 429 pauses that host (`IndexerBusy`, Retry-After, "after midnight" = hourly retries, or 60 s doubling to
  15 min) and slows it further. Indexer `priority`: searches ask the lowest number first, backups only while nothing acceptable turned up (`newznab._fan_out(enough=…)`); RSS asks all; a grab skips releases on paused indexers. `search.HOLD` = NoSpace/IndexerBusy: stop grabbing, keep items wanted. API keys are
  redacted in errors and `db.log`. Old installs with an
  NZBGet password migrate to `external`.
- **Hallmark tab** (`app/hallmark.py`, `#/hallmark`): Christmas movies from this year on: Hallmark Channel's Countdown to Christmas schedule from Wikipedia (`services/wikipedia.py`, MediaWiki API, "List of Hallmark Channel Original Movies (2020s)", matched to TMDB by title + year by `metadata.hallmark_schedule`; unmatched ones show as "Not on TMDB yet"), TMDB's Hallmark providers (`metadata.discover_christmas`) plus TMDB's Hallmark production companies (`metadata.hallmark_productions`) and Christmas-tab movies whose US release note names a Hallmark channel (`metadata.hallmark_premieres`); these catch upcoming premieres that aren't on Hallmark+ yet; the tab shows Coming up / Aired; with `hallmark_auto` on, job `hallmark` adds new ones every 6 h in `hallmark_tier` and they download once aired; added ids go in `hallmark_seen` so removed ones stay removed.
- **Christmas** (`movies.christmas`, setting `christmas_folder`: a full path = its own root (folder = title folder only), a name = subfolder of root_movies; changing it runs `library.relocate_christmas`): added from the Christmas/Hallmark tabs or the movie page switch (`library.set_christmas` moves the folder); NZBGet category `nzbget_category_christmas`; scanner looks one level into it. Christmas tab = `#/christmas` → `renderProvider(0)` → `metadata.discover_christmas_all` (keywords + US TV premieres, with services), Hide Hallmark.
- **English only** (setting `english_only`, default on): `parser.not_english` rejects releases whose tags after the title name another language or MULTI/Multi-Audio/Dual Audio/DL/dubbed. Exception: a dual/multi-audio release (`parser.dual_audio`, not dubbed) is accepted in movie searches (not TV) when no English-only release is acceptable; not from RSS or for the backup-indexer check (`dual_fallback=False`).
- **Season packs** (2026-12-02, from Sonarr v5): `parser` reads multi-season packs (`S01-S03`, `S01.S02`, `Season 1-4`, → `seasons`)
  and "Complete Series" (`complete_series`, every season > 0); `decide_episodes` maps them onto all those episodes and rejects any
  pack with an episode not aired yet (air date after today, not merely dated). Import maps each file by its own SxxEyy.
- **Below-score fallback** (2026-12-02, the owner: "grab it anyway"): when a search finds nothing acceptable for a
  movie / episode, a release whose only fault is TRaSH's custom-format score minimum is taken (`decision._allow_low_score`,
  `Decision.fallback`, sorts after every passing release); still an allowed quality, English, right title/year, size
  limits, not blocklisted; never `NEVER_CFS` (BR-DISK, 3D, Extras, Upscaled, AV1). Searches only: RSS and the
  backup-indexer check pass `fallback=False` / `dual_fallback=False`. Same name clash check and name-compare: exact
  alphanumerics (Star Wars: Clone Wars ≠ Star Wars: The Clone Wars).
- **Prefer x265 1080p** (2026-12-02, the owner, after replacing Charmed with Vyndros's AMZN WEB-DL HEVC): `series.prefer_x265`,
  a checkbox when adding a show (Add page results + New releases TV, admin) and on the show page. `decision.profile_for`
  turns TRaSH's x265 custom formats (name starts "x265", -10000) into `X265_BONUS` (+5000) for that show, so x265 wins.
- **Same-name shows** (2026-12-02, after the 1998 Charmed's yearless S02/S03 packs were imported as Charmed 2018):
  `series.name_clash` from TMDB on each refresh (`library.name_clash`: 'remake' = an older show has the name → a
  release must carry this show's year ±1; 'original' = only newer ones → a release naming another year is rejected;
  indexer tvdbid, when given, decides). For such shows a season pack holding episodes past the season's last one is
  refused at import (`importer.WrongShow`: deleted, blocklisted, searched again); for other shows the extras are only
  skipped (TMDB numbering can differ).
- **Fake releases** (2026-12-02, from Sonarr v5): `nzbfiles` reads the file names in an .nzb's subjects; `search.grab` refuses one
  listing programs (`nzbfiles.DANGEROUS`: .exe .lnk .scr .bat ...; not .url/.par2) with `search.FakeRelease` (a ValueError),
  blocklists it and the searches move to the next release (uploaded .nzbs are refused, not blocklisted). Programs packed in RARs
  are caught at import (`importer.refuse_programs` → `FakeDownload`): the release folder is deleted (`discard_fake`, only when
  ≥3 levels inside the download folder, else just the program files), blocklisted and searched again.
- **Upgrades only on request** (2026-12-02, the owner: he sometimes adds titles at lower quality on purpose): setting
  `upgrades_automatic` (default off). Off = RSS, the backlog search and re-searches never replace an existing file;
  `decision.UPGRADE_REQUESTED` (contextvar) is set by the title Search endpoints (incl. interactive) and by Wanted →
  Cutoff unmet "Search all", and `library.wanted_episodes` only lists below-goal episodes then. The importer's
  keep-the-better-file check uses `decision.worse_quality` (profile groups, same as the search; WEBDL = WEBRip) and
  blocklists a release it refuses (`importer._block_kept`) so it can't be grabbed daily again.
- **Quality chain** (2026-12-06, the owner: "look for each quality until it finds it"): a 4K movie on Remux only 2160p
  (own profile or `profile_movies_uhd`, `decision.chain_applies`) whose search finds no acceptable 4K Remux takes the first
  of `decision.QUALITY_CHAIN` with an acceptable release: 4K Bluray → 4K WEB → 1080p Remux → 1080p Bluray → 1080p WEB, each
  judged by its TRaSH profile (`_step_profile`), only if better than the file there; searches only (not RSS / backup-indexer
  check). Such a file (below Remux by quality, `chain_upgrade`) is upgraded automatically (RSS + backlog) despite `upgrades_automatic` off.
- **Best audio first** (2026-12-20, the owner: "audio quality paramount"): setting `audio_first` (default off, Settings checkbox), movies
  and TV. `decision._audio_first` sets `Decision.audio` = `parser.audio_rank(title)`, which sorts right after the video quality rank and
  before TRaSH's score (a better video quality still wins; nothing newly accepted or refused). Order: surround (≥5.1, or a DTS/TrueHD/
  Atmos tag without channels) beats 2.0 / mono even lossless FLAC 2.0 (the owner's choice); then the codec: Dolby Atmos of any kind at
  the top (TrueHD Atmos, then DD+/plain Atmos; the owner), DTS:X, TrueHD / DTS-HD MA, PCM / FLAC, DTS-HD HRA, DTS-ES, DTS, DD+, DD, AAC,
  Opus, MP3; then channels. A name stating no audio ranks last (~1/3 of real results). Not used for upgrades of an existing file.
- **Wanted** (`#/wanted`, admin, `app/wanted.py`, `/api/wanted/{missing|cutoff}`): Missing = monitored movies out at home
  (`library.movie_available`) / aired monitored episodes with no file; Cutoff unmet = files where `library.cutoff_met` is false
  (column says whether the quality or the TRaSH score goal is short). Paged server-side (50), filters kind / library / title.
  "Search all shown" = `wanted.search_all` in the background: each movie, each (show, season) once; stops on `search.HOLD`.
- **Calendar** (`#/calendar`, every user, `/api/calendar?start&end`, ≤62 days): episode air dates and movie cinema / digital /
  disc dates for the whole library, one entry per title with each version's state; month grid, a day list on phones; specials off
  by default (localStorage `omniarr-cal-specials`). Movies: "In cinemas" = `movies.cinema_release` (TMDB theatrical; `release_date` is a TV movie's premiere),
  a digital date equal to `tv_release` shows as "TV premiere" (2026-12-05, the owner: Hallmark movies showed twice, as cinema + digital).
- **Stats** (`#/stats`, admin, `app/stats.py`, `/api/stats`): per library (Movies/TV × 1080p/4K) titles, files, size, average per
  movie / per episode and a quality breakdown (a multi-episode file counts once); space on each library folder's disk (same
  filesystem listed once); downloads grabbed / imported / failed in the last 30 days; biggest movies and shows; audiobook and music counts.
- **Manual .nzb upload** (Activity → Upload NZB, `app/manual_nzb.py`, `POST /api/nzb`): Movie/TV choice, title + version
  guessed from the release name (or picked), episodes mapped from SxxEyy; goes through `search.grab(nzb=…)` and normal import.
  A **.zip of .nzb files** (2026-12-18, the owner) is opened server-side (`manual_nzb.add_zip`: every .nzb at any depth, ≤500 files / 500 MB unpacked, each ≤50 MB) and each goes through `add` on its own with the chosen type; one bad .nzb doesn't stop the rest, a full disk does.
  Type **Other** (2026-11-30, the owner): any .nzb, no title: `manual_nzb.add_other` → NZBGet category `nzbget_category_other`
  (default `other`, a built-in category) → `downloads.kind='other'`; when NZBGet finishes the importer marks it
  `completed` ("Saved in …") and moves what's in the release folder loose into completed/other/ (`importer.flatten_other`, 2026-12-18, the owner: no folder per download; clashing names get " (2)"); failures aren't blocklisted or searched.
- **Backup / restore** (`app/backup.py`, Settings → Backup): .zip = SQLite online-backup snapshot of omniarr.db +
  NZBGet queue + manifest; daily auto backup to /config/backups (keep 7); restore stops NZBGet, saves
  `before-restore-*.zip`, swaps the DB (migrations run), the scheduler pauses meanwhile (`backup.restoring`). Media not included.
- **Title pages** `#/title/{movie|tv}/{tmdb_id}` (`/api/info/…`, `metadata.movie_info/tv_info`, 6 h cache):
  cast, crew, release dates (cinema/digital/disc per `streaming_region`, else US), trailer, streaming.
  The backlog search waits for `library.available_date` (first digital/disc/TV-premiere date, else cinema + 90 d);
  adding a title searches right away whatever the dates (owner's wish), and RSS watches every monitored movie;
  job `movie_refresh` re-reads dates daily for monitored movies without a file.
- **Add page → New releases** (`/api/new/{movie|tv}`, `metadata.new_releases`, 6 h cache), most popular first, English only while `english_only`, + Add per card. Movies menu: Streaming (digital release in the last 120 d and now on a subscription service, optional service filter), In cinemas (last 60 d), 4K disc (physical releases of the last 90 d whose TMDB release note says 4K/UHD, `metadata.disc4k_date`, plus 4K discs from Blu-ray.com's New Releases RSS feed, read every 6 h by job `bluray` (`services/bluray.py`, table `bluray_releases`, matched to TMDB by title + year; Blu-ray.com's date wins). Blu-ray.com forbids crawling its pages: only ever read the RSS feed. One page, newest first). Streaming and In cinemas: films first released in the past year only. TV tab: shows first aired in the last 60 d (no news/soap/talk), optional service filter (`provider`).
- **Audiobooks** (2026-11-24, the owner's request: "add Spokarr", option 1 = built in, not Spokarr's container;
  `app/audiobooks.py`, `services/audible.py`, `#/audiobooks`, nav "Audiobooks"): Audible public catalog (setting
  `audible_region`, default us; no account), table `audiobooks` (one row per ASIN, `folder` relative to the root =
  in library), `downloads.kind='audiobook'` + `audiobook_id`, indexer column `audio_categories` (default 3030),
  NZBGet category `nzbget_category_audiobooks`. Release scoring ported from Spokarr (MIT, credited in README):
  title words ≥75 %, narrator +25, author +5, language ±, drama −30, abridged −25, MB/min <0.15 −30; ok = ≥50 and
  right language. Grab best ok release (`search_book`), import moves audio + pictures (CD folders kept) to
  `Author/Series/Book NN - Title` or `Author/Title` (the owner's folder style), cover from Audible if none. Root
  `root_audiobooks`, empty = first existing of /data/media/audiobooks … /data/Audiobooks (Unraid: /data/Audiobooks =
  /mnt/user/media/Audiobooks, which Theremin Web serves since Audiobookshelf was removed 2026-11-24; Theremin
  scans it every 5 min and joins MP3 books into .m4b). Books already in the folder are matched by ASIN in the
  folder name or the title (`library_index`, `_folder_key`). Backlog search includes wanted books (5 per run).
  Requests: kind `audiobook`, `source` = ASIN, target_id 0. Genre menu (2026-11-24, the owner): 10 genres (`audible.GENRES`), each store's category id looked up by name (`categories_num_levels=2`, cached 24 h); `discover(genre)` = that category's best sellers; Audible CA has no adult Action & Adventure → `FALLBACK` Literature & Fiction + keywords "action adventure". Choice remembered per browser (localStorage `omniarr-ab-genre`). Tests `tests/test_audiobooks.py`.
- **Music** (2026-11-27, the owner's request: "add Deemix", built in + artists & new releases; `app/music.py`,
  `services/deezer.py` (public API, no key; `check_arl` for Settings → Music), `services/deemix.py`, `#/music`, admin-only):
  the image builds bambanah/deemix's CLI (pinned `DEEMIX_REF`, one 2 MB bundle at /opt/deemix/deemix.cjs) + Node.js;
  Omniarr runs `node deemix.cjs --path <root>/<Letter> --bitrate flac <album url>` with DEEMIX_DATA_DIR=/config/deemix
  (config.json + login.json written each run from settings `deezer_arl` (secret), `music_quality`). Tables
  `music_artists` (monitored = grab new releases), `music_albums` (wanted, folder, last_try); `downloads.music_album_id`
  rows show in Activity (importer skips them). One album at a time (job `music`, 30 s), into the artist's existing folder when `artist_dir` finds one (loose name match), else <root>/<Letter> with deemix making Artist/; complete = audio files + tracks Deezer lacks at that quality (`deemix.unavailable`; FLAC only unless setting `music_mp3_fallback` (2026-12-10, the owner, default off): then a second deemix pass at 320 fills the gaps, never 128; deemix overwriteFile "e" so it skips tracks present in any format; turning it on re-runs albums short of FLAC tracks, `music.fill_with_mp3`) ≥ Deezer
  track count, else retry after 6 h; an album with no track at that quality gets wanted=0 + "Not in FLAC on Deezer" (state `unavailable`, not retried, skipped by Download all missing). deemix skips existing files (overwriteFile n), so a run killed mid-track leaves a cut-off FLAC that looks fine: `flac_cut_off` (< 160 kbit/s for its STREAMINFO length) files are deleted before and after each run. Track names = `NN- Title` (library-wide rename 2026-11-27, the owner; plan/undo lists in /mnt/user/appdata/omniarr/rename-*.tsv, also applied to musicbackup and Ultra.cc): deemix replaces bad characters with a space and `tidy_names` closes up spaces/underscores once an album is complete. No disc numbers anywhere (the owner, 2026-11-27): deemix writes none, `flatten_discs` merges CD folders (or disc tags in one folder) into one list numbered straight through and retags with mutagen; `strip_discs` for single-disc albums. Live albums (`is_live`, by title) are never wanted by Follow / Download all missing (the owner doesn't want them). Job `music_refresh`: each artist every 12 h, new releases of `music_types`
  (default album,ep), one edition per base title. Owned albums = `find_album` over `root_music` (empty = `/music` mount
  if present; Tower: /music = /mnt/nvme2tb/Navidrome, the owner's FLAC library served by Theremin, 2026-11-27) + sibling format folders (Compressed, opus files), letter folders.
  **No following** (2026-12-11, the owner: "I will manually look for bands and albums each time"): Omniarr's Music page has no
  Your artists / New from your artists and no Follow controls; an artist page offers Download all missing (`add_artist(monitor="missing")`
  for an artist not in Omniarr yet: wants every missing album, monitored 0). The follow API stays for Theremin Web.
  **Single songs** (2026-12-01, the owner): Music search lists Songs and the album window has "Download song" per track
  (`POST /api/music/songs`, `music.add_song`): `downloads.music_track_id` rows (Deezer track id; importer and the
  space check skip them), queued before the album backlog in the same one-at-a-time job (`_run_song`): deemix
  `song=True` into /config/deemix/songs/<id>, then moved into the album's folder (existing one, else
  Letter/Artist/Album) as `NN- Title` (NN = place on the album straight through), track tag set, album cover from Deezer if the folder has none (deemix saves no art for a lone track).
  A folder holding only single-song downloads isn't the album (`only_songs`): it stays downloadable, and an album
  download sets those songs aside (`hold-<id>`) and puts them back only if the album fails.
  **Theremin Web front end** (2026-12-01, the owner): Omniarr stays the only music downloader; Theremin Web's server
  calls `/api/music/*` with header `X-Omniarr-Key` = setting `theremin_key` (secret, made on first need by
  `auth.theremin_key`, shown with Copy / New key in Settings → Music via `/api/settings/theremin-key`, cookie-only).
  The key acts as the first admin and only on `/api/music` paths. Keep the music route shapes stable: Theremin uses them.
  **Removed albums** (2026-12-10, the owner: Deezer puts same-name bands on one artist page): artist page "Remove albums…"
  (tick + Remove selected) or the album window's Remove album → `music.remove_albums` sets `music_albums.ignored`
  (not wanted, hidden, listed under Removed with Restore; skipped by Follow, Download all missing, `next_album`), optionally
  deleting the album folder (`delete_album_files`: only <lib>/[Letter/]Artist/Album, never a folder another kept album uses).
  Same-title albums of two same-name bands land in one folder (Fuckface's "Fuckface" 1997 / 2013, 2026-12-10): a download
  into a folder another album row has counts only its own songs (`album_titles` ∩ `songs_in`); removing deletes only the
  removed album's songs (not the kept one's) and the folder once empty; a removed album's folder is never linked to another row.
  Follow doesn't grab a new release whose Deezer `genre_id` only removed albums have (`other_band`). Downloading it by hand undoes it.
  **Genre tag** (2026-12-11, the owner: Deezer/deemix tags Rock & Roll and Punk Rock as "Alternative"): a Genre field in the
  album window (`PUT /api/music/album/{deezer_id}/genre`, `music_albums.genre`) and on the artist page (`PUT /api/music/artist/{deezer_id}/genre`,
  `music_artists.genre` = every album of theirs without its own). `music.write_genre` (mutagen) replaces the files' genre tag now
  if in the library, else when the album / song download finishes (`genre_of`: album's, else band's, else Deezer's stays). A folder shared with a
  removed album (other band) only gets this album's songs; two editions in one folder are tagged whole; the band's genre skips a folder where
  another edition has its own. Clearing leaves files as they are.
  By folder (`PUT /api/music/folder/genre {path, genre}`, `music.set_folder_genre`, for albums Omniarr never downloaded; Theremin's long-press): an album folder is retagged whole, an artist folder = each album folder (skipping ones whose Omniarr album has its own genre) + loose files; a music or letter folder is refused (`_genre_dir`). Omniarr writes genres only when asked and when a download finishes (no schedule).
  the owner's old Deemix container (/mnt/user/appdata/Deemix) isn't used by Omniarr.
- **People** (2026-12-06, the owner: "search names and see an entire list of movies and TV shows they've been on"; `#/people`, every user,
  `/api/people?q=`, `/api/people/{id}`, `metadata.search_people` / `metadata.person` → `person_credits`): TMDB combined credits, one entry
  per title (acting + crew roles merged), each with library versions / pending request. Opens on the person's known-for department
  (role menu); hides talk/news shows and titles they only appear in as themselves (`self`, `talk`) by default. Add per card or select +
  bulk add (first 20 searched now, rest by the backlog search). People and Streaming/Christmas tabs have a Quality menu (admins, `addQualityMenu`) that follows the library picked: 4K → Remux only 2160p, 1080p → library quality; with 1080p + 4K a resolution-named profile only goes on the matching version (`main._profile_fits`). Cast / director / writer / creator names on title pages link here.
- **Library import** of existing folders (`app/scanner.py`), **collections/universes**
  (TMDB collections and keywords, `app/collections_.py`), **Streaming tab** (TMDB watch providers),
  **user accounts + requests** with admin approval / per-user auto-approve and 4K permission
  (`app/auth.py`, `app/requests_.py`), light/dark theme.

## Layout
`app/main.py` API + scheduler + auth middleware (non-admin allow-list in `auth.USER_ROUTES`),
`parser.py` release names, `decision.py` accept/rank/upgrade, `search.py`, `importer.py`,
`library.py`, `naming.py`, `services/` (metadata, newznab, nzbget, mediainfo),
`static/` UI. DB schema + migrations in `app/db.py` (`_migrate`).

## Working on it
```bash
python -m venv .venv && .venv/bin/pip install -r requirements.txt pytest
.venv/bin/pytest -q                       # 288 tests
OMNIARR_CONFIG=./config .venv/bin/uvicorn app.main:app --reload --port 8790
```
Tests fake TMDB/indexers/NZBGet; none of the external services had been exercised
for real yet, and the Docker image has never been built (the web sandbox couldn't).

## Where things were left (open items)
1. **GitHub:** public repo `NitroNine/omniarr`; pushes to `main` test and publish
   `ghcr.io/nitronine/omniarr:latest` (amd64 + arm64) via `.github/workflows/docker.yml`.
2. Commits are authored as NitroNine (GitHub noreply email); history was rewritten once
   before the first push.
3. On Unraid: add the repo under Docker → Template Repositories, Add Container → omniarr.
   If it was installed earlier with `install-unraid.sh`, switch by editing the container's
   Repository to the GHCR image (data in /mnt/user/appdata/omniarr is kept).
4. First real run will need watching: TMDB TV endpoints, NZBGet, indexers, Docker build.

## Owner preferences learned so far
- Wants things to install/update "normally" on Unraid (template + registry image).
- Doesn't want paid dependencies (hence TMDB for TV).
- Searches use Usenet + NZBGet only. Torrents only by hand (2026-11-24, the owner): built-in qBittorrent (`qbittorrent-nox` from Debian, `services/qbittorrent.py`, Web API on 127.0.0.1:16790, profile `/config/qbittorrent`, saves to `/data/torrents`, port 6882), linked to a title by a `downloads` row with `torrent_hash` (`torrents.py`); Add torrent takes several .torrent files or magnet lines at once (2026-12-11, the owner: for odds and ends), added unlinked; finished ones import by hardlink (`importer.TRANSFER_MODE`) and keep seeding.
- After each movie/episode import the media server scans that title's folder (`services/mediaserver.py`, Settings → Media server; 2026-11-24, the owner's request: Silo only scans nightly at 02:00). Silo: `POST /api/v2/scan {library_id, path}` with `Authorization: Bearer sa_…`; Jellyfin/Emby: `/Library/Media/Updated`. Also after moves (Christmas folder, 1080p ↔ 4K: old folder sent as Deleted, new as Created), deletes with files and renames (2026-12-02, like Sonarr/Radarr Connect; `mediaserver.scan(paths, deleted)`, `scan_soon` works from worker threads via `set_loop`). Tower uses Emby (http://<tower-ip>:8096, mapping /data → /mnt) since 2026-12-02; Silo is gone.

## Standby copy on Ultra.cc (2026-12-16, the owner: "install Omniarr on ultra.cc as well, the same way you installed Theremin"; he chose a paused standby copy with Tower's settings)
- `OMNIARR_STANDBY=1` (`main.STANDBY`): the scheduler skips `STANDBY_SKIP` (rss, missing, music, music_refresh,
  hallmark): nothing is searched for or grabbed on its own. Manual downloads work (2026-12-16, the owner chose "only what I
  add by hand"): the built-in NZBGet runs and the `downloads` job imports, so Add / Search / Upload NZB download there.
  Metadata refreshes, TRaSH sync and the daily DB backup still run; `/api/status` says `standby` and the banner shows it.
  Off by default (Tower unchanged). `OMNIARR_NZBGET_PORT` moves NZBGet's control port off 16789 (shared box: Ultra.cc
  gives free ports with `app-ports free`; Omniarr there uses 17809).
- The page's links are relative (`static/…`, `api/…`) so it works under a path; `spa()` sends any other address back to
  the start page with a relative 307 (unknown `api/…` = 404). Tested at /omniarr on Ultra.cc; 264 tests passed (on Ultra,
  Python 3.13, since the Mac's .venv points at a removed python3.14).
- Ultra.cc box `<user>@<ultra-host>` (from Tower: `ssh -i /boot/config/ssh/backup/ultra -o
  UserKnownHostsFile=/boot/config/ssh/backup/known_hosts …`), no Docker/root: `~/omniarr/app` + `venv` (requirements.txt),
  tools copied from Tower's image (`~/omniarr/tools/deemix/deemix.cjs`, `tools/nzbget`), config `~/omniarr/config`
  (Tower's DB snapshot via sqlite3 backup + trash, artistpics, deemix; 2026-12-16), TMDB key + TZ in
  `~/omniarr/omniarr.env` (600), user service `omniarr.service` (uvicorn 127.0.0.1:42816, log `~/omniarr/omniarr.log`),
  nginx `~/.apps/nginx/proxy.d/omniarr.conf` → https://<ultra-host>/omniarr/. Same login as Tower's.
  Its settings (2026-12-16): root_movies ~/media/Movies, root_tv ~/media/TV Shows, christmas_folder ~/media/Christmas Movies
  (Ultra's Jellyfin), download_dir ~/downloads; `OMNIARR_NZBGET_PORT=17809` in omniarr.env. NZBGet's free space there is the
  shared disk (6 TB), not the 3.7 TB quota (`quota -s`), so the grab space check doesn't see the quota.
  qBittorrent there (2026-12-17, the owner): userdocs/qbittorrent-nox-static 5.3.1 (one static file) at
  `~/omniarr/tools/qbittorrent/qbittorrent-nox` (`OMNIARR_QBITTORRENT`), Web API port `OMNIARR_QBITTORRENT_PORT=42817`,
  settings torrent_port 42818, torrent_dir ~/downloads/torrents (same disk as ~/media, so imports hardlink). Standby runs it
  (torrents are only ever added by hand). Tested with a Debian netinst torrent (~30 MB/s, then deleted).
  Everything Omniarr runs lives in `~/omniarr/tools` (2026-12-17, the owner: "everything in omniarr built into it"): nzbget
  (with unrar/7za), qbittorrent, deemix, node (own copy of Node 22, first on the service's PATH). Only mediainfo/ffprobe
  come from Ultra's system (/usr/bin).
