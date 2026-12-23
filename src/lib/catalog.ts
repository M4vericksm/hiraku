import type { MangaSearchResult } from './services/api';
import type { Manga } from './stores/manga.svelte';

export type CatalogOrder = 'recentes' | 'populares';

/** O que o catalogo esta mostrando. Vive na URL, para o "voltar" devolver a mesma tela. */
export interface CatalogView {
	query: string;
	order: CatalogOrder;
	/** Slug canonico. A fonte nao ordena dentro de um genero, entao ele vale no lugar da ordem. */
	genre: string;
}

export function readView(params: URLSearchParams): CatalogView {
	const query = params.get('q')?.trim() ?? '';
	const genre = query ? '' : (params.get('genero')?.trim() ?? '');
	const order = !query && !genre && params.get('ver') === 'populares' ? 'populares' : 'recentes';
	return { query, order, genre };
}

/** Parte `?...` da URL; vazia na tela inicial. Serve tambem de chave do cache. */
export function viewSearch(view: CatalogView): string {
	if (view.query) return `?q=${encodeURIComponent(view.query)}`;
	if (view.genre) return `?genero=${encodeURIComponent(view.genre)}`;
	return view.order === 'populares' ? '?ver=populares' : '';
}

export function toManga(item: MangaSearchResult): Manga {
	return {
		id: item.source_id,
		source: item.source,
		title: item.title,
		author: item.alt_titles?.[0] || '',
		coverUrl: item.cover_url ?? undefined,
		description: item.description ?? undefined,
		latestChapter: item.latest_chapter ?? undefined,
		progress: 0,
		lastReadPage: 0,
		totalPage: 0,
		addedAt: new Date().toISOString(),
		genres: item.genres ?? []
	};
}

/**
 * Junta a pagina seguinte. As listas mudam enquanto a pessoa rola e a mesma obra
 * reaparece na pagina 2; repetida, ela quebraria a chave do `{#each}`.
 */
export function mergeUnique(current: Manga[], incoming: Manga[]): Manga[] {
	const seen = new Set(current.map((m) => `${m.source}:${m.id}`));
	const out = [...current];
	for (const manga of incoming) {
		const key = `${manga.source}:${manga.id}`;
		if (seen.has(key)) continue;
		seen.add(key);
		out.push(manga);
	}
	return out;
}

/** Fontes presentes nos resultados, da que tem mais obras para a que tem menos. */
export function countSources(items: Manga[]): { id: string; count: number }[] {
	const counts = new Map<string, number>();
	for (const { source } of items) counts.set(source, (counts.get(source) ?? 0) + 1);
	return [...counts]
		.map(([id, count]) => ({ id, count }))
		.sort((a, b) => b.count - a.count || a.id.localeCompare(b.id));
}

const SOURCE_NAMES: Record<string, string> = {
	mangalivre: 'MangaLivre',
	mangalivreblog: 'MangaLivre Blog',
	mangaflix: 'MangaFlix',
	dropescan: 'Drope Scan',
	montetai: 'Monte Tai',
	arthurscan: 'Arthur Scan',
	fleurblanche: 'Fleur Blanche',
	inkapk: 'Inka PK',
	pinkrosa: 'Pink Rosa',
	apenasumafa: 'Apenas Uma Fã',
	ler999: 'Ler 999',
	hanmokku: 'Hanmokku',
	traducoesdolipe: 'Traduções do Lipe'
};

export function sourceName(id: string): string {
	return SOURCE_NAMES[id] ?? id;
}

const featured = (source: string, id: string, title: string, cover: string): Manga =>
	toManga({
		source,
		source_id: id,
		title,
		cover_url: `/image?url=${encodeURIComponent(cover)}`,
		score: 0
	});

const LIVRE = 'https://mangalivre.to/wp-content/uploads/2025/07';
const SLIME = 'https://livre.xn--c5wx58dnej.online/mui/slimeread';

/** Reserva para quando o catalogo nao responde. Todas abriam capitulo em 23/12/2026. */
export const FALLBACK_MANGAS: Manga[] = [
	featured(
		'mangalivre',
		'one-piece-ptbr',
		'One Piece',
		`${LIVRE}/One-Piece-Manga-Livre-193x278.webp`
	),
	featured('mangalivreblog', 'vagabond', 'Vagabond', `${SLIME}/536433/cover-001-f669889f60.jpg`),
	featured(
		'mangalivreblog',
		'vinland-saga',
		'Vinland Saga',
		`${SLIME}/536973/cover-001-b9378903ad.jpg`
	),
	featured(
		'mangalivreblog',
		'sousou-no-frieren',
		'Frieren: Beyond Journey’s End',
		'https://mangalivre.blog/wp-content/uploads/2026/10/cover-001-fe8e03b3.jpg'
	),
	featured(
		'mangalivreblog',
		'fullmetal-alchemist',
		'Fullmetal Alchemist',
		`${SLIME}/560762/cover-001-2ec070e4ba.jpg`
	),
	featured(
		'mangalivre',
		'the-beginning-after-the-end-ptbr',
		'The Beginning After The End',
		`${LIVRE}/The-Beginning-After-The-End-1-193x278.webp`
	),
	featured(
		'mangalivreblog',
		'tower-of-god-season-3',
		'Tower of God',
		`${SLIME}/534324/cover-001-759a37e780.jpg`
	)
];
