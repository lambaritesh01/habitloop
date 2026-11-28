import { isUuid } from '$lib/server/backend';
import { guarded, settle } from '$lib/server/guard';
import type { PageServerLoad } from './$types';

export const load: PageServerLoad = async (event) => {
	const requested = event.url.searchParams.get('habit');
	return guarded(event, async (api) => {
		const [habits, dashboard, cohort, mine] = await Promise.all([
			settle(event, api.activity.habits('ACTIVE')),
			settle(event, api.analytics.dashboard()),
			settle(event, api.analytics.cohort()),
			settle(event, api.challenge.challenges('mine'))
		]);
		const habitList = habits.ok ? habits.value : [];
		// The selection is only a hint: an unknown or foreign id simply falls back to the first habit.
		const selected =
			requested && isUuid(requested) && habitList.some((h) => h.id === requested.toLowerCase())
				? requested.toLowerCase()
				: (habitList[0]?.id ?? null);

		const [summary, timing] = selected
			? await Promise.all([
					settle(event, api.analytics.habitSummary(selected)),
					settle(event, api.analytics.timingProfile(selected))
				])
			: [null, null];

		const active = mine.ok
			? mine.value
					.filter(
						(c) =>
							c.my_participation_status === 'ACTIVE' || c.my_participation_status === 'COMPLETED'
					)
					.slice(0, 10)
			: [];
		const challenges = await Promise.all(
			active.map(async (c) => ({
				id: c.id,
				name: c.name,
				progress: await settle(event, api.analytics.challengeProgress(c.id))
			}))
		);
		return {
			habits,
			dashboard,
			cohort,
			selected,
			summary,
			timing,
			challenges,
			mineError: mine.ok ? null : mine.error
		};
	});
};
