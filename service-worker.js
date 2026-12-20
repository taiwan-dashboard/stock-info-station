// 股市資訊站 Service Worker
// 改版時把 VERSION 加一，舊快取會自動清掉。
const VERSION = "v127";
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
  event.waitUntil(
    caches.open(CACHE).then((cache) => cache.addAll(APP_SHELL)).then(() => self.skipWaiting())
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
  if (event.request.method !== "GET") return;

  // 資料檔：network-first，確保拿到最新 data/stocks.json、data/filings.json 與 data/pe.json、data/market.json、data/global.json；離線才退回快取
  if (url.pathname.endsWith("/data/stocks.json") || url.pathname.endsWith("data/stocks.json") || url.pathname.endsWith("/data/filings.json") || url.pathname.endsWith("data/filings.json") || url.pathname.endsWith("/data/pe.json") || url.pathname.endsWith("data/pe.json") || url.pathname.endsWith("/data/market.json") || url.pathname.endsWith("data/market.json") || url.pathname.endsWith("/data/global.json") || url.pathname.endsWith("data/global.json")) {
    event.respondWith(
      fetch(event.request)
        .then((res) => {
          const copy = res.clone();
          caches.open(CACHE).then((cache) => cache.put(event.request, copy));
          return res;
        })
        .catch(() => caches.match(event.request))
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
