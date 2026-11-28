import { describe, expect, it } from 'vitest';
import { NO_DATA, formatConsistency, formatQuantity, formatRate, percentOf } from './numbers';
import {
	formatDate,
	formatInstant,
	formatInstantIn,
	scheduleLabel,
	todayIn,
	weekdaysLabel
} from './time';

describe('analytics number conventions', () => {
	it('completion rate is a FRACTION shown as a percentage', () => {
		expect(formatRate(0.75)).toBe('75%');
		expect(formatRate(1)).toBe('100%');
		expect(formatRate(0.333, 1)).toBe('33.3%');
	});
	it('weighted consistency is ALREADY a percentage', () => {
		expect(formatConsistency(62.5)).toBe('63%');
		expect(formatConsistency(62.5, 1)).toBe('62.5%');
	});
	it('null is "no data", never zero', () => {
		expect(formatRate(null)).toBe(NO_DATA);
		expect(formatRate(undefined)).toBe(NO_DATA);
		expect(formatConsistency(null)).toBe(NO_DATA);
		expect(formatRate(0)).toBe('0%'); // a real zero stays zero
		expect(formatConsistency(0)).toBe('0%');
	});
	it('quantities drop trailing decimals', () => {
		expect(formatQuantity('30.0000')).toBe('30');
		expect(formatQuantity('12.50')).toBe('12.5');
		expect(formatQuantity(null)).toBe(NO_DATA);
	});
	it('progress percent is clamped', () => {
		expect(percentOf('15', '30')).toBe(50);
		expect(percentOf(99, 10)).toBe(100);
		expect(percentOf(1, 0)).toBe(0);
	});
});

describe('date and schedule formatting (fixed formats, SSR-stable)', () => {
	it('formats calendar dates and instants independent of locale', () => {
		expect(formatDate('2026-11-30')).toBe('Mon 30/11/2026');
		expect(formatInstant('2026-12-29T23:00:00Z')).toBe('2026-12-29 23:00 UTC');
		expect(formatInstant(null)).toBe('–');
	});
	it('renders an instant in the habit zone (Berlin midnight)', () => {
		expect(formatInstantIn('2026-12-29T23:00:00Z', 'Europe/Berlin')).toBe(
			'30/12/2026 00:00 (Europe/Berlin)'
		);
	});
	it('labels schedules', () => {
		expect(weekdaysLabel('DAILY', [])).toBe('Every day');
		expect(weekdaysLabel('WEEKLY_DAYS', [5, 1, 3])).toBe('Mon, Wed, Fri');
		expect(
			scheduleLabel({
				frequency: 'WEEKLY_DAYS',
				weekdays: [1, 2],
				window_start: '07:00:00',
				window_end: '09:30:00',
				timezone: 'Europe/Berlin'
			})
		).toBe('Mon, Tue · 07:00–09:30 (Europe/Berlin)');
	});
	it('computes today in a zone', () => {
		const now = new Date('2026-11-30T23:30:00Z');
		expect(todayIn('UTC', now)).toBe('2026-11-30');
		expect(todayIn('Europe/Berlin', now)).toBe('2026-12-01');
		expect(todayIn('Pacific/Auckland', now)).toBe('2026-12-01');
	});
});
