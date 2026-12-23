"use strict";
const $ = (s) => document.querySelector(s);
const STATUS = { "köad": "Köad", "laddar": "Laddar", "klar": "Klar", "fel": "Fel" };
let qualities = [];
let probed = null;
let pollTimer = null;
let showAll = false;
const VISIBLE = 4;

function toast(msg, isErr = false) {
  const t = $("#toast");
  t.textContent = msg;
  t.className = "toast" + (isErr ? " err" : "");
  clearTimeout(toast._t);
  toast._t = setTimeout(() => t.classList.add("hidden"), 3500);
}

async function api(method, path, body, raw = false) {
  const opts = { method, headers: {} };
  if (body !== undefined) {
    opts.body = raw ? body : JSON.stringify(body);
    if (!raw) opts.headers["Content-Type"] = "application/json";
  }
  const r = await fetch(path, opts);
  if (r.status === 204) return null;
  let data = null;
  try { data = await r.json(); } catch (_) { /* tomt svar */ }
  if (!r.ok) throw new Error((data && data.error) || `Fel ${r.status}`);
  return data;
}

function fmtDuration(s) {
  if (!s && s !== 0) return "";
  s = Math.round(s);
  const h = Math.floor(s / 3600), m = Math.floor((s % 3600) / 60), sec = String(s % 60).padStart(2, "0");
  return h ? `${h}:${String(m).padStart(2, "0")}:${sec}` : `${m}:${sec}`;
}
function fmtSize(b) {
  if (!b) return "";
  const u = ["B", "kB", "MB", "GB", "TB"]; let i = 0;
  while (b >= 1024 && i < u.length - 1) { b /= 1024; i++; }
  return `${b.toFixed(i > 1 ? 1 : 0).replace(".", ",")} ${u[i]}`;
}
function el(tag, attrs = {}, ...kids) {
  const e = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs)) {
    if (k === "class") e.className = v; else if (k.startsWith("on")) e.addEventListener(k.slice(2), v);
    else e.setAttribute(k, v);
  }
  for (const k of kids) if (k != null) e.append(k);
  return e;
}

function fmtClip(j) {
  if (j.section_start == null) return null;
  const end = j.section_end == null ? "slutet" : fmtDuration(j.section_end);
  return `Klipp ${fmtDuration(j.section_start)}–${end}`;
}

// ---------- probe ----------
async function doProbe(url) {
  url = (url || "").trim();
  if (!url) return toast("Klistra in en länk först", true);
  const card = $("#probeCard");
  card.classList.remove("hidden");
  $("#probeThumb").removeAttribute("src");
  $("#probeTitle").textContent = "Hämtar info…";
  $("#probeMeta").textContent = "";
  $("#qualityBtns").replaceChildren();
  setClip(false);
  $("#clipStart").value = ""; $("#clipEnd").value = "";
  $("#probeBtn").disabled = true;
  try {
    probed = await api("POST", "/api/probe", { url });
    $("#urlInput").value = probed.url;
    $("#probeThumb").style.visibility = "visible";
    if (probed.thumbnail) $("#probeThumb").src = probed.thumbnail;
    $("#probeTitle").textContent = probed.title || probed.url;
    $("#probeMeta").textContent = [probed.site, fmtDuration(probed.duration)].filter(Boolean).join(" · ");
    $("#qualityBtns").replaceChildren(...qualities.map((q, i) =>
      el("button", { class: i === 0 ? "pill" : "tilebtn", onclick: () => startJob(q.id) },
         i === 0 ? `${q.label} kvalitet` : q.label.replace(" (mp3)", ""))));
  } catch (e) {
    probed = null;
    $("#probeTitle").textContent = "Kunde inte hämta videon";
    $("#probeMeta").textContent = e.message;
  } finally {
    $("#probeBtn").disabled = false;
  }
}

function setClip(on) {
  $("#clipFields").classList.toggle("hidden", !on);
  $("#clipToggle").classList.toggle("on", on);
  $("#clipToggle").setAttribute("aria-expanded", String(on));
  if (on) $("#clipStart").focus();
}

async function startJob(quality) {
  if (!probed) return;
  const clipping = !$("#clipFields").classList.contains("hidden");
  const body = { url: probed.url, quality, title: probed.title, thumbnail: probed.thumbnail };
  if (clipping) { body.start = $("#clipStart").value.trim(); body.end = $("#clipEnd").value.trim(); }
  try {
    await api("POST", "/api/jobs", body);
    toast(clipping && (body.start || body.end) ? "Klippet ligger i kön" : "Lagd i kön");
    probed = null;
    $("#probeCard").classList.add("hidden");
    $("#urlInput").value = "";
    refreshJobs();
  } catch (e) { toast(e.message, true); }
}

