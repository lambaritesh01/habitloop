<script lang="ts">
	import { goto, invalidate } from '$app/navigation';
	import { formatConsistency, formatRate } from '$lib/format/numbers';
	import { formatDate } from '$lib/format/time';
	import OccurrenceCard from '$lib/components/OccurrenceCard.svelte';
	import { DashboardState } from '$lib/state/dashboard.svelte';

	let { data } = $props();

	// Rune-based dashboard state: bounded polling + refresh coordination (see dashboard.svelte.ts).
	// The server-rendered snapshot seeds it so a change made between load and first poll is caught.
	// svelte-ignore state_referenced_locally
	const view = new DashboardState({
		seed: data.pulse,
		onChange: () => invalidate('app:dashboard'),
		onUnauthorized: () => void goto('/login?reason=expired&next=%2Fdashboard')
	});

	// $effect: the poller lives exactly as long as the dashboard is on screen (cancels on leave).
	$effect(() => {
		view.start();
		return () => view.stop();
	});

	// A new server snapshot (after invalidate or a form action) re-seeds the baseline.
	$effect(() => {
		view.poller.seed(data.pulse);
		view.pendingEvents = data.pulse.pendingEvents;
	});

	const visibleToday = $derived(
		view.filter === 'open' ? data.today.filter((t) => t.occurrence.status !== 'DONE') : data.today
	);
	const bestStreak = $derived(data.insights.reduce((m, i) => Math.max(m, i.currentStreak ?? 0), 0));
</script>

<svelte:head><title>Dashboard · HabitLoop</title></svelte:head>

