import { createHabitAction } from '$lib/server/habit-actions';
import type { Actions, PageServerLoad } from './$types';

export const load: PageServerLoad = async ({ parent }) => {
	const { user } = await parent();
	return { timezone: user.timezone };
};

export const actions: Actions = {
	// Genuine server action: creating an activity (habit with its first schedule version).
	create: (event) => createHabitAction(event, (id) => `/activities/${id}?created=1`)
};
