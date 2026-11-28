import { describe, expect, it, vi } from 'vitest';

/**
 * Regression for the Phase 6C hydration defect: Svelte wrote `input.value = expr` while hydrating, which erased text
 * typed into a server-rendered form before hydration finished. The helpers below make the server render the value
 * and the client only seed EMPTY fields. (The browser-level regression is e2e/hydration.spec.ts.)
 */
describe('ssr()', () => {
	it('renders the value on the server', async () => {
		vi.resetModules();
		vi.doMock('$app/environment', () => ({ browser: false }));
		const { ssr } = await import('./hydration');
		expect(ssr('Berlin')).toBe('Berlin');
	});

	it('never lets the client write the value attribute (so hydration cannot erase typed text)', async () => {
		vi.resetModules();
		vi.doMock('$app/environment', () => ({ browser: true }));
		const { ssr } = await import('./hydration');
		expect(ssr('Berlin')).toBeUndefined();
		expect(ssr('')).toBeUndefined();
	});
});

describe('seed()', () => {
	async function load() {
		vi.resetModules();
		vi.doMock('$app/environment', () => ({ browser: true }));
		return await import('./hydration');
	}

	it('seeds an empty field with its default (client-side navigation)', async () => {
		const { seed } = await load();
		const input = document.createElement('input');
		seed(input, '1');
		expect(input.value).toBe('1');
	});

	it('does not overwrite text typed before hydration', async () => {
		const { seed } = await load();
		const input = document.createElement('input');
		input.value = 'typed early';
		seed(input, 'server default');
		expect(input.value).toBe('typed early');
	});

	it('ignores empty or missing defaults', async () => {
		const { seed } = await load();
		const input = document.createElement('input');
		seed(input, undefined);
		seed(input, null);
		seed(input, '');
		expect(input.value).toBe('');
	});
});
