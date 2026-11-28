import { css } from 'lit';

/**
 * Shared helpers for the HabitLoop Lit components.
 *
 * Integration contract (Svelte 5 <-> Lit):
 *  - Svelte passes SCALAR values as attributes/properties and complex values as JSON strings; every
 *    component therefore tolerates both a real value and its string form (see `num`, `parseJson`).
 *  - Components render `<slot name="actions">`: the real, server-handled `<form>` lives in the
 *    Svelte page (light DOM), so form actions and `use:enhance` keep working. A component never
 *    performs network requests.
 *  - Before registration (SSR, no JavaScript) the element's light-DOM children are shown as a
 *    semantic fallback; once defined, those children are not slotted and the shadow UI takes over.
 */

/** Parse a number from a property that may arrive as a string attribute. */
export function num(v: unknown): number | null {
	if (v === null || v === undefined || v === '') return null;
	const n = typeof v === 'number' ? v : Number(v);
	return Number.isFinite(n) ? n : null;
}

/** Accept an already-parsed value or its JSON string form. */
export function parseJson<T>(v: unknown, fallback: T): T {
	if (typeof v === 'string') {
		try {
			return JSON.parse(v) as T;
		} catch {
			return fallback;
		}
	}
	return (v ?? fallback) as T;
}

/** Boolean that tolerates "true"/"false" strings. */
export function bool(v: unknown): boolean {
	return v === true || v === 'true' || v === '';
}

export const baseStyles = css`
	:host {
		display: block;
		font-family: var(--hl-font, system-ui, sans-serif);
		color: var(--hl-text, #12302d);
	}
	:host(:not(:defined)) {
		display: block;
	}
	*,
	*::before,
	*::after {
		box-sizing: border-box;
	}
	.card {
		background: var(--hl-surface, #fff);
		border: 1px solid var(--hl-border, #d3e2df);
		border-radius: var(--hl-radius, 12px);
		padding: 1rem;
		box-shadow: var(--hl-shadow, none);
		display: grid;
		gap: 0.6rem;
	}
	h3 {
		margin: 0;
		font-size: 1.05rem;
		line-height: 1.25;
	}
	h3 a {
		color: inherit;
		text-decoration: none;
	}
	h3 a:hover {
		text-decoration: underline;
	}
	.muted {
		color: var(--hl-muted, #4a6561);
		font-size: 0.88rem;
	}
	.row {
		display: flex;
		flex-wrap: wrap;
		gap: 0.5rem 0.75rem;
		align-items: center;
	}
	.between {
		justify-content: space-between;
	}
	.chip {
		display: inline-flex;
		align-items: center;
		gap: 0.3rem;
		padding: 0.1rem 0.6rem;
		border-radius: 999px;
		font-size: 0.8rem;
		font-weight: 600;
		background: var(--hl-surface-2, #eef4f2);
		color: var(--hl-muted, #4a6561);
	}
	.chip.ok {
		background: var(--hl-ok-soft, #dcf5e8);
		color: var(--hl-ok, #067647);
	}
	.chip.warn {
		background: var(--hl-warn-soft, #fff1d6);
		color: var(--hl-warn, #8a5a00);
	}
	.chip.danger {
		background: var(--hl-danger-soft, #fde8e6);
		color: var(--hl-danger, #b42318);
	}
	.chip.info {
		background: var(--hl-info-soft, #e3edff);
		color: var(--hl-info, #175cd3);
	}
	.chip.brand {
		background: var(--hl-brand-soft, #d9f0ec);
		color: var(--hl-brand-strong, #0b5a54);
	}
	.bar {
		height: 0.55rem;
		border-radius: 999px;
		background: var(--hl-surface-2, #eef4f2);
		border: 1px solid var(--hl-border, #d3e2df);
		overflow: hidden;
	}
	.bar > span {
		display: block;
		height: 100%;
		background: var(--hl-brand, #0f766e);
	}
	.bar.done > span {
		background: var(--hl-ok, #067647);
	}
	button.link {
		appearance: none;
		background: none;
		border: 0;
		padding: 0.25rem 0;
		font: inherit;
		color: var(--hl-brand, #0f766e);
		cursor: pointer;
		text-decoration: underline;
		min-height: 2rem;
	}
	:focus-visible {
		outline: 3px solid var(--hl-accent, #f59e0b);
		outline-offset: 2px;
	}
	dl {
		margin: 0;
		display: grid;
		grid-template-columns: auto 1fr;
		gap: 0.2rem 0.8rem;
		font-size: 0.9rem;
	}
	dt {
		color: var(--hl-muted, #4a6561);
	}
	dd {
		margin: 0;
	}
	::slotted(*) {
		margin: 0;
	}
`;

/** Define a custom element once, in the browser only. */
export function define(tag: string, ctor: CustomElementConstructor): void {
	if (typeof customElements !== 'undefined' && !customElements.get(tag)) {
		customElements.define(tag, ctor);
	}
}
