import type { SubmitFunction } from '@sveltejs/kit';

/**
 * Pending-submission state for a form (Svelte 5 runes). Progressive enhancement only: the form
 * is a genuine `<form method="POST">` handled by a SvelteKit server action, with or without
 * JavaScript. With JavaScript this class
 *   - flags the form as pending (`pending`, `$state`) so the button shows progress, and
 *   - refuses a second submission while one is in flight, preventing accidental duplicates
 *     (the server-side idempotency keys remain the authoritative protection).
 * It holds no business data and no secrets.
 */
export class SubmitState {
	pending = $state(false);
	/** Count of completed submissions in this page's lifetime (drives `$derived` display state). */
	completed = $state(0);
	label = $derived(this.pending ? 'Working…' : null);

	/**
	 * Returns a `use:enhance` callback. `after` runs once the server result has been applied
	 * (e.g. to start a refresh); `reset: false` keeps entered values after a failure.
	 */
	enhancer(after?: (result: { type: string }) => void | Promise<void>): SubmitFunction {
		return ({ cancel }) => {
			if (this.pending) {
				cancel();
				return;
			}
			this.pending = true;
			return async ({ result, update }) => {
				try {
					await update({ reset: result.type === 'success' });
					this.completed += 1;
					await after?.(result);
				} finally {
					this.pending = false;
				}
			};
		};
	}
}
