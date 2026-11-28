import { api, icon, esc, h, toast, fmtBytes, confirmBox, platformLabel, ago, modal } from "../ui.js";
import { setHeader, refreshBoot, go } from "../app.js";

const SECTIONS = [
  ["ai", "AI", "sparkle"], ["apps", "Connected apps", "link"], ["storage", "Storage", "folder"], ["prefs", "Preferences", "palette"],
];

export async function render(el, [section]) {
  section = SECTIONS.some((s) => s[0] === section) ? section : "ai";
  setHeader("Settings", { ai: "Choose the AI that picks clips and writes titles", apps: "Accounts PeakCut can post to", storage: "Where videos and clips are kept", prefs: "Earnings estimate, header links and theme" }[section]);
  el.innerHTML = `<div class="settings">
    <nav class="subnav">${SECTIONS.map(([k, l, ic]) => `<a href="/app/settings/${k}" class="${k === section ? "active" : ""}">${icon(ic)}${l}</a>`).join("")}</nav>
    <div data-pane></div></div>`;
  const pane = el.querySelector("[data-pane]");
  return ({ ai: aiPane, apps: appsPane, storage: storagePane, prefs: prefsPane })[section](pane);
}

// ---------------- AI ----------------
async function aiPane(pane) {
  const [providers, s] = await Promise.all([api("/api/ai/providers"), api("/api/settings")]);
  const st = s.ai;
  let provider = st.provider;
  const P = (id) => providers.find((p) => p.id === id) || {};
  pane.innerHTML = `<div class="card"><div class="form">
    <div class="card-h" style="margin:0"><h2>AI service</h2><div class="right">${st.ready ? `<span class="badge ok">${icon("check")}${esc(st.label)}</span>` : `<span class="badge warn">Not set up</span>`}</div></div>
    <label class="field">Service<select class="select" data-provider>${providers.map((p) => `<option value="${p.id}" ${p.id === provider ? "selected" : ""}>${esc(p.label)}</option>`).join("")}</select></label>
    <label class="field" data-keyrow>API key
      <input class="input" type="password" autocomplete="off" spellcheck="false" data-key>
      <span class="hint" data-keyhint></span></label>
    <label class="field" data-baserow>Base URL <span class="hint">Your OpenAI-compatible endpoint, e.g. http://localhost:1234/v1 (LM Studio) or https://api.together.xyz/v1</span>
      <input class="input" data-base value="${esc(st.base_url || "")}" placeholder="https://…/v1"></label>
    <label class="field">Model <span class="hint">Add fallback models separated by commas - they're tried in order if one fails (e.g. <code>gemini-3.5-flash, gemini-3.5-flash-lite</code>).</span>
      <div class="row"><input class="input grow" data-model list="model-list" value="${esc(st.model || "")}"><datalist id="model-list"></datalist>
      <button class="btn" data-find>${icon("search")}Find models</button></div>
      <span class="hint" data-modelhint></span></label>
    <div class="row"><button class="btn btn-primary" data-save>${icon("check")}Save and test</button>
      ${st.key_last4 ? `<button class="btn btn-ghost btn-danger" data-clear>Remove key</button>` : ""}</div>
    <div data-result>${st.test ? resultHtml(st.test) : ""}</div>
  </div></div>
  <div class="card" style="margin-top:14px"><div class="small mute">${icon("info")} Your key is stored only on this PC, encrypted with your Windows account (in %LOCALAPPDATA%\\PeakCut), never in the project folder. PeakCut sends it only to the AI service you pick. The AI provider bills you directly for usage - see <a class="link" href="/app/usage">AI usage</a>.</div></div>`;
  const $ = (q) => pane.querySelector(q);
  function refreshFields() {
    const p = P(provider);
    const same = provider === st.provider;
    $("[data-baserow]").classList.toggle("hidden", provider !== "custom");
    $("[data-keyrow]").classList.toggle("hidden", provider === "ollama");
    $("[data-key]").placeholder = same && st.key_last4 ? `•••• •••• ${st.key_last4}  (saved - leave empty to keep it)` : p.needs_key ? "Paste your API key" : "Optional";
    $("[data-keyhint]").innerHTML = p.key_url ? `Get a key at <a class="link" href="${esc(p.key_url)}" target="_blank" rel="noopener">${esc(p.key_url.replace(/^https?:\/\//, ""))}</a>` : provider === "custom" ? "Leave empty if your service doesn't need one." : "";
    if (!same || !$("[data-model]").value) $("[data-model]").value = same ? st.model || p.model : p.model;
  }
  refreshFields();
  $("[data-provider]").onchange = (e) => { provider = e.target.value; $("[data-model]").value = ""; refreshFields(); };
  const hasKey = () => {
    const p = P(provider);
    if (!p.needs_key) return true;
    if ($("[data-key]").value.trim()) return true;
    return Boolean(provider === st.provider && st.key_last4);
  };
  const body = () => ({ provider, key: $("[data-key]").value.trim() || undefined, model: $("[data-model]").value.trim(), base_url: $("[data-base]").value.trim() });
  $("[data-find]").onclick = async (e) => {
    if (!hasKey()) {
      $("[data-modelhint]").innerHTML = `<span style="color:var(--bad)">Paste your API key first</span>`;
      $("[data-key]")?.focus();
      return;
    }
    const b = e.currentTarget; b.disabled = true; $("[data-modelhint]").textContent = "Asking the service for its models…";
    try {
      const r = await api("/api/ai/models", { method: "POST", body: body() });
      $("#model-list").innerHTML = r.models.map((m) => `<option value="${esc(m)}">`).join("");
      $("[data-modelhint]").innerHTML = r.models.length ? `${r.models.length} models found - click the Model field to pick one.` : "No models found.";
      $("[data-model]").focus();
    } catch (err) {
      let msg = err.message || "";
      if (msg.includes("404") || /not found|retired/i.test(msg)) msg = "This model was retired – click Find models.";
      $("[data-modelhint]").innerHTML = `<span style="color:var(--bad)">${esc(msg)}</span>`;
    }
    b.disabled = false;
  };
  $("[data-save]").onclick = async (e) => {
    if (!hasKey()) {
      $("[data-result]").innerHTML = resultHtml({ ok: false, message: "Paste your API key first" });
      $("[data-key]")?.focus();
      return;
    }
    const b = e.currentTarget; b.disabled = true; $("[data-result]").innerHTML = `<div class="result">Testing…</div>`;
    try {
      await api("/api/ai", { method: "PUT", body: body() });
      const r = await api("/api/ai/test", { method: "POST" });
      if (!r.ok && (r.message?.includes("404") || /not found|retired/i.test(r.message || ""))) {
        r.message = "This model was retired – click Find models.";
      }
      $("[data-result]").innerHTML = resultHtml(r);
      await refreshBoot();
      if (r.ok) { toast("AI connected."); }
      aiPane(pane);
    } catch (err) {
      let msg = err.message || "";
      if (msg.includes("404") || /not found|retired/i.test(msg)) msg = "This model was retired – click Find models.";
      $("[data-result]").innerHTML = resultHtml({ ok: false, message: msg });
    }
    b.disabled = false;
  };
  const clr = $("[data-clear]");
  if (clr) clr.onclick = async () => {
    if (!await confirmBox("Remove AI key?", "PeakCut will go back to picking clips by loudness.", "Remove")) return;
    await api("/api/ai", { method: "PUT", body: { provider, model: $("[data-model]").value, base_url: $("[data-base]").value, clear_key: true } });
    await refreshBoot(); aiPane(pane);
  };
}

