import { ApiError } from '$lib/api/client';
import { buildPulse, type Pulse } from '$lib/dashboard/pulse';
import type { Backend } from './backend';

/** Optional upstream: a non-auth failure becomes `null` (shown as "unavailable"), 401 propagates. */
export async function soft<T>(p: Promise<T>): Promise<T | null> {
	try {
		return await p;
	} catch (e) {
		if (e instanceof ApiError && e.status === 401) throw e;
		return null;
	}
}

/**
 * Build the change-detection snapshot used by `GET /dashboard/pulse` and seeded into the dashboard
 * page. Activity is authoritative and required; Analytics and Integration are best-effort.
 */
export async function loadPulse(api: Backend): Promise<Pulse> {
	const [occurrences, analytics, events] = await Promise.all([
		api.activity.todayOccurrences(),
		soft(api.analytics.dashboard()),
		soft(api.integration.events({ limit: 10 }))
	]);
	return buildPulse({ occurrences, analytics, events: events ?? [] });
}
