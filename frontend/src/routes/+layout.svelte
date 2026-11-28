<script lang="ts">
	import '../app.css';
	import { ui } from '$lib/state/ui.svelte';

	let { children } = $props();

	// Signals that hydration finished (progressive forms are usable before this; browser tests wait for it so they
	// do not type into a server-rendered form that hydration is about to re-render).
	$effect(() => {
		document.documentElement.dataset.hydrated = 'true';
	});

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
