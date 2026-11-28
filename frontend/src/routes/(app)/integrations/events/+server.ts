import { json } from '@sveltejs/kit';
import { ApiError } from '$lib/api/client';
import { describeError } from '$lib/api/errors';
import { eventsSignature, summarizeEvents } from '$lib/integrations/view';
import { backendFor, requireSession } from '$lib/server/guard';
import type { RequestHandler } from './$types';

/**
 * Same-origin polling endpoint: the viewer's own raw-event processing state. Fixed destination
 * (Integration Service /events, limit 25), no client-controlled parameters. Authentication is
 * enforced in hooks.server.ts (401 JSON) and re-checked here.
 */
export const GET: RequestHandler = async (event) => {
	requireSession(event);
	try {
		const events = await backendFor(event).integration.events({ limit: 25 });
		return json(
			{ sig: eventsSignature(events), pending: summarizeEvents(events).pending, events },
			{ headers: { 'Cache-Control': 'no-store' } }
		);
	} catch (e) {
		if (e instanceof ApiError && e.status === 401) {
			return json({ error: 'unauthenticated' }, { status: 401 });
		}
		const v = describeError(e);
		return json({ error: v.message }, { status: v.status === 503 ? 503 : 502 });
	}
};
