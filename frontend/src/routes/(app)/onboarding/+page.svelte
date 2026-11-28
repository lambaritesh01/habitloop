<script lang="ts">
	import HabitForm from '$lib/components/HabitForm.svelte';

	let { data, form } = $props();
	const hasHabit = $derived(data.habits.length > 0);
	const steps = $derived([
		{ label: 'Create your account', done: true },
		{ label: 'Create your first activity', done: hasHabit },
		{ label: 'Connect a wearable (optional)', done: data.wearableConnected }
	]);
</script>

<svelte:head><title>Welcome · HabitLoop</title></svelte:head>

<div class="hl-page-head">
	<div>
		<h1>Welcome, {data.displayName}</h1>
		<p>
			{#if data.tenantName}You are part of <strong>{data.tenantName}</strong>.{/if}
			Let’s set up your first habit.
		</p>
	</div>
</div>

<ol class="steps" aria-label="Setup progress">
	{#each steps as s (s.label)}
		<li class:done={s.done}>
			<span aria-hidden="true">{s.done ? '✓' : '○'}</span>
			{s.label}
			<span class="hl-visually-hidden">{s.done ? '(done)' : '(to do)'}</span>
		</li>
	{/each}
</ol>

{#if data.justCreated}
	<p class="hl-alert hl-alert--ok" role="status">Your first activity is ready.</p>
{/if}

{#if !hasHabit}
	<section class="hl-card form" aria-labelledby="first-h">
		<h2 id="first-h">Your first activity</h2>
		<p class="hl-muted">
			Pick something small and specific. You will log it on the dashboard each day it is scheduled.
		</p>
		<HabitForm
			action="?/create"
			{form}
			timezone={data.timezone}
			idPrefix="ob"
			submitLabel="Create activity"
		/>
	</section>
{:else}
	<section class="hl-card form" aria-labelledby="next-h">
		<h2 id="next-h">You are set</h2>
		<p>Your activities:</p>
		<ul>
			{#each data.habits as h (h.id)}<li><a href="/activities/{h.id}">{h.name}</a></li>{/each}
		</ul>
		<p class="hl-row">
			<a class="hl-button" href="/dashboard">Go to the dashboard</a>
			<a class="hl-button hl-button--ghost" href="/integrations">
				{data.wearableConnected ? 'Manage wearable' : 'Connect a wearable'}
			</a>
			<a class="hl-button hl-button--ghost" href="/challenges">Browse challenges</a>
		</p>
	</section>
{/if}

<style>
	.steps {
		list-style: none;
		padding: 0;
		margin: 0 0 1.25rem;
		display: flex;
		gap: 0.5rem 1.25rem;
		flex-wrap: wrap;
	}
	.steps li {
		color: var(--hl-muted);
	}
	.steps li.done {
		color: var(--hl-ok);
		font-weight: 600;
	}
	.form {
		max-width: 44rem;
	}
</style>
