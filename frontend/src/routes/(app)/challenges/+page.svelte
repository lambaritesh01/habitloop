<script lang="ts">
	import { enhance } from '$app/forms';
	import { ChallengeFilters } from '$lib/state/challenge-filters.svelte';
	import { untrack } from 'svelte';
	import { SubmitState } from '$lib/state/submit.svelte';
	import { SCOPES, SCOPE_LABELS, participationLabel, phaseLabel } from '$lib/challenges/view';
	import { formatDate } from '$lib/format/time';

	let { data, form } = $props();
	const submit = new SubmitState();
	const filters = new ChallengeFilters();

	// Server data -> rune state. Assigned immediately (so SSR renders the list) and kept in sync.
	const list = $derived(data.challenges.ok ? data.challenges.value : []);
	filters.items = untrack(() => list);
	$effect.pre(() => {
		filters.items = list;
	});
</script>

<svelte:head><title>Challenges · HabitLoop</title></svelte:head>

<div class="hl-page-head">
	<div>
		<h1>Challenges</h1>
		<p>
			Public and private challenges. On public challenges others see only your display name,
			progress and rank.
		</p>
	</div>
	<div class="hl-row">
		<a class="hl-button hl-button--ghost" href="/invitations">Invitations</a>
		<a class="hl-button" href="/challenges/new">New challenge</a>
	</div>
</div>

