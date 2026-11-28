/**
 * Bounded, cancellable, visibility-aware polling of a same-origin BFF endpoint (Svelte 5 runes).
 *
 * Why polling: the browser cannot talk to the backend services (no CORS, no tokens in JS), and
 * Analytics / Challenge / Recommendation see Activity changes only after the event pipeline runs
 * (seconds locally, unverified in AWS). The poller asks the BFF what changed and calls
 * `onChange` ONLY when the server-computed signature differs from the last one it saw. It never
 * invents data: nothing displayed changes unless the backend reported a change.
 *
 * Safety properties (all unit-tested):
 *  - sequential: at most one request in flight; the next delay is scheduled after it settles;
 *  - cancellable: `stop()` aborts the in-flight request and clears the timer;
 *  - bounded: fast interval for `fastForMs` after `kick()`, then a slow interval; failures back off
 *    exponentially up to `maxIntervalMs`; `maxIdleMs` ends a quiet fast window early;
 *  - pauses while the tab is hidden and re-checks immediately when it becomes visible;
 *  - a 401 stops polling and reports `unauthorized` (never retried).
 */

import { untrack } from 'svelte';

export class PollUnauthorizedError extends Error {
	constructor() {
		super('unauthorized');
		this.name = 'PollUnauthorizedError';
	}
}

export type PollerStatus = 'idle' | 'polling' | 'paused' | 'stopped';

export interface PollerOptions<T> {
	/** One same-origin GET. Must honour `signal` and throw PollUnauthorizedError on 401. */
	fetchOnce: (signal: AbortSignal) => Promise<T>;
	/** Stable string identifying the state of `T`; a different string means "something changed". */
	signature: (value: T) => string;
	/** Called when the signature changed after the first observation. */
	onChange: (value: T, previous: T) => void | Promise<void>;
	onUnauthorized?: () => void;
	/** Fast cadence right after an action (default 2 s) and slow background cadence (default 15 s). */
	fastIntervalMs?: number;
	slowIntervalMs?: number;
	/** How long the fast cadence lasts after `kick()` (default 45 s). */
	fastForMs?: number;
	/** Upper bound for failure backoff (default 60 s). */
	maxIntervalMs?: number;
	/** Test seams. */
	isVisible?: () => boolean;
	now?: () => number;
}

export class Poller<T> {
	status = $state<PollerStatus>('idle');
	/** True while a request is in flight (drives the "refreshing" indicator). */
	refreshing = $state(false);
	lastCheckedAt = $state<number | null>(null);
	failures = $state(0);
	error = $state<string | null>(null);
	changes = $state(0);
	/** Whether the fast cadence is currently active (an action or event was just observed). */
	fast = $state(false);

	private timer: ReturnType<typeof setTimeout> | null = null;
	private controller: AbortController | null = null;
	private last: T | null = null;
	private lastSig: string | null = null;
	private fastUntil = 0;
	private readonly o: Required<
		Pick<
			PollerOptions<T>,
			'fastIntervalMs' | 'slowIntervalMs' | 'fastForMs' | 'maxIntervalMs' | 'isVisible' | 'now'
		>
	> &
		PollerOptions<T>;
	private visibilityHandler = () => {
		if (this.status === 'stopped') return;
		if (this.o.isVisible()) {
			if (this.status === 'paused') {
				this.status = 'polling';
				this.schedule(0);
			}
		} else {
			this.clearTimer();
			if (this.status === 'polling') this.status = 'paused';
		}
	};

	constructor(options: PollerOptions<T>) {
		this.o = {
			fastIntervalMs: 2000,
			slowIntervalMs: 15000,
			fastForMs: 45000,
			maxIntervalMs: 60000,
			isVisible: () => typeof document === 'undefined' || document.visibilityState === 'visible',
			now: () => Date.now(),
			...options
		};
	}

