import { createApiClient } from '$lib/api/client';
import { allServices, serviceUrl } from '$lib/server/config';
import type { PageServerLoad } from './$types';

export type ServiceState = { slug: string; state: 'ok' | 'down' | 'unknown'; detail: string };

/** Server-side only: the browser never calls the backend directly. */
export const load: PageServerLoad = async () => {
	const services: ServiceState[] = await Promise.all(
		allServices.map(async (slug): Promise<ServiceState> => {
			const client = createApiClient({ baseUrl: serviceUrl(slug), timeoutMs: 1500 });
			try {
				const r = await client.health.ready(slug);
				return {
					slug,
					state: r.status === 'ready' ? 'ok' : 'down',
					detail: Object.entries(r.checks)
						.map(([k, v]) => `${k}: ${v}`)
						.join(', ')
				};
			} catch {
				return { slug, state: 'down', detail: 'unreachable' };
			}
		})
	);
	return { services, checkedAt: new Date().toISOString() };
};
