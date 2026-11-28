<script lang="ts">
	import '../app.css';
	import { ui } from '$lib/state/ui.svelte';

	let { children } = $props();

	// Rune state ($state in ui) drives the document theme via an $effect.
	$effect(() => {
		const root = document.documentElement;
		if (ui.theme === 'system') root.removeAttribute('data-theme');
		else root.setAttribute('data-theme', ui.theme);
	});
</script>

<a class="skip" href="#main">Skip to content</a>
{@render children()}

<style>
	.skip {
		position: absolute;
		left: -999px;
		top: 0;
	}
	.skip:focus {
		left: 1rem;
		top: 1rem;
		background: var(--hl-surface);
		padding: 0.5rem 0.8rem;
		border-radius: var(--hl-radius-sm);
		z-index: 20;
	}
</style>
