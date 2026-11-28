import { redirect } from '@sveltejs/kit';
import { guarded, invalid, runAction, settle } from '$lib/server/guard';
import { validateId } from '$lib/validation/forms';
import type { Actions, PageServerLoad } from './$types';

export const load: PageServerLoad = async (event) => {
	return guarded(event, async (api) => {
		const [invitations, habits] = await Promise.all([
			settle(event, api.challenge.invitations()),
			settle(event, api.activity.habits('ACTIVE'))
		]);
		return { invitations, habits };
	});
};

export const actions: Actions = {
	/** Genuine form action: accept a challenge invitation with one of the viewer's own habits. */
	accept: async (event) => {
		const form = await event.request.formData();
		const inv = validateId(form, 'invitation_id', 'an invitation');
		const habit = validateId(form, 'habit_id', 'one of your habits');
		if (!inv.ok || !habit.ok) {
			return invalid({ ...(inv.ok ? {} : inv.fields), ...(habit.ok ? {} : habit.fields) });
		}
		return runAction(event, undefined, async (api) => {
			// Resolve the challenge from the viewer's own invitation list; never trust a posted id.
			const mine = (await api.challenge.invitations()).find((i) => i.id === inv.value);
			const decision = await api.challenge.acceptInvitation(inv.value, habit.value);
			if (decision.result === 'ACCEPTED' && mine) redirect(303, `/challenges/${mine.challenge_id}`);
			redirect(303, '/invitations');
		});
	},
	decline: async (event) => {
		const form = await event.request.formData();
		const inv = validateId(form, 'invitation_id', 'an invitation');
		if (!inv.ok) return invalid(inv.fields);
		return runAction(event, undefined, async (api) => {
			await api.challenge.declineInvitation(inv.value);
			redirect(303, '/invitations');
		});
	}
};
