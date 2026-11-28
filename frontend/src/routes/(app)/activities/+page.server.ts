import { guarded, settle } from '$lib/server/guard';
import { mergeInsights } from '$lib/dashboard/view';
import type { PageServerLoad } from './$types';

export const load: PageServerLoad = async (event) => {
	const status = event.url.searchParams.get('status') === 'archived' ? 'ARCHIVED' : 'ACTIVE';
	return guarded(event, async (api) => {
		const [habits, analytics] = await Promise.all([
			api.activity.habits(status),
			settle(event, api.analytics.dashboard())
		]);
		return {
			status,
			habits,
			insights: mergeInsights(habits, analytics.ok ? analytics.value.habits : null),
			analyticsError: analytics.ok ? null : analytics.error.message
		};
	});
};
