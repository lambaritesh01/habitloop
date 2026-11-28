<script lang="ts">
	import { seed, ssr } from '$lib/hydration';
	import { enhance } from '$app/forms';
	import OccurrenceCard from '$lib/components/OccurrenceCard.svelte';
	import ScheduleFields from '$lib/components/ScheduleFields.svelte';
	import { formatConsistency, formatQuantity, formatRate } from '$lib/format/numbers';
	import {
		clock,
		formatDate,
		formatInstant,
		formatInstantIn,
		scheduleLabel
	} from '$lib/format/time';
	import { SubmitState } from '$lib/state/submit.svelte';

	let { data, form } = $props();

	const edit = new SubmitState();
	const sched = new SubmitState();
	const archive = new SubmitState();
	let confirmArchive = $state(false);
	const h = $derived(data.habit);
	const archived = $derived(h.status === 'ARCHIVED');
	const f = $derived(form?.fields ?? {});
</script>

<svelte:head><title>{h.name} · HabitLoop</title></svelte:head>

<div class="hl-page-head">
	<div>
		<h1>{h.name}</h1>
		<p>
			{#if archived}<span class="hl-badge">Archived</span>{/if}
			Goal {formatQuantity(h.target_value)}
			{h.unit} per scheduled day
		</p>
	</div>
	<div class="hl-row">
		<a class="hl-button hl-button--ghost hl-button--small" href="/analytics?habit={h.id}">
			Analytics
		</a>
		<a class="hl-button hl-button--ghost hl-button--small" href="/recommendations">Suggestions</a>
		<a class="hl-button hl-button--ghost hl-button--small" href="/activities">All activities</a>
	</div>
</div>

{#if data.notice}
	<p class="hl-alert hl-alert--{data.notice.tone}" role="status">{data.notice.text}</p>
{/if}
{#if form?.error && !form?.fields}
	<p class="hl-alert hl-alert--error" role="alert">{form.error}</p>
{/if}

<div class="hl-grid hl-grid--wide">
	<section class="hl-card" aria-labelledby="sch-h">
		<h2 id="sch-h">Schedule</h2>
		{#if h.schedule}
			<p data-testid="current-schedule">
				<strong>In force (v{h.schedule.version_number}):</strong>
				{scheduleLabel(h.schedule)}
			</p>
			<p class="hl-small hl-muted">
				Effective from {formatDate(h.schedule.effective_from)}.
				{#if h.schedule.created_by_source === 'RECOMMENDATION'}Created from an accepted suggestion.{/if}
			</p>
		{:else}
			<p class="hl-muted">No schedule is in force yet.</p>
		{/if}
		{#if h.pending_schedule}
			<div class="hl-alert hl-alert--warn" data-testid="pending-schedule">
				<strong>Pending (v{h.pending_schedule.version_number}):</strong>
				{scheduleLabel(h.pending_schedule)}
				<br />
				Takes effect {formatInstantIn(
					h.pending_schedule.effective_from_utc,
					h.pending_schedule.timezone
				)}
				(the next local midnight). Today and earlier days keep the schedule they were created under.
			</div>
		{/if}
	</section>

	<section class="hl-card" aria-labelledby="stat-h">
		<h2 id="stat-h">Progress</h2>
		{#if data.summary}
			<div class="hl-grid stats">
				<div class="hl-stat"><strong>{data.summary.streak}</strong><span>current streak</span></div>
				<div class="hl-stat">
					<strong>{data.summary.longest}</strong><span>longest streak</span>
				</div>
				<div class="hl-stat">
					<strong>{formatRate(data.summary.rate)}</strong><span>completion</span>
				</div>
				<div class="hl-stat">
					<strong>{formatConsistency(data.summary.consistency)}</strong><span>consistency</span>
				</div>
			</div>
			<p class="hl-small hl-muted">
				– means not enough closed days yet. Analytics counts closed days and may trail by seconds.
			</p>
		{:else}
			<p class="hl-muted">Analytics is unavailable right now.</p>
		{/if}
	</section>
</div>

<section class="hl-stack section" aria-labelledby="occ-h">
	<h2 id="occ-h">Recent days</h2>
	{#if data.occurrences.length === 0}
		<div class="hl-empty">No occurrences in the last two weeks.</div>
	{:else}
		<div class="hl-grid hl-grid--wide">
			{#each data.occurrences as o (o.id)}
				<OccurrenceCard
					occurrence={o}
					habitName={h.name}
					unit={h.unit}
					timezone={data.timezone}
					windowStart={h.schedule?.window_start ?? ''}
					windowEnd={h.schedule?.window_end ?? ''}
					formKey={data.formKey}
					correctable={o.correctable}
					actionBase=""
				/>
			{/each}
		</div>
	{/if}
</section>

{#if !archived}
	<div class="hl-grid hl-grid--wide section">
		<section class="hl-card" aria-labelledby="chg-h">
			<h2 id="chg-h">Change the schedule</h2>
			<p class="hl-small hl-muted">
				Creates a new version that starts at the next local midnight. History is never rewritten.
			</p>
			<form method="POST" action="?/schedule" use:enhance={sched.enhancer()} novalidate>
				<ScheduleFields
					idPrefix="chg"
					value={h.pending_schedule ?? h.schedule ?? { timezone: data.timezone }}
					errors={f}
					echo={form?.values && 'window_start' in form.values ? form.values : null}
				/>
				<button class="hl-button" type="submit" disabled={sched.pending}>
					{sched.pending ? 'Saving…' : 'Save schedule change'}
				</button>
			</form>
		</section>

		<section class="hl-card" aria-labelledby="det-h">
			<h2 id="det-h">Details</h2>
			<form method="POST" action="?/update" use:enhance={edit.enhancer()} novalidate>
				<div class="hl-field">
					<label for="e-name">Name</label>
					<input
						id="e-name"
						name="name"
						maxlength="80"
						required
						value={ssr(form?.values?.name ?? h.name)}
						use:seed={form?.values?.name ?? h.name}
					/>
					{#if f.name}<p class="hl-error">{f.name}</p>{/if}
				</div>
				<div class="hl-field">
					<label for="e-unit">Unit</label>
					<input
						id="e-unit"
						name="unit"
						maxlength="20"
						required
						value={ssr(form?.values?.unit ?? h.unit)}
						use:seed={form?.values?.unit ?? h.unit}
					/>
					{#if f.unit}<p class="hl-error">{f.unit}</p>{/if}
				</div>
				<div class="hl-field">
					<label for="e-desc">Description</label>
					<textarea id="e-desc" name="description" maxlength="500"
						>{form?.values?.description ?? h.description ?? ''}</textarea
					>
					{#if f.description}<p class="hl-error">{f.description}</p>{/if}
				</div>
				<p class="hl-small hl-muted">The target is fixed after creation.</p>
				<button class="hl-button" type="submit" disabled={edit.pending}>
					{edit.pending ? 'Saving…' : 'Save details'}
				</button>
			</form>

			<hr />
			<h3>Archive</h3>
			<p class="hl-small hl-muted">
				Archiving stops future days. Closed days and every log are kept.
			</p>
			<form method="POST" action="?/archive" use:enhance={archive.enhancer()}>
				{#if confirmArchive}
					<p class="hl-alert hl-alert--warn">Archive “{h.name}”?</p>
					<button class="hl-button hl-button--danger" type="submit" disabled={archive.pending}>
						{archive.pending ? 'Archiving…' : 'Yes, archive'}
					</button>
					<button
						class="hl-button hl-button--ghost"
						type="button"
						onclick={() => (confirmArchive = false)}
					>
						Cancel
					</button>
				{:else}
					<button
						class="hl-button hl-button--danger"
						type="button"
						onclick={() => (confirmArchive = true)}
					>
						Archive this activity
					</button>
					<noscript>
						<button class="hl-button hl-button--danger" type="submit">Archive (confirm)</button>
					</noscript>
				{/if}
			</form>
		</section>
	</div>
{/if}

<section class="hl-stack section" aria-labelledby="hist-h">
	<h2 id="hist-h">Schedule history</h2>
	{#if data.versionsError}
		<p class="hl-alert hl-alert--warn">Schedule history is unavailable ({data.versionsError}).</p>
	{:else}
		<div class="hl-card hl-table-wrap">
			<table class="hl-table">
				<caption class="hl-visually-hidden">Immutable schedule versions, newest first</caption>
				<thead>
					<tr>
						<th scope="col">Version</th><th scope="col">Schedule</th><th scope="col">
							Effective
						</th><th scope="col">Source</th><th scope="col">State</th>
					</tr>
				</thead>
				<tbody>
					{#each data.versions as v (v.id)}
						<tr>
							<th scope="row">v{v.version_number}</th>
							<td>{scheduleLabel(v)}</td>
							<td>{formatInstantIn(v.effective_from_utc, v.timezone)}</td>
							<td>{v.created_by_source === 'RECOMMENDATION' ? 'Suggestion' : 'You'}</td>
							<td>
								{#if v.superseded}Superseded{:else if h.pending_schedule?.id === v.id}Pending{:else if h.schedule?.id === v.id}In
									force{:else}Earlier{/if}
							</td>
						</tr>
					{/each}
				</tbody>
			</table>
		</div>
	{/if}
</section>

<section class="hl-stack section" aria-labelledby="log-h">
	<h2 id="log-h">Recent logs</h2>
	{#if data.logs.length === 0}
		<div class="hl-empty">No logs yet.</div>
	{:else}
		<div class="hl-card hl-table-wrap">
			<table class="hl-table">
				<thead>
					<tr>
						<th scope="col">When</th><th scope="col">Amount</th><th scope="col">Source</th><th
							scope="col"
						>
							Note
						</th>
					</tr>
				</thead>
				<tbody>
					{#each data.logs as l (l.id)}
						<tr>
							<td>{formatInstant(l.event_time)}</td>
							<td>{formatQuantity(l.value)} {h.unit}</td>
							<td>{l.source === 'INTEGRATION' ? 'Wearable' : 'Manual'}</td>
							<td>{l.note ?? ''}</td>
						</tr>
					{/each}
				</tbody>
			</table>
			<p class="hl-small hl-muted">
				Window {clock(h.schedule?.window_start ?? '00:00')}–{clock(
					h.schedule?.window_end ?? '23:59'
				)} local.
			</p>
		</div>
	{/if}
</section>

<style>
	.section {
		margin-top: 1.75rem;
	}
	.stats {
		grid-template-columns: repeat(auto-fit, minmax(7rem, 1fr));
	}
	hr {
		border: 0;
		border-top: 1px solid var(--hl-border);
		margin: 1rem 0;
	}
</style>