{#if form?.error}
	<p class="hl-alert hl-alert--error" role="alert">{form.error}</p>
{/if}

<nav class="hl-row scopes" aria-label="Challenge scope">
	{#each SCOPES as s (s)}
		<a
			class="hl-button hl-button--small {data.scope === s ? '' : 'hl-button--ghost'}"
			href="/challenges?scope={s}"
			aria-current={data.scope === s ? 'page' : undefined}
		>
			{SCOPE_LABELS[s]}
		</a>
	{/each}
</nav>

<section class="hl-stack" aria-labelledby="feed-h">
	<h2 id="feed-h" class="hl-visually-hidden">Challenge list</h2>
	<div class="hl-row filters" role="search">
		<div class="hl-field">
			<label for="q">Search</label>
			<input id="q" type="search" bind:value={filters.search} placeholder="Name or description" />
		</div>
		<div class="hl-field">
			<label for="phase">Phase</label>
			<select id="phase" bind:value={filters.phase}>
				<option value="ALL">Any phase</option>
				<option value="UPCOMING">Upcoming</option>
				<option value="RUNNING">Running</option>
				<option value="ENDED">Ended</option>
				<option value="CANCELLED">Cancelled</option>
			</select>
		</div>
		{#if filters.active}
			<button
				class="hl-button hl-button--ghost hl-button--small"
				type="button"
				onclick={() => filters.reset()}
			>
				Clear filters
			</button>
		{/if}
	</div>
	<p class="hl-muted hl-small" aria-live="polite">{filters.summary}</p>

	{#if !data.challenges.ok}
		<p class="hl-alert hl-alert--error" role="alert">
			Challenges could not be loaded. {data.challenges.error.message}
			<a href="/challenges?scope={data.scope}">Try again</a>
		</p>
	{:else if list.length === 0}
		<p class="hl-empty">
			No challenges here yet. <a href="/challenges/new">Create the first one</a> or switch to
			<a href="/challenges?scope=public">public discovery</a>.
		</p>
	{:else if filters.visible.length === 0}
		<p class="hl-empty">No challenge matches your filters.</p>
	{:else}
		<div class="hl-grid hl-grid--wide">
			{#each filters.visible as c (c.id)}
				<hl-challenge-card
					challenge-id={c.id}
					name={c.name}
					description={c.description ?? ''}
					href="/challenges/{c.id}"
					visibility={c.visibility}
					phase={c.phase}
					starts-on={c.starts_on}
					ends-on={c.ends_on}
					target={c.target_value}
					participants={c.participant_count}
					my-status={c.my_participation_status ?? ''}
					invited={c.my_invitation_id ? 'true' : undefined}
				>
					<!-- Semantic fallback: shown without JavaScript / before the element is defined. -->
					<h3><a href="/challenges/{c.id}">{c.name}</a></h3>
					<p>
						{c.visibility === 'PRIVATE' ? 'Private' : 'Public'} · {phaseLabel(c.phase)}
					</p>
					<dl>
						<dt>Dates</dt>
						<dd>{formatDate(c.starts_on)} → {formatDate(c.ends_on)}</dd>
						<dt>Goal</dt>
						<dd>{c.target_value} completed days</dd>
						<dt>Participants</dt>
						<dd>{c.participant_count}</dd>
						<dt>You</dt>
						<dd>
							{participationLabel(c.my_participation_status)}{c.my_invitation_id
								? ' (invited)'
								: ''}
						</dd>
					</dl>
					<span slot="actions">
						<a class="hl-button hl-button--small hl-button--ghost" href="/challenges/{c.id}">
							{c.my_invitation_id && !c.my_participation_status ? 'View invitation' : 'Open'}
						</a>
					</span>
				</hl-challenge-card>
			{/each}
		</div>
	{/if}
</section>

<section class="hl-stack comm" aria-labelledby="comm-h">
	<h2 id="comm-h">Communities</h2>
	<p class="hl-muted">Communities are tenant-scoped groups. Challenges can belong to one.</p>
	{#if !data.communities.ok}
		<p class="hl-alert hl-alert--error" role="alert">{data.communities.error.message}</p>
	{:else}
		{#if data.communities.value.length === 0}
			<p class="hl-empty">No communities in your organisation yet.</p>
		{:else}
			<ul class="hl-list">
				{#each data.communities.value as c (c.id)}
					<li class="hl-card hl-row hl-row--between">
						<div>
							<strong>{c.name}</strong>
							{#if c.is_member}<span class="hl-badge hl-badge--brand">Member</span>{/if}
							{#if c.my_role === 'OWNER'}<span class="hl-badge">Owner</span>{/if}
							<div class="hl-muted hl-small">
								{c.member_count}
								{c.member_count === 1 ? 'member' : 'members'}{c.description
									? ` · ${c.description}`
									: ''}
							</div>
						</div>
						<div class="hl-row">
							<form
								method="POST"
								action={c.is_member ? '?/leaveCommunity' : '?/joinCommunity'}
								use:enhance={submit.enhancer()}
							>
								<input type="hidden" name="community_id" value={c.id} />
								<input type="hidden" name="scope" value={data.scope} />
								<button
									class="hl-button hl-button--small {c.is_member ? 'hl-button--danger' : ''}"
									type="submit"
									disabled={submit.pending}
								>
									{c.is_member ? 'Leave' : 'Join'}
								</button>
							</form>
						</div>
					</li>
				{/each}
			</ul>
		{/if}
	{/if}

	<form
		method="POST"
		action="?/createCommunity"
		class="hl-card"
		use:enhance={submit.enhancer()}
		novalidate
	>
		<h3>Create a community</h3>
		<input type="hidden" name="scope" value={data.scope} />
		<div class="hl-field">
			<label for="c-name">Name</label>
			<input
				id="c-name"
				name="name"
				value={form?.values?.name ?? ''}
				aria-invalid={form?.fields?.name ? 'true' : undefined}
			/>
			{#if form?.fields?.name}<p class="hl-error">{form.fields.name}</p>{/if}
		</div>
		<div class="hl-field">
			<label for="c-desc">Description (optional)</label>
			<textarea id="c-desc" name="description" maxlength="500"
				>{form?.values?.description ?? ''}</textarea
			>
			{#if form?.fields?.description}<p class="hl-error">{form.fields.description}</p>{/if}
		</div>
		<button class="hl-button" type="submit" disabled={submit.pending}>
			{submit.pending ? 'Creating…' : 'Create community'}
		</button>
	</form>
</section>

<style>
	.scopes {
		margin-bottom: 1rem;
	}
	.filters :global(.hl-field) {
		margin-block: 0;
	}
	.comm {
		margin-top: 2rem;
	}
</style>
