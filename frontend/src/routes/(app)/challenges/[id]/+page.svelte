<script lang="ts">
	import { enhance } from '$app/forms';
	import { SubmitState } from '$lib/state/submit.svelte';
	import {
		canJoin,
		joinBlockedReason,
		ledgerReasonLabel,
		participationLabel,
		phaseLabel
	} from '$lib/challenges/view';
	import { formatDate, formatInstant } from '$lib/format/time';
	import { percentOf } from '$lib/format/numbers';

	let { data, form } = $props();
	const submit = new SubmitState();

	const c = $derived(data.challenge);
	const mine = $derived(data.progress?.ok ? data.progress.value : null);
	const joinable = $derived(canJoin(c));
	const blocked = $derived(joinBlockedReason(c));
	const pct = $derived(mine ? percentOf(mine.progress, mine.target_value) : 0);
</script>

<svelte:head><title>{c.name} · Challenges · HabitLoop</title></svelte:head>

<div class="hl-page-head">
	<div>
		<h1>{c.name}</h1>
		<p class="hl-row">
			<span class="hl-badge {c.visibility === 'PRIVATE' ? 'hl-badge--warn' : ''}">
				{c.visibility === 'PRIVATE' ? 'Private' : 'Public'}
			</span>
			<span class="hl-badge hl-badge--info">{phaseLabel(c.phase)}</span>
			<span class="hl-badge hl-badge--brand">{participationLabel(c.my_participation_status)}</span>
		</p>
	</div>
	<a class="hl-button hl-button--ghost" href="/challenges">All challenges</a>
</div>

