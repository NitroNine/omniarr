"use strict";
const $ = (s, el = document) => el.querySelector(s);
const esc = (s) => String(s ?? "").replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const view = $("#view");
let settingsCache = null;
let ME = null;
const isAdmin = () => !!ME && ME.role === "admin";
const canUhd = () => !!ME && (ME.role === "admin" || !!ME.allow_uhd);
// have = versions already in the library: only the missing ones are offered
function tierOptions(long = true, have = []) {
  const opts = [["hd", "1080p"], ...(canUhd() ? [["uhd", "4K"], ["both", "1080p + 4K"]] : [])]
    .filter(([v]) => !(v === "both" ? have.length : have.includes(v)));
  return opts.map(([v, l]) => `<option value="${v}">${l}${long && v !== "both" ? " library" : ""}</option>`).join("");
}
const TIER_LABEL = { hd: "1080p", uhd: "4K", both: "1080p + 4K", auto: "by file" };
// one entry per title, its versions (1080p / 4K) sorted
function groupVersions(rows, key) {
  const m = new Map();
  rows.forEach((r) => { const k = key(r); if (!m.has(k)) m.set(k, []); m.get(k).push(r); });
  return [...m.values()].map((vs) => vs.sort((a, b) => (a.tier < b.tier ? -1 : 1)));
}

async function api(path, opts = {}) {
  const o = { headers: { "Content-Type": "application/json" }, ...opts };
  if (o.body && typeof o.body !== "string") o.body = JSON.stringify(o.body);
  const r = await fetch("api" + path, o);
  let data = null;
  try { data = await r.json(); } catch { /* empty */ }
  if (r.status === 401 && data && data.login) { ME = null; renderAuth("login"); }
  if (!r.ok) throw new Error((data && data.detail) || r.statusText);
  return data;
}
function toast(msg, err = false) {
  const d = document.createElement("div");
  d.textContent = msg; if (err) d.className = "err";
  $("#toast").appendChild(d); setTimeout(() => d.remove(), 5000);
}
async function guard(fn) { try { return await fn(); } catch (e) { toast(e.message, true); } }
function size(b) { if (!b) return ""; const g = b / 1073741824; return g >= 1 ? g.toFixed(2) + " GB" : (b / 1048576).toFixed(0) + " MB"; }
function tierChip(t) { return t === "uhd" ? '<span class="chip uhd">4K</span>' : t === "hd" ? '<span class="chip hd">1080p</span>' : `<span class="chip">${esc(TIER_LABEL[t] || t)}</span>`; }
// movie version status: "4K · Bluray-2160p" / "1080p · Missing" / "4K · downloading 40%"
function movieVerChip(m) {
  const st = m.download ? [`warn`, `${m.download.status} ${Math.round(m.download.progress)}%`] : m.file_path ? ["ok", m.file_quality] : m.monitored ? ["bad", "Missing"] : ["", "Unmonitored"];
  return `<span class="chip ${st[0]}">${TIER_LABEL[m.tier]} · ${esc(st[1])}</span>`;
}
// versions bar on a title page: switch between versions, or add the missing one
function versionBar(kind, item) {
  const page = kind === "movie" ? "movie" : "show";
  return `<div class="chips versions"><span class="small muted">Versions:</span>${["hd", "uhd"].map((t) => {
    const v = item.versions.find((x) => x.tier === t);
    if (v) {
      const done = v.total && v.have >= v.total;
      const st = kind === "movie" ? (v.have ? esc(v.file_quality) : "Missing") : `${v.have}/${v.total}`;
      return `<a class="chip ${t} ${v.id === item.id ? "current" : ""}" href="#/${page}/${v.id}" title="${v.id === item.id ? "Showing this version" : "Open this version"}">${TIER_LABEL[t]} · ${st}${done ? " ✓" : ""}</a>`;
    }
    return isAdmin() && (t === "hd" || canUhd()) ? `<button class="small" onclick="addVersion('${kind}', '${t}', this)">+ Add ${TIER_LABEL[t]} version</button>` : "";
  }).join("")}</div>`;
}
async function addVersion(kind, tier, btn) {
  const it = window._item; btn.disabled = true;
  await guard(async () => {
    const r = kind === "movie"
      ? await api("/movies", { method: "POST", body: { tmdb_id: it.tmdb_id, tier, search: true } })
      : await api("/series", { method: "POST", body: { tmdb_id: it.tmdb_id || undefined, tvdb_id: it.tvdb_id || undefined, tier, monitor: "same", search: true } });
    toast(`Added the ${TIER_LABEL[tier]} version — searching`);
    location.hash = `#/${kind === "movie" ? "movie" : "show"}/${r.added[0].id}`;
  });
  btn.disabled = false;
}
async function deleteVersion(kind, item) {
  const others = item.versions.filter((v) => v.id !== item.id);
  const what = others.length ? `the ${TIER_LABEL[item.tier]} version of ${item.title}` : item.title;
  if (!await ask(`Remove ${what}?`)) return;
  const files = await ask(others.length ? `Also delete the ${TIER_LABEL[item.tier]} files from disk? The ${TIER_LABEL[others[0].tier]} version and its files stay.` : "Also delete its files from disk?", "Delete files", "Keep files");
  await api(`/${kind === "movie" ? "movies" : "series"}/${item.id}?delete_files=${files}`, { method: "DELETE" });
  location.hash = others.length ? `#/${kind === "movie" ? "movie" : "show"}/${others[0].id}` : `#/${kind === "movie" ? "movies" : "series"}`;
}
function poster(url, title) { return url ? `<img loading="lazy" src="${esc(url)}" alt="">` : `<div class="noposter">${esc(title)}</div>`; }
function modal(html) { $("#modal .modal-body").innerHTML = html; $("#modal").classList.remove("hidden"); }
function closeModal() { $("#modal").classList.add("hidden"); }
// In-page stand-ins for confirm() / prompt() / alert(): browsers let those pop-ups be switched off, and then they do nothing.
// They open over any open dialog, which stays as it was.
function ask(msg, ok = "OK", cancel = "Cancel", input = null) {
  return new Promise((done) => {
    const o = document.createElement("div");
    o.id = "ask"; o.className = "ask";
    o.innerHTML = `<div class="modal-body"><p style="white-space:pre-line;margin-top:0">${esc(msg)}</p>
      ${input ? `<input type="${input.type || "text"}" style="width:100%;margin-bottom:12px">` : ""}
      <div class="toolbar" style="justify-content:flex-end">${cancel ? `<button data-a="0">${esc(cancel)}</button>` : ""}<button class="primary" data-a="1">${esc(ok)}</button></div></div>`;
    const field = o.querySelector("input");
    if (field) field.value = input.value || "";
    const end = (yes) => { o.remove(); document.removeEventListener("keydown", key, true); done(input ? (yes ? field.value : null) : yes); };
    const key = (e) => { if (e.key === "Escape") { e.stopPropagation(); end(false); } else if (e.key === "Enter") { e.preventDefault(); end(true); } };
    o.addEventListener("click", (e) => { if (e.target === o) end(false); else if (e.target.dataset.a) end(e.target.dataset.a === "1"); });
    document.addEventListener("keydown", key, true);
    document.body.appendChild(o);
    (field || o.querySelector('[data-a="1"]')).focus();
  });
}
const askText = (msg, value = "", type = "text") => ask(msg, "OK", "Cancel", { value, type });
const tell = (msg) => ask(msg, "OK", null);
$("#modal").addEventListener("click", (e) => { if (e.target.id === "modal") closeModal(); });

// ------------------------------------------------------------- router ---
const routes = { title: renderTitle, people: renderPeople, requests: (sub) => renderRequests(sub), discover: renderDiscover, collections: renderCollections, hallmark: renderHallmark, christmas: () => renderProvider(0), import: renderImport, movies: renderMovies, series: renderSeries, add: renderAdd, activity: renderActivity, settings: renderSettings, movie: renderMovie, show: renderShow };
const ADMIN_PAGES = ["settings", "activity", "import", "music", "wanted", "stats"];
async function route() {
  let [, name = "movies", arg, ...rest] = location.hash.split("/");
  if (!isAdmin() && ADMIN_PAGES.includes(name)) { location.hash = "#/movies"; return; }
  document.querySelectorAll("nav a").forEach((a) => a.classList.toggle("active", a.dataset.tab === name || ((name === "movie" || name === "collections" || (name === "title" && arg === "movie")) && a.dataset.tab === "movies") || ((name === "show" || (name === "title" && arg === "tv")) && a.dataset.tab === "series")));
  view.innerHTML = '<p class="muted">Loading…</p>';
  await guard(() => (routes[name] || renderMovies)(arg, ...rest));
}
window.addEventListener("hashchange", () => { if (ME) route(); });

async function checkBanner() {
  if (!isAdmin()) { $("#banner").innerHTML = ""; return; }
  const st = await api("/status").catch(() => null);
  const s = await api("/settings").catch(() => null);
  settingsCache = s;
  const msgs = [];
  if (st && st.standby) msgs.push("Standby copy: nothing is searched for or grabbed here on its own (no RSS or automatic searches); what you add, search or upload by hand downloads (OMNIARR_STANDBY).");
  if (st && !st.trash_loaded) msgs.push('TRaSH Guides data not downloaded yet — <a href="#/settings">Settings → Profiles</a> → "Sync TRaSH Guides now".');
  if (s && !s.tmdb_api_key) msgs.push('Add your free TMDB API key in <a href="#/settings">Settings → Metadata</a> — it powers movies, TV and the Streaming tab.');
  if (s && s.download_client === "builtin") {
    const sv = await api("/usenet-servers").catch(() => null);
    if (sv && !sv.length) msgs.push('Add your Usenet provider in <a href="#/settings/downloads">Settings → Downloads</a> so the built-in downloader can start downloading.');
  }
  $("#banner").innerHTML = msgs.join(" ");
}

// --------------------------------------------------------- title info ---
const titleHref = (kind, tmdbId) => `#/title/${kind === "movie" ? "movie" : "tv"}/${tmdbId}`;
function fmtDate(d) {
  if (!d) return "";
  const x = new Date(d.slice(0, 10) + "T12:00:00");
  return isNaN(x) ? esc(d) : x.toLocaleDateString(undefined, { year: "numeric", month: "short", day: "numeric" });
}
function money(n) { return n ? "$" + (n >= 1e9 ? (n / 1e9).toFixed(2) + "B" : n >= 1e6 ? Math.round(n / 1e6) + "M" : n.toLocaleString()) : ""; }
// language code -> name; never allowed to break the page (some browsers reject DisplayNames)
function langName(c) {
  if (!c) return "";
  try { return new Intl.DisplayNames(["en"], { type: "language" }).of(c) || c; } catch { return c; }
}
function people(list) { return (list || []).map((p) => p.id ? `<a href="#/people/${p.id}">${esc(p.name)}</a>` : esc(p.name)).join(", "); }
// chips under the title: rating, age rating, runtime, genres, outside links
function infoChips(i) {
  return `<div class="chips">${i.rating ? `<span class="chip" title="${i.votes} votes on TMDB">★ ${i.rating}</span>` : ""}
    ${(i.dates && i.dates.certification) || i.certification ? `<span class="chip">${esc((i.dates && i.dates.certification) || i.certification)}</span>` : ""}
    ${i.runtime ? `<span class="chip">${i.runtime} min</span>` : ""}${i.status ? `<span class="chip">${esc(i.status)}</span>` : ""}
    ${(i.genres || []).map((g) => `<span class="chip">${esc(g)}</span>`).join("")}
    <a class="chip" target="_blank" rel="noopener" href="https://www.themoviedb.org/${i.kind}/${i.tmdb_id}">TMDB</a>
    ${i.imdb_id ? `<a class="chip" target="_blank" rel="noopener" href="https://www.imdb.com/title/${esc(i.imdb_id)}">IMDb</a>` : ""}
    ${i.trailer ? `<a class="chip trailer" target="_blank" rel="noopener" href="${esc(i.trailer)}">▶ Trailer</a>` : ""}</div>`;
}
// release dates (movies) or air dates (TV), facts, streaming, cast
function infoBody(i) {
  const today = new Date().toISOString().slice(0, 10);
  const row = (label, d, country, note = "") => d ? `<tr><th>${label}</th><td>${fmtDate(d)}${d > today ? ' <span class="chip warn">upcoming</span>' : ""}
    ${country && i.dates && country !== i.dates.region ? ` <span class="small muted">(${esc(country)})</span>` : ""}${note}</td></tr>` : "";
  let dates;
  if (i.kind === "movie") {
    const d = i.dates || {};
    dates = row("In cinemas", d.theatrical || d.premiere, d.theatrical ? d.theatrical_country : d.premiere_country)
      + row("Digital", d.digital, d.digital_country) + row("Disc (Blu-ray / DVD)", d.physical, d.physical_country)
      + row("On TV", d.tv, d.tv_country);
    if (!dates) dates = '<tr><td class="muted">No release dates on TMDB yet.</td></tr>';
    if (i.available_date) dates += `<tr><th>Searched from</th><td>${fmtDate(i.available_date)} <span class="small muted">${d.digital || d.physical || d.tv ? "first home or TV release" : "estimate: 90 days after cinemas"}</span></td></tr>`;
  } else {
    const ne = i.next_episode;
    dates = row("First aired", i.first_air) + row(i.status === "Ended" || i.status === "Canceled" ? "Last aired" : "Latest episode", i.last_air)
      + (ne && ne.air_date ? `<tr><th>Next episode</th><td>${fmtDate(ne.air_date)} <span class="small muted">S${String(ne.season).padStart(2, "0")}E${String(ne.episode).padStart(2, "0")}${ne.name ? " · " + esc(ne.name) : ""}</span></td></tr>` : "")
      + (i.number_of_seasons ? `<tr><th>Seasons</th><td>${i.number_of_seasons} <span class="small muted">(${i.number_of_episodes} episodes)</span></td></tr>` : "");
  }
  const facts = (i.kind === "movie" ? [
    ["Director", people(i.directors)], ["Writers", (i.writers || []).map((w) => `${people([w])} <span class="muted small">${esc(w.role || "")}</span>`).join(", ")],
    ["Studio", (i.studios || []).map(esc).join(", ")], ["Language", esc(langName(i.language))],
    ["Original title", i.original_title && i.original_title !== i.title ? esc(i.original_title) : ""],
    ["Budget", money(i.budget)], ["Box office", money(i.revenue)],
    ["Collection", i.collection ? `<a href="javascript:void(0)" onclick="openCollection('collection', ${i.collection.id})">${esc(i.collection.name)} →</a>` : ""],
  ] : [
    ["Created by", people(i.creators)], ["Network", (i.networks || []).map(esc).join(", ")], ["Language", esc(langName(i.language))],
    ["Original title", i.original_title && i.original_title !== i.title ? esc(i.original_title) : ""],
  ]).filter((f) => f[1]);
  const stream = (i.streaming || []).length ? `<div class="panel"><h3>Streaming on</h3><div class="stream-logos">${i.streaming.map((s) =>
    `<a href="#/discover/${s.id}" title="${esc(s.name)}">${s.logo ? `<img src="${esc(s.logo)}" alt="${esc(s.name)}">` : esc(s.name)}</a>`).join("")}</div></div>` : "";
  const cast = (i.cast || []).length ? `<h3>Cast</h3><div class="cast-row">${i.cast.map((c) => `<a class="person" href="#/people/${c.id}">
    ${c.photo ? `<img loading="lazy" src="${esc(c.photo)}" alt="">` : `<div class="nophoto">${esc((c.name || "?")[0])}</div>`}
    <b>${esc(c.name)}</b><span class="small muted">${esc(c.role || "")}${c.episodes ? ` · ${c.episodes} ep` : ""}</span></a>`).join("")}</div>` : "";
  return `<div class="info-grid"><div class="panel"><h3>${i.kind === "movie" ? "Release dates" : "Air dates"}${i.dates && i.dates.region ? ` <span class="small muted">${esc(i.dates.region)}</span>` : ""}</h3><table class="kv">${dates}</table></div>
    ${facts.length ? `<div class="panel"><h3>Details</h3><table class="kv">${facts.map(([k, v]) => `<tr><th>${k}</th><td>${v}</td></tr>`).join("")}</table></div>` : ""}
    ${stream}</div>${cast}`;
}
function heroStyle(i) { return i.backdrop ? ` style="--backdrop:url('${esc(i.backdrop)}')"` : ""; }

// a title page for any movie or show, in the library or not
async function renderTitle(kind, id) {
  kind = kind === "tv" ? "tv" : "movie";
  const i = await api(`/info/${kind}/${+id}`);
  const page = kind === "movie" ? "movie" : "show";
  const have = i.library.map((v) => v.tier);
  const missing = ["hd", "uhd"].filter((t) => !have.includes(t) && (t === "hd" || canUhd()));
  const requested = (i.requested || []).length;
  view.innerHTML = `<div class="hero"${heroStyle(i)}><div class="detail">${i.poster ? `<img src="${esc(i.poster)}" alt="">` : ""}<div class="info">
    <h2>${esc(i.title)} <span class="muted">(${i.year || "?"})</span></h2>${i.tagline ? `<p class="tagline">${esc(i.tagline)}</p>` : ""}
    ${infoChips(i)}<p>${esc(i.overview)}</p>
    ${have.length ? `<div class="chips versions"><span class="small muted">In your library:</span>${i.library.map((v) => `<a class="chip ${v.tier}" href="#/${page}/${v.id}">${TIER_LABEL[v.tier]} → open</a>`).join("")}</div>` : ""}
    ${requested ? `<p><span class="chip warn">Requested: ${i.requested.map((x) => TIER_LABEL[x]).join(", ")} — waiting for approval</span></p>` : ""}
    ${missing.length && !requested ? `<div class="toolbar add-bar">
      <select id="tt">${tierOptions(true, have)}</select>
      ${kind === "tv" ? `<select id="tm">${have.length ? '<option value="same">Same episodes as the other version</option>' : ""}<option value="all">All episodes</option><option value="future">Future episodes</option><option value="latest">Latest season</option>${isAdmin() ? '<option value="none">None</option>' : ""}</select>` : ""}
      <label class="small"><input type="checkbox" id="ts" checked> Search now</label>
      <button class="primary" id="tadd">${addLabel()}${have.length ? " other version" : ""}</button></div>` : ""}
  </div></div></div>${infoBody(i)}`;
  if ($("#tadd")) $("#tadd").onclick = () => guard(async () => {
    $("#tadd").disabled = true;
    const tier = $("#tt").value, search = $("#ts").checked;
    const res = kind === "movie"
      ? await addOrRequest("movie", { tmdb_id: i.tmdb_id, tier, search })
      : await addOrRequest("tv", { tmdb_id: i.tmdb_id, tier, monitor: $("#tm").value, search });
    if (isAdmin()) toast(`Added ${res.title}`);
    if (res.id) location.hash = `#/${page}/${res.id}`; else route();
  }).finally(() => { if ($("#tadd")) $("#tadd").disabled = false; });
}
// library pages: TMDB info underneath (loaded after the page, so a slow TMDB never blocks it)
async function libraryInfo(kind, tmdbId) {
  const box = $("#tinfo");
  if (!box || !tmdbId) return;
  try {
    const i = await api(`/info/${kind}/${tmdbId}`);
    if (!box.isConnected) return;
    $("#tchips").innerHTML = infoChips(i);
    if (i.tagline) $("#ttag").innerHTML = `<p class="tagline">${esc(i.tagline)}</p>`;
    if (i.backdrop) { $(".hero").style.setProperty("--backdrop", `url('${i.backdrop.replace(/'/g, "%27")}')`); $(".hero").classList.add("has-bd"); }
    box.innerHTML = infoBody(i);
    if (kind === "movie" && $("#avail") && i.available_date) {
      const today = new Date().toISOString().slice(0, 10);
      $("#avail").innerHTML = i.available_date > today ? ` <span class="chip warn" title="Watched for an early copy until then (new releases, or click Automatic search)">Full searches from ${fmtDate(i.available_date)}</span>` : "";
    }
  } catch (e) { box.innerHTML = `<p class="small muted">More details unavailable: ${esc(e.message)}</p>`; }
}

// ------------------------------------------------------------- movies ---
async function renderMovies(sub) {  // #/movies leaves out the Christmas movies; #/movies/christmas is only those
  const xmas = sub === "christmas";
  const all = groupVersions(await api("/movies"), (m) => m.tmdb_id);
  const movies = all.filter((vs) => !!vs[0].christmas === xmas), others = all.length - movies.length;
  view.innerHTML = `<div class="toolbar"><h2 class="grow">${xmas ? "Christmas movies" : "Movies"} <span class="muted small">(${movies.length})</span></h2>
    <input id="flt" placeholder="Filter…"><select id="tierf"><option value="">All tiers</option><option value="hd">1080p</option><option value="uhd">4K</option></select>
    <select id="statf"><option value="">Any status</option><option value="missing">Missing</option><option value="have">Downloaded</option></select>
    ${sortSelect("movie")}
    <label class="small" title="Only titles out at home or on TV, so Omniarr can search for them now"><input type="checkbox" id="outf"> Already out only</label>
    <a href="${xmas ? "#/movies" : "#/movies/christmas"}"><button>${xmas ? "← Movies" : "Christmas movies"} (${others})</button></a>
    <a href="#/collections"><button>Collections</button></a><button id="selbtn" class="admin-only">Select</button>
    <a href="#/add/movie"><button class="primary">Add movie</button></a></div>${selBar()}<div class="grid" id="g"></div>`;
  const draw = () => {
    const f = $("#flt").value.toLowerCase(), t = $("#tierf").value, st = $("#statf").value, out = $("#outf").checked;
    $("#g").innerHTML = sortGroups("movie", movies).filter((vs) => (!out || vs[0].available) && (!f || vs[0].title.toLowerCase().includes(f)) && (!t || vs.some((m) => m.tier === t))
        && (!st || (st === "have" ? vs.some((m) => m.file_path) : vs.some((m) => !m.file_path && m.monitored))))
      .map((vs) => { const m = vs[0]; return `<div class="card" data-id="${m.id}" onclick="libCard(this, '#/movie/${m.id}')">${libPick(m.id)}${poster(m.poster, m.title)}
        <div class="meta"><div class="title" title="${esc(m.title)}">${esc(m.title)}</div>
        <div class="chips"><span class="chip">${m.year || ""}</span>${vs.map(movieVerChip).join("")}</div>${sortNote("movie", vs)}</div></div>`; }).join("") || '<p class="muted">Nothing here yet.</p>';
  };
  ["flt", "tierf", "statf", "outf", "sortf"].forEach((id) => $("#" + id).addEventListener("input", draw));
  libSelect("movie", draw);
  draw();
}

// Sorting on the Movies / TV grids (remembered per page in this browser)
const SORTS = {
  movie: [["title", "Title A–Z"], ["added", "Recently added"], ["downloaded", "Recently downloaded"],
    ["release", "Release date (newest)"], ["release_old", "Release date (oldest)"], ["size", "Size on disk"]],
  tv: [["title", "Title A–Z"], ["added", "Recently added"], ["downloaded", "Recently downloaded"], ["last_aired", "Latest episode aired"],
    ["next_airing", "Next episode airing"], ["missing", "Most episodes missing"], ["size", "Size on disk"]],
};
function sortSelect(kind) {
  let cur = "title"; try { cur = localStorage.getItem("sort-" + kind) || "title"; } catch (e) { /* storage blocked */ }
  return `<select id="sortf" title="Sort">${SORTS[kind].map(([v, l]) => `<option value="${v}" ${v === cur ? "selected" : ""}>${l}</option>`).join("")}</select>`;
}
function sortGroups(kind, groups) {
  const by = ($("#sortf") || {}).value || "title";
  try { localStorage.setItem("sort-" + kind, by); } catch (e) { /* storage blocked */ }
  const max = (vs, k) => vs.reduce((a, v) => (v[k] && v[k] > a ? v[k] : a), "");
  const sum = (vs, k) => vs.reduce((a, v) => a + (v[k] || 0), 0);
  const key = {
    added: (vs) => max(vs, "added"), downloaded: (vs) => max(vs, "downloaded"), last_aired: (vs) => max(vs, "last_aired"),
    release: (vs) => vs[0].release_date || "", release_old: (vs) => vs[0].release_date || "",
    size: (vs) => sum(vs, kind === "movie" ? "file_size" : "size"),
    missing: (vs) => Math.max(...vs.map((v) => (v.aired || 0) - (v.have || 0))),
    next_airing: (vs) => vs.map((v) => v.next_airing).filter(Boolean).sort()[0] || "",
  }[by];
  const out = [...groups];
  if (!key) return out;  // title: the server's order
  const asc = by === "release_old" || by === "next_airing";
  return out.sort((a, b) => {
    const x = key(a), y = key(b), empty = (v) => v === "" || v === 0;
    if (empty(x) !== empty(y)) return empty(x) ? 1 : -1;  // titles without a value go last
    return (x < y ? -1 : x > y ? 1 : 0) * (asc ? 1 : -1) || a[0].title.localeCompare(b[0].title);
  });
}

function sortNote(kind, vs) {  // the value the grid is sorted by, under the title
  const by = ($("#sortf") || {}).value || "title", d = (s) => (s || "").slice(0, 10);
  const max = (k) => vs.reduce((a, v) => (v[k] && v[k] > a ? v[k] : a), "");
  const txt = {
    added: () => max("added") && "Added " + d(max("added")),
    downloaded: () => max("downloaded") && "Downloaded " + d(max("downloaded")),
    release: () => vs[0].release_date && "Released " + d(vs[0].release_date), release_old: () => vs[0].release_date && "Released " + d(vs[0].release_date),
    last_aired: () => max("last_aired") && "Last aired " + d(max("last_aired")),
    next_airing: () => { const n = vs.map((v) => v.next_airing).filter(Boolean).sort()[0]; return n && "Next " + d(n); },
    missing: () => { const n = Math.max(...vs.map((v) => (v.aired || 0) - (v.have || 0))); return n > 0 && `${n} missing`; },
    size: () => { const n = vs.reduce((a, v) => a + (v[kind === "movie" ? "file_size" : "size"] || 0), 0); return n > 0 && size(n); },
  }[by];
  const t = txt && txt();
  return t ? `<div class="small muted" style="margin-top:3px">${esc(t)}</div>` : "";
}

// Select mode on the Movies / TV grids: pick titles (or Select all of what the filters show) and delete them.
const libSel = { on: false, ids: new Set(), kind: "movie" };
function selBar() {
  return `<div class="toolbar selbar" id="libsel" style="display:none"><button class="small" id="lsall">Select all</button><button class="small" id="lsnone">Clear</button>
    <select id="lsact" disabled><option value="">With selected…</option><option value="monitor">Monitor</option><option value="unmonitor">Unmonitor</option><option value="quality">Set quality…</option><option value="delete">Delete…</option></select>
    <span class="small muted" id="lscount">Nothing selected</span></div>`;
}
function libPick(id) { return libSel.on ? `<label class="pick" onclick="event.stopPropagation()"><input type="checkbox" data-id="${id}" ${libSel.ids.has(id) ? "checked" : ""} onchange="libToggle(${id}, this.checked)"></label>` : ""; }
function libCard(card, href) {
  if (!libSel.on) { location.hash = href; return; }
  const box = card.querySelector(".pick input"); box.checked = !box.checked; libToggle(+card.dataset.id, box.checked);
}
function libToggle(id, on) { on ? libSel.ids.add(id) : libSel.ids.delete(id); libCount(); }
function libCount() {
  const b = $("#lsact"); if (!b) return;
  const n = libSel.ids.size, what = libSel.kind === "movie" ? "movie" : "show";
  b.disabled = !n; $("#lscount").textContent = n ? `${n} ${what}${n === 1 ? "" : "s"} selected` : "Nothing selected";
}
function libSelect(kind, draw) {
  libSel.on = false; libSel.ids = new Set(); libSel.kind = kind;
  $("#selbtn").onclick = () => {
    libSel.on = !libSel.on; libSel.ids.clear();
    $("#selbtn").textContent = libSel.on ? "Done" : "Select"; $("#selbtn").classList.toggle("primary", libSel.on);
    $("#libsel").style.display = libSel.on ? "" : "none"; draw(); libCount();
  };
  $("#lsall").onclick = () => { view.querySelectorAll("#g .card[data-id]").forEach((c) => libSel.ids.add(+c.dataset.id)); draw(); libCount(); };
  $("#lsnone").onclick = () => { libSel.ids.clear(); draw(); libCount(); };
  $("#lsact").onchange = () => {
    const a = $("#lsact").value; $("#lsact").value = "";
    if (a === "delete") libDelete();
    else if (a === "quality") guard(libQuality);
    else if (a) guard(async () => {
      const on = a === "monitor", n = libSel.ids.size, what = libSel.kind === "movie" ? "movie" : "show";
      await api(libSel.kind === "movie" ? "/movies/monitor" : "/series/monitor", { method: "POST", body: { ids: [...libSel.ids], monitored: on } });
      toast(`${on ? "Monitoring" : "Stopped monitoring"} ${n} ${what}${n === 1 ? "" : "s"}`); route();
    });
  };
}
async function libQuality() {
  const n = libSel.ids.size, kind = libSel.kind, what = kind === "movie" ? (n === 1 ? "movie" : "movies") : (n === 1 ? "show" : "shows");
  const d = await api(`/profiles/${kind}/hd`);
  modal(`<h3>Set the quality of ${n} ${what}</h3>
    <div class="toolbar"><label>Versions <select id="lqtier"><option value="">1080p and 4K</option><option value="hd">1080p only</option><option value="uhd">4K only</option></select></label>
    <label>Quality <select id="lqprof">${profileOptions(d.profiles, "Library default (from Settings)")}</select></label></div>
    <p class="small muted">Searches and upgrades use it from now on; files already downloaded stay until something better is found.
      Library default puts them back on the 1080p or 4K library's quality.</p>
    <div class="toolbar" style="justify-content:flex-end"><button onclick="closeModal()">Cancel</button><button class="primary" id="lqgo">Apply</button></div>`);
  $("#lqgo").onclick = () => guard(async () => {
    $("#lqgo").disabled = true;
    const sel = $("#lqprof"), r = await api(kind === "movie" ? "/movies/profile" : "/series/profile",
      { method: "POST", body: { ids: [...libSel.ids], profile: sel.value, tier: $("#lqtier").value || null } });
    closeModal(); toast(`${sel.options[sel.selectedIndex].text}: set on ${r.changed} version${r.changed === 1 ? "" : "s"}`); route();
  });
}
function libDelete() {
  const n = libSel.ids.size, what = libSel.kind === "movie" ? (n === 1 ? "movie" : "movies") : (n === 1 ? "show" : "shows");
  modal(`<h3>Delete ${n} ${what}?</h3>
    <p>They're removed from Omniarr (both the 1080p and 4K versions), and any of their downloads still in the queue are cancelled.</p>
    <label><input type="checkbox" id="ldfiles"> Also delete their files from disk</label>
    <p class="small muted">Leave this unticked to keep the files where they are (they can be brought back with Import).</p>
    <div class="toolbar" style="justify-content:flex-end"><button onclick="closeModal()">Cancel</button><button class="danger" id="ldgo">Delete ${n} ${what}</button></div>`);
  $("#ldfiles").onchange = () => { $("#ldgo").textContent = $("#ldfiles").checked ? `Delete ${n} ${what} and their files` : `Delete ${n} ${what}`; };
  $("#ldgo").onclick = () => guard(async () => {
    const files = $("#ldfiles").checked;
    if (files && !await ask(`Permanently delete the files of ${n} ${what}? This can't be undone.`)) return;
    $("#ldgo").disabled = true; $("#ldgo").textContent = "Deleting…";
    const r = await api(libSel.kind === "movie" ? "/movies/delete" : "/series/delete", { method: "POST", body: { ids: [...libSel.ids], delete_files: files } });
    closeModal(); toast(`Deleted ${r.removed} ${libSel.kind === "movie" ? "movie" : "show"}${r.removed === 1 ? "" : "s"}${files ? " and their files" : ""}`); route();
  });
}

