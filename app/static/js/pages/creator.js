import { api, icon, esc, h, toast, modal, confirmBox, ago, fmtDur, creatorColor, initials, platformLabel } from "../ui.js";
import { setHeader, refreshBoot, go, store } from "../app.js";
import { mountMaker } from "../maker.js";
import { mountLibrary } from "../clips.js";

export function newCreatorModal() {
  const m = modal({ title: "New creator", body: `
    <label class="field">Channel link <span class="hint">YouTube @name, twitch.tv/name or kick.com/name</span>
      <input class="input" data-link placeholder="https://www.twitch.tv/name"></label>
    <label class="field">Name <span class="hint">Filled in from the channel - you can change it.</span>
      <input class="input" data-name maxlength="60" placeholder="Creator name"></label>
    <div class="small" data-msg></div>`,
    foot: `<button class="btn" data-close>Cancel</button><button class="btn btn-primary" data-create>${icon("plus")}Create workspace</button>` });
  const link = m.$("[data-link]"), name = m.$("[data-name]"), msg = m.$("[data-msg]");
  let edited = false, t = null, seq = 0;
  name.addEventListener("input", () => (edited = true));
  link.addEventListener("input", () => {
    clearTimeout(t);
    t = setTimeout(async () => {
      const v = link.value.trim(), my = ++seq;
      if (!v) { msg.textContent = ""; return; }
      msg.innerHTML = `<span class="mute">Looking up the channel…</span>`;
      try {
        const r = await api(`/api/creators/resolve?link=${encodeURIComponent(v)}`);
        if (my !== seq) return;
        if (!edited || !name.value) { name.value = r.name; edited = false; }
        msg.innerHTML = `<span class="badge ok">${platformLabel[r.platform]}</span> <span class="mute">${esc(r.handle)}</span>`;
      } catch (e) { if (my === seq) msg.innerHTML = `<span style="color:var(--bad)">${esc(e.message)}</span>`; }
    }, 450);
  });
  m.$("[data-create]").onclick = async (e) => {
    e.currentTarget.disabled = true;
    try {
      const c = await api("/api/creators", { method: "POST", body: { link: link.value, name: name.value } });
      m.close(); await refreshBoot(); toast(`Workspace for ${c.name} created.`); go(`/app/creators/${c.id}`);
    } catch (err) { msg.innerHTML = `<span style="color:var(--bad)">${esc(err.message)}</span>`; e.currentTarget.disabled = false; }
  };
}

