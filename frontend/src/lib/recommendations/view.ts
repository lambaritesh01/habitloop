import type {
	GenerateResult,
	Recommendation,
	RecommendationStatus,
	RecommendationType,
	ScheduleSnapshot
} from '$lib/api/types';
import { clock, weekdaysLabel, WEEKDAYS } from '$lib/format/time';

export const TYPE_LABEL: Record<RecommendationType, string> = {
	TIMING_SHIFT: 'Improve activity timing',
	FREQUENCY_REDUCTION: 'Reduce schedule frequency',
	FREQUENCY_INCREASE: 'Increase schedule frequency'
};
export const RULE_LABEL: Record<'R1' | 'R2' | 'R3', string> = {
	R1: 'R1 · timing',
	R2: 'R2 · fewer days',
	R3: 'R3 · more days'
};

export function typeLabel(t: RecommendationType): string {
	return TYPE_LABEL[t] ?? t;
}

export interface StatusView {
	label: string;
	badge: 'ok' | 'warn' | 'danger' | 'info' | 'brand' | '';
	actionable: boolean;
	hint: string;
}

export function statusView(s: RecommendationStatus): StatusView {
	switch (s) {
		case 'ACTIVE':
			return {
				label: 'Suggested',
				badge: 'brand',
				actionable: true,
				hint: 'Waiting for your decision.'
			};
		case 'ACCEPTING':
			return {
				label: 'Applying…',
				badge: 'info',
				actionable: false,
				hint: 'The schedule change is being applied. If this does not finish, try Accept again.'
			};
		case 'ACCEPTED':
			return {
				label: 'Accepted',
				badge: 'ok',
				actionable: false,
				hint: 'The schedule change was applied.'
			};
		case 'DISMISSED':
			return {
				label: 'Dismissed',
				badge: '',
				actionable: false,
				hint: 'You dismissed this suggestion.'
			};
		case 'STALE':
			return {
				label: 'Out of date',
				badge: 'warn',
				actionable: false,
				hint: 'The schedule changed after this was suggested.'
			};
		case 'EXPIRED':
			return {
				label: 'Expired',
				badge: '',
				actionable: false,
				hint: 'This suggestion is too old to apply.'
			};
		default:
			return { label: String(s), badge: '', actionable: false, hint: '' };
	}
}

// ---- schedule diff ---------------------------------------------------------------------------------
export interface ScheduleDiff {
	changed: boolean;
	frequency: { from: string; to: string } | null;
	windowStart: { from: string; to: string } | null;
	windowEnd: { from: string; to: string } | null;
	weekdaysAdded: number[];
	weekdaysRemoved: number[];
	timezone: { from: string; to: string } | null;
	summary: string[];
}

const expand = (s: ScheduleSnapshot): number[] =>
	s.frequency === 'DAILY' ? [1, 2, 3, 4, 5, 6, 7] : [...s.weekdays].sort((a, b) => a - b);

export function scheduleDiff(a: ScheduleSnapshot, b: ScheduleSnapshot): ScheduleDiff {
	const before = expand(a);
	const after = expand(b);
	const added = after.filter((d) => !before.includes(d));
	const removed = before.filter((d) => !after.includes(d));
	const d: ScheduleDiff = {
		changed: false,
		frequency: a.frequency !== b.frequency ? { from: a.frequency, to: b.frequency } : null,
		windowStart:
			clock(a.window_start) !== clock(b.window_start)
				? { from: clock(a.window_start), to: clock(b.window_start) }
				: null,
		windowEnd:
			clock(a.window_end) !== clock(b.window_end)
				? { from: clock(a.window_end), to: clock(b.window_end) }
				: null,
		weekdaysAdded: added,
		weekdaysRemoved: removed,
		timezone: a.timezone !== b.timezone ? { from: a.timezone, to: b.timezone } : null,
		summary: []
	};
	if (d.windowStart) d.summary.push(`Window starts ${d.windowStart.from} → ${d.windowStart.to}`);
	if (d.windowEnd) d.summary.push(`Window ends ${d.windowEnd.from} → ${d.windowEnd.to}`);
	if (added.length) d.summary.push(`Adds ${added.map((n) => WEEKDAYS[n - 1]).join(', ')}`);
	if (removed.length) d.summary.push(`Removes ${removed.map((n) => WEEKDAYS[n - 1]).join(', ')}`);
	if (d.frequency) d.summary.push(`Frequency ${d.frequency.from} → ${d.frequency.to}`);
	if (d.timezone) d.summary.push(`Time zone ${d.timezone.from} → ${d.timezone.to}`);
	d.changed = d.summary.length > 0;
	return d;
}

