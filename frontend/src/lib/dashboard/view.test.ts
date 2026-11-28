import { describe, expect, it } from 'vitest';
import type { Challenge, DashboardHabit, Occurrence, WeekPoint } from '$lib/api/types';
import { buildPulse, pulseSignature } from './pulse';
import { challengeRows, isCorrectable, mergeInsights, summariseToday, trendPoints } from './view';

const occ = (over: Partial<Occurrence> = {}): Occurrence => ({
	id: '11111111-1111-4111-8111-111111111111',
	habit_id: 'h1',
	schedule_version_id: 'v1',
	local_date: '2026-11-28',
	status: 'OPEN',
	progress_value: '0',
	target_value: '1',
	window_start_utc: '2026-11-28T06:00:00Z',
	window_end_utc: '2026-11-28T08:00:00Z',
	closes_at: '2026-11-28T23:00:00Z',
	late_deadline: '2026-11-29T23:00:00Z',
	late: false,
	completed_at: null,
	missed_reason: null,
	state_version: 1,
	...over
});

describe('dashboard view-models', () => {
	it('a MISSED day is correctable until the inclusive late deadline', () => {
		const now = Date.parse('2026-11-29T12:00:00Z');
		expect(isCorrectable(occ({ status: 'MISSED' }), now)).toBe(true);
		expect(
			isCorrectable(occ({ status: 'MISSED', late_deadline: '2026-11-29T12:00:00Z' }), now)
		).toBe(true);
		expect(
			isCorrectable(occ({ status: 'MISSED', late_deadline: '2026-11-29T11:59:59Z' }), now)
		).toBe(false);
		expect(isCorrectable(occ({ status: 'DONE' }), now)).toBe(false);
		expect(isCorrectable(occ({ status: 'OPEN' }), now)).toBe(false);
	});

	it('summarises today from Activity states only (no invented COMPLETED state)', () => {
		const s = summariseToday([
			{ status: 'DONE' },
			{ status: 'OPEN' },
			{ status: 'MISSED' },
			{ status: 'DONE' }
		]);
		expect(s).toEqual({ total: 4, done: 2, open: 1, missed: 1, percentDone: 50 });
		expect(summariseToday([]).percentDone).toBeNull();
	});

	it('merges Analytics into authoritative habits and keeps null as unknown, not zero', () => {
		const analytics: DashboardHabit[] = [
			{
				habit_id: 'h1',
				status: 'ACTIVE',
				completion_rate: 0.75,
				consistency_score: 62.5,
				current_streak: 3,
				longest_streak: 5
			},
			{
				habit_id: 'h2',
				status: 'ACTIVE',
				completion_rate: null,
				consistency_score: null,
				current_streak: 0,
				longest_streak: 0
			}
		];
		const r = mergeInsights(
			[
				{ id: 'h1', name: 'Run' },
				{ id: 'h2', name: 'Read' },
				{ id: 'h3', name: 'New' }
			],
			analytics
		);
		expect(r[0]).toMatchObject({
			completionRate: 0.75,
			consistency: 62.5,
			currentStreak: 3,
			analyticsKnown: true
		});
		expect(r[1]).toMatchObject({ completionRate: null, consistency: null, analyticsKnown: true });
		expect(r[2]).toMatchObject({
			completionRate: null,
			currentStreak: null,
			analyticsKnown: false
		});
		expect(mergeInsights([{ id: 'h1', name: 'Run' }], null)[0].analyticsKnown).toBe(false);
	});

	it('trend points convert fractions to percent and keep null gaps as null', () => {
		const trend: WeekPoint[] = [
			{
				iso_week: '2026-W46',
				week_start: '2026-11-09',
				closed: 7,
				done: 5,
				missed: 2,
				rate: 5 / 7
			},
			{ iso_week: '2026-W47', week_start: '2026-11-16', closed: 0, done: 0, missed: 0, rate: null },
			{ iso_week: '2026-W48', week_start: '2026-11-23', closed: 4, done: 0, missed: 4, rate: 0 }
		];
		const p = trendPoints(trend);
		expect(p[0].value).toBe(71.4);
		expect(p[1].value).toBeNull(); // a gap, never zero
		expect(p[2].value).toBe(0); // a real zero is still zero
		expect(p[1].note).toBe('no closed days');
	});

	it('challenge rows prefer authoritative progress and show only participation', () => {
		const ch = (id: string, status: string | null): Challenge => ({
			id,
			name: id,
			description: null,
			visibility: 'PUBLIC',
			community_id: null,
			starts_on: '2026-11-01',
			ends_on: '2026-12-01',
			target_type: 'DONE_DAYS',
			target_value: 10,
			status: 'ACTIVE',
			phase: 'RUNNING',
			participant_count: 3,
			can_manage: false,
			my_participation_status: status,
			my_invitation_id: null
		});
		const rows = challengeRows(
			[ch('a', 'ACTIVE'), ch('b', 'COMPLETED'), ch('c', null), ch('d', 'LEFT')],
			[
				{ challenge_id: 'a', status: 'ACTIVE', progress: 4, target_value: 10, finalized: false },
				{ challenge_id: 'a', status: 'ACTIVE', progress: 1, target_value: 10, finalized: false },
				{ challenge_id: 'b', status: 'COMPLETED', progress: 10, target_value: 10, finalized: true }
			]
		);
		expect(rows.map((r) => r.challenge.id)).toEqual(['a', 'b']);
		expect(rows[0]).toMatchObject({ progress: 4, percent: 40 });
		expect(rows[1]).toMatchObject({ status: 'COMPLETED', percent: 100 });
	});
});

describe('pulse', () => {
	const o = occ();
	it('signature changes with activity state, projection version and events, not with time', () => {
		const base = { occurrences: [o], analytics: null, events: [] as { status: 'PROCESSED' }[] };
		const a = buildPulse({ ...base, now: new Date('2026-11-28T10:00:00Z') });
		const b = buildPulse({ ...base, now: new Date('2026-11-28T10:05:00Z') });
		expect(pulseSignature(a)).toBe(pulseSignature(b));
		const done = buildPulse({
			...base,
			occurrences: [occ({ status: 'DONE', state_version: 2, progress_value: '1' })]
		});
		expect(pulseSignature(done)).not.toBe(pulseSignature(a));
		const withEvent = buildPulse({ ...base, events: [{ status: 'PROCESSED' }] });
		expect(pulseSignature(withEvent)).not.toBe(pulseSignature(a));
	});

	it('counts pending events (RECEIVED and RETRY) separately from processed ones', () => {
		const p = buildPulse({
			occurrences: [],
			analytics: null,
			events: [
				{ status: 'RECEIVED' },
				{ status: 'RETRY' },
				{ status: 'PROCESSED' },
				{ status: 'REJECTED' }
			]
		});
		expect(p.pendingEvents).toBe(2);
		expect(p.processedEvents).toBe(1);
		expect(p.analyticsVersion).toBeNull();
	});
});
