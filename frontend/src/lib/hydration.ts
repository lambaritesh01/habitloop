import { browser } from '$app/environment';

/**
 * Hydration-safe default values for progressive forms.
 *
 * The problem: Svelte writes `input.value = expr` while hydrating `<input value={expr}>`. A person (or a fast
 * password manager) who has already typed into the server-rendered form loses that text the moment hydration runs.
 *
 * The solution keeps progressive enhancement: the SERVER still renders the `value` attribute (so a no-JavaScript
 * visitor, and a re-rendered form after a failed submission, show the right text), while the CLIENT never writes the
 * value property on its own: a field that is still empty is seeded once by the `seed` action.
 */

/** Value for the `value` attribute: rendered by the server only, never written by client-side hydration. */
export function ssr<T>(value: T): T | undefined {
	return browser ? undefined : value;
}

type Field = HTMLInputElement | HTMLTextAreaElement | HTMLSelectElement;

/**
 * Seeds an empty field with its default (needed after a client-side navigation, where no server-rendered attribute
 * exists). Never overwrites text that is already in the field, so text typed before hydration survives.
 */
export function seed(node: Field, value: unknown): void {
	const v = value === undefined || value === null ? '' : String(value);
	if (v !== '' && node.value === '') node.value = v;
}