function resultHtml(r) {
  return `<div class="result ${r.ok ? "ok" : "bad"}">${r.ok ? "✓ " : "✗ "}${esc(r.message)}${r.at ? ` <span class="mute small">· ${ago(r.at)}</span>` : ""}</div>`;
}

// ---------------- Connected apps ----------------
async function appsPane(pane) {
  let d;
  try { d = await api("/api/accounts"); } catch (e) { pane.innerHTML = `<div class="card">${esc(e.message)}</div>`; return; }
  const LOGO = { youtube: ["#ff0033", "▶"], instagram: ["linear-gradient(45deg,#f9ce34,#ee2a7b,#6228d7)", "◎"], tiktok: ["#111", "♪"] };
  pane.innerHTML = `<div style="display:flex;flex-direction:column;gap:14px">
    ${d.platforms.map((p) => {
      const accts = d.accounts.filter((a) => a.platform === p.id);
      return `<div class="card acct" style="flex-direction:column;align-items:stretch">
        <div class="row" style="gap:14px"><div class="logo" style="background:${LOGO[p.id][0]}">${LOGO[p.id][1]}</div>
          <div class="grow"><b>${esc(p.label)}</b><div class="small mute">${esc(p.description)}</div></div>
          ${p.id === "instagram" ? `<button class="btn" data-token>${icon("key")}Use access token</button>` : ""}
          ${p.configured ? `<button class="btn btn-primary" data-connect="${p.id}">${icon("plus")}Connect</button>`
            : `<span class="badge warn" title="Add the client ID and secret to .env - see README">Needs setup</span>`}</div>
        ${!p.configured ? `<div class="small mute" style="margin-top:10px">To connect ${esc(p.label)}, create your own developer app and put its keys in the <code>.env</code> file (${p.env.map((x) => `<code>${x}</code>`).join(", ")}). The README has step-by-step instructions. Redirect URL to register: <code>${esc(p.redirect_uri)}</code></div>` : ""}
        ${accts.map((a) => `<div class="list-row" style="margin-top:8px">
          ${a.avatar ? `<img src="${esc(a.avatar)}" alt="" style="width:34px;height:34px;border-radius:50%">` : `<span class="avatar">${esc((a.name || "?")[0])}</span>`}
          <div class="grow"><b>${esc(a.name)}</b><div class="small mute">Connected ${ago(a.created_at)}${a.creator ? ` · used for ${esc(a.creator)}` : " · available to all creators"}</div></div>
          <button class="btn btn-sm btn-ghost btn-danger" data-disc="${a.id}">Disconnect</button></div>`).join("")}
      </div>`;
    }).join("")}
    <div class="card"><div class="small mute">${icon("info")} Posting uses each platform's official API with your own developer app. Tokens are stored encrypted on this PC. TikTok apps that haven't passed TikTok's review can only post privately (visible to you) until they're approved.</div></div>
  </div>`;
  pane.querySelectorAll("[data-connect]").forEach((b) => b.onclick = () => {
    const w = window.open(`/api/oauth/${b.dataset.connect}/start`, "peakcut-oauth", "width=560,height=720");
    const t = setInterval(() => { if (!w || w.closed) { clearInterval(t); appsPane(pane); refreshBoot(); } }, 800);
  });
  const tokBtn = pane.querySelector("[data-token]");
  if (tokBtn) tokBtn.onclick = () => {
    const m = modal({ title: "Connect Instagram with a token", body: `
      <p style="margin:0" class="mute">In your Meta developer app go to <b>Instagram → API setup with Instagram login → Generate access tokens</b>, add your Instagram professional account and copy its token. See the README for details.</p>
      <label class="field">Access token<input class="input" data-tok type="password" autocomplete="off" placeholder="IGAA…"></label><div data-msg class="small"></div>`,
      foot: `<button class="btn" data-close>Cancel</button><button class="btn btn-primary" data-ok>Connect</button>` });
    m.$("[data-ok]").onclick = async (e) => {
      e.currentTarget.disabled = true;
      try { const r = await api("/api/accounts/token", { method: "POST", body: { platform: "instagram", token: m.$("[data-tok]").value } }); m.close(); toast(`Connected ${r.name}.`); appsPane(pane); }
      catch (err) { m.$("[data-msg]").innerHTML = `<span style="color:var(--bad)">${esc(err.message)}</span>`; e.currentTarget.disabled = false; }
    };
  };
  pane.querySelectorAll("[data-disc]").forEach((b) => b.onclick = async () => {
    if (!await confirmBox("Disconnect account?", "Scheduled posts for this account will fail until you reconnect it.", "Disconnect")) return;
    await api(`/api/accounts/${b.dataset.disc}`, { method: "DELETE" }); toast("Disconnected."); appsPane(pane);
  });
}

