import { describe, expect, it } from 'vitest';
import { ApiError, type ServiceSlug } from '$lib/api/client';
import { createBackend, isUuid } from './backend';

const FAKE_TOKEN = ['TOKEN', '123'].join('');
const ID = '3f2b8c6e-1d4a-4b7e-9c10-5a6d7e8f9a0b';

function harness() {
	const calls: { url: string; method: string; headers: Record<string, string>; body?: string }[] =
		[];
	const api = createBackend({
		token: FAKE_TOKEN,
		correlationId: 'fe-test',
		baseUrl: (s: ServiceSlug) => `http://backend.invalid/${s}`,
		fetch: async (url, init) => {
			calls.push({
				url,
				method: init?.method ?? 'GET',
				headers: Object.fromEntries(
					Object.entries((init?.headers ?? {}) as Record<string, string>)
				),
				body: init?.body as string | undefined
			});
			return new Response('{}', { status: 200, headers: { 'content-type': 'application/json' } });
		}
	});
	return { api, calls };
}

describe('backend gateway (not a proxy)', () => {
	it('sends the bearer token and correlation id, and never tenant or user identity', async () => {
		const { api, calls } = harness();
		await api.activity.habits('ACTIVE');
		const c = calls[0];
		expect(c.url).toBe('http://backend.invalid/activity/api/activity/v1/habits?status=ACTIVE');
		expect(c.headers.authorization).toBe(`Bearer ${FAKE_TOKEN}`);
		expect(c.headers['x-correlation-id']).toBe('fe-test');
		const lower = Object.keys(c.headers).map((h) => h.toLowerCase());
		expect(lower.some((h) => h.includes('tenant') || h.includes('user-id'))).toBe(false);
		expect(c.url).not.toContain('tenant');
	});

	it('login carries no authorization header', async () => {
		const { api, calls } = harness();
		const anon = createBackend({
			baseUrl: () => 'http://backend.invalid',
			fetch: async (u, i) => {
				calls.push({
					url: u,
					method: i?.method ?? '',
					headers: i?.headers as Record<string, string>
				});
				return new Response('{}');
			}
		});
		await anon.user.login('a@b.co', 'pw');
		expect(Object.keys(calls.at(-1)?.headers ?? {})).not.toContain('authorization');
		void api;
	});

	it.each([
		'../../etc/passwd',
		`${ID}/../${ID}`,
		`${ID}?x=1`,
		`${ID}%2f..`,
		'http://evil.example',
		'',
		'abc'
	])('rejects a non-UUID identifier before any request: %s', async (bad) => {
		const { api, calls } = harness();
		// The gateway refuses synchronously (before building any request); an invalid id is a 404.
		expect(() => api.activity.habit(bad)).toThrow(ApiError);
		expect(() => api.recommendation.accept(bad)).toThrowError(
			expect.objectContaining({ status: 404 })
		);
		expect(() => api.integration.mapHabit(bad, ID)).toThrowError(
			expect.objectContaining({ status: 404 })
		);
		expect(() => api.challenge.join(ID, bad)).toThrowError(
			expect.objectContaining({ status: 404 })
		);
		expect(calls).toHaveLength(0);
	});

	it('requires a well-formed Idempotency-Key for logging and forwards it', async () => {
		const { api, calls } = harness();
		await api.activity.log(ID, 'fe-abcdef123456-xyz', { value: 5 });
		expect(calls[0].headers['idempotency-key']).toBe('fe-abcdef123456-xyz');
		expect(() => api.activity.log(ID, 'bad key!', {})).toThrow(/idempotency/);
		expect(() => api.activity.log(ID, 'short', {})).toThrow();
	});

	it('only ever targets the six fixed service paths', async () => {
		const { api, calls } = harness();
		await api.user.me();
		await api.challenge.communities();
		await api.integration.partners();
		await api.analytics.dashboard();
		await api.recommendation.list();
		for (const c of calls) {
			expect(c.url).toMatch(
				/^http:\/\/backend\.invalid\/(user|activity|challenge|integration|analytics|recommendation)\/api\/\1\/v1\//
			);
		}
	});

	it('uuid helper', () => {
		expect(isUuid(ID)).toBe(true);
		expect(isUuid(ID.toUpperCase())).toBe(true);
		expect(isUuid(`${ID} `)).toBe(false);
		expect(isUuid(42)).toBe(false);
	});
});
