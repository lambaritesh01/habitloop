import { guarded } from '$lib/server/guard';
import { createHabitAction } from '$lib/server/habit-actions';
import type { Actions, PageServerLoad } from './$types';

export const load: PageServerLoad = async (event) => {
	const { user, tenantName } = await event.parent();
	return guarded(event, async (api) => {
		const [habits, connections] = await Promise.all([
			api.activity.habits('ACTIVE'),
			api.integration.connections().catch(() => [])
		]);
		return {
			timezone: user.timezone,
			tenantName,
			displayName: user.displayName,
			role: user.role,
			habits: habits.map((h) => ({ id: h.id, name: h.name })),
			wearableConnected: connections.some((c) => c.status === 'ACTIVE'),
			justCreated: event.url.searchParams.get('created') === '1'
		};
	});
};

export const actions: Actions = {
	// Same genuine action as /activities/new, returning to the onboarding checklist afterwards.
	create: (event) => createHabitAction(event, () => '/onboarding?created=1')
};