// ---------------- Storage ----------------
async function storagePane(pane) {
  const s = await api("/api/storage");
  const usedPct = Math.min(100, (s.total - s.free) / s.total * 100);
  pane.innerHTML = `<div class="card"><div class="form">
    <div class="card-h" style="margin:0"><h2>Storage</h2></div>
    <label class="field">Library folder <span class="hint">Where new videos and clips are saved. Existing videos stay where they are.</span>
      <div class="row"><input class="input grow" data-dir value="${esc(s.dir)}"><button class="btn" data-savedir>Save</button>
      <button class="btn" data-open>${icon("folder")}Open folder</button></div></label>
    <div><div class="row" style="margin-bottom:6px"><b class="grow">Disk</b><span class="small mute">PeakCut uses ${fmtBytes(s.used)} · ${fmtBytes(s.free)} free of ${fmtBytes(s.total)}</span></div>
      <div class="bar-used"><div style="width:${usedPct}%"></div></div></div>
    <label class="field">Auto-delete source videos <span class="hint">Downloaded and uploaded source videos are deleted after this many days. Clips are kept. 0 = never.</span>
      <div class="row"><input class="input" style="width:120px" type="number" min="0" data-days value="${s.auto_delete_days}"><span class="mute">days</span><button class="btn" data-savedays>Save</button></div></label>
  </div></div>`;
  const $ = (q) => pane.querySelector(q);
  $("[data-open]").onclick = () => api("/api/storage/open", { method: "POST", body: {} }).catch((e) => toast(e.message, true));
  $("[data-savedir]").onclick = async () => { try { await api("/api/settings", { method: "PUT", body: { library_dir: $("[data-dir]").value } }); toast("Library folder saved."); storagePane(pane); } catch (e) { toast(e.message, true); } };
  $("[data-savedays]").onclick = async () => { try { await api("/api/settings", { method: "PUT", body: { auto_delete_days: $("[data-days]").value } }); toast("Saved."); } catch (e) { toast(e.message, true); } };
}

