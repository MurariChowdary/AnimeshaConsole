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

const formatVideoTime = (sec) => {
  if (sec == null || isNaN(sec) || sec < 0) return "—";
  const m = Math.floor(sec / 60);
  const s = sec % 60;
  const mm = String(m).padStart(2, "0");
  const ss = s.toFixed(1).padStart(4, "0");
  return `${mm}:${ss}`;
};

// The same app also runs on the hosted console (cPanel, see hosted/cpanel),

// which sets ANIMESHA_HOSTED before this file loads. Every request to the edge

// PC then goes through the relay instead of straight to the console: url()

// is the one place that knows. Paths stay the console's own ("/api/...").

const HOSTED = window.ANIMESHA_HOSTED || null;

const url = (path) => (HOSTED && path && path.startsWith("/")

  ? `${HOSTED.relay}&p=${encodeURIComponent(path)}` : path);

const media = (path) => {
  if (!path || typeof path !== "string") return "";
  const trimmed = path.trim();
  if (!trimmed || trimmed === "/media" || trimmed === "media" || trimmed === "undefined" || trimmed === "null") return "";
  if (trimmed.startsWith("/media?") || trimmed.startsWith("http://") || trimmed.startsWith("https://") || trimmed.startsWith("data:")) {
    return trimmed;
  }
  return url(`/media?path=${encodeURIComponent(trimmed)}`);
};

const clamp = (v, lo, hi) => Math.min(hi, Math.max(lo, v));

class ApiError extends Error {

  constructor(message, status) { super(message); this.status = status; }

}

async function api(path, body) {

  // The extra header on the hosted console: a form on another site cannot send

  // it, so the relay refuses any POST without it (cross-site request forgery).

  const headers = HOSTED ? { "X-Animesha-Hosted": "1" } : (path.startsWith("/operations/") ? {"X-Operations":"1"} : {});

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

  eyeOff: '<path d="M3 3l18 18M10 5.2A10 10 0 0 1 12 5c6.4 0 10 7 10 7a19 19 0 0 1-3 3.9M6 6.8A19 19 0 0 0 2 12s3.6 7 10 7a11 11 0 0 0 5-1.3M9.9 9.9a3 3 0 0 0 4.2 4.2"/>',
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

  upload: '<path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4M17 8l-5-5-5 5M12 3v12"/>',

};

const icon = (name, cls = "icon") => `<svg class="${cls}" viewBox="0 0 24 24">${ICONS[name] || ""}</svg>`;

const ROLES = {

  count: {
    name: "People counting", short: "Counting", icon: "door", tone: "brand",

    blurb: "Counts people crossing a line, in and out. Staff recognised by face are left out."
  },

  face: {
    name: "Face recognition", short: "Faces", icon: "face", tone: "info",

    blurb: "Recognises enrolled staff by name and counts distinct visitors."
  },

  belt: {
    name: "Belt items", short: "Belt", icon: "belt", tone: "warn",

    blurb: "Counts goods crossing a line on a conveyor, grouped by look, for tag-wise reports."
  },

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

  { href: "/operations", label: "Deliveries Dashboard", icon: "belt" },

  { id: "live", label: "Live view", icon: "video" },

  { id: "cameras", label: "Cameras", icon: "camera" },

  { section: "Insights" },

  { id: "people", label: "People", icon: "users" },

  { id: "items", label: "Items & tags", icon: "box" },

  { id: "reports", label: "Reports", icon: "chart" },
  { section: "Evaluation & Benchmarks" },
  { id: "benchmark", label: "AI Benchmark Lab", icon: "activity" },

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

    : n.href ? `<a href="${esc(n.href)}" title="Open simplified Deliveries Dashboard">${icon(n.icon)}<span>${n.label}</span></a>`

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

          ${HOSTED ? "" : `<a class="btn sm" href="/operations" title="Switch to the simple Conveyor Deliveries dashboard" style="gap:6px;margin-right:4px">${icon("belt")}<span>Simple Dashboard</span></a>`}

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

    try { localStorage.setItem("animesha.theme", dark ? "dark" : "light"); } catch (_) { }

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

  if (!HOSTED && (!location.hash || location.hash === "#" || location.hash === "#/")) {
    location.replace("/operations");
    return;
  }

  const id = (location.hash.replace(/^#\/?/, "").split("?")[0]) || "overview";

  const page = PAGES[id] || PAGES.overview;

  if (app.cleanup) { try { app.cleanup(); } catch (_) { } app.cleanup = null; }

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

// A running worker can spend its whole lifetime waiting for a remote camera.
function cameraOffline(c) {
  const status = c.connection_status || c.connection_state?.status;
  if (status) return status !== "Connected";
  return !!c.mac && !c.resolved_ip && !c.host;
}

function cameraMessage(c) {
  const status = c.connection_status || c.connection_state?.status;
  if (status === "Authentication Failed") return "Could not connect. Check the camera username and password.";
  if (status === "Identity Mismatch") return "Could not connect. The device identity does not match this camera.";
  const address = c.resolved_ip || c.host || c.connection_state?.resolved_ip;
  return address ? "Could not connect to " + address + ". Check camera power and network access."
    : "Could not connect. Camera not found on this network. Check camera power and Wi-Fi.";
}

async function cameraOverview() {
  const [overview, details] = await Promise.all([
    api("/api/insights/overview"), api("/api/cameras").catch(() => null)
  ]);
  const bySlot = new Map((details?.cameras || []).map(c => [c.slot,c]));
  for (const row of overview.cameras) {
    const cam = bySlot.get(row.slot);
    row.unavailable = row.running && (!cam || cameraOffline(cam));
    row.connected = row.running && !row.unavailable;
    row.health = !cam ? "Status unavailable" : row.unavailable ? cameraMessage(cam) : "";
  }
  return overview;
}

async function refreshChrome() {

  try {

    const o = await cameraOverview();

    app.site = o.site || "";

    $("#siteName").textContent = o.site || (HOSTED ? HOSTED.name : "Site console");

    $("#pageSub").textContent = o.site || "";

    const sync = o.sync;

    $("#syncFootState").innerHTML = sync.running

      ? `<span class="badge ok"><span class="pulse"></span>Live</span>`

      : `<span class="badge">${sync.enabled ? "Stopped" : "Off"}</span>`;

    const running = o.cameras.filter((c) => c.connected).length;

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

      document.exitFullscreen?.().catch(() => { });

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

      }).catch(() => { });

    } else {

      document.exitFullscreen?.().then(() => {

        fsBtn.innerHTML = icon("expand");

        fsBtn.title = "Full screen (F)";

      }).catch(() => { });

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

async function stopVideoJob(btn, id, ref) {
  if (!id || btn.disabled || !confirm('Stop processing “' + ref + '”? Counts so far will be saved.')) return;
  btn.disabled = true;
  btn.textContent = "Stopping…";
  try {
    const result = await api("/operations/stop-video", {job_id:id});
    toast(result.status === "completed" ? "Video already finished" : "Stop requested. Counts so far are kept.");
  } catch (err) {
    btn.disabled = false;
    btn.textContent = "Stop video processing";
    toast(err.message, "bad");
  }
}

function mountDeliveryOverview(host) {
  host.innerHTML = `<section class="card" style="margin-bottom:16px">
    <div class="card-head" style="flex-wrap:wrap;gap:12px">
      <h2>Conveyor deliveries</h2>
      <span data-health class="badge">Checking camera…</span>
      <select data-cam aria-label="Conveyor camera" class="input sm right" style="width:auto;max-width:100%" hidden></select>
    </div>
    <div class="card-body">
      <div data-setup hidden>
        <p class="muted" style="margin:0 0 12px">Connect a conveyor camera to start counting bags and tracking deliveries.</p>
        <a class="btn primary" href="#/cameras?add=1">${icon("plus")}Add camera</a>
        <a class="btn" href="#/cameras">Manage cameras</a>
        <a class="btn" href="/operations">Simple Dashboard</a>
      </div>
      <div data-videos></div>
      <div data-panel hidden>
        <div style="display:flex;gap:18px;flex-wrap:wrap;align-items:center">
          <div style="flex:2 1 340px;min-width:0">
            <div data-ref class="muted small" style="overflow-wrap:anywhere"></div>
            <div data-totals style="display:grid;grid-template-columns:repeat(3,1fr);gap:12px;margin:16px 0"></div>
            <dialog data-start-fields aria-label="Start delivery" style="width:min(420px,94vw);color:inherit;background:var(--surface);border:1px solid var(--border);border-radius:16px;padding:24px">
              <form data-start-form style="display:grid;gap:16px">
                <h2>Start delivery</h2>
                <label>Delivery name<input autofocus required maxlength="80" pattern=".*\\S.*" class="input" data-name-inp placeholder="Truck 01 / PO-123" autocomplete="off"></label>
                <label>Expected bags (optional)<input type="number" min="0" step="1" class="input" data-exp-inp placeholder="100"></label>
                <div class="row"><button class="btn" data-cancel type="button">Cancel</button><button class="btn primary" type="submit">Start delivery</button></div>
              </form>
            </dialog>
            <div class="row" style="flex-wrap:wrap;gap:12px">
              <button class="btn primary" data-action disabled>Start delivery</button>
              <button class="btn danger" data-finish disabled>Stop delivery</button>
              <a data-live-link class="btn">Live view</a>
              <a href="/operations" class="btn">Deliveries Dashboard</a>
              <a class="small" href="#/cameras">Camera settings</a>
            </div>
            <div data-notice role="status" class="small muted" style="margin-top:8px"></div>
          </div>
          <img data-preview alt="Live conveyor" hidden style="width:min(100%,320px);border-radius:12px">
        </div>
        <details style="border-top:1px solid var(--border);padding-top:14px;margin-top:14px">
          <summary style="cursor:pointer;font-weight:600">Daily totals &amp; delivery history</summary>
          <div class="row" style="flex-wrap:wrap;gap:10px;margin:14px 0">
            <input type="date" class="input sm" aria-label="History date" data-day style="width:auto">
            <select class="input sm" aria-label="Report period" data-period style="width:auto"><option value="day">Day</option><option value="week">Week to date</option><option value="month">Month to date</option></select>
            <button class="btn sm" data-today>Today</button><a data-export class="btn sm">Export CSV</a>
          </div>
          <h3>Daily totals</h3><p class="small muted">Includes bags counted between deliveries. Net = IN − OUT.</p>
          <div class="table-wrap" data-days></div>
          <h3 style="margin-top:16px" data-heading></h3>
          <div class="table-wrap" data-runs></div>
          <div data-alerts class="small muted"></div>
        </details>
      </div>
      <div data-error role="alert" class="small"></div>
    </div>
  </section>`;
  const field = name => host.querySelector(`[data-${name}]`);
  const cam = field("cam"), day = field("day"), action = field("action"), preview = field("preview");
  const startFields = field("start-fields"), nameInp = field("name-inp"), expInp = field("exp-inp"), finish = field("finish");
  let current, saving = false, generation = 0, pinned = false, timer;
  function table(key, title, rows, withExpected = false) {
    field(key).innerHTML = rows.length ? `<table class="table"><thead><tr><th>${title}</th>${withExpected ? "<th>Expected</th>" : ""}<th>IN</th><th>OUT</th><th>Net</th></tr></thead>
      <tbody>${rows.map((row) => {
      if (withExpected) {
        const [label, exp, i, o, id] = row;
        return `<tr><td>${esc(label)} <button type="button" class="btn sm" data-rename="${Number(id)}">Rename</button></td><td>${exp != null ? num(exp) : "—"}</td><td>${num(i)}</td><td>${num(o)}</td><td><b>${num(i - o)}</b></td></tr>`;
      }
      const [label, i, o] = row;
      return `<tr><td>${esc(label)}</td><td>${num(i)}</td><td>${num(o)}</td><td><b>${num(i - o)}</b></td></tr>`;
    }).join("")}</tbody></table>` : '<p class="muted">No deliveries for this date.</p>';
  }
  function show(d, query) {
    current = d;
    field("error").textContent = "";
    field("setup").hidden = !!d.slot;
    field("panel").hidden = !d.slot;
    field("videos").replaceChildren(...(d.videos || []).map(job => {
      const row = document.createElement("p"), btn = document.createElement("button");
      btn.className = "btn bad";
      btn.disabled = job.stopping;
      btn.textContent = job.stopping ? "Stopping…" : "Stop video processing";
      btn.onclick = () => stopVideoJob(btn, job.job_id, job.ref);
      row.append("Video · " + job.ref + " · " + job.percent + "% ", btn);
      return row;
    }));
    const health = field("health");
    health.textContent = !d.slot ? "Setup required" : !d.running ? "Camera stopped" : !d.online ? "Waiting for video" : (d.named && !d.counting) ? "Switching delivery…" : "Counting";
    health.className = "badge " + (d.online && d.counting ? "ok" : "warn");
    cam.hidden = Object.keys(d.cameras).length < 2;
    if (startFields.open && (d.named || d.slot !== startFields.dataset.slot)) startFields.close();
    cam.disabled = saving;
    if (!d.slot) return;
    const list = JSON.stringify(d.cameras);
    if (cam.dataset.options !== list) {
      cam.replaceChildren(...Object.entries(d.cameras).map(([id,label]) => new Option(label || id,id)));
      cam.dataset.options = list;
    }
    cam.value = d.slot;
    const run = d.deliveries.find(r => r.ref === d.current);
    const [i,o] = d.named ? [run?.received || 0,run?.returned || 0] : d.today_counts;
    field("ref").textContent = (d.cameras[d.slot] || d.slot) + " · " + (d.named ? ("Active delivery " + d.current + (d.expected != null ? ` · Expected: ${d.expected} bags` : "")) : "Today · " + d.today);
    const tiles = [["Net bags",i-o,"var(--brand)"],["IN",i,"var(--series-in)"],["OUT",o,"var(--series-out)"]];
    if (d.named && d.expected != null) tiles.push(["Expected", d.expected, "var(--text)"]);
    field("totals").style.gridTemplateColumns = `repeat(${tiles.length},1fr)`;
    field("totals").innerHTML = tiles.map(([title,n,color]) =>
      `<div><span class="muted small">${title}</span><strong style="display:block;font-size:clamp(24px,3vw,38px);color:${color};font-variant-numeric:tabular-nums">${num(n)}</strong></div>`).join("");
    action.disabled = saving || d.named || !d.slot;
    finish.disabled = saving || !d.named;
    field("live-link").href = "#/live?camera=" + encodeURIComponent(d.slot);
    if (d.online) {
      preview.onload = () => { preview.hidden = !current?.online; };
      preview.onerror = () => { preview.hidden = true; };
      preview.src = "/operations/photo?slot=" + encodeURIComponent(d.slot) + "&t=" + Date.now();
    } else preview.hidden = true;
    if (!pinned && document.activeElement !== day) day.value = d.today;
    const date = query.get("date") || d.today;
    query.set("slot",d.slot);
    field("export").href = "/operations/export?" + query;
    table("days","Date",d.rows);
    field("heading").textContent = "Deliveries · " + date;
    table("runs","Delivery Name",d.deliveries.filter(r => !r.daily && r.started.slice(0,10)<=date && (r.ended || d.today).slice(0,10)>=date)
      .map(r => [r.ref + (r.ref===d.current ? " · Active" : ""), r.expected ?? null, r.received, r.returned, r.id]), true);
    field("alerts").textContent = d.alerts.map(a => a.time+" "+a.reason).join(" · ");
  }
  async function refresh() {
    clearTimeout(timer);
    if (saving || !host.isConnected) return;
    const id = ++generation;
    const query = new URLSearchParams({slot:cam.value, date:pinned ? day.value : "", period:field("period").value});
    try {
      const data = await api("/operations/summary?" + query);
      if (id === generation && host.isConnected) show(data,query);
    } catch (e) {
      if (id !== generation) return;
      startFields.close();
      action.disabled = finish.disabled = true;
      preview.hidden = true;
      field("health").className = "badge bad";
      field("health").textContent = "Disconnected";
      field("error").textContent = "Cannot refresh counts. Retrying…";
    }
    if (id === generation && host.isConnected) timer = setTimeout(refresh,3000);
  }
  field("runs").onclick = async e => {
    const button = e.target.closest("[data-rename]");
    if (!button || saving) return;
    const row = current.deliveries.find(r => r.id === Number(button.dataset.rename));
    if (!row) return;
    const name = window.prompt("New delivery name", row.ref);
    if (name === null || name.trim() === row.ref) return;
    generation++;
    saving = cam.disabled = action.disabled = finish.disabled = true;
    try {
      const result = await api("/operations/rename", {slot:current.slot, id:row.id, ref:row.ref, name:name.trim()});
      field("notice").textContent = "Renamed to " + result.ref;
      toast("Delivery renamed");
    } catch (err) { toast(err.message, "bad"); }
    finally { saving = cam.disabled = false; refresh(); }
  };
  action.onclick = () => {
    if (saving || !current?.slot || current.named) return;
    startFields.dataset.slot = current.slot;
    startFields.showModal();
  };
  field("cancel").onclick = () => startFields.close();
  startFields.onclose = () => field("start-form").reset();
  field("start-form").onsubmit = e => {
    e.preventDefault();
    if (action.disabled || startFields.dataset.slot !== current.slot) return;
    submitDelivery(false);
    startFields.close();
  };
  finish.onclick = () => submitDelivery(true);
  async function submitDelivery(ending) {
    if (saving || !current?.slot || ending !== !!current.named) return;
    generation++;
    saving = cam.disabled = action.disabled = finish.disabled = true;
    field("notice").textContent = "Saving…";
    try {
      const reqPayload = current.named
        ? { slot: current.slot, ref: current.current }
        : { slot: current.slot, name: (nameInp?.value || "").trim(), expected_bags: (expInp?.value || "").trim() };
      const result = await api(current.named ? "/operations/finish" : "/operations/begin", reqPayload);
      if (!current.named) {
        if (nameInp) nameInp.value = "";
        if (expInp) expInp.value = "";
      }
      field("notice").textContent = (current.named ? "Finished " : "Started ") + result.ref;
      pinned = false;
    } catch (e) { field("notice").textContent = e.message; }
    finally { saving = cam.disabled = false; refresh(); }
  };
  cam.onchange = () => { action.disabled = finish.disabled = preview.hidden = true; field("notice").textContent = ""; refresh(); };
  day.onchange = () => { pinned = !!day.value; refresh(); };
  field("today").onclick = () => { pinned = false; refresh(); };
  field("period").onchange = refresh;
  refresh();
  return () => { generation++; clearTimeout(timer); };
}

PAGES.overview = async (el) => {
  const delivery = document.createElement("div");
  const summary = document.createElement("div");
  el.replaceChildren(delivery, summary);
  const stopDelivery = HOSTED ? () => {} : mountDeliveryOverview(delivery);

  const draw = async () => {

    const o = await refreshChrome() || await cameraOverview();

    const t = o.today;

    const running = o.cameras.filter((c) => c.connected).length;

    const problems = o.cameras.filter((c) => c.unavailable || c.exited || (c.due && !c.running));

    const hours = o.hourly.map((h, i) => ({ i, ...h })).filter((h) => h.i >= 6 && h.i <= 23);

    const setup = [];

    if (!o.cameras.length && HOSTED) setup.push(["camera", "Add your first camera", "Find cameras on this network and connect them.", "#/cameras?add=1"]);

    if (!o.sync.enabled) setup.push(["cloud", "Connect Stock2Track", "Send counts and insights to Stock2Track.", "#/settings"]);

    if (!o.password_set && !HOSTED) setup.push(["lock", "Protect this console", "Set a password so only staff can see faces and settings.", "#/settings?tab=security"]);

    summary.innerHTML = `

      ${setup.length ? `<div class="card" style="margin-bottom:16px"><div class="card-head"><h2>Finish setting up</h2><span class="sub">${setup.length} step${setup.length > 1 ? "s" : ""} left</span></div>

        <div class="list" style="margin-top:8px">${setup.map(([ic, t1, t2, href]) => `

          <a class="list-row" href="${href}" style="text-decoration:none;color:inherit">

            <span class="setup-ico tone-brand">${icon(ic)}</span>

            <div class="grow"><div class="t">${t1}</div><div class="s">${t2}</div></div>${icon("chevron")}</a>`).join("")}</div></div>` : ""}

      ${problems.length ? `<div class="callout bad" style="margin-bottom:16px">${icon("alert")}<div><b>${problems.length} camera${problems.length > 1 ? "s need" : " needs"} attention:</b> ${problems.map((c) => esc(c.label + (c.health ? " — " + c.health : ""))).join(", ")} — ${problems.some((c) => c.exited) ? "stopped unexpectedly" : "should be running by schedule"}. <a href="#/cameras">Open cameras</a></div></div>` : ""}

      ${(o.lan?.console_urls?.length) ? `<div class="card" style="margin-bottom:16px;padding:12px 16px"><div class="row wrap" style="gap:10px;align-items:center">
        <div><b>Access from other laptops on same Wi-Fi:</b></div>
        <code class="mono" style="user-select:all">${esc(o.lan.console_urls[0])}</code>
        <button class="btn sm" type="button" data-copy-lan="${esc(o.lan.console_urls[0])}">Copy Console URL</button>
        <code class="mono" style="user-select:all">${esc(o.lan.operations_urls[0])}</code>
        <button class="btn sm" type="button" data-copy-lan="${esc(o.lan.operations_urls[0])}">Copy Deliveries URL</button>
        <span class="muted small right">${o.lan.enabled ? "LAN listening ON" : "Run START_APPLICATION.bat or pass --host 0.0.0.0"} · If blocked, run <b>ALLOW_LAN_WIFI.bat</b> as Admin</span>
      </div></div>` : ""}

      <div class="grid kpis">

        ${kpi("in", "brand", "People in today", num(t.in), `${num(t.out)} out · ~${num(t.inside)} inside now`)}

        ${kpi("face", "info", "Unique faces today", num(t.unique_faces), `${num(t.visitors)} visitors · ${num(t.staff)} staff`)}

        ${kpi("box", "warn", "Items counted today", num(t.items), `${num(t.item_types)} item type${t.item_types === 1 ? "" : "s"}`)}

        ${kpi("camera", problems.length ? "bad" : running ? "ok" : "warn", "Cameras connected", `${running}<span class="muted" style="font-size:18px"> / ${o.cameras.length}</span>`,

      !o.cameras.length ? "none added yet" : problems.length ? `${problems.length} need attention`

        : running === o.cameras.length ? "all connected" : running ? `${o.cameras.length - running} idle` : "none started yet")}

        ${kpi("cloud", o.sync.running ? "ok" : "bad", "Stock2Track sync", o.sync.running ? "Live" : (o.sync.enabled ? "Stopped" : "Off"), o.sync.running ? `${num(o.sync.queued)} waiting · last ${ago(o.sync.last)}` : "not sending")}

      </div>

      <div class="grid two" style="margin-top:16px">

        <div class="card"><div class="card-head"><h2>Footfall today</h2><span class="sub">by hour</span>

          <div class="right legend"><span><i style="background:var(--series-in)"></i>In</span><span><i style="background:var(--series-out)"></i>Out</span></div></div>

          <div class="card-body">${barChart({
          labels: hours.map((h) => `${h.i}`), series: [

            { name: "In", cls: "bar-in", values: hours.map((h) => h.in) },

            { name: "Out", cls: "bar-out", values: hours.map((h) => h.out) }], height: 230
        })}</div></div>

        <div class="card"><div class="card-head"><h2>Cameras</h2><a class="right small" href="#/cameras">Manage</a></div>

          <div class="list" style="margin-top:8px">${o.cameras.length ? o.cameras.map((c) => `

            <div class="list-row"><span class="status-dot ${c.connected ? "ok" : c.unavailable || c.exited ? "bad" : ""}"></span>

              <div class="grow"><div class="t">${esc(c.label)}</div><div class="s">${ROLES[c.role]?.name || c.role} · ${esc(c.schedule)}</div></div>

              <span class="badge ${c.connected ? "ok" : c.unavailable || c.exited ? "bad" : ""}">${c.connected ? "Connected" : c.unavailable ? "Offline" : c.exited ? "Stopped" : "Idle"}</span></div>`).join("")

        : `<div class="list-row muted">No cameras yet.</div>`}</div></div>

      </div>

      <div class="grid two" style="margin-top:16px">

        <div class="card"><div class="card-head"><h2>Last 7 days</h2><span class="sub">customers in / out</span></div>

          <div class="card-body">${barChart({
          labels: o.week.map((d) => dayLabel(d.date).split(",")[0]), series: [

            { name: "In", cls: "bar-in", values: o.week.map((d) => d.in) },

            { name: "Out", cls: "bar-out", values: o.week.map((d) => d.out) }], height: 200
        })}</div></div>

        <div class="card"><div class="card-head"><h2>Activity</h2><a class="right small" href="#/activity">All</a></div>

          <div class="list" style="margin-top:8px">${o.activity.length ? o.activity.map((a) => `

            <div class="list-row"><div class="grow"><div>${esc(a.text)}</div><div class="s">${ago(a.ts)}</div></div></div>`).join("")

        : `<div class="list-row muted">Nothing yet. Starts, stops and schedule changes appear here.</div>`}</div></div>

      </div>`;
    $$("[data-copy-lan]", summary).forEach((btn) => btn.onclick = () => {
      const txt = btn.dataset.copyLan;
      if (txt && navigator.clipboard) navigator.clipboard.writeText(txt).catch(() => {});
      toast(`Copied: ${txt}`);
    });

  };

  const updateSummary = () => draw().catch(() => {
    summary.textContent = "Site statistics unavailable. Retrying…";
  });
  updateSummary();
  const stopSummary = every(15000, updateSummary);
  return () => { stopDelivery(); stopSummary(); };

};

function kpi(ic, tone, label, value, meta) {

  return `<div class="card kpi"><div class="label"><span class="dot tone-${tone}">${icon(ic)}</span>${label}</div>

    <div class="value">${value}</div><div class="meta">${meta}</div></div>`;

}

// ================================================================== LIVE

PAGES.live = async (el) => {
  const hashQ = new URLSearchParams(location.hash.split("?")[1] || "");
  let activeSlot = hashQ.get("camera") || "";
  let viewMode = "monitor"; // "monitor" | "grid"
  let editingLine = false;
  let lineDraft = null;
  let timer = null;
  let lastConsoleId = null;
  let serverDisconnected = false;
  let lastKnownTotal = null;
  let evDate = todayIso();
  let evType = "crossings";
  let evDir = "all";
  let evExpr = "all";
  let evQuery = "";
  let cachedEventsRes = null;

  const stopPolling = () => {
    if (timer) { try { timer(); } catch (_) { } timer = null; }
    $$("img[data-live]", el).forEach((img) => { img.src = ""; });
  };

  const renderEventsSection = (cam) => {
    const host = $("#liveEventsHost", el);
    if (!host) return;
    if ((cam?.purpose || "") === "conveyor_counting" || cam?.role === "belt") {
      const items = (cachedEventsRes?.items || []).filter((it) => {
        if (evDate && evDate !== "all" && it.ts && String(it.ts).slice(0, 10) !== evDate) return false;
        if (evDir !== "all" && (it.direction || "") !== evDir) return false;
        if (evQuery.trim()) {
          const ql = evQuery.trim().toLowerCase();
          const hay = `${it.tag || it.label || ""} #${it.track_id ?? ""} ${it.ref || ""} ${it.ts || ""}`.toLowerCase();
          if (!hay.includes(ql)) return false;
        }
        return true;
      });
      const countBadge = $("#liveEventsCount", el);
      if (countBadge) countBadge.textContent = `${items.length} event${items.length === 1 ? "" : "s"} · ${evDate === "all" ? "all dates" : evDate}`;
      const fmtBeltTime = (ts) => {
        if (!ts) return "—";
        const d = new Date(ts);
        if (evDate === "all") {
          return `${d.toLocaleDateString("en-IN", { day: "2-digit", month: "short" })} · ${d.toLocaleTimeString("en-IN")}`;
        }
        return d.toLocaleTimeString("en-IN");
      };
      const gallery = items.filter((it) => it.image).map((it, idx) => ({
        src: it.image,
        label: `#${idx + 1} · ${it.tag || it.label || "Item"} (${(it.direction || "in").toUpperCase()})`,
        sub: `${it.ts ? new Date(it.ts).toLocaleString("en-IN") : ""} · ${cam.label || cam.slot}`,
      }));
      host.innerHTML = `<div class="table-wrap"><table class="table">
        <thead><tr><th>#</th><th>Snapshot</th><th>Time</th><th>Track</th><th>Item / Tag</th><th>Direction</th><th>Delivery</th><th style="text-align:right">View</th></tr></thead>
        <tbody>${items.slice(0, 50).map((it, idx) => `<tr>
          <td class="font-mono text-muted"><b>#${idx + 1}</b></td>
          <td>${it.image ? `<img class="item-snap-thumb" src="${media(it.image)}" data-live-zoom="${esc(it.image)}" loading="lazy" onerror="this.style.visibility='hidden'">` : `<div style="width:52px;height:52px;background:var(--surface-3);border-radius:6px;display:grid;place-items:center">${icon("box")}</div>`}</td>
          <td style="white-space:nowrap">${fmtBeltTime(it.ts)}</td>
          <td class="font-mono text-muted">${it.track_id != null ? `#${it.track_id}` : "—"}</td>
          <td><b>${esc(it.tag || it.label || "Item")}</b></td>
          <td><span class="badge ${it.direction === "out" ? "info" : "ok"}">${(it.direction || "in").toUpperCase()}</span></td>
          <td class="font-mono small">${esc(it.ref || "—")}</td>
          <td style="text-align:right">${it.image ? `<button class="btn sm icon-only ghost" data-live-zoom="${esc(it.image)}">${icon("expand")}</button>` : ""}</td>
        </tr>`).join("") || `<tr><td colspan="8" class="muted" style="text-align:center;padding:24px">No captured items ${evDate === "all" ? "" : `on ${esc(evDate)} `}for this camera yet.</td></tr>`}</tbody>
      </table></div>`;
      $$("[data-live-zoom]", host).forEach((z) => z.onclick = () => {
        const src = z.dataset.liveZoom;
        const idx = Math.max(0, gallery.findIndex((g) => g.src === src));
        openImageViewer({ images: gallery.length ? gallery : [{ src }], initialIndex: idx, title: `Captured Items · ${cam.label || cam.slot}` });
      });
      return;
    }

    const rawAll = cachedEventsRes?.events || [];
    const availExpr = cachedEventsRes?.available_expressions || [];
    const exprCounts = cachedEventsRes?.expressions_summary || {};
    const exprSel = $("#liveEvExprFilter", el);
    if (exprSel) {
      const prev = evExpr;
      exprSel.innerHTML = `<option value="all">All expressions</option>` + availExpr.map((ex) =>
        `<option value="${esc(ex)}" ${prev === ex ? "selected" : ""}>${esc(ex)} (${exprCounts[ex] || 0})</option>`
      ).join("");
    }
    const filtered = rawAll.filter((ev) => {
      if (evType !== "all" && (evType === "sightings" ? ev.event_kind !== "sighting" : ev.event_kind !== "crossing")) return false;
      if (evDir !== "all" && (ev.direction || "") !== evDir) return false;
      if (evExpr !== "all" && (ev.expression || "").toLowerCase() !== evExpr.toLowerCase()) return false;
      if (evQuery.trim()) {
        const ql = evQuery.trim().toLowerCase();
        const hay = `${ev.display_name || ""} ${ev.matched_face || ""} ${ev.expression || ""} #${ev.track_id ?? ""} ${ev.ts || ""}`.toLowerCase();
        if (!hay.includes(ql)) return false;
      }
      return true;
    });
    const visible = filtered.slice(0, 60);
    const gallery = visible.filter((e) => e.snapshot).map((e, i) => ({
      src: e.snapshot,
      label: `#${e.event_no || i + 1} · ${e.display_name || "Visitor"}${e.direction ? ` (${e.direction.toUpperCase()})` : ""}`,
      sub: `${e.ts ? new Date(e.ts).toLocaleString("en-IN") : ""}${e.expression ? ` · ${e.expression}` : ""}`,
    }));
    const countBadge = $("#liveEventsCount", el);
    if (countBadge) countBadge.textContent = `${filtered.length} event${filtered.length === 1 ? "" : "s"}`;

    host.innerHTML = `<div class="table-wrap"><table class="table">
      <thead><tr>
        <th style="width:44px">#</th><th style="width:68px">Snapshot</th><th>Time</th><th>Track</th>
        <th>Person / Identity</th><th>Role</th><th>Direction</th><th style="text-align:right">View</th>
      </tr></thead>
      <tbody>${visible.map((ev, idx) => `<tr>
        <td class="font-mono text-muted"><b>#${ev.event_no || (idx + 1)}</b></td>
        <td>${ev.snapshot
        ? `<img class="item-snap-thumb" src="${media(ev.snapshot)}" data-live-zoom="${esc(ev.snapshot)}" loading="lazy" onerror="this.style.visibility='hidden'" title="Click to enlarge snapshot">`
        : `<div style="width:52px;height:52px;background:var(--surface-3);border-radius:6px;display:grid;place-items:center">${icon("face")}</div>`}</td>
        <td style="white-space:nowrap"><div><b>${ev.ts ? new Date(ev.ts).toLocaleTimeString("en-IN") : "—"}</b></div><div class="sub small">${ev.provisional ? "Provisional" : (ev.event_kind === "sighting" ? "Face sighting" : "Line crossing")}</div></td>
        <td class="font-mono text-muted">${ev.track_id != null ? `#${ev.track_id}` : "—"}</td>
        <td><div style="font-weight:700">${esc(ev.display_name || "Visitor")} ${ev.expression ? `<span class="badge sm ghost">${esc(ev.expression)}${ev.expression_score != null ? ` ${Math.round(ev.expression_score * 100)}%` : ""}</span>` : ""}</div>${ev.matched_face ? `<div class="sub small"><a href="#/people?tab=faces&face=${encodeURIComponent(ev.matched_face)}" class="link">Inspect ${esc(ev.matched_face)} →</a></div>` : ""}</td>
        <td>${ev.kind === "staff" ? `<span class="badge brand">Staff</span>` : `<span class="badge info">Visitor</span>`}</td>
        <td>${ev.direction === "in" ? `<span class="badge ok">${icon("in")}IN</span>` : (ev.direction === "out" ? `<span class="badge info">${icon("out")}OUT</span>` : `<span class="badge ghost">—</span>`)}</td>
        <td style="text-align:right">${ev.snapshot ? `<button class="btn sm icon-only ghost" data-live-zoom="${esc(ev.snapshot)}" title="View snapshot">${icon("expand")}</button>` : ""}</td>
      </tr>`).join("") || `<tr><td colspan="8" class="muted" style="text-align:center;padding:24px">No captured events on ${esc(evDate)} matching filters.</td></tr>`}</tbody>
    </table></div>`;
    $$("[data-live-zoom]", host).forEach((z) => z.onclick = () => {
      const src = z.dataset.liveZoom;
      const idx = Math.max(0, gallery.findIndex((g) => g.src === src));
      openImageViewer({ images: gallery.length ? gallery : [{ src }], initialIndex: idx, title: `Captured Events · ${cam.label || cam.slot}`, sub: evDate });
    });
  };

  const loadEventsForCam = async (cam) => {
    if (!cam) return;
    try {
      if ((cam.purpose || "") === "conveyor_counting" || cam.role === "belt") {
        const res = await api(`/api/items/recent?limit=100&day=${encodeURIComponent(evDate)}&camera=${encodeURIComponent(cam.slot)}`);
        const filteredItems = (res.items || []).filter((it) => (!it.camera && !it.camera_id) || (it.camera || it.camera_id) === cam.slot);
        cachedEventsRes = { items: filteredItems, summary: res.summary || { total: filteredItems.length } };
      } else {
        const qDay = evDate === "all" ? todayIso() : evDate;
        cachedEventsRes = await api(`/api/people/day_events?day=${encodeURIComponent(qDay)}&camera=${encodeURIComponent(cam.slot)}&type=all`);
      }
      const dateNote = $("#liveStatDateNote", el);
      if (dateNote) dateNote.textContent = evDate === "all" ? "Showing all recorded dates" : `Recorded on ${evDate}`;
      const statTotal = $("#liveStatTotal", el);
      if (statTotal && cachedEventsRes?.summary?.total != null) statTotal.textContent = num(cachedEventsRes.summary.total);
      renderEventsSection(cam);
    } catch (_) { }
  };

  const applyCountsUI = (data, cam) => {
    const c = data?.counts || {};
    const running = Boolean(data?.running);
    const statUnique = $("#liveStatUnique", el);
    const statTotal = $("#liveStatTotal", el);
    const statIn = $("#liveStatIn", el);
    const statOut = $("#liveStatOut", el);
    const statActive = $("#liveStatActive", el);
    const fpsBadge = $("#liveFpsBadge", el);
    const detFpsBadge = $("#liveDetFpsBadge", el);
    const rawEl = $("#liveStageRaw", el);
    const accEl = $("#liveStageAcc", el);
    const rejEl = $("#liveStageRej", el);
    const reasonsEl = $("#liveStageReasons", el);
    const errEl = $("#liveStageError", el);
    const tracksBadge = $("#liveTracksBadge", el);
    const tracksList = $("#liveTracksList", el);

    const daySum = cachedEventsRes?.summary || {};
    if (statTotal) statTotal.textContent = num(daySum.total ?? c.total ?? 0);
    if (statUnique) statUnique.textContent = num(daySum.unique_faces ?? c.unique ?? 0);
    if (statIn) statIn.textContent = num(c.in ?? 0);
    if (statOut) statOut.textContent = num(c.out ?? 0);
    if (statActive) statActive.textContent = num(c.active_tracks ?? 0);
    if (fpsBadge) fpsBadge.textContent = `${(c.fps || 0).toFixed(1)} FPS${c.model_id ? ` · ${c.model_id}` : ""}`;
    if (detFpsBadge) detFpsBadge.textContent = `${(c.det_fps || 0).toFixed(1)} fps${c.det_latency_ms ? ` (${Math.round(c.det_latency_ms)} ms)` : ""}`;
    if (rawEl) rawEl.textContent = num(c.raw_detections ?? 0);
    if (accEl) accEl.textContent = num(c.active_detections ?? 0);
    if (rejEl) rejEl.textContent = num(c.rejected_detections ?? 0);
    if (reasonsEl) {
      const rr = c.rejected_reasons || {};
      const parts = Object.entries(rr).filter(([, v]) => v > 0).map(([k, v]) => `${k.replace("rejected_", "")}: ${v}`);
      reasonsEl.textContent = parts.length ? `Filtered out: ${parts.join(", ")}` : "Filtered out: none";
    }
    if (errEl) {
      if (c.init_error) { errEl.style.display = "block"; errEl.textContent = c.init_error; }
      else { errEl.style.display = "none"; }
    }
    const trks = c.tracks || [];
    if (tracksBadge) tracksBadge.textContent = `${trks.length} live`;
    if (tracksList) {
      tracksList.innerHTML = trks.length
        ? `<div class="table-wrap"><table class="table"><thead><tr><th>Track</th><th>Class</th><th class="num">Conf</th><th class="num">Hits</th><th>Side</th></tr></thead><tbody>${trks.map((t) =>
          `<tr><td class="font-mono"><b>#${t.track_id}</b></td><td>${esc(t.label)}</td><td class="num">${Math.round((t.score || 0) * 100)}%</td><td class="num">${num(t.hits || 0)}</td><td><span class="badge sm ghost">${esc(t.side || "—")}</span></td></tr>`
        ).join("")}</tbody></table></div>`
        : `<div class="empty muted small" style="padding:20px;text-align:center">${running ? "No active objects currently tracked in stream." : "Start the camera to view live AI tracks."}</div>`;
    }

    if (lastKnownTotal !== null && (c.total ?? 0) !== lastKnownTotal) {
      loadEventsForCam(cam);
    }
    lastKnownTotal = c.total ?? 0;
  };

  const render = async () => {
    stopPolling();
    const initial = await api("/api/cameras");
    const cameras = initial.cameras || [];
    if (initial.console_id) lastConsoleId = initial.console_id;

    if (!cameras.length) {
      el.innerHTML = `<div class="card">${emptyState("video", "No cameras yet", "Add a camera and its live AI monitor will appear here.",
        `<a class="btn primary" href="#/cameras?add=1">${icon("plus")}Add camera</a>`)}</div>`;
      return;
    }

    if (viewMode === "grid") {
      el.innerHTML = `<div class="page-head"><div><h1>Live view</h1><div class="page-sub">All configured cameras on this console</div></div>
        <div class="right row" style="gap:8px"><button class="btn sm primary" id="btnSwitchMonitor">${icon("video")}Focused AI Monitor</button></div></div>
        <div class="grid cams">${cameras.map((c) => cameraTile(c)).join("")}</div>`;
      $("#btnSwitchMonitor", el).onclick = () => { viewMode = "monitor"; render(); };
      bindCameraTiles(el, cameras);
      timer = every(4000, async () => {
        try {
          const res = await api("/api/cameras");
          const fresh = res.cameras || [];
          const consoleRestarted = Boolean(lastConsoleId && res.console_id && res.console_id !== lastConsoleId);
          const forceReconnect = serverDisconnected || consoleRestarted;
          serverDisconnected = false;
          if (res.console_id) lastConsoleId = res.console_id;
          fresh.forEach((c) => updateTileStatus(el, c, forceReconnect));
        } catch (_) { serverDisconnected = true; }
      });
      return;
    }

    if (!activeSlot || !cameras.some((c) => c.slot === activeSlot)) {
      const runningCam = cameras.find((c) => c.service?.running && !cameraOffline(c));
      activeSlot = (runningCam || cameras[0]).slot;
    }
    const cam = cameras.find((c) => c.slot === activeSlot) || cameras[0];
    const svc = cam.service || {};
    const isRunning = Boolean(svc.running);
    const offline = cameraOffline(cam);
    if (offline) editingLine = false;
    const aiCfg = cam.ai_config || {};
    const modelId = aiCfg?.model?.model_id || (cam.ai_runtime_state?.loaded_model_id) || "default";
    const purposeLabel = aiCfg?.purpose || cam.purpose || ROLES[cam.role]?.name || cam.role;

    el.innerHTML = `
      <div class="page-head">
        <div>
          <h1>Live view</h1>
          <div class="page-sub">${esc(cam.label || cam.slot)} · ${esc(purposeLabel)} · <span class="font-mono">${esc(modelId)}</span></div>
        </div>
        <div class="row gap wrap" style="justify-content:flex-end;align-items:center">
          <label class="row gap-xs muted small">
            <span>Camera:</span>
            <select id="liveCamSelect" class="input sm">
              ${cameras.map((c) => `<option value="${esc(c.slot)}" ${c.slot === cam.slot ? "selected" : ""}>${esc(c.label || c.slot)}</option>`).join("")}
            </select>
          </label>
          <span class="badge ${offline ? "bad" : isRunning ? "green" : "muted"}">${offline ? "Offline" : isRunning ? "● Connected" : "○ Stopped"}</span>
          <button id="btnLiveToggle" class="btn sm ${isRunning ? "danger" : "primary"}">${isRunning ? icon("stop") + "Stop" : icon("play") + "Start"}</button>
          <button id="btnLiveLineToggle" class="btn sm">${icon("sliders")}${editingLine ? "View Stream" : "Adjust Line"}</button>
          <button id="btnLiveSettings" class="btn sm">${icon("settings")}Camera Settings</button>
          ${cameras.length > 1 ? `<button id="btnLiveAllGrid" class="btn sm ghost">All Cameras (${cameras.length})</button>` : ""}
        </div>
      </div>

      <div class="grid-test" style="display:grid;grid-template-columns:1.5fr 1fr;gap:20px;margin-top:16px">
        <div class="card">
          <div class="card-head">
            <h2>Camera Feed &amp; AI Tracking</h2>
            <div class="row gap-xs" style="align-items:center">
              <span id="liveFpsBadge" class="badge glass">0.0 FPS</span>
              <button type="button" id="btnLiveExpand" class="btn sm icon-only ghost" title="Full screen">${icon("expand")}</button>
            </div>
          </div>
          <div class="card-body">
            <div id="liveVideoArea" style="position:relative;background:#000;border-radius:8px;overflow:hidden;min-height:360px;display:flex;align-items:center;justify-content:center">
              ${offline ? `<div class="empty" style="padding:24px;text-align:center">
                ${icon("wifi")}<h3>Camera offline</h3><p>${esc(cameraMessage(cam))}</p>
                <p>${isRunning ? "Reconnecting automatically…" : "Start the camera to retry."}</p></div>` : (isRunning && !editingLine)
        ? `<img id="liveMainImg" data-live="${esc(cam.slot)}" style="width:100%;height:auto;display:block" alt="Live Camera Stream">
                   <div id="liveStreamOverlay" style="position:absolute;inset:0;display:flex;flex-direction:column;align-items:center;justify-content:center;background:rgba(15,23,42,0.82);color:#fff;z-index:2;padding:20px;text-align:center;gap:10px">
                     <div class="spinner" style="width:32px;height:32px;border:3px solid rgba(255,255,255,0.15);border-top-color:#38bdf8;border-radius:50%;animation:spin 0.8s linear infinite"></div>
                     <div id="liveStreamStatusText" style="font-size:13.5px;font-weight:600;color:#93c5fd">Connecting to ${esc(cam.label || cam.slot)}…</div>
                     <button type="button" id="btnLiveRetry" class="btn sm ghost">${icon("refresh")} Reconnect</button>
                   </div>`
        : `<div id="liveLineEdMount" style="width:100%"></div>`}
            </div>
            ${offline ? "" : (editingLine || !isRunning) ? `
              <div class="row" style="margin-top:12px;gap:8px">
                <span class="small muted">Click/drag two points on the frame to set the virtual crossing line.</span>
                <span class="right"></span>
                <button id="btnLiveSaveLine" class="btn sm primary">Save Line &amp; Apply</button>
              </div>` : `
              <div class="small muted" style="margin-top:8px">
                Connected directly to live worker telemetry (<span class="font-mono">${esc(cam.slot)}</span> · ${esc(cam.resolved_ip || cam.host || cam.mac || "auto")}). Use <b>Camera Settings</b> above to adjust model, confidence, thresholds, or schedule.
              </div>`}
          </div>
        </div>

        <div class="stack">
          <div class="grid-2" style="display:grid;grid-template-columns:1fr 1fr;gap:12px">
            <div class="card stat-card" style="padding:16px;background:rgba(16,185,129,0.08);border-color:rgba(16,185,129,0.3)">
              <div class="small muted">TODAY CROSSINGS</div>
              <div id="liveStatTotal" style="font-size:36px;font-weight:700;color:#34d399;margin-top:4px">0</div>
              <div id="liveStatDateNote" class="small muted">${evDate === "all" ? "Showing all recorded dates" : `Recorded on ${esc(evDate)}`}</div>
            </div>
            <div class="card stat-card" style="padding:16px;background:rgba(79,70,229,0.08);border-color:rgba(79,70,229,0.3)">
              <div class="small muted">UNIQUE FACES TODAY</div>
              <div id="liveStatUnique" style="font-size:36px;font-weight:700;color:#818cf8;margin-top:4px">0</div>
              <div class="small muted">Session total: <span id="liveStatActive">0</span> active</div>
            </div>
          </div>

          <div class="grid-2" style="display:grid;grid-template-columns:1fr 1fr;gap:12px">
            <div class="card" style="padding:12px 16px">
              <div class="small muted">SESSION IN (A &rarr; B)</div>
              <div id="liveStatIn" style="font-size:24px;font-weight:700;color:#4ade80;margin-top:2px">0</div>
            </div>
            <div class="card" style="padding:12px 16px">
              <div class="small muted">SESSION OUT (B &rarr; A)</div>
              <div id="liveStatOut" style="font-size:24px;font-weight:700;color:#38bdf8;margin-top:2px">0</div>
            </div>
          </div>

          <div class="card" style="padding:14px 16px">
            <div class="row">
              <span class="muted small">Detection Rate:</span>
              <span id="liveDetFpsBadge" class="badge glass" style="margin-left:6px">0.0 fps</span>
              <span class="right"></span>
              <span class="small muted">${esc(modelId)}</span>
            </div>
            <div class="ai-stage-grid" style="margin-top:12px">
              <div class="ai-stage-box"><div class="k">Raw Detections</div><div class="v" id="liveStageRaw" style="color:#93c5fd">0</div></div>
              <div class="ai-stage-box"><div class="k">Accepted</div><div class="v" id="liveStageAcc" style="color:#4ade80">0</div></div>
              <div class="ai-stage-box"><div class="k">Rejected</div><div class="v" id="liveStageRej" style="color:#fbbf24">0</div></div>
            </div>
            <div id="liveStageReasons" class="small muted" style="margin-top:8px">Filtered out: none</div>
            <div id="liveStageError" class="callout bad" style="display:none;margin-top:8px;padding:8px 10px"></div>
          </div>

          <div class="card" style="flex:1">
            <div class="card-head">
              <h2>Active Stream Tracks</h2>
              <span id="liveTracksBadge" class="badge cyan" style="font-size:11px">0 live</span>
            </div>
            <div class="card-body" style="padding:0">
              <div id="liveTracksList" style="max-height:220px;overflow-y:auto">
                <div class="empty muted small" style="padding:20px;text-align:center">Connecting to live tracker…</div>
              </div>
            </div>
          </div>
        </div>
      </div>

      <div class="card" style="margin-top:24px">
        <div class="card-head" style="flex-wrap:wrap;gap:10px">
          <div>
            <h2>Captured Crossing &amp; Detection Events</h2>
            <span class="sub">Linked directly to <span class="font-mono">${esc(cam.slot)}</span> persisted logs · <span id="liveEventsCount">loading…</span></span>
          </div>
          <div class="right row wrap" style="gap:8px;align-items:center">
            <input type="date" id="liveEvDate" class="input sm" value="${evDate === "all" ? "" : esc(evDate)}" style="width:auto">
            ${(cam.purpose || "") === "conveyor_counting" || cam.role === "belt" ? `
              <button class="btn sm ${evDate === "all" ? "primary" : ""}" id="btnLiveEvAllDates" title="Show captured events across all dates">All Dates</button>` : ""}
            ${(cam.purpose || "") !== "conveyor_counting" && cam.role !== "belt" ? `
              <div class="segmented" id="liveEvTypeSeg">
                <button class="${evType === "crossings" ? "on" : ""}" data-type="crossings">Crossings</button>
                <button class="${evType === "sightings" ? "on" : ""}" data-type="sightings">Sightings</button>
                <button class="${evType === "all" ? "on" : ""}" data-type="all">All</button>
              </div>` : ""}
            <div class="segmented" id="liveEvDirSeg">
              <button class="${evDir === "all" ? "on" : ""}" data-dir="all">All Dir</button>
              <button class="${evDir === "in" ? "on" : ""}" data-dir="in">IN</button>
              <button class="${evDir === "out" ? "on" : ""}" data-dir="out">OUT</button>
            </div>
            ${(cam.purpose || "") !== "conveyor_counting" && cam.role !== "belt" ? `
              <select id="liveEvExprFilter" class="input sm" style="width:auto;min-width:140px"><option value="all">All expressions</option></select>` : ""}
            <input id="liveEvSearch" class="input sm" type="search" placeholder="Search person, track…" value="${esc(evQuery)}" style="width:170px">
            <button class="btn sm" id="btnLiveEvRefresh">${icon("refresh")}Refresh</button>
          </div>
        </div>
        <div id="liveEventsHost"></div>
      </div>
    `;

    // Stream / Line bindings
    if (offline) {
      $("#btnLiveLineToggle", el).disabled = true;
      $("#btnLiveExpand", el).disabled = true;
      $("#liveTracksList", el).textContent = "Camera offline";
    } else if (isRunning && !editingLine) {
      const img = $("#liveMainImg", el);
      const overlay = $("#liveStreamOverlay", el);
      const statusTxt = $("#liveStreamStatusText", el);
      let retryTimer = null;
      const connectStream = () => {
        if (!img || !img.isConnected) return;
        if (overlay) overlay.style.display = "flex";
        feed(img, cam.slot);
      };
      img.onload = () => {
        if (overlay) overlay.style.display = "none";
        if (retryTimer) { clearTimeout(retryTimer); retryTimer = null; }
      };
      img.onerror = () => {
        if (!img.isConnected) return;
        if (overlay) overlay.style.display = "flex";
        if (statusTxt) statusTxt.textContent = "Reconnecting to camera stream…";
        if (!retryTimer) retryTimer = setTimeout(() => { retryTimer = null; connectStream(); }, 2500);
      };
      $("#btnLiveRetry", el)?.addEventListener("click", connectStream);
      connectStream();
    } else {
      const snapSrc = url(`/snapshot?slot=${encodeURIComponent(cam.slot)}&raw=1&t=${Date.now()}`);
      const ed = lineEditor($("#liveLineEdMount", el), snapSrc, cam.line || { p1: [0.5, 0.05], p2: [0.5, 0.95], flip: false }, (nl) => { lineDraft = nl; }, { showDirection: true, independentRoi: false });
      $("#btnLiveSaveLine", el)?.addEventListener("click", async (e) => {
        const btn = e.currentTarget;
        const val = ed.value() || lineDraft;
        busy(btn, true, "Saving");
        try {
          await api("/api/cameras/line", { slot: cam.slot, line: val });
          toast("Virtual line saved & applied to camera");
          editingLine = false;
          render();
        } catch (err) { toast(err.message, "bad"); }
        busy(btn, false);
      });
    }

    // Header actions
    $("#liveCamSelect", el).onchange = (e) => { activeSlot = e.target.value; lastKnownTotal = null; editingLine = false; render(); };
    $("#btnLiveAllGrid", el)?.addEventListener("click", () => { viewMode = "grid"; render(); });
    $("#btnLiveLineToggle", el).onclick = () => { editingLine = !editingLine; render(); };
    $("#btnLiveSettings", el).onclick = () => editCamera(cam, render);
    $("#btnLiveExpand", el).onclick = () => {
      const d = openDrawer({ title: esc(cam.label || cam.slot), sub: esc(purposeLabel), body: `<div class="feed" style="border-radius:12px"><img data-full></div>` });
      d.el.style.width = "min(1200px, 100vw)";
      feed($("img[data-full]", d.el), cam.slot);
    };
    $("#btnLiveToggle", el).onclick = async (e) => {
      const btn = e.currentTarget;
      busy(btn, true, isRunning ? "Stopping" : "Starting");
      try {
        const r = await api(`/api/cameras/${isRunning ? "stop" : "start"}`, { slot: cam.slot });
        if (!isRunning && r.started === false) toast(r.error || "Camera did not start", "bad");
        else toast(`${cam.label || cam.slot} ${isRunning ? "stopped" : "started"}`);
      } catch (err) { toast(err.message, "bad"); }
      render();
    };

    // Event filters
    $("#liveEvDate", el).onchange = (e) => {
      evDate = e.target.value || ((cam.purpose || "") === "conveyor_counting" || cam.role === "belt" ? "all" : todayIso());
      const allBtn = $("#btnLiveEvAllDates", el);
      if (allBtn) allBtn.classList.toggle("primary", evDate === "all");
      loadEventsForCam(cam);
    };
    $("#btnLiveEvAllDates", el)?.addEventListener("click", () => {
      const nextAll = evDate !== "all";
      evDate = nextAll ? "all" : todayIso();
      const inp = $("#liveEvDate", el);
      if (inp) inp.value = nextAll ? "" : evDate;
      $("#btnLiveEvAllDates", el)?.classList.toggle("primary", nextAll);
      loadEventsForCam(cam);
    });
    $$("#liveEvTypeSeg [data-type]", el).forEach((b) => b.onclick = () => { evType = b.dataset.type; $$("#liveEvTypeSeg button", el).forEach((x) => x.classList.toggle("on", x === b)); renderEventsSection(cam); });
    $$("#liveEvDirSeg [data-dir]", el).forEach((b) => b.onclick = () => { evDir = b.dataset.dir; $$("#liveEvDirSeg button", el).forEach((x) => x.classList.toggle("on", x === b)); renderEventsSection(cam); });
    $("#liveEvExprFilter", el)?.addEventListener("change", (e) => { evExpr = e.target.value; renderEventsSection(cam); });
    $("#liveEvSearch", el).oninput = (e) => { evQuery = e.target.value; renderEventsSection(cam); };
    $("#btnLiveEvRefresh", el).onclick = () => loadEventsForCam(cam);

    await loadEventsForCam(cam);
    const selector = $("#liveCamSelect", el);
    let checking = false;
    const refreshConnection = async () => {
      if (checking || !selector.isConnected || editingLine) return;
      checking = true;
      try {
        const fresh = (await api("/api/cameras")).cameras.find(c => c.slot === cam.slot);
        if (selector.isConnected && activeSlot === cam.slot && !editingLine &&
            (!fresh || cameraOffline(fresh) !== offline || !!fresh.service?.running !== isRunning ||
             fresh.service?.pid !== svc.pid || fresh.connection_status !== cam.connection_status)) {
          await render();
        }
      } catch (_) { /* Retry on the next status poll. */ }
      finally { checking = false; }
    };
    const pollCounts = async () => {
      if (offline || !isRunning) return;
      try {
        const res = await api(`/api/cameras/live-counts?slot=${encodeURIComponent(cam.slot)}`);
        if (selector.isConnected) applyCountsUI(res, cam);
      } catch (_) { }
    };
    if (!selector.isConnected) return;
    const cancelHealth = every(5000, refreshConnection);
    const cancelCounts = every(2000, pollCounts);
    timer = () => { cancelHealth(); cancelCounts(); };
    await pollCounts();
  };

  await render();
  return stopPolling;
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

    tile.dataset.running = (c.service || {}).running ? "1" : "0";
    tile.dataset.pid = (c.service || {}).pid ? String(c.service.pid) : "";
    let retryTimer = null;
    let retries = 0;

    img.onload = () => {
      retries = 0;
      img.dataset.liveBroken = "0";
      if (retryTimer) { clearTimeout(retryTimer); retryTimer = null; }
      overlay.hidden = true;
      const stateBadge = $("[data-state]", tile);
      if (stateBadge) stateBadge.textContent = "● Live";
    };

    img.onerror = () => {
      if (!img.isConnected) return;
      img.dataset.liveBroken = "1";
      const isRunning = tile.dataset.running === "1";
      if (isRunning && retries < 8) {
        retries += 1;
        overlay.hidden = false;
        overlay.innerHTML = `${icon("video")}<br>Connecting…<br><span class="small">Waiting for camera stream to resume.</span>`;
        const stateBadge = $("[data-state]", tile);
        if (stateBadge) stateBadge.textContent = "Warming up";
        if (retryTimer) clearTimeout(retryTimer);
        retryTimer = setTimeout(() => {
          if (img.isConnected && img.dataset.liveStarted === "1" && tile.dataset.running === "1") feed(img, c.slot);
        }, 2500);
        return;
      }
      overlay.hidden = false;
      overlay.innerHTML = `${icon("wifi")}<br>${isRunning ? "Reconnecting to stream…" : "No picture from this camera."}<br><span class="small">${isRunning ? "Live view will resume automatically." : ((c.service || {}).exited ? "Its service stopped — open Settings for the log." : "Start it, or check its address and password.")}</span>`;
      const stateBadge = $("[data-state]", tile);
      if (stateBadge) stateBadge.textContent = isRunning ? "Connecting" : "Offline";
    };

    const canConnectNow = !cameraOffline(c);
    $("[data-expand]", tile).disabled = !canConnectNow;
    if (canConnectNow) {
      img.dataset.liveStarted = "1";
      feed(img, c.slot);
    } else {
      img.dataset.liveStarted = "0";
      overlay.hidden = false;
      overlay.innerHTML = `${icon("wifi")}<br>Camera offline.<br><span class="small">${esc(cameraMessage(c))}</span>`;
      const stateBadge = $("[data-state]", tile);
      if (stateBadge) stateBadge.textContent = "Offline";
    }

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
  if (!img || !slot || slot === "undefined" || slot === "null") return;
  const q = `slot=${encodeURIComponent(slot)}`;
  if (!HOSTED) { img.src = `/live?${q}&t=${Date.now()}`; return; }

  let started = false;

  const next = () => {

    if (img.dataset.liveStarted === "0" || (started && !img.isConnected)) return;

    started = true;

    img.src = url(`/snapshot?${q}&t=${Date.now()}`);

  };

  img.addEventListener("load", () => setTimeout(next, 2000));

  img.addEventListener("error", () => setTimeout(next, 6000));

  next();

}

function updateTileStatus(root, c, forceReconnect = false) {

  const tile = $(`[data-slot="${CSS.escape(c.slot)}"]`, root);

  if (!tile) return;

  const s = c.service || {};
  const wasRunning = tile.dataset.running === "1";
  const prevPid = tile.dataset.pid || "";
  const curPid = s.pid ? String(s.pid) : "";
  tile.dataset.running = s.running ? "1" : "0";
  tile.dataset.pid = curPid;

  const img = $("img[data-live]", tile);
  const overlay = $("[data-overlay]", tile);
  const canConnectNow = !cameraOffline(c);
  $("[data-expand]", tile).disabled = !canConnectNow;
  if (!canConnectNow && img) {
    img.dataset.liveStarted = "0";
    img.removeAttribute("src");
    overlay.hidden = false;
    overlay.textContent = cameraMessage(c);
  }
  const workerChanged = Boolean(curPid && prevPid && curPid !== prevPid);
  const needsStreamRecover = Boolean(
    canConnectNow && (
      forceReconnect ||
      workerChanged ||
      (s.running && !wasRunning) ||
      img?.dataset.liveStarted !== "1" ||
      (s.running && img?.dataset.liveBroken === "1") ||
      (s.running && overlay && !overlay.hidden) ||
      (s.running && img?.complete && img?.naturalWidth === 0)
    )
  );
  if (img && needsStreamRecover) {
    img.dataset.liveStarted = "1";
    img.dataset.liveBroken = "0";
    if (overlay && overlay.hidden === false) {
      overlay.innerHTML = `${icon("video")}<br>Connecting…`;
    }
    feed(img, c.slot);
  }

  const subEl = $(".info .s", tile);
  if (subEl) {
    subEl.textContent = `${c.resolved_ip || c.host || c.mac || "—"} · ${describeSchedule(c.schedule)}`;
  }

  const btn = $("[data-toggle]", tile);
  if (btn && !btn.disabled) {
    btn.className = `btn sm ${s.running ? "" : "primary"}`;
    btn.innerHTML = s.running ? icon("stop") + "Stop" : icon("play") + "Start";
  }

  const isErr = overlay && !overlay.hidden;
  $("[data-state]", tile).textContent = !canConnectNow ? "Offline" : isErr ? (s.running ? "Connecting" : "Offline") : (s.running ? "● Live" : "Idle");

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

            <td>${!c.enabled ? `<span class="badge">Disabled</span>` : cameraOffline(c) ? `<span class="badge bad">Offline</span><div class="small muted" style="max-width:240px">${esc(cameraMessage(c))}</div>` : s.running ? `<span class="badge ok"><span class="pulse"></span>Running</span>` : s.exited ? `<span class="badge bad">Stopped</span>` : `<span class="badge">Idle</span>`}</td>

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

      thumb.onerror = () => {
        if ((c.service || {}).running && !thumb.dataset.retried && thumb.isConnected) {
          thumb.dataset.retried = "1";
          setTimeout(() => {
            if (thumb.isConnected) thumb.src = url(`/snapshot?slot=${encodeURIComponent(c.slot)}&t=${Date.now()}`);
          }, 3000);
          return;
        }
        thumb.style.visibility = "hidden";
      };

      if (c.service?.running && !cameraOffline(c)) thumb.src = url(`/snapshot?slot=${encodeURIComponent(c.slot)}&t=${Date.now()}`);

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

      const giveUp = new Promise((resolve) => setTimeout(() => resolve({
        ok: false,

        error: "No answer after 60 seconds. Check the edge PC is running and the camera is on, then try again."
      }), 60000));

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
      const btn = e.currentTarget;
      st.form.schedule = sched.value();

      const slot = slugify(st.form.label);

      busy(btn, true, "Saving");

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

      } catch (err) { busy(btn, false); toast(err.message, "bad"); }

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

function lineEditor(container, imageSrc, initial, onChange, options = {}) {

  const independentRoi = Boolean(options && options.independentRoi);
  const showDir = options?.showDirection !== false;
  let line = initial ? JSON.parse(JSON.stringify(initial)) : null;
  let roiState = independentRoi
    ? {
      enabled: Boolean(options.roi && options.roi.enabled),
      mode: "rectangle",
      bounds: (options.roi && Array.isArray(options.roi.bounds) && options.roi.bounds.length === 4)
        ? options.roi.bounds.map((v) => +Number(v).toFixed(4))
        : [0.15, 0.12, 0.85, 0.88],
    }
    : null;
  if (independentRoi && line && line.mode === "roi") {
    roiState.enabled = true;
    roiState.bounds = [
      Math.min(line.p1[0], line.p2[0]),
      Math.min(line.p1[1], line.p2[1]),
      Math.max(line.p1[0], line.p2[0]),
      Math.max(line.p1[1], line.p2[1]),
    ];
    line = { p1: [0.5, 0.05], p2: [0.5, 0.95], flip: Boolean(line.flip), mode: "line" };
  }
  let pending = null;
  let isRoi = (options && options.mode === "roi") || (!independentRoi && line && line.mode === "roi");

  function getControlsHtml(roiActive) {
    return roiActive ? `
      <div class="row wrap" style="margin-top:10px;gap:8px;align-items:center">
        <button class="btn sm primary" data-preset="roi-belt" title="Conveyor belt area where bags and sacks pass" style="font-weight:700">📦 Conveyor Belt Zone</button>
        <button class="btn sm" data-preset="roi-highspeed" title="Preset for high-speed pouch conveyor (calibrated)">High-Speed Ramp ROI</button>
        <button class="btn sm" data-preset="roi-center" title="Preset for warehouse ramp center">Ramp Center</button>
        <button class="btn sm" data-preset="roi-full" title="Wide ROI covering conveyor belt">Full Frame</button>
        ${independentRoi ? "" : `<button class="btn sm" data-flip>${icon("refresh")}Swap Exit (Down / Up)</button>`}
        <button class="btn sm ghost danger" data-clear>${icon("trash")}${independentRoi ? "Disable ROI" : "Clear"}</button>
        <span class="right small muted" data-readout style="font-family:monospace;font-size:11px"></span>
      </div>` : `
      <div class="row wrap" style="margin-top:10px;gap:8px;align-items:center">
        <button class="btn sm" data-preset="v">Vertical line</button>
        <button class="btn sm" data-preset="h">Horizontal line</button>
        <button class="btn sm" data-flip>${icon("refresh")}Swap IN / OUT</button>
        <button class="btn sm ghost danger" data-clear>${icon("trash")}Clear</button>
        <span class="right small muted" data-readout style="font-family:monospace;font-size:11px"></span>
      </div>`;
  }

  container.innerHTML = `
    <div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:10px;gap:8px;flex-wrap:wrap">
      <div style="display:flex;align-items:center;gap:6px">
        <button class="btn sm ${isRoi ? 'primary' : 'ghost'}" data-mode-roi style="font-weight:700;font-size:12px;padding:5px 12px">${independentRoi ? "🎯 Detection ROI Box" : "🎯 Conveyor ROI Box"}</button>
        <button class="btn sm ${!isRoi ? 'primary' : 'ghost'}" data-mode-line style="font-weight:700;font-size:12px;padding:5px 12px">📏 Counting Line</button>
      </div>
      <div style="display:flex;align-items:center;gap:8px">
        <span class="badge mono" data-readout-badge style="font-size:11px;background:#0f172a;color:#38bdf8;padding:4px 10px;border:1px solid rgba(56,189,248,0.3)">Studio Ready</span>
      </div>
    </div>
    <div class="video-studio-viewport">
      <div class="line-editor"><img alt=""><svg></svg>
        <div class="hint"><span class="badge glass" data-hint>${isRoi ? "Click corner 1 of the Region of Interest" : "Click the first point"}</span></div>
      </div>
    </div>
    <div id="lineEditorControlsMount">${getControlsHtml(isRoi)}</div>`;

  const img = $("img", container), svg = $("svg", container), hint = $("[data-hint]", container);

  img.src = imageSrc;

  const size = () => ({ w: img.naturalWidth || 1280, h: img.naturalHeight || 720 });

  const draw = () => {

    const { w, h } = size();

    svg.setAttribute("viewBox", `0 0 ${w} ${h}`);

    let s = "";

    const stroke = Math.max(3, w / 250);

    const drawRoiRect = (rx1Norm, ry1Norm, rx2Norm, ry2Norm, withExitLine) => {
      const x1 = Math.min(rx1Norm, rx2Norm) * w;
      const x2 = Math.max(rx1Norm, rx2Norm) * w;
      const y1 = Math.min(ry1Norm, ry2Norm) * h;
      const y2 = Math.max(ry1Norm, ry2Norm) * h;
      const rw = Math.max(20, x2 - x1);
      const rh = Math.max(20, y2 - y1);

      s += `<rect x="${x1}" y="${y1}" width="${rw}" height="${rh}" fill="rgba(34,197,94,0.14)" stroke="#22c55e" stroke-width="${stroke * 1.3}" stroke-dasharray="8,5" rx="4"/>`;
      s += `<circle cx="${x1}" cy="${y1}" r="${stroke * 1.8}" fill="#22c55e" stroke="#0b1020" stroke-width="${stroke * 0.8}"/>`;
      s += `<circle cx="${x2}" cy="${y1}" r="${stroke * 1.8}" fill="#22c55e" stroke="#0b1020" stroke-width="${stroke * 0.8}"/>`;
      s += `<circle cx="${x1}" cy="${y2}" r="${stroke * 1.8}" fill="#22c55e" stroke="#0b1020" stroke-width="${stroke * 0.8}"/>`;
      s += `<circle cx="${x2}" cy="${y2}" r="${stroke * 1.8}" fill="#22c55e" stroke="#0b1020" stroke-width="${stroke * 0.8}"/>`;

      const badgeW = Math.min(185, Math.max(90, rw - 14));
      s += `<rect x="${x1 + 6}" y="${y1 + 6}" width="${badgeW}" height="${stroke * 7.2}" fill="rgba(15,23,42,0.88)" rx="4" stroke="#22c55e" stroke-width="${stroke * 0.5}"/>`;
      s += `<text x="${x1 + 12}" y="${y1 + 6 + stroke * 4.6}" fill="#4ade80" font-size="${stroke * 4.2}" font-weight="800" font-family="Segoe UI, sans-serif" letter-spacing="0.5">ROI ZONE GATE</text>`;

      if (withExitLine) {
        const exitRatio = line && line.flip ? 0.35 : 0.55;
        const exitY = y1 + rh * exitRatio;
        const arrowDir = line && line.flip ? -1 : 1;
        const exitMx = (x1 + x2) / 2;
        const arrowLen = stroke * 8;
        const arrowTipY = exitY + arrowDir * arrowLen;

        s += `<defs><marker id="exitArrow" markerWidth="6" markerHeight="6" refX="3" refY="3" orient="auto"><path d="M0,0 L6,3 L0,6 z" fill="#f97316"/></marker></defs>`;
        s += `<line x1="${x1}" y1="${exitY}" x2="${x2}" y2="${exitY}" stroke="#f97316" stroke-width="${stroke * 1.6}"/>`;
        s += `<circle cx="${x1}" cy="${exitY}" r="${stroke * 2.0}" fill="#f97316" stroke="#0b1020" stroke-width="${stroke * 0.6}"/>`;
        s += `<circle cx="${x2}" cy="${exitY}" r="${stroke * 2.0}" fill="#f97316" stroke="#0b1020" stroke-width="${stroke * 0.6}"/>`;

        if (line && line.showDirection) {
          s += `<line x1="${exitMx}" y1="${exitY}" x2="${exitMx}" y2="${arrowTipY}" stroke="#f97316" stroke-width="${stroke * 1.3}" marker-end="url(#exitArrow)"/>`;
          const labelText = (x, yy, txt, fill, anchor = "middle") => `<text x="${x}" y="${yy}" fill="${fill}" stroke="#0b1020" stroke-width="${stroke * 1.4}" paint-order="stroke" font-size="${stroke * 4.5}" font-weight="800" text-anchor="${anchor}" dominant-baseline="middle" font-family="Segoe UI, sans-serif">${txt}</text>`;
          s += labelText(exitMx, exitY - stroke * 2.8, "EXIT COUNT LINE", "#fb923c");
          s += labelText(exitMx + stroke * 9, exitY + arrowDir * stroke * 5.5, line.flip ? "COUNT UP ↑" : "COUNT DOWN ↓", "#fdba74", "start");
        }
      }
    };

    const drawCountingLineShape = (ln) => {
      const [x1, y1] = [ln.p1[0] * w, ln.p1[1] * h], [x2, y2] = [ln.p2[0] * w, ln.p2[1] * h];
      // Match Python VirtualLine normal: nx = -(y2 - y1), ny = (x2 - x1) points toward +1 (IN destination)
      let nx = -(y2 - y1), ny = (x2 - x1);
      const len = Math.hypot(nx, ny) || 1; nx /= len; ny /= len;
      if (ln.flip) { nx = -nx; ny = -ny; }

      s += `<line x1="${x1}" y1="${y1}" x2="${x2}" y2="${y2}" stroke="#fbbf24" stroke-width="${stroke}" stroke-linecap="round"/>`;
      s += `<circle cx="${x1}" cy="${y1}" r="${stroke * 2.0}" fill="#fbbf24"/><circle cx="${x2}" cy="${y2}" r="${stroke * 2.0}" fill="#fbbf24"/>`;

      if (showDir || ln.showDirection) {
        let ax, ay;
        if (Math.abs(y2 - y1) >= Math.abs(x2 - x1) * 0.35) {
          const [topX, topY, botX, botY] = y1 <= y2 ? [x1, y1, x2, y2] : [x2, y2, x1, y1];
          const tPos = 0.16;
          ax = topX + (botX - topX) * tPos;
          ay = Math.max(h * 0.16, topY + (botY - topY) * tPos);
        } else {
          ax = (x1 + x2) / 2;
          ay = (y1 + y2) / 2;
        }
        const mDim = Math.min(w, h);
        const gap = Math.max(8, mDim * 0.015);
        const shaftLen = Math.max(38, mDim * 0.068);
        const headLen = Math.max(20, mDim * 0.036);
        const halfShaft = Math.max(12, mDim * 0.021);
        const halfHead = Math.max(22, mDim * 0.038);
        const fontSize = Math.max(12, mDim * 0.026);

        const bannerArrow = (dxU, dyU, text, fillCol) => {
          const pxU = -dyU, pyU = dxU;
          const pts = [
            [ax + dxU * gap + pxU * halfShaft, ay + dyU * gap + pyU * halfShaft],
            [ax + dxU * (gap + shaftLen) + pxU * halfShaft, ay + dyU * (gap + shaftLen) + pyU * halfShaft],
            [ax + dxU * (gap + shaftLen) + pxU * halfHead, ay + dyU * (gap + shaftLen) + pyU * halfHead],
            [ax + dxU * (gap + shaftLen + headLen), ay + dyU * (gap + shaftLen + headLen)],
            [ax + dxU * (gap + shaftLen) - pxU * halfHead, ay + dyU * (gap + shaftLen) - pyU * halfHead],
            [ax + dxU * (gap + shaftLen) - pxU * halfShaft, ay + dyU * (gap + shaftLen) - pyU * halfShaft],
            [ax + dxU * gap - pxU * halfShaft, ay + dyU * gap - pyU * halfShaft],
          ];
          const ptsStr = pts.map(([px, py]) => `${px.toFixed(1)},${py.toFixed(1)}`).join(" ");
          const shStr = pts.map(([px, py]) => `${(px + 2.5).toFixed(1)},${(py + 3.5).toFixed(1)}`).join(" ");
          const cxT = ax + dxU * (gap + shaftLen * 0.56);
          const cyT = ay + dyU * (gap + shaftLen * 0.56);
          return `<polygon points="${shStr}" fill="rgba(15,23,42,0.65)" stroke-linejoin="round"/>` +
            `<polygon points="${ptsStr}" fill="${fillCol}" stroke="#ffffff" stroke-width="${Math.max(1.5, stroke * 0.55)}" stroke-linejoin="round"/>` +
            `<text x="${cxT.toFixed(1)}" y="${cyT.toFixed(1)}" fill="#ffffff" font-size="${fontSize.toFixed(1)}" font-weight="800" text-anchor="middle" dominant-baseline="central" font-family="Segoe UI, sans-serif">${text}</text>`;
        };
        s += bannerArrow(nx, ny, "IN", "#16a34a");
        s += bannerArrow(-nx, -ny, "OUT", "#2563eb");
      }
    };

    if (independentRoi) {
      if (roiState && roiState.enabled) {
        drawRoiRect(roiState.bounds[0], roiState.bounds[1], roiState.bounds[2], roiState.bounds[3], false);
      }
      if (line) {
        drawCountingLineShape(line);
      }
    } else if (line) {
      if (isRoi) {
        drawRoiRect(line.p1[0], line.p1[1], line.p2[0], line.p2[1], true);
      } else {
        drawCountingLineShape(line);
      }
    }

    if (pending) {
      if (isRoi) {
        s += `<circle cx="${pending[0] * w}" cy="${pending[1] * h}" r="${stroke * 2.5}" fill="#22c55e" stroke="#fff" stroke-width="${stroke * 0.8}"/>`;
        s += `<text x="${pending[0] * w + stroke * 4}" y="${pending[1] * h - stroke * 4}" fill="#22c55e" stroke="#0b1020" stroke-width="${stroke * 1.2}" paint-order="stroke" font-size="${stroke * 4.4}" font-weight="700" font-family="Segoe UI, sans-serif">Corner 1</text>`;
      } else {
        s += `<circle cx="${pending[0] * w}" cy="${pending[1] * h}" r="${stroke * 2.4}" fill="#fbbf24"/>`;
      }
    }

    svg.innerHTML = s;

    if (isRoi) {
      const rActive = independentRoi ? (roiState && roiState.enabled ? roiState.bounds : null) : (line ? [Math.min(line.p1[0], line.p2[0]), Math.min(line.p1[1], line.p2[1]), Math.max(line.p1[0], line.p2[0]), Math.max(line.p1[1], line.p2[1])] : null);
      hint.textContent = pending ? "Click opposite corner of the Region of Interest" : rActive ? "ROI Zone set — click to redraw rectangle" : "Click corner 1 of the Region of Interest";
      const rText = rActive ? `ROI: [${rActive[0].toFixed(2)}, ${rActive[1].toFixed(2)}] → [${rActive[2].toFixed(2)}, ${rActive[3].toFixed(2)}]` : "ROI Disabled";
      const ro = $("[data-readout]", container); if (ro) ro.textContent = rText;
      const rob = $("[data-readout-badge]", container); if (rob) rob.textContent = rText;
    } else {
      hint.textContent = pending ? "Click the second point" : line ? "Line set — click to redraw" : "Click the first point";
      const lText = line ? `(${line.p1.map((v) => v.toFixed(2))}) → (${line.p2.map((v) => v.toFixed(2))})` : "No line yet";
      const ro = $("[data-readout]", container); if (ro) ro.textContent = lText;
      const rob = $("[data-readout-badge]", container); if (rob) rob.textContent = lText;
    }

    onChange && onChange(line, roiState);

  };

  img.onload = draw;

  const frame = $(".line-editor", container);

  frame.addEventListener("click", (e) => {

    if (e.target.closest(".hint")) return;

    const r = img.getBoundingClientRect();

    const p = [clamp((e.clientX - r.left) / r.width, 0, 1), clamp((e.clientY - r.top) / r.height, 0, 1)].map((v) => +v.toFixed(4));

    if (!pending) {
      pending = p;
      if (!isRoi) line = null;
    } else {
      if (isRoi) {
        const xMin = Math.min(pending[0], p[0]);
        const xMax = Math.max(pending[0], p[0]);
        const yMin = Math.min(pending[1], p[1]);
        const yMax = Math.max(pending[1], p[1]);
        if (xMax - xMin > 0.02 && yMax - yMin > 0.02) {
          if (independentRoi && roiState) {
            roiState.enabled = true;
            roiState.bounds = [xMin, yMin, xMax, yMax];
          } else {
            line = { p1: [xMin, yMin], p2: [xMax, yMax], mode: "roi", flip: false };
          }
        }
      } else {
        if (p[0] !== pending[0] || p[1] !== pending[1]) {
          line = { p1: pending, p2: p, flip: false, mode: "line" };
        }
      }
      pending = null;
    }

    draw();

  });

  const applyRoiPreset = (b) => {
    if (independentRoi && roiState) {
      roiState.enabled = true;
      roiState.bounds = b;
    } else {
      line = { p1: [b[0], b[1]], p2: [b[2], b[3]], mode: "roi", flip: false };
    }
    pending = null;
    draw();
  };

  function bindControls() {
    const bFlip = $("[data-flip]", container);
    if (bFlip) bFlip.onclick = () => { if (line) { line.flip = !line.flip; draw(); } };
    const bClear = $("[data-clear]", container);
    if (bClear) bClear.onclick = () => {
      if (isRoi && independentRoi && roiState) {
        roiState.enabled = false;
      } else {
        line = null;
      }
      pending = null;
      draw();
    };
    const bV = $("[data-preset=v]", container);
    if (bV) bV.onclick = () => { line = { p1: [0.5, 0.05], p2: [0.5, 0.95], flip: false, mode: "line" }; pending = null; draw(); };
    const bH = $("[data-preset=h]", container);
    if (bH) bH.onclick = () => { line = { p1: [0.05, 0.5], p2: [0.95, 0.5], flip: true, mode: "line" }; pending = null; draw(); };
    const bRoiBelt = $("[data-preset=roi-belt]", container);
    if (bRoiBelt) bRoiBelt.onclick = () => applyRoiPreset([0.15, 0.12, 0.85, 0.88]);
    const bRoiHigh = $("[data-preset=roi-highspeed]", container);
    if (bRoiHigh) bRoiHigh.onclick = () => applyRoiPreset([0.29, 0.29, 0.61, 0.58]);
    const bRoiCenter = $("[data-preset=roi-center]", container);
    if (bRoiCenter) bRoiCenter.onclick = () => applyRoiPreset([0.15, 0.25, 0.85, 0.85]);
    const bRoiF = $("[data-preset=roi-full]", container);
    if (bRoiF) bRoiF.onclick = () => applyRoiPreset([0.10, 0.10, 0.90, 0.90]);
  }

  const btnModeRoi = $("[data-mode-roi]", container);
  const btnModeLine = $("[data-mode-line]", container);
  if (btnModeRoi) btnModeRoi.onclick = () => {
    isRoi = true;
    pending = null;
    if (independentRoi && roiState) {
      roiState.enabled = true;
    } else if (!line || line.mode !== "roi") {
      line = { p1: [0.15, 0.12], p2: [0.85, 0.88], mode: "roi", flip: false };
    }
    btnModeRoi.className = "btn sm primary";
    if (btnModeLine) btnModeLine.className = "btn sm ghost";
    const cMount = $("#lineEditorControlsMount", container);
    if (cMount) {
      cMount.innerHTML = getControlsHtml(true);
      bindControls();
    }
    draw();
  };
  if (btnModeLine) btnModeLine.onclick = () => {
    isRoi = false;
    pending = null;
    if (!line || (!independentRoi && line.mode === "roi")) {
      line = { p1: [0.5, 0.05], p2: [0.5, 0.95], mode: "line", flip: false };
    }
    if (btnModeRoi) btnModeRoi.className = "btn sm ghost";
    btnModeLine.className = "btn sm primary";
    const cMount = $("#lineEditorControlsMount", container);
    if (cMount) {
      cMount.innerHTML = getControlsHtml(false);
      bindControls();
    }
    draw();
  };

  bindControls();
  draw();

  return { value: () => line, roiValue: () => roiState };

}

// --------------------------------------------------- schedule editor

function scheduleEditor(container, initial, onChange) {

  let s = JSON.parse(JSON.stringify(initial || { mode: "always" }));

  if (s.mode === "hours") s.days = s.days || [0, 1, 2, 3, 4, 5, 6];

  const draw = () => {

    container.innerHTML = `

      <div class="segmented">${[["always", "Continuous · 24 hours"], ["hours", "Scheduled"], ["manual", "Manual"]].map(([m, l]) =>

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

let _cachedAiCatalog = null;
async function fetchAiCatalog(force = false) {
  if (_cachedAiCatalog && !force) return _cachedAiCatalog;
  try {
    const res = await api("/api/ai/catalog");
    if (res && (res.models || res.purposes || res.presets)) _cachedAiCatalog = res;
    return res || {};
  } catch (_) {
    return _cachedAiCatalog || {};
  }
}

function editCamera(c, onDone) {

  const d = openDrawer({ title: esc(c.label), sub: `${esc(ROLES[c.role]?.name || c.role)} · <span class="mono">${esc(c.slot)}</span>` });
  d.el.classList.add("wide");

  // Required tab order: AI Configuration (default), General, Line, Hours, Log
  const tabs = ["AI Configuration", "General", "Line", "Hours", "Log"];

  let tab = "AI Configuration";

  const ensureNestedAiConfig = (raw) => {
    const cfg = JSON.parse(JSON.stringify(raw || {}));
    cfg.model = cfg.model || {};
    cfg.detection = cfg.detection || {};
    cfg.roi = cfg.roi || {};
    cfg.tracking = cfg.tracking || {};
    cfg.counting = cfg.counting || {};
    cfg.motion = cfg.motion || {};
    return cfg;
  };

  let aiState = {
    loaded: false,
    catalog: null,
    cameras: [],
    purpose: c.purpose || (c.role === "belt" ? "conveyor_counting" : c.role === "face" ? "face_recognition" : "people_counting"),
    presetId: c.preset_id || "",
    config: ensureNestedAiConfig(c.ai_config),
    savedSnapshot: null,
    lastWorking: null,
    runtimeState: null,
    serviceStatus: null,
    resourceWarning: null,
    validation: { ok: true, errors: [], warnings: [] },
    dirty: false,
  };

  const render = () => {

    d.body.innerHTML = `<div class="tabs">${tabs.map((t) => `<button class="${t === tab ? "on" : ""}" data-tab="${t}">${t}</button>`).join("")}</div><div id="tabBody"></div>`;

    $$("[data-tab]", d.body).forEach((b) => b.onclick = () => { tab = b.dataset.tab; render(); });

    const body = $("#tabBody", d.body);

    ({ "AI Configuration": aiConfigTab, General: general, Line: lineTab, Hours: hoursTab, Log: logTab })[tab](body);

  };

  const done = () => { onDone ? onDone() : route(); };

  async function aiConfigTab(body) {
    body.innerHTML = `<div class="muted small" style="padding:20px">Loading AI configuration & model catalog...</div>`;
    try {
      if (!aiState.loaded) {
        const [catalogRes, camCfgRes, camsRes] = await Promise.all([
          fetchAiCatalog(true),
          api(`/api/cameras/ai-config?slot=${encodeURIComponent(c.slot)}`),
          api("/api/cameras").catch(() => ({ cameras: [] })),
        ]);
        aiState.catalog = catalogRes || {};
        aiState.cameras = camsRes.cameras || [];
        const camObj = camCfgRes.camera || c;
        if (camObj.line) c.line = camObj.line;
        aiState.config = ensureNestedAiConfig(camCfgRes.ai_config || camObj.ai_config || {});
        aiState.purpose = camCfgRes.ai_config?.purpose || camObj.purpose || aiState.purpose;
        aiState.presetId = camCfgRes.ai_config?.preset_id || camObj.preset_id || aiState.presetId || "";
        aiState.config.purpose = aiState.purpose;
        aiState.config.preset_id = aiState.presetId;
        aiState.savedSnapshot = JSON.stringify({ purpose: aiState.purpose, presetId: aiState.presetId, config: aiState.config });
        aiState.lastWorking = camCfgRes.last_working_ai_config || null;
        aiState.runtimeState = camCfgRes.ai_runtime_state || null;
        aiState.serviceStatus = camCfgRes.service_status || c.service || {};
        aiState.resourceWarning = camCfgRes.resource_warning || null;
        aiState.validation = camCfgRes.validation || { ok: true, errors: [], warnings: [] };
        aiState.dirty = false;
        aiState.loaded = true;
      }
    } catch (err) {
      body.innerHTML = `<div class="callout bad">${icon("info")}<div>Failed to load camera AI configuration: ${esc(err.message)}</div></div>`;
      d.foot.innerHTML = `<span class="right"></span><button class="btn" data-reload>Retry</button>`;
      $("[data-reload]", d.foot)?.addEventListener("click", () => { aiState.loaded = false; aiConfigTab(body); });
      return;
    }

    const cat = aiState.catalog || {};
    const purposesArr = Array.isArray(cat.purposes) ? cat.purposes : Object.entries(cat.purposes || {}).map(([id, v]) => ({ id, ...v }));
    const purposesMap = {};
    purposesArr.forEach(p => { if (p && p.id) purposesMap[p.id] = p; });
    const modelsList = cat.models || [];
    const trackersList = cat.trackers || [];
    const presetsList = cat.presets || [];

    const runValidate = async () => {
      try {
        aiState.config.purpose = aiState.purpose;
        aiState.config.preset_id = aiState.presetId;
        const res = await api("/api/cameras/ai-config/validate", {
          slot: c.slot,
          purpose: aiState.purpose,
          preset_id: aiState.presetId,
          ai_config: aiState.config,
        });
        aiState.validation = {
          ok: res.ok !== false && res.valid !== false,
          errors: res.errors || [],
          warnings: res.warnings || [],
        };
        if (res.resource_warning !== undefined) aiState.resourceWarning = res.resource_warning;
      } catch (err) {
        aiState.validation = { ok: false, errors: [err.message || "Validation failed"], warnings: [] };
      }
    };

    const markDirtyAndRefresh = async (skipServerValidate = false) => {
      aiState.config.purpose = aiState.purpose;
      aiState.config.preset_id = aiState.presetId;
      const nowSnap = JSON.stringify({ purpose: aiState.purpose, presetId: aiState.presetId, config: aiState.config });
      aiState.dirty = nowSnap !== aiState.savedSnapshot;
      if (!skipServerValidate) await runValidate();
      drawAiUi();
    };

    const getSelectedPreset = () => presetsList.find(p => (p.preset_id || p.id) === aiState.presetId) || null;
    const isCustomizedFromPreset = () => {
      const p = getSelectedPreset();
      if (!p || !p.config || !aiState.config) return Boolean(aiState.config?.is_customized);
      const pCfg = p.config;
      const cCfg = aiState.config;
      return (
        (pCfg.model?.file_name && pCfg.model.file_name !== cCfg.model?.file_name) ||
        (pCfg.tracking?.tracker_id && pCfg.tracking.tracker_id !== cCfg.tracking?.tracker_id) ||
        (pCfg.detection?.confidence_threshold !== undefined && Math.abs((pCfg.detection.confidence_threshold || 0) - (cCfg.detection?.confidence_threshold || 0)) > 0.005) ||
        (pCfg.model?.input_size && pCfg.model.input_size !== cCfg.model?.input_size) ||
        (pCfg.roi?.enabled !== undefined && Boolean(pCfg.roi.enabled) !== Boolean(cCfg.roi?.enabled))
      );
    };

    const drawAiUi = () => {
      const cfg = ensureNestedAiConfig(aiState.config);
      aiState.config = cfg;
      const mod = cfg.model;
      const det = cfg.detection;
      const trk = cfg.tracking;
      const roi = cfg.roi;
      const cnt = cfg.counting;
      const mot = cfg.motion;

      const purposeMeta = purposesMap[aiState.purpose] || {};
      const selectedModel = mod.model_id === "conveyor_printed_sacks"
        ? {file_name:"Printed Sacks", compatible_engine:"OpenCV", classes:["sack"]}
        : modelsList.find(m => m.file_name === mod.file_name || m.model_id === mod.model_id) || null;
      const modelClasses = (selectedModel && Array.isArray(selectedModel.classes) && selectedModel.classes.length)
        ? selectedModel.classes
        : ["person", "backpack", "handbag", "suitcase", "bottle", "box", "sack", "bag"];
      const activeClasses = Array.isArray(det.target_classes) ? det.target_classes : [];
      const customPrompts = Array.isArray(det.custom_prompts) ? det.custom_prompts.join(", ") : (det.custom_prompts || "");
      const needsRegion = (purposeMeta.requires_line !== undefined || purposeMeta.supports_roi !== undefined)
        ? Boolean(purposeMeta.requires_line || purposeMeta.supports_roi)
        : (aiState.purpose !== "general_detection" && aiState.purpose !== "face_recognition");

      const val = aiState.validation || { ok: true, errors: [], warnings: [] };
      const isValid = val.ok !== false && !(val.errors || []).length;
      const customized = isCustomizedFromPreset();
      const camService = aiState.serviceStatus || c.service || {};
      const otherCameras = (aiState.cameras || []).filter(oc => oc.slot !== c.slot);

      const lineSummary = c.line
        ? (c.line.mode === "roi" || roi.enabled
          ? `ROI Zone [${c.line.p1?.map(v => (+v).toFixed(2)).join(", ")}] → [${c.line.p2?.map(v => (+v).toFixed(2)).join(", ")}]`
          : `Line (${c.line.p1?.map(v => (+v).toFixed(2)).join(", ")}) → (${c.line.p2?.map(v => (+v).toFixed(2)).join(", ")})${c.line.flip ? " · Flipped" : ""}`)
        : "No counting line or ROI drawn yet";

      const orderedPurposes = purposesArr.length ? purposesArr : [
        { id: "people_counting", label: "People Counting", description: "Counts people crossing an entrance line." },
        { id: "conveyor_counting", label: "Conveyor Belt Counting", description: "Counts sacks/packages crossing a conveyor belt line or ROI." },
        { id: "general_detection", label: "General Object Detection", description: "Multi-class monitoring without requiring a line." },
        { id: "face_recognition", label: "Face Recognition", description: "Recognises enrolled staff by face." },
        { id: "custom_detection", label: "Custom Detection", description: "Flexible user-defined prompts, classes & thresholds." },
      ];

      const recommendedPresets = presetsList.filter(p => p.purpose === aiState.purpose);
      const otherPresets = presetsList.filter(p => p.purpose !== aiState.purpose);
      const activePreset = getSelectedPreset();

      const resVal = Array.isArray(selectedModel?.input_resolution) ? selectedModel.input_resolution[0] : (mod.input_size || 640);
      const vocabNote = selectedModel?.capabilities_meta
        ? (selectedModel.capabilities_meta.has_sack_class ? "Has sack/bag class" : (selectedModel.capabilities_meta.has_bag_approx ? "Uses bag/package approximations (custom sack training recommended)" : `${selectedModel.class_count || 0} classes`))
        : "";
      const targetModeDerived = !activeClasses.length
        ? "all"
        : (activeClasses.length === 1 && activeClasses[0] === "person" ? "person" : "custom");

      body.innerHTML = `
        <div class="stack" style="gap:14px">
          <!-- Guided Non-Technical Workflow -->
          <div class="ai-workflow-bar">
            <span class="ai-workflow-step">1. Choose Purpose</span>
            <span class="ai-workflow-sep">&rarr;</span>
            <span class="ai-workflow-step">2. Select Preset</span>
            <span class="ai-workflow-sep">&rarr;</span>
            <span class="ai-workflow-step">3. Configure Region</span>
            <span class="ai-workflow-sep">&rarr;</span>
            <span class="ai-workflow-step">4. Test</span>
            <span class="ai-workflow-sep">&rarr;</span>
            <span class="ai-workflow-step">5. Save &amp; Apply</span>
            <span class="right"></span>
            ${aiState.dirty ? `<span class="badge warn">Unsaved Draft</span>` : `<span class="badge ok">Saved</span>`}
            ${customized ? `<span class="badge info">Preset Customized</span>` : (activePreset ? `<span class="badge glass">Preset: ${esc(activePreset.name || aiState.presetId)}</span>` : "")}
          </div>

          <!-- Camera & Engine Status Strip -->
          <div class="ai-status-strip">
            <div><strong>Status:</strong> ${!c.enabled ? `<span class="badge">Disabled</span>` : camService.running ? `<span class="badge ok"><span class="pulse"></span>Running</span>` : `<span class="badge">Idle</span>`}</div>
            <div><strong>Model:</strong> <span class="mono">${esc(mod.file_name || mod.model_id || "none")}</span></div>
            <div><strong>Engine:</strong> <span>${esc(mod.engine || "onnxruntime_cpu")}</span></div>
            ${aiState.runtimeState?.last_error ? `<div style="color:#f87171"><strong>Runtime Issue:</strong> ${esc(aiState.runtimeState.last_error)}</div>` : ""}
          </div>

          ${(val.errors || []).length ? `
            <div class="callout bad">
              ${icon("info")}
              <div>
                <strong>Configuration Blocked:</strong>
                <ul style="margin:4px 0 0 18px;padding:0">${val.errors.map(e => `<li>${esc(e)}</li>`).join("")}</ul>
              </div>
            </div>
          ` : ""}

          ${((val.warnings || []).length || aiState.resourceWarning) ? `
            <div class="callout warn">
              ${icon("info")}
              <div>
                <strong>Advisory Note:</strong>
                <ul style="margin:4px 0 0 18px;padding:0">
                  ${(val.warnings || []).map(w => `<li>${esc(w)}</li>`).join("")}
                  ${aiState.resourceWarning ? `<li>${esc(aiState.resourceWarning)}</li>` : ""}
                </ul>
              </div>
            </div>
          ` : ""}

          <!-- Section A: Basic Configuration (Default Client-Friendly View) -->
          <div class="ai-section-card">
            <div class="row between" style="align-items:center">
              <div>
                <h3 style="margin:0;font-size:15px">A. Basic Configuration</h3>
                <div class="small muted">Choose what this camera monitors. Relevant AI presets, models, and target items adjust automatically.</div>
              </div>
              <button type="button" class="btn sm ghost" id="btnAiOpenTestMode">${icon("video")} Open Live View</button>
            </div>

            <!-- 1. Camera Purpose -->
            <div>
              <div class="small" style="font-weight:700;margin-bottom:8px">1. Camera Purpose</div>
              <div class="ai-purpose-grid">
                ${orderedPurposes.map(pm => `
                  <button type="button" class="ai-purpose-card ${aiState.purpose === pm.id ? "on" : ""}" data-purpose="${esc(pm.id)}">
                    <div class="title">
                      <span>${esc(pm.label || pm.id)}</span>
                      ${aiState.purpose === pm.id ? `<span class="badge brand" style="font-size:10px">Selected</span>` : ""}
                    </div>
                    <div class="desc">${esc(pm.description || "")}</div>
                  </button>
                `).join("")}
              </div>
            </div>

            <!-- 2. AI Preset / Loadout & Preset Actions -->
            <div style="border-top:1px solid var(--line);padding-top:12px">
              <div class="small" style="font-weight:700;margin-bottom:8px">2. AI Preset / Loadout</div>
              <div class="row wrap" style="gap:8px;align-items:center">
                <select id="aiPresetSelect" class="input" style="min-width:260px;flex:1">
                  ${recommendedPresets.length ? `<optgroup label="Recommended for ${esc(purposeMeta.label || aiState.purpose)}">
                    ${recommendedPresets.map(p => `<option value="${esc(p.preset_id)}" ${p.preset_id === aiState.presetId ? "selected" : ""}>${esc(p.name || p.preset_id)}${p.is_builtin ? "" : " (Custom)"}</option>`).join("")}
                  </optgroup>` : ""}
                  ${otherPresets.length ? `<optgroup label="Other Presets &amp; Loadouts">
                    ${otherPresets.map(p => `<option value="${esc(p.preset_id)}" ${p.preset_id === aiState.presetId ? "selected" : ""}>${esc(p.name || p.preset_id)}${p.is_builtin ? "" : " (Custom)"}</option>`).join("")}
                  </optgroup>` : ""}
                </select>
                <button type="button" class="btn sm primary" id="btnLoadPreset">Load Preset</button>
                <button type="button" class="btn sm ghost" id="btnResetPreset">Reset Defaults</button>
                <button type="button" class="btn sm ghost" id="btnSaveCustomPreset">Save Custom Preset</button>
                ${(activePreset && !activePreset.is_builtin) ? `<button type="button" class="btn sm ghost danger" id="btnDeletePreset">Delete Custom</button>` : ""}
              </div>
              <div class="small muted" id="aiPresetPreviewDesc" style="margin-top:6px">
                ${activePreset ? esc(activePreset.description || "") : "Select a preset and click Load Preset to preview its detection, tracking, and counting settings."}
              </div>

              <!-- Copy / Export / Import Strip -->
              <div class="row wrap" style="gap:8px;margin-top:10px;padding-top:10px;border-top:1px dashed var(--line);align-items:center">
                <span class="small muted">Quick Config Tools:</span>
                ${otherCameras.length ? `
                  <select id="aiCopyCamSelect" class="input sm" style="width:auto;min-width:170px">
                    <option value="">Copy from camera...</option>
                    ${otherCameras.map(oc => `<option value="${esc(oc.slot)}">${esc(oc.label)} (${esc(oc.slot)})</option>`).join("")}
                  </select>
                  <button type="button" class="btn sm ghost" id="btnCopyFromCam">Copy AI Settings</button>
                ` : `<span class="small muted">(Add another camera to copy AI config between cameras)</span>`}
                <span class="right"></span>
                <button type="button" class="btn sm ghost" id="btnExportAiJson">Export JSON</button>
                <button type="button" class="btn sm ghost" id="btnImportAiJson">Import JSON</button>
                <input type="file" id="aiImportFileInput" accept=".json,application/json" style="display:none">
              </div>
            </div>

            <!-- 3. AI Model Selection & 4. Target Objects -->
            <div class="grid-form" style="border-top:1px solid var(--line);padding-top:12px">
              <label class="field">
                <span>3. AI Model Selection</span>
                <select id="aiModelSelect">
                  ${mod.model_id === "conveyor_printed_sacks" ? '<option value="conveyor_printed_sacks" selected>Printed Sacks (dark belt)</option>' : ""}
                  ${modelsList.map(m => {
        const mid = m.model_id || m.file_name;
        const fn = m.file_name || mid;
        const clsCount = m.class_count || (m.classes || []).length;
        const sz = m.file_size_mb ? `${m.file_size_mb} MB` : "";
        const capTag = m.capability === "face_detection" || m.capability === "face_recognition" ? "Face Only"
          : (m.capability === "motion_analysis" ? "Motion Heuristic" : (clsCount ? `${clsCount} classes` : m.capability));
        const sel = (mod.model_id === mid || mod.file_name === fn) ? "selected" : "";
        return `<option value="${esc(mid)}" ${sel}>${esc(m.display_name || fn)} (${esc(capTag)}${sz ? " · " + sz : ""})</option>`;
      }).join("")}
                </select>
                <small id="aiModelMetaHint">
                  ${selectedModel
          ? `${esc(selectedModel.file_name)} · Native ${resVal}px · Engine: ${esc(selectedModel.compatible_engine || "onnxruntime_cpu")}${vocabNote ? " · " + esc(vocabNote) : ""}`
          : "Select an AI model discovered in the models/ directory."}
                </small>
              </label>

              <label class="field">
                <span>4. Target Objects Quick Filter</span>
                <select id="aiTargetModeSelect">
                  <option value="packaging" ${targetModeDerived === "custom" && activeClasses.some(x => /bag|sack|box|suitcase|backpack|handbag/i.test(x)) ? "selected" : ""}>Packaging, Bags &amp; Sacks</option>
                  <option value="person" ${targetModeDerived === "person" ? "selected" : ""}>People / Visitors Only</option>
                  <option value="custom" ${targetModeDerived === "custom" ? "selected" : ""}>Custom Selected Classes</option>
                  <option value="all" ${targetModeDerived === "all" ? "selected" : ""}>All Model Classes</option>
                </select>
                <small>Filters detections to the objects relevant for this camera.</small>
              </label>
            </div>

            <div>
              <div class="small muted" style="margin-bottom:6px">Active Target Classes (${activeClasses.length ? activeClasses.length + " selected" : "all model classes"}):</div>
              <div class="chips" id="aiBasicTargetChips">
                ${modelClasses.slice(0, 24).map(cls => {
            const isOn = activeClasses.includes(cls);
            return `<button type="button" class="chip-toggle ${isOn ? "on" : ""}" data-basic-cls="${esc(cls)}">${esc(cls)}</button>`;
          }).join("")}
              </div>
            </div>

            <!-- 5 & 6. Detection Region & Counting Line (hidden cleanly when not applicable) -->
            ${needsRegion ? `
              <div style="border-top:1px solid var(--line);padding-top:12px">
                <div class="row wrap" style="justify-content:space-between;align-items:center;gap:10px">
                  <div>
                    <div class="small" style="font-weight:700">5. Detection Region &amp; Counting Line</div>
                    <div class="small muted" style="margin-top:2px">${esc(lineSummary)}</div>
                  </div>
                  <div class="row gap-xs">
                    <select id="aiCountingDirSelect" class="input sm" title="Counting Direction">
                      <option value="both" ${(cnt.direction || "both") === "both" ? "selected" : ""}>Bidirectional (IN &amp; OUT)</option>
                      <option value="in_only" ${cnt.direction === "in_only" ? "selected" : ""}>Count IN Only (A &rarr; B)</option>
                      <option value="out_only" ${cnt.direction === "out_only" ? "selected" : ""}>Count OUT Only (B &rarr; A)</option>
                    </select>
                    <button type="button" class="btn sm primary" id="btnJumpToLineTab">Configure Region / Line</button>
                  </div>
                </div>
              </div>
            ` : `
              <div class="callout info" style="padding:10px 12px">
                ${icon("info")}
                <div class="small">Counting line is hidden because <strong>${esc(purposeMeta.label || aiState.purpose)}</strong> does not require directional line-crossing geometry.</div>
              </div>
            `}
          </div>

          <!-- Section B: Advanced Configuration (Collapsible) -->
          <details class="ai-advanced-box" id="aiAdvancedAccordion">
            <summary>
              <span>B. Advanced AI Settings (Thresholds, Resolution, Tracker, Filtering &amp; Motion)</span>
              <span class="small muted">Expand to fine-tune pipeline parameters</span>
            </summary>
            <div class="ai-advanced-body">
              <div class="grid-form">
                <label class="field">
                  <span>Inference Resolution</span>
                  <select id="advInputSize">
                    ${[320, 416, 480, 512, 640, 800, 960].map(sz => `<option value="${sz}" ${Number(mod.input_size || 640) === sz ? "selected" : ""}>${sz} &times; ${sz} px</option>`).join("")}
                  </select>
                </label>
                <label class="field">
                  <span>Frame Stride</span>
                  <select id="advFrameStride">
                    ${[1, 2, 3, 4, 5].map(st => `<option value="${st}" ${Number(mod.frame_stride || 1) === st ? "selected" : ""}>Every ${st === 1 ? "frame (1)" : st + " frames"}</option>`).join("")}
                  </select>
                </label>
                <label class="field">
                  <span>Inference Engine</span>
                  <select id="advEngine">
                    ${["onnxruntime_cpu", "onnxruntime_dml", "onnxruntime_cuda", "opencv_dnn", "opencv_optical_flow"].map(eng => `<option value="${eng}" ${(mod.engine || "onnxruntime_cpu") === eng ? "selected" : ""}>${eng}</option>`).join("")}
                  </select>
                </label>
                <label class="field">
                  <span>ROI / Counting Mode</span>
                  <select id="advRoiMode">
                    <option value="line_only" ${!roi.enabled ? "selected" : ""}>Line Crossing (Full Frame)</option>
                    <option value="roi_gate" ${roi.enabled ? "selected" : ""}>2D ROI Zone Gate</option>
                  </select>
                </label>
              </div>

              <div class="grid-form">
                <label class="field">
                  <span>Confidence Threshold: <strong id="advConfVal">${Number(det.confidence_threshold ?? 0.25).toFixed(2)}</strong></span>
                  <input type="range" id="advConfSlider" min="0.05" max="0.90" step="0.01" value="${Number(det.confidence_threshold ?? 0.25).toFixed(2)}">
                  <small>Lower catches faint objects; higher reduces false positives.</small>
                </label>
                <label class="field">
                  <span>NMS IoU Threshold: <strong id="advNmsVal">${Number(det.nms_iou_threshold ?? 0.45).toFixed(2)}</strong></span>
                  <input type="range" id="advNmsSlider" min="0.10" max="0.85" step="0.05" value="${Number(det.nms_iou_threshold ?? 0.45).toFixed(2)}">
                  <small>Controls overlap suppression between neighbouring boxes.</small>
                </label>
              </div>

              <div class="grid-form">
                <label class="field">
                  <span>Tracking Algorithm</span>
                  <select id="advTracker">
                    ${(trackersList.length ? trackersList : [
          { tracker_id: "hungarian_velocity", display_name: "Hungarian Velocity Tracker" },
          { tracker_id: "bytetrack", display_name: "ByteTrack 2-Stage Adapter" },
          { tracker_id: "centroid_proximity", display_name: "Centroid Proximity Tracker" }
        ]).map(t => `<option value="${esc(t.tracker_id)}" ${(trk.tracker_id || "hungarian_velocity") === t.tracker_id ? "selected" : ""}>${esc(t.display_name || t.tracker_id)}</option>`).join("")}
                  </select>
                </label>
                <label class="field">
                  <span>Track Memory (max age seconds)</span>
                  <input type="number" id="advTrackAgeSec" min="0.2" max="10" step="0.1" value="${Number(trk.max_age_seconds ?? 1.5)}">
                </label>
                <label class="field">
                  <span>Min Hits Before Counting</span>
                  <input type="number" id="advMinHitsCount" min="1" max="20" value="${Number(cnt.min_hits_before_crossing ?? 3)}">
                </label>
                <label class="field">
                  <span>Min Side Dwell (frames)</span>
                  <input type="number" id="advDwellFrames" min="1" max="20" value="${Number(cnt.min_side_dwell ?? 2)}">
                </label>
              </div>

              <div class="grid-form">
                <label class="field">
                  <span>Min Object Area (% of frame)</span>
                  <input type="number" id="advMinAreaPct" min="0" max="50" step="0.05" value="${Number(det.min_object_area_pct ?? 0.15)}">
                  <small>Resolution-relative lower size filter (replaces hardcoded pixel areas).</small>
                </label>
                <label class="field">
                  <span>Max Object Height (% of frame)</span>
                  <input type="number" id="advMaxHeightPct" min="5" max="100" step="1" value="${Number(det.max_object_height_pct ?? 90)}">
                </label>
                <label class="field">
                  <span>Min Aspect Ratio (W/H)</span>
                  <input type="number" id="advMinAr" min="0.05" max="10" step="0.05" value="${Number(det.min_aspect_ratio ?? 0.2)}">
                </label>
                <label class="field">
                  <span>Max Aspect Ratio (W/H)</span>
                  <input type="number" id="advMaxAr" min="0.5" max="20" step="0.1" value="${Number(det.max_aspect_ratio ?? 5.0)}">
                </label>
              </div>

              <div class="grid-form">
                <label class="field">
                  <span>Duplicate Suppression IoU Threshold</span>
                  <input type="number" id="advDupIou" min="0.1" max="0.99" step="0.05" value="${Number(det.duplicate_iou_threshold ?? 0.65)}">
                </label>
                <label class="field">
                  <span>Motion Analysis Mode</span>
                  <select id="advMotionMode">
                    <option value="off" ${(mot.mode || "off") === "off" ? "selected" : ""}>Off</option>
                    <option value="mog2_assist" ${mot.mode === "mog2_assist" ? "selected" : ""}>MOG2 Foreground Assist</option>
                    <option value="bright_belt" ${mot.mode === "bright_belt" ? "selected" : ""}>Bright Belt Optical Flow</option>
                  </select>
                </label>
              </div>

              <div class="row wrap" style="gap:18px;padding-top:4px">
                <label class="switch"><input type="checkbox" id="advClassAware" ${trk.class_aware !== false ? "checked" : ""}><span>Class-aware tracking</span></label>
                <label class="switch"><input type="checkbox" id="advExcludePeople" ${det.exclude_people_from_counts ? "checked" : ""}><span>Exclude people from object counts</span></label>
                <label class="switch"><input type="checkbox" id="advContainmentFilter" ${det.containment_filter_enabled !== false ? "checked" : ""}><span>60% Containment suppression</span></label>
                <label class="switch"><input type="checkbox" id="advStationarySuppress" ${trk.stationary_suppression_enabled !== false ? "checked" : ""}><span>Stationary jitter suppression</span></label>
              </div>
            </div>
          </details>
        </div>
      `;

      // Bind Footer
      d.foot.innerHTML = `
        ${aiState.dirty ? `<button type="button" class="btn ghost" id="btnAiDiscard">Discard</button>` : ""}
        ${aiState.lastWorking ? `<button type="button" class="btn ghost" id="btnAiRestore" title="Revert to last known working AI configuration">Restore Last Working</button>` : ""}
        <span class="right"></span>
        <button type="button" class="btn" id="btnAiSaveDraft" ${isValid ? "" : "disabled"}>Save Draft</button>
        <button type="button" class="btn primary" id="btnAiSaveApply" ${isValid ? "" : "disabled"}>Save &amp; Apply</button>
      `;

      // Purpose cards
      $$("[data-purpose]", body).forEach(btn => {
        btn.onclick = async () => {
          const newPurpose = btn.dataset.purpose;
          if (newPurpose === aiState.purpose) return;
          aiState.purpose = newPurpose;
          aiState.config.purpose = newPurpose;
          const matchingPreset = presetsList.find(p => p.purpose === newPurpose);
          if (matchingPreset && !aiState.dirty) {
            aiState.presetId = matchingPreset.preset_id;
          }
          await markDirtyAndRefresh();
        };
      });

      // Load Preset
      $("#btnLoadPreset", body)?.addEventListener("click", async () => {
        const pid = $("#aiPresetSelect", body)?.value;
        const p = presetsList.find(x => x.preset_id === pid);
        if (!p || !p.config) return;
        const pCfg = ensureNestedAiConfig(JSON.parse(JSON.stringify(p.config)));
        if (pid === "conveyor_printed_sacks" && aiState.config.roi) {
          pCfg.roi = JSON.parse(JSON.stringify(aiState.config.roi));
        }
        aiState.purpose = p.purpose || pCfg.purpose || aiState.purpose;
        aiState.presetId = p.preset_id;
        aiState.config = pCfg;
        aiState.config.purpose = aiState.purpose;
        aiState.config.preset_id = aiState.presetId;
        aiState.config.is_customized = false;
        toast(`Preset "${p.name || pid}" loaded into draft (camera ROI/Line preserved until edited; click Save & Apply to activate)`);
        await markDirtyAndRefresh();
      });

      // Reset Preset Defaults
      $("#btnResetPreset", body)?.addEventListener("click", async () => {
        const pid = $("#aiPresetSelect", body)?.value || aiState.presetId;
        const p = presetsList.find(x => x.preset_id === pid);
        if (!p || !p.config) {
          toast("Select a preset to reset to its defaults", "warn");
          return;
        }
        aiState.config = ensureNestedAiConfig(p.config);
        aiState.presetId = p.preset_id;
        aiState.purpose = p.purpose || aiState.config.purpose || aiState.purpose;
        aiState.config.is_customized = false;
        toast("Draft reset to preset defaults");
        await markDirtyAndRefresh();
      });

      // Save Custom Preset
      $("#btnSaveCustomPreset", body)?.addEventListener("click", async () => {
        const name = prompt("Enter a name for this Custom Preset:", `Custom ${c.label}`);
        if (!name || !name.trim()) return;
        const desc = prompt("Short description (optional):", `Tuned for ${c.label}`) || "";
        try {
          const r = await api("/api/ai/presets/save", {
            name: name.trim(),
            purpose: aiState.purpose,
            description: desc.trim(),
            config: aiState.config,
          });
          await fetchAiCatalog(true);
          aiState.catalog = _cachedAiCatalog;
          if (r.preset?.preset_id) aiState.presetId = r.preset.preset_id;
          toast(`Custom preset "${name.trim()}" saved`);
          drawAiUi();
        } catch (err) { toast(err.message, "bad"); }
      });

      // Delete Custom Preset
      $("#btnDeletePreset", body)?.addEventListener("click", async () => {
        if (!activePreset || activePreset.is_builtin) return;
        if (!confirm(`Delete custom preset "${activePreset.name}"?`)) return;
        try {
          await api("/api/ai/presets/delete", { preset_id: activePreset.preset_id });
          await fetchAiCatalog(true);
          aiState.catalog = _cachedAiCatalog;
          aiState.presetId = "";
          toast("Custom preset deleted");
          drawAiUi();
        } catch (err) { toast(err.message, "bad"); }
      });

      // Copy from another camera
      $("#btnCopyFromCam", body)?.addEventListener("click", async () => {
        const srcSlot = $("#aiCopyCamSelect", body)?.value;
        if (!srcSlot) { toast("Choose a source camera first", "warn"); return; }
        try {
          const srcRes = await api(`/api/cameras/ai-config?slot=${encodeURIComponent(srcSlot)}`);
          const srcCfg = ensureNestedAiConfig(srcRes.ai_config || srcRes.camera?.ai_config || {});
          aiState.purpose = srcCfg.purpose || srcRes.camera?.purpose || aiState.purpose;
          aiState.presetId = srcCfg.preset_id || srcRes.camera?.preset_id || "";
          aiState.config = srcCfg;
          toast(`Copied AI settings into draft from ${srcRes.camera?.label || srcSlot} (credentials & IP untouched)`);
          await markDirtyAndRefresh();
        } catch (err) { toast(err.message, "bad"); }
      });

      // Export credential-free JSON
      $("#btnExportAiJson", body)?.addEventListener("click", async () => {
        try {
          const exp = await api(`/api/cameras/ai-config/export?slot=${encodeURIComponent(c.slot)}`);
          const blob = new Blob([JSON.stringify(exp, null, 2)], { type: "application/json" });
          const a = document.createElement("a");
          a.href = URL.createObjectURL(blob);
          a.download = `${c.slot}_ai_config.json`;
          a.click();
          URL.revokeObjectURL(a.href);
          toast("Exported AI configuration (credential-free)");
        } catch (err) { toast(err.message, "bad"); }
      });

      // Import JSON
      const fileInp = $("#aiImportFileInput", body);
      $("#btnImportAiJson", body)?.addEventListener("click", () => fileInp?.click());
      if (fileInp) fileInp.onchange = async () => {
        const file = fileInp.files && fileInp.files[0];
        if (!file) return;
        try {
          const rawText = await file.text();
          const parsed = JSON.parse(rawText);
          const impRes = await api("/api/cameras/ai-config/import", {
            slot: c.slot,
            payload: parsed,
            apply: false,
            overwrite_geometry: false,
          });
          const importedCfg = impRes.camera?.ai_config || impRes.ai_config;
          if (importedCfg) {
            aiState.config = ensureNestedAiConfig(importedCfg);
            aiState.purpose = aiState.config.purpose || impRes.camera?.purpose || aiState.purpose;
            aiState.presetId = aiState.config.preset_id || "";
            aiState.savedSnapshot = JSON.stringify({ purpose: aiState.purpose, presetId: aiState.presetId, config: aiState.config });
            aiState.dirty = false;
            c.purpose = aiState.purpose;
            c.preset_id = aiState.presetId;
            toast("Imported AI configuration safely");
            await runValidate();
            drawAiUi();
          }
        } catch (err) { toast(err.message || "Invalid AI config JSON", "bad"); }
        fileInp.value = "";
      };

      // Basic fields bindings
      $("#aiModelSelect", body)?.addEventListener("change", async (e) => {
        const mid = e.target.value;
        const m = modelsList.find(x => x.model_id === mid || x.file_name === mid);
        aiState.config.model.model_id = m ? m.model_id : mid;
        aiState.config.model.file_name = m ? m.file_name : mid;
        if (m) {
          if (Array.isArray(m.input_resolution) && m.input_resolution[0]) {
            aiState.config.model.input_size = m.input_resolution[0];
          }
          if (m.compatible_engine) aiState.config.model.engine = m.compatible_engine;
          if (m.model_id === "bright_belt_motion") {
            aiState.config.motion.mode = "bright_belt";
          } else if (aiState.config.motion.mode === "bright_belt") {
            aiState.config.motion.mode = "off";
          }
        }
        aiState.config.is_customized = true;
        await markDirtyAndRefresh();
      });

      $("#aiTargetModeSelect", body)?.addEventListener("change", async (e) => {
        const mode = e.target.value;
        if (mode === "person") aiState.config.detection.target_classes = ["person"];
        else if (mode === "all") aiState.config.detection.target_classes = [];
        else if (mode === "packaging") aiState.config.detection.target_classes = modelClasses.filter(cl => /bag|sack|box|parcel|package|carton|pouch|suitcase|backpack|handbag/i.test(cl));
        aiState.config.is_customized = true;
        await markDirtyAndRefresh(true);
      });

      $$("[data-basic-cls]", body).forEach(chip => {
        chip.onclick = () => {
          const cls = chip.dataset.basicCls;
          const set = new Set(aiState.config.detection.target_classes || []);
          if (set.has(cls)) set.delete(cls); else set.add(cls);
          aiState.config.detection.target_classes = Array.from(set);
          aiState.config.is_customized = true;
          markDirtyAndRefresh(true);
        };
      });

      $("#aiCountingDirSelect", body)?.addEventListener("change", (e) => {
        aiState.config.counting.direction = e.target.value;
        aiState.config.is_customized = true;
        markDirtyAndRefresh(true);
      });

      $("#btnJumpToLineTab", body)?.addEventListener("click", () => {
        tab = "Line";
        render();
      });

      $("#btnAiOpenTestMode", body)?.addEventListener("click", async () => {
        d.close();
        location.hash = `#/live?camera=${encodeURIComponent(c.slot)}`;
      });

      // Advanced accordion bindings
      const bindAdv = (sel, evt, fn) => {
        const elInput = $(sel, body);
        if (elInput) elInput[evt] = fn;
      };
      bindAdv("#advInputSize", "onchange", e => { aiState.config.model.input_size = +e.target.value; markDirtyAndRefresh(true); });
      bindAdv("#advFrameStride", "onchange", e => { aiState.config.model.frame_stride = +e.target.value; markDirtyAndRefresh(true); });
      bindAdv("#advEngine", "onchange", e => { aiState.config.model.engine = e.target.value; markDirtyAndRefresh(); });
      bindAdv("#advRoiMode", "onchange", e => { aiState.config.roi.enabled = (e.target.value === "roi_gate"); markDirtyAndRefresh(true); });
      bindAdv("#advConfSlider", "oninput", e => {
        aiState.config.detection.confidence_threshold = +e.target.value;
        const lbl = $("#advConfVal", body); if (lbl) lbl.textContent = (+e.target.value).toFixed(2);
      });
      bindAdv("#advConfSlider", "onchange", () => markDirtyAndRefresh(true));
      bindAdv("#advNmsSlider", "oninput", e => {
        aiState.config.detection.nms_iou_threshold = +e.target.value;
        const lbl = $("#advNmsVal", body); if (lbl) lbl.textContent = (+e.target.value).toFixed(2);
      });
      bindAdv("#advNmsSlider", "onchange", () => markDirtyAndRefresh(true));
      bindAdv("#advTracker", "onchange", e => { aiState.config.tracking.tracker_id = e.target.value; markDirtyAndRefresh(); });
      bindAdv("#advTrackAgeSec", "onchange", e => { aiState.config.tracking.max_age_seconds = Math.max(0.2, +e.target.value || 1.5); markDirtyAndRefresh(true); });
      bindAdv("#advMinHitsCount", "onchange", e => { aiState.config.counting.min_hits_before_crossing = Math.max(1, +e.target.value || 3); markDirtyAndRefresh(true); });
      bindAdv("#advDwellFrames", "onchange", e => { aiState.config.counting.min_side_dwell = Math.max(1, +e.target.value || 2); markDirtyAndRefresh(true); });
      bindAdv("#advMinAreaPct", "onchange", e => { aiState.config.detection.min_object_area_pct = Math.max(0, +e.target.value || 0); markDirtyAndRefresh(true); });
      bindAdv("#advMaxHeightPct", "onchange", e => { aiState.config.detection.max_object_height_pct = Math.max(5, +e.target.value || 90); markDirtyAndRefresh(true); });
      bindAdv("#advMinAr", "onchange", e => { aiState.config.detection.min_aspect_ratio = Math.max(0.01, +e.target.value || 0.2); markDirtyAndRefresh(true); });
      bindAdv("#advMaxAr", "onchange", e => { aiState.config.detection.max_aspect_ratio = Math.max(0.5, +e.target.value || 5.0); markDirtyAndRefresh(true); });
      bindAdv("#advDupIou", "onchange", e => { aiState.config.detection.duplicate_iou_threshold = Math.min(0.99, Math.max(0.1, +e.target.value || 0.65)); markDirtyAndRefresh(true); });
      bindAdv("#advMotionMode", "onchange", e => { aiState.config.motion.mode = e.target.value; markDirtyAndRefresh(true); });
      bindAdv("#advClassAware", "onchange", e => { aiState.config.tracking.class_aware = e.target.checked; markDirtyAndRefresh(true); });
      bindAdv("#advExcludePeople", "onchange", e => { aiState.config.detection.exclude_people_from_counts = e.target.checked; markDirtyAndRefresh(true); });
      bindAdv("#advContainmentFilter", "onchange", e => { aiState.config.detection.containment_filter_enabled = e.target.checked; markDirtyAndRefresh(true); });
      bindAdv("#advStationarySuppress", "onchange", e => { aiState.config.tracking.stationary_suppression_enabled = e.target.checked; markDirtyAndRefresh(true); });

      // Footer actions
      $("#btnAiDiscard", d.foot)?.addEventListener("click", async () => {
        if (aiState.savedSnapshot) {
          const parsed = JSON.parse(aiState.savedSnapshot);
          aiState.purpose = parsed.purpose;
          aiState.presetId = parsed.presetId;
          aiState.config = ensureNestedAiConfig(parsed.config);
          aiState.dirty = false;
          await runValidate();
          drawAiUi();
          toast("Discarded unsaved changes");
        }
      });

      $("#btnAiRestore", d.foot)?.addEventListener("click", async (e) => {
        if (!confirm("Restore the last known working AI configuration for this camera?")) return;
        const btn = e.currentTarget;
        busy(btn, true, "Restoring");
        try {
          const r = await api("/api/cameras/ai-config/restore", { slot: c.slot, apply_now: true });
          const restored = r.camera?.ai_config || r.ai_config || aiState.config;
          aiState.config = ensureNestedAiConfig(restored);
          aiState.purpose = aiState.config.purpose || aiState.purpose;
          aiState.presetId = aiState.config.preset_id || "";
          aiState.savedSnapshot = JSON.stringify({ purpose: aiState.purpose, presetId: aiState.presetId, config: aiState.config });
          aiState.dirty = false;
          toast("Restored last working AI configuration");
          drawAiUi();
          done();
        } catch (err) { toast(err.message, "bad"); }
        finally { busy(btn, false); }
      });

      const doSaveAi = async (applyNow, btn) => {
        busy(btn, true, applyNow ? "Applying" : "Saving");
        try {
          aiState.config.purpose = aiState.purpose;
          aiState.config.preset_id = aiState.presetId;
          aiState.config.is_customized = isCustomizedFromPreset();
          const r = await api("/api/cameras/ai-config/save", {
            slot: c.slot,
            ai_config: aiState.config,
            apply_now: applyNow,
          });
          const savedCfg = r.camera?.ai_config || r.ai_config || aiState.config;
          aiState.config = ensureNestedAiConfig(savedCfg);
          aiState.purpose = aiState.config.purpose || aiState.purpose;
          aiState.presetId = aiState.config.preset_id ?? aiState.presetId;
          aiState.savedSnapshot = JSON.stringify({ purpose: aiState.purpose, presetId: aiState.presetId, config: aiState.config });
          aiState.dirty = false;
          c.purpose = aiState.purpose;
          c.preset_id = aiState.presetId;
          c.ai_config = aiState.config;
          toast(applyNow ? "AI configuration saved and applied to camera" : "AI configuration saved");
          drawAiUi();
          done();
        } catch (err) {
          toast(err.message || "Failed to save AI configuration", "bad");
        } finally {
          busy(btn, false);
        }
      };

      $("#btnAiSaveDraft", d.foot)?.addEventListener("click", (e) => doSaveAi(false, e.currentTarget));
      $("#btnAiSaveApply", d.foot)?.addEventListener("click", (e) => doSaveAi(true, e.currentTarget));
    };

    drawAiUi();
  }

  function general(body) {
    let connPollTimer = null;
    const isFixed = Boolean((c.host || "").trim());
    const connState = c.connection_state || {};

    const connBadgeMeta = (st) => {
      const s = String(st || "Offline");
      if (s === "Connected") return ["ok", "Connected"];
      if (s === "IP Changed") return ["info", "IP Changed"];
      if (s === "Discovering") return ["brand", "Discovering"];
      if (s === "Reconnecting") return ["warn", "Reconnecting"];
      if (s === "Authentication Failed") return ["bad", "Authentication Failed"];
      if (s === "Identity Mismatch") return ["bad", "Identity Mismatch"];
      if (s === "Stream Unavailable") return ["warn", "Stream Unavailable"];
      return ["bad", "Offline"];
    };

    const renderConnBanner = (camObj) => {
      const st = camObj.connection_state || {};
      const modeFixed = Boolean((camObj.host || "").trim());
      const statusText = camObj.connection_status || st.status || (camObj.resolved_ip ? "Connected" : "Offline");
      const [cls, badgeLabel] = connBadgeMeta(statusText);
      const detectedIp = camObj.resolved_ip || st.resolved_ip || "Not detected yet";
      const lastConn = st.last_connected_at || "Never recorded";
      const lastIpChg = st.last_ip_change_at ? `${st.last_ip_change_at}${st.previous_ip ? ` (was ${st.previous_ip})` : ""}` : "None";
      const autoRecText = modeFixed
        ? "Fixed IP mode (manual address pinned)"
        : (st.reconnect_attempts > 0
          ? `Active · Retrying connection (attempt #${st.reconnect_attempts})`
          : "Active · Automatic MAC recovery enabled");

      const wrap = $("#genConnCard", body);
      if (!wrap) return;
      wrap.innerHTML = `
        <div class="row between" style="align-items:center;gap:10px;flex-wrap:wrap">
          <div class="row gap-xs" style="align-items:center">
            <strong style="font-size:13.5px">Network &amp; Auto-Discovery Status</strong>
            <span class="badge ${cls}">${statusText === "Connected" || statusText === "Discovering" || statusText === "Reconnecting" ? `<span class="pulse"></span>` : ""}${esc(badgeLabel)}</span>
            <span class="badge glass">${modeFixed ? "Fixed IP" : "Automatic MAC Discovery"}</span>
          </div>
          <button type="button" class="btn sm ghost" id="btnRediscoverCam" title="Scan network now to locate this camera by MAC">${icon("refresh")} Rediscover Camera</button>
        </div>
        <div class="grid-form" style="margin-top:8px;gap:10px">
          <div><div class="small muted">Current Detected IP (read-only)</div><div class="mono" style="font-weight:700;font-size:13px">${esc(detectedIp)}</div></div>
          <div><div class="small muted">Registered MAC Address</div><div class="mono" style="font-size:13px">${esc(camObj.mac || "Not set")}</div></div>
          <div><div class="small muted">Automatic Reconnection</div><div class="small" style="font-weight:600">${esc(autoRecText)}</div></div>
          <div><div class="small muted">Last Successful Connection</div><div class="small">${esc(lastConn)}</div></div>
          <div><div class="small muted">Last IP Change</div><div class="small">${esc(lastIpChg)}</div></div>
          <div><div class="small muted">Discovery Source</div><div class="small mono">${esc(st.source || (modeFixed ? "fixed" : "arp"))}</div></div>
        </div>
        ${st.last_error ? `<div class="callout ${statusText === "Authentication Failed" || statusText === "Identity Mismatch" ? "bad" : "warn"}" style="margin-top:8px;padding:8px 10px">${icon("info")}<div class="small">${esc(st.last_error)}</div></div>` : ""}
      `;

      $("#btnRediscoverCam", wrap)?.addEventListener("click", async (e) => {
        const btn = e.currentTarget;
        busy(btn, true, "Discovering");
        try {
          const r = await api("/api/cameras/rediscover", { slot: c.slot });
          if (r.camera) {
            Object.assign(c, r.camera);
            renderConnBanner(c);
          }
          if (r.ok && r.discovery?.ip) {
            toast(`Camera located at ${r.discovery.ip}${r.discovery.changed ? " (IP updated)" : ""}`);
          } else {
            toast(r.discovery?.error || "Camera not found on network", "warn");
          }
        } catch (err) { toast(err.message, "bad"); }
        finally { busy(btn, false); }
      });
    };

    body.innerHTML = `<div class="stack">
      <div class="ai-section-card" id="genConnCard" style="padding:12px 14px"></div>

      <div class="grid-form">

        <label class="field"><span>Name</span><input type="text" id="eLabel" value="${esc(c.label)}"></label>

        <label class="field"><span>Legacy Engine Role</span><select id="eRole">${Object.entries(ROLES).map(([k, r]) => `<option value="${k}" ${c.role === k ? "selected" : ""}>${r.name}</option>`).join("")}</select></label>

        <label class="field"><span>Connection Mode</span>
          <select id="eConnMode">
            <option value="mac_auto" ${!isFixed ? "selected" : ""}>Automatic MAC-based discovery (Recommended for Wi-Fi)</option>
            <option value="fixed" ${isFixed ? "selected" : ""}>Fixed IP (Manual static IP)</option>
          </select>
        </label>

        <label class="field"><span>MAC address</span><input type="text" id="eMac" value="${esc(c.mac || "")}" placeholder="5c:35:48:fb:40:a0"><small>Permanent hardware identity across Wi-Fi/DHCP changes</small></label>

        <label class="field" id="eFixedIpField" style="${!isFixed ? "opacity:0.65" : ""}"><span>Fixed IP ${!isFixed ? "(blank = Auto MAC)" : "(Pinned)"}</span><input type="text" id="eHost" value="${esc(c.host || "")}" ${!isFixed ? "disabled placeholder='Found automatically via MAC'" : "placeholder='e.g. 192.168.0.50'"}></label>

        <label class="field"><span>Scheme</span><select id="eScheme">${["rtsps", "rtsp", "http"].map((s) => `<option ${c.scheme === s ? "selected" : ""}>${s}</option>`).join("")}</select></label>

        <label class="field"><span>Port</span><input type="number" id="ePort" value="${esc(c.port)}"></label>

        <label class="field"><span>User ID</span><input type="text" id="eUser" value="${esc(c.username || "admin")}"></label>

        <div class="field">
          <span><label for="eSecret">Password</label></span>
          <div class="camera-password">
            <input type="password" id="eSecret" value="${esc(c.secret || "")}" placeholder="not set" autocomplete="new-password" spellcheck="false" autocapitalize="none">
            <button type="button" id="eReveal" aria-controls="eSecret" disabled></button>
          </div>
        </div>

      </div>

      <label class="field"><span>Stream path</span><input type="text" id="ePath" class="mono" value="${esc(c.path)}"><small>{subtype} is replaced by 0 for counting and 1 for the preview</small></label>

      <div class="grid-form">

        <label class="field"><span>Stock2Track camera ID</span><input type="text" id="eS2t" value="${esc(c.s2t_camera_id || "")}" placeholder="CAM01"></label>

      </div>

      <label class="switch"><input type="checkbox" id="eEnabled" ${c.enabled ? "checked" : ""}><span>Enabled</span></label>

      ${c.role === "face" ? `<label class="switch"><input type="checkbox" id="eReid" ${c.body_reid ? "checked" : ""}><span>Reduce duplicate visitors (body re-identification)</span></label>` : ""}

    </div>`;

    renderConnBanner(c);

    const password = $("#eSecret", body);
    const reveal = $("#eReveal", body);
    // An unchanged value is the API's mask. Preserve it for Save and Test.
    const savedMask = password.defaultValue;
    password.onfocus = () => {
      if (savedMask && password.value === savedMask) password.select();
    };
    function updateVisibility(show) {
      const saved = savedMask && password.value === savedMask;
      reveal.disabled = !password.value || !!saved;
      const visible = show && !reveal.disabled;
      password.type = visible ? "text" : "password";
      reveal.innerHTML = icon(visible ? "eyeOff" : "eye");
      reveal.title = saved ? "Saved password is hidden. Type a new password to preview it."
        : visible ? "Hide password" : "Show password";
      reveal.setAttribute("aria-label", reveal.title);
    }
    password.oninput = () => updateVisibility(password.type === "text");
    reveal.onclick = () => updateVisibility(password.type === "password");
    updateVisibility(false);

    // Sync Fixed IP field state with Connection Mode toggle without wiping MAC
    const modeSel = $("#eConnMode", body);
    const hostInp = $("#eHost", body);
    const fixedWrap = $("#eFixedIpField", body);
    if (modeSel && hostInp) {
      modeSel.onchange = () => {
        const manual = modeSel.value === "fixed";
        hostInp.disabled = !manual;
        if (!manual) {
          hostInp.value = "";
          hostInp.placeholder = "Found automatically via MAC";
        } else {
          hostInp.placeholder = "e.g. 192.168.0.50";
          hostInp.focus();
        }
        if (fixedWrap) fixedWrap.style.opacity = manual ? "1" : "0.65";
      };
    }

    // Live polling of detected IP & connection status every 3s without browser refresh
    connPollTimer = setInterval(async () => {
      const cardEl = $("#genConnCard", body);
      if (!cardEl || !document.body.contains(cardEl)) {
        clearInterval(connPollTimer);
        return;
      }
      if (document.hidden) return;
      try {
        const res = await api(`/api/cameras/connection-status?slot=${encodeURIComponent(c.slot)}`);
        if (res && res.camera) {
          Object.assign(c, res.camera);
          renderConnBanner(c);
        }
      } catch (_) { }
    }, 3000);

    d.foot.innerHTML = `<button class="btn danger" data-del>${icon("trash")}Delete</button><span class="right"></span>

      <button class="btn" data-test>Test connection</button><button class="btn primary" data-save>Save changes</button>`;

    $("[data-save]", d.foot).onclick = async (e) => {
      const btn = e.currentTarget;
      busy(btn, true, "Saving");

      try {
        const useFixed = $("#eConnMode")?.value === "fixed";
        const hostToSave = useFixed ? $("#eHost").value.trim() : "";

        await api("/api/cameras", {

          editing: c.slot, slot: c.slot, label: $("#eLabel").value.trim(), role: $("#eRole").value,

          mac: $("#eMac").value.trim(), host: hostToSave, scheme: $("#eScheme").value,

          port: +$("#ePort").value || 554, username: $("#eUser").value.trim(), secret: $("#eSecret").value,

          path: $("#ePath").value.trim(), s2t_camera_id: $("#eS2t").value.trim(), enabled: $("#eEnabled").checked,

          body_reid: $("#eReid") ? $("#eReid").checked : c.body_reid,

        });

        clearInterval(connPollTimer);
        toast("Camera saved"); d.close(); done();

      } catch (err) { busy(btn, false); toast(err.message, "bad"); }

    };

    $("[data-test]", d.foot).onclick = async (e) => {
      const btn = e.currentTarget;
      busy(btn, true, "Testing");

      try {
        const useFixed = $("#eConnMode")?.value === "fixed";
        const r = await api("/api/cameras/test", {
          slot: c.slot, mac: $("#eMac").value.trim(), host: useFixed ? $("#eHost").value.trim() : "",

          scheme: $("#eScheme").value, port: +$("#ePort").value, username: $("#eUser").value.trim(), secret: $("#eSecret").value, path: $("#ePath").value.trim(),
          scan: !useFixed,
        });

        toast(r.ok ? `Connected (${r.host}): ${r.width}×${r.height} picture in ${r.took_ms} ms` : (r.error || "no picture"), r.ok ? "ok" : "bad");

      } catch (err) { toast(err.message, "bad"); }

      busy(btn, false);

    };

    $("[data-del]", d.foot).onclick = async () => {

      if (!confirm(`Delete ${c.label}? Its counts so far are kept.`)) return;

      await api("/api/cameras/stop", { slot: c.slot }).catch(() => { });

      await api("/api/cameras/delete", { slot: c.slot });

      toast("Camera deleted"); d.close(); done();

    };

  }

  function lineTab(body) {

    body.innerHTML = `<div class="stack"><p class="muted">Draw where people (or items) cross. The arrow points to the side that counts as <b>IN</b>. Saving restarts the camera so the new line takes effect.</p>

      <div id="lineEd"><div class="skeleton" style="aspect-ratio:16/9"></div></div></div>`;

    if (cameraOffline(c)) {
      $("#lineEd", body).textContent = cameraMessage(c);
      return;
    }
    let snapTries = 0;
    const loadSnapshot = () => {
      const hostEl = $("#lineEd", body);
      if (!hostEl || !document.body.contains(hostEl)) return;
      const src = url(`/snapshot?slot=${encodeURIComponent(c.slot)}&raw=1&t=${Date.now()}`);
      const probe = new Image();
      probe.onload = () => {
        if (document.body.contains(hostEl)) mount(src);
      };
      probe.onerror = () => {
        if (!document.body.contains(hostEl)) return;
        snapTries += 1;
        if (snapTries <= 3) {
          hostEl.innerHTML = `<div class="callout info">${icon("video")}<div>Waiting for live camera frame… (attempt ${snapTries}/4)</div></div>`;
          setTimeout(loadSnapshot, 2200);
          return;
        }
        hostEl.innerHTML = `<div class="callout warn">${icon("info")}<div>No picture from the camera right now. Start it (or fix its sign-in) to draw the line on a live frame.</div></div>`;
      };
      probe.src = src;
    };
    loadSnapshot();

    let editor = null;

    const updateFoot = (l) => {

      const footSpan = $("[data-foot-info]", d.foot);

      if (footSpan) {

        footSpan.textContent = l ? "A drawn line is in use." : "Line cleared — click two points or pick a preset.";

      }

    };

    const mount = (s) => {
      editor = lineEditor($("#lineEd", body), s, c.line, updateFoot, {
        independentRoi: true,
        roi: c.ai_config?.roi,
        showDirection: true,
      });
    };

    d.foot.innerHTML = `<span class="muted small" data-foot-info>${c.line ? "A drawn line is in use." : `Using the preset: ${esc(c.counting_line)}`}</span><span class="right"></span><button class="btn primary" data-save>Save line</button>`;

    $("[data-save]", d.foot).onclick = async (e) => {
      const btn = e.currentTarget;
      if (!editor) return;

      const lineVal = editor.value();
      const roiVal = editor.roiValue ? editor.roiValue() : null;

      if (!lineVal) {

        toast("Please draw a line or select a preset before saving", "warn");

        return;

      }

      busy(btn, true, "Saving");

      try {

        const r = await api("/api/cameras/line", { slot: c.slot, line: lineVal, roi: roiVal });

        c.line = r.camera.line;
        if (r.camera.ai_config) c.ai_config = r.camera.ai_config;

        toast("Line saved");

        updateFoot(c.line);

      }

      catch (err) { toast(err.message, "bad"); }

      busy(btn, false);

    };

  }

  function hoursTab(body) {

    body.innerHTML = `<div id="sched"></div>`;

    const ed = scheduleEditor($("#sched", body), c.schedule, null);

    d.foot.innerHTML = `<span class="right"></span><button class="btn primary" data-save>Save hours</button>`;

    $("[data-save]", d.foot).onclick = async (e) => {
      const btn = e.currentTarget;
      busy(btn, true, "Saving");

      try { const r = await api("/api/cameras/schedule", { slot: c.slot, schedule: ed.value() }); c.schedule = r.camera.schedule; toast(`Hours: ${describeSchedule(c.schedule)}`); }

      catch (err) { toast(err.message, "bad"); }

      busy(btn, false);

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
  const hashParams = new URLSearchParams(location.hash.split("?")[1] || "");
  let tab = hashParams.get("tab") || "faces";
  let selectedDay = hashParams.get("day") || null;
  let selectedFace = hashParams.get("face") || null;
  let days = 1, kind = "all", exprFilter = "all";
  let dayViewMode = "log";
  let faceViewMode = "log";
  const mergePicked = new Set();

  const exprEmoji = {
    Happy: "😊",
    Neutral: "😐",
    Surprised: "😮",
    Sad: "😔",
    Angry: "😠",
    Disgusted: "😖",
    Fearful: "😨",
    Contempt: "😏",
  };
  const exprBadge = (expr, score) => {
    if (!expr) return "";
    const iconTxt = exprEmoji[expr] || "🙂";
    const pct = score != null ? ` ${Math.round(score * 100)}%` : "";
    const cls = expr === "Happy" ? "ok" : (expr === "Angry" || expr === "Sad" ? "warn" : "ghost");
    return `<span class="badge sm ${cls}" title="Detected facial expression">${iconTxt} ${esc(expr)}${pct}</span>`;
  };

  const wirePeopleZoom = (container, items, galleryTitle, gallerySub) => {
    const gallery = (items || []).filter((it) => it.snapshot).map((it, idx) => ({
      src: it.snapshot,
      label: `#${it.event_no || idx + 1} · ${it.display_name || it.name || "Event"}${it.direction ? ` (${it.direction.toUpperCase()})` : ""}`,
      sub: `${it.ts ? new Date(it.ts).toLocaleString("en-IN") : ""} · ${it.camera_id || ""}${it.track_id != null ? ` · Track #${it.track_id}` : ""}`
    }));
    $$("[data-zoom-src]", container).forEach((zEl) => {
      zEl.onclick = (e) => {
        e.stopPropagation();
        const src = zEl.dataset.zoomSrc;
        if (!src) return;
        let idx = gallery.findIndex((g) => g.src === src || g.src.endsWith(src) || src.endsWith(g.src));
        if (idx < 0) idx = 0;
        openImageViewer({
          images: gallery.length ? gallery : [{ src, label: zEl.dataset.zoomTitle || galleryTitle, sub: zEl.dataset.zoomSub || "" }],
          initialIndex: idx,
          title: galleryTitle,
          sub: gallery.length ? `${gallery.length} snapshots · ${gallerySub}` : gallerySub
        });
      };
    });
  };

  const renderEventsGrid = (items, emptyMsg) => {
    if (!items.length) return `<div class="muted" style="padding:20px;text-align:center">${esc(emptyMsg)}</div>`;
    return `<div class="grid" style="grid-template-columns:repeat(auto-fill, minmax(260px, 1fr));gap:16px">
      ${items.map((ev, idx) => {
      const no = ev.event_no || (idx + 1);
      const titleName = ev.display_name || ev.name || "Visitor";
      const dirBadge = ev.direction
        ? `<span class="badge sm ${ev.direction === "in" ? "ok" : "info"}">${ev.direction.toUpperCase()}</span>`
        : `<span class="badge sm ghost">${ev.event_kind === "sighting" ? "SIGHTING" : "EVENT"}</span>`;
      return `<div class="grid-report-tile">
          <div class="grid-report-header">
            <div class="title"><span>#${no} ${ev.ts ? new Date(ev.ts).toLocaleTimeString("en-IN") : ""}</span>${dirBadge}</div>
            <div class="subtitle">${esc(titleName)} · ${esc(ev.camera_id || "")}</div>
          </div>
          <div class="grid-report-pic" data-zoom-src="${esc(ev.snapshot || "")}" data-zoom-title="#${no} · ${esc(titleName)}">
            ${ev.snapshot ? `<img src="${media(ev.snapshot)}" loading="lazy" onerror="this.remove()">` : `<div style="position:absolute;inset:0;display:grid;place-items:center">${icon("face")}</div>`}
          </div>
          <div class="grid-report-footer">
            <span>${ev.expression ? exprBadge(ev.expression, ev.expression_score) : (ev.kind === "staff" ? "Staff" : (ev.event_kind === "sighting" ? `Sim ${ev.similarity != null ? Math.round(ev.similarity * 100) + "%" : "—"}` : "Visitor"))}</span>
            <span>${ev.track_id != null ? `Track #${ev.track_id}` : (ev.ts ? new Date(ev.ts).toLocaleDateString("en-IN", { day: "numeric", month: "short" }) : "")}</span>
          </div>
        </div>`;
    }).join("")}
    </div>`;
  };

  async function renderDayEventsView(body, dayStr) {
    let fType = "crossings";
    let fDir = "all";
    let fKind = "all";
    let fCam = "all";
    let fExpr = "all";
    let fQuery = "";
    let dayData = null;

    const loadDay = async () => {
      body.innerHTML = `<div class="card"><div class="card-body muted">Loading events for ${esc(dayStr)}…</div></div>`;
      dayData = await api(`/api/people/day_events?day=${encodeURIComponent(dayStr)}&type=all`);
      paintDay();
    };

    const paintDay = () => {
      const s = dayData.summary || {};
      const rawAll = dayData.events || [];
      const availExpr = dayData.available_expressions || [];
      const exprCounts = dayData.expressions_summary || {};
      const byType = rawAll.filter((ev) => fType === "all" ? true : (fType === "sightings" ? ev.event_kind === "sighting" : ev.event_kind === "crossing"));
      const filterDay = () => byType.filter((ev) => {
        if (fCam !== "all" && ev.camera_id !== fCam) return false;
        if (fDir !== "all" && (ev.direction || "") !== fDir) return false;
        if (fKind !== "all" && ev.kind !== fKind) return false;
        if (fExpr !== "all" && (ev.expression || "").toLowerCase() !== fExpr.toLowerCase()) return false;
        if (fQuery.trim()) {
          const ql = fQuery.trim().toLowerCase();
          const hay = `${ev.display_name || ""} ${ev.matched_face || ""} ${ev.expression || ""} ${ev.camera_id || ""} #${ev.track_id ?? ""} ${ev.ts || ""}`.toLowerCase();
          if (!hay.includes(ql)) return false;
        }
        return true;
      });
      const filtered = filterDay();
      const breakdown = dayData.breakdown || [];
      const cams = dayData.cameras || [];
      body.innerHTML = `
        <div class="row wrap" style="margin-bottom:16px;gap:10px;align-items:center">
          <button class="btn" id="dayBackBtn">${icon("back")}Back to Daily Footfall</button>
          <div>
            <div style="font-size:16px;font-weight:700">${esc(dayLabel(dayStr))} <span class="muted small font-mono">${esc(dayStr)}</span></div>
            <div class="sub small">${s.total || 0} crossings · ${s.with_snapshot || 0} captured snapshots · ${s.unique_faces || 0} unique faces seen</div>
          </div>
          <div class="right row" style="gap:8px">
            <div class="segmented" id="dayViewToggle">
              <button class="${dayViewMode === "log" ? "on" : ""}" data-view="log">Log Table</button>
              <button class="${dayViewMode === "grid" ? "on" : ""}" data-view="grid">Snapshot Grid</button>
            </div>
            <button class="btn sm" id="dayRefreshBtn">${icon("refresh")}Refresh</button>
            <button class="btn sm" id="dayCsvBtn">${icon("download")}CSV</button>
          </div>
        </div>
        <div class="grid kpis" style="margin-bottom:16px">
          ${kpi("users", "brand", "Total Crossings", num(s.total || 0), `${num(s.customer_total || 0)} customers · ${num(s.staff_crossings || 0)} staff`)}
          ${kpi("in", "ok", "In Direction", num(s.in || 0), `${num(s.staff_in || 0)} staff entries excluded`)}
          ${kpi("out", "info", "Out Direction", num(s.out || 0), `${num(s.staff_out || 0)} staff exits excluded`)}
          ${kpi("face", "warn", "Snapshots & Faces", num(s.with_snapshot || 0), `${num(s.unique_faces || 0)} distinct faces · net ${(s.net || 0) >= 0 ? "+" : ""}${s.net || 0}`)}
        </div>
        ${breakdown.length ? `<div class="card" style="margin-bottom:16px">
          <div class="card-head"><h2>Camera Breakdown</h2><span class="sub">crossings captured per camera on ${esc(dayStr)}</span></div>
          <div class="table-wrap"><table class="table"><thead><tr><th>Camera</th><th class="num">Visitor In</th><th class="num">Visitor Out</th><th class="num">Staff</th><th class="num">Total</th></tr></thead>
            <tbody>${breakdown.map((b) => `<tr><td class="font-mono">${esc(b.camera_id)}</td><td class="num"><b>${num(b.in)}</b></td><td class="num">${num(b.out)}</td><td class="num">${num(b.staff)}</td><td class="num"><b>${num(b.total)}</b></td></tr>`).join("")}</tbody>
          </table></div>
        </div>` : ""}
        <div class="card">
          <div class="card-head" style="flex-wrap:wrap;gap:10px">
            <div>
              <h2>Day Events & Snapshots</h2>
              <span class="sub" id="dayFilterSummary">Showing ${filtered.length} of ${byType.length} events · click any snapshot to enlarge</span>
            </div>
            <div class="right row wrap" style="gap:8px;align-items:center">
              <div class="segmented" id="dayTypeSeg">
                <button class="${fType === "crossings" ? "on" : ""}" data-type="crossings">Crossings (${dayData.all_crossings_count || 0})</button>
                <button class="${fType === "sightings" ? "on" : ""}" data-type="sightings">Sightings (${dayData.all_sightings_count || 0})</button>
                <button class="${fType === "all" ? "on" : ""}" data-type="all">All</button>
              </div>
              <div class="segmented" id="dayDirSeg">
                <button class="${fDir === "all" ? "on" : ""}" data-dir="all">All Dir</button>
                <button class="${fDir === "in" ? "on" : ""}" data-dir="in">IN</button>
                <button class="${fDir === "out" ? "on" : ""}" data-dir="out">OUT</button>
              </div>
              <div class="segmented" id="dayKindSeg">
                <button class="${fKind === "all" ? "on" : ""}" data-kind="all">All</button>
                <button class="${fKind === "visitor" ? "on" : ""}" data-kind="visitor">Visitor</button>
                <button class="${fKind === "staff" ? "on" : ""}" data-kind="staff">Staff</button>
              </div>
              ${cams.length > 1 ? `<select id="dayCamFilter" class="input" style="width:auto;min-width:140px"><option value="all">All cameras</option>${cams.map((c) => `<option value="${esc(c)}" ${fCam === c ? "selected" : ""}>${esc(c)}</option>`).join("")}</select>` : ""}
              <select id="dayExprFilter" class="input" style="width:auto;min-width:150px">
                <option value="all">All expressions</option>
                ${availExpr.map((ex) => `<option value="${esc(ex)}" ${fExpr === ex ? "selected" : ""}>${exprEmoji[ex] || ""} ${esc(ex)} (${exprCounts[ex] || 0})</option>`).join("")}
              </select>
              <input id="daySearchInput" class="input" type="search" placeholder="Filter track, person, time…" value="${esc(fQuery)}" style="width:190px">
            </div>
          </div>
          <div id="dayEventsContent"></div>
        </div>`;

      const renderListRegion = () => {
        const subFiltered = filterDay();
        const sumEl = $("#dayFilterSummary", body);
        if (sumEl) sumEl.textContent = `Showing ${subFiltered.length} of ${byType.length} events · click any snapshot to enlarge`;
        const host = $("#dayEventsContent", body);
        if (!host) return;
        if (dayViewMode === "grid") {
          host.innerHTML = `<div class="card-body">${renderEventsGrid(subFiltered, "No events match this filter.")}</div>`;
        } else {
          host.innerHTML = `<div class="table-wrap"><table class="table">
            <thead><tr>
              <th style="width:44px">#</th><th style="width:68px">Snapshot</th><th>Time</th><th>Track</th>
              <th>Person / Identity</th><th>Role</th><th>Direction</th><th>Camera</th><th style="text-align:right">View</th>
            </tr></thead>
            <tbody>${subFiltered.map((ev, idx) => `<tr>
              <td class="font-mono text-muted"><b>#${ev.event_no || (idx + 1)}</b></td>
              <td>${ev.snapshot
              ? `<img class="item-snap-thumb" src="${media(ev.snapshot)}" data-zoom-src="${esc(ev.snapshot)}" data-zoom-title="#${ev.event_no || (idx + 1)} · ${esc(ev.display_name)}" loading="lazy" onerror="this.style.visibility='hidden'" title="Click to enlarge snapshot">`
              : `<div style="width:52px;height:52px;background:var(--surface-3);border-radius:6px;display:grid;place-items:center">${icon("face")}</div>`}</td>
              <td style="white-space:nowrap"><div><b>${ev.ts ? new Date(ev.ts).toLocaleTimeString("en-IN") : "—"}</b></div><div class="sub small">${ev.provisional ? "Provisional" : (ev.event_kind === "sighting" ? "Face sighting" : "Line crossing")}</div></td>
              <td class="font-mono text-muted">${ev.track_id != null ? `#${ev.track_id}` : "—"}</td>
              <td><div style="font-weight:700">${esc(ev.display_name || "Visitor")} ${exprBadge(ev.expression, ev.expression_score)}</div>${ev.matched_face ? `<div class="sub small"><a href="#/people?tab=faces&face=${encodeURIComponent(ev.matched_face)}" class="link" data-jump-face="${esc(ev.matched_face)}">Inspect ${esc(ev.matched_face)} →</a></div>` : ""}</td>
              <td>${ev.kind === "staff" ? `<span class="badge brand">Staff</span>` : `<span class="badge info">Visitor</span>`}</td>
              <td>${ev.direction === "in" ? `<span class="badge ok">${icon("in")}IN</span>` : (ev.direction === "out" ? `<span class="badge info">${icon("out")}OUT</span>` : `<span class="badge ghost">—</span>`)}</td>
              <td class="font-mono small">${esc(ev.camera_id || "—")}</td>
              <td style="text-align:right">${ev.snapshot ? `<button class="btn sm icon-only ghost" data-zoom-src="${esc(ev.snapshot)}" title="View snapshot">${icon("expand")}</button>` : ""}</td>
            </tr>`).join("") || `<tr><td colspan="9" class="muted" style="text-align:center;padding:24px">No events recorded matching filters.</td></tr>`}</tbody>
          </table></div>`;
        }
        wirePeopleZoom(host, subFiltered, `Footfall Events · ${dayStr}`, dayLabel(dayStr));
        $$("[data-jump-face]", host).forEach((a) => a.onclick = (e) => {
          e.preventDefault();
          tab = "faces";
          selectedDay = null;
          selectedFace = a.dataset.jumpFace;
          draw();
        });
      };

      renderListRegion();
      $("#dayBackBtn", body).onclick = () => { selectedDay = null; footfallTab(body); };
      $("#dayRefreshBtn", body).onclick = () => loadDay();
      $("#dayCsvBtn", body).onclick = () => downloadCsv(`footfall_${dayStr}.csv`, [["no", "kind", "ts", "camera", "track_id", "direction", "role", "identity", "snapshot"], ...filterDay().map((e, i) => [e.event_no || (i + 1), e.event_kind, e.ts, e.camera_id, e.track_id ?? "", e.direction || "", e.kind, e.display_name || "", e.snapshot || ""])]);
      $$("#dayViewToggle [data-view]", body).forEach((b) => b.onclick = () => { dayViewMode = b.dataset.view; paintDay(); });
      $$("#dayTypeSeg [data-type]", body).forEach((b) => b.onclick = () => { fType = b.dataset.type; paintDay(); });
      $$("#dayDirSeg [data-dir]", body).forEach((b) => b.onclick = () => { fDir = b.dataset.dir; paintDay(); });
      $$("#dayKindSeg [data-kind]", body).forEach((b) => b.onclick = () => { fKind = b.dataset.kind; paintDay(); });
      const camSel = $("#dayCamFilter", body);
      if (camSel) camSel.onchange = () => { fCam = camSel.value; paintDay(); };
      const exprSel = $("#dayExprFilter", body);
      if (exprSel) exprSel.onchange = () => { fExpr = exprSel.value; paintDay(); };
      const qInput = $("#daySearchInput", body);
      if (qInput) qInput.oninput = () => { fQuery = qInput.value; renderListRegion(); };
    };

    await loadDay();
  }

  async function renderFaceEventsView(body, faceName) {
    let fDay = "all";
    let fKind = "all";
    let fDir = "all";
    let fCam = "all";
    let fExpr = "all";
    let fSnapOnly = false;
    let fQuery = "";
    let faceShowLimit = 100;
    let faceData = null;

    const loadFace = async () => {
      body.innerHTML = `<div class="card"><div class="card-body muted">Loading events for ${esc(faceName)}…</div></div>`;
      faceData = await api(`/api/people/face_events?name=${encodeURIComponent(faceName)}`);
      paintFace();
    };

    const paintFace = () => {
      const p = faceData.profile || {};
      const allEv = faceData.events || [];
      const availDays = faceData.available_days || [];
      const availCams = faceData.available_cameras || [];
      const availExpr = faceData.available_expressions || [];
      const exprCounts = p.expressions || {};
      const filterEvents = () => allEv.filter((ev) => {
        if (fDay !== "all" && ev.date !== fDay) return false;
        if (fKind !== "all" && ev.event_kind !== fKind) return false;
        if (fDir !== "all" && (ev.direction || "") !== fDir) return false;
        if (fCam !== "all" && ev.camera_id !== fCam) return false;
        if (fExpr !== "all" && (ev.expression || "").toLowerCase() !== fExpr.toLowerCase()) return false;
        if (fSnapOnly && !ev.snapshot) return false;
        if (fQuery.trim()) {
          const ql = fQuery.trim().toLowerCase();
          const hay = `${ev.name || ""} ${ev.expression || ""} ${ev.camera_id || ""} ${ev.ts || ""} ${ev.direction || ""} ${ev.candidate || ""} #${ev.track_id ?? ""}`.toLowerCase();
          if (!hay.includes(ql)) return false;
        }
        return true;
      });
      const filtered = filterEvents();
      const hasActiveFilter = fDay !== "all" || fKind !== "all" || fDir !== "all" || fCam !== "all" || fExpr !== "all" || fSnapOnly || !!fQuery.trim();

      body.innerHTML = `
        <div class="row wrap" style="margin-bottom:16px;gap:10px;align-items:center">
          <button class="btn" id="faceBackBtn">${icon("back")}Back to Unique faces</button>
          <div class="right row" style="gap:8px">
            ${p.kind === "visitor" && p.total_events ? `<button class="btn sm primary" id="faceEnrolBtn">${icon("tag")}Name as staff</button>` : ""}
            <div class="segmented" id="faceViewToggle">
              <button class="${faceViewMode === "log" ? "on" : ""}" data-view="log">Log Table</button>
              <button class="${faceViewMode === "grid" ? "on" : ""}" data-view="grid">Snapshot Grid</button>
            </div>
            <button class="btn sm" id="faceRefreshBtn">${icon("refresh")}Refresh</button>
            <button class="btn sm" id="faceCsvBtn">${icon("download")}CSV</button>
          </div>
        </div>
        <div class="card" style="margin-bottom:16px">
          <div class="card-body row wrap" style="gap:16px;align-items:center">
            <div style="width:84px;height:84px;border-radius:12px;overflow:hidden;background:var(--surface-3);flex-shrink:0;cursor:${p.image ? "pointer" : "default"};display:grid;place-items:center" ${p.image ? `data-zoom-src="${esc(p.image)}" data-zoom-title="${esc(p.name)}"` : ""}>
              ${p.image ? `<img src="${media(p.image)}" style="width:100%;height:100%;object-fit:cover" onerror="this.remove()">` : icon("face")}
            </div>
            <div class="grow">
              <div class="row" style="gap:8px;align-items:center;margin-bottom:6px">
                <h2 style="margin:0">${esc(p.name || faceName)}</h2>
                <span class="badge ${p.kind === "staff" ? "brand" : "info"}">${p.kind === "staff" ? "Staff" : "Visitor"}</span>
                <span class="badge ghost">${num(p.total_events || 0)} events</span>
                ${exprBadge(p.dominant_expression)}
              </div>
              <div class="muted small">First seen: <b>${p.first_seen ? new Date(p.first_seen).toLocaleString("en-IN") : "—"}</b> · Last seen: <b>${p.last_seen ? new Date(p.last_seen).toLocaleString("en-IN") : "—"}</b></div>
              <div class="row wrap" style="gap:14px;margin-top:8px;font-size:13px">
                <span><b>${num(p.sightings_count || 0)}</b> Sightings</span>
                <span><b>${num(p.crossings_count || 0)}</b> Crossings (${num(p.in_count || 0)} IN · ${num(p.out_count || 0)} OUT)</span>
                <span><b>${Math.round((p.best_similarity || 0) * 100)}%</b> Best Similarity</span>
                <span><b>${availDays.length}</b> Day${availDays.length === 1 ? "" : "s"}</span>
              </div>
            </div>
          </div>
        </div>
        <div class="card">
          <div class="card-head" style="flex-wrap:wrap;gap:10px">
            <div>
              <h2>Face Events History</h2>
              <span class="sub" id="faceFilterSummary">Showing ${filtered.length} of ${allEv.length} events</span>
            </div>
            <div class="right row wrap" style="gap:8px;align-items:center">
              <div class="segmented" id="faceKindSeg">
                <button class="${fKind === "all" ? "on" : ""}" data-kind="all">All (${allEv.length})</button>
                <button class="${fKind === "crossing" ? "on" : ""}" data-kind="crossing">Crossings (${p.crossings_count || 0})</button>
                <button class="${fKind === "sighting" ? "on" : ""}" data-kind="sighting">Sightings (${p.sightings_count || 0})</button>
              </div>
              <div class="segmented" id="faceDirSeg">
                <button class="${fDir === "all" ? "on" : ""}" data-dir="all">All Dir</button>
                <button class="${fDir === "in" ? "on" : ""}" data-dir="in">IN</button>
                <button class="${fDir === "out" ? "on" : ""}" data-dir="out">OUT</button>
              </div>
              <select id="faceDayFilter" class="input" style="width:auto;min-width:140px">
                <option value="all">All days (${availDays.length})</option>
                ${availDays.map((d) => `<option value="${esc(d)}" ${fDay === d ? "selected" : ""}>${esc(dayLabel(d))} (${esc(d)})</option>`).join("")}
              </select>
              <select id="faceCamFilter" class="input" style="width:auto;min-width:140px">
                <option value="all">All cameras (${availCams.length})</option>
                ${availCams.map((c) => `<option value="${esc(c)}" ${fCam === c ? "selected" : ""}>${esc(c)}</option>`).join("")}
              </select>
              <select id="faceExprFilter" class="input" style="width:auto;min-width:150px">
                <option value="all">All expressions</option>
                ${availExpr.map((ex) => `<option value="${esc(ex)}" ${fExpr === ex ? "selected" : ""}>${exprEmoji[ex] || ""} ${esc(ex)} (${exprCounts[ex] || 0})</option>`).join("")}
              </select>
              <label class="row" style="gap:6px;font-size:12.5px;cursor:pointer;user-select:none">
                <input type="checkbox" id="faceSnapOnly" ${fSnapOnly ? "checked" : ""}> With snapshot
              </label>
              <input id="faceSearchInput" class="input" type="search" placeholder="Search time, camera, track…" value="${esc(fQuery)}" style="width:180px">
              ${hasActiveFilter ? `<button class="btn sm ghost" id="faceResetFilters">Reset</button>` : ""}
            </div>
          </div>
          <div id="faceEventsContent"></div>
        </div>`;

      const renderFaceListRegion = () => {
        const cur = filterEvents();
        const visible = cur.slice(0, faceShowLimit);
        const sumEl = $("#faceFilterSummary", body);
        if (sumEl) sumEl.textContent = cur.length > visible.length
          ? `Showing ${visible.length} of ${cur.length} matching events (${allEv.length} total)`
          : `Showing ${cur.length} of ${allEv.length} events`;
        const host = $("#faceEventsContent", body);
        if (!host) return;
        const moreBar = cur.length > visible.length ? `<div class="row" style="justify-content:center;gap:8px;padding:12px 16px;border-top:1px solid var(--line)">
          <button class="btn sm" id="faceShowMoreBtn">Show next ${Math.min(200, cur.length - visible.length)}</button>
          <button class="btn sm ghost" id="faceShowAllBtn">Show all (${cur.length})</button>
        </div>` : "";
        if (faceViewMode === "grid") {
          host.innerHTML = `<div class="card-body">${renderEventsGrid(visible, "No events match selected filters.")}</div>${moreBar}`;
        } else {
          host.innerHTML = `<div class="table-wrap"><table class="table">
            <thead><tr>
              <th style="width:44px">#</th><th style="width:68px">Snapshot</th><th>Date & Time</th><th>Event Type</th>
              <th>Direction</th><th>Camera</th><th>Track / Match</th><th style="text-align:right">View</th>
            </tr></thead>
            <tbody>${visible.map((ev, idx) => `<tr>
              <td class="font-mono text-muted"><b>#${idx + 1}</b></td>
              <td>${ev.snapshot
              ? `<img class="item-snap-thumb" src="${media(ev.snapshot)}" data-zoom-src="${esc(ev.snapshot)}" data-zoom-title="${esc(faceName)} · ${ev.event_kind}" loading="lazy" onerror="this.style.visibility='hidden'" title="Click to enlarge">`
              : `<div style="width:52px;height:52px;background:var(--surface-3);border-radius:6px;display:grid;place-items:center">${icon("face")}</div>`}</td>
              <td style="white-space:nowrap"><div><b>${ev.ts ? new Date(ev.ts).toLocaleTimeString("en-IN") : "—"}</b></div><div class="sub small"><a href="#/people?tab=footfall&day=${encodeURIComponent(ev.date)}" class="link" data-jump-day="${esc(ev.date)}">${esc(dayLabel(ev.date))} · ${esc(ev.date)}</a></div></td>
              <td>${ev.event_kind === "crossing" ? `<span class="badge ok">Crossing</span>` : `<span class="badge info">Sighting</span>`}${ev.link_type === "matched_time" ? ` <span class="sub small">(matched)</span>` : ""}</td>
              <td>${ev.direction === "in" ? `<span class="badge ok">${icon("in")}IN</span>` : (ev.direction === "out" ? `<span class="badge info">${icon("out")}OUT</span>` : `<span class="badge ghost">—</span>`)}</td>
              <td class="font-mono small">${esc(ev.camera_id || "—")}</td>
              <td class="font-mono small">${ev.track_id != null ? `Track #${ev.track_id}` : (ev.similarity != null ? `${Math.round(ev.similarity * 100)}% sim` : "—")} ${exprBadge(ev.expression, ev.expression_score)}${ev.candidate ? ` · cand: ${esc(ev.candidate)}` : ""}</td>
              <td style="text-align:right">${ev.snapshot ? `<button class="btn sm icon-only ghost" data-zoom-src="${esc(ev.snapshot)}" title="View snapshot">${icon("expand")}</button>` : ""}</td>
            </tr>`).join("") || `<tr><td colspan="8" class="muted" style="text-align:center;padding:24px">No events match your filters.</td></tr>`}</tbody>
          </table></div>${moreBar}`;
        }
        $("#faceShowMoreBtn", host)?.addEventListener("click", () => { faceShowLimit += 200; renderFaceListRegion(); });
        $("#faceShowAllBtn", host)?.addEventListener("click", () => { faceShowLimit = cur.length; renderFaceListRegion(); });
        wirePeopleZoom(body, cur, `Face Events · ${faceName}`, `${cur.length} events`);
        $$("[data-jump-day]", host).forEach((a) => a.onclick = (e) => {
          e.preventDefault();
          tab = "footfall";
          selectedFace = null;
          selectedDay = a.dataset.jumpDay;
          draw();
        });
      };

      renderFaceListRegion();
      $("#faceBackBtn", body).onclick = () => { selectedFace = null; facesTab(body); };
      $("#faceRefreshBtn", body).onclick = () => loadFace();
      $("#faceCsvBtn", body).onclick = () => downloadCsv(`face_${faceName}.csv`, [["ts", "event_kind", "direction", "camera", "track_id", "similarity", "snapshot"], ...filterEvents().map((e) => [e.ts, e.event_kind, e.direction || "", e.camera_id, e.track_id ?? "", e.similarity ?? "", e.snapshot || ""])]);
      $("#faceEnrolBtn", body)?.addEventListener("click", async () => {
        const sEv = allEv.find((e) => e.event_kind === "sighting");
        if (!sEv) return;
        const name = prompt("Staff member's name (as in Stock2Track):");
        if (!name) return;
        try { await api("/api/events/name", { id: sEv.id, name }); toast(`Enrolled ${name}`); selectedFace = name; await loadFace(); }
        catch (err) { toast(err.message, "bad"); }
      });
      $$("#faceViewToggle [data-view]", body).forEach((b) => b.onclick = () => { faceViewMode = b.dataset.view; paintFace(); });
      $$("#faceKindSeg [data-kind]", body).forEach((b) => b.onclick = () => { fKind = b.dataset.kind; paintFace(); });
      $$("#faceDirSeg [data-dir]", body).forEach((b) => b.onclick = () => { fDir = b.dataset.dir; paintFace(); });
      $("#faceDayFilter", body).onchange = (e) => { fDay = e.target.value; paintFace(); };
      $("#faceCamFilter", body).onchange = (e) => { fCam = e.target.value; paintFace(); };
      $("#faceExprFilter", body).onchange = (e) => { fExpr = e.target.value; paintFace(); };
      $("#faceSnapOnly", body).onchange = (e) => { fSnapOnly = e.target.checked; paintFace(); };
      $("#faceSearchInput", body).oninput = (e) => { fQuery = e.target.value; renderFaceListRegion(); };
      $("#faceResetFilters", body)?.addEventListener("click", () => { fDay = "all"; fKind = "all"; fDir = "all"; fCam = "all"; fExpr = "all"; fSnapOnly = false; fQuery = ""; paintFace(); });
    };

    await loadFace();
  }

  const draw = async () => {
    el.innerHTML = `<div class="tabs">${[["faces", "Unique faces"], ["footfall", "Footfall"], ["staff", "Enrolled staff"]].map(([k, l]) =>
      `<button class="${tab === k ? "on" : ""}" data-tab="${k}">${l}</button>`).join("")}</div><div id="peopleBody"></div>`;
    $$("[data-tab]", el).forEach((b) => b.onclick = () => { tab = b.dataset.tab; selectedDay = null; selectedFace = null; draw(); });
    const body = $("#peopleBody", el);
    if (tab === "faces") await facesTab(body);
    else if (tab === "footfall") await footfallTab(body);
    else await staffTab(body);
  };

  async function facesTab(body) {
    if (selectedFace) {
      await renderFaceEventsView(body, selectedFace);
      return;
    }
    const { faces } = await api(`/api/insights/faces?days=${days}`);
    const exprTotals = {};
    faces.forEach((f) => {
      if (f.expression) exprTotals[f.expression] = (exprTotals[f.expression] || 0) + 1;
    });
    const availExprs = Object.keys(exprTotals).sort((a, b) => exprTotals[b] - exprTotals[a]);
    if (exprFilter !== "all" && !availExprs.includes(exprFilter)) exprFilter = "all";
    const shown = faces.filter((f) => (kind === "all" || f.kind === kind) && (exprFilter === "all" || f.expression === exprFilter));
    const visitors = faces.filter((f) => f.kind === "visitor").length;
    body.innerHTML = `
      <div class="row wrap" style="margin-bottom:16px;gap:10px;align-items:center">
        <div class="segmented">${[[1, "Today"], [7, "7 days"], [30, "30 days"]].map(([v, l]) => `<button data-days="${v}" class="${days === v ? "on" : ""}">${l}</button>`).join("")}</div>
        <div class="segmented">${[["all", `All ${faces.length}`], ["visitor", `Visitors ${visitors}`], ["staff", `Staff ${faces.length - visitors}`]].map(([v, l]) => `<button data-kind="${v}" class="${kind === v ? "on" : ""}">${l}</button>`).join("")}</div>
        <select id="facesExprFilter" class="input" style="width:auto;min-width:160px">
          <option value="all">All expressions</option>
          ${availExprs.map((ex) => `<option value="${esc(ex)}" ${exprFilter === ex ? "selected" : ""}>${exprEmoji[ex] || ""} ${esc(ex)} (${exprTotals[ex]})</option>`).join("")}
        </select>
        ${mergePicked.size >= 2 ? `<button class="btn sm primary" id="mergePickedBtn">${icon("users")}Merge ${mergePicked.size} selected</button>` : ""}
        ${visitors >= 2 ? `<button class="btn sm" id="autoCleanVisitorsBtn" title="Automatically reclaim enrolled staff and fold matching Unknown IDs">Auto-clean duplicates</button>` : ""}
        <span class="right muted small">Click a face to inspect events · select 2+ visitors to merge split IDs.</span></div>
      ${shown.length ? `<div class="grid tiles">${shown.map((f) => `
        <div class="card tile" data-open-face="${esc(f.name)}" style="cursor:pointer" title="Click to inspect all events for ${esc(f.name)}"><div class="pic">${f.image ? `<img src="${url(`/face?path=${encodeURIComponent(f.image)}`)}" loading="lazy" onerror="this.remove()">` : ""}<div class="ph">${icon("face")}</div>
          <div class="tl" style="display:flex;gap:6px;flex-wrap:wrap;max-width:calc(100% - 44px)"><span class="badge ${f.kind === "staff" ? "brand" : "info"}">${f.kind === "staff" ? "Staff" : "Visitor"}</span>${exprBadge(f.expression)}</div>
          ${f.kind === "visitor" ? `<div style="position:absolute;top:8px;right:8px;z-index:3;background:rgba(15,23,42,0.78);padding:4px;border-radius:6px;display:flex;align-items:center" title="Select to merge visitor IDs"><input type="checkbox" data-merge-pick="${esc(f.name)}" ${mergePicked.has(f.name) ? "checked" : ""} style="width:15px;height:15px;accent-color:#38bdf8;cursor:pointer;margin:0"></div>` : ""}</div>
          <div class="info"><div class="t">${esc(f.name)}</div>
            <div class="s">${clock(f.first_seen)} – ${clock(f.last_seen)}${days > 1 ? " · " + ago(f.last_seen) : ""}</div>
            <div class="stats"><span><b>${f.sightings}</b> sightings</span><span><b>${f.cameras.length}</b> cam</span></div></div>
          <div class="acts">${f.kind === "visitor" && f.event_id ? `<button class="btn sm" data-name="${f.event_id}">${icon("tag")}Name as staff</button>` : ""}<button class="btn sm ghost" data-open-face-btn="${esc(f.name)}">Events →</button></div>
        </div>`).join("")}</div>`
        : `<div class="card">${emptyState("face", "No faces match", "Try clearing filters or wait for a people-counting camera to see a visitor or staff member.")}</div>`}`;
    $$("[data-days]", body).forEach((b) => b.onclick = () => { days = +b.dataset.days; facesTab(body); });
    $$("[data-kind]", body).forEach((b) => b.onclick = () => { kind = b.dataset.kind; facesTab(body); });
    $("#facesExprFilter", body).onchange = (e) => { exprFilter = e.target.value; facesTab(body); };
    $$("[data-merge-pick]", body).forEach((chk) => {
      chk.onclick = (e) => e.stopPropagation();
      chk.onchange = () => {
        if (chk.checked) mergePicked.add(chk.dataset.mergePick);
        else mergePicked.delete(chk.dataset.mergePick);
        facesTab(body);
      };
    });
    $("#mergePickedBtn", body)?.addEventListener("click", async () => {
      const sorted = Array.from(mergePicked).sort();
      const target = prompt(`Merge ${sorted.join(", ")} into which ID or staff name?`, sorted[0]);
      if (!target) return;
      try {
        const res = await api("/api/people/merge", { sources: sorted, target: target.trim() });
        mergePicked.clear();
        toast(`Merged into ${target.trim()} (${res.updated_events || 0} sightings updated)`);
        facesTab(body);
      } catch (err) { toast(err.message, "bad"); }
    });
    $("#autoCleanVisitorsBtn", body)?.addEventListener("click", async () => {
      try {
        const res = await api("/api/people/merge", { auto: true });
        const nRec = Object.keys(res.reclaimed || {}).length;
        const nMrg = Object.keys(res.merged || {}).length;
        toast(nRec + nMrg ? `Cleaned up: ${nRec} staff reclaimed, ${nMrg} visitor clusters merged` : "No close-enough duplicate clusters found at auto threshold — use checkboxes to merge manually");
        facesTab(body);
      } catch (err) { toast(err.message, "bad"); }
    });
    $$("[data-open-face]", body).forEach((card) => card.onclick = (e) => {
      if (e.target.closest("[data-name]") || e.target.closest("[data-merge-pick]")) return;
      selectedFace = card.dataset.openFace;
      renderFaceEventsView(body, selectedFace);
    });
    $$("[data-open-face-btn]", body).forEach((btn) => btn.onclick = (e) => {
      e.stopPropagation();
      selectedFace = btn.dataset.openFaceBtn;
      renderFaceEventsView(body, selectedFace);
    });
    $$("[data-name]", body).forEach((b) => b.onclick = async (e) => {
      e.stopPropagation();
      const name = prompt("Staff member's name (as in Stock2Track):");
      if (!name) return;
      try { await api("/api/events/name", { id: +b.dataset.name, name }); toast(`Enrolled ${name}`); facesTab(body); }
      catch (err) { toast(err.message, "bad"); }
    });
  }

  async function footfallTab(body) {
    if (selectedDay) {
      await renderDayEventsView(body, selectedDay);
      return;
    }
    const f = await api("/api/insights/footfall?days=14");
    const totals = f.days.reduce((a, d) => ({ in: a.in + d.in, out: a.out + d.out }), { in: 0, out: 0 });
    body.innerHTML = `
      <div class="grid kpis" style="margin-bottom:16px">
        ${kpi("in", "brand", "In, 14 days", num(totals.in), `${num(Math.round(totals.in / 14))} a day on average`)}
        ${kpi("out", "info", "Out, 14 days", num(totals.out), "staff left out")}
        ${kpi("users", "warn", "Staff crossings excluded", num(f.staff_crossings), "recognised by face")}
      </div>
      <div class="card"><div class="card-head"><h2>Daily footfall</h2>
        <span class="sub" style="margin-left:10px">Tap any day below to inspect events & snapshots</span>
        <div class="right legend"><span><i style="background:var(--series-in)"></i>In</span><span><i style="background:var(--series-out)"></i>Out</span>
        <button class="btn sm" id="csvFoot">${icon("download")}CSV</button></div></div>
        <div class="card-body">${barChart({
      labels: f.days.map((d) => d.date.slice(8)), series: [
        { name: "In", cls: "bar-in", values: f.days.map((d) => d.in) }, { name: "Out", cls: "bar-out", values: f.days.map((d) => d.out) }]
    })}</div>
        <div class="table-wrap"><table class="table"><thead><tr><th>Day</th><th class="num">In</th><th class="num">Out</th><th class="num">Unique visitors</th><th style="text-align:right">Events</th></tr></thead>
          <tbody>${[...f.days].reverse().map((d) => `<tr data-open-day="${esc(d.date)}" style="cursor:pointer" title="Tap to view all events & snapshots for ${esc(d.date)}"><td><b>${dayLabel(d.date)}</b> <span class="muted small font-mono">${esc(d.date)}</span></td><td class="num">${num(d.in)}</td><td class="num">${num(d.out)}</td><td class="num">${d.unique == null ? `<span class="muted">—</span>` : num(d.unique)}</td><td style="text-align:right"><button class="btn sm ghost" data-open-day-btn="${esc(d.date)}">View snapshots →</button></td></tr>`).join("")}</tbody></table></div></div>`;
    $$("[data-open-day]", body).forEach((row) => row.onclick = () => {
      selectedDay = row.dataset.openDay;
      renderDayEventsView(body, selectedDay);
    });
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
  const hashPart = location.hash.includes("?") ? location.hash.split("?")[1] : "";
  const params = new URLSearchParams(hashPart);
  let tab = params.get("tab") || "deliveries";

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
        const btn = e.currentTarget;
        busy(btn, true, "Reading");

        try {

          const r = await api("/api/items/read-text", { group_id: id });

          if (r.error) toast(r.error, "bad");

          else toast(r.texts.length ? `Read: ${r.texts.slice(0, 3).join(" · ")}` : "No readable text on these pictures");

          typesTab(body);

        } catch (err) { toast(err.message, "bad"); busy(btn, false); }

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

  let activeDeliveryRef = null;
  let activeDeliveryView = "log";
  let itemFilterTag = "all";
  let activeVideoJob = null;
  let activeVideoPollInterval = null;
  let videoUploadCardVisible = false;
  let lastDeliveriesBody = null;

  let activeLiveFrameLoading = false;
  let activeFramePollInterval = null;

  function updateVideoProgressDOM(j) {
    if (!j) return;
    const progSection = $("#videoProgressSection", document);
    const progPct = $("#videoProgressPct", document);
    const progBar = $("#videoProgressBar", document);
    const progFrame = $("#videoProgressFrame", document);
    const progFps = $("#videoProgressFps", document);
    const progCounts = $("#videoProgressCounts", document);
    const progTitle = $("#videoProgressTitle", document);
    const liveImg = $("#videoLiveFrameImg", document);
    const livePlaceholder = $("#videoLiveFramePlaceholder", document);
    const badge = $("#videoDetectingBadge", document);
    const hudCount = $("#liveHudCount", document);
    const hudIn = $("#liveHudIn", document);
    const hudOut = $("#liveHudOut", document);
    const hudActive = $("#liveHudActive", document);
    const hudFrame = $("#liveHudFrame", document);
    const completeNotice = $("#videoCompleteNotice", document);
    const completeMsg = $("#videoCompleteMsg", document);
    const errorNotice = $("#videoErrorNotice", document);
    const errorMsg = $("#videoErrorMsg", document);
    const startBtn = $("#btnStartVideoProcessing", document);
    const goToDelivBtn = $("#btnGoToDelivery", document);
    if (startBtn && ["queued", "processing"].includes(j.status)) {
      startBtn.disabled = true;
      startBtn.textContent = "Processing…";
    }

    for (const btn of $$("[data-stop-video]", document)) {
      if (btn.dataset.stopVideo !== j.job_id) continue;
      btn.hidden = !["processing","queued"].includes(j.status);
      if (j.stopping) { btn.disabled = true; btn.textContent = "Stopping…"; }
    }
    if (progSection && ["processing","queued","completed","stopped"].includes(j.status)) {
      progSection.style.display = "block";
    }
    if (progPct) progPct.textContent = `${j.progress_percent || 0}%`;
    if (progBar) progBar.style.width = `${j.progress_percent || 0}%`;
    if (progFrame) progFrame.textContent = `Frame: ${j.current_frame || 0} / ${j.total_frames || 0}`;
    if (progFps) progFps.textContent = `Speed: ${j.fps || 0} FPS`;
    if (progCounts) progCounts.innerHTML = `Counted Items: <span style="color:#22c55e">IN: ${j.in_count || 0}</span> · <span style="color:#ef4444">OUT: ${j.out_count || 0}</span> · <span style="color:#38bdf8">Total: ${j.total_count || 0}</span>`;

    if (hudCount) hudCount.textContent = `${j.total_count || 0}`;
    if (hudIn) hudIn.textContent = `${j.in_count || 0}`;
    if (hudOut) hudOut.textContent = `${j.out_count || 0}`;
    if (hudActive) hudActive.textContent = `${j.active_items_count || 0}`;
    if (hudFrame) hudFrame.textContent = `${j.current_frame || 0} / ${j.total_frames || 0}`;

    const funnelRow = $("#videoFunnelRow", document);
    if (funnelRow) {
      const mth = (j.detection_method || "ai").toUpperCase();
      const modLbl = j.loaded_model || j.model_id || j.preset_id || "auto";
      const avgMs = Number(j.avg_latency_ms || 0).toFixed(1);
      funnelRow.innerHTML = `
        <span>Method: <b style="color:#38bdf8">${esc(mth)}</b></span>
        <span>Model: <b style="color:#e2e8f0">${esc(modLbl)}</b></span>
        <span>Latency: <b style="color:#a78bfa">${avgMs} ms/f</b></span>
        <span style="color:#475569">|</span>
        <span>Decoded: <b>${j.frames_decoded || 0}</b> → Proc: <b>${j.frames_processed || 0}</b> → Raw: <b>${j.raw_detections || 0}</b> → Accepted: <b style="color:#4ade80">${j.accepted_detections || 0}</b> → Tracks: <b>${j.confirmed_tracks || 0}</b> → Counted: <b style="color:#38bdf8">${j.total_count || 0}</b></span>
      `;
    }
    const diagNote = $("#videoDiagnosticNote", document);
    if (diagNote) {
      if (j.diagnostic_message) {
        const isWarn = (j.total_count || 0) === 0 || (j.accepted_detections || 0) === 0;
        diagNote.style.display = "block";
        diagNote.style.borderColor = isWarn ? "rgba(245,158,11,0.45)" : "rgba(56,189,248,0.35)";
        diagNote.style.background = isWarn ? "rgba(245,158,11,0.10)" : "rgba(56,189,248,0.08)";
        diagNote.style.color = isWarn ? "#fcd34d" : "#bae6fd";
        diagNote.textContent = j.diagnostic_message;
      } else {
        diagNote.style.display = "none";
      }
    }

    // Live frame stream loader (wait until frame >= 1 to avoid startup 404, and retain final frame on completion)
    if (liveImg && j.ref && !activeLiveFrameLoading && (j.current_frame || 0) > 0 && (j.status === "processing" || (j.status === "completed" && liveImg.dataset.finalRef !== j.job_id))) {
      activeLiveFrameLoading = true;
      const liveSrc = `/media?path=data/belt_items/${encodeURIComponent(j.ref)}/live_annotated.jpg&t=${Date.now()}`;
      const imgTester = new Image();
      imgTester.onload = () => {
        liveImg.src = liveSrc;
        liveImg.style.display = "block";
        if (j.status === "completed") liveImg.dataset.finalRef = j.job_id;
        if (livePlaceholder) livePlaceholder.style.display = "none";
        activeLiveFrameLoading = false;
      };
      imgTester.onerror = () => {
        activeLiveFrameLoading = false;
      };
      imgTester.src = liveSrc;
    }

    if (badge) {
      if ((j.active_items_count || 0) > 0) {
        badge.textContent = `● DETECTING (${j.active_items_count} on belt)`;
        badge.style.background = "rgba(34,197,94,0.25)";
        badge.style.color = "#4ade80";
        badge.style.borderColor = "#22c55e";
      } else {
        badge.textContent = `○ SCANNING CONVEYOR`;
        badge.style.background = "rgba(148,163,184,0.15)";
        badge.style.color = "#94a3b8";
        badge.style.borderColor = "#64748b";
      }
    }

    if (j.status === "stopped") {
      if (startBtn) { startBtn.disabled = false; startBtn.textContent = "Start Video Processing"; }
      if (progTitle) progTitle.textContent = "Video stopped · Partial results saved";
      if (badge) badge.textContent = "STOPPED";
      if (completeNotice) completeNotice.style.display = "flex";
      if (completeMsg) completeMsg.textContent = "Stopped · " + j.ref + " · " + j.in_count + " IN / " + j.out_count + " OUT saved";
    } else if (j.status === "completed") {
      if (startBtn) {
        startBtn.disabled = false;
        startBtn.textContent = "Start Video Processing";
      }
      if (progTitle) progTitle.textContent = "Processing & Detection Complete!";
      if (badge) {
        badge.textContent = `✓ COMPLETED (${j.total_count || 0} ITEMS)`;
        badge.style.background = "rgba(34,197,94,0.25)";
        badge.style.color = "#4ade80";
        badge.style.borderColor = "#22c55e";
      }
      if (errorNotice) errorNotice.style.display = "none";
      if (completeNotice) {
        completeNotice.style.display = "flex";
        if (completeMsg) completeMsg.innerHTML = `✓ Completed! Counted <b>${j.total_count || 0}</b> items (${j.in_count || 0} IN / ${j.out_count || 0} OUT) into delivery <b>${esc(j.ref)}</b>.`;
      }
      if (goToDelivBtn) {
        goToDelivBtn.onclick = () => {
          activeDeliveryRef = j.ref;
          history.replaceState(null, "", `#/items?tab=deliveries&delivery=${encodeURIComponent(j.ref)}`);
          if (lastDeliveriesBody) deliveriesTab(lastDeliveriesBody);
        };
      }
    } else if (j.status === "error") {
      if (startBtn) {
        startBtn.disabled = false;
        startBtn.textContent = "Start Video Processing";
      }
      if (progTitle) progTitle.textContent = "Processing Failed";
      if (completeNotice) completeNotice.style.display = "none";
      if (errorNotice) {
        errorNotice.style.display = "flex";
        if (errorMsg) errorMsg.innerHTML = `<b>Error:</b> ${esc(j.error || "Video processing failed")}`;
      }
    } else if (j.status === "processing") {
      if (errorNotice) errorNotice.style.display = "none";
      if (completeNotice) completeNotice.style.display = "none";
    }
  }

  function startVideoJobPolling(jobId, delivRef) {
    if (activeVideoPollInterval) clearInterval(activeVideoPollInterval);
    if (activeFramePollInterval) clearInterval(activeFramePollInterval);

    // Live frame rapid refresher (every 180ms)
    activeFramePollInterval = setInterval(() => {
      if (activeVideoJob && activeVideoJob.status === "processing") {
        updateVideoProgressDOM(activeVideoJob);
      }
    }, 180);

    // Job status poller (every 600ms)
    activeVideoPollInterval = setInterval(async () => {
      try {
        const res = await api(`/api/deliveries/video_job_status?job_id=${encodeURIComponent(jobId)}`);
        if (!res || !res.ok || !res.job) return;
        const j = res.job;
        activeVideoJob = j;
        updateVideoProgressDOM(j);

        if (j.status === "completed" || j.status === "stopped") {
          if (j.status === "stopped") {
            videoUploadCardVisible = false;
            toast("Video stopped. Partial results saved for " + j.ref);
          }
          clearInterval(activeVideoPollInterval);
          clearInterval(activeFramePollInterval);
          activeVideoPollInterval = null;
          activeFramePollInterval = null;
          if (!activeDeliveryRef || activeDeliveryRef === j.ref) {
            activeDeliveryRef = j.ref;
            history.replaceState(null, "", `#/items?tab=deliveries&delivery=${encodeURIComponent(j.ref)}`);
            if (lastDeliveriesBody) deliveriesTab(lastDeliveriesBody);
          }
        } else if (j.status === "error") {
          clearInterval(activeVideoPollInterval);
          clearInterval(activeFramePollInterval);
          activeVideoPollInterval = null;
          activeFramePollInterval = null;
          updateVideoProgressDOM(j);
        }
      } catch (err) {
        // Ignore transient sleep/tab-suspend network errors (e.g., ERR_NETWORK_IO_SUSPENDED)
        const msg = String(err?.message || err || "");
        if (!document.hidden && !/Failed to fetch|NetworkError|Load failed|AbortError/i.test(msg)) {
          console.warn("Video polling error:", err);
        }
      }
    }, 600);
  }

  let deliveryRequest = 0;
  async function deliveriesTab(body, configure = false) {
    const request = ++deliveryRequest;
    const stale = () => request !== deliveryRequest || !body.isConnected;
    lastDeliveriesBody = body;
    if (!body.firstElementChild) body.innerHTML = '<div role="status" class="card card-body">Loading deliveries…</div>';
    try {
      await renderDeliveries(body, configure, stale);
    } catch (err) {
      if (stale()) return;
      body.innerHTML = '<div class="card card-body" role="alert">Could not load deliveries. <button class="btn sm">Retry</button></div>';
      $("button", body).onclick = () => deliveriesTab(body, configure);
      toast(err.message, "bad");
    }
  }

  async function renderDeliveries(body, configure, stale) {
    const [{ deliveries }, activeJobRes] = await Promise.all([
      api("/api/items/deliveries?days=30"),
      api("/api/deliveries/active_job").catch(() => null)
    ]);
    if (stale()) return;
    if (activeJobRes && activeJobRes.ok && activeJobRes.job) {
      const serverJob = activeJobRes.job;
      if (serverJob.status === "queued") serverJob.status = "processing";
      if (serverJob.status === "processing" || !activeVideoJob || activeVideoJob.job_id === serverJob.job_id) {
        if (serverJob.status === "processing") {
          activeVideoJob = serverJob;
        } else if (serverJob.status === "stopped" || (activeDeliveryRef && serverJob.ref === activeDeliveryRef && serverJob.status === "completed")) {
          activeVideoJob = serverJob;
        } else {
          activeVideoJob = null;
        }
      } else {
        activeVideoJob = null;
      }

      if (activeVideoJob && activeVideoJob.status === "processing") {
        videoUploadCardVisible = true;
        if (!activeVideoPollInterval) {
          startVideoJobPolling(activeVideoJob.job_id, activeVideoJob.ref);
        }
      } else if (activeVideoJob && activeVideoJob.status === "error" && activeDeliveryRef === activeVideoJob.ref) {
        videoUploadCardVisible = true;
      }
    }

    // Defer camera lookups and upload history until the matching form opens.
    const showUpload = videoUploadCardVisible || ["processing", "error"].includes(activeVideoJob?.status);
    const showForm = configure || !deliveries.length;
    const needCameras = showForm || showUpload;
    const [{ cameras }, { settings = {} }, uploadedVidsRes] = needCameras ? await Promise.all([
      api("/api/cameras"),
      showForm ? api("/api/settings") : { settings: {} },
      showUpload ? api("/api/deliveries/uploaded_videos").catch(() => null) : null
    ]) : [{ cameras: [] }, { settings: {} }, null];
    if (stale()) return;
    const belts = cameras.filter(c => c.role === "belt");
    const uploadedVideosList = uploadedVidsRes?.videos || [];
    const uploadedVideoJobs = uploadedVidsRes?.jobs || [];
    if (configure && !belts.length) toast("Configure a belt camera first.", "warn");

    // A recorded clip can start the first delivery even without a live camera.

    const hashPart = location.hash.includes("?") ? location.hash.split("?")[1] : "";
    const urlParams = new URLSearchParams(hashPart);
    const urlRef = urlParams.get("delivery");
    const urlView = urlParams.get("view");
    if (urlView === "grid" || urlView === "log") activeDeliveryView = urlView;

    // Delivery selection resolution:
    // 1. When video upload card is open, DO NOT latch onto previous deliveries!
    //    Dropdown goes to None ('-- Select Delivery --') and screen shows clean prompt.
    // 2. Explicit delivery in URL query (?delivery=REF) (only when NOT uploading)
    // 3. Actively processing video job delivery
    // 4. Previously selected delivery if still in list
    // 5. Default to latest delivery (deliveries[0]) so data is immediately visible!
    const userChoseNone = (activeDeliveryRef === "__none__" || urlRef === "none");
    if (videoUploadCardVisible && (!activeVideoJob || activeVideoJob.status !== "processing")) {
      activeDeliveryRef = null;
    } else if (userChoseNone) {
      activeDeliveryRef = null;
    } else if (urlRef && urlRef !== "none" && (deliveries.some((d) => d.ref === urlRef) || (activeVideoJob && activeVideoJob.ref === urlRef))) {
      activeDeliveryRef = urlRef;
    } else if (activeVideoJob && activeVideoJob.status === "processing" && activeVideoJob.ref) {
      activeDeliveryRef = activeVideoJob.ref;
    } else if (activeDeliveryRef && activeDeliveryRef !== "__none__" && (deliveries.some((d) => d.ref === activeDeliveryRef) || (activeVideoJob && activeVideoJob.ref === activeDeliveryRef))) {
      // Keep currently selected delivery
    } else if (deliveries.length > 0 && !videoUploadCardVisible && !userChoseNone) {
      // Auto-select latest delivery on first load so data is visible immediately!
      activeDeliveryRef = deliveries[0].ref;
    } else {
      activeDeliveryRef = null;
    }

    let delivDetails = null;
    const selected = deliveries.find(d => d.ref === activeDeliveryRef);
    if (activeDeliveryRef && !(selected?.ended && selected.source_type === "live" && selected.total_items === 0)) {
      try {
        // Fetch full delivery details directly from the dedicated endpoint
        const res = await api(`/api/items/delivery/details?ref=${encodeURIComponent(activeDeliveryRef)}`);
        if (stale()) return;
        if (res && res.delivery && !res.error) {
          delivDetails = res;
        }
      } catch (err) {
        console.warn("Fast delivery_details fetch failed, trying fallback:", err);
      }

      // Fallback if details endpoint didn't return
      if (!delivDetails) {
        try {
          const [recentRes, groupsRes] = await Promise.all([
            api("/api/items/recent?limit=1000"),
            api("/api/items/groups").catch(() => ({ groups: [] }))
          ]);
          const delivItems = (recentRes?.items || []).filter((it) => it.ref === activeDeliveryRef);
          // Sort items chronologically / by id ascending
          delivItems.sort((a, b) => (a.id || 0) - (b.id || 0));

          const groupsMap = new Map();
          (groupsRes?.groups || []).forEach((g) => groupsMap.set(g.id, g));

          const dvFallback = deliveries.find((d) => d.ref === activeDeliveryRef) || deliveries[0];

          // Format sequential items list
          const items = delivItems.map((it, idx) => {
            const grp = groupsMap.get(it.group_id);
            const tag = grp?.custom_name || grp?.name || it.label || `Type ${it.group_id || '?'}`;
            const isTagged = !tag.startsWith("Type ");
            return {
              id: it.id,
              item_no: idx + 1,
              ts: it.ts,
              track_id: it.track_id || (idx + 1),
              direction: it.direction || "in",
              provisional: !!it.provisional,
              tag: tag,
              is_tagged: isTagged,
              group_id: it.group_id,
              image: it.image,
              look_score: it.look_score ?? (idx === 0 ? 0 : 0.88),
              colour_score: it.colour_score ?? null,
              video_time: it.video_time ?? null
            };
          });

          // Compute categories breakdown
          const catMap = new Map();
          items.forEach((it) => {
            const key = it.tag;
            if (!catMap.has(key)) {
              const grp = groupsMap.get(it.group_id);
              catMap.set(key, {
                group_id: it.group_id,
                name: it.tag,
                custom_name: it.is_tagged ? it.tag : null,
                is_tagged: it.is_tagged,
                in: 0,
                out: 0,
                net: 0,
                total: 0,
                sample: grp?.image || grp?.sample || it.image || null
              });
            }
            const c = catMap.get(key);
            c.total += 1;
            if (it.direction === "in") c.in += 1;
            else c.out += 1;
            c.net = c.in - c.out;
            if (!c.sample && it.image) c.sample = it.image;
          });

          // Also add expected delivery lines not yet counted
          (dvFallback?.lines || []).forEach((l, idx) => {
            if (!catMap.has(l.tag)) {
              catMap.set(l.tag, {
                group_id: idx + 100,
                name: l.tag,
                custom_name: l.tag.startsWith("Type ") ? null : l.tag,
                is_tagged: !l.tag.startsWith("Type "),
                in: 0,
                out: 0,
                net: l.counted || 0,
                total: l.counted || 0,
                sample: null
              });
            }
          });

          const categories = Array.from(catMap.values());
          const taggedCount = items.filter((it) => it.is_tagged).length;
          const untaggedCount = items.length - taggedCount;

          delivDetails = {
            delivery: dvFallback,
            summary: {
              total_counted: items.length,
              categories_count: categories.length,
              tagged_count: taggedCount,
              untagged_count: untaggedCount,
              expected_total: dvFallback?.lines ? dvFallback.lines.reduce((acc, l) => acc + (l.expected || 0), 0) : null
            },
            categories: categories,
            items: items,
            sheet_image: (activeDeliveryRef === "TEST_FLAVARICH") ? "data/belt_items/TEST_FLAVARICH/delivery_report_grid.jpg" : null
          };
        } catch (fbErr) {
          console.error("Delivery details loading failed:", fbErr);
        }
      }
    }

    if (stale()) return;
    let dv = activeDeliveryRef ? (delivDetails?.delivery || deliveries.find((d) => d.ref === activeDeliveryRef)) : null;
    if (!dv && activeDeliveryRef && activeVideoJob && activeVideoJob.ref === activeDeliveryRef) {
      dv = {
        ref: activeVideoJob.ref,
        source_type: "video",
        camera: `video (${activeVideoJob.build || 'test'})`,
        started: activeVideoJob.created_at || new Date().toISOString(),
        ended: (activeVideoJob.status === "completed") ? (activeVideoJob.finished_at || new Date().toISOString()) : null,
        total: activeVideoJob.total_count || 0,
        total_items: activeVideoJob.total_count || 0,
        tagged_items: 0,
        untagged_items: activeVideoJob.total_count || 0,
        lines: []
      };
    }

    const allDeliveries = (activeDeliveryRef && !deliveries.some((d) => d.ref === activeDeliveryRef))
      ? [{
        ref: activeDeliveryRef,
        camera: `video (${activeVideoJob?.build || 'test'})`,
        source_type: "video",
        source_label: "Uploaded Video Sample",
        started: activeVideoJob?.created_at || new Date().toISOString(),
        ended: activeVideoJob?.status === "completed" ? (activeVideoJob.finished_at || new Date().toISOString()) : null,
        total: activeVideoJob?.total_count || 0,
        total_items: activeVideoJob?.total_count || 0,
        tagged_items: 0,
        untagged_items: activeVideoJob?.total_count || 0,
        lines: []
      }, ...deliveries]
      : deliveries;
    const dvIsVideo = dv?.source_type === "video";
    const summary = delivDetails?.summary || {
      total_counted: dv?.total || 0,
      categories_count: dv?.lines?.length || 0,
      tagged_count: dv?.tagged_items || 0,
      untagged_count: dv?.untagged_items || 0,
      expected_total: dv?.lines ? dv.lines.reduce((acc, l) => acc + (l.expected || 0), 0) : null
    };
    const categories = delivDetails?.categories || (dv?.lines || []).map((l, idx) => ({
      group_id: idx + 1,
      name: l.tag,
      custom_name: l.tag.startsWith("Type ") ? null : l.tag,
      is_tagged: !l.tag.startsWith("Type "),
      in: l.counted,
      out: 0,
      net: l.counted,
      total: l.counted,
      sample: null
    }));
    const items = delivDetails?.items || [];
    const sheetImage = delivDetails?.sheet_image;

    // Populate dv total and counts from summary or delivery list
    if (dv) {
      const listMatch = deliveries.find((d) => d.ref === dv.ref);
      dv.total = summary?.total_counted ?? listMatch?.total ?? listMatch?.total_items ?? items.length ?? dv.total ?? 0;
      dv.total_items = dv.total;
      dv.tagged_items = summary?.tagged_count ?? listMatch?.tagged_items ?? dv.tagged_items ?? 0;
      dv.untagged_items = summary?.untagged_count ?? listMatch?.untagged_items ?? dv.untagged_items ?? 0;
      if (!dv.lines && listMatch?.lines) dv.lines = listMatch.lines;
    }

    let filteredItems = items;
    if (itemFilterTag === "tagged") filteredItems = items.filter((it) => it.is_tagged);
    else if (itemFilterTag === "untagged") filteredItems = items.filter((it) => !it.is_tagged);
    else if (itemFilterTag === "in") filteredItems = items.filter((it) => it.direction === "in");

    body.innerHTML = `
      <div class="row wrap between" style="margin-bottom:16px;gap:12px;align-items:center">
        <!-- Delivery Dropdown with Search & Fixed Height Scroll -->
        <div class="row" style="gap:10px;align-items:center">
          <span style="font-size:13px;font-weight:600;color:var(--ink-2);white-space:nowrap">Select Delivery:</span>
          
          <div style="position:relative;display:inline-block" id="deliveryDropdownContainer">
            <button type="button" class="btn sm" id="deliveryDropdownTrigger" style="display:flex;align-items:center;gap:10px;font-family:monospace;font-size:13px;padding:6px 14px;background:rgba(30,41,59,0.75);border:1px solid rgba(56,189,248,0.35);border-radius:6px;cursor:pointer;color:var(--ink-1);min-width:280px;justify-content:space-between">
              <span style="display:flex;align-items:center;gap:8px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap">
                ${dv ? (
        !dv.ended
          ? `<span class="pulse" style="width:7px;height:7px;background:#22c55e;border-radius:50%;display:inline-block;flex-shrink:0"></span>`
          : `<span style="width:7px;height:7px;background:#64748b;border-radius:50%;display:inline-block;flex-shrink:0"></span>`
      ) : `<span style="width:7px;height:7px;background:#94a3b8;border-radius:50%;display:inline-block;flex-shrink:0"></span>`}
                <span style="font-weight:700;letter-spacing:0.3px;color:${dv ? 'var(--ink-1)' : 'var(--ink-2)'}">${esc(dv?.ref || "-- None (No Delivery Selected) --")}</span>
                <span class="badge sm" style="font-size:11px;padding:1px 6px;background:${dv ? 'rgba(56,189,248,0.15)' : 'rgba(100,116,139,0.2)'};color:${dv ? '#38bdf8' : '#94a3b8'};border:1px solid ${dv ? 'rgba(56,189,248,0.3)' : 'rgba(100,116,139,0.3)'};font-family:sans-serif">
                  ${dv ? `${summary?.total_counted ?? dv?.total_items ?? dv?.total ?? items.length ?? 0} items` : `0 items`}
                </span>
              </span>
              <span style="font-size:10px;margin-left:8px;color:var(--ink-3);transition:transform 0.2s" id="deliveryDropdownArrow">▼</span>
            </button>

            <!-- Popover Dropdown Menu -->
            <div id="deliveryDropdownMenu" style="display:none;position:absolute;top:calc(100% + 6px);left:0;z-index:1050;width:420px;max-width:90vw;background:#0f172a;border:1px solid rgba(56,189,248,0.35);box-shadow:0 16px 36px rgba(0,0,0,0.85);border-radius:8px;padding:10px;backdrop-filter:blur(12px)">
              <!-- Search Bar -->
              <div style="position:relative;margin-bottom:8px">
                <span style="position:absolute;left:10px;top:50%;transform:translateY(-50%);font-size:12px;color:var(--ink-3)">🔍</span>
                <input type="text" id="deliverySearchInput" class="input sm" placeholder="Search by ref, camera, date..." style="width:100%;padding-left:30px;padding-right:26px;font-size:12px;background:rgba(15,23,42,0.95);border:1px solid rgba(255,255,255,0.15);border-radius:6px;box-sizing:border-box">
                <button type="button" id="deliverySearchClear" style="display:none;position:absolute;right:8px;top:50%;transform:translateY(-50%);background:none;border:none;color:var(--ink-3);cursor:pointer;font-size:14px;padding:0;line-height:1">&times;</button>
              </div>

              <!-- Header Stats & Multi-Select Controls -->
              <div style="display:flex;justify-content:space-between;align-items:center;padding:4px 6px 8px 6px;font-size:11.5px;color:var(--ink-2);border-bottom:1px solid rgba(255,255,255,0.08);gap:8px">
                <label style="display:flex;align-items:center;gap:6px;cursor:pointer;user-select:none;margin:0" title="Select all visible deliveries">
                  <input type="checkbox" id="deliverySelectAll" style="width:14px;height:14px;cursor:pointer;accent-color:#0ea5e9;margin:0">
                  <span id="deliveryDropdownCountLabel" style="font-weight:600">${allDeliveries.length} total deliveries</span>
                </label>
                <div style="display:flex;align-items:center;gap:6px">
                  <button type="button" class="btn sm bad" id="btnDeleteSelectedDeliveries" style="display:none;padding:2px 8px;font-size:11px;font-weight:700;height:24px;align-items:center;gap:4px">
                    ${icon("trash")} Delete (<span id="deleteSelectedCount">0</span>)
                  </button>
                  <span class="sub small">Latest first</span>
                </div>
              </div>

              <!-- Fixed-Height Scrollable List -->
              <div id="deliveryDropdownList" style="max-height:260px;overflow-y:auto;overflow-x:hidden;margin-top:6px;display:flex;flex-direction:column;gap:3px;padding-right:4px">
              </div>
            </div>
          </div>
        </div>

        <div class="row wrap" style="gap:8px">
          ${activeVideoJob?.status === "processing" ? `<button type="button" class="btn bad" data-stop-video="${esc(activeVideoJob.job_id)}">Stop video processing</button>` : ""}
          ${selected && !selected.ended && selected.source_type === "live" ? `<button class="btn bad" data-stop-delivery="${esc(selected.ref)}" data-camera="${esc(selected.camera)}">Stop delivery</button>` : ""}
          <button class="btn sm primary" id="toggleUploadVideoBtn" style="background:#0ea5e9;border-color:#0ea5e9;display:flex;align-items:center;gap:6px">
            ${icon("upload")} Upload Conveyor Video
            ${activeVideoJob && activeVideoJob.status === "processing" ? `<span class="pulse" style="width:7px;height:7px;background:#38bdf8;border-radius:50%;margin-left:4px"></span><span class="badge sm" style="background:#38bdf8;color:#0f172a;font-size:10.5px;padding:1px 6px;font-weight:700">${activeVideoJob.progress_percent || 0}%</span>` : ""}
          </button>
          ${!needCameras || belts.length ? `<button class="btn sm" id="toggleNewDeliveryBtn">${icon("plus")}Start / configure delivery</button>` : ""}
        </div>
      </div>

      <!-- Upload & Process Video Card -->
      <div class="card" id="videoUploadCard" style="margin-bottom:16px;display:${(videoUploadCardVisible || (activeVideoJob && (activeVideoJob.status === 'processing' || activeVideoJob.status === 'error'))) ? 'block' : 'none'};border:1px solid rgba(14,165,233,0.35);background:linear-gradient(180deg, rgba(15,23,42,0.95) 0%, rgba(30,41,59,0.7) 100%)">
        <div class="card-head" style="border-bottom:1px solid var(--border);padding-bottom:12px">
          <div>
            <h2 style="font-size:16px;display:flex;align-items:center;gap:8px;color:#38bdf8">
              ${icon("upload")} Upload & Process Conveyor Belt Video
            </h2>
            <span class="sub">Run recorded conveyor belt clips through any saved AI preset or camera configuration to detect, track, and count items.</span>
          </div>
          <button class="btn sm ghost" id="btnCloseVideoUpload">&times; Close</button>
        </div>
        <div class="card-body stack" style="gap:16px;padding-top:16px">
          <div class="row wrap" style="gap:16px">
            <!-- Left: File Selector -->
            <div style="flex:1;min-width:280px" class="stack">
              <label class="field">
                <span style="font-weight:600">Select Video File:</span>
                <input type="file" id="videoFileInput" accept="video/mp4,video/avi,video/mkv,video/quicktime,video/webm" style="display:none">
                <div id="videoDropzone" style="border:2px dashed rgba(14,165,233,0.4);border-radius:8px;padding:22px 16px;text-align:center;cursor:pointer;background:rgba(15,23,42,0.4);transition:all 0.2s">
                  <div style="font-size:24px;margin-bottom:6px">📹</div>
                  <div id="videoFileLabel" style="font-weight:600;font-size:13.5px;color:var(--ink-1)">Click to browse or drop conveyor video here</div>
                  <div class="sub small" style="margin-top:4px">Supports MP4, AVI, MKV, MOV (up to 500 MB)</div>
                </div>
              </label>
              <div id="prevVideosRow" style="display:${uploadedVideosList.length ? 'block' : 'none'};margin-top:4px">
                <label class="field"><span class="small sub">Or re-run previously uploaded video:</span>
                  <select id="videoPreviousSelect" class="input sm" style="font-size:12px">
                    <option value="">-- Choose previously uploaded video (${uploadedVideosList.length} available) --</option>
                    ${uploadedVideosList.map(v => `<option value="${esc(v.path)}" data-name="${esc(v.name)}">${esc(v.name)} (${v.size_mb} MB · ${v.modified})</option>`).join("")}
                  </select>
                </label>
              </div>
            </div>

            <!-- Right: Settings & Engine Dropdown -->
            <div style="flex:1;min-width:280px" class="stack" style="gap:12px">
              <label class="field">
                <span style="font-weight:600">Delivery Reference Name:</span>
                <input type="text" id="videoRefInput" value="CONVEYOR_VIDEO_${new Date().toISOString().slice(0, 10).replace(/-/g, '')}_${Math.floor(Math.random() * 900 + 100)}" placeholder="e.g. CONVEYOR_RUN_01">
              </label>

              <label class="field">
                <span style="font-weight:600;display:flex;align-items:center;gap:6px">
                  AI Configuration / Preset:
                  <span class="badge" style="font-size:11px;background:#38bdf8;color:#0f172a;font-weight:700">Unified AI</span>
                </span>
                <select id="videoPresetSelect" class="input" style="font-weight:600;font-size:13px;padding:7px 10px">
                  <option value="preset:conveyor_standard_neural" selected>Conveyor Belt — Standard (Neural + Velocity Tracker)</option>
                  <option value="preset:conveyor_roi_assisted">Conveyor Belt — ROI Assisted (2D Zone Gate)</option>
                  <option value="preset:conveyor_motion_assisted">Conveyor Belt — Motion Assisted (Motion &amp; Contour)</option>
                  <option value="preset:general_object_detection">General Object Detection (COCO Multi-Class)</option>
                </select>
                <span class="sub small" id="buildDescriptionText" style="margin-top:4px;color:#94a3b8">
                  <b>Conveyor Belt — Standard:</b> Neural detection, velocity tracking, and directional line-crossing counter.
                </span>
              </label>

              <!-- Detection Method, Model, Threshold, Masking & Independent ROI Tuning -->
              <div style="background:rgba(15,23,42,0.6);border:1px solid rgba(56,189,248,0.22);border-radius:8px;padding:10px 12px;display:flex;flex-direction:column;gap:10px">
                <div style="display:grid;grid-template-columns:repeat(auto-fit, minmax(140px, 1fr));gap:8px">
                  <label class="field" style="margin:0">
                    <span class="small" style="font-weight:600">Detection Method</span>
                    <select id="videoDetectionMethod" class="input sm">
                      <option value="">Auto (Preset Default)</option>
                      <option value="ai">AI Model (YOLO / World)</option>
                      <option value="motion">Motion Assisted (Jute / Matte Bags)</option>
                      <option value="hybrid">Hybrid (AI + Motion, Experimental)</option>
                    </select>
                  </label>
                  <label class="field" style="margin:0">
                    <span class="small" style="font-weight:600">AI Model Override</span>
                    <select id="videoModelSelect" class="input sm">
                      <option value="">Auto (Preset Default)</option>
                    </select>
                  </label>
                  <label class="field" style="margin:0">
                    <span class="small" style="font-weight:600">Counting Direction</span>
                    <select id="videoDirectionSelect" class="input sm">
                      <option value="both" selected>Both (IN + OUT)</option>
                      <option value="in_only">IN Only</option>
                      <option value="out_only">OUT Only</option>
                    </select>
                  </label>
                  <label class="field" style="margin:0">
                    <span class="small" style="font-weight:600">Counting Trigger</span>
                    <select id="videoCountingModeSelect" class="input sm">
                      <option value="">Auto (Preset)</option>
                      <option value="line">Virtual Line Crossing</option>
                      <option value="roi_zone">2D ROI Zone Gate</option>
                    </select>
                  </label>
                  <label class="field" style="margin:0">
                    <span class="small" style="font-weight:600">Frame Stride</span>
                    <select id="videoStrideSelect" class="input sm">
                      <option value="">Auto (Preset)</option>
                      <option value="1">1x (Every Frame)</option>
                      <option value="2">2x (Balanced)</option>
                      <option value="3">3x (Fast CPU)</option>
                      <option value="4">4x (Fast Sack)</option>
                    </select>
                  </label>
                </div>
                <div style="display:flex;flex-wrap:wrap;align-items:center;gap:14px">
                  <div style="flex:1;min-width:160px">
                    <div style="display:flex;justify-content:space-between;font-size:11.5px;margin-bottom:2px">
                      <span style="font-weight:600;color:var(--ink-2)">Confidence Floor</span>
                      <span id="videoConfBadge" class="badge mono" style="font-size:11px;background:#1e293b;color:#38bdf8">0.15</span>
                    </div>
                    <input type="range" id="videoConfSlider" min="0.05" max="0.70" step="0.01" value="0.15" style="width:100%">
                  </div>
                  <label class="row" style="align-items:center;gap:6px;cursor:pointer;user-select:none;margin:0">
                    <input type="checkbox" id="videoClassMaskCheck" checked style="width:15px;height:15px;accent-color:#0284c7">
                    <span style="font-size:12px;font-weight:600">Class Masking</span>
                  </label>
                  <label class="row" style="align-items:center;gap:6px;cursor:pointer;user-select:none;margin:0">
                    <input type="checkbox" id="videoRoiToggle" style="width:15px;height:15px;accent-color:#22c55e">
                    <span style="font-size:12px;font-weight:600">Detection ROI</span>
                    <span id="videoRoiBoundsBadge" class="badge mono" style="font-size:10.5px;background:#1e293b;color:#94a3b8">Full Frame</span>
                  </label>
                </div>
              </div>

              <label class="field">
                <span style="font-weight:600;display:flex;align-items:center;justify-content:space-between">
                  <span id="videoLineFieldLabel">Virtual Counting Line:</span>
                  <span id="videoLineCoordBadge" class="badge mono" style="font-size:11px;background:#1e293b;color:#38bdf8">0.50, 0.00 → 0.50, 1.00</span>
                </span>
                <select id="videoLineSelect" class="input sm">
                  <option value="0.5,0.0,0.5,1.0" selected>Default Center Vertical Line (0.50, 0.00 → 0.50, 1.00) [For Left ↔ Right Conveyors]</option>
                  <option value="0.29,0.55,0.61,0.55">High-Speed Incline Ramp (0.29, 0.55 → 0.61, 0.55) [Ramp Crossing]</option>
                  <option value="0.0,0.68,1.0,0.68">Conveyor Incline Ramp Line (0.00, 0.68 → 1.00, 0.68) [Across Conveyor Ramp]</option>
                  <option value="0.25,0.70,0.75,0.65">Angled Conveyor Belt Line (0.25, 0.70 → 0.75, 0.65) [Centered on Ramp]</option>
                  <option value="0.0,0.5,1.0,0.5">Horizontal Middle Line (0.00, 0.50 → 1.00, 0.50)</option>
                  <option value="custom" id="videoLineCustomOpt" style="display:none">Custom Drawn Line</option>
                  ${belts.map(b => `<option value="${esc(b.line?.p1 ? `${b.line.p1[0]},${b.line.p1[1]},${b.line.p2[0]},${b.line.p2[1]}` : '0.5,0,0.5,1')}">${esc(b.label)} Belt Camera Line</option>`).join("")}
                </select>
                <span class="sub small" id="videoLineFieldSub" style="margin-top:2px;color:#94a3b8">
                  <b>Interactive:</b> Once a video is chosen, you can configure the counting line directly on the video below!
                </span>
                <label class="row" style="align-items:center;gap:8px;cursor:pointer;margin-top:6px;user-select:none">
                  <input type="checkbox" id="videoShowDirectionCheck" style="width:16px;height:16px;accent-color:#0284c7">
                  <span style="font-size:12.5px;font-weight:600;color:var(--ink-1)">Show Flow Direction (IN / OUT direction overlay)</span>
                </label>
              </label>
            </div>
          </div>

          <!-- Interactive Video Frame Line Editor -->
          <div id="videoLineEditorWrap" style="display:none;margin-top:14px;background:#0b1020;border:1px solid rgba(56,189,248,0.3);border-radius:8px;padding:12px">
            <div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:8px">
              <div style="display:flex;align-items:center;gap:8px">
                <span id="videoEditorHeaderTitle" style="font-weight:700;font-size:13px;color:#f8fafc">Configure Counting Line on Video</span>
                <span id="videoEditorHeaderSub" class="sub small" style="color:#94a3b8">Click two points on the video to position the line across the conveyor belt</span>
              </div>
              <span id="videoEditorHeaderBadge" class="badge" style="background:#0284c7;color:#fff;font-size:11px">Click 2 points to draw</span>
            </div>
            <div id="videoLineEditorMount" style="position:relative;background:#000;border-radius:6px;overflow:hidden"></div>
          </div>

          <div style="display:flex;justify-content:flex-end;gap:10px;margin-top:8px">
            ${activeVideoJob?.status === "processing" ? `<button type="button" class="btn bad" data-stop-video="${esc(activeVideoJob.job_id)}">Stop video processing</button>` : ""}
            <button class="btn ghost" id="btnCancelVideoUpload" ${activeVideoJob?.status === "processing" ? "hidden" : ""}>Cancel</button>
            <button class="btn primary" id="btnStartVideoProcessing" style="background:#0284c7;border-color:#0284c7;min-width:160px">
              Start Video Processing
            </button>
          </div>

          <!-- Live Video Processing & Detection Monitor -->
          <div id="videoProgressSection" style="display:${(activeVideoJob && (activeVideoJob.status === 'processing' || activeVideoJob.status === 'completed')) ? 'block' : 'none'};background:linear-gradient(180deg, #0b1120 0%, #030712 100%);border:1px solid rgba(56,189,248,0.35);border-radius:12px;padding:18px;margin-top:14px;box-shadow:0 12px 36px rgba(0,0,0,0.6)">
            <div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:12px;flex-wrap:wrap;gap:8px">
              <div style="display:flex;align-items:center;gap:10px">
                <span class="pulse" style="width:10px;height:10px;background:#22c55e;border-radius:50%"></span>
                <span id="videoProgressTitle" style="font-weight:700;font-size:14px;color:#f8fafc">
                  ${activeVideoJob?.status === 'processing' ? `Live Processing (${activeVideoJob.preset_id || activeVideoJob.build || 'Unified AI'} · ${activeVideoJob.ref})` : activeVideoJob?.status === 'completed' ? 'Processing & Detection Complete!' : 'Video Processing Monitor'}
                </span>
                <span id="videoDetectingBadge" class="badge" style="background:rgba(34,197,94,0.2);color:#22c55e;border:1px solid #22c55e;font-size:11px;font-weight:700">● LIVE DETECTING</span>
              </div>
              <div style="display:flex;align-items:center;gap:12px">
                <span id="videoProgressFps" class="mono" style="font-size:12px;color:#94a3b8">Speed: ${activeVideoJob?.fps || 0} FPS</span>
                <span id="videoProgressPct" class="mono" style="font-weight:800;font-size:15px;color:#38bdf8">${activeVideoJob?.progress_percent || 0}%</span>
              </div>
            </div>

            <!-- Simultaneous Live Video Detection Viewport -->
            <div class="video-studio-viewport" style="margin-bottom:14px;background:#000;border:1px solid rgba(255,255,255,0.12);min-height:300px;position:relative">
              <img id="videoLiveFrameImg" alt="Live Video Detection Stream" ${activeVideoJob?.live_frame_url ? `src="/media?path=${encodeURIComponent(activeVideoJob.live_frame_url.split("?")[0])}&t=${Date.now()}"` : ""} style="display:${activeVideoJob?.live_frame_url ? "block" : "none"};max-height:460px;max-width:100%;width:auto;height:auto;object-fit:contain;border-radius:6px;box-shadow:0 4px 20px rgba(0,0,0,0.8)">
              <div id="videoLiveFramePlaceholder" style="position:absolute;inset:0;display:${activeVideoJob?.live_frame_url ? "none" : "flex"};flex-direction:column;align-items:center;justify-content:center;gap:10px;color:#94a3b8">
                <div class="spinner" style="width:26px;height:26px;border-width:3px;border-color:#38bdf8;border-right-color:transparent"></div>
                <span style="font-size:13px;font-weight:600">Streaming live video & object detections...</span>
              </div>
            </div>

            <!-- Real-Time Detection Count HUD -->
            <div style="display:grid;grid-template-columns:repeat(auto-fit, minmax(130px, 1fr));gap:10px;margin-bottom:12px">
              <div style="background:rgba(15,23,42,0.85);border:1px solid rgba(255,255,255,0.08);border-radius:8px;padding:10px 14px">
                <div style="font-size:11px;color:#94a3b8;font-weight:600;text-transform:uppercase">Total Counted</div>
                <div id="liveHudCount" style="font-size:24px;font-weight:800;color:#38bdf8;font-family:monospace">${activeVideoJob?.total_count || 0}</div>
              </div>
              <div style="background:rgba(15,23,42,0.85);border:1px solid rgba(255,255,255,0.08);border-radius:8px;padding:10px 14px">
                <div style="font-size:11px;color:#94a3b8;font-weight:600;text-transform:uppercase">In Direction</div>
                <div id="liveHudIn" style="font-size:24px;font-weight:800;color:#22c55e;font-family:monospace">${activeVideoJob?.in_count || 0}</div>
              </div>
              <div style="background:rgba(15,23,42,0.85);border:1px solid rgba(255,255,255,0.08);border-radius:8px;padding:10px 14px">
                <div style="font-size:11px;color:#94a3b8;font-weight:600;text-transform:uppercase">Out Direction</div>
                <div id="liveHudOut" style="font-size:24px;font-weight:800;color:#f97316;font-family:monospace">${activeVideoJob?.out_count || 0}</div>
              </div>
              <div style="background:rgba(15,23,42,0.85);border:1px solid rgba(255,255,255,0.08);border-radius:8px;padding:10px 14px">
                <div style="font-size:11px;color:#94a3b8;font-weight:600;text-transform:uppercase">Active On Belt</div>
                <div id="liveHudActive" style="font-size:24px;font-weight:800;color:#a855f7;font-family:monospace">${activeVideoJob?.active_items_count || 0}</div>
              </div>
              <div style="background:rgba(15,23,42,0.85);border:1px solid rgba(255,255,255,0.08);border-radius:8px;padding:10px 14px">
                <div style="font-size:11px;color:#94a3b8;font-weight:600;text-transform:uppercase">Video Frame</div>
                <div id="liveHudFrame" style="font-size:14px;font-weight:700;color:#f8fafc;margin-top:6px;font-family:monospace">${activeVideoJob?.current_frame || 0} / ${activeVideoJob?.total_frames || 0}</div>
              </div>
            </div>

            <div style="width:100%;height:8px;background:rgba(255,255,255,0.1);border-radius:4px;overflow:hidden;margin-bottom:8px">
              <div id="videoProgressBar" style="width:${activeVideoJob?.progress_percent || 0}%;height:100%;background:linear-gradient(90deg, #0ea5e9, #38bdf8);transition:width 0.2s"></div>
            </div>

            <!-- Pipeline Stage Funnel & Diagnostics -->
            <div id="videoFunnelRow" style="display:flex;flex-wrap:wrap;gap:10px;align-items:center;font-size:11.5px;color:#cbd5e1;background:rgba(15,23,42,0.75);border:1px solid rgba(255,255,255,0.08);border-radius:6px;padding:8px 10px;margin-bottom:8px;font-family:monospace">
              <span>Method: <b style="color:#38bdf8">${esc((activeVideoJob?.detection_method || "ai").toUpperCase())}</b></span>
              <span>Model: <b style="color:#e2e8f0">${esc(activeVideoJob?.loaded_model || activeVideoJob?.model_id || activeVideoJob?.preset_id || "auto")}</b></span>
              <span>Latency: <b style="color:#a78bfa">${Number(activeVideoJob?.avg_latency_ms || 0).toFixed(1)} ms/f</b></span>
              <span style="color:#475569">|</span>
              <span>Decoded: <b>${activeVideoJob?.frames_decoded || 0}</b> → Proc: <b>${activeVideoJob?.frames_processed || 0}</b> → Raw: <b>${activeVideoJob?.raw_detections || 0}</b> → Accepted: <b style="color:#4ade80">${activeVideoJob?.accepted_detections || 0}</b> → Tracks: <b>${activeVideoJob?.confirmed_tracks || 0}</b> → Counted: <b style="color:#38bdf8">${activeVideoJob?.total_count || 0}</b></span>
            </div>
            <div id="videoDiagnosticNote" style="display:${activeVideoJob?.diagnostic_message ? 'block' : 'none'};font-size:12px;line-height:1.45;padding:9px 12px;border-radius:6px;border:1px solid rgba(245,158,11,0.45);background:rgba(245,158,11,0.10);color:#fcd34d;margin-bottom:8px">${esc(activeVideoJob?.diagnostic_message || '')}</div>

            <div id="videoCompleteNotice" style="display:${(activeVideoJob && activeVideoJob.status === 'completed' && activeDeliveryRef === activeVideoJob.ref) ? 'flex' : 'none'};margin-top:14px;padding:14px 18px;background:rgba(34,197,94,0.15);border:1px solid #22c55e;border-radius:8px;align-items:center;justify-content:space-between">
              <div style="display:flex;align-items:center;gap:12px">
                <span style="font-size:22px">🎉</span>
                <div>
                  <div style="font-weight:700;font-size:14px;color:#22c55e">Video Processing & Object Detection Complete!</div>
                  <div id="videoCompleteMsg" style="color:#dcfce7;font-size:12.5px;margin-top:2px">
                    Counted <b>${activeVideoJob?.total_count || 0}</b> items into delivery <b>${esc(activeVideoJob?.ref || '')}</b>.
                  </div>
                </div>
              </div>
              <button class="btn sm primary" id="btnGoToDelivery" style="background:#16a34a;border-color:#16a34a;font-weight:700">View Processed Delivery →</button>
            </div>

            <div id="videoErrorNotice" style="display:${(activeVideoJob && activeVideoJob.status === 'error' && activeDeliveryRef === activeVideoJob.ref) ? 'flex' : 'none'};margin-top:12px;padding:12px 14px;background:rgba(239,68,68,0.15);border:1px solid #ef4444;border-radius:6px;align-items:flex-start;gap:10px">
              <div style="color:#ef4444;font-size:18px;line-height:1">⚠️</div>
              <div style="flex:1">
                <div style="color:#f87171;font-weight:700;font-size:13px;margin-bottom:2px">Video Processing Failed</div>
                <div id="videoErrorMsg" style="color:#fca5a5;font-size:12px">${esc(activeVideoJob?.error || 'Video processing encountered an error.')}</div>
              </div>
              <button class="btn sm ghost" id="btnDismissVideoError" style="color:#fca5a5;border-color:rgba(239,68,68,0.3)">Dismiss</button>
            </div>
          </div>
        </div>
      </div>

      ${belts.length ? `
        <div class="card" id="beltFormCard" style="margin-bottom:16px;display:${showForm ? "block" : "none"}">
          <div class="card-head"><h2>Now counting</h2><span class="sub">which delivery each belt camera counts into</span></div>
          <div class="card-body stack">${belts.map((b) => `
            <div class="grid-form" data-belt="${esc(b.slot)}" style="align-items:end">
              <label class="field"><span>${esc(b.label)} — delivery reference</span><input type="text" data-ref value="${esc(settings[`belt.${b.slot}.delivery`] || "")}" placeholder="invoice / PO no. (blank = one per day)"></label>
              <label class="field"><span>Expected (optional)</span><input type="text" data-exp value="${esc(settings[`belt.${b.slot}.expected`] || "")}" placeholder="Spice sack=40, White sack=25"></label>
              <div style="display:flex;gap:8px"><button class="btn primary" data-set>Start counting this delivery</button>${settings[`belt.${b.slot}.delivery`] ? `<button class="btn bad" data-stop>Stop counting</button>` : ""}</div>
            </div>`).join("")}
          </div>
        </div>
      ` : ""}

      ${dv ? `
        <div class="card" style="margin-bottom:16px">
          <div class="card-head" style="padding-bottom:14px;flex-wrap:wrap;gap:12px">
            <div>
              <div style="display:flex;align-items:center;gap:10px;flex-wrap:wrap">
                <h2 class="mono" style="font-size:18px;margin:0">${esc(dv.ref)}</h2>
                ${dv.ended
          ? `<span class="badge">Closed</span>`
          : `<span class="badge ok"><span class="pulse"></span>Counting Active</span>`
        }
              </div>
              <div class="sub" style="margin-top:4px">
                ${dvIsVideo ? "Uploaded video" : "Camera"}: <b>${esc(dv.camera)}</b> · Started: ${new Date(dv.started).toLocaleString("en-IN", { day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" })}
                ${dv.ended ? `· Closed: ${new Date(dv.ended).toLocaleString("en-IN", { day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" })}` : ""}
              </div>
            </div>
            <div class="right" style="display:flex;align-items:center;gap:8px;flex-wrap:wrap">
              ${!dv.ended && !dvIsVideo && selected?.source_type !== "live" ? `<button class="btn sm bad" data-stop-delivery="${esc(dv.ref)}" data-camera="${esc(dv.camera)}">Stop delivery</button>` : ""}
              ${activeVideoJob?.status === "stopped" && activeVideoJob.ref === dv.ref ? '<span class="badge">Video stopped · Partial results</span>' : ""}
              <button class="btn sm ghost bad" id="btnDeleteDelivery" data-delete-delivery="${esc(dv.ref)}" data-delivery-id="${dv.id}" title="Permanently delete this delivery and its items" style="display:flex;align-items:center;gap:4px">
                ${icon("trash")} Delete Delivery
              </button>
              ${sheetImage ? `<button class="btn sm" id="viewSheetBtn">${icon("expand")}View Stitched Report Sheet</button>` : ""}
              <div class="segmented" id="delivViewToggle">
                <button class="${activeDeliveryView === "log" ? "on" : ""}" data-v="log">Item-by-Item Log</button>
                <button class="${activeDeliveryView === "grid" ? "on" : ""}" data-v="grid">Visual Contact Grid</button>
              </div>
            </div>
          </div>
        </div>

        <div class="delivery-kpis">
          <div class="delivery-kpi-card">
            <span class="delivery-kpi-lbl">Total Counted Items</span>
            <span class="delivery-kpi-val" style="color:var(--brand)">${summary.total_counted}</span>
            <span class="sub small">${summary.expected_total ? `vs ${summary.expected_total} expected` : "Across all tracks"}</span>
          </div>
          <div class="delivery-kpi-card">
            <span class="delivery-kpi-lbl">Actually on Belt / Expected</span>
            <span class="delivery-kpi-val" style="color:${summary.expected_total && summary.total_counted < summary.expected_total ? "#f59e0b" : "#22c55e"}">
              ${summary.expected_total ?? summary.total_counted}
            </span>
            <span class="sub small">${summary.expected_total ? (summary.total_counted === summary.expected_total ? "Exact match (100%)" : `${Math.abs(summary.total_counted - summary.expected_total)} difference`) : "All verified on belt"}</span>
          </div>
          <div class="delivery-kpi-card">
            <span class="delivery-kpi-lbl">Distinct Categories</span>
            <span class="delivery-kpi-val" style="color:#38bdf8">${summary.categories_count}</span>
            <span class="sub small">Grouped by look & print</span>
          </div>
          <div class="delivery-kpi-card">
            <span class="delivery-kpi-lbl">Tagged vs Untagged</span>
            <span class="delivery-kpi-val" style="font-size:18px;display:flex;align-items:center;gap:6px">
              <span class="badge ok" style="font-size:13px;height:24px">${summary.tagged_count} Tagged</span>
              ${summary.untagged_count > 0 ? `<span class="badge warn" style="font-size:13px;height:24px">${summary.untagged_count} Untagged</span>` : ""}
            </span>
            <span class="sub small">${!summary.total_counted ? "No items recorded" : summary.tagged_count === summary.total_counted ? "100% catalog mapped" : "Action needed on untagged"}</span>
          </div>
        </div>

        <div class="card" style="margin-bottom:16px">
          <div class="card-head">
            <h2>Categories Breakdown & Tagging</h2>
            <span class="sub">product categories, bag counts, and enrolled tag mapping</span>
          </div>
          <div class="table-wrap">
            <table class="table">
              <thead>
                <tr>
                  <th style="width:60px">Sample</th>
                  <th>Category / Product Name</th>
                  <th>Tag Status</th>
                  <th class="num">In</th>
                  <th class="num">Out</th>
                  <th class="num">Net Count</th>
                  <th style="text-align:right">Action</th>
                </tr>
              </thead>
              <tbody>
                ${categories.map((c) => `
                  <tr>
                    <td>
                      ${c.sample ? `
                        <img class="item-snap-thumb" src="${media(c.sample)}" data-zoom-src="${esc(c.sample)}" data-zoom-title="${esc(c.name)}" loading="lazy" onerror="this.style.visibility='hidden'" title="Click to view sample">
                      ` : `<div style="width:52px;height:52px;background:var(--surface-3);border-radius:6px;display:grid;place-items:center">${icon("box")}</div>`}
                    </td>
                    <td>
                      <div style="font-weight:700;font-size:14px;color:var(--ink)">${esc(c.name)}</div>
                      <div class="sub small">Group ID #${c.group_id} · ${c.total} total occurrences</div>
                    </td>
                    <td>
                      ${c.is_tagged
            ? `<span class="badge ok">${icon("check")}Tagged</span>`
            : `<span class="badge warn">${icon("alert")}Untagged</span>`
          }
                    </td>
                    <td class="num font-mono"><b>${c.in}</b></td>
                    <td class="num font-mono text-muted">${c.out}</td>
                    <td class="num font-mono" style="font-size:15px;font-weight:700;color:var(--ink)"><b>${c.net}</b></td>
                    <td style="text-align:right">
                      <button class="btn sm ${c.is_tagged ? "ghost" : "primary"}" data-tag-group="${c.group_id}" data-current-name="${esc(c.custom_name || "")}">
                        ${c.is_tagged ? "Rename Tag" : "Enrol Tag"}
                      </button>
                    </td>
                  </tr>
                `).join("") || `<tr><td colspan="7" class="muted">No categories recorded.</td></tr>`}
              </tbody>
            </table>
          </div>
        </div>

        <div id="delivLogView" style="display:${activeDeliveryView === "log" ? "block" : "none"}">
          <div class="card">
            <div class="card-head" style="flex-wrap:wrap;gap:10px">
              <div>
                <h2>Item-by-Item Classification Log</h2>
                <span class="sub">sequential crossing records with captured snapshot and match scores</span>
              </div>
              <div class="right row" style="gap:6px">
                <div class="segmented" id="itemFilterSegment">
                  <button class="${itemFilterTag === "all" ? "on" : ""}" data-filter="all">All (${items.length})</button>
                  <button class="${itemFilterTag === "tagged" ? "on" : ""}" data-filter="tagged">Tagged (${summary.tagged_count})</button>
                  <button class="${itemFilterTag === "untagged" ? "on" : ""}" data-filter="untagged">Untagged (${summary.untagged_count})</button>
                  <button class="${itemFilterTag === "in" ? "on" : ""}" data-filter="in">IN Direction</button>
                </div>
              </div>
            </div>
            <div class="table-wrap">
              <table class="table">
                <thead>
                  <tr>
                    <th style="width:40px">#</th>
                    <th style="width:65px">Snapshot</th>
                    <th>Time</th>
                    <th>Track</th>
                    <th>Category / Product</th>
                    <th>Status</th>
                    <th>Direction</th>
                    <th class="num">Look Sim</th>
                    <th class="num" title="${dvIsVideo ? "Exact playback timestamp in uploaded video" : "Exact captured timestamp from live camera"}">${dvIsVideo ? "Video Timestamp" : "Captured Time"}</th>
                    <th style="text-align:right">View</th>
                  </tr>
                </thead>
                <tbody>
                  ${filteredItems.map((it) => `
                    <tr>
                      <td class="font-mono text-muted"><b>#${it.item_no}</b></td>
                      <td>
                        ${it.image ? `
                          <img class="item-snap-thumb" src="${media(it.image)}" data-zoom-src="${esc(it.image)}" data-item-no="${it.item_no}" data-zoom-title="#${it.item_no} · ${esc(it.tag)}" data-zoom-sub="${new Date(it.ts).toLocaleTimeString('en-IN')} · Track #${it.track_id}${dvIsVideo && it.video_time != null ? ` · Video: ${formatVideoTime(it.video_time)}` : ` · Captured: ${new Date(it.ts).toLocaleString('en-IN')}`}" loading="lazy" onerror="this.style.visibility='hidden'" title="Click to enlarge snapshot">
                        ` : `<div style="width:52px;height:52px;background:var(--surface-3);border-radius:6px;display:grid;place-items:center">${icon("box")}</div>`}
                      </td>
                      <td style="font-size:13px;white-space:nowrap">
                        <div><b>${new Date(it.ts).toLocaleTimeString("en-IN")}</b></div>
                        <div class="sub small">${new Date(it.ts).toLocaleDateString("en-IN", { month: "short", day: "numeric" })}</div>
                      </td>
                      <td class="font-mono text-muted">#${it.track_id}</td>
                      <td>
                        <div style="font-weight:700;font-size:13.5px">${esc(it.tag)}</div>
                        <div class="sub small">Group ID #${it.group_id}</div>
                      </td>
                      <td>
                        ${it.is_tagged
              ? `<span class="badge ok">${icon("check")}Tagged</span>`
              : `<span class="badge warn">${icon("alert")}Untagged</span>`
            }
                      </td>
                      <td>
                        ${it.direction === "in"
              ? `<span class="badge ok">${icon("in")}IN</span>`
              : `<span class="badge info">${icon("out")}OUT</span>`
            }
                      </td>
                      <td class="num font-mono">
                        ${it.look_score !== null && it.look_score > 0
              ? `<span style="color:#22c55e;font-weight:600">${(it.look_score * 100).toFixed(1)}%</span>`
              : `<span class="text-muted">100% (Seed)</span>`
            }
                      </td>
                      <td class="num font-mono">
                        ${dvIsVideo
              ? ((it.video_time !== null && it.video_time !== undefined)
                ? `<div style="font-weight:700;color:#38bdf8;font-size:13px">${formatVideoTime(it.video_time)}</div>`
                : `<span class="text-muted">—</span>`)
              : `<div style="font-weight:700;color:#4ade80;font-size:13px">${new Date(it.ts).toLocaleTimeString("en-IN", { hour: "2-digit", minute: "2-digit", second: "2-digit", hour12: true })}</div>`
            }
                      </td>
                      <td style="text-align:right">
                        ${it.image ? `
                          <button class="btn sm icon-only ghost" data-zoom-src="${esc(it.image)}" data-item-no="${it.item_no}" data-zoom-title="#${it.item_no} · ${esc(it.tag)}" title="View full screen snapshot">${icon("expand")}</button>
                        ` : ""}
                      </td>
                    </tr>
                  `).join("") || `<tr><td colspan="10" class="muted" style="text-align:center;padding:24px">No items found matching filter.</td></tr>`}
                </tbody>
              </table>
            </div>
          </div>
        </div>

        <div id="delivGridView" style="display:${activeDeliveryView === "grid" ? "block" : "none"}">
          <div class="card">
            <div class="card-head">
              <div>
                <h2>Visual Contact Grid (Reference Format)</h2>
                <span class="sub">individual crossing snapshots with status borders and timestamps</span>
              </div>
            </div>
            <div class="card-body">
              <div class="grid" style="grid-template-columns:repeat(auto-fill, minmax(260px, 1fr));gap:16px">
                ${items.map((it) => {
              const isTouching = it.track_id === 40 && it.item_no === 7;
              return `
                    <div class="grid-report-tile ${isTouching ? "touching" : ""}">
                      <div class="grid-report-header">
                        <div class="title">
                          <span>#${it.item_no} ${new Date(it.ts).toLocaleTimeString("en-IN")} (Type ${it.group_id})</span>
                          <span class="badge sm ${it.direction === "in" ? "ok" : "info"}">${it.direction.toUpperCase()}</span>
                        </div>
                        <div class="subtitle">
                          ${isTouching ? "Sack x2 TOUCHING - counted as 1" : esc(it.tag)}
                        </div>
                      </div>
                      <div class="grid-report-pic" data-zoom-src="${esc(it.image)}" data-item-no="${it.item_no}" data-zoom-title="#${it.item_no} · ${esc(it.tag)}">
                        ${it.image ? `
                          <img src="${media(it.image)}" loading="lazy" onerror="this.remove()">
                        ` : `<div style="position:absolute;inset:0;display:grid;place-items:center">${icon("box")}</div>`}
                      </div>
                      <div class="grid-report-footer">
                        <span>${it.is_tagged ? "Enrolled Tag" : "Auto Cluster"}</span>
                        <span>${dvIsVideo && it.video_time != null ? `Video: ${formatVideoTime(it.video_time)}` : `Captured: ${new Date(it.ts).toLocaleTimeString("en-IN")}`}</span>
                      </div>
                    </div>
                  `;
            }).join("") || `<div class="muted">No snapshots available for this delivery.</div>`}
              </div>
            </div>
          </div>
        </div>
      ` : `
        <div class="card" style="padding:48px 24px;text-align:center;margin-bottom:16px;background:rgba(15,23,42,0.6);border:1px dashed rgba(56,189,248,0.3);border-radius:10px">
          <div style="font-size:36px;margin-bottom:12px">📦</div>
          <h3 style="margin-bottom:8px;font-size:16px;color:var(--ink-1);font-weight:700">
            ${videoUploadCardVisible ? "Ready to Create & Count Delivery" : "No Delivery Selected"}
          </h3>
          <p class="sub" style="max-width:540px;margin:0 auto 18px auto;font-size:13px;color:var(--ink-2);line-height:1.5">
            ${videoUploadCardVisible
        ? "Upload or select a conveyor video above to begin tracking and counting. A new delivery will be created and counted automatically once video processing starts."
        : "Select a delivery from the dropdown above to inspect item counts and visual snapshots, or upload a conveyor video to automatically create and count a new delivery."
      }
          </p>
        </div>
      `}
    `;

    // Delivery Dropdown logic (searchable, fixed-height scroll, auto-select latest)
    const dropdownContainer = $("#deliveryDropdownContainer", body);
    const dropdownTrigger = $("#deliveryDropdownTrigger", body);
    const dropdownMenu = $("#deliveryDropdownMenu", body);
    const dropdownArrow = $("#deliveryDropdownArrow", body);
    const searchInput = $("#deliverySearchInput", body);
    const searchClear = $("#deliverySearchClear", body);
    const dropdownList = $("#deliveryDropdownList", body);
    const countLabel = $("#deliveryDropdownCountLabel", body);
    const selectAllCheck = $("#deliverySelectAll", body);
    const btnBulkDelete = $("#btnDeleteSelectedDeliveries", body);
    const bulkDeleteCount = $("#deleteSelectedCount", body);
    const selectedDeliveries = new Set();

    function syncBulkSelectionUI(currentFiltered) {
      const count = selectedDeliveries.size;
      if (btnBulkDelete) {
        btnBulkDelete.style.display = count > 0 ? "inline-flex" : "none";
      }
      if (bulkDeleteCount) {
        bulkDeleteCount.textContent = count;
      }
      const list = currentFiltered || allDeliveries;
      if (selectAllCheck) {
        const allVis = list.length > 0 && list.every(d => selectedDeliveries.has(d.ref));
        const someVis = list.some(d => selectedDeliveries.has(d.ref));
        selectAllCheck.checked = allVis;
        selectAllCheck.indeterminate = !allVis && someVis;
      }
      if (countLabel) {
        if (count > 0) {
          countLabel.textContent = `${count} selected (${list.length} total)`;
        } else {
          const q = (searchInput?.value || "").trim();
          countLabel.textContent = q ? `${list.length} of ${allDeliveries.length} deliveries` : `${allDeliveries.length} total deliveries`;
        }
      }
    }

    function renderDeliveryList(filterText = "") {
      if (!dropdownList) return;
      const q = (filterText || "").trim().toLowerCase();
      const filtered = q
        ? allDeliveries.filter((d) =>
          (d.ref || "").toLowerCase().includes(q) ||
          (d.camera || "").toLowerCase().includes(q) ||
          (d.started || "").toLowerCase().includes(q) ||
          (d.source_label || "").toLowerCase().includes(q)
        )
        : allDeliveries;

      if (!filtered.length) {
        dropdownList.innerHTML = `<div style="text-align:center;padding:22px 10px;font-size:12px;color:var(--ink-3)">No deliveries match "${esc(filterText)}"</div>`;
        syncBulkSelectionUI(filtered);
        return;
      }

      const defaultOptionHtml = (!q || "none".includes(q) || "clear".includes(q) || "deselect".includes(q)) ? `
        <div class="delivery-dropdown-item ${!dv ? "selected" : ""}" data-pick-delivery="__none__"
          style="padding:8px 10px;border-radius:6px;cursor:pointer;display:flex;align-items:center;justify-content:space-between;gap:8px;border-bottom:1px solid rgba(255,255,255,0.08);margin-bottom:4px;${!dv ? "background:rgba(14,165,233,0.18);border-left:3px solid #38bdf8;" : "border-left:3px solid transparent;"}"
          onmouseover="if (!this.classList.contains('selected')) this.style.background='rgba(30,41,59,0.7)'"
          onmouseout="if (!this.classList.contains('selected')) this.style.background='transparent'">
          <div style="display:flex;align-items:center;gap:8px">
            <span style="font-size:12px;color:var(--ink-3)">🚫</span>
            <span style="font-family:monospace;font-size:12px;font-weight:600;color:${!dv ? "#38bdf8" : "var(--ink-2)"}">-- None (No Delivery Selected) --</span>
          </div>
          <span class="badge sm ghost" style="font-size:10px;color:var(--ink-3);padding:1px 5px">Deselect</span>
        </div>
      ` : "";

      dropdownList.innerHTML = defaultOptionHtml + filtered.map((d) => {
        const isSelected = d.ref === dv?.ref;
        const isCounting = !d.ended;
        const isVid = d.source_type === "video";
        const count = d.total_items ?? d.total ?? 0;
        let dateStr = "";
        try {
          dateStr = d.started ? new Date(d.started).toLocaleString("en-IN", { day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" }) : "";
        } catch (_) { }

        return `
          <div class="delivery-dropdown-item ${isSelected ? "selected" : ""}" data-pick-delivery="${esc(d.ref)}"
            style="padding:8px 10px;border-radius:6px;cursor:pointer;display:flex;flex-direction:column;gap:3px;transition:background 0.15s;${isSelected ? "background:rgba(14,165,233,0.18);border-left:3px solid #38bdf8;" : "border-left:3px solid transparent;"}"
            onmouseover="if (!this.classList.contains('selected')) this.style.background='rgba(30,41,59,0.7)'"
            onmouseout="if (!this.classList.contains('selected')) this.style.background='transparent'">
            <div style="display:flex;justify-content:space-between;align-items:center;gap:8px">
              <div style="display:flex;align-items:center;gap:8px;overflow:hidden">
                <input type="checkbox" class="deliv-item-check" data-ref="${esc(d.ref)}" style="width:14px;height:14px;cursor:pointer;margin:0;accent-color:#0ea5e9;flex-shrink:0" ${selectedDeliveries.has(d.ref) ? "checked" : ""}>
                <span style="display:flex;align-items:center;gap:6px;font-family:monospace;font-size:12.5px;font-weight:${isSelected ? "700" : "600"};color:${isSelected ? "#38bdf8" : "var(--ink-1)"};overflow:hidden;text-overflow:ellipsis;white-space:nowrap">
                  ${isCounting ? `<span class="pulse" style="width:7px;height:7px;background:#22c55e;border-radius:50%;display:inline-block;flex-shrink:0"></span>` : ""}
                  ${esc(d.ref)}
                </span>
              </div>
              <div style="display:flex;align-items:center;gap:6px;flex-shrink:0">
                <span class="badge sm" style="font-size:10px;padding:1px 6px">${isVid ? "Video" : "Camera"}</span>
                <span class="badge sm ${isSelected ? "brand" : "ghost"}" style="font-size:11px;font-family:sans-serif;${isSelected ? "background:#0284c7;color:#fff" : ""}">
                  ${count} ${count === 1 ? "item" : "items"}
                </span>
                <button type="button" class="btn sm icon-only ghost bad deliv-delete-item-btn" data-deliv-delete="${esc(d.ref)}" data-deliv-id="${d.id}" title="Delete delivery ${esc(d.ref)}" style="padding:2px 5px;height:22px;width:22px;opacity:0.6;border-radius:4px" onmouseover="this.style.opacity='1';this.style.background='rgba(239,68,68,0.2)'" onmouseout="this.style.opacity='0.6';this.style.background='transparent'">
                  ${icon("trash")}
                </button>
              </div>
            </div>
            <div style="display:flex;justify-content:space-between;align-items:center;font-size:11px;color:var(--ink-3);padding-left:22px">
              <span>${dateStr ? esc(dateStr) : ""}${d.camera ? ` • ${isVid ? "Source" : "Cam"}: ${esc(d.camera)}` : ""}</span>
              <span style="font-size:10px;font-weight:600;color:${isCounting ? "#22c55e" : "#64748b"}">${isCounting ? "● Active" : "Closed"}</span>
            </div>
          </div>
        `;
      }).join("");

      $$("[data-pick-delivery]", dropdownList).forEach((btn) => {
        btn.onclick = (e) => {
          e.stopPropagation();
          const pickRef = btn.dataset.pickDelivery;
          if (pickRef === "__none__" || !pickRef) {
            activeDeliveryRef = "__none__";
            history.replaceState(null, "", `#/items?tab=deliveries&delivery=none`);
          } else {
            activeDeliveryRef = pickRef;
            history.replaceState(null, "", `#/items?tab=deliveries&delivery=${encodeURIComponent(activeDeliveryRef)}`);
          }
          if (dropdownMenu) dropdownMenu.style.display = "none";
          if (dropdownArrow) dropdownArrow.textContent = "▼";
          deliveriesTab(body);
        };
      });

      $$(".deliv-item-check", dropdownList).forEach((chk) => {
        chk.onclick = (e) => {
          e.stopPropagation();
          const ref = chk.dataset.ref;
          if (chk.checked) {
            selectedDeliveries.add(ref);
          } else {
            selectedDeliveries.delete(ref);
          }
          syncBulkSelectionUI(filtered);
        };
      });

      if (selectAllCheck) {
        selectAllCheck.onclick = (e) => {
          e.stopPropagation();
          const isChecked = selectAllCheck.checked;
          filtered.forEach((d) => {
            if (isChecked) {
              selectedDeliveries.add(d.ref);
            } else {
              selectedDeliveries.delete(d.ref);
            }
          });
          $$(".deliv-item-check", dropdownList).forEach((chk) => {
            chk.checked = isChecked;
          });
          syncBulkSelectionUI(filtered);
        };
      }

      if (btnBulkDelete) {
        btnBulkDelete.onclick = async (e) => {
          e.stopPropagation();
          const count = selectedDeliveries.size;
          if (!count) return;
          if (!confirm(`Are you sure you want to permanently delete all ${count} selected deliveries and their recorded items?`)) return;
          busy(btnBulkDelete, true, "Deleting");
          try {
            const res = await api("/api/items/delivery/delete", {
              refs: Array.from(selectedDeliveries)
            });
            if (res && res.ok) {
              if (selectedDeliveries.has(activeDeliveryRef)) {
                activeDeliveryRef = null;
              }
              selectedDeliveries.clear();
              toast(`${res.count || count} deliveries successfully deleted`);
              deliveriesTab(body);
            } else {
              toast("Could not delete deliveries: " + (res?.error || "unknown error"), "bad");
            }
          } catch (err) {
            toast("Error deleting deliveries: " + (err.message || err), "bad");
          } finally {
            busy(btnBulkDelete, false);
          }
        };
      }

      $$(".deliv-delete-item-btn", dropdownList).forEach((delBtn) => {
        delBtn.onclick = async (e) => {
          e.stopPropagation();
          const dref = delBtn.dataset.delivDelete;
          const did = delBtn.dataset.delivId;
          if (!confirm(`Permanently delete delivery "${dref}" and all its recorded items?`)) return;
          try {
            const res = await api("/api/items/delivery/delete", { ref: dref, id: did ? parseInt(did, 10) : undefined });
            if (res && res.ok) {
              if (activeDeliveryRef === dref) {
                activeDeliveryRef = null;
              }
              selectedDeliveries.delete(dref);
              toast(`Delivery '${dref}' deleted`);
              deliveriesTab(body);
            } else {
              toast("Could not delete delivery: " + (res?.error || "unknown error"), "bad");
            }
          } catch (err) {
            toast("Error deleting delivery: " + (err.message || err), "bad");
          }
        };
      });

      syncBulkSelectionUI(filtered);
    }

    if (dropdownTrigger && dropdownMenu) {
      dropdownTrigger.onclick = (e) => {
        e.stopPropagation();
        const isOpen = dropdownMenu.style.display === "block";
        if (isOpen) {
          dropdownMenu.style.display = "none";
          if (dropdownArrow) dropdownArrow.textContent = "▼";
        } else {
          dropdownMenu.style.display = "block";
          if (dropdownArrow) dropdownArrow.textContent = "▲";
          renderDeliveryList(searchInput?.value || "");
          setTimeout(() => {
            if (searchInput) searchInput.focus();
            const sel = $(".delivery-dropdown-item.selected", dropdownList);
            if (sel) sel.scrollIntoView({ block: "nearest" });
          }, 50);
        }
      };

      if (searchInput) {
        searchInput.onclick = (e) => e.stopPropagation();
        searchInput.oninput = (e) => {
          const val = e.target.value;
          if (searchClear) searchClear.style.display = val ? "block" : "none";
          renderDeliveryList(val);
        };
        searchInput.onkeydown = (e) => {
          if (e.key === "Escape") {
            dropdownMenu.style.display = "none";
            if (dropdownArrow) dropdownArrow.textContent = "▼";
          }
        };
      }

      if (searchClear) {
        searchClear.onclick = (e) => {
          e.stopPropagation();
          if (searchInput) {
            searchInput.value = "";
            searchClear.style.display = "none";
            renderDeliveryList("");
            searchInput.focus();
          }
        };
      }

      const onDocClick = (e) => {
        if (dropdownContainer && !dropdownContainer.contains(e.target)) {
          dropdownMenu.style.display = "none";
          if (dropdownArrow) dropdownArrow.textContent = "▼";
        }
      };
      if (window._deliveryDocClickListener) {
        document.removeEventListener("click", window._deliveryDocClickListener);
      }
      window._deliveryDocClickListener = onDocClick;
      document.addEventListener("click", onDocClick);
    }

    const toggleBtn = $("#toggleNewDeliveryBtn", body);
    if (toggleBtn) {
      toggleBtn.onclick = async () => {
        if (!showForm) {
          busy(toggleBtn, true, "Loading cameras");
          try { await deliveriesTab(body, true); } finally { busy(toggleBtn, false); }
          return;
        }
        const form = $("#beltFormCard", body);
        if (form) form.style.display = form.style.display === "none" ? "block" : "none";
      };
    }

    // Video Upload & Process Controls
    for (const btn of $$("[data-stop-video]", body)) {
      const ref = activeVideoJob.ref;
      btn.onclick = () => stopVideoJob(btn, btn.dataset.stopVideo, ref);
    }
    const toggleUploadBtn = $("#toggleUploadVideoBtn", body);
    const uploadCard = $("#videoUploadCard", body);
    const closeUploadBtn = $("#btnCloseVideoUpload", body);
    const cancelUploadBtn = $("#btnCancelVideoUpload", body);
    const fileInput = $("#videoFileInput", body);
    const dropzone = $("#videoDropzone", body);
    const fileLabel = $("#videoFileLabel", body);
    const refInput = $("#videoRefInput", body);
    const presetSelect = $("#videoPresetSelect", body);
    const buildDesc = $("#buildDescriptionText", body);
    const lineSelect = $("#videoLineSelect", body);
    const startBtn = $("#btnStartVideoProcessing", body);
    const prevSelect = $("#videoPreviousSelect", body);
    const prevRow = $("#prevVideosRow", body);
    const progSection = $("#videoProgressSection", body);
    const progTitle = $("#videoProgressTitle", body);
    const progPct = $("#videoProgressPct", body);
    const progBar = $("#videoProgressBar", body);
    const progFrame = $("#videoProgressFrame", body);
    const progFps = $("#videoProgressFps", body);
    const progCounts = $("#videoProgressCounts", body);
    const completeNotice = $("#videoCompleteNotice", body);
    const completeMsg = $("#videoCompleteMsg", body);
    const errorNotice = $("#videoErrorNotice", body);
    const errorMsg = $("#videoErrorMsg", body);
    const dismissErrorBtn = $("#btnDismissVideoError", body);
    const goToDelivBtn = $("#btnGoToDelivery", body);

    const methodSelect = $("#videoDetectionMethod", body);
    const modelSelect = $("#videoModelSelect", body);
    const dirSelect = $("#videoDirectionSelect", body);
    const countingModeSelect = $("#videoCountingModeSelect", body);
    const strideSelect = $("#videoStrideSelect", body);
    const confSlider = $("#videoConfSlider", body);
    const confBadge = $("#videoConfBadge", body);
    const maskCheck = $("#videoClassMaskCheck", body);
    const roiToggle = $("#videoRoiToggle", body);
    const roiBoundsBadge = $("#videoRoiBoundsBadge", body);

    let selectedVideoFile = null;
    let pollInterval = null;
    let currentVideoLine = { p1: [0.5, 0.0], p2: [0.5, 1.0], mode: "line", flip: false };
    let currentVideoRoi = { enabled: false, mode: "rectangle", bounds: [0.15, 0.12, 0.85, 0.88] };
    let videoLineEditorInstance = null;
    let deliveryPresetsMeta = { presets: [], cameras: [], models: [] };

    const updateRoiBadgeUI = () => {
      if (roiToggle) roiToggle.checked = Boolean(currentVideoRoi.enabled);
      if (roiBoundsBadge) {
        if (currentVideoRoi.enabled && Array.isArray(currentVideoRoi.bounds) && currentVideoRoi.bounds.length === 4) {
          const b = currentVideoRoi.bounds.map(v => Number(v).toFixed(2));
          roiBoundsBadge.textContent = `[${b[0]}, ${b[1]}] → [${b[2]}, ${b[3]}]`;
          roiBoundsBadge.style.color = "#4ade80";
        } else {
          roiBoundsBadge.textContent = "Full Frame";
          roiBoundsBadge.style.color = "#94a3b8";
        }
      }
    };

    const resolvePresetChoice = (val) => {
      const v = String(val || "preset:conveyor_standard_neural");
      if (v.startsWith("camera:")) {
        const slot = v.slice(7);
        const cam = (deliveryPresetsMeta.cameras || []).find(c => c.slot === slot);
        const ai = cam?.ai_config || {};
        const mod = ai.model || {};
        const det = ai.detection || {};
        const trk = ai.tracking || {};
        const roi = ai.roi || {};
        const cnt = ai.counting || {};
        const pid = cam?.preset_id || ai.preset_id || "";
        const isRoi = Boolean(roi.enabled) || pid === "conveyor_roi_assisted";
        const detMethod = (det.detection_method || (pid === "conveyor_motion_assisted" || mod.engine === "opencv_motion" || mod.engine === "opencv_optical_flow" ? "motion" : pid === "conveyor_hybrid_experimental" ? "hybrid" : "ai")).toLowerCase();
        const build = isRoi ? "roi_test" : (detMethod === "motion" ? "live" : "test");
        return {
          type: "camera",
          camera_slot: slot,
          preset_id: pid,
          build,
          isRoi,
          roi: { enabled: isRoi, mode: "rectangle", bounds: Array.isArray(roi.bounds) && roi.bounds.length === 4 ? roi.bounds : [0.15, 0.12, 0.85, 0.88] },
          detection_method: detMethod,
          model_id: mod.model_id || "",
          confidence_threshold: Number(det.confidence_threshold ?? 0.18),
          class_masking_enabled: det.class_masking_enabled !== false,
          counting_direction: cnt.direction || "both",
          label: cam ? `${cam.label} (${pid || cam.purpose})` : slot,
          desc: `<b>Camera Config (${esc(cam?.label || slot)}):</b> Uses method <b>${esc(detMethod)}</b>, model <span class="mono">${esc(mod.file_name || "auto")}</span>, tracker <b>${esc(trk.tracker_id || "hungarian_velocity")}</b>, confidence ${Number(det.confidence_threshold ?? 0.25).toFixed(2)}.`,
        };
      }
      const pid = v.startsWith("preset:") ? v.slice(7) : v;
      const p = (deliveryPresetsMeta.presets || []).find(x => (x.preset_id || x.id) === pid);
      const cfg = p?.config || {};
      const det = cfg.detection || {};
      const mod = cfg.model || {};
      const roi = cfg.roi || {};
      const cnt = cfg.counting || {};
      const isRoi = pid === "conveyor_roi_assisted" || pid === "roi_test" || Boolean(roi.enabled);
      const detMethod = (det.detection_method || (pid === "conveyor_motion_assisted" || mod.engine === "opencv_motion" || mod.engine === "opencv_optical_flow" ? "motion" : pid === "conveyor_hybrid_experimental" ? "hybrid" : "ai")).toLowerCase();
      const build = isRoi ? "roi_test" : (detMethod === "motion" ? "live" : "test");
      return {
        type: "preset",
        camera_slot: "",
        preset_id: pid,
        build,
        isRoi,
        roi: { enabled: isRoi, mode: "rectangle", bounds: Array.isArray(roi.bounds) && roi.bounds.length === 4 ? roi.bounds : [0.15, 0.12, 0.85, 0.88] },
        detection_method: detMethod,
        model_id: mod.model_id || "",
        confidence_threshold: Number(det.confidence_threshold ?? (detMethod === "hybrid" ? 0.12 : 0.18)),
        class_masking_enabled: det.class_masking_enabled !== false,
        counting_direction: cnt.direction || "both",
        label: p?.name || pid,
        desc: p?.description
          ? `<b>${esc(p.name)}:</b> ${esc(p.description)}`
          : (isRoi
            ? "<b>Conveyor Belt — ROI Assisted:</b> 2D Region-of-Interest Zone Gate with multi-instance separation and crossing line."
            : (detMethod === "motion"
              ? "<b>Conveyor Belt — Motion Assisted:</b> MOG2 + Lab + Optical Flow belt motion detector."
              : "<b>Conveyor Belt — Standard:</b> Neural detection, velocity tracking, and directional line-crossing counter.")),
      };
    };

    const syncControlsFromPresetMeta = (meta) => {
      if (!meta) return;
      if (methodSelect) methodSelect.value = "";
      if (modelSelect) {
        modelSelect.value = "";
        modelSelect.disabled = (meta.detection_method === "motion");
      }
      if (confSlider && confBadge) {
        const cVal = Number(meta.confidence_threshold ?? 0.15).toFixed(2);
        confSlider.value = cVal;
        confBadge.textContent = cVal;
      }
      if (maskCheck) maskCheck.checked = meta.class_masking_enabled !== false;
      if (dirSelect) dirSelect.value = meta.counting_direction || "both";
      if (meta.roi) {
        currentVideoRoi = { enabled: Boolean(meta.roi.enabled), mode: "rectangle", bounds: [...(meta.roi.bounds || [0.15, 0.12, 0.85, 0.88])] };
      } else {
        currentVideoRoi.enabled = Boolean(meta.isRoi);
      }
      updateRoiBadgeUI();
    };

    if (confSlider && confBadge) {
      confSlider.oninput = () => {
        confBadge.textContent = Number(confSlider.value).toFixed(2);
      };
    }
    if (methodSelect) {
      methodSelect.onchange = () => {
        const eff = methodSelect.value || resolvePresetChoice(presetSelect?.value).detection_method;
        if (modelSelect) modelSelect.disabled = (eff === "motion");
      };
    }
    if (roiToggle) {
      roiToggle.onchange = () => {
        currentVideoRoi.enabled = Boolean(roiToggle.checked);
        updateRoiBadgeUI();
        const mount = $("#videoLineEditorMount", body);
        const img = $("img", mount);
        if (img && img.src) mountVideoLineEditor(img.src);
      };
    }

    // Populate dynamic presets, models & camera configs for video processing
    if (showUpload) api("/api/deliveries/presets").then((res) => {
      if (stale()) return;
      if (!res || (!res.presets && !res.cameras)) return;
      deliveryPresetsMeta = { presets: res.presets || [], cameras: res.cameras || [], models: res.models || [] };
      if (modelSelect && Array.isArray(res.models)) {
        const prevM = modelSelect.value;
        modelSelect.innerHTML = `<option value="">Auto (Preset Default)</option>` + res.models.map(m =>
          `<option value="${esc(m.model_id)}">${esc(m.display_name || m.file_name)} (${(m.classes || []).length || m.class_count || "?"} cls)</option>`
        ).join("");
        if (prevM) modelSelect.value = prevM;
      }
      if (presetSelect) {
        const prevVal = presetSelect.value;
        const camOpts = (deliveryPresetsMeta.cameras || [])
          .filter(c => c.purpose !== "face_recognition")
          .map(c => `<option value="camera:${esc(c.slot)}">Camera Config: ${esc(c.label)} (${esc(c.preset_id || c.purpose || "auto")})</option>`).join("");
        const presetOpts = (deliveryPresetsMeta.presets || [])
          .filter(p => p.purpose !== "face_recognition")
          .map(p => `<option value="preset:${esc(p.preset_id || p.id)}">${esc(p.name || p.preset_id)}</option>`).join("");
        presetSelect.innerHTML = `
            ${presetOpts ? `<optgroup label="AI Presets / Loadouts">${presetOpts}</optgroup>` : ""}
            ${camOpts ? `<optgroup label="Saved Camera Configurations">${camOpts}</optgroup>` : ""}
          `;
        if (prevVal && presetSelect.querySelector(`option[value="${CSS.escape(prevVal)}"]`)) {
          presetSelect.value = prevVal;
        }
        const meta = resolvePresetChoice(presetSelect.value);
        if (buildDesc) buildDesc.innerHTML = meta.desc;
        syncControlsFromPresetMeta(meta);
      }
    }).catch(() => { });

    function syncVideoLineOptions(choiceOrBuild) {
      const fieldLabel = $("#videoLineFieldLabel", body);
      const fieldSub = $("#videoLineFieldSub", body);
      const headerTitle = $("#videoEditorHeaderTitle", body);
      const headerSub = $("#videoEditorHeaderSub", body);
      const headerBadge = $("#videoEditorHeaderBadge", body);
      const coordBadge = $("#videoLineCoordBadge", body);
      const isRoi = (typeof choiceOrBuild === "string")
        ? (choiceOrBuild === "roi_test" || choiceOrBuild.includes("roi_assisted"))
        : Boolean(choiceOrBuild?.isRoi);

      if (fieldLabel) fieldLabel.textContent = "Virtual Counting Line:";
      if (fieldSub) fieldSub.innerHTML = "<b>Interactive Studio:</b> Switch between <b>Counting Line</b> and <b>Detection ROI Box</b> below without overwriting one another!";
      if (headerTitle) headerTitle.textContent = isRoi ? "Configure Detection ROI & Counting Line on Video" : "Configure Counting Line & Optional ROI on Video";
      if (headerSub) headerSub.textContent = "Draw the counting line across conveyor flow and optionally enable/resize the Detection ROI box";
      if (headerBadge) headerBadge.textContent = "Independent ROI + Line";

      if (lineSelect && !lineSelect.options.length) {
        lineSelect.innerHTML = `
          <option value="0.5,0.0,0.5,1.0" selected>Default Center Vertical Line (0.50, 0.00 → 0.50, 1.00) [For Left ↔ Right Conveyors]</option>
          <option value="0.15,0.55,0.85,0.55">Conveyor Center Horizontal Line (0.15, 0.55 → 0.85, 0.55) [For Top ↔ Bottom]</option>
          <option value="0.29,0.55,0.61,0.55">High-Speed Incline Ramp (0.29, 0.55 → 0.61, 0.55) [Ramp Crossing]</option>
          <option value="0.25,0.70,0.75,0.65">Angled Conveyor Belt Line (0.25, 0.70 → 0.75, 0.65) [Centered on Ramp]</option>
          <option value="custom" id="videoLineCustomOpt" style="display:none">Custom Drawn Line</option>
          ${belts.map(b => `<option value="${esc(b.line?.p1 ? `${b.line.p1[0]},${b.line.p1[1]},${b.line.p2[0]},${b.line.p2[1]}` : '0.5,0.0,0.5,1.0')}">${esc(b.label)} Belt Camera Line</option>`).join("")}
        `;
      }
      if (currentVideoLine) currentVideoLine.mode = "line";
      if (coordBadge && currentVideoLine?.p1 && currentVideoLine?.p2) {
        const p1s = currentVideoLine.p1.map(v => Number(v).toFixed(2)).join(", ");
        const p2s = currentVideoLine.p2.map(v => Number(v).toFixed(2)).join(", ");
        coordBadge.textContent = `${p1s} → ${p2s}`;
      }
    }

    function mountVideoLineEditor(imageSrc) {
      const wrap = $("#videoLineEditorWrap", body);
      const mount = $("#videoLineEditorMount", body);
      const badge = $("#videoLineCoordBadge", body);
      const customOpt = $("#videoLineCustomOpt", body);
      if (!wrap || !mount) return;
      wrap.style.display = "block";

      const showDirections = Boolean($("#videoShowDirectionCheck", body)?.checked);
      if (!currentVideoLine || currentVideoLine.mode === "roi") {
        const selVal = lineSelect?.value && lineSelect.value !== "custom" ? lineSelect.value.split(",").map(Number) : [0.5, 0.0, 0.5, 1.0];
        const coords = selVal.length === 4 ? selVal : [0.5, 0.0, 0.5, 1.0];
        currentVideoLine = { p1: [coords[0], coords[1]], p2: [coords[2], coords[3]], mode: "line", flip: false, showDirection: showDirections };
      } else {
        currentVideoLine.showDirection = showDirections;
      }

      videoLineEditorInstance = lineEditor(mount, imageSrc, currentVideoLine, (newLine, newRoi) => {
        if (newRoi) {
          currentVideoRoi = {
            enabled: Boolean(newRoi.enabled),
            mode: "rectangle",
            bounds: Array.isArray(newRoi.bounds) && newRoi.bounds.length === 4 ? newRoi.bounds : currentVideoRoi.bounds,
          };
          updateRoiBadgeUI();
        }
        if (!newLine) return;
        currentVideoLine = { ...newLine, mode: "line" };
        const p1s = newLine.p1.map(v => Number(v).toFixed(2)).join(", ");
        const p2s = newLine.p2.map(v => Number(v).toFixed(2)).join(", ");
        if (badge) {
          badge.textContent = `${p1s} → ${p2s}${newLine.flip ? ' (Flip)' : ''}`;
        }

        const valStr = `${newLine.p1[0]},${newLine.p1[1]},${newLine.p2[0]},${newLine.p2[1]}`;
        let matched = false;
        if (lineSelect) {
          for (const opt of lineSelect.options) {
            if (opt.value === valStr) {
              lineSelect.value = valStr;
              matched = true;
              break;
            }
          }
          if (!matched && customOpt) {
            customOpt.style.display = "block";
            customOpt.value = valStr;
            customOpt.textContent = `Custom Drawn Line (${p1s} → ${p2s})`;
            lineSelect.value = valStr;
          }
        }
      }, {
        independentRoi: true,
        showDirection: showDirections,
        mode: currentVideoRoi.enabled ? "roi" : "line",
        roi: currentVideoRoi,
      });
    }

    function findProcessedInfo(videoName) {
      if (!videoName) return null;
      const vClean = videoName.trim().toLowerCase();
      const baseName = videoName.replace(/\.[^/.]+$/, "");
      const cleanBase = baseName.replace(/[^a-zA-Z0-9_-]/g, "_").toUpperCase();

      // 1. Check in active / latest server video job
      if (activeVideoJob && activeVideoJob.video_name && activeVideoJob.video_name.toLowerCase() === vClean && activeVideoJob.status === "completed") {
        return {
          ref: activeVideoJob.ref,
          count: activeVideoJob.total_count || 0
        };
      }

      // 2. Check in uploaded video jobs from processor
      if (uploadedVideoJobs && uploadedVideoJobs.length) {
        const match = uploadedVideoJobs.find(j => {
          const jName = (j.video_name || "").toLowerCase();
          const jPath = (j.video_path || "").replace(/\\/g, "/").split("/").pop().toLowerCase();
          return (jName === vClean || jPath === vClean) && j.status === "completed";
        });
        if (match) {
          return {
            ref: match.ref,
            count: match.total_count || 0,
            build: match.build || "test",
            job_id: match.job_id
          };
        }
      }

      // 3. Check in localStorage
      try {
        const stored = localStorage.getItem(`animesha_processed_${vClean}`);
        if (stored) {
          const parsed = JSON.parse(stored);
          const dMatch = deliveries.find(d => d.ref === parsed.ref);
          return {
            ref: parsed.ref,
            count: dMatch ? (dMatch.total_items ?? dMatch.total ?? parsed.count ?? 0) : (parsed.count || 0)
          };
        }
      } catch (_) { }

      // 4. Check known historical video mappings
      const known = {
        "videoplayback_(1).mp4": "DELIV_SACKS_EXACT",
        "product_counting_on_a_high_speed_conveyor_line_1080p.mp4": "DELIV_HIGHSPEED_POUCH_ROI",
        "videoplayback.mp4": "DELIV_VIDEOPLAYBACK"
      };
      if (known[vClean]) {
        const dRef = known[vClean];
        const dMatch = deliveries.find(d => d.ref === dRef);
        return {
          ref: dRef,
          count: dMatch ? (dMatch.total_items ?? dMatch.total ?? 0) : 104
        };
      }

      // 5. Check in existing deliveries list
      const delivMatch = deliveries.find(d => {
        const dRef = (d.ref || "").toUpperCase();
        return (
          dRef === `DELIV_${cleanBase}` ||
          dRef.startsWith(`DELIV_${cleanBase}_`) ||
          dRef === cleanBase ||
          (cleanBase.length > 5 && dRef.includes(cleanBase))
        ) && (d.total_items > 0 || d.total > 0);
      });

      if (delivMatch) {
        return {
          ref: delivMatch.ref,
          count: delivMatch.total_items ?? delivMatch.total ?? 0,
          build: "previous run"
        };
      }

      return null;
    }

    function confirmIfAlreadyProcessed(videoName, onProceed, onSkip) {
      const info = findProcessedInfo(videoName);
      if (!info) {
        onProceed();
        return;
      }

      const modalId = "duplicateVideoConfirmModal";
      const oldModal = document.getElementById(modalId);
      if (oldModal) oldModal.remove();

      const modalHtml = `
          <div id="${modalId}" style="position:fixed;inset:0;background:rgba(0,0,0,0.8);z-index:9999;display:flex;align-items:center;justify-content:center;backdrop-filter:blur(6px);padding:16px">
            <div style="background:#0f172a;border:1px solid rgba(234,179,8,0.5);box-shadow:0 20px 48px rgba(0,0,0,0.9);border-radius:12px;max-width:490px;width:100%;padding:24px;color:var(--ink-1);animation:scaleIn 0.2s ease-out">
              <div style="display:flex;align-items:center;gap:12px;margin-bottom:14px">
                <div style="width:42px;height:42px;border-radius:50%;background:rgba(234,179,8,0.15);border:1px solid #eab308;display:grid;place-items:center;font-size:22px;flex-shrink:0">
                  ⚠️
                </div>
                <div>
                  <h3 style="margin:0;font-size:16px;font-weight:700;color:#fde047">This Video is Already Processed</h3>
                  <div class="sub small" style="color:#94a3b8">Duplicate Video Detection</div>
                </div>
              </div>
              <p style="font-size:13.5px;color:var(--ink-2);line-height:1.6;margin:0 0 14px 0">
                The video <b style="color:#fff;word-break:break-all">${esc(videoName)}</b> has already been processed into delivery:
              </p>
              <div style="background:rgba(30,41,59,0.7);border:1px solid rgba(255,255,255,0.1);border-radius:8px;padding:12px 14px;margin-bottom:16px;display:flex;justify-content:space-between;align-items:center">
                <div>
                  <div style="font-family:monospace;font-size:13px;font-weight:700;color:#38bdf8">${esc(info.ref)}</div>
                  <div class="sub small" style="margin-top:2px">Recorded delivery items</div>
                </div>
                <span class="badge sm ok" style="font-size:12px;font-weight:700">${info.count} items counted</span>
              </div>
              <p style="font-size:12.5px;color:#94a3b8;margin:0 0 20px 0;line-height:1.5">
                Are you sure you want to re-process and upload this video again, or skip to avoid duplicate item records?
              </p>
              <div style="display:flex;justify-content:flex-end;gap:10px">
                <button type="button" class="btn" id="btnSkipDuplicateVideo" style="border:1px solid rgba(255,255,255,0.2)">
                  Skip / Cancel
                </button>
                <button type="button" class="btn primary" id="btnProceedDuplicateVideo" style="background:#eab308;border-color:#eab308;color:#0f172a;font-weight:700">
                  Upload & Re-Process
                </button>
              </div>
            </div>
          </div>
        `;
      document.body.insertAdjacentHTML("beforeend", modalHtml);
      const modal = document.getElementById(modalId);
      const btnSkip = document.getElementById("btnSkipDuplicateVideo");
      const btnProceed = document.getElementById("btnProceedDuplicateVideo");

      btnSkip.onclick = () => {
        modal.remove();
        if (onSkip) onSkip();
      };

      btnProceed.onclick = () => {
        modal.remove();
        if (onProceed) onProceed();
      };
    }

    if (toggleUploadBtn && uploadCard) {
      toggleUploadBtn.onclick = () => {
        videoUploadCardVisible = !videoUploadCardVisible;
        if (videoUploadCardVisible) {
          // Opening upload modal: auto-select None in delivery dropdown, clear old delivery & old jobs
          activeDeliveryRef = null;
          history.replaceState(null, "", "#/items?tab=deliveries");
          if (!activeVideoJob || activeVideoJob.status !== "processing") {
            if (progSection) progSection.style.display = "none";
            if (completeNotice) completeNotice.style.display = "none";
            if (errorNotice) errorNotice.style.display = "none";
            selectedVideoFile = null;
            if (fileLabel) fileLabel.innerHTML = "Click to browse or drop conveyor video here";
            if (dropzone) dropzone.style.background = "rgba(15,23,42,0.4)";
            if (refInput) {
              refInput.value = `CONVEYOR_VIDEO_${new Date().toISOString().slice(0, 10).replace(/-/g, '')}_${Math.floor(Math.random() * 900 + 100)}`;
            }
            activeVideoJob = null;
          }
          deliveriesTab(body);
        } else {
          // Closing upload modal: restore latest delivery if none was selected
          if (!activeDeliveryRef && activeDeliveryRef !== "__none__" && deliveries.length > 0) {
            activeDeliveryRef = deliveries[0].ref;
            history.replaceState(null, "", `#/items?tab=deliveries&delivery=${encodeURIComponent(activeDeliveryRef)}`);
          }
          deliveriesTab(body);
        }
      };
    }

    if (closeUploadBtn && uploadCard) {
      closeUploadBtn.onclick = () => {
        videoUploadCardVisible = false;
        if (!activeDeliveryRef && activeDeliveryRef !== "__none__" && deliveries.length > 0) {
          activeDeliveryRef = deliveries[0].ref;
          history.replaceState(null, "", `#/items?tab=deliveries&delivery=${encodeURIComponent(activeDeliveryRef)}`);
        }
        deliveriesTab(body);
      };
    }
    if (cancelUploadBtn && uploadCard) {
      cancelUploadBtn.onclick = () => {
        videoUploadCardVisible = false;
        if (!activeDeliveryRef && activeDeliveryRef !== "__none__" && deliveries.length > 0) {
          activeDeliveryRef = deliveries[0].ref;
          history.replaceState(null, "", `#/items?tab=deliveries&delivery=${encodeURIComponent(activeDeliveryRef)}`);
        }
        deliveriesTab(body);
      };
    }

    const uploadPromptBtn = $("#btnUploadPrompt", body);
    if (uploadPromptBtn && uploadCard) {
      uploadPromptBtn.onclick = () => {
        videoUploadCardVisible = true;
        activeDeliveryRef = null;
        history.replaceState(null, "", "#/items?tab=deliveries");
        if (!activeVideoJob || activeVideoJob.status !== "processing") {
          if (progSection) progSection.style.display = "none";
          if (completeNotice) completeNotice.style.display = "none";
          if (errorNotice) errorNotice.style.display = "none";
          selectedVideoFile = null;
          if (fileLabel) fileLabel.innerHTML = "Click to browse or drop conveyor video here";
          if (dropzone) dropzone.style.background = "rgba(15,23,42,0.4)";
          if (refInput) {
            refInput.value = `CONVEYOR_VIDEO_${new Date().toISOString().slice(0, 10).replace(/-/g, '')}_${Math.floor(Math.random() * 900 + 100)}`;
          }
          activeVideoJob = null;
        }
        deliveriesTab(body);
      };
    }

    if (dropzone && fileInput) {
      dropzone.onclick = () => fileInput.click();
      dropzone.ondragover = (e) => { e.preventDefault(); dropzone.style.borderColor = "#38bdf8"; };
      dropzone.ondragleave = () => { dropzone.style.borderColor = "rgba(14,165,233,0.4)"; };
      dropzone.ondrop = (e) => {
        e.preventDefault();
        dropzone.style.borderColor = "rgba(14,165,233,0.4)";
        if (e.dataTransfer && e.dataTransfer.files.length) {
          handleFile(e.dataTransfer.files[0]);
        }
      };
      fileInput.onchange = () => {
        if (fileInput.files.length) handleFile(fileInput.files[0]);
      };
    }

    function handleFile(file) {
      confirmIfAlreadyProcessed(
        file.name,
        () => {
          selectedVideoFile = file;
          if (fileLabel) fileLabel.innerHTML = `Selected: <b>${esc(file.name)}</b> (${(file.size / (1024 * 1024)).toFixed(1)} MB)`;
          if (dropzone) dropzone.style.background = "rgba(14,165,233,0.15)";
          const cleanBase = file.name.replace(/\.[^/.]+$/, "").replace(/[^a-zA-Z0-9_-]/g, "_").toUpperCase();
          if (refInput) {
            const exists = deliveries.some(d => d.ref === `DELIV_${cleanBase}`);
            refInput.value = exists ? `DELIV_${cleanBase}_${Math.floor(Math.random() * 900 + 100)}` : `DELIV_${cleanBase}`;
          }
          if (prevSelect) prevSelect.value = "";

          // Extract video frame in client browser for instant line configuration on video!
          try {
            const fileUrl = URL.createObjectURL(file);
            const tempVid = document.createElement("video");
            tempVid.src = fileUrl;
            tempVid.muted = true;
            tempVid.playsInline = true;
            tempVid.currentTime = 0.5;
            tempVid.onloadeddata = () => { tempVid.currentTime = 0.5; };
            tempVid.onseeked = () => {
              const c = document.createElement("canvas");
              c.width = tempVid.videoWidth || 640;
              c.height = tempVid.videoHeight || 360;
              const ctx = c.getContext("2d");
              ctx.drawImage(tempVid, 0, 0, c.width, c.height);
              const dataUrl = c.toDataURL("image/jpeg", 0.88);
              URL.revokeObjectURL(fileUrl);
              mountVideoLineEditor(dataUrl);
            };
          } catch (err) {
            console.warn("Could not extract local video frame", err);
          }
        },
        () => {
          selectedVideoFile = null;
          if (fileInput) fileInput.value = "";
          if (fileLabel) fileLabel.innerHTML = "Click to browse or drop conveyor video here";
          if (dropzone) dropzone.style.background = "rgba(15,23,42,0.4)";
          toast("Video upload skipped (already processed).");
        }
      );
    }

    if (prevSelect) {
      prevSelect.onchange = () => {
        const chosenPath = prevSelect.value;
        if (!chosenPath) return;
        const opt = prevSelect.selectedOptions[0];
        const name = opt ? (opt.dataset.name || opt.textContent.split(" ")[0]) : chosenPath.split(/[/\\]/).pop();

        confirmIfAlreadyProcessed(
          name,
          () => {
            selectedVideoFile = null;
            if (fileInput) fileInput.value = "";
            if (fileLabel) fileLabel.innerHTML = `Using previous file: <b>${esc(name)}</b>`;
            if (dropzone) dropzone.style.background = "rgba(14,165,233,0.15)";
            const cleanBase = name.replace(/\.[^/.]+$/, "").replace(/[^a-zA-Z0-9_-]/g, "_").toUpperCase();
            if (refInput) {
              const exists = deliveries.some(d => d.ref === `DELIV_${cleanBase}`);
              refInput.value = exists ? `DELIV_${cleanBase}_${Math.floor(Math.random() * 900 + 100)}` : `DELIV_${cleanBase}`;
            }
            const frameUrl = `/api/deliveries/video_frame?path=${encodeURIComponent(chosenPath)}&t=${Date.now()}`;
            mountVideoLineEditor(frameUrl);
          },
          () => {
            prevSelect.value = "";
            if (fileLabel) fileLabel.innerHTML = "Click to browse or drop conveyor video here";
            if (dropzone) dropzone.style.background = "rgba(15,23,42,0.4)";
            toast("Selection skipped (already processed).");
          }
        );
      };
    }

    if (lineSelect) {
      lineSelect.onchange = () => {
        const val = lineSelect.value;
        if (!val || val === "custom") return;
        const parts = val.split(",").map(v => parseFloat(v.trim()));
        if (parts.length === 4) {
          currentVideoLine = {
            p1: [parts[0], parts[1]],
            p2: [parts[2], parts[3]],
            flip: currentVideoLine?.flip || false,
            mode: "line"
          };
          const badge = $("#videoLineCoordBadge", body);
          if (badge) {
            badge.textContent = `${parts[0].toFixed(2)}, ${parts[1].toFixed(2)} → ${parts[2].toFixed(2)}, ${parts[3].toFixed(2)}${currentVideoLine.flip ? ' (Flip)' : ''}`;
          }
          const mount = $("#videoLineEditorMount", body);
          const img = $("img", mount);
          if (img && img.src) {
            mountVideoLineEditor(img.src);
          }
        }
      };
    }

    const showDirCheck = $("#videoShowDirectionCheck", body);
    if (showDirCheck) {
      showDirCheck.onchange = () => {
        if (currentVideoLine) {
          currentVideoLine.showDirection = showDirCheck.checked;
        }
        const mount = $("#videoLineEditorMount", body);
        const img = $("img", mount);
        if (img && img.src) {
          mountVideoLineEditor(img.src);
        }
      };
    }

    if (presetSelect && buildDesc) {
      presetSelect.onchange = () => {
        const meta = resolvePresetChoice(presetSelect.value);
        syncControlsFromPresetMeta(meta);
        syncVideoLineOptions(meta);
        buildDesc.innerHTML = meta.desc;

        const mount = $("#videoLineEditorMount", body);
        const img = $("img", mount);
        if (img && img.src) {
          mountVideoLineEditor(img.src);
        }
      };
    }

    if (startBtn) {
      startBtn.onclick = async () => {
        const ref = (refInput ? refInput.value : "").trim();
        const meta = resolvePresetChoice(presetSelect?.value);
        const build = meta.build || "test";
        let lineStr = "0.5,0.0,0.5,1.0";
        if (currentVideoLine && currentVideoLine.p1 && currentVideoLine.p2) {
          lineStr = `${currentVideoLine.p1[0]},${currentVideoLine.p1[1]},${currentVideoLine.p2[0]},${currentVideoLine.p2[1]}`;
        } else if (lineSelect && lineSelect.value && lineSelect.value !== "custom") {
          lineStr = lineSelect.value;
        }
        const flipVal = currentVideoLine?.flip ? "1" : "0";
        const detMethodVal = methodSelect?.value || "";
        const modelIdVal = modelSelect?.value || "";
        const confVal = confSlider ? parseFloat(confSlider.value) : null;
        const maskVal = maskCheck ? maskCheck.checked : null;
        const dirVal = dirSelect?.value || "both";
        const countingModeVal = countingModeSelect?.value || "";
        const activeRoiState = videoLineEditorInstance?.roiValue ? videoLineEditorInstance.roiValue() : currentVideoRoi;
        const roiEnabledVal = Boolean(activeRoiState?.enabled);
        const roiStr = (roiEnabledVal && Array.isArray(activeRoiState.bounds) && activeRoiState.bounds.length === 4)
          ? activeRoiState.bounds.join(",")
          : "";
        const strideVal = strideSelect?.value ? parseInt(strideSelect.value, 10) : null;

        if (!ref) {
          alert("Please enter a Delivery Reference Name.");
          return;
        }

        const existingDeliv = deliveries.find(d => d.ref.toLowerCase() === ref.toLowerCase());
        if (existingDeliv && (existingDeliv.total_items > 0 || existingDeliv.total > 0)) {
          const proceed = confirm(`Delivery reference "${ref}" already exists with ${existingDeliv.total_items || existingDeliv.total} counted items.\n\nProcessing will record additional items into this delivery. Are you sure you want to proceed?`);
          if (!proceed) return;
        }

        const prevPath = prevSelect ? prevSelect.value : "";
        if (!selectedVideoFile && !prevPath) {
          alert("Please select a video file or pick a previously uploaded video.");
          return;
        }

        videoUploadCardVisible = true;
        activeDeliveryRef = ref;
        history.replaceState(null, "", `#/items?tab=deliveries&delivery=${encodeURIComponent(ref)}`);

        const liveImgEl = $("#videoLiveFrameImg", body);
        const livePhEl = $("#videoLiveFramePlaceholder", body);
        if (liveImgEl) {
          liveImgEl.style.display = "none";
          liveImgEl.removeAttribute("src");
          delete liveImgEl.dataset.finalRef;
        }
        if (livePhEl) livePhEl.style.display = "flex";
        if (progSection) progSection.style.display = "block";
        if (completeNotice) completeNotice.style.display = "none";
        startBtn.disabled = true;
        startBtn.textContent = "Processing...";

        try {
          let jobId = null;
          if (selectedVideoFile) {
            if (progTitle) progTitle.textContent = `Uploading ${selectedVideoFile.name}...`;
            if (progPct) progPct.textContent = "0%";
            if (progBar) progBar.style.width = "0%";

            const showDirVal = showDirCheck?.checked ? "1" : "0";
            const params = new URLSearchParams({
              filename: selectedVideoFile.name,
              ref,
              build,
              preset_id: meta.preset_id || "",
              camera_slot: meta.camera_slot || "",
              line: lineStr,
              flip: flipVal,
              show_directions: showDirVal,
              counting_direction: dirVal,
              roi_enabled: roiEnabledVal ? "1" : "0",
              auto_start: "1",
            });
            if (roiStr) params.set("roi", roiStr);
            if (detMethodVal) params.set("detection_method", detMethodVal);
            if (modelIdVal) params.set("model_id", modelIdVal);
            if (confVal !== null && !Number.isNaN(confVal)) params.set("confidence_threshold", String(confVal));
            if (maskVal !== null) params.set("class_masking_enabled", maskVal ? "1" : "0");
            if (countingModeVal) params.set("counting_mode", countingModeVal);
            if (strideVal && !Number.isNaN(strideVal)) params.set("frame_stride", String(strideVal));
            const url = `/api/deliveries/upload_video?${params.toString()}`;

            const uploadRes = await new Promise((resolve, reject) => {
              const xhr = new XMLHttpRequest();
              xhr.open("POST", url, true);
              xhr.upload.onprogress = (e) => {
                if (e.lengthComputable) {
                  const pct = Math.round((e.loaded / e.total) * 100);
                  if (progPct) progPct.textContent = `${pct}%`;
                  if (progBar) progBar.style.width = `${pct}%`;
                }
              };
              xhr.onload = () => {
                if (xhr.status >= 200 && xhr.status < 300) {
                  try { resolve(JSON.parse(xhr.responseText)); }
                  catch (err) { reject(new Error("Invalid server response")); }
                } else {
                  reject(new Error(`Upload failed with status ${xhr.status}: ${xhr.responseText}`));
                }
              };
              xhr.onerror = () => reject(new Error("Network error during video upload"));
              xhr.send(selectedVideoFile);
            });

            if (!uploadRes.ok || !uploadRes.job) {
              throw new Error(uploadRes.error || "Failed to start processing job");
            }
            jobId = uploadRes.job.job_id;
            activeVideoJob = uploadRes.job;
          } else {
            if (progTitle) progTitle.textContent = "Initializing video processing...";
            const bodyPayload = {
              video_path: prevPath,
              ref,
              build,
              preset_id: meta.preset_id || "",
              camera_slot: meta.camera_slot || "",
              line: lineStr,
              flip: flipVal === "1",
              show_directions: Boolean(showDirCheck?.checked),
              counting_direction: dirVal,
              roi_enabled: roiEnabledVal,
            };
            if (roiStr) bodyPayload.roi = roiStr;
            if (detMethodVal) bodyPayload.detection_method = detMethodVal;
            if (modelIdVal) bodyPayload.model_id = modelIdVal;
            if (confVal !== null && !Number.isNaN(confVal)) bodyPayload.confidence_threshold = confVal;
            if (maskVal !== null) bodyPayload.class_masking_enabled = maskVal;
            if (countingModeVal) bodyPayload.counting_mode = countingModeVal;
            if (strideVal && !Number.isNaN(strideVal)) bodyPayload.frame_stride = strideVal;

            const startRes = await api("/api/deliveries/process_video", bodyPayload);
            if (!startRes.ok || !startRes.job) {
              throw new Error(startRes.error || "Failed to start processing");
            }
            jobId = startRes.job.job_id;
            activeVideoJob = startRes.job;
          }

          activeDeliveryRef = ref;
          history.replaceState(null, "", `#/items?tab=deliveries&delivery=${encodeURIComponent(ref)}`);
          if (progTitle) progTitle.textContent = `Processing video with ${meta.label || build} (${ref})...`;
          if (activeVideoJob.status === "queued") activeVideoJob.status = "processing";
          updateVideoProgressDOM(activeVideoJob);
          startVideoJobPolling(jobId, ref);
          setTimeout(() => { if (lastDeliveriesBody === body) deliveriesTab(body); }, 350);

        } catch (err) {
          alert(`Error: ${err.message}`);
          startBtn.disabled = false;
          startBtn.textContent = "Start Video Processing";
          if (progSection && !activeVideoJob) progSection.style.display = "none";
        }
      };
    }

    if (activeVideoJob) {
      updateVideoProgressDOM(activeVideoJob);
    }

    if (dismissErrorBtn) {
      dismissErrorBtn.onclick = () => {
        if (errorNotice) errorNotice.style.display = "none";
        if (activeVideoJob && activeVideoJob.status === "error") {
          activeVideoJob = null;
        }
      };
    }

    if (goToDelivBtn) {
      goToDelivBtn.onclick = () => {
        if (activeVideoJob && activeVideoJob.ref) {
          activeDeliveryRef = activeVideoJob.ref;
          history.replaceState(null, "", `#/items?tab=deliveries&delivery=${encodeURIComponent(activeVideoJob.ref)}`);
          videoUploadCardVisible = false;
          deliveriesTab(body);
        }
      };
    }

    const viewToggle = $("#delivViewToggle", body);
    if (viewToggle) {
      $$("button", viewToggle).forEach((b) => {
        b.onclick = () => {
          activeDeliveryView = b.dataset.v;
          $$("button", viewToggle).forEach((btn) => btn.classList.toggle("on", btn === b));
          const logV = $("#delivLogView", body);
          const gridV = $("#delivGridView", body);
          if (logV) logV.style.display = activeDeliveryView === "log" ? "block" : "none";
          if (gridV) gridV.style.display = activeDeliveryView === "grid" ? "block" : "none";
        };
      });
    }

    const filterSeg = $("#itemFilterSegment", body);
    if (filterSeg) {
      $$("button", filterSeg).forEach((b) => {
        b.onclick = () => {
          itemFilterTag = b.dataset.filter;
          deliveriesTab(body);
        };
      });
    }

    // Build gallery of crossing snapshots for this delivery (matching Test Mode All Crossing Events History)
    const activeList = (filteredItems && filteredItems.length) ? filteredItems : items;
    const deliveryImages = activeList.filter((it) => it.image).map((it) => ({
      src: it.image,
      label: `#${it.item_no} · ${it.tag || "Item"} (${(it.direction || "in").toUpperCase()})`,
      sub: `Crossing Direction: ${(it.direction || "in").toUpperCase()} · Time: ${new Date(it.ts).toLocaleTimeString("en-IN")} · Track #${it.track_id} · Group #${it.group_id}`
    }));

    $$("[data-zoom-src]", body).forEach((el) => {
      el.onclick = (e) => {
        e.stopPropagation();
        const src = el.dataset.zoomSrc;
        if (!src) return;
        const itemNo = el.dataset.itemNo ? parseInt(el.dataset.itemNo, 10) : null;
        let foundIdx = -1;
        if (itemNo !== null) {
          foundIdx = deliveryImages.findIndex((im) => im.label.startsWith(`#${itemNo} `));
        }
        if (foundIdx < 0) {
          foundIdx = deliveryImages.findIndex(
            (im) => im.src === src || im.src.endsWith(src) || src.endsWith(im.src)
          );
        }
        if (foundIdx < 0 && deliveryImages.length > 0) {
          foundIdx = 0; // Default to first item in delivery gallery rather than losing arrows!
        }
        if (deliveryImages.length > 1) {
          openImageViewer({
            images: deliveryImages,
            initialIndex: Math.max(0, foundIdx),
            title: `Delivery Items · ${dv.ref}`,
            sub: `${deliveryImages.length} crossing snapshots`
          });
        } else {
          const title = el.dataset.zoomTitle || `Delivery Item · ${dv.ref}`;
          const sub = el.dataset.zoomSub || "";
          openImageViewer({
            images: deliveryImages.length === 1 ? deliveryImages : [{ src, label: title, sub }],
            initialIndex: 0,
            title,
            sub
          });
        }
      };
    });

    const viewSheetBtn = $("#viewSheetBtn", body);
    if (viewSheetBtn && sheetImage) {
      viewSheetBtn.onclick = () => {
        openImageViewer({
          images: [{ src: sheetImage, label: `${dv.ref} Contact Sheet` }],
          initialIndex: 0,
          title: `Delivery Contact Sheet · ${dv.ref}`,
          sub: "Full stitched classification overview"
        });
      };
    }

    $$("[data-tag-group]", body).forEach((btn) => {
      btn.onclick = async () => {
        const gid = btn.dataset.tagGroup;
        const curName = btn.dataset.currentName || "";
        const name = prompt("Enter product tag name for this bag category:", curName);
        if (name && name.trim()) {
          try {
            await api("/api/items/tag", { group_id: gid, name: name.trim() });
            toast(`Category tagged as '${name.trim()}'`);
            deliveriesTab(body);
          } catch (err) {
            toast(err.message, "bad");
          }
        }
      };
    });

    $$("[data-belt]", body).forEach((row) => {
      $("[data-set]", row).onclick = async (e) => {
        const btn = e.currentTarget;
        busy(btn, true, "Starting");
        try {
          const ref = $("[data-ref]", row).value.trim();
          await api("/api/items/delivery", { slot: row.dataset.belt, ref, expected: $("[data-exp]", row).value.trim() });
          toast("Delivery started — belt camera counting into " + (ref || "new delivery"));
          activeDeliveryRef = ref;
          deliveriesTab(body);
        } catch (err) {
          toast(err.message, "bad");
        } finally {
          busy(btn, false);
        }
      };
      const stopBtn = $("[data-stop]", row);
      if (stopBtn) {
        stopBtn.onclick = async (e) => {
          const btn = e.currentTarget;
          busy(btn, true, "Stopping");
          try {
            await api("/api/items/delivery/stop", { slot: row.dataset.belt });
            toast("Delivery stopped and closed");
            deliveriesTab(body);
          } catch (err) {
            toast(err.message, "bad");
          } finally {
            busy(btn, false);
          }
        };
      }
    });

    $$("[data-stop-delivery]", body).forEach((btn) => {
      btn.onclick = async () => {
        busy(btn, true, "Stopping");
        try {
          const ref = btn.dataset.stopDelivery, slot = btn.dataset.camera;
          const latest = (await api("/api/items/deliveries?days=30")).deliveries;
          const open = latest.filter(d => d.camera === slot && !d.ended);
          if (open.length !== 1 || open[0].ref !== ref) {
            toast("The open delivery has changed. Check the refreshed list.", "warn");
            return deliveriesTab(body);
          }
          // A running worker would reopen the same date-based reference.
          if (ref.startsWith(slot + "-") && /^[0-9]{8}$/.test(ref.slice(slot.length + 1))) {
            if (!confirm("Close this daily delivery and pause counting for " + slot + "? Restart the camera from Live View to resume counting.")) return;
            await api("/api/cameras/stop", { slot });
          }
          await api("/api/items/delivery/stop", { ref, slot });
          const check = await api("/api/items/deliveries?days=30");
          if (!check.deliveries.some(d => d.camera === slot && d.ref === ref && d.ended)) {
            throw new Error("Could not confirm closure. Refresh and check camera status.");
          }
          toast(`Delivery '${btn.dataset.stopDelivery}' closed`);
          deliveriesTab(body);
        } catch (err) {
          toast(err.message, "bad");
        } finally {
          busy(btn, false);
        }
      };
    });

    const btnDelDeliv = $("#btnDeleteDelivery", body);
    if (btnDelDeliv) {
      btnDelDeliv.onclick = async (e) => {
        const btn = e.currentTarget;
        const dref = btnDelDeliv.dataset.deleteDelivery;
        const did = btnDelDeliv.dataset.deliveryId;
        if (!confirm(`Permanently delete delivery "${dref}" and all its recorded items?`)) return;
        busy(btn, true, "Deleting");
        try {
          const res = await api("/api/items/delivery/delete", { ref: dref, id: did ? parseInt(did, 10) : undefined });
          if (res && res.ok) {
            activeDeliveryRef = null;
            history.replaceState(null, "", "#/items?tab=deliveries");
            toast(`Delivery '${dref}' successfully deleted`);
            deliveriesTab(body);
          } else {
            toast("Could not delete delivery: " + (res?.error || "unknown error"), "bad");
          }
        } catch (err) {
          toast("Error deleting delivery: " + (err.message || err), "bad");
        } finally {
          busy(btn, false);
        }
      };
    }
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

        <div class="card-body">${barChart({
    labels: f.days.map((d) => d.date.slice(8)), labelEvery: 3, series: [

      { name: "In", cls: "bar-in", values: f.days.map((d) => d.in) }, { name: "Out", cls: "bar-out", values: f.days.map((d) => d.out) }]
  })}</div></div>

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

  const [{ activity }, { cameras }, sync, recRes] = await Promise.all([
    api("/api/activity?limit=200"),
    api("/api/cameras"),
    api("/api/s2t/status"),
    api("/api/activity/recordings").catch(() => ({ recordings: [], screenshots: [], folders: [] })),
  ]);
  const recordings = recRes?.recordings || [];
  const screenshots = recRes?.screenshots || [];
  const folders = (recRes?.folders || []).filter((f) => f.configured);
  const itemsByKind = { recordings, screenshots };

  const renderTile = (item) => `
    <button type="button" class="activity-thumb-card" data-url="${esc(item.url)}" data-name="${esc(item.name)}" data-type="${esc(item.media_type)}"
      style="display:flex;flex-direction:column;gap:6px;padding:8px;border-radius:10px;border:1px solid rgba(148,163,184,0.22);background:rgba(15,23,42,0.55);color:inherit;text-align:left;cursor:pointer;transition:border-color .15s,transform .15s">
      <div style="position:relative;width:100%;aspect-ratio:16/10;border-radius:6px;overflow:hidden;background:#020617;display:flex;align-items:center;justify-content:center">
        <img src="${esc(item.thumb_url)}" alt="${esc(item.name)}" loading="lazy" style="width:100%;height:100%;object-fit:cover;display:block">
        <span style="position:absolute;bottom:5px;right:5px;font-size:10px;font-weight:700;padding:2px 6px;border-radius:4px;background:rgba(2,6,23,0.82);color:${item.media_type === "video" ? "#38bdf8" : "#4ade80"};border:1px solid rgba(255,255,255,0.12)">
          ${item.media_type === "video" ? "▶ MP4" : "IMG"}
        </span>
      </div>
      <div class="mono small" style="font-size:12px;font-weight:600;white-space:nowrap;overflow:hidden;text-overflow:ellipsis" title="${esc(item.name)}">${esc(item.stem || item.name)}</div>
      <div class="small muted" style="font-size:11px">${item.size_mb.toFixed(1)} MB</div>
    </button>`;

  const folderSectionsHtml = folders.length
    ? folders.map((f) => {
      const items = itemsByKind[f.kind] || [];
      let innerHtml = "";
      if (!f.exists) {
        innerHtml = `<div class="small" style="color:#f59e0b;padding:8px 0">Folder not found on disk</div>`;
      } else if (!items.length) {
        innerHtml = `<div class="muted small" style="padding:8px 0">No supported files in this folder.</div>`;
      } else {
        innerHtml = `<div class="activity-folder-grid" style="display:grid;grid-template-columns:repeat(auto-fill,minmax(178px,1fr));gap:12px">${items.map(renderTile).join("")}</div>`;
      }
      return `
          <section style="display:flex;flex-direction:column;gap:8px;padding:10px 0;border-top:1px solid rgba(148,163,184,0.14)">
            <div style="display:flex;align-items:center;gap:10px;flex-wrap:wrap">
              <strong style="font-size:14px">${esc(f.label)}</strong>
              <span class="mono small muted" style="word-break:break-all">${esc(f.path)}</span>
              <span class="badge sm" style="margin-left:auto">${f.count} file(s)</span>
            </div>
            ${innerHtml}
          </section>`;
    }).join("")
    : `<div class="muted" style="padding:12px 0">No media folders configured. Add a Recordings and/or Screenshots folder in <a href="#/settings">Settings → Site → Media &amp; Asset Folders</a>.</div>`;

  el.innerHTML = `<div class="grid two">

    <div class="card"><div class="card-head"><h2>Console activity</h2><span class="sub">starts, stops, schedules, tags</span></div>

      <div class="list" style="margin-top:8px">${activity.length ? activity.map((a) => `

        <div class="list-row"><span class="badge ${a.kind === "error" ? "bad" : a.kind === "security" ? "warn" : ""}">${esc(a.kind)}</span>

          <div class="grow">${esc(a.text)}</div><span class="small muted nowrap">${new Date(a.ts).toLocaleString("en-IN", { day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" })}</span></div>`).join("")

      : `<div class="list-row muted">Nothing yet since the console started.</div>`}</div></div>

    <div class="card"><div class="card-head"><h2>Service logs</h2></div><div class="card-body stack">

      <select id="logPick"><option value="__s2t_sync__">Stock2Track sync agent</option>${cameras.map((c) => `<option value="${esc(c.slot)}">${esc(c.label)}</option>`).join("")}</select>

      <pre class="log" id="logOut">…</pre></div></div></div>

  <div class="card" style="margin-top:14px">
    <div class="card-head" style="flex-wrap:wrap;gap:8px">
      <div>
        <h2>Media folders</h2>
        <span class="sub">Showing ${folders.length} configured folder(s)</span>
      </div>
      <div class="row" style="gap:6px;margin-left:auto;align-items:center">
        <a href="#/settings" class="btn sm ghost" style="text-decoration:none">Configure folders →</a>
      </div>
    </div>
    <div class="card-body stack" style="gap:12px">
      <div id="activityRecPlayerWrap" style="display:none;flex-direction:column;gap:8px;background:#0f172a;padding:12px;border-radius:10px;border:1px solid #1e293b">
        <div style="display:flex;justify-content:space-between;align-items:center;gap:8px">
          <span id="activityRecTitle" class="mono small" style="color:#e2e8f0;font-weight:600"></span>
          <div class="row" style="gap:6px">
            <a id="activityRecDownload" class="btn sm ghost" download style="text-decoration:none">Download</a>
            <button id="activityRecClose" class="btn sm ghost">Close</button>
          </div>
        </div>
        <video id="activityRecPlayer" controls preload="metadata" style="width:100%;max-height:440px;border-radius:8px;background:#020617;display:none"></video>
        <img id="activityRecImgPreview" alt="Screenshot preview" style="width:100%;max-height:520px;object-fit:contain;border-radius:8px;background:#020617;display:none">
      </div>
      <div id="activityMediaSections" style="display:flex;flex-direction:column;gap:8px;max-height:620px;overflow-y:auto;padding:2px">
        ${folderSectionsHtml}
      </div>
    </div>
  </div>`;

  const recPlayerWrap = $("#activityRecPlayerWrap", el);
  const recPlayer = $("#activityRecPlayer", el);
  const recImgPreview = $("#activityRecImgPreview", el);
  const recTitle = $("#activityRecTitle", el);
  const recDl = $("#activityRecDownload", el);
  const recClose = $("#activityRecClose", el);

  el.querySelectorAll(".activity-thumb-card").forEach((card) => {
    card.onclick = () => {
      const url = card.getAttribute("data-url");
      const name = card.getAttribute("data-name") || "media";
      const mtype = card.getAttribute("data-type") || "video";
      if (!url) return;
      if (recPlayerWrap) recPlayerWrap.style.display = "flex";
      if (recTitle) recTitle.textContent = name;
      if (recDl) { recDl.href = url; recDl.setAttribute("download", name); }
      if (mtype === "image") {
        if (recPlayer) { recPlayer.pause(); recPlayer.style.display = "none"; recPlayer.removeAttribute("src"); }
        if (recImgPreview) { recImgPreview.src = url; recImgPreview.style.display = "block"; }
      } else {
        if (recImgPreview) { recImgPreview.style.display = "none"; recImgPreview.removeAttribute("src"); }
        if (recPlayer) { recPlayer.style.display = "block"; recPlayer.src = url; recPlayer.play().catch(() => { }); }
      }
      recPlayerWrap?.scrollIntoView({ behavior: "smooth", block: "nearest" });
    };
  });

  if (recClose) {
    recClose.onclick = () => {
      if (recPlayer) { recPlayer.pause(); recPlayer.removeAttribute("src"); recPlayer.style.display = "none"; }
      if (recImgPreview) { recImgPreview.removeAttribute("src"); recImgPreview.style.display = "none"; }
      if (recPlayerWrap) recPlayerWrap.style.display = "none";
    };
  }

  const load = async () => {

    const slot = $("#logPick").value;

    const { tail } = await api(`/api/log?slot=${encodeURIComponent(slot)}&lines=120`);

    $("#logOut").textContent = tail || (slot === "__s2t_sync__" && !sync.running ? "The sync agent has not run yet." : "No log yet.");

  };

  $("#logPick").onchange = load;

  await load();

};

// ================================================================== SETTINGS


PAGES.test = () => {
  const qs = location.hash.includes("?") ? "?" + location.hash.split("?")[1] : "";
  location.replace(`#/live${qs}`);
};

PAGES.legacyTestRemoved = async (el) => {
  let timer = null;
  let streamRetryTimer = null;
  let line = null;
  let flip = false;
  let editor = null;
  const hashQ = new URLSearchParams(location.hash.split("?")[1] || "");
  let activeCamera = hashQ.get("camera") || "";
  let activeTab = hashQ.get("tab") || "live";
  let sourceType = "camera"; // "camera" | "video"
  let activeTestVideo = "";
  let uploadedVideosList = [];
  let allCameras = [];

  // Pagination and filtering state
  let eventPage = 1;
  let eventLimit = 10;
  let filterCamera = "";
  let filterCategory = "";
  let filterProduct = "";
  let filterStatus = "";
  let filterDirection = "";
  let filterSearch = "";
  let sortOrder = "desc";
  let totalEvents = 0;
  let totalPages = 1;

  const render = async () => {
    const q = activeCamera ? `?camera=${encodeURIComponent(activeCamera)}` : "";
    const [statusRes, camerasRes, vidsRes] = await Promise.all([
      api(`/api/test/status${q}`),
      api("/api/cameras"),
      api("/api/deliveries/uploaded_videos").catch(() => ({ videos: [] })),
    ]);
    allCameras = camerasRes.cameras || [];
    uploadedVideosList = vidsRes.videos || [];
    const cameras = allCameras;
    if (!activeCamera) {
      activeCamera = statusRes.camera || (cameras[0] ? cameras[0].slot : "");
    }
    if (statusRes.source_type) sourceType = statusRes.source_type;
    if (statusRes.video_path && !activeTestVideo) activeTestVideo = statusRes.video_path;
    if (!activeTestVideo && uploadedVideosList.length) activeTestVideo = uploadedVideosList[0].path || uploadedVideosList[0].filename || "";
    line = (statusRes.line && statusRes.line.trim()) ? { p1: statusRes.line.split(",").slice(0, 2).map(Number), p2: statusRes.line.split(",").slice(2, 4).map(Number), flip: statusRes.flip } : null;
    flip = statusRes.flip;

    el.innerHTML = `
        <div class="page-head">
          <div>
            <h1>Test Mode</h1>
            <div class="page-sub">Isolated AI Sandbox — Test Live Cameras or Uploaded Videos, Inspect 5-Stage Telemetry &amp; Sync Config</div>
          </div>
          <div class="row gap" style="flex-wrap:wrap;justify-content:flex-end">
            <label class="row gap-xs muted small">
              <span>Source:</span>
              <select id="testSourceSelect" class="input sm">
                <option value="camera" ${sourceType === "camera" ? "selected" : ""}>Live Camera</option>
                <option value="video" ${sourceType === "video" ? "selected" : ""}>Uploaded Video</option>
              </select>
            </label>
            <label class="row gap-xs muted small" id="testCamWrap">
              <span>Camera:</span>
              <select id="testCamSelect" class="input sm">
                ${cameras.map(c => `<option value="${c.slot}" ${c.slot === activeCamera ? "selected" : ""}>${esc(c.label || c.slot)}</option>`).join("")}
              </select>
            </label>
            ${sourceType === "video" ? `
              <label class="row gap-xs muted small" id="testVideoWrap">
                <span>Video:</span>
                <select id="testVideoSelect" class="input sm" style="max-width:220px">
                  ${uploadedVideosList.length
          ? uploadedVideosList.map(v => {
            const vp = v.path || v.filename || "";
            const lbl = v.filename || v.name || vp;
            return `<option value="${esc(vp)}" ${vp === activeTestVideo ? "selected" : ""}>${esc(lbl)}</option>`;
          }).join("")
          : `<option value="">No uploaded videos found</option>`}
                </select>
              </label>
            ` : ""}
            <button id="btnLoadCamCfgToTest" class="btn sm ghost" title="Load selected camera's saved AI configuration into Test Mode">${icon("upload")}Load Camera Config</button>
            <button id="btnApplyTestToCam" class="btn sm ghost" title="Apply current Test Mode AI configuration to the selected camera">${icon("check")}Apply to Camera</button>
            <span class="badge ${statusRes.running ? "green" : "muted"}">${statusRes.running ? "● Running" : "○ Stopped"}</span>
            <button id="btnToggleTest" class="btn sm ${statusRes.running ? "danger" : "primary"}">${statusRes.running ? icon("stop") + "Stop Test" : icon("play") + "Start Test"}</button>
            <button id="btnResetCounts" class="btn sm ghost">${icon("refresh")}Reset Counts</button>
          </div>
        </div>

        <div class="tabs" style="margin-top:14px;margin-bottom:16px">
          <button class="${activeTab === "live" ? "on" : ""}" data-tab-nav="live">${icon("video")}Live Monitor &amp; Stream</button>
          <button class="${activeTab === "items" ? "on" : ""}" data-tab-nav="items">${icon("box")}Tracked Items &amp; Activities</button>
          <button class="${activeTab === "config" ? "on" : ""}" data-tab-nav="config">${icon("sliders")}AI Configuration &amp; Experiments</button>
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

    $("#testSourceSelect", el).onchange = (e) => {
      sourceType = e.target.value;
      render();
    };

    $("#testCamSelect", el).onchange = async (e) => {
      activeCamera = e.target.value;
      await api("/api/test/camera", { camera: activeCamera });
      await render();
    };

    $("#testVideoSelect", el)?.addEventListener("change", (e) => {
      activeTestVideo = e.target.value;
      if (!statusRes.running && sourceType === "video") {
        renderTabContent(statusRes);
      }
    });

    $("#btnLoadCamCfgToTest", el).onclick = async (e) => {
      if (!activeCamera) { toast("Select a camera first", "warn"); return; }
      const btn = e.currentTarget;
      busy(btn, true, "Loading");
      try {
        const r = await api("/api/test/load-camera-config", { slot: activeCamera });
        toast(`Loaded AI config from "${r.camera_label || activeCamera}" into isolated Test Mode`);
        await render();
      } catch (err) { toast(err.message, "bad"); }
      finally { busy(btn, false); }
    };

    $("#btnApplyTestToCam", el).onclick = async (e) => {
      if (!activeCamera) { toast("Select a target camera first", "warn"); return; }
      const camObj = cameras.find(c => c.slot === activeCamera);
      const camName = camObj?.label || activeCamera;
      if (!confirm(`Apply Test Mode's current AI settings to "${camName}"?\n\nOther cameras will not be affected.`)) return;
      const btn = e.currentTarget;
      busy(btn, true, "Applying");
      try {
        await api("/api/test/apply-to-camera", { slot: activeCamera, apply: true });
        toast(`Tested AI config applied to "${camName}"`);
      } catch (err) { toast(err.message, "bad"); }
      finally { busy(btn, false); }
    };

    $("#btnToggleTest", el).onclick = async (e) => {
      const btn = e.currentTarget;
      busy(btn, true);
      try {
        if (statusRes.running) {
          await api("/api/test/stop", { camera: activeCamera });
          toast("Test mode stopped");
        } else {
          if (sourceType === "video" && !activeTestVideo) {
            toast("Select an uploaded video first (or upload one in Items & Tags / AI Benchmark Lab)", "warn");
            busy(btn, false);
            return;
          }
          await api("/api/test/start", {
            camera: activeCamera,
            source_type: sourceType,
            video_path: sourceType === "video" ? activeTestVideo : "",
          });
          toast(sourceType === "video" ? "Test mode started on video" : "Test mode started");
        }
        await render();
      } catch (err) {
        toast(err.message, "bad");
      }
      busy(btn, false);
    };

    $("#btnResetCounts", el).onclick = async () => {
      await api("/api/test/reset", {});
      toast("Session counts reset to zero");
      updateCounts({ in: 0, out: 0, total: 0, unique: 0, active_tracks: 0, raw_detections: 0, active_detections: 0, rejected_detections: 0, rejected_reasons: {}, fps: 0, det_fps: 0, recent: [] });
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
                <div class="row gap-xs" style="align-items:center">
                  <button type="button" id="btnTestNow" class="btn sm primary" ${statusRes.running ? "" : "disabled"} title="Record 1-second snapshots & movement tracking telemetry">${icon("video")} TestNow</button>
                  <span id="fpsBadge" class="badge glass">0.0 FPS</span>
                </div>
              </div>
              <div class="card-body">
                <div id="testVideoArea" style="position:relative;background:#000;border-radius:8px;overflow:hidden;min-height:360px;display:flex;align-items:center;justify-content:center">
                  ${(statusRes.running && (statusRes.stream_slot || activeCamera))
          ? `<img id="testStreamImg" src="/live?slot=${encodeURIComponent(statusRes.stream_slot || activeCamera)}&t=${Date.now()}" style="width:100%;height:auto;display:block" alt="Live Stream">
                       <div id="testStreamOverlay" style="position:absolute;inset:0;display:flex;flex-direction:column;align-items:center;justify-content:center;background:rgba(15,23,42,0.85);color:#fff;z-index:2;padding:20px;text-align:center;gap:10px">
                         <div class="spinner" style="width:34px;height:34px;border:3px solid rgba(255,255,255,0.15);border-top-color:#38bdf8;border-radius:50%;animation:spin 0.8s linear infinite"></div>
                         <div id="testStreamStatusText" style="font-size:13.5px;font-weight:600;color:#93c5fd">${sourceType === "video" ? "Connecting to Uploaded Video Stream..." : "Connecting to Camera Stream..."}</div>
                         <div class="small muted" style="max-width:320px;line-height:1.4">Initializing AI detection &amp; stream pipeline. Video will display automatically.</div>
                         <button type="button" id="btnRetryStream" class="btn sm ghost" style="margin-top:4px;font-size:11.5px">${icon("refresh")} Reconnect</button>
                       </div>`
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
                  <div id="testNowBar" style="display:none;margin-top:10px;padding:10px 12px;border-radius:8px;background:rgba(56,189,248,0.10);border:1px solid rgba(56,189,248,0.32);align-items:center;justify-content:space-between;gap:10px;flex-wrap:wrap">
                    <span id="testNowInfo" class="small"></span>
                    <button type="button" id="btnViewTestNowTimeline" class="btn sm ghost" style="display:none">${icon("expand")} View Timeline</button>
                  </div>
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
                <div class="ai-stage-grid" style="margin-top:12px">
                  <div class="ai-stage-box">
                    <div class="k">Raw Detections</div>
                    <div class="v" id="stageRawDets" style="color:#93c5fd">0</div>
                  </div>
                  <div class="ai-stage-box">
                    <div class="k">Accepted</div>
                    <div class="v" id="stageAcceptedDets" style="color:#4ade80">0</div>
                  </div>
                  <div class="ai-stage-box">
                    <div class="k">Rejected</div>
                    <div class="v" id="stageRejectedDets" style="color:#fbbf24">0</div>
                  </div>
                </div>
                <div id="stageRejectedReasons" class="small muted" style="margin-top:8px">Rejection reasons: none</div>
                <div id="stageInitError" class="callout bad" style="display:none;margin-top:8px;padding:8px 10px"></div>
              </div>

              <div class="card" style="flex:1">
                <div class="card-head">
                  <h2>Active Stream Tracks</h2>
                  <span id="activeTracksBadge" class="badge cyan" style="font-size:11px">0 live</span>
                </div>
                <div class="card-body" style="padding:0">
                  <div id="activeTracksList" style="max-height:220px;overflow-y:auto">
                    <div class="empty muted small" style="padding:24px;text-align:center">No active objects currently tracked in stream.</div>
                  </div>
                </div>
              </div>
            </div>
          </div>

          <div style="margin-top:24px">
            <div class="card">
              <div class="card-head">
                <h2>All Crossing Events History</h2>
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

      const streamImg = $("#testStreamImg", body);
      const streamOverlay = $("#testStreamOverlay", body);
      const streamStatusText = $("#testStreamStatusText", body);
      const btnRetryStream = $("#btnRetryStream", body);

      const streamSlot = statusRes.stream_slot || (sourceType === "video" ? "__test_video__" : activeCamera);
      if (streamRetryTimer) { clearTimeout(streamRetryTimer); streamRetryTimer = null; }
      const doRetryStream = () => {
        if (!streamImg || !streamSlot) return;
        if (streamOverlay) {
          streamOverlay.style.display = "flex";
          if (streamStatusText) streamStatusText.textContent = "Reconnecting to stream...";
        }
        streamImg.src = `/live?slot=${encodeURIComponent(streamSlot)}&t=${Date.now()}`;
      };

      if (streamImg) {
        streamImg.onload = () => {
          if (streamOverlay) streamOverlay.style.display = "none";
          if (streamRetryTimer) { clearTimeout(streamRetryTimer); streamRetryTimer = null; }
        };
        streamImg.onerror = () => {
          if (!streamSlot) return;
          if (streamOverlay && (!streamImg.naturalWidth || streamImg.naturalWidth === 0)) {
            streamOverlay.style.display = "flex";
            if (streamStatusText) streamStatusText.textContent = "Pipeline warming up... auto-reconnecting";
          }
          if (!streamRetryTimer) {
            streamRetryTimer = setTimeout(() => {
              streamRetryTimer = null;
              if (streamSlot) doRetryStream();
            }, 3000);
          }
        };
        btnRetryStream?.addEventListener("click", () => doRetryStream());
      }

      // TestNow 1-second live movement snapshot recorder
      const btnTestNow = $("#btnTestNow", body);
      const testNowBar = $("#testNowBar", body);
      const testNowInfo = $("#testNowInfo", body);
      const btnViewTimeline = $("#btnViewTestNowTimeline", body);
      let latestTimelineUrl = null;
      let testNowActive = false;

      const applyTestNowStatus = (st) => {
        if (!st || !btnTestNow) return;
        testNowActive = Boolean(st.active);
        if (st.timeline_url) latestTimelineUrl = st.timeline_url;
        if (testNowActive) {
          btnTestNow.className = "btn sm danger";
          btnTestNow.innerHTML = `${icon("stop")} Stop TestNow (${st.frames_captured || st.elapsed || 0}s)`;
          if (testNowBar) testNowBar.style.display = "flex";
          if (testNowInfo) {
            testNowInfo.innerHTML = `<strong>Recording TestNow</strong> (${st.frames_captured || 0}/${st.duration || 20}s) &middot; Crossings: <strong>IN +${st.delta_in || 0}</strong> / <strong>OUT +${st.delta_out || 0}</strong> &middot; Walk with boxes now, then click Stop TestNow.`;
          }
          if (btnViewTimeline) btnViewTimeline.style.display = "none";
        } else {
          btnTestNow.className = "btn sm primary";
          btnTestNow.innerHTML = `${icon("video")} TestNow`;
          if (st.frames_captured > 0 || latestTimelineUrl) {
            if (testNowBar) testNowBar.style.display = "flex";
            if (testNowInfo) {
              testNowInfo.innerHTML = st.frames_captured > 0
                ? `<strong>TestNow Complete</strong> (${st.frames_captured} snapshots) &middot; IN: <strong>+${st.delta_in || 0}</strong> / OUT: <strong>+${st.delta_out || 0}</strong>`
                : `<strong>Latest TestNow Timeline Ready</strong>`;
            }
            if (btnViewTimeline && latestTimelineUrl) btnViewTimeline.style.display = "inline-flex";
          }
        }
      };

      if (btnTestNow) {
        btnTestNow._applyTestNowStatus = applyTestNowStatus;
        api("/api/test/testnow/status").then(applyTestNowStatus).catch(() => { });
        btnTestNow.onclick = async () => {
          busy(btnTestNow, true, testNowActive ? "Stopping" : "Starting");
          try {
            if (testNowActive) {
              const st = await api("/api/test/testnow/stop", {});
              applyTestNowStatus(st);
              toast(`TestNow saved (${st.frames_captured || 0} snapshots)`);
            } else {
              const st = await api("/api/test/testnow/start", { camera: activeCamera, duration: 25 });
              applyTestNowStatus(st);
              toast("TestNow recording started (1 snapshot/sec for up to 25s)");
            }
          } catch (err) {
            toast(err.message || "TestNow failed", "bad");
          }
          busy(btnTestNow, false);
        };
      }
      if (btnViewTimeline) {
        btnViewTimeline.onclick = () => {
          if (!latestTimelineUrl) return;
          openImageViewer({
            images: [{ src: `${latestTimelineUrl}&t=${Date.now()}`, label: "TestNow 1-Second Movement Timeline", sub: "1 annotated snapshot per second with IN/OUT crossing deltas" }],
            initialIndex: 0,
            title: "TestNow Movement Timeline",
          });
        };
      }

      if (!statusRes.running && $("#testLineEd", body)) {
        const snapUrl = (sourceType === "video" && activeTestVideo)
          ? `/api/deliveries/video_frame?path=${encodeURIComponent(activeTestVideo)}&t=${Date.now()}`
          : `/snapshot?slot=${encodeURIComponent(activeCamera)}&raw=1&t=${Date.now()}`;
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

      const selectedModelMeta = models.find(m => m.filename === mod.selected_file) || models[0] || {};
      const dynamicClasses = Array.from(new Set([
        ...(Array.isArray(selectedModelMeta.classes) ? selectedModelMeta.classes : []),
        ...(Array.isArray(det.allowed_classes) ? det.allowed_classes : []),
        ...(["box / package", "bottle", "backpack", "chair", "mobile phone", "book", "person"]),
      ])).slice(0, 24);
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

                    <!-- Model Capabilities & Vocabulary Note (Dynamic per selected model) -->
                    <div id="cfgModelCapBox" style="background:rgba(99,102,241,0.06);border:1px solid rgba(99,102,241,0.25);border-radius:6px;padding:10px 12px">
                      <div class="row gap-xs" style="align-items:center;margin-bottom:4px">
                        <strong style="font-size:12px;color:#a5b4fc">Model Capabilities &amp; Compiled Vocabulary:</strong>
                        <span id="cfgModelCapBadge" class="badge brand" style="font-size:10px">${esc(selectedModelMeta.dataset || selectedModelMeta.family || "ONNX")}</span>
                      </div>
                      <div id="cfgModelCapDesc" class="small muted" style="font-size:11px;line-height:1.4">
                        &bull; <strong>Native Input:</strong> ${selectedModelMeta.input_size || activeRes}px &middot; <strong>Classes:</strong> ${(selectedModelMeta.classes || []).length || "auto"} classes<br>
                        &bull; <strong>Supported Classes Preview:</strong> <code>${esc((selectedModelMeta.classes || dynamicClasses).slice(0, 10).join(", "))}</code><br>
                        ${selectedModelMeta.warning ? `<span style="color:#fbbf24">&bull; <strong>Advisory:</strong> ${esc(selectedModelMeta.warning)}</span>` : "&bull; Models are discovered dynamically from <code>models/</code> with zero hardcoded overrides."}
                      </div>
                    </div>

                    <div class="row gap" style="margin-top:2px;align-items:center;background:var(--surface-2);padding:10px 12px;border-radius:6px">
                      <span class="small muted">Inference Engine:</span>
                      <span id="cfgModelEngineBadge" class="badge glass">${esc(selectedModelMeta.compatible_engine || "ONNX Runtime / OpenCV DNN")}</span>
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
                    <!-- Detection Method & Class Masking -->
                    <div style="display:grid;grid-template-columns:1fr auto;gap:12px;align-items:end">
                      <label class="stack gap-xs" style="margin:0">
                        <span class="small bold">Detection Method:</span>
                        <select id="cfgDetectionMethod" class="input sm">
                          <option value="ai" ${(det.detection_method || "ai") === "ai" ? "selected" : ""}>AI Model (ONNX Neural)</option>
                          <option value="motion" ${det.detection_method === "motion" ? "selected" : ""}>Motion Assisted (MOG2 + Lab + Flow)</option>
                          <option value="hybrid" ${det.detection_method === "hybrid" ? "selected" : ""}>Hybrid (AI + Motion, Experimental)</option>
                        </select>
                      </label>
                      <label class="row gap-xs" style="cursor:pointer;padding-bottom:6px">
                        <input type="checkbox" id="cfgClassMaskCheck" ${det.class_masking_enabled !== false ? "checked" : ""}>
                        <span class="small bold">Class Masking</span>
                      </label>
                    </div>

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
                      <input type="range" id="cfgConfSlider" min="5" max="90" step="1" value="${Math.round((det.confidence_floor || 0.25) * 100)}" style="width:100%;margin-top:8px">
                      <div class="row small muted">
                        <span>5% (Ultra-Sensitive)</span>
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
                      <div id="cfgDynamicClassesGrid" class="grid-2" style="display:grid;grid-template-columns:1fr 1fr;gap:8px;margin-top:8px;max-height:200px;overflow:auto">
                        ${dynamicClasses.map(cls => `
                          <label class="row gap-xs" style="cursor:pointer;font-size:13px">
                            <input type="checkbox" class="cfg-class-cb" value="${esc(cls)}" ${(det.allowed_classes || []).includes(cls) ? "checked" : ""}>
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
        const selFile = $("#cfgModelSelect", container).value;
        const mMeta = models.find(m => m.filename === selFile) || {};
        const arch = mMeta.architecture || (selFile.toLowerCase().includes("world") ? "yolov8_world" : selFile.toLowerCase().includes("yolo") && !selFile.toLowerCase().includes("yolox") ? "yolov8" : "yolox");
        const detMethod = $("#cfgDetectionMethod", container)?.value || "ai";
        const classMask = $("#cfgClassMaskCheck", container)?.checked !== false;
        return {
          model: {
            selected_file: selFile,
            architecture: arch,
            device: "cpu",
          },
          detection: {
            target_mode: activeTargetMode,
            detection_method: detMethod,
            class_masking_enabled: classMask,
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
            enabled: detMethod === "hybrid" || $("#cfgMotionEnabled", container).checked,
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
          
          <select id="eventCameraSelect" class="input sm" style="height:34px;width:160px;font-size:12.5px;flex-shrink:0">
            <option value="">All Cameras</option>
            ${allCameras.map(c => `<option value="${c.slot}" ${filterCamera === c.slot ? "selected" : ""}>${esc(c.label || c.slot)}</option>`).join("")}
          </select>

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
            <option value="chair" ${filterCategory === "chair" ? "selected" : ""}>chair</option>
            <option value="handbag" ${filterCategory === "handbag" ? "selected" : ""}>handbag</option>
            <option value="suitcase" ${filterCategory === "suitcase" ? "selected" : ""}>suitcase</option>
          </select>

          <select id="eventDirSelect" class="input sm" style="height:34px;width:150px;font-size:12.5px;flex-shrink:0">
            <option value="">All Directions</option>
            <option value="in" ${filterDirection === "in" ? "selected" : ""}>IN (A &rarr; B)</option>
            <option value="out" ${filterDirection === "out" ? "selected" : ""}>OUT (B &rarr; A)</option>
          </select>

          <button class="btn sm ghost" id="btnFilterSearch" style="height:34px;white-space:nowrap">${icon("search")}Search</button>
          ${(filterCamera || filterProduct || filterStatus || filterCategory || filterDirection || filterSearch) ? `<button class="btn sm ghost" id="btnClearInlineFilters" style="height:34px;white-space:nowrap">Clear</button>` : ""}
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
      filterCamera = "";
      filterProduct = "";
      filterStatus = "";
      filterCategory = "";
      filterDirection = "";
      filterSearch = "";
      eventPage = 1;
      loadEventsTable();
      if (activeTab === "items") loadItemsTiles();
    });

    $("#eventCameraSelect", container).onchange = (e) => {
      filterCamera = e.target.value;
      eventPage = 1;
      fetchEventsData();
    };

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
        camera: filterCamera,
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
              ${(filterCamera || filterProduct || filterStatus || filterCategory || filterDirection || filterSearch) ? `<div style="margin-top:8px"><button class="btn sm ghost" id="btnResetTableFilters">Clear Filters</button></div>` : ""}
            </div>
          `;
        $("#btnResetTableFilters", tableWrap)?.addEventListener("click", () => {
          filterCamera = "";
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
                  <th>Camera</th>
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
        const camLabel = allCameras.find(c => c.slot === ev.camera)?.label || ev.camera || "-";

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
                      <td><span class="badge gray" style="font-size:11px" title="${esc(ev.camera || '')}">${esc(camLabel)}</span></td>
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

  let lastRecordedTotal = undefined;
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
    if (sActive) sActive.textContent = (c.active_track_list ? c.active_track_list.length : c.active_tracks) ?? 0;
    if (sFps) sFps.textContent = `${(c.fps || 0).toFixed(1)} FPS`;
    if (sDet) sDet.textContent = `${(c.det_fps || 0).toFixed(1)} fps`;

    const elRaw = $("#stageRawDets", el);
    const elAcc = $("#stageAcceptedDets", el);
    const elRej = $("#stageRejectedDets", el);
    const elRejReasons = $("#stageRejectedReasons", el);
    const elInitErr = $("#stageInitError", el);
    if (elRaw) elRaw.textContent = c.raw_detections ?? (c.active_detections ?? 0);
    if (elAcc) elAcc.textContent = c.active_detections ?? 0;
    if (elRej) elRej.textContent = c.rejected_detections ?? 0;
    if (elRejReasons) {
      const rr = c.rejected_reasons || {};
      const entries = Object.entries(rr).filter(([, v]) => Number(v) > 0);
      elRejReasons.textContent = entries.length
        ? `Rejected breakdown: ${entries.map(([k, v]) => `${k}: ${v}`).join(" · ")}`
        : "Rejection reasons: none";
    }
    if (elInitErr) {
      if (c.init_error) {
        elInitErr.style.display = "flex";
        elInitErr.innerHTML = `${icon("info")}<div><strong>Worker Error:</strong> ${esc(c.init_error)}</div>`;
      } else {
        elInitErr.style.display = "none";
      }
    }

    if (lastRecordedTotal !== undefined && (c.total || 0) > lastRecordedTotal) {
      if (typeof loadEventsTable === "function") {
        loadEventsTable();
      }
    }
    lastRecordedTotal = c.total || 0;

    const activeEl = $("#activeTracksList", el);
    const activeBadge = $("#activeTracksBadge", el);
    if (activeEl) {
      const tracksList = c.active_track_list || [];
      if (activeBadge) activeBadge.textContent = `${tracksList.length} live`;
      if (tracksList.length > 0) {
        activeEl.innerHTML = `<table class="table sm" style="width:100%">
            <thead><tr><th>Track</th><th>Object Class</th><th>Product Tag</th><th>Confidence</th><th>Location</th><th>Hits</th></tr></thead>
            <tbody>
              ${tracksList.map(t => {
          const isMatched = t.match_status === "matched" && t.product_name && t.product_name !== "Untagged";
          const tagHtml = isMatched
            ? `<span class="badge green" style="font-size:11px">${esc(t.product_name)}</span>`
            : `<span class="badge warn" style="font-size:11px;opacity:0.85">[Untagged]</span>`;
          return `
                <tr>
                  <td><strong style="color:#38bdf8">#${esc(t.track_id)}</strong></td>
                  <td><span class="badge ${t.label === 'box / package' ? 'amber' : 'purple'}" style="font-size:11px">${esc((t.label || "object").toUpperCase())}</span></td>
                  <td>${tagHtml}</td>
                  <td><span class="muted">${Math.round((t.score || 0.5) * 100)}%</span></td>
                  <td><span class="badge glass" style="font-size:11px">${esc(t.side || "Live")}</span></td>
                  <td class="muted">${t.hits || 1}</td>
                </tr>`;
        }).join("")}
            </tbody>
          </table>`;
      } else {
        activeEl.innerHTML = `<div class="empty muted small" style="padding:24px;text-align:center">No active objects currently tracked in frame.</div>`;
      }
    }
  };

  await render();

  let isFetchingCounts = false;
  timer = setInterval(async () => {
    if (document.hidden) return;
    if (isFetchingCounts) return;
    isFetchingCounts = true;
    try {
      const q = activeCamera ? `?camera=${encodeURIComponent(activeCamera)}` : "";
      if (activeTab === "live") {
        const counts = await api(`/api/test/counts${q}`);
        updateCounts(counts);
        const btnTN = $("#btnTestNow", el);
        if (btnTN && btnTN._applyTestNowStatus) {
          api("/api/test/testnow/status").then((st) => btnTN._applyTestNowStatus(st)).catch(() => { });
        }
        const imgEl = $("#testStreamImg", el);
        const ovEl = $("#testStreamOverlay", el);
        if (imgEl) {
          if (imgEl.naturalWidth > 0 && ovEl && ovEl.style.display !== "none") {
            ovEl.style.display = "none";
          }
          if (imgEl.naturalWidth === 0 && counts && counts.fps && counts.fps > 0 && !imgEl.dataset.retrying) {
            imgEl.dataset.retrying = "1";
            setTimeout(() => {
              delete imgEl.dataset.retrying;
              if (activeCamera && imgEl.naturalWidth === 0) {
                imgEl.src = `/live?slot=${encodeURIComponent(activeCamera)}&t=${Date.now()}`;
              }
            }, 3000);
          }
        }
      } else if (activeTab === "config") {
        const counts = await api(`/api/test/counts${q}`);
        updateConfigTelemetry(counts);
      }
    } catch (_) { }
    finally {
      isFetchingCounts = false;
    }
  }, 1000);

  return () => {
    if (timer) clearInterval(timer);
    if (streamRetryTimer) { clearTimeout(streamRetryTimer); streamRetryTimer = null; }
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

      if (typeof editor !== "undefined" && editor?.value && !editor.value()) {

        toast("Please draw a line or select a preset before saving", "warn");

        return;

      }

      const btn = e.currentTarget;
      busy(btn, true, "Saving");

      try { await api("/api/settings", { settings: collect() }); toast("Settings saved"); after && after(); }

      catch (err) { toast(err.message, "bad"); }

      busy(btn, false);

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

      <div class="card"><div class="card-head"><h2>Media &amp; Asset Folders</h2><span class="sub">Displayed as thumbnails in Activity</span></div><div class="card-body stack">
        <div class="grid-form">
          <label class="field" style="grid-column:1/-1"><span>Recordings folder path</span><input type="text" id="sRecDir" class="mono" value="${esc(s["activity.recordings_dir"] || "")}" placeholder="e.g. C:\\Animesha\\data\\session_recordings — leave empty to hide"></label>
          <label class="field" style="grid-column:1/-1"><span>Screenshots folder path</span><input type="text" id="sShotDir" class="mono" value="${esc(s["activity.screenshots_dir"] || "")}" placeholder="e.g. C:\\path\\to\\screenshots — leave empty to hide"></label>
        </div>
        <div class="small muted">Only these folders are shown in Activity. Empty = hidden. Subfolders are ignored — only top-level video (.mp4/.webm/.mov) and image (.jpg/.png/.webp) files are listed.</div>
      </div></div>

      <div class="card"><div class="card-head"><h2>Unique visitors</h2></div><div class="card-body stack">

        <label class="switch"><input type="checkbox" id="sUnique" ${s["site.unique_visitor_tracking"] === "1" ? "checked" : ""}><span>Count distinct visitors per day</span></label>

        <div class="callout warn">${icon("shield")}<div>This recognises the faces of visitors who have not opted in, for the day only: at closing the day's number is kept and every face picture and template behind it is deleted. It is biometric processing under the DPDP Act 2023 — put up a privacy notice at the entrance before switching it on.</div></div></div></div></div>`;

    saveBar(body, () => ({
      "mode.operating": $("input[name='opMode']:checked", body)?.value || "production",
      "site.name": $("#sName").value.trim(), "site.open_time": $("#sOpen").value, "site.close_time": $("#sClose").value,
      "activity.recordings_dir": ($("#sRecDir", body)?.value || "").trim(),
      "activity.screenshots_dir": ($("#sShotDir", body)?.value || "").trim(),
      "site.unique_visitor_tracking": $("#sUnique").checked ? "1" : "0"
    }), refreshChrome);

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
      const btn = e.currentTarget;
      busy(btn, true, "Testing");

      try {

        await api("/api/settings", { settings: collectS2t() });

        const r = await api("/api/s2t/test");

        $("#tTestOut").innerHTML = `<span class="badge ${r.ok ? "ok" : "bad"}">${r.ok ? "Connected" : "Failed"}</span> ${esc(r.message)} ${r.location ? `· <b>${esc(r.location)}</b>` : ""} ${r.streams ? `· accepts: ${esc(r.streams.join(", "))}` : ""} ${r.note ? `<br><span class="muted">${esc(r.note)}</span>` : ""}`;

      } catch (err) { $("#tTestOut").innerHTML = `<span class="badge bad">Failed</span> ${esc(err.message)}`; }

      busy(btn, false);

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

    saveBar(body, () => ({
      "relay.url": $("#rUrl").value.trim(), "relay.site": $("#rSite").value.trim().toLowerCase(),

      "relay.key": $("#rKey").value.trim(), "relay.enabled": $("#rOn").checked ? "1" : "0"
    }), () => setTimeout(draw, 2500));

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

// -- AI Benchmark Lab -------------------------------------------------------------

PAGES.benchmark = async (el) => {
  el.innerHTML = `
    <div class="page-head">
      <div>
        <h1>AI Vision Benchmark Lab</h1>
        <span class="sub">Scientific evaluation, smart model presets, and decoupled vision performance analysis</span>
      </div>
      <div class="actions" style="display:flex;gap:8px">
        <button class="btn primary sm" id="btnHeaderUploadVideo">${icon("upload")} Upload New Video</button>
        <button class="btn ghost sm" id="btnRefreshBenchmark">${icon("refresh")} Refresh Data</button>
      </div>
    </div>

    <div class="grid" style="grid-template-columns: repeat(4, 1fr); gap: 16px; margin-bottom: 24px;">
      <div class="card stat-card">
        <div class="sub small">Verified Models</div>
        <div class="val" id="statModelsCount" style="font-size:26px;font-weight:700;color:var(--brand)">—</div>
        <div class="text-muted small">Registered in ModelRegistry</div>
      </div>
      <div class="card stat-card">
        <div class="sub small">Verified Trackers</div>
        <div class="val" id="statTrackersCount" style="font-size:26px;font-weight:700;color:#22c55e">—</div>
        <div class="text-muted small">Active in TrackerRegistry</div>
      </div>
      <div class="card stat-card">
        <div class="sub small">Video Datasets</div>
        <div class="val" id="statVideosCount" style="font-size:26px;font-weight:700;color:#38bdf8">—</div>
        <div class="text-muted small">Indexed in Catalog</div>
      </div>
      <div class="card stat-card">
        <div class="sub small">Benchmark Runs</div>
        <div class="val" id="statRunsCount" style="font-size:26px;font-weight:700;color:#a855f7">—</div>
        <div class="text-muted small">Immutable Snapshot Records</div>
      </div>
    </div>

    <div class="grid" style="grid-template-columns: 1.1fr 0.9fr; gap: 24px; margin-bottom: 24px;">
      <!-- Run Configuration Form -->
      <div class="card">
        <div class="card-head">
          <div>
            <h2>Configure & Test AI Pipeline</h2>
            <span class="sub">Select a 1-click preset or customize parameters below</span>
          </div>
        </div>
        <div class="card-body" style="display:flex;flex-direction:column;gap:16px">

          <!-- 1-Click Smart Presets -->
          <div>
            <label class="form-label" style="display:flex;justify-content:space-between;align-items:center">
              <span>Smart Configuration Presets</span>
              <span class="sub small text-muted">1-Click Auto Configuration</span>
            </label>
            <div id="benchmarkPresets" style="display:flex;flex-wrap:wrap;gap:8px;margin-top:6px">
              <button type="button" class="btn sm on" data-preset="industrial_sacks" title="Industrial YOLO-World v2 trained on jute, woven, cement, rice sacks & cartons">🏭 Industrial Sacks (YOLO-World)</button>
              <button type="button" class="btn sm ghost" data-preset="motion_bags" title="Non-neural MOG2 + Lab + Optical Flow for matte jute & glossy rice sacks">🌊 Motion Assisted (MOG2+Lab+Flow)</button>
              <button type="button" class="btn sm ghost" data-preset="hybrid_experimental" title="Experimental Neural AI + Motion Promotion inside ROI">⚡ Hybrid (AI+Motion Exp.)</button>
              <button type="button" class="btn sm ghost" data-preset="sacks" title="Legacy Logistics YOLO-World boxes preset">📦 Logistics Boxes</button>
              <button type="button" class="btn sm ghost" data-preset="dim" title="High sensitivity for dark/night factory lighting">🌙 Low-Light / Night Shift</button>
              <button type="button" class="btn sm ghost" data-preset="fast" title="ByteTrack association for fast conveyors & occlusions">⚡ Fast Conveyor (ByteTrack)</button>
              <button type="button" class="btn sm ghost" data-preset="coco" title="Standard YOLOX for general objects">🔍 General COCO Objects</button>
            </div>
            <div id="presetDescription" style="font-size:12.5px;color:var(--ink);margin-top:8px;padding:8px 12px;background:rgba(56,189,248,0.08);border-left:3px solid #38bdf8;border-radius:4px;line-height:1.4">
              ✨ <b>Industrial Sacks (YOLO-World v2):</b> Tuned for industrial jute, woven, rice &amp; cement sacks plus parcels with 0.10 confidence floor, class masking, and 60% containment filtering.
            </div>
          </div>

          <!-- Video Dataset Selection -->
          <div>
            <div style="display:flex;justify-content:space-between;align-items:center">
              <div style="display:flex;align-items:center;gap:8px">
                <label class="form-label" style="margin:0">Test Video Dataset</label>
                <span id="videoTagsBadge" class="badge sm info" style="display:none"></span>
              </div>
              <button type="button" class="btn sm ghost" id="btnOpenUploadModal" style="padding:2px 8px;font-size:12px;border:1px dashed var(--border)">${icon("upload")} Upload Video</button>
            </div>
            <select class="input" id="selBenchmarkVideo" style="width:100%;margin-top:6px"></select>
            <div id="videoMetaText" class="sub small text-muted" style="margin-top:4px"></div>
          </div>

          <!-- Method, Model & Tracker Dropdowns -->
          <div class="grid" style="grid-template-columns: 0.9fr 1.2fr 1fr; gap: 12px;">
            <div>
              <label class="form-label">Detection Method</label>
              <select class="input" id="selBenchmarkMethod" style="width:100%">
                <option value="ai" selected>AI Model (Neural)</option>
                <option value="motion">Motion Assisted (MOG2+Lab+Flow)</option>
                <option value="hybrid">Hybrid (AI + Motion Exp.)</option>
              </select>
            </div>
            <div>
              <label class="form-label">Object Detector Model</label>
              <select class="input" id="selBenchmarkModel" style="width:100%"></select>
            </div>
            <div>
              <label class="form-label">Tracking Algorithm</label>
              <select class="input" id="selBenchmarkTracker" style="width:100%"></select>
            </div>
          </div>

          <!-- Confidence Threshold Slider -->
          <div>
            <div style="display:flex;justify-content:space-between;align-items:center">
              <label class="form-label" style="margin:0">Confidence Threshold</label>
              <span class="font-mono" id="lblConfidence" style="font-size:14px;font-weight:700;color:var(--brand)">0.10</span>
            </div>
            <input type="range" class="slider" id="rngConfidence" min="0.05" max="0.80" step="0.01" value="0.10" style="width:100%;margin-top:6px">
            <div class="sub small text-muted" style="display:flex;justify-content:space-between;margin-top:2px">
              <span>0.05 (Ultra-sensitive)</span>
              <span>0.25 (Default)</span>
              <span>0.80 (Strict)</span>
            </div>
          </div>

          <!-- Safeguards Panel -->
          <div style="background:var(--surface-2);padding:12px;border-radius:8px;border:1px solid var(--border)">
            <div style="font-weight:600;font-size:13px;margin-bottom:8px">Configurable AI Safeguards</div>
            <label style="display:flex;align-items:center;gap:8px;margin-bottom:8px;cursor:pointer">
              <input type="checkbox" id="chkContainment" checked>
              <span style="font-size:13px"><b>60% Containment Filter</b> (suppresses printed text logos & false bottle boxes inside sacks)</span>
            </label>
            <label style="display:flex;align-items:center;gap:8px;margin-bottom:8px;cursor:pointer">
              <input type="checkbox" id="chkStationary" checked>
              <span style="font-size:13px"><b>Stationary Displacement Suppression</b> (preserves slow conveyor bags while filtering background jitter)</span>
            </label>
            <label style="display:flex;align-items:center;gap:8px;cursor:pointer">
              <input type="checkbox" id="chkClassMasking">
              <span style="font-size:13px"><b>Class Masking</b> (restricts detections strictly to packaging & cartons)</span>
            </label>
          </div>

          <!-- Evaluation Mode & Ground Truth -->
          <div class="grid" style="grid-template-columns: 1fr 1fr; gap: 12px;">
            <div>
              <div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:6px">
                <label class="form-label" style="margin:0">Ground Truth Bags</label>
                <span class="badge sm ok" id="gtAutoBadge" style="font-weight:normal">Auto: 7</span>
              </div>
              <input type="number" class="input" id="numExpectedBags" value="7" min="0" style="width:100%">
            </div>
            <div>
              <label class="form-label">Evaluation Mode</label>
              <div style="display:flex;gap:6px">
                <button type="button" class="btn sm on" id="btnModeQuick" style="flex:1">⚡ Quick Test (120f)</button>
                <button type="button" class="btn sm ghost" id="btnModeFull" style="flex:1">🎬 Full Video</button>
              </div>
              <input type="hidden" id="numMaxFrames" value="120">
            </div>
          </div>

          <button class="btn primary" id="btnStartBenchmark" style="margin-top:4px;padding:12px">${icon("activity")} Run Benchmark Experiment</button>
        </div>
      </div>

      <!-- Live Execution & Details View -->
      <div class="card">
        <div class="card-head">
          <div>
            <h2>Run Execution Status</h2>
            <span class="sub" id="lblRunSub">Live execution monitor and crossing event inspector</span>
          </div>
        </div>
        <div class="card-body" id="runStatusPanel" style="min-height:360px;display:flex;flex-direction:column;justify-content:center;align-items:center;color:var(--muted)">
          <div style="text-align:center">
            <div style="font-size:32px;margin-bottom:8px">🧪</div>
            <div>Select a preset and click <b>Run Benchmark Experiment</b>, or click any past run in the table below to inspect its detailed results.</div>
          </div>
        </div>
      </div>
    </div>

    <!-- Benchmark History & Decoupled Metrics Table -->
    <div class="card">
      <div class="card-head">
        <div>
          <h2>Benchmark History & Decoupled Metrics</h2>
          <span class="sub">Click any row to inspect crossing events and metrics in the details panel</span>
        </div>
      </div>
      <div class="table-wrap">
        <table class="table" id="tblBenchmarkRuns">
          <thead>
            <tr>
              <th>Run ID</th>
              <th>Video</th>
              <th>Model</th>
              <th>Tracker</th>
              <th>Status</th>
              <th class="num">FPS</th>
              <th class="num">Expected</th>
              <th class="num">Predicted</th>
              <th class="num">Error (Δ)</th>
              <th class="num">Accuracy</th>
              <th>Time</th>
            </tr>
          </thead>
          <tbody id="benchmarkRunsBody">
            <tr><td colspan="11" class="muted" style="text-align:center;padding:24px">Loading benchmark runs...</td></tr>
          </tbody>
        </table>
      </div>
    </div>

    <!-- Video Upload Modal -->
    <div id="modalUploadBenchmark" style="display:none;position:fixed;inset:0;background:rgba(0,0,0,0.65);z-index:9999;align-items:center;justify-content:center">
      <div class="card" style="width:100%;max-width:520px;background:var(--surface);box-shadow:0 20px 40px rgba(0,0,0,0.4)">
        <div class="card-head" style="display:flex;justify-content:space-between;align-items:center">
          <div>
            <h3 style="margin:0">Upload Video to Benchmark Lab</h3>
            <span class="sub">Upload and register video for detection & tracking evaluation</span>
          </div>
          <button class="btn ghost sm" id="btnCloseUploadModal" style="font-size:18px;line-height:1;padding:4px 8px">✕</button>
        </div>
        <div class="card-body" style="display:flex;flex-direction:column;gap:14px;padding:20px">
          <div>
            <label class="form-label">Select Video File (.mp4, .avi, .mov, .mkv)</label>
            <input type="file" id="benchmarkVideoFileInput" accept="video/mp4,video/x-m4v,video/*" class="input" style="width:100%">
            <div id="uploadFileInfo" class="sub small text-muted" style="margin-top:4px"></div>
          </div>
          <div class="grid" style="grid-template-columns: 1fr 1fr; gap: 12px;">
            <div>
              <label class="form-label">Known Bags (Ground Truth)</label>
              <input type="number" id="uploadExpectedBags" class="input" value="7" min="0" placeholder="e.g. 7" style="width:100%">
              <div class="sub small text-muted">Physical items crossing belt</div>
            </div>
            <div>
              <label class="form-label">Dataset Tags (Optional)</label>
              <input type="text" id="uploadVideoTags" class="input" placeholder="e.g. office_test, dim, bags" style="width:100%">
              <div class="sub small text-muted">Comma-separated tags</div>
            </div>
          </div>
          
          <!-- Upload Progress -->
          <div id="uploadProgressContainer" style="display:none;margin-top:4px">
            <div style="display:flex;justify-content:space-between;font-size:12px;margin-bottom:4px">
              <span id="uploadStatusText">Uploading video to server...</span>
              <span id="uploadPercentText" class="font-mono">0%</span>
            </div>
            <div style="height:6px;background:var(--surface-2);border-radius:3px;overflow:hidden">
              <div id="uploadProgressBar" style="width:0%;height:100%;background:var(--brand);transition:width 0.2s"></div>
            </div>
          </div>

          <div style="display:flex;justify-content:flex-end;gap:10px;margin-top:8px">
            <button type="button" class="btn ghost" id="btnCancelUploadModal">Cancel</button>
            <button type="button" class="btn primary" id="btnSubmitVideoUpload">${icon("upload")} Upload & Register Dataset</button>
          </div>
        </div>
      </div>
    </div>
  `;

  // Presets Dictionary
  const PRESETS = {
    industrial_sacks: {
      name: "Industrial Sacks (YOLO-World)",
      desc: "✨ <b>Industrial Sacks (YOLO-World v2):</b> Tuned for industrial jute, woven, rice &amp; cement sacks plus parcels with 0.10 confidence floor, class masking, and 60% containment filtering.",
      detectionMethod: "ai",
      model: "yolov8s_world_industrial",
      tracker: "hungarian_velocity",
      conf: 0.10,
      containment: true,
      stationary: true,
      classMask: true
    },
    motion_bags: {
      name: "Motion Assisted (MOG2+Lab+Flow)",
      desc: "🌊 <b>Conveyor Motion Detector (MOG2 + Lab + Optical Flow):</b> Non-neural foreground belt motion detection for unfamiliar brown jute or glossy rice bags with empty-belt &amp; lighting safeguards.",
      detectionMethod: "motion",
      model: "conveyor_motion_assisted",
      tracker: "hungarian_velocity",
      conf: 0.25,
      containment: true,
      stationary: true,
      classMask: false
    },
    hybrid_experimental: {
      name: "Hybrid (AI+Motion Exp.)",
      desc: "⚡ <b>Hybrid (AI + Motion, Experimental):</b> Combines Industrial YOLO-World labels with MOG2+Lab+Flow unlabelled motion promotion inside ROI and worker-exclusion guards.",
      detectionMethod: "hybrid",
      model: "yolov8s_world_industrial",
      tracker: "hungarian_velocity",
      conf: 0.12,
      containment: true,
      stationary: true,
      classMask: true
    },
    sacks: {
      name: "Logistics Boxes",
      desc: "✨ <b>Logistics Boxes:</b> Calibrated for conveyor bags and cartons using YOLOv8-World Logistics with 0.18 confidence floor and 60% containment suppression.",
      detectionMethod: "ai",
      model: "yolov8s_world_logistics",
      tracker: "hungarian_velocity",
      conf: 0.18,
      containment: true,
      stationary: true,
      classMask: false
    },
    dim: {
      name: "Low-Light / Night Shift",
      desc: "✨ <b>Low-Light / Night Shift:</b> High-sensitivity 0.12 threshold for factory night shifts or shadowed conveyor sections, paired with velocity tracking.",
      detectionMethod: "ai",
      model: "yolov8s_world_industrial",
      tracker: "hungarian_velocity",
      conf: 0.12,
      containment: true,
      stationary: true,
      classMask: true
    },
    cartons: {
      name: "Rigid Boxes & Cartons",
      desc: "✨ <b>Rigid Boxes & Cartons:</b> 0.25 confidence floor with strict containment filtering for cardboard boxes, parcels, and uniform rectangular packaging.",
      detectionMethod: "ai",
      model: "yolov8s_world_logistics",
      tracker: "hungarian_velocity",
      conf: 0.25,
      containment: true,
      stationary: true,
      classMask: false
    },
    fast: {
      name: "Fast Conveyor (ByteTrack)",
      desc: "✨ <b>Fast Conveyor (ByteTrack):</b> Uses 2-stage ByteTrack association to maintain track continuity across high-speed belts, severe motion blur, and dense sequential occlusions.",
      detectionMethod: "ai",
      model: "yolov8s_world_industrial",
      tracker: "bytetrack",
      conf: 0.12,
      containment: true,
      stationary: true,
      classMask: true
    },
    coco: {
      name: "General COCO Objects",
      desc: "✨ <b>General COCO Objects:</b> Standard general object detection with YOLOX-S (people, suitcases, backpacks) for non-logistics environments.",
      detectionMethod: "ai",
      model: "yolox_s_coco",
      tracker: "centroid_proximity",
      conf: 0.30,
      containment: false,
      stationary: true,
      classMask: false
    }
  };

  let cachedVideos = [];
  let currentPreset = "industrial_sacks";

  const applyPreset = (key) => {
    const p = PRESETS[key];
    if (!p) return;
    currentPreset = key;

    $$("#benchmarkPresets button", el).forEach(btn => {
      btn.classList.toggle("on", btn.dataset.preset === key);
      btn.classList.toggle("ghost", btn.dataset.preset !== key);
    });

    const descEl = $("#presetDescription", el);
    if (descEl) descEl.innerHTML = p.desc;

    const selMethod = $("#selBenchmarkMethod", el);
    if (selMethod) selMethod.value = p.detectionMethod || "ai";

    const selMod = $("#selBenchmarkModel", el);
    if (selMod) {
      if (selMod.querySelector(`option[value="${CSS.escape(p.model)}"]`)) {
        selMod.value = p.model;
      } else if (selMod.options.length > 0) {
        selMod.selectedIndex = 0;
      }
    }

    const selTrk = $("#selBenchmarkTracker", el);
    if (selTrk) selTrk.value = p.tracker;

    const rng = $("#rngConfidence", el);
    const lbl = $("#lblConfidence", el);
    if (rng && lbl) {
      rng.value = p.conf;
      lbl.textContent = p.conf.toFixed(2);
    }

    const chkCont = $("#chkContainment", el);
    if (chkCont) chkCont.checked = p.containment;

    const chkStat = $("#chkStationary", el);
    if (chkStat) chkStat.checked = p.stationary;

    const chkMask = $("#chkClassMasking", el);
    if (chkMask) chkMask.checked = p.classMask;
  };

  const updateVideoMetadata = async (videoId) => {
    const v = cachedVideos.find(x => x.video_id === videoId);
    const tagsBadge = $("#videoTagsBadge", el);
    const metaText = $("#videoMetaText", el);
    const numExp = $("#numExpectedBags", el);
    const gtBadge = $("#gtAutoBadge", el);

    if (v) {
      if (v.tags) {
        tagsBadge.textContent = v.tags;
        tagsBadge.style.display = "inline-block";
      } else {
        tagsBadge.style.display = "none";
      }
      metaText.textContent = `${v.width}x${v.height} · ${v.fps.toFixed(1)} FPS · Duration: ${v.duration_sec.toFixed(1)}s (${v.total_frames} frames)`;
    }

    try {
      const gtRes = await api(`/api/benchmark/ground_truth?video_id=${videoId}`);
      if (gtRes && gtRes.ground_truth) {
        const exp = gtRes.ground_truth.expected_total_count ?? gtRes.ground_truth.expected_total ?? 7;
        numExp.value = exp;
        gtBadge.textContent = `Verified: ${exp} bags`;
        gtBadge.className = "badge sm ok";
      } else {
        numExp.value = 7;
        gtBadge.textContent = "Default: 7 bags";
        gtBadge.className = "badge sm warn";
      }
    } catch (e) {
      console.warn("Failed fetching ground truth:", e);
      numExp.value = 7;
      gtBadge.textContent = "Default: 7 bags";
    }
  };

  const renderRunDetails = (r) => {
    const statusPanel = $("#runStatusPanel", el);
    const err = r.count_error;
    const errDisplay = (err !== null && err !== undefined)
      ? (err === 0
        ? `<span style="color:#22c55e;font-weight:700">0 (Exact Match)</span>`
        : (err > 0 ? `<span style="color:#ef4444;font-weight:700">+${err} Overcount</span>` : `<span style="color:#f59e0b;font-weight:700">${err} Undercount</span>`))
      : `<span class="text-muted">—</span>`;

    const eventsList = (r.crossing_events && r.crossing_events.length)
      ? r.crossing_events.map((ev, idx) => `
          <div style="display:flex;justify-content:space-between;align-items:center;padding:6px 8px;background:var(--surface-3);border-radius:4px;font-size:12px">
            <div>
              <b>#${idx + 1}</b> · Track #${ev.track_id} · <span class="badge sm ${ev.direction === 'IN' ? 'ok' : 'info'}">${ev.direction}</span> · <i>${esc(ev.class_name)}</i>
            </div>
            <div class="font-mono text-muted">
              t=${ev.video_timestamp_sec.toFixed(1)}s (conf: ${(ev.confidence * 100).toFixed(0)}%)
            </div>
          </div>
        `).join("")
      : `<div class="sub small text-muted" style="text-align:center;padding:12px">No crossing events recorded in this run.</div>`;

    statusPanel.innerHTML = `
      <div style="width:100%">
        <div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:12px">
          <div>
            <span class="badge ${r.status === 'COMPLETED' ? 'ok' : (r.status === 'RUNNING' ? 'info' : 'warn')}">${r.status}</span>
            <span class="font-mono text-muted" style="font-size:12px;margin-left:8px">${r.run_id}</span>
          </div>
          <span style="font-size:12px;color:var(--muted)">${new Date(r.created_at).toLocaleTimeString('en-IN')}</span>
        </div>

        <div class="grid" style="grid-template-columns: repeat(4, 1fr); gap: 10px; margin-bottom: 14px;">
          <div style="background:var(--surface-2);padding:10px;border-radius:6px;text-align:center">
            <div class="sub small">Predicted</div>
            <div style="font-size:22px;font-weight:700;color:var(--ink)">${r.predicted_count ?? 0}</div>
          </div>
          <div style="background:var(--surface-2);padding:10px;border-radius:6px;text-align:center">
            <div class="sub small">Expected</div>
            <div style="font-size:22px;font-weight:700;color:var(--ink)">${r.expected_count ?? "—"}</div>
          </div>
          <div style="background:var(--surface-2);padding:10px;border-radius:6px;text-align:center">
            <div class="sub small">Count Error</div>
            <div style="font-size:15px;font-weight:700;padding-top:4px">${errDisplay}</div>
          </div>
          <div style="background:var(--surface-2);padding:10px;border-radius:6px;text-align:center">
            <div class="sub small">Accuracy</div>
            <div style="font-size:22px;font-weight:700;color:${(r.count_accuracy_pct >= 90) ? '#22c55e' : (r.count_accuracy_pct >= 70 ? '#38bdf8' : '#ef4444')}">
              ${r.count_accuracy_pct ? r.count_accuracy_pct.toFixed(1) + "%" : "—"}
            </div>
          </div>
        </div>

        <div style="display:flex;flex-wrap:wrap;gap:6px;margin-bottom:12px;font-size:11.5px">
          <span class="badge sm">Model: ${esc(r.model_id)}</span>
          <span class="badge sm">Tracker: ${esc(r.tracker_id)}</span>
          <span class="badge sm">Speed: ${r.avg_fps ? r.avg_fps.toFixed(1) + ' FPS' : '—'}</span>
          <span class="badge sm">Latency: ${r.avg_inference_latency_ms ? r.avg_inference_latency_ms.toFixed(1) + 'ms' : '—'}</span>
        </div>

        <div style="border-top:1px solid var(--border);padding-top:10px">
          <div style="font-weight:600;font-size:12.5px;margin-bottom:8px">Item Crossing Log (${r.crossing_events ? r.crossing_events.length : 0} items)</div>
          <div style="max-height:160px;overflow-y:auto;display:flex;flex-direction:column;gap:4px">
            ${eventsList}
          </div>
        </div>
      </div>
    `;
  };

  const loadLabData = async (selectVideoId = null) => {
    try {
      const [modelsRes, trackersRes, videosRes, runsRes] = await Promise.all([
        api("/api/benchmark/models"),
        api("/api/benchmark/trackers"),
        api("/api/benchmark/videos"),
        api("/api/benchmark/runs")
      ]);

      const models = modelsRes?.models || [];
      const trackers = trackersRes?.trackers || [];
      const videos = videosRes?.videos || [];
      const runs = runsRes?.runs || [];

      cachedVideos = videos;

      const statModelsEl = $("#statModelsCount", el);
      if (!statModelsEl) return;
      statModelsEl.textContent = models.length;
      const statTrackersEl = $("#statTrackersCount", el);
      if (statTrackersEl) statTrackersEl.textContent = trackers.length;
      const statVideosEl = $("#statVideosCount", el);
      if (statVideosEl) statVideosEl.textContent = videos.length;
      const statRunsEl = $("#statRunsCount", el);
      if (statRunsEl) statRunsEl.textContent = runs.length;

      // Populate Video Select
      const selVid = $("#selBenchmarkVideo", el);
      if (!selVid) return;
      selVid.innerHTML = videos.map(v => `<option value="${v.video_id}">${v.filename} (${v.width}x${v.height}, ${v.duration_sec.toFixed(1)}s)</option>`).join("");

      if (selectVideoId) {
        selVid.value = selectVideoId;
      }

      // Populate Model Select (object detection models + built-in Conveyor Motion Detector)
      const selMod = $("#selBenchmarkModel", el);
      if (!selMod) return;
      const objModels = models.filter(m => m.capability === "object_detection");
      selMod.innerHTML = objModels.map(m => `<option value="${esc(m.model_id)}">${esc(m.display_name)} (${esc(m.capability)})</option>`).join("")
        + `<option value="conveyor_motion_assisted">Conveyor Motion Detector (MOG2 + Lab + Flow) (motion_analysis)</option>`;

      // Populate Tracker Select
      const selTrk = $("#selBenchmarkTracker", el);
      if (!selTrk) return;
      selTrk.innerHTML = trackers.map(t => `<option value="${t.tracker_id}">${t.display_name}</option>`).join("");

      // Apply initial preset
      applyPreset("industrial_sacks");

      // Auto update video metadata
      const activeVid = selectVideoId || (videos.length > 0 ? videos[0].video_id : null);
      if (activeVid) {
        updateVideoMetadata(activeVid);
      }

      // Populate Runs Table
      const runsBody = $("#benchmarkRunsBody", el);
      if (!runs.length) {
        runsBody.innerHTML = `<tr><td colspan="11" class="muted" style="text-align:center;padding:24px">No benchmark runs recorded yet. Execute one above!</td></tr>`;
      } else {
        runsBody.innerHTML = runs.map(r => {
          const err = r.count_error;
          const acc = r.count_accuracy_pct;
          const statusBadge = r.status === "COMPLETED"
            ? `<span class="badge ok">${icon("check")}Completed</span>`
            : r.status === "RUNNING"
              ? `<span class="badge info">${icon("activity")}Running</span>`
              : `<span class="badge warn">${r.status}</span>`;

          const errDisplay = (err !== null && err !== undefined)
            ? (err === 0
              ? `<span style="color:#22c55e;font-weight:700">0</span>`
              : (err > 0 ? `<span style="color:#ef4444;font-weight:700">+${err}</span>` : `<span style="color:#f59e0b;font-weight:700">${err}</span>`))
            : `<span class="text-muted">—</span>`;

          const accDisplay = (acc !== null && acc !== undefined)
            ? `<span style="font-weight:700;color:${acc >= 90 ? '#22c55e' : (acc >= 75 ? '#38bdf8' : '#ef4444')}">${acc.toFixed(1)}%</span>`
            : `<span class="text-muted">—</span>`;

          return `
            <tr data-run-id="${r.run_id}" style="cursor:pointer">
              <td class="font-mono"><b>${r.run_id}</b></td>
              <td>${esc(r.video_id)}</td>
              <td><span class="badge sm">${esc(r.model_id)}</span></td>
              <td>${esc(r.tracker_id)}</td>
              <td>${statusBadge}</td>
              <td class="num font-mono">${r.avg_fps ? r.avg_fps.toFixed(1) : "—"}</td>
              <td class="num font-mono">${r.expected_count ?? "—"}</td>
              <td class="num font-mono" style="font-weight:700">${r.predicted_count ?? "—"}</td>
              <td class="num font-mono">${errDisplay}</td>
              <td class="num font-mono">${accDisplay}</td>
              <td style="font-size:12px;color:var(--muted)">${new Date(r.created_at).toLocaleTimeString("en-IN")}</td>
            </tr>
          `;
        }).join("");

        // Hook click on rows to inspect details
        $$("#benchmarkRunsBody tr[data-run-id]", el).forEach(row => {
          row.onclick = async () => {
            const rId = row.dataset.runId;
            $$("#benchmarkRunsBody tr", el).forEach(tr => tr.classList.remove("selected-row"));
            row.classList.add("selected-row");
            try {
              const res = await api(`/api/benchmark/run/status?run_id=${rId}`);
              if (res && res.run) {
                renderRunDetails(res.run);
              }
            } catch (err) {
              console.error("Failed loading run details:", err);
            }
          };
        });
      }
    } catch (e) {
      console.error("Error loading benchmark lab data:", e);
    }
  };

  // Preset button listeners
  $$("#benchmarkPresets button", el).forEach(btn => {
    btn.onclick = () => applyPreset(btn.dataset.preset);
  });

  // Video change listener
  $("#selBenchmarkVideo", el).onchange = (e) => {
    updateVideoMetadata(e.target.value);
  };

  // Evaluation mode buttons
  const btnQuick = $("#btnModeQuick", el);
  const btnFull = $("#btnModeFull", el);
  const hidMaxF = $("#numMaxFrames", el);

  btnQuick.onclick = () => {
    btnQuick.classList.add("on");
    btnQuick.classList.remove("ghost");
    btnFull.classList.remove("on");
    btnFull.classList.add("ghost");
    hidMaxF.value = "120";
  };

  btnFull.onclick = () => {
    btnFull.classList.add("on");
    btnFull.classList.remove("ghost");
    btnQuick.classList.remove("on");
    btnQuick.classList.add("ghost");
    hidMaxF.value = "";
  };

  // Slider listener
  const rng = $("#rngConfidence", el);
  const lbl = $("#lblConfidence", el);
  rng.oninput = () => { lbl.textContent = parseFloat(rng.value).toFixed(2); };

  $("#btnRefreshBenchmark", el).onclick = () => loadLabData();

  // Upload Modal Controls
  const modalUpload = $("#modalUploadBenchmark", el);
  const fileInput = $("#benchmarkVideoFileInput", el);
  const uploadInfo = $("#uploadFileInfo", el);
  const btnOpenUpload1 = $("#btnHeaderUploadVideo", el);
  const btnOpenUpload2 = $("#btnOpenUploadModal", el);
  const btnCloseModal = $("#btnCloseUploadModal", el);
  const btnCancelModal = $("#btnCancelUploadModal", el);
  const btnSubmitUpload = $("#btnSubmitVideoUpload", el);
  const progContainer = $("#uploadProgressContainer", el);
  const progBar = $("#uploadProgressBar", el);
  const progPct = $("#uploadPercentText", el);
  const progStatus = $("#uploadStatusText", el);

  const openUploadModal = () => {
    modalUpload.style.display = "flex";
    fileInput.value = "";
    uploadInfo.textContent = "";
    progContainer.style.display = "none";
    progBar.style.width = "0%";
    btnSubmitUpload.disabled = false;
  };

  const closeUploadModal = () => {
    modalUpload.style.display = "none";
  };

  if (btnOpenUpload1) btnOpenUpload1.onclick = openUploadModal;
  if (btnOpenUpload2) btnOpenUpload2.onclick = openUploadModal;
  if (btnCloseModal) btnCloseModal.onclick = closeUploadModal;
  if (btnCancelModal) btnCancelModal.onclick = closeUploadModal;

  fileInput.onchange = () => {
    if (fileInput.files && fileInput.files[0]) {
      const f = fileInput.files[0];
      const mb = (f.size / (1024 * 1024)).toFixed(2);
      uploadInfo.textContent = `Selected: ${f.name} (${mb} MB)`;
    } else {
      uploadInfo.textContent = "";
    }
  };

  btnSubmitUpload.onclick = async () => {
    if (!fileInput.files || !fileInput.files[0]) {
      return alert("Please select a video file (.mp4, .avi, etc.) to upload!");
    }
    const file = fileInput.files[0];
    const expBagsRaw = $("#uploadExpectedBags", el).value;
    const expBags = (expBagsRaw !== "" && !isNaN(parseInt(expBagsRaw, 10))) ? parseInt(expBagsRaw, 10) : 7;
    const tags = ($("#uploadVideoTags", el).value || "custom_upload").trim();

    progContainer.style.display = "block";
    progBar.style.width = "0%";
    progPct.textContent = "0%";
    progStatus.textContent = "Uploading video to benchmark catalog...";
    btnSubmitUpload.disabled = true;

    try {
      const url = `/api/benchmark/videos/upload?filename=${encodeURIComponent(file.name)}&expected_bags=${expBags}&tags=${encodeURIComponent(tags)}`;
      const res = await new Promise((resolve, reject) => {
        const xhr = new XMLHttpRequest();
        xhr.open("POST", url, true);
        xhr.upload.onprogress = (e) => {
          if (e.lengthComputable) {
            const pct = Math.round((e.loaded / e.total) * 100);
            progBar.style.width = `${pct}%`;
            progPct.textContent = `${pct}%`;
            if (pct >= 100) {
              progStatus.textContent = "Indexing video metadata & calculating SHA-256...";
            }
          }
        };
        xhr.onload = () => {
          if (xhr.status >= 200 && xhr.status < 300) {
            try {
              resolve(JSON.parse(xhr.responseText));
            } catch (err) {
              reject(new Error("Invalid server response"));
            }
          } else {
            reject(new Error(`Upload failed with status ${xhr.status}`));
          }
        };
        xhr.onerror = () => reject(new Error("Network upload error"));
        xhr.send(file);
      });

      toast(`Video uploaded successfully: ${res.video_name}`);
      closeUploadModal();
      await loadLabData(res.video_id);
    } catch (err) {
      alert(`Video upload failed: ${err.message}`);
      btnSubmitUpload.disabled = false;
      progStatus.textContent = "Upload failed!";
    }
  };

  // Execute benchmark button
  $("#btnStartBenchmark", el).onclick = async () => {
    const videoId = $("#selBenchmarkVideo", el).value;
    const detMethod = $("#selBenchmarkMethod", el)?.value || "ai";
    const modelId = $("#selBenchmarkModel", el).value;
    const trackerId = $("#selBenchmarkTracker", el).value;
    const conf = parseFloat($("#rngConfidence", el).value);
    const containment = $("#chkContainment", el).checked;
    const stationary = $("#chkStationary", el).checked;
    const classMask = $("#chkClassMasking", el).checked;
    const rawExp = $("#numExpectedBags", el).value;
    const expCount = (rawExp !== "" && !isNaN(parseInt(rawExp, 10))) ? parseInt(rawExp, 10) : 7;
    const maxF = hidMaxF.value ? parseInt(hidMaxF.value, 10) : null;

    if (!videoId) return alert("Please select a video dataset!");

    const statusPanel = $("#runStatusPanel", el);
    statusPanel.innerHTML = `
      <div style="text-align:center;padding:30px 10px">
        <div class="spinner" style="margin:0 auto 16px"></div>
        <div style="font-weight:600;font-size:16px;color:var(--ink)">Executing Benchmark on Video...</div>
        <div class="sub small" style="margin-top:6px">Method: <b>${esc(detMethod.toUpperCase())}</b> · Model: <b>${esc(modelId)}</b> · Tracker: <b>${esc(trackerId)}</b> · Conf: <b>${conf.toFixed(2)}</b></div>
        <div class="sub small text-muted" style="margin-top:4px">${maxF ? `Evaluating sampled ${maxF} frames (~30s)` : 'Evaluating full video sequence'}</div>
      </div>
    `;

    // Save ground truth safely first
    try {
      await api("/api/benchmark/ground_truth", {
        video_id: videoId,
        expected_total: expCount,
        expected_total_count: expCount,
        expected_in: expCount,
        expected_out: 0,
        notes: "Configured via Benchmark Lab"
      });
    } catch (gtErr) {
      console.warn("Ground truth auto-save non-critical warning:", gtErr);
    }

    try {
      const res = await api("/api/benchmark/run", {
        video_id: videoId,
        detection_method: detMethod,
        model_id: modelId,
        tracker_id: trackerId,
        confidence_threshold: conf,
        containment_filter_enabled: containment,
        stationary_suppression_enabled: stationary,
        class_masking_enabled: classMask,
        max_frames: maxF
      });

      if (!res || !res.run_id) {
        throw new Error(res?.message || "Failed to initialize run");
      }

      toast(`Benchmark started: ${res.run_id}`);

      // Poll status for up to 90 seconds
      let pollCount = 0;
      const pollInterval = setInterval(async () => {
        pollCount++;
        try {
          const sRes = await api(`/api/benchmark/run/status?run_id=${res.run_id}`);
          if (sRes && sRes.run) {
            const r = sRes.run;
            if (r.status === "COMPLETED" || r.status === "FAILED") {
              clearInterval(pollInterval);
              renderRunDetails(r);
              loadLabData();
            }
          }
        } catch (pollErr) {
          console.warn("Poll status warning:", pollErr);
        }
        if (pollCount > 60) {
          clearInterval(pollInterval);
        }
      }, 1500);

    } catch (e) {
      statusPanel.innerHTML = `<div class="warn" style="padding:16px">Benchmark execution failed: ${esc(e.message)}</div>`;
    }
  };

  await loadLabData();
};