async function renderMovie(id) {
  const m = await api("/movies/" + id);
  window._item = m;
  const multi = m.versions.length > 1;
  view.innerHTML = `<div class="hero"><div class="detail">${m.poster ? `<img src="${esc(m.poster)}" alt="">` : ""}<div class="info">
    <h2>${esc(m.title)} <span class="muted">(${m.year || "?"})</span></h2><div id="ttag"></div>
    <div class="chips" id="tchips">${m.runtime ? `<span class="chip">${m.runtime} min</span>` : ""}
      <a class="chip" target="_blank" rel="noopener" href="https://www.themoviedb.org/movie/${m.tmdb_id}">TMDB</a>
      ${m.imdb_id ? `<a class="chip" target="_blank" rel="noopener" href="https://www.imdb.com/title/${esc(m.imdb_id)}">IMDb</a>` : ""}
      ${m.collection_id ? `<a class="chip" href="javascript:void(0)" onclick="openCollection('collection', ${m.collection_id})">Part of ${esc(m.collection_name)} →</a>` : ""}</div>
    <p>${esc(m.overview)}</p>
    ${versionBar("movie", m)}
    ${isAdmin() ? `<p class="small muted">Folder: <code>${esc(m.path)}</code></p>` : ""}
    <p class="small"><b>${TIER_LABEL[m.tier]} version:</b> ${m.file_path ? `${isAdmin() ? `File: <code>${esc(m.file_path)}</code> ` : "Downloaded "}<span class="chip ok">${esc(m.file_quality)}</span> <span class="chip">score ${m.file_score}</span> ${size(m.file_size)}` : '<span class="chip bad">Not downloaded yet</span><span id="avail"></span>'}</p>
    <div class="toolbar admin-only">
      <button class="primary" id="as">Automatic search</button><button id="is">Interactive search</button>
      ${multi ? "" : '<select id="tier" title="Move to the other library"><option value="hd">1080p library</option><option value="uhd">4K library</option></select>'}
      <select id="qprof" title="Quality profile for this version: the library's, or any TRaSH profile"><option>Quality…</option></select>
      <label><input type="checkbox" id="mon" ${m.monitored ? "checked" : ""}> Monitored</label>
      <label title="Keep it in the Christmas Movies folder (and the christmas download category)"><input type="checkbox" id="xmas" ${m.christmas ? "checked" : ""}> Christmas movie</label>
      <button id="rs">Rescan folder</button>
      <button class="danger" id="del">${multi ? `Remove ${TIER_LABEL[m.tier]} version` : "Delete"}</button></div>
    </div></div></div><div id="tinfo"></div>
    <div class="admin-only"><h3>History</h3>${historyTable(m.history)}</div>`;
  if ($("#tier")) {
    $("#tier").value = m.tier;
    $("#tier").onchange = () => guard(async () => { await api("/movies/" + id, { method: "PUT", body: { tier: $("#tier").value } }); toast("Library changed"); route(); });
  }
  qualitySelect("movie", m);
  $("#mon").onchange = () => guard(() => api("/movies/" + id, { method: "PUT", body: { monitored: $("#mon").checked } }));
  $("#xmas").onchange = () => guard(async () => { await api("/movies/" + id, { method: "PUT", body: { christmas: $("#xmas").checked } }); toast($("#xmas").checked ? "Moved to the Christmas folder" : "Moved out of the Christmas folder"); route(); });
  $("#as").onclick = () => guard(async () => { $("#as").disabled = true; const r = await api(`/movies/${id}/search`, { method: "POST" }); toast(r.some((x) => x.accepted) ? "Release grabbed" : `No acceptable release (${r.length} found)`); route(); });
  $("#is").onclick = () => interactive("movie", id, `/movies/${id}/search?interactive=true`);
  $("#rs").onclick = () => rescan(`/movies/${id}/rescan`);
  $("#del").onclick = () => guard(() => deleteVersion("movie", m));
  libraryInfo("movie", m.tmdb_id);
}

function historyTable(rows) {
  if (!rows || !rows.length) return '<p class="muted">Nothing yet.</p>';
  return `<div class="table-wrap"><table><tr><th>Release</th><th>Quality</th><th>Score</th><th>Status</th><th>Added</th></tr>
  ${rows.map((d) => `<tr><td>${esc(d.release_title)}<div class="small muted">${esc(d.indexer)} · ${size(d.size)}</div>${d.message ? `<div class="rej">${esc(d.message)}</div>` : ""}</td><td>${esc(d.quality)}</td><td>${d.score ?? ""}</td><td>${statusChip(d)}</td><td class="small muted">${esc(d.added)}</td></tr>`).join("")}</table></div>`;
}
function statusChip(d) {
  const cls = { imported: "ok", completed: "ok", failed: "bad", import_failed: "bad", downloading: "warn", queued: "", importing: "warn" }[d.status] ?? "";
  const pct = d.status === "downloading" ? ` ${Math.round(d.progress)}%` : "";
  return `<span class="chip ${cls}">${esc(d.status.replace("_", " "))}${pct}</span>`;
}

async function interactive(kind, itemId, path) {
  modal('<h2>Interactive search</h2><p class="muted">Searching indexers…</p>');
  const rows = await guard(() => api(path, { method: "POST" }));
  if (!rows) return closeModal();
  window._results = rows;
  $("#modal .modal-body").innerHTML = `<div class="toolbar"><h2 class="grow">Interactive search <span class="muted small">${rows.length} results</span></h2><button onclick="closeModal()">Close</button></div>
  <div class="table-wrap"><table><tr><th>Release</th><th>Quality</th><th>Score</th><th>Size</th><th>Age</th><th></th></tr>
  ${rows.map((r, i) => `<tr><td>${esc(r.title)}<div class="small muted">${esc(r.indexer)}${r.custom_formats.length ? " · " + r.custom_formats.map(esc).join(", ") : ""}</div>
    ${r.reasons.map((x) => `<div class="rej">${esc(x)}</div>`).join("")}</td>
    <td>${esc(r.quality)}</td><td>${r.score}</td><td>${size(r.size)}</td><td>${r.age_days ?? ""}d</td>
    <td><button class="small ${r.accepted ? "primary" : ""}" onclick="grabRow('${kind}', ${itemId}, ${i}, this)">Grab</button></td></tr>`).join("")}</table></div>`;
}
async function grabRow(kind, itemId, i, btn) {
  const r = window._results[i];
  btn.disabled = true;
  await guard(async () => { await api("/grab", { method: "POST", body: { kind, item_id: itemId, guid: r.guid, title: r.title, link: r.link, indexer: r.indexer, indexer_id: r.indexer_id, size: r.size, episode_ids: r.episode_ids } }); toast("Sent to NZBGet"); btn.textContent = "Sent"; });
}

// ------------------------------------------------------------- series ---
async function renderSeries() {
  const series = groupVersions(await api("/series"), (s) => (s.tmdb_id ? "tmdb" + s.tmdb_id : "tvdb" + s.tvdb_id));
  view.innerHTML = `<div class="toolbar"><h2 class="grow">TV <span class="muted small">(${series.length})</span></h2>
    <input id="flt" placeholder="Filter…"><select id="tierf"><option value="">All tiers</option><option value="hd">1080p</option><option value="uhd">4K</option></select>
    ${sortSelect("tv")}
    <label class="small" title="Only titles out at home or on TV, so Omniarr can search for them now"><input type="checkbox" id="outf"> Already out only</label>
    <button id="selbtn" class="admin-only">Select</button>
    <a href="#/add/series"><button class="primary">Add series</button></a></div>${selBar()}<div class="grid" id="g"></div>`;
  const draw = () => {
    const f = $("#flt").value.toLowerCase(), t = $("#tierf").value, out = $("#outf").checked;
    $("#g").innerHTML = sortGroups("tv", series).filter((vs) => (!out || vs.some((v) => v.aired > 0)) && (!f || vs[0].title.toLowerCase().includes(f)) && (!t || vs.some((s) => s.tier === t)))
      .map((vs) => { const s = vs[0]; return `<div class="card" data-id="${s.id}" onclick="libCard(this, '#/show/${s.id}')">${libPick(s.id)}${poster(s.poster, s.title)}
        <div class="meta"><div class="title" title="${esc(s.title)}">${esc(s.title)}</div>
        <div class="chips">${vs.map((v) => `<span class="chip ${v.have >= v.aired && v.aired ? "ok" : ""}">${TIER_LABEL[v.tier]} · ${v.have}/${v.aired}</span>`).join("")}${s.status ? `<span class="chip">${esc(s.status)}</span>` : ""}</div>${sortNote("tv", vs)}</div></div>`; }).join("") || '<p class="muted">Nothing here yet.</p>';
  };
  ["flt", "tierf", "outf", "sortf"].forEach((id) => $("#" + id).addEventListener("input", draw));
  libSelect("tv", draw);
  draw();
}

// The quality profile choices: the library's (value ""), then the plain profiles;
// Anime, SQP and other-language ones (French, German...) only if already chosen.
const plainProfile = (p) => !p.name.startsWith("[") && p.name !== "Base Profile";
// Owner's choice: adding defaults to the 4K library with "Remux only 2160p" (when those options are there).
const X265_TIP = "Take small x265 (HEVC) 1080p releases first, e.g. Amazon WEB-DLs re-encoded by Vyndros. TRaSH normally refuses them.";
const ADD_DEFAULT = { tier: "uhd", profile: "remux-only-2160p" };
function pickDefault(sel, value) { if (sel && [...sel.options].some((o) => o.value === value)) sel.value = value; }
function profileOptions(profiles, libLabel, current, prefix = "") {
  const opt = (p) => `<option value="${esc(p.key)}">${prefix}${esc(p.name)}</option>`;
  const main = profiles.filter(plainProfile);
  const more = profiles.filter((p) => p.key === current && !main.includes(p));
  return `<option value="">${prefix}${esc(libLabel)}</option>` + main.map(opt).join("")
    + (more.length ? `<optgroup label="More">${more.map(opt).join("")}</optgroup>` : "");
}
// Quality menu beside "Add for <library>" (admins; requests carry no quality). It follows the library picked:
// 4K → Remux only (ADD_DEFAULT.profile, when that kind has it), 1080p → the library's quality.
async function addQualityMenu(wrap, kind, tierSel, id) {
  if (!wrap) return;
  wrap.innerHTML = "";
  if (!isAdmin()) return;
  const d = await api(`/profiles/${kind}/uhd`).catch(() => null);
  if (!d || !wrap.isConnected) return;
  wrap.innerHTML = `<select id="${id}" title="${kind === "movie" ? "Movie" : "TV"} quality">${profileOptions(d.profiles, "Library quality", "", kind === "movie" ? "" : "TV: ")}</select>`;
  const sel = wrap.firstChild;
  const follow = () => { sel.value = ""; if (tierSel.value !== "hd") pickDefault(sel, ADD_DEFAULT.profile); };
  follow();
  if (wrap._follow) tierSel.removeEventListener("change", wrap._follow);  // Streaming tab rebuilds it on Movies ↔ TV
  tierSel.addEventListener("change", (wrap._follow = follow));
}
const qualityPick = (id) => ($("#" + id) || {}).value || undefined;
// A title's own quality profile (per version); empty = its library's profile from Settings.
async function qualitySelect(kind, item) {
  const sel = $("#qprof");
  if (!sel || !isAdmin()) return;
  const d = await api(`/profiles/${kind}/${item.tier}`).catch(() => null);
  if (!d) return sel.remove();
  const name = (k) => (d.profiles.find((p) => p.key === k) || { name: k }).name;
  sel.innerHTML = profileOptions(d.profiles, `library default (${name(d.library)})`, item.profile, "Quality: ");
  sel.value = item.profile || "";
  sel.onchange = () => guard(async () => {
    await api(`/${kind === "movie" ? "movies" : "series"}/${item.id}`, { method: "PUT", body: { profile: sel.value } });
    toast(sel.value ? `Quality set to ${name(sel.value)}. Searches use it from now on` : "Back to the library's quality");
  });
}
async function renderShow(id) {
  const s = await api("/series/" + id);
  window._item = s;
  const multi = s.versions.length > 1;
  const seasons = {};
  s.episodes.forEach((e) => (seasons[e.season] = seasons[e.season] || []).push(e));
  const today = new Date().toISOString().slice(0, 10);
  view.innerHTML = `<div class="hero"><div class="detail">${s.poster ? `<img src="${esc(s.poster)}" alt="">` : ""}<div class="info">
    <h2>${esc(s.title)} <span class="muted">(${s.year || "?"})</span></h2><div id="ttag"></div>
    <div class="chips" id="tchips">${s.status ? `<span class="chip">${esc(s.status)}</span>` : ""}<span class="chip">${esc(s.series_type)}</span>
      ${s.tmdb_id ? `<a class="chip" target="_blank" rel="noopener" href="https://www.themoviedb.org/tv/${s.tmdb_id}">TMDB</a>` : ""}
      ${s.tvdb_id ? `<a class="chip" target="_blank" rel="noopener" href="https://thetvdb.com/dereferrer/series/${s.tvdb_id}">TheTVDB</a>` : ""}</div>
    <p>${esc(s.overview)}</p>${versionBar("tv", s)}${isAdmin() ? `<p class="small muted">Folder: <code>${esc(s.path)}</code></p>` : ""}
    ${multi ? `<p class="small"><b>Showing the ${TIER_LABEL[s.tier]} version.</b> Episodes, searches and monitoring below are for this version only.</p>` : ""}
    <div class="toolbar admin-only"><button class="primary" id="as">Search all missing</button><button id="rf">Refresh episode list</button>
      ${multi ? "" : '<select id="tier" title="Move to the other library"><option value="hd">1080p library</option><option value="uhd">4K library</option></select>'}
      <select id="qprof" title="Quality profile for this version: the library's, or any TRaSH profile"><option>Quality…</option></select>
      <select id="stype"><option value="standard">Standard</option><option value="daily">Daily</option><option value="anime">Anime</option></select>
      <label><input type="checkbox" id="mon" ${s.monitored ? "checked" : ""}> Monitored</label>
      <label title="${X265_TIP}"><input type="checkbox" id="x265" ${s.prefer_x265 ? "checked" : ""}> Prefer x265 1080p</label>
      <button id="rs">Rescan folder</button>
      <button class="danger" id="del">${multi ? `Remove ${TIER_LABEL[s.tier]} version` : "Delete"}</button></div></div></div></div>
    ${Object.keys(seasons).sort((a, b) => b - a).map((sn) => {
      const eps = seasons[sn]; const have = eps.filter((e) => e.file_path).length;
      return `<details class="season" ${sn == Math.max(...Object.keys(seasons)) ? "open" : ""}><summary>${sn == 0 ? "Specials" : "Season " + sn} <span class="muted small">${have}/${eps.length}</span>
        <button class="small admin-only" onclick="event.preventDefault();seasonSearch(${id},${sn})">Search season</button>
        <button class="small admin-only" onclick="event.preventDefault();interactive('tv',${id},'/series/${id}/search?season=${sn}&interactive=true')">Interactive</button>
        <button class="small admin-only" onclick="event.preventDefault();monSeason(${id},${sn},true)">Monitor all</button>
        <button class="small admin-only" onclick="event.preventDefault();monSeason(${id},${sn},false)">Unmonitor all</button></summary>
        <div class="table-wrap"><table><tr><th></th><th>#</th><th>Title</th><th>Air date</th><th>File</th><th></th></tr>
        ${eps.map((e) => `<tr><td><input type="checkbox" ${e.monitored ? "checked" : ""} ${isAdmin() ? "" : "disabled"} onchange="monEp(${e.id}, this.checked)"></td><td>${e.episode}</td><td>${esc(e.title || "TBA")}</td><td class="small">${esc(e.air_date || "")}</td>
          <td>${e.download ? `<span class="chip warn">${esc(e.download.status)} ${Math.round(e.download.progress)}%</span>` : e.file_path ? `<span class="chip ok" title="${isAdmin() ? esc(e.file_path) : ""}">${esc(e.file_quality)}</span>` : e.air_date && e.air_date <= today ? (e.monitored ? '<span class="chip bad">Missing</span>' : '<span class="chip">Skipped</span>') : '<span class="chip">Unaired</span>'}</td>
          <td class="admin-only"><button class="small" onclick="epSearch(${id},${e.id},this)">Search</button> <button class="small" onclick="interactive('tv',${id},'/series/${id}/search?episode_id=${e.id}&interactive=true')">…</button></td></tr>`).join("")}</table></div></details>`;
    }).join("")}`;
  $("#stype").value = s.series_type || "standard";
  if ($("#tier")) {
    $("#tier").value = s.tier;
    $("#tier").onchange = () => guard(async () => { await api("/series/" + id, { method: "PUT", body: { tier: $("#tier").value } }); toast("Library changed"); route(); });
  }
  qualitySelect("tv", s);
  $("#stype").onchange = () => guard(() => api("/series/" + id, { method: "PUT", body: { series_type: $("#stype").value } }));
  $("#mon").onchange = () => guard(() => api("/series/" + id, { method: "PUT", body: { monitored: $("#mon").checked } }));
  $("#x265").onchange = () => guard(async () => {
    await api("/series/" + id, { method: "PUT", body: { prefer_x265: $("#x265").checked } });
    toast($("#x265").checked ? "x265 1080p releases come first. Search the show to replace existing files" : "Back to TRaSH's usual choice");
  });
  $("#as").onclick = () => guard(async () => { $("#as").disabled = true; const r = await api(`/series/${id}/search`, { method: "POST" }); toast(`${r.filter((x) => x.accepted).length} acceptable releases found`); route(); });
  $("#rs").onclick = () => rescan(`/series/${id}/rescan`);
  $("#rf").onclick = () => guard(async () => { await api(`/series/${id}/refresh`, { method: "POST" }); toast("Refreshed"); route(); });
  $("#del").onclick = () => guard(() => deleteVersion("tv", s));
  view.insertAdjacentHTML("beforeend", '<div id="tinfo"></div>');
  libraryInfo("tv", s.tmdb_id);
}
async function rescan(path) {
  const rename = await ask("Also rename the files to your TRaSH naming scheme?", "Rescan and rename", "Rescan only");
  await guard(async () => { const r = await api(`${path}?rename=${rename}`, { method: "POST" }); toast(`Found ${r.files} file(s)`); route(); });
}
async function seasonSearch(id, sn) { toast("Searching season " + sn + "…"); await guard(async () => { const r = await api(`/series/${id}/search?season=${sn}`, { method: "POST" }); toast(`${r.filter((x) => x.accepted).length} acceptable releases`); route(); }); }
async function epSearch(id, eid, btn) { btn.disabled = true; await guard(async () => { const r = await api(`/series/${id}/search?episode_id=${eid}`, { method: "POST" }); toast(r.some((x) => x.accepted) ? "Release grabbed" : "Nothing acceptable found"); route(); }); }
async function monEp(eid, on) { await guard(() => api("/episodes/monitor", { method: "PUT", body: { ids: [eid], monitored: on } })); }
async function monSeason(id, sn, on) {
  const s = await api("/series/" + id);
  await guard(() => api("/episodes/monitor", { method: "PUT", body: { ids: s.episodes.filter((e) => e.season == sn).map((e) => e.id), monitored: on } }));
  route();
}

// ---------------------------------------------------------------- add ---
async function renderAdd(start) {  // start: movie | series | collection (from that tab's Add button)
  view.innerHTML = `<h2>Add to library</h2>
  <div class="toolbar"><select id="kind"><option value="movie">Movie</option><option value="series">TV series</option><option value="collection">Movie collection / universe</option></select>
  <input id="term" class="grow" placeholder="Title, optionally with year — or tmdb:603 / tvdb:81189 (TV: tmdb:1399)" autofocus><button class="primary" id="go">Search</button></div>
  <div id="results" class="panel" style="padding:0"></div>
  <div class="newrel"><div class="toolbar"><div class="tabs2" id="nrtabs" style="margin:0"><button data-k="movie">Movies</button><button data-k="tv">TV</button></div>
      <select id="nrwhere" title="Movies: new on streaming services, in cinemas, or out on 4K Blu-ray"><option value="streaming">Streaming</option><option value="cinema">In cinemas</option><option value="disc4k">4K disc</option></select>
      <select id="nrsvc" title="Only titles streaming on this service"><option value="">Every service</option></select>
      <span class="grow"></span>
      <label>${addLabel()} for <select id="nrtier">${tierOptions()}</select></label><span id="nrqw"></span>
      <select id="nrmon" title="TV: which episodes to monitor"><option value="all">All episodes</option><option value="future">Future episodes</option><option value="latest">Latest season</option></select>
      ${isAdmin() ? `<label class="small" id="nrx265w" title="${X265_TIP}"><input type="checkbox" id="nrx265"> Prefer x265 1080p</label>` : ""}
      <label class="small"><input type="checkbox" id="nrsearch" checked> Search on add</label></div>
    <div class="grid" id="nrg"></div><div class="toolbar" style="justify-content:center;margin-top:16px"><button id="nrmore">Load more</button></div></div>`;
  pickDefault($("#nrtier"), ADD_DEFAULT.tier);
  if (["movie", "series", "collection"].includes(start)) $("#kind").value = start;
  if (start === "movie" || start === "series") (window._nr = window._nr || { where: "streaming" }).kind = start === "series" ? "tv" : "movie";
  newReleases();
  const go = () => guard(async () => {
    const kind = $("#kind").value, term = $("#term").value.trim();
    if (!term) return;
    $("#results").innerHTML = '<p class="muted" style="padding:12px">Searching…</p>';
    const res = await api(`/lookup/${kind}?term=${encodeURIComponent(term)}`);
    window._lookup = res;
    // admins can pick the quality up front (default: the 1080p / 4K library's own)
    const profs = isAdmin() && kind !== "collection" ? await api(`/profiles/${kind === "movie" ? "movie" : "tv"}/hd`).catch(() => null) : null;
    const qsel = (i) => (profs ? `<select id="q${i}" title="Quality">${profileOptions(profs.profiles, "Library quality")}</select>` : "");
    if (kind === "collection") {
      $("#results").innerHTML = res.map((r) => `<div class="result-row">${r.poster ? `<img src="${esc(r.poster)}" alt="">` : ""}
        <div class="grow"><b>${esc(r.name)}</b> <span class="chip">${r.source === "keyword" ? "Universe (keyword)" : "Collection"}</span>${r.saved ? ' <span class="chip ok">Added</span>' : ""}<p>${esc(r.overview)}</p></div>
        <div class="add-ctrls"><button class="primary" onclick="openCollection('${r.source}', ${r.id})">View &amp; add</button></div></div>`).join("") || '<p class="muted" style="padding:12px">No collections found. Tip: universes like the MCU are TMDB keywords, so try "marvel cinematic universe".</p>';
      return;
    }
    const href = (r) => (r.tmdb_id ? titleHref(kind === "movie" ? "movie" : "tv", r.tmdb_id) : null);
    $("#results").innerHTML = res.map((r, i) => `<div class="result-row">${r.poster ? (href(r) ? `<a href="${href(r)}"><img src="${esc(r.poster)}" alt=""></a>` : `<img src="${esc(r.poster)}" alt="">`) : ""}
      <div class="grow">${href(r) ? `<a class="title-link" href="${href(r)}"><b>${esc(r.title)}</b></a>` : `<b>${esc(r.title)}</b>`} <span class="muted">${r.year || ""}</span>${r.status ? ` <span class="chip">${esc(r.status)}</span>` : ""}<p>${esc(r.overview)}</p>
        ${r.collection ? `<button class="small" onclick="openCollection('collection', ${r.collection.id})">Part of ${esc(r.collection.name)} — add whole collection…</button>` : ""}</div>
      <div class="add-ctrls">${r.in_library || (!canUhd() && (r.library_tiers || []).includes("hd")) ? '<span class="chip ok">In library</span>' : `
        ${(r.library_tiers || []).length ? `<span class="chip ok">In library: ${r.library_tiers.map((x) => TIER_LABEL[x]).join(", ")}</span>` : ""}
        <select id="t${i}">${tierOptions(true, r.library_tiers || [])}</select>${qsel(i)}
        ${kind === "series" ? `<select id="m${i}"><option value="all">All episodes</option><option value="future">Future episodes</option><option value="latest">Latest season</option>${isAdmin() ? '<option value="none">None</option>' : ""}</select>` : ""}
        ${kind === "series" && isAdmin() ? `<label class="small" title="${X265_TIP}"><input type="checkbox" id="x${i}"> Prefer x265 1080p</label>` : ""}
        <label class="small"><input type="checkbox" id="s${i}" checked> Search now</label>
        <button class="primary" onclick="addItem('${kind}', ${i}, this)">${addLabel()}</button>`}</div></div>`).join("") || '<p class="muted" style="padding:12px">No results.</p>';
    res.forEach((_, i) => { pickDefault($("#t" + i), ADD_DEFAULT.tier); pickDefault($("#q" + i), ADD_DEFAULT.profile); });
  });
  $("#go").onclick = go;
  $("#term").addEventListener("keydown", (e) => e.key === "Enter" && go());
}
// ---- Add page → New releases: Movies (out at home / in cinemas, last 60 days) and new TV shows, click + Add ----
window._nr = window._nr || { kind: "movie", where: "streaming" };
async function newReleases() {
  const nr = window._nr;
  nr.page = 1;
  const tabs = view.querySelectorAll("#nrtabs button");
  const sync = async () => {
    tabs.forEach((b) => b.classList.toggle("active", b.dataset.k === nr.kind));
    $("#nrwhere").style.display = nr.kind === "movie" ? "" : "none";
    $("#nrmon").style.display = nr.kind === "tv" ? "" : "none";
    if ($("#nrx265w")) $("#nrx265w").style.display = nr.kind === "tv" ? "" : "none";
    $("#nrwhere").value = nr.where;
    const svc = nr.kind === "tv" || nr.where === "streaming";
    $("#nrsvc").style.display = svc ? "" : "none";
    if (svc && $("#nrsvc").options.length < 2) {
      window._nrProv = window._nrProv || await api("/providers").then((d) => d.providers.filter((p) => p.kinds.includes("tv"))).catch(() => []);
      const rank = (p) => { const i = PINNED.findIndex((n) => p.name.toLowerCase().replace("+", " plus").startsWith(n)); return i < 0 ? 99 : i; };
      const sorted = [...window._nrProv].sort((a, b) => rank(a) - rank(b) || a.priority - b.priority);
      $("#nrsvc").innerHTML = '<option value="">Every service</option>' + sorted.map((p) => `<option value="${p.id}">${esc(p.name)}</option>`).join("");
      $("#nrsvc").value = nr.provider || "";
    }
    const profs = isAdmin() ? await api(`/profiles/${nr.kind}/hd`).catch(() => null) : null;
    $("#nrqw").innerHTML = profs ? `<select id="nrq" title="Quality">${profileOptions(profs.profiles, "Library quality")}</select>` : "";
    pickDefault($("#nrq"), ADD_DEFAULT.profile);
  };
  const load = async (reset) => {
    const disc = nr.kind === "movie" && nr.where === "disc4k";
    if (reset) { nr.page = 1; $("#nrg").innerHTML = `<p class="muted">${disc ? "Checking recent disc releases for 4K… (a few seconds the first time)" : "Loading…"}</p>`; }
    const kind = nr.kind, where = nr.where, svc = (kind === "tv" || where === "streaming") && nr.provider;
    const d = await api(`/new/${kind}?page=${nr.page}&where=${where}${svc ? `&provider=${nr.provider}` : ""}`);
    if (kind !== nr.kind || (kind === "movie" && where !== nr.where) || !$("#nrg")) return;  // switched or left meanwhile
    nr.items = reset ? d.results : [...(nr.items || []), ...d.results];
    $("#nrg").innerHTML = nr.items.map((r, i) => `<div class="card" onclick="location.hash='${titleHref(kind, r.tmdb_id)}'" title="${esc(r.overview || "")}">${poster(r.poster, r.title)}
      <div class="meta"><div class="title" title="${esc(r.title)}">${esc(r.title)}</div>
      <div class="chips"><span class="chip">${esc(r.date || "")}</span>${r.rating ? `<span class="chip">★ ${r.rating.toFixed(1)}</span>` : ""}${r.bluray ? `<a class="chip" href="${esc(r.bluray)}" target="_blank" rel="noopener" onclick="event.stopPropagation()" title="Disc details at Blu-ray.com">Blu-ray.com</a>` : ""}</div>
      ${r.library_tiers.length ? `<span class="chip ok">In library</span>` : `<button class="small primary add-btn" onclick="event.stopPropagation();nrAdd(${i}, this)">+ ${addLabel()}</button>`}</div></div>`).join("") || '<p class="muted">Nothing new found.</p>';
    $("#nrmore").style.display = d.page < d.total_pages ? "" : "none";
  };
  tabs.forEach((b) => (b.onclick = () => { nr.kind = b.dataset.k; guard(async () => { await sync(); await load(true); }); }));
  $("#nrwhere").onchange = () => { nr.where = $("#nrwhere").value; guard(async () => { await sync(); await load(true); }); };
  $("#nrsvc").onchange = () => { nr.provider = +$("#nrsvc").value || null; guard(() => load(true)); };
  $("#nrmore").onclick = () => { nr.page++; guard(() => load(false)); };
  await guard(async () => { await sync(); await load(true); });
}
async function nrAdd(i, btn) {
  const nr = window._nr, r = nr.items[i];
  btn.disabled = true; btn.textContent = isAdmin() ? "Adding…" : "Requesting…";
  await guard(async () => {
    const common = { tmdb_id: r.tmdb_id, tier: $("#nrtier").value, search: $("#nrsearch").checked, profile: ($("#nrq") || {}).value || undefined };
    const item = await addOrRequest(nr.kind, nr.kind === "tv" ? { ...common, monitor: $("#nrmon").value, prefer_x265: !!($("#nrx265") || {}).checked } : common);
    r.library_tiers = item.requested ? [] : [common.tier];
    btn.outerHTML = item.requested ? '<span class="chip warn">Requested</span>' : '<span class="chip ok">Added</span>';
    if (isAdmin()) toast(`Added ${item.title}`);
  });
  if (btn.isConnected) { btn.disabled = false; btn.textContent = "+ " + addLabel(); }
}

