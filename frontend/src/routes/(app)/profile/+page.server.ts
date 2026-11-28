import { guarded, runAction, settle } from '$lib/server/guard';
import type { Actions, PageServerLoad } from './$types';

export const load: PageServerLoad = async (event) => {
	const { user } = await event.parent();
	return guarded(event, async (api) => {
		const tenant = await settle(event, api.user.tenant());
		const isAdmin = user.role === 'TENANT_ADMIN';
		// Administrator-only reads: members and invitations (the backend enforces the role too).
		const [members, invites] = isAdmin
			? await Promise.all([settle(event, api.user.members()), settle(event, api.user.invites())])
			: [null, null];
		return {
			tenant: tenant.ok ? tenant.value : null,
			isAdmin,
			members: members?.ok ? members.value : [],
			membersError: members && !members.ok ? members.error.message : null,
			invites: invites?.ok ? invites.value : [],
			invitesError: invites && !invites.ok ? invites.error.message : null
		};
	});
};

export const actions: Actions = {
	/**
	 * Create a single-use, 7-day invitation. The token is an invitation secret: it is returned in
	 * this one response for the administrator to copy and is never stored or logged by the frontend.
	 */
	invite: (event) =>
		runAction(event, undefined, async (api) => {
			const inv = await api.user.createInvite();
			return {
				invited: true as const,
				token: inv.token,
				sharePath: inv.share_path,
				expiresAt: inv.expires_at
			};
		})
};