{#if form?.error}
	<p class="hl-alert hl-alert--error" role="alert">{form.error}</p>
{/if}
{#if form && 'invited' in form && form.invited}
	<p class="hl-alert hl-alert--ok" role="status">
		Invitation sent. It is valid until {formatInstant(form.expiresAt)} and appears under the invitee's
		Invitations.
	</p>
{/if}
{#if c.status === 'CANCELLED'}
	<p class="hl-alert hl-alert--warn" role="status">
		This challenge was cancelled. Progress is preserved but no longer advances.
	</p>
{/if}

<div class="hl-grid hl-grid--wide">
	<section class="hl-card" aria-labelledby="info-h">
		<h2 id="info-h">About</h2>
		{#if c.description}<p>{c.description}</p>{/if}
		<dl class="facts">
			<dt>Dates</dt>
			<dd>{formatDate(c.starts_on)} → {formatDate(c.ends_on)}</dd>
			<dt>Goal</dt>
			<dd>{c.target_value} days with the linked habit DONE</dd>
			<dt>Participants</dt>
			<dd>{c.participant_count}</dd>
		</dl>
	</section>

	<section class="hl-card" aria-labelledby="mine-h">
		<h2 id="mine-h">Your participation</h2>
		{#if mine}
			<p class="hl-row">
				<span class="hl-badge {mine.status === 'COMPLETED' ? 'hl-badge--ok' : 'hl-badge--brand'}">
					{participationLabel(mine.status)}{mine.status === 'COMPLETED' ? ' ✓' : ''}
				</span>
				{#if mine.finalized}<span class="hl-badge">Final</span>{/if}
			</p>
			<div
				class="hl-progress"
				role="progressbar"
				aria-label="Your progress"
				aria-valuemin="0"
				aria-valuemax={mine.target_value}
				aria-valuenow={Math.min(mine.progress, mine.target_value)}
			>
				<span style="width:{pct}%"></span>
			</div>
			<p class="hl-muted">{mine.progress} of {mine.target_value} days counted</p>
			<p class="hl-muted hl-small">
				Joined {formatInstant(mine.joined_at)} · progress freezes {formatInstant(mine.freeze_at)}
			</p>
			{#if mine.status === 'ACTIVE' && c.status === 'ACTIVE'}
				<form method="POST" action="?/leave" use:enhance={submit.enhancer()}>
					<input type="hidden" name="confirm" value="yes" />
					<p class="hl-muted hl-small">
						Leaving is final: you cannot rejoin this challenge or link a different habit.
					</p>
					<button
						class="hl-button hl-button--danger hl-button--small"
						type="submit"
						disabled={submit.pending}
					>
						Leave challenge
					</button>
				</form>
			{/if}
		{:else if data.progress && !data.progress.ok}
			<p class="hl-alert hl-alert--error" role="alert">{data.progress.error.message}</p>
		{:else if joinable}
			{#if !data.habits}
				<p class="hl-muted">Habits are unavailable right now.</p>
			{:else if !data.habits.ok}
				<p class="hl-alert hl-alert--error" role="alert">{data.habits.error.message}</p>
			{:else if data.habits.value.length === 0}
				<p class="hl-empty">
					You need an active habit to join. <a href="/activities">Create a habit</a> first.
				</p>
			{:else}
				<form method="POST" action="?/join" use:enhance={submit.enhancer()} novalidate>
					<div class="hl-field">
						<label for="habit_id">Habit that counts towards this challenge</label>
						<select
							id="habit_id"
							name="habit_id"
							required
							aria-invalid={form?.fields?.habit_id ? 'true' : undefined}
						>
							<option value="">Choose a habit…</option>
							{#each data.habits.value as h (h.id)}
								<option value={h.id}>{h.name}</option>
							{/each}
						</select>
						{#if form?.fields?.habit_id}<p class="hl-error">{form.fields.habit_id}</p>{/if}
						<span class="hl-hint">
							The link cannot be changed later. Days you completed before joining are not counted
							unless done after you joined.
							{#if c.visibility === 'PUBLIC'}
								Your display name ({data.user.displayName}) will be visible to everyone who can see
								this public challenge.
							{/if}
						</span>
					</div>
					<button class="hl-button" type="submit" disabled={submit.pending}>
						{submit.pending ? 'Joining…' : 'Join challenge'}
					</button>
				</form>
			{/if}
		{:else}
			<p class="hl-muted">{blocked ?? 'You are not taking part.'}</p>
		{/if}
	</section>
</div>

{#if mine && mine.entries.length > 0}
	<section class="hl-stack gap" aria-labelledby="ledger-h">
		<h2 id="ledger-h">Progress ledger</h2>
		<div class="hl-card hl-table-wrap">
			<table class="hl-table">
				<thead>
					<tr><th>Day</th><th>Occurrence</th><th>Counted</th><th>Why</th></tr>
				</thead>
				<tbody>
					{#each mine.entries as e (e.local_date)}
						<tr>
							<td>{formatDate(e.local_date)}</td>
							<td>{e.status === 'DONE' ? 'Done' : 'Missed'}</td>
							<td>{e.counted ? 'Yes' : 'No'}</td>
							<td>{ledgerReasonLabel(e.reason)}</td>
						</tr>
					{/each}
				</tbody>
			</table>
		</div>
	</section>
{/if}

<section class="hl-stack gap" aria-labelledby="lb-h">
	<h2 id="lb-h">Leaderboard</h2>
	<p class="hl-muted hl-small">
		Only each participant's display name, progress and rank are shown (never email or identifiers).
		Ties share a rank.
	</p>
	{#if !data.leaderboard.ok}
		<p class="hl-alert hl-alert--error" role="alert">{data.leaderboard.error.message}</p>
	{:else if data.leaderboard.value.length === 0}
		<p class="hl-empty">Nobody has joined yet.</p>
	{:else}
		<div class="hl-card hl-table-wrap">
			<table class="hl-table">
				<thead><tr><th>Rank</th><th>Alias</th><th>Days counted</th></tr></thead>
				<tbody>
					{#each data.leaderboard.value as r (r.rank + r.alias)}
						<tr class:me={r.is_me}>
							<td>{r.rank}</td>
							<td>
								{r.alias}{#if r.is_me}
									<span class="hl-badge hl-badge--brand">You</span>{/if}
							</td>
							<td>{r.progress}</td>
						</tr>
					{/each}
				</tbody>
			</table>
		</div>
	{/if}
</section>

{#if c.can_manage && c.status === 'ACTIVE'}
	<section class="hl-stack gap" aria-labelledby="manage-h">
		<h2 id="manage-h">Manage</h2>
		{#if c.visibility === 'PRIVATE'}
			<form
				method="POST"
				action="?/invite"
				class="hl-card"
				use:enhance={submit.enhancer()}
				novalidate
			>
				<h3>Invite someone</h3>
				<p class="hl-muted hl-small">
					Invitations are single-use, valid for seven days, and only for members of your
					organisation.
				</p>
				{#if data.memberChoices}
					<div class="hl-field">
						<label for="invitee">Person</label>
						<select id="invitee" name="invitee_user_id" required>
							<option value="">Choose a member…</option>
							{#each data.memberChoices as m (m.id)}<option value={m.id}>{m.name}</option>{/each}
						</select>
					</div>
				{:else}
					<div class="hl-field">
						<label for="invitee">Invitee user id</label>
						<input id="invitee" name="invitee_user_id" autocomplete="off" spellcheck="false" />
						<span class="hl-hint">
							Only organisation administrators can list members, so paste the person's user id (ask
							your organisation administrator for it).
						</span>
					</div>
				{/if}
				{#if form?.fields?.invitee_user_id}<p class="hl-error">
						{form.fields.invitee_user_id}
					</p>{/if}
				<button class="hl-button" type="submit" disabled={submit.pending}>Send invitation</button>
			</form>
		{/if}
		<form method="POST" action="?/cancel" class="hl-card" use:enhance={submit.enhancer()}>
			<h3>Cancel challenge</h3>
			<p class="hl-muted hl-small">
				Cancelling cannot be undone. Progress is kept but stops advancing.
			</p>
			<input type="hidden" name="confirm" value="yes" />
			<button class="hl-button hl-button--danger" type="submit" disabled={submit.pending}>
				Cancel this challenge
			</button>
		</form>
	</section>
{/if}

<style>
	.gap {
		margin-top: 1.5rem;
	}
	.facts {
		display: grid;
		grid-template-columns: auto 1fr;
		gap: 0.3rem 1rem;
		margin: 0;
	}
	.facts dt {
		color: var(--hl-muted);
	}
	.facts dd {
		margin: 0;
	}
	tr.me {
		background: var(--hl-brand-soft);
		font-weight: 600;
	}
</style>
