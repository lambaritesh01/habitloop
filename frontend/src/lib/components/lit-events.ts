import type { Action } from 'svelte/action';

/**
 * Svelte action that wires CustomEvent listeners on a Lit element explicitly
 * (`use:listen={{ 'hl-activity-toggle': handler }}`). Browser-only: actions never run during SSR,
 * so no listener is attached on the server. Listeners are removed on destroy and re-attached when
 * the handler map changes.
 */
export type EventMap = Record<string, (e: Event) => void>;

export const listen: Action<HTMLElement, EventMap> = (node, map) => {
	let current: EventMap = {};
	const attach = (next: EventMap) => {
		for (const [name, fn] of Object.entries(current)) node.removeEventListener(name, fn);
		current = next ?? {};
		for (const [name, fn] of Object.entries(current)) node.addEventListener(name, fn);
	};
	attach(map);
	return {
		update: attach,
		destroy: () => attach({})
	};
};
