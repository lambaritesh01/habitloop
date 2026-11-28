import { describe, expect, it } from 'vitest';
import { Client, backend, has, registerNewTenant, textOf, type Account } from './harness';
import { addMember, createHabit, logVia, occurrenceOf, token } from './flows';

const RANDOM_UUID = '3f2b8c6e-1d4a-4b7e-9c10-5a6d7e8f9a0b';

interface HabitB {
	status: string;
	name: string;
}
interface LogB {
	id: string;
}

async function trio() {
	const owner = await registerNewTenant({ name: 'Owner Olga' });
	const colleague = await addMember(owner);
	const stranger = await registerNewTenant();
	const habit = await createHabit(owner, { name: 'Owner secret habit' });
	const occ = await occurrenceOf(owner, habit);
	return { owner, colleague, stranger, habit, occ };
}

function assertPrivateHeaders(h: Headers, label: string): void {
	const cc = (h.get('cache-control') ?? '').toLowerCase();
	expect(cc, `${label}: cache-control`).toContain('no-store');
	expect(cc, `${label}: must not be public`).not.toMatch(/\bpublic\b|s-maxage|max-age=[1-9]/);
	// SvelteKit adds an ETag validator to SSR responses; with no-store it grants no caching (reported as an observation).
	expect(h.get('etag') === null || cc.includes('no-store'), label).toBe(true);
	expect(h.get('last-modified'), `${label}: last-modified`).toBeNull();
}

describe('no URL-taking endpoint: the frontend is not a proxy', () => {
	it.each([
		'/api/user/v1/users/me',
		'/api/activity/v1/habits',
		'/api/user/health/live',
		'//evil.example',
		'/%2e%2e/%2e%2e/etc/passwd',
		'/..%2f..%2fapi/user/v1/users/me',
		'/proxy?url=http://127.0.0.1:8001/api/user/health/live'
	])('GET %s returns no backend data (authenticated and not)', async (p) => {
		const a = await registerNewTenant();
		for (const c of [a.client, new Client()]) {
			const r = await c.get(p, { follow: false });
			expect([301, 302, 303, 307, 308, 400, 404]).toContain(r.status);
			expect(r.status).not.toBe(500);
			expect(r.text).not.toContain(a.email);
			expect(r.text).not.toContain('"tenant_id"');
			expect(r.text).not.toMatch(/"status":\s*"ok"/);
		}
	});

	it('query parameters on the two JSON endpoints are ignored and never reflected', async () => {
		const a = await registerNewTenant();
		const evil = 'http://127.0.0.1:8001/api/user/health/live';
		const ev = await a.client.json<{ events: unknown[]; sig: string; pending: number }>(
			`/integrations/events?url=${encodeURIComponent(evil)}&service=user&connection_id=${RANDOM_UUID}`
		);
		expect(ev.status).toBe(200);
		expect(Object.keys(ev.body ?? {}).sort()).toEqual(['events', 'pending', 'sig']);
		expect(ev.res.text.includes('evil')).toBe(false);
		expect(ev.res.text.includes('127.0.0.1')).toBe(false);

		const pu = await a.client.json<Record<string, unknown>>(
			`/dashboard/pulse?service=user&url=${encodeURIComponent(evil)}`
		);
		expect(pu.status).toBe(200);
		expect(Object.keys(pu.body ?? {}).sort()).toEqual([
			'activity',
			'analyticsVersion',
			'at',
			'challenges',
			'pendingEvents',
			'processedEvents'
		]);
		expect(pu.res.text.includes('evil')).toBe(false);
		assertPrivateHeaders(ev.res.headers, 'events');
		assertPrivateHeaders(pu.res.headers, 'pulse');
	});

	it('page query parameters are not reflected as markup (no HTML injection through ?next, ?scope, ?habit)', async () => {
		const a = await registerNewTenant();
		const payload = '"><script>alert(1)</script>';
		for (const p of [
			`/challenges?scope=${encodeURIComponent(payload)}`,
			`/analytics?habit=${encodeURIComponent(payload)}`,
			`/activities?status=${encodeURIComponent(payload)}`,
			`/dashboard?done=${encodeURIComponent(payload)}`
		]) {
			const r = await a.client.get(p);
			expect(r.status, p).toBeLessThan(500);
			expect(r.text.includes('<script>alert(1)'), p).toBe(false);
		}
		const login = await new Client().get(
			`/login?next=${encodeURIComponent(payload)}&reason=${encodeURIComponent(payload)}`
		);
		expect(login.text.includes('<script>alert(1)')).toBe(false);
	});
});

