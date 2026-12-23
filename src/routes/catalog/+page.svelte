<script lang="ts">
	import VolumeCard from '$lib/components/VolumeCard.svelte';
	import VolumeGridSkeleton from '$lib/components/VolumeGridSkeleton.svelte';
	import { AlertTriangle, Search } from 'lucide-svelte';
	import {
		FALLBACK_MANGAS,
		countSources,
		mergeUnique,
		readView,
		sourceName,
		toManga,
		viewSearch,
		type CatalogView
	} from '$lib/catalog';
	import { mangaStore, type Manga } from '$lib/stores/manga.svelte';
	import { ApiError, BackendApiService, isAborted, type GenreInfo } from '$lib/services/api';
	import { onDestroy, onMount, untrack } from 'svelte';
	import { markReplaceNavigation } from '$lib/services/backButton';
	import { goto } from '$app/navigation';
	import { resolve } from '$app/paths';
	import { page } from '$app/state';
	import { cn } from '$lib/utils';

	/**
	 * O que esta na tela vive na URL (`?q=naruto`, `?ver=populares`,
	 * `?genero=action`): abrir uma obra desmonta a tela, e o historico do
	 * navegador (e o botao voltar do Android) devolve a mesma lista.
	 */
	const initialView = readView(page.url.searchParams);
	const CACHE_KEY = 'hiraku:catalog';
	/** Lista guardada vale pelo mesmo tempo do cache do servidor. */
	const CACHE_MAX_AGE_MS = 15 * 60_000;

	interface Listing {
		items: Manga[];
		pageNumber: number;
		hasMore: boolean;
		/** Generos com listagem, para os botoes. Vem na resposta do catalogo. */
		genres: GenreInfo[];
	}

	/** Ultima lista vista, para o voltar mostrar tudo na hora, com a rolagem no lugar. */
	function readCache(view: CatalogView): Listing | null {
		try {
			const cached = JSON.parse(sessionStorage.getItem(CACHE_KEY) ?? 'null') as
				(Listing & { key: string; savedAt: number }) | null;
			if (!cached || cached.key !== viewSearch(view)) return null;
			return Date.now() - cached.savedAt < CACHE_MAX_AGE_MS ? cached : null;
		} catch {
			return null;
		}
	}

	function writeCache() {
		try {
			sessionStorage.setItem(
				CACHE_KEY,
				JSON.stringify({ key: viewSearch(view), savedAt: Date.now(), ...listing })
			);
		} catch {
			// Cota cheia ou modo privado: so perde o atalho, a lista continua.
		}
	}

	const cachedInitial = readCache(initialView);

	let view = $state.raw<CatalogView>(initialView);
	let listing = $state.raw<Listing>(
		cachedInitial ?? { items: [], pageNumber: 0, hasMore: false, genres: [] }
	);
	let searchQuery = $state(initialView.query);
	let isLoading = $state(!cachedInitial);
	let isLoadingMore = $state(false);
	let loadError = $state<string | null>(null);
	let moreFailed = $state(false);
	/** Fonte escolhida entre os resultados da busca; vazio mostra todas. */
	let sourceFilter = $state('');

	const sources = $derived(view.query ? countSources(listing.items) : []);
	const visible = $derived(
		sourceFilter ? listing.items.filter((m) => m.source === sourceFilter) : listing.items
	);

	onMount(() => {
		if (!cachedInitial) void load(initialView);
	});

	/**
	 * Ultima URL que esta tela gravou. Se ela mudar por fora (tocar "Catalogo"
	 * no menu estando em `?q=naruto`), a tela acompanha.
	 */
	let lastSynced = viewSearch(initialView);
	$effect(() => {
		const next = readView(page.url.searchParams);
		if (viewSearch(next) === lastSynced) return;
		untrack(() => show(next));
	});

	/** Troca o que esta na tela e grava na URL, sem empilhar uma entrada no historico. */
	function show(next: CatalogView) {
		view = next;
		searchQuery = next.query;
		const search = viewSearch(next);
		lastSynced = search;
		if (search !== page.url.search) {
			markReplaceNavigation();
			// A base ja vem do resolve(); a regra so nao reconhece o `?` concatenado.
			// eslint-disable-next-line svelte/no-navigation-without-resolve
			void goto(`${resolve('/catalog')}${search}`, {
				replaceState: true,
				keepFocus: true,
				noScroll: true
			});
		}
		void load(next);
	}

	/**
	 * Cancela o pedido anterior quando um novo comeca. Sem isso, dois em voo
	 * podiam terminar fora de ordem e o mais antigo sobrescrevia a tela.
	 */
	let inFlight: AbortController | null = null;

	onDestroy(() => inFlight?.abort());

	async function load(target: CatalogView) {
		inFlight?.abort();
		const controller = new AbortController();
		inFlight = controller;
		isLoading = true;
		isLoadingMore = false;
		loadError = null;
		moreFailed = false;
		sourceFilter = '';

		try {
			listing = target.query
				? await search(target.query, controller.signal)
				: await browse(target, 1, controller.signal);
			writeCache();
		} catch (err) {
			// Cancelamento e decisao nossa, nao falha: o pedido seguinte manda.
			if (isAborted(err)) return;
			console.error('Falha ao carregar o catálogo:', err);
			loadError =
				err instanceof ApiError ? err.message : 'Não foi possível carregar. Tente de novo.';
			listing = {
				items: target.query || target.genre ? [] : FALLBACK_MANGAS,
				pageNumber: 0,
				hasMore: false,
				genres: listing.genres
			};
		} finally {
			if (inFlight === controller) {
				inFlight = null;
				isLoading = false;
			}
		}
	}

	async function search(query: string, signal: AbortSignal): Promise<Listing> {
		// Sem filtro de fonte: o backend agrega todas e ja intercala por fonte.
		const data = await BackendApiService.search(query, undefined, signal);
		return {
			items: mergeUnique([], data.map(toManga)),
			pageNumber: 1,
			hasMore: false,
			genres: listing.genres
		};
	}

	async function browse(
		target: CatalogView,
		pageNumber: number,
		signal: AbortSignal
	): Promise<Listing> {
		const data = await BackendApiService.getCatalog({ ...target, page: pageNumber }, signal);
		return {
			items: mergeUnique([], data.items.map(toManga)),
			pageNumber,
			hasMore: data.has_more,
			genres: data.genres
		};
	}

	async function loadMore() {
		if (isLoading || isLoadingMore || !listing.hasMore) return;
		const controller = new AbortController();
		inFlight = controller;
		isLoadingMore = true;
		moreFailed = false;
		try {
			const next = await browse(view, listing.pageNumber + 1, controller.signal);
			listing = { ...next, items: mergeUnique(listing.items, next.items) };
			writeCache();
		} catch (err) {
			if (isAborted(err)) return;
			moreFailed = true;
		} finally {
			if (inFlight === controller) {
				inFlight = null;
				isLoadingMore = false;
			}
		}
	}

	/** Carrega a proxima pagina um pouco antes de a pessoa chegar ao fim. */
	function autoLoad(node: HTMLElement) {
		const observer = new IntersectionObserver(
			(entries) => {
				// Depois de uma falha, so pelo botao: a tela parada no fim da
				// lista ficaria pedindo sem parar a uma fonte fora do ar.
				if (entries.some((entry) => entry.isIntersecting) && !moreFailed) void loadMore();
			},
			{ rootMargin: '600px' }
		);
		observer.observe(node);
		return { destroy: () => observer.disconnect() };
	}

	function submit(event: SubmitEvent) {
		event.preventDefault();
		show({ query: searchQuery.trim(), order: 'recentes', genre: '' });
	}

	const heading = $derived(
		view.query
			? `${listing.items.length} ${listing.items.length === 1 ? 'obra' : 'obras'}`
			: view.genre
				? (listing.genres.find((g) => g.slug === view.genre)?.label ?? '')
				: view.order === 'populares'
					? 'Mais lidos'
					: 'Capítulos novos'
	);