// Admins add straight to the library; users create a request (auto-approved if an admin allowed that).
async function addOrRequest(kind, body) {
  if (!isAdmin()) {
    const r = await api("/requests", { method: "POST", body: { kind, ...body } });
    const ok = r.status === "approved" || r.status === "available";
    toast(r.duplicate ? `${r.title} has already been requested` : ok ? `Added ${r.title}` : r.status === "failed" ? `${r.title}: ${r.note}` : `Requested ${r.title} — waiting for an admin to approve`, r.status === "failed");
    refreshBadge();
    return { id: ok ? r.item_id : null, requested: !ok, title: r.title };
  }
  if (kind === "movie") return api("/movies", { method: "POST", body });
  if (kind === "tv") return api("/series", { method: "POST", body });
  return api("/collections", { method: "POST", body });
}
const addLabel = () => (isAdmin() ? "Add" : "Request");

async function addItem(kind, i, btn) {
  const r = window._lookup[i]; btn.disabled = true;
  await guard(async () => {
    btn.textContent = isAdmin() ? "Adding…" : "Requesting…";
    const res = kind === "movie"
      ? await addOrRequest("movie", { tmdb_id: r.tmdb_id, tier: $("#t" + i).value, search: $("#s" + i).checked, profile: ($("#q" + i) || {}).value || undefined })
      : await addOrRequest("tv", { tvdb_id: r.tvdb_id || undefined, tmdb_id: r.tmdb_id || undefined, tier: $("#t" + i).value, monitor: $("#m" + i).value, search: $("#s" + i).checked, profile: ($("#q" + i) || {}).value || undefined, prefer_x265: !!($("#x" + i) || {}).checked });
    if (isAdmin()) toast(`Added ${res.title}`);
    btn.textContent = res.requested ? "Requested" : "Added";
  });
}

// ----------------------------------------------------------- discover ---
const PINNED = ["netflix", "apple tv", "amazon prime video", "disney plus", "max", "hulu", "paramount plus", "peacock"];
async function renderDiscover(pid) {
  if (pid) return renderProvider(+pid);
  const { region, providers } = await api("/providers");
  const pinRank = (p) => { const i = PINNED.findIndex((n) => p.name.toLowerCase().replace("+", " plus").startsWith(n)); return i < 0 ? 99 : i; };
  const sorted = [...providers].sort((a, b) => pinRank(a) - pinRank(b) || a.priority - b.priority);
  const tile = (p) => `<a class="provider" href="#/discover/${p.id}">${p.logo ? `<img src="${esc(p.logo)}" alt="">` : ""}<span>${esc(p.name)}</span></a>`;
  view.innerHTML = `<div class="toolbar"><h2 class="grow">Streaming services <span class="muted small">available in ${esc(region)}</span></h2>
    <input id="pf" placeholder="Find a service…"></div>
    <div class="providers" id="pg">${sorted.slice(0, 24).map(tile).join("")}</div>
    <div class="toolbar" style="margin-top:14px"><button id="pmore">Show all ${providers.length} services</button>
    <span class="small muted">Change the country under Settings → Metadata. Data from TMDB / JustWatch.</span></div>`;
  $("#pmore").onclick = () => { $("#pg").innerHTML = sorted.map(tile).join(""); $("#pmore").remove(); };
  $("#pf").addEventListener("input", () => { const f = $("#pf").value.toLowerCase(); $("#pg").innerHTML = sorted.filter((p) => p.name.toLowerCase().includes(f)).map(tile).join(""); });
}
const disc = { kind: "movie", sort: "popular", originals: false, page: 1 };
async function renderProvider(pid) {
  const { providers } = await api("/providers");
  const all = pid === 0;  // the Christmas tab: Christmas movies on every service
  const prov = all ? { name: `Christmas movies ${new Date().getFullYear()}`, kinds: ["movie"] }
    : providers.find((p) => p.id === pid) || { name: "Service", kinds: ["movie", "tv"] };
  if (!prov.kinds.includes(disc.kind)) disc.kind = prov.kinds[0];
  disc.page = 1; disc.sel = new Set(); disc.pid = pid; disc.more = false; disc.total = 0;
  view.innerHTML = `<div class="toolbar"><div class="prov-head grow">${prov.logo ? `<img src="${esc(prov.logo)}" alt="">` : ""}<h2 style="margin:0">${esc(prov.name)}</h2><span class="muted small" id="dcount"></span></div>
    ${all ? `<label class="small" title="Hallmark movies have their own tab"><input type="checkbox" id="dnohm" ${disc.noHallmark !== false ? "checked" : ""}> Hide Hallmark</label><select id="dsvc"><option value="">Every service</option></select>` : '<a href="#/discover"><button>All services</button></a>'}</div>
    ${all ? '<p class="small muted">Christmas movies coming out in ${new Date().getFullYear()} (moves on to the next year on 1 January), wherever they are (streaming, TV premieres, cinemas). Anything you add goes into the Christmas Movies folder.</p>' : ""}
    <div class="toolbar"><div class="tabs2" style="margin:0">${["movie", "tv"].filter((k) => prov.kinds.includes(k)).map((k) => `<button data-k="${k}" class="${disc.kind === k ? "active" : ""}">${k === "movie" ? "Movies" : "TV shows"}</button>`).join("")}</div>
      <select id="dsort"><option value="popular">Most popular</option><option value="newest">Newest</option><option value="rating">Top rated</option><option value="title">A–Z</option></select>
      <label id="dxmasw" title="Christmas movies from this year on: tagged Christmas on TMDB, a Christmas word in the title, or (Hallmark) premiering in the Countdown to Christmas season"><input type="checkbox" id="dxmas" ${disc.christmas ? "checked" : ""}> Christmas movies (${new Date().getFullYear()} on)</label>
      ${prov.originals ? `<label id="dorigw"><input type="checkbox" id="dorig" ${disc.originals ? "checked" : ""}> ${esc(prov.name)} originals only</label>` : ""}
      <span class="grow"></span>
      <label>${addLabel()} for <select id="dtier">${tierOptions()}</select></label><span id="dqw"></span>
      <select id="dmon" title="TV: which episodes to monitor"><option value="all">All episodes</option><option value="future">Future episodes</option><option value="latest">Latest season</option></select>
      <label class="small"><input type="checkbox" id="dsearch" checked> Search on add</label></div>
    <div class="toolbar selbar"><button class="small" id="dall">Select all</button><button class="small" id="dnone">Clear</button>
      <label class="small" title="Hide titles that haven't been released yet"><input type="checkbox" id="dout" ${disc.released ? "checked" : ""}> Already out only</label>
      <button class="small primary" id="dbulk" disabled>${addLabel()} selected</button><span class="small muted" id="dprog"></span></div>
    <div class="grid" id="dg"></div><div class="toolbar" style="justify-content:center;margin-top:16px"><button id="dmore">Load more</button></div>`;
  $("#dsort").value = disc.sort;
  pickDefault($("#dtier"), ADD_DEFAULT.tier);
  if (all) { disc.kind = "movie"; $("#dsort").style.display = "none"; }
  const showMon = () => { addQualityMenu($("#dqw"), disc.kind, $("#dtier"), "dq"); $("#dmon").style.display = disc.kind === "tv" ? "" : "none"; $("#dxmasw").style.display = disc.kind === "movie" && !all ? "" : "none"; if ($("#dorigw")) $("#dorigw").style.display = disc.kind === "tv" ? "" : "none"; };
  showMon();
  const load = async (reset) => {
    if (reset) { disc.page = 1; $("#dg").innerHTML = `<p class="muted">${all ? "Finding Christmas movies on every service… (the first time takes up to a minute)" : "Loading…"}</p>`; }
    const d = await api(`/providers/${pid}/${disc.kind}?page=${disc.page}&sort=${disc.sort}&originals=${disc.kind === "tv" && disc.originals}&released=${!!disc.released}&christmas=${disc.kind === "movie" && !!disc.christmas}`);
    window._disc = reset ? d.results : [...(window._disc || []), ...d.results];
    $("#dcount").textContent = `${d.total_results.toLocaleString()} ${disc.kind === "movie" ? "movies" : "shows"}`;
    if (all && $("#dsvc")) {
      const svcs = [...new Set(window._disc.flatMap((r) => r.services || []))].sort(), cur = $("#dsvc").value;
      $("#dsvc").innerHTML = `<option value="">Every service</option><option value="-">Not streaming yet</option>${svcs.map((s) => `<option ${s === cur ? "selected" : ""}>${esc(s)}</option>`).join("")}`;
      $("#dsvc").value = cur;
      const f = cur; if (f) window._disc = window._disc.filter((r) => f === "-" ? !(r.services || []).length : (r.services || []).includes(f));
      if (disc.noHallmark !== false) window._disc = window._disc.filter((r) => !r.hallmark);
      $("#dcount").textContent = `${window._disc.length} movies`;
    }
    disc.total = d.total_results; disc.more = d.page < d.total_pages;
    $("#dg").innerHTML = window._disc.map((r, i) => `<div class="card" onclick="location.hash='${titleHref(disc.kind, r.tmdb_id)}'" title="${esc(r.overview)}">${r.library_id ? "" : `<label class="pick" onclick="event.stopPropagation()"><input type="checkbox" data-id="${r.tmdb_id}" ${disc.sel.has(r.tmdb_id) ? "checked" : ""} onchange="discPick(this)"></label>`}${poster(r.poster, r.title)}
      <div class="meta"><div class="title" title="${esc(r.title)}">${esc(r.title)}</div>
      <div class="chips"><span class="chip">${all ? esc(r.date || "TBA") : r.year || "TBA"}</span>${r.rating ? `<span class="chip">★ ${r.rating.toFixed(1)}</span>` : ""}</div>
      ${all ? `<div class="small muted" style="margin:2px 0 4px">${esc((r.services || []).join(", ") || "Not streaming yet")}</div>` : ""}
      ${r.library_id ? '<span class="chip ok">In library</span>' : `<button class="small primary add-btn" onclick="event.stopPropagation();discAdd(${i}, this)">+ ${addLabel()}</button>`}</div></div>`).join("") || '<p class="muted">Nothing found.</p>';
    $("#dmore").style.display = disc.more ? "" : "none";
    discSelCount();
  };
  disc.load = load;
  view.querySelectorAll(".tabs2 button").forEach((b) => (b.onclick = () => { disc.kind = b.dataset.k; view.querySelectorAll(".tabs2 button").forEach((x) => x.classList.toggle("active", x === b)); showMon(); guard(() => load(true)); }));
  $("#dsort").onchange = () => { disc.sort = $("#dsort").value; guard(() => load(true)); };
  if ($("#dsvc")) $("#dsvc").onchange = () => { disc.sel.clear(); guard(() => load(true)); };
  if ($("#dnohm")) $("#dnohm").onchange = () => { disc.noHallmark = $("#dnohm").checked; disc.sel.clear(); guard(() => load(true)); };
  if ($("#dorig")) $("#dorig").onchange = () => { disc.originals = $("#dorig").checked; guard(() => load(true)); };
  $("#dmore").onclick = () => { disc.page++; guard(() => load(false)); };
  $("#dxmas").onchange = () => {
    disc.christmas = $("#dxmas").checked; disc.sel.clear(); discSelCount();
    if (disc.christmas) $("#dg").innerHTML = '<p class="muted">Finding Christmas movies… (checks each title, takes a few seconds)</p>';
    guard(() => load(true));
  };
  $("#dout").onchange = () => {  // hidden titles drop out of the selection too
    disc.released = $("#dout").checked; disc.sel.clear(); discSelCount(); guard(() => load(true));
  };
  $("#dall").onclick = discSelectAll;
  $("#dnone").onclick = () => { disc.sel.clear(); view.querySelectorAll("#dg .pick input").forEach((b) => (b.checked = false)); discSelCount(); };
  $("#dbulk").onclick = () => guard(discBulkAdd);
  await load(true);
}
function discPick(box) { box.checked ? disc.sel.add(+box.dataset.id) : disc.sel.delete(+box.dataset.id); discSelCount(); }
function discSelCount() {
  const n = disc.sel.size, b = $("#dbulk");
  if (!b) return;
  b.disabled = !n; b.textContent = `${addLabel()} selected${n ? ` (${n.toLocaleString()})` : ""}`;
}
function discSelectAll() {  // only the titles loaded on screen; "Load more" then Select all adds the next batch
  window._disc.filter((r) => !r.library_id).forEach((r) => disc.sel.add(r.tmdb_id));
  view.querySelectorAll("#dg .pick input").forEach((b) => (b.checked = true));
  discSelCount();
}
async function discBulkAdd() {
  const picks = window._disc.filter((r) => disc.sel.has(r.tmdb_id) && !r.library_id);
  if (!picks.length) return;
  const search = $("#dsearch").checked, tier = $("#dtier").value, NOW = 20;
  const kindWord = disc.kind === "movie" ? "movies" : "shows";
  const note = !search ? "They won't be searched until you search for them." : picks.length > NOW
    ? `The first ${NOW} are searched right away; the rest are picked up by the backlog search (10 an hour) so your indexer's API limit isn't used up at once. Downloads only start when the download disk has room.`
    : "Each one is searched right away.";
  if (!await ask(`${addLabel()} ${picks.length.toLocaleString()} ${kindWord} to the ${tier === "uhd" ? "4K" : tier === "both" ? "1080p and 4K" : "1080p"} library?\n\n${note}`)) return;
  const bulk = $("#dbulk"), prog = $("#dprog");
  bulk.disabled = true;
  let done = 0, failed = 0;
  for (const [n, r] of picks.entries()) {
    prog.textContent = `${isAdmin() ? "Adding" : "Requesting"} ${n + 1} of ${picks.length}: ${r.title}`;
    try {
      const body = { tmdb_id: r.tmdb_id, tier, search: search && n < NOW, christmas: disc.pid === 0 || !!disc.christmas, profile: qualityPick("dq") };
      const item = await (disc.kind === "movie" ? addOrRequest("movie", body) : addOrRequest("tv", { ...body, monitor: $("#dmon").value }));
      r.library_id = item.id || true; disc.sel.delete(r.tmdb_id); done++;
      const card = view.querySelector(`#dg .pick input[data-id="${r.tmdb_id}"]`)?.closest(".card");
      if (card) { card.querySelector(".pick")?.remove(); card.querySelector(".add-btn")?.replaceWith(Object.assign(document.createElement("span"), { className: `chip ${item.requested ? "warn" : "ok"}`, textContent: item.requested ? "Requested" : "Added" })); }
    } catch (e) { failed++; }
    discSelCount();
  }
  prog.textContent = "";
  toast(`${isAdmin() ? "Added" : "Requested"} ${done} ${kindWord}${failed ? `, ${failed} failed (already in the library or not found)` : ""}`, !!failed);
  discSelCount();
}
async function discAdd(i, btn) {
  const r = window._disc[i];
  btn.disabled = true; btn.textContent = "Adding…";
  await guard(async () => {
    const tier = $("#dtier").value, search = $("#dsearch").checked;
    const item = disc.kind === "movie"
      ? await addOrRequest("movie", { tmdb_id: r.tmdb_id, tier, search, christmas: disc.pid === 0 || !!disc.christmas, profile: qualityPick("dq") })
      : await addOrRequest("tv", { tmdb_id: r.tmdb_id, tier, monitor: $("#dmon").value, search, profile: qualityPick("dq") });
    r.library_id = item.id;
    btn.outerHTML = item.requested ? '<span class="chip warn">Requested</span>' : '<span class="chip ok">Added</span>';
    if (isAdmin()) toast(`Added ${item.title}`);
  });
  if (btn.isConnected) { btn.disabled = false; btn.textContent = "+ " + addLabel(); }
}

// ------------------------------------------------------------- people ---
// People tab (2026-12-06, the owner): find an actor / director, see everything they've been in, add any of it.
const PP = { q: "", results: null, kind: "all", dept: "", sort: "newest", hideSelf: true, released: false, missing: false };
async function renderPeople(id) {
  if (id) return renderPerson(+id);
  view.innerHTML = `<div class="toolbar"><h2 class="grow">People</h2></div>
    <form class="toolbar" id="ppf"><input id="ppq" class="grow" placeholder="Actor, director, writer…" value="${esc(PP.q)}" autocomplete="off"><button class="primary">Search</button></form>
    <div class="grid" id="ppg"></div>`;
  const draw = () => {
    $("#ppg").innerHTML = PP.results == null ? '<p class="muted">Search for a name to see every movie and show they\'ve been in.</p>'
      : PP.results.map((p) => `<div class="card" onclick="location.hash='#/people/${p.id}'">${poster(p.photo, p.name)}
        <div class="meta"><div class="title" title="${esc(p.name)}">${esc(p.name)}</div>
        ${p.department ? `<div class="chips"><span class="chip">${esc(p.department === "Acting" ? "Actor" : p.department)}</span></div>` : ""}
        <div class="small muted">${esc(p.known_for.join(", "))}</div></div></div>`).join("") || '<p class="muted">No one found.</p>';
  };
  $("#ppf").onsubmit = (e) => {
    e.preventDefault();
    PP.q = $("#ppq").value.trim();
    if (!PP.q) return;
    $("#ppg").innerHTML = '<p class="muted">Searching…</p>';
    guard(async () => { PP.results = await api("/people?q=" + encodeURIComponent(PP.q)); draw(); });
  };
  draw();
  $("#ppq").focus();
}
const DEPT_LABEL = { Acting: "Acting", Directing: "Directing", Writing: "Writing", Production: "Producing", Creator: "Created", Sound: "Music / sound", Camera: "Camera", Editing: "Editing" };
async function renderPerson(id) {
  const p = await api("/people/" + id);
  PP.person = p; PP.sel = new Set();
  const today = new Date().toISOString().slice(0, 10);
  const age = (from, to) => { if (!from) return ""; const a = new Date(to || today), b = new Date(from); return Math.floor((a - b) / 31557600000); };
  const depts = [...new Set(p.credits.flatMap((c) => c.departments))].sort((a, b) => (a === "Acting" ? -1 : b === "Acting" ? 1 : a.localeCompare(b)));
  if (PP.personId !== p.id) { PP.personId = p.id; PP.dept = depts.includes(p.department) ? p.department : ""; }  // a new person opens on what they're known for
  if (!depts.includes(PP.dept)) PP.dept = "";
  view.innerHTML = `<div class="hero"><div class="detail">${p.photo ? `<img src="${esc(p.photo)}" alt="">` : ""}<div class="info">
    <h2>${esc(p.name)}</h2>
    <div class="chips">${p.department ? `<span class="chip">Known for ${esc((DEPT_LABEL[p.department] || p.department).toLowerCase())}</span>` : ""}
      ${p.birthday ? `<span class="chip">Born ${fmtDate(p.birthday)}${p.deathday ? "" : ` (${age(p.birthday)})`}</span>` : ""}
      ${p.deathday ? `<span class="chip">Died ${fmtDate(p.deathday)} (${age(p.birthday, p.deathday)})</span>` : ""}
      ${p.place_of_birth ? `<span class="chip">${esc(p.place_of_birth)}</span>` : ""}
      <a class="chip" target="_blank" rel="noopener" href="https://www.themoviedb.org/person/${p.id}">TMDB</a>
      ${p.imdb_id ? `<a class="chip" target="_blank" rel="noopener" href="https://www.imdb.com/name/${esc(p.imdb_id)}">IMDb</a>` : ""}</div>
    ${p.biography ? `<p class="bio clamp" id="ppbio" title="Click to read more">${esc(p.biography)}</p>` : ""}
  </div></div></div>
  <div class="toolbar"><div class="tabs2" style="margin:0" id="ppk"></div>
    <select id="ppd"><option value="">Every role</option>${depts.map((d) => `<option value="${esc(d)}">${esc(DEPT_LABEL[d] || d)}</option>`).join("")}</select>
    <select id="pps"><option value="newest">Newest</option><option value="oldest">Oldest</option><option value="popular">Most popular</option><option value="rating">Top rated</option><option value="title">A–Z</option></select>
    <label class="small" title="Talk shows, news, award shows and anything they only appear in as themselves"><input type="checkbox" id="ppself"> Hide talk shows &amp; appearances as themselves</label>
    <span class="grow"></span>
    <label>${addLabel()} for <select id="pptier">${tierOptions()}</select></label><span id="ppqm"></span><span id="ppqt"></span>
    <select id="ppmon" title="TV: which episodes to monitor"><option value="all">All episodes</option><option value="future">Future episodes</option><option value="latest">Latest season</option></select>
    <label class="small"><input type="checkbox" id="ppsearch" checked> Search on add</label></div>
  <div class="toolbar selbar"><button class="small" id="ppall">Select all shown</button><button class="small" id="ppnone">Clear</button>
    <label class="small"><input type="checkbox" id="ppout"> Already out only</label>
    <label class="small"><input type="checkbox" id="ppmiss"> Not in library only</label>
    <button class="small primary" id="ppbulk" disabled>${addLabel()} selected</button><span class="small muted" id="ppprog"></span><span class="grow"></span><span class="small muted" id="ppcount"></span></div>
  <div class="grid" id="ppg"></div>`;
  $("#ppd").value = PP.dept; $("#pps").value = PP.sort; $("#ppself").checked = PP.hideSelf; $("#ppout").checked = PP.released; $("#ppmiss").checked = PP.missing;
  pickDefault($("#pptier"), ADD_DEFAULT.tier);
  await Promise.all([addQualityMenu($("#ppqm"), "movie", $("#pptier"), "ppqmov"), addQualityMenu($("#ppqt"), "tv", $("#pptier"), "ppqtv")]);
  if ($("#ppbio")) $("#ppbio").onclick = () => $("#ppbio").classList.toggle("clamp");
  $("#ppd").onchange = () => { PP.dept = $("#ppd").value; ppDraw(); };
  $("#pps").onchange = () => { PP.sort = $("#pps").value; ppDraw(); };
  $("#ppself").onchange = () => { PP.hideSelf = $("#ppself").checked; ppDraw(); };
  $("#ppout").onchange = () => { PP.released = $("#ppout").checked; ppDraw(); };
  $("#ppmiss").onchange = () => { PP.missing = $("#ppmiss").checked; ppDraw(); };
  $("#ppall").onclick = () => { PP.shown.filter(ppCanAdd).forEach((c) => PP.sel.add(ppKey(c))); ppDraw(); };
  $("#ppnone").onclick = () => { PP.sel.clear(); ppDraw(); };
  $("#ppbulk").onclick = () => guard(ppBulkAdd);
  ppDraw();
}
const ppKey = (c) => c.kind + c.tmdb_id;
const ppCanAdd = (c) => !c.library.length && !c.requested;
function ppFiltered(kind) {
  const today = new Date().toISOString().slice(0, 10);
  return PP.person.credits.filter((c) => (kind === "all" || c.kind === kind) && (!PP.dept || c.departments.includes(PP.dept))
    && !(PP.hideSelf && (c.self || c.talk)) && !(PP.released && !(c.date && c.date <= today)) && !(PP.missing && c.library.length));
}
function ppDraw() {
  const today = new Date().toISOString().slice(0, 10);
  const n = { all: ppFiltered("all").length, movie: ppFiltered("movie").length, tv: ppFiltered("tv").length };
  $("#ppk").innerHTML = [["all", "All"], ["movie", "Movies"], ["tv", "TV shows"]].map(([k, l]) => `<button data-k="${k}" class="${PP.kind === k ? "active" : ""}">${l} <span class="muted small">${n[k]}</span></button>`).join("");
  $("#ppk").querySelectorAll("button").forEach((b) => (b.onclick = () => { PP.kind = b.dataset.k; ppDraw(); }));
  $("#ppmon").style.display = $("#ppqt").style.display = PP.kind === "movie" ? "none" : "";
  $("#ppqm").style.display = PP.kind === "tv" ? "none" : "";
  const sorters = {
    newest: (a, b) => (b.date || "9999").localeCompare(a.date || "9999"), oldest: (a, b) => (a.date || "9999").localeCompare(b.date || "9999"),
    popular: (a, b) => b.popularity - a.popularity, rating: (a, b) => (b.votes >= 20 ? b.rating || 0 : 0) - (a.votes >= 20 ? a.rating || 0 : 0),
    title: (a, b) => (a.title || "").localeCompare(b.title || ""),
  };
  const list = PP.shown = ppFiltered(PP.kind).sort(sorters[PP.sort]);
  const role = (c) => {
    const crew = c.departments.filter((d) => d !== "Acting").length ? c.roles.filter((r) => !c.departments.includes("Acting") || /^(Director|Writer|Screenplay|Producer|Executive Producer|Creator|Novel|Story)$/.test(r)) : [];
    const acted = c.departments.includes("Acting") ? c.roles.filter((r) => !crew.includes(r)) : [];
    return [...crew.slice(0, 3), ...acted.slice(0, 2).map((r) => "as " + r)].join(" · ") + (c.episodes ? ` · ${c.episodes} ep` : "");
  };
  $("#ppcount").textContent = `${list.length} shown`;
  $("#ppg").innerHTML = list.map((c, i) => `<div class="card" onclick="location.hash='${titleHref(c.kind, c.tmdb_id)}'" title="${esc(c.overview || "")}">${ppCanAdd(c) ? `<label class="pick" onclick="event.stopPropagation()"><input type="checkbox" ${PP.sel.has(ppKey(c)) ? "checked" : ""} onchange="ppPick(${i}, this.checked)"></label>` : ""}${poster(c.poster, c.title)}
    <div class="meta"><div class="title" title="${esc(c.title)}">${esc(c.title)}</div>
    <div class="chips">${PP.kind === "all" ? `<span class="chip">${c.kind === "movie" ? "Movie" : "TV"}</span>` : ""}<span class="chip">${c.year || "TBA"}</span>${c.date > today ? '<span class="chip warn">Upcoming</span>' : ""}${c.rating && c.votes >= 20 ? `<span class="chip">★ ${c.rating.toFixed(1)}</span>` : ""}</div>
    <div class="small muted" style="margin:2px 0 4px">${esc(role(c))}</div>
    ${c.library.length ? `<span class="chip ok">In library: ${c.library.map((v) => TIER_LABEL[v.tier] || v.tier).join(", ")}</span>` : c.requested ? '<span class="chip warn">Requested</span>'
      : `<button class="small primary add-btn" onclick="event.stopPropagation();ppAdd(${i}, this)">+ ${addLabel()}</button>`}</div></div>`).join("") || '<p class="muted">Nothing matches these filters.</p>';
  ppSelCount();
}
function ppPick(i, on) { const c = PP.shown[i]; on ? PP.sel.add(ppKey(c)) : PP.sel.delete(ppKey(c)); ppSelCount(); }
function ppSelCount() {
  const n = PP.sel.size, b = $("#ppbulk");
  if (!b) return;
  b.disabled = !n; b.textContent = `${addLabel()} selected${n ? ` (${n})` : ""}`;
}
function ppBody(c, search) {
  const body = { tmdb_id: c.tmdb_id, tier: $("#pptier").value, search, profile: qualityPick(c.kind === "movie" ? "ppqmov" : "ppqtv") };
  return c.kind === "movie" ? body : { ...body, monitor: $("#ppmon").value };
}
function ppMark(c, item) {
  if (item.requested) c.requested = true; else c.library = [{ id: item.id, tier: $("#pptier").value }];
}
async function ppAdd(i, btn) {
  const c = PP.shown[i];
  btn.disabled = true; btn.textContent = isAdmin() ? "Adding…" : "Requesting…";
  await guard(async () => {
    const item = await addOrRequest(c.kind, ppBody(c, $("#ppsearch").checked));
    ppMark(c, item); PP.sel.delete(ppKey(c)); ppSelCount();
    btn.closest(".card")?.querySelector(".pick")?.remove();
    btn.outerHTML = item.requested ? '<span class="chip warn">Requested</span>' : '<span class="chip ok">Added</span>';
    if (isAdmin()) toast(`Added ${item.title}`);
  });
  if (btn.isConnected) { btn.disabled = false; btn.textContent = "+ " + addLabel(); }
}
async function ppBulkAdd() {
  const picks = PP.person.credits.filter((c) => PP.sel.has(ppKey(c)) && ppCanAdd(c));
  if (!picks.length) return;
  const search = $("#ppsearch").checked, tier = $("#pptier").value, NOW = 20;
  const movies = picks.filter((c) => c.kind === "movie").length, shows = picks.length - movies;
  const what = [movies && `${movies} movie${movies > 1 ? "s" : ""}`, shows && `${shows} show${shows > 1 ? "s" : ""}`].filter(Boolean).join(" and ");
  const note = !search ? "They won't be searched until you search for them." : picks.length > NOW
    ? `The first ${NOW} are searched right away; the rest are picked up by the backlog search so your indexer's API limit isn't used up at once. Downloads only start when the download disk has room.`
    : "Each one is searched right away.";
  if (!await ask(`${addLabel()} ${what} to the ${tier === "uhd" ? "4K" : tier === "both" ? "1080p and 4K" : "1080p"} library?\n\n${note}`)) return;
  const bulk = $("#ppbulk"), prog = $("#ppprog");
  bulk.disabled = true;
  let done = 0; const failed = [];
  for (const [n, c] of picks.entries()) {
    if (!prog.isConnected) break;  // left the page: stop rather than keep adding unseen
    prog.textContent = `${isAdmin() ? "Adding" : "Requesting"} ${n + 1} of ${picks.length}: ${c.title}`;
    try { ppMark(c, await addOrRequest(c.kind, ppBody(c, search && n < NOW))); done++; } catch (e) { failed.push(`${c.title}: ${e.message}`); }
    PP.sel.delete(ppKey(c));
  }
  if (!prog.isConnected) return;
  prog.textContent = "";
  ppDraw();
  if (failed.length) tell(`${isAdmin() ? "Added" : "Requested"} ${done} of ${picks.length}. These failed:\n\n${failed.slice(0, 20).join("\n")}${failed.length > 20 ? `\n… and ${failed.length - 20} more` : ""}`);
  else toast(`${isAdmin() ? "Added" : "Requested"} ${done} title${done === 1 ? "" : "s"}`);
}

