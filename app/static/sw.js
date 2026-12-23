// Minimal service worker: cache app shell, always go to network for API, files and sharing.
const CACHE = "nedladdare-v3";
const SHELL = ["/", "/style.css", "/app.js", "/manifest.json", "/icon.svg", "/icon-192.png"];

self.addEventListener("install", (e) => {
  e.waitUntil(caches.open(CACHE).then((c) => c.addAll(SHELL)).then(() => self.skipWaiting()));
});
self.addEventListener("activate", (e) => {
  e.waitUntil(caches.keys()
    .then((keys) => Promise.all(keys.filter((k) => k !== CACHE).map((k) => caches.delete(k))))
    .then(() => self.clients.claim()));
});
self.addEventListener("fetch", (e) => {
  const url = new URL(e.request.url);
  if (e.request.method !== "GET" || url.origin !== location.origin) return;
  if (url.pathname.startsWith("/api/") || url.pathname.startsWith("/files/") || url.pathname === "/share") return;
  // network first; only the app shell is cached (never one entry per shared link)
  const key = url.pathname;
  e.respondWith(fetch(e.request).then((r) => {
    if (r.ok && SHELL.includes(key)) {
      const copy = r.clone();
      caches.open(CACHE).then((c) => c.put(key, copy));
    }
    return r;
  }).catch(() => caches.match(key)));
});
