import { describe, expect, it } from 'vitest';
import type { Cohort, Habit, WeekPoint } from '$lib/api/types';
import {
	bucketPoints,
	challengeProgressView,
	cohortView,
	habitCards,
	rateToPercent,
	trendPoints,
	weekdayPoints
} from './view';

const week = (iso: string, rate: number | null, closed = 4, done = 3): WeekPoint => ({
	iso_week: iso,
	week_start: '2026-01-01',
	closed,
	done,
	missed: closed - done,
	rate
});

describe('rate conversion', () => {
	it('converts a fraction to a percentage and keeps null', () => {
		expect(rateToPercent(0.75)).toBe(75);
		expect(rateToPercent(0.333)).toBe(33.3);
		expect(rateToPercent(null)).toBeNull();
		expect(rateToPercent(undefined)).toBeNull();
		expect(rateToPercent(0)).toBe(0);
	});
});

describe('trendPoints', () => {
	it('keeps null gaps as null (never zero)', () => {
		const pts = trendPoints([
			week('2026-W01', 1),
			week('2026-W02', null, 0, 0),
			week('2026-W03', 0, 2, 0)
		]);
		expect(pts.map((p) => p.value)).toEqual([100, null, 0]);
		expect(pts[1].note).toBe('no closed days');
		expect(pts[0].note).toBe('3 of 4 done');
	});
});

describe('timing points', () => {
	it('builds 12 buckets with zeros filled for counts', () => {
		const p = bucketPoints({ bucket_counts: [{ bucket: 9, start_hour: 18, done: 5 }] });
		expect(p).toHaveLength(12);
		expect(p[9].value).toBe(5);
		expect(p[0].value).toBe(0);
		expect(p[9].note).toBe('18:00–20:00');
	});
	it('weekdays with no closed occurrences are gaps', () => {
		const p = weekdayPoints({
			weekdays: [{ iso_weekday: 1, closed: 4, done: 3, missed: 1, rate: 0.75 }]
		});
		expect(p[0].value).toBe(75);
		expect(p[1].value).toBeNull();
		expect(p).toHaveLength(7);
	});
});

describe('habitCards', () => {
	const habit = (id: string, status: Habit['status']) => ({ id, name: `H-${id}`, status }) as Habit;
	it('joins names; null analytics shows no-data, not zero', () => {
		const cards = habitCards(
			{
				habits: [
					{
						habit_id: 'a',
						status: 'ACTIVE',
						completion_rate: 0.5,
						consistency_score: 62.4,
						current_streak: 2,
						longest_streak: 5
					}
				],
				challenges: [],
				freshness: { as_of_date: '2026-01-01', dashboard_version: 1 }
			},
			[habit('a', 'ACTIVE'), habit('b', 'ACTIVE'), habit('c', 'ARCHIVED')]
		);
		expect(cards).toHaveLength(2);
		expect(cards[0]).toMatchObject({
			name: 'H-a',
			rate: '50%',
			consistency: '62%',
			hasHistory: true
		});
		expect(cards[1]).toMatchObject({ rate: '–', consistency: '–', hasHistory: false });
	});
});

describe('cohortView', () => {
	const base: Cohort = {
		insufficient_cohort: false,
		min_cohort_size: 3,
		this_week: { iso_week: '2026-W10', active_members: 4, average_completion_rate: 0.6 },
		previous_week: { iso_week: '2026-W09', active_members: 3, average_completion_rate: null },
		me: { iso_week: '2026-W10', closed: 5, rate: 0.8 },
		top_streaks: [{ rank: 1, current_streak: 9, is_me: false }]
	};
	it('shows no values below the threshold', () => {
		const v = cohortView({ ...base, insufficient_cohort: true });
		expect(v.kind).toBe('insufficient');
		expect(JSON.stringify(v)).not.toContain('60%');
		expect(JSON.stringify(v)).toContain('3 different people');
	});
	it('compares me with the cohort and keeps a null average as no-data', () => {
		const v = cohortView(base);
		expect(v.kind).toBe('ok');
		if (v.kind === 'ok') {
			expect(v.comparison).toContain('20 percentage points above');
			expect(v.previousWeek.avg).toBe('–');
			expect(v.streaks[0]).toEqual({ rank: 1, streak: 9, isMe: false });
		}
	});
});

describe('challengeProgressView', () => {
	it('summarises participation and flags a trailing projection', () => {
		const v = challengeProgressView({
			challenge: { challenge_id: 'x', status: 'ACTIVE', visibility: 'PUBLIC' },
			participant_count: 7,
			leaderboard: [],
			me: {
				status: 'ACTIVE',
				progress: 3,
				target_value: 10,
				rank: 2,
				finalized: false,
				reconciled: false
			}
		});
		expect(v).toMatchObject({ pct: 30, rank: '#2 of 7', trailing: true, progress: '3 of 10 days' });
	});
});
