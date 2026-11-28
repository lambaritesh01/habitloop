import { redirect } from '@sveltejs/kit';
import { guarded, invalid, runAction, settle } from '$lib/server/guard';
import { parseScope } from '$lib/challenges/view';
import { str, validateCommunity, validateId } from '$lib/validation/forms';
import type { Actions, PageServerLoad } from './$types';

export const load: PageServerLoad = async (event) => {
	const scope = parseScope(event.url.searchParams.get('scope'));
	const { challenges, communities } = await guarded(event, async (api) => ({
		challenges: await settle(event, api.challenge.challenges(scope)),
		communities: await settle(event, api.challenge.communities())
	}));
	return { scope, challenges, communities };
};

const back = (scope: string) => `/challenges?scope=${parseScope(scope)}`;

export const actions: Actions = {
	createCommunity: async (event) => {
		const form = await event.request.formData();
		const scope = str(form, 'scope');
		const parsed = validateCommunity(form);
		const values = {
			name: str(form, 'name').slice(0, 120),
			description: str(form, 'description').slice(0, 600)
		};
		if (!parsed.ok) return invalid(parsed.fields, values);
		return runAction(event, values, async (api) => {
			await api.challenge.createCommunity(parsed.value);
			redirect(303, back(scope));
		});
	},
	joinCommunity: async (event) => {
		const form = await event.request.formData();
		const id = validateId(form, 'community_id', 'a community');
		if (!id.ok) return invalid(id.fields);
		return runAction(event, undefined, async (api) => {
			await api.challenge.joinCommunity(id.value);
			redirect(303, back(str(form, 'scope')));
		});
	},
	leaveCommunity: async (event) => {
		const form = await event.request.formData();
		const id = validateId(form, 'community_id', 'a community');
		if (!id.ok) return invalid(id.fields);
		return runAction(event, undefined, async (api) => {
			await api.challenge.leaveCommunity(id.value);
			redirect(303, back(str(form, 'scope')));
		});
	}
};
