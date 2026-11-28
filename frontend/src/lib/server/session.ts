import type { Cookies } from '@sveltejs/kit';
import type { Role } from '$lib/api/types';

/**
 * Server-managed session. The User Service access token (ES256 JWT, 15 minutes, no refresh) is
 * kept ONLY in an HttpOnly cookie that the browser's JavaScript cannot read. It is never placed in
 * page data, localStorage or sessionStorage, and never logged.
 */
export const SESSION_COOKIE = 'hl_session';

export interface Session {
	/** Raw bearer token. Server-side only: never return this from a load function. */
	token: string;
	/** Epoch milliseconds from the (unverified) `exp` claim; the backend verifies on every call. */
	expiresAt: number;
	userId: string;
	role: Role;
}

const LOOPBACK = new Set(['localhost', '127.0.0.1', '[::1]', '::1']);

/** Decode the payload for display/expiry only. This is NOT authentication: services verify. */
export function readClaims(token: string): { exp: number; sub: string; role: Role } | null {
	const parts = token.split('.');
	if (parts.length !== 3 || token.length > 4096) return null;
	try {
		const json = Buffer.from(parts[1], 'base64url').toString('utf8');
		const c = JSON.parse(json) as Record<string, unknown>;
		const role = c.role === 'TENANT_ADMIN' || c.role === 'MEMBER' ? c.role : null;
		if (typeof c.exp !== 'number' || typeof c.sub !== 'string' || !role) return null;
		return { exp: c.exp, sub: c.sub, role };
	} catch {
		return null;
	}
}

export function sessionFromToken(token: string | undefined, now = Date.now()): Session | null {
	if (!token) return null;
	const c = readClaims(token);
	if (!c) return null;
	const expiresAt = c.exp * 1000;
	if (expiresAt <= now) return null;
	return { token, expiresAt, userId: c.sub, role: c.role };
}

/**
 * `Secure` is on for HTTPS (directly or behind a TLS-terminating proxy) and for any non-loopback
 * host. It is off only for plain-http loopback development (127.0.0.1 / localhost), which is the
 * documented safe local configuration.
 */
export function cookieSecure(url: URL, forwardedProto: string | null): boolean {
	if (url.protocol === 'https:' || forwardedProto === 'https') return true;
	return !LOOPBACK.has(url.hostname);
}

export function setSessionCookie(
	cookies: Cookies,
	url: URL,
	forwardedProto: string | null,
	token: string,
	expiresInSeconds: number
): void {
	cookies.set(SESSION_COOKIE, token, {
		path: '/',
		httpOnly: true,
		sameSite: 'lax',
		secure: cookieSecure(url, forwardedProto),
		maxAge: Math.max(1, Math.min(expiresInSeconds, 900))
	});
}

export function clearSessionCookie(
	cookies: Cookies,
	url: URL,
	forwardedProto: string | null
): void {
	cookies.delete(SESSION_COOKIE, {
		path: '/',
		httpOnly: true,
		sameSite: 'lax',
		secure: cookieSecure(url, forwardedProto)
	});
}

/**
 * Raw `Set-Cookie` value that expires the session cookie. Needed when a hook returns its own
 * Response (SvelteKit only attaches `event.cookies` changes to responses it resolves itself).
 */
export function expiredSessionCookieHeader(url: URL, forwardedProto: string | null): string {
	const secure = cookieSecure(url, forwardedProto) ? '; Secure' : '';
	return `${SESSION_COOKIE}=; Path=/; Max-Age=0; Expires=Thu, 01 Jan 1970 00:00:00 GMT; HttpOnly; SameSite=Lax${secure}`;
}

/** Only same-site relative paths may be used as a post-login destination (no open redirects). */
export function safeNext(raw: string | null | undefined, fallback = '/dashboard'): string {
	if (!raw || raw.length > 300) return fallback;
	if (!raw.startsWith('/') || raw.startsWith('//') || raw.includes('\\')) return fallback;
	// eslint-disable-next-line no-control-regex
	if (/[\u0000-\u001f]/.test(raw)) return fallback;
	if (raw === '/login' || raw.startsWith('/login?') || raw.startsWith('/logout')) return fallback;
	return raw;
}
