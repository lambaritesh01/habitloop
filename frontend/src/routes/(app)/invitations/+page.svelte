<script lang="ts">
	import { enhance } from '$app/forms';
	import { SubmitState } from '$lib/state/submit.svelte';
	import { formatInstant } from '$lib/format/time';

	let { data, form } = $props();
	const submit = new SubmitState();

	const all = $derived(data.invitations.ok ? data.invitations.value : []);
	const pending = $derived(all.filter((i) => i.status === 'PENDING'));
	const decided = $derived(all.filter((i) => i.status !== 'PENDING'));
	const habits = $derived(data.habits.ok ? data.habits.value : []);
</script>

<svelte:head><title>Invitations · HabitLoop</title></svelte:head>

<div class="hl-page-head">
	<div>
		<h1>Challenge invitations</h1>
		<p>Accept with one of your own habits. Invitations are single-use and valid for seven days.</p>
	</div>
	<a class="hl-button hl-button--ghost" href="/challenges">Challenges</a>
</div>

{#if form?.error}
	<p class="hl-alert hl-alert--error" role="alert">
		{form.error}
		{#if form.kind === 'conflict' || form.kind === 'gone'}
			The invitation may have been used or expired; the list below is up to date after reload.
		{/if}
	</p>
{/if}

{#if !data.invitations.ok}
	<p class="hl-alert hl-alert--error" role="alert">
		Invitations could not be loaded. {data.invitations.error.message}
	</p>
{:else if pending.length === 0}
	<p class="hl-empty">No pending invitations.</p>
{:else}
	<ul class="hl-list">
		{#each pending as i (i.id)}
			<li class="hl-card">
				<h2>{i.challenge_name ?? 'Private challenge'}</h2>
				<p class="hl-muted hl-small">Expires {formatInstant(i.expires_at)}</p>
				<form method="POST" action="?/accept" use:enhance={submit.enhancer()} novalidate>
					<input type="hidden" name="invitation_id" value={i.id} />
					<div class="hl-field">
						<label for="habit-{i.id}">Habit that counts</label>
						<select id="habit-{i.id}" name="habit_id" required>
							<option value="">Choose a habit…</option>
							{#each habits as h (h.id)}<option value={h.id}>{h.name}</option>{/each}
						</select>
						{#if habits.length === 0}
							<span class="hl-hint">
								You have no active habit. <a href="/activities">Create one</a> first.
							</span>
						{/if}
						{#if form?.fields?.habit_id}<p class="hl-error">{form.fields.habit_id}</p>{/if}
					</div>
					<div class="hl-row">
						<button class="hl-button" type="submit" disabled={submit.pending}>
							Accept and join
						</button>
						<button
							class="hl-button hl-button--ghost"
							type="submit"
							formaction="?/decline"
							formnovalidate
							disabled={submit.pending}
						>
							Decline
						</button>
					</div>
				</form>
			</li>
		{/each}
	</ul>
{/if}

{#if decided.length > 0}
	<h2 class="past">Earlier invitations</h2>
	<div class="hl-card hl-table-wrap">
		<table class="hl-table">
			<thead><tr><th>Challenge</th><th>Status</th><th>Expires</th></tr></thead>
			<tbody>
				{#each decided as i (i.id)}
					<tr>
						<td>{i.challenge_name ?? 'Private challenge'}</td>
						<td>{i.status.charAt(0) + i.status.slice(1).toLowerCase()}</td>
						<td>{formatInstant(i.expires_at)}</td>
					</tr>
				{/each}
			</tbody>
		</table>
	</div>
{/if}

<style>
	.past {
		margin-top: 2rem;
	}
</style>
