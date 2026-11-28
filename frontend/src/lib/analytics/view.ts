import type { ChartPoint } from '$lib/components/hl-analytics-chart';
import type {
	AnalyticsDashboard,
	ChallengeAnalytics,
	Cohort,
	DashboardHabit,
	Habit,
	TimingProfile,
	WeekPoint
} from '$lib/api/types';
import { formatConsistency, formatRate, NO_DATA } from '$lib/format/numbers';
import { WEEKDAYS } from '$lib/format/time';

/**
 * Conventions: completion rate / weekly rate are FRACTIONS (0..1) -> percent for display;
 * consistency is already a PERCENTAGE; null means "no relevant observations", never zero.
 */
export const rateToPercent = (f: number | null | undefined): number | null =>
	f === null || f === undefined || Number.isNaN(f) ? null : Math.round(f * 1000) / 10;

/** Eight-week ISO trend -> chart points. Null rate stays null (rendered as a gap). */
export function trendPoints(trend: WeekPoint[]): ChartPoint[] {
	return trend.map((w) => ({
		label: w.iso_week,
		value: rateToPercent(w.rate),
		note: w.closed > 0 ? `${w.done} of ${w.closed} done` : 'no closed days'
	}));
}

export const BUCKET_LABELS = Array.from({ length: 12 }, (_, i) => {
	const h = (n: number) => String(n).padStart(2, '0');
	return `${h(i * 2)}:00–${h(i * 2 + 2)}:00`;
});

/** Completion counts per two-hour local bucket (a COUNT chart). */
export function bucketPoints(profile: Pick<TimingProfile, 'bucket_counts'>): ChartPoint[] {
	const counts = new Array<number>(12).fill(0);
	for (const b of profile.bucket_counts)
		if (b.bucket >= 0 && b.bucket < 12) counts[b.bucket] = b.done;
	return counts.map((c, i) => ({
		label: `${String(i * 2).padStart(2, '0')}h`,
		value: c,
		note: BUCKET_LABELS[i]
	}));
}

/** Weekday completion rates; weekdays with no closed occurrences are gaps. */
export function weekdayPoints(profile: Pick<TimingProfile, 'weekdays'>): ChartPoint[] {
	const byDay = new Map(profile.weekdays.map((w) => [w.iso_weekday, w]));
	return WEEKDAYS.map((name, i) => {
		const w = byDay.get(i + 1);
		return {
			label: name,
			value: w && w.closed > 0 ? rateToPercent(w.rate ?? w.done / w.closed) : null,
			note: w && w.closed > 0 ? `${w.done} of ${w.closed} done` : 'no closed days'
		};
	});
}

export interface HabitCard {
	habitId: string;
	name: string;
	status: DashboardHabit['status'];
	rate: string;
	consistency: string;
	currentStreak: number;
	longestStreak: number;
	hasHistory: boolean;
}

/** Join the Analytics dashboard with habit names from Activity. */
export function habitCards(dash: AnalyticsDashboard | null, habits: Habit[]): HabitCard[] {
	const names = new Map(habits.map((h) => [h.id, h.name]));
	const known = new Map((dash?.habits ?? []).map((h) => [h.habit_id, h]));
	return habits
		.filter((h) => h.status === 'ACTIVE')
		.map((h) => {
			const a = known.get(h.id);
			return {
				habitId: h.id,
				name: names.get(h.id) ?? 'Habit',
				status: a?.status ?? 'UNKNOWN',
				rate: formatRate(a?.completion_rate),
				consistency: formatConsistency(a?.consistency_score),
				currentStreak: a?.current_streak ?? 0,
				longestStreak: a?.longest_streak ?? 0,
				hasHistory: a?.completion_rate !== null && a?.completion_rate !== undefined
			};
		});
}

export type CohortView =
	| { kind: 'insufficient'; text: string }
	| {
			kind: 'ok';
			thisWeek: { week: string; members: number; avg: string };
			previousWeek: { week: string; members: number; avg: string };
			me: { week: string; closed: number; rate: string };
			comparison: string;
			streaks: { rank: number; streak: number; isMe: boolean }[];
	  };

/** When the cohort is below the privacy threshold NO values are produced at all. */
export function cohortView(c: Cohort): CohortView {
	if (c.insufficient_cohort) {
		return {
			kind: 'insufficient',
			text: `Cohort insights appear once at least ${c.min_cohort_size} different people in your organisation have closed occurrences in the same week. Until then no cohort values are shown, to protect individuals.`
		};
	}
	const mine = c.me.rate;
	const avg = c.this_week.average_completion_rate;
	let comparison = 'Not enough data to compare you with the cohort yet.';
	if (mine !== null && mine !== undefined && avg !== null && avg !== undefined) {
		const diff = Math.round((mine - avg) * 100);
		comparison =
			diff === 0
				? 'Your completion rate matches the cohort average this week.'
				: `Your completion rate is ${Math.abs(diff)} percentage points ${diff > 0 ? 'above' : 'below'} the cohort average this week.`;
	}
	return {
		kind: 'ok',
		thisWeek: {
			week: c.this_week.iso_week,
			members: c.this_week.active_members,
			avg: formatRate(c.this_week.average_completion_rate)
		},
		previousWeek: {
			week: c.previous_week.iso_week,
			members: c.previous_week.active_members,
			avg: formatRate(c.previous_week.average_completion_rate)
		},
		me: { week: c.me.iso_week, closed: c.me.closed, rate: formatRate(c.me.rate) },
		comparison,
		streaks: c.top_streaks.map((s) => ({ rank: s.rank, streak: s.current_streak, isMe: s.is_me }))
	};
}

export function challengeProgressView(c: ChallengeAnalytics): {
	headline: string;
	progress: string;
	pct: number;
	rank: string;
	trailing: boolean;
} {
	const me = c.me;
	if (!me)
		return {
			headline: 'Not participating',
			progress: NO_DATA,
			pct: 0,
			rank: NO_DATA,
			trailing: false
		};
	const pct =
		me.target_value > 0 ? Math.min(100, Math.round((me.progress / me.target_value) * 100)) : 0;
	return {
		headline:
			me.status === 'COMPLETED' ? 'Completed' : me.status === 'LEFT' ? 'Left' : 'In progress',
		progress: `${me.progress} of ${me.target_value} days`,
		pct,
		rank: me.rank ? `#${me.rank} of ${c.participant_count}` : NO_DATA,
		trailing: !me.finalized
	};
}

export function chartSummaryFreshness(f: {
	as_of_date: string;
	dashboard_version: number;
	summary_updated_at?: string | null;
}): string {
	return `As of ${f.as_of_date} · projection v${f.dashboard_version}${f.summary_updated_at ? ` · summary updated ${f.summary_updated_at.slice(0, 16).replace('T', ' ')} UTC` : ''}`;
}