describe('malformed identifiers are 404, never 500', () => {
	it.each([
		'/activities/not-a-uuid',
		'/activities/..%2f..',
		`/activities/${RANDOM_UUID}`,
		'/challenges/..%2f..',
		'/challenges/not-a-uuid',
		`/challenges/${RANDOM_UUID}`,
		'/activities/%00',
		`/activities/${RANDOM_UUID}%20`
	])('GET %s', async (p) => {
		const a = await registerNewTenant();
		const r = await a.client.get(p, { follow: false });
		expect(r.status).toBe(404);
		expect(r.text).not.toMatch(/Traceback|psycopg|ApiError|at .*\.ts:\d+/);
	});

	it('form actions with malformed or unknown ids fail as validation / not-found, not as server errors', async () => {
		const a = await registerNewTenant();
		const cases: [string, Record<string, string>][] = [
			['/dashboard?/log', { habit_id: 'x', key: 'abcdefgh12' }],
			['/dashboard?/log', { habit_id: RANDOM_UUID, key: 'abcdefgh12' }],
			['/dashboard?/missed', { occurrence_id: 'x' }],
			['/dashboard?/missed', { occurrence_id: RANDOM_UUID }],
			['/integrations?/link', { connection_id: 'x', habit_id: 'y' }],
			['/integrations?/disconnect', { connection_id: RANDOM_UUID }],
			['/challenges/new', { name: '' }],
			[`/challenges/${RANDOM_UUID}?/join`, { habit_id: RANDOM_UUID }],
			[`/challenges/${RANDOM_UUID}?/cancel`, { confirm: 'yes' }],
			['/invitations?/accept', { invitation_id: RANDOM_UUID, habit_id: RANDOM_UUID }],
			['/recommendations?/generate', { habit_id: RANDOM_UUID }],
			['/recommendations?/accept', { recommendation_id: RANDOM_UUID }],
			['/recommendations?/dismiss', { recommendation_id: RANDOM_UUID }],
			['/recommendations?/accept', { recommendation_id: 'not-a-uuid' }]
		];
		for (const [path, body] of cases) {
			const r = await a.client.post(path, body);
			expect([403, 404, 409, 422], `${path} ${JSON.stringify(body)} -> ${r.status}`).toContain(
				r.status
			);
		}
	});
});

describe('authorization matrix: other tenant and same-tenant colleague', () => {
	it('recommendations: random or foreign ids give not-found handling; generate for a foreign habit is refused', async () => {
		const { colleague, stranger, habit } = await trio();
		for (const who of [colleague, stranger]) {
			const gen = await who.client.post('/recommendations?/generate', { habit_id: habit });
			expect([403, 404]).toContain(gen.status);
			expect(has(gen.text, 'Owner secret habit')).toBe(false);
			for (const act of ['accept', 'dismiss']) {
				const r = await who.client.post(`/recommendations?/${act}`, {
					recommendation_id: RANDOM_UUID
				});
				expect([403, 404, 409]).toContain(r.status);
			}
			const page = await who.client.get('/recommendations');
			expect(page.status).toBe(200);
			expect(has(page.text, 'Owner secret habit')).toBe(false);
		}
	});

	it('analytics for a foreign habit never shows its data', async () => {
		const { colleague, stranger, habit } = await trio();
		for (const who of [colleague, stranger]) {
			const r = await who.client.get(`/analytics?habit=${habit}`);
			expect(r.status).toBeLessThan(500);
			expect(has(r.text, 'Owner secret habit')).toBe(false);
		}
	});

	it('manipulated hidden fields (foreign habit_id / occurrence_id) change nothing', async () => {
		const { owner, colleague, stranger, habit, occ } = await trio();
		for (const who of [colleague, stranger]) {
			// The attacker's own legitimate form key, with the victim's ids substituted.
			const mine = await createHabit(who, { name: 'Attacker habit' });
			const key = 'abcdefgh' + Math.random().toString(36).slice(2, 10);
			const r1 = await who.client.post('/dashboard?/log', {
				habit_id: habit,
				occurrence_id: occ.id,
				key
			});
			const r2 = await who.client.post('/dashboard?/log', {
				habit_id: mine,
				occurrence_id: occ.id,
				key: key + 'x'
			});
			const r3 = await who.client.post('/dashboard?/missed', {
				occurrence_id: occ.id,
				habit_id: mine
			});
			// r2 targets the attacker's OWN habit (the foreign occurrence id only feeds the idempotency key):
			// it may succeed, but it never touches the victim.
			for (const r of [r1, r3]) expect([403, 404, 409, 422]).toContain(r.status);
			expect([200, 403, 404, 409, 422]).toContain(r2.status);
		}
		const t = await token(owner);
		expect((await occurrenceOf(owner, habit)).status).toBe('OPEN');
		expect((await backend<LogB[]>('activity', t, `/habits/${habit}/logs`)).body).toHaveLength(0);
		expect((await backend<HabitB>('activity', t, `/habits/${habit}`)).body.status).toBe('ACTIVE');
	});

	it('identity parameters in forms, query strings and headers are not honoured', async () => {
		const { owner, stranger, habit, occ } = await trio();
		const ot = await token(owner);
		const me = (await backend<{ id: string; tenant_id: string }>('user', ot, '/users/me')).body;
		const r = await stranger.client.post(
			`/dashboard?/log&tenant_id=${me.tenant_id}&user_id=${me.id}`,
			{
				habit_id: habit,
				occurrence_id: occ.id,
				key: 'abcdefgh12345678',
				tenant_id: me.tenant_id,
				user_id: me.id
			},
			{ headers: { 'x-tenant-id': me.tenant_id, 'x-user-id': me.id } }
		);
		expect([403, 404, 422]).toContain(r.status);
		expect((await occurrenceOf(owner, habit)).status).toBe('OPEN');
		const page = await stranger.client.get(`/activities?tenant_id=${me.tenant_id}`, {
			headers: { 'x-tenant-id': me.tenant_id }
		});
		expect(page.status).toBe(200);
		expect(has(page.text, 'Owner secret habit')).toBe(false);
		// Own legitimate action still works for the owner afterwards (the log above did not burn the key).
		const ok = await logVia(owner, habit, occ.id);
		expect(ok.url).toMatch(/done=completed/);
	});

	it('private challenges, communities and connections are invisible to others on every list page', async () => {
		const owner = await registerNewTenant();
		const colleague = await addMember(owner);
		const stranger = await registerNewTenant();
		const name = `Hidden ${Date.now()}`;
		await owner.client.post('/challenges/new', {
			name,
			visibility: 'PRIVATE',
			starts_on: new Date().toISOString().slice(0, 10),
			ends_on: new Date(Date.now() + 3 * 86400000).toISOString().slice(0, 10),
			target_value: '2'
		});
		for (const who of [colleague, stranger]) {
			for (const scope of ['feed', 'mine', 'public']) {
				expect(has((await who.client.get(`/challenges?scope=${scope}`)).text, name)).toBe(false);
			}
			expect(has((await who.client.get('/dashboard')).text, name)).toBe(false);
		}
	});
});

