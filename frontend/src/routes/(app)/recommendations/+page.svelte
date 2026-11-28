<script lang="ts">
	import { enhance } from '$app/forms';
	import { invalidateAll } from '$app/navigation';
	import type { Recommendation, RecommendationDetail } from '$lib/api/types';
	import { formatDate, formatInstant } from '$lib/format/time';
	import { SubmitState } from '$lib/state/submit.svelte';
	import {
		acceptErrorView,
		describeSchedule,
		needsProgress,
		normaliseEvidence,
		outcomeView,
		RULE_LABEL,
		scheduleDiff,
		splitRecommendations,
		statusView,
		typeLabel
	} from '$lib/recommendations/view';

	let { data, form } = $props();

	// One SubmitState per concern: duplicate submissions are refused while one is in flight.
	const generating = new SubmitState();
	const deciding = new SubmitState();
	const refresh = () => invalidateAll();

	const habits = $derived(data.habits.ok ? data.habits.value : []);
	const activeHabits = $derived(habits.filter((h) => h.status === 'ACTIVE'));
	const habitName = (id: string) => habits.find((h) => h.id === id)?.name ?? 'Habit';
	const groups = $derived(splitRecommendations(data.list.ok ? data.list.value : []));
	const detailById = $derived(
		new Map<string, RecommendationDetail>([
			...data.details.map((d): [string, RecommendationDetail] => [d.id, d]),
			...(data.accepted?.ok
				? [[data.accepted.value.id, data.accepted.value] as [string, RecommendationDetail]]
				: [])
		])
	);

	const generated = $derived(form && 'result' in form && form.action === 'generate' ? form : null);
	const failed = $derived(form && 'error' in form ? form : null);
	const statusOf = (f: NonNullable<typeof failed>) =>
		f.kind === 'unavailable'
			? 503
			: f.kind === 'conflict'
				? 409
				: f.kind === 'not-found'
					? 404
					: 400;
</script>

