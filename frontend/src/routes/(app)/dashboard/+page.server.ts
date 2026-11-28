import { logAction, markMissedAction, DONE_NOTICES } from '$lib/server/activity-actions';
import { guarded, settle } from '$lib/server/guard';
import { soft } from '$lib/server/pulse';
import { buildPulse } from '$lib/dashboard/pulse';
import {
	challengeRows,
	isCorrectable,
	mergeInsights,
	summariseToday,
	trendPoints
} from '$lib/dashboard/view';
import { todayIn } from '$lib/format/time';
import type { DashboardChallenge, Habit, Occurrence } from '$lib/api/types';
import type { Actions, PageServerLoad } from './$types';

function dayBefore(iso: string): string {
	const d = new Date(`${iso}T00:00:00Z`);
	d.setUTCDate(d.getUTCDate() - 1);
	return d.toISOString().slice(0, 10);
}

export const load: PageServerLoad = async (event) => {
	event.depends('app:dashboard');
	const now = Date.now();
	const { user } = await event.parent();

	return guarded(event, async (api) => {
		// Authoritative state (required): habits and today's occurrences come from Activity only.
		const [habits, today] = await Promise.all([
			api.activity.habits('ACTIVE'),
			api.activity.todayOccurrences()
		]);
		const habitById = new Map(habits.map((h) => [h.id, h]));

		// Projections and secondary panels (each may fail on its own without blanking the page).
		const [analytics, mine, recs, events] = await Promise.all([
			settle(event, api.analytics.dashboard()),
			settle(event, api.challenge.challenges('mine')),
			settle(event, api.recommendation.list({ status: 'ACTIVE', limit: 10 })),
			soft(api.integration.events({ limit: 10 }))
		]);

		// Yesterday's MISSED days that a late log can still correct (authoritative, per habit).
		const recent = await Promise.all(
			habits.slice(0, 8).map(async (h: Habit) => {
				const tz = h.schedule?.timezone ?? user.timezone;
				const t = todayIn(tz);
				const rows = await soft(api.activity.occurrences(h.id, dayBefore(t), t));
				return rows ?? [];
			})
		);
		const todayIds = new Set(today.map((o) => o.id));
		const correctable: Occurrence[] = recent
			.flat()
			.filter((o) => !todayIds.has(o.id) && isCorrectable(o, now));

		// Weekly trends for the first few habits (Analytics projection of CLOSED occurrences).
		const trends = await Promise.all(
			habits.slice(0, 3).map(async (h) => {
				const s = await settle(event, api.analytics.habitSummary(h.id));
				return {
					habitId: h.id,
					name: h.name,
					available: s.ok,
					points: s.ok ? trendPoints(s.value.trend) : [],
					consistency: s.ok ? (s.value.consistency_score ?? null) : null
				};
			})
		);

		// Active challenge progress: the Challenge Service is authoritative; Analytics is the fallback.
		const mineActive = mine.ok
			? mine.value.filter((c) => c.my_participation_status === 'ACTIVE').slice(0, 5)
			: [];
		const authoritative = await Promise.all(
			mineActive.map(async (c): Promise<DashboardChallenge | null> => {
				const p = await soft(api.challenge.progress(c.id));
				return p
					? {
							challenge_id: c.id,
							status: p.status,
							progress: p.progress,
							target_value: p.target_value,
							finalized: p.finalized
						}
					: null;
			})
		);
		const projected = [
			...authoritative.filter((x): x is DashboardChallenge => x !== null),
			...(analytics.ok ? analytics.value.challenges : [])
		];

		const rec = recs.ok ? recs.value : [];
		const insights = mergeInsights(habits, analytics.ok ? analytics.value.habits : null);
		const insightById = new Map(insights.map((i) => [i.habitId, i]));

		const decorate = (o: Occurrence) => {
			const h = habitById.get(o.habit_id);
			return {
				occurrence: o,
				habitName: h?.name ?? 'Habit',
				unit: h?.unit ?? '',
				timezone: h?.schedule?.timezone ?? user.timezone,
				windowStart: h?.schedule?.window_start ?? '',
				windowEnd: h?.schedule?.window_end ?? '',
				streak: insightById.get(o.habit_id)?.currentStreak ?? null,
				correctable: isCorrectable(o, now)
			};
		};

		const done = event.url.searchParams.get('done') ?? '';
		return {
			serverNow: new Date(now).toISOString(),
			today: today.map(decorate),
			correctable: correctable.map(decorate),
			summary: summariseToday(today),
			insights,
			trends,
			challenges: challengeRows(mine.ok ? mine.value : [], projected),
			challengesError: mine.ok ? null : mine.error.message,
			analyticsError: analytics.ok ? null : analytics.error.message,
			recommendations: rec.map((r) => ({
				id: r.id,
				habitId: r.habit_id,
				habitName: habitById.get(r.habit_id)?.name ?? 'Habit',
				type: r.type,
				explanation: r.explanation
			})),
			habitCount: habits.length,
			pulse: buildPulse({
				occurrences: today,
				analytics: analytics.ok ? analytics.value : null,
				events: events ?? []
			}),
			formKey: crypto.randomUUID().replaceAll('-', ''),
			notice: DONE_NOTICES[done] ?? null
		};
	});
};

export const actions: Actions = {
	log: (event) => logAction(event, () => '/dashboard'),
	missed: (event) => markMissedAction(event, () => '/dashboard')
};