export function describeSchedule(s: ScheduleSnapshot): string {
	return `${weekdaysLabel(s.frequency, s.weekdays)} · ${clock(s.window_start)}–${clock(s.window_end)} (${s.timezone})`;
}

// ---- generate outcomes -----------------------------------------------------------------------------
export interface Needs {
	closed_required: number;
	closed_observed: number;
	done_required: number;
	done_observed: number;
}
export interface NeedsProgress {
	closedPct: number;
	donePct: number;
	closedLeft: number;
	doneLeft: number;
	text: string;
}
export function needsProgress(n: Needs): NeedsProgress {
	const pct = (v: number, r: number) =>
		r > 0 ? Math.max(0, Math.min(100, Math.round((v / r) * 100))) : 100;
	const closedLeft = Math.max(0, n.closed_required - n.closed_observed);
	const doneLeft = Math.max(0, n.done_required - n.done_observed);
	const parts: string[] = [];
	if (closedLeft) parts.push(`${closedLeft} more closed day${closedLeft === 1 ? '' : 's'}`);
	if (doneLeft) parts.push(`${doneLeft} more completion${doneLeft === 1 ? '' : 's'}`);
	return {
		closedPct: pct(n.closed_observed, n.closed_required),
		donePct: pct(n.done_observed, n.done_required),
		closedLeft,
		doneLeft,
		text: parts.length
			? `Needs ${parts.join(' and ')} under the current schedule.`
			: 'Requirements met; try again shortly.'
	};
}

export interface OutcomeView {
	tone: 'ok' | 'info' | 'warn';
	title: string;
	text: string;
	/** Offer a "try again" action. */
	retry: boolean;
	showRecommendation: boolean;
}

export function outcomeView(
	r: Pick<GenerateResult, 'outcome' | 'reason' | 'message'>
): OutcomeView {
	switch (r.outcome) {
		case 'RECOMMENDED':
			return {
				tone: 'ok',
				title: 'New suggestion',
				text: r.message,
				retry: false,
				showRecommendation: true
			};
		case 'EXISTING':
			return {
				tone: 'info',
				title: 'Current suggestion',
				text: r.message,
				retry: false,
				showRecommendation: true
			};
		case 'INSUFFICIENT_HISTORY':
			return {
				tone: 'info',
				title: 'Not enough history yet',
				text: 'Suggestions need a track record under your current schedule.',
				retry: false,
				showRecommendation: false
			};
		case 'NO_QUALIFYING_RECOMMENDATION':
			return {
				tone: 'info',
				title: 'No change suggested',
				text: 'Your recent activity does not call for a change.',
				retry: false,
				showRecommendation: false
			};
		default:
			return blockedView(r.reason ?? null);
	}
}

function blockedView(reason: string | null): OutcomeView {
	const base = { tone: 'warn' as const, showRecommendation: false };
	switch (reason) {
		case 'PENDING_SCHEDULE_CHANGE':
			return {
				...base,
				title: 'A schedule change is already waiting',
				text: 'Suggestions resume once the pending change takes effect.',
				retry: false
			};
		case 'HABIT_ARCHIVED':
			return {
				...base,
				title: 'Habit archived',
				text: 'Archived habits get no suggestions.',
				retry: false
			};
		case 'ANALYTICS_BEHIND':
			return {
				...base,
				title: 'Analytics is catching up',
				text: 'Your latest activity is still being processed. Try again in a few seconds.',
				retry: true
			};
		case 'DISMISSED_COOLDOWN':
			return {
				tone: 'info',
				title: 'Nothing new to suggest',
				text: 'You dismissed this suggestion recently; it will not be offered again for now.',
				retry: false,
				showRecommendation: false
			};
		case 'DATA_INCOMPLETE':
		default:
			return {
				...base,
				title: 'Suggestions are unavailable right now',
				text: 'We could not prepare a suggestion for this habit. Please try again later.',
				retry: false
			};
	}
}

// ---- accept / dismiss errors ----------------------------------------------------------------------
export interface ActionErrorView {
	kind: 'stale' | 'info' | 'unavailable' | 'other';
	message: string;
	/** Re-post the same request. */
	retrySame: boolean;
	/** Offer "check again" (generate). */
	checkAgain: boolean;
}

