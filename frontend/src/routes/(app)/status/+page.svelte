<script lang="ts">
	import { browser } from '$app/environment';
	import { onMount } from 'svelte';

	let { data } = $props();

	// Lit custom element: registered in the browser only.
	onMount(() => {
		void import('$lib/components/hl-status-pill');
	});
</script>

<svelte:head><title>System status · HabitLoop</title></svelte:head>

<h1>System status</h1>
<p>
	Readiness of the six backend services, fetched server-side by SvelteKit (checked at
	<time datetime={data.checkedAt}>{data.checkedAt}</time>). This is infrastructure status, not a
	product feature.
</p>

<ul class="hl-grid list">
	{#each data.services as s (s.slug)}
		<li class="hl-card">
			<hl-status-pill label={s.slug} status={s.state}></hl-status-pill>
			{#if !browser}<span class="hl-visually-hidden">{s.slug} {s.state}</span>{/if}
			<p class="detail">{s.detail}</p>
		</li>
	{/each}
</ul>

<p><a class="hl-button hl-button--ghost" href="/status">Refresh</a></p>

<style>
	.list {
		list-style: none;
		padding: 0;
	}
	.detail {
		margin: 0.5rem 0 0;
		color: var(--hl-muted);
		font-size: 0.9rem;
	}
</style>