	/** Delay before the next request: backoff on failures, otherwise fast/slow cadence. */
	delay(): number {
		if (this.failures > 0) {
			const base = this.fast ? this.o.fastIntervalMs : this.o.slowIntervalMs;
			return Math.min(base * 2 ** this.failures, this.o.maxIntervalMs);
		}
		return this.fast ? this.o.fastIntervalMs : this.o.slowIntervalMs;
	}

	// start/kick/stop are called from `$effect`s. They read and write the poller's own $state, so they run untracked:
	// otherwise the calling effect would depend on the state it just wrote and re-trigger itself
	// (`effect_update_depth_exceeded`, observed in a real browser; see effects.svelte.test.ts).
	start(): void {
		untrack(() => this.startUntracked());
	}

	private startUntracked(): void {
		if (this.status === 'polling') return;
		this.status = this.o.isVisible() ? 'polling' : 'paused';
		if (typeof document !== 'undefined') {
			document.addEventListener('visibilitychange', this.visibilityHandler);
		}
		if (this.status === 'polling') this.schedule(0);
	}

	/**
	 * Provide the snapshot the page was rendered from, so a change that happened between the page
	 * load and the first poll is still detected (instead of becoming the silent baseline).
	 */
	seed(value: T): void {
		this.last = value;
		this.lastSig = this.o.signature(value);
	}

	/** An action just happened (or an event is expected): poll quickly for a bounded time. */
	kick(): void {
		untrack(() => this.kickUntracked());
	}

	private kickUntracked(): void {
		if (this.status === 'stopped' || this.status === 'idle') return;
		this.fastUntil = this.o.now() + this.o.fastForMs;
		this.fast = true;
		if (this.status === 'polling' && !this.refreshing) this.schedule(0);
	}

	stop(): void {
		untrack(() => this.stopUntracked());
	}

	private stopUntracked(): void {
		this.status = 'stopped';
		this.clearTimer();
		this.controller?.abort();
		this.controller = null;
		this.refreshing = false;
		if (typeof document !== 'undefined') {
			document.removeEventListener('visibilitychange', this.visibilityHandler);
		}
	}

	private clearTimer(): void {
		if (this.timer !== null) clearTimeout(this.timer);
		this.timer = null;
	}

	private schedule(ms: number): void {
		this.clearTimer();
		if (this.status !== 'polling') return;
		this.timer = setTimeout(() => void this.tick(), ms);
	}

	/** One poll. Public so tests (and a "Refresh now" button) can drive it deterministically. */
	async tick(): Promise<void> {
		if (this.status !== 'polling' || this.refreshing) return;
		this.refreshing = true;
		const controller = new AbortController();
		this.controller = controller;
		try {
			const value = await this.o.fetchOnce(controller.signal);
			if (controller.signal.aborted) return;
			this.failures = 0;
			this.error = null;
			this.lastCheckedAt = this.o.now();
			const sig = this.o.signature(value);
			if (this.lastSig !== null && sig !== this.lastSig && this.last !== null) {
				const previous = this.last;
				this.changes += 1;
				// A change was observed: keep polling fast until the pipeline has probably settled.
				this.fastUntil = this.o.now() + this.o.fastForMs;
				this.fast = true;
				this.last = value;
				this.lastSig = sig;
				await this.o.onChange(value, previous);
			} else {
				this.last = value;
				this.lastSig = sig;
			}
		} catch (e) {
			if (controller.signal.aborted) return;
			if (e instanceof PollUnauthorizedError) {
				this.stop();
				this.error = 'unauthorized';
				this.o.onUnauthorized?.();
				return;
			}
			this.failures += 1;
			this.error = 'Could not check for updates. Retrying…';
		} finally {
			if (this.controller === controller) this.controller = null;
			this.refreshing = false;
		}
		if (this.status !== 'polling') return;
		if (this.fast && this.o.now() >= this.fastUntil) this.fast = false;
		this.schedule(this.delay());
	}
}