export function acceptErrorView(
	status: number,
	code?: string,
	fallback = 'Something went wrong.'
): ActionErrorView {
	if (status === 503 || status === 502 || status === 504) {
		return {
			kind: 'unavailable',
			message:
				'We could not reach the schedule service. Your change has not been confirmed — try again.',
			retrySame: true,
			checkAgain: false
		};
	}
	if (status === 409) {
		switch (code) {
			case 'STALE_RECOMMENDATION':
				return {
					kind: 'stale',
					message:
						'This suggestion is stale: your schedule changed or the suggestion expired. Nothing was changed.',
					retrySame: false,
					checkAgain: true
				};
			case 'RECOMMENDATION_DISMISSED':
				return {
					kind: 'info',
					message: 'This suggestion was dismissed.',
					retrySame: false,
					checkAgain: false
				};
			case 'ALREADY_ACCEPTED':
				return {
					kind: 'info',
					message: 'This suggestion was already accepted.',
					retrySame: false,
					checkAgain: false
				};
			case 'ACCEPTANCE_IN_PROGRESS':
				return {
					kind: 'info',
					message: 'Applying is already in progress. Try Accept again in a moment.',
					retrySame: true,
					checkAgain: false
				};
			default:
				return { kind: 'stale', message: fallback, retrySame: false, checkAgain: true };
		}
	}
	return { kind: 'other', message: fallback, retrySame: false, checkAgain: false };
}

// ---- evidence ---------------------------------------------------------------------------------------
export interface EvidenceView {
	stats: { label: string; value: string }[];
	buckets: { range: string; count: number }[];
}

const num = (v: unknown): number | null => (typeof v === 'number' && Number.isFinite(v) ? v : null);

/** Render only the keys that exist; unknown keys are ignored. */
export function normaliseEvidence(e: Record<string, unknown>): EvidenceView {
	const stats: EvidenceView['stats'] = [];
	const add = (label: string, v: string | null) => {
		if (v !== null) stats.push({ label, value: v });
	};
	const of = (done: unknown, closed: unknown) =>
		num(done) !== null && num(closed) !== null ? `${num(done)} of ${num(closed)}` : null;
	const pct = (v: unknown) => (num(v) !== null ? `${num(v)}%` : null);
	const best = e.best_bucket as Record<string, unknown> | undefined;
	const cur = e.current_bucket as Record<string, unknown> | undefined;
	if (num(e.completions) !== null) add('Timed completions', String(e.completions));
	if (best && num(best.count) !== null) {
		add(`Best time (${best.start}–${best.end})`, `${best.count} (${pct(best.share_pct) ?? '?'})`);
	}
	if (cur && num(cur.count) !== null) {
		add(
			`Current start time (${cur.start}–${cur.end})`,
			`${cur.count} (${pct(cur.share_pct) ?? '?'})`
		);
	}
	add('Difference', num(e.difference_pp) !== null ? `${e.difference_pp} percentage points` : null);
	if (typeof e.weekday_name === 'string') {
		add(`${e.weekday_name} completions`, of(e.weekday_done, e.weekday_closed));
		add(`${e.weekday_name} rate`, pct(e.weekday_rate_pct));
	}
	add('Overall completions', of(e.overall_done, e.overall_closed));
	add('Overall rate', pct(e.overall_rate_pct));
	add('Last 21 days', of(e.last21_done, e.last21_closed));
	add('Last 21 days rate', pct(e.last21_rate_pct));
	add('Completed in last 7 days', num(e.last7_done) !== null ? String(e.last7_done) : null);
	if (typeof e.best_weekday_name === 'string') {
		add(`Strongest day (${e.best_weekday_name})`, of(e.best_weekday_done, e.best_weekday_closed));
	}
	const buckets: EvidenceView['buckets'] = [];
	if (Array.isArray(e.bucket_counts)) {
		e.bucket_counts.forEach((c, i) => {
			const n = num(c);
			if (n === null) return;
			const h = (x: number) => String(x).padStart(2, '0');
			buckets.push({
				range: `${h(i * 2)}:00–${h(i * 2 + 2 === 24 ? 24 : i * 2 + 2)}:00`,
				count: n
			});
		});
	}
	return { stats, buckets };
}

/** Group history so the newest recommendation per habit comes first and ACTIVE ones are on top. */
export function splitRecommendations(list: Recommendation[]): {
	open: Recommendation[];
	past: Recommendation[];
} {
	const open = list.filter((r) => r.status === 'ACTIVE' || r.status === 'ACCEPTING');
	const past = list.filter((r) => !(r.status === 'ACTIVE' || r.status === 'ACCEPTING'));
	return { open, past };
}
