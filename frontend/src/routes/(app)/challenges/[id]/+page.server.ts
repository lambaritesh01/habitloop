import { error, redirect } from '@sveltejs/kit';
import { ApiError } from '$lib/api/client';
import { canJoin } from '$lib/challenges/view';
import { guarded, invalid, runAction, settle } from '$lib/server/guard';
import { str, validateId } from '$lib/validation/forms';
import type { Actions, PageServerLoad } from './$types';

export const load: PageServerLoad = async (event) => {
	const { role } = event.locals.session ?? { role: 'MEMBER' };
	const id = event.params.id;
	return guarded(event, async (api) => {
		let challenge;
		try {
			challenge = await api.challenge.challenge(id);
		} catch (e) {
			// 404 covers "does not exist" AND "private and not yours": never distinguished.
			if (e instanceof ApiError && e.status === 404) error(404, 'Challenge not found');
			throw e;
		}
		const joined = challenge.my_participation_status !== null;
		const joinable = canJoin(challenge);
		const [progress, leaderboard, habits, members] = await Promise.all([
			joined ? settle(event, api.challenge.progress(id)) : null,
			settle(event, api.challenge.leaderboard(id, 50)),
			joinable ? settle(event, api.activity.habits('ACTIVE')) : null,
			// Only tenant administrators may list members (User Service rule).
			challenge.can_manage && challenge.visibility === 'PRIVATE' && role === 'TENANT_ADMIN'
				? settle(event, api.user.members())
				: null
		]);
		return {
			challenge,
			progress,
			leaderboard,
			habits,
			memberChoices: members?.ok
				? members.value
						.filter((m) => m.status === 'ACTIVE' && m.id !== event.locals.session?.userId)
						.map((m) => ({ id: m.id, name: m.display_name }))
				: null,
			isAdmin: role === 'TENANT_ADMIN'
		};
	});
};

const same = (id: string) => `/challenges/${id}`;

export const actions: Actions = {
	join: async (event) => {
		const form = await event.request.formData();
		const habit = validateId(form, 'habit_id', 'one of your habits');
		if (!habit.ok) return invalid(habit.fields);
		return runAction(event, undefined, async (api) => {
			await api.challenge.join(event.params.id, habit.value);
			redirect(303, same(event.params.id));
		});
	},
	leave: async (event) => {
		const form = await event.request.formData();
		if (str(form, 'confirm') !== 'yes') {
			return invalid({ confirm: 'Please confirm that you want to leave.' });
		}
		return runAction(event, undefined, async (api) => {
			await api.challenge.leave(event.params.id);
			redirect(303, same(event.params.id));
		});
	},
	cancel: async (event) => {
		const form = await event.request.formData();
		if (str(form, 'confirm') !== 'yes') {
			return invalid({ confirm: 'Please confirm that you want to cancel this challenge.' });
		}
		return runAction(event, undefined, async (api) => {
			await api.challenge.cancelChallenge(event.params.id);
			redirect(303, same(event.params.id));
		});
	},
	invite: async (event) => {
		const form = await event.request.formData();
		const invitee = validateId(form, 'invitee_user_id', 'a person to invite');
		if (!invitee.ok) return invalid(invitee.fields);
		return runAction(event, undefined, async (api) => {
			const inv = await api.challenge.createInvitation(event.params.id, invitee.value);
			// The invitation itself is delivered in-app (it appears under the invitee's Invitations).
			return { invited: true as const, expiresAt: inv.expires_at };
		});
	}
};
