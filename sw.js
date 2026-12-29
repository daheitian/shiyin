/* 见室听写 · Service Worker — 离线可用与缓存管理 */
const CACHE = "shiyin-v11";
const CDN = "https://dkaraush.github.io/tinyasr/";
// 分享链接平台要求每个同源请求带 sharecode，从 SW 脚本 URL 继承
const SC = new URLSearchParams(self.location.search).get("sharecode") || "";
const Q = SC ? "?sharecode=" + encodeURIComponent(SC) : "";
const ABS = rel => new URL(rel, self.location.href).href;
// 资源统一走同源代理：页面与 SW 用同一套缓存键（相对站点根 /cdn/...）
const proxyUrl = rel => ABS("./cdn/" + rel) + Q;
// 页面骨架：首次安装即预缓存，断网可打开；引擎核心由页面在加载后一次性写入缓存（避免重复下载）
const SHELL = [ABS("./") + Q, ABS("./index.html") + Q];

self.addEventListener("install", e => {
  e.waitUntil((async () => {
    const c = await caches.open(CACHE);
    await Promise.allSettled(SHELL.map(u => c.add(new Request(u, { cache: "reload" }))));
    await self.skipWaiting();
  })());
});

self.addEventListener("activate", e => {
  e.waitUntil((async () => {
    const keys = await caches.keys();
    await Promise.all(keys.filter(k => k.startsWith("shiyin-") && k !== CACHE).map(k => caches.delete(k)));
    await self.clients.claim();
  })());
});

self.addEventListener("fetch", e => {
  const req = e.request;
  if (req.method !== "GET") return;
  const url = new URL(req.url);
  // 资产：官方 CDN 直连，或本站同源代理 /cdn/
  const isAsset = url.hostname === "dkaraush.github.io" ||
    (url.origin === self.location.origin && url.pathname.includes("/cdn/"));

  // 同源导航：缓存优先（离线秒开），后台更新；未命中则联网并缓存
  if (req.mode === "navigate") {
    e.respondWith((async () => {
      const c = await caches.open(CACHE);
      const hit = await c.match(req) || await c.match(SHELL[1]) || await c.match(SHELL[0]);
      const net = fetch(req).then(fresh => {
        if (fresh.ok) c.put(req, fresh.clone()).catch(() => {});
        return fresh;
      }).catch(() => null);
      // 在线且快速返回时用最新；离线或网络慢时用缓存
      if (!hit) return (await net) || new Response("离线且尚未缓存页面，请联网打开一次。", { status: 503, headers: { "Content-Type": "text/plain; charset=utf-8" } });
      const fresh = await Promise.race([net, new Promise(r => setTimeout(() => r(null), 1200))]);
      return fresh || hit;
    })());
    return;
  }

  // 引擎与语言包：缓存优先，未命中则联网并缓存（仅缓存成功响应）
  if (isAsset) {
    e.respondWith((async () => {
      const c = await caches.open(CACHE);
      const hit = await c.match(req);
      if (hit) return hit;
      try {
        const resp = await fetch(req);
        if (resp.ok && (resp.type === "cors" || resp.type === "basic")) {
          c.put(req, resp.clone()).catch(() => {});
        }
        return resp;
      } catch {
        return new Response("离线且该资源未缓存", { status: 503 });
      }
    })());
  }
});

// 主线程指令：主动预缓存 / 清空
self.addEventListener("message", e => {
  const m = e.data || {};
  if (m.type === "precache") {
    e.waitUntil((async () => {
      const c = await caches.open(CACHE);
      await Promise.allSettled(m.urls.map(u => c.add(ABS(u) + Q)));
      e.source && e.source.postMessage({ type: "precached" });
    })());
  } else if (m.type === "clear") {
    e.waitUntil((async () => caches.delete(CACHE).then(() => e.source && e.source.postMessage({ type: "cleared" }))));
  }
});
