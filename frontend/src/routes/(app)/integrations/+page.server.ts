import { redirect } from '@sveltejs/kit';
import { guarded, invalid, runAction, settle } from '$lib/server/guard';
import { shapeConnectResult } from '$lib/integrations/view';
import { str, validateId } from '$lib/validation/forms';
import type { Actions, PageServerLoad } from './$types';

export const load: PageServerLoad = async (event) => {
	event.depends('app:integrations');
	return guarded(event, async (api) => {
		const [partners, connections, habits, events] = await Promise.all([
			settle(event, api.integration.partners()),
			settle(event, api.integration.connections()),
			settle(event, api.activity.habits('ACTIVE')),
			settle(event, api.integration.events({ limit: 25 }))
		]);
		return { partners, connections, habits, events };
	});
};

export const actions: Actions = {
	/**
	 * Connect a partner. The response carries the ONE-TIME signing secret straight back to the
	 * connection owner: it is not stored (no cookie, storage or session), not logged, and never
	 * returned by any later request (the Integration Service cannot return it again).
	 */
	connect: async (event) => {
		const form = await event.request.formData();
		const code = str(form, 'partner_code').trim();
		return runAction(event, undefined, async (api) => {
			// partner_code must be one the server lists: no arbitrary partner string is forwarded.
			const partners = await api.integration.partners();
			if (!partners.some((p) => p.code === code)) {
				return invalid({ partner_code: 'Choose a listed partner.' });
			}
			const created = await api.integration.connect(code);
			return shapeConnectResult(created);
		});
	},

	/** Genuine form action: associate one of the viewer's active habits with a connection. */
	link: async (event) => {
		const form = await event.request.formData();
		const conn = validateId(form, 'connection_id', 'a connection');
		const habit = validateId(form, 'habit_id', 'one of your habits');
		if (!conn.ok || !habit.ok) {
			return invalid({ ...(conn.ok ? {} : conn.fields), ...(habit.ok ? {} : habit.fields) });
		}
		return runAction(event, undefined, async (api) => {
			await api.integration.mapHabit(conn.value, habit.value);
			redirect(303, '/integrations?linked=1');
		});
	},

	disconnect: async (event) => {
		const form = await event.request.formData();
		const conn = validateId(form, 'connection_id', 'a connection');
		if (!conn.ok) return invalid(conn.fields);
		return runAction(event, undefined, async (api) => {
			await api.integration.disconnect(conn.value);
			redirect(303, '/integrations');
		});
	}
};
