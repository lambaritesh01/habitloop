import { guarded, settle } from '$lib/server/guard';
import type { LayoutServerLoad } from './$types';

/**
 * Identity shown in the application shell. Only display fields are returned: never the token and
 * never internal tenant identifiers. Authentication itself is enforced in hooks.server.ts (so it
 * also covers form actions and endpoints), not here.
 */
export const load: LayoutServerLoad = async (event) => {
	const [me, tenant, invites] = await guarded(event, async (api) =>
		Promise.all([
			settle(event, api.user.me()),
			settle(event, api.user.tenant()),
			settle(event, api.challenge.invitations())
		])
	);
	return {
		user: me.ok
			? {
					id: me.value.id,
					displayName: me.value.display_name,
					email: me.value.email,
					role: me.value.role,
					timezone: me.value.timezone
				}
			: {
					id: event.locals.session?.userId ?? '',
					displayName: 'You',
					email: '',
					role: event.locals.session?.role ?? 'MEMBER',
					timezone: 'UTC'
				},
		tenantName: tenant.ok ? tenant.value.name : null,
		pendingInvitations: invites.ok ? invites.value.filter((i) => i.status === 'PENDING').length : 0
	};
};
