import { json, type Handle } from '@sveltejs/kit';
import { loginUrl } from '$lib/server/guard';
import { originVerified } from '$lib/server/origin';
import {
	SESSION_COOKIE,
	clearSessionCookie,
	expiredSessionCookieHeader,
	sessionFromToken
} from '$lib/server/session';

/**
 * Same-origin backend-for-frontend boundary.
 *
 *  - Resolves the HttpOnly session cookie into `event.locals.session` (server only).
 *  - Enforces authentication for every route in the `(app)` group, INCLUDING form actions and
 *    `+server` endpoints (layout `load` functions do not run for actions, so a layout-only guard
 *    would not protect them). Form actions additionally re-check via `requireSession`.
 *  - Marks every dynamic response `no-store`, so authenticated pages are never cached publicly.
 *    (Prerendered public pages are static files that bypass this hook: see docs/FRONTEND.md.)
 */
export const handle: Handle = async ({ event, resolve }) => {
	// Cloud only: refuse requests that bypassed CloudFront (no-op unless HL_ORIGIN_VERIFY is configured).
	if (!originVerified(process.env.HL_ORIGIN_VERIFY, event.request.headers.get('x-origin-verify'))) {
		return new Response('Forbidden', { status: 403, headers: { 'Cache-Control': 'no-store' } });
	}
	event.locals.correlationId = `fe-${crypto.randomUUID().slice(0, 12)}`;
	const forwardedProto = event.request.headers.get('x-forwarded-proto');

	const raw = event.cookies.get(SESSION_COOKIE);
	const session = sessionFromToken(raw);
	event.locals.session = session;
	const hadStaleCookie = Boolean(raw) && !session;
	if (hadStaleCookie) clearSessionCookie(event.cookies, event.url, forwardedProto);

	const routeId = event.route.id ?? '';
	const isProtected = routeId.startsWith('/(app)');
	if (isProtected && !session) {
		const reason = hadStaleCookie ? 'expired' : 'required';
		// Programmatic reads (fetch with Accept: application/json, e.g. the bounded pollers) get a
		// 401 JSON body they can act on; browser navigations and form posts get a login redirect.
		const accept = event.request.headers.get('accept') ?? '';
		const wantsData =
			event.request.method === 'GET' &&
			accept.includes('application/json') &&
			!accept.includes('text/html');
		const response = wantsData
			? json({ error: 'unauthenticated', reason }, { status: 401 })
			: new Response(null, {
					status: 303,
					headers: { location: loginUrl(`${event.url.pathname}${event.url.search}`, reason) }
				});
		// This Response bypasses `resolve`, so the cookie expiry must be attached explicitly.
		if (hadStaleCookie) {
			response.headers.append('Set-Cookie', expiredSessionCookieHeader(event.url, forwardedProto));
		}
		return harden(response, forwardedProto);
	}

	return harden(await resolve(event), forwardedProto);
};

function harden(response: Response, forwardedProto: string | null): Response {
	response.headers.set('Cache-Control', 'no-store');
	response.headers.append('Vary', 'Cookie');
	response.headers.set('X-Content-Type-Options', 'nosniff');
	response.headers.set('Referrer-Policy', 'strict-origin-when-cross-origin');
	response.headers.set('X-Frame-Options', 'DENY');
	response.headers.set('Permissions-Policy', 'camera=(), microphone=(), geolocation=()');
	if (forwardedProto === 'https') {
		response.headers.set('Strict-Transport-Security', 'max-age=31536000; includeSubDomains');
	}
	return response;
}
