// App shell: sidebar, top bar, AI banner, notifications, routing.
import { api, icon, esc, h, toast, ago, creatorColor, initials } from "./ui.js";

export const store = { boot: null, listeners: new Set() };
const $ = (s) => document.querySelector(s);

const ROUTES = [
  [/^\/app\/?(home)?$/, "home"],
  [/^\/app\/videos$/, "videos"],
  [/^\/app\/creators\/(\d+)$/, "creator"],
  [/^\/app\/usage$/, "usage"],
  [/^\/app\/settings(?:\/(\w+))?$/, "settings"],
];

let cleanup = null;
let routeToken = 0;

export function go(path) {
  if (path === location.pathname + location.hash) return;
  history.pushState({}, "", path);
  route();
}

export function setHeader(title, sub = "") {
  $("#topbar .tt").innerHTML = `<h1>${esc(title)}</h1>${sub ? `<div class="sub">${sub}</div>` : ""}`;
  document.title = `${title} · ${store.boot?.app_name || "PeakCut"}`;
}

async function route() {
  const token = ++routeToken;
  if (cleanup) { try { cleanup(); } catch (e) { /* ignore */ } cleanup = null; }
  const path = location.pathname;
  let name = "home", params = [];
  for (const [re, n] of ROUTES) { const m = path.match(re); if (m) { name = n; params = m.slice(1); break; } }
  if (!ROUTES.some(([re]) => re.test(path))) { history.replaceState({}, "", "/app/home"); }
  renderSide();
  const el = $("#content");
  el.scrollTop = 0;
  el.innerHTML = "";
  const mod = await import(`./pages/${name}.js`);
  if (token !== routeToken) return;
  try {
    cleanup = (await mod.render(el, params)) || null;
  } catch (e) {
    el.innerHTML = `<div class="card"><b>Couldn't load this page.</b><div class="mute">${esc(e.message)}</div></div>`;
  }
}

// ---------- sidebar ----------
function renderSide() {
  const b = store.boot;
  if (!b) return;
  const path = location.pathname;
  const act = (p) => (path === p || (p === "/app/home" && path === "/app") ? "active" : "");
  const ai = b.ai;
  $("#side").innerHTML = `
    <div class="brand">
      <img class="brand-logo" src="/static/logo.svg" alt="">
      <span class="brand-name hide-c">${esc(b.app_name)}</span>
      <button class="collapse" id="collapse" title="Collapse sidebar" aria-label="Collapse sidebar">${icon("chevL")}</button>
    </div>
    <nav class="nav">
      <a href="/app/home" class="${act("/app/home")}" title="Home">${icon("home")}<span class="hide-c">Home</span></a>
      <a href="/app/videos" class="${act("/app/videos")}" title="All videos">${icon("film")}<span class="hide-c">All videos</span><span class="count hide-c">${b.videos}</span></a>
    </nav>
    <div class="side-label hide-c">Creators</div>
    <nav class="nav creators-nav">
      ${b.creators.map((c) => `<a href="/app/creators/${c.id}" class="${act("/app/creators/" + c.id)}" title="${esc(c.name)}">
        <span class="dot ${c.status === "recording" ? "rec" : ""}" style="${c.status === "recording" ? "" : `background:${creatorColor(c.id)}`}"></span>
        <span class="hide-c" style="overflow:hidden;text-overflow:ellipsis">${esc(c.name)}</span>
        ${c.status === "recording" ? `<span class="count hide-c" style="background:#ef4444">LIVE</span>` : ""}</a>`).join("")}
      <button class="navbtn" id="new-creator" title="New creator">${icon("plus")}<span class="hide-c">New creator</span></button>
    </nav>
    <div class="side-bottom">
      <a class="side-card" href="/app/settings/ai" title="AI settings">
        <span class="status-dot ${ai.ready ? "ok" : "warn"}"></span>
        <div class="hide-c" style="min-width:0"><div class="t">AI · ${ai.ready ? esc(ai.label.split(" (")[0]) + " ✓" : "Not set up"}</div>
        <div class="s">${ai.ready ? esc(ai.model || "") : "Clips are picked by loudness"}</div></div>
      </a>
      <a class="side-card" href="/app/settings" title="Settings">
        <span class="avatar">${initials(b.app_name).slice(0, 1)}</span>
        <div class="hide-c" style="min-width:0"><div class="t">Settings</div><div class="s">AI key, connected apps</div></div>
      </a>
    </div>`;
  $("#collapse").onclick = () => {
    const c = $("#shell").classList.toggle("collapsed");
    try { localStorage.setItem("pc-collapsed", c ? "1" : ""); } catch (e) { /* ignore */ }
  };
  $("#new-creator").onclick = async () => (await import("./pages/creator.js")).newCreatorModal();
}

// ---------- top bar ----------
function renderTopbar() {
  const b = store.boot;
  const links = (b.header_links || []).map((l) => {
    const ic = /github/i.test(l.url) ? "github" : /instagram/i.test(l.url) ? "instagram" : "external";
    return `<a class="btn btn-sm" href="${esc(l.url)}" target="_blank" rel="noopener">${icon(ic)}${esc(l.label)}</a>`;
  }).join("");
  $("#topbar .right").innerHTML = `${links}
    <div class="bell" style="position:relative">
      <button class="btn btn-icon btn-ghost" id="bell" aria-label="Notifications">${icon("bell")}</button>
      ${b.unread ? `<span class="badge-n">${b.unread > 99 ? "99+" : b.unread}</span>` : ""}
    </div>`;
  $("#bell").onclick = toggleNotifications;
}

