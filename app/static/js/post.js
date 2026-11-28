// "Post" dialog: choose accounts, edit captions (AI pre-fill), post now or schedule.
import { api, icon, esc, toast, modal, platformLabel } from "./ui.js";
import { store } from "./app.js";

const LOGO = { youtube: ["#ff0033", "▶"], instagram: ["linear-gradient(45deg,#f9ce34,#ee2a7b,#6228d7)", "◎"], tiktok: ["#111", "♪"] };

function localInput(d) {
  const p = (n) => String(n).padStart(2, "0");
  return `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())}T${p(d.getHours())}:${p(d.getMinutes())}`;
}

export async function openPostDialog(clips, onDone, { schedule = false } = {}) {
  let accts;
  try { accts = (await api("/api/accounts")).accounts; } catch (e) { toast(e.message, true); return; }
  const many = clips.length > 1;
  const soon = new Date(Date.now() + 60 * 60 * 1000); soon.setMinutes(0, 0, 0);
  const m = modal({ title: many ? `Post ${clips.length} clips` : "Post clip", wide: true, body: `
    ${accts.length ? `<div><b>Post to</b><div class="platforms" style="margin-top:8px">${accts.map((a) => `
      <div class="plat" data-acct="${a.id}" tabindex="0" role="checkbox" aria-checked="false">
        <div class="logo" style="width:30px;height:30px;border-radius:8px;display:grid;place-items:center;color:#fff;font-weight:800;background:${LOGO[a.platform][0]}">${LOGO[a.platform][1]}</div>
        <div style="min-width:0"><div style="font-weight:600">${platformLabel[a.platform]}</div><div class="small mute" style="overflow:hidden;text-overflow:ellipsis">${esc(a.name)}</div></div></div>`).join("")}</div></div>`
      : `<div class="vnote">${icon("info")}<span>No posting accounts connected yet. <a class="link" href="/app/settings/apps" data-close>Connect YouTube, Instagram or TikTok →</a></span></div>`}
    <div style="display:flex;flex-direction:column;gap:12px">
      ${clips.map((c) => `<div class="row" style="align-items:flex-start;gap:12px">
        <div class="thumb-sm" style="width:54px;height:96px;background-image:url('${c.thumb_url || ""}')"></div>
        <div class="grow"><div class="row"><b class="grow" style="min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap">${esc(c.title)}</b>
          <button class="btn btn-sm" data-ai="${c.id}">${icon("sparkle")}Write with AI</button></div>
          <textarea class="input" rows="3" data-cap="${c.id}" style="margin-top:6px">${esc([c.title, c.description, (c.hashtags || []).join(" ")].filter(Boolean).join("\n\n"))}</textarea></div></div>`).join("")}
    </div>
    <div class="row"><div class="seg" data-when><button data-w="now" class="${schedule ? "" : "on"}">Post now</button><button data-w="later" class="${schedule ? "on" : ""}">Schedule</button></div>
      <input class="input ${schedule ? "" : "hidden"}" type="datetime-local" data-at value="${localInput(soon)}" style="width:220px">
      ${many ? `<label class="row small ${schedule ? "" : "hidden"}" data-spacing-wrap>Space them<input class="input" type="number" min="0" max="1440" value="60" data-spacing style="width:80px">minutes apart</label>` : ""}</div>
    ${store.boot.posting_paused ? `<div class="vnote">${icon("pause")}Posting is paused on Home - these will wait in the queue until you resume it.</div>` : ""}`,
    foot: `<button class="btn" data-close>Cancel</button><button class="btn btn-primary" data-go ${accts.length ? "" : "disabled"}>${icon("send")}<span data-golabel>${schedule ? "Schedule" : "Post now"}</span></button>` });
  const chosen = new Set();
  m.$$("[data-acct]").forEach((el) => {
    const toggle = () => {
      const id = Number(el.dataset.acct);
      chosen.has(id) ? chosen.delete(id) : chosen.add(id);
      el.classList.toggle("on", chosen.has(id)); el.setAttribute("aria-checked", chosen.has(id));
    };
    el.onclick = toggle; el.onkeydown = (e) => { if (e.key === " " || e.key === "Enter") { e.preventDefault(); toggle(); } };
  });
  if (accts.length === 1) m.$("[data-acct]").click();
  let later = schedule;
  m.$("[data-when]").onclick = (e) => {
    const w = e.target.dataset.w; if (!w) return;
    later = w === "later";
    m.$$("[data-when] button").forEach((b) => b.classList.toggle("on", b.dataset.w === w));
    m.$("[data-at]").classList.toggle("hidden", !later);
    const sw = m.$("[data-spacing-wrap]"); if (sw) sw.classList.toggle("hidden", !later);
    m.$("[data-golabel]").textContent = later ? "Schedule" : "Post now";
  };
  m.$$("[data-ai]").forEach((b) => b.onclick = async () => {
    b.disabled = true;
    try {
      const r = await api(`/api/clips/${b.dataset.ai}/caption`, { method: "POST", body: {} });
      m.$(`[data-cap="${b.dataset.ai}"]`).value = r.caption;
      if (!r.ai) toast(r.error ? `AI unavailable: ${r.error}` : "No AI key set - used the clip's title, description and hashtags.", !!r.error);
    } catch (e) { toast(e.message, true); }
    b.disabled = false;
  });
  m.$("[data-go]").onclick = async (e) => {
    if (!chosen.size) { toast("Choose at least one account.", true); return; }
    const captions = {};
    clips.forEach((c) => (captions[c.id] = m.$(`[data-cap="${c.id}"]`).value));
    const body = { clip_ids: clips.map((c) => c.id), account_ids: [...chosen], captions };
    if (later) {
      const v = m.$("[data-at]").value;
      if (!v) { toast("Pick a date and time.", true); return; }
      body.schedule_at = v;
      const sp = m.$("[data-spacing]"); if (sp) body.spacing_minutes = Number(sp.value) || 0;
    }
    e.currentTarget.disabled = true;
    try {
      const r = await api("/api/posts", { method: "POST", body });
      toast(later ? `${r.created} post(s) scheduled.` : r.paused ? `${r.created} post(s) queued - posting is paused.` : `Posting ${r.created} upload(s)… you'll get a notification when done.`);
      m.close(); onDone && onDone();
    } catch (err) { toast(err.message, true); e.currentTarget.disabled = false; }
  };
}
