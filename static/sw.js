self.addEventListener("install", (event) => {
  event.waitUntil(caches.open("balance-v1").then(cache => cache.addAll([
    "/static/app.css", "/static/icon-192.png", "/static/icon-512.png"
  ])));
});
self.addEventListener("fetch", (event) => {
  const url = new URL(event.request.url);
  if (event.request.method !== "GET" || url.origin !== self.location.origin) return;
  if (event.request.mode === "navigate") {
    event.respondWith(fetch(event.request).catch(() => new Response(
      '<meta charset="utf-8"><meta name="viewport" content="width=device-width"><title>Баланс</title><h1>Нет подключения</h1><p>Подключитесь к серверу «Баланс» и обновите страницу.</p><a href="/">Повторить</a>',
      {headers: {"Content-Type": "text/html; charset=utf-8"}}
    )));
  } else if (url.pathname.startsWith("/static/")) {
    event.respondWith(fetch(event.request).catch(() => caches.match(event.request)));
  }
});
