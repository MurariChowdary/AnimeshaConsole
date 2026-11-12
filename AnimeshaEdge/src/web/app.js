/* Animesha site app.

 *

 * One file, no framework, no build step: it is served by the console's own

 * standard-library HTTP server on an edge PC that may have no internet, and it

 * has to keep working for years without anyone touching a toolchain.

 *

 * Shape: a hash router (#/overview, #/cameras ...) renders one page at a time

 * into the shell. Every page is an async function(el) that may return a

 * cleanup function -- used to stop its polling timers when the page changes.

 */

"use strict";

// ------------------------------------------------------------------ helpers

const $ = (sel, root = document) => root.querySelector(sel);

const $$ = (sel, root = document) => [...root.querySelectorAll(sel)];

const esc = (value) => String(value ?? "").replace(/[&<>"']/g,

  (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));

const num = (n) => (n == null ? "—" : Number(n).toLocaleString("en-IN"));

// The same app also runs on the hosted console (cPanel, see hosted/cpanel),

// which sets ANIMESHA_HOSTED before this file loads. Every request to the edge

// PC then goes through the relay instead of straight to the console: url()

// is the one place that knows. Paths stay the console's own ("/api/...").

const HOSTED = window.ANIMESHA_HOSTED || null;

const url = (path) => (HOSTED && path && path.startsWith("/")

  ? `${HOSTED.relay}&p=${encodeURIComponent(path)}` : path);

const media = (path) => {
  if (!path) return "";
  if (typeof path === "string" && (path.startsWith("/media?") || path.startsWith("http://") || path.startsWith("https://") || path.startsWith("data:"))) {
    return path;
  }
  return url(`/media?path=${encodeURIComponent(path)}`);
};

const clamp = (v, lo, hi) => Math.min(hi, Math.max(lo, v));

class ApiError extends Error {

  constructor(message, status) { super(message); this.status = status; }

}

async function api(path, body) {

  // The extra header on the hosted console: a form on another site cannot send

  // it, so the relay refuses any POST without it (cross-site request forgery).

  const headers = HOSTED ? { "X-Animesha-Hosted": "1" } : {};

  const options = body === undefined ? { headers } : {

    method: "POST", headers: { ...headers, "Content-Type": "application/json" }, body: JSON.stringify(body),

  };

  const reply = await fetch(url(path), { credentials: "same-origin", ...options });

  let data = null;

  try { data = await reply.json(); } catch (_) { /* a non-JSON reply */ }

  if (reply.status === 401 && !path.startsWith("/api/auth/")) {

    if (HOSTED) { location.href = HOSTED.login; throw new ApiError("sign in required", 401); }

    showLogin();

    throw new ApiError("sign in required", 401);

  }

  if (!reply.ok) throw new ApiError((data && data.error) || `HTTP ${reply.status}`, reply.status);

  return data;

}

function toast(message, kind = "ok") {

  const el = document.createElement("div");

  el.className = `toast ${kind}`;

  el.innerHTML = `${icon(kind === "bad" ? "alert" : "check")}<span>${esc(message)}</span>`;

  $("#toasts").append(el);

  setTimeout(() => el.remove(), kind === "bad" ? 6000 : 3200);

}

function ago(ts) {

  if (!ts) return "—";

  const then = new Date(ts.length <= 19 ? ts : ts);

  const s = Math.round((Date.now() - then.getTime()) / 1000);

  if (isNaN(s)) return ts;

  if (s < 60) return "just now";

  if (s < 3600) return `${Math.round(s / 60)} min ago`;

  if (s < 86400) return `${Math.round(s / 3600)} h ago`;

  return then.toLocaleDateString("en-IN", { day: "numeric", month: "short" });

}

const clock = (ts) => (ts ? new Date(ts).toLocaleTimeString("en-IN", { hour: "2-digit", minute: "2-digit" }) : "—");

const dayLabel = (iso) => new Date(iso + "T00:00:00").toLocaleDateString("en-IN", { weekday: "short", day: "numeric", month: "short" });

const todayIso = () => new Date(Date.now() - new Date().getTimezoneOffset() * 60000).toISOString().slice(0, 10);

function debounce(fn, ms) { let t; return (...a) => { clearTimeout(t); t = setTimeout(() => fn(...a), ms); }; }

// ------------------------------------------------------------------ icons (stroke paths, 24x24)

const ICONS = {

  eye: '<path d="M2 12s3.6-7 10-7 10 7 10 7-3.6 7-10 7-10-7-10-7z"/><circle cx="12" cy="12" r="3"/>',

  grid: '<rect x="3" y="3" width="7" height="7" rx="1.5"/><rect x="14" y="3" width="7" height="7" rx="1.5"/><rect x="3" y="14" width="7" height="7" rx="1.5"/><rect x="14" y="14" width="7" height="7" rx="1.5"/>',

  video: '<rect x="2" y="6" width="14" height="12" rx="2"/><path d="m16 10 6-3v10l-6-3"/>',

  camera: '<path d="M14.5 4h-5L7 7H4a2 2 0 0 0-2 2v9a2 2 0 0 0 2 2h16a2 2 0 0 0 2-2V9a2 2 0 0 0-2-2h-3z"/><circle cx="12" cy="13" r="3.5"/>',

  users: '<path d="M16 21v-2a4 4 0 0 0-4-4H6a4 4 0 0 0-4 4v2"/><circle cx="9" cy="7" r="4"/><path d="M22 21v-2a4 4 0 0 0-3-3.9M16 3.1a4 4 0 0 1 0 7.8"/>',

  box: '<path d="M21 8 12 3 3 8v8l9 5 9-5z"/><path d="m3 8 9 5 9-5M12 13v8"/>',

  chart: '<path d="M3 3v18h18"/><path d="M7 15v3M12 10v8M17 6v12"/>',

  activity: '<path d="M22 12h-4l-3 9L9 3l-3 9H2"/>',

  settings: '<circle cx="12" cy="12" r="3"/><path d="M19.4 15a1.7 1.7 0 0 0 .3 1.8l.1.1a2 2 0 1 1-2.8 2.8l-.1-.1a1.7 1.7 0 0 0-1.8-.3 1.7 1.7 0 0 0-1 1.5V21a2 2 0 1 1-4 0v-.1a1.7 1.7 0 0 0-1.1-1.5 1.7 1.7 0 0 0-1.8.3l-.1.1a2 2 0 1 1-2.8-2.8l.1-.1a1.7 1.7 0 0 0 .3-1.8 1.7 1.7 0 0 0-1.5-1H3a2 2 0 1 1 0-4h.1a1.7 1.7 0 0 0 1.5-1.1 1.7 1.7 0 0 0-.3-1.8l-.1-.1a2 2 0 1 1 2.8-2.8l.1.1a1.7 1.7 0 0 0 1.8.3H9a1.7 1.7 0 0 0 1-1.5V3a2 2 0 1 1 4 0v.1a1.7 1.7 0 0 0 1 1.5 1.7 1.7 0 0 0 1.8-.3l.1-.1a2 2 0 1 1 2.8 2.8l-.1.1a1.7 1.7 0 0 0-.3 1.8V9a1.7 1.7 0 0 0 1.5 1H21a2 2 0 1 1 0 4h-.1a1.7 1.7 0 0 0-1.5 1z"/>',

  plus: '<path d="M12 5v14M5 12h14"/>',

  search: '<circle cx="11" cy="11" r="7"/><path d="m21 21-4.3-4.3"/>',

  play: '<path d="m6 4 14 8-14 8z"/>',

  chevron: '<path d="m9 18 6-6-6-6"/>',

  stop: '<rect x="6" y="6" width="12" height="12" rx="2"/>',

  edit: '<path d="M12 20h9"/><path d="M16.5 3.5a2.1 2.1 0 1 1 3 3L7 19l-4 1 1-4z"/>',

  trash: '<path d="M3 6h18M8 6V4h8v2M19 6l-1 14H6L5 6"/>',

  close: '<path d="M18 6 6 18M6 6l12 12"/>',

  check: '<path d="M20 6 9 17l-5-5"/>',

  alert: '<path d="M10.3 3.9 1.8 18a2 2 0 0 0 1.7 3h17a2 2 0 0 0 1.7-3L13.7 3.9a2 2 0 0 0-3.4 0z"/><path d="M12 9v4M12 17h.01"/>',

  info: '<circle cx="12" cy="12" r="10"/><path d="M12 16v-4M12 8h.01"/>',

  refresh: '<path d="M21 12a9 9 0 1 1-2.6-6.4L21 8"/><path d="M21 3v5h-5"/>',

  login: '<path d="M15 3h4a2 2 0 0 1 2 2v14a2 2 0 0 1-2 2h-4M10 17l5-5-5-5M15 12H3"/>',

  logout: '<path d="M9 21H5a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h4M16 17l5-5-5-5M21 12H9"/>',

  sun: '<circle cx="12" cy="12" r="4"/><path d="M12 2v2M12 20v2M4.9 4.9l1.4 1.4M17.7 17.7l1.4 1.4M2 12h2M20 12h2M4.9 19.1l1.4-1.4M17.7 6.3l1.4-1.4"/>',

  moon: '<path d="M21 12.8A9 9 0 1 1 11.2 3a7 7 0 0 0 9.8 9.8z"/>',

  cloud: '<path d="M17.5 19H9a7 7 0 1 1 6.7-9h1.8a4.5 4.5 0 1 1 0 9z"/>',

  wifi: '<path d="M5 13a10 10 0 0 1 14 0M8.5 16.5a5 5 0 0 1 7 0M2 9.5a15 15 0 0 1 20 0M12 20h.01"/>',

  in: '<path d="M15 3h4a2 2 0 0 1 2 2v14a2 2 0 0 1-2 2h-4M10 17l5-5-5-5M15 12H3"/>',

  out: '<path d="M9 21H5a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h4M16 17l5-5-5-5M21 12H9"/>',

  face: '<circle cx="12" cy="12" r="10"/><path d="M8 14s1.5 2 4 2 4-2 4-2M9 9h.01M15 9h.01"/>',

  tag: '<path d="M20.6 13.4 13.4 20.6a2 2 0 0 1-2.8 0L2 12V2h10l8.6 8.6a2 2 0 0 1 0 2.8z"/><circle cx="7" cy="7" r="1.5"/>',

  text: '<path d="M4 7V4h16v3M9 20h6M12 4v16"/>',

  clock: '<circle cx="12" cy="12" r="10"/><path d="M12 6v6l4 2"/>',

  download: '<path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4M7 10l5 5 5-5M12 15V3"/>',

  expand: '<path d="M15 3h6v6M9 21H3v-6M21 3l-7 7M3 21l7-7"/>',

  compress: '<path d="M4 14h6v6M20 10h-6V4M14 10l7-7M3 21l7-7"/>',

  zoomIn: '<circle cx="11" cy="11" r="7"/><path d="m21 21-4.3-4.3M11 8v6M8 11h6"/>',

  zoomOut: '<circle cx="11" cy="11" r="7"/><path d="m21 21-4.3-4.3M8 11h6"/>',

  reset: '<path d="M3 12a9 9 0 1 0 9-9 9.75 9.75 0 0 0-6.74 2.74L3 8"/><path d="M3 3v5h5"/>',

  line: '<path d="M4 20 20 4"/><circle cx="4" cy="20" r="2"/><circle cx="20" cy="4" r="2"/>',

  shield: '<path d="M12 22s8-4 8-10V5l-8-3-8 3v7c0 6 8 10 8 10z"/>',

  lock: '<rect x="3" y="11" width="18" height="11" rx="2"/><path d="M7 11V7a5 5 0 0 1 10 0v4"/>',

  merge: '<path d="M6 3v12a6 6 0 0 0 6 6h6M18 15l3 3-3 3M6 3l-3 3M6 3l3 3"/>',

  belt: '<rect x="2" y="14" width="20" height="5" rx="2.5"/><circle cx="6" cy="16.5" r="1"/><circle cx="18" cy="16.5" r="1"/><rect x="5" y="6" width="6" height="6" rx="1"/><rect x="13" y="8" width="5" height="4" rx="1"/>',

  door: '<path d="M3 21h18M6 21V4a1 1 0 0 1 1-1h10a1 1 0 0 1 1 1v17"/><path d="M14 12h.01"/>',

  server: '<rect x="2" y="3" width="20" height="8" rx="2"/><rect x="2" y="13" width="20" height="8" rx="2"/><path d="M6 7h.01M6 17h.01"/>',

};

const icon = (name, cls = "icon") => `<svg class="${cls}" viewBox="0 0 24 24">${ICONS[name] || ""}</svg>`;

const ROLES = {

  count: { name: "People counting", short: "Counting", icon: "door", tone: "brand",

           blurb: "Counts people crossing a line, in and out. Staff recognised by face are left out." },

  face: { name: "Face recognition", short: "Faces", icon: "face", tone: "info",

          blurb: "Recognises enrolled staff by name and counts distinct visitors." },

  belt: { name: "Belt items", short: "Belt", icon: "belt", tone: "warn",

          blurb: "Counts goods crossing a line on a conveyor, grouped by look, for tag-wise reports." },

};

const roleBadge = (role) => {

  const r = ROLES[role] || ROLES.face;

  return `<span class="badge ${r.tone}">${icon(r.icon)}${esc(r.short)}</span>`;

};

const DAYS = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"];

function describeSchedule(s) {

  if (!s || s.mode === "manual") return "Manual";

  if (s.mode === "always") return "24 hours";

  const days = s.days.length === 7 ? "every day" : s.days.map((d) => DAYS[d]).join(", ");

  return `${s.start}–${s.end}, ${days}`;

}

// ------------------------------------------------------------------ charts (inline SVG)

function barChart({ labels, series, height = 220, stacked = false, labelEvery = 1 }) {

  const W = 760, H = height, padL = 36, padB = 26, padT = 10, padR = 8;

  const n = labels.length;

  const totals = labels.map((_, i) => stacked ? series.reduce((a, s) => a + (s.values[i] || 0), 0)

                                              : Math.max(...series.map((s) => s.values[i] || 0)));

  const max = Math.max(4, ...totals);

  const step = niceStep(max);

  const top = Math.ceil(max / step) * step;

  const y = (v) => padT + (H - padT - padB) * (1 - v / top);

  const slot = (W - padL - padR) / n;

  const groupW = Math.min(46, slot * 0.72);

  const barW = stacked ? groupW : groupW / series.length;

  let svg = `<svg class="chart" viewBox="0 0 ${W} ${H}" preserveAspectRatio="none" role="img">`;

  for (let v = 0; v <= top; v += step) {

    svg += `<line class="grid-line" x1="${padL}" x2="${W - padR}" y1="${y(v)}" y2="${y(v)}"/>`;

    svg += `<text class="axis" x="${padL - 6}" y="${y(v) + 4}" text-anchor="end">${v}</text>`;

  }

  labels.forEach((label, i) => {

    const x0 = padL + slot * i + (slot - groupW) / 2;

    let base = 0;

    series.forEach((s, k) => {

      const v = s.values[i] || 0;

      const x = stacked ? x0 : x0 + k * barW;

      const yTop = stacked ? y(base + v) : y(v);

      const yBot = stacked ? y(base) : y(0);

      const h = Math.max(0, yBot - yTop);

      if (h > 0) svg += `<rect class="${s.cls} bar-hover" x="${x + 1}" y="${yTop}" width="${Math.max(1, barW - 2)}" height="${h}" rx="3"><title>${esc(label)} · ${esc(s.name)}: ${v}</title></rect>`;

      base += v;

    });

    if (i % labelEvery === 0) svg += `<text class="axis" x="${x0 + groupW / 2}" y="${H - 8}" text-anchor="middle">${esc(label)}</text>`;

  });

  return svg + "</svg>";

}

function niceStep(max) {

  const raw = max / 4, mag = 10 ** Math.floor(Math.log10(raw));

  for (const m of [1, 2, 2.5, 5, 10]) if (raw <= m * mag) return Math.max(1, m * mag);

  return 10 * mag;

}

// ------------------------------------------------------------------ shell, router

const NAV = [

  { id: "overview", label: "Overview", icon: "grid" },

  { id: "live", label: "Live view", icon: "video" },

  { id: "cameras", label: "Cameras", icon: "camera" },

  { section: "Insights" },

  { id: "people", label: "People", icon: "users" },

  { id: "items", label: "Items & tags", icon: "box" },

  { id: "reports", label: "Reports", icon: "chart" },
  { section: "System" },
  { id: "test", label: "Test Mode", icon: "activity" },

  { section: "System" },

  { id: "activity", label: "Activity", icon: "activity" },

  { id: "settings", label: "Settings", icon: "settings" },

];

const PAGES = {};

const app = { cleanup: null, site: "", authed: true, passwordSet: false };

function renderShell() {

  $("#app").innerHTML = `

    <div class="shell">

      <aside class="sidebar">

        <div class="brand">

          <div class="brand-mark">${icon("eye")}</div>

          <div><div class="brand-name">ANIMESHA</div><div class="brand-sub" id="siteName">${HOSTED ? esc(HOSTED.name) : "Site console"}</div></div>

        </div>

        <nav class="nav">

          ${NAV.map((n) => n.section ? `<div class="nav-label">${n.section}</div>`

            : `<a href="#/${n.id}" data-nav="${n.id}">${icon(n.icon)}<span>${n.label}</span><span class="count" id="nav-${n.id}" hidden></span></a>`).join("")}

        </nav>

        <div class="sidebar-foot">

          ${HOSTED ? `<a class="row" href="${esc(HOSTED.home)}" style="color:inherit;text-decoration:none">${icon("grid")}<span>All sites</span><span class="right">${esc(HOSTED.user)}</span></a>` : ""}

          <div class="row" id="syncFoot">${icon("cloud")}<span>Stock2Track</span><span class="right" id="syncFootState">…</span></div>

          <div class="row">${icon("server")}<span>Edge server</span><span class="right">${new Date().getFullYear()}</span></div>

        </div>

      </aside>

      <div class="main">

        <header class="topbar">

          <div class="title"><h1 id="pageTitle"></h1><small id="pageSub"></small></div>

          <div class="spacer"></div>

          <button class="btn ghost sm" id="topbarRefreshBtn" title="Refresh console & data" style="gap:6px;margin-right:4px">${icon("refresh")}<span>Refresh</span></button>

          <span class="pill" id="clockPill">${icon("clock")}<span></span></span>

          <button class="btn ghost icon-only" id="themeBtn" title="Light / dark">${icon("moon")}</button>

          <button class="btn ghost icon-only" id="logoutBtn" title="Sign out" hidden>${icon("logout")}</button>

        </header>

        <main class="content" id="view"></main>

      </div>

    </div>`;

  $("#topbarRefreshBtn").onclick = () => {
    location.reload();
  };

  $("#themeBtn").onclick = () => {

    const dark = document.documentElement.dataset.theme !== "dark";

    document.documentElement.dataset.theme = dark ? "dark" : "";

    try { localStorage.setItem("animesha.theme", dark ? "dark" : "light"); } catch (_) {}

    $("#themeBtn").innerHTML = icon(dark ? "sun" : "moon");

  };

  if (document.documentElement.dataset.theme === "dark") $("#themeBtn").innerHTML = icon("sun");

  $("#logoutBtn").onclick = async () => {

    if (HOSTED) { location.href = HOSTED.logout; return; }

    await api("/api/auth/logout", {}); location.reload();

  };

  const tick = () => {

    const now = new Date();

    $("#clockPill span").textContent = now.toLocaleDateString("en-IN", { weekday: "short", day: "numeric", month: "short" })

      + " · " + now.toLocaleTimeString("en-IN", { hour: "2-digit", minute: "2-digit" });

  };

  tick(); setInterval(tick, 15000);

}

async function route() {

  const id = (location.hash.replace(/^#\/?/, "").split("?")[0]) || "overview";

  const page = PAGES[id] || PAGES.overview;

  if (app.cleanup) { try { app.cleanup(); } catch (_) {} app.cleanup = null; }

  $$("[data-nav]").forEach((a) => a.classList.toggle("active", a.dataset.nav === id));

  const meta = NAV.find((n) => n.id === id) || NAV[0];

  $("#pageTitle").textContent = meta.label;

  $("#pageSub").textContent = app.site || "";

  const view = $("#view");

  view.innerHTML = `<div class="stack"><div class="skeleton" style="height:120px"></div><div class="skeleton" style="height:280px"></div></div>`;

  try {

    app.cleanup = (await page(view)) || null;

  } catch (error) {

    if (error.status === 401) return;

    view.innerHTML = emptyState("alert", "This page could not load", esc(error.message));

  }

}

function emptyState(ico, title, text, action = "") {

  return `<div class="empty"><div class="ico">${icon(ico)}</div><h3>${title}</h3><p>${text}</p>${action}</div>`;

}

function every(ms, fn) {

  const id = setInterval(() => { if (!document.hidden) fn(); }, ms);

  return () => clearInterval(id);

}

async function refreshChrome() {

  try {

    const o = await api("/api/insights/overview");

    app.site = o.site || "";

    $("#siteName").textContent = o.site || (HOSTED ? HOSTED.name : "Site console");

    $("#pageSub").textContent = o.site || "";

    const sync = o.sync;

    $("#syncFootState").innerHTML = sync.running

      ? `<span class="badge ok"><span class="pulse"></span>Live</span>`

      : `<span class="badge">${sync.enabled ? "Stopped" : "Off"}</span>`;

    const running = o.cameras.filter((c) => c.running).length;

    const counter = $("#nav-cameras");

    counter.hidden = !o.cameras.length;

    counter.textContent = `${running}/${o.cameras.length}`;

    return o;

  } catch (_) { return null; }

}

// ------------------------------------------------------------------ drawer

function openDrawer({ title, sub = "", body, foot = "" }) {

  const backdrop = document.createElement("div");

  backdrop.className = "drawer-backdrop";

  const drawer = document.createElement("div");

  drawer.className = "drawer";

  drawer.innerHTML = `

    <div class="drawer-head"><div><h2>${title}</h2><div class="sub">${sub}</div></div>

      <button class="btn ghost icon-only right" data-close>${icon("close")}</button></div>

    <div class="drawer-body"></div>

    <div class="drawer-foot">${foot}</div>`;

  document.body.append(backdrop, drawer);

  const close = () => { backdrop.remove(); drawer.remove(); document.removeEventListener("keydown", onKey); };

  const onKey = (e) => { if (e.key === "Escape") close(); };

  document.addEventListener("keydown", onKey);

  backdrop.onclick = close;

  $("[data-close]", drawer).onclick = close;

  if (typeof body === "string") $(".drawer-body", drawer).innerHTML = body;

  return { el: drawer, body: $(".drawer-body", drawer), foot: $(".drawer-foot", drawer), close };

}

function busy(button, on, label) {

  if (!button) return;

  if (on) { button.dataset.label = button.innerHTML; button.innerHTML = `<span class="spinner"></span>${label || ""}`; button.disabled = true; }

  else { button.innerHTML = button.dataset.label || button.innerHTML; button.disabled = false; }

}

function openImageViewer({ src, images = [], initialIndex = 0, title = "Item image", sub = "" }) {

  // Normalize images list: supports objects with {src, label, sub} or strings

  let imgList = (images && images.length)

    ? images.map((it) => (typeof it === "string" ? { src: it, label: "", sub: "" } : it))

    : (src ? [{ src, label: "", sub: sub || "" }] : []);

  if (!imgList.length) return;

  let currentIndex = clamp(initialIndex || 0, 0, imgList.length - 1);

  let currentItem = imgList[currentIndex];

  const viewer = document.createElement("div");

  viewer.className = "image-viewer-backdrop";

  const renderTitle = () => {

    return currentItem.label ? `${title} · ${currentItem.label}` : title;

  };

  viewer.innerHTML = `

    <div class="image-viewer-toolbar">

      <div class="image-viewer-title">

        <div class="t" data-viewer-title>${esc(renderTitle())}</div>

        <div class="sub" data-viewer-sub>${esc(currentItem.sub || sub || "")}</div>

      </div>

      <div class="image-viewer-controls">

        ${imgList.length > 1 ? `<span class="badge brand" data-img-counter style="font-size:12px;padding:3px 8px">${currentIndex + 1} / ${imgList.length}</span>` : ""}

        <button class="btn sm ghost icon-only" data-act="zoom-out" title="Zoom out (-)">${icon("zoomOut")}</button>

        <span class="image-viewer-zoom-val" data-zoom-val>100%</span>

        <button class="btn sm ghost icon-only" data-act="zoom-in" title="Zoom in (+)">${icon("zoomIn")}</button>

        <button class="btn sm ghost icon-only" data-act="reset" title="Reset zoom (0)">${icon("reset")}</button>

        <button class="btn sm ghost icon-only" data-act="fullscreen" title="Full screen (F)">${icon("expand")}</button>

        <button class="btn sm ghost icon-only" data-act="close" title="Close (Esc)">${icon("close")}</button>

      </div>

    </div>

    <div class="image-viewer-stage" data-stage>

      ${imgList.length > 1 ? `

        <button type="button" class="image-viewer-arrow prev" data-act="prev" title="Previous photo (Left arrow)">&#8249;</button>

        <button type="button" class="image-viewer-arrow next" data-act="next" title="Next photo (Right arrow)">&#8250;</button>

      ` : ""}

      <img class="image-viewer-img" src="${esc(media(currentItem.src))}" alt="${esc(renderTitle())}" draggable="false">

    </div>

    ${imgList.length > 1 ? `

      <div class="image-viewer-filmstrip" data-filmstrip>

        ${imgList.map((item, idx) => `

          <div class="filmstrip-thumb ${idx === currentIndex ? "active" : ""}" data-idx="${idx}" title="${esc(item.label || `Photo ${idx + 1}`)}">

            <img src="${media(item.src)}" alt="" loading="lazy">

            <span class="filmstrip-label">${esc(item.label || `${idx + 1}`)}</span>

          </div>

        `).join("")}

      </div>

    ` : ""}

    <div class="image-viewer-hint">${imgList.length > 1 ? "← / → to switch photos · " : ""}Scroll or +/- to zoom · Drag to pan · Double-click to toggle · Esc to close</div>

  `;

  document.body.appendChild(viewer);

  const stage = $("[data-stage]", viewer);

  const img = $("img", stage);

  const zoomVal = $("[data-zoom-val]", viewer);

  const fsBtn = $("[data-act='fullscreen']", viewer);

  const titleEl = $("[data-viewer-title]", viewer);

  const subEl = $("[data-viewer-sub]", viewer);

  const counterEl = $("[data-img-counter]", viewer);

  let scale = 1.0;

  let panX = 0;

  let panY = 0;

  let isDragging = false;

  let dragStartX = 0;

  let dragStartY = 0;

  let hasDragged = false;

  const update = () => {

    img.style.transform = `translate(${panX}px, ${panY}px) scale(${scale})`;

    zoomVal.textContent = `${Math.round(scale * 100)}%`;

    stage.style.cursor = scale > 1 ? (isDragging ? "grabbing" : "grab") : "default";

  };

  const showImage = (newIdx) => {

    currentIndex = clamp(newIdx, 0, imgList.length - 1);

    currentItem = imgList[currentIndex];

    scale = 1.0;

    panX = 0;

    panY = 0;

    img.src = media(currentItem.src);

    img.alt = esc(renderTitle());

    update();

    if (titleEl) titleEl.textContent = renderTitle();

    if (subEl) subEl.textContent = currentItem.sub || sub || "";

    if (counterEl) counterEl.textContent = `${currentIndex + 1} / ${imgList.length}`;

    $$(".filmstrip-thumb", viewer).forEach((thumb, idx) => {

      thumb.classList.toggle("active", idx === currentIndex);

      if (idx === currentIndex) {

        thumb.scrollIntoView({ behavior: "smooth", block: "nearest", inline: "center" });

      }

    });

  };

  const setScale = (newScale, cx = 0, cy = 0) => {

    const prev = scale;

    scale = clamp(newScale, 0.5, 8.0);

    if (cx || cy) {

      const ratio = scale / prev;

      panX = cx - (cx - panX) * ratio;

      panY = cy - (cy - cy) * ratio;

    }

    if (scale <= 1) {

      panX = 0;

      panY = 0;

    }

    update();

  };

  const close = () => {

    if (document.fullscreenElement === viewer) {

      document.exitFullscreen?.().catch(() => {});

    }

    viewer.remove();

    document.removeEventListener("keydown", onKey);

  };

  const onKey = (e) => {

    if (e.key === "Escape") close();

    else if (e.key === "ArrowLeft" || e.key === "a" || e.key === "A") {

      if (imgList.length > 1) showImage(currentIndex > 0 ? currentIndex - 1 : imgList.length - 1);

    } else if (e.key === "ArrowRight" || e.key === "d" || e.key === "D") {

      if (imgList.length > 1) showImage(currentIndex < imgList.length - 1 ? currentIndex + 1 : 0);

    } else if (e.key === "+" || e.key === "=") setScale(scale * 1.25);

    else if (e.key === "-" || e.key === "_") setScale(scale / 1.25);

    else if (e.key === "0") { scale = 1; panX = 0; panY = 0; update(); }

    else if (e.key === "f" || e.key === "F") toggleFullscreen();

  };

  document.addEventListener("keydown", onKey);

  const toggleFullscreen = () => {

    if (!document.fullscreenElement) {

      viewer.requestFullscreen?.().then(() => {

        fsBtn.innerHTML = icon("compress");

        fsBtn.title = "Exit full screen (F)";

      }).catch(() => {});

    } else {

      document.exitFullscreen?.().then(() => {

        fsBtn.innerHTML = icon("expand");

        fsBtn.title = "Full screen (F)";

      }).catch(() => {});

    }

  };

  document.addEventListener("fullscreenchange", () => {

    if (!document.fullscreenElement) {

      fsBtn.innerHTML = icon("expand");

      fsBtn.title = "Full screen (F)";

    }

  });

  // Buttons

  $("[data-act='zoom-in']", viewer).onclick = (e) => { e.stopPropagation(); setScale(scale * 1.25); };

  $("[data-act='zoom-out']", viewer).onclick = (e) => { e.stopPropagation(); setScale(scale / 1.25); };

  $("[data-act='reset']", viewer).onclick = (e) => { e.stopPropagation(); scale = 1; panX = 0; panY = 0; update(); };

  $("[data-act='fullscreen']", viewer).onclick = (e) => { e.stopPropagation(); toggleFullscreen(); };

  $("[data-act='close']", viewer).onclick = (e) => { e.stopPropagation(); close(); };

  $("[data-act='prev']", viewer)?.addEventListener("click", (e) => {

    e.stopPropagation();

    showImage(currentIndex > 0 ? currentIndex - 1 : imgList.length - 1);

  });

  $("[data-act='next']", viewer)?.addEventListener("click", (e) => {

    e.stopPropagation();

    showImage(currentIndex < imgList.length - 1 ? currentIndex + 1 : 0);

  });

  $$(".filmstrip-thumb", viewer).forEach((thumb) => {

    thumb.addEventListener("click", (e) => {

      e.stopPropagation();

      showImage(+thumb.dataset.idx);

    });

  });

  // Wheel zoom

  stage.addEventListener("wheel", (e) => {

    e.preventDefault();

    const rect = stage.getBoundingClientRect();

    const cx = e.clientX - (rect.left + rect.width / 2);

    const cy = e.clientY - (rect.top + rect.height / 2);

    const factor = e.deltaY < 0 ? 1.18 : 0.85;

    setScale(scale * factor, cx, cy);

  }, { passive: false });

  // Pan / Drag

  stage.addEventListener("mousedown", (e) => {

    if (e.target.closest(".image-viewer-toolbar, .image-viewer-arrow, .image-viewer-filmstrip")) return;

    isDragging = true;

    hasDragged = false;

    dragStartX = e.clientX - panX;

    dragStartY = e.clientY - panY;

    stage.style.cursor = "grabbing";

  });

  window.addEventListener("mousemove", (e) => {

    if (!isDragging) return;

    const dx = e.clientX - (dragStartX + panX);

    const dy = e.clientY - (dragStartY + panY);

    if (Math.abs(dx) > 3 || Math.abs(dy) > 3) hasDragged = true;

    panX = e.clientX - dragStartX;

    panY = e.clientY - dragStartY;

    update();

  });

  window.addEventListener("mouseup", () => {

    if (!isDragging) return;

    isDragging = false;

    stage.style.cursor = scale > 1 ? "grab" : "default";

  });

  // Double click toggles zoom

  stage.addEventListener("dblclick", (e) => {

    if (e.target.closest(".image-viewer-arrow, .image-viewer-toolbar")) return;

    if (scale > 1.2) {

      scale = 1;

      panX = 0;

      panY = 0;

      update();

    } else {

      const rect = stage.getBoundingClientRect();

      const cx = e.clientX - (rect.left + rect.width / 2);

      const cy = e.clientY - (rect.top + rect.height / 2);

      setScale(2.5, cx, cy);

    }

  });

  // Clicking backdrop closes if not dragging

  stage.addEventListener("click", (e) => {

    if (!hasDragged && e.target === stage) {

      close();

    }

  });

}

// ================================================================== OVERVIEW

PAGES.overview = async (el) => {

  const draw = async () => {

    const o = await refreshChrome() || await api("/api/insights/overview");

    const t = o.today;

    const running = o.cameras.filter((c) => c.running).length;

    const problems = o.cameras.filter((c) => c.exited || (c.due && !c.running));

    const hours = o.hourly.map((h, i) => ({ i, ...h })).filter((h) => h.i >= 6 && h.i <= 23);

    const setup = [];

    if (!o.cameras.length) setup.push(["camera", "Add your first camera", "Find cameras on this network and connect them.", "#/cameras?add=1"]);

    if (!o.sync.enabled) setup.push(["cloud", "Connect Stock2Track", "Send counts and insights to Stock2Track.", "#/settings"]);

    if (!o.password_set && !HOSTED) setup.push(["lock", "Protect this console", "Set a password so only staff can see faces and settings.", "#/settings?tab=security"]);

    el.innerHTML = `

      ${setup.length ? `<div class="card" style="margin-bottom:16px"><div class="card-head"><h2>Finish setting up</h2><span class="sub">${setup.length} step${setup.length > 1 ? "s" : ""} left</span></div>

        <div class="list" style="margin-top:8px">${setup.map(([ic, t1, t2, href]) => `

          <a class="list-row" href="${href}" style="text-decoration:none;color:inherit">

            <span class="setup-ico tone-brand">${icon(ic)}</span>

            <div class="grow"><div class="t">${t1}</div><div class="s">${t2}</div></div>${icon("chevron")}</a>`).join("")}</div></div>` : ""}

      ${problems.length ? `<div class="callout bad" style="margin-bottom:16px">${icon("alert")}<div><b>${problems.length} camera${problems.length > 1 ? "s need" : " needs"} attention:</b> ${problems.map((c) => esc(c.label)).join(", ")} — ${problems.some((c) => c.exited) ? "stopped unexpectedly" : "should be running by schedule"}. <a href="#/cameras">Open cameras</a></div></div>` : ""}

      <div class="grid kpis">

        ${kpi("in", "brand", "People in today", num(t.in), `${num(t.out)} out · ~${num(t.inside)} inside now`)}

        ${kpi("face", "info", "Unique faces today", num(t.unique_faces), `${num(t.visitors)} visitors · ${num(t.staff)} staff`)}

        ${kpi("box", "warn", "Items counted today", num(t.items), `${num(t.item_types)} item type${t.item_types === 1 ? "" : "s"}`)}

        ${kpi("camera", problems.length ? "bad" : running ? "ok" : "warn", "Cameras running", `${running}<span class="muted" style="font-size:18px"> / ${o.cameras.length}</span>`,

          !o.cameras.length ? "none added yet" : problems.length ? `${problems.length} need attention`

          : running === o.cameras.length ? "all running" : running ? `${o.cameras.length - running} idle` : "none started yet")}

        ${kpi("cloud", o.sync.running ? "ok" : "bad", "Stock2Track sync", o.sync.running ? "Live" : (o.sync.enabled ? "Stopped" : "Off"), o.sync.running ? `${num(o.sync.queued)} waiting · last ${ago(o.sync.last)}` : "not sending")}

      </div>

      <div class="grid two" style="margin-top:16px">

        <div class="card"><div class="card-head"><h2>Footfall today</h2><span class="sub">by hour</span>

          <div class="right legend"><span><i style="background:var(--series-in)"></i>In</span><span><i style="background:var(--series-out)"></i>Out</span></div></div>

          <div class="card-body">${barChart({ labels: hours.map((h) => `${h.i}`), series: [

            { name: "In", cls: "bar-in", values: hours.map((h) => h.in) },

            { name: "Out", cls: "bar-out", values: hours.map((h) => h.out) }], height: 230 })}</div></div>

        <div class="card"><div class="card-head"><h2>Cameras</h2><a class="right small" href="#/cameras">Manage</a></div>

          <div class="list" style="margin-top:8px">${o.cameras.length ? o.cameras.map((c) => `

            <div class="list-row"><span class="status-dot ${c.running ? "ok" : c.exited ? "bad" : ""}"></span>

              <div class="grow"><div class="t">${esc(c.label)}</div><div class="s">${ROLES[c.role]?.name || c.role} · ${esc(c.schedule)}</div></div>

              <span class="badge ${c.running ? "ok" : c.exited ? "bad" : ""}">${c.running ? "Running" : c.exited ? "Stopped" : "Idle"}</span></div>`).join("")

            : `<div class="list-row muted">No cameras yet.</div>`}</div></div>

      </div>

      <div class="grid two" style="margin-top:16px">

        <div class="card"><div class="card-head"><h2>Last 7 days</h2><span class="sub">customers in / out</span></div>

          <div class="card-body">${barChart({ labels: o.week.map((d) => dayLabel(d.date).split(",")[0]), series: [

            { name: "In", cls: "bar-in", values: o.week.map((d) => d.in) },

            { name: "Out", cls: "bar-out", values: o.week.map((d) => d.out) }], height: 200 })}</div></div>

        <div class="card"><div class="card-head"><h2>Activity</h2><a class="right small" href="#/activity">All</a></div>

          <div class="list" style="margin-top:8px">${o.activity.length ? o.activity.map((a) => `

            <div class="list-row"><div class="grow"><div>${esc(a.text)}</div><div class="s">${ago(a.ts)}</div></div></div>`).join("")

            : `<div class="list-row muted">Nothing yet. Starts, stops and schedule changes appear here.</div>`}</div></div>

      </div>`;

  };

  await draw();

  return every(15000, draw);

};

function kpi(ic, tone, label, value, meta) {

  return `<div class="card kpi"><div class="label"><span class="dot tone-${tone}">${icon(ic)}</span>${label}</div>

    <div class="value">${value}</div><div class="meta">${meta}</div></div>`;

}

// ================================================================== LIVE

PAGES.live = async (el) => {

  const { cameras } = await api("/api/cameras");

  if (!cameras.length) {

    el.innerHTML = `<div class="card">${emptyState("video", "No cameras yet", "Add a camera and its live picture will appear here.",

      `<a class="btn primary" href="#/cameras?add=1">${icon("plus")}Add camera</a>`)}</div>`;

    return;

  }

  el.innerHTML = `<div class="grid cams">${cameras.map((c) => cameraTile(c)).join("")}</div>`;

  bindCameraTiles(el, cameras);

  const stop = every(8000, async () => {

    const fresh = (await api("/api/cameras")).cameras;

    fresh.forEach((c) => updateTileStatus(el, c));

  });

  return () => { stop(); $$("img[data-live]", el).forEach((img) => { img.src = ""; }); };

};

function cameraTile(c) {

  const s = c.service || {};

  return `<div class="card tile" data-slot="${esc(c.slot)}">

    <div class="feed">

      <img data-live="${esc(c.slot)}" alt="">

      <div class="overlay" data-overlay>${icon("video")}<br>Connecting…</div>

      <div class="corner"><span class="badge glass" data-state>${s.running ? "● Live" : "Idle"}</span></div>

      <div class="corner-r"><button class="btn sm icon-only glass" data-expand title="Full screen">${icon("expand")}</button></div>

    </div>

    <div class="info" style="padding:14px 16px">

      <div class="row"><div class="grow" style="min-width:0"><div class="t">${esc(c.label)}</div>

        <div class="s">${esc(c.resolved_ip || c.host || c.mac || "—")} · ${esc(describeSchedule(c.schedule))}</div></div>${roleBadge(c.role)}</div>

      <div class="row" style="margin-top:10px">

        <button class="btn sm ${s.running ? "" : "primary"}" data-toggle>${s.running ? icon("stop") + "Stop" : icon("play") + "Start"}</button>

        <button class="btn sm ghost" data-edit>${icon("settings")}Settings</button>

        <span class="right small muted" data-since>${s.running ? "since " + clock(s.since) : s.exited ? "stopped unexpectedly" : ""}</span>

      </div>

    </div></div>`;

}

function bindCameraTiles(root, cameras) {

  cameras.forEach((c) => {

    const tile = $(`[data-slot="${CSS.escape(c.slot)}"]`, root);

    const img = $("img[data-live]", tile);

    const overlay = $("[data-overlay]", tile);

    img.onload = () => { overlay.hidden = true; };

    img.onerror = () => {

      overlay.hidden = false;

      overlay.innerHTML = `${icon("wifi")}<br>No picture from this camera.<br><span class="small">${(c.service || {}).exited ? "Its service stopped — open Settings for the log." : "Start it, or check its address and password."}</span>`;

    };

    feed(img, c.slot);

    $("[data-toggle]", tile).onclick = async (e) => {

      const running = (c.service || {}).running;

      busy(e.currentTarget, true, running ? "Stopping" : "Starting");

      try {

        const r = await api(`/api/cameras/${running ? "stop" : "start"}`, { slot: c.slot });

        if (!running && r.started === false) toast(r.error || "it did not start", "bad");

        else toast(`${c.label} ${running ? "stopped" : "started"}`);

      } catch (err) { toast(err.message, "bad"); }

      route();

    };

    $("[data-edit]", tile).onclick = () => editCamera(c);

    $("[data-expand]", tile).onclick = () => {

      const d = openDrawer({ title: esc(c.label), sub: esc(ROLES[c.role]?.name || ""), body: `<div class="feed" style="border-radius:12px"><img data-full></div>` });

      d.el.style.width = "min(1200px, 100vw)";

      feed($("img[data-full]", d.el), c.slot);

    };

  });

}

// A camera's moving picture. At the site: the console's MJPEG stream. Hosted,

// a stream cannot pass through the relay's request queue, so the picture is a

// still refreshed every couple of seconds -- until the image leaves the page.

function feed(img, slot) {

  const q = `slot=${encodeURIComponent(slot)}`;

  if (!HOSTED) { img.src = `/live?${q}&t=${Date.now()}`; return; }

  let started = false;

  const next = () => {

    if (started && !img.isConnected) return;

    started = true;

    img.src = url(`/snapshot?${q}&t=${Date.now()}`);

  };

  img.addEventListener("load", () => setTimeout(next, 2000));

  img.addEventListener("error", () => setTimeout(next, 6000));

  next();

}

function updateTileStatus(root, c) {

  const tile = $(`[data-slot="${CSS.escape(c.slot)}"]`, root);

  if (!tile) return;

  const s = c.service || {};

  $("[data-state]", tile).textContent = s.running ? "● Live" : "Idle";

  $("[data-since]", tile).textContent = s.running ? "since " + clock(s.since) : s.exited ? "stopped unexpectedly" : "";

}

// ================================================================== CAMERAS

PAGES.cameras = async (el) => {

  const draw = async () => {

    const { cameras } = await api("/api/cameras");

    el.innerHTML = `

      <div class="page-head"><div><p class="lead">Every camera on this site: what it does, when it runs, and whether it is healthy.

        Cameras are found on the network by their MAC address, so a new IP from the router is followed automatically.</p></div>

        <div class="actions"><button class="btn primary" id="addCam">${icon("plus")}Add camera</button></div></div>

      ${cameras.length ? `<div class="card"><div class="table-wrap"><table class="table">

        <thead><tr><th>Camera</th><th>Purpose</th><th>Address</th><th>Schedule</th><th>Stock2Track</th><th>Status</th><th></th></tr></thead>

        <tbody>${cameras.map((c) => {

          const s = c.service || {};

          return `<tr data-slot="${esc(c.slot)}">

            <td><div class="cell-main"><img class="thumb" data-snap="${esc(c.slot)}" alt=""><div><div class="t">${esc(c.label)}</div><div class="s mono">${esc(c.slot)}</div></div></div></td>

            <td>${roleBadge(c.role)}</td>

            <td><div>${esc(c.resolved_ip || c.host || "not found")}</div><div class="s muted mono small">${esc(c.mac || "fixed address")}</div></td>

            <td>${esc(describeSchedule(c.schedule))}</td>

            <td>${c.s2t_camera_id ? `<span class="badge brand">${esc(c.s2t_camera_id)}</span>` : `<span class="muted small">not linked</span>`}</td>

            <td>${!c.enabled ? `<span class="badge">Disabled</span>` : s.running ? `<span class="badge ok"><span class="pulse"></span>Running</span>` : s.exited ? `<span class="badge bad">Stopped</span>` : `<span class="badge">Idle</span>`}</td>

            <td class="num"><div class="row" style="justify-content:flex-end">

              <button class="btn sm" data-toggle>${s.running ? icon("stop") + "Stop" : icon("play") + "Start"}</button>

              <button class="btn sm ghost icon-only" data-edit title="Settings">${icon("settings")}</button></div></td></tr>`;

        }).join("")}</tbody></table></div></div>`

        : `<div class="card">${emptyState("camera", "No cameras yet", "Find the cameras on this network, sign in to one, mark its counting line and choose when it runs.",

            `<button class="btn primary" id="addCam2">${icon("search")}Find cameras</button>`)}</div>`}`;

    $("#addCam")?.addEventListener("click", () => addCameraWizard(draw));

    $("#addCam2")?.addEventListener("click", () => addCameraWizard(draw));

    cameras.forEach((c) => {

      const row = $(`tr[data-slot="${CSS.escape(c.slot)}"]`, el);

      if (!row) return;

      const thumb = $("img[data-snap]", row);

      thumb.onerror = () => { thumb.style.visibility = "hidden"; };

      if ((c.service || {}).running) thumb.src = url(`/snapshot?slot=${encodeURIComponent(c.slot)}&t=${Date.now()}`);

      else thumb.style.visibility = "hidden";

      $("[data-toggle]", row).onclick = async (e) => {

        const running = (c.service || {}).running;

        busy(e.currentTarget, true);

        try {

          const r = await api(`/api/cameras/${running ? "stop" : "start"}`, { slot: c.slot });

          if (!running && r.started === false) toast(r.error || "it did not start", "bad");

        } catch (err) { toast(err.message, "bad"); }

        draw();

      };

      $("[data-edit]", row).onclick = () => editCamera(c, draw);

    });

  };

  await draw();

  if (location.hash.includes("add=1")) { history.replaceState(null, "", "#/cameras"); addCameraWizard(draw); }

  return every(10000, () => { if (!$(".drawer")) draw(); });

};

// --------------------------------------------------- add-camera wizard

function addCameraWizard(onDone) {

  const st = { step: 0, found: null, conn: null, form: { role: "count", schedule: { mode: "always" }, line: null } };

  const STEPS = ["Find", "Sign in", "Purpose", "Line", "Hours"];

  const d = openDrawer({ title: "Add a camera", sub: "Find it, sign in, mark the line, choose its hours" });

  const render = () => {

    const steps = `<div class="steps">${STEPS.map((s, i) => `<div class="s ${i < st.step ? "done" : i === st.step ? "on" : ""}"><i></i><span>${i + 1}. ${s}</span></div>`).join("")}</div>`;

    d.body.innerHTML = steps + `<div id="stepBody"></div>`;

    const body = $("#stepBody", d.body);

    [stepFind, stepSignIn, stepPurpose, stepLine, stepHours][st.step](body);

  };

  const nav = (back, next, nextLabel = "Continue", nextOk = true) => {

    d.foot.innerHTML = `${back ? `<button class="btn" data-back>Back</button>` : ""}<span class="right"></span>

      <button class="btn primary" data-next ${nextOk ? "" : "disabled"}>${nextLabel}</button>`;

    $("[data-back]", d.foot)?.addEventListener("click", () => { st.step--; render(); });

    $("[data-next]", d.foot).onclick = next;

  };

  // 1 -- find

  async function stepFind(body) {

    body.innerHTML = `<div class="stack">

      <p class="muted">Animesha checks every device on this network for camera video — <b>without sending any password</b> — and says which cameras will work.</p>

      <div class="row"><button class="btn primary" id="scan">${icon("search")}Scan this network</button>

        <span class="muted small" id="scanState"></span></div>

      <div id="found"></div>

      <div class="sep"></div>

      <div class="grid-form"><label class="field"><span>Or enter the camera's address</span><input type="text" id="manualHost" placeholder="192.168.0.59"></label></div>

    </div>`;

    nav(false, () => {

      const manual = $("#manualHost", body).value.trim();

      if (manual) st.found = { host: manual, mac: "", verdict: "?", onvif_port: null };

      if (!st.found) return toast("Pick a camera or enter its address", "bad");

      st.step = 1; render();

    });

    const show = (scan) => {

      const list = $("#found", body);

      $("#scanState", body).innerHTML = scan.running ? `<span class="spinner"></span> Scanning — about 30 seconds` : scan.finished ? `Last scan ${ago(scan.finished)}` : "";

      if (scan.error) list.innerHTML = `<div class="callout bad">${icon("alert")}${esc(scan.error)}</div>`;

      else if (!scan.running && scan.finished && !scan.cameras.length) list.innerHTML = `<div class="callout warn">${icon("info")}<div>No camera answered on this network. Check the camera is powered and on the same network as this PC.</div></div>`;

      else list.innerHTML = scan.cameras.map((c, i) => `

        <div class="card" style="margin-top:10px;padding:14px 16px;${c.verdict === "LOCKED" || c.verdict === "NO RTSP" ? "opacity:.75" : ""}">

          <div class="row"><div class="grow"><div class="t" style="font-weight:650">${esc(c.host)} ${c.vendor ? `<span class="muted small">· ${esc(c.vendor)}</span>` : ""}</div>

            <div class="small muted mono">${esc(c.mac || "")}${c.configured_as ? ` · already added as ${esc(c.configured_as)}` : ""}</div></div>

            ${verdictBadge(c.verdict)}

            <button class="btn sm ${["READY", "NEEDS TLS"].includes(c.verdict) ? "primary" : ""}" data-pick="${i}" ${["READY", "NEEDS TLS"].includes(c.verdict) ? "" : "disabled"}>Use this</button></div>

          ${["READY", "NEEDS TLS"].includes(c.verdict)

            ? `<div class="small muted" style="margin-top:8px">${c.verdict === "NEEDS TLS" ? "Streams over RTSP with TLS (rtsps), as CP Plus cameras ship. " : ""}Sign in next to read its stream address.</div>`

            : c.advice.length ? `<div class="small muted" style="margin-top:8px">${esc(c.advice[0])}</div>` : ""}</div>`).join("");

      $$("[data-pick]", list).forEach((b) => b.onclick = () => { st.found = scan.cameras[+b.dataset.pick]; st.step = 1; render(); });

    };

    let poll = null;

    const watch = async () => {

      const scan = await api("/api/discover");

      show(scan);

      if (scan.running) poll = setTimeout(watch, 2000);

    };

    $("#scan", body).onclick = async () => { show(await api("/api/discover", {})); clearTimeout(poll); poll = setTimeout(watch, 1500); };

    watch();

  }

  // 2 -- sign in

  function stepSignIn(body) {

    const f = st.found;

    body.innerHTML = `<div class="stack">

      <div class="row"><div class="grow"><h3>${esc(f.host)}</h3><div class="muted small mono">${esc(f.mac || "")} ${f.vendor ? "· " + esc(f.vendor) : ""}</div></div>${f.verdict !== "?" ? verdictBadge(f.verdict) : ""}</div>

      <div class="grid-form">

        <label class="field"><span>User ID</span><input type="text" id="cUser" value="${esc(st.form.username || "admin")}"><small>"admin" on most cameras</small></label>

        <label class="field"><span>Password</span><input type="password" id="cPass" value="${esc(st.form.secret || "")}" autocomplete="new-password"><small>The camera's own login</small></label>

      </div>

      <div><button class="btn primary" id="connect">${icon("login")}Connect &amp; test</button></div>

      <div id="connResult"></div></div>`;

    nav(true, () => { st.step = 2; render(); }, "Continue", !!(st.conn && st.conn.ok));

    if (st.conn) showConn(st.conn);

    $("#connect", body).onclick = async (e) => {

      const btn = e.currentTarget || e.target;

      st.form.username = $("#cUser", body).value.trim() || "admin";

      st.form.secret = $("#cPass", body).value;

      busy(e.currentTarget, true, "Connecting");

      const started = Date.now();

      const progress = () => { $("#connResult", body).innerHTML = `<div class="callout info">${icon("info")}<div>Checking the camera, reading its stream address over ONVIF and grabbing one picture… usually 10–20 seconds. <b>${Math.round((Date.now() - started) / 1000)} s</b></div></div>`; };

      progress();

      const ticking = setInterval(progress, 1000);

      // The edge PC answers within 45 s whatever the camera does; this is the

      // backstop for a slow or dropped link (the hosted console's relay).

      const giveUp = new Promise((resolve) => setTimeout(() => resolve({ ok: false,

        error: "No answer after 60 seconds. Check the edge PC is running and the camera is on, then try again." }), 60000));

      try {

        st.conn = await Promise.race([giveUp, api("/api/cameras/connect", { host: f.host, username: st.form.username, password: st.form.secret, onvif_port: f.onvif_port })]);

      } catch (err) { st.conn = { ok: false, error: err.message }; }

      clearInterval(ticking);

      busy(btn, false);

      showConn(st.conn);

      nav(true, () => { st.step = 2; render(); }, "Continue", !!st.conn.ok);

    };

    function showConn(c) {

      const box = $("#connResult", body);

      if (!c.ok) { box.innerHTML = `<div class="callout bad">${icon("alert")}<div><b>Could not connect.</b> ${esc(c.error || "")}</div></div>`; return; }

      Object.assign(st.form, { scheme: c.scheme, port: c.port, path: c.path, mac: c.mac || st.found.mac, host: c.mac ? "" : c.host });

      const dev = c.device || {};

      box.innerHTML = `<div class="callout ok">${icon("check")}<div><b>Connected.</b> ${esc([dev.manufacturer, dev.model].filter(Boolean).join(" ") || "Camera")} ${dev.serial ? `· serial ${esc(dev.serial)}` : ""}<br>

          <span class="mono small">${esc(c.scheme)}://${esc(c.host)}:${esc(c.port)}${esc(c.path)}</span></div></div>

        <img src="${c.snapshot}" style="width:100%;border-radius:12px;margin-top:12px">`;

    }

  }

  // 3 -- purpose

  function stepPurpose(body) {

    const dev = (st.conn && st.conn.device) || {};

    if (!st.form.label) st.form.label = dev.model ? `${dev.model}` : `Camera ${st.found.host.split(".").pop()}`;

    body.innerHTML = `<div class="stack">

      <div class="grid" style="grid-template-columns:repeat(3,1fr)">${Object.entries(ROLES).map(([k, r]) => `

        <button class="card" data-role="${k}" style="text-align:left;padding:16px;cursor:pointer;border-width:2px;${st.form.role === k ? "border-color:var(--brand)" : ""}">

          <span class="kpi" style="padding:0"><span class="label"><span class="dot tone-${r.tone}">${icon(r.icon)}</span></span></span>

          <div style="font-weight:650;margin:10px 0 4px">${r.name}</div><div class="small muted">${r.blurb}</div></button>`).join("")}</div>

      <div class="grid-form">

        <label class="field"><span>Name</span><input type="text" id="cLabel" value="${esc(st.form.label)}" placeholder="Front door"></label>

        <label class="field"><span>Stock2Track camera ID</span><input type="text" id="cS2t" value="${esc(st.form.s2t_camera_id || "")}" placeholder="CAM01"><small>From Stock2Track's camera registration. Blank = not synced.</small></label>

      </div></div>`;

    $$("[data-role]", body).forEach((b) => b.onclick = () => { st.form.role = b.dataset.role; save(); stepPurpose(body); });

    const save = () => { st.form.label = $("#cLabel", body).value.trim(); st.form.s2t_camera_id = $("#cS2t", body).value.trim(); };

    nav(true, () => { save(); if (!st.form.label) return toast("Give the camera a name", "bad"); st.step = st.form.role === "face" ? 4 : 3; render(); });

  }

  // 4 -- line

  function stepLine(body) {

    body.innerHTML = `<div class="stack"><p class="muted">Click two points on the picture to draw the counting line. The arrow points to the side that counts as <b>IN</b>.</p><div id="lineEd"></div></div>`;

    const editor = lineEditor($("#lineEd", body), st.conn.snapshot, st.form.line, (line) => { st.form.line = line; });

    nav(true, () => { st.form.line = editor.value(); st.step = 4; render(); });

  }

  // 5 -- hours

  function stepHours(body) {

    body.innerHTML = `<div class="stack"><p class="muted">When should this camera count? Outside its hours it is stopped automatically.</p><div id="sched"></div>

      <div class="callout info">${icon("info")}<div>The camera's password is saved on this PC only, in the console's settings, and never sent to Stock2Track.</div></div></div>`;

    const sched = scheduleEditor($("#sched", body), st.form.schedule, (s) => { st.form.schedule = s; });

    nav(true, async (e) => {

      st.form.schedule = sched.value();

      const slot = slugify(st.form.label);

      busy(e.currentTarget, true, "Saving");

      try {

        await api("/api/cameras", {

          slot, label: st.form.label, role: st.form.role, scheme: st.form.scheme, mac: st.form.mac || "",

          host: st.form.host || "", port: st.form.port, username: st.form.username, secret: st.form.secret,

          path: st.form.path, s2t_camera_id: st.form.s2t_camera_id || "", enabled: true,

          line: st.form.role === "face" ? null : st.form.line, schedule: st.form.schedule,

        });

        await api("/api/cameras/schedule", { slot, schedule: st.form.schedule });

        toast(`${st.form.label} added`);

        d.close(); onDone && onDone();

      } catch (err) { busy(e.currentTarget, false); toast(err.message, "bad"); }

    }, "Save camera");

  }

  render();

}

const slugify = (s) => (s || "camera").toLowerCase().replace(/[^a-z0-9]+/g, "-").replace(/^-|-$/g, "").slice(0, 32) || "camera";

function verdictBadge(v) {

  const map = { READY: ["ok", "Ready"], "NEEDS TLS": ["ok", "Ready · TLS"], LOCKED: ["bad", "Locked"], "NO RTSP": ["bad", "No video"] };

  const [cls, text] = map[v] || ["", v];

  return `<span class="badge ${cls}">${text}</span>`;

}

// --------------------------------------------------- line editor

function lineEditor(container, imageSrc, initial, onChange) {

  let line = initial ? JSON.parse(JSON.stringify(initial)) : null;

  let pending = null;

  container.innerHTML = `

    <div class="line-editor"><img alt=""><svg></svg>

      <div class="hint"><span class="badge glass" data-hint>Click the first point</span></div></div>

    <div class="row wrap" style="margin-top:12px">

      <button class="btn sm" data-preset="v">Vertical line</button>

      <button class="btn sm" data-preset="h">Horizontal line</button>

      <button class="btn sm" data-flip>${icon("refresh")}Swap IN / OUT</button>

      <button class="btn sm ghost danger" data-clear>${icon("trash")}Clear</button>

      <span class="right small muted" data-readout></span></div>`;

  const img = $("img", container), svg = $("svg", container), hint = $("[data-hint]", container);

  img.src = imageSrc;

  const size = () => ({ w: img.naturalWidth || 1280, h: img.naturalHeight || 720 });

  const draw = () => {

    const { w, h } = size();

    svg.setAttribute("viewBox", `0 0 ${w} ${h}`);

    let s = "";

    const stroke = Math.max(3, w / 250);

    if (line) {

      const [x1, y1] = [line.p1[0] * w, line.p1[1] * h], [x2, y2] = [line.p2[0] * w, line.p2[1] * h];

      // Same normal as crossing.CountingLine: (dy, -dx), negated when flipped.

      let nx = (y2 - y1), ny = -(x2 - x1);

      const len = Math.hypot(nx, ny) || 1; nx /= len; ny /= len;

      if (line.flip) { nx = -nx; ny = -ny; }

      const mx = (x1 + x2) / 2, my = (y1 + y2) / 2, arrow = Math.min(w, h) * 0.12;

      const ax = mx + nx * arrow, ay = my + ny * arrow;

      s += `<line x1="${x1}" y1="${y1}" x2="${x2}" y2="${y2}" stroke="#fbbf24" stroke-width="${stroke}" stroke-linecap="round"/>`;

      s += `<circle cx="${x1}" cy="${y1}" r="${stroke * 2.2}" fill="#fbbf24"/><circle cx="${x2}" cy="${y2}" r="${stroke * 2.2}" fill="#fbbf24"/>`;

      s += `<line x1="${mx}" y1="${my}" x2="${ax}" y2="${ay}" stroke="#22c55e" stroke-width="${stroke}" marker-end="url(#ah)"/>`;

      s += `<defs><marker id="ah" markerWidth="4" markerHeight="4" refX="2" refY="2" orient="auto"><path d="M0,0 L4,2 L0,4 z" fill="#22c55e"/></marker></defs>`;

      // A dark outline under the letters keeps IN / OUT legible on any picture.

      const label = (x, yy, text, fill) => `<text x="${x}" y="${yy}" fill="${fill}" stroke="#0b1020" stroke-width="${stroke * 1.6}" paint-order="stroke" font-size="${stroke * 10}" font-weight="800" text-anchor="middle" dominant-baseline="middle" font-family="Segoe UI, sans-serif">${text}</text>`;

      s += label(ax + nx * stroke * 8, ay + ny * stroke * 8, "IN", "#4ade80");

      s += label(mx - nx * stroke * 11, my - ny * stroke * 11, "OUT", "#7dd3fc");

    }

    if (pending) s += `<circle cx="${pending[0] * w}" cy="${pending[1] * h}" r="${stroke * 2.4}" fill="#fbbf24"/>`;

    svg.innerHTML = s;

    hint.textContent = pending ? "Click the second point" : line ? "Line set — click to redraw" : "Click the first point";

    $("[data-readout]", container).textContent = line ? `(${line.p1.map((v) => v.toFixed(2))}) → (${line.p2.map((v) => v.toFixed(2))})` : "No line yet";

    onChange && onChange(line);

  };

  img.onload = draw;

  // On the frame, not the SVG: an <svg> with nothing drawn yet does not

  // reliably receive clicks on its empty area, which is exactly the first click.

  const frame = $(".line-editor", container);

  frame.addEventListener("click", (e) => {

    if (e.target.closest(".hint")) return;

    const r = img.getBoundingClientRect();

    const p = [clamp((e.clientX - r.left) / r.width, 0, 1), clamp((e.clientY - r.top) / r.height, 0, 1)].map((v) => +v.toFixed(4));

    if (!pending) { pending = p; line = null; }

    else { if (p[0] !== pending[0] || p[1] !== pending[1]) line = { p1: pending, p2: p, flip: false }; pending = null; }

    draw();

  });

  $("[data-preset=v]", container).onclick = () => { line = { p1: [0.5, 0.05], p2: [0.5, 0.95], flip: false }; pending = null; draw(); };

  $("[data-preset=h]", container).onclick = () => { line = { p1: [0.05, 0.5], p2: [0.95, 0.5], flip: true }; pending = null; draw(); };

  $("[data-flip]", container).onclick = () => { if (line) { line.flip = !line.flip; draw(); } };

  $("[data-clear]", container).onclick = () => { line = null; pending = null; draw(); };

  draw();

  return { value: () => line };

}

// --------------------------------------------------- schedule editor

function scheduleEditor(container, initial, onChange) {

  let s = JSON.parse(JSON.stringify(initial || { mode: "always" }));

  if (s.mode === "hours") s.days = s.days || [0, 1, 2, 3, 4, 5, 6];

  const draw = () => {

    container.innerHTML = `

      <div class="segmented">${[["always", "24 hours"], ["hours", "Set hours"], ["manual", "Manual"]].map(([m, l]) =>

        `<button data-mode="${m}" class="${s.mode === m ? "on" : ""}">${l}</button>`).join("")}</div>

      <div style="margin-top:14px">${s.mode === "hours" ? `

        <div class="grid-form" style="max-width:420px">

          <label class="field"><span>From</span><input type="time" data-start value="${s.start || "09:00"}"></label>

          <label class="field"><span>To</span><input type="time" data-end value="${s.end || "21:00"}"></label></div>

        <div class="field" style="margin-top:14px"><span>Days</span><div class="chips">${DAYS.map((d, i) =>

          `<button class="chip-toggle ${(s.days || []).includes(i) ? "on" : ""}" data-day="${i}">${d}</button>`).join("")}</div>

          <small>An end time before the start runs overnight (e.g. 18:00 to 02:00).</small></div>`

        : s.mode === "always" ? `<p class="muted small">Runs all day, every day, and is restarted automatically if it stops.</p>`

        : `<p class="muted small">Runs only when started by hand from the console.</p>`}</div>`;

    $$("[data-mode]", container).forEach((b) => b.onclick = () => {

      s = b.dataset.mode === "hours" ? { mode: "hours", start: s.start || "09:00", end: s.end || "21:00", days: s.days || [0, 1, 2, 3, 4, 5, 6] } : { mode: b.dataset.mode };

      draw(); onChange && onChange(s);

    });

    $("[data-start]", container)?.addEventListener("change", (e) => { s.start = e.target.value; onChange && onChange(s); });

    $("[data-end]", container)?.addEventListener("change", (e) => { s.end = e.target.value; onChange && onChange(s); });

    $$("[data-day]", container).forEach((b) => b.onclick = () => {

      const d = +b.dataset.day;

      s.days = s.days.includes(d) ? s.days.filter((x) => x !== d) : [...s.days, d].sort();

      draw(); onChange && onChange(s);

    });

  };

  draw();

  return { value: () => s };

}

// --------------------------------------------------- camera settings drawer

function editCamera(c, onDone) {

  const d = openDrawer({ title: esc(c.label), sub: `${esc(ROLES[c.role]?.name || c.role)} · <span class="mono">${esc(c.slot)}</span>` });

  const tabs = c.role === "face" ? ["General", "Hours", "Log"] : ["General", "Line", "Hours", "Log"];

  let tab = "General";

  const render = () => {

    d.body.innerHTML = `<div class="tabs">${tabs.map((t) => `<button class="${t === tab ? "on" : ""}" data-tab="${t}">${t}</button>`).join("")}</div><div id="tabBody"></div>`;

    $$("[data-tab]", d.body).forEach((b) => b.onclick = () => { tab = b.dataset.tab; render(); });

    const body = $("#tabBody", d.body);

    ({ General: general, Line: lineTab, Hours: hoursTab, Log: logTab })[tab](body);

  };

  const done = () => { onDone ? onDone() : route(); };

  function general(body) {

    body.innerHTML = `<div class="stack">

      <div class="grid-form">

        <label class="field"><span>Name</span><input type="text" id="eLabel" value="${esc(c.label)}"></label>

        <label class="field"><span>Purpose</span><select id="eRole">${Object.entries(ROLES).map(([k, r]) => `<option value="${k}" ${c.role === k ? "selected" : ""}>${r.name}</option>`).join("")}</select></label>

        <label class="field"><span>MAC address</span><input type="text" id="eMac" value="${esc(c.mac || "")}" placeholder="5c:35:48:fb:40:a0"><small>Preferred — the address is found from it</small></label>

        <label class="field"><span>Fixed IP (optional)</span><input type="text" id="eHost" value="${esc(c.host || "")}" placeholder="found from the MAC"></label>

        <label class="field"><span>Scheme</span><select id="eScheme">${["rtsps", "rtsp", "http"].map((s) => `<option ${c.scheme === s ? "selected" : ""}>${s}</option>`).join("")}</select></label>

        <label class="field"><span>Port</span><input type="number" id="ePort" value="${esc(c.port)}"></label>

        <label class="field"><span>User ID</span><input type="text" id="eUser" value="${esc(c.username || "admin")}"></label>

        <label class="field"><span>Password</span><input type="password" id="eSecret" value="${esc(c.secret || "")}" placeholder="not set" autocomplete="new-password"></label>

      </div>

      <label class="field"><span>Stream path</span><input type="text" id="ePath" class="mono" value="${esc(c.path)}"><small>{subtype} is replaced by 0 for counting and 1 for the preview</small></label>

      <div class="grid-form">

        <label class="field"><span>Stock2Track camera ID</span><input type="text" id="eS2t" value="${esc(c.s2t_camera_id || "")}" placeholder="CAM01"></label>

      </div>

      <label class="switch"><input type="checkbox" id="eEnabled" ${c.enabled ? "checked" : ""}><span>Enabled</span></label>

      ${c.role === "face" ? `<label class="switch"><input type="checkbox" id="eReid" ${c.body_reid ? "checked" : ""}><span>Reduce duplicate visitors (body re-identification)</span></label>` : ""}

    </div>`;

    d.foot.innerHTML = `<button class="btn danger" data-del>${icon("trash")}Delete</button><span class="right"></span>

      <button class="btn" data-test>Test connection</button><button class="btn primary" data-save>Save changes</button>`;

    $("[data-save]", d.foot).onclick = async (e) => {

      const lineVal = editor.value();

      if (!lineVal) {

        toast("Please draw a line or select a preset before saving", "warn");

        return;

      }

      busy(e.currentTarget, true, "Saving");

      try {

        await api("/api/cameras", {

          editing: c.slot, slot: c.slot, label: $("#eLabel").value.trim(), role: $("#eRole").value,

          mac: $("#eMac").value.trim(), host: $("#eHost").value.trim(), scheme: $("#eScheme").value,

          port: +$("#ePort").value || 554, username: $("#eUser").value.trim(), secret: $("#eSecret").value,

          path: $("#ePath").value.trim(), s2t_camera_id: $("#eS2t").value.trim(), enabled: $("#eEnabled").checked,

          body_reid: $("#eReid") ? $("#eReid").checked : c.body_reid,

        });

        toast("Camera saved"); d.close(); done();

      } catch (err) { busy(e.currentTarget, false); toast(err.message, "bad"); }

    };

    $("[data-test]", d.foot).onclick = async (e) => {

      busy(e.currentTarget, true, "Testing");

      try {

        const r = await api("/api/cameras/test", { slot: c.slot, mac: $("#eMac").value.trim(), host: $("#eHost").value.trim(),

          scheme: $("#eScheme").value, port: +$("#ePort").value, username: $("#eUser").value.trim(), secret: $("#eSecret").value, path: $("#ePath").value.trim() });

        toast(r.ok ? `Connected: ${r.width}×${r.height} picture in ${r.took_ms} ms` : (r.error || "no picture"), r.ok ? "ok" : "bad");

      } catch (err) { toast(err.message, "bad"); }

      busy(e.currentTarget, false);

    };

    $("[data-del]", d.foot).onclick = async () => {

      if (!confirm(`Delete ${c.label}? Its counts so far are kept.`)) return;

      await api("/api/cameras/stop", { slot: c.slot }).catch(() => {});

      await api("/api/cameras/delete", { slot: c.slot });

      toast("Camera deleted"); d.close(); done();

    };

  }

  function lineTab(body) {

    body.innerHTML = `<div class="stack"><p class="muted">Draw where people (or items) cross. The arrow points to the side that counts as <b>IN</b>. Saving restarts the camera so the new line takes effect.</p>

      <div id="lineEd"><div class="skeleton" style="aspect-ratio:16/9"></div></div></div>`;

    const src = url(`/snapshot?slot=${encodeURIComponent(c.slot)}&raw=1&t=${Date.now()}`);

    const probe = new Image();

    probe.onload = () => mount(src);

    probe.onerror = () => { $("#lineEd", body).innerHTML = `<div class="callout warn">${icon("info")}<div>No picture from the camera right now. Start it (or fix its sign-in) to draw the line on a live frame.</div></div>`; };

    probe.src = src;

    let editor = null;

    const updateFoot = (l) => {

      const footSpan = $("[data-foot-info]", d.foot);

      if (footSpan) {

        footSpan.textContent = l ? "A drawn line is in use." : "Line cleared — click two points or pick a preset.";

      }

    };

    const mount = (s) => { editor = lineEditor($("#lineEd", body), s, c.line, updateFoot); };

    d.foot.innerHTML = `<span class="muted small" data-foot-info>${c.line ? "A drawn line is in use." : `Using the preset: ${esc(c.counting_line)}`}</span><span class="right"></span><button class="btn primary" data-save>Save line</button>`;

    $("[data-save]", d.foot).onclick = async (e) => {

      if (!editor) return;

      const lineVal = editor.value();

      if (!lineVal) {

        toast("Please draw a line or select a preset before saving", "warn");

        return;

      }

      busy(e.currentTarget, true, "Saving");

      try {

        const r = await api("/api/cameras/line", { slot: c.slot, line: lineVal });

        c.line = r.camera.line;

        toast("Line saved");

        updateFoot(c.line);

      }

      catch (err) { toast(err.message, "bad"); }

      busy(e.currentTarget, false);

    };

  }

  function hoursTab(body) {

    body.innerHTML = `<div id="sched"></div>`;

    const ed = scheduleEditor($("#sched", body), c.schedule, null);

    d.foot.innerHTML = `<span class="right"></span><button class="btn primary" data-save>Save hours</button>`;

    $("[data-save]", d.foot).onclick = async (e) => {

      const lineVal = editor.value();

      if (!lineVal) {

        toast("Please draw a line or select a preset before saving", "warn");

        return;

      }

      busy(e.currentTarget, true, "Saving");

      try { const r = await api("/api/cameras/schedule", { slot: c.slot, schedule: ed.value() }); c.schedule = r.camera.schedule; toast(`Hours: ${describeSchedule(c.schedule)}`); }

      catch (err) { toast(err.message, "bad"); }

      busy(e.currentTarget, false);

    };

  }

  async function logTab(body) {

    const { tail } = await api(`/api/log?slot=${encodeURIComponent(c.slot)}&lines=80`);

    body.innerHTML = `<pre class="log">${esc(tail || "No log yet — the camera has not been started.")}</pre>`;

    d.foot.innerHTML = `<span class="right"></span><button class="btn" data-r>${icon("refresh")}Refresh</button>`;

    $("[data-r]", d.foot).onclick = () => logTab(body);

  }

  render();

}

// ================================================================== PEOPLE

PAGES.people = async (el) => {

  let tab = new URLSearchParams(location.hash.split("?")[1]).get("tab") || "faces";

  let days = 1, kind = "all";

  const draw = async () => {

    el.innerHTML = `<div class="tabs">${[["faces", "Unique faces"], ["footfall", "Footfall"], ["staff", "Enrolled staff"]].map(([k, l]) =>

      `<button class="${tab === k ? "on" : ""}" data-tab="${k}">${l}</button>`).join("")}</div><div id="peopleBody"></div>`;

    $$("[data-tab]", el).forEach((b) => b.onclick = () => { tab = b.dataset.tab; draw(); });

    const body = $("#peopleBody", el);

    if (tab === "faces") await facesTab(body);

    else if (tab === "footfall") await footfallTab(body);

    else await staffTab(body);

  };

  async function facesTab(body) {

    const { faces } = await api(`/api/insights/faces?days=${days}`);

    const shown = faces.filter((f) => kind === "all" || f.kind === kind);

    const visitors = faces.filter((f) => f.kind === "visitor").length;

    body.innerHTML = `

      <div class="row wrap" style="margin-bottom:16px">

        <div class="segmented">${[[1, "Today"], [7, "7 days"], [30, "30 days"]].map(([v, l]) => `<button data-days="${v}" class="${days === v ? "on" : ""}">${l}</button>`).join("")}</div>

        <div class="segmented">${[["all", `All ${faces.length}`], ["visitor", `Visitors ${visitors}`], ["staff", `Staff ${faces.length - visitors}`]].map(([v, l]) => `<button data-kind="${v}" class="${kind === v ? "on" : ""}">${l}</button>`).join("")}</div>

        <span class="right muted small">Each visitor is one distinct face, however often they were seen.</span></div>

      ${shown.length ? `<div class="grid tiles">${shown.map((f) => `

        <div class="card tile"><div class="pic">${f.image ? `<img src="${url(`/face?path=${encodeURIComponent(f.image)}`)}" loading="lazy" onerror="this.remove()">` : ""}<div class="ph">${icon("face")}</div>

          <div class="tl"><span class="badge ${f.kind === "staff" ? "brand" : "info"}">${f.kind === "staff" ? "Staff" : "Visitor"}</span></div></div>

          <div class="info"><div class="t">${esc(f.name)}</div>

            <div class="s">${clock(f.first_seen)} – ${clock(f.last_seen)}${days > 1 ? " · " + ago(f.last_seen) : ""}</div>

            <div class="stats"><span><b>${f.sightings}</b> sightings</span><span><b>${f.cameras.length}</b> cam</span></div></div>

          ${f.kind === "visitor" && f.event_id ? `<div class="acts"><button class="btn sm" data-name="${f.event_id}">${icon("tag")}Name as staff</button></div>` : ""}

        </div>`).join("")}</div>`

        : `<div class="card">${emptyState("face", "No faces yet", "Faces appear here once a face-recognition camera is running.")}</div>`}`;

    $$("[data-days]", body).forEach((b) => b.onclick = () => { days = +b.dataset.days; facesTab(body); });

    $$("[data-kind]", body).forEach((b) => b.onclick = () => { kind = b.dataset.kind; facesTab(body); });

    $$("[data-name]", body).forEach((b) => b.onclick = async () => {

      const name = prompt("Staff member's name (as in Stock2Track):");

      if (!name) return;

      try { await api("/api/events/name", { id: +b.dataset.name, name }); toast(`Enrolled ${name}`); facesTab(body); }

      catch (err) { toast(err.message, "bad"); }

    });

  }

  async function footfallTab(body) {

    const f = await api("/api/insights/footfall?days=14");

    const totals = f.days.reduce((a, d) => ({ in: a.in + d.in, out: a.out + d.out }), { in: 0, out: 0 });

    body.innerHTML = `

      <div class="grid kpis" style="margin-bottom:16px">

        ${kpi("in", "brand", "In, 14 days", num(totals.in), `${num(Math.round(totals.in / 14))} a day on average`)}

        ${kpi("out", "info", "Out, 14 days", num(totals.out), "staff left out")}

        ${kpi("users", "warn", "Staff crossings excluded", num(f.staff_crossings), "recognised by face")}

      </div>

      <div class="card"><div class="card-head"><h2>Daily footfall</h2>

        <div class="right legend"><span><i style="background:var(--series-in)"></i>In</span><span><i style="background:var(--series-out)"></i>Out</span>

        <button class="btn sm" id="csvFoot">${icon("download")}CSV</button></div></div>

        <div class="card-body">${barChart({ labels: f.days.map((d) => d.date.slice(8)), series: [

          { name: "In", cls: "bar-in", values: f.days.map((d) => d.in) }, { name: "Out", cls: "bar-out", values: f.days.map((d) => d.out) }] })}</div>

        <div class="table-wrap"><table class="table"><thead><tr><th>Day</th><th class="num">In</th><th class="num">Out</th><th class="num">Unique visitors</th></tr></thead>

          <tbody>${[...f.days].reverse().map((d) => `<tr><td>${dayLabel(d.date)}</td><td class="num">${num(d.in)}</td><td class="num">${num(d.out)}</td><td class="num">${d.unique == null ? `<span class="muted">—</span>` : num(d.unique)}</td></tr>`).join("")}</tbody></table></div></div>`;

    $("#csvFoot", body).onclick = () => downloadCsv("footfall.csv", [["date", "in", "out", "unique_visitors"], ...f.days.map((d) => [d.date, d.in, d.out, d.unique ?? ""])]);

  }

  async function staffTab(body) {

    const { people } = await api("/api/people");

    body.innerHTML = `<div class="row wrap" style="margin-bottom:16px;align-items:flex-start">

        <div class="callout info grow" style="margin:0">${icon("info")}<div>Enrolled staff are recognised by face, named on their crossings and <b>never counted as customers</b>. Enrol each worker with their consent, under the same name as in Stock2Track.</div></div>

        <button class="btn primary" id="enrolBtn">${icon("plus")}Enrol staff</button></div>

      ${people.length ? `<div class="grid tiles">${people.map((p) => `

        <div class="card tile"><div class="pic">${p.image ? `<img src="${esc(url(p.image))}" loading="lazy">` : `<div class="ph">${icon("face")}</div>`}</div>

          <div class="info"><div class="t">${esc(p.name)}</div><div class="s">${p.samples} photo${p.samples === 1 ? "" : "s"}</div></div>

          <div class="acts"><button class="btn sm" data-more="${esc(p.name)}">${icon("plus")}Add photos</button>

            <button class="btn sm danger" data-del="${esc(p.name)}">${icon("trash")}Remove</button></div></div>`).join("")}</div>`

        : `<div class="card">${emptyState("users", "Nobody enrolled", "Enrol a worker from photos (on a phone, take them now) or from one of this site's cameras. You can also name a visitor as staff on the Unique faces tab.",

            `<button class="btn primary" id="enrolBtn2">${icon("plus")}Enrol staff</button>`)}</div>`}`;

    const reload = () => staffTab(body);

    $("#enrolBtn", body).onclick = () => enrolDialog("", reload);

    $("#enrolBtn2", body)?.addEventListener("click", () => enrolDialog("", reload));

    $$("[data-more]", body).forEach((b) => b.onclick = () => enrolDialog(b.dataset.more, reload));

    $$("[data-del]", body).forEach((b) => b.onclick = async () => {

      if (!confirm(`Remove ${b.dataset.del}? Their photos are deleted; past counts are kept.`)) return;

      await api("/api/people/delete", { name: b.dataset.del }); toast("Removed"); staffTab(body);

    });

  }

  await draw();

};

// ------------------------------------------------------------------ enrolling staff

// Shrink a photo in the browser before it is sent: a phone photo is 3-5 MB, and

// through the hosted console every request must fit the relay's 2 MB limit. A

// face needs far less than 1280 px to be enrolled well.

function shrinkPhoto(blob, max = 1280) {

  return new Promise((resolve, reject) => {

    const img = new Image();

    const src = URL.createObjectURL(blob);

    img.onload = () => {

      const scale = Math.min(1, max / Math.max(img.naturalWidth, img.naturalHeight));

      const canvas = document.createElement("canvas");

      canvas.width = Math.round(img.naturalWidth * scale);

      canvas.height = Math.round(img.naturalHeight * scale);

      canvas.getContext("2d").drawImage(img, 0, 0, canvas.width, canvas.height);

      URL.revokeObjectURL(src);

      resolve(canvas.toDataURL("image/jpeg", 0.85));

    };

    img.onerror = () => { URL.revokeObjectURL(src); reject(new Error("this browser cannot read that picture")); };

    img.src = src;

  });

}

// Enrol a worker from photos or from one of the site's cameras. The edge PC

// finds and crops the face itself (src.enroll) and restarts the face cameras so

// they recognise the person straight away.

async function enrolDialog(name, done) {

  const { cameras } = await api("/api/cameras").catch(() => ({ cameras: [] }));

  const usable = cameras.filter((c) => c.enabled !== false);

  let source = "photos";

  const photos = [];

  const d = openDrawer({

    title: name ? `Add photos · ${esc(name)}` : "Enrol staff",

    sub: "Recognised by face, never counted as a customer",

    body: `<div class="stack">

      <label class="field"><span>Name, as in Stock2Track</span><input type="text" id="enName" value="${esc(name)}" placeholder="Ramesh Kumar" autocomplete="off"></label>

      <div class="segmented" id="enSource"><button data-src="photos" class="on">${icon("face")}Photos</button><button data-src="camera"${usable.length ? "" : " disabled"}>${icon("camera")}A camera at the site</button></div>

      <div id="enPhotos" class="stack">

        <p class="muted small">3–5 photos of the face, looking at the camera, in good light, one person per photo. On a phone you can take them now.</p>

        <div class="row"><label class="btn"><input type="file" id="enFiles" accept="image/*" multiple hidden>${icon("plus")}Add photos</label><span class="muted small" id="enCount"></span></div>

        <div class="enrol-thumbs" id="enThumbs"></div>

      </div>

      <div id="enCamera" class="stack" hidden>

        <label class="field"><span>Camera</span><select id="enCam">${usable.map((c) => `<option value="${esc(c.slot)}">${esc(c.label)}</option>`).join("")}</select></label>

        <div class="feed" style="border-radius:12px"><img id="enPreview" alt=""></div>

        <p class="muted small">Ask the person to stand 1–2 m in front of this camera, facing it, and turn their head a little. The camera pauses for about 15 seconds while 5 shots are taken, then carries on.</p>

      </div>

      <label class="switch"><input type="checkbox" id="enConsent"><span>This person agreed to be enrolled (biometric data, DPDP Act 2023)</span></label>

      <div id="enResult"></div>

    </div>`,

    foot: `<span class="muted small" id="enNote"></span><span class="right"></span><button class="btn primary" id="enGo">${icon("check")}Enrol</button>`,

  });

  const $d = (sel) => $(sel, d.el);

  const showSource = () => {

    $$("[data-src]", d.el).forEach((b) => b.classList.toggle("on", b.dataset.src === source));

    $d("#enPhotos").hidden = source !== "photos";

    $d("#enCamera").hidden = source !== "camera";

    $d("#enGo").innerHTML = `${icon("check")}${source === "camera" ? "Take 5 shots and enrol" : "Enrol"}`;

    if (source === "camera") preview();

  };

  const preview = () => {

    const old = $d("#enPreview");

    const img = document.createElement("img");

    img.id = "enPreview"; img.alt = "";

    old.replaceWith(img);

    feed(img, $d("#enCam").value);

  };

  const drawThumbs = () => {

    $d("#enThumbs").innerHTML = photos.map((p, i) => `<div class="enrol-thumb"><img src="${p}" alt=""><button class="btn sm icon-only" data-rm="${i}" title="Remove">${icon("close")}</button></div>`).join("");

    $d("#enCount").textContent = photos.length ? `${photos.length} photo${photos.length === 1 ? "" : "s"}` : "";

    $$("[data-rm]", d.el).forEach((b) => b.onclick = () => { photos.splice(+b.dataset.rm, 1); drawThumbs(); });

  };

  $$("[data-src]", d.el).forEach((b) => b.onclick = () => { source = b.dataset.src; showSource(); });

  $d("#enCam").onchange = preview;

  $d("#enFiles").onchange = async (e) => {

    for (const file of [...e.target.files]) {

      if (photos.length >= 8) { toast("At most 8 photos at a time", "bad"); break; }

      try { photos.push(await shrinkPhoto(file)); } catch (err) { toast(`${file.name}: ${err.message}`, "bad"); }

    }

    e.target.value = "";

    drawThumbs();

  };

  if (!name) setTimeout(() => $d("#enName").focus(), 50);

  $d("#enGo").onclick = async (e) => {

    const who = $d("#enName").value.trim();

    if (!who) return toast("Enter the person's name", "bad");

    if (!$d("#enConsent").checked) return toast("Tick that the person agreed to be enrolled", "bad");

    if (source === "photos" && !photos.length) return toast("Add at least one photo", "bad");

    const button = e.currentTarget;

    busy(button, true, source === "camera" ? "Taking shots" : "Enrolling");

    $d("#enResult").innerHTML = "";

    let result;

    try {

      if (source === "camera") {

        // Let go of the preview: the edge reads the camera's main stream for the shots.

        $d("#enPreview").replaceWith(Object.assign(document.createElement("div"),

          { id: "enPreview", className: "ph", innerHTML: `${icon("camera")}<br>Taking shots — keep facing the camera…` }));

        result = await api("/api/people/enrol-camera", { name: who, slot: $d("#enCam").value, shots: 5 });

      } else {

        // Batches that stay well inside the hosted relay's request limit.

        const batches = [[]];

        let size = 0;

        for (const p of photos) {

          if (size + p.length > 1400000 && batches[batches.length - 1].length) { batches.push([]); size = 0; }

          batches[batches.length - 1].push(p); size += p.length;

        }

        result = { ok: false, saved: 0, results: [], restarted: [], error: null };

        let n = 0;

        for (const batch of batches) {

          const r = await api("/api/people/enrol", { name: who, photos: batch });

          r.results.forEach((row) => { n += 1; row.source = `photo ${n}`; });

          result.saved += r.saved; result.results.push(...r.results);

          result.restarted = r.restarted.length ? r.restarted : result.restarted;

          result.error = result.error || r.error;

        }

        result.ok = result.saved > 0;

      }

    } catch (err) {

      busy(button, false);

      if (source === "camera") preview();

      $d("#enResult").innerHTML = `<div class="callout bad">${icon("alert")}<div>${esc(err.message)}</div></div>`;

      return;

    }

    busy(button, false);

    const rows = result.results.map((r) => `<div class="list-row">${r.ok && r.image ? `<img class="thumb" src="${esc(url(r.image))}" alt="">` : `<span class="thumb ph">${icon(r.ok ? "check" : "alert")}</span>`}

      <div class="grow"><div class="t">${esc(r.source)}</div><div class="s">${r.ok ? "face saved" : esc(r.reason)}</div></div>

      <span class="badge ${r.ok ? "ok" : "bad"}">${r.ok ? "Saved" : "Skipped"}</span></div>`).join("");

    $d("#enResult").innerHTML = `${result.ok

        ? `<div class="callout ok">${icon("check")}<div><b>${esc(result.name || who)}</b> is enrolled with ${result.saved} new photo${result.saved === 1 ? "" : "s"}.${result.restarted.length ? ` Restarted ${esc(result.restarted.join(", "))} so ${result.restarted.length === 1 ? "it recognises" : "they recognise"} them now.` : " Face cameras recognise them from their next start."}</div></div>`

        : `<div class="callout warn">${icon("alert")}<div>No face was saved${result.error ? `: ${esc(result.error)}` : "."} Try clearer, closer, front-facing photos.</div></div>`}

      ${rows ? `<div class="list" style="margin-top:8px">${rows}</div>` : ""}`;

    if (result.ok) {

      toast(`Enrolled ${result.name || who}`);

      photos.length = 0; drawThumbs();

      $d("#enGo").innerHTML = `${icon("check")}Done`;

      $d("#enGo").onclick = () => { d.close(); done && done(); };

    } else if (source === "camera") {

      preview();

    }

  };

  showSource();

}

function downloadCsv(name, rows) {

  const text = "﻿" + rows.map((r) => r.map((v) => `"${String(v).replace(/"/g, '""')}"`).join(",")).join("\r\n");

  const a = document.createElement("a");

  a.href = URL.createObjectURL(new Blob([text], { type: "text/csv" }));

  a.download = name; a.click(); setTimeout(() => URL.revokeObjectURL(a.href), 1000);

}

// --------------------------------------------------- enrol item tag dialog

function enrolItemDialog(initialTag = "", initialGroupId = null, onDone, initialCropUrl = null) {

  let tag = initialTag || "";

  const positions = [];

  let curPos = "Front";

  let activeImg = null;

  let activeDataUrl = null;

  let box = { x: 0.05, y: 0.05, w: 0.9, h: 0.9 };

  let isDragging = false;

  let dragStart = { x: 0, y: 0 };

  const d = openDrawer({

    title: tag ? `Add positions · ${esc(tag)}` : "Enrol item tag",

    sub: "Upload pictures, draw a square around the item, and map multiple angles to one product tag",

    body: `<div class="stack">

      <label class="field"><span>Product Tag Name (as in Stock2Track)</span>

        <input type="text" id="eiTag" value="${esc(tag)}" placeholder="e.g. Sugar 50kg, Brown Box A" autocomplete="off">

      </label>

      <div class="card-head" style="margin-top:6px">

        <h3 style="font-size:14px;margin:0;font-weight:600">Position collection (front, back, side...)</h3>

        <span class="sub" id="eiColCount">0 added</span>

      </div>

      <div id="eiCollection" class="pos-collection"></div>

      <div class="muted small" id="eiEmptyMsg">No positions added yet. Upload a photo below, draw a box around the item, and click "Add this position".</div>

      <div class="crop-workspace">

        <div class="row between wrap" style="align-items:center;gap:8px">

          <span style="font-size:13px;font-weight:600">1. Position / angle label:</span>

          <div class="pos-pills" id="eiPills">

            ${["Front", "Back", "Side", "Top / Bottom", "Other"].map((p, idx) =>

              `<button type="button" class="pos-pill-btn ${idx === 0 ? "active" : ""}" data-pos="${esc(p)}">${esc(p)}</button>`

            ).join("")}

          </div>

        </div>

        <div class="row wrap" style="margin-top:12px;gap:10px;align-items:center">

          <label class="btn sm" style="cursor:pointer">

            <input type="file" id="eiUpload" accept="image/*" hidden>

            ${icon("plus")}Upload photo for this angle

          </label>

          <span class="muted small" id="eiFileStatus">No photo chosen yet</span>

          <button type="button" class="btn sm ghost" id="eiFullBoxBtn" style="display:none">Select entire photo</button>

        </div>

        <div id="eiStageContainer" style="display:none;margin-top:12px">

          <div class="muted small" style="margin-bottom:8px">💡 <b>Click and drag</b> on the picture to draw a square around the item:</div>

          <div class="crop-stage-wrap">

            <div class="crop-stage" id="eiCropStage">

              <img id="eiStageImg" alt="">

              <div class="crop-box" id="eiCropBox">

                <span class="crop-box-label" id="eiCropBoxLabel">Front</span>

              </div>

            </div>

            <div class="crop-preview-pane">

              <span class="small muted">Cropped Item</span>

              <canvas class="crop-preview-canvas" id="eiCropCanvas" width="110" height="110"></canvas>

              <button type="button" class="btn sm primary" id="eiAddPosBtn" style="margin-top:8px">

                ${icon("check")}Add this position

              </button>

            </div>

          </div>

        </div>

      </div>

    </div>`,

    foot: `<span class="muted small" id="eiFootNote">Add at least one position to enrol</span><span class="right"></span><button class="btn primary" id="eiSaveBtn" disabled>${icon("check")}Save item tag</button>`

  });

  const $d = (sel) => $(sel, d.el);

  const tagInput = $d("#eiTag");

  const stageContainer = $d("#eiStageContainer");

  const stage = $d("#eiCropStage");

  const stageImg = $d("#eiStageImg");

  const cropBox = $d("#eiCropBox");

  const cropBoxLabel = $d("#eiCropBoxLabel");

  const cropCanvas = $d("#eiCropCanvas");

  const fullBoxBtn = $d("#eiFullBoxBtn");

  const addPosBtn = $d("#eiAddPosBtn");

  const saveBtn = $d("#eiSaveBtn");

  const fileStatus = $d("#eiFileStatus");

  const colContainer = $d("#eiCollection");

  const emptyMsg = $d("#eiEmptyMsg");

  const colCount = $d("#eiColCount");

  const footNote = $d("#eiFootNote");

  $$("#eiPills button", d.el).forEach((b) => {

    b.onclick = () => {

      $$("#eiPills button", d.el).forEach((x) => x.classList.remove("active"));

      b.classList.add("active");

      curPos = b.dataset.pos;

      cropBoxLabel.textContent = curPos;

    };

  });

  const renderCollection = () => {

    colContainer.innerHTML = positions.map((p, idx) => `

      <div class="pos-card">

        <img src="${p.image}" alt="">

        <div class="pos-title">${esc(p.position)}</div>

        <button type="button" class="pos-del" data-del-idx="${idx}" title="Remove angle">&times;</button>

      </div>

    `).join("");

    emptyMsg.style.display = positions.length ? "none" : "block";

    colCount.textContent = `${positions.length} added`;

    saveBtn.disabled = positions.length === 0;

    footNote.textContent = positions.length

      ? `${positions.length} angle${positions.length === 1 ? "" : "s"} ready to enrol`

      : "Add at least one angle to enrol";

    $$("[data-del-idx]", colContainer).forEach((btn) => {

      btn.onclick = () => {

        positions.splice(+btn.dataset.delIdx, 1);

        renderCollection();

      };

    });

  };

  const updateCropDisplay = () => {

    if (!activeImg || !stageImg.clientWidth || !stageImg.clientHeight) return;

    const w = stageImg.clientWidth;

    const h = stageImg.clientHeight;

    cropBox.style.left = `${Math.round(box.x * w)}px`;

    cropBox.style.top = `${Math.round(box.y * h)}px`;

    cropBox.style.width = `${Math.round(box.w * w)}px`;

    cropBox.style.height = `${Math.round(box.h * h)}px`;

    cropBox.style.display = "block";

    cropBoxLabel.textContent = curPos;

    const ctx = cropCanvas.getContext("2d");

    ctx.clearRect(0, 0, cropCanvas.width, cropCanvas.height);

    const sx = Math.max(0, box.x * activeImg.naturalWidth);

    const sy = Math.max(0, box.y * activeImg.naturalHeight);

    const sw = Math.min(activeImg.naturalWidth - sx, box.w * activeImg.naturalWidth);

    const sh = Math.min(activeImg.naturalHeight - sy, box.h * activeImg.naturalHeight);

    if (sw > 0 && sh > 0) {

      ctx.drawImage(activeImg, sx, sy, sw, sh, 0, 0, cropCanvas.width, cropCanvas.height);

    }

  };

  $d("#eiUpload").onchange = (e) => {

    const file = e.target.files?.[0];

    if (!file) return;

    fileStatus.textContent = file.name;

    const reader = new FileReader();

    reader.onload = (re) => {

      activeDataUrl = re.target.result;

      const img = new Image();

      img.onload = () => {

        activeImg = img;

        stageImg.src = activeDataUrl;

        stageContainer.style.display = "block";

        fullBoxBtn.style.display = "inline-block";

        box = { x: 0.05, y: 0.05, w: 0.9, h: 0.9 };

        setTimeout(updateCropDisplay, 40);

      };

      img.src = activeDataUrl;

    };

    reader.readAsDataURL(file);

  };

  fullBoxBtn.onclick = () => {

    box = { x: 0, y: 0, w: 1, h: 1 };

    updateCropDisplay();

  };

  const getStagePoint = (e) => {

    const rect = stage.getBoundingClientRect();

    const cx = e.touches ? e.touches[0].clientX : e.clientX;

    const cy = e.touches ? e.touches[0].clientY : e.clientY;

    return {

      x: clamp((cx - rect.left) / (rect.width || 1), 0, 1),

      y: clamp((cy - rect.top) / (rect.height || 1), 0, 1)

    };

  };

  const onStart = (e) => {

    if (!activeImg) return;

    isDragging = true;

    dragStart = getStagePoint(e);

    box = { x: dragStart.x, y: dragStart.y, w: 0.02, h: 0.02 };

    updateCropDisplay();

    e.preventDefault();

  };

  const onMove = (e) => {

    if (!isDragging || !activeImg) return;

    const cur = getStagePoint(e);

    box.x = Math.min(dragStart.x, cur.x);

    box.y = Math.min(dragStart.y, cur.y);

    box.w = Math.max(0.02, Math.abs(cur.x - dragStart.x));

    box.h = Math.max(0.02, Math.abs(cur.y - dragStart.y));

    updateCropDisplay();

    e.preventDefault();

  };

  const onEnd = () => {

    if (!isDragging) return;

    isDragging = false;

    if (box.w < 0.03 || box.h < 0.03) {

      box = { x: 0.05, y: 0.05, w: 0.9, h: 0.9 };

    }

    updateCropDisplay();

  };

  stage.addEventListener("mousedown", onStart);

  window.addEventListener("mousemove", onMove);

  window.addEventListener("mouseup", onEnd);

  stage.addEventListener("touchstart", onStart, { passive: false });

  window.addEventListener("touchmove", onMove, { passive: false });

  window.addEventListener("touchend", onEnd);

  addPosBtn.onclick = () => {

    if (!activeImg) return;

    const sw = Math.round(box.w * activeImg.naturalWidth);

    const sh = Math.round(box.h * activeImg.naturalHeight);

    if (sw <= 10 || sh <= 10) {

      return toast("Please draw a box around the item first", "warn");

    }

    const c = document.createElement("canvas");

    c.width = Math.min(800, sw);

    c.height = Math.round(c.width * (sh / sw));

    const ctx = c.getContext("2d");

    ctx.drawImage(

      activeImg,

      box.x * activeImg.naturalWidth,

      box.y * activeImg.naturalHeight,

      sw,

      sh,

      0,

      0,

      c.width,

      c.height

    );

    const croppedUrl = c.toDataURL("image/jpeg", 0.92);

    positions.push({

      position: curPos,

      image: croppedUrl,

      box: [box.x, box.y, box.w, box.h]

    });

    renderCollection();

    toast(`Added "${curPos}" to collection`);

    const order = ["Front", "Back", "Side", "Top / Bottom", "Other"];

    const nextIdx = (order.indexOf(curPos) + 1) % order.length;

    curPos = order[nextIdx];

    $$("#eiPills button", d.el).forEach((b) => {

      b.classList.toggle("active", b.dataset.pos === curPos);

    });

    cropBoxLabel.textContent = curPos;

    activeImg = null;

    activeDataUrl = null;

    stageContainer.style.display = "none";

    fullBoxBtn.style.display = "none";

    $d("#eiUpload").value = "";

    fileStatus.textContent = "Photo added. Choose next photo";

  };

  saveBtn.onclick = async () => {

    const tagName = tagInput.value.trim();

    if (!tagName) return toast("Please enter a product tag name", "bad");

    if (!positions.length) return toast("Please add at least one position to the collection", "bad");

    busy(saveBtn, true, "Saving tag");

    try {

      const res = await api("/api/items/enrol", {

        tag: tagName,

        positions

      });

      toast(`Enrolled "${tagName}" with ${res.positions_saved} angle(s)`);

      d.close();

      onDone && onDone();

    } catch (err) {

      toast(err.message, "bad");

      busy(saveBtn, false);

    }

  };

  renderCollection();

  if (initialCropUrl) {
    const rawUrl = initialCropUrl.startsWith("/media?") ? initialCropUrl : `/media?path=${initialCropUrl}`;
    fileStatus.textContent = "Test mode crossing crop";
    const img = new Image();
    img.crossOrigin = "anonymous";
    img.onload = () => {
      activeImg = img;
      activeDataUrl = rawUrl;
      stageImg.src = rawUrl;
      stageContainer.style.display = "block";
      fullBoxBtn.style.display = "inline-block";
      box = { x: 0, y: 0, w: 1, h: 1 };
      setTimeout(() => {
        updateCropDisplay();
        if (!positions.length) {
          addPosBtn.click();
        }
      }, 50);
    };
    img.src = rawUrl;
  }

}

// ================================================================== ITEMS

PAGES.items = async (el) => {

  let tab = "types";

  const draw = async () => {

    el.innerHTML = `<div class="tabs">${[["types", "Item types & tags"], ["recent", "Recent items"], ["deliveries", "Deliveries"], ["report", "Tag-wise report"]].map(([k, l]) =>

      `<button class="${tab === k ? "on" : ""}" data-tab="${k}">${l}</button>`).join("")}</div><div id="itemsBody"></div>`;

    $$("[data-tab]", el).forEach((b) => b.onclick = () => { tab = b.dataset.tab; draw(); });

    const body = $("#itemsBody", el);

    await ({ types: typesTab, recent: recentTab, deliveries: deliveriesTab, report: reportTab })[tab](body);

  };

  async function typesTab(body) {

    const { groups } = await api("/api/items/groups?days=30");

    body.innerHTML = `

      <div class="row wrap between" style="margin-bottom:16px;gap:12px;align-items:center">

        <div class="callout info grow" style="margin:0">${icon("info")}<div>The belt camera groups items by look automatically, or click <b>Enrol item tag</b> to upload photos of front, back, and sides with bounding boxes mapped to your product name.</div></div>

        <button class="btn primary" id="openEnrolItemBtn">${icon("plus")}Enrol item tag</button>

      </div>

      ${groups.length ? `<div class="grid tiles" style="grid-template-columns:repeat(auto-fill,minmax(250px,1fr))">${groups.map((g) => {

        const allImages = (g.images && g.images.length) ? g.images : (g.image ? [{ src: g.image, label: "Sample" }] : []);

        const primaryImg = allImages[0]?.src || g.image;

        return `

        <div class="card tile" data-g="${g.id}">

          <div class="pic">

            ${primaryImg ? `<img src="${media(primaryImg)}" loading="lazy" onerror="this.remove()" title="Click to view full screen" data-main-img>` : ""}

            <div class="ph">${icon("box")}</div>

            <div class="tl"><span class="badge ${g.tag ? "brand" : "warn"}">${g.tag ? "Tagged" : "Untagged"}</span></div>

            ${allImages.length > 1 ? `<div class="tr"><span class="badge" style="background:rgba(15,23,42,0.8);color:#fff;backdrop-filter:blur(4px);border:1px solid rgba(255,255,255,0.18);font-size:11.5px">${allImages.length} photos</span></div>` : ""}

            ${primaryImg ? `<button type="button" class="btn sm icon-only pic-zoom-btn" data-zoom title="View all photos full screen">${icon("expand")}</button>` : ""}

            ${allImages.length > 1 ? `

              <button type="button" class="card-img-arrow prev" data-card-prev title="Previous photo">&#8249;</button>

              <button type="button" class="card-img-arrow next" data-card-next title="Next photo">&#8250;</button>

            ` : ""}

          </div>

          ${allImages.length > 1 ? `

            <div class="card-thumbs-strip" data-strip>

              ${allImages.map((im, idx) => `

                <div class="card-thumb-item ${idx === 0 ? "active" : ""}" data-card-idx="${idx}" title="${esc(im.label || `Photo ${idx + 1}`)}">

                  <img src="${media(im.src)}" alt="" loading="lazy">

                  <span class="card-thumb-lbl">${esc(im.label || `${idx + 1}`)}</span>

                </div>

              `).join("")}

            </div>

          ` : ""}

          <div class="info">

            <div class="row" style="gap:6px"><input type="text" value="${esc(g.tag || "")}" placeholder="Type ${g.id} — add a tag" data-tag style="height:34px">

              <button class="btn sm primary icon-only" data-save title="Save tag">${icon("check")}</button></div>

            ${g.positions && g.positions.length ? `

              <div class="pos-badge-list">

                ${g.positions.map((p) => `<span class="pos-badge" title="${esc(p.position)}">${esc(p.position)}</span>`).join("")}

              </div>` : ""}

            ${g.suggested ? `<div class="small" title="${esc(g.text || "")}">${icon("text")} Label reads <b>${esc(g.suggested)}</b></div>`

              : g.text != null ? `<div class="small muted" title="Fragments read: ${esc(g.text || "none")}">${icon("text")} Label not readable on these pictures</div>` : ""}

            ${g.suggested && g.suggested !== g.tag ? `<button class="btn sm ghost" data-use="${esc(g.suggested)}">Use “${esc(g.suggested)}”</button>` : ""}

            <div class="stats"><span><b>${num(g.today)}</b> today</span><span><b>${num(g.received)}</b> in</span><span><b>${num(g.returned)}</b> out</span><span><b>${num(g.net)}</b> net</span></div>

            <div class="s">Last seen ${ago(g.last_seen)} · 30 days</div></div>

          <div class="acts">

            ${primaryImg ? `<button class="btn sm" data-zoom>${icon("expand")}View all photos (${allImages.length})</button>` : ""}

            <button class="btn sm ghost" data-add-pos="${g.id}">${icon("plus")}Add angle</button>

            <button class="btn sm" data-read>${icon("text")}Read label</button>

            <select data-merge style="height:30px;width:auto;font-size:12.5px"><option value="">Merge into…</option>${groups.filter((o) => o.id !== g.id).map((o) => `<option value="${o.id}">${esc(o.label)}</option>`).join("")}</select>

          </div>

        </div>`;

      }).join("")}</div>`

        : `<div class="card">${emptyState("belt", "No items counted yet", "Add a camera with the purpose <b>Belt items</b>, or enrol your items now with photos of their front, back, and sides.",

          `<button class="btn primary" id="openEnrolItemBtnEmpty">${icon("plus")}Enrol item tag</button>`)}</div>`}`;

    $("#openEnrolItemBtn", body)?.addEventListener("click", () => enrolItemDialog("", null, () => typesTab(body)));

    $("#openEnrolItemBtnEmpty", body)?.addEventListener("click", () => enrolItemDialog("", null, () => typesTab(body)));

    $$("[data-g]", body).forEach((card) => {

      const id = +card.dataset.g;

      const input = $("[data-tag]", card);

      const save = async (name) => {

        if (!name.trim()) return toast("Enter a tag", "bad");

        try { await api("/api/items/tag", { group_id: id, name }); toast(`Tagged “${name}”`); typesTab(body); }

        catch (err) { toast(err.message, "bad"); }

      };

      $("[data-save]", card).onclick = () => save(input.value);

      input.onkeydown = (e) => { if (e.key === "Enter") save(input.value); };

      $("[data-use]", card)?.addEventListener("click", (e) => save(e.currentTarget.dataset.use));

      $("[data-read]", card).onclick = async (e) => {

        busy(e.currentTarget, true, "Reading");

        try {

          const r = await api("/api/items/read-text", { group_id: id });

          if (r.error) toast(r.error, "bad");

          else toast(r.texts.length ? `Read: ${r.texts.slice(0, 3).join(" · ")}` : "No readable text on these pictures");

          typesTab(body);

        } catch (err) { toast(err.message, "bad"); busy(e.currentTarget, false); }

      };

      $("[data-add-pos]", card)?.addEventListener("click", () => {

        const gItem = groups.find((x) => x.id === id);

        enrolItemDialog(gItem?.tag || "", id, () => typesTab(body));

      });

      const gItem = groups.find((x) => x.id === id);

      const allImages = (gItem?.images && gItem.images.length) ? gItem.images : (gItem?.image ? [{ src: gItem.image, label: "Sample" }] : []);

      let cardImgIdx = 0;

      const mainImg = $("[data-main-img]", card);

      const setCardImg = (idx) => {

        if (!allImages.length) return;

        cardImgIdx = clamp(idx, 0, allImages.length - 1);

        if (mainImg) mainImg.src = media(allImages[cardImgIdx].src);

        $$("[data-card-idx]", card).forEach((th, i) => th.classList.toggle("active", i === cardImgIdx));

      };

      $$("[data-card-idx]", card).forEach((th) => {

        th.onclick = (e) => {

          e.stopPropagation();

          setCardImg(+th.dataset.cardIdx);

        };

      });

      $("[data-card-prev]", card)?.addEventListener("click", (e) => {

        e.stopPropagation();

        setCardImg(cardImgIdx > 0 ? cardImgIdx - 1 : allImages.length - 1);

      });

      $("[data-card-next]", card)?.addEventListener("click", (e) => {

        e.stopPropagation();

        setCardImg(cardImgIdx < allImages.length - 1 ? cardImgIdx + 1 : 0);

      });

      if (allImages.length) {

        $$("[data-zoom], .pic img[data-main-img]", card).forEach((btn) => {

          btn.onclick = () => openImageViewer({

            images: allImages,

            initialIndex: cardImgIdx,

            title: gItem.tag ? `${gItem.tag} (Type ${gItem.id})` : `Type ${gItem.id} (Untagged)`,

            sub: `Item snapshot · ${ago(gItem.last_seen)}`

          });

        });

      }

      $("[data-merge]", card).onchange = async (e) => {

        if (!e.target.value) return;

        if (!confirm("Merge this type into the selected one? Its counts move there.")) { e.target.value = ""; return; }

        try { await api("/api/items/merge", { group_id: id, into: +e.target.value }); toast("Merged"); typesTab(body); }

        catch (err) { toast(err.message, "bad"); }

      };

    });

  }

  async function recentTab(body) {

    const { items } = await api("/api/items/recent?limit=60");

    body.innerHTML = items.length ? `<div class="card"><div class="table-wrap"><table class="table">

      <thead><tr><th>Item</th><th>Tag</th><th>Direction</th><th>Delivery</th><th>Camera</th><th>Time</th><th></th></tr></thead>

      <tbody>${items.map((i, idx) => `<tr><td>${i.image ? `<img class="thumb clickable" data-zoom="${idx}" src="${media(i.image)}" loading="lazy" onerror="this.style.visibility='hidden'" title="Click to view full screen">` : ""}</td>

        <td><b>${esc(i.label)}</b></td><td>${i.direction === "in" ? `<span class="badge ok">${icon("in")}In</span>` : `<span class="badge info">${icon("out")}Out</span>`}${i.provisional ? ` <span class="badge warn" title="direction inferred">~</span>` : ""}</td>

        <td><code>${esc(i.ref)}</code></td><td>${esc(i.camera_id)}</td><td class="muted">${ago(i.ts)}</td>

        <td>${i.image ? `<button class="btn sm icon-only ghost" data-zoom="${idx}" title="View full screen">${icon("expand")}</button>` : ""}</td></tr>`).join("")}</tbody></table></div></div>`

      : `<div class="card">${emptyState("box", "No recent items", "Start a belt camera; items counted appear here as they cross the line.")}</div>`;

    const recentImages = items.filter((it) => it.image).map((it) => ({

      src: it.image,

      label: `${it.label || "Item"} (${it.direction === "in" ? "In" : "Out"})`,

      sub: `Delivery ${it.ref} · Camera ${it.camera_id} · ${new Date(it.ts).toLocaleString("en-IN")}`

    }));

    $$("[data-zoom]", body).forEach((btn) => {

      const idx = +btn.dataset.zoom;

      btn.onclick = () => openImageViewer({

        images: recentImages,

        initialIndex: idx,

        title: "Recent belt item"

      });

    });

  }

  async function deliveriesTab(body) {

    const [{ deliveries }, { cameras }] = await Promise.all([api("/api/items/deliveries?days=30"), api("/api/cameras")]);

    const belts = cameras.filter((c) => c.role === "belt");

    const settings = (await api("/api/settings")).settings;

    body.innerHTML = `

      ${belts.length ? `<div class="card" style="margin-bottom:16px"><div class="card-head"><h2>Now counting</h2><span class="sub">which delivery each belt counts into</span></div>

        <div class="card-body stack">${belts.map((b) => `

          <div class="grid-form" data-belt="${esc(b.slot)}" style="align-items:end">

            <label class="field"><span>${esc(b.label)} — delivery reference</span><input type="text" data-ref value="${esc(settings[`belt.${b.slot}.delivery`] || "")}" placeholder="invoice / PO no. (blank = one per day)"></label>

            <label class="field"><span>Expected (optional)</span><input type="text" data-exp value="${esc(settings[`belt.${b.slot}.expected`] || "")}" placeholder="MSG 25kg=40, Rice 10kg=20"></label>

            <div style="display:flex;gap:8px"><button class="btn primary" data-set>Start counting this delivery</button>${settings[`belt.${b.slot}.delivery`] ? `<button class="btn bad" data-stop>Stop counting</button>` : ""}</div></div>`).join("")}</div></div>` : ""}

      ${deliveries.length ? `<div class="stack">${deliveries.map((dv) => `

        <div class="card"><div class="card-head"><h2 class="mono">${esc(dv.ref)}</h2><span class="sub">${esc(dv.camera)} · ${new Date(dv.started).toLocaleString("en-IN", { day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" })}</span>

          <span class="right" style="display:flex;align-items:center;gap:8px">${dv.ended ? `<span class="badge">Closed</span>` : `<span class="badge ok"><span class="pulse"></span>Counting</span><button class="btn sm bad" data-stop-delivery="${esc(dv.ref)}" data-camera="${esc(dv.camera)}">Stop</button>`}</span></div>

          <div class="table-wrap" style="margin-top:12px"><table class="table"><thead><tr><th>Tag</th><th class="num">Expected</th><th class="num">Counted</th><th>Status</th></tr></thead>

            <tbody>${dv.lines.map((l) => `<tr><td>${esc(l.tag)}</td><td class="num">${l.expected ?? "—"}</td><td class="num"><b>${num(l.counted)}</b></td>

              <td><span class="badge ${l.status === "OK" ? "ok" : l.status === "SHORT" ? "bad" : "warn"}">${esc(l.status)}</span></td></tr>`).join("") || `<tr><td colspan="4" class="muted">Nothing counted yet.</td></tr>`}</tbody>

            <tfoot><tr><td>Total</td><td></td><td class="num">${num(dv.total)}</td><td></td></tr></tfoot></table></div></div>`).join("")}</div>`

        : `<div class="card">${emptyState("belt", "No deliveries yet", "Each belt run counts into a delivery — an invoice or PO number, or one per day.")}</div>`}`;

    $$("[data-belt]", body).forEach((row) => {
      $("[data-set]", row).onclick = async (e) => {
        busy(e.currentTarget, true, "Starting");
        try {
          await api("/api/items/delivery", { slot: row.dataset.belt, ref: $("[data-ref]", row).value.trim(), expected: $("[data-exp]", row).value.trim() });
          toast("Delivery started — the belt camera restarts on it");
          deliveriesTab(body);
        } catch (err) {
          toast(err.message, "bad");
        } finally {
          busy(e.currentTarget, false);
        }
      };
      const stopBtn = $("[data-stop]", row);
      if (stopBtn) {
        stopBtn.onclick = async (e) => {
          busy(e.currentTarget, true, "Stopping");
          try {
            await api("/api/items/delivery/stop", { slot: row.dataset.belt });
            toast("Delivery stopped and closed");
            deliveriesTab(body);
          } catch (err) {
            toast(err.message, "bad");
          } finally {
            busy(e.currentTarget, false);
          }
        };
      }
    });

    $$("[data-stop-delivery]", body).forEach((btn) => {
      btn.onclick = async (e) => {
        busy(e.currentTarget, true, "Stopping");
        try {
          await api("/api/items/delivery/stop", { ref: btn.dataset.stopDelivery, slot: btn.dataset.camera });
          toast(`Delivery '${btn.dataset.stopDelivery}' closed`);
          deliveriesTab(body);
        } catch (err) {
          toast(err.message, "bad");
        } finally {
          busy(e.currentTarget, false);
        }
      };
    });
  }

  async function reportTab(body) {

    const to = todayIso();

    const from = new Date(Date.now() - 6 * 86400000).toISOString().slice(0, 10);

    body.innerHTML = `<div class="card"><div class="card-head"><h2>Tag-wise report</h2><span class="sub">items in, out and net per tag</span></div>

      <div class="card-body"><div class="row wrap">

        <label class="field" style="width:170px"><span>From</span><input type="date" id="rFrom" value="${from}"></label>

        <label class="field" style="width:170px"><span>To</span><input type="date" id="rTo" value="${to}"></label>

        <div class="field"><span>Group by</span><div class="segmented" id="rBy"><button data-by="day" class="on">Day</button><button data-by="delivery">Delivery</button><button data-by="tag">Tag only</button></div></div>

        <div class="right row" style="align-self:end"><button class="btn" id="rCsv">${icon("download")}Download CSV</button></div></div></div>

      <div id="rOut"></div></div>`;

    let by = "day";

    const load = async () => {

      const f = $("#rFrom", body).value, t = $("#rTo", body).value;

      const r = await api(`/api/items/report?from=${f}&to=${t}&by=${by === "tag" ? "day" : by}`);

      let rows = r.rows;

      if (by === "tag") {

        const agg = {};

        rows.forEach((x) => { const a = agg[x.tag] ||= { bucket: "", tag: x.tag, in: 0, out: 0, net: 0, provisional: 0 }; a.in += x.in; a.out += x.out; a.net += x.net; a.provisional += x.provisional; });

        rows = Object.values(agg).sort((a, b) => b.in - a.in);

      }

      const tot = rows.reduce((a, x) => ({ in: a.in + x.in, out: a.out + x.out, net: a.net + x.net }), { in: 0, out: 0, net: 0 });

      $("#rOut", body).innerHTML = rows.length ? `<div class="table-wrap"><table class="table"><thead><tr>${by !== "tag" ? `<th>${by === "day" ? "Day" : "Delivery"}</th>` : ""}<th>Tag</th><th class="num">In</th><th class="num">Out</th><th class="num">Net</th></tr></thead>

        <tbody>${rows.map((x) => `<tr>${by !== "tag" ? `<td class="${by === "delivery" ? "mono" : ""}">${by === "day" ? dayLabel(x.bucket) : esc(x.bucket)}</td>` : ""}<td><b>${esc(x.tag)}</b></td><td class="num">${num(x.in)}</td><td class="num">${num(x.out)}</td><td class="num"><b>${num(x.net)}</b></td></tr>`).join("")}</tbody>

        <tfoot><tr>${by !== "tag" ? "<td>Total</td>" : ""}<td>${by === "tag" ? "Total" : ""}</td><td class="num">${num(tot.in)}</td><td class="num">${num(tot.out)}</td><td class="num">${num(tot.net)}</td></tr></tfoot></table></div>`

        : emptyState("chart", "Nothing in this range", "Pick other dates, or start a belt camera.");

    };

    $$("[data-by]", body).forEach((b) => b.onclick = () => { by = b.dataset.by; $$("[data-by]", body).forEach((x) => x.classList.toggle("on", x === b)); load(); });

    $("#rFrom", body).onchange = load; $("#rTo", body).onchange = load;

    $("#rCsv", body).onclick = () => { location.href = url(`/api/items/report?from=${$("#rFrom", body).value}&to=${$("#rTo", body).value}&by=${by === "delivery" ? "delivery" : "day"}&format=csv`); };

    await load();

  }

  await draw();

};

// ================================================================== REPORTS

PAGES.reports = async (el) => {

  const f = await api("/api/insights/footfall?days=30");

  const totals = f.days.reduce((a, d) => ({ in: a.in + d.in, out: a.out + d.out }), { in: 0, out: 0 });

  const busiest = [...f.days].sort((a, b) => b.in - a.in)[0];

  el.innerHTML = `

    <div class="grid kpis" style="margin-bottom:16px">

      ${kpi("in", "brand", "Customers in, 30 days", num(totals.in), `${num(Math.round(totals.in / 30))} per day`)}

      ${kpi("chart", "info", "Busiest day", busiest && busiest.in ? dayLabel(busiest.date) : "—", busiest && busiest.in ? `${num(busiest.in)} in` : "no data yet")}

      ${kpi("users", "warn", "Staff crossings excluded", num(f.staff_crossings), "never counted as customers")}

    </div>

    <div class="grid halves">

      <div class="card"><div class="card-head"><h2>Footfall, 30 days</h2><button class="btn sm right" id="dlFoot">${icon("download")}CSV</button></div>

        <div class="card-body">${barChart({ labels: f.days.map((d) => d.date.slice(8)), labelEvery: 3, series: [

          { name: "In", cls: "bar-in", values: f.days.map((d) => d.in) }, { name: "Out", cls: "bar-out", values: f.days.map((d) => d.out) }] })}</div></div>

      <div class="card"><div class="card-head"><h2>Items, tag-wise</h2><span class="sub">last 7 days</span><a class="right small" href="#/items">Open full report</a></div>

        <div class="card-body" id="itemSummary"><div class="skeleton" style="height:180px"></div></div></div>

    </div>

    <div class="card" style="margin-top:16px"><div class="card-head"><h2>Exports</h2></div>

      <div class="list" style="margin-top:8px">

        <div class="list-row"><div class="grow"><div class="t">Footfall by day</div><div class="s">Date, in, out, unique visitors — 30 days</div></div><button class="btn sm" id="dlFoot2">${icon("download")}CSV</button></div>

        <div class="list-row"><div class="grow"><div class="t">Items by tag and day</div><div class="s">Tag, in, out, net — last 30 days</div></div>

          <a class="btn sm" href="${url(`/api/items/report?from=${new Date(Date.now() - 29 * 86400000).toISOString().slice(0, 10)}&to=${todayIso()}&by=day&format=csv`)}">${icon("download")}CSV</a></div>

        <div class="list-row"><div class="grow"><div class="t">Items by delivery</div><div class="s">Delivery, tag, in, out, net — last 30 days</div></div>

          <a class="btn sm" href="${url(`/api/items/report?from=${new Date(Date.now() - 29 * 86400000).toISOString().slice(0, 10)}&to=${todayIso()}&by=delivery&format=csv`)}">${icon("download")}CSV</a></div>

      </div></div>`;

  const csv = () => downloadCsv("footfall_30d.csv", [["date", "in", "out", "unique_visitors"], ...f.days.map((d) => [d.date, d.in, d.out, d.unique ?? ""])]);

  $("#dlFoot").onclick = csv; $("#dlFoot2").onclick = csv;

  const r = await api(`/api/items/report?from=${new Date(Date.now() - 6 * 86400000).toISOString().slice(0, 10)}&to=${todayIso()}&by=day`);

  const agg = {};

  r.rows.forEach((x) => { const a = agg[x.tag] ||= { tag: x.tag, in: 0, net: 0 }; a.in += x.in; a.net += x.net; });

  const rows = Object.values(agg).sort((a, b) => b.in - a.in).slice(0, 10);

  const max = Math.max(1, ...rows.map((x) => x.in));

  $("#itemSummary").innerHTML = rows.length ? rows.map((x) => `

    <div style="margin-bottom:10px"><div class="row small"><b>${esc(x.tag)}</b><span class="right muted">${num(x.in)} in · ${num(x.net)} net</span></div>

      <div style="height:8px;background:var(--surface-3);border-radius:8px;margin-top:4px"><div style="height:8px;width:${(x.in / max) * 100}%;background:var(--series-in);border-radius:8px"></div></div></div>`).join("")

    : `<p class="muted">No items counted in the last 7 days.</p>`;

};

// ================================================================== ACTIVITY

PAGES.activity = async (el) => {

  const [{ activity }, { cameras }, sync] = await Promise.all([api("/api/activity?limit=200"), api("/api/cameras"), api("/api/s2t/status")]);

  el.innerHTML = `<div class="grid two">

    <div class="card"><div class="card-head"><h2>Console activity</h2><span class="sub">starts, stops, schedules, tags</span></div>

      <div class="list" style="margin-top:8px">${activity.length ? activity.map((a) => `

        <div class="list-row"><span class="badge ${a.kind === "error" ? "bad" : a.kind === "security" ? "warn" : ""}">${esc(a.kind)}</span>

          <div class="grow">${esc(a.text)}</div><span class="small muted nowrap">${new Date(a.ts).toLocaleString("en-IN", { day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" })}</span></div>`).join("")

        : `<div class="list-row muted">Nothing yet since the console started.</div>`}</div></div>

    <div class="card"><div class="card-head"><h2>Service logs</h2></div><div class="card-body stack">

      <select id="logPick"><option value="__s2t_sync__">Stock2Track sync agent</option>${cameras.map((c) => `<option value="${esc(c.slot)}">${esc(c.label)}</option>`).join("")}</select>

      <pre class="log" id="logOut">…</pre></div></div></div>`;

  const load = async () => {

    const slot = $("#logPick").value;

    const { tail } = await api(`/api/log?slot=${encodeURIComponent(slot)}&lines=120`);

    $("#logOut").textContent = tail || (slot === "__s2t_sync__" && !sync.running ? "The sync agent has not run yet." : "No log yet.");

  };

  $("#logPick").onchange = load;

  await load();

};

// ================================================================== SETTINGS


  PAGES.test = async (el) => {
    let timer = null;
    let line = null;
    let flip = false;
    let editor = null;
    let activeCamera = "";
    let activeTab = "live"; // "live" or "items"

    // Pagination and filtering state
    let eventPage = 1;
    let eventLimit = 10;
    let filterCategory = "";
    let filterProduct = "";
    let filterStatus = "";
    let filterDirection = "";
    let filterSearch = "";
    let sortOrder = "desc";
    let totalEvents = 0;
    let totalPages = 1;

    const render = async () => {
      const [statusRes, camerasRes] = await Promise.all([
        api("/api/test/status"),
        api("/api/cameras"),
      ]);
      const cameras = camerasRes.cameras || [];
      activeCamera = statusRes.camera || (cameras[0] ? cameras[0].slot : "");
      line = (statusRes.line && statusRes.line.trim()) ? { p1: statusRes.line.split(",").slice(0, 2).map(Number), p2: statusRes.line.split(",").slice(2, 4).map(Number), flip: statusRes.flip } : null;
      flip = statusRes.flip;

      el.innerHTML = `
        <div class="page-head">
          <div>
            <h1>Test Mode</h1>
            <div class="page-sub">Independent AI Object Detection, Tracking & Virtual Line Counting</div>
          </div>
          <div class="row gap">
            <label class="row gap-xs muted small">
              <span>Camera:</span>
              <select id="testCamSelect" class="input sm">
                ${cameras.map(c => `<option value="${c.slot}" ${c.slot === activeCamera ? "selected" : ""}>${esc(c.label || c.slot)}</option>`).join("")}
              </select>
            </label>
            <span class="badge ${statusRes.running ? "green" : "muted"}">${statusRes.running ? "● Running" : "○ Stopped"}</span>
            <button id="btnToggleTest" class="btn sm ${statusRes.running ? "danger" : "primary"}">${statusRes.running ? icon("stop") + "Stop Test" : icon("play") + "Start Test"}</button>
            <button id="btnResetCounts" class="btn sm ghost">${icon("refresh")}Reset Counts</button>
          </div>
        </div>

        <div class="tabs" style="margin-top:14px;margin-bottom:16px">
          <button class="${activeTab === "live" ? "on" : ""}" data-tab-nav="live">${icon("video")}Live Monitor & Stream</button>
          <button class="${activeTab === "items" ? "on" : ""}" data-tab-nav="items">${icon("box")}Tracked Items & Activities</button>
          <button class="${activeTab === "config" ? "on" : ""}" data-tab-nav="config">${icon("sliders")}AI Configuration & Experiments</button>
        </div>

        <div id="testTabBody"></div>
      `;

      // Tab switcher
      $$("[data-tab-nav]", el).forEach((b) => {
        b.onclick = () => {
          activeTab = b.dataset.tabNav;
          renderTabContent(statusRes);
        };
      });

      $("#testCamSelect", el).onchange = (e) => {
        activeCamera = e.target.value;
        render();
      };

      $("#btnToggleTest", el).onclick = async (e) => {
        busy(e.currentTarget, true);
        try {
          if (statusRes.running) {
            await api("/api/test/stop", { camera: activeCamera });
            toast("Test mode stopped");
          } else {
            await api("/api/test/start", { camera: activeCamera });
            toast("Test mode started");
          }
          await render();
        } catch (err) {
          toast(err.message, "bad");
        }
        busy(e.currentTarget, false);
      };

      $("#btnResetCounts", el).onclick = async () => {
        await api("/api/test/reset");
        toast("Session counts reset to zero");
        updateCounts({ in: 0, out: 0, total: 0, unique: 0, active_tracks: 0, fps: 0, det_fps: 0, recent: [] });
      };

      await renderTabContent(statusRes);
    };

    const renderTabContent = async (statusRes) => {
      // Update tab active state in header
      $$("[data-tab-nav]", el).forEach((b) => b.classList.toggle("on", b.dataset.tabNav === activeTab));

      const body = $("#testTabBody", el);
      if (!body) return;

      if (activeTab === "live") {
        body.innerHTML = `
          <div class="grid-test" style="display:grid;grid-template-columns:1.5fr 1fr;gap:20px">
            <div class="card">
              <div class="card-head">
                <h2>Camera Feed & Virtual Line</h2>
                <div class="row gap-xs">
                  <span id="fpsBadge" class="badge glass">0.0 FPS</span>
                </div>
              </div>
              <div class="card-body">
                <div id="testVideoArea" style="position:relative;background:#000;border-radius:8px;overflow:hidden;min-height:360px;display:flex;align-items:center;justify-content:center">
                  ${statusRes.running
                    ? `<img id="testStreamImg" src="/live?slot=${activeCamera}&t=${Date.now()}" style="width:100%;height:auto;display:block" alt="Live Stream">`
                    : `<div id="testLineEd" style="width:100%"></div>`
                  }
                </div>
                ${!statusRes.running ? `
                  <div class="row" style="margin-top:12px">
                    <span class="small muted">Click two points on the preview to adjust the line.</span>
                    <span class="right"></span>
                    <button id="btnSaveLine" class="btn sm primary">Save Line Position</button>
                  </div>
                ` : `
                  <div class="small muted" style="margin-top:8px">
                    Objects crossing the virtual line in the direction of the arrow increment <strong>IN (Direction A &rarr; B)</strong>. Objects moving opposite increment <strong>OUT (Direction B &rarr; A)</strong>.
                  </div>
                `}
              </div>
            </div>

            <div class="stack">
              <div class="grid-2" style="display:grid;grid-template-columns:1fr 1fr;gap:12px">
                <div class="card stat-card" style="padding:16px;background:rgba(79,70,229,0.08);border-color:rgba(79,70,229,0.3)">
                  <div class="small muted">UNIQUE OBJECTS</div>
                  <div id="statUnique" style="font-size:36px;font-weight:700;color:#818cf8;margin-top:4px">0</div>
                  <div class="small muted">Distinct tracked objects</div>
                </div>
                <div class="card stat-card" style="padding:16px;background:rgba(16,185,129,0.08);border-color:rgba(16,185,129,0.3)">
                  <div class="small muted">TOTAL CROSSINGS</div>
                  <div id="statTotal" style="font-size:36px;font-weight:700;color:#34d399;margin-top:4px">0</div>
                  <div class="small muted">Validated line crossings</div>
                </div>
              </div>

              <div class="grid-2" style="display:grid;grid-template-columns:1fr 1fr;gap:12px">
                <div class="card" style="padding:12px 16px">
                  <div class="small muted">DIRECTION IN (A &rarr; B)</div>
                  <div id="statIn" style="font-size:24px;font-weight:700;color:#4ade80;margin-top:2px">0</div>
                </div>
                <div class="card" style="padding:12px 16px">
                  <div class="small muted">DIRECTION OUT (B &rarr; A)</div>
                  <div id="statOut" style="font-size:24px;font-weight:700;color:#38bdf8;margin-top:2px">0</div>
                </div>
              </div>

              <div class="card" style="padding:14px 16px">
                <div class="row">
                  <span class="muted small">Active Tracks:</span>
                  <strong id="statActiveTracks" style="margin-left:6px">0</strong>
                  <span class="right"></span>
                  <span class="muted small">Detection:</span>
                  <span id="statDetFps" class="badge glass" style="margin-left:6px">0.0 fps</span>
                </div>
              </div>

              <div class="card" style="flex:1">
                <div class="card-head">
                  <h2>Recent Crossing Events</h2>
                  <button class="btn xs ghost" id="btnGoToItemsTab" style="font-size:12px">Browse All & Activities &rarr;</button>
                </div>
                <div class="card-body" style="padding:0">
                  <div id="recentEventsList" style="max-height:220px;overflow-y:auto">
                    <div class="empty muted small" style="padding:24px;text-align:center">No crossings recorded in this session yet.</div>
                  </div>
                </div>
              </div>
            </div>
          </div>

          <div style="margin-top:24px">
            <div class="card">
              <div class="card-head">
                <h2>All Crossing Events History (Paginated)</h2>
                <div class="row gap-xs">
                  <button class="btn sm ghost" id="btnRefreshLiveTable">${icon("refresh")}Refresh History</button>
                </div>
              </div>
              <div class="card-body" style="padding:16px 20px">
                <div id="paginatedEventsSection"></div>
              </div>
            </div>
          </div>
        `;

        $("#btnGoToItemsTab", body)?.addEventListener("click", () => {
          activeTab = "items";
          renderTabContent(statusRes);
        });

        $("#btnRefreshLiveTable", body)?.addEventListener("click", () => loadEventsTable());

        if (!statusRes.running && $("#testLineEd", body)) {
          const snapUrl = `/snapshot?slot=${encodeURIComponent(activeCamera)}&raw=1&t=${Date.now()}`;
          editor = lineEditor($("#testLineEd", body), snapUrl, line, (newLine) => {
            line = newLine;
          });

          $("#btnSaveLine", body).onclick = async (e) => {
            const btn = e.currentTarget;
            const val = editor.value();
            busy(btn, true, "Saving");
            try {
              if (val) {
                const lineStr = `${val.p1[0].toFixed(3)},${val.p1[1].toFixed(3)},${val.p2[0].toFixed(3)},${val.p2[1].toFixed(3)}`;
                await api("/api/test/line", { line: lineStr, flip: !!val.flip });
                toast("Line configuration saved");
              } else {
                await api("/api/test/line", { line: "", flip: false });
                toast("Line cleared and saved");
              }
            } catch (err) {
              toast(err.message, "bad");
            } finally {
              busy(btn, false);
            }
          };
        }

        // Load paginated events table into the live view bottom
        await loadEventsTable();

      } else if (activeTab === "items") {
        body.innerHTML = `
          <div class="callout info" style="margin-bottom:16px">
            ${icon("info")}
            <div>
              <strong>Tracked Warehouse Goods & Item Activities</strong>: Every physical package crossing the virtual line is persistently recorded. Click any item card to filter and view all its activities and snapshots.
            </div>
          </div>

          <div class="card" style="margin-bottom:20px">
            <div class="card-head">
              <h2>Tracked Item Categories</h2>
              <button class="btn sm ghost" id="btnRefreshItems">${icon("refresh")}Refresh Items</button>
            </div>
            <div class="card-body">
              <div id="testItemsTiles" class="grid tiles" style="grid-template-columns:repeat(auto-fill,minmax(240px,1fr));gap:16px">
                <div class="muted small" style="padding:24px">Loading tracked items...</div>
              </div>
            </div>
          </div>

          <div class="card">
            <div class="card-head">
              <div>
                <h2>Crossing Events & Activities Log</h2>
                <div class="sub muted small">Filter by item type, direction, or search by track ID. Paginated to minimize API load.</div>
              </div>
              <div class="row gap-xs">
                <button class="btn sm ghost" id="btnClearFilters">Clear Filters</button>
                <button class="btn sm ghost" id="btnRefreshEvents">${icon("refresh")}Refresh</button>
              </div>
            </div>
            <div class="card-body" style="padding:16px 20px">
              <div id="paginatedEventsSection"></div>
            </div>
          </div>
        `;

        $("#btnRefreshItems", body)?.addEventListener("click", () => loadItemsTiles());
        $("#btnRefreshEvents", body)?.addEventListener("click", () => loadEventsTable());
        $("#btnClearFilters", body)?.addEventListener("click", () => {
          filterCategory = "";
          filterDirection = "";
          filterSearch = "";
          eventPage = 1;
          loadEventsTable();
        });

        await loadItemsTiles();
        await loadEventsTable();
      } else if (activeTab === "config") {
        await renderConfigTab();
      }
    };

    const updateConfigTelemetry = (counts) => {
      if (!counts) return;
      const elFps = $("#telDetFps", el);
      const elFpsSub = $("#telFpsSub", el);
      const elLat = $("#telLatency", el);
      const elDets = $("#telDets", el);
      const elTracks = $("#telTracks", el);
      if (elFps) elFps.textContent = `${(counts.det_fps || 0).toFixed(1)} fps`;
      if (elFpsSub) elFpsSub.textContent = `Pipeline: ${(counts.fps || 0).toFixed(1)} fps`;
      if (elLat) elLat.textContent = `${Math.round(counts.det_latency_ms || 0)} ms`;
      if (elDets) elDets.textContent = counts.active_detections ?? 0;
      if (elTracks) elTracks.textContent = counts.active_tracks ?? 0;
    };

    const renderConfigTab = async () => {
      const container = $("#testTabBody", el);
      if (!container) return;

      container.innerHTML = `<div class="muted small" style="padding:32px;text-align:center">Loading AI Configuration & Experiment Profiles...</div>`;

      let fullState;
      let serviceRestartNeeded = false;
      try {
        fullState = await api("/api/test/config");
      } catch (err) {
        serviceRestartNeeded = true;
        fullState = {
          active_config: {
            model: { selected_file: "object_detection_yolox_2022nov.onnx", architecture: "yolox", device: "cpu" },
            detection: { target_mode: "objects_only", input_size: 416, confidence_floor: 0.25, nms_threshold: 0.45, frame_stride: 2, allowed_classes: ["box / package", "bottle", "mobile phone", "book", "person"] },
            roi: { enabled: false, polygon: [] },
            tracking: { class_aware: true, high_threshold: 0.35, low_threshold: 0.15, min_hits: 2, max_age_seconds: 1.5 },
            motion: { enabled: false },
            crossing: { min_hits: 3, min_side_dwell: 2, min_displacement: 35.0 }
          },
          available_models: [
            {
              filename: "object_detection_yolox_2022nov.onnx",
              display_label: "object_detection_yolox_2022nov.onnx (YOLOX · COCO · 35.8 MB) - Object (Recommended)",
              family: "YOLOX",
              dataset: "COCO Pretrained",
              size_mb: 35.8,
              role: "Object",
              recommended: true
            }
          ],
          profiles: [
            "Baseline YOLOX (416p) - Object (Recommended)",
            "High-Res YOLOX (640p) - Object",
            "Small Object Focus (960p) - Object"
          ]
        };
      }

      try {
        const cfg = fullState.active_config || {};
        const models = fullState.available_models || [];
        const profiles = fullState.profiles || [];
        const det = cfg.detection || {};
        const mod = cfg.model || {};
        const trk = cfg.tracking || {};
        const mot = cfg.motion || {};

        let activeTargetMode = det.target_mode || "objects_only";
        let activeRes = det.input_size || 416;
        let activeStride = det.frame_stride || 2;

        container.innerHTML = `
          <div class="stack" style="gap:20px;max-width:1100px;margin:0 auto">
            ${serviceRestartNeeded ? `
              <div class="callout warn" style="margin-bottom:4px;border:1px solid rgba(245,158,11,0.4);background:rgba(245,158,11,0.08);padding:14px 16px;border-radius:8px">
                <div class="row gap-xs" style="align-items:flex-start">
                  ${icon("alert")}
                  <div>
                    <strong style="color:#fbbf24">Service Restart Required for Live API:</strong>
                    <div class="small muted" style="margin-top:2px">
                      The <strong>Animesha Edge Server</strong> background service has been running continuously since Nov 9. To activate the new backend endpoints, open <strong>services.msc</strong> &rarr; right-click <strong>Animesha Edge Server</strong> &rarr; click <strong>Restart</strong>.
                    </div>
                  </div>
                </div>
              </div>
            ` : ""}

            <!-- Header Banner -->
            <div class="card" style="padding:18px 22px;background:linear-gradient(135deg, rgba(79,70,229,0.08) 0%, rgba(59,130,246,0.04) 100%);border-color:rgba(99,102,241,0.25)">
              <div class="row" style="flex-wrap:wrap;gap:16px;align-items:center">
                <div style="flex:1;min-width:260px">
                  <div class="row gap-xs" style="align-items:center">
                    <span class="badge" style="background:#4f46e5;color:#fff;font-weight:600">Experimental AI Lab</span>
                    <span class="badge glass">Decoupled from Production</span>
                  </div>
                  <h2 style="margin:6px 0 2px 0;font-size:20px">AI Configuration & Experimentation Panel</h2>
                  <p class="small muted" style="margin:0">Hot-swap AI models, test high resolutions (640p/960p), and tune tracking thresholds directly in runtime without editing code.</p>
                </div>
                <div class="row gap-xs" style="align-items:center;flex-wrap:wrap">
                  <div class="row gap-xs" style="margin-right:4px">
                    <span class="small muted">Profile:</span>
                    <select id="cfgProfileDropdown" class="input sm" style="min-width:150px">
                      ${profiles.map(p => `<option value="${esc(p)}">${esc(p)}</option>`).join("")}
                    </select>
                  </div>
                  <button id="btnLoadProfile" class="btn sm ghost" title="Load selected profile">${icon("upload")}Load</button>
                  <button id="btnSaveNewProfile" class="btn sm ghost" title="Save profile as...">${icon("save")}Save As</button>
                  <button id="btnResetDefaults" class="btn sm ghost" title="Reset all fields to defaults">${icon("refresh")}Reset</button>
                  <button id="btnApplyConfig" class="btn sm primary" title="Apply configuration & hot-reload">${icon("check")}Apply Changes</button>
                </div>
              </div>
            </div>

            <!-- Live Telemetry Card -->
            <div class="card" style="padding:16px 20px">
              <div class="card-head" style="padding-bottom:10px;margin-bottom:12px;border-bottom:1px solid var(--border)">
                <div class="row gap-xs" style="align-items:center">
                  <span class="badge green">● Live Runtime Telemetry</span>
                  <span class="small muted">Performance metrics of the running test pipeline</span>
                </div>
                <span id="telemetryModelBadge" class="badge brand">${esc(mod.selected_file || "YOLOX")}</span>
              </div>
              <div class="grid" style="display:grid;grid-template-columns:repeat(auto-fit, minmax(170px, 1fr));gap:12px">
                <div class="card stat-card" style="padding:10px 14px;background:rgba(255,255,255,0.02)">
                  <div class="small muted">INFERENCE FPS</div>
                  <div id="telDetFps" style="font-size:22px;font-weight:700;color:#38bdf8;margin-top:2px">0.0 fps</div>
                  <div class="small muted" id="telFpsSub">Pipeline: 0.0 fps</div>
                </div>
                <div class="card stat-card" style="padding:10px 14px;background:rgba(255,255,255,0.02)">
                  <div class="small muted">INFERENCE LATENCY</div>
                  <div id="telLatency" style="font-size:22px;font-weight:700;color:#a78bfa;margin-top:2px">0 ms</div>
                  <div class="small muted">Time per frame</div>
                </div>
                <div class="card stat-card" style="padding:10px 14px;background:rgba(255,255,255,0.02)">
                  <div class="small muted">ACTIVE DETECTIONS</div>
                  <div id="telDets" style="font-size:22px;font-weight:700;color:#34d399;margin-top:2px">0</div>
                  <div class="small muted">AI objects in frame</div>
                </div>
                <div class="card stat-card" style="padding:10px 14px;background:rgba(255,255,255,0.02)">
                  <div class="small muted">ACTIVE TRACKS</div>
                  <div id="telTracks" style="font-size:22px;font-weight:700;color:#fbbf24;margin-top:2px">0</div>
                  <div class="small muted">ByteTrack instances</div>
                </div>
              </div>
            </div>

            <!-- Main Config Grid -->
            <div style="display:grid;grid-template-columns:1fr 1fr;gap:20px">
              <!-- Left Column: Model & Resolution -->
              <div class="stack" style="gap:20px">
                <!-- Card 1: Model Selection -->
                <div class="card">
                  <div class="card-head">
                    <h2>${icon("cpu")} 1. Detection Model & Weights</h2>
                  </div>
                  <div class="card-body stack" style="gap:14px">
                    <label class="stack gap-xs">
                      <span class="small bold">Select Installed Weights:</span>
                      <select id="cfgModelSelect" class="input">
                        ${models.map(m => `
                          <option value="${esc(m.filename)}" ${m.filename === mod.selected_file ? "selected" : ""}>
                            ${esc(m.display_label || `${m.filename} (${m.family} · ${m.dataset}) - ${m.role || "Object"}`)}
                          </option>
                        `).join("")}
                      </select>
                      <span class="small muted">Models discovered in <code>models/</code>. Drop custom logistics weights anytime.</span>
                    </label>

                    <!-- Model Capabilities & Logistics Note -->
                    <div style="background:rgba(99,102,241,0.06);border:1px solid rgba(99,102,241,0.25);border-radius:6px;padding:10px 12px">
                      <div class="row gap-xs" style="align-items:center;margin-bottom:4px">
                        <strong style="font-size:12px;color:#a5b4fc">Model Capabilities & Class Mapping:</strong>
                        <span class="badge brand" style="font-size:10px">COCO-80</span>
                      </div>
                      <div class="small muted" style="font-size:11px;line-height:1.4">
                        &bull; <strong>Mapped to Package:</strong> <code>suitcase</code>, <code>book</code>, <code>backpack</code>, <code>handbag</code><br>
                        &bull; <strong>Direct Physical Objects:</strong> <code>bottle</code>, <code>mobile phone</code>, <code>laptop</code>, <code>sports ball</code><br>
                        &bull; <strong>Important Limitation:</strong> COCO has no dedicated cardboard box class. Drop custom logistics weights (e.g. <code>logistics_yolo.onnx</code>) into <code>models/</code> for generic industrial brown boxes.
                      </div>
                    </div>

                    <div class="row gap" style="margin-top:2px;align-items:center;background:var(--surface-2);padding:10px 12px;border-radius:6px">
                      <span class="small muted">Inference Engine:</span>
                      <span class="badge glass">OpenCV DNN (C++ Native)</span>
                      <span class="right"></span>
                      <span class="small muted">Acceleration:</span>
                      <span class="badge brand">CPU / DirectML</span>
                    </div>
                  </div>
                </div>

                <!-- Card 2: Resolution & Frame Stride -->
                <div class="card">
                  <div class="card-head">
                    <h2>${icon("maximize")} 2. Input Resolution & Stride</h2>
                  </div>
                  <div class="card-body stack" style="gap:16px">
                    <div>
                      <div class="small bold" style="margin-bottom:6px">Inference Input Resolution:</div>
                      <div class="row gap-xs" id="cfgResPills">
                        ${[
                          { r: 416, label: "416p (Recommended)" },
                          { r: 640, label: "640p" },
                          { r: 960, label: "960p" },
                          { r: 1280, label: "1280p" }
                        ].map(item => `
                          <button type="button" class="btn sm ${item.r === activeRes ? "primary" : "ghost"}" data-res="${item.r}" style="flex:1">
                            ${item.label}
                          </button>
                        `).join("")}
                      </div>
                      <span class="small muted" style="display:block;margin-top:6px">
                        &bull; <strong>416p (Recommended)</strong>: Baseline speed (220ms, tested and verified)<br>
                        &bull; <strong>640p</strong>: Higher accuracy for carried packages and clear edges<br>
                        &bull; <strong>960p / 1280p</strong>: Small handheld items and fine-grained inspection
                      </span>
                    </div>

                    <div style="border-top:1px solid var(--border);padding-top:12px">
                      <div class="small bold" style="margin-bottom:6px">Inference Frequency (Frame Stride):</div>
                      <div class="row gap-xs" id="cfgStridePills">
                        ${[
                          { s: 1, label: "Every Frame (1x)" },
                          { s: 2, label: "Every 2nd Frame (2x) (Recommended)" },
                          { s: 3, label: "Every 3rd Frame (3x)" }
                        ].map(st => `
                          <button type="button" class="btn sm ${activeStride === st.s ? "primary" : "ghost"}" data-stride="${st.s}" style="flex:1;text-align:center">
                            ${st.label}
                          </button>
                        `).join("")}
                      </div>
                    </div>
                  </div>
                </div>
              </div>

              <!-- Right Column: Confidence & Tracking -->
              <div class="stack" style="gap:20px">
                <!-- Card 3: Confidence & Suppression -->
                <div class="card">
                  <div class="card-head">
                    <h2>${icon("sliders")} 3. Detection Thresholds & Classes</h2>
                  </div>
                  <div class="card-body stack" style="gap:16px">
                    <!-- Object-Only Mode Toggle -->
                    <div>
                      <span class="small bold">Virtual Line Counting Target:</span>
                      <div class="row gap-xs" style="margin-top:6px" id="cfgTargetModePills">
                        <button type="button" class="btn sm ${(activeTargetMode !== "all_entities") ? "primary" : "ghost"}" data-target-mode="objects_only" style="flex:1">
                          Objects Only (Exclude People) (Recommended)
                        </button>
                        <button type="button" class="btn sm ${(activeTargetMode === "all_entities") ? "primary" : "ghost"}" data-target-mode="all_entities" style="flex:1">
                          All Entities (Objects + People)
                        </button>
                      </div>
                      <div class="small muted" style="margin-top:4px">
                        &bull; <strong>Objects Only</strong>: People are detected for full-frame spatial context but <em>NEVER</em> trigger object counts or snapshots. Carried boxes/bottles are tracked and counted independently.
                      </div>
                    </div>

                    <div style="border-top:1px solid var(--border);padding-top:12px">
                      <div class="row">
                        <span class="small bold">Confidence Threshold:</span>
                        <span class="right"></span>
                        <span id="cfgConfBadge" class="badge brand" style="font-size:13px">${Math.round((det.confidence_floor || 0.25) * 100)}%</span>
                      </div>
                      <input type="range" id="cfgConfSlider" min="10" max="90" step="5" value="${Math.round((det.confidence_floor || 0.25) * 100)}" style="width:100%;margin-top:8px">
                      <div class="row small muted">
                        <span>10% (Sensitive)</span>
                        <span class="right"></span>
                        <span>90% (Strict)</span>
                      </div>
                    </div>

                    <div style="border-top:1px solid var(--border);padding-top:12px">
                      <div class="row">
                        <span class="small bold">NMS IoU Suppression:</span>
                        <span class="badge green" style="font-size:10px;margin-left:6px">Per-Class NMS Active</span>
                        <span class="right"></span>
                        <span id="cfgNmsBadge" class="badge glass" style="font-size:13px">${Math.round((det.nms_threshold || 0.45) * 100)}%</span>
                      </div>
                      <input type="range" id="cfgNmsSlider" min="20" max="75" step="5" value="${Math.round((det.nms_threshold || 0.45) * 100)}" style="width:100%;margin-top:8px">
                      <div class="small muted" style="margin-top:2px">
                        Class-aware NMS ensures person bounding boxes cannot suppress or absorb carried objects.
                      </div>
                    </div>

                    <div style="border-top:1px solid var(--border);padding-top:12px">
                      <span class="small bold">Active Target Classes:</span>
                      <div class="grid-2" style="display:grid;grid-template-columns:1fr 1fr;gap:8px;margin-top:8px">
                        ${["box / package", "bottle", "mobile phone", "book", "person"].map(cls => `
                          <label class="row gap-xs" style="cursor:pointer;font-size:13px">
                            <input type="checkbox" class="cfg-class-cb" value="${cls}" ${(det.allowed_classes || []).includes(cls) ? "checked" : ""}>
                            <span>${esc(cls)}</span>
                          </label>
                        `).join("")}
                      </div>
                    </div>
                  </div>
                </div>

                <!-- Card 4: Tracking & Motion Assistance -->
                <div class="card">
                  <div class="card-head">
                    <h2>${icon("activity")} 4. Class-Aware Tracking & Motion</h2>
                  </div>
                  <div class="card-body stack" style="gap:14px">
                    <label class="row gap-xs" style="align-items:flex-start;cursor:pointer">
                      <input type="checkbox" id="cfgClassAware" ${trk.class_aware !== false ? "checked" : ""} style="margin-top:3px">
                      <div>
                        <strong style="font-size:13px">Class-Aware Track Association (Recommended)</strong>
                        <div class="small muted">Penalizes and strictly rejects cross-class identity switches (e.g. prevents moving person tracks from snapping onto stationary package boxes).</div>
                      </div>
                    </label>

                    <label class="row gap-xs" style="align-items:flex-start;cursor:pointer;border-top:1px solid var(--border);padding-top:10px">
                      <input type="checkbox" id="cfgMotionEnabled" ${mot.enabled ? "checked" : ""} style="margin-top:3px">
                      <div>
                        <strong style="font-size:13px">MOG2 Motion Analysis Assistance</strong>
                        <div class="small muted">Foreground activity verification only. <em>Never promotes unmatched motion blobs to package identities.</em></div>
                      </div>
                    </label>

                    <div class="row gap" style="border-top:1px solid var(--border);padding-top:10px;align-items:center">
                      <div style="flex:1">
                        <span class="small bold">Track Memory Buffer:</span>
                        <div class="small muted">Retain coasting tracks (sec)</div>
                      </div>
                      <select id="cfgTrackAge" class="input sm" style="width:90px">
                        <option value="0.8" ${trk.max_age_seconds === 0.8 ? "selected" : ""}>0.8s</option>
                        <option value="1.2" ${trk.max_age_seconds === 1.2 ? "selected" : ""}>1.2s</option>
                        <option value="1.5" ${trk.max_age_seconds === 1.5 || !trk.max_age_seconds ? "selected" : ""}>1.5s (Recommended)</option>
                        <option value="2.0" ${trk.max_age_seconds === 2.0 ? "selected" : ""}>2.0s</option>
                      </select>
                    </div>
                  </div>
                </div>
              </div>
            </div>

            <div class="small muted" style="text-align:center;padding:12px 0 24px 0">
              Changes applied above are hot-reloaded into the running test runner within 500ms without restarting the service.
            </div>
          </div>
        `;

        // Event bindings
        const confSlider = $("#cfgConfSlider", container);
        const confBadge = $("#cfgConfBadge", container);
        if (confSlider && confBadge) {
          confSlider.oninput = () => { confBadge.textContent = `${confSlider.value}%`; };
        }

        const nmsSlider = $("#cfgNmsSlider", container);
        const nmsBadge = $("#cfgNmsBadge", container);
        if (nmsSlider && nmsBadge) {
          nmsSlider.oninput = () => { nmsBadge.textContent = `${nmsSlider.value}%`; };
        }

        // Resolution pills
        $$("#cfgResPills button", container).forEach(btn => {
          btn.onclick = () => {
            $$("#cfgResPills button", container).forEach(b => {
              b.classList.remove("primary");
              b.classList.add("ghost");
            });
            btn.classList.add("primary");
            btn.classList.remove("ghost");
            activeRes = parseInt(btn.dataset.res, 10);
          };
        });

        // Target mode pills
        $$("#cfgTargetModePills button", container).forEach(btn => {
          btn.onclick = () => {
            $$("#cfgTargetModePills button", container).forEach(b => {
              b.classList.remove("primary");
              b.classList.add("ghost");
            });
            btn.classList.add("primary");
            btn.classList.remove("ghost");
            activeTargetMode = btn.dataset.targetMode;
          };
        });

        // Stride pills
        $$("#cfgStridePills button", container).forEach(btn => {
          btn.onclick = () => {
            $$("#cfgStridePills button", container).forEach(b => {
              b.classList.remove("primary");
              b.classList.add("ghost");
            });
            btn.classList.add("primary");
            btn.classList.remove("ghost");
            activeStride = parseInt(btn.dataset.stride, 10);
          };
        });

        const collectConfig = () => {
          return {
            model: {
              selected_file: $("#cfgModelSelect", container).value,
              architecture: "yolox",
              device: "cpu",
            },
            detection: {
              target_mode: activeTargetMode,
              input_size: activeRes,
              confidence_floor: parseFloat($("#cfgConfSlider", container).value) / 100.0,
              nms_threshold: parseFloat($("#cfgNmsSlider", container).value) / 100.0,
              frame_stride: activeStride,
              allowed_classes: Array.from($$(".cfg-class-cb:checked", container)).map(cb => cb.value),
            },
            roi: cfg.roi || { enabled: false, polygon: [] },
            tracking: {
              class_aware: $("#cfgClassAware", container).checked,
              high_threshold: 0.35,
              low_threshold: 0.15,
              min_hits: 2,
              max_age_seconds: parseFloat($("#cfgTrackAge", container).value),
            },
            motion: {
              enabled: $("#cfgMotionEnabled", container).checked,
            },
            crossing: cfg.crossing || { min_hits: 3, min_side_dwell: 2, min_displacement: 35.0 },
          };
        };

        // Apply config
        $("#btnApplyConfig", container).onclick = async (e) => {
          const btn = e.currentTarget;
          busy(btn, true, "Applying");
          try {
            const newCfg = collectConfig();
            await api("/api/test/config", { config: newCfg });
            toast("AI Configuration hot-reloaded successfully!");
          } catch (err) {
            toast("To enable live hot-reloading, please restart 'Animesha Edge Server' in services.msc (" + err.message + ")", "bad");
          } finally {
            busy(btn, false);
          }
        };

        // Load Profile
        $("#btnLoadProfile", container).onclick = async (e) => {
          const profName = $("#cfgProfileDropdown", container).value;
          if (!profName) return;
          const btn = e.currentTarget;
          busy(btn, true, "Loading");
          try {
            await api("/api/test/profiles/load", { name: profName });
            toast(`Profile '${profName}' loaded and applied!`);
            await renderConfigTab();
          } catch (err) {
            toast(err.message, "bad");
          } finally {
            busy(btn, false);
          }
        };

        // Save New Profile
        $("#btnSaveNewProfile", container).onclick = async (e) => {
          const name = prompt("Enter a name for this experiment profile (e.g. 'High-Res YOLOX 640p'):");
          if (!name || !name.trim()) return;
          const btn = e.currentTarget;
          busy(btn, true, "Saving");
          try {
            const newCfg = collectConfig();
            await api("/api/test/profiles/save", { name: name.trim(), config: newCfg });
            toast(`Profile '${name.trim()}' saved!`);
            await renderConfigTab();
          } catch (err) {
            toast(err.message, "bad");
          } finally {
            busy(btn, false);
          }
        };

        // Reset to Defaults
        $("#btnResetDefaults", container).onclick = async () => {
          if (!confirm("Reset all test parameters to default baseline (YOLOX 416p)?")) return;
          try {
            await api("/api/test/profiles/load", { name: "Baseline YOLOX (416p)" });
            toast("Reset to default baseline!");
            await renderConfigTab();
          } catch (err) {
            toast(err.message, "bad");
          }
        };

      } catch (err) {
        container.innerHTML = `<div class="callout bad" style="margin:20px">${esc(err.message)}</div>`;
      }
    };

    // Load and render Item Category Cards & Enrolled Products
    const loadItemsTiles = async () => {
      const container = $("#testItemsTiles", el);
      if (!container) return;
      try {
        const data = await api("/api/test/items");
        const products = data.products || [];
        const items = data.items || [];
        const untaggedList = data.untagged || [];
        const total = data.total_events || 0;
        const matchedCnt = data.matched_count || 0;
        const untaggedCnt = data.untagged_count || 0;

        if (!total && !products.length && !items.length) {
          container.innerHTML = `<div class="empty muted small" style="padding:32px;text-align:center;grid-column:1/-1">No items have been counted yet. Start test mode to track and detect packages crossing the line.</div>`;
          return;
        }

        let html = `
          <!-- Summary Metrics Banner -->
          <div style="grid-column:1/-1;background:var(--surface-2);border:1px solid var(--border);border-radius:8px;padding:12px 16px;display:flex;gap:20px;align-items:center;flex-wrap:wrap;margin-bottom:6px">
            <div>
              <span class="small muted">Total Traversed Items:</span>
              <strong style="margin-left:6px;font-size:16px">${total}</strong>
            </div>
            <div style="height:20px;width:1px;background:var(--border)"></div>
            <div>
              <span class="small muted">Matched Enrolled Products:</span>
              <span class="badge green" style="margin-left:6px;font-size:12px">● ${matchedCnt} Matched</span>
            </div>
            <div style="height:20px;width:1px;background:var(--border)"></div>
            <div>
              <span class="small muted">Untagged Objects:</span>
              <span class="badge warn" style="margin-left:6px;font-size:12px">▲ ${untaggedCnt} Untagged</span>
            </div>
            <span class="right"></span>
            <button class="btn sm primary" id="btnEnrolFromTest" style="font-size:12px">${icon("plus")} Enrol New Product Tag</button>
          </div>
        `;

        // 1. Enrolled Customer Products & Untagged Cards
        if (products.length) {
          html += `
            <div style="grid-column:1/-1;margin-top:10px;margin-bottom:4px">
              <h3 style="font-size:15px;margin:0;font-weight:650">Customer Products & Inventory Count</h3>
              <div class="sub muted small">Physical objects matched against customer enrolled items and multi-angle tags.</div>
            </div>
          `;
          html += products.map((p) => {
            const isUntagged = p.name === "Untagged" || p.status === "untagged";
            const sampleImg = p.latest_crop ? media(p.latest_crop) : (p.latest_snapshot ? media(p.latest_snapshot) : "");
            const isSelected = filterProduct === p.name;
            const badgeClass = isUntagged ? "warn" : "green";
            const badgeText = isUntagged ? "Untagged" : "Enrolled Product";

            return `
              <div class="card tile ${isSelected ? "selected" : ""}" data-product-name="${esc(p.name)}" style="cursor:pointer;transition:border-color 0.2s,transform 0.2s;${isSelected ? "border:2px solid #10b981;background:rgba(16,185,129,0.06)" : ""}">
                <div class="pic" style="aspect-ratio:1.2;background:var(--surface-3);position:relative;overflow:hidden">
                  ${sampleImg ? `<img src="${sampleImg}" loading="lazy" onerror="this.remove()" title="Click to view full screen" data-zoom-img>` : ""}
                  <div class="ph">${icon("box")}</div>
                  <div class="tl"><span class="badge ${badgeClass}">${badgeText}</span></div>
                  <div class="tr"><span class="badge" style="background:rgba(15,23,42,0.8);color:#fff;backdrop-filter:blur(4px);border:1px solid rgba(255,255,255,0.18);font-size:11.5px">${p.total} total</span></div>
                  ${sampleImg ? `<button type="button" class="btn sm icon-only pic-zoom-btn" data-zoom-btn title="View full screen snapshot">${icon("expand")}</button>` : ""}
                </div>
                <div class="info" style="padding:12px 14px">
                  <div class="t" style="font-weight:700;font-size:15px;color:${isUntagged ? "#f59e0b" : "#34d399"}">${esc(p.name)}</div>
                  <div class="stats" style="margin-top:6px;display:flex;gap:12px;font-size:13px">
                    <span><b style="color:#4ade80">${p.in}</b> in</span>
                    <span><b style="color:#38bdf8">${p.out}</b> out</span>
                    <span><b style="color:#a78bfa">${p.net ?? (p.in - p.out)}</b> net</span>
                  </div>
                  <div class="s muted small" style="margin-top:6px">Last seen ${ago(p.last_seen)}</div>
                </div>
                <div class="acts" style="padding:0 14px 14px">
                  <button class="btn sm ${isSelected ? "primary" : "ghost"} filter-prod-btn" style="width:100%">${isSelected ? icon("check") + "Filtering Crossings" : "Filter Crossings (" + p.total + ")"}</button>
                </div>
              </div>
            `;
          }).join("");
        }

        // 2. Untagged Captured Crops (1-Click Enrolment Strip)
        if (untaggedList.length) {
          html += `
            <div style="grid-column:1/-1;margin-top:20px;border-top:1px solid var(--border);padding-top:16px">
              <div class="row between wrap" style="align-items:center;margin-bottom:8px">
                <div>
                  <h3 style="font-size:15px;margin:0;font-weight:650">Untagged Objects Captured (1-Click Enrolment)</h3>
                  <div class="sub muted small">These physical items crossed the line but didn't match any enrolled product. Click "Enrol Tag" to register them into your inventory.</div>
                </div>
                <span class="badge warn">${untaggedList.length} recent untagged</span>
              </div>
              <div class="row wrap gap" style="margin-top:10px">
                ${untaggedList.slice(0, 8).map(u => `
                  <div style="background:var(--surface-2);border:1px solid var(--border);border-radius:8px;padding:8px;display:flex;flex-direction:column;align-items:center;width:140px;gap:6px">
                    <img src="${media(u.crop || u.snapshot)}" style="width:120px;height:90px;object-fit:cover;border-radius:6px;cursor:pointer" onclick="openImageViewer({src:'${media(u.snapshot || u.crop)}', title:'Untagged Object #${u.track_id}', sub:'AI Class: ${u.label}'})" title="Click to view">
                    <span class="badge glass" style="font-size:11px">#${u.track_id} ${esc(u.label)}</span>
                    <button class="btn xs primary btn-enrol-crop" data-crop-url="${esc(u.crop || u.snapshot)}" data-label="${esc(u.label)}" style="width:100%;font-size:11px">
                      ${icon("plus")} Enrol Tag
                    </button>
                  </div>
                `).join("")}
              </div>
            </div>
          `;
        }

        // 3. Generic AI Detector Categories (COCO Classes)
        if (items.length) {
          html += `
            <div style="grid-column:1/-1;margin-top:20px;border-top:1px solid var(--border);padding-top:16px">
              <h3 style="font-size:14px;margin:0;font-weight:600;color:var(--text-muted)">Raw AI Detection Categories (COCO Vision)</h3>
              <div class="sub muted small" style="margin-bottom:12px">Spatial detections from the underlying vision model before product matching.</div>
              <div class="row wrap gap-xs">
                ${items.map(it => `
                  <button class="btn sm ${filterCategory === it.label ? "primary" : "ghost"} btn-filter-cat" data-cat="${esc(it.label)}" style="font-size:12px">
                    ${esc(it.label)}: <strong>${it.total}</strong> (${it.in} in / ${it.out} out)
                  </button>
                `).join("")}
              </div>
            </div>
          `;
        }

        container.innerHTML = html;

        // Button handlers
        $("#btnEnrolFromTest", container)?.addEventListener("click", () => {
          enrolItemDialog("", null, () => {
            loadItemsTiles();
            loadEventsTable();
          });
        });

        $$(".btn-enrol-crop", container).forEach(b => {
          b.onclick = (e) => {
            e.stopPropagation();
            const cropUrl = b.dataset.cropUrl;
            enrolItemDialog("", null, () => {
              loadItemsTiles();
              loadEventsTable();
            }, cropUrl);
          };
        });

        $$("[data-product-name]", container).forEach(card => {
          const pName = card.dataset.productName;
          card.onclick = (e) => {
            if (e.target.closest("[data-zoom-btn]")) return;
            filterProduct = (filterProduct === pName) ? "" : pName;
            filterCategory = "";
            eventPage = 1;
            loadItemsTiles();
            loadEventsTable();
          };
        });

        $$(".btn-filter-cat", container).forEach(b => {
          b.onclick = () => {
            const cat = b.dataset.cat;
            filterCategory = (filterCategory === cat) ? "" : cat;
            filterProduct = "";
            eventPage = 1;
            loadItemsTiles();
            loadEventsTable();
          };
        });

        $$("[data-zoom-btn]", container).forEach(btn => {
          btn.onclick = (e) => {
            e.stopPropagation();
            const card = btn.closest("[data-product-name]");
            const pName = card?.dataset.productName || "Product";
            const img = card?.querySelector("img");
            if (img && img.src) {
              openImageViewer({
                src: img.src,
                title: `Product: ${pName}`,
                sub: "Latest crossing evidence"
              });
            }
          };
        });

      } catch (err) {
        container.innerHTML = `<div class="callout bad">${esc(err.message)}</div>`;
      }
    };

    // Load and render Paginated Crossing Events Table
    const loadEventsTable = async () => {
      const container = $("#paginatedEventsSection", el);
      if (!container) return;

      container.innerHTML = `
        <div class="row" style="gap:10px;margin-bottom:14px;align-items:center;flex-wrap:nowrap">
          <input type="text" id="eventSearchInput" placeholder="Search track #, product, or category..." value="${esc(filterSearch)}" style="height:34px;width:240px;font-size:12.5px;flex-shrink:0" class="input sm">
          
          <select id="eventStatusSelect" class="input sm" style="height:34px;width:170px;font-size:12.5px;flex-shrink:0">
            <option value="">All Inventory Status</option>
            <option value="matched" ${filterStatus === "matched" ? "selected" : ""}>Enrolled Products</option>
            <option value="untagged" ${filterStatus === "untagged" ? "selected" : ""}>Untagged Objects</option>
          </select>

          <select id="eventCatSelect" class="input sm" style="height:34px;width:160px;font-size:12.5px;flex-shrink:0">
            <option value="">All Categories</option>
            <option value="box / package" ${filterCategory === "box / package" ? "selected" : ""}>box / package</option>
            <option value="bottle" ${filterCategory === "bottle" ? "selected" : ""}>bottle</option>
            <option value="backpack" ${filterCategory === "backpack" ? "selected" : ""}>backpack</option>
            <option value="handbag" ${filterCategory === "handbag" ? "selected" : ""}>handbag</option>
            <option value="suitcase" ${filterCategory === "suitcase" ? "selected" : ""}>suitcase</option>
          </select>

          <select id="eventDirSelect" class="input sm" style="height:34px;width:150px;font-size:12.5px;flex-shrink:0">
            <option value="">All Directions</option>
            <option value="in" ${filterDirection === "in" ? "selected" : ""}>IN (A &rarr; B)</option>
            <option value="out" ${filterDirection === "out" ? "selected" : ""}>OUT (B &rarr; A)</option>
          </select>

          <button class="btn sm ghost" id="btnFilterSearch" style="height:34px;white-space:nowrap">${icon("search")}Search</button>
          ${(filterProduct || filterStatus || filterCategory || filterDirection || filterSearch) ? `<button class="btn sm ghost" id="btnClearInlineFilters" style="height:34px;white-space:nowrap">Clear</button>` : ""}
        </div>

        <div id="eventsTableBodyWrap">
          <div class="muted small" style="padding:20px;text-align:center">Loading events...</div>
        </div>
      `;

      // Event handlers for filter inputs
      const searchInput = $("#eventSearchInput", container);
      searchInput.onkeydown = (e) => {
        if (e.key === "Enter") {
          filterSearch = searchInput.value.trim();
          eventPage = 1;
          fetchEventsData();
        }
      };

      $("#btnFilterSearch", container)?.addEventListener("click", () => {
        filterSearch = searchInput.value.trim();
        eventPage = 1;
        fetchEventsData();
      });

      $("#btnClearInlineFilters", container)?.addEventListener("click", () => {
        filterProduct = "";
        filterStatus = "";
        filterCategory = "";
        filterDirection = "";
        filterSearch = "";
        eventPage = 1;
        loadEventsTable();
        if (activeTab === "items") loadItemsTiles();
      });

      $("#eventStatusSelect", container).onchange = (e) => {
        filterStatus = e.target.value;
        eventPage = 1;
        fetchEventsData();
      };

      $("#eventCatSelect", container).onchange = (e) => {
        filterCategory = e.target.value;
        eventPage = 1;
        fetchEventsData();
        if (activeTab === "items") loadItemsTiles();
      };

      $("#eventDirSelect", container).onchange = (e) => {
        filterDirection = e.target.value;
        eventPage = 1;
        fetchEventsData();
      };

      await fetchEventsData();
    };

    const fetchEventsData = async () => {
      const tableWrap = $("#eventsTableBodyWrap", el);
      if (!tableWrap) return;

      try {
        const query = new URLSearchParams({
          page: eventPage,
          limit: eventLimit,
          product: filterProduct,
          status: filterStatus,
          label: filterCategory,
          direction: filterDirection,
          search: filterSearch,
          order: sortOrder,
        });

        const data = await api(`/api/test/events?${query.toString()}`);
        totalEvents = data.total || 0;
        totalPages = data.pages || 1;
        eventPage = data.page || 1;

        if (!data.events || !data.events.length) {
          tableWrap.innerHTML = `
            <div class="empty muted small" style="padding:32px;text-align:center">
              No crossing events match your filters.
              ${(filterProduct || filterStatus || filterCategory || filterDirection || filterSearch) ? `<div style="margin-top:8px"><button class="btn sm ghost" id="btnResetTableFilters">Clear Filters</button></div>` : ""}
            </div>
          `;
          $("#btnResetTableFilters", tableWrap)?.addEventListener("click", () => {
            filterProduct = "";
            filterStatus = "";
            filterCategory = "";
            filterDirection = "";
            filterSearch = "";
            eventPage = 1;
            loadEventsTable();
          });
          return;
        }

        const startIdx = (eventPage - 1) * eventLimit + 1;
        const endIdx = Math.min(eventPage * eventLimit, totalEvents);

        tableWrap.innerHTML = `
          <div class="table-wrap">
            <table class="table sm" style="width:100%">
              <thead>
                <tr>
                  <th style="width:68px">Snapshot</th>
                  <th style="width:58px">Crop</th>
                  <th id="thSortTime" style="cursor:pointer;user-select:none;white-space:nowrap" title="Click to change timestamp sorting">
                    <span style="display:inline-flex;align-items:center;gap:4px">
                      Timestamp <span style="font-size:11px;color:#818cf8">${sortOrder === "asc" ? "▲ Oldest" : "▼ Newest"}</span>
                    </span>
                  </th>
                  <th>Track #</th>
                  <th>Enrolled Product</th>
                  <th>AI Detection</th>
                  <th>Match Similarity</th>
                  <th>Direction</th>
                  <th style="text-align:right">Action</th>
                </tr>
              </thead>
              <tbody>
                ${data.events.map((ev, idx) => {
                  const snapSrc = ev.snapshot ? media(ev.snapshot) : "";
                  const cropSrc = ev.crop ? media(ev.crop) : "";
                  const isOut = ev.direction === "out";
                  const dirBadge = isOut
                    ? `<span class="badge info" style="font-weight:600">${icon("out")}OUT</span>`
                    : `<span class="badge ok" style="font-weight:600">${icon("in")}IN</span>`;
                  const isMatched = ev.match_status === "matched" && ev.product_name && ev.product_name !== "Untagged";
                  const prodBadge = isMatched
                    ? `<span class="badge green" style="font-weight:600;font-size:12px">${esc(ev.product_name)}</span>`
                    : `<span class="badge warn" style="font-weight:600;font-size:12px">[Untagged]</span>`;

                  const simText = isMatched
                    ? `<strong style="color:#10b981">${Math.round(ev.match_similarity * 100)}%</strong> <span class="small muted">(${esc(ev.matched_angle || "angle")})</span>`
                    : `<span class="muted small">No match</span>`;

                  return `
                    <tr>
                      <td style="padding:4px 6px">
                        ${snapSrc
                          ? `<img src="${snapSrc}" class="thumb clickable" data-ev-zoom="${idx}" style="width:58px;height:38px;object-fit:cover;border-radius:4px;border:1px solid rgba(255,255,255,0.18);display:block;cursor:pointer" loading="lazy" title="Click to view full screen snapshot">`
                          : `<span class="muted small">-</span>`
                        }
                      </td>
                      <td style="padding:4px 6px">
                        ${cropSrc
                          ? `<img src="${cropSrc}" class="thumb clickable" onclick="openImageViewer({src:'${cropSrc}', title:'Object Crop #${ev.track_id}', sub:'${esc(ev.product_name || ev.label)}'})" style="width:38px;height:38px;object-fit:cover;border-radius:4px;border:1px solid rgba(255,255,255,0.15);display:block;cursor:pointer" loading="lazy" title="Click to view crop">`
                          : `<span class="muted small">-</span>`
                        }
                      </td>
                      <td class="muted" style="white-space:nowrap">${esc(ev.created_at || ev.time)}</td>
                      <td><strong style="color:#818cf8">#${esc(ev.track_id)}</strong></td>
                      <td>${prodBadge}</td>
                      <td><span class="badge glass" style="font-size:12px">${esc(ev.label || "object")}</span> <span class="small muted">${Math.round(ev.score * 100)}%</span></td>
                      <td>${simText}</td>
                      <td>${dirBadge}</td>
                      <td style="text-align:right;white-space:nowrap">
                        ${!isMatched ? `
                          <button class="btn xs primary btn-row-enrol" data-crop="${esc(ev.crop || ev.snapshot)}" data-label="${esc(ev.label)}" title="Enrol this untagged crop as a product tag">
                            ${icon("plus")} Enrol
                          </button>
                        ` : ""}
                        ${snapSrc ? `<button class="btn sm icon-only ghost" data-ev-zoom="${idx}" title="Open full screen snapshot">${icon("expand")}</button>` : ""}
                      </td>
                    </tr>
                  `;
                }).join("")}
              </tbody>
            </table>
          </div>

          <div class="row between" style="margin-top:14px;padding-top:12px;border-top:1px solid var(--line);align-items:center">
            <span class="muted small">
              Showing <strong>${startIdx}</strong> &ndash; <strong>${endIdx}</strong> of <strong>${totalEvents}</strong> events
            </span>

            <div class="row" style="gap:16px;align-items:center">
              <div class="row gap-xs" style="align-items:center">
                <span class="muted small" style="white-space:nowrap">Per page:</span>
                <select id="eventLimitSelect" class="input sm" style="height:30px;width:66px;font-size:12px;padding:2px 6px">
                  <option value="10" ${eventLimit === 10 ? "selected" : ""}>10</option>
                  <option value="15" ${eventLimit === 15 ? "selected" : ""}>15</option>
                  <option value="25" ${eventLimit === 25 ? "selected" : ""}>25</option>
                  <option value="50" ${eventLimit === 50 ? "selected" : ""}>50</option>
                </select>
              </div>

              <div class="row gap-xs" style="align-items:center">
                <button class="btn sm ghost" id="btnFirstPage" ${eventPage <= 1 ? "disabled" : ""} title="First Page">&laquo;</button>
                <button class="btn sm ghost" id="btnPrevPage" ${eventPage <= 1 ? "disabled" : ""}>&lsaquo; Prev</button>
                <span class="small" style="padding:0 8px;white-space:nowrap">Page <strong>${eventPage}</strong> of <strong>${totalPages}</strong></span>
                <button class="btn sm ghost" id="btnNextPage" ${eventPage >= totalPages ? "disabled" : ""}>Next &rsaquo;</button>
                <button class="btn sm ghost" id="btnLastPage" ${eventPage >= totalPages ? "disabled" : ""} title="Last Page">&raquo;</button>
              </div>
            </div>
          </div>
        `;

        // Row enrol buttons
        $$(".btn-row-enrol", tableWrap).forEach(b => {
          b.onclick = (e) => {
            e.stopPropagation();
            const cropUrl = b.dataset.crop;
            enrolItemDialog("", null, () => {
              fetchEventsData();
              loadItemsTiles();
            }, cropUrl);
          };
        });

        // Timestamp sort toggle
        $("#thSortTime", tableWrap)?.addEventListener("click", () => {
          sortOrder = (sortOrder === "desc" ? "asc" : "desc");
          eventPage = 1;
          fetchEventsData();
        });

        // Per page selector beside pagination controls
        $("#eventLimitSelect", tableWrap)?.addEventListener("change", (e) => {
          eventLimit = parseInt(e.target.value, 10) || 10;
          eventPage = 1;
          fetchEventsData();
        });

        // Pagination buttons
        $("#btnFirstPage", tableWrap)?.addEventListener("click", () => {
          if (eventPage > 1) { eventPage = 1; fetchEventsData(); }
        });
        $("#btnPrevPage", tableWrap)?.addEventListener("click", () => {
          if (eventPage > 1) { eventPage--; fetchEventsData(); }
        });
        $("#btnNextPage", tableWrap)?.addEventListener("click", () => {
          if (eventPage < totalPages) { eventPage++; fetchEventsData(); }
        });
        $("#btnLastPage", tableWrap)?.addEventListener("click", () => {
          if (eventPage < totalPages) { eventPage = totalPages; fetchEventsData(); }
        });

        // Zoom handlers for snapshots
        const eventImages = data.events.filter(e => e.snapshot).map(e => ({
          src: media(e.snapshot),
          label: `#${e.track_id} ${e.label} (${e.direction.toUpperCase()})`,
          sub: `Crossing Direction: ${e.direction === "in" ? "IN (A -> B)" : "OUT (B -> A)"} · Timestamp: ${e.created_at || e.time}`
        }));

        $$("[data-ev-zoom]", tableWrap).forEach((btn) => {
          const idx = parseInt(btn.dataset.evZoom, 10);
          btn.onclick = (e) => {
            e.stopPropagation();
            const targetEv = data.events[idx];
            if (!targetEv || !targetEv.snapshot) return;
            const foundIdx = eventImages.findIndex(im => im.src.includes(encodeURIComponent(targetEv.snapshot)) || im.src.includes(targetEv.snapshot));
            openImageViewer({
              images: eventImages,
              initialIndex: foundIdx >= 0 ? foundIdx : 0,
              title: `Crossing Event #${targetEv.track_id} (${targetEv.label})`,
              sub: `Direction: ${targetEv.direction.toUpperCase()} · Time: ${targetEv.created_at || targetEv.time}`
            });
          };
        });

      } catch (err) {
        tableWrap.innerHTML = `<div class="callout bad">${esc(err.message)}</div>`;
      }
    };

    const updateCounts = (c) => {
      if (!c) return;
      const sUnique = $("#statUnique", el);
      const sTotal = $("#statTotal", el);
      const sIn = $("#statIn", el);
      const sOut = $("#statOut", el);
      const sActive = $("#statActiveTracks", el);
      const sFps = $("#fpsBadge", el);
      const sDet = $("#statDetFps", el);

      if (sUnique) sUnique.textContent = c.unique ?? 0;
      if (sTotal) sTotal.textContent = c.total ?? 0;
      if (sIn) sIn.textContent = c.in ?? 0;
      if (sOut) sOut.textContent = c.out ?? 0;
      if (sActive) sActive.textContent = c.active_tracks ?? 0;
      if (sFps) sFps.textContent = `${(c.fps || 0).toFixed(1)} FPS`;
      if (sDet) sDet.textContent = `${(c.det_fps || 0).toFixed(1)} fps`;

      const recentEl = $("#recentEventsList", el);
      if (recentEl) {
        if (c.recent && c.recent.length > 0) {
          recentEl.innerHTML = `<table class="table sm" style="width:100%">
            <thead><tr><th>Snapshot</th><th>Time</th><th>Track</th><th>Product / Object</th><th>Direction</th></tr></thead>
            <tbody>
              ${c.recent.slice().reverse().map(ev => `
                <tr>
                  <td style="width:58px;padding:4px">
                    ${ev.snapshot ? `<img src="${media(ev.snapshot)}" style="width:52px;height:34px;object-fit:cover;border-radius:4px;cursor:pointer;border:1px solid rgba(255,255,255,0.2)" onclick="openImageViewer({src:'${media(ev.snapshot)}', title:'Crossing #${esc(ev.track_id)} (${esc(ev.product_name || ev.label || "object")})', sub:'Direction: ${esc(ev.direction.toUpperCase())}'})" alt="Snapshot" title="Click to view snapshot">` : `<span class="muted small">-</span>`}
                  </td>
                  <td class="muted">${esc(ev.time)}</td>
                  <td><strong>#${esc(ev.track_id)}</strong></td>
                  <td>
                    ${ev.match_status === "matched" && ev.product_name && ev.product_name !== "Untagged"
                      ? `<span class="badge green" style="font-size:11px" title="Similarity: ${Math.round((ev.similarity || 0)*100)}%">${esc(ev.product_name)}</span> <span class="small muted">(${esc(ev.label || "object")})</span>`
                      : `<span class="badge warn" style="font-size:11px">[Untagged]</span> <span class="small muted">${esc(ev.label || "object")}</span>`
                    }
                  </td>
                  <td><span class="badge ${ev.direction === "in" ? "green" : "sky"}">${esc(ev.direction.toUpperCase())}</span></td>
                </tr>
              `).join("")}
            </tbody>
          </table>`;
        } else {
          recentEl.innerHTML = `<div class="empty muted small" style="padding:24px;text-align:center">No crossings recorded in this session yet.</div>`;
        }
      }
    };

    await render();

    timer = setInterval(async () => {
      try {
        if (activeTab === "live") {
          const counts = await api("/api/test/counts");
          updateCounts(counts);
        } else if (activeTab === "config") {
          const counts = await api("/api/test/counts");
          updateConfigTelemetry(counts);
        }
      } catch (_) {}
    }, 600);

    return () => {
      if (timer) clearInterval(timer);
    };
  };

  PAGES.settings = async (el) => {

  let tab = new URLSearchParams(location.hash.split("?")[1]).get("tab") || "site";

  const draw = async () => {

    const { settings } = await api("/api/settings");

    el.innerHTML = `<div class="tabs">${[["site", "Site"], ["s2t", "Stock2Track"], ["remote", "Remote access"], ["security", "Security"], ["system", "System"]].map(([k, l]) =>

      `<button class="${tab === k ? "on" : ""}" data-tab="${k}">${l}</button>`).join("")}</div><div id="setBody" style="max-width:920px"></div>`;

    $$("[data-tab]", el).forEach((b) => b.onclick = () => { tab = b.dataset.tab; draw(); });

    const body = $("#setBody", el);

    if (tab === "site") siteTab(body, settings);

    else if (tab === "s2t") await s2tTab(body, settings);

    else if (tab === "remote") await remoteTab(body, settings);

    else if (tab === "security") securityTab(body);

    else await systemTab(body);

  };

  function saveBar(body, collect, after) {

    const bar = document.createElement("div");

    bar.className = "row"; bar.style.marginTop = "16px";

    bar.innerHTML = `<span class="right"></span><button class="btn primary">Save</button>`;

    body.append(bar);

    $("button", bar).onclick = async (e) => {

      const lineVal = editor.value();

      if (!lineVal) {

        toast("Please draw a line or select a preset before saving", "warn");

        return;

      }

      busy(e.currentTarget, true, "Saving");

      try { await api("/api/settings", { settings: collect() }); toast("Settings saved"); after && after(); }

      catch (err) { toast(err.message, "bad"); }

      busy(e.currentTarget, false);

    };

  }

  function siteTab(body, s) {

    body.innerHTML = `<div class="stack">

      <div class="card">
        <div class="card-head">
          <h2>Operating Mode</h2>
          <span class="badge ${s["mode.operating"] === "test" ? "amber" : "green"}">${s["mode.operating"] === "test" ? "Test Mode Active" : "Production Mode Active"}</span>
        </div>
        <div class="card-body stack">
          <p class="muted">Select whether Animesha runs in standard conveyor-belt production mode or independent AI test mode for office desk / room verification.</p>
          <div class="grid-2" style="display:grid;grid-template-columns:1fr 1fr;gap:12px;margin-top:8px">
            <label style="display:flex;align-items:flex-start;gap:12px;padding:14px;border:1px solid var(--border);border-radius:8px;background:${s["mode.operating"] !== "test" ? "rgba(16,185,129,0.08)" : "transparent"};cursor:pointer">
              <input type="radio" name="opMode" value="production" ${s["mode.operating"] !== "test" ? "checked" : ""}>
              <div>
                <strong>Production Mode (Conveyor Belt)</strong>
                <div class="small muted" style="margin-top:4px">Optical flow moving belt detection, delivery batches, and Stock2Track synchronization.</div>
              </div>
            </label>
            <label style="display:flex;align-items:flex-start;gap:12px;padding:14px;border:1px solid var(--border);border-radius:8px;background:${s["mode.operating"] === "test" ? "rgba(245,158,11,0.08)" : "transparent"};cursor:pointer">
              <input type="radio" name="opMode" value="test" ${s["mode.operating"] === "test" ? "checked" : ""}>
              <div>
                <strong>Test Mode (AI Object Detection)</strong>
                <div class="small muted" style="margin-top:4px">Independent YOLOX object detection (boxes, packages, bottles, phones) & bidirectional virtual-line counting without any belt.</div>
              </div>
            </label>
          </div>
        </div>
      </div>
      <div class="card"><div class="card-head"><h2>This site</h2></div><div class="card-body grid-form">

        <label class="field"><span>Site name</span><input type="text" id="sName" value="${esc(s["site.name"])}" placeholder="Gayathri — MG Road"></label>

        <label class="field"><span>Opens</span><input type="time" id="sOpen" value="${esc(s["site.open_time"] || "09:00")}"></label>

        <label class="field"><span>Closes</span><input type="time" id="sClose" value="${esc(s["site.close_time"] || "21:00")}"></label></div></div>

      <div class="card"><div class="card-head"><h2>Unique visitors</h2></div><div class="card-body stack">

        <label class="switch"><input type="checkbox" id="sUnique" ${s["site.unique_visitor_tracking"] === "1" ? "checked" : ""}><span>Count distinct visitors per day</span></label>

        <div class="callout warn">${icon("shield")}<div>This recognises the faces of visitors who have not opted in, for the day only: at closing the day's number is kept and every face picture and template behind it is deleted. It is biometric processing under the DPDP Act 2023 — put up a privacy notice at the entrance before switching it on.</div></div></div></div></div>`;

    saveBar(body, () => ({ "mode.operating": $("input[name='opMode']:checked", body)?.value || "production",
      "site.name": $("#sName").value.trim(), "site.open_time": $("#sOpen").value, "site.close_time": $("#sClose").value,

      "site.unique_visitor_tracking": $("#sUnique").checked ? "1" : "0" }), refreshChrome);

  }

  async function s2tTab(body, s) {

    const sync = await api("/api/s2t/status");

    const belt = await api("/api/belt-sessions/status").catch(() => ({ state: "off", sessions: [] }));

    body.innerHTML = `<div class="stack">

      <div class="card"><div class="card-head"><h2>Connection</h2>

        <span class="right">${sync.running ? `<span class="badge ok"><span class="pulse"></span>Sync running</span>` : `<span class="badge">Sync stopped</span>`}</span></div>

        <div class="card-body stack"><div class="grid-form">

          <label class="field" style="grid-column:1/-1"><span>Server URL</span><input type="text" id="tUrl" class="mono" value="${esc(s["s2t.url"])}"></label>

          <label class="field"><span>Device ID</span><input type="text" id="tDev" value="${esc(s["s2t.device_id"])}" placeholder="ANIMESHA-PC-01"></label>

          <label class="field"><span>Device key</span><input type="password" id="tKey" value="${esc(s["s2t.api_key"])}" placeholder="issued by Stock2Track" autocomplete="new-password"></label>

          <label class="field"><span>Send every (seconds)</span><input type="number" id="tInt" value="${esc(s["s2t.interval_seconds"] || 60)}"></label>

          <label class="field"><span>Batch size</span><input type="number" id="tBatch" value="${esc(s["s2t.batch_size"] || 200)}"></label></div>

          <div class="row wrap"><button class="btn" id="tTest">${icon("wifi")}Test connection</button><span id="tTestOut" class="small"></span></div></div></div>

      <div class="card"><div class="card-head"><h2>What is sent</h2><span class="sub">never faces, pictures or shoppers' names</span></div><div class="card-body stack">

        <label class="switch"><input type="checkbox" id="tOn" ${s["s2t.enabled"] === "1" ? "checked" : ""}><span><b>Sync to Stock2Track</b> — people in/out, and the streams below</span></label>

        <label class="switch"><input type="checkbox" id="tGoods" ${s["s2t.sync_goods"] !== "0" ? "checked" : ""}><span>Goods deliveries counted on the belt</span></label>

        <label class="switch"><input type="checkbox" id="tVis" ${s["s2t.sync_visitors"] !== "0" ? "checked" : ""}><span>Daily unique-visitor count</span></label>

        <label class="switch"><input type="checkbox" id="tAtt" ${s["s2t.sync_attendance"] === "1" ? "checked" : ""}><span>Staff attendance (names) — also needs “Accept staff attendance” in Stock2Track</span></label>

        <label class="switch"><input type="checkbox" id="tL2" ${s["s2t.level2_authorized"] === "1" ? "checked" : ""}><span>Repeat-visitor identity (Level 2) — only when Stock2Track has authorised this device</span></label></div></div>

      <div class="card"><div class="card-head"><h2>Conveyor</h2><span class="sub">tag, Start and Stop from Stock2Track</span>

        <span class="right">${belt.state === "connected" ? `<span class="badge ok"><span class="pulse"></span>Listening</span>` : belt.state === "error" ? `<span class="badge bad">Not connected</span>` : `<span class="badge">Off</span>`}</span></div>

        <div class="card-body stack">

        <label class="switch"><input type="checkbox" id="tBelt" ${s["belt.remote_sessions"] === "1" ? "checked" : ""}><span><b>Start and stop the conveyor from Stock2Track</b> — the operator types a tag and presses Start there; this PC counts bags and boxes up and down the belt into that tag until Stop</span></label>

        <p class="muted small">The belt camera needs its Stock2Track camera ID (Cameras › Settings) to match the conveyor registered in Stock2Track. ${esc(belt.message || "")}</p>

        ${(belt.sessions || []).map((x) => `<div class="row"><span class="badge brand">${esc(x.status)}</span><b>${esc(x.tag)}</b><span class="muted small mono">${esc(x.cameraId)}</span></div>`).join("")}

        </div></div></div>`;

    $("#tTest").onclick = async (e) => {

      busy(e.currentTarget, true, "Testing");

      try {

        await api("/api/settings", { settings: collectS2t() });

        const r = await api("/api/s2t/test");

        $("#tTestOut").innerHTML = `<span class="badge ${r.ok ? "ok" : "bad"}">${r.ok ? "Connected" : "Failed"}</span> ${esc(r.message)} ${r.location ? `· <b>${esc(r.location)}</b>` : ""} ${r.streams ? `· accepts: ${esc(r.streams.join(", "))}` : ""} ${r.note ? `<br><span class="muted">${esc(r.note)}</span>` : ""}`;

      } catch (err) { $("#tTestOut").innerHTML = `<span class="badge bad">Failed</span> ${esc(err.message)}`; }

      busy(e.currentTarget, false);

    };

    const collectS2t = () => ({

      "s2t.url": $("#tUrl").value.trim(), "s2t.device_id": $("#tDev").value.trim(), "s2t.api_key": $("#tKey").value,

      "s2t.interval_seconds": $("#tInt").value, "s2t.batch_size": $("#tBatch").value,

      "s2t.enabled": $("#tOn").checked ? "1" : "0", "s2t.sync_goods": $("#tGoods").checked ? "1" : "0",

      "s2t.sync_visitors": $("#tVis").checked ? "1" : "0", "s2t.sync_attendance": $("#tAtt").checked ? "1" : "0",

      "s2t.level2_authorized": $("#tL2").checked ? "1" : "0",

      "belt.remote_sessions": $("#tBelt").checked ? "1" : "0",

    });

    saveBar(body, collectS2t, () => { refreshChrome(); setTimeout(draw, 1500); });

  }

  async function remoteTab(body, s) {

    const r = await api("/api/relay/status");

    const badge = r.state === "connected" ? `<span class="badge ok"><span class="pulse"></span>Connected</span>`

      : r.state === "error" ? `<span class="badge bad">Not connected</span>`

      : r.state === "incomplete" ? `<span class="badge warn">Incomplete</span>` : `<span class="badge">Off</span>`;

    const status = `<div class="grid-form">

        <div><div class="small muted">Status</div><b>${esc(r.message || "")}</b></div>

        <div><div class="small muted">Last contact</div><b>${r.last_contact ? ago(r.last_contact) : "—"}</b></div>

        <div><div class="small muted">Requests answered</div><b>${num(r.served)}</b>${r.failed ? `<div class="small muted">${num(r.failed)} could not be returned</div>` : ""}</div></div>`;

    if (HOSTED) {

      // Changing these from here could cut the very connection this page runs on.

      body.innerHTML = `<div class="card"><div class="card-head"><h2>Hosted console</h2><span class="right">${badge}</span></div>

        <div class="card-body stack">${status}

          <div class="callout info">${icon("info")}<div>You are using this site through the hosted console. Its connection settings can only be changed on the edge PC itself.</div></div></div></div>`;

      return;

    }

    body.innerHTML = `<div class="stack">

      <div class="card"><div class="card-head"><h2>Hosted console</h2><span class="right">${badge}</span></div>

        <div class="card-body stack">

          <p class="muted">Use this site from anywhere through your hosted Animesha console (cPanel). This PC only makes outgoing HTTPS connections to it — nothing is opened on the shop's router, and camera video never leaves this PC except as the stills you look at.</p>

          <div class="grid-form">

            <label class="field" style="grid-column:1/-1"><span>Hosted console address</span><input type="text" id="rUrl" class="mono" value="${esc(s["relay.url"])}" placeholder="https://yourdomain.com/animesha"></label>

            <label class="field"><span>Site ID</span><input type="text" id="rSite" class="mono" value="${esc(s["relay.site"])}" placeholder="mg-road"></label>

            <label class="field"><span>Site key</span><input type="password" id="rKey" value="${esc(s["relay.key"])}" placeholder="shown once when the site was added" autocomplete="new-password"></label></div>

          <label class="switch"><input type="checkbox" id="rOn" ${s["relay.enabled"] === "1" ? "checked" : ""}><span><b>Allow remote access</b> through the hosted console</span></label>

        </div></div>

      <div class="card"><div class="card-head"><h2>Connection</h2></div><div class="card-body">${status}</div></div></div>`;

    saveBar(body, () => ({ "relay.url": $("#rUrl").value.trim(), "relay.site": $("#rSite").value.trim().toLowerCase(),

      "relay.key": $("#rKey").value.trim(), "relay.enabled": $("#rOn").checked ? "1" : "0" }), () => setTimeout(draw, 2500));

  }

  async function securityTab(body) {

    if (HOSTED) {

      body.innerHTML = `<div class="card"><div class="card-head"><h2>Hosted console sign-in</h2><span class="right"><span class="badge ok">${icon("lock")}Signed in</span></span></div>

        <div class="card-body stack"><p class="muted">You are signed in to the hosted console as <b>${esc(HOSTED.user)}</b>. Who can sign in, and your own password, are managed on the <a href="${esc(HOSTED.home)}">sites page</a>. The password of the console on the edge PC itself can only be changed there, at the site.</p></div></div>`;

      return;

    }

    const state = await api("/api/auth/state");

    body.innerHTML = `<div class="card"><div class="card-head"><h2>Console password</h2>

      <span class="right">${state.password_set ? `<span class="badge ok">${icon("lock")}Protected</span>` : `<span class="badge warn">Not protected</span>`}</span></div>

      <div class="card-body stack">

        <p class="muted">${state.password_set ? "Anyone opening this console must sign in. Faces, camera passwords and settings are behind it." : "Anyone who can open this page can see faces and change settings. Set a password."}</p>

        <div class="grid-form">

          ${state.password_set ? `<label class="field"><span>Current password</span><input type="password" id="pCur" autocomplete="current-password"></label>` : ""}

          <label class="field"><span>New password</span><input type="password" id="pNew" autocomplete="new-password"><small>At least 6 characters</small></label>

          <label class="field"><span>Repeat</span><input type="password" id="pRep" autocomplete="new-password"></label></div>

        <div class="row"><button class="btn primary" id="pSave">${icon("lock")}${state.password_set ? "Change password" : "Set password"}</button>

          ${state.password_set ? `<button class="btn danger" id="pRemove">Remove password</button>` : ""}</div></div></div>`;

    const send = async (fresh) => {

      try {

        await api("/api/auth/password", { current: $("#pCur")?.value || "", new: fresh });

        toast(fresh ? "Password set — please sign in" : "Password removed");

        setTimeout(() => location.reload(), 900);

      } catch (err) { toast(err.message, "bad"); }

    };

    $("#pSave").onclick = () => {

      const a = $("#pNew").value, b = $("#pRep").value;

      if (a.length < 6) return toast("Use at least 6 characters", "bad");

      if (a !== b) return toast("The two passwords differ", "bad");

      send(a);

    };

    $("#pRemove")?.addEventListener("click", () => { if (confirm("Remove the console password? Anyone on this PC could open it.")) send(""); });

  }

  async function systemTab(body) {

    const svc = await api("/api/service");

    const badge = svc.running ? `<span class="badge ok"><span class="pulse"></span>Running as a service</span>`

      : svc.installed ? `<span class="badge warn">Installed, not running</span>` : `<span class="badge">Not installed</span>`;

    body.innerHTML = `<div class="card" style="margin-bottom:16px"><div class="card-head"><h2>Always-on service</h2><span class="right">${badge}</span></div>

      <div class="card-body stack">

        ${svc.running ? `<p class="muted">Animesha starts with Windows — before anyone signs in — and restarts itself if it stops. Cameras, schedules and Stock2Track sync keep running whether or not this page is open.${svc.kind === "service" ? ` It is the Windows service <b>Animesha Edge Server</b> in services.msc: Stop and Restart there stop everything and bring the running cameras back.` : ""}</p>

          ${svc.kind === "task" ? `<div class="callout info" style="margin-bottom:12px">${icon("info")}<div>This PC still uses the older scheduled-task install. To switch to a proper Windows service (services.msc), open <b>PowerShell as Administrator</b> and run:<br><span class="mono">cd "${esc(svc.folder)}"; .\\start.cmd install-service</span></div></div>` : ""}

          <div class="grid-form"><div><div class="small muted">Running since</div><b>${esc(new Date(svc.started).toLocaleString("en-IN"))}</b></div>

            <div><div class="small muted">Automatic restarts</div><b>${num(svc.restarts)}</b>${svc.last_restart ? `<div class="small muted">last ${ago(svc.last_restart)} — ${esc(svc.last_reason)}</div>` : ""}</div>

            <div><div class="small muted">Runs as</div><b>${esc(svc.user || "SYSTEM")}</b></div></div>`

        : `<p class="muted">Right now Animesha runs only while it is started by hand or at sign-in. Install the service so it starts with Windows, needs no one signed in, and restarts itself if it stops.</p>

          <div class="callout info">${icon("info")}<div>Open <b>PowerShell as Administrator</b> on this PC and run:<br><span class="mono">cd "${esc(svc.folder)}"; .\\start.cmd install-service</span></div></div>`}

      </div></div>

      <div class="card"><div class="card-head"><h2>Edge server</h2></div><div class="list" style="margin-top:8px">

      <div class="list-row"><div class="grow"><div class="t">Service commands</div><div class="s"><span class="mono">.\\start.cmd service-status</span> · <span class="mono">install-service</span> · <span class="mono">uninstall-service</span> (the last two as Administrator)</div></div></div>

      <div class="list-row"><div class="grow"><div class="t">Check a camera before buying</div><div class="s"><span class="mono">.\\start.cmd probe --scan</span> rates every camera on the network without a password.</div></div></div>

      ${HOSTED ? "" : `<div class="list-row"><div class="grow"><div class="t">Sightings review (classic console)</div><div class="s">The previous console, with the detailed sightings review.</div></div><a class="btn sm" href="/classic">Open</a></div>`}

    </div></div>`;

  }

  await draw();

};

