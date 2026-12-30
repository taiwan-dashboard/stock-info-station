// 股市資訊站 Service Worker
// 改版時把 VERSION 加一，舊快取會自動清掉。
const VERSION = "v797";
const CACHE = "stock-info-station-" + VERSION;
const APP_SHELL = [
  "./",
  "./index.html",
  "./manifest.json",
  "./icons/icon-192.png",
  "./icons/icon-512.png",
  "./icons/icon-maskable-512.png",
];

self.addEventListener("install", (event) => {
  // 用 cache:"reload" 繞過 HTTP 快取，避免把舊版 index.html 存進新快取，
  // 否則上傳新版後手機打開還是舊畫面（2026-12-20 預覽124上傳後實測）。
  event.waitUntil(
    caches.open(CACHE)
      .then((cache) => Promise.all(APP_SHELL.map((path) =>
        fetch(new Request(path, { cache: "reload" })).then((res) => {
          if (!res.ok) throw new Error(path + " " + res.status);
          return cache.put(path, res);
        })
      )))
      .then(() => self.skipWaiting())
  );
});

self.addEventListener("activate", (event) => {
  event.waitUntil(
    caches.keys()
      .then((keys) => Promise.all(keys.filter((k) => k !== CACHE).map((k) => caches.delete(k))))
      .then(() => self.clients.claim())
  );
});

self.addEventListener("fetch", (event) => {
  const url = new URL(event.request.url);
  if (url.origin !== self.location.origin) return;
  if (event.request.method !== "GET") return;

  // 資料檔（含 .json.gz）：network-first，確保拿到最新資料；離線才退回快取
  // 頁面本身（navigation / index.html）也 network-first，上傳新版後第一次打開就是新版，
  // 不用關兩次或清快取；離線才退回快取。
  if (url.pathname.includes("/data/") || event.request.mode === "navigate" || url.pathname.endsWith("/index.html") || url.pathname.endsWith("/")) {
    const isPage = event.request.mode === "navigate" || url.pathname.endsWith("/index.html") || url.pathname.endsWith("/");
    event.respondWith(
      // 頁面用 reload 繞過 GitHub Pages 的 HTTP 快取（約10分鐘），確保拿到剛上傳的新版
      (isPage ? fetch(event.request.url, { cache: "reload" }) : fetch(event.request))
        .then((res) => {
          if (res.ok) { // 快取鍵去掉 ?t=時間戳，避免每次更新都多存一份
            const copy = res.clone();
            const clean = new URL(event.request.url); clean.search = "";
            caches.open(CACHE).then((cache) => cache.put(clean.toString(), copy));
          }
          return res;
        })
        .catch(() => {
          const clean = new URL(event.request.url); clean.search = "";
          return caches.match(clean.toString())
            .then((hit) => hit || (isPage ? caches.match("./index.html") : new Response("{}",{status:504,headers:{"Content-Type":"application/json"}})));
        })
    );
    return;
  }

  // 頁面與靜態檔：cache-first，背景更新
  event.respondWith(
    caches.match(event.request).then((cached) => {
      const network = fetch(event.request)
        .then((res) => {
          if (res && res.ok && url.origin === self.location.origin) {
            const copy = res.clone();
            caches.open(CACHE).then((cache) => cache.put(event.request, copy));
          }
          return res;
        })
        .catch(() => cached);
      return cached || network;
    })
  );
});
