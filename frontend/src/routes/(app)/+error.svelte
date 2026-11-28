<script lang="ts">
	import { page } from '$app/state';
</script>

<svelte:head><title>{page.status} · HabitLoop</title></svelte:head>

<div class="hl-card narrow">
	{#if page.status === 404}
		<h1>Not found</h1>
		<p>We could not find that page or item. It may not exist, or it may not be yours to see.</p>
	{:else if page.status === 503 || page.status === 502}
		<h1>Service unavailable</h1>
		<p>A HabitLoop service is not responding right now. Please try again in a moment.</p>
	{:else}
		<h1>Something went wrong</h1>
		<p>{page.error?.message ?? 'An unexpected error occurred.'}</p>
	{/if}
	<p class="hl-row">
		<a class="hl-button" href="/dashboard">Back to the dashboard</a>
		<a class="hl-button hl-button--ghost" href={page.url.pathname}>Try again</a>
	</p>
</div>

<style>
	.narrow {
		max-width: 34rem;
	}
</style>
