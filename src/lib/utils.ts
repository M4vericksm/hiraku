import { clsx, type ClassValue } from 'clsx';
import { twMerge } from 'tailwind-merge';

export function cn(...inputs: ClassValue[]) {
	return twMerge(clsx(inputs));
}

/** Formata bytes em unidade legivel (ex.: "12,4 MB"). */
export function formatBytes(bytes: number): string {
	if (!Number.isFinite(bytes) || bytes <= 0) return '0 B';

	const units = ['B', 'KB', 'MB', 'GB'];
	const exponent = Math.min(Math.floor(Math.log(bytes) / Math.log(1024)), units.length - 1);
	const value = bytes / 1024 ** exponent;
	const decimals = exponent === 0 ? 0 : 1;

	return `${value.toFixed(decimals).replace('.', ',')} ${units[exponent]}`;
}

/**
 * Ordena capitulos pelo numero, do primeiro ao ultimo (a ordem que o leitor
 * usa para anterior/proximo). A lista montada a partir dos downloads vem na
 * ordem das chaves do IndexedDB, que e texto: "10" vinha antes de "2".
 * Sem numero legivel, o capitulo vai para o fim, mantendo a ordem original.
 */
export function sortChaptersAsc<T extends { chapter?: string }>(chapters: T[]): T[] {
	const num = (c: T) => {
		const n = Number.parseFloat((c.chapter ?? '').replace(',', '.'));
		return Number.isFinite(n) ? n : Number.POSITIVE_INFINITY;
	};
	return chapters
		.map((c, i) => ({ c, i, n: num(c) }))
		.sort((a, b) => a.n - b.n || a.i - b.i)
		.map(({ c }) => c);
}