// ---------- jobs ----------
function jobRow(j) {
  const thumb = j.thumbnail
    ? el("img", { src: j.thumbnail, alt: "", loading: "lazy", referrerpolicy: "no-referrer",
                  onerror: (e) => e.target.replaceWith(el("div", { class: "ph" })) })
    : el("div", { class: "ph" });
  let label = STATUS[j.status] || j.status;
  if (j.status === "laddar") label += ` ${Math.floor(j.progress)} %`;
  if (j.status === "klar" && j.size) label += ` · ${fmtSize(j.size)}`;
  if (j.status === "fel") label += `: ${j.error}`;
  const clip = fmtClip(j);
  const info = el("div", {},
    el("div", { class: "title" }, j.title || j.filename || j.url),
    clip ? el("div", { class: "clipinfo" }, clip) : null,
    el("div", { class: "status " + j.status }, label),
    j.status === "laddar" ? el("div", { class: "bar" }, el("i", { style: `width:${j.progress}%` })) : null);
  const done = j.status === "klar";
  const actions = el("div", { class: "actions" },
    done ? el("button", { class: "pill", onclick: () => play(j) }, "▶ Spela") : null,
    done ? el("a", { class: "chip", href: `/files/${j.id}`, download: j.filename, "aria-label": "Spara i mobilen" }, "Spara") : null,
    el("button", { class: "chip", onclick: () => delJob(j) }, done ? "Radera" : "Ta bort"));
  return el("div", { class: "job" }, thumb, info, actions);
}

async function refreshJobs() {
  clearTimeout(pollTimer);
  let active = false;
  try {
    const jobs = await api("GET", "/api/jobs");
    const busy = jobs.filter((j) => j.status === "köad" || j.status === "laddar").length;
    const done = jobs.filter((j) => j.status === "klar").length;
    $("#jobList").replaceChildren(...(showAll ? jobs : jobs.slice(0, VISIBLE)).map(jobRow));
    $("#emptyMsg").classList.toggle("hidden", jobs.length > 0);
    $("#summary").textContent = jobs.length
      ? `${done} ${done === 1 ? "fil" : "filer"} klara.` + (busy ? ` ${busy} laddas ner just nu.` : "")
      : "Inget nedladdat än.";
    const more = $("#moreBtn");
    more.classList.toggle("hidden", jobs.length <= VISIBLE);
    more.classList.toggle("open", showAll);
    more.firstChild.textContent = showAll ? "Visa färre " : "Visa mer ";
    active = busy > 0;
  } catch (_) { /* servern nere – försök igen */ }
  checkSpace();
  pollTimer = setTimeout(refreshJobs, active ? 1000 : 10000);
}

// ---------- player ----------
function play(j) {
  const audio = /\.(mp3|m4a|opus|ogg|wav)$/i.test(j.filename || "") || j.quality === "audio";
  const v = $("#playerVideo"), a = $("#playerAudio");
  v.classList.toggle("hidden", audio); a.classList.toggle("hidden", !audio);
  const media = audio ? a : v;
  $("#playerTitle").textContent = j.title || j.filename;
  media.src = `/files/${j.id}?inline=1`;
  $("#player").classList.remove("hidden");
  media.play().catch(() => { /* användaren trycker play själv */ });
}
function closePlayer() {
  for (const m of [$("#playerVideo"), $("#playerAudio")]) { m.pause(); m.removeAttribute("src"); m.load(); }
  $("#player").classList.add("hidden");
}

async function delJob(j) {
  const msg = j.status === "klar" ? "Radera filen från servern?" : "Ta bort från listan?";
  if (!confirm(msg)) return;
  try { await api("DELETE", `/api/jobs/${j.id}`); refreshJobs(); } catch (e) { toast(e.message, true); }
}

// ---------- disk ----------
async function checkSpace() {
  if (checkSpace._t && Date.now() - checkSpace._t < 60000) return;
  checkSpace._t = Date.now();
  try {
    const s = await api("GET", "/api/status");
    const w = $("#spaceWarn");
    w.classList.toggle("hidden", !s.low_space && !s.disk_problem);
    w.classList.toggle("danger", !!s.disk_problem);
    if (s.disk_problem) w.textContent = s.disk_problem;
    else if (s.low_space) w.textContent = `Bara ${fmtSize(s.free_bytes)} ledigt på servern. Radera gamla filer eller slå på automatisk radering under ⋯.`;
  } catch (_) { /* ignorera */ }
}