// ================================================================== login

function showLogin() {

  app.authed = false;

  $("#app").innerHTML = `<div class="login"><div class="card">

    <div class="brand" style="padding:0"><div class="brand-mark">${icon("eye")}</div>

      <div><div class="brand-name" style="color:var(--ink)">ANIMESHA</div><div class="brand-sub">Site console</div></div></div>

    <div><h1>Sign in</h1><p class="muted" style="margin-top:4px">Enter the console password for this site.</p></div>

    <form id="loginForm" class="stack"><label class="field"><span>Password</span><input type="password" id="lp" autofocus autocomplete="current-password"></label>

      <button class="btn primary" style="height:42px">${icon("login")}Sign in</button><div id="lerr" class="small" style="color:var(--bad)"></div></form></div></div>`;

  $("#loginForm").onsubmit = async (e) => {

    e.preventDefault();

    const btn = $("button", e.target);

    busy(btn, true, "Signing in");

    try { await api("/api/auth/login", { password: $("#lp").value }); location.reload(); }

    catch (err) { busy(btn, false); $("#lerr").textContent = err.status === 401 ? "That password is not right." : err.message; }

  };

}

// ================================================================== boot

(async function boot() {

  const auth = await api("/api/auth/state").catch(() => ({ password_set: false, authenticated: true }));

  app.passwordSet = auth.password_set;

  if (auth.password_set && !auth.authenticated) return showLogin();

  renderShell();

  $("#logoutBtn").hidden = !auth.password_set && !HOSTED;

  window.addEventListener("hashchange", route);

  await refreshChrome();

  route();

  setInterval(() => { if (!document.hidden) refreshChrome(); }, 20000);

})();

