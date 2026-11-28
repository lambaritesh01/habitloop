import { untrack } from 'svelte';
import { Poller, PollUnauthorizedError } from './poller.svelte';
import { pulseSignature, type Pulse } from '$lib/dashboard/pulse';

/** One same-origin read of the dashboard change detector. */
export async function fetchPulse(
	signal: AbortSignal,
	fetchImpl: typeof fetch = fetch
): Promise<Pulse> {
	const res = await fetchImpl('/dashboard/pulse', {
		headers: { accept: 'application/json' },
		credentials: 'same-origin',
		signal
	});
	if (res.status === 401) throw new PollUnauthorizedError();
	if (!res.ok) throw new Error(`pulse ${res.status}`);
	return (await res.json()) as Pulse;
}

export type RefreshPhase = 'idle' | 'waiting' | 'updated' | 'offline';

/**
 * Dashboard view state (Svelte 5 runes): coordinates the bounded poller with what the page shows.
 * It holds NO business data and NO credentials: authoritative data stays in the server `load`; this
 * only tracks whether projections are still catching up and tells the page when to reload.
 *
 *   $state    awaiting (an action/event happened and projections may lag), lastChange, filter
 *   $derived  phase and the human-readable status line
 *   $effect   lives in the page: starts/stops the poller with the component
 */
export class DashboardState {
	/** True after a manual log or an observed device event, until the projections settle. */
	awaiting = $state(false);
	/** Server timestamp of the newest snapshot (shown as "checked"). */
	lastChecked = $state<string | null>(null);
	/** Number of server-confirmed changes seen since the page opened. */
	changes = $state(0);
	/** Pending integration events from the newest snapshot. */
	pendingEvents = $state(0);
	/** Which habits to list: all, or only those still needing attention. */
	filter = $state<'all' | 'open'>('all');

	readonly poller: Poller<Pulse>;

	phase = $derived<RefreshPhase>(
		this.poller_error()
			? 'offline'
			: this.pendingEvents > 0 || (this.awaiting && this.pollerFast())
				? 'waiting'
				: this.changes > 0
					? 'updated'
					: 'idle'
	);

	message = $derived(
		this.phase === 'offline'
			? 'Live updates paused – retrying…'
			: this.pendingEvents > 0
				? `${this.pendingEvents} device event${this.pendingEvents === 1 ? '' : 's'} still processing…`
				: this.phase === 'waiting'
					? 'Updating analytics and challenges…'
					: this.phase === 'updated'
						? 'Updated with the latest data.'
						: 'Up to date.'
	);

	constructor(opts: {
		seed: Pulse;
		onChange: () => void | Promise<void>;
		onUnauthorized: () => void;
		fetchOnce?: (signal: AbortSignal) => Promise<Pulse>;
	}) {
		this.pendingEvents = opts.seed.pendingEvents;
		this.lastChecked = opts.seed.at;
		this.poller = new Poller<Pulse>({
			fetchOnce: opts.fetchOnce ?? ((s) => fetchPulse(s)),
			signature: pulseSignature,
			onChange: async (next) => {
				this.pendingEvents = next.pendingEvents;
				this.lastChecked = next.at;
				this.changes += 1;
				await opts.onChange();
				// Projections caught up (analytics/challenges changed) and nothing is pending.
				if (next.pendingEvents === 0) this.awaiting = false;
			},
			onUnauthorized: opts.onUnauthorized
		});
		this.poller.seed(opts.seed);
	}

	private poller_error(): boolean {
		return this.poller ? this.poller.failures > 1 : false;
	}
	private pollerFast(): boolean {
		return this.poller ? this.poller.fast : false;
	}

	/** A manual action just succeeded: expect projections to follow, poll fast for a bounded time. */
	expectUpdate(): void {
		untrack(() => {
			this.awaiting = true;
			this.poller.kick();
		});
	}

	/** Called from the page's `$effect`: runs untracked so the effect never depends on state it writes. */
	start(): void {
		untrack(() => {
			this.poller.start();
			// A pending integration event means an update is on its way: poll fast.
			if (this.pendingEvents > 0) this.expectUpdate();
		});
	}

	stop(): void {
		untrack(() => this.poller.stop());
	}
}
