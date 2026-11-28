import type { ChartPoint } from '$lib/components/hl-analytics-chart';
import type {
	Challenge,
	DashboardChallenge,
	DashboardHabit,
	Habit,
	Occurrence,
	WeekPoint
} from '$lib/api/types';
import { percentOf } from '$lib/format/numbers';

/** A MISSED day can still be reopened by a late log until `late_deadline` (inclusive). */
export function isCorrectable(
	o: Pick<Occurrence, 'status' | 'late_deadline'>,
	now: number
): boolean {
	return o.status === 'MISSED' && Date.parse(o.late_deadline) >= now;
}

export interface TodaySummary {
	total: number;
	done: number;
	open: number;
	missed: number;
	/** Whole-number percentage of today's occurrences that are DONE (null when none are scheduled). */
	percentDone: number | null;
}

/** Computed from Activity (authoritative) only, never from the Analytics projection. */
export function summariseToday(occurrences: Pick<Occurrence, 'status'>[]): TodaySummary {
	const done = occurrences.filter((o) => o.status === 'DONE').length;
	const open = occurrences.filter((o) => o.status === 'OPEN').length;
	const missed = occurrences.filter((o) => o.status === 'MISSED').length;
	const total = occurrences.length;
	return {
		total,
		done,
		open,
		missed,
		percentDone: total ? Math.round((done / total) * 100) : null
	};
}

export interface HabitInsight {
	habitId: string;
	name: string;
	currentStreak: number | null;
	longestStreak: number | null;
	/** Fraction 0..1 as delivered; format with formatRate. null = no closed occurrences yet. */
	completionRate: number | null;
	/** Percentage 0..100 as delivered; format with formatConsistency. null = insufficient history. */
	consistency: number | null;
	analyticsKnown: boolean;
}

/** Merge authoritative habit names (Activity) with the Analytics projection (may lag or be absent). */
export function mergeInsights(
	habits: Pick<Habit, 'id' | 'name'>[],
	analytics: DashboardHabit[] | null
): HabitInsight[] {
	const byId = new Map((analytics ?? []).map((a) => [a.habit_id, a]));
	return habits.map((h) => {
		const a = byId.get(h.id);
		return {
			habitId: h.id,
			name: h.name,
			currentStreak: a ? a.current_streak : null,
			longestStreak: a ? a.longest_streak : null,
			completionRate: a?.completion_rate ?? null,
			consistency: a?.consistency_score ?? null,
			analyticsKnown: Boolean(a)
		};
	});
}

export interface ChallengeProgressRow {
	challenge: Challenge;
	progress: number;
	target: number;
	percent: number;
	status: DashboardChallenge['status'] | string;
}

/** Active participation first; progress prefers the Challenge Service (authoritative) value. */
export function challengeRows(
	mine: Challenge[],
	projected: DashboardChallenge[] | null
): ChallengeProgressRow[] {
	// First entry per challenge wins, so callers list authoritative rows before projections.
	const byId = new Map<string, DashboardChallenge>();
	for (const c of projected ?? []) if (!byId.has(c.challenge_id)) byId.set(c.challenge_id, c);
	return mine
		.filter(
			(c) => c.my_participation_status === 'ACTIVE' || c.my_participation_status === 'COMPLETED'
		)
		.map((c) => {
			const p = byId.get(c.id);
			const progress = p?.progress ?? 0;
			const target = p?.target_value ?? c.target_value;
			return {
				challenge: c,
				progress,
				target,
				percent: percentOf(progress, target),
				status: c.my_participation_status ?? p?.status ?? 'ACTIVE'
			};
		})
		.sort((a, b) => Number(a.status === 'COMPLETED') - Number(b.status === 'COMPLETED'));
}

/**
 * Eight-week ISO trend as chart points. `rate` is a FRACTION (0..1) -> percent for display.
 * `null` (no closed occurrences that week) stays `null`: the chart draws a gap, never a zero.
 */
export function trendPoints(trend: WeekPoint[]): ChartPoint[] {
	return trend.map((w) => ({
		label: w.iso_week,
		value: w.rate === null || w.rate === undefined ? null : Math.round(w.rate * 1000) / 10,
		note: w.closed ? `${w.done} of ${w.closed} closed days done` : 'no closed days'
	}));
}