{#snippet evidenceBlock(r: Recommendation)}
	{@const ev = normaliseEvidence(r.evidence)}
	{#if ev.stats.length}
		<dl class="stats">
			{#each ev.stats as s (s.label)}<dt>{s.label}</dt>
				<dd>{s.value}</dd>{/each}
		</dl>
	{/if}
	{#if ev.buckets.length}
		<details>
			<summary>Completions by time of day</summary>
			<table class="hl-table">
				<thead><tr><th scope="col">Time (local)</th><th scope="col">Completions</th></tr></thead>
				<tbody>
					{#each ev.buckets as b (b.range)}<tr><td>{b.range}</td><td>{b.count}</td></tr>{/each}
				</tbody>
			</table>
		</details>
	{/if}
{/snippet}

{#snippet scheduleBlock(r: Recommendation)}
	{@const diff = scheduleDiff(r.original_schedule, r.proposed_schedule)}
	<div class="hl-grid sched">
		<div class="hl-card hl-card--flat">
			<h4>Current schedule (version {r.source_schedule_version})</h4>
			<p>{describeSchedule(r.original_schedule)}</p>
		</div>
		<div class="hl-card hl-card--flat">
			<h4>Proposed schedule</h4>
			<p>{describeSchedule(r.proposed_schedule)}</p>
		</div>
	</div>
	{#if diff.summary.length}
		<p><strong>What changes:</strong> {diff.summary.join(' · ')}</p>
	{/if}
	<p class="hl-muted hl-small">
		If accepted, the new version takes effect at the start of your next local day. Today and all
		past days keep the schedule they had.
	</p>
{/snippet}

{#snippet card(r: Recommendation)}
	{@const sv = statusView(r.status)}
	{@const detail = detailById.get(r.id)}
	{@const err = failed && failed.values?.recommendation_id === r.id ? failed : null}
	<article class="hl-card" id="rec-{r.id}" aria-labelledby="t-{r.id}">
		<div class="hl-row hl-row--between">
			<h3 id="t-{r.id}">{typeLabel(r.type)} · {habitName(r.habit_id)}</h3>
			<span class="hl-row">
				<span class="hl-badge">{RULE_LABEL[r.rule]}</span>
				<span class="hl-badge hl-badge--{sv.badge || 'info'}">{sv.label}</span>
			</span>
		</div>
		<p>{r.explanation}</p>
		{@render evidenceBlock(r)}
		{@render scheduleBlock(r)}
		<p class="hl-muted hl-small">
			Based on {formatDate(r.observation_window.from_date)} – {formatDate(
				r.observation_window.to_date
			)}
			· valid until {formatInstant(r.expires_at)} ·
			<a href="/activities/{r.habit_id}">Open habit</a>
		</p>
		<p
			class="hl-muted hl-small"
			title="A relative ordering used to pick between candidate suggestions. It is not a probability or a percentage."
		>
			Ranking score {r.confidence.toFixed(2)} (used only to order suggestions; not a probability)
		</p>

		{#if err}
			{@const ev = acceptErrorView(statusOf(err), err.code, err.error)}
			<div
				class="hl-alert {ev.kind === 'info' ? 'hl-alert--info' : 'hl-alert--error'}"
				role="alert"
			>
				<p>{ev.message}</p>
				{#if ev.checkAgain}
					<form
						method="POST"
						action="?/generate"
						class="hl-inline-form"
						use:enhance={generating.enhancer(refresh)}
					>
						<input type="hidden" name="habit_id" value={r.habit_id} />
						<button class="hl-button hl-button--small" type="submit" disabled={generating.pending}>
							Check again
						</button>
					</form>
				{/if}
			</div>
		{/if}

		{#if r.status === 'ACTIVE' || r.status === 'ACCEPTING'}
			<div class="hl-row">
				<form
					method="POST"
					action="?/accept"
					class="hl-inline-form"
					use:enhance={deciding.enhancer(refresh)}
				>
					<input type="hidden" name="recommendation_id" value={r.id} />
					<input type="hidden" name="habit_id" value={r.habit_id} />
					<button class="hl-button" type="submit" disabled={deciding.pending}>
						{deciding.pending
							? 'Applying…'
							: r.status === 'ACCEPTING'
								? 'Try applying again'
								: 'Accept and update schedule'}
					</button>
				</form>
				{#if r.status === 'ACTIVE'}
					<form
						method="POST"
						action="?/dismiss"
						class="hl-inline-form hl-row"
						use:enhance={deciding.enhancer(refresh)}
					>
						<input type="hidden" name="recommendation_id" value={r.id} />
						<label class="hl-visually-hidden" for="reason-{r.id}">Reason (optional)</label>
						<input
							id="reason-{r.id}"
							name="reason"
							maxlength="200"
							placeholder="Reason (optional)"
						/>
						<button class="hl-button hl-button--ghost" type="submit" disabled={deciding.pending}>
							Dismiss
						</button>
					</form>
				{/if}
			</div>
			{#if r.status === 'ACCEPTING'}
				<p class="hl-muted hl-small">{sv.hint}</p>
			{/if}
		{:else}
			<p class="hl-muted hl-small">
				{sv.hint}
				{#if r.status === 'DISMISSED' && r.dismiss_reason}Reason: {r.dismiss_reason}.{/if}
				{#if r.status === 'STALE' && r.stale_reason}({r.stale_reason}){/if}
				{#if r.status === 'ACCEPTED' && r.accepted_schedule_version}
					Schedule version {r.accepted_schedule_version}{r.effective_from
						? `, effective ${formatDate(r.effective_from)}`
						: ''}.
				{/if}
			</p>
		{/if}

		{#if detail && detail.history.length}
			<details>
				<summary>History</summary>
				<ol class="hl-list">
					{#each detail.history as h (h.at + h.to_status)}
						<li>
							{formatInstant(h.at)} · {h.from_status ?? 'created'} → {h.to_status}{h.reason
								? ` (${h.reason})`
								: ''}
						</li>
					{/each}
				</ol>
			</details>
		{/if}
	</article>
{/snippet}

<svelte:head><title>Recommendations · HabitLoop</title></svelte:head>

<div class="hl-page-head">
	<div>
		<h1>Recommendations</h1>
		<p>Suggestions built from your real completion history. You decide whether to apply them.</p>
	</div>
</div>

<div aria-live="polite">
	{#if data.accepted}
		{#if data.accepted.ok && data.accepted.value.status === 'ACCEPTED'}
			{@const a = data.accepted.value}
			<section class="hl-alert hl-alert--ok" role="status">
				<h2>Schedule updated</h2>
				<p>
					The backend confirmed schedule version <strong>{a.accepted_schedule_version}</strong> for
					{habitName(a.habit_id)}{#if a.effective_from}, taking effect on <strong>
							{formatDate(a.effective_from)}
						</strong> (start of that local day){/if}. Until then, and for all past days, the
					previous schedule applies.
				</p>
				<p><a href="/activities/{a.habit_id}">View the habit's schedule versions</a></p>
			</section>
		{:else if data.accepted.ok}
			<p class="hl-alert hl-alert--warn" role="status">
				This suggestion is currently <strong>
					{statusView(data.accepted.value.status).label}
				</strong>; the schedule change is not confirmed.
			</p>
		{:else}
			<p class="hl-alert hl-alert--error" role="alert">{data.accepted.error.message}</p>
		{/if}
	{/if}
	{#if failed && !failed.values?.recommendation_id && failed.values?.action !== 'generate'}
		<p class="hl-alert hl-alert--error" role="alert">{failed.error}</p>
	{/if}
</div>

{#if !data.habits.ok}
	<p class="hl-alert hl-alert--error" role="alert">{data.habits.error.message}</p>
{/if}

<section class="hl-stack" aria-labelledby="chk-h">
	<h2 id="chk-h">Check your habits</h2>
	{#if activeHabits.length === 0}
		<div class="hl-empty">
			<p>No active habits yet.</p>
			<a class="hl-button" href="/activities">Create a habit</a>
		</div>
	{/if}
	<div class="hl-grid">
		{#each activeHabits as h (h.id)}
			{@const g = generated && generated.habitId === h.id ? generated : null}
			{@const ov = g ? outcomeView(g.result) : null}
			<article class="hl-card">
				<h3><a href="/activities/{h.id}">{h.name}</a></h3>
				<form method="POST" action="?/generate" use:enhance={generating.enhancer()}>
					<input type="hidden" name="habit_id" value={h.id} />
					<button class="hl-button hl-button--ghost" type="submit" disabled={generating.pending}>
						{generating.pending ? 'Checking…' : 'Check for suggestions'}
					</button>
				</form>
				{#if failed && failed.values?.action === 'generate' && failed.values?.habit_id === h.id}
					<p class="hl-alert hl-alert--error" role="alert">{failed.error}</p>
				{/if}
				{#if g && ov}
					<div
						class="hl-alert hl-alert--{ov.tone === 'warn'
							? 'warn'
							: ov.tone === 'ok'
								? 'ok'
								: 'info'}"
						role="status"
					>
						<strong>{ov.title}</strong>
						<p>{ov.text}</p>
						{#if ov.showRecommendation && g.result.recommendation}
							<p><a href="#rec-{g.result.recommendation.id}">See the suggestion below</a></p>
						{/if}
						{#if g.result.outcome === 'INSUFFICIENT_HISTORY' && g.result.needs}
							{@const np = needsProgress(g.result.needs)}
							<p>{np.text}</p>
							<div
								class="hl-progress"
								role="progressbar"
								aria-label="Closed days under the current schedule"
								aria-valuemin="0"
								aria-valuemax="100"
								aria-valuenow={np.closedPct}
							>
								<span style="width:{np.closedPct}%"></span>
							</div>
							<p class="hl-small">
								Closed days: {g.result.needs.closed_observed} of {g.result.needs.closed_required}
							</p>
							<div
								class="hl-progress"
								role="progressbar"
								aria-label="Completions under the current schedule"
								aria-valuemin="0"
								aria-valuemax="100"
								aria-valuenow={np.donePct}
							>
								<span style="width:{np.donePct}%"></span>
							</div>
							<p class="hl-small">
								Completions: {g.result.needs.done_observed} of {g.result.needs.done_required}
							</p>
						{/if}
						{#if ov.retry}
							<form method="POST" action="?/generate" use:enhance={generating.enhancer()}>
								<input type="hidden" name="habit_id" value={h.id} />
								<button
									class="hl-button hl-button--small"
									type="submit"
									disabled={generating.pending}
								>
									Try again
								</button>
							</form>
						{/if}
					</div>
				{/if}
			</article>
		{/each}
	</div>
</section>

<section class="hl-stack" aria-labelledby="open-h">
	<h2 id="open-h">Open suggestions</h2>
	{#if !data.list.ok}
		<p class="hl-alert hl-alert--error" role="alert">{data.list.error.message}</p>
	{:else if groups.open.length === 0}
		<p class="hl-empty">
			No open suggestions. Check a habit above once it has two weeks of history.
		</p>
	{:else}
		{#each groups.open as r (r.id)}{@render card(r)}{/each}
	{/if}
</section>

<section class="hl-stack" aria-labelledby="past-h">
	<h2 id="past-h">History</h2>
	{#if groups.past.length === 0}
		<p class="hl-muted">Accepted, dismissed and expired suggestions will appear here.</p>
	{:else}
		{#each groups.past as r (r.id)}{@render card(r)}{/each}
	{/if}
</section>

<style>
	section {
		margin-block: 2rem;
	}
	.stats {
		display: grid;
		grid-template-columns: auto 1fr;
		gap: 0.2rem 1rem;
		margin: 0 0 0.75rem;
	}
	.stats dd {
		margin: 0;
		font-weight: 600;
	}
	.sched h4 {
		margin: 0 0 0.25rem;
		font-size: 0.9rem;
		color: var(--hl-muted);
	}
	.hl-inline-form input[name='reason'] {
		font: inherit;
		padding: 0.45rem 0.6rem;
		border-radius: var(--hl-radius-sm);
		border: 1px solid var(--hl-border);
		background: var(--hl-surface);
		color: var(--hl-text);
	}
</style>
