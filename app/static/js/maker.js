// The "paste a link / upload a video" box plus live job progress. Used on Home, All videos and creator pages.
import { api, icon, esc, h, toast, fmtBytes } from "./ui.js";
import { store, go } from "./app.js";

const STAGES = ["Downloading", "Transcribing", "AI picking", "Downloading clips", "Rendering"];
let sessionOptions = null;   // remembered while the app is open

export function mountMaker(el, { heading = "What do you want to clip today?", creatorId = null, lockCreator = false, onJobDone } = {}) {
  const b = store.boot;
  const opts = sessionOptions || { ...b.clip_options };
  const root = h(`<div class="card hero">
    ${heading ? `<h2>${esc(heading)}</h2>` : ""}
    <div class="maker-row">
      <input class="input" data-link placeholder="Paste a YouTube, Twitch or Kick video link" aria-label="Video link">
      ${lockCreator ? "" : `<select class="select" data-creator aria-label="Creator">
        <option value="">No creator</option>
        ${b.creators.map((c) => `<option value="${c.id}" ${c.id === creatorId ? "selected" : ""}>${esc(c.name)}</option>`).join("")}
      </select>`}
      <div class="popwrap"><button class="btn btn-lg" data-opts>${icon("sliders")}Options</button></div>
      <button class="btn btn-lg" data-upload>${icon("upload")}Upload video</button>
      <button class="btn btn-primary btn-lg" data-go>${icon("scissors")}Make clips</button>
    </div>
    <div class="drop" data-drop>${icon("upload")} or drop a video file here</div>
    <div class="ytpause hidden" data-ytpause></div>
    <input type="file" accept="video/*,.mkv,.mov,.webm,.mp4" hidden data-file>
    <div class="jobs" data-jobs></div>
  </div>`);
  el.append(root);
  const q = (s) => root.querySelector(s);
  const creator = () => (lockCreator ? creatorId : Number(q("[data-creator]").value) || null);
  const uploads = new Map();   // local upload progress cards
  let seen = new Map();

  // ---- options popover ----
  q("[data-opts]").addEventListener("click", (e) => {
    e.stopPropagation();
    const wrap = q(".popwrap");
    const old = wrap.querySelector(".popover");
    if (old) { old.remove(); return; }
    const p = h(`<div class="popover">
      <label class="field">Number of clips<input class="input" type="number" min="1" max="30" data-k="clips" value="${opts.clips}"></label>
      <label class="field">Layout<select class="select" data-k="layout">
        ${["blur", "zoom", "crop"].map((l) => `<option ${opts.layout === l ? "selected" : ""} value="${l}">${{ blur: "Blur (whole frame)", zoom: "Zoom (gameplay)", crop: "Crop (fill)" }[l]}</option>`).join("")}</select></label>
      <label class="field">Min length (s)<input class="input" type="number" min="5" max="180" data-k="min" value="${opts.min}"></label>
      <label class="field">Max length (s)<input class="input" type="number" min="5" max="180" data-k="max" value="${opts.max}"></label>
      <div class="full row"><label class="switch"><input type="checkbox" data-k="captions" ${opts.captions ? "checked" : ""}><span></span></label><span class="grow">Captions</span>
        <select class="select" data-k="caption_style" style="width:130px">${["yellow", "green", "orange", "white"].map((c) => `<option ${opts.caption_style === c ? "selected" : ""} value="${c}">${c[0].toUpperCase() + c.slice(1)} highlight</option>`).join("")}</select></div>
      <div class="full row"><label class="switch"><input type="checkbox" data-k="hook" ${opts.hook ? "checked" : ""}><span></span></label><span>Hook text at the top</span></div>
      <label class="field full">Language<input class="input" data-k="language" placeholder="Auto-detect (or en, hi, es…)" value="${esc(opts.language || "")}"></label>
    </div>`);
    p.addEventListener("click", (ev) => ev.stopPropagation());
    p.addEventListener("input", (ev) => {
      const k = ev.target.dataset.k;
      if (!k) return;
      opts[k] = ev.target.type === "checkbox" ? ev.target.checked : ev.target.type === "number" ? Number(ev.target.value) : ev.target.value;
      sessionOptions = opts;
    });
    wrap.append(p);
    const close = (ev) => { if (!p.contains(ev.target)) { p.remove(); document.removeEventListener("click", close); } };
    setTimeout(() => document.addEventListener("click", close), 0);
  });

  // ---- link ----
  async function submit(extra) {
    const btn = q("[data-go]");
    btn.disabled = true;
    try {
      const r = await api("/api/jobs", { method: "POST", body: { ...extra, creator_id: creator(), options: opts } });
      if (r.youtube_paused_seconds) toast(`YouTube downloads are paused for ${fmtClock(r.youtube_paused_seconds)}. This video starts after that - or upload the file instead.`);
      poll();
    } catch (e) { toast(e.message, true); }
    finally { btn.disabled = false; }
  }
  q("[data-go]").addEventListener("click", () => {
    const link = q("[data-link]").value.trim();
    if (!link) { q("[data-link]").focus(); toast("Paste a video link first, or upload a file.", true); return; }
    submit({ link }).then(() => { q("[data-link]").value = ""; });
  });
  q("[data-link]").addEventListener("keydown", (e) => { if (e.key === "Enter") q("[data-go]").click(); });

  // ---- upload (chunked) ----
  q("[data-upload]").addEventListener("click", () => q("[data-file]").click());
  q("[data-drop]").addEventListener("click", () => q("[data-file]").click());
  q("[data-file]").addEventListener("change", (e) => { [...e.target.files].forEach(upload); e.target.value = ""; });
  const drop = q("[data-drop]");
  ["dragenter", "dragover"].forEach((ev) => drop.addEventListener(ev, (e) => { e.preventDefault(); drop.classList.add("over"); }));
  ["dragleave", "drop"].forEach((ev) => drop.addEventListener(ev, (e) => { e.preventDefault(); drop.classList.remove("over"); }));
  drop.addEventListener("drop", (e) => [...e.dataTransfer.files].forEach(upload));

  async function upload(file) {
    if (!/^video\//.test(file.type) && !/\.(mp4|mkv|mov|webm|avi|m4v|flv|ts)$/i.test(file.name)) { toast(`${file.name} doesn't look like a video file.`, true); return; }
    const key = Math.random().toString(36).slice(2);
    const u = { name: file.name, pct: 0, abort: false };
    uploads.set(key, u);
    renderJobs();
    try {
      const init = await api("/api/uploads", { method: "POST", body: { name: file.name, size: file.size } });
      let offset = 0;
      while (offset < file.size) {
        if (u.abort) throw new Error("cancelled");
        const chunk = file.slice(offset, offset + init.chunk_size);
        let tries = 0;
        for (;;) {
          try {
            const r = await fetch(`/api/uploads/${init.id}?offset=${offset}`, { method: "PUT", body: chunk });
            if (r.status === 409) { offset = (await r.json()).received; break; }
            if (!r.ok) throw new Error((await r.json()).error || "Upload failed");
            offset = (await r.json()).received;
            break;
          } catch (err) {
            if (++tries >= 4) throw err;
            await new Promise((res) => setTimeout(res, 1000 * tries));
          }
        }
        u.pct = offset / file.size * 100;
        u.detail = `${fmtBytes(offset)} of ${fmtBytes(file.size)}`;
        renderJobs();
      }
      const done = await api(`/api/uploads/${init.id}/finish`, { method: "POST" });
      uploads.delete(key);
      await submit({ upload_path: done.path });
    } catch (e) {
      uploads.delete(key);
      if (e.message !== "cancelled") toast(`Upload failed: ${e.message}`, true);
    }
    renderJobs();
  }

  // ---- jobs ----
  let jobs = [];
  const dismissed = new Set();
  function renderJobs() {
    const box = q("[data-jobs]");
    const cards = [];
    for (const [key, u] of uploads) {
      cards.push(`<div class="job"><div class="top">${icon("upload")}<span class="name grow">Uploading ${esc(u.name)}</span>
        <button class="btn btn-sm btn-ghost" data-abort="${key}">Cancel</button></div>
        <div class="progress"><div style="width:${u.pct}%"></div></div><div class="small mute" style="margin-top:6px">${esc(u.detail || "Starting…")}</div></div>`);
    }
    for (const j of jobs) {
      if (dismissed.has(j.id)) continue;
      const isUrl = /^https?:|youtube|twitch|kick/i.test(j.label || "");
      const stages = j.kind === "rerender" ? (j.stage === "Downloading" ? ["Downloading", "Rendering"] : ["Rendering"])
        : STAGES.filter((s) => isUrl || !s.startsWith("Downloading"));
      const ci = stages.indexOf(j.stage);
      const steps = stages.map((s, i) => `<span class="${j.status === "done" || (ci >= 0 && i < ci) ? "done" : i === ci && j.status === "running" ? "cur" : ""}">${s}</span>`).join("");
      const indet = j.status === "queued" || (j.status === "running" && (j.stage === "AI picking" || j.stage === "Starting" || j.progress == null));
      const r = j.result || {};
      const times = j.status === "done" && r.timings ? `<div class="small mute" style="margin-top:6px">${icon("clock")} ${Object.entries(r.timings).map(([k, v]) => `${esc(k[0].toUpperCase() + k.slice(1))} <b>${fmtSecs(v)}</b>`).join(" · ")}${r.total && !("Total" in r.timings) ? ` · total <b>${fmtSecs(r.total)}</b>` : ""}${r.transcript_method ? `<br>Transcript: ${esc(r.transcript_method)}` : ""}${r.encoder ? ` · Encoder: ${esc(r.encoder)}` : ""}</div>` : "";
      const pct = j.status === "done" ? 100 : stageOverall(stages, j);
      if (j.status === "failed") {
        cards.push(`<div class="job failed"><div class="top">${icon("alert")}<span class="name grow">${esc(j.label || "Job")}</span>
          ${j.bot_check ? `<button class="btn btn-sm" data-uploadinstead>${icon("upload")}Upload the file instead</button>` : ""}
          <button class="btn btn-sm btn-ghost" data-dismiss="${j.id}">Dismiss</button></div><div class="err">${esc(j.error || "Failed")}</div></div>`);
        continue;
      }
      cards.push(`<div class="job"><div class="top">${icon(j.status === "done" ? "check" : "scissors")}
        <span class="name grow">${esc(j.label || "Job")}</span>
        ${j.status === "done" ? `<a class="btn btn-sm" href="/app/videos#video-${j.video_id}">View clips</a><button class="btn btn-sm btn-ghost" data-dismiss="${j.id}">Dismiss</button>` :
          j.status === "cancelled" ? `<span class="badge">Cancelled</span>` :
          `<span class="small mute nowrap">${j.status === "queued" ? (j.youtube_wait ? `Waiting for the YouTube pause · <span data-ytclock>${fmtClock(j.youtube_wait)}</span>` : "Waiting for the previous video…") : esc(j.detail || "")}</span>
           <button class="btn btn-sm btn-ghost btn-danger" data-cancel="${j.id}">${icon("x")}Cancel</button>`}</div>
        <div class="steps">${steps}</div>
        <div class="progress ${indet && j.status !== "done" ? "indet" : ""}"><div style="width:${pct}%"></div></div>${times}</div>`);
    }
    box.innerHTML = cards.join("");
    box.querySelectorAll("[data-cancel]").forEach((x) => x.onclick = async () => {
      x.disabled = true;
      try { await api(`/api/jobs/${x.dataset.cancel}/cancel`, { method: "POST" }); poll(); } catch (e) { toast(e.message, true); }
    });
    box.querySelectorAll("[data-uploadinstead]").forEach((x) => x.onclick = () => q("[data-file]").click());
    box.querySelectorAll("[data-dismiss]").forEach((x) => x.onclick = () => { dismissed.add(Number(x.dataset.dismiss)); renderJobs(); });
    box.querySelectorAll("[data-abort]").forEach((x) => x.onclick = () => { const u = uploads.get(x.dataset.abort); if (u) u.abort = true; });
  }

  // ---- YouTube pause (after a "confirm you're not a bot" block) ----
  let ytLeft = 0, ytTick = null;
  function renderPause() {
    const el = q("[data-ytpause]");
    el.classList.toggle("hidden", ytLeft <= 0);
    if (ytLeft <= 0) { clearInterval(ytTick); ytTick = null; return; }
    if (!el.firstChild) {
      el.innerHTML = `${icon("alert")}<span class="grow">YouTube asked to confirm this computer isn't a bot, so YouTube downloads are paused. They resume in <b data-ytclock></b>.</span>
        <button class="btn btn-sm" data-ytupload>${icon("upload")}Upload the file instead</button>`;
      el.querySelector("[data-ytupload]").onclick = () => q("[data-file]").click();
    }
    root.querySelectorAll("[data-ytclock]").forEach((c) => (c.textContent = fmtClock(ytLeft)));
  }
  async function checkPause() {
    try { ytLeft = (await api("/api/youtube/status")).seconds_left; } catch (e) { return; }
    renderPause();
    if (ytLeft > 0 && !ytTick) ytTick = setInterval(() => { ytLeft = Math.max(0, ytLeft - 1); renderPause(); if (!ytLeft) poll(); }, 1000);
  }

  let timer = null;
  async function poll() {
    clearTimeout(timer);
    checkPause();
    try {
      let list = await api("/api/jobs?active=1&limit=30");
      list = list.filter((j) => (j.kind === "make_clips" || j.kind === "rerender") && (!lockCreator || j.creator_id === creatorId));
      // keep failed jobs visible until dismissed (they drop out of the "active" list after 20s)
      // ...and finished jobs too, so their time breakdown stays readable
      for (const j of jobs) if ((j.status === "failed" || (j.status === "done" && j.result && j.result.timings)) && !list.some((x) => x.id === j.id)) list.push(j);
      for (const j of list) {
        const prev = seen.get(j.id);
        if (prev && prev !== "done" && j.status === "done" && onJobDone) onJobDone(j);
        seen.set(j.id, j.status);
      }
      jobs = list.sort((a, b) => a.id - b.id);
      renderJobs();
    } catch (e) { /* app closed? keep trying */ }
    const busy = jobs.some((j) => j.status === "queued" || j.status === "running") || uploads.size;
    timer = setTimeout(poll, busy ? 1200 : 4000);
  }
  poll();
  return () => { clearTimeout(timer); clearInterval(ytTick); };
}

function stageOverall(stages, j) {
  const i = Math.max(0, stages.indexOf(j.stage));
  const within = (j.progress || 0) / 100;
  return Math.round(((i + within) / stages.length) * 100);
}

function fmtSecs(t) {
  t = Number(t || 0);
  return t < 60 ? `${t.toFixed(1)}s` : `${Math.floor(t / 60)}m ${String(Math.floor(t % 60)).padStart(2, "0")}s`;
}

function fmtClock(sec) {
  sec = Math.max(0, Math.round(sec));
  return `${Math.floor(sec / 60)}:${String(sec % 60).padStart(2, "0")}`;
}