</script>

<svelte:head>
	<title>Catálogo • Hiraku</title>
</svelte:head>

{#snippet chip(label: string, active: boolean, onclick: () => void)}
	<button
		type="button"
		aria-pressed={active}
		{onclick}
		class={cn(
			'min-h-10 shrink-0 border px-4 font-mono text-xs font-bold whitespace-nowrap transition-colors',
			active
				? 'border-[var(--accent)] bg-[var(--accent)] text-[var(--accent-foreground)]'
				: 'border-[var(--rule)] text-[var(--text-secondary)] hover:border-[var(--accent)] hover:text-[var(--text-primary)]'
		)}
	>
		{label}
	</button>
{/snippet}

<div class="space-y-6">
	<header class="border-b border-[var(--rule)] pt-2 pb-5">
		<div class="flex items-center justify-between gap-3">
			<div class="flex items-center gap-3">
				<span class="hanko shrink-0 text-xs">目録</span>
				<h1
					class="font-serif text-3xl font-black tracking-tight text-[var(--text-primary)] uppercase sm:text-4xl"
				>
					Catálogo
				</h1>
			</div>
			{#if !isLoading && !loadError}
				<span class="text-right font-mono text-xs text-[var(--text-muted)]">{heading}</span>
			{/if}
		</div>

		<form onsubmit={submit} role="search" class="mt-5 flex gap-2">
			<div class="relative min-w-0 flex-1">
				<input
					type="search"
					bind:value={searchQuery}
					aria-label="Buscar por título"
					placeholder="Buscar por título..."
					class="h-12 w-full border border-[var(--rule)] bg-[var(--bg-secondary)] pr-16 pl-4 font-mono text-sm text-[var(--text-primary)] placeholder-[var(--text-muted)] outline-none focus:border-[var(--accent)] [&::-webkit-search-cancel-button]:hidden"
				/>
				{#if searchQuery}
					<button
						type="button"
						onclick={() => {
							searchQuery = '';
							if (view.query) show({ query: '', order: 'recentes', genre: '' });
						}}
						class="absolute top-0 right-0 h-full px-3 font-mono text-xs text-[var(--text-muted)] hover:text-[var(--text-primary)]"
					>
						Limpar
					</button>
				{/if}
			</div>
			<button
				type="submit"
				aria-label="Buscar"
				class="btn-tactile flex h-12 w-12 shrink-0 items-center justify-center border border-[var(--accent)] bg-[var(--accent)] text-[var(--accent-foreground)]"
			>
				<Search class="h-5 w-5" />
			</button>
		</form>

		{#if !view.query}
			<div
				role="group"
				aria-label="O que mostrar"
				class="-mx-4 mt-4 flex [scrollbar-width:none] gap-2 overflow-x-auto px-4 sm:mx-0 sm:flex-wrap sm:px-0"
			>
				{@render chip('Atualizados', !view.genre && view.order === 'recentes', () =>
					show({ query: '', order: 'recentes', genre: '' })
				)}
				{@render chip('Populares', view.order === 'populares', () =>
					show({ query: '', order: 'populares', genre: '' })
				)}
				{#each listing.genres as genre (genre.slug)}
					{@render chip(genre.label, view.genre === genre.slug, () =>
						show({ query: '', order: 'recentes', genre: genre.slug })
					)}
				{/each}
			</div>
		{:else if !isLoading && sources.length > 1}
			<div
				role="group"
				aria-label="Filtrar por fonte"
				class="-mx-4 mt-4 flex [scrollbar-width:none] gap-2 overflow-x-auto px-4 sm:mx-0 sm:flex-wrap sm:px-0"
			>
				{@render chip('Todas', !sourceFilter, () => (sourceFilter = ''))}
				{#each sources as { id, count } (id)}
					{@render chip(
						`${sourceName(id)} ${count}`,
						sourceFilter === id,
						() => (sourceFilter = id)
					)}
				{/each}
			</div>
		{/if}
	</header>

	<div>
		{#if isLoading}
			<!-- Skeleton no lugar da lista antiga: sem isso ela ficava na tela
			     durante a troca e parecia que nada aconteceu. -->
			<VolumeGridSkeleton count={12} />
		{:else}
			{#if loadError}
				<div
					role="alert"
					class="mb-6 flex items-start gap-3 border border-[var(--accent)] bg-[var(--accent)]/10 p-5"
				>
					<AlertTriangle class="mt-0.5 h-5 w-5 shrink-0 text-[var(--accent)]" />
					<div class="space-y-3">
						<p class="text-sm text-[var(--text-primary)]">
							{loadError}
							{#if listing.items.length > 0}
								Enquanto isso, algumas sugestões fixas.
							{/if}
						</p>
						<button
							type="button"
							onclick={() => load(view)}
							class="btn-tactile min-h-10 border border-[var(--accent)] bg-[var(--accent)] px-4 font-mono text-xs font-bold text-[var(--accent-foreground)] uppercase"
						>
							Tentar de novo
						</button>
					</div>
				</div>
			{/if}

			{#if visible.length > 0}
				<div
					class="grid grid-cols-2 gap-4 sm:grid-cols-3 sm:gap-6 md:grid-cols-4 lg:grid-cols-5 xl:grid-cols-6"
				>
					{#each visible as manga (`${manga.source}:${manga.id}`)}
						{@const saved = mangaStore.find(manga.id, manga.source)}
						<VolumeCard
							entry={saved ? { ...saved, latestChapter: manga.latestChapter } : manga}
							catalog
							inLibrary={!!saved}
						/>
					{/each}
				</div>
				{#if listing.hasMore}
					<div class="mt-8 flex flex-col items-center gap-3" use:autoLoad>
						{#if moreFailed}
							<p role="alert" class="text-sm text-[var(--text-primary)]">
								Não deu para carregar mais agora.
							</p>
						{/if}
						<button
							type="button"
							onclick={loadMore}
							disabled={isLoadingMore}
							class="btn-tactile min-h-11 border border-[var(--rule)] px-8 font-mono text-xs font-bold text-[var(--text-primary)] uppercase disabled:opacity-50"
						>
							{isLoadingMore ? 'Carregando...' : moreFailed ? 'Tentar de novo' : 'Carregar mais'}
						</button>
					</div>
				{/if}
			{:else if !loadError}
				<div
					class="registration halftone my-8 border border-[var(--rule)] bg-[var(--bg-secondary)] p-8 text-center sm:p-12"
				>
					<div class="mx-auto max-w-sm space-y-3">
						<span class="hanko mx-auto block w-fit text-sm">無</span>
						<h2
							class="font-serif text-lg font-black tracking-tight text-[var(--text-primary)] uppercase"
						>
							Nenhuma Obra Encontrada
						</h2>
						<p class="font-mono text-xs text-[var(--text-muted)]">
							Nenhuma das fontes tem esse título. Tente outro termo ou limpe a busca.
						</p>
					</div>
				</div>
			{/if}
		{/if}
	</div>
</div>
