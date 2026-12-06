// A versao do build chega pela URL de registro (sw.js?v=...). Cada deploy tem
// seu cache; o activate apaga os anteriores, que guardavam chunks antigos.
const VERSION = new URL(self.location.href).searchParams.get('v') || 'dev';
const CACHE = `hiraku-${VERSION}`;

// Derive base path from SW location (e.g. /hiraku when deployed to GitHub Pages)
const BASE = self.location.pathname.replace('/sw.js', '');

// A casca do app (fallback do SPA) entra no install: sem ela, quem abriu o app
// pela primeira vez numa rota profunda ficava sem tela nenhuma offline.
self.addEventListener('install', (event) => {
  event.waitUntil(
    caches
      .open(CACHE)
      .then((c) => c.add(`${BASE}/`))
      .catch(() => {})
      .then(() => self.skipWaiting())
  );
});

self.addEventListener('activate', (event) => {
  event.waitUntil(
    caches
      .keys()
      .then((keys) =>
        Promise.all(
          keys.filter((k) => k.startsWith('hiraku-') && k !== CACHE).map((k) => caches.delete(k))
        )
      )
      .then(() => self.clients.claim())
  );
});

/** Grava so respostas boas: um 5xx de um chunk nao pode ficar servido para sempre. */
function store(request, res) {
  if (res.ok && res.type === 'basic') {
    const clone = res.clone();
    caches.open(CACHE).then((c) => c.put(request, clone));
  }
  return res;
}

function cacheFirst(request) {
  return caches.match(request).then((cached) => cached || fetch(request).then((res) => store(request, res)));
}

self.addEventListener('fetch', (event) => {
  const { request } = event;
  const url = new URL(request.url);

  if (request.method !== 'GET') return;

  // External requests (fonts, AniList, API) — network only, no caching
  if (url.origin !== self.location.origin) return;

  // O SvelteKit consulta version.json para saber se ha deploy novo: tem que
  // vir sempre da rede.
  if (url.pathname.endsWith('/_app/version.json')) return;

  // Immutable SvelteKit assets — cache first (works with any base path)
  if (url.pathname.includes('/_app/immutable/')) {
    event.respondWith(cacheFirst(request));
    return;
  }

  // Static files (icons, manifest, robots) — cache first
  if (url.pathname.match(/\.(svg|png|json|txt|webmanifest)$/)) {
    event.respondWith(cacheFirst(request));
    return;
  }

  // Navigation (HTML pages) — network first, fallback to cache
  if (request.mode === 'navigate') {
    event.respondWith(
      fetch(request)
        .then((res) => store(request, res))
        .catch(() =>
          caches.match(request).then((cached) => cached || caches.match(`${BASE}/`))
        )
    );
  }
});
