import { redirect } from '@sveltejs/kit';
import { guarded, invalid, runAction, settle } from '$lib/server/guard';
import { str, validateChallenge } from '$lib/validation/forms';
import type { Actions, PageServerLoad } from './$types';

export const load: PageServerLoad = async (event) => {
	const communities = await guarded(event, (api) => settle(event, api.challenge.communities()));
	return {
		// Only communities the viewer belongs to can host a challenge.
		communities: communities.ok ? communities.value.filter((c) => c.is_member) : [],
		communitiesError: communities.ok ? null : communities.error.message,
		today: new Date().toISOString().slice(0, 10)
	};
};

export const actions: Actions = {
	default: async (event) => {
		const form = await event.request.formData();
		const values = {
			name: str(form, 'name').slice(0, 120),
			description: str(form, 'description').slice(0, 1100),
			visibility: str(form, 'visibility'),
			community_id: str(form, 'community_id'),
			starts_on: str(form, 'starts_on'),
			ends_on: str(form, 'ends_on'),
			target_value: str(form, 'target_value').slice(0, 10)
		};
		const parsed = validateChallenge(form);
		if (!parsed.ok) return invalid(parsed.fields, values);
		return runAction(event, values, async (api) => {
			const created = await api.challenge.createChallenge(parsed.value);
			redirect(303, `/challenges/${created.id}`);
		});
	}
};