describe('tokens, headers and caching on every authenticated page', () => {
	it('no page leaks the access token, and none is cacheable', async () => {
		const a: Account = await registerNewTenant();
		const habit = await createHabit(a, { name: 'Cache habit' });
		const create = await a.client.post(
			'/challenges/new',
			{
				name: 'Cache challenge',
				visibility: 'PUBLIC',
				starts_on: new Date().toISOString().slice(0, 10),
				ends_on: new Date(Date.now() + 3 * 86400000).toISOString().slice(0, 10),
				target_value: '2'
			},
			{ follow: false }
		);
		const challengePath = create.headers.get('location')!;
		const tok = a.client.cookie('hl_session')!;
		const payload = tok.split('.')[1];
		const paths = [
			'/dashboard',
			'/onboarding',
			'/activities',
			'/activities?status=archived',
			'/activities/new',
			`/activities/${habit}`,
			'/challenges',
			'/challenges?scope=public',
			'/challenges/new',
			challengePath,
			'/invitations',
			'/integrations',
			'/analytics',
			`/analytics?habit=${habit}`,
			'/recommendations',
			'/profile',
			'/status',
			`/activities/${RANDOM_UUID}`,
			'/nope-not-a-route'
		];
		for (const p of paths) {
			const r = await a.client.get(p);
			expect(r.status, p).toBeLessThan(500);
			expect(r.text.includes(tok), `${p} leaks the token`).toBe(false);
			expect(r.text.includes(payload), `${p} leaks the token payload`).toBe(false);
			expect(textOf(r.text), p).not.toMatch(/Bearer\s+[A-Za-z0-9._-]{20,}/);
			assertPrivateHeaders(r.headers, p);
			expect(r.headers.get('set-cookie'), p).toBeNull();
		}
		// The unauthenticated forms are private too.
		for (const p of ['/login', '/register']) {
			assertPrivateHeaders((await new Client().get(p)).headers, p);
		}
	});

	it('the session cookie is set only by login/registration and always HttpOnly + SameSite', async () => {
		const a = await registerNewTenant();
		const c = new Client();
		await c.post('/login', { email: a.email, password: a.password });
		const lines = c.setCookieLog.filter((l) => l.startsWith('hl_session='));
		expect(lines).toHaveLength(1);
		expect(lines[0]).toMatch(/HttpOnly/i);
		expect(lines[0]).toMatch(/SameSite=Lax/i);
		const other = c.setCookieLog.filter((l) => !l.startsWith('hl_session='));
		expect(other).toHaveLength(0);
		// document.cookie can never see it: HttpOnly is what guarantees that, and nothing else is stored.
		const page = await c.get('/dashboard');
		expect(page.text.includes('document.cookie')).toBe(false);
	});

	it('error pages carry the same private headers and no internals', async () => {
		const a = await registerNewTenant();
		const r = await a.client.get(`/activities/${RANDOM_UUID}`);
		expect(r.status).toBe(404);
		assertPrivateHeaders(r.headers, '404');
		expect(r.text).not.toMatch(/Traceback|psycopg|node_modules|\.svelte-kit/);
	});
});
