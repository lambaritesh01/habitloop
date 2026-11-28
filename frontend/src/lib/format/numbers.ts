/**
 * Number conventions of the Analytics API:
 *  - completion rate / weekly rate: FRACTION 0..1  -> shown as a percentage
 *  - weighted consistency score:   PERCENTAGE 0..100 -> shown as is
 *  - null: no relevant observations / insufficient history -> never rendered as 0
 */
export const NO_DATA = '–';

export function formatRate(fraction: number | null | undefined, digits = 0): string {
	if (fraction === null || fraction === undefined || Number.isNaN(fraction)) return NO_DATA;
	return `${(fraction * 100).toFixed(digits)}%`;
}

export function formatConsistency(score: number | null | undefined, digits = 0): string {
	if (score === null || score === undefined || Number.isNaN(score)) return NO_DATA;
	return `${score.toFixed(digits)}%`;
}

/** Decimal strings from the API ("30.0000") shown without noise ("30"). */
export function formatQuantity(v: string | number | null | undefined): string {
	if (v === null || v === undefined || v === '') return NO_DATA;
	const n = typeof v === 'number' ? v : Number(v);
	if (!Number.isFinite(n)) return String(v);
	return Number.isInteger(n) ? String(n) : String(Number(n.toFixed(2)));
}

export function pluralise(n: number, one: string, many = `${one}s`): string {
	return `${n} ${n === 1 ? one : many}`;
}

/** Percentage of target reached, clamped 0..100 (for progress bars). */
export function percentOf(value: string | number, target: string | number): number {
	const v = Number(value);
	const t = Number(target);
	if (!Number.isFinite(v) || !Number.isFinite(t) || t <= 0) return 0;
	return Math.max(0, Math.min(100, Math.round((v / t) * 100)));
}
