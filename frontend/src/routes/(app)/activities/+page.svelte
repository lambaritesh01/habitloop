<script lang="ts">
	import { formatConsistency, formatQuantity } from '$lib/format/numbers';
	import { formatInstantIn, scheduleLabel } from '$lib/format/time';

	let { data } = $props();
	const insightFor = (id: string) => data.insights.find((i) => i.habitId === id);
</script>

<svelte:head><title>Activities · HabitLoop</title></svelte:head>

<div class="hl-page-head">
	<div>
		<h1>Activities</h1>
		<p>Your habits and their schedules.</p>
	</div>
	<div class="hl-row">
		<nav aria-label="Filter" class="hl-row">
			<a
				class="hl-button hl-button--small {data.status === 'ACTIVE' ? '' : 'hl-button--ghost'}"
				href="/activities"
				aria-current={data.status === 'ACTIVE' ? 'page' : undefined}
			>
				Active
			</a>
			<a
				class="hl-button hl-button--small {data.status === 'ARCHIVED' ? '' : 'hl-button--ghost'}"
				href="/activities?status=archived"
				aria-current={data.status === 'ARCHIVED' ? 'page' : undefined}
			>
				Archived
			</a>
		</nav>
		<a class="hl-button" href="/activities/new">New activity</a>
	</div>
</div>

{#if data.habits.length === 0}
	<div class="hl-empty">
		{#if data.status === 'ACTIVE'}
			<p>You have no active activities.</p>
			<p><a class="hl-button" href="/activities/new">Create your first activity</a></p>
		{:else}
			No archived activities.
		{/if}
	</div>
{:else}
	<ul class="hl-list hl-grid hl-grid--wide">
		{#each data.habits as h (h.id)}
			{@const ins = insightFor(h.id)}
			<li class="hl-card">
				<div class="hl-row hl-row--between">
					<h2><a href="/activities/{h.id}">{h.name}</a></h2>
					{#if h.status === 'ARCHIVED'}<span class="hl-badge">Archived</span>{/if}
				</div>
				{#if h.description}<p class="hl-muted">{h.description}</p>{/if}
				{#if h.schedule}
					<p class="hl-small">{scheduleLabel(h.schedule)}</p>
				{/if}
				{#if h.pending_schedule}
					<p class="hl-badge hl-badge--warn">
						Schedule change pending – effective {formatInstantIn(
							h.pending_schedule.effective_from_utc,
							h.pending_schedule.timezone
						)}
					</p>
				{/if}
				<p class="hl-small hl-muted">
					Goal {formatQuantity(h.target_value)}
					{h.unit} per day
					{#if ins?.analyticsKnown}
						· streak {ins.currentStreak ?? 0} · consistency {formatConsistency(ins.consistency)}
					{/if}
				</p>
			</li>
		{/each}
	</ul>
	{#if data.analyticsError}
		<p class="hl-small hl-muted">Streaks are unavailable right now ({data.analyticsError}).</p>
	{/if}
{/if}
