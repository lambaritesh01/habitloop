import { describe, expect, it, vi } from 'vitest';
import { SubmitState } from './submit.svelte';

type Callback = (o: {
	result: { type: string };
	update: (o?: { reset?: boolean }) => Promise<void>;
}) => Promise<void>;

describe('SubmitState (pending submission, rune state)', () => {
	it('is pending during a submission and cancels a second one (no accidental duplicates)', async () => {
		const s = new SubmitState();
		const enhancer = s.enhancer();
		const cancel1 = vi.fn();
		const after1 = (await enhancer({ cancel: cancel1 } as never)) as Callback;
		expect(s.pending).toBe(true);
		expect(s.label).toBe('Working…');

		const cancel2 = vi.fn();
		const second = await enhancer({ cancel: cancel2 } as never);
		expect(cancel2).toHaveBeenCalledOnce();
		expect(second).toBeUndefined();

		let resolveUpdate: () => void = () => undefined;
		const update = vi.fn(() => new Promise<void>((r) => (resolveUpdate = r)));
		const done = after1({ result: { type: 'success' }, update });
		expect(s.pending).toBe(true);
		resolveUpdate();
		await done;
		expect(update).toHaveBeenCalledWith({ reset: true });
		expect(s.pending).toBe(false);
		expect(s.completed).toBe(1);
	});

	it('keeps entered values after a failure and runs the after-hook with the result', async () => {
		const s = new SubmitState();
		const after = vi.fn();
		const cb = (await s.enhancer(after)({ cancel: vi.fn() } as never)) as Callback;
		const update = vi.fn(async () => undefined);
		await cb({ result: { type: 'failure' }, update });
		expect(update).toHaveBeenCalledWith({ reset: false });
		expect(after).toHaveBeenCalledWith({ type: 'failure' });
		expect(s.pending).toBe(false);
	});

	it('always clears pending, even when applying the result throws', async () => {
		const s = new SubmitState();
		const cb = (await s.enhancer()({ cancel: vi.fn() } as never)) as Callback;
		await expect(
			cb({
				result: { type: 'success' },
				update: async () => {
					throw new Error('x');
				}
			})
		).rejects.toThrow();
		expect(s.pending).toBe(false);
	});
});
