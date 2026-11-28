import { api, icon, esc, empty, fmtNum, fmtTime } from "../ui.js";
import { setHeader } from "../app.js";

const KIND = { pick_clips: "Picking clips & titles", titles: "Titles", live_check: "Live moment checks", social_caption: "Social captions", test: "Connection tests", other: "Other" };

export async function render(el) {
  setHeader("AI usage", "Every AI call PeakCut makes, with token counts from your provider");
  const d = await api("/api/usage");
  const any30 = d.per_day.some((x) => x.tokens > 0);
  el.innerHTML = `
    ${d.ai.ready ? "" : `<div class="vnote" style="margin:0 0 14px">${icon("info")}No AI key is set, so PeakCut isn't using AI yet. <a class="link" href="/app/settings/ai" style="margin-left:auto">Add AI key →</a></div>`}
    <div class="ustats">
      <div class="card stat"><div class="k">AI service</div><div class="v" style="font-size:17px">${d.ai.ready ? esc(d.ai.label) : "Not set up"}</div><div class="small mute">${d.ai.ready ? esc(d.ai.model || "") : ""}</div></div>
      <div class="card stat"><div class="k">AI calls today</div><div class="v">${fmtNum(d.today_calls)}</div></div>
      <div class="card stat"><div class="k">Tokens today</div><div class="v">${fmtNum(d.today_tokens)}</div></div>
      <div class="card stat"><div class="k">AI calls in total</div><div class="v">${fmtNum(d.total_calls)}</div></div>
      <div class="card stat"><div class="k">Tokens in total</div><div class="v">${fmtNum(d.total_tokens)}</div></div>
    </div>
    <div class="card"><div class="card-h"><h2>Tokens per day</h2><span class="mute small">Last 30 days · Your AI provider bills you for these directly</span></div>
      ${any30 ? `<div class="chart-box"><canvas id="tok"></canvas></div>` : empty("chart", "No AI used in the last 30 days")}</div>
    <div class="two">
      <div class="card"><div class="card-h"><h2>What it was used for</h2></div>
        ${d.by_kind.length ? d.by_kind.map((k) => `<div class="kv"><span>${esc(KIND[k.kind] || k.kind)}</span><span class="mute">${fmtNum(k.calls)} calls · <b style="color:var(--ink)">${fmtNum(k.tokens)}</b> tokens</span></div>`).join("") : empty("sparkle", "Nothing yet")}</div>
      <div class="card"><div class="card-h"><h2>By creator</h2></div>
        ${d.by_creator.length ? d.by_creator.map((k) => `<div class="kv"><span>${esc(k.creator)}</span><span class="mute">${fmtNum(k.calls)} calls · <b style="color:var(--ink)">${fmtNum(k.tokens)}</b> tokens</span></div>`).join("") : empty("users", "Nothing yet")}</div>
    </div>
    <div class="card"><div class="card-h"><h2>Recent AI activity</h2></div>
      ${d.recent.length ? `<div class="tbl-wrap"><table class="tbl"><thead><tr><th>Time</th><th>Creator</th><th>Kind</th><th>Model</th><th>Tokens in</th><th>Tokens out</th><th>Duration</th><th>Result</th></tr></thead><tbody>
        ${d.recent.map((r) => `<tr><td class="nowrap">${fmtTime(r.at)}</td><td>${esc(r.creator)}</td><td>${esc(KIND[r.kind] || r.kind)}</td><td class="nowrap">${esc(r.model || "")}</td>
          <td>${fmtNum(r.tokens_in)}</td><td>${fmtNum(r.tokens_out)}</td><td class="nowrap">${(r.duration_ms / 1000).toFixed(1)}s</td>
          <td>${r.ok ? `<span class="badge ok">Success</span>` : `<span class="badge bad" title="${esc(r.error || "")}">Error</span><div class="small" style="color:var(--bad);max-width:320px">${esc(r.error || "")}</div>`}</td></tr>`).join("")}
      </tbody></table></div>` : empty("sparkle", "No AI calls yet", "They'll appear here as soon as PeakCut uses the AI.")}</div>`;
  if (any30 && window.Chart) {
    const dark = document.documentElement.dataset.theme === "dark" || (!document.documentElement.dataset.theme && matchMedia("(prefers-color-scheme: dark)").matches);
    const ink = dark ? "#9393a0" : "#73737f";
    const ch = new Chart(el.querySelector("#tok"), {
      type: "bar",
      data: { labels: d.per_day.map((x) => new Date(x.day + "T00:00").toLocaleDateString([], { month: "short", day: "numeric" })),
        datasets: [{ label: "Tokens", data: d.per_day.map((x) => x.tokens), backgroundColor: "#ff6a2b", borderRadius: 4, maxBarThickness: 16 }] },
      options: { responsive: true, maintainAspectRatio: false, animation: false, plugins: { legend: { display: false } },
        scales: { x: { grid: { display: false }, ticks: { color: ink, maxTicksLimit: 10, maxRotation: 0 } }, y: { beginAtZero: true, grid: { color: dark ? "#2a2a32" : "#eeeef2" }, ticks: { color: ink } } } },
    });
    return () => ch.destroy();
  }
}