export async function render(el, [id]) {
  id = Number(id);
  let c;
  try { c = await api(`/api/creators/${id}`); } catch (e) { setHeader("Creator"); el.innerHTML = `<div class="card">${esc(e.message)}</div>`; return; }
  setHeader(c.name, `${platformLabel[c.platform]} · ${esc(c.handle)}`);
  const top = h(`<div style="display:flex;flex-direction:column;gap:14px;margin-bottom:18px"></div>`);
  el.append(top);
  let tick = null;

  function draw() {
    const rec = c.status === "recording";
    const o = c.default_options;
    top.innerHTML = `
      <div class="card"><div class="cr-head">
        <div class="cr-ava" style="background:${creatorColor(c.id)}">${esc(initials(c.name))}</div>
        <div class="grow"><h2 style="font-size:19px">${esc(c.name)}</h2>
          <div class="mute small"><a class="link" href="${esc(c.link)}" target="_blank" rel="noopener">${esc(c.link.replace(/^https?:\/\/(www\.)?/, ""))}</a> · ${c.clips} clips · ${c.posted} posted</div></div>
        <button class="btn btn-sm" data-open>${icon("folder")}Open folder</button>
        <button class="btn btn-sm" data-rename>${icon("edit")}Rename</button>
        <button class="btn btn-sm btn-ghost btn-danger btn-icon" data-del title="Delete workspace">${icon("trash")}</button></div></div>
      <div class="two" style="margin:0">
        <div class="card ${rec ? "rec-live" : ""}">
          <div class="card-h"><h2>Recording</h2><div class="right">${rec ? `<span class="badge rec">● Recording now</span>` : `<span class="badge">Idle</span>`}</div></div>
          ${rec ? `<div class="rec-card"><div class="grow"><div style="font-size:24px;font-weight:700" data-elapsed>${fmtDur((Date.now() - new Date(c.recording_started)) / 1000)}</div>
              <div class="small mute">${c.live_title ? esc(c.live_title) + " · " : ""}clips appear below as each ${o.segment_minutes || 5}-minute segment is processed</div></div>
              <button class="btn btn-danger solid" data-stop>${icon("stop")}Stop</button></div>`
            : `<div class="row"><label class="switch"><input type="checkbox" data-auto ${c.auto_record ? "checked" : ""}><span></span></label>
              <div class="grow"><b>Auto-record when live</b><div class="small mute">Checks every 2 minutes and records automatically.</div></div></div>
              <div class="small mute" style="margin-top:10px">${c.last_checked ? `Last checked ${ago(c.last_checked)}${c.live_title ? ` · live: ${esc(c.live_title)}` : " · not live"}` : "Not checked yet."}</div>
              ${c.last_error ? `<div class="small" style="color:var(--bad);margin-top:4px">${esc(c.last_error)}</div>` : ""}
              <div class="row" style="margin-top:12px"><button class="btn btn-sm" data-check>${icon("refresh")}Check now</button>
                <button class="btn btn-sm" data-record>${icon("rec")}Record now</button></div>`}
        </div>
        <div class="card">
          <div class="card-h"><h2>Default clip options</h2><div class="right"><button class="btn btn-sm" data-saveopts>Save</button></div></div>
          <div class="row">
            <label class="field">Clips<input class="input" style="width:80px" type="number" min="1" max="30" data-o="clips" value="${o.clips}"></label>
            <label class="field">Min (s)<input class="input" style="width:80px" type="number" data-o="min" value="${o.min}"></label>
            <label class="field">Max (s)<input class="input" style="width:80px" type="number" data-o="max" value="${o.max}"></label>
            <label class="field">Layout<select class="select" style="width:110px" data-o="layout">${["blur", "zoom", "crop"].map((l) => `<option ${o.layout === l ? "selected" : ""}>${l}</option>`).join("")}</select></label>
            <label class="field">Live segment (min)<input class="input" style="width:100px" type="number" min="2" max="30" data-o="segment_minutes" value="${o.segment_minutes || 5}"></label>
          </div>
          <div class="card-h" style="margin:16px 0 8px"><h2>Posting accounts</h2><div class="right"><a class="link small" href="/app/settings/apps">Manage →</a></div></div>
          ${c.accounts.length ? c.accounts.map((a) => `<div class="kv"><span>${platformLabel[a.platform]} · ${esc(a.name)}</span><span class="mute small">${a.shared ? "shared" : "this creator"}</span></div>`).join("")
            : `<div class="small mute">No posting accounts connected yet. <a class="link" href="/app/settings/apps">Connect one</a></div>`}
        </div>
      </div>
      <div class="small mute">Folder: <code>${esc(c.folder)}</code></div>`;
    const $ = (q) => top.querySelector(q);
    $("[data-open]").onclick = () => api("/api/storage/open", { method: "POST", body: { path: c.folder } }).catch((e) => toast(e.message, true));
    $("[data-rename]").onclick = () => {
      const m = modal({ title: "Rename creator", body: `<label class="field">Name<input class="input" data-n maxlength="60" value="${esc(c.name)}"></label>`,
        foot: `<button class="btn" data-close>Cancel</button><button class="btn btn-primary" data-ok>Save</button>` });
      m.$("[data-ok]").onclick = async () => { try { await api(`/api/creators/${id}`, { method: "PATCH", body: { name: m.$("[data-n]").value } }); m.close(); await refreshBoot(); reload(); } catch (e) { toast(e.message, true); } };
    };
    $("[data-del]").onclick = async () => {
      if (!await confirmBox(`Delete ${esc(c.name)}'s workspace?`, "Their videos and clips are kept and move to “No creator”. Recording stops.")) return;
      await api(`/api/creators/${id}`, { method: "DELETE" }); await refreshBoot(); toast("Workspace deleted."); go("/app/home");
    };
    $("[data-saveopts]").onclick = async () => {
      const options = {};
      top.querySelectorAll("[data-o]").forEach((i) => (options[i.dataset.o] = i.value));
      try { await api(`/api/creators/${id}`, { method: "PATCH", body: { options } }); toast("Options saved."); reload(); } catch (e) { toast(e.message, true); }
    };
    if (rec) {
      $("[data-stop]").onclick = async (e) => {
        e.currentTarget.disabled = true;
        try { await api(`/api/creators/${id}/stop`, { method: "POST" }); toast("Stopping… the last segment will still be clipped."); setTimeout(reload, 1500); } catch (err) { toast(err.message, true); }
      };
      clearInterval(tick);
      tick = setInterval(() => { const x = top.querySelector("[data-elapsed]"); if (x) x.textContent = fmtDur((Date.now() - new Date(c.recording_started)) / 1000); }, 1000);
    } else {
      clearInterval(tick);
      $("[data-auto]").onchange = async (e) => {
        try { await api(`/api/creators/${id}`, { method: "PATCH", body: { auto_record: e.target.checked } }); toast(e.target.checked ? "Auto-record on. Checking now…" : "Auto-record off."); setTimeout(reload, 2500); }
        catch (err) { toast(err.message, true); }
      };
      $("[data-check]").onclick = async (e) => {
        e.currentTarget.disabled = true;
        try { const r = await api(`/api/creators/${id}/check`, { method: "POST" }); toast(r.error ? r.error : r.live ? `Live now${r.title ? ": " + r.title : ""}` : "Not live right now.", !!r.error); } catch (err) { toast(err.message, true); }
        reload();
      };
      $("[data-record]").onclick = async (e) => {
        e.currentTarget.disabled = true;
        try { await api(`/api/creators/${id}/record`, { method: "POST" }); toast("Recording started."); } catch (err) { toast(err.message, true); }
        setTimeout(reload, 800);
      };
    }
  }

  async function reload() {
    try { c = await api(`/api/creators/${id}`); } catch (e) { return; }
    if (!top.isConnected) return;
    setHeader(c.name, `${platformLabel[c.platform]} · ${esc(c.handle)}`);
    const focused = top.contains(document.activeElement) && document.activeElement.matches("input,select");
    if (!focused) draw();
  }

  draw();
  const stopMaker = mountMaker(el, { heading: `Clip a ${platformLabel[c.platform]} video for ${c.name}`, creatorId: id, lockCreator: true, onJobDone: () => lib.reload() });
  const lib = mountLibrary(el, { creatorId: id, emptyHtml: `<div class="empty"><div class="ei">${icon("film")}</div><div class="et">No clips for ${esc(c.name)} yet</div><div>Paste one of their videos above, or turn on auto-record to clip their streams.</div></div>` });
  const t = setInterval(reload, 5000);
  return () => { clearInterval(t); clearInterval(tick); stopMaker(); lib.stop(); };
}
