import { describe, expect, it } from 'vitest';
import { originVerified } from './origin';

describe('originVerified', () => {
	it('is disabled when no secret is configured (local and Compose)', () => {
		expect(originVerified(undefined, null)).toBe(true);
		expect(originVerified('', 'anything')).toBe(true);
	});

	it('accepts exactly the configured secret', () => {
		expect(originVerified('s3cret-value', 's3cret-value')).toBe(true);
	});

	it('rejects a missing, wrong or differently sized header', () => {
		expect(originVerified('s3cret-value', null)).toBe(false);
		expect(originVerified('s3cret-value', 's3cret-valuX')).toBe(false);
		expect(originVerified('s3cret-value', 's3cret')).toBe(false);
		expect(originVerified('s3cret-value', 's3cret-value-and-more')).toBe(false);
	});
});
