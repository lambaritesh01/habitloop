<script lang="ts">
	import { seed, ssr } from '$lib/hydration';
	import { enhance } from '$app/forms';
	import TimezoneField from '$lib/components/TimezoneField.svelte';
	import { SubmitState } from '$lib/state/submit.svelte';

	let { data, form } = $props();
	const submit = new SubmitState();

	// Which path the person is on (rune state): a radio choice overrides the server-rendered default.
	let chosen = $state<'create' | 'join' | null>(null);
	const mode = $derived(chosen ?? (form?.values?.mode === 'join' ? 'join' : data.mode));
	const joining = $derived(mode === 'join');
</script>

<svelte:head><title>Create account · HabitLoop</title></svelte:head>

<div class="narrow hl-card">
	<h1>Create your account</h1>
	<form method="POST" use:enhance={submit.enhancer()} novalidate>
		<fieldset class="hl-fieldset">
			<legend>How are you joining?</legend>
			<div class="hl-checks">
				<label>
					<input
						type="radio"
						name="mode"
						value="create"
						checked={!joining}
						onchange={() => (chosen = 'create')}
					/>
					Start a new organisation
				</label>
				<label>
					<input
						type="radio"
						name="mode"
						value="join"
						checked={joining}
						onchange={() => (chosen = 'join')}
					/>
					I have an invitation
				</label>
			</div>
		</fieldset>

		{#if joining}
			<div class="hl-field">
				<label for="invite_token">Invitation token</label>
				<input
					id="invite_token"
					name="invite_token"
					value={ssr(data.invite)}
					use:seed={data.invite}
					autocomplete="off"
					spellcheck="false"
					aria-invalid={form?.fields?.invite_token ? 'true' : undefined}
				/>
				<span class="hl-hint">
					Single-use and valid for 7 days. Your administrator shares it with you.
				</span>
				{#if form?.fields?.invite_token}<p class="hl-error">{form.fields.invite_token}</p>{/if}
			</div>
		{:else}
			<div class="hl-field">
				<label for="tenant_name">Organisation name</label>
				<input
					id="tenant_name"
					name="tenant_name"
					value={ssr(form?.values?.tenant_name ?? '')}
					use:seed={form?.values?.tenant_name ?? ''}
					autocomplete="organization"
					aria-invalid={form?.fields?.tenant_name ? 'true' : undefined}
				/>
				<span class="hl-hint">You become its administrator.</span>
				{#if form?.fields?.tenant_name}<p class="hl-error">{form.fields.tenant_name}</p>{/if}
			</div>
		{/if}

		<div class="hl-field">
			<label for="display_name">Display name</label>
			<input
				id="display_name"
				name="display_name"
				value={ssr(form?.values?.display_name ?? '')}
				use:seed={form?.values?.display_name ?? ''}
				autocomplete="nickname"
				aria-invalid={form?.fields?.display_name ? 'true' : undefined}
			/>
			<span class="hl-hint">
				Your display name is what other participants see on public challenge leaderboards. It does
				not need to be your real name; your email is never shown.
			</span>
			{#if form?.fields?.display_name}<p class="hl-error">{form.fields.display_name}</p>{/if}
		</div>
		<div class="hl-field">
			<label for="email">Email</label>
			<input
				id="email"
				name="email"
				type="email"
				autocomplete="email"
				value={ssr(form?.values?.email ?? '')}
				use:seed={form?.values?.email ?? ''}
				aria-invalid={form?.fields?.email ? 'true' : undefined}
			/>
			{#if form?.fields?.email}<p class="hl-error">{form.fields.email}</p>{/if}
		</div>
		<div class="hl-field">
			<label for="password">Password</label>
			<input
				id="password"
				name="password"
				type="password"
				autocomplete="new-password"
				aria-invalid={form?.fields?.password ? 'true' : undefined}
			/>
			<span class="hl-hint">At least 12 characters.</span>
			{#if form?.fields?.password}<p class="hl-error">{form.fields.password}</p>{/if}
		</div>
		<div class="hl-field">
			<label for="password_confirm">Repeat password</label>
			<input
				id="password_confirm"
				name="password_confirm"
				type="password"
				autocomplete="new-password"
				aria-invalid={form?.fields?.password_confirm ? 'true' : undefined}
			/>
			{#if form?.fields?.password_confirm}<p class="hl-error">
					{form.fields.password_confirm}
				</p>{/if}
		</div>
		<TimezoneField value={form?.values?.timezone ?? ''} error={form?.fields?.timezone} />

		{#if form?.error && !form?.fields}
			<p class="hl-alert hl-alert--error" role="alert">{form.error}</p>
		{/if}
		<button class="hl-button" type="submit" disabled={submit.pending}>
			{submit.pending ? 'Creating…' : 'Create account'}
		</button>
	</form>
	<p class="hl-muted alt">Already registered? <a href="/login">Sign in</a></p>
</div>

<style>
	.narrow {
		max-width: 30rem;
		margin-inline: auto;
	}
	.alt {
		margin-top: 1rem;
	}
</style>
