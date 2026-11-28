<script lang="ts">
	import { seed, ssr } from '$lib/hydration';
	import { enhance } from '$app/forms';
	import { SubmitState } from '$lib/state/submit.svelte';

	let { data, form } = $props();
	const submit = new SubmitState();
	const v = $derived(form?.values ?? {});
</script>

<svelte:head><title>New challenge · HabitLoop</title></svelte:head>

<div class="hl-page-head">
	<div>
		<h1>New challenge</h1>
		<p>Goal: number of days on which a linked habit's occurrence is DONE during the challenge.</p>
	</div>
	<a class="hl-button hl-button--ghost" href="/challenges">Back</a>
</div>

<form method="POST" class="hl-card narrow" use:enhance={submit.enhancer()} novalidate>
	{#if form?.error && !form?.fields}
		<p class="hl-alert hl-alert--error" role="alert">{form.error}</p>
	{/if}
	<div class="hl-field">
		<label for="name">Name</label>
		<input
			id="name"
			name="name"
			value={ssr(v.name ?? '')}
			use:seed={v.name ?? ''}
			aria-invalid={form?.fields?.name ? 'true' : undefined}
		/>
		{#if form?.fields?.name}<p class="hl-error">{form.fields.name}</p>{/if}
	</div>
	<div class="hl-field">
		<label for="description">Description (optional)</label>
		<textarea id="description" name="description" maxlength="1000">{v.description ?? ''}</textarea>
		{#if form?.fields?.description}<p class="hl-error">{form.fields.description}</p>{/if}
	</div>
	<fieldset class="hl-fieldset">
		<legend>Visibility</legend>
		<div class="hl-checks">
			<label>
				<input type="radio" name="visibility" value="PUBLIC" checked={v.visibility !== 'PRIVATE'} /> Public
				(discoverable by any HabitLoop user; participants appear by display name)
			</label>
			<label>
				<input
					type="radio"
					name="visibility"
					value="PRIVATE"
					checked={v.visibility === 'PRIVATE'}
				/> Private (invitation only)
			</label>
		</div>
	</fieldset>
	<div class="hl-form-grid">
		<div class="hl-field">
			<label for="starts_on">Starts on</label>
			<input
				id="starts_on"
				name="starts_on"
				type="date"
				value={ssr(v.starts_on ?? data.today)}
				use:seed={v.starts_on ?? data.today}
				aria-invalid={form?.fields?.starts_on ? 'true' : undefined}
			/>
			{#if form?.fields?.starts_on}<p class="hl-error">{form.fields.starts_on}</p>{/if}
		</div>
		<div class="hl-field">
			<label for="ends_on">Ends on</label>
			<input
				id="ends_on"
				name="ends_on"
				type="date"
				value={ssr(v.ends_on ?? '')}
				use:seed={v.ends_on ?? ''}
				aria-invalid={form?.fields?.ends_on ? 'true' : undefined}
			/>
			{#if form?.fields?.ends_on}<p class="hl-error">{form.fields.ends_on}</p>{/if}
		</div>
		<div class="hl-field">
			<label for="target_value">Goal (completed days)</label>
			<input
				id="target_value"
				name="target_value"
				type="number"
				min="1"
				max="1000"
				step="1"
				value={ssr(v.target_value ?? '7')}
				use:seed={v.target_value ?? '7'}
				aria-invalid={form?.fields?.target_value ? 'true' : undefined}
			/>
			{#if form?.fields?.target_value}<p class="hl-error">{form.fields.target_value}</p>{/if}
		</div>
	</div>
	<div class="hl-field">
		<label for="community_id">Community (optional)</label>
		<select id="community_id" name="community_id">
			<option value="">None</option>
			{#each data.communities as c (c.id)}
				<option value={c.id} selected={v.community_id === c.id}>{c.name}</option>
			{/each}
		</select>
		{#if data.communitiesError}<p class="hl-error">{data.communitiesError}</p>{/if}
		{#if form?.fields?.community_id}<p class="hl-error">{form.fields.community_id}</p>{/if}
		<span class="hl-hint">Dates, goal and visibility are locked once someone joins.</span>
	</div>
	<button class="hl-button" type="submit" disabled={submit.pending}>
		{submit.pending ? 'Creating…' : 'Create challenge'}
	</button>
</form>

<style>
	.narrow {
		max-width: 38rem;
	}
</style>