// ---------- settings ----------
async function loadStatus() {
  try {
    const [s, cfg] = await Promise.all([api("GET", "/api/status"), api("GET", "/api/settings")]);
    $("#stVersion").textContent = s.ytdlp_version;
    $("#stFree").textContent = `${fmtSize(s.free_bytes)} av ${fmtSize(s.total_bytes)}`;
    $("#stCookies").textContent = s.cookies ? "Uppladdade" : "Inga";
    $("#notifyUrl").value = cfg.notify_url;
    markCleanup(cfg.cleanup_days);
  } catch (e) { toast(e.message, true); }
}
function markCleanup(days) {
  for (const c of document.querySelectorAll("#cleanupChips .chip")) {
    const on = Number(c.dataset.days) === Number(days);
    c.classList.toggle("on", on); c.setAttribute("aria-checked", String(on)); c.setAttribute("role", "radio");
  }
}
async function saveSettings(changes, okMsg) {
  try { const cfg = await api("POST", "/api/settings", changes); markCleanup(cfg.cleanup_days); toast(okMsg); return true; }
  catch (e) { toast(e.message, true); return false; }
}

// ---------- init ----------
async function init() {
  $("#urlForm").addEventListener("submit", (e) => { e.preventDefault(); doProbe($("#urlInput").value); });
  $("#pasteBtn").addEventListener("click", async () => {
    try {
      const txt = await navigator.clipboard.readText();
      $("#urlInput").value = txt.trim();
      doProbe(txt);
    } catch (_) { toast("Kunde inte läsa urklipp – klistra in manuellt", true); $("#urlInput").focus(); }
  });
  $("#settingsBtn").addEventListener("click", () => { $("#sheet").classList.remove("hidden"); loadStatus(); });
  $("#sheetClose").addEventListener("click", () => $("#sheet").classList.add("hidden"));
  $("#sheet").addEventListener("click", (e) => { if (e.target.id === "sheet") $("#sheet").classList.add("hidden"); });
  $("#cookieFile").addEventListener("change", async (e) => {
    const f = e.target.files[0]; if (!f) return;
    try { await api("POST", "/api/cookies", await f.text(), true); toast("Cookies sparade"); loadStatus(); }
    catch (err) { toast(err.message, true); }
    e.target.value = "";
  });
  $("#cookieDel").addEventListener("click", async () => {
    try { await api("DELETE", "/api/cookies"); toast("Cookies borttagna"); loadStatus(); }
    catch (err) { toast(err.message, true); }
  });
  $("#clipToggle").addEventListener("click", () => setClip($("#clipFields").classList.contains("hidden")));
  $("#playerClose").addEventListener("click", closePlayer);
  $("#player").addEventListener("click", (e) => { if (e.target.id === "player") closePlayer(); });
  document.addEventListener("keydown", (e) => {
    if (e.key !== "Escape") return;
    if (!$("#player").classList.contains("hidden")) closePlayer(); else $("#sheet").classList.add("hidden");
  });
  $("#notifySave").addEventListener("click", () =>
    saveSettings({ notify_url: $("#notifyUrl").value.trim() }, $("#notifyUrl").value.trim() ? "Notisadressen sparad" : "Notiser avstängda"));
  $("#notifyTest").addEventListener("click", async () => {
    if (!(await saveSettings({ notify_url: $("#notifyUrl").value.trim() }, "Sparad"))) return;
    try { await api("POST", "/api/notify/test", {}); toast("Testnotis skickad – kolla mobilen"); }
    catch (e) { toast(e.message, true); }
  });
  $("#cleanupChips").addEventListener("click", (e) => {
    const c = e.target.closest(".chip"); if (!c) return;
    const d = Number(c.dataset.days);
    saveSettings({ cleanup_days: d }, d ? `Filer raderas efter ${d} dagar` : "Automatisk radering avstängd");
  });
  $("#moreBtn").addEventListener("click", () => { showAll = !showAll; refreshJobs(); });
  document.addEventListener("visibilitychange", () => { if (!document.hidden) refreshJobs(); });

  try { qualities = await api("GET", "/api/qualities"); } catch (_) { qualities = []; }
  const params = new URLSearchParams(location.search);
  if (params.get("fel") === "ingen-lank") toast("Hittade ingen länk i det du delade", true);
  if (params.get("url")) { $("#urlInput").value = params.get("url"); doProbe(params.get("url")); }
  if (params.toString()) history.replaceState(null, "", "/");
  refreshJobs();

  if ("serviceWorker" in navigator) navigator.serviceWorker.register("/sw.js").catch(() => {});
}
init();
