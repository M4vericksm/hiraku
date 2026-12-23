import { describe, expect, it } from 'vitest';
import {
	FALLBACK_MANGAS,
	countSources,
	mergeUnique,
	readView,
	toManga,
	viewSearch
} from './catalog';

const manga = (source: string, id: string) =>
	toManga({ source, source_id: id, title: id, score: 0 });
const view = (search: string) => readView(new URLSearchParams(search));

describe('o que o catalogo mostra', () => {
	it('vai para a URL e volta igual', () => {
		for (const search of ['', '?ver=populares', '?genero=martial-arts', '?q=solo%20leveling']) {
			expect(viewSearch(view(search))).toBe(search);
		}
	});

	it('da prioridade a busca, depois ao genero', () => {
		expect(view('?q=naruto&genero=action&ver=populares')).toEqual({
			query: 'naruto',
			genre: '',
			order: 'recentes'
		});
		expect(view('?genero=action&ver=populares')).toEqual({
			query: '',
			genre: 'action',
			order: 'recentes'
		});
	});

	it('ignora valor desconhecido e espaco solto', () => {
		expect(view('?ver=xyz&q=%20')).toEqual({ query: '', genre: '', order: 'recentes' });
	});
});

describe('listas', () => {
	it('junta paginas sem repetir a obra, mas separa fontes', () => {
		const first = [manga('a', '1'), manga('a', '2')];
		const merged = mergeUnique(first, [manga('a', '2'), manga('b', '2'), manga('b', '2')]);
		expect(merged.map((m) => `${m.source}:${m.id}`)).toEqual(['a:1', 'a:2', 'b:2']);
		expect(first).toHaveLength(2);
	});

	it('conta as fontes da maior para a menor', () => {
		expect(countSources([manga('b', '1'), manga('a', '1'), manga('b', '2')])).toEqual([
			{ id: 'b', count: 2 },
			{ id: 'a', count: 1 }
		]);
	});

	it('aceita os nulos que a API manda', () => {
		const item = { source: 'a', source_id: '1', title: 'X', score: 0, latest_chapter: null };
		expect(toManga(item).latestChapter).toBeUndefined();
		expect(toManga({ ...item, latest_chapter: '372' }).latestChapter).toBe('372');
	});

	it('a reserva nao tem obra repetida', () => {
		expect(mergeUnique([], FALLBACK_MANGAS)).toHaveLength(FALLBACK_MANGAS.length);
	});
});
