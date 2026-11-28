import { json } from '@sveltejs/kit';
import { ApiError } from '$lib/api/client';
import { describeError } from '$lib/api/errors';
import { backendFor, requireSession } from '$lib/server/guard';
import { loadPulse } from '$lib/server/pulse';
import type { RequestHandler } from './$types';

/**
 * Same-origin, read-only change detector for the dashboard (bounded polling target).
 * Fixed query set (three backend reads), no parameters, never a proxy. Authentication is enforced
 * by hooks.server.ts (401 JSON without a session) and the backend verifies the bearer token.
 */
export const GET: RequestHandler = async (event) => {
	requireSession(event);
	try {
		const pulse = await loadPulse(backendFor(event));
		return json(pulse, { headers: { 'cache-control': 'no-store' } });
	} catch (e) {
		if (e instanceof ApiError && e.status === 401) {
			return json({ error: 'unauthenticated', reason: 'expired' }, { status: 401 });
		}
		const v = describeError(e);
		return json({ error: v.message }, { status: v.status >= 500 ? 503 : v.status });
	}
};