// -------------------------------------------------------- collections ---
async function openCollection(source, id) {
  modal('<p class="muted">Loading collection…</p>');
  const c = await guard(() => api(`/collection/${source}/${id}`));
  if (!c) return closeModal();
  const today = new Date().toISOString().slice(0, 10);
  const saved = c.saved;
  const excluded = new Set(saved ? JSON.parse(saved.excluded || "[]") : []);
  $("#modal .modal-body").innerHTML = `<div class="toolbar"><h2 class="grow">${esc(c.name)} <span class="muted small">${c.parts.length} movies</span></h2><button onclick="closeModal()">Close</button></div>
    ${c.overview ? `<p class="muted">${esc(c.overview)}</p>` : ""}
    <div class="panel"><div class="toolbar">
      <label>Library <select id="ctier">${tierOptions(false)}</select></label>
      <label><input type="checkbox" id="cmon" ${!saved || saved.monitored ? "checked" : ""}> Add future movies in this collection automatically</label>
      <label><input type="checkbox" id="csearch" checked> Search now</label>
      <span class="grow"></span><button class="small" id="call">Select all</button><button class="small" id="cnone">Select none</button>
      <button class="primary" id="cadd">${addLabel()} selected</button></div></div>
    <div class="table-wrap"><table><tr><th></th><th></th><th>Movie</th><th>Released</th><th></th></tr>
    ${c.parts.map((p) => `<tr><td><input type="checkbox" class="cpick" value="${p.tmdb_id}" ${p.in_library ? "checked disabled" : excluded.has(p.tmdb_id) ? "" : "checked"}></td>
      <td>${p.poster ? `<img src="${esc(p.poster)}" alt="" style="width:40px;border-radius:3px">` : ""}</td>
      <td><a class="title-link" href="${titleHref("movie", p.tmdb_id)}" onclick="closeModal()"><b>${esc(p.title)}</b></a> <span class="muted">${p.year || ""}</span></td>
      <td class="small">${esc(p.release_date || "TBA")}${!p.release_date || p.release_date > today ? ' <span class="chip warn">upcoming</span>' : ""}</td>
      <td>${p.in_library ? `${(p.tiers || [p.tier]).map(tierChip).join("")} <span class="chip ${p.has_file ? "ok" : ""}">${p.has_file ? "Downloaded" : "In library"}</span>` : ""}</td></tr>`).join("")}</table></div>
    <p class="small muted">Unticked movies are remembered and won't be added automatically later. Upcoming movies are added now, searched once, and watched for until they turn up.</p>`;
  if (saved && (saved.tier === "hd" || canUhd())) $("#ctier").value = saved.tier;
  // a movie already in the library can still get its other version when the collection is set to both
  if (canUhd()) $("#ctier").addEventListener("change", () => document.querySelectorAll(".cpick").forEach((b) => {
    const p = c.parts.find((x) => x.tmdb_id === +b.value);
    if (p && p.in_library) { const missing = $("#ctier").value === "both" ? (p.tiers || []).length < 2 : !(p.tiers || []).includes($("#ctier").value); b.disabled = !missing; b.checked = missing; }
  }));
  const boxes = () => [...document.querySelectorAll(".cpick:not(:disabled)")];
  $("#call").onclick = () => boxes().forEach((b) => (b.checked = true));
  $("#cnone").onclick = () => boxes().forEach((b) => (b.checked = false));
  $("#cadd").onclick = () => guard(async () => {
    $("#cadd").disabled = true; $("#cadd").textContent = isAdmin() ? "Adding…" : "Requesting…";
    const ids = [...document.querySelectorAll(".cpick:checked")].map((b) => +b.value);
    const r = await addOrRequest("collection", { source, tmdb_id: id, tier: $("#ctier").value, tmdb_ids: ids, monitor: $("#cmon").checked, search: $("#csearch").checked });
    if (isAdmin()) toast(`${r.name}: added ${r.added} movie(s)`);
    closeModal(); if (location.hash.startsWith("#/collections")) route();
  });
}
async function renderCollections() {
  const rows = await api("/collections");
  view.innerHTML = `<div class="toolbar"><h2 class="grow">Collections <span class="muted small">(${rows.length})</span></h2>
    <a href="#/add/collection"><button class="primary">${addLabel()} a collection</button></a></div>
    ${rows.length ? `<div class="table-wrap"><table><tr><th></th><th>Collection</th><th>Have</th><th>Library</th><th>Auto-add new</th><th></th></tr>
    ${rows.map((c) => { const have = new Set(c.movies.filter((m) => m.file_path).map((m) => m.tmdb_id)).size; c.movies = groupVersions(c.movies, (m) => m.tmdb_id).map((vs) => vs[0]); return `<tr>
      <td>${c.poster ? `<img src="${esc(c.poster)}" alt="" style="width:46px;border-radius:4px">` : ""}</td>
      <td><b>${esc(c.name)}</b> <span class="chip">${c.source === "keyword" ? "Universe" : "Collection"}</span>
        <div class="small muted">${c.movies.map((m) => `<a href="#/movie/${m.id}" style="color:inherit">${esc(m.title)}</a>`).join(" · ")}</div></td>
      <td><span class="chip ${have && have >= c.total ? "ok" : ""}">${have}/${c.total}</span></td>
      <td>${isAdmin() ? "" : tierChip(c.tier)}<select class="admin-only" onchange="editColl(${c.id}, {tier: this.value})">${["hd", "uhd", "both"].map((v) => `<option value="${v}" ${c.tier === v ? "selected" : ""}>${TIER_LABEL[v]}</option>`).join("")}</select></td>
      <td><input type="checkbox" ${c.monitored ? "checked" : ""} ${isAdmin() ? "" : "disabled"} onchange="editColl(${c.id}, {monitored: this.checked})"></td>
      <td><button class="small" onclick="openCollection('${c.source}', ${c.tmdb_id})">View</button>
        <button class="small admin-only" onclick="refreshColl(${c.id})">Check for new</button>
        <button class="small danger admin-only" onclick="delColl(${c.id})">Remove</button></td></tr>`; }).join("")}</table></div>
    <p class="small muted">"Library" decides where newly found movies go; movies already added stay where they are. Removing a collection keeps its movies.</p>`
    : '<p class="muted">No collections yet. On the Add page, search for a movie that is part of a collection, or switch the search to "Movie collection / universe".</p>'}`;
}
async function editColl(id, body) { await guard(() => api("/collections/" + id, { method: "PUT", body })); }
async function refreshColl(id) { await guard(async () => { const r = await api(`/collections/${id}/refresh`, { method: "POST" }); toast(r.added ? `Added ${r.added} new movie(s)` : "Nothing new"); route(); }); }
async function delColl(id) { if (await ask("Stop tracking this collection? Its movies stay in your library.")) await guard(async () => { await api("/collections/" + id, { method: "DELETE" }); route(); }); }

// ----------------------------------------------------------- hallmark ---
async function hallmarkAddBack(tmdbId, btn) {
  btn.disabled = true;
  await guard(async () => {
    const r = await api("/movies", { method: "POST", body: { tmdb_id: tmdbId, tier: $("#htier").value, christmas: true, search: true } });
    toast(`Added ${r.title} back`); renderHallmark();
  });
  btn.disabled = false;
}
async function renderHallmark() {
  view.innerHTML = '<p class="muted">Looking up this year\'s Hallmark Christmas movies…</p>';
  const d = await api("/hallmark");
  const today = new Date().toISOString().slice(0, 10);
  const status = (m) => m.has_file ? '<span class="chip ok">Downloaded</span>'
    : m.library_id ? (m.airs && m.airs > today ? `<span class="chip">Airs ${esc(m.airs)}</span>` : '<span class="chip warn">Wanted</span>')
    : m.removed ? `<span class="chip" title="You removed it from the library, so it isn't added again automatically">Removed</span>
        <button class="small" onclick="event.stopPropagation();hallmarkAddBack(${m.tmdb_id}, this)">Add back</button>`
    : `<span class="chip">${m.date && m.date > today ? "Airs " + esc(m.date) : "Not added"}</span>${m.tmdb_id ? "" : ' <span class="chip" title="Announced by Hallmark; added once TMDB lists it">Not on TMDB yet</span>'}`;
  view.innerHTML = `<div class="toolbar"><h2 class="grow">Hallmark Christmas ${new Date().getFullYear()} <span class="muted small">(${d.movies.length})</span></h2>
    <label class="small"><input type="checkbox" id="hauto" ${d.auto ? "checked" : ""}> Add &amp; download automatically</label>
    <select id="htier">${["hd", "uhd", "both"].map((v) => `<option value="${v}" ${d.tier === v ? "selected" : ""}>${TIER_LABEL[v]}</option>`).join("")}</select>
    <button id="hsync">Check now</button><button id="selbtn">Select</button></div>
    <p class="small muted">New Hallmark Christmas movies (Hallmark Channel's Countdown to Christmas schedule from Wikipedia, Hallmark's own productions, anything airing on a Hallmark channel, or on ${esc(d.services.join(", ") || "Hallmark services")}) are added to Movies (in the Christmas Movies folder) as TMDB lists them,
      and downloaded once they've aired. Checked every 6 hours${d.last_sync ? `, last ${esc(d.last_sync)}` : ""}. A movie you remove from the library isn't added again.</p>
    ${selBar()}<div id="g"></div>`;
  // Select mode works on the movies in the library (the others have nothing to change yet)
  const upcoming = (m) => !m.has_file && (m.airs || m.date) && (m.airs || m.date) > today;
  const draw = () => {
    const card = (m) => m.library_id
      ? `<div class="card" data-id="${m.library_id}" onclick="libCard(this, '#/movie/${m.library_id}')">${libPick(m.library_id)}${poster(m.poster, m.title)}
      <div class="meta"><div class="title" title="${esc(m.title)}">${esc(m.title)}</div>
      <div class="chips">${m.tiers.map(tierChip).join("")}${status(m)}</div></div></div>`
      : `<div class="card${libSel.on ? " unpickable" : ""}" ${m.tmdb_id ? `onclick="if (!libSel.on) location.hash='#/title/movie/${m.tmdb_id}'"` : 'style="cursor:default"'}>${poster(m.poster, m.title)}
      <div class="meta"><div class="title" title="${esc(m.title)}">${esc(m.title)}</div>
      <div class="chips">${status(m)}</div></div></div>`;
    const soon = d.movies.filter(upcoming).sort((a, b) => (a.airs || a.date).localeCompare(b.airs || b.date));  // next premiere first
    const aired = d.movies.filter((m) => !upcoming(m));
    $("#g").innerHTML = !d.movies.length ? '<p class="muted">None listed yet.</p>'
      : (soon.length ? `<h3>Coming up <span class="muted small">(${soon.length})</span></h3><div class="grid">${soon.map(card).join("")}</div>` : "")
        + (aired.length ? `<h3>Aired <span class="muted small">(${aired.length})</span></h3><div class="grid">${aired.map(card).join("")}</div>` : "");
  };
  libSelect("movie", draw);
  draw();
  const save = (body) => guard(async () => { const r = await api("/hallmark", { method: "PUT", body }); if (r.added && r.added.length) toast(`Added ${r.added.length}: ${r.added.join(", ")}`); renderHallmark(); });
  $("#hauto").addEventListener("change", (e) => save({ auto: e.target.checked }));
  $("#htier").addEventListener("change", (e) => save({ tier: e.target.value }));
  $("#hsync").addEventListener("click", () => guard(async () => { $("#hsync").disabled = true; const r = await api("/hallmark/sync", { method: "POST" }); toast(r.added.length ? `Added ${r.added.length}: ${r.added.join(", ")}` : "Nothing new"); renderHallmark(); }));
}

// ----------------------------------------------------------- activity ---
async function renderActivity(sub = "queue") {
  view.innerHTML = `<div class="tabs2">${["queue", "torrents", "history", "events", "blocklist"].map((t) => `<button class="${t === sub ? "active" : ""}" onclick="location.hash='#/activity/${t}'">${t[0].toUpperCase() + t.slice(1)}</button>`).join("")}
    <span class="grow"></span><button onclick="runTask('rss')">Run RSS sync</button><button onclick="runTask('missing')">Search missing</button><button onclick="runTask('downloads')">Check downloads</button><button class="primary" onclick="nzbUpload()">Upload NZB</button><button class="primary" onclick="torrentAdd()">Add torrent</button></div><div id="act"></div>`;
  const el = $("#act");
  if (sub === "torrents") return drawTorrents(el);
  if (sub === "queue") {
    const st = await api("/downloader/status").catch(() => null);
    if (st && st.ok && !window._spd.s.length) spdPush(st);  // the 2 s poll adds the rest
    if (st) el.insertAdjacentHTML("beforebegin", `<div class="panel dlbar">${st.ok
      ? `<div class="spdnow"><b id="spdnow"></b><span class="small muted" id="spdinfo"></span><span class="small muted">${st.free != null ? `${size(st.free)} free` : ""}${st.speed_limit ? ` · limit ${speed(st.speed_limit)}` : ""}</span></div>
         <div class="spdgraph"><svg id="spdg" viewBox="0 0 300 60" preserveAspectRatio="none"></svg><span class="small muted" id="spdscale"></span></div>
         <button class="small" onclick="pauseDl(${!st.paused})">${st.paused ? "▶ Resume" : "❚❚ Pause"}</button>`
      : `<span class="chip bad">Downloader not running</span><span class="small muted">${esc(st.message || "")}</span><span class="grow"></span><a href="#/settings/downloads"><button class="small">Settings</button></a>`}</div>`
      + ((st.speeds || []).length ? `<details class="panel small speedlog" ${window._spdOpen ? "open" : ""} ontoggle="window._spdOpen = this.open"><summary>Speed by hour (while downloading)</summary><div class="table-wrap"><table>
          <tr><th>Hour</th><th>Top speed</th><th>Average</th></tr>${st.speeds.map((r) => `<tr><td>${esc(r.hour)}</td><td>${speed(r.peak)}</td><td>${speed(r.avg)}</td></tr>`).join("")}</table></div></details>` : ""));
    if (st && st.ok) { spdDraw(); if (!window._spdTimer) window._spdTimer = setInterval(spdPoll, 2000); }
  }
  if (sub === "queue" || sub === "history") {
    const rows = (await api("/queue")).filter((d) => (sub === "queue") === ["queued", "downloading", "importing", "import_failed"].includes(d.status));
    el.innerHTML = rows.length ? `<div class="table-wrap"><table><tr><th>Item</th><th>Release</th><th>Quality</th><th>Score</th><th>Status</th><th></th></tr>
      ${rows.map((d) => `<tr><td>${esc(d.movie_title || d.series_title || d.audiobook_title || d.music_title || (d.music_track_id ? "Song" : d.kind === "other" ? "Manual download" : ""))}</td><td>${esc(d.release_title)}<div class="small muted">${esc(d.indexer)} · ${size(d.size)} · ${esc(d.added)}${d.download_secs != null ? ` / <span title="Time to download">${clock(d.download_secs)}</span>${d.size && d.download_secs > 0 ? ` <span title="Average download speed">(${speed(d.size / d.download_secs)})</span>` : ""}` : ""}</div>${d.message ? `<div class="${d.status === "completed" ? "small muted" : "rej"}">${esc(d.message)}</div>` : ""}</td>
      <td>${esc(d.quality)}</td><td>${d.score ?? ""}</td><td>${statusChip(d)}${d.status === "downloading" ? `<div class="progress"><div style="width:${d.progress}%"></div></div>` : ""}</td>
      <td>${d.status === "import_failed" ? `<button class="small" onclick="retryImport(${d.id})">Retry import</button> ` : ""}${(d.music_album_id || d.music_track_id) && d.status === "failed" ? `<button class="small" onclick="retryImport(${d.id})">Try again</button> ` : ""}${sub === "queue" ? (d.torrent_hash ? `<a href="#/activity/torrents"><button class="small">Torrent…</button></a>` : `<button class="small danger" onclick="rmDl(${d.id})">Remove</button>`) : ""}</td></tr>`).join("")}</table></div>` : '<p class="muted">Empty.</p>';
    if (sub === "queue") setTimeout(() => { if (location.hash.startsWith("#/activity/queue") || location.hash === "#/activity") renderActivity("queue"); }, 10000);
  } else if (sub === "events") {
    const rows = await api("/events");
    el.innerHTML = `<div class="table-wrap"><table><tr><th>Time</th><th>Level</th><th>Message</th></tr>${rows.map((e) => `<tr><td class="small muted">${esc(e.ts)}</td><td><span class="chip ${e.level === "error" ? "bad" : e.level === "warn" ? "warn" : ""}">${esc(e.level)}</span></td><td>${esc(e.message)}</td></tr>`).join("")}</table></div>`;
  } else {
    const rows = await api("/blocklist");
    el.innerHTML = rows.length ? `<div class="table-wrap"><table><tr><th>Release</th><th>Reason</th><th>Added</th><th></th></tr>${rows.map((b) => `<tr><td>${esc(b.release_title)}</td><td>${esc(b.reason)}</td><td class="small muted">${esc(b.added)}</td><td><button class="small" onclick="unblock(${b.id})">Remove</button></td></tr>`).join("")}</table></div>` : '<p class="muted">Empty.</p>';
  }
}
routes.activity = (sub) => renderActivity(sub || "queue");

// ---------------------------------------------------------------- wanted ---
// Missing = monitored movies out at home / aired episodes with no file; Cutoff unmet = files below the library's goal.
const WT = { kind: "", tier: "", q: "", page: 1 };
async function renderWanted(sub = "missing") {
  if (!["missing", "cutoff"].includes(sub)) sub = "missing";
  view.innerHTML = `<div class="tabs2">${[["missing", "Missing"], ["cutoff", "Cutoff unmet"]].map(([k, l]) => `<button class="${k === sub ? "active" : ""}" onclick="WT.page=1;location.hash='#/wanted/${k}'">${l}</button>`).join("")}</div>
    <div class="toolbar"><input id="wq" placeholder="Filter by title…" value="${esc(WT.q)}">
      <select id="wk"><option value="">Movies + TV</option><option value="movie">Movies</option><option value="tv">TV</option></select>
      <select id="wtier"><option value="">All libraries</option><option value="hd">1080p</option><option value="uhd">4K</option></select>
      <span class="grow"></span><button class="primary" id="wsa">Search all shown</button></div>
    <div id="wsum" class="small muted"></div><div id="wl"><p class="muted">Loading…</p></div>`;
  $("#wk").value = WT.kind; $("#wtier").value = WT.tier;
  let timer = null;
  const draw = () => guard(async () => {
    const r = await api(`/wanted/${sub}?kind=${WT.kind}&tier=${WT.tier}&q=${encodeURIComponent(WT.q)}&page=${WT.page}`);
    WT.page = r.page;
    $("#wsum").innerHTML = `<p>${r.total ? `${r.total} wanted: ${r.counts.movie} movie${r.counts.movie === 1 ? "" : "s"}, ${r.counts.tv} episode${r.counts.tv === 1 ? "" : "s"}` : ""}${r.searching ? ' · <span class="chip warn">Searching the list…</span>' : ""}</p>`
      + (sub === "cutoff" && !r.upgrades ? '<p class="rej">Upgrades are switched off in Settings → Profiles, so these aren\'t searched for automatically.</p>' : "");
    $("#wsa").disabled = !r.total || r.searching;
    if (!r.items.length) { $("#wl").innerHTML = `<p class="muted">${sub === "missing" ? "Nothing missing." : "Everything is at its library's goal quality."}</p>`; return; }
    window._wt = r.items;
    $("#wl").innerHTML = `<div class="table-wrap"><table><tr><th>Title</th><th>Episode</th><th>${sub === "missing" ? "Out since" : "Date"}</th><th>Library</th>${sub === "cutoff" ? "<th>Short of the goal</th>" : ""}<th>Last searched</th><th></th></tr>
      ${r.items.map((it, i) => `<tr><td><a href="${it.href}">${esc(it.title)}</a>${it.year ? ` <span class="muted small">(${it.year})</span>` : ""}</td>
        <td class="small">${it.kind === "movie" ? '<span class="muted">Movie</span>' : esc(it.label)}</td><td class="small">${esc(it.date || "")}</td><td>${tierChip(it.tier)}</td>
        ${sub === "cutoff" ? `<td class="small">${esc(it.goal || "")}</td>` : ""}
        <td class="small muted">${it.last_search ? esc(it.last_search.slice(0, 16)) : "Never"}</td>
        <td>${it.download ? `<span class="chip warn">${esc(it.download.status)} ${Math.round(it.download.progress)}%</span>` : `<button class="small" onclick="wantedSearch(this, ${i})">Search</button>`}</td></tr>`).join("")}</table></div>
      ${r.pages > 1 ? `<div class="toolbar" style="margin-top:10px"><button ${r.page <= 1 ? "disabled" : ""} id="wprev">‹ Previous</button><span class="small muted">Page ${r.page} of ${r.pages}</span><button ${r.page >= r.pages ? "disabled" : ""} id="wnext">Next ›</button></div>` : ""}`;
    if ($("#wprev")) $("#wprev").onclick = () => { WT.page--; draw(); };
    if ($("#wnext")) $("#wnext").onclick = () => { WT.page++; draw(); };
  });
  $("#wq").oninput = () => { clearTimeout(timer); timer = setTimeout(() => { WT.q = $("#wq").value.trim(); WT.page = 1; draw(); }, 300); };
  $("#wk").onchange = () => { WT.kind = $("#wk").value; WT.page = 1; draw(); };
  $("#wtier").onchange = () => { WT.tier = $("#wtier").value; WT.page = 1; draw(); };
  $("#wsa").onclick = () => guard(async () => {
    if (!(await ask(`Search every ${sub === "missing" ? "missing" : "below-goal"} item shown here? Each movie and each season is searched once, one after another; it can take a while.`, "Search all"))) return;
    const r = await api(`/wanted/${sub}/search`, { method: "POST", body: { kind: WT.kind, tier: WT.tier, q: WT.q } });
    toast(r.started ? `Searching ${r.count} item${r.count === 1 ? "" : "s"} in the background. Activity → Events shows what happened` : r.message);
    draw();
  });
  draw();
}
async function wantedSearch(btn, i) {
  const it = window._wt[i];
  btn.disabled = true; btn.textContent = "Searching…";
  await guard(async () => {
    const r = it.kind === "movie" ? await api(`/movies/${it.id}/search`, { method: "POST" })
      : await api(`/series/${it.series_id}/search?episode_id=${it.id}`, { method: "POST" });
    toast(r.some((x) => x.accepted) ? `${it.title}: release grabbed` : `${it.title}: nothing acceptable found (${r.length} result${r.length === 1 ? "" : "s"})`);
  });
  route();
}
routes.wanted = (sub) => renderWanted(sub || "missing");

// -------------------------------------------------------------- calendar ---
// Episode air dates and movie cinema / digital / disc dates for everything in the library, a month at a time.
const CAL = { month: null, specials: (() => { try { return localStorage.getItem("omniarr-cal-specials") === "1"; } catch { return false; } })() };
const isoDay = (d) => `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")}`;
const CAL_STATE = { have: "In library", wanted: "Missing", downloading: "Downloading", upcoming: "Coming up", unmonitored: "Not monitored" };
async function renderCalendar() {
  const now = new Date();
  if (!CAL.month) CAL.month = new Date(now.getFullYear(), now.getMonth(), 1);
  const first = CAL.month, last = new Date(first.getFullYear(), first.getMonth() + 1, 0);
  const start = new Date(first); start.setDate(first.getDate() - ((first.getDay() + 6) % 7));  // the Monday on or before the 1st
  const end = new Date(last); end.setDate(last.getDate() + (6 - ((last.getDay() + 6) % 7)));   // the Sunday on or after the last day
  const title = first.toLocaleDateString(undefined, { month: "long", year: "numeric" });
  view.innerHTML = `<div class="toolbar"><h2 class="grow">${esc(title)}</h2>
    <button id="cprev">‹ Previous</button><button id="ctoday">Today</button><button id="cnext">Next ›</button>
    <label class="small"><input type="checkbox" id="cspec" ${CAL.specials ? "checked" : ""}> Specials</label></div>
    <div class="chips cal-legend">${Object.entries(CAL_STATE).map(([k, v]) => `<span class="cev st-${k}">${v}</span>`).join("")}</div>
    <div id="cal"><p class="muted">Loading…</p></div>`;
  $("#cprev").onclick = () => { CAL.month = new Date(first.getFullYear(), first.getMonth() - 1, 1); renderCalendar(); };
  $("#cnext").onclick = () => { CAL.month = new Date(first.getFullYear(), first.getMonth() + 1, 1); renderCalendar(); };
  $("#ctoday").onclick = () => { CAL.month = null; renderCalendar(); };
  $("#cspec").onchange = () => { CAL.specials = $("#cspec").checked; try { localStorage.setItem("omniarr-cal-specials", CAL.specials ? "1" : "0"); } catch { /* private mode */ } renderCalendar(); };
  const evs = (await api(`/calendar?start=${isoDay(start)}&end=${isoDay(end)}`)).filter((e) => CAL.specials || e.type !== "episode" || e.season > 0);
  const byDay = {};
  evs.forEach((e) => (byDay[e.date] = byDay[e.date] || []).push(e));
  const today = isoDay(now);
  const days = [];
  for (const d = new Date(start); d <= end; d.setDate(d.getDate() + 1)) days.push(new Date(d));
  const ev = (e) => {
    const st = e.versions[0].state;
    const what = e.type === "movie" ? e.release : `S${String(e.season).padStart(2, "0")}E${String(e.episode).padStart(2, "0")}`;
    const tip = `${e.title}${e.type === "episode" && e.ep_title ? " · " + e.ep_title : ""} · ${what} · ${e.versions.map((v) => `${TIER_LABEL[v.tier]}: ${CAL_STATE[v.state]}${v.quality ? " (" + v.quality + ")" : ""}`).join(", ")}`;
    return `<a class="cev st-${st}" href="${e.href}" title="${esc(tip)}"><b>${esc(e.title)}</b> <span class="muted">${esc(what)}</span>${e.versions.length > 1 ? e.versions.map((v) => ` <span class="ctier st-${v.state}">${v.tier === "uhd" ? "4K" : "1080p"}</span>`).join("") : ""}</a>`;
  };
  $("#cal").innerHTML = `<div class="cal">${["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"].map((d) => `<div class="dow">${d}</div>`).join("")}
    ${days.map((d) => { const k = isoDay(d), list = byDay[k] || [];
      return `<div class="day${d.getMonth() !== first.getMonth() ? " other" : ""}${k === today ? " today" : ""}${list.length ? "" : " empty"}">
        <div class="dnum"><span class="dlong">${d.toLocaleDateString(undefined, { weekday: "short" })} </span>${d.getDate()}<span class="dlong"> ${d.toLocaleDateString(undefined, { month: "short" })}</span></div>${list.map(ev).join("")}</div>`; }).join("")}</div>
    ${evs.length ? "" : '<p class="muted">Nothing in your library airs or comes out this month.</p>'}`;
}
routes.calendar = renderCalendar;

// ------------------------------------------------------------ statistics ---
const num = (n) => (n || 0).toLocaleString();
function statBars(rows, total, label, value, tip) {
  return `<div class="sbars">${rows.map((r) => `<div class="sbar" title="${esc(tip(r))}"><span class="sbl">${esc(label(r))}</span>
    <span class="sbt"><span style="width:${total ? Math.max(1.5, 100 * r.count / total) : 0}%"></span></span><span class="sbv">${value(r)}</span></div>`).join("")}</div>`;
}
async function renderStats() {
  const s = await api("/stats");
  const libs = s.libraries, mv = libs.filter((l) => l.kind === "movie"), tv = libs.filter((l) => l.kind === "tv");
  const sum = (a, k) => a.reduce((t, l) => t + (l[k] || 0), 0);
  const ab = s.other.audiobooks, mu = s.other.music;
  const tiles = [
    ["Library size", size(sum(libs, "size")) || "0 MB", "movies + TV files"],
    ["Movies", num(sum(mv, "files")), `files · ${num(sum(mv, "titles"))} titles`],
    ["Episodes", num(sum(tv, "episodes")), `of ${num(sum(tv, "aired"))} aired · ${num(sum(tv, "titles"))} shows`],
    ["Audiobooks", num(ab.have), `in library · ${num(ab.wanted)} wanted`],
    ["Music albums", num(mu.albums), `downloaded · ${num(mu.following)} artists followed`],
  ];
  view.innerHTML = `<h2>Statistics</h2>
    <div class="stiles">${tiles.map(([t, v, sub]) => `<div class="panel stile"><div class="small muted">${t}</div><div class="sval">${v}</div><div class="small muted">${sub}</div></div>`).join("")}</div>
    <h3>Libraries</h3>
    <div class="sgrid">${libs.map((l) => { const files = sum(l.qualities, "count");
      return `<div class="panel"><div class="toolbar" style="margin-bottom:8px"><b class="grow">${esc(l.name)}</b><span class="small muted">${size(l.size) || "0 MB"}</span></div>
        <p class="small muted">${l.kind === "movie" ? `${num(l.files)} of ${num(l.titles)} movies have a file${l.christmas ? ` · ${num(l.christmas)} Christmas` : ""} · average ${size(l.avg) || "–"} per movie`
          : `${num(l.titles)} shows · ${num(l.episodes)} of ${num(l.aired)} aired episodes · average ${size(l.avg) || "–"} per episode`}</p>
        ${l.qualities.length ? statBars(l.qualities, files, (r) => r.quality, (r) => `${num(r.count)} <span class="muted">· ${size(r.size) || "–"}</span>`,
          (r) => `${r.quality}: ${r.count} file${r.count === 1 ? "" : "s"}, ${size(r.size) || "size unknown"} (${Math.round(100 * r.count / files)}%)`) : '<p class="muted small">No files yet.</p>'}</div>`; }).join("") || '<p class="muted">Nothing in the library yet.</p>'}</div>
    <h3>Disks</h3>
    <div class="panel">${s.disks.map((d) => { const pct = d.total ? 100 * d.used / d.total : 0;
      return `<div class="sdisk" title="${esc(d.path)}"><div class="toolbar" style="margin:0 0 4px"><b class="grow">${esc(d.names.join(", "))}</b><span class="small">${size(d.free)} free of ${size(d.total)}</span></div>
        <div class="sbt big"><span class="${pct >= 95 ? "full" : pct >= 85 ? "high" : ""}" style="width:${pct}%"></span></div><div class="small muted">${Math.round(pct)}% used${pct >= 95 ? " · nearly full" : pct >= 85 ? " · getting full" : ""}</div></div>`; }).join("") || '<p class="muted">No library folders found.</p>'}</div>
    <h3>Last ${s.activity.days} days</h3>
    <div class="table-wrap"><table><tr><th></th><th>Grabbed</th><th>Imported</th><th>Failed</th><th>Imported size</th></tr>
      ${s.activity.kinds.map((k) => `<tr><td>${esc(k.kind)}</td><td>${num(k.grabbed)}</td><td>${num(k.imported)}</td><td>${k.failed ? `<span class="chip bad">${num(k.failed)}</span>` : "0"}</td><td>${size(k.size) || "–"}</td></tr>`).join("") || '<tr><td colspan="5" class="muted">No downloads.</td></tr>'}
      ${s.activity.music ? `<tr><td>Music</td><td>${num(s.activity.music)}</td><td colspan="3" class="small muted">albums and songs from Deezer</td></tr>` : ""}</table></div>
    <p class="small muted">${num(s.activity.blocklisted)} release${s.activity.blocklisted === 1 ? "" : "s"} blocklisted in this time.</p>
    <h3>Biggest</h3>
    <div class="sgrid">${[["Movies", s.biggest.movies, "movie"], ["Shows", s.biggest.shows, "show"]].map(([t, rows, page]) => `<div class="panel"><b>${t}</b>
      ${rows.length ? `<table class="small">${rows.map((r) => `<tr><td><a href="#/${page}/${r.id}">${esc(r.title)}</a> ${tierChip(r.tier)}</td><td class="muted">${page === "movie" ? esc(r.quality || "") : `${num(r.files)} file${r.files === 1 ? "" : "s"}`}</td><td style="text-align:right">${size(r.size)}</td></tr>`).join("")}</table>` : '<p class="muted small">Nothing yet.</p>'}</div>`).join("")}</div>`;
}
routes.stats = renderStats;

