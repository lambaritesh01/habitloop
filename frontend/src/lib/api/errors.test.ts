import { describe, expect, it } from 'vitest';
import { ApiError } from './client';
import { describeError, kindOfStatus } from './errors';

const err = (status: number, extra: Record<string, unknown> = {}) =>
	new ApiError(status, { type: 'x', title: 'T', status, ...extra }, 'T');

describe('API error mapping', () => {
	it('maps statuses to user-facing kinds', () => {
		expect(kindOfStatus(401)).toBe('session');
		expect(kindOfStatus(404)).toBe('not-found');
		expect(kindOfStatus(409)).toBe('conflict');
		expect(kindOfStatus(422)).toBe('validation');
		expect(kindOfStatus(503)).toBe('unavailable');
		expect(kindOfStatus(500)).toBe('unexpected');
	});

	it('shows backend detail for validation/conflict but never for authentication errors', () => {
		expect(describeError(err(422, { detail: 'name: too short' })).message).toBe('name: too short');
		const stale = describeError(
			err(409, { detail: 'The schedule changed.', code: 'STALE_RECOMMENDATION' })
		);
		expect(stale.kind).toBe('conflict');
		expect(stale.code).toBe('STALE_RECOMMENDATION');
		const auth = describeError(err(401, { detail: 'token signature invalid for key k1' }));
		expect(auth.kind).toBe('session');
		expect(auth.message).not.toContain('signature');
	});

	it('does not leak detail for unexpected server errors', () => {
		const v = describeError(err(500, { detail: 'psycopg.OperationalError: password=secret' }));
		expect(v.message).not.toContain('secret');
		expect(v.retryable).toBe(false);
	});

	it('treats transport failures and aborts as retryable unavailability', () => {
		expect(describeError(new TypeError('fetch failed'))).toMatchObject({
			kind: 'unavailable',
			retryable: true
		});
		expect(describeError(new DOMException('x', 'AbortError')).retryable).toBe(true);
		expect(describeError(new Error('boom')).kind).toBe('unexpected');
	});

	it('503 is retryable', () => {
		expect(describeError(err(503, { code: 'UPSTREAM_UNAVAILABLE' }))).toMatchObject({
			kind: 'unavailable',
			retryable: true
		});
	});
});
