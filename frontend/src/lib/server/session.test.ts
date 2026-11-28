import { describe, expect, it } from 'vitest';
import {
	cookieSecure,
	expiredSessionCookieHeader,
	readClaims,
	safeNext,
	sessionFromToken
} from './session';

const b64 = (o: unknown) => Buffer.from(JSON.stringify(o)).toString('base64url');
const token = (claims: Record<string, unknown>) => `${b64({ alg: 'ES256' })}.${b64(claims)}.sig`;
const future = Math.floor(Date.now() / 1000) + 600;

describe('session token handling', () => {
	it('reads exp/sub/role for display and expiry only', () => {
		const c = readClaims(token({ exp: future, sub: 'u1', role: 'MEMBER', extra: 1 }));
		expect(c).toEqual({ exp: future, sub: 'u1', role: 'MEMBER' });
	});

	it('rejects malformed tokens, unknown roles and oversized values', () => {
		expect(readClaims('not-a-jwt')).toBeNull();
		expect(readClaims('a.b.c')).toBeNull();
		expect(readClaims(token({ exp: future, sub: 'u1', role: 'ROOT' }))).toBeNull();
		expect(readClaims(token({ exp: 'soon', sub: 'u1', role: 'MEMBER' }))).toBeNull();
		expect(readClaims(`a.${'x'.repeat(5000)}.c`)).toBeNull();
	});

	it('treats an expired token as no session (graceful expiry)', () => {
		const expired = token({ exp: Math.floor(Date.now() / 1000) - 5, sub: 'u1', role: 'MEMBER' });
		expect(sessionFromToken(expired)).toBeNull();
		expect(sessionFromToken(undefined)).toBeNull();
		const ok = sessionFromToken(token({ exp: future, sub: 'u1', role: 'TENANT_ADMIN' }));
		expect(ok?.userId).toBe('u1');
		expect(ok?.role).toBe('TENANT_ADMIN');
		expect(ok?.expiresAt).toBe(future * 1000);
	});
});

describe('expiry header used by the hook', () => {
	it('expires the cookie immediately and keeps HttpOnly/SameSite; Secure follows the transport', () => {
		const loop = expiredSessionCookieHeader(new URL('http://127.0.0.1:3000/'), null);
		expect(loop).toMatch(/^hl_session=;/);
		expect(loop).toMatch(/Max-Age=0/);
		expect(loop).toMatch(/HttpOnly/);
		expect(loop).toMatch(/SameSite=Lax/);
		expect(loop).not.toMatch(/Secure/);
		expect(expiredSessionCookieHeader(new URL('http://app.example.org/'), 'https')).toMatch(
			/Secure/
		);
	});
});

describe('cookie security flags', () => {
	it('is Secure for https, behind a TLS proxy, and for any non-loopback host', () => {
		expect(cookieSecure(new URL('https://app.example.org/'), null)).toBe(true);
		expect(cookieSecure(new URL('http://app.example.org/'), 'https')).toBe(true);
		expect(cookieSecure(new URL('http://app.example.org/'), null)).toBe(true);
	});
	it('is not Secure only for plain-http loopback development', () => {
		expect(cookieSecure(new URL('http://127.0.0.1:3000/'), null)).toBe(false);
		expect(cookieSecure(new URL('http://localhost:5173/'), null)).toBe(false);
	});
});

describe('safeNext (no open redirects)', () => {
	it('keeps same-site relative paths', () => {
		expect(safeNext('/activities/abc?done=1')).toBe('/activities/abc?done=1');
		expect(safeNext('/dashboard')).toBe('/dashboard');
	});
	it.each([
		'https://evil.example/',
		'//evil.example/',
		'/\\evil.example',
		'javascript:alert(1)',
		'evil',
		'/ok\nSet-Cookie: x=1',
		'/login',
		'/login?next=/x',
		'/logout',
		'/' + 'a'.repeat(400)
	])('falls back for %s', (raw) => {
		expect(safeNext(raw)).toBe('/dashboard');
	});
	it('falls back for empty and null', () => {
		expect(safeNext(null)).toBe('/dashboard');
		expect(safeNext('')).toBe('/dashboard');
		expect(safeNext(undefined, '/x')).toBe('/x');
	});
});
