import { flushSync } from 'svelte';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { DashboardState } from './dashboard.svelte';
import { Poller } from './poller.svelte';
import type { Pulse } from '$lib/dashboard/pulse';

/**
 * Regression for a defect only a real browser exposed (Phase 6C): starting a poller inside an `$effect` read the
 * poller's own `$state` (`status`) and then wrote it, so the effect re-triggered itself until Svelte threw
 * `effect_update_depth_exceeded`. Hydration of the dashboard crashed, the log form fell back to a native POST and the
 * page showed stale and fresh markup together. The pages call these methods from effects exactly like this.
 */
const pulse: Pulse = {
	activity: 'a',
	analyticsVersion: 1,
	challenges: '',
	pendingEvents: 0,
	processedEvents: 0,
	at: '2026-11-28T10:00:00.000Z'
};

describe('starting pollers from an $effect', () => {
	beforeEach(() => vi.useFakeTimers());
	afterEach(() => vi.useRealTimers());

	it('Poller.start()/stop() in an effect do not re-trigger the effect', () => {
		const poller = new Poller<number>({
			fetchOnce: async () => 1,
			signature: String,
			onChange: () => {},
			isVisible: () => true
		});
		let runs = 0;
		const cleanup = $effect.root(() => {
			$effect(() => {
				runs += 1;
				poller.start();
				poller.kick();
				return () => poller.stop();
			});
		});
		expect(() => flushSync()).not.toThrow();
		expect(runs).toBe(1);
		expect(poller.status).toBe('polling');
		cleanup();
		expect(poller.status).toBe('stopped');
	});

	it('DashboardState.start()/stop() in an effect (as dashboard/+page.svelte does) run once', () => {
		const view = new DashboardState({
			seed: { ...pulse, pendingEvents: 1 },
			onChange: () => {},
			onUnauthorized: () => {},
			fetchOnce: async () => pulse
		});
		let runs = 0;
		const cleanup = $effect.root(() => {
			$effect(() => {
				runs += 1;
				view.start(); // pending events => expectUpdate() => kick(): reads and writes poller state
				return () => view.stop();
			});
		});
		expect(() => flushSync()).not.toThrow();
		expect(runs).toBe(1);
		cleanup();
	});
});
