import { api, icon, esc, h, empty, fmtNum, fmtTime, creatorColor, initials, platformLabel, toast } from "../ui.js";
import { store, setHeader, go } from "../app.js";
import { mountMaker } from "../maker.js";

function greeting() {
  const hr = new Date().getHours();
  return hr < 12 ? "Good morning" : hr < 18 ? "Good afternoon" : "Good evening";
}

export async function render(el) {
  const n = store.boot.creators.length;
  setHeader("Home", `${greeting()}. ${n} creator${n === 1 ? "" : "s"}.`);
  const stopMaker = mountMaker(el, { onJobDone: () => load() });
  const body = h(`<div></div>`);
  el.append(body);
  let chart = null;

  async function load() {
    let d;
    try { d = await api("/api/home"); } catch (e) { return; }
    if (!body.isConnected) return;
    const c = d.cards;
    const ai = d.ai;
    const steps = d.checklist.filter((x) => !x.done);
    const a = d.activity;
    body.innerHTML = `
      <div class="stats">
        ${stat("rec", "Recording now", c.recording)}${stat("scissors", "Clips today", c.clips_today)}
        ${stat("send", "Posted today", c.posted_today)}${stat("clock", "Waiting to post", c.waiting)}
      </div>
      <div class="home-grid">
        <div class="col">
          <div class="card">
            <div class="card-h"><h2>Activity</h2><span class="mute small">Last 14 days</span></div>
            <div class="chart-box"><canvas id="act"></canvas></div>
            <div class="totals">
              <div><b>${fmtNum(a.total_clips)}</b><span>Clips made</span></div>
              <div><b>${fmtNum(a.total_posted)}</b><span>Posted</span></div>
              <div><b>${fmtNum(a.views)}</b><span>Views${a.views_updated ? "" : ""}</span></div>
              <div><b>$${a.earnings.toFixed(2)}</b><span>Est. earnings <span title="Views ÷ 1000 × your RPM ($${a.rpm}) from Settings → Preferences. An estimate, not real payouts.">ⓘ</span></span></div>
            </div>
            <div class="small mute" style="margin-top:8px">Views come from the YouTube API for posted clips${a.views_updated ? ` (updated ${fmtTime(a.views_updated)})` : ""}. Earnings are an estimate at $${a.rpm} per 1,000 views.</div>
          </div>
          <div class="card">
            <div class="card-h"><h2>Creators</h2><div class="right"><button class="btn btn-sm" data-newc>${icon("plus")}New creator</button></div></div>
            ${d.creators.length ? d.creators.map((cr) => `<a class="list-row" href="/app/creators/${cr.id}">
                <div class="cr-ava" style="background:${creatorColor(cr.id)}">${esc(initials(cr.name))}</div>
                <div class="grow"><div style="font-weight:600">${esc(cr.name)}</div><div class="small mute">${platformLabel[cr.platform] || ""}${cr.handle ? " · " + esc(cr.handle) : ""}</div></div>
                ${cr.status === "recording" ? `<span class="badge rec">● Recording</span>` : `<span class="badge">Idle</span>`}
                <div class="small mute nowrap" style="width:130px;text-align:right">${cr.clips} clips · ${cr.posted} posted</div></a>`).join("")
              : empty("users", "No creators yet", "Add one to give each streamer their own workspace.", `<button class="btn btn-primary btn-sm" data-newc>${icon("plus")}New creator</button>`)}
          </div>
          <div class="card">
            <div class="card-h"><h2>Post queue</h2><div class="right"><span class="small mute">Pause all posting</span>
              <label class="switch"><input type="checkbox" data-pause ${d.posting_paused ? "checked" : ""}><span></span></label></div></div>
            ${d.posting_paused ? `<div class="vnote" style="margin:0 0 10px">${icon("pause")}Posting is paused. Scheduled posts will wait until you turn it back on.</div>` : ""}
            ${d.post_queue.length ? d.post_queue.map((p) => `<div class="list-row">
                <div class="thumb-sm" style="background-image:url('${p.thumb_url}')"></div>
                <div class="grow" style="min-width:0"><div style="font-weight:600;overflow:hidden;text-overflow:ellipsis;white-space:nowrap">${esc(p.title)}</div>
                <div class="small mute">${platformLabel[p.platform] || p.platform} · ${p.status === "posted" ? "Posted " + fmtTime(p.posted_at) : fmtTime(p.scheduled_at)}</div>
                ${p.error ? `<div class="small" style="color:var(--bad)">${esc(p.error)}</div>` : ""}</div>
                ${statusBadge(p.status)}${p.url ? `<a class="btn btn-sm btn-ghost btn-icon" href="${esc(p.url)}" target="_blank" rel="noopener" title="Open">${icon("external")}</a>` : ""}</div>`).join("")
              : empty("calendar", "Nothing queued or posted yet.", "Use “Post” on any clip to publish or schedule it.")}
          </div>
        </div>
        <div class="col">
          <div class="card">
            <div class="card-h"><h2>AI</h2><div class="right">${ai.ready ? `<span class="badge ok">${icon("check")}Ready</span>` : `<span class="badge warn">Not set up</span>`}</div></div>
            <div class="kv"><span class="mute">Service</span><b>${ai.ready ? esc(ai.label) : "Not set up"}</b></div>
            <div class="kv"><span class="mute">Model</span><span>${ai.ready ? esc(ai.model || "") : "—"}</span></div>
            <div class="kv"><span class="mute">AI calls today</span><b>${fmtNum(ai.calls_today)}</b></div>
            <div class="kv"><span class="mute">Tokens today</span><b>${fmtNum(ai.tokens_today)}</b></div>
            <div class="row" style="margin-top:12px">${ai.ready ? "" : `<a class="btn btn-primary btn-sm" href="/app/settings/ai">${icon("key")}Add AI key</a>`}
              <a class="link" href="/app/usage" style="margin-left:auto">View usage →</a></div>
          </div>
          ${steps.length ? `<div class="card"><div class="card-h"><h2>Next steps</h2><span class="mute small">${3 - steps.length} of 3 done</span></div>
            ${d.checklist.map((s, i) => s.done ? "" : `<div class="check"><span class="n">${i + 1}</span><span class="grow">${esc(s.label)}</span>
              <button class="btn btn-sm" data-step="${esc(s.action)}">${icon("chevR")}</button></div>`).join("")}</div>` : ""}
        </div>
      </div>`;
    body.querySelectorAll("[data-newc]").forEach((b) => b.onclick = async () => (await import("./creator.js")).newCreatorModal());
    body.querySelectorAll("[data-step]").forEach((b) => b.onclick = async () => {
      if (b.dataset.step === "new-creator") (await import("./creator.js")).newCreatorModal(); else go(b.dataset.step);
    });
    body.querySelector("[data-pause]").onchange = async (e) => {
      try { await api("/api/settings", { method: "PUT", body: { posting_paused: e.target.checked } }); toast(e.target.checked ? "Posting paused." : "Posting resumed."); load(); }
      catch (err) { toast(err.message, true); }
    };
    drawChart(a);
  }

  function drawChart(a) {
    const cv = body.querySelector("#act");
    if (!cv || !window.Chart) return;
    if (chart) chart.destroy();
    const dark = matchMedia("(prefers-color-scheme: dark)").matches && document.documentElement.dataset.theme !== "light" || document.documentElement.dataset.theme === "dark";
    const grid = dark ? "#2a2a32" : "#eeeef2", ink = dark ? "#9393a0" : "#73737f";
    chart = new Chart(cv, {
      type: "bar",
      data: { labels: a.days.map((d) => new Date(d + "T00:00").toLocaleDateString([], { month: "short", day: "numeric" })),
        datasets: [{ label: "Clips made", data: a.made, backgroundColor: "#ff6a2b", borderRadius: 5, maxBarThickness: 18 },
                   { label: "Posted", data: a.posted, backgroundColor: dark ? "#6b6b78" : "#2b2b33", borderRadius: 5, maxBarThickness: 18 }] },
      options: { responsive: true, maintainAspectRatio: false, animation: false,
        plugins: { legend: { position: "top", align: "end", labels: { boxWidth: 10, boxHeight: 10, usePointStyle: true, color: ink } } },
        scales: { x: { grid: { display: false }, ticks: { color: ink, maxRotation: 0, autoSkip: true, maxTicksLimit: 7 } },
                  y: { beginAtZero: true, grid: { color: grid }, ticks: { color: ink, precision: 0 } } } },
    });
  }

  await load();
  const t = setInterval(load, 8000);
  const onBoot = () => setHeader("Home", `${greeting()}. ${store.boot.creators.length} creator${store.boot.creators.length === 1 ? "" : "s"}.`);
  store.listeners.add(onBoot);
  return () => { clearInterval(t); stopMaker(); store.listeners.delete(onBoot); if (chart) chart.destroy(); };
}

function stat(ic, k, v) {
  return `<div class="card stat"><div class="k"><span class="ic">${icon(ic)}</span>${k}</div><div class="v">${fmtNum(v)}</div></div>`;
}

export function statusBadge(s) {
  const m = { queued: ["", "Scheduled"], posting: ["acc", "Posting…"], posted: ["ok", "Posted"], failed: ["bad", "Failed"], cancelled: ["", "Cancelled"] };
  const [c, l] = m[s] || ["", s];
  return `<span class="badge ${c}">${l}</span>`;
}
