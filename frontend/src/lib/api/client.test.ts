import { describe, expect, it } from 'vitest';
import { ApiError, createApiClient, type FetchLike } from './client';

const json = (status: number, body: unknown, type = 'application/json') =>
	new Response(JSON.stringify(body), { status, headers: { 'content-type': type } });

describe('api client', () => {
	it('returns parsed health payloads and builds the service path', async () => {
		let requested = '';
		const fetchStub: FetchLike = async (url) => {
			requested = url;
			return json(200, { status: 'ok', service: 'user', version: '0.1.0' });
		};
		const client = createApiClient({ baseUrl: 'http://x:1/', fetch: fetchStub });
		const live = await client.health.live('user');
		expect(live.status).toBe('ok');
		expect(requested).toBe('http://x:1/api/user/health/live');
	});

	it('raises ApiError carrying the problem+json body', async () => {
		const client = createApiClient({
			baseUrl: 'http://x',
			fetch: async () =>
				json(
					404,
					{ type: 'about:blank', title: 'Not Found', status: 404, correlation_id: 'c1' },
					'application/problem+json'
				)
		});
		const err = await client.get('/nope').catch((e: unknown) => e);
		expect(err).toBeInstanceOf(ApiError);
		expect((err as ApiError).status).toBe(404);
		expect((err as ApiError).problem?.correlation_id).toBe('c1');
	});

	it('treats readiness 503 as data, not as an exception', async () => {
		const client = createApiClient({
			baseUrl: 'http://x',
			fetch: async () => json(503, { title: 'Service Unavailable', status: 503 })
		});
		const r = await client.health.ready('activity');
		expect(r.status).toBe('not_ready');
	});

	it('propagates network failures', async () => {
		const client = createApiClient({
			baseUrl: 'http://x',
			fetch: async () => {
				throw new TypeError('connection refused');
			}
		});
		await expect(client.health.live('user')).rejects.toThrow('connection refused');
	});
});
