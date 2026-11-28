<script lang="ts">
	import type { ChartPoint } from '$lib/components/hl-analytics-chart';
	import {
		bucketPoints,
		challengeProgressView,
		chartSummaryFreshness,
		cohortView,
		habitCards,
		trendPoints,
		weekdayPoints
	} from '$lib/analytics/view';
	import { formatConsistency, formatRate } from '$lib/format/numbers';

	let { data } = $props();

	const habits = $derived(data.habits.ok ? data.habits.value : []);
	const cards = $derived(habitCards(data.dashboard.ok ? data.dashboard.value : null, habits));
	const selectedHabit = $derived(habits.find((h) => h.id === data.selected) ?? null);
	const summary = $derived(data.summary?.ok ? data.summary.value : null);
	const timing = $derived(data.timing?.ok ? data.timing.value : null);
	const trend = $derived(summary ? trendPoints(summary.trend) : []);
	const cohort = $derived(data.cohort.ok ? cohortView(data.cohort.value) : null);
</script>

{#snippet chart(heading: string, points: ChartPoint[], unit: 'percent' | 'count', empty: string)}
	<!-- Lit chart; the table inside is the semantic fallback (no JavaScript / before registration). -->
	<hl-analytics-chart {heading} {unit} empty-text={empty} points={JSON.stringify(points)}>
		<table class="hl-table">
			<caption>{heading}</caption>
			<thead>
				<tr>
					<th scope="col">Period</th><th scope="col">{unit === 'percent' ? 'Rate' : 'Count'}</th><th
						scope="col"
					>
						Note
					</th>
				</tr>
			</thead>
			<tbody>
				{#each points as p (p.label)}
					<tr>
						<th scope="row">{p.label}</th>
						<td>
							{p.value === null
								? 'no data'
								: unit === 'percent'
									? `${Math.round(p.value)}%`
									: p.value}
						</td>
						<td>{p.note ?? ''}</td>
					</tr>
				{/each}
			</tbody>
		</table>
	</hl-analytics-chart>
{/snippet}

<svelte:head><title>Analytics · HabitLoop</title></svelte:head>

<div class="hl-page-head">
	<div>
		<h1>Analytics</h1>
		<p>Completion, consistency, streaks and trends from your closed days.</p>
	</div>
	{#if habits.length > 1}
		<form method="GET" class="hl-row">
			<label for="habit">Habit</label>
			<select id="habit" name="habit" value={data.selected ?? ''}>
				{#each habits as h (h.id)}<option value={h.id}>{h.name}</option>{/each}
			</select>
			<button class="hl-button hl-button--ghost hl-button--small" type="submit">Show</button>
		</form>
	{/if}
</div>

<p class="hl-alert hl-alert--info" role="note">
	Analytics only contains <strong>closed</strong> days (done or missed) and may trail what you just
	logged by a few seconds. Today's open items are on the <a href="/dashboard">dashboard</a>.
</p>

{#if !data.habits.ok}
	<p class="hl-alert hl-alert--error" role="alert">{data.habits.error.message}</p>
{:else if habits.length === 0}
	<div class="hl-empty">
		<p>You have no active habits yet.</p>
		<a class="hl-button" href="/activities">Create a habit</a>
	</div>
{:else}
	<section class="hl-stack" aria-labelledby="sum-h">
		<h2 id="sum-h">{selectedHabit?.name ?? 'Habit'}</h2>
		{#if data.summary && !data.summary.ok}
			<p class="hl-alert hl-alert--error" role="alert">
				{data.summary.error.kind === 'not-found'
					? 'No analytics are available for this habit yet.'
					: data.summary.error.message}
			</p>
		{:else if summary}
			<div class="hl-grid">
				<div class="hl-card hl-stat">
					<strong>{formatRate(summary.completion_rate)}</strong>
					<span>
						Completion rate{summary.completion_rate == null ? ' · insufficient history' : ''}
					</span>
				</div>
				<div class="hl-card hl-stat">
					<strong>{formatConsistency(summary.consistency_score)}</strong>
					<span>
						Weighted consistency (28 days){summary.consistency_score == null
							? ' · insufficient history'
							: ''}
					</span>
				</div>
				<div class="hl-card hl-stat">
					<strong>{summary.streak.current}</strong>
					<span>Current streak (days) · longest {summary.streak.longest}</span>
				</div>
				<div class="hl-card hl-stat">
					<strong>{summary.totals.done}/{summary.totals.closed}</strong>
					<span>Done / closed · {summary.totals.missed} missed</span>
				</div>
			</div>
			<p class="hl-muted hl-small">{chartSummaryFreshness(summary.freshness)}</p>

			<div class="hl-grid hl-grid--wide">
				{@render chart(
					'Weekly completion rate (last 8 ISO weeks)',
					trend,
					'percent',
					'No closed days in the last eight weeks yet.'
				)}
				{#if timing}
					{@render chart(
						'Completions by time of day (two-hour buckets)',
						bucketPoints(timing),
						'count',
						'No timed completions yet.'
					)}
					{@render chart(
						'Completion rate by weekday',
						weekdayPoints(timing),
						'percent',
						'No weekday history yet.'
					)}
				{:else if data.timing && !data.timing.ok}
					<p class="hl-alert hl-alert--error" role="alert">{data.timing.error.message}</p>
				{/if}
			</div>
			{#if timing}<p class="hl-muted hl-small">
					Timing sample: {timing.sample_size} completions, {timing.window_from} to {timing.window_to}
					({timing.timezone}).
				</p>{/if}
		{/if}
	</section>

	<section class="hl-stack" aria-labelledby="all-h">
		<h2 id="all-h">All habits</h2>
		{#if !data.dashboard.ok}
			<p class="hl-alert hl-alert--error" role="alert">{data.dashboard.error.message}</p>
		{/if}
		<div class="hl-grid">
			{#each cards as c (c.habitId)}
				<article class="hl-card">
					<h3><a href="/analytics?habit={c.habitId}">{c.name}</a></h3>
					{#if c.hasHistory}
						<dl class="dl">
							<dt>Completion</dt>
							<dd>{c.rate}</dd>
							<dt>Consistency</dt>
							<dd>{c.consistency}</dd>
							<dt>Streak</dt>
							<dd>{c.currentStreak} (best {c.longestStreak})</dd>
						</dl>
					{:else}
						<p class="hl-muted">Insufficient history: no closed days yet.</p>
					{/if}
				</article>
			{/each}
		</div>
	</section>
{/if}

<section class="hl-stack" aria-labelledby="coh-h">
	<h2 id="coh-h">Organisation cohort</h2>
	{#if !data.cohort.ok}
		<p class="hl-alert hl-alert--error" role="alert">{data.cohort.error.message}</p>
	{:else if cohort?.kind === 'insufficient'}
		<p class="hl-card hl-card--flat">{cohort.text}</p>
	{:else if cohort?.kind === 'ok'}
		<div class="hl-grid">
			<div class="hl-card hl-stat">
				<strong>{cohort.thisWeek.avg}</strong>
				<span>Cohort average · {cohort.thisWeek.week} · {cohort.thisWeek.members} people</span>
			</div>
			<div class="hl-card hl-stat">
				<strong>{cohort.previousWeek.avg}</strong>
				<span>
					Previous week · {cohort.previousWeek.week} · {cohort.previousWeek.members} people
				</span>
			</div>
			<div class="hl-card hl-stat">
				<strong>{cohort.me.rate}</strong>
				<span>You · {cohort.me.week} · {cohort.me.closed} closed days</span>
			</div>
		</div>
		<p>{cohort.comparison}</p>
		{#if cohort.streaks.length}
			<h3>Longest current streaks (anonymous)</h3>
			<ol class="hl-list">
				{#each cohort.streaks as s (s.rank)}
					<li>
						#{s.rank} · {s.streak} days {#if s.isMe}<span class="hl-badge hl-badge--brand">
								you
							</span>{/if}
					</li>
				{/each}
			</ol>
		{/if}
	{/if}
</section>

<section class="hl-stack" aria-labelledby="ch-h">
	<h2 id="ch-h">Your challenges</h2>
	{#if data.mineError}
		<p class="hl-alert hl-alert--error" role="alert">{data.mineError.message}</p>
	{:else if data.challenges.length === 0}
		<p class="hl-empty">You are not in any challenge. <a href="/challenges">Find one</a>.</p>
	{:else}
		<div class="hl-grid">
			{#each data.challenges as c (c.id)}
				<article class="hl-card">
					<h3><a href="/challenges/{c.id}">{c.name}</a></h3>
					{#if c.progress.ok}
						{@const v = challengeProgressView(c.progress.value)}
						<p>
							<span class="hl-badge hl-badge--brand">{v.headline}</span>
							{v.progress} · rank {v.rank}
						</p>
						<div
							class="hl-progress"
							role="progressbar"
							aria-valuemin="0"
							aria-valuemax="100"
							aria-valuenow={v.pct}
							aria-label="Progress in {c.name}"
						>
							<span style="width:{v.pct}%"></span>
						</div>
						{#if v.trailing}<p class="hl-muted hl-small">
								Analytics may trail the challenge by a few seconds.
							</p>{/if}
					{:else}
						<p class="hl-muted">
							{c.progress.error.kind === 'not-found'
								? 'Analytics for this challenge are not available yet.'
								: c.progress.error.message}
						</p>
					{/if}
				</article>
			{/each}
		</div>
	{/if}
</section>

<style>
	section {
		margin-block: 2rem;
	}
	.dl {
		display: grid;
		grid-template-columns: auto 1fr;
		gap: 0.2rem 0.8rem;
		margin: 0;
	}
	.dl dd {
		margin: 0;
	}
</style>
