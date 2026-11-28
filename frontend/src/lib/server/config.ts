import { env } from '$env/dynamic/private';
import type { ServiceSlug } from '$lib/api/client';
import { SERVICE_SLUGS } from '$lib/api/client';

const DEFAULT_PORTS: Record<ServiceSlug, number> = {
	user: 8001,
	activity: 8002,
	challenge: 8003,
	integration: 8004,
	analytics: 8005,
	recommendation: 8006
};

/**
 * Backend base URL per service. Local default: 127.0.0.1:<port>. Override with
 * HL_SERVICE_URL_<SLUG> (e.g. HL_SERVICE_URL_USER). Server-side only: the browser never calls the
 * backend directly (BFF pattern).
 */
export function serviceUrl(slug: ServiceSlug): string {
	return env[`HL_SERVICE_URL_${slug.toUpperCase()}`] ?? `http://127.0.0.1:${DEFAULT_PORTS[slug]}`;
}

export const allServices = SERVICE_SLUGS;
