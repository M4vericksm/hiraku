/// <reference types="@sveltejs/kit" />
/// <reference lib="webworker" />

import { build, files, version } from '$service-worker';

/**
 * O SvelteKit registra este arquivo sozinho e troca `version` a cada build.
 *
 * O app inteiro (menos de 1 MB) entra no cache no install. Guardar so o que
 * passava pela rede deixava o app sem os chunks logo depois de um deploy: eles
 * tinham sido baixados com o service worker antigo no comando, no cache que o
 * novo apaga ao assumir, e abrir offline dava tela em branco.
 */
const sw = /** @type {ServiceWorkerGlobalScope} */ (/** @type {unknown} */ (self));

const CACHE = `hiraku-${version}`;
const BASE = sw.location.pathname.replace(/\/service-worker\.js$/, '');
/** Casca do app: qualquer rota offline abre por ela. */
const SHELL = `${BASE}/`;
const ASSETS = [...build, ...files];
const PRECACHED = new Set(ASSETS);

sw.addEventListener('install', (event) => {
	event.waitUntil(
		(async () => {
			const cache = await caches.open(CACHE);
			// Se algo falhar o install falha, e o app continua com a versao
			// anterior completa em vez de trocar por uma pela metade.
			// `reload`: a casca nao pode vir velha do cache HTTP do navegador.
			await cache.addAll([new Request(SHELL, { cache: 'reload' }), ...ASSETS]);
			await sw.skipWaiting();
		})()
	);
});

sw.addEventListener('activate', (event) => {
	event.waitUntil(
		(async () => {
			// O github.io e dividido com outros projetos: so mexe nos caches daqui.
			for (const key of await caches.keys()) {
				if (key.startsWith('hiraku-') && key !== CACHE) await caches.delete(key);
			}
			await sw.clients.claim();
		})()
	);
});

sw.addEventListener('fetch', (event) => {
	const { request } = event;
	if (request.method !== 'GET') return;

	// API, imagens e fontes de texto: so rede. O version.json tambem passa
	// direto, porque nao esta na lista: e por ele que o app ve o deploy novo.
	const url = new URL(request.url);
	if (url.origin !== sw.location.origin) return;

	if (PRECACHED.has(url.pathname)) {
		event.respondWith(
			(async () => {
				const cache = await caches.open(CACHE);
				return (await cache.match(url.pathname)) ?? fetch(request);
			})()
		);
		return;
	}

	if (request.mode === 'navigate') {
		event.respondWith(
			(async () => {
				try {
					return await fetch(request);
				} catch (err) {
					const cache = await caches.open(CACHE);
					const shell = await cache.match(SHELL);
					if (shell) return shell;
					throw err;
				}
			})()
		);
	}
});