// ------------------------------------------------------------ audiobooks ---
// Audible catalog → pick an edition → Omniarr finds it on the indexers → NZBGet → the audiobooks folder.
const AB = { books: [], term: "", results: null, rows: null, genres: null,
  genre: (() => { try { return localStorage.getItem("omniarr-ab-genre") || ""; } catch { return ""; } })() };
function hm(min) { if (!min) return ""; const h = Math.floor(min / 60), m = min % 60; return h ? `${h} h${m ? " " + m + " min" : ""}` : `${m} min`; }
function abByline(b) {
  const s = (b.series || [])[0];
  return `${b.authors && b.authors.length ? `<div class="small">by ${esc(b.authors.join(", "))}</div>` : ""}
    ${b.narrators && b.narrators.length ? `<div class="small muted">Narrated by ${esc(b.narrators.join(", "))}</div>` : ""}
    <div class="chips">${b.minutes ? `<span class="chip">${hm(b.minutes)}</span>` : ""}<span class="chip">${b.abridged ? "Abridged" : "Unabridged"}</span>${s ? `<span class="chip">${esc(s.title)}${s.seq ? " #" + esc(s.seq) : ""}</span>` : ""}${b.release_date ? `<span class="chip">${esc(b.release_date.slice(0, 4))}</span>` : ""}</div>`;
}
// state of a tracked book (library row) or a catalog result
function abChip(b) {
  if (b.id !== undefined && b.asin && b.added !== undefined) {  // library row
    if (b.download) return `<span class="chip warn">${esc(b.download.status)} ${Math.round(b.download.progress)}%</span>`;
    return b.folder ? '<span class="chip ok">In library</span>' : b.monitored ? '<span class="chip bad">Wanted</span>' : '<span class="chip">Not monitored</span>';
  }
  if (b.in_folder) return '<span class="chip ok">In library</span>';
  if (b.library) return '<span class="chip warn">Wanted</span>';
  if (b.requested) return '<span class="chip warn">Requested</span>';
  return "";
}
function abCard(b, onclick) {
  return `<div class="card" onclick="${onclick}" title="${esc(b.title)}">${poster(b.cover_small || b.cover, b.title)}
    <div class="meta"><div class="title">${esc(b.title)}</div><div class="small muted ellipsis">${esc((b.authors || []).join(", "))}</div>
    <div class="chips">${abChip(b)}</div></div></div>`;
}
async function renderAudiobooks() {
  view.innerHTML = `<div class="toolbar"><h2 class="grow">Audiobooks</h2>
    <input id="abterm" class="grow" placeholder="Title, author or narrator — or an Audible ASIN" value="${esc(AB.term)}"><button class="primary" id="abgo">Search Audible</button></div>
    <div id="abres"></div><div id="ablib"></div>
    <div class="toolbar abgenre"><h3 class="grow">Browse Audible</h3><label class="small muted" for="abgen">Genre</label><select id="abgen"><option value="">All genres</option></select></div><div id="abdisc"></div>`;
  const go = () => guard(async () => {
    AB.term = $("#abterm").value.trim();
    if (!AB.term) { AB.results = null; drawAbResults(); return; }
    $("#abres").innerHTML = '<p class="muted">Searching Audible…</p>';
    AB.results = await api("/audiobooks/lookup?term=" + encodeURIComponent(AB.term));
    drawAbResults();
  });
  $("#abgo").onclick = go;
  $("#abterm").addEventListener("keydown", (e) => e.key === "Enter" && go());
  if (AB.term && AB.results) drawAbResults();
  await guard(async () => {
    const lib = await api("/audiobooks");
    AB.books = lib.books;
    const wanted = lib.books.filter((b) => !b.folder).length;
    $("#ablib").innerHTML = lib.books.length ? `<h3>In Omniarr <span class="muted small">(${lib.books.length}${wanted ? `, ${wanted} still to download` : ""})</span></h3>
      <div class="grid books">${lib.books.map((b) => abCard(b, `abOpen(${b.id})`)).join("")}</div>
      ${isAdmin() ? `<p class="small muted">Books go into <code>${esc(lib.root)}</code> as Author / Series / Book NN - Title. Audible store: ${esc(lib.region.toUpperCase())} (<a href="#/settings/general">change</a>).</p>` : ""}` : "";
  });
  if (!AB.genres) AB.genres = await api("/audiobooks/genres").catch(() => []);
  $("#abgen").innerHTML = '<option value="">All genres</option>' + AB.genres.map((g) => `<option value="${g.key}">${esc(g.label)}</option>`).join("");
  $("#abgen").value = AB.genres.some((g) => g.key === AB.genre) ? AB.genre : "";
  $("#abgen").onchange = () => {
    AB.genre = $("#abgen").value;
    try { localStorage.setItem("omniarr-ab-genre", AB.genre); } catch { /* remembered for this visit only */ }
    AB.rows = null;
    drawAbDiscover();
  };
  await drawAbDiscover();
  // download progress on the library cards, every 15 s while this page is open (one timer for the whole session)
  if (!AB.timer) AB.timer = setInterval(() => { if (location.hash === "#/audiobooks" && $("#modal").classList.contains("hidden")) abRefresh(); }, 15000);
}
async function drawAbDiscover() {
  const el = $("#abdisc");
  if (!el) return;
  const genre = AB.genre;
  if (!AB.rows) {
    el.innerHTML = '<p class="muted">Loading…</p>';
    const rows = await api("/audiobooks/discover?genre=" + encodeURIComponent(genre)).catch((e) => [{ title: "Popular", items: [], error: e.message }]);
    if (genre !== AB.genre) return;  // the genre changed again meanwhile
    AB.rows = rows;
  }
  if (!$("#abdisc")) return;
  const gl = (AB.genres || []).find((g) => g.key === AB.genre);
  $("#abdisc").innerHTML = AB.rows.map((r, ri) => `<h3>${esc(r.title)}${gl ? ` <span class="muted small">· ${esc(gl.label)}</span>` : ""}</h3>${r.error ? `<p class="rej">${esc(r.error)}</p>` : ""}
    <div class="grid books">${r.items.map((b, i) => abCard(b, `abOpenCat(${ri}, ${i})`)).join("") || '<p class="muted">Nothing right now.</p>'}</div>`).join("");
}
async function abRefresh() {
  const lib = await api("/audiobooks").catch(() => null);
  if (!lib || !$("#ablib")) return;
  AB.books = lib.books;
  const grid = $("#ablib .grid");
  if (grid) grid.innerHTML = lib.books.map((b) => abCard(b, `abOpen(${b.id})`)).join("");
}
function drawAbResults() {
  const el = $("#abres");
  if (!el) return;
  if (!AB.results) { el.innerHTML = ""; return; }
  el.innerHTML = `<div class="toolbar"><h3 class="grow">Results for “${esc(AB.term)}”</h3><button class="small" onclick="AB.term='';AB.results=null;$('#abterm').value='';drawAbResults()">Clear</button></div>
    <div class="panel" style="padding:0">${AB.results.map((b, i) => `<div class="result-row">${b.cover_small ? `<img src="${esc(b.cover_small)}" alt="" onclick="abOpenRes(${i})" style="cursor:pointer">` : ""}
      <div class="grow"><a class="title-link" href="javascript:abOpenRes(${i})"><b>${esc(b.title)}</b></a>${b.subtitle ? ` <span class="muted small">${esc(b.subtitle)}</span>` : ""}
        ${abByline(b)}</div>
      <div class="add-ctrls">${abChip(b) || abAddButtons(b, `AB.results[${i}]`)}</div></div>`).join("") || '<p class="muted" style="padding:12px">Nothing found on Audible.</p>'}</div>`;
}
function abAddButtons(b, ref) {
  return `${isAdmin() ? '<label class="small"><input type="checkbox" class="absearch" checked> Search now</label>' : ""}
    <button class="primary" onclick="abAdd(${ref}, this)">${addLabel()}</button>`;
}
async function abAdd(b, btn) {
  const box = btn.parentElement.querySelector(".absearch");
  btn.disabled = true;
  await guard(async () => {
    if (isAdmin()) {
      const row = await api("/audiobooks", { method: "POST", body: { asin: b.asin, search: box ? box.checked : true } });
      b.library = { id: row.id, have: !!row.folder };
      b.in_folder = !!row.folder;
      toast(row.folder ? `${row.title} is already in your audiobooks folder` : `Added ${row.title}${box && box.checked ? " — searching" : ""}`);
    } else {
      const r = await api("/requests", { method: "POST", body: { kind: "audiobook", asin: b.asin } });
      b.requested = r.status === "pending";
      toast(r.duplicate ? "Already requested" : r.status === "approved" ? `${r.title} approved` : `Requested ${r.title}`);
    }
    btn.outerHTML = abChip(b) || '<span class="chip ok">Done</span>';
    AB.rows = null;  // the discover rows show the new state next time
  });
  if (btn.isConnected) btn.disabled = false;
}
function abOpenRes(i) { abCatalogModal(AB.results[i]); }
function abOpenCat(ri, i) { abCatalogModal(AB.rows[ri].items[i]); }
function abCatalogModal(b) {
  if (b.library && isAdmin()) return abOpen(b.library.id);
  window._abcur = b;
  modal(`<div class="toolbar"><h2 class="grow">${esc(b.title)}</h2><button onclick="closeModal()">Close</button></div>
    <div class="abbook">${b.cover ? `<img src="${esc(b.cover)}" alt="">` : ""}<div>${b.subtitle ? `<p class="muted">${esc(b.subtitle)}</p>` : ""}${abByline(b)}
    <p class="small muted">${esc(b.publisher || "")}${b.rating ? ` · ★ ${b.rating.toFixed(1)}` : ""} · ASIN ${esc(b.asin)}</p>
    <div class="add-ctrls">${abChip(b) || abAddButtons(b, "window._abcur")}</div></div></div>
    <p class="absum">${esc(b.summary || "")}</p>`);
}
async function abOpen(id) {
  const b = await guard(() => api("/audiobooks/" + id));
  if (!b) return;
  const hist = b.history.length ? `<h3>Downloads</h3><div class="table-wrap"><table><tr><th>Release</th><th>Score</th><th>Status</th><th>Added</th></tr>
    ${b.history.map((d) => `<tr><td>${esc(d.release_title)}<div class="small muted">${esc(d.indexer)} · ${size(d.size)}</div>${d.message ? `<div class="rej">${esc(d.message)}</div>` : ""}</td><td>${d.score}</td><td>${statusChip(d)}</td><td class="small muted">${esc(d.added)}</td></tr>`).join("")}</table></div>` : "";
  modal(`<div class="toolbar"><h2 class="grow">${esc(b.title)}</h2><button onclick="closeModal()">Close</button></div>
    <div class="abbook">${b.cover ? `<img src="${esc(b.cover)}" alt="">` : ""}<div>${b.subtitle ? `<p class="muted">${esc(b.subtitle)}</p>` : ""}${abByline(b)}
    <div class="chips">${abChip({ ...b, download: (b.history.find((d) => ["queued", "downloading", "importing"].includes(d.status)) || null) })}</div>
    ${b.path ? `<p class="small muted">In <code>${esc(b.path)}</code>${b.file_size ? " · " + size(b.file_size) : ""}</p>` : ""}
    ${b.last_search ? `<p class="small muted">Last searched ${esc(b.last_search)} UTC</p>` : ""}
    ${isAdmin() ? `<div class="toolbar">${b.folder ? `<button class="small" onclick="abEdit(${b.id}, {missing: true})" title="Forget the folder and look for the book again">Download again</button>`
      : `<button class="small primary" onclick="abSearch(${b.id}, this)">Search now</button>`}
      <button class="small" onclick="abReleases(${b.id})">Pick a release…</button>
      <label class="small"><input type="checkbox" ${b.monitored ? "checked" : ""} onchange="abEdit(${b.id}, {monitored: this.checked}, true)"> Monitored</label>
      <span class="grow"></span><button class="small danger" onclick="abRemove(${b.id}, ${!!b.folder})">Remove</button></div>` : ""}
    </div></div><p class="absum">${esc(b.summary || "")}</p>${hist}`);
}
async function abEdit(id, body, quiet = false) {
  await guard(async () => { await api("/audiobooks/" + id, { method: "PUT", body }); if (!quiet) { toast("Saved"); abOpen(id); } });
}
async function abSearch(id, btn) {
  btn.disabled = true; btn.textContent = "Searching…";
  await guard(async () => {
    const r = await api(`/audiobooks/${id}/search`, { method: "POST" });
    const best = r.find((x) => x.ok);
    toast(best ? `Sent to the downloader: ${best.title}` : `${r.length} results, none matching well enough — try “Pick a release…”`, !best);
    abOpen(id);
  });
  if (btn.isConnected) { btn.disabled = false; btn.textContent = "Search now"; }
}
async function abReleases(id) {
  modal('<h2>Releases</h2><p class="muted">Searching your indexers…</p>');
  const rows = await guard(() => api(`/audiobooks/${id}/search?auto=false`, { method: "POST" }));
  if (!rows) return closeModal();
  window._abrel = rows;
  const PLUS = { narrator: "narrator", author: "author", language: "language", unabridged: "unabridged" };
  $("#modal .modal-body").innerHTML = `<div class="toolbar"><h2 class="grow">Releases <span class="muted small">${rows.length}</span></h2><button onclick="abOpen(${id})">Back</button><button onclick="closeModal()">Close</button></div>
    <p class="small muted">Scored on title, narrator, author, language, abridged or not, dramatisations and size per minute (rules from Spokarr). Green = good enough to grab on its own.</p>
    ${rows.length ? `<div class="table-wrap"><table><tr><th>Release</th><th>Score</th><th>Size</th><th>Age</th><th></th></tr>
    ${rows.map((r, i) => `<tr><td>${esc(r.title)}<div class="small muted">${esc(r.indexer)}${r.plus.length ? " · matches " + r.plus.map((p) => PLUS[p] || p).join(", ") : ""}</div>
      ${r.reasons.map((x) => `<div class="rej">${esc(x)}</div>`).join("")}</td>
      <td><span class="chip ${r.ok ? "ok" : ""}">${r.score}</span></td><td>${size(r.size)}</td><td>${r.age_days ?? ""}${r.age_days != null ? "d" : ""}</td>
      <td><button class="small ${r.ok ? "primary" : ""}" onclick="abGrab(${id}, ${i}, this)">Grab</button></td></tr>`).join("")}</table></div>`
    : '<p class="muted">Your indexers found nothing for this title in their audiobook categories (Settings → Indexers).</p>'}`;
}
async function abGrab(id, i, btn) {
  btn.disabled = true;
  await guard(async () => { await api(`/audiobooks/${id}/grab`, { method: "POST", body: window._abrel[i] }); toast("Sent to the downloader"); btn.textContent = "Sent"; });
}
async function abRemove(id, hasFiles) {
  const msg = hasFiles ? "Stop tracking this audiobook in Omniarr? Its files stay in the audiobooks folder." : "Remove this audiobook from Omniarr?";
  if (!(await ask(msg, "Remove"))) return;
  await guard(async () => { await api("/audiobooks/" + id, { method: "DELETE" }); closeModal(); toast("Removed"); AB.rows = null; route(); });
}
routes.audiobooks = renderAudiobooks;

