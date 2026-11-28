// Video groups + clip grid with selection, player, editor, download, duplicate, delete, post.
import { api, icon, esc, h, empty, fmtDur, toast, modal, confirmBox, platformLabel } from "./ui.js";
import { refreshBoot } from "./app.js";

export function mountLibrary(el, { creatorId = null, emptyHtml } = {}) {
  const root = h(`<div><div data-groups></div><div data-bulk></div></div>`);
  el.append(root);
  const selected = new Set();
  let videos = [];
  let firstLoad = true;
  let lastKey = "";

  async function load(force = false) {
    let list;
    try { list = await api(`/api/videos${creatorId ? `?creator_id=${creatorId}` : ""}`); } catch (e) { return; }
    if (!root.isConnected) return;
    const key = JSON.stringify(list);
    if (!force && key === lastKey) return;   // nothing changed: don't disturb playing previews
    lastKey = key;
    videos = list;
    const ids = new Set(list.flatMap((v) => v.clips.map((c) => c.id)));
    [...selected].forEach((id) => { if (!ids.has(id)) selected.delete(id); });
    draw();
    if (firstLoad) { firstLoad = false; jumpToHash(); }
  }

  function jumpToHash() {
    const id = location.hash.slice(1);
    if (!id) return;
    const t = root.querySelector(`#${CSS.escape(id)}`);
    if (t) { t.scrollIntoView({ block: "center", behavior: "smooth" }); t.style.outline = "2px solid var(--accent)"; setTimeout(() => (t.style.outline = ""), 2500); }
  }

  function draw() {
    const g = root.querySelector("[data-groups]");
    if (!videos.length) {
      g.innerHTML = `<div class="card" style="margin-top:18px">${emptyHtml || empty("film", "No videos yet", "Paste a link or upload a video above - your clips will show up here.")}</div>`;
      drawBulk();
      return;
    }
    g.innerHTML = videos.map(groupHtml).join("");
    g.querySelectorAll("[data-vid]").forEach((card) => wireGroup(card, videos.find((v) => v.id === Number(card.dataset.vid))));
    drawBulk();
  }

  function groupHtml(v) {
    const meta = [v.duration ? `${fmtDur(v.duration)} long` : null, `${v.clips.length} clip${v.clips.length === 1 ? "" : "s"}`,
      v.made_seconds ? `made in ${fmtDur(v.made_seconds)}` : null].filter(Boolean).join(" · ");
    const allSel = v.clips.length && v.clips.every((c) => selected.has(c.id));
    return `<div class="card vgroup" id="video-${v.id}" data-vid="${v.id}">
      <div class="vhead">
        <div class="vthumb" style="${v.thumb_url ? `background-image:url('${v.thumb_url}')` : ""}">${v.duration ? `<span class="dur">${fmtDur(v.duration)}</span>` : ""}</div>
        <div class="vmeta grow" style="min-width:0">
          <div class="row" style="gap:8px">${v.live ? `<span class="badge rec">LIVE recording</span>` : ""}${v.creator ? `<span class="badge">${esc(v.creator)}</span>` : ""}
            ${v.job ? `<span class="badge acc">${esc(v.job.stage)}${v.job.stage === "Rendering" && v.job.detail ? " " + esc(v.job.detail) : ""}…</span>` : ""}</div>
          <h3 style="margin-top:4px">${esc(v.title || "Untitled video")}</h3>
          <div class="mute small">${v.channel ? esc(v.channel) + " · " : ""}${meta}${v.source_url ? ` · <a class="link" href="${esc(v.source_url)}" target="_blank" rel="noopener">source</a>` : ""}</div>
        </div>
        <div class="row" style="gap:6px">
          ${v.clips.length ? `<label class="btn btn-sm" title="Select all clips"><input type="checkbox" class="chk" data-selall ${allSel ? "checked" : ""}>Select</label>
          <a class="btn btn-sm" href="/api/videos/${v.id}/zip" download title="Download all as zip">${icon("download")}Download all</a>` : ""}
          <button class="btn btn-sm btn-ghost btn-danger btn-icon" data-delvideo title="Delete video and its clips">${icon("trash")}</button>
        </div>
      </div>
      ${v.picked_by_ai === false && v.clips.length ? `<div class="vnote">${icon("info")}<span>The AI was unavailable, so clips were picked by loudness only.${v.ai_note && v.ai_note.includes("(") ? ` <span class="small">${esc(v.ai_note.slice(v.ai_note.indexOf("(")))}</span>` : ""}</span></div>` : ""}
      ${v.clips.length ? `<div class="clips">${v.clips.map(clipHtml).join("")}</div>`
        : `<div class="mute small" style="margin-top:12px">${v.job ? "Clips will appear here as they're rendered." : "No clips in this video."}</div>`}
    </div>`;
  }

  function clipHtml(c) {
    const posted = c.posts.filter((p) => p.status === "posted");
    const queued = c.posts.filter((p) => p.status === "queued");
    return `<div class="clip ${selected.has(c.id) ? "sel" : ""}" id="clip-${c.id}" data-cid="${c.id}">
      <div class="cthumb" data-play style="${c.thumb_url ? `background-image:url('${c.thumb_url}')` : ""}">
        <span class="score ${c.score >= 80 ? "hi" : ""}">${c.score ?? "–"}</span><span class="cdur">${fmtDur(c.duration)}</span>
        <div class="play"><div>${icon("play")}</div></div>
        ${c.hook ? `<div class="chook">${esc(c.hook)}</div>` : ""}
      </div>
      <div class="cbody"><div class="ct" title="${esc(c.title)}">${esc(c.title)}</div>
        <div class="cr" title="${esc(c.reason || "")}">${esc(c.category || "")}${c.reason ? " · " + esc(c.reason) : ""}</div>
        ${posted.length || queued.length ? `<div class="row" style="gap:4px;margin-top:6px">${posted.map((p) => `<span class="badge ok">${platformLabel[p.platform] || p.platform} ✓</span>`).join("")}${queued.map((p) => `<span class="badge">${platformLabel[p.platform] || p.platform} · scheduled</span>`).join("")}</div>` : ""}
      </div>
      <div class="cact">
        <input type="checkbox" class="chk" data-sel ${selected.has(c.id) ? "checked" : ""} aria-label="Select clip" style="margin:0 6px 0 2px">
        <a class="btn btn-sm btn-ghost btn-icon" href="${c.url}&download=1" download title="Download">${icon("download")}</a>
        <button class="btn btn-sm btn-ghost btn-icon" data-edit title="Edit">${icon("edit")}</button>
        <button class="btn btn-sm btn-ghost btn-icon" data-dup title="Duplicate">${icon("copy")}</button>
        <button class="btn btn-sm btn-ghost btn-icon btn-danger" data-del title="Delete">${icon("trash")}</button>
        <button class="btn btn-sm btn-primary" data-post>${icon("send")}Post</button>
      </div></div>`;
  }

  function wireGroup(card, v) {
    card.querySelector("[data-delvideo]").onclick = async () => {
      if (!await confirmBox("Delete video?", `This deletes <b>${esc(v.title || "this video")}</b> and its ${v.clips.length} clip(s) from your disk.`)) return;
      try { await api(`/api/videos/${v.id}`, { method: "DELETE" }); toast("Video deleted."); load(true); refreshBoot(); } catch (e) { toast(e.message, true); }
    };
    const sa = card.querySelector("[data-selall]");
    if (sa) sa.onchange = () => { v.clips.forEach((c) => (sa.checked ? selected.add(c.id) : selected.delete(c.id))); draw(); };
    card.querySelectorAll("[data-cid]").forEach((ce) => {
      const c = v.clips.find((x) => x.id === Number(ce.dataset.cid));
      ce.querySelector("[data-play]").onclick = () => playClip(c);
      ce.querySelector("[data-sel]").onchange = (e) => { e.target.checked ? selected.add(c.id) : selected.delete(c.id); ce.classList.toggle("sel", e.target.checked); drawBulk(); };
      ce.querySelector("[data-edit]").onclick = () => openEditor(c.id, () => load(true));
      ce.querySelector("[data-dup]").onclick = async () => {
        try { await api(`/api/clips/${c.id}/duplicate`, { method: "POST" }); toast("Clip duplicated."); load(true); } catch (e) { toast(e.message, true); }
      };
      ce.querySelector("[data-del]").onclick = async () => {
        if (!await confirmBox("Delete clip?", `<b>${esc(c.title)}</b> will be deleted from your disk.`)) return;
        try { await api(`/api/clips/${c.id}`, { method: "DELETE" }); selected.delete(c.id); toast("Clip deleted."); load(true); } catch (e) { toast(e.message, true); }
      };
      ce.querySelector("[data-post]").onclick = async () => (await import("./post.js")).openPostDialog([c], () => load(true));
    });
  }

  function drawBulk() {
    const b = root.querySelector("[data-bulk]");
    if (!selected.size) { b.innerHTML = ""; return; }
    const clips = videos.flatMap((v) => v.clips).filter((c) => selected.has(c.id));
    b.innerHTML = `<div class="bulk"><b>${selected.size} selected</b>
      <button class="btn btn-sm" data-b="dl">${icon("download")}Download</button>
      <button class="btn btn-sm" data-b="del">${icon("trash")}Delete</button>
      <button class="btn btn-sm" data-b="sched">${icon("calendar")}Schedule</button>
      <button class="btn btn-sm btn-primary" data-b="post">${icon("send")}Post</button>
      <button class="btn btn-sm btn-icon" data-b="clear" title="Clear selection">${icon("x")}</button></div>`;
    b.querySelector('[data-b="clear"]').onclick = () => { selected.clear(); draw(); };
    b.querySelector('[data-b="dl"]').onclick = () => downloadZip([...selected]);
    b.querySelector('[data-b="del"]').onclick = async () => {
      if (!await confirmBox(`Delete ${selected.size} clips?`, "They will be deleted from your disk.")) return;
      try { const r = await api("/api/clips/bulk-delete", { method: "POST", body: { ids: [...selected] } }); toast(`${r.deleted} clips deleted.`); selected.clear(); load(true); }
      catch (e) { toast(e.message, true); }
    };
    const post = async (schedule) => (await import("./post.js")).openPostDialog(clips, () => { selected.clear(); load(true); }, { schedule });
    b.querySelector('[data-b="post"]').onclick = () => post(false);
    b.querySelector('[data-b="sched"]').onclick = () => post(true);
  }

  load(true);
  const t = setInterval(() => load(), 4000);
  return { stop: () => clearInterval(t), reload: () => load(true) };
}

