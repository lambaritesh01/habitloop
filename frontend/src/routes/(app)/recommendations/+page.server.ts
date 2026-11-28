import { redirect } from '@sveltejs/kit';
import { isUuid } from '$lib/server/backend';
import { guarded, invalid, runAction, settle } from '$lib/server/guard';
import { validateId, validateReason } from '$lib/validation/forms';
import type { Actions, PageServerLoad } from './$types';

export const load: PageServerLoad = async (event) => {
	const acceptedParam = event.url.searchParams.get('accepted');
	return guarded(event, async (api) => {
		const [habits, list] = await Promise.all([
			settle(event, api.activity.habits()),
			settle(event, api.recommendation.list({ limit: 50 }))
		]);
		// Re-read the authoritative detail of a just-accepted recommendation (never trust the redirect).
		const accepted =
			acceptedParam && isUuid(acceptedParam)
				? await settle(event, api.recommendation.detail(acceptedParam))
				: null;
		const details = await Promise.all(
			(list.ok ? list.value : [])
				.filter((r) => r.status === 'ACCEPTING')
				.map(async (r) => settle(event, api.recommendation.detail(r.id)))
		);
		return { habits, list, accepted, details: details.flatMap((d) => (d.ok ? [d.value] : [])) };
	});
};

export const actions: Actions = {
	generate: async (event) => {
		const form = await event.request.formData();
		const habit = validateId(form, 'habit_id', 'a habit');
		if (!habit.ok) return invalid(habit.fields);
		return runAction(event, { habit_id: habit.value, action: 'generate' }, async (api) => {
			const result = await api.recommendation.generate(habit.value);
			return { action: 'generate' as const, habitId: habit.value, result };
		});
	},

	accept: async (event) => {
		const form = await event.request.formData();
		const rec = validateId(form, 'recommendation_id', 'a suggestion');
		if (!rec.ok) return invalid(rec.fields);
		const habitId = String(form.get('habit_id') ?? '');
		const outcome = await runAction(
			event,
			{ recommendation_id: rec.value, habit_id: isUuid(habitId) ? habitId : '', action: 'accept' },
			async (api) => api.recommendation.accept(rec.value)
		);
		// Success is only reported after the backend confirmed it; the page re-reads the detail.
		if ('schedule_version_id' in outcome) redirect(303, `/recommendations?accepted=${rec.value}`);
		return outcome;
	},

	dismiss: async (event) => {
		const form = await event.request.formData();
		const rec = validateId(form, 'recommendation_id', 'a suggestion');
		if (!rec.ok) return invalid(rec.fields);
		const reason = validateReason(form);
		const outcome = await runAction(
			event,
			{ recommendation_id: rec.value, action: 'dismiss' },
			async (api) => api.recommendation.dismiss(rec.value, reason)
		);
		if ('status' in outcome && typeof outcome.status === 'string')
			redirect(303, '/recommendations');
		return outcome;
	}
};