// ---------------- Preferences ----------------
async function prefsPane(pane) {
  const s = await api("/api/settings");
  const links = [...s.header_links];
  while (links.length < 2) links.push({ label: "", url: "" });
  const o = s.clip_options;
  pane.innerHTML = `<div style="display:flex;flex-direction:column;gap:14px">
    <div class="card"><div class="form">
      <div class="card-h" style="margin:0"><h2>Earnings estimate</h2></div>
      <label class="field">RPM (USD per 1,000 views) <span class="hint">Used for “Est. earnings” on Home. Shorts typically earn $0.02-$0.10; check your YouTube Studio for your real number.</span>
        <input class="input" style="width:160px" type="number" step="0.01" min="0" data-rpm value="${s.rpm}"></label>
    </div></div>
    <div class="card"><div class="form">
      <div class="card-h" style="margin:0"><h2>Top-right header links</h2></div>
      <div data-links style="display:flex;flex-direction:column;gap:8px">${links.map((l, i) => linkRow(l, i)).join("")}</div>
      <div><button class="btn btn-sm" data-addlink>${icon("plus")}Add link</button></div>
    </div></div>
    <div class="card"><div class="form">
      <div class="card-h" style="margin:0"><h2>Appearance</h2></div>
      <label class="field">App name<input class="input" style="max-width:280px" data-name maxlength="30" value="${esc(s.app_name)}"></label>
      <div class="field">Theme<div class="seg" data-theme>${["light", "dark", "system"].map((t) => `<button data-t="${t}" class="${s.theme === t ? "on" : ""}">${t[0].toUpperCase() + t.slice(1)}</button>`).join("")}</div></div>
    </div></div>
    <div class="card"><div class="form">
      <div class="card-h" style="margin:0"><h2>Default clip options</h2></div>
      <div class="row"><label class="field">Clips<input class="input" style="width:90px" type="number" data-o="clips" value="${o.clips}"></label>
        <label class="field">Min (s)<input class="input" style="width:90px" type="number" data-o="min" value="${o.min}"></label>
        <label class="field">Max (s)<input class="input" style="width:90px" type="number" data-o="max" value="${o.max}"></label>
        <label class="field">Layout<select class="select" style="width:130px" data-o="layout">${["blur", "zoom", "crop"].map((l) => `<option ${o.layout === l ? "selected" : ""}>${l}</option>`).join("")}</select></label></div>
    </div></div>
    <div class="card"><div class="form">
      <div class="card-h" style="margin:0"><h2>Video downloader (yt-dlp)</h2></div>
      <div class="small mute">YouTube changes often. If links stop downloading, updating yt-dlp usually fixes it. PeakCut downloads gently (a few requests at a time with short pauses) and pauses YouTube for 30 minutes if YouTube asks to confirm you're not a bot.</div>
      <div class="row"><span>Installed version: <b data-ytv>checking…</b></span>
        <button class="btn" data-ytupdate>${icon("refresh")}Update yt-dlp</button></div>
      <div data-ytresult></div>
    </div></div>
    <div class="card"><div class="form">
      <div class="card-h" style="margin:0"><h2>Speech to text</h2></div>
      <div class="small mute">PeakCut tries these in order and shows which one it used: <b>1.</b> the video's YouTube subtitles (instant, links only) · <b>2.</b> Groq Whisper API if a key is set (fast, runs in the cloud) · <b>3.</b> the local model on this PC. Each video is transcribed only once and then cached.</div>
      <label class="field">Groq API key <span class="hint">Optional. Free key at <a class="link" href="https://console.groq.com/keys" target="_blank" rel="noopener">console.groq.com/keys</a>. Audio is sent to Groq compressed (16 kHz mono) in 10-minute parts.</span>
        <div class="row"><input class="input grow" type="password" autocomplete="off" spellcheck="false" data-groq placeholder="${s.transcription && s.transcription.groq_key_last4 ? `•••• •••• ${esc(s.transcription.groq_key_last4)}  (saved - leave empty to keep it)` : "gsk_…"}">
        <button class="btn" data-savegroq>Save key</button>${s.transcription && s.transcription.groq_key_last4 ? `<button class="btn btn-ghost btn-danger" data-cleargroq>Remove</button>` : ""}</div></label>
      <label class="field">Local speech model <span class="hint">Used when there are no subtitles and no Groq key. Bigger = more accurate but slower. Runs on your NVIDIA GPU if you have one.</span>
        <select class="select" style="width:200px" data-whisper>${["tiny", "base", "small", "medium", "large-v3-turbo", "large-v3"].map((m) => `<option ${s.whisper_model === m ? "selected" : ""}>${m}</option>`).join("")}</select></label>
    </div></div>
    <div><button class="btn btn-primary" data-saveprefs>${icon("check")}Save preferences</button></div>
  </div>`;
  const $ = (q) => pane.querySelector(q);
  api("/api/ytdlp").then((r) => { $("[data-ytv]").textContent = r.version || "not found"; }).catch(() => { $("[data-ytv]").textContent = "unknown"; });
  $("[data-ytupdate]").onclick = async (e) => {
    const b = e.currentTarget; b.disabled = true;
    $("[data-ytresult]").innerHTML = `<div class="result">Updating yt-dlp… this can take a minute.</div>`;
    try {
      const r = await api("/api/ytdlp/update", { method: "POST" });
      $("[data-ytv]").textContent = r.version || "?";
      $("[data-ytresult]").innerHTML = `<div class="result ok">✓ ${esc(r.message)}</div>`;
    } catch (err) { $("[data-ytresult]").innerHTML = `<div class="result bad">✗ ${esc(err.message)}</div>`; }
    b.disabled = false;
  };
  $("[data-savegroq]").onclick = async () => {
    const k = $("[data-groq]").value.trim();
    if (!k) { toast("Paste your Groq key first.", true); return; }
    try { await api("/api/transcription", { method: "PUT", body: { groq_key: k } }); toast("Groq key saved."); prefsPane(pane); } catch (e) { toast(e.message, true); }
  };
  const cg = $("[data-cleargroq]");
  if (cg) cg.onclick = async () => { await api("/api/transcription", { method: "PUT", body: { clear_groq_key: true } }); toast("Groq key removed."); prefsPane(pane); };
  let theme = s.theme;
  $("[data-theme]").onclick = (e) => { const t = e.target.dataset.t; if (!t) return; theme = t; pane.querySelectorAll("[data-theme] button").forEach((b) => b.classList.toggle("on", b.dataset.t === t)); };
  $("[data-addlink]").onclick = () => { const n = pane.querySelectorAll("[data-link]").length; if (n < 4) $("[data-links]").append(h(linkRow({ label: "", url: "" }, n))); };
  pane.addEventListener("click", (e) => { const x = e.target.closest("[data-rmlink]"); if (x) x.closest("[data-link]").remove(); });
  $("[data-saveprefs]").onclick = async () => {
    const header_links = [...pane.querySelectorAll("[data-link]")].map((r) => ({ label: r.querySelector("[data-l]").value.trim(), url: r.querySelector("[data-u]").value.trim() })).filter((l) => l.url);
    const clip_options = {};
    pane.querySelectorAll("[data-o]").forEach((i) => (clip_options[i.dataset.o] = i.value));
    try {
      await api("/api/settings", { method: "PUT", body: { rpm: $("[data-rpm]").value, header_links, theme, app_name: $("[data-name]").value, clip_options, whisper_model: $("[data-whisper]").value } });
      await refreshBoot(); toast("Preferences saved.");
    } catch (e) { toast(e.message, true); }
  };
}

function linkRow(l, i) {
  return `<div class="row" data-link><input class="input" style="width:150px" placeholder="Label (e.g. GitHub)" data-l value="${esc(l.label)}">
    <input class="input grow" placeholder="https://github.com/you" data-u value="${esc(l.url)}">
    <button class="btn btn-ghost btn-icon" data-rmlink title="Remove">${icon("x")}</button></div>`;
}
