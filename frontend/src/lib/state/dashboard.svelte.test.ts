import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { DashboardState } from './dashboard.svelte';
import type { Pulse } from '$lib/dashboard/pulse';

const pulse = (over: Partial<Pulse> = {}): Pulse => ({
	activity: 'a',
	analyticsVersion: 1,
	challenges: '',
	pendingEvents: 0,
	processedEvents: 0,
	at: '2026-11-28T10:00:00.000Z',
	...over
});

describe('DashboardState (runes)', () => {
	beforeEach(() => vi.useFakeTimers());
	afterEach(() => vi.useRealTimers());

	it('starts idle and up to date', () => {
		const s = new DashboardState({
			seed: pulse(),
			onChange: vi.fn(),
			onUnauthorized: vi.fn(),
			fetchOnce: async () => pulse()
		});
		expect(s.phase).toBe('idle');
		expect(s.message).toBe('Up to date.');
	});

	it('shows a processing state while device events are pending and polls fast', () => {
		const s = new DashboardState({
			seed: pulse({ pendingEvents: 2 }),
			onChange: vi.fn(),
			onUnauthorized: vi.fn(),
			fetchOnce: async () => pulse({ pendingEvents: 2 })
		});
		s.start();
		expect(s.phase).toBe('waiting');
		expect(s.message).toBe('2 device events still processing…');
		expect(s.poller.fast).toBe(true);
		s.stop();
	});

	it('expectUpdate() marks projections as catching up until the server reports a change', async () => {
		let latest = pulse();
		const onChange = vi.fn();
		const s = new DashboardState({
			seed: pulse(),
			onChange,
			onUnauthorized: vi.fn(),
			fetchOnce: async () => latest
		});
		s.start();
		await vi.advanceTimersByTimeAsync(0);
		s.expectUpdate();
		expect(s.phase).toBe('waiting');
		expect(s.message).toBe('Updating analytics and challenges…');

		latest = pulse({ analyticsVersion: 2, at: '2026-11-28T10:00:05.000Z' });
		await vi.advanceTimersByTimeAsync(3000);
		expect(onChange).toHaveBeenCalled();
		expect(s.changes).toBe(1);
		expect(s.awaiting).toBe(false);
		expect(s.phase).toBe('updated');
		expect(s.lastChecked).toBe('2026-11-28T10:00:05.000Z');
		s.stop();
	});

	it('the timestamp alone is not a change (only server state is)', async () => {
		const onChange = vi.fn();
		let n = 0;
		const s = new DashboardState({
			seed: pulse(),
			onChange,
			onUnauthorized: vi.fn(),
			fetchOnce: async () => pulse({ at: `2026-11-28T10:00:0${++n}.000Z` })
		});
		s.start();
		await vi.advanceTimersByTimeAsync(60000);
		expect(onChange).not.toHaveBeenCalled();
		s.stop();
	});

	it('reports offline after repeated failures', async () => {
		const s = new DashboardState({
			seed: pulse(),
			onChange: vi.fn(),
			onUnauthorized: vi.fn(),
			fetchOnce: async () => {
				throw new Error('down');
			}
		});
		s.start();
		await vi.advanceTimersByTimeAsync(0);
		await vi.advanceTimersByTimeAsync(40000);
		expect(s.phase).toBe('offline');
		expect(s.message).toMatch(/paused/);
		s.stop();
	});

	it('the open-only filter is plain rune state', () => {
		const s = new DashboardState({
			seed: pulse(),
			onChange: vi.fn(),
			onUnauthorized: vi.fn(),
			fetchOnce: async () => pulse()
		});
		expect(s.filter).toBe('all');
		s.filter = 'open';
		expect(s.filter).toBe('open');
	});
});
