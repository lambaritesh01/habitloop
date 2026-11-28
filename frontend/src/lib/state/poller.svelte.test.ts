import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { Poller, PollUnauthorizedError } from './poller.svelte';

interface Snap {
	v: number;
}

function make(
	fetchOnce: (s: AbortSignal) => Promise<Snap>,
	overrides: Partial<ConstructorParameters<typeof Poller<Snap>>[0]> = {}
) {
	const changes: Array<[Snap, Snap]> = [];
	const poller = new Poller<Snap>({
		fetchOnce,
		signature: (s) => String(s.v),
		onChange: (n, p) => void changes.push([n, p]),
		fastIntervalMs: 1000,
		slowIntervalMs: 10000,
		fastForMs: 5000,
		maxIntervalMs: 30000,
		isVisible: () => true,
		...overrides
	});
	return { poller, changes };
}

describe('Poller', () => {
	beforeEach(() => vi.useFakeTimers());
	afterEach(() => vi.useRealTimers());

	it('does not report the first observation as a change, then reports real changes only', async () => {
		let v = 1;
		const { poller, changes } = make(async () => ({ v }));
		poller.start();
		await vi.advanceTimersByTimeAsync(0);
		expect(poller.changes).toBe(0);
		await vi.advanceTimersByTimeAsync(10000); // unchanged -> still nothing
		expect(changes).toHaveLength(0);
		v = 2;
		await vi.advanceTimersByTimeAsync(10000);
		expect(changes).toHaveLength(1);
		expect(changes[0][0].v).toBe(2);
		expect(changes[0][1].v).toBe(1);
		expect(poller.changes).toBe(1);
		poller.stop();
	});

	it('a seeded snapshot makes a change between page load and first poll visible', async () => {
		const { poller, changes } = make(async () => ({ v: 2 }));
		poller.seed({ v: 1 });
		poller.start();
		await vi.advanceTimersByTimeAsync(0);
		expect(changes).toHaveLength(1);
		poller.stop();
	});

	it('never has two requests in flight and schedules the next one only after settling', async () => {
		let inFlight = 0;
		let maxInFlight = 0;
		const { poller } = make(async () => {
			inFlight++;
			maxInFlight = Math.max(maxInFlight, inFlight);
			await new Promise((r) => setTimeout(r, 3000));
			inFlight--;
			return { v: 1 };
		});
		poller.start();
		poller.kick();
		poller.kick();
		await vi.advanceTimersByTimeAsync(40000);
		expect(maxInFlight).toBe(1);
		poller.stop();
	});

	it('uses the fast cadence only for a bounded time after kick(), then returns to slow', async () => {
		let calls = 0;
		const { poller } = make(async () => ({ v: ++calls * 0 + 1 }));
		poller.start();
		await vi.advanceTimersByTimeAsync(0);
		expect(poller.delay()).toBe(10000);
		poller.kick();
		expect(poller.fast).toBe(true);
		expect(poller.delay()).toBe(1000);
		await vi.advanceTimersByTimeAsync(5001 + 1000);
		expect(poller.fast).toBe(false);
		expect(poller.delay()).toBe(10000);
		poller.stop();
	});

	it('backs off exponentially on failures up to the cap and recovers on success', async () => {
		let fail = true;
		const { poller } = make(async () => {
			if (fail) throw new Error('boom');
			return { v: 1 };
		});
		poller.start();
		await vi.advanceTimersByTimeAsync(0);
		expect(poller.failures).toBe(1);
		expect(poller.delay()).toBe(20000);
		await vi.advanceTimersByTimeAsync(20000);
		expect(poller.failures).toBe(2);
		expect(poller.delay()).toBe(30000); // capped at maxIntervalMs
		expect(poller.error).toMatch(/Retrying/);
		fail = false;
		await vi.advanceTimersByTimeAsync(30000);
		expect(poller.failures).toBe(0);
		expect(poller.error).toBeNull();
		poller.stop();
	});

	it('stops for good on 401 and reports it (no retry loop)', async () => {
		let calls = 0;
		const onUnauthorized = vi.fn();
		const { poller } = make(
			async () => {
				calls++;
				throw new PollUnauthorizedError();
			},
			{ onUnauthorized }
		);
		poller.start();
		await vi.advanceTimersByTimeAsync(60000);
		expect(calls).toBe(1);
		expect(onUnauthorized).toHaveBeenCalledOnce();
		expect(poller.status).toBe('stopped');
	});

	it('stop() aborts the in-flight request and clears the timer', async () => {
		let signal: AbortSignal | undefined;
		const { poller } = make(
			(s) =>
				new Promise<Snap>((_, reject) => {
					signal = s;
					s.addEventListener('abort', () => reject(new DOMException('x', 'AbortError')));
				})
		);
		poller.start();
		await vi.advanceTimersByTimeAsync(0);
		expect(poller.refreshing).toBe(true);
		poller.stop();
		expect(signal?.aborted).toBe(true);
		expect(poller.refreshing).toBe(false);
		await vi.advanceTimersByTimeAsync(60000);
		expect(poller.failures).toBe(0); // an abort is not a failure
	});

	it('does not poll while the tab is hidden', async () => {
		let calls = 0;
		const { poller } = make(async () => ({ v: ++calls * 0 }), { isVisible: () => false });
		poller.start();
		await vi.advanceTimersByTimeAsync(60000);
		expect(calls).toBe(0);
		expect(poller.status).toBe('paused');
		poller.stop();
	});

	it('kick() before start is ignored', () => {
		const { poller } = make(async () => ({ v: 1 }));
		poller.kick();
		expect(poller.fast).toBe(false);
	});
});
