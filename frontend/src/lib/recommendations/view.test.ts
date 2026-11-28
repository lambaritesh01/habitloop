import { describe, expect, it } from 'vitest';
import type { Recommendation, ScheduleSnapshot } from '$lib/api/types';
import {
	acceptErrorView,
	needsProgress,
	normaliseEvidence,
	outcomeView,
	scheduleDiff,
	splitRecommendations,
	statusView,
	typeLabel
} from './view';

const sched = (o: Partial<ScheduleSnapshot> = {}): ScheduleSnapshot => ({
	frequency: 'WEEKLY_DAYS',
	timezone: 'Europe/Berlin',
	weekdays: [1, 2, 3, 4, 5],
	window_start: '07:00:00',
	window_end: '21:00:00',
	...o
});

describe('labels and status', () => {
	it('labels the three types', () => {
		expect(typeLabel('TIMING_SHIFT')).toBe('Improve activity timing');
		expect(typeLabel('FREQUENCY_REDUCTION')).toBe('Reduce schedule frequency');
		expect(typeLabel('FREQUENCY_INCREASE')).toBe('Increase schedule frequency');
	});
	it('only ACTIVE is actionable; all six statuses have a label', () => {
		const all = ['ACTIVE', 'ACCEPTING', 'ACCEPTED', 'DISMISSED', 'STALE', 'EXPIRED'] as const;
		for (const s of all) expect(statusView(s).label.length).toBeGreaterThan(0);
		expect(all.filter((s) => statusView(s).actionable)).toEqual(['ACTIVE']);
	});
});

describe('scheduleDiff', () => {
	it('detects a window start change (R1)', () => {
		const d = scheduleDiff(sched(), sched({ window_start: '18:00:00' }));
		expect(d.windowStart).toEqual({ from: '07:00', to: '18:00' });
		expect(d.windowEnd).toBeNull();
		expect(d.weekdaysAdded).toEqual([]);
		expect(d.changed).toBe(true);
	});
	it('detects a removed weekday (R2)', () => {
		const d = scheduleDiff(sched(), sched({ weekdays: [1, 3, 4, 5] }));
		expect(d.weekdaysRemoved).toEqual([2]);
		expect(d.summary).toContain('Removes Tue');
	});
	it('treats WEEKLY_DAYS with six days -> DAILY as adding the last day (R3)', () => {
		const d = scheduleDiff(
			sched({ weekdays: [1, 2, 3, 4, 5, 6] }),
			sched({ frequency: 'DAILY', weekdays: [1, 2, 3, 4, 5, 6, 7] })
		);
		expect(d.weekdaysAdded).toEqual([7]);
		expect(d.frequency).toEqual({ from: 'WEEKLY_DAYS', to: 'DAILY' });
	});
	it('reports no change for identical schedules', () => {
		expect(scheduleDiff(sched(), sched()).changed).toBe(false);
	});
});

describe('needsProgress', () => {
	it('computes percentages and what is missing', () => {
		const p = needsProgress({
			closed_required: 14,
			closed_observed: 7,
			done_required: 8,
			done_observed: 8
		});
		expect(p.closedPct).toBe(50);
		expect(p.donePct).toBe(100);
		expect(p.closedLeft).toBe(7);
		expect(p.text).toContain('7 more closed days');
	});
	it('clamps over-achievement', () => {
		const p = needsProgress({
			closed_required: 14,
			closed_observed: 20,
			done_required: 8,
			done_observed: 9
		});
		expect(p.closedPct).toBe(100);
		expect(p.closedLeft).toBe(0);
	});
});

describe('outcomeView', () => {
	it('shows the recommendation for RECOMMENDED / EXISTING only', () => {
		expect(outcomeView({ outcome: 'RECOMMENDED', message: 'm' }).showRecommendation).toBe(true);
		expect(outcomeView({ outcome: 'EXISTING', message: 'm' }).showRecommendation).toBe(true);
		expect(outcomeView({ outcome: 'INSUFFICIENT_HISTORY', message: 'm' }).showRecommendation).toBe(
			false
		);
	});
	it('maps BLOCKED reasons', () => {
		expect(outcomeView({ outcome: 'BLOCKED', reason: 'ANALYTICS_BEHIND', message: '' }).retry).toBe(
			true
		);
		expect(
			outcomeView({ outcome: 'BLOCKED', reason: 'PENDING_SCHEDULE_CHANGE', message: '' }).retry
		).toBe(false);
		expect(
			outcomeView({ outcome: 'BLOCKED', reason: 'DISMISSED_COOLDOWN', message: '' }).tone
		).toBe('info');
		expect(
			outcomeView({ outcome: 'BLOCKED', reason: 'DATA_INCOMPLETE', message: '' }).title
		).toContain('unavailable');
	});
});

describe('acceptErrorView (stale handling)', () => {
	it('409 STALE_RECOMMENDATION -> stale, offer check again, not retry', () => {
		const v = acceptErrorView(409, 'STALE_RECOMMENDATION');
		expect(v.kind).toBe('stale');
		expect(v.checkAgain).toBe(true);
		expect(v.retrySame).toBe(false);
		expect(v.message).toMatch(/stale/i);
	});
	it('503 -> retry the same request', () => {
		const v = acceptErrorView(503);
		expect(v.retrySame).toBe(true);
		expect(v.message).toMatch(/not been confirmed/);
	});
	it('informational 409 codes', () => {
		for (const c of ['RECOMMENDATION_DISMISSED', 'ALREADY_ACCEPTED']) {
			expect(acceptErrorView(409, c).kind).toBe('info');
		}
		expect(acceptErrorView(409, 'ACCEPTANCE_IN_PROGRESS').retrySame).toBe(true);
	});
});

describe('normaliseEvidence', () => {
	it('renders R1 evidence with buckets', () => {
		const e = normaliseEvidence({
			rule: 'R1',
			completions: 28,
			best_bucket: { start: '18:00', end: '20:00', count: 28, share_pct: 100 },
			current_bucket: { start: '06:00', end: '08:00', count: 0, share_pct: 0 },
			difference_pp: 100,
			bucket_counts: [0, 0, 0, 0, 0, 0, 0, 0, 0, 28, 0, 0]
		});
		expect(e.stats.find((s) => s.label === 'Timed completions')?.value).toBe('28');
		expect(e.stats.some((s) => s.label.startsWith('Best time'))).toBe(true);
		expect(e.buckets).toHaveLength(12);
		expect(e.buckets[9]).toEqual({ range: '18:00–20:00', count: 28 });
		expect(e.buckets[11].range).toBe('22:00–24:00');
	});
	it('renders R2 and tolerates unknown / missing keys', () => {
		const e = normaliseEvidence({
			weekday_name: 'Tuesday',
			weekday_done: 1,
			weekday_closed: 4,
			weekday_rate_pct: 25,
			overall_done: 17,
			overall_closed: 20,
			surprise: { a: 1 }
		});
		expect(e.stats).toContainEqual({ label: 'Tuesday completions', value: '1 of 4' });
		expect(e.stats).toContainEqual({ label: 'Overall completions', value: '17 of 20' });
		expect(e.buckets).toEqual([]);
		expect(normaliseEvidence({}).stats).toEqual([]);
	});
});

describe('splitRecommendations', () => {
	it('separates open from past', () => {
		const mk = (status: Recommendation['status']) => ({ status }) as Recommendation;
		const r = splitRecommendations([mk('ACTIVE'), mk('ACCEPTED'), mk('ACCEPTING'), mk('STALE')]);
		expect(r.open).toHaveLength(2);
		expect(r.past).toHaveLength(2);
	});
});
