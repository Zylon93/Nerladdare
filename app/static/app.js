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

async function startJob(quality) {
  if (!probed) return;
  try {
    await api("POST", "/api/jobs", { url: probed.url, quality, title: probed.title, thumbnail: probed.thumbnail });
    toast("Lagd i kön");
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
  const info = el("div", {},
    el("div", { class: "title" }, j.title || j.filename || j.url),
    el("div", { class: "status " + j.status }, label),
    j.status === "laddar" ? el("div", { class: "bar" }, el("i", { style: `width:${j.progress}%` })) : null);
  const actions = el("div", { class: "actions" },
    j.status === "klar" ? el("a", { class: "pill", href: `/files/${j.id}`, download: j.filename }, "Spara i mobilen") : null,
    el("button", { class: "chip", onclick: () => delJob(j) }, j.status === "klar" ? "Radera" : "Ta bort"));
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
  pollTimer = setTimeout(refreshJobs, active ? 1000 : 10000);
}

async function delJob(j) {
  const msg = j.status === "klar" ? "Radera filen från servern?" : "Ta bort från listan?";
  if (!confirm(msg)) return;
  try { await api("DELETE", `/api/jobs/${j.id}`); refreshJobs(); } catch (e) { toast(e.message, true); }
}

// ---------- settings ----------
async function loadStatus() {
  try {
    const s = await api("GET", "/api/status");
    $("#stVersion").textContent = s.ytdlp_version;
    $("#stFree").textContent = fmtSize(s.free_bytes);
    $("#stCookies").textContent = s.cookies ? "Uppladdade" : "Inga";
  } catch (e) { toast(e.message, true); }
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