<div class="hl-page-head">
	<div>
		<h1>Today</h1>
		<p>{formatDate(data.serverNow.slice(0, 10))}</p>
	</div>
	<p class="hl-small status" role="status" aria-live="polite" data-testid="refresh-status">
		<span class="dot" class:busy={view.phase === 'waiting'} aria-hidden="true"></span>
		{view.message}
		{#if view.poller.refreshing}<span class="hl-visually-hidden"> (checking)</span>{/if}
	</p>
</div>

{#if data.notice}
	<p class="hl-alert hl-alert--{data.notice.tone}" role="status">{data.notice.text}</p>
{/if}

<section aria-label="Summary" class="hl-grid stats">
	<div class="hl-card hl-stat">
		<strong data-testid="stat-today">{data.summary.done} / {data.summary.total}</strong>
		<span>
			done today{data.summary.percentDone !== null ? ` (${data.summary.percentDone}%)` : ''}
		</span>
	</div>
	<div class="hl-card hl-stat">
		<strong>{data.summary.open}</strong>
		<span>still open today</span>
	</div>
	<div class="hl-card hl-stat">
		<strong>{data.analyticsError ? '–' : bestStreak}</strong>
		<span>longest current streak (days)</span>
	</div>
	<div class="hl-card hl-stat">
		<strong>{data.habitCount}</strong>
		<span>active habits</span>
	</div>
</section>

<section aria-labelledby="today-h" class="hl-stack section">
	<div class="hl-row hl-row--between">
		<h2 id="today-h">Today's activities</h2>
		<div class="hl-row">
			<label class="hl-small" for="f">Show</label>
			<select id="f" bind:value={view.filter}>
				<option value="all">All</option>
				<option value="open">Not done yet</option>
			</select>
			<a class="hl-button hl-button--small" href="/activities/new">New activity</a>
		</div>
	</div>
	{#if data.habitCount === 0}
		<div class="hl-empty">
			<p>You have no activities yet.</p>
			<p><a class="hl-button" href="/onboarding">Create your first habit</a></p>
		</div>
	{:else if visibleToday.length === 0}
		<div class="hl-empty">
			{#if data.today.length === 0}
				Nothing is scheduled for today.
			{:else}
				Everything scheduled today is done. 🎉
			{/if}
		</div>
	{:else}
		<div class="hl-grid hl-grid--wide">
			{#each visibleToday as t (t.occurrence.id)}
				<OccurrenceCard
					occurrence={t.occurrence}
					habitName={t.habitName}
					unit={t.unit}
					timezone={t.timezone}
					windowStart={t.windowStart}
					windowEnd={t.windowEnd}
					streak={t.streak}
					formKey={data.formKey}
					correctable={t.correctable}
					actionBase="/dashboard"
					onsubmitted={() => view.expectUpdate()}
				/>
			{/each}
		</div>
	{/if}
</section>

{#if data.correctable.length}
	<section aria-labelledby="fix-h" class="hl-stack section">
		<h2 id="fix-h">Missed yesterday – you can still correct these</h2>
		<p class="hl-muted hl-small">
			A log made within 24 hours after the day ended reopens a missed day.
		</p>
		<div class="hl-grid hl-grid--wide">
			{#each data.correctable as t (t.occurrence.id)}
				<OccurrenceCard
					occurrence={t.occurrence}
					habitName={t.habitName}
					unit={t.unit}
					timezone={t.timezone}
					windowStart={t.windowStart}
					windowEnd={t.windowEnd}
					streak={t.streak}
					formKey={data.formKey}
					correctable={true}
					actionBase="/dashboard"
					onsubmitted={() => view.expectUpdate()}
				/>
			{/each}
		</div>
	</section>
{/if}

<section aria-labelledby="ins-h" class="hl-stack section">
	<h2 id="ins-h">Consistency and streaks</h2>
	{#if data.analyticsError}
		<p class="hl-alert hl-alert--warn" role="alert">
			Analytics is unavailable right now ({data.analyticsError}). Your activities above are still up
			to date.
		</p>
	{:else if data.insights.length === 0}
		<div class="hl-empty">Insights appear once you have a habit with closed days.</div>
	{:else}
		<div class="hl-card hl-table-wrap">
			<table class="hl-table">
				<caption class="hl-visually-hidden">Consistency, completion and streaks per habit</caption>
				<thead>
					<tr>
						<th scope="col">Habit</th>
						<th scope="col">Streak</th>
						<th scope="col">Completion</th>
						<th scope="col">Weighted consistency</th>
					</tr>
				</thead>
				<tbody>
					{#each data.insights as i (i.habitId)}
						<tr>
							<th scope="row"><a href="/activities/{i.habitId}">{i.name}</a></th>
							<td>
								{i.currentStreak === null ? '–' : `${i.currentStreak} (best ${i.longestStreak})`}
							</td>
							<td>{formatRate(i.completionRate)}</td>
							<td>{formatConsistency(i.consistency)}</td>
						</tr>
					{/each}
				</tbody>
			</table>
			<p class="hl-small hl-muted">
				– means not enough closed days yet. Analytics counts closed days only, so today's open
				activities appear above, not here.
			</p>
		</div>
	{/if}
</section>

<section aria-labelledby="trend-h" class="hl-stack section">
	<h2 id="trend-h">Weekly trends</h2>
	{#if data.trends.length === 0}
		<div class="hl-empty">Create a habit to see its eight-week trend.</div>
	{:else}
		<div class="hl-grid hl-grid--wide">
			{#each data.trends as t (t.habitId)}
				{#if t.available}
					<hl-analytics-chart
						heading={`${t.name} – weekly completion`}
						points={JSON.stringify(t.points)}
						unit="percent"
						empty-text="No closed days yet."
					>
						<div class="hl-card">
							<h3>{t.name} – weekly completion</h3>
							<table class="hl-table">
								<thead><tr><th scope="col">Week</th><th scope="col">Completion</th></tr></thead>
								<tbody>
									{#each t.points as p (p.label)}
										<tr>
											<th scope="row">{p.label}</th><td>
												{p.value === null ? 'no data' : `${p.value}%`}
											</td>
										</tr>
									{/each}
								</tbody>
							</table>
						</div>
					</hl-analytics-chart>
				{:else}
					<div class="hl-card">
						<h3>{t.name}</h3>
						<p class="hl-muted">Trend unavailable right now.</p>
					</div>
				{/if}
			{/each}
		</div>
	{/if}
</section>

<section aria-labelledby="ch-h" class="hl-stack section">
	<div class="hl-row hl-row--between">
		<h2 id="ch-h">Your active challenges</h2>
		<a class="hl-button hl-button--ghost hl-button--small" href="/challenges">Browse challenges</a>
	</div>
	{#if data.challengesError}
		<p class="hl-alert hl-alert--warn" role="alert">
			Challenges are unavailable right now ({data.challengesError}).
		</p>
	{:else if data.challenges.length === 0}
		<div class="hl-empty">You are not in a challenge yet.</div>
	{:else}
		<div class="hl-grid hl-grid--wide">
			{#each data.challenges as r (r.challenge.id)}
				<hl-challenge-card
					challenge-id={r.challenge.id}
					name={r.challenge.name}
					description={r.challenge.description ?? ''}
					href="/challenges/{r.challenge.id}"
					visibility={r.challenge.visibility}
					phase={r.challenge.phase}
					starts-on={r.challenge.starts_on}
					ends-on={r.challenge.ends_on}
					target={r.target}
					participants={r.challenge.participant_count}
					my-status={r.status}
					progress={r.progress}
				>
					<article class="hl-card">
						<h3><a href="/challenges/{r.challenge.id}">{r.challenge.name}</a></h3>
						<p>
							{r.status === 'COMPLETED' ? 'Completed ✓' : 'In progress'} – {r.progress} of {r.target}
							days counted
						</p>
					</article>
				</hl-challenge-card>
			{/each}
		</div>
	{/if}
</section>

<section aria-labelledby="rec-h" class="hl-stack section">
	<div class="hl-row hl-row--between">
		<h2 id="rec-h">Suggestions for you</h2>
		<a class="hl-button hl-button--ghost hl-button--small" href="/recommendations">
			All suggestions
		</a>
	</div>
	{#if data.recommendations.length === 0}
		<div class="hl-empty">
			No suggestions waiting. They appear after 14 closed days with at least 8 done.
		</div>
	{:else}
		<ul class="hl-list">
			{#each data.recommendations as r (r.id)}
				<li class="hl-card">
					<strong>{r.habitName}</strong>
					<p>{r.explanation}</p>
					<a href="/recommendations">Review and decide</a>
				</li>
			{/each}
		</ul>
	{/if}
</section>

<style>
	.section {
		margin-top: 1.75rem;
	}
	.stats {
		grid-template-columns: repeat(auto-fit, minmax(10rem, 1fr));
	}
	.status {
		display: inline-flex;
		align-items: center;
		gap: 0.45rem;
		margin: 0;
		color: var(--hl-muted);
	}
	.dot {
		width: 0.6rem;
		height: 0.6rem;
		border-radius: 50%;
		background: var(--hl-ok);
	}
	.dot.busy {
		background: var(--hl-accent);
		animation: pulse 1s ease-in-out infinite;
	}
	@keyframes pulse {
		50% {
			opacity: 0.3;
		}
	}
	select {
		font: inherit;
		padding: 0.3rem 0.5rem;
		border-radius: var(--hl-radius-sm);
		border: 1px solid var(--hl-border);
		background: var(--hl-surface);
		color: var(--hl-text);
	}
</style>
