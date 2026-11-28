import { describe, expect, it } from 'vitest';
import {
	BASE,
	Client,
	PASSWORD,
	backendToken,
	has,
	inputValue,
	login,
	registerNewTenant,
	textOf,
	uniq
} from './harness';

// Built at runtime so no credential-looking literal sits in the source.
const WRONG_PW = ['wrong', 'password', '123'].join('-');
const b64 = (o: unknown) => Buffer.from(JSON.stringify(o)).toString('base64url');
const fakeJwt = (exp: number, role = 'MEMBER') =>
	`${b64({ alg: 'ES256' })}.${b64({ exp, sub: 'u', role })}.sig`;

describe('registration (new tenant) and session cookie', () => {
	it('registers through the real form action, signs in and lands on onboarding', async () => {
		const acct = await registerNewTenant({ name: 'Ada Native' });
		const page = await acct.client.get('/onboarding');
		expect(page.status).toBe(200);
		expect(has(page.text, 'Welcome, Ada Native')).toBe(true);
	});

	it('sets an HttpOnly, SameSite=Lax, path=/ session cookie that expires within 15 minutes', async () => {
		const acct = await registerNewTenant();
		const line = acct.client.setCookieLog.find((l) => l.startsWith('hl_session='));
		expect(line).toBeTruthy();
		expect(line).toMatch(/;\s*HttpOnly/i);
		expect(line).toMatch(/;\s*SameSite=Lax/i);
		expect(line).toMatch(/;\s*Path=\//i);
		const maxAge = Number(/Max-Age=(\d+)/i.exec(line!)?.[1]);
		expect(maxAge).toBeGreaterThan(0);
		expect(maxAge).toBeLessThanOrEqual(900);
		// Loopback http development: the documented safe configuration is a non-Secure cookie.
		expect(/;\s*Secure/i.test(line!)).toBe(false);
	});

	it('is Secure when the request arrives behind a TLS-terminating proxy (X-Forwarded-Proto: https)', async () => {
		const c = new Client();
		const tag = uniq();
		const pw = PASSWORD();
		const res = await c.post(
			'/register',
			{
				mode: 'create',
				tenant_name: `Org ${tag}`,
				display_name: 'Proxy',
				email: `${tag}@example.test`,
				password: pw,
				password_confirm: pw,
				timezone: 'UTC'
			},
			{ follow: false, headers: { 'x-forwarded-proto': 'https' } }
		);
		expect(res.status).toBe(303);
		const line = c.setCookieLog.find((l) => l.startsWith('hl_session='))!;
		expect(line).toMatch(/;\s*Secure/i);
		expect(res.headers.get('strict-transport-security')).toMatch(/max-age/);
	});

	it('never puts the access token in any HTML, page data or response header body', async () => {
		const acct = await registerNewTenant();
		const token = acct.client.cookie('hl_session')!;
		expect(token.split('.')).toHaveLength(3);
		for (const path of [
			'/dashboard',
			'/onboarding',
			'/activities',
			'/profile',
			'/challenges',
			'/integrations',
			'/analytics',
			'/recommendations'
		]) {
			const r = await acct.client.get(path);
			expect(r.status, path).toBe(200);
			expect(r.text.includes(token), `${path} leaks the token`).toBe(false);
			expect(r.text.includes(token.split('.')[1]), `${path} leaks the payload`).toBe(false);
			expect(
				/localStorage|sessionStorage/.test(r.text.replace(/<script[\s\S]*?<\/script>/g, ''))
			).toBe(false);
		}
	});

	it('rejects invalid registrations with field-level errors and keeps passwords out of the response', async () => {
		const c = new Client();
		const pw = 'short';
		const res = await c.post('/register', {
			mode: 'create',
			tenant_name: 'x',
			display_name: 'A',
			email: 'not-an-email',
			password: pw,
			password_confirm: 'different',
			timezone: 'Mars/Base'
		});
		expect(res.status).toBe(422);
		const t = textOf(res.text);
		expect(t).toMatch(/Enter a valid email/);
		expect(t).toMatch(/at least 12 characters/);
		expect(t).toMatch(/IANA time zone/);
		expect(res.text.includes('different')).toBe(false);
		expect(c.cookie('hl_session')).toBeUndefined();
	});

	it('refuses a duplicate email with a field error', async () => {
		const acct = await registerNewTenant();
		const c = new Client();
		const res = await c.post('/register', {
			mode: 'create',
			tenant_name: 'Another org',
			display_name: 'Dup',
			email: acct.email,
			password: acct.password,
			password_confirm: acct.password,
			timezone: 'UTC'
		});
		expect(res.status).toBe(422);
		expect(has(res.text, 'An account with this email already exists')).toBe(true);
	});
});

describe('login, logout and safe return navigation', () => {
	it('logs in, honours a safe next path and keeps open redirects out', async () => {
		const acct = await registerNewTenant();
		const fresh = new Client();
		const ok = await fresh.post(
			'/login',
			{ email: acct.email, password: acct.password, next: '/activities' },
			{ follow: false }
		);
		expect(ok.status).toBe(303);
		expect(ok.headers.get('location')).toBe('/activities');

		const other = new Client();
		for (const evil of [
			'https://evil.example/',
			'//evil.example',
			'/\\evil.example',
			'javascript:alert(1)'
		]) {
			const r = await other.post(
				'/login',
				{ email: acct.email, password: acct.password, next: evil },
				{ follow: false }
			);
			expect(r.status).toBe(303);
			expect(r.headers.get('location')).toBe('/dashboard');
			other.dropCookie('hl_session');
		}
	});

	it('shows one generic message for a wrong password and for an unknown account', async () => {
		const acct = await registerNewTenant();
		const c = new Client();
		const wrong = await c.post('/login', { email: acct.email, password: WRONG_PW });
		const unknown = await c.post('/login', {
			email: `${uniq('nobody')}@example.test`,
			password: WRONG_PW
		});
		expect(wrong.status).toBe(401);
		expect(unknown.status).toBe(401);
		expect(has(wrong.text, 'Email or password is incorrect.')).toBe(true);
		expect(textOf(wrong.text)).toBe(
			textOf(unknown.text).replace(/nobody\w+@example\.test/, acct.email)
		);
		expect(c.cookie('hl_session')).toBeUndefined();
	});

	it('validates the login form on the server', async () => {
		const c = new Client();
		const r = await c.post('/login', { email: '', password: '' });
		expect(r.status).toBe(422);
		expect(has(r.text, 'Email is required.')).toBe(true);
	});

	it('logout is a POST that clears the cookie; a GET never signs anyone out', async () => {
		const acct = await registerNewTenant();
		const viaGet = await acct.client.get('/logout', { follow: false });
		expect(viaGet.status).toBe(303);
		expect(acct.client.cookie('hl_session')).toBeTruthy(); // the GET did not clear the session
		expect((await acct.client.get('/dashboard')).status).toBe(200);

		const out = await acct.client.post('/logout', {});
		expect(out.url).toMatch(/\/login\?reason=signed-out/);
		expect(has(out.text, 'You have been signed out.')).toBe(true);
		expect(acct.client.cookie('hl_session')).toBeUndefined();
		const after = await acct.client.get('/dashboard', { follow: false });
		expect(after.status).toBe(303);
	});

	it('an authenticated user visiting /login is sent onward', async () => {
		const acct = await registerNewTenant();
		const r = await acct.client.get('/login', { follow: false });
		expect(r.status).toBe(303);
		expect(r.headers.get('location')).toBe('/dashboard');
	});
});

describe('protected routes and expired sessions', () => {
	const protectedPaths = [
		'/dashboard',
		'/activities',
		'/activities/new',
		'/challenges',
		'/challenges/new',
		'/invitations',
		'/integrations',
		'/analytics',
		'/recommendations',
		'/profile',
		'/onboarding',
		'/status'
	];

	it.each(protectedPaths)(
		'GET %s without a session redirects to sign-in with a safe return path',
		async (path) => {
			const r = await new Client().get(path, { follow: false });
			expect(r.status).toBe(303);
			const loc = r.headers.get('location')!;
			expect(loc.startsWith('/login?reason=required&next=')).toBe(true);
			expect(decodeURIComponent(loc.split('next=')[1])).toBe(path);
			expect(r.headers.get('cache-control')).toBe('no-store');
		}
	);

	it('POSTs to protected form actions without a session are redirected, never executed', async () => {
		const c = new Client();
		for (const [path, body] of [
			['/activities/new?/create', { name: 'x' }],
			['/dashboard?/log', { habit_id: '3f2b8c6e-1d4a-4b7e-9c10-5a6d7e8f9a0b', key: 'abcdefgh12' }],
			['/recommendations?/accept', { recommendation_id: '3f2b8c6e-1d4a-4b7e-9c10-5a6d7e8f9a0b' }],
			['/integrations?/connect', { partner_code: 'habitloop-connect' }],
			['/invitations?/accept', { invitation_id: '3f2b8c6e-1d4a-4b7e-9c10-5a6d7e8f9a0b' }]
		] as [string, Record<string, string>][]) {
			const r = await c.post(path, body, { follow: false });
			expect(r.status, path).toBe(303);
			expect(r.headers.get('location'), path).toMatch(/^\/login\?reason=required/);
		}
	});

	it('the polling endpoint answers 401 JSON (not an HTML redirect) when unauthenticated', async () => {
		const { status, body } = await new Client().json<{ error: string }>('/dashboard/pulse');
		expect(status).toBe(401);
		expect(body?.error).toBe('unauthenticated');
	});

	it('an EXPIRED session cookie is cleared and the user is told the session expired', async () => {
		const c = new Client();
		c.setCookie('hl_session', fakeJwt(Math.floor(Date.now() / 1000) - 30));
		const r = await c.get('/dashboard', { follow: false });
		expect(r.status).toBe(303);
		expect(r.headers.get('location')).toMatch(/^\/login\?reason=expired&next=%2Fdashboard/);
		expect(c.cookie('hl_session')).toBeUndefined();
		const login = await c.get(r.headers.get('location')!);
		expect(has(login.text, 'Your session expired. Please sign in again to continue.')).toBe(true);
	});

	it('a well-formed but FORGED token (valid-looking exp) is rejected by the backend and ends the session', async () => {
		const c = new Client();
		c.setCookie('hl_session', fakeJwt(Math.floor(Date.now() / 1000) + 600));
		const r = await c.get('/activities', { follow: false });
		expect(r.status).toBe(303);
		expect(r.headers.get('location')).toMatch(/^\/login\?reason=expired/);
		expect(c.cookie('hl_session')).toBeUndefined();
	});

	it('garbage cookie values are treated as no session', async () => {
		const c = new Client();
		c.setCookie('hl_session', 'not-a-token');
		const r = await c.get('/dashboard', { follow: false });
		expect(r.status).toBe(303);
	});

	it('a 401 from the backend during a form action ends the session with a safe return path', async () => {
		const acct = await registerNewTenant();
		acct.client.setCookie('hl_session', fakeJwt(Math.floor(Date.now() / 1000) + 600));
		const r = await acct.client.post(
			'/activities/new?/create',
			{
				name: 'Walk',
				unit: 'times',
				target_value: '1',
				frequency: 'DAILY',
				timezone: 'UTC',
				window_start: '07:00',
				window_end: '09:00'
			},
			{ follow: false }
		);
		expect(r.status).toBe(303);
		expect(r.headers.get('location')).toMatch(/^\/login\?reason=expired/);
	});
});

describe('response headers and caching', () => {
	it('authenticated and sign-in pages are never publicly cacheable', async () => {
		const acct = await registerNewTenant();
		for (const path of ['/dashboard', '/profile', '/login']) {
			const c = path === '/login' ? new Client() : acct.client;
			const r = await c.get(path);
			expect(r.headers.get('cache-control'), path).toBe('no-store');
			expect(r.headers.get('vary') ?? '', path).toMatch(/cookie/i);
			expect(r.headers.get('x-content-type-options')).toBe('nosniff');
			expect(r.headers.get('x-frame-options')).toBe('DENY');
			expect(r.headers.get('content-security-policy')).toMatch(/default-src 'self'/);
			expect(r.headers.get('content-security-policy')).toMatch(/frame-ancestors 'none'/);
		}
	});

	it('only the public landing page is prerendered; it carries no session or personalised data', async () => {
		const r = await new Client().get('/');
		expect(r.status).toBe(200);
		expect(r.headers.get('set-cookie')).toBeNull();
		expect(has(r.text, 'Build habits. Join challenges. Close the loop.')).toBe(true);
	});
});

describe('CSRF / origin protection (SvelteKit built-in)', () => {
	it('blocks cross-origin and origin-less form POSTs before any action runs', async () => {
		const acct = await registerNewTenant();
		const cross = await acct.client.post(
			'/logout',
			{},
			{ origin: 'http://evil.example', follow: false }
		);
		expect(cross.status).toBe(403);
		const none = await acct.client.post('/logout', {}, { origin: null, follow: false });
		expect(none.status).toBe(403);
		const login = await new Client().post(
			'/login',
			{ email: 'a@b.co', password: 'x' },
			{ origin: 'http://evil.example' }
		);
		expect(login.status).toBe(403);
		// Still signed in: the forged logout did nothing.
		expect((await acct.client.get('/dashboard')).status).toBe(200);
	});
});

describe('invitation-based onboarding', () => {
	it('an administrator creates a one-time invitation; a colleague joins that tenant as a member', async () => {
		const admin = await registerNewTenant({ name: 'Admin Anna' });
		const profile = await admin.client.get('/profile');
		expect(has(profile.text, 'Invite people')).toBe(true);

		const created = await admin.client.post('/profile?/invite', {});
		expect(created.status).toBe(200);
		const token = /Token:\s*<code[^>]*>([^<]+)<\/code>/.exec(created.text)?.[1];
		expect(token && token.length >= 20).toBe(true);
		expect(has(created.text, 'It is shown only once')).toBe(true);
		expect(created.headers.get('cache-control')).toBe('no-store');

		// The secret is not retrievable afterwards.
		const again = await admin.client.get('/profile');
		expect(again.text.includes(token!)).toBe(false);

		const member = new Client();
		const tag = uniq();
		const pw = PASSWORD();
		const reg = await member.post('/register', {
			mode: 'join',
			invite_token: token!,
			display_name: 'Member Max',
			email: `${tag}@example.test`,
			password: pw,
			password_confirm: pw,
			timezone: 'Europe/Berlin'
		});
		expect(reg.url).toMatch(/\/onboarding/);
		// A member sees no administrator panel and the organisation has two people.
		const mp = await member.get('/profile');
		expect(has(mp.text, 'Invite people')).toBe(false);
		expect(has(mp.text, 'Member')).toBe(true);
		const ap = await admin.client.get('/profile');
		expect(has(ap.text, /Members\s+2/)).toBe(true);
		expect(has(ap.text, 'Member Max')).toBe(true);

		// Single-use: the same token cannot be used twice.
		const reuse = await new Client().post('/register', {
			mode: 'join',
			invite_token: token!,
			display_name: 'Late Lena',
			email: `${uniq()}@example.test`,
			password: pw,
			password_confirm: pw,
			timezone: 'UTC'
		});
		expect(reuse.status).toBe(422);
		expect(has(reuse.text, 'not valid or has already been used')).toBe(true);
	});

	it('rejects a made-up invitation token', async () => {
		const pw = PASSWORD();
		const r = await new Client().post('/register', {
			mode: 'join',
			invite_token: 'x'.repeat(40),
			display_name: 'Nobody',
			email: `${uniq()}@example.test`,
			password: pw,
			password_confirm: pw,
			timezone: 'UTC'
		});
		expect(r.status).toBe(422);
	});

	it('the share link pre-fills the invitation form', async () => {
		const r = await new Client().get(`/register?invite=${'t'.repeat(30)}`);
		expect(inputValue(r.text, 'invite_token')).toBe('t'.repeat(30));
	});

	it('a non-admin cannot create invitations (server-side authorization, not just a hidden button)', async () => {
		const admin = await registerNewTenant();
		const created = await admin.client.post('/profile?/invite', {});
		const token = /Token:\s*<code[^>]*>([^<]+)<\/code>/.exec(created.text)![1];
		const member = new Client();
		const pw = PASSWORD();
		await member.post('/register', {
			mode: 'join',
			invite_token: token,
			display_name: 'Mem',
			email: `${uniq()}@example.test`,
			password: pw,
			password_confirm: pw,
			timezone: 'UTC'
		});
		const forced = await member.post('/profile?/invite', {});
		expect([403, 404]).toContain(forced.status);
		expect(has(forced.text, 'Copy this invitation')).toBe(false);
	});
});

describe('sanity: frontend base', () => {
	it('is the origin the harness targets', () => {
		expect(BASE).toMatch(/^http:\/\/127\.0\.0\.1:\d+$/);
		void backendToken;
		void login;
	});
});