function renderBanner() {
  const b = store.boot;
  $("#banner").innerHTML = b.ai.ready ? "" : `<div class="banner">${icon("sparkle")}
    <div>Add your AI key to let the AI pick clips and write titles. Until then, clips are picked by loudness.</div>
    <a class="btn btn-primary btn-sm" href="/app/settings/ai">${icon("key")}Add AI key</a></div>`;
}

async function toggleNotifications(e) {
  e.stopPropagation();
  const wrap = $("#bell").parentElement;
  const open = wrap.querySelector(".dropdown");
  if (open) { open.remove(); return; }
  const dd = h(`<div class="dropdown"><div class="card-h" style="padding:12px 14px 0;margin-bottom:6px"><h2>Notifications</h2></div><div class="list"><div class="empty">Loading…</div></div></div>`);
  wrap.append(dd);
  const list = await api("/api/notifications");
  const kinds = { job_done: ["check", "ok"], job_failed: ["alert", "bad"], posted: ["send", "ok"], post_failed: ["alert", "bad"], ai_error: ["key", "bad"] };
  dd.querySelector(".list").innerHTML = list.length ? list.map((n) => {
    const [ic, cls] = kinds[n.kind] || ["info", ""];
    return `<div class="notif ${n.read ? "" : "unread"}" data-link="${esc(n.link || "")}"><div class="ni ${cls}">${icon(ic)}</div>
      <div style="min-width:0"><div style="font-weight:600">${esc(n.title)}</div>${n.body ? `<div class="small mute" style="overflow-wrap:anywhere">${esc(n.body)}</div>` : ""}
      <div class="small mute">${ago(n.at)}</div></div></div>`;
  }).join("") : `<div class="empty">${icon("bell")}<div>No notifications yet.</div></div>`;
  dd.querySelectorAll(".notif").forEach((n) => n.addEventListener("click", () => { dd.remove(); if (n.dataset.link) go(n.dataset.link); }));
  if (store.boot.unread) { await api("/api/notifications/read", { method: "POST" }); store.boot.unread = 0; renderTopbar(); }
  const close = (ev) => { if (!dd.contains(ev.target)) { dd.remove(); document.removeEventListener("click", close); } };
  setTimeout(() => document.addEventListener("click", close), 0);
}

function applyTheme(t) {
  if (t && t !== "system") document.documentElement.dataset.theme = t; else delete document.documentElement.dataset.theme;
  try { localStorage.setItem("pc-theme", t || "system"); } catch (e) { /* ignore */ }
}

// ---------- data ----------
let lastUnread = null;
export async function refreshBoot() {
  const prev = store.boot;
  const b = await api("/api/bootstrap");
  store.boot = b;
  applyTheme(b.theme);
  const sideKey = JSON.stringify([b.app_name, b.videos, b.creators.map((c) => [c.id, c.name, c.status]), b.ai.ready, b.ai.label, b.ai.model]);
  if (!prev || sideKey !== store.sideKey) { store.sideKey = sideKey; renderSide(); }
  if (!prev || prev.unread !== b.unread || JSON.stringify(prev.header_links) !== JSON.stringify(b.header_links)) renderTopbar();
  if (!prev || prev.ai.ready !== b.ai.ready) renderBanner();
  if (lastUnread !== null && b.unread > lastUnread) {
    const list = await api("/api/notifications");
    const n = list.find((x) => !x.read);
    if (n) toast(n.title + (n.body ? ` — ${n.body}` : ""), /failed|error/.test(n.kind));
  }
  lastUnread = b.unread;
  store.listeners.forEach((f) => f(b));
  return b;
}

let serverDown = false;
function updateServerBanner(down) {
  const sb = $("#server-banner");
  if (!sb) return;
  sb.innerHTML = down ? `<div class="banner banner-bad">${icon("alert")}<div>PeakCut stopped — start run.bat again</div></div>` : "";
}

async function pollHealth() {
  try {
    const res = await fetch("/api/health", { cache: "no-store" });
    if (res.ok) {
      if (serverDown) {
        serverDown = false;
        updateServerBanner(false);
        refreshBoot().catch(() => {});
      }
      return;
    }
  } catch (e) {
    // server unreachable
  }
  if (!serverDown) {
    serverDown = true;
    updateServerBanner(true);
  }
}

async function start() {
  try { if (localStorage.getItem("pc-collapsed") || window.innerWidth < 900) $("#shell").classList.add("collapsed"); } catch (e) { /* ignore */ }
  $("#topbar").innerHTML = `<div class="tt"></div><div class="right"></div>`;
  setInterval(pollHealth, 2500);
  try { await refreshBoot(); }
  catch (e) {
    serverDown = true;
    updateServerBanner(true);
    $("#content").innerHTML = `<div class="card">${esc(e.message)}</div>`;
    return;
  }
  document.addEventListener("click", (e) => {
    const a = e.target.closest("a[href^='/app']");
    if (a && !a.target && !e.ctrlKey && !e.metaKey && e.button === 0) { e.preventDefault(); go(a.getAttribute("href")); }
  });
  window.addEventListener("popstate", route);
  setInterval(() => { if (!serverDown) refreshBoot().catch(() => {}); }, 4000);
  route();
}

start();