// ----------------------------------------------------------------- music ---
// Deezer catalog → follow artists / pick albums → the built-in deemix downloads them into the music folder.
const MU = { term: "", results: null, disc: null, pick: null };  // pick: albums ticked for removal on an artist page
const MU_TYPES = { album: "Albums", ep: "EPs", single: "Singles", compile: "Compilations" };
function muChip(a) {
  if (a.state === "downloading") return `<span class="chip warn">Downloading ${Math.round(a.progress || 0)}%</span>`;
  if (a.state === "removed") return '<span class="chip" title="Removed: never downloaded again unless you download it by hand">Removed</span>';
  if (a.state === "have") return `<span class="chip ok"${a.message ? ` title="${esc(a.message)}"` : ""}>In library</span>`;
  if (a.state === "unavailable") return `<span class="chip" title="${esc(a.message)}. Download it to try again">${esc(a.message)}</span>`;
  if (a.state === "wanted") return a.upcoming ? `<span class="chip">Out ${esc(a.release_date)}</span>` : `<span class="chip bad" title="${esc(a.message || "Waiting for its turn")}">${a.message ? "Retrying" : "Wanted"}</span>`;
  return "";
}
function muAlbumCard(a, ref, pick) {
  const year = (a.release_date || "").slice(0, 4);
  const box = pick != null ? `<label class="pick" onclick="event.stopPropagation()"><input type="checkbox" ${MU.pick.has(pick) ? "checked" : ""} onchange="muPick(${pick}, this.checked)"></label>` : "";
  return `<div class="card" onclick="${pick != null ? `muPickCard(${pick}, this)` : `muAlbum(${ref})`}" title="${esc(a.title)}">${box}${poster(a.cover, a.title)}
    <div class="meta"><div class="title">${esc(a.title)}</div><div class="small muted ellipsis">${esc(a.artist || "")}</div>
    <div class="chips">${a.record_type && a.record_type !== "album" ? `<span class="chip">${esc(MU_TYPES[a.record_type] ? MU_TYPES[a.record_type].replace(/s$/, "") : a.record_type)}</span>` : ""}${year ? `<span class="chip">${year}</span>` : ""}${muChip(a)}</div></div></div>`;
}
function muArtistCard(a) {
  const chips = a.fans ? `<span class="chip">${Number(a.fans).toLocaleString()} fans</span>` : "";
  return `<div class="card" onclick="location.hash='#/music/artist/${a.deezer_id}'" title="${esc(a.name)}">${poster(a.picture, a.name)}
    <div class="meta"><div class="title">${esc(a.name)}</div><div class="chips">${chips}</div></div></div>`;
}
async function renderMusic(sub, id) {
  if (sub === "artist" && id) return renderMusicArtist(+id);
  view.innerHTML = `<div class="toolbar"><h2 class="grow">Music</h2>
    <input id="muterm" class="grow" placeholder="Artist, album or song" value="${esc(MU.term)}"><button class="primary" id="mugo">Search Deezer</button></div>
    <div id="mustat"></div><div id="mures"></div><div id="mulib"></div><div id="mudisc"></div>`;
  const go = () => guard(async () => {
    MU.term = $("#muterm").value.trim();
    if (!MU.term) { MU.results = null; drawMuResults(); return; }
    $("#mures").innerHTML = '<p class="muted">Searching Deezer…</p>';
    MU.results = await api("/music/search?term=" + encodeURIComponent(MU.term));
    drawMuResults();
  });
  $("#mugo").onclick = go;
  $("#muterm").addEventListener("keydown", (e) => e.key === "Enter" && go());
  if (MU.term && MU.results) drawMuResults();
  const lib = await api("/music");
  $("#mustat").innerHTML = lib.problem ? `<p class="rej">${esc(lib.problem)}${lib.problem.includes("Settings") ? ' — <a href="#/settings/music">Settings → Music</a>' : ""}</p>` : "";
  $("#mulib").innerHTML = `<p class="small muted">Albums go into <code>${esc(lib.root)}</code> as Letter / Artist / Album, in ${esc(lib.quality === "flac" ? "FLAC" : "MP3 " + lib.quality)}.
    ${lib.folders.length > 1 ? `Albums already in ${lib.folders.slice(1).map((f) => `<code>${esc(f)}</code>`).join(", ")} count as in the library too.` : ""}</p>`;
  if (!MU.disc) {
    $("#mudisc").innerHTML = '<p class="muted">Loading Deezer…</p>';
    MU.disc = await api("/music/discover").catch((e) => [{ title: "New releases", items: [], error: e.message }]);
  }
  drawMuDisc();
}
function drawMuDisc() {
  if (!$("#mudisc")) return;
  $("#mudisc").innerHTML = MU.disc.map((r, ri) => `<h3>${esc(r.title)}</h3>${r.error ? `<p class="rej">${esc(r.error)}</p>` : ""}
    <div class="grid books">${r.items.map((a, i) => muAlbumCard(a, `MU.disc[${ri}].items[${i}]`)).join("") || '<p class="muted">Nothing right now.</p>'}</div>`).join("");
}
function drawMuResults() {
  const el = $("#mures");
  if (!el) return;
  if (!MU.results) { el.innerHTML = ""; return; }
  const r = MU.results;
  el.innerHTML = `<div class="toolbar"><h3 class="grow">Results for “${esc(MU.term)}”</h3><button class="small" onclick="MU.term='';MU.results=null;$('#muterm').value='';drawMuResults()">Clear</button></div>
    ${r.artists.length ? `<h4>Artists</h4><div class="grid books">${r.artists.map(muArtistCard).join("")}</div>` : ""}
    ${r.albums.length ? `<h4>Albums</h4><div class="grid books">${r.albums.map((a, i) => muAlbumCard(a, `MU.results.albums[${i}]`)).join("")}</div>` : ""}
    ${(r.songs || []).length ? `<h4>Songs</h4><div class="table-wrap"><table>${r.songs.map((s) => `<tr>
      <td style="width:44px">${s.cover ? `<img src="${esc(s.cover)}" alt="" style="width:36px;height:36px;border-radius:4px;display:block">` : ""}</td>
      <td>${esc(s.title)}${s.explicit ? ' <span class="chip">E</span>' : ""}<div class="small muted"><a href="#/music/artist/${s.artist_id}">${esc(s.artist || "")}</a> · <a href="javascript:void(0)" onclick="muAlbum({deezer_id: ${s.album_id}, title: ${esc(JSON.stringify(s.album || ""))}})">${esc(s.album || "")}</a></div></td>
      <td class="small muted">${muSecs(s.duration)}</td><td class="nowrap">${muSongCell(s.state, s.progress, s.deezer_id)}</td></tr>`).join("")}</table></div>` : ""}
    ${!r.artists.length && !r.albums.length && !(r.songs || []).length ? '<p class="muted">Nothing found on Deezer.</p>' : ""}`;
}
async function renderMusicArtist(deezerId, keepPick) {
  const d = await api("/music/artist/" + deezerId);
  window._mua = d;
  if (!keepPick || MU.pickArtist !== deezerId) MU.pick = null;
  MU.pickArtist = deezerId;
  const picking = !!MU.pick;
  const a = d.artist;
  const groups = Object.keys(MU_TYPES).map((t) => [t, d.albums.map((x, i) => [x, i]).filter(([x]) => (x.record_type || "album") === t)]).filter(([, l]) => l.length);
  const missing = d.missing || 0;  // one edition per title of the wanted types (Settings → Music)
  view.innerHTML = `<div class="toolbar"><a href="#/music"><button class="small">← Music</button></a></div>
    <div class="abbook">${a.picture ? `<img src="${esc(a.picture)}" alt="" style="border-radius:50%">` : ""}<div>
      <h2>${esc(a.name)}</h2><p class="small muted">${a.albums ? `${a.albums} releases on Deezer` : ""}${a.fans ? ` · ${Number(a.fans).toLocaleString()} fans` : ""}</p>
      ${d.tracked ? (missing ? `<div class="toolbar"><button id="muall" title="One edition of each ${esc((d.types || ["album", "ep"]).map((t) => (MU_TYPES[t] || t).replace(/s$/, "").toLowerCase()).join(" / "))} not in your music folder; live albums left out">Download all missing (${missing})</button></div>` : "")
        : `<div class="toolbar"><button id="muadd" title="One edition of each album / EP not in your music folder; live albums left out">Download all missing albums</button></div>`}
      ${muGenreField("muagenre", a.genre, "Deezer's", d.genre_choices, "Genre tag for every album of theirs that has no genre of its own: files in your library are retagged now, new downloads get it. Empty = Deezer's.")}
      <p class="small muted">Albums already in your music folders show as In library. Click an album to download it on its own.</p>
      <div class="toolbar">${picking ? `<button class="danger" id="murmsel" disabled>Remove selected</button><button id="mupickoff">Cancel</button>
          <span class="small muted">Tick the albums that aren't by ${esc(a.name)}.</span>`
        : d.albums.length ? `<button class="small" id="mupickon" title="Deezer puts artists with the same name on one page. Remove the albums that aren't theirs: they're never downloaded again.">Remove albums…</button>` : ""}</div></div></div>
    ${groups.map(([t, l]) => `<h3>${MU_TYPES[t]} <span class="muted small">(${l.length})</span></h3><div class="grid books">${l.map(([x, i]) => muAlbumCard(x, `window._mua.albums[${i}]`, picking ? i : null)).join("")}</div>`).join("") || '<p class="muted">Deezer lists no albums for this artist.</p>'}
    ${(d.removed || []).length ? `<details class="mu-removed"><summary><h3 style="display:inline">Removed <span class="muted small">(${d.removed.length})</span></h3></summary>
      <p class="small muted">Not downloaded by Follow or Download all missing. Restore one to see it again.</p>
      <div class="table-wrap"><table>${d.removed.map((x) => `<tr><td>${esc(x.title)}</td><td class="small muted">${esc(MU_TYPES[x.record_type] ? MU_TYPES[x.record_type].replace(/s$/, "") : x.record_type || "")}</td><td class="small muted">${esc((x.release_date || "").slice(0, 4))}</td><td class="nowrap"><button class="small" onclick="muRestore(${x.album_id})">Restore</button></td></tr>`).join("")}</table></div></details>` : ""}`;
  if (picking) {
    $("#mupickoff").onclick = () => { MU.pick = null; renderMusicArtist(deezerId); };
    $("#murmsel").onclick = () => muRemove(d.albums.filter((x, i) => MU.pick.has(i)), () => { MU.pick = null; renderMusicArtist(deezerId); });
    muPickCount();
  } else if ($("#mupickon")) $("#mupickon").onclick = () => { MU.pick = new Set(); renderMusicArtist(deezerId, true); };
  $("#muagenre-save").onclick = () => guard(async () => {
    const g = $("#muagenre").value.trim();
    const r = await api(`/music/artist/${deezerId}/genre`, { method: "PUT", body: { genre: g } });
    toast(!g ? "Genre cleared: new downloads keep Deezer's (files already tagged stay as they are)"
      : `Genre ${g}${r.tagged ? `: retagged ${r.tagged} files in ${r.albums} album${r.albums === 1 ? "" : "s"}` : ""}`);
    renderMusicArtist(deezerId);
  });
  if (d.tracked) {
    if ($("#muall")) $("#muall").onclick = () => guard(async () => { $("#muall").disabled = true; await api("/music/artists/" + a.id, { method: "PUT", body: { want_all: true } }); toast("Downloading the missing albums, one at a time"); renderMusicArtist(deezerId); });
  } else {
    $("#muadd").onclick = () => guard(async () => { $("#muadd").disabled = true; const r = await api("/music/artists", { method: "POST", body: { deezer_id: deezerId, monitor: "missing" } }); const n = r.albums.filter((x) => x.state === "wanted").length; toast(n ? `Downloading ${n} album${n === 1 ? "" : "s"}, one at a time` : "You have every album already"); renderMusicArtist(deezerId); });
  }
  if (d.albums.some((x) => x.state === "downloading" || (x.state === "wanted" && !x.upcoming))) setTimeout(() => { if (location.hash === `#/music/artist/${deezerId}` && $("#modal").classList.contains("hidden") && !MU.pick) renderMusicArtist(deezerId); }, 10000);
}
function muPick(i, on) { on ? MU.pick.add(i) : MU.pick.delete(i); muPickCount(); }
function muPickCard(i, card) { const box = card.querySelector(".pick input"); box.checked = !box.checked; muPick(i, box.checked); }
function muPickCount() {
  const b = $("#murmsel"), n = MU.pick ? MU.pick.size : 0;
  if (b) { b.disabled = !n; b.textContent = `Remove selected${n ? ` (${n})` : ""}`; }
}
// remove albums for good (another band with the same name): asks, then whether to delete the files of the ones you have
async function muRemove(list, done) {
  if (!list.length) return;
  const have = list.filter((x) => x.state === "have").length;
  const what = list.length === 1 ? `"${list[0].title}"` : `${list.length} albums`;
  if (!await ask(`Remove ${what}? ${list.length === 1 ? "It" : "They"} won't be downloaded again (Follow and Download all missing skip ${list.length === 1 ? "it" : "them"}).`, "Remove")) return;
  const files = have ? await ask(`${have === 1 && list.length === 1 ? "It's" : `${have} of them ${have === 1 ? "is" : "are"}`} in your music folder. Delete ${have === 1 ? "its" : "their"} files too?`, "Delete files", "Keep files") : false;
  await guard(async () => {
    const r = await api("/music/albums/remove", { method: "POST", body: { deezer_ids: list.map((x) => x.deezer_id), delete_files: files } });
    toast(`Removed ${r.removed} album${r.removed === 1 ? "" : "s"}${r.deleted ? `, deleted the files of ${r.deleted}` : ""}${r.kept.length ? ` (${r.kept.length} folder${r.kept.length === 1 ? "" : "s"} kept: another album uses it, or it's outside the music folder)` : ""}`);
    MU.disc = null;
    done();
  });
}
async function muRestore(albumId) {
  await guard(async () => { await api(`/music/albums/${albumId}/restore`, { method: "POST" }); toast("Restored"); route(); });
}
function muSecs(s) { return s ? `${Math.floor(s / 60)}:${String(s % 60).padStart(2, "0")}` : ""; }
// one song: in the library, waiting/downloading, or a button to download just this song
function muSongCell(state, progress, id) {
  if (state === "have") return '<span class="chip ok">In library</span>';
  if (state === "downloading") return `<span class="chip warn">Downloading ${Math.round(progress || 0)}%</span>`;
  if (state === "queued") return '<span class="chip warn">Waiting</span>';
  return id ? `<button class="small" title="Download just this song" onclick="muSong(${id}, this)">Download song</button>` : "";
}
async function muSong(id, btn) {
  btn.disabled = true;
  await guard(async () => {
    const r = await api("/music/songs", { method: "POST", body: { deezer_id: id } });
    btn.outerHTML = muSongCell(r.state === "have" ? "have" : "queued", 0, id);
    toast(r.state === "have" ? `${r.title} is already in your music folder` : `${r.title}: downloading`);
  });
  btn.disabled = false;
}
async function muAlbum(a) {
  window._mualb = a;
  modal(`<div class="toolbar"><h2 class="grow">${esc(a.title)}</h2><button onclick="closeModal()">Close</button></div><p class="muted">Loading…</p>`);
  const d = await guard(() => api("/music/album/" + a.deezer_id));
  if (!d) return;
  Object.assign(a, { state: d.state, progress: d.progress, album_id: d.album_id, folder: d.folder, message: d.message });
  const secs = muSecs;
  const multi = new Set(d.track_list.map((t) => t.disc)).size > 1;
  const got = d.track_list.filter((t) => t.state === "have").length;
  const btn = d.state === "have" ? `<span class="chip ok">In library</span><div class="small muted">${esc(d.folder || "")}${d.message ? ` · ${esc(d.message)}` : ""}</div>`
    : d.state === "downloading" ? muChip(d)
    : d.state === "wanted" ? `${muChip(d)} <button onclick="muWant(${d.album_id}, false)">Don't download</button>`
    : `${d.state === "unavailable" || d.state === "removed" ? `${muChip(d)} ` : ""}${got ? `<span class="chip">${got} of ${d.track_list.length} songs in library</span> ` : ""}<button class="primary" onclick="muGet(${d.deezer_id}, this)">${d.state === "unavailable" ? "Try again" : d.state === "removed" ? "Download anyway" : got ? "Download the rest" : "Download album"}</button>`;
  modal(`<div class="toolbar"><h2 class="grow">${esc(d.title)}</h2><button onclick="closeModal()">Close</button></div>
    <div class="abbook">${d.cover_big || d.cover ? `<img src="${esc(d.cover_big || d.cover)}" alt="">` : ""}<div>
      <p><a href="#/music/artist/${d.artist_id}" onclick="closeModal()">${esc(d.artist || "")}</a></p>
      <p class="small muted">${esc([MU_TYPES[d.record_type] ? MU_TYPES[d.record_type].replace(/s$/, "") : d.record_type, d.release_date, d.label, d.genres.join(", "), `${d.tracks} tracks`, d.explicit ? "Explicit" : ""].filter(Boolean).join(" · "))}</p>
      ${muGenreField("mubgenre", d.genre_tag, d.artist_genre ? `${d.artist_genre} (the band's)` : (d.genres.join(", ") || "Deezer's") + " (Deezer's)", d.genre_choices, "Genre tag for this album's songs: replaces Deezer's. If it's in your library the files are retagged now, else when it downloads. Empty = the band's genre, else Deezer's.")}
      <div class="add-ctrls">${btn}${d.state === "removed" ? "" : ` <button class="small danger" title="Not by this artist (Deezer mixes up artists with the same name): never download it" onclick="muRemove([window._mualb], () => { closeModal(); route(); })">Remove album</button>`}</div></div></div>
    <div class="table-wrap"><table>${d.track_list.map((t) => `<tr><td class="small muted">${multi ? t.disc + "-" : ""}${t.n}</td><td>${esc(t.title)}</td><td class="small muted">${secs(t.duration)}</td><td class="nowrap">${d.state === "have" && t.state !== "downloading" && t.state !== "queued" ? (t.state === "have" ? '<span class="small muted">✓</span>' : muSongCell("", 0, t.id)) : d.state === "downloading" || d.state === "wanted" ? "" : muSongCell(t.state, t.progress, t.id)}</td></tr>`).join("")}</table></div>`);
  $("#mubgenre-save").onclick = () => muAlbumGenre(d.deezer_id);
}
// genre tag picked by hand (Deezer files a lot of rock & roll / punk as Alternative)
function muGenreField(id, value, placeholder, choices, help) {
  return `<div class="toolbar mu-genre" title="${esc(help)}"><label class="small muted" for="${id}">Genre</label>
    <input id="${id}" list="${id}-list" value="${esc(value || "")}" placeholder="${esc(placeholder || "")}" maxlength="60" onkeydown="if (event.key === 'Enter') $('#${id}-save').click()">
    <datalist id="${id}-list">${(choices || []).map((g) => `<option value="${esc(g)}">`).join("")}</datalist>
    <button class="small" id="${id}-save">Save</button></div>`;
}
async function muAlbumGenre(deezerId) {
  await guard(async () => {
    const g = $("#mubgenre").value.trim();
    const r = await api(`/music/album/${deezerId}/genre`, { method: "PUT", body: { genre: g } });
    toast(r.uses ? `Genre ${r.uses}${r.tagged ? `: retagged ${r.tagged} files` : ""}` : "Genre cleared: Deezer's stays");
  });
}
async function muGet(deezerId, btn) {
  btn.disabled = true;
  await guard(async () => {
    const r = await api("/music/albums", { method: "POST", body: { deezer_id: deezerId } });
    toast(r.state === "have" ? "Already in your music folder" : r.upcoming ? `Downloads when it comes out (${r.release_date})` : `${r.title}: downloading`);
    MU.disc = null; closeModal();
    if (location.hash.startsWith("#/music")) route();
  });
}
async function muWant(albumId, wanted) {
  await guard(async () => { await api("/music/albums/" + albumId, { method: "PUT", body: { wanted } }); toast(wanted ? "Wanted" : "Won't download"); MU.disc = null; closeModal(); route(); });
}
routes.music = renderMusic;

// Settings → Music
function renderMusicSettings(el, s) {
  el.innerHTML = `<p class="small muted">Omniarr downloads music from Deezer with the built-in deemix, using your Deezer account. FLAC needs a Deezer Premium (HiFi) plan.</p>
    <div class="form" id="muform">${formRows([
      ["deezer_arl", "Deezer ARL", "password", "Your Deezer login cookie. On deezer.com, signed in: open the browser's developer tools → Storage / Application → Cookies → www.deezer.com → copy the value of <code>arl</code>. It lasts about 3 months; when downloads say the login failed, paste a new one."],
      ["music_quality", "Quality", [["flac", "FLAC (lossless)"], ["320", "MP3 320 kbps"], ["128", "MP3 128 kbps"]], "Tracks Deezer doesn't have in this quality are skipped, unless the MP3 320 option below is on."],
      ["music_mp3_fallback", "MP3 320 when there's no FLAC", "checkbox", "With FLAC quality: a track Deezer has no FLAC of comes down as MP3 320 kbps instead of being skipped (never lower than 320). The album folder can then hold FLAC and MP3 files. Turning it on also tries again the albums that were short of FLAC tracks."],
      ["music_types", "Download all missing: types", "text", "Deezer release types, comma-separated: <code>album</code>, <code>ep</code>, <code>single</code>, <code>compile</code> (compilations)."],
      ["root_music", "Music folder", "folder", "Albums go in here as Letter / Artist / Album / 01- Title.flac. Empty = the /music mount if the container has one, else the first of /data/music/FLAC, /data/media/music/FLAC or /data/music that exists. Format folders next to it (e.g. Compressed next to FLAC) are checked for albums you already have."],
    ], s)}
    <span></span><div class="toolbar"><button class="primary" id="musave">Save</button><button id="mutest">Save &amp; check login</button></div>
    <span></span><div id="mures2" class="small"></div></div>
    <h3>Theremin Web key</h3>
    <p class="small muted">Theremin Web uses this key to search, follow artists and download music through Omniarr (the Music part only). Paste it in Theremin Web → Settings. New key: the old one stops working at once.</p>
    <div class="toolbar"><input id="thkey" readonly class="grow" style="font-family:monospace" value="…"><button id="thcopy">Copy</button><button id="thnew">New key</button></div>`;
  api("/settings/theremin-key").then((r) => { if ($("#thkey")) $("#thkey").value = r.key; }).catch(() => {});
  $("#thcopy").onclick = () => guard(async () => {
    const k = $("#thkey").value;
    try { await navigator.clipboard.writeText(k); } catch { $("#thkey").select(); document.execCommand("copy"); }
    toast("Key copied");
  });
  $("#thnew").onclick = async () => { if (await ask("Make a new key? Theremin Web stops working with Omniarr until you paste the new one there.")) guard(async () => { $("#thkey").value = (await api("/settings/theremin-key", { method: "POST" })).key; toast("New key made"); }); };
  const save = () => api("/settings", { method: "PUT", body: collect($("#muform")) });
  $("#musave").onclick = () => guard(async () => { await save(); toast("Saved"); });
  $("#mutest").onclick = () => guard(async () => {
    await save(); $("#mures2").textContent = "Checking…";
    const r = await api("/music/login");
    $("#mures2").innerHTML = r.ok ? `<span class="chip ok">Logged in</span> as ${esc(r.name)}${r.country ? ` (${esc(r.country)})` : ""} · ${r.flac ? "FLAC available" : '<span class="rej">this account can\'t download FLAC: choose MP3 320</span>'}` : `<span class="rej">${esc(r.error)}</span>`;
  });
}

// ---- live speed meter on Activity → Queue: samples every 2 s, graph of the last 3 minutes ----
const SPD_KEEP = 90;
window._spd = window._spd || { s: [], paused: false, left: 0 };
function spdPush(r) {
  const d = window._spd;
  d.paused = r.paused; d.left = r.remaining_mb * 1048576;
  d.s.push(r.paused ? 0 : r.speed || 0);
  if (d.s.length > SPD_KEEP) d.s.splice(0, d.s.length - SPD_KEEP);
}
async function spdPoll() {
  if (!$("#spdg") || !/^#\/activity(\/queue)?$/.test(location.hash || "")) { clearInterval(window._spdTimer); window._spdTimer = null; return; }
  if (document.hidden) return;
  const r = await api("/downloader/speed").catch(() => null);
  if (r && r.ok) { spdPush(r); spdDraw(); }
}
function spdDraw() {
  const d = window._spd, s = d.s, g = $("#spdg");
  if (!g) return;
  const now = s.length ? s[s.length - 1] : 0, recent = s.slice(-5), avgNow = recent.reduce((a, b) => a + b, 0) / (recent.length || 1);
  const active = s.filter((v) => v > 0), peak = Math.max(0, ...s), avg = active.length ? active.reduce((a, b) => a + b, 0) / active.length : 0;
  $("#spdnow").textContent = d.paused ? "Paused" : now ? speed(now) : "Idle";
  const eta = avgNow > 0 && d.left ? d.left / avgNow : 0;
  $("#spdinfo").textContent = d.left ? `${size(d.left)} left${eta ? ` · about ${dur(eta)}` : ""}` : "Nothing downloading";
  $("#spdscale").textContent = peak ? `last 3 min · top ${speed(peak)} · average ${speed(avg)}` : "last 3 min";
  const top = peak || 1, W = 300, H = 60, step = W / (SPD_KEEP - 1), x0 = W - (s.length - 1) * step;
  const pts = s.map((v, i) => `${(x0 + i * step).toFixed(1)},${(H - 2 - (v / top) * (H - 6)).toFixed(1)}`);
  g.innerHTML = s.length < 2 ? "" : `<polygon points="${x0.toFixed(1)},${H} ${pts.join(" ")} ${W},${H}" class="spdarea"/><polyline points="${pts.join(" ")}" class="spdline"/>`;
}
function clock(sec) {  // 316 → 5:16, 3753 → 1:02:33
  const h = Math.floor(sec / 3600), m = Math.floor((sec % 3600) / 60), s = String(sec % 60).padStart(2, "0");
  return h ? `${h}:${String(m).padStart(2, "0")}:${s}` : `${m}:${s}`;
}
function dur(sec) {
  sec = Math.round(sec);
  if (sec < 60) return `${sec} s`;
  const m = Math.round(sec / 60);
  return m < 60 ? `${m} min` : `${Math.floor(m / 60)} h ${m % 60} min`;
}

// ---- manual .nzb upload: pick Movie or TV, the title is detected from the file name (or chosen);
// Other = any .nzb, downloaded and left in the downloader's completed folder ----
async function nzbUpload() {
  modal(`<h2>Upload NZB</h2><div class="form" id="nzbf">
    <label>NZB file(s)</label><input type="file" id="nzbfile" accept=".nzb,.zip,application/x-nzb,application/zip" multiple>
    <label>Type</label><select id="nzbkind"><option value="movie">Movie</option><option value="tv">TV</option><option value="other">Other (just download it)</option></select>
    <label id="nzbiteml">Title</label><select id="nzbitem"><option value="">Detect from file name</option></select>
    <span></span><div id="nzbguess" class="small muted">Choose .nzb files, or a .zip of .nzb files. Each name decides the title, version (1080p or 4K) and episodes; the title must already be in your library.</div>
    <span></span><div class="toolbar"><button class="primary" id="nzbgo">Download</button><button onclick="closeModal()">Cancel</button><span class="small muted" id="nzbprog"></span></div></div>`);
  const lists = {};
  const fill = async () => {
    const kind = $("#nzbkind").value, other = kind === "other";
    $("#nzbitem").style.display = $("#nzbiteml").style.display = other ? "none" : "";
    if (other) { $("#nzbguess").textContent = "Downloaded and unpacked into the downloader's completed folder, and left there (not added to the library)."; return; }
    lists[kind] = lists[kind] || await api(kind === "movie" ? "/movies" : "/series");
    $("#nzbitem").innerHTML = '<option value="">Detect from file name</option>' + [...lists[kind]]
      .sort((a, b) => a.title.localeCompare(b.title) || a.tier.localeCompare(b.tier))
      .map((r) => `<option value="${r.id}">${esc(r.title)}${r.year && !String(r.title).includes(r.year) ? ` (${r.year})` : ""} · ${TIER_LABEL[r.tier]}</option>`).join("");
    guess();
  };
  const guess = async () => {
    const files = [...$("#nzbfile").files], kind = $("#nzbkind").value, el = $("#nzbguess");
    if (!files.length || $("#nzbitem").value || kind === "other") return;
    const rows = await Promise.all(files.map(async (f) => {
      if (/\.zip$/i.test(f.name)) return `${esc(f.name)} → each .nzb inside is matched by its own name`;
      const g = await api(`/nzb/guess?kind=${kind}&name=${encodeURIComponent(f.name)}`).catch(() => ({}));
      const it = g.item_id && (lists[kind] || []).find((r) => r.id === g.item_id);
      return `${esc(f.name)} → ${it ? `<b>${esc(it.title)}</b> · ${TIER_LABEL[it.tier]}` : '<span class="rej">not recognised, pick the title</span>'}`;
    }));
    el.innerHTML = rows.join("<br>");
  };
  $("#nzbkind").onchange = () => guard(fill);
  $("#nzbfile").onchange = () => {
    const f = $("#nzbfile").files[0];  // a name like "Show.S01E02…" means TV
    if (f && /\bS\d{1,2}(E\d{1,3})?\b/i.test(f.name.replace(/[._]/g, " ")) && $("#nzbkind").value === "movie") { $("#nzbkind").value = "tv"; guard(fill); } else guard(guess);
  };
  $("#nzbitem").onchange = () => { if (!$("#nzbitem").value) guard(guess); else $("#nzbguess").textContent = "All chosen files go to this title."; };
  $("#nzbgo").onclick = () => guard(async () => {
    const files = [...$("#nzbfile").files];
    if (!files.length) throw new Error("Choose an .nzb file first");
    const kind = $("#nzbkind").value, item = kind === "other" ? "" : $("#nzbitem").value, ok = [], bad = [];
    $("#nzbgo").disabled = true;
    for (const [i, f] of files.entries()) {
      $("#nzbprog").textContent = `Sending ${i + 1} of ${files.length}…`;
      const data = await new Promise((res, rej) => { const r = new FileReader(); r.onload = () => res(String(r.result).split(",")[1] || ""); r.onerror = rej; r.readAsDataURL(f); });
      try {
        const r = await api("/nzb", { method: "POST", body: { name: f.name, data, kind, item_id: item ? +item : null } });
        const label = (x) => x.quality ? `${x.title} (${x.quality})` : x.title;
        if (r.zip) { ok.push(...r.items.map(label)); bad.push(...r.errors.map((e) => `${f.name} › ${e}`)); }
        else ok.push(label(r));
      } catch (e) { bad.push(`${f.name}: ${e.message}`); }
    }
    $("#nzbgo").disabled = false; $("#nzbprog").textContent = "";
    if (bad.length) { $("#nzbguess").innerHTML = (ok.length ? `Sent: ${ok.map(esc).join(", ")}<br>` : "") + bad.map((b) => `<span class="rej">${esc(b)}</span>`).join("<br>"); return; }
    closeModal(); toast(ok.length > 5 ? `Sent ${ok.length} downloads to the downloader` : `Sent to the downloader: ${ok.join(", ")}`); renderActivity("queue");
  });
  await fill();
}
// ------------------------------------------------------------- torrents ---
// Built-in qBittorrent. Torrents are added by hand and linked to a movie or show; when one finishes,
// its files are renamed and hardlinked into the library while it keeps seeding.
const TSTATE = { downloading: "Downloading", forcedDL: "Downloading", metaDL: "Getting file list", stalledDL: "Waiting for peers",
  queuedDL: "Queued", checkingDL: "Checking", checkingUP: "Checking", checkingResumeData: "Checking", moving: "Moving",
  uploading: "Seeding", forcedUP: "Seeding", stalledUP: "Seeding", queuedUP: "Done", pausedUP: "Done", stoppedUP: "Done",
  pausedDL: "Paused", stoppedDL: "Paused", error: "Error", missingFiles: "Files missing" };
function tPaused(t) { return /^(paused|stopped)/.test(t.state || ""); }
function eta(sec) { if (!sec || sec >= 8640000) return ""; const h = Math.floor(sec / 3600), m = Math.round((sec % 3600) / 60); return h ? `${h} h ${m} min` : `${m} min`; }
async function drawTorrents(el) {
  const r = await api("/torrents").catch((e) => ({ error: e.message, torrents: [] }));
  if (!location.hash.startsWith("#/activity/torrents")) return;
  window._torrents = r.torrents;
  const tr = r.transfer || {};
  const bar = !r.installed ? '<span class="chip bad">qBittorrent isn\'t in this image</span>'
    : !r.enabled ? '<span class="chip">Torrents are turned off</span><span class="grow"></span><a href="#/settings/downloads"><button class="small">Settings</button></a>'
    : r.error ? `<span class="chip warn">Starting…</span><span class="small muted">${esc(r.error)}</span>`
    : `<span class="chip ok">Running</span><span class="small muted">↓ ${speed(tr.dl_info_speed || 0)} · ↑ ${speed(tr.up_info_speed || 0)}${r.free != null ? ` · ${size(r.free)} free` : ""} · saves to <code>${esc(r.dir)}</code></span>`;
  el.innerHTML = `<div class="panel dlbar">${bar}</div>` + (r.torrents.length ? `<div class="table-wrap"><table><tr><th>Torrent</th><th>Progress</th><th>Goes to</th><th></th></tr>
    ${r.torrents.map((t, i) => {
      const ln = t.link, done = t.progress >= 100;
      const linkCell = ln ? `<b>${esc(ln.title)}</b> ${tierChip(ln.tier)}<div>${statusChip({ ...ln, progress: t.progress })}${ln.quality ? ` <span class="small muted">${esc(ln.quality)}</span>` : ""}</div>${ln.message && ln.status === "import_failed" ? `<div class="rej">${esc(ln.message)}</div>` : ""}`
        : '<span class="chip warn">Not linked</span><div class="small muted">Link it to a movie or show to have it renamed and filed when done.</div>';
      return `<tr><td>${esc(t.name)}<div class="small muted">${size(t.size)} · ${esc(TSTATE[t.state] || t.state)}${t.seeds != null ? ` · ${t.seeds} seeds, ${t.peers} peers` : ""}${done ? ` · ratio ${t.ratio}` : ""}</div></td>
        <td style="min-width:120px">${t.progress}%<div class="progress"><div style="width:${t.progress}%"></div></div><div class="small muted">${!done && t.dlspeed ? speed(t.dlspeed) + (eta(t.eta) ? " · " + eta(t.eta) + " left" : "") : done && t.upspeed ? "↑ " + speed(t.upspeed) : ""}</div></td>
        <td>${linkCell}</td>
        <td class="nowrap">${ln && ln.status === "imported" ? "" : `<button class="small" onclick="torrentLink(${i})">${ln ? "Change link" : "Link…"}</button> `}${ln && ln.status === "import_failed" ? `<button class="small" onclick="retryImport(${ln.id})">Retry import</button> ` : ""}${ln && !["imported"].includes(ln.status) ? `<button class="small" onclick="torrentUnlink(${i})">Unlink</button> ` : ""}
          <button class="small" onclick="torrentPause(${i})">${tPaused(t) ? "▶ Resume" : "❚❚ Pause"}</button> <button class="small danger" onclick="torrentRemove(${i})">Remove</button></td></tr>`;
    }).join("")}</table></div>` : '<p class="muted">No torrents. Use <b>Add torrent</b> to paste a magnet link or choose a .torrent file.</p>');
  clearTimeout(window._tTimer);
  window._tTimer = setTimeout(() => { if (location.hash.startsWith("#/activity/torrents") && $("#modal").classList.contains("hidden")) drawTorrents($("#act") || el); }, 5000);
}
// Type + Title pickers shared by Add torrent and Link…; `name` is the torrent's name for "Detect".
async function titlePicker(name, kind) {
  const lists = {};
  const tvish = /\bS\d{1,2}(E\d{1,3})?\b|\bseason\b/i.test((name || "").replace(/[._]/g, " "));
  $("#tkind").value = kind || (tvish ? "tv" : "movie");
  const fill = async () => {
    const k = $("#tkind").value;
    if (!k) { $("#titem").innerHTML = '<option value="">—</option>'; $("#titem").disabled = true; $("#tguess").textContent = "Added without a link; use Link… on the Torrents tab later."; return; }
    $("#titem").disabled = false;
    lists[k] = lists[k] || await api(k === "movie" ? "/movies" : "/series");
    $("#titem").innerHTML = '<option value="">Detect from the torrent\'s name</option>' + [...lists[k]]
      .sort((a, b) => a.title.localeCompare(b.title) || a.tier.localeCompare(b.tier))
      .map((r) => `<option value="${r.id}">${esc(r.title)}${r.year && !String(r.title).includes(r.year) ? ` (${r.year})` : ""} · ${TIER_LABEL[r.tier]}</option>`).join("");
    await guess();
  };
  const guess = async () => {
    const k = $("#tkind").value, n = window._tname ? window._tname() : name;
    if (!k || $("#titem").value) return;
    if (!n) { $("#tguess").textContent = "Pick the title, or leave it on Detect if the torrent's name says it (e.g. Movie.2024.1080p…)."; return; }
    const g = await api(`/torrents/guess?kind=${k}&name=${encodeURIComponent(n)}`).catch(() => ({}));
    const it = g.item_id && (lists[k] || []).find((r) => r.id === g.item_id);
    $("#tguess").innerHTML = `${esc(n)} → ${it ? `<b>${esc(it.title)}</b> · ${TIER_LABEL[it.tier]}` : '<span class="rej">not recognised — pick the title (add it to the library first if it isn\'t there)</span>'}`;
  };
  $("#tkind").onchange = () => guard(fill);
  $("#titem").onchange = () => { if (!$("#titem").value) guard(guess); else $("#tguess").textContent = "Its files go to this title."; };
  window._tguess = () => guard(guess);
  await fill();
}
function magnetName(m) { try { return new URLSearchParams(m.trim().replace(/^magnet:\?/i, "")).get("dn") || ""; } catch { return ""; } }
async function torrentAdd() {
  modal(`<h2>Add torrent</h2><div class="form" id="tform">
    <label>Magnet link</label><textarea id="tmag" rows="3" placeholder="magnet:?xt=urn:btih:… (several: one per line)"></textarea>
    <label>or .torrent file</label><input type="file" id="tfile" multiple accept=".torrent,application/x-bittorrent">
    <label class="tone">Type</label><select id="tkind" class="tone"><option value="movie">Movie</option><option value="tv">TV</option><option value="">Link later</option></select>
    <label class="tone">Title</label><select id="titem" class="tone"></select>
    <span></span><div id="tguess" class="small muted"></div>
    <span></span><div class="toolbar"><button class="primary" id="tgo">Add</button><button onclick="closeModal()">Cancel</button></div></div>`);
  const magnets = () => $("#tmag").value.split(/\s*\n\s*/).map((m) => m.trim()).filter(Boolean);
  const count = () => $("#tfile").files.length || magnets().length;
  window._tname = () => { const f = $("#tfile").files[0]; return f ? f.name.replace(/\.torrent$/i, "") : magnetName(magnets()[0] || ""); };
  const changed = () => {
    const many = count() > 1;
    document.querySelectorAll("#tform .tone").forEach((e) => { e.style.display = many ? "none" : ""; });
    if (many) { $("#tguess").textContent = `${count()} torrents: added without a title (they download to the torrent folder; you can link one later from the Torrents tab).`; return; }
    const n = window._tname(); const tv = /\bS\d{1,2}(E\d{1,3})?\b|\bseason\b/i.test(n.replace(/[._]/g, " "));
    if (n && $("#tkind").value && tv !== ($("#tkind").value === "tv")) { $("#tkind").value = tv ? "tv" : "movie"; $("#tkind").onchange(); } else window._tguess();
  };
  $("#tmag").addEventListener("input", changed); $("#tfile").onchange = changed;
  await titlePicker("", "movie");
  const read = (f) => new Promise((res, rej) => { const r = new FileReader(); r.onload = () => res(String(r.result).split(",")[1] || ""); r.onerror = rej; r.readAsDataURL(f); });
  $("#tgo").onclick = () => guard(async () => {
    const files = [...$("#tfile").files], mags = files.length ? [] : magnets();
    if (!files.length && !mags.length) throw new Error("Paste a magnet link or choose a .torrent file");
    $("#tgo").disabled = true;
    try {
      if (files.length + mags.length > 1) {  // several (odds and ends): no title, they just download
        let ok = 0; const bad = [];
        for (const f of files) {
          try { await api("/torrents", { method: "POST", body: { magnet: null, data: await read(f), filename: f.name, kind: null, item_id: null } }); ok++; }
          catch (e) { bad.push(`${f.name}: ${e.message}`); }
        }
        for (const m of mags) {
          try { await api("/torrents", { method: "POST", body: { magnet: m, data: null, filename: "", kind: null, item_id: null } }); ok++; }
          catch (e) { bad.push(`${magnetName(m) || m.slice(0, 60)}: ${e.message}`); }
        }
        closeModal();
        toast(`Added ${ok} torrent${ok === 1 ? "" : "s"}${bad.length ? `; ${bad.length} failed: ${bad.join("; ")}` : ""}`, !!bad.length);
        location.hash = "#/activity/torrents"; route();
        return;
      }
      const f = files[0], magnet = mags[0];
      const data = f ? await read(f) : null;
      const kind = $("#tkind").value, item = $("#titem").value;
      const r = await api("/torrents", { method: "POST", body: { magnet: f ? null : magnet, data, filename: f ? f.name : "", kind: kind || null, item_id: item ? +item : null } });
      closeModal();
      if (r.linked) toast(`Added and linked to ${r.linked.title} (${r.linked.quality})`);
      else if (r.link_error) toast(`Added, but not linked: ${r.link_error}`, true);
      else toast("Added — link it to a title from the Torrents tab");
      location.hash = "#/activity/torrents"; route();
    } finally { const b = $("#tgo"); if (b) b.disabled = false; }
  });
}
async function torrentLink(i) {
  const t = window._torrents[i];
  window._tname = null;
  modal(`<h2>Link torrent</h2><p class="small">${esc(t.name)}</p><div class="form" id="tform">
    <label>Type</label><select id="tkind"><option value="movie">Movie</option><option value="tv">TV</option></select>
    <label>Title</label><select id="titem"></select>
    <span></span><div id="tguess" class="small muted"></div>
    <span></span><div class="small muted">When it finishes, the video files are renamed and put in that title's folder (hardlinked, so it keeps seeding and uses no extra space). ${t.progress >= 100 ? "It's already finished, so that happens right away." : ""}</div>
    <span></span><div class="toolbar"><button class="primary" id="tgo">Link</button><button onclick="closeModal()">Cancel</button></div></div>`);
  await titlePicker(t.name, t.link && t.link.kind);
  if (t.link) { $("#titem").value = String(t.link.item_id); $("#tguess").textContent = "Its files go to this title."; }
  $("#tgo").onclick = () => guard(async () => {
    const item = $("#titem").value;
    const r = await api(`/torrents/${t.hash}/link`, { method: "POST", body: { kind: $("#tkind").value, item_id: item ? +item : null } });
    closeModal(); toast(`Linked to ${r.title} (${r.quality})`); route();
  });
}
async function torrentUnlink(i) {
  const t = window._torrents[i];
  if (!await ask(`Unlink ${t.name}? It keeps downloading/seeding but won't be filed into the library.`)) return;
  await guard(async () => { await api(`/torrents/${t.hash}/link`, { method: "DELETE" }); route(); });
}
async function torrentPause(i) {
  const t = window._torrents[i];
  await guard(async () => { await api(`/torrents/${t.hash}/${tPaused(t) ? "start" : "stop"}`, { method: "POST" }); setTimeout(route, 700); });
}
function torrentRemove(i) {
  const t = window._torrents[i];
  modal(`<h3>Remove this torrent?</h3><p class="small">${esc(t.name)}</p><p>It stops downloading/seeding. Anything already filed into your library stays.</p>
    <label><input type="checkbox" id="tdelf"> Also delete its downloaded files from the torrent folder</label>
    <div class="toolbar" style="justify-content:flex-end"><button onclick="closeModal()">Cancel</button><button class="danger" id="tdgo">Remove</button></div>`);
  $("#tdgo").onclick = () => guard(async () => {
    $("#tdgo").disabled = true;
    await api(`/torrents/${t.hash}?files=${$("#tdelf").checked}`, { method: "DELETE" });
    closeModal(); toast("Removed"); route();
  });
}
async function pauseDl(p) { await guard(async () => { await api("/downloader/" + (p ? "pause" : "resume"), { method: "POST" }); route(); }); }
async function runTask(n) { await guard(async () => { await api("/tasks/" + n, { method: "POST" }); toast("Started " + n); }); }
async function retryImport(id) { await guard(async () => { await api(`/queue/${id}/retry-import`, { method: "POST" }); toast("Imported"); route(); }); }
function rmDl(id) {
  modal(`<h3>Remove this download?</h3><p>It's stopped and deleted from the download queue.</p>
    <label><input type="checkbox" id="rmbl"> Blocklist this release and search for another</label>
    <div class="toolbar" style="justify-content:flex-end"><button onclick="closeModal()">Cancel</button><button class="danger" id="rmgo">Remove</button></div>`);
  $("#rmgo").onclick = () => guard(async () => {
    $("#rmgo").disabled = true;
    await api(`/queue/${id}?blocklist=${$("#rmbl").checked}`, { method: "DELETE" });
    closeModal(); toast("Removed"); route();
  });
}
async function unblock(id) { await guard(async () => { await api("/blocklist/" + id, { method: "DELETE" }); route(); }); }

// ----------------------------------------------------------- settings ---
const SECTIONS = {
  general: { title: "Metadata", fields: [
    ["tmdb_api_key", "TMDB API key (required, free)", "password", "themoviedb.org → Settings → API. v3 key or v4 read token. Used for both movies and TV."],
    ["metadata_language", "Metadata language", "text", "Two-letter code, e.g. en"],
    ["streaming_region", "Streaming region", "text", "Country for the Streaming tab, e.g. US, GB, CA, AU, DE"],
    ["audible_region", "Audible store (audiobooks)", ["us", "ca", "uk", "au", "in", "de", "fr", "it", "es", "jp"], "Where audiobooks are looked up: its catalog, editions and language. Releases in another language than the book are skipped."],
    ["streaming_hide_ads", "Hide \"with Ads\" plans", "checkbox", "Leaves the ad plans of paid services (e.g. \"Netflix Standard with Ads\", \"Amazon Prime Video with Ads\") off the Streaming tab. Netflix, Prime Video and free services like Tubi stay."],
  ] },
  roots: { title: "Root folders", fields: [
    ["root_movies", "Movies folder", "folder", "Every movie gets its own folder in here. When you have both versions, the 1080p and 4K files sit side by side in it."],
    ["root_tv", "TV folder", "folder", "Every show gets its own folder in here, with 1080p and 4K episodes side by side."],
    ["root_audiobooks", "Audiobooks folder", "folder", "Books go in here as Author / Series / Book 01 - Title (or Author / Title). Empty = the first of /data/media/audiobooks, /data/audiobooks or /data/Audiobooks that exists."],
    ["christmas_folder", "Christmas movies folder", "folder", "Where Christmas movies go (the Christmas and Hallmark tabs, or \"Christmas movie\" on a movie's page). A full path, e.g. /data/Christmas Movies, keeps them apart from the movies folder; a plain name, e.g. Christmas Movies, is a folder inside it. Changing it moves the Christmas movies you already have."],
  ] },
  schedule: { title: "Schedule", fields: [
    ["rss_interval_minutes", "RSS sync (minutes)", "number"], ["search_interval_minutes", "Backlog search (minutes)", "number", "Searches up to 10 missing items per run, each at most once a day."],
    ["series_refresh_hours", "Refresh TV info (hours)", "number"], ["trash_auto_sync_hours", "Re-sync TRaSH Guides (hours)", "number", "0 = never automatically"],
    ["upgrades_enabled", "Upgrade until cutoff", "checkbox", "Off = never replace a file you have."],
    ["audio_first", "Best audio first", "checkbox", "Movies and TV: between releases of the same video quality (e.g. two 1080p Bluray rips), the one with the best audio is grabbed. Surround (5.1, 7.1) beats 2.0 and mono, even lossless FLAC 2.0; then Dolby Atmos (any kind) is best, then DTS:X, then lossless (TrueHD, DTS-HD MA, FLAC, PCM) beats lossy (DTS, DD+, DD), which beats AAC / MP3. A name that doesn't say the audio comes last. A better video quality still wins."],
    ["upgrades_automatic", "Upgrade automatically", "checkbox", "On = RSS and the backlog search replace files below the goal quality by themselves. Off = a file is only upgraded when you search that title (its Search button) or use Search all on Wanted → Cutoff unmet."],
    ["english_only", "English only", "checkbox", "Skip releases whose name mentions another language (French, German, Hindi…) or more than one (MULTI, Multi-Audio, Dual Audio, DL, dubbed). Untagged releases count as English."],
  ] },
};
async function renderSettings(sub = "general") {
  const s = await api("/settings");
  const tabs = { general: "Metadata", downloads: "Downloads", music: "Music", mediaserver: "Media server", indexers: "Indexers", roots: "Root folders", profiles: "Profiles (TRaSH)", limits: "Quality limits", users: "Users", naming: "Naming (TRaSH)", schedule: "Schedule", backup: "Backup" };
  view.innerHTML = `<h2>Settings</h2><div class="tabs2">${Object.entries(tabs).map(([k, v]) => `<button class="${k === sub ? "active" : ""}" onclick="location.hash='#/settings/${k}'">${v}</button>`).join("")}</div><div id="set" class="panel"></div>`;
  const el = $("#set");
  if (SECTIONS[sub]) {
    el.innerHTML = `<div class="form">${SECTIONS[sub].fields.map(([k, label, type, help]) => {
      let input;
      if (Array.isArray(type)) input = `<select data-k="${k}">${type.map((o) => `<option ${s[k] === o ? "selected" : ""}>${o}</option>`).join("")}</select>`;
      else if (type === "checkbox") input = `<input type="checkbox" data-k="${k}" ${s[k] ? "checked" : ""}>`;
      else if (type === "folder") input = `<div class="folder-field"><input type="text" data-k="${k}" value="${esc(s[k])}" autocomplete="off"><button type="button" onclick="pickFolder(this.previousElementSibling)">Browse…</button></div>`;
      else input = `<input type="${type}" data-k="${k}" value="${esc(s[k])}" autocomplete="off">`;
      return `<label>${label}</label>${input}${help ? `<div class="help">${help}</div>` : ""}`;
    }).join("")}<span></span><div class="toolbar"><button class="primary" id="save">Save</button></div></div>`;
    $("#save").onclick = () => guard(async () => { await api("/settings", { method: "PUT", body: collect(el) }); toast("Saved"); checkBanner(); });
  } else if (sub === "downloads") await renderDownloads(el, s);
  else if (sub === "mediaserver") renderMediaServer(el, s);
  else if (sub === "music") renderMusicSettings(el, s);
  else if (sub === "indexers") await renderIndexers(el);
  else if (sub === "profiles") await renderProfiles(el, s);
  else if (sub === "limits") await renderLimits(el);
  else if (sub === "users") await renderUsers(el);
  else if (sub === "naming") await renderNaming(el, s);
  else if (sub === "backup") await renderBackup(el);
}
// ---------------------------------------------------------- media server --
// After each import, Omniarr asks Silo / Jellyfin / Emby to scan that title's folder, so it shows up right away.
function renderMediaServer(el, s) {
  el.innerHTML = `<p class="small muted">After each import, Omniarr asks your media server to scan just that movie's or show's folder, so new things show up within a minute instead of at its next scheduled library scan.</p>
    <div class="form" id="msform">${formRows([
      ["media_server_type", "Media server", [["", "None"], ["silo", "Silo"], ["jellyfin", "Jellyfin"], ["emby", "Emby"]]],
      ["media_server_url", "Address", "text", "e.g. <code>http://192.168.1.10:8090</code> for Silo (its web address), <code>http://192.168.1.10:8096</code> for Emby or Jellyfin."],
      ["media_server_api_key", "API key", "password", "Silo: Settings → API keys → create a key on your admin account, with full access (scans need admin). Emby/Jellyfin: Dashboard → API Keys."],
      ["media_server_path_from", "Omniarr path", "text", "Only if needed: when the server sees your library under a different path and its folder names don't match. e.g. <code>/data</code>"],
      ["media_server_path_to", "Server path", "text", "…and the media server sees it at, e.g. <code>/mnt/user/media</code>. Leave both empty to match libraries by folder name (TV, movies…)."],
    ], s)}
    <span></span><div class="toolbar"><button class="primary" id="mssave">Save</button><button id="mstest">Save &amp; test</button><button id="msscan" title="Ask it to scan your whole movie and TV folders now">Scan everything now</button></div>
    <span></span><div id="msres" class="small"></div></div>`;
  const save = () => api("/settings", { method: "PUT", body: collect($("#msform")) });
  $("#mssave").onclick = () => guard(async () => { await save(); toast("Saved"); });
  $("#mstest").onclick = () => guard(async () => {
    await save(); $("#msres").textContent = "Testing…";
    const r = await api("/media-server/test", { method: "POST" });
    $("#msres").innerHTML = r.ok ? `<span class="chip ok">Connected</span> Libraries: ${esc(r.libraries.join(", ") || "none")}<br>${r.checks.map(esc).join("<br>")}` : `<span class="rej">${esc(r.message)}</span>`;
  });
  $("#msscan").onclick = () => guard(async () => {
    const r = await api("/media-server/scan", { method: "POST" });
    toast(r.ok ? "Asked it to scan: " + r.sent.join(", ") : "Nothing sent — check the Events log", !r.ok);
  });
}
// ------------------------------------------------------ backup / restore --
async function renderBackup(el) {
  const list = await api("/backups");
  el.innerHTML = `<h3>Back up</h3>
    <p>A backup holds everything Omniarr knows: your movies and shows (and where their files are), episodes, settings,
    indexers, Usenet servers, users, requests, download history, the blocklist, and NZBGet's queue so unfinished downloads carry on.
    It does <b>not</b> hold the video files themselves. Those stay in your media share; copy that share to the new server separately.</p>
    <p class="small muted">The file contains your indexer API keys and Usenet password, so keep it somewhere private.</p>
    <div class="toolbar"><a href="api/backup" download><button class="primary">Download backup</button></a><button id="bknow">Save a backup on the server now</button></div>
    <h3>Saved on the server</h3>
    <p class="small muted">Omniarr saves one automatically every day in <code>/config/backups</code> (your appdata folder) and keeps the last 7.
    Before a restore it also saves what it's replacing, as <i>before-restore-…</i>.</p>
    ${list.length ? `<div class="table-wrap"><table><tr><th>File</th><th>Made</th><th>Size</th><th></th></tr>${list.map((b) => `<tr><td>${esc(b.name)}</td><td class="small">${esc(b.created)}</td><td class="small">${size(b.size)}</td>
      <td><a href="api/backups/${encodeURIComponent(b.name)}" download><button class="small">Download</button></a></td></tr>`).join("")}</table></div>` : '<p class="muted">None yet.</p>'}
    <h3>Restore</h3>
    <p>On the new server: install Omniarr with the same folder mappings (<code>/data</code> for media, <code>/downloads</code>) and
    the media copied over, sign in, then restore the backup here. Everything in this Omniarr is replaced by the backup's contents,
    and you'll sign in again with the old server's account.</p>
    <div class="toolbar"><input type="file" id="rsfile" accept=".zip,application/zip"><button class="danger" id="rsgo">Restore</button><span class="small muted" id="rsprog"></span></div>`;
  $("#bknow").onclick = () => guard(async () => { const r = await api("/backups/now", { method: "POST" }); toast(`Saved ${r.name}`); renderBackup(el); });
  $("#rsgo").onclick = () => guard(async () => {
    const f = $("#rsfile").files[0];
    if (!f) throw new Error("Choose a backup file (.zip) first");
    if (!await ask(`Replace everything in this Omniarr with the backup ${f.name}?\n\nWhat's here now is saved first as a before-restore backup.`)) return;
    $("#rsgo").disabled = true; $("#rsprog").textContent = "Restoring…";
    try {
      const r = await fetch("api/restore", { method: "POST", headers: { "Content-Type": "application/zip" }, body: f });
      const d = await r.json().catch(() => ({}));
      if (!r.ok) throw new Error(d.detail || r.statusText);
      const c = d.counts || {};
      await tell(`Restored the backup from ${d.created || "?"}: ${c.movies ?? "?"} movies, ${c.series ?? "?"} shows, ${c.indexers ?? "?"} indexers, ${c.users ?? "?"} users.`
        + (d.missing_folders && d.missing_folders.length ? `\n\nThese folders don't exist in this container: ${d.missing_folders.join(", ")}. Check the container's /data mapping.` : "")
        + "\n\nSign in with your account from the old server.");
      location.hash = "#/movies"; location.reload();
    } finally { $("#rsgo").disabled = false; $("#rsprog").textContent = ""; }
  });
}
// ---------------------------------------------------- downloads (settings) --
function formRows(fields, s) {
  return fields.map(([k, label, type, help]) => {
    let input;
    if (Array.isArray(type)) input = `<select data-k="${k}">${type.map((o) => { const [v, l] = Array.isArray(o) ? o : [o, o]; return `<option value="${v}" ${s[k] === v ? "selected" : ""}>${l}</option>`; }).join("")}</select>`;
    else if (type === "checkbox") input = `<input type="checkbox" data-k="${k}" ${s[k] ? "checked" : ""}>`;
    else if (type === "folder") input = `<div class="folder-field"><input type="text" data-k="${k}" value="${esc(s[k])}" autocomplete="off"><button type="button" onclick="pickFolder(this.previousElementSibling)">Browse…</button></div>`;
    else input = `<input type="${type}" data-k="${k}" value="${esc(s[k] ?? "")}" autocomplete="off">`;
    return `<label>${label}</label>${input}${help ? `<div class="help">${help}</div>` : ""}`;
  }).join("");
}
function speed(bps) { return bps >= 1048576 ? (bps / 1048576).toFixed(1) + " MB/s" : Math.round(bps / 1024) + " KB/s"; }
async function renderDownloads(el, s) {
  const builtin = s.download_client === "builtin";
  const [st, servers] = await Promise.all([api("/downloader/status").catch(() => null), builtin ? api("/usenet-servers") : []]);
  const state = !st ? "" : st.ok ? `<span class="chip ok">Running</span> <span class="small muted">NZBGet ${esc(st.version)}${st.paused ? " · paused" : st.speed ? " · " + speed(st.speed) : ""}${st.free != null ? ` · ${size(st.free)} free` : ""}</span>`
    : `<span class="chip ${builtin && !st.servers ? "warn" : "bad"}">${builtin && !st.servers ? "Waiting for a Usenet server" : "Not running"}</span> <span class="small muted">${esc(builtin && !st.servers ? "" : st.message || "")}</span>`;
  el.innerHTML = `<div class="form" id="dlform">
    <label>Downloader</label><div>${formRows([["download_client", "", [["builtin", "Built-in (recommended)"], ["external", "A separate NZBGet"]]]], s).replace(/^<label><\/label>/, "")} ${state}</div>
    ${builtin ? formRows([
      ["download_dir", "Download folder", "folder", `Leave empty to use the <b>Downloads</b> folder from the Unraid container settings${st && st.downloads_mapped ? " (<code>/downloads</code>)" : " (not set there, so <code>/data/usenet</code> is used)"}. Change it in Unraid: Docker tab → Omniarr → Edit → Downloads. Downloads are unpacked into <code>completed/movies</code> and <code>completed/tv</code> in here, then moved into your library.`],
      ["download_speed_limit", "Speed limit (KB/s)", "number", "0 = no limit."],
    ], s).replace(`data-k="download_dir" value=""`, `data-k="download_dir" value="" placeholder="${esc((st && st.download_dir) || "/downloads")}"`) : formRows([
      ["nzbget_url", "NZBGet URL", "text", "e.g. http://192.168.1.10:6789"],
      ["nzbget_username", "Username", "text"], ["nzbget_password", "Password", "password"],
      ["remote_path_from", "Remote path (NZBGet)", "text", "If NZBGet sees downloads at a different path, e.g. /downloads/completed"],
      ["remote_path_to", "Local path (Omniarr)", "folder", "…and Omniarr sees them at, e.g. /data/downloads/completed"],
    ], s)}
    ${formRows([["download_min_free_gb", "Keep free (GB)", "number", "Omniarr stops grabbing when the download disk can't fit the next release (about twice its size while unpacking), everything already queued, and this much spare. Grabbing picks up again as downloads finish."]], s)}
    ${formRows([["failed_retry_limit", "Retries after a failure", "number", "When a download fails, Omniarr blocklists that release and grabs another one straight away, up to this many times a day per movie or episode. After that the hourly backlog search tries again the next day. 0 = no limit."]], s)}
    ${formRows([["import_mode", "Import mode", ["move", "hardlink", "copy"], "Move is right for most setups. Hardlink keeps the download too (for seeding-style setups) and needs the same share."]], s)}
    <span></span><div class="toolbar"><button class="primary" id="save">Save</button>${builtin ? "" : '<button id="test">Test NZBGet</button>'}</div></div>
    ${builtin ? `<h3>Usenet servers</h3>
    <p class="small muted">Your news server provider's details (not your indexer). Servers with a higher level are only used for articles the level 0 servers are missing (backup / block accounts).</p>
    ${servers.length ? `<div class="table-wrap"><table><tr><th>Server</th><th>Port</th><th>Connections</th><th>Level</th><th>On</th><th></th></tr>
      ${servers.map((v) => `<tr><td><b>${esc(v.name || v.host)}</b><div class="small muted">${esc(v.host)}${v.username ? " · " + esc(v.username) : ""}</div></td>
        <td>${v.port}${v.ssl ? ' <span class="chip ok">SSL</span>' : ""}</td><td>${v.connections}</td><td>${v.level}</td>
        <td><input type="checkbox" ${v.active ? "checked" : ""} onchange="editServer(${v.id}, {active: this.checked})"></td>
        <td><button class="small" onclick="testServer({id: ${v.id}}, this)">Test</button> <button class="small" onclick="serverForm(${v.id})">Edit</button> <button class="small danger" onclick="delServer(${v.id})">Delete</button></td></tr>`).join("")}</table></div>`
      : '<p class="muted">No servers yet — add your Usenet provider below to start downloading.</p>'}
    <div class="toolbar" style="margin-top:10px"><button class="primary" onclick="serverForm()">Add server</button>
      <button onclick="copyServers(this)" title="Uses the separate NZBGet's address and login from before">Copy servers from my old NZBGet</button></div>` : ""}`;
  el.insertAdjacentHTML("beforeend", `<h3>Torrents</h3>
    <p class="small muted">Built-in qBittorrent for torrents you add yourself (Activity → Torrents → Add torrent). Omniarr never searches for torrents. Linked torrents are renamed and hardlinked into the library when done, so they keep seeding.</p>
    <div class="form" id="tsform">${formRows([
      ["torrent_enabled", "Torrent client on", "checkbox"],
      ["torrent_dir", "Torrent folder", "folder", "Leave empty for <code>/data/torrents</code> (on the same disk as the library, so the library copy is a hardlink and takes no extra space)."],
      ["torrent_port", "Listening port", "number", "Port other peers connect to (TCP and UDP). It's published in the Unraid container settings; forward it on your router for faster downloads."],
      ["torrent_seed_ratio", "Stop seeding at ratio", "number", "0 = keep seeding."],
      ["torrent_upload_limit", "Upload limit (KB/s)", "number", "0 = no limit."],
    ], s).replace(`data-k="torrent_dir" value=""`, `data-k="torrent_dir" value="" placeholder="/data/torrents"`)}
    <span></span><div class="toolbar"><button class="primary" id="tsave">Save</button></div></div>`);
  $("#tsave").onclick = () => guard(async () => { await api("/settings", { method: "PUT", body: collect($("#tsform")) }); toast("Saved"); route(); });
  window._servers = servers;
  $("#save").onclick = () => guard(async () => { await api("/settings", { method: "PUT", body: collect($("#dlform")) }); toast("Saved"); route(); });
  if ($("#test")) $("#test").onclick = () => guard(async () => { await api("/settings", { method: "PUT", body: collect($("#dlform")) }); const r = await api("/nzbget/test", { method: "POST" }); toast(r.message, !r.ok); });
  $('[data-k="download_client"]').onchange = () => guard(async () => { await api("/settings", { method: "PUT", body: { download_client: $('[data-k="download_client"]').value } }); route(); });
}
function serverForm(id) {
  const v = (window._servers || []).find((x) => x.id === id) || { host: "", name: "", port: 563, ssl: 1, username: "", password: "", connections: 8, level: 0, retention: 0, active: 1 };
  modal(`<h2>${id ? "Edit" : "Add"} Usenet server</h2><div class="form" id="svf">
    ${formRows([["host", "Address", "text", "e.g. news.newshosting.com"], ["port", "Port", "number", "Usually 563 with SSL, 119 without."],
      ["ssl", "SSL", "checkbox"], ["username", "Username", "text"], ["password", "Password", "password"],
      ["connections", "Connections", "number", "Your provider's limit, e.g. 20–50."], ["level", "Level", "number", "0 = main server. 1, 2… = backup servers."],
      ["retention", "Retention (days)", "number", "0 = unlimited / unknown."], ["name", "Name", "text", "Optional."]], v)}
    <span></span><div class="toolbar"><button class="primary" id="svsave">Save</button><button id="svtest">Test</button><button onclick="closeModal()">Cancel</button></div></div>`);
  const body = () => ({ ...collect($("#svf")), ...(id ? { id } : {}) });
  $("#svtest").onclick = () => testServer(body(), $("#svtest"));
  $("#svsave").onclick = () => guard(async () => {
    const b = body();
    if (!b.host) throw new Error("Enter the server address");
    if (id) await api("/usenet-servers/" + id, { method: "PUT", body: b }); else await api("/usenet-servers", { method: "POST", body: b });
    closeModal(); toast("Saved — the downloader picks it up in a few seconds"); route();
  });
}
async function testServer(body, btn) {
  btn.disabled = true; const t = btn.textContent; btn.textContent = "Testing…";
  await guard(async () => { const r = await api("/usenet-servers/test", { method: "POST", body }); toast(r.ok ? "✓ " + r.message : r.message, !r.ok); });
  btn.disabled = false; btn.textContent = t;
}
async function editServer(id, body) { await guard(() => api("/usenet-servers/" + id, { method: "PUT", body })); }
async function delServer(id) { if (await ask("Delete this server?")) await guard(async () => { await api("/usenet-servers/" + id, { method: "DELETE" }); route(); }); }
async function copyServers(btn) {
  btn.disabled = true;
  await guard(async () => { const r = await api("/usenet-servers/copy", { method: "POST" }); toast(r.added ? `Copied ${r.added} server(s)` : r.found ? "Those servers are already here" : "No servers found in the other NZBGet"); route(); });
  btn.disabled = false;
}

// Folder picker: browse the folders Omniarr can see (/data = the Data share from the Unraid template)
async function pickFolder(input) {
  const join = (a, b) => (a.endsWith("/") ? a : a + "/") + b;
  modal('<p class="muted">Loading folders…</p>');
  const draw = async (path) => {
    const d = await guard(() => api("/fs/browse?path=" + encodeURIComponent(path)));
    if (!d) return;
    const body = $("#modal .modal-body");
    body.innerHTML = `<div class="toolbar"><h2 class="grow">Choose a folder</h2><button onclick="closeModal()">Cancel</button></div>
      <div class="folder-path"><code>${esc(d.path)}</code></div>
      <div class="folder-list">${d.parent !== null ? `<button class="folder up" data-p="${esc(d.parent)}">↑ Up one level</button>` : ""}
        ${d.folders.map((f) => `<button class="folder" data-p="${esc(join(d.path, f))}"><span class="ficon"></span>${esc(f)}</button>`).join("") || '<p class="muted small" style="padding:8px">No folders inside this one.</p>'}</div>
      <div class="toolbar" style="margin-top:12px"><button id="fnew">New folder…</button><span class="grow"></span><button class="primary" id="fuse">Use this folder</button></div>
      <p class="small muted">These are the paths Omniarr sees. <code>/data</code> is the Data share set in the Unraid template, for example <code>/mnt/user/media</code>.</p>`;
    body.querySelectorAll(".folder").forEach((b) => (b.onclick = () => draw(b.dataset.p)));
    $("#fuse").onclick = () => { input.value = d.path; input.dispatchEvent(new Event("input")); closeModal(); toast("Folder chosen — click Save to keep it"); };
    $("#fnew").onclick = () => guard(async () => {
      const name = await askText(`New folder inside ${d.path}:`);
      if (!name) return;
      const r = await api("/fs/mkdir", { method: "POST", body: { path: d.path, name } });
      await draw(r.path);
    });
  };
  await draw(input.value || input.placeholder || "");
}
function collect(el) {
  const out = {};
  el.querySelectorAll("[data-k]").forEach((i) => { out[i.dataset.k] = i.type === "checkbox" ? i.checked : i.type === "number" ? Number(i.value) : i.value; });
  return out;
}
async function renderIndexers(el) {
  const rows = await api("/indexers");
  window._ix = rows;
  el.innerHTML = `<p class="muted">Any Newznab-compatible Usenet indexer. Movies use category 2000, TV 5000 and audiobooks 3030 by default.</p>
  ${rows.length ? `<div class="table-wrap"><table><tr><th>Name</th><th>URL</th><th>Categories (movie / tv / audiobooks)</th><th title="0 = searched first, higher = backup">Priority</th><th>Enabled</th><th></th></tr>
  ${rows.map((r) => `<tr><td>${esc(r.name)}${r.paused_for ? ` <span class="chip warn" title="The indexer said too many requests (429). Omniarr waits, then sends requests more slowly.">Paused ${r.paused_for >= 60 ? Math.ceil(r.paused_for / 60) + " min" : r.paused_for + " s"}</span>` : ""}</td><td class="small">${esc(r.url)}</td><td class="small">${esc(r.movie_categories)} / ${esc(r.tv_categories)} / ${esc(r.audio_categories || "3030")}</td><td>${r.priority}</td>
    <td><input type="checkbox" ${r.enabled ? "checked" : ""} onchange="toggleIx(${r.id}, this.checked)"></td>
    <td><button class="small" onclick="testIx(${r.id})">Test</button> <button class="small" onclick="editIx(${r.id})">Edit</button> <button class="small danger" onclick="delIx(${r.id})">Delete</button></td></tr>`).join("")}</table></div>` : ""}
  <h3>Add indexer</h3><div class="form" id="ixf">
    <label>Name</label><input data-k="name" placeholder="NZBGeek">
    <label>URL</label><input data-k="url" placeholder="https://api.nzbgeek.info">
    <label>API key</label><input data-k="apikey" type="password" autocomplete="off">
    <label>Movie categories</label><input data-k="movie_categories" value="2000">
    <label>TV categories</label><input data-k="tv_categories" value="5000">
    <label>Audiobook categories</label><input data-k="audio_categories" value="3030">
    <span></span><div><button type="button" id="ixload">Load categories from indexer</button><div id="ixcats"></div></div>
    <label>Priority</label><input data-k="priority" type="number" min="0" value="${rows.length ? Math.max(...rows.map((r) => r.priority)) + 1 : 0}"><div class="help">0 = searched first, 1 = backup, 2 = next backup, and so on. Searches go to the lowest number first; higher numbers are backups, searched only when the preferred indexers find nothing usable or are paused. RSS uses all of them.</div>
    <span></span><div><button class="primary" id="addix">Add</button></div></div>`;
  $("#ixload").onclick = () => loadCats($("#ixf"));
  $("#addix").onclick = () => guard(async () => { const b = collect($("#ixf")); if (!b.name || !b.url || !b.apikey) throw new Error("Name, URL and API key are required"); const r = await api("/indexers", { method: "POST", body: b }); const t = await api(`/indexers/${r.id}/test`, { method: "POST" }); toast(t.ok ? `Added — ${t.message}` : `Added, but test failed: ${t.message}`, !t.ok); route(); });
}
// Category picker: the indexer's own category tree as tick boxes, kept in step with the
// comma-separated category fields. Ticking a main category includes all its subcategories.
async function loadCats(form, id) {
  const box = $("#ixcats", form);
  const v = (k) => $(`[data-k="${k}"]`, form).value;
  box.innerHTML = '<p class="small muted">Loading the indexer\'s categories…</p>';
  let caps;
  try { caps = await api("/indexers/caps", { method: "POST", body: { id, url: v("url"), apikey: v("apikey") } }); }
  catch (e) { box.innerHTML = `<p class="small rej">${esc(e.message)}</p>`; return; }
  if (!caps.categories.length) { box.innerHTML = '<p class="small muted">This indexer didn\'t list any categories — type them in the fields above.</p>'; return; }
  box.innerHTML = `<div class="catpick">${[["movie_categories", "Movies", 2000], ["tv_categories", "TV", 5000], ["audio_categories", "Audiobooks", 3000]].map(([k, label, main]) =>
    `<div class="catcol" data-for="${k}" data-main="${main}"><b>${label}</b><div class="catlist"></div></div>`).join("")}</div>
    <p class="small muted">Ticking a main category includes all of its subcategories. Only the categories you tick are searched.</p>`;
  box.querySelectorAll(".catcol").forEach((col) => drawCats(col, caps.categories, $(`[data-k="${col.dataset.for}"]`, form)));
}
function drawCats(col, cats, input) {
  const sel = () => new Set(input.value.split(",").map((x) => x.trim()).filter(Boolean).map(Number));
  const main = +col.dataset.main;
  const render = () => {
    const s = sel();
    const open = (c) => c.id === main || s.has(c.id) || c.subcats.some((x) => s.has(x.id));
    const ordered = [...cats].sort((a, b) => (b.id === main) - (a.id === main) || (open(b) - open(a)) || a.id - b.id);
    $(".catlist", col).innerHTML = ordered.map((c) => `<details ${open(c) ? "open" : ""}><summary><label><input type="checkbox" data-id="${c.id}" ${s.has(c.id) ? "checked" : ""}> ${esc(c.name)} <span class="muted small">${c.id}</span></label></summary>
      ${c.subcats.map((x) => `<label class="sub"><input type="checkbox" data-id="${x.id}" data-parent="${c.id}" ${s.has(c.id) || s.has(x.id) ? "checked" : ""} ${s.has(c.id) ? "disabled" : ""}> ${esc(x.name.replace(new RegExp("^" + c.name.replace(/[.*+?^${}()|[\]\\]/g, "\\$&") + "[ />-]*", "i"), ""))} <span class="muted small">${x.id}</span></label>`).join("")}</details>`).join("");
    $(".catlist", col).querySelectorAll("input").forEach((b) => (b.onchange = () => {
      if (!b.dataset.parent && !b.checked) // unticking a main category clears its subcategories too
        $(".catlist", col).querySelectorAll(`input[data-parent="${b.dataset.id}"]`).forEach((x) => (x.checked = false));
      const ids = [];
      $(".catlist", col).querySelectorAll("input[data-id]:not([data-parent])").forEach((p) => {
        if (p.checked) ids.push(+p.dataset.id);
        else $(".catlist", col).querySelectorAll(`input[data-parent="${p.dataset.id}"]:checked`).forEach((x) => ids.push(+x.dataset.id));
      });
      // categories in the field that this indexer doesn't list are kept
      const known = new Set(cats.flatMap((c) => [c.id, ...c.subcats.map((x) => x.id)]));
      const extra = [...sel()].filter((x) => !known.has(x));
      input.value = [...ids, ...extra].sort((a, b) => a - b).join(",");
      render();
    }));
  };
  input.addEventListener("input", render);
  render();
}
function editIx(id) {
  const r = (window._ix || []).find((x) => x.id === id);
  if (!r) return;
  modal(`<h2>Edit indexer</h2><div class="form" id="ixe">
    <label>Name</label><input data-k="name" value="${esc(r.name)}">
    <label>URL</label><input data-k="url" value="${esc(r.url)}">
    <label>API key</label><input data-k="apikey" type="password" autocomplete="off" placeholder="Unchanged (${esc(r.apikey)})"><div class="help">Leave empty to keep the current key.</div>
    <label>Movie categories</label><input data-k="movie_categories" value="${esc(r.movie_categories)}"><div class="help">Comma-separated Newznab categories, e.g. 2000 or 2040,2045.</div>
    <label>TV categories</label><input data-k="tv_categories" value="${esc(r.tv_categories)}">
    <label>Audiobook categories</label><input data-k="audio_categories" value="${esc(r.audio_categories || "3030")}">
    <span></span><div><button type="button" id="ixload">Reload categories</button><div id="ixcats"><p class="small muted">Loading the indexer's categories…</p></div></div>
    <label>Priority</label><input data-k="priority" type="number" min="0" value="${r.priority}"><div class="help">0 = searched first, 1 = backup, 2 = next backup, and so on. Searches go to the lowest number first; higher numbers are backups, searched only when the preferred indexers find nothing usable or are paused. RSS uses all of them.</div>
    <label>Enabled</label><input type="checkbox" data-k="enabled" ${r.enabled ? "checked" : ""}>
    <span></span><div class="toolbar"><button class="primary" id="ixsave">Save</button><button id="ixsavetest">Save &amp; test</button><button onclick="closeModal()">Cancel</button></div></div>`);
  const save = async (test) => {
    const b = collect($("#ixe"));
    if (!b.name.trim() || !b.url.trim()) throw new Error("Name and URL are required");
    await api("/indexers/" + id, { method: "PUT", body: b });
    closeModal();
    if (test) { const t = await api(`/indexers/${id}/test`, { method: "POST" }); toast(t.ok ? "Saved — " + t.message : `Saved, but the test failed: ${t.message}`, !t.ok); }
    else toast("Saved");
    route();
  };
  $("#ixload").onclick = () => loadCats($("#ixe"), id);
  loadCats($("#ixe"), id);
  $("#ixsave").onclick = () => guard(() => save(false));
  $("#ixsavetest").onclick = () => guard(() => save(true));
}
async function toggleIx(id, on) { await guard(() => api("/indexers/" + id, { method: "PUT", body: { enabled: on } })); }
async function testIx(id) { await guard(async () => { const r = await api(`/indexers/${id}/test`, { method: "POST" }); toast(r.ok ? "OK — " + r.message : r.message, !r.ok); }); }
async function delIx(id) { if (await ask("Delete indexer?")) await guard(async () => { await api("/indexers/" + id, { method: "DELETE" }); route(); }); }

async function renderProfiles(el, s) {
  const tp = await api("/trash/profiles");
  const st = await api("/status");
  const opts = (list, cur) => list.filter((p) => plainProfile(p) || p.key === cur).map((p) => `<option value="${esc(p.key)}" ${p.key === cur ? "selected" : ""}>${esc(p.name)} (${esc(p.key)})</option>`).join("");
  el.innerHTML = `<p>Quality profiles, custom formats, scores and size limits are imported straight from <a href="https://trash-guides.info" target="_blank" rel="noopener">TRaSH Guides</a>.
    Last sync: <b>${esc(st.trash_synced || "never")}</b> <button id="sync" class="primary">Sync TRaSH Guides now</button></p>
  ${tp.loaded ? `<div class="form">
    <label>Movies — 1080p library</label><select data-k="profile_movies_hd">${opts(tp.movie, s.profile_movies_hd)}</select>
    <label>Movies — 4K library</label><select data-k="profile_movies_uhd">${opts(tp.movie, s.profile_movies_uhd)}</select>
    <label>TV — 1080p library</label><select data-k="profile_tv_hd">${opts(tp.tv, s.profile_tv_hd)}</select>
    <label>TV — 4K library</label><select data-k="profile_tv_uhd">${opts(tp.tv, s.profile_tv_uhd)}</select>
    <label>Score set</label><input data-k="trash_score_set" value="${esc(s.trash_score_set)}"><div class="help">TRaSH score column: default, sqp-1-1080p, french, german, anime…</div>
    <span></span><div><button class="primary" id="save">Save</button></div></div>
    <h3>Preview</h3><div class="toolbar"><select id="pv"><option value="movie/hd">Movies 1080p</option><option value="movie/uhd">Movies 4K</option><option value="tv/hd">TV 1080p</option><option value="tv/uhd">TV 4K</option></select></div><div id="pvo"></div>
    <h3>Test a release name</h3><div class="toolbar"><input id="rt" class="grow" placeholder="Movie.Name.2024.2160p.WEB-DL.DDP5.1.Atmos.DV.HDR10.H.265-FLUX"><button id="rtb">Score it</button></div><div id="rto"></div>` : '<p class="muted">Sync first to choose profiles.</p>'}`;
  $("#sync").onclick = () => guard(async () => { $("#sync").disabled = true; $("#sync").textContent = "Syncing…"; const r = await api("/trash/sync", { method: "POST" }); toast(`Synced ${r.files} files`); checkBanner(); route(); });
  if (!tp.loaded) return;
  $("#save").onclick = () => guard(async () => { await api("/settings", { method: "PUT", body: collect(el) }); toast("Saved"); preview(); });
  const preview = () => guard(async () => {
    const p = await api("/trash/profile/" + $("#pv").value);
    $("#pvo").innerHTML = `<p><b>${esc(p.name)}</b> — cutoff <b>${esc(p.cutoff)}</b>, min score ${p.min_format_score}, upgrade until score ${p.cutoff_format_score}</p>
      <div class="chips" style="margin-bottom:10px">${p.qualities.filter((q) => q.allowed).map((q) => `<span class="chip ok">${esc(q.name)}</span>`).join("")}</div>
      <div class="chips">${p.formats.map((f) => `<span class="chip ${f.score < 0 ? "bad" : ""}">${esc(f.name)}: ${f.score}</span>`).join("")}</div>`;
  });
  $("#pv").onchange = preview; preview();
  $("#rtb").onclick = () => guard(async () => {
    const [kind, tier] = $("#pv").value.split("/");
    const r = await api(`/parse?kind=${kind}&tier=${tier}&title=${encodeURIComponent($("#rt").value)}`);
    $("#rto").innerHTML = `<p>${esc(r.profile)}: <b>${esc(r.quality)}</b> ${r.allowed ? '<span class="chip ok">allowed</span>' : '<span class="chip bad">not allowed</span>'} score <b>${r.score}</b> — ${r.custom_formats.map(esc).join(", ") || "no custom formats"}
      <br><span class="small muted">group ${esc(r.parsed.group)} · year ${esc(r.parsed.year)} · S${esc(r.parsed.season)} E${esc(r.parsed.episodes.join(","))}</span></p>`;
  });
}

// ------------------------------------------------------- quality limits ---
const LIBS = { movies_hd: "Movies — 1080p library", movies_uhd: "Movies — 4K library", tv_hd: "TV — 1080p library", tv_uhd: "TV — 4K library" };
async function renderLimits(el) {
  const all = await api("/quality-limits");
  el.innerHTML = `<p class="muted">Fine-tune each library's TRaSH profile. Omniarr always grabs the best <b>allowed</b> quality that's available right now
    (e.g. a WEB-DL), then keeps upgrading until it reaches the <b>Upgrade until</b> quality (e.g. Bluray-1080p).
    Qualities are listed best first; untick anything you never want, which sets your maximum and minimum.</p>
    <div class="tabs2" id="libtabs">${Object.entries(LIBS).map(([k, v], i) => `<button data-lib="${k}" class="${i ? "" : "active"}">${v}</button>`).join("")}</div><div id="lib"></div>`;
  const draw = (key) => {
    el.querySelectorAll("#libtabs button").forEach((b) => b.classList.toggle("active", b.dataset.lib === key));
    const L = all[key];
    if (L.error) { $("#lib").innerHTML = `<p class="rej">${esc(L.error)}</p>`; return; }
    const ov = L.override, eff = L.effective;
    $("#lib").innerHTML = `<p>Based on TRaSH profile <b>${esc(L.profile)}</b> (TRaSH default: upgrade until <b>${esc(L.trash.cutoff)}</b>, score cutoff ${L.trash.cutoff_score}).
      ${Object.keys(ov).length ? '<span class="chip warn">customised</span>' : '<span class="chip">TRaSH defaults</span>'}</p>
    <div class="form">
      <label>Allowed qualities</label><div id="ql">${L.qualities.map((q) => `<div><label style="color:var(--text)"><input type="checkbox" value="${esc(q.name)}" ${q.allowed ? "checked" : ""}> ${esc(q.name)}</label>
        ${q.items.length ? `<span class="small muted">(${q.items.map(esc).join(", ")})</span>` : ""}${q.trash_allowed ? ' <span class="chip">TRaSH</span>' : ""}</div>`).join("")}</div>
      <label>Upgrade until</label><select id="cut"></select>
      <div class="help">Once a file reaches this quality, quality upgrades stop.</div>
      <label>Upgrades</label><label style="color:var(--text)"><input type="checkbox" id="upg" ${eff.upgrades ? "checked" : ""}> Replace files with better releases</label>
      <label>Custom-format score cutoff</label><input type="number" id="cs" value="${ov.cutoff_score ?? ""}" placeholder="${L.trash.cutoff_score} (TRaSH default)">
      <div class="help">After reaching the quality above, keep upgrading to releases with a higher TRaSH score until this score. Set <b>0</b> to stop as soon as the quality is reached.</div>
      <span></span><div class="toolbar"><button class="primary" id="qs">Save</button><button id="qr">Reset to TRaSH defaults</button></div></div>`;
    const fillCut = () => {
      const allowed = [...$("#ql").querySelectorAll("input:checked")].map((i) => i.value);
      const cur = $("#cut").value || eff.cutoff;
      $("#cut").innerHTML = allowed.map((n) => `<option ${n === cur ? "selected" : ""}>${esc(n)}</option>`).join("");
    };
    $("#ql").addEventListener("change", fillCut); fillCut();
    $("#qs").onclick = () => guard(async () => {
      const allowed = [...$("#ql").querySelectorAll("input:checked")].map((i) => i.value);
      all[key] = await api("/quality-limits/" + key, { method: "PUT", body: { allowed, cutoff: $("#cut").value, upgrades: $("#upg").checked, cutoff_score: $("#cs").value } });
      toast("Saved"); draw(key);
    });
    $("#qr").onclick = () => guard(async () => { all[key] = await api("/quality-limits/" + key, { method: "PUT", body: { reset: true } }); toast("Reset"); draw(key); });
  };
  el.querySelectorAll("#libtabs button").forEach((b) => (b.onclick = () => draw(b.dataset.lib)));
  draw("movies_hd");
}

// ------------------------------------------------------- library import ---
async function renderImport() {
  view.innerHTML = `<h2>Import existing media</h2>
  <p class="muted">Scans your 1080p and 4K root folders for movies or shows that aren't in Omniarr yet, matches them on TMDB
    (IDs like <code>{tmdb-603}</code>, <code>{tvdb-81189}</code> or <code>[imdbid-tt0903747]</code> in folder names are used first), and adds them with the files already there.
    Files you already have are scored with TRaSH, so upgrades work from day one.</p>
  <div class="toolbar"><select id="ik"><option value="movie">Movies</option><option value="tv">TV shows</option></select><button class="primary" id="scan">Scan root folders</button><span class="grow"></span><span id="ist" class="muted small"></span></div>
  <div id="ires"></div>`;
  $("#scan").onclick = () => guard(scanImport);
  pollImport();
}
async function scanImport() {
  const kind = $("#ik").value;
  $("#ires").innerHTML = '<p class="muted">Scanning folders…</p>';
  const items = await api("/import/scan?kind=" + kind);
  window._imp = items;
  if (!items.length) { $("#ires").innerHTML = '<p class="muted">Nothing new found in the root folders. Check Settings → Root folders.</p>'; return; }
  $("#ires").innerHTML = `<div class="panel"><div class="toolbar">
      <label><input type="checkbox" id="iren"> Rename files to TRaSH naming</label>
      ${kind === "tv" ? `<label>Monitor <select id="imon"><option value="all">All episodes</option><option value="existing">Only episodes I have</option><option value="future">Future episodes</option><option value="none">None</option></select></label>`
        : `<label>Monitor <select id="imon"><option value="all">Yes</option><option value="none">No</option></select></label>`}
      <label><input type="checkbox" id="isearch"> Search for missing &amp; upgrades now</label>
      <span class="grow"></span><button class="primary" id="igo">Import selected</button></div>
    <p class="small muted" id="imatch">Matching 0/${items.length}…</p></div>
    <div class="table-wrap"><table><tr><th><input type="checkbox" id="iall" checked></th><th>Folder</th><th>Library</th><th>Files</th><th>Match</th></tr>
    ${items.map((c, i) => `<tr id="ir${i}"><td><input type="checkbox" class="isel" data-i="${i}" checked></td>
      <td>${esc(c.folder)}${c.loose ? ' <span class="chip warn">loose file</span>' : ""}</td><td>${tierChip(c.tier)}</td>
      <td class="small">${c.files} · ${size(c.size)}</td><td class="im">…</td></tr>`).join("")}</table></div>`;
  $("#iall").onchange = () => document.querySelectorAll(".isel").forEach((x) => (x.checked = $("#iall").checked));
  $("#igo").onclick = () => guard(startImport);
  for (let i = 0; i < items.length; i += 10) {
    const chunk = await api("/import/match", { method: "POST", body: { items: items.slice(i, i + 10) } });
    chunk.forEach((c, j) => { items[i + j] = c; drawMatch(i + j); });
    if ($("#imatch")) $("#imatch").textContent = `Matched ${Math.min(i + 10, items.length)}/${items.length}`;
  }
  if ($("#imatch")) $("#imatch").textContent = "Matching done. Check anything marked “guess” before importing.";
}
function drawMatch(i) {
  const c = window._imp[i], row = $("#ir" + i);
  if (!row) return;
  const m = c.match;
  const conf = { id: "ok", exact: "ok", guess: "warn" }[c.confidence] || "bad";
  row.querySelector(".im").innerHTML = m ? `${esc(m.title)} <span class="muted">(${m.year || "?"})</span> <span class="chip ${conf}">${c.confidence === "id" ? "ID match" : c.confidence}</span>
    ${m.in_library ? '<span class="chip bad">already in library</span>' : ""} <button class="small" onclick="fixMatch(${i})">Change</button>`
    : `<span class="chip bad">No match</span>${c.error ? ` <span class="rej">${esc(c.error)}</span>` : ""} <button class="small" onclick="fixMatch(${i})">Search</button>`;
  if (!m || m.in_library) row.querySelector(".isel").checked = false;
}
async function fixMatch(i) {
  const c = window._imp[i];
  const term = await askText("Search for:", c.match ? c.match.title : c.title);
  if (!term) return;
  const res = await guard(() => api(`/lookup/${c.kind === "movie" ? "movie" : "series"}?term=${encodeURIComponent(term)}`));
  if (!res) return;
  window._fix = res;
  modal(`<div class="toolbar"><h2 class="grow">Pick a match for “${esc(c.folder)}”</h2><button onclick="closeModal()">Close</button></div>
    ${res.map((r, j) => `<div class="result-row">${r.poster ? `<img src="${esc(r.poster)}" alt="">` : ""}<div class="grow"><b>${esc(r.title)}</b> <span class="muted">${r.year || ""}</span><p>${esc(r.overview)}</p></div>
    <button class="primary" onclick="pickMatch(${i}, ${j})">Use</button></div>`).join("") || '<p class="muted">No results.</p>'}`);
}
function pickMatch(i, j) {
  const r = window._fix[j], c = window._imp[i];
  c.match = { tmdb_id: r.tmdb_id, tvdb_id: r.tvdb_id, title: r.title, year: r.year, poster: r.poster, in_library: r.in_library };
  c.confidence = "exact";
  closeModal(); drawMatch(i);
  $("#ir" + i).querySelector(".isel").checked = !r.in_library;
}
async function startImport() {
  const sel = [...document.querySelectorAll(".isel:checked")].map((x) => window._imp[+x.dataset.i]).filter((c) => c.match);
  if (!sel.length) throw new Error("Select at least one matched item");
  const opts = { rename: $("#iren").checked, monitor: $("#imon").value, search: $("#isearch").checked };
  const items = sel.map((c) => ({ kind: c.kind, tier: c.tier, folder: c.folder, loose: c.loose, christmas: !!c.christmas, id: c.kind === "movie" ? c.match.tmdb_id : null, tvdb_id: c.kind === "tv" ? c.match.tvdb_id : null, tmdb_id: c.kind === "tv" ? c.match.tmdb_id : null, ...opts }));
  await api("/import", { method: "POST", body: { items } });
  toast(`Importing ${items.length} item(s)…`);
  pollImport();
}
async function pollImport() {
  const st = await api("/import/status").catch(() => null);
  const el = $("#ist");
  if (!st || !el) return;
  if (st.running) {
    el.textContent = `Importing ${st.done}/${st.total}${st.current ? " — " + st.current : ""}`;
    setTimeout(pollImport, 1500);
  } else if (st.total) {
    el.textContent = `Last import: ${st.imported}/${st.total} imported${st.errors.length ? `, ${st.errors.length} failed (see Activity → Events)` : ""}`;
    if (st.done === st.total && window._imp) { window._imp = null; setTimeout(() => guard(scanImport), 300); }
  }
}

async function renderNaming(el, s) {
  const tp = await api("/trash/profiles");
  if (!tp.loaded) { el.innerHTML = '<p class="muted">Sync TRaSH Guides first (Profiles tab).</p>'; return; }
  const nm = tp.naming;
  const sel = (k, obj) => `<select data-k="${k}">${Object.keys(obj || {}).map((o) => `<option ${s[k] === o ? "selected" : ""}>${o}</option>`).join("")}</select><div class="help"><code>${esc((obj || {})[s[k]] || "")}</code></div>`;
  el.innerHTML = `<p class="muted">Naming schemes come from TRaSH Guides' recommended Radarr/Sonarr formats.</p><div class="form">
    <label>Movie folder</label>${sel("naming_movie_folder", nm.movie.folder)}
    <label>Movie file</label>${sel("naming_movie_file", nm.movie.file)}
    <label>Series folder</label>${sel("naming_series_folder", nm.tv.series)}
    <label>Season folder</label>${sel("naming_season_folder", nm.tv.season)}
    <label>Episode file</label>${sel("naming_episode_file", (nm.tv.episodes || {}).standard)}
    <span></span><div><button class="primary" id="save">Save</button></div></div>
    <p class="small muted">Folder naming is applied when an item is added; file naming is applied on every import.</p>`;
  $("#save").onclick = () => guard(async () => { await api("/settings", { method: "PUT", body: collect(el) }); toast("Saved"); route(); });
}
routes.settings = (sub) => renderSettings(sub || "general");

// --------------------------------------------------------------- theme ---
function currentTheme() { try { return localStorage.getItem("omniarr-theme") || "system"; } catch { return "system"; } }
function setTheme(t) {
  try { if (t === "system") localStorage.removeItem("omniarr-theme"); else localStorage.setItem("omniarr-theme", t); } catch { /* private mode */ }
  if (t === "system") delete document.documentElement.dataset.theme; else document.documentElement.dataset.theme = t;
  document.querySelectorAll("[data-theme-choice]").forEach((b) => b.classList.toggle("active", b.dataset.themeChoice === t));
}
document.querySelectorAll("[data-theme-choice]").forEach((b) => (b.onclick = () => setTheme(b.dataset.themeChoice)));
setTheme(currentTheme());

// ----------------------------------------------------------- requests ---
const REQ_TABS = { all: "All", pending: "Pending", approved: "Approved", available: "Available", declined: "Declined" };
async function renderRequests(sub = "all") {
  if (!REQ_TABS[sub]) sub = "all";
  const rows = await api("/requests" + (sub === "all" ? "" : "?status=" + sub));
  const kindName = { movie: "Movie", tv: "TV show", collection: "Collection", audiobook: "Audiobook" };
  const statusChip = (r) => {
    const cls = { pending: "warn", approved: "", available: "ok", declined: "bad", failed: "bad" }[r.status];
    const p = r.progress && r.status === "approved" && r.progress.total ? ` ${r.progress.have}/${r.progress.total}` : "";
    return `<span class="chip ${cls}">${{ pending: "Waiting for approval", approved: "Approved — downloading", available: "Available", declined: "Declined", failed: "Failed" }[r.status]}${p}</span>`;
  };
  const link = (r) => !r.item_id || r.status === "pending" ? esc(r.title) : r.kind === "movie" ? `<a href="#/movie/${r.item_id}">${esc(r.title)}</a>` : r.kind === "tv" ? `<a href="#/show/${r.item_id}">${esc(r.title)}</a>` : r.kind === "audiobook" ? `<a href="#/audiobooks">${esc(r.title)}</a>` : `<a href="#/collections">${esc(r.title)}</a>`;
  view.innerHTML = `<div class="toolbar"><h2 class="grow">${isAdmin() ? "Requests" : "My requests"}</h2>
    <a href="#/discover"><button>Browse streaming</button></a><a href="#/add"><button class="primary">New request</button></a></div>
    <div class="tabs2">${Object.entries(REQ_TABS).map(([k, v]) => `<button class="${k === sub ? "active" : ""}" onclick="location.hash='#/requests/${k}'">${v}</button>`).join("")}</div>
    ${rows.length ? `<div class="table-wrap"><table><tr><th></th><th>Title</th><th>Library</th>${isAdmin() ? "<th>Requested by</th>" : ""}<th>Requested</th><th>Status</th><th></th></tr>
    ${rows.map((r) => `<tr><td>${r.poster ? `<img src="${esc(r.poster)}" alt="" style="width:42px;border-radius:4px">` : ""}</td>
      <td><b>${link(r)}</b> <span class="muted">${r.year || ""}</span><div class="small muted">${kindName[r.kind]}${r.kind === "collection" && r.options.tmdb_ids ? ` · ${r.options.tmdb_ids.length} movies` : ""}</div>
        ${r.note && r.note !== "Auto-approved" ? `<div class="small ${r.status === "declined" || r.status === "failed" ? "rej" : "muted"}">${esc(r.note)}</div>` : ""}</td>
      <td>${r.kind === "audiobook" ? '<span class="chip">Audiobook</span>' : isAdmin() && r.status === "pending" ? `<select id="rt${r.id}">${["hd", "uhd", "both"].map((v) => `<option value="${v}" ${r.tier === v ? "selected" : ""}>${TIER_LABEL[v]}</option>`).join("")}</select>` : tierChip(r.tier)}</td>
      ${isAdmin() ? `<td>${esc(r.username || "deleted user")}</td>` : ""}
      <td class="small muted">${esc(r.created)}${r.decided_by_name ? `<br>${r.note === "Auto-approved" ? "auto-approved" : (r.status === "declined" ? "declined" : "approved") + " by " + esc(r.decided_by_name)}` : ""}</td>
      <td>${statusChip(r)}</td>
      <td>${r.status === "pending" ? (isAdmin()
        ? `<button class="small primary" onclick="approveReq(${r.id}, this)">Approve</button> <button class="small danger" onclick="declineReq(${r.id})">Decline</button>`
        : `<button class="small" onclick="cancelReq(${r.id})">Cancel</button>`) : (isAdmin() ? `<button class="small" title="Remove from the list" onclick="cancelReq(${r.id})">✕</button>` : "")}</td></tr>`).join("")}</table></div>`
    : `<p class="muted">${sub === "pending" ? "No requests waiting." : "No requests yet."}${isAdmin() ? "" : " Find something on the Add or Streaming pages and click Request."}</p>`}`;
}
async function approveReq(id, btn) {
  btn.disabled = true;
  await guard(async () => {
    const r = await api(`/requests/${id}/approve`, { method: "POST", body: { tier: $("#rt" + id) ? $("#rt" + id).value : null } });
    toast(r.status === "failed" ? `${r.title}: ${r.note}` : `Approved ${r.title}`, r.status === "failed");
  });
  refreshBadge(); route();
}
async function declineReq(id) {
  const note = await askText("Reason for declining (optional, shown to the user):");
  if (note === null) return;
  await guard(() => api(`/requests/${id}/decline`, { method: "POST", body: { note } }));
  refreshBadge(); route();
}
async function cancelReq(id) {
  if (!await ask(isAdmin() ? "Remove this request from the list? (Anything already added stays in the library.)" : "Cancel this request?")) return;
  await guard(() => api("/requests/" + id, { method: "DELETE" }));
  refreshBadge(); route();
}

// -------------------------------------------------------------- users ---
async function renderUsers(el) {
  const users = await api("/users");
  const tick = (u, k, label) => `<label class="small" style="color:var(--text)"><input type="checkbox" ${u[k] ? "checked" : ""} ${u.role === "admin" && k !== "enabled" ? "disabled" : ""} onchange="editUser(${u.id}, {${k}: this.checked})"> ${label}</label>`;
  el.innerHTML = `<p class="muted">Admins can do everything. Users can browse the library and request movies, shows and collections.
    <b>Auto-approve</b> adds a user's requests straight away; otherwise they wait in <a href="#/requests/pending">Requests</a> for an admin.
    <b>4K</b> lets a user request titles for the 4K library.</p>
    <div class="table-wrap"><table><tr><th>User</th><th>Role</th><th>Permissions</th><th>Last login</th><th></th></tr>
    ${users.map((u) => `<tr><td><b>${esc(u.username)}</b>${u.id === ME.id ? ' <span class="chip">you</span>' : ""}</td>
      <td><select onchange="editUser(${u.id}, {role: this.value})"><option value="user" ${u.role === "user" ? "selected" : ""}>User</option><option value="admin" ${u.role === "admin" ? "selected" : ""}>Admin</option></select></td>
      <td>${u.role === "admin" ? '<span class="small muted">Everything</span> ' : `${tick(u, "auto_approve", "Auto-approve requests")} ${tick(u, "allow_uhd", "Can request 4K")} `}${tick(u, "enabled", "Enabled")}</td>
      <td class="small muted">${esc(u.last_login || "never")}</td>
      <td><button class="small" onclick="resetPw(${u.id}, '${esc(u.username)}')">Set password</button> ${u.id === ME.id ? "" : `<button class="small danger" onclick="delUser(${u.id}, '${esc(u.username)}')">Delete</button>`}</td></tr>`).join("")}</table></div>
    <h3>Add user</h3><form class="form" id="nuf">
      <label>Username</label><input id="nu" autocomplete="off" required>
      <label>Password</label><input id="np" type="password" autocomplete="new-password" required><div class="help">At least 8 characters. They can change it later under Account.</div>
      <label>Role</label><select id="nr"><option value="user">User — can request</option><option value="admin">Admin — full access</option></select>
      <label>Auto-approve requests</label><input type="checkbox" id="na">
      <label>Can request 4K</label><input type="checkbox" id="n4">
      <span></span><div><button class="primary" type="submit">Create user</button></div></form>`;
  $("#nuf").onsubmit = (e) => { e.preventDefault(); guard(async () => {
    await api("/users", { method: "POST", body: { username: $("#nu").value.trim(), password: $("#np").value, role: $("#nr").value, auto_approve: $("#na").checked, allow_uhd: $("#n4").checked } });
    toast("User created"); route();
  }); };
}
async function editUser(id, body) { await guard(async () => { await api("/users/" + id, { method: "PUT", body }); toast("Saved"); }); route(); }
async function resetPw(id, name) {
  const pw = await askText(`New password for ${name} (at least 8 characters):`, "", "password");
  if (pw) await guard(async () => { await api("/users/" + id, { method: "PUT", body: { password: pw } }); toast("Password set — they'll need to log in again"); });
}
async function delUser(id, name) { if (await ask(`Delete ${name}? Their requests stay in the list.`)) await guard(async () => { await api("/users/" + id, { method: "DELETE" }); route(); }); }

// ---------------------------------------------------- login / accounts ---
function renderAuth(mode) {
  document.body.classList.add("logged-out");
  document.body.classList.remove("is-admin");
  $("#banner").innerHTML = "";
  const setup = mode === "setup";
  view.innerHTML = `<div class="auth-box panel">
    <h2>${setup ? "Welcome to Omniarr" : "Log in"}</h2>
    ${setup ? '<p class="muted">Create the admin account. Admins manage settings and approve requests; you can add more users afterwards under Settings → Users.</p>' : ""}
    <form id="authf" class="form" style="grid-template-columns:1fr">
      <label for="au">Username</label><input id="au" autocomplete="username" required>
      <label for="ap">Password</label><input id="ap" type="password" autocomplete="${setup ? "new-password" : "current-password"}" required>
      ${setup ? '<label for="ap2">Repeat password</label><input id="ap2" type="password" autocomplete="new-password" required><div class="small muted">At least 8 characters.</div>' : ""}
      <button class="primary" type="submit">${setup ? "Create admin account" : "Log in"}</button>
      <div id="aerr" class="rej"></div></form></div>`;
  $("#au").focus();
  $("#authf").onsubmit = async (e) => {
    e.preventDefault();
    $("#aerr").textContent = "";
    if (setup && $("#ap").value !== $("#ap2").value) { $("#aerr").textContent = "Passwords don't match"; return; }
    try {
      await api(setup ? "/auth/setup" : "/auth/login", { method: "POST", body: { username: $("#au").value.trim(), password: $("#ap").value } });
      if (!location.hash || location.hash === "#/") location.hash = "#/movies";
      boot();
    } catch (err) { $("#aerr").textContent = err.message; }
  };
}
function renderUserMenu() {
  $("#usermenu").innerHTML = `<span class="small muted">${esc(ME.username)}${isAdmin() ? ' <span class="chip">admin</span>' : ""}</span>
    <button class="small" onclick="changePassword()">Account</button><button class="small" onclick="logout()">Log out</button>`;
}
async function logout() { await api("/auth/logout", { method: "POST" }).catch(() => {}); ME = null; renderAuth("login"); }
function changePassword() {
  modal(`<div class="toolbar"><h2 class="grow">Change password</h2><button onclick="closeModal()">Close</button></div>
    <form id="pwf" class="form"><label>Current password</label><input id="pw0" type="password" autocomplete="current-password" required>
    <label>New password</label><input id="pw1" type="password" autocomplete="new-password" required>
    <label>Repeat new password</label><input id="pw2" type="password" autocomplete="new-password" required>
    <span></span><div><button class="primary" type="submit">Change password</button></div></form>`);
  $("#pwf").onsubmit = (e) => { e.preventDefault(); guard(async () => {
    if ($("#pw1").value !== $("#pw2").value) throw new Error("New passwords don't match");
    await api("/auth/password", { method: "POST", body: { current: $("#pw0").value, new: $("#pw1").value } });
    closeModal(); toast("Password changed");
  }); };
}
async function refreshBadge() {
  if (!ME) return;
  const me = await api("/auth/me").catch(() => null);
  if (!me) return;
  ME = { ...ME, ...me };
  const n = isAdmin() ? me.pending_requests || 0 : 0;
  $("#reqbadge").textContent = n ? String(n) : "";
}
async function boot() {
  const st = await fetch("api/auth/status").then((r) => r.json()).catch(() => ({}));
  if (st.setup_needed) return renderAuth("setup");
  if (!st.user) return renderAuth("login");
  ME = st.user;
  document.body.classList.remove("logged-out");
  document.body.classList.toggle("is-admin", isAdmin());
  renderUserMenu();
  checkBanner();
  refreshBadge();
  route();
}
setInterval(() => { if (isAdmin()) refreshBadge(); }, 60000);
boot();
