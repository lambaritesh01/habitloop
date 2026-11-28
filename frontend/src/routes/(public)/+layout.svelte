<script lang="ts">
	import { ui } from '$lib/state/ui.svelte';

	let { children } = $props();
</script>

<header class="bar">
	<div class="hl-container bar__inner">
		<a class="brand" href="/"><span aria-hidden="true">◎</span> HabitLoop</a>
		<nav aria-label="Account" class="acct">
			<a href="/login">Sign in</a>
			<a class="hl-button hl-button--small" href="/register">Create account</a>
		</nav>
		<button class="hl-button hl-button--ghost hl-button--small" onclick={() => ui.cycleTheme()}>
			{ui.themeLabel}
		</button>
	</div>
</header>

<main id="main" class="hl-container">
	{@render children()}
</main>

<footer class="hl-container foot">
	<small>HabitLoop · a habit and community-challenge platform with wearable integrations</small>
</footer>

<style>
	.bar {
		background: var(--hl-surface);
		border-bottom: 1px solid var(--hl-border);
	}
	.bar__inner {
		display: flex;
		align-items: center;
		gap: 1rem;
		padding-block: 0.7rem;
	}
	.brand {
		font-weight: 800;
		font-size: 1.2rem;
		text-decoration: none;
		color: var(--hl-brand);
		margin-inline-end: auto;
	}
	.acct {
		display: flex;
		gap: 1rem;
		align-items: center;
	}
	main {
		padding-block: 2rem 3rem;
	}
	.foot {
		padding-block: 1rem 2rem;
		color: var(--hl-muted);
	}
</style>