async function downloadZip(ids) {
  try {
    const r = await fetch("/api/clips/zip", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ ids }) });
    if (!r.ok) throw new Error((await r.json()).error);
    const url = URL.createObjectURL(await r.blob());
    const a = Object.assign(document.createElement("a"), { href: url, download: "PeakCut clips.zip" });
    document.body.append(a); a.click(); a.remove();
    setTimeout(() => URL.revokeObjectURL(url), 10000);
  } catch (e) { toast(e.message || "Download failed", true); }
}

export function playClip(c) {
  const m = modal({ body: `<video src="${c.url}" controls autoplay playsinline></video>`, cls: "player-modal" });
  m.el.querySelector(".modal").style.background = "transparent";
}

// ---------- editor ----------
export async function openEditor(clipId, onSaved) {
  let c;
  try { c = await api(`/api/clips/${clipId}`); } catch (e) { toast(e.message, true); return; }
  const total = c.source_duration || c.end + 10;
  const off = c.source_offset || 0;   // linked videos: the preview file starts here in the original video
  const m = modal({ title: "Edit clip", wide: true, body: `
    <div class="editor">
      <div><video src="${c.url}" controls playsinline data-out></video><div class="small mute" style="margin-top:6px">Current render</div></div>
      <div style="display:flex;flex-direction:column;gap:14px;min-width:0">
        ${c.has_source ? `<video class="src" src="${c.source_url}" preload="metadata" muted data-src style="max-height:220px"></video>` : c.can_retrim ? `<div class="vnote">${icon("info")}Only this clip's part of the video was downloaded. Trimming outside it downloads the new range when you re-render.</div>` : `<div class="vnote">${icon("info")}The source video isn't available, so trimming is limited to text and layout changes.</div>`}
        <div>
          <div class="row"><b>Trim</b><span class="mute small grow" data-len></span>
            ${c.has_source ? `<button class="btn btn-sm" data-preview>${icon("play")}Preview selection</button>` : ""}</div>
          <div class="trim"><div class="track"></div><div class="sel" data-selbar></div>
            <input type="range" min="0" max="${total}" step="0.1" value="${c.start}" data-a aria-label="Start">
            <input type="range" min="0" max="${total}" step="0.1" value="${c.end}" data-b aria-label="End"></div>
          <div class="row"><label class="field" style="width:130px">Start (s)<input class="input" type="number" step="0.1" data-na value="${c.start.toFixed(1)}"></label>
            <label class="field" style="width:130px">End (s)<input class="input" type="number" step="0.1" data-nb value="${c.end.toFixed(1)}"></label>
            <span class="mute small" style="margin-top:20px">of ${fmtDur(total)} source</span></div>
        </div>
        <label class="field">Hook text <span class="hint">Shown at the top. Up to 5 words works best.</span><input class="input" data-hook maxlength="60" value="${esc(c.hook || "")}"></label>
        <label class="field">Title<input class="input" data-title maxlength="100" value="${esc(c.title || "")}"></label>
        <label class="field">Captions <span class="hint">Edit the words shown on screen. Keep the same number of words to keep exact timing.</span>
          <textarea class="input" rows="4" data-cap>${esc(c.caption_text || "")}</textarea></label>
        <div class="row"><b class="grow">Layout</b><div class="seg" data-layout>${["blur", "zoom", "crop"].map((l) => `<button data-l="${l}" class="${(c.layout || "blur") === l ? "on" : ""}">${l[0].toUpperCase() + l.slice(1)}</button>`).join("")}</div></div>
      </div>
    </div>`,
    foot: `<span class="mute small grow" style="align-self:center">Re-rendering runs in the background - you can close this window.</span>
      <button class="btn" data-savetext>Save text only</button><button class="btn btn-primary" data-render>${icon("refresh")}Re-render</button>` });
  const $ = (s) => m.$(s);
  let layout = c.layout || "blur";
  const a = $("[data-a]"), b = $("[data-b]"), na = $("[data-na]"), nb = $("[data-nb]");
  const sync = (from) => {
    let s = Number(from === "num" ? na.value : a.value), e = Number(from === "num" ? nb.value : b.value);
    s = Math.max(0, Math.min(s, total)); e = Math.max(0, Math.min(e, total));
    if (e < s + 1) { if (from === "a") s = e - 1; else e = s + 1; }
    a.value = s; b.value = e; na.value = s.toFixed(1); nb.value = e.toFixed(1);
    $("[data-selbar]").style.left = `${s / total * 100}%`;
    $("[data-selbar]").style.width = `${(e - s) / total * 100}%`;
    $("[data-len]").textContent = `${(e - s).toFixed(1)}s selected`;
  };
  a.oninput = () => sync("a"); b.oninput = () => sync("b"); na.onchange = nb.onchange = () => sync("num");
  sync("a");
  $("[data-layout]").onclick = (e) => {
    const l = e.target.dataset.l; if (!l) return;
    layout = l; m.$$("[data-layout] button").forEach((x) => x.classList.toggle("on", x.dataset.l === l));
  };
  const src = $("[data-src]");
  if (src) {
    const seek = (t) => { src.currentTime = Math.max(0, t - off); };
    src.addEventListener("loadedmetadata", () => seek(Number(a.value)));
    $("[data-preview]").onclick = () => {
      src.muted = false; seek(Number(a.value)); src.play();
      const stop = () => { if (src.currentTime + off >= Number(b.value) || src.ended) { src.pause(); src.removeEventListener("timeupdate", stop); } };
      src.addEventListener("timeupdate", stop);
    };
    a.addEventListener("change", () => seek(Number(a.value)));
    b.addEventListener("change", () => seek(Math.max(0, Number(b.value) - 2)));
  }
  $("[data-savetext]").onclick = async () => {
    try { await api(`/api/clips/${c.id}`, { method: "PATCH", body: { title: $("[data-title]").value, hook: $("[data-hook]").value } });
      toast("Saved. Re-render to put the new hook text into the video."); m.close(); onSaved && onSaved(); }
    catch (e) { toast(e.message, true); }
  };
  $("[data-render]").onclick = async () => {
    const body = { start: Number(a.value), end: Number(b.value), hook: $("[data-hook]").value, title: $("[data-title]").value, layout };
    const cap = $("[data-cap]").value;
    if (cap.trim() !== (c.caption_text || "").trim()) body.caption_text = cap;
    try { await api(`/api/clips/${c.id}/rerender`, { method: "POST", body }); toast("Re-rendering… the clip updates when it's done."); m.close(); onSaved && onSaved(); }
    catch (e) { toast(e.message, true); }
  };
}
