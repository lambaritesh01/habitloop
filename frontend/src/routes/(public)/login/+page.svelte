<script lang="ts">
	import { seed, ssr } from '$lib/hydration';
	import { enhance } from '$app/forms';
	import { SubmitState } from '$lib/state/submit.svelte';

	let { data, form } = $props();
	const submit = new SubmitState();
</script>

<svelte:head><title>Sign in · HabitLoop</title></svelte:head>

<div class="narrow hl-card">
	<h1>Sign in</h1>
	{#if data.notice}
		<p class="hl-alert hl-alert--info" role="status">{data.notice}</p>
	{/if}

	<form method="POST" use:enhance={submit.enhancer()} novalidate>
		<input type="hidden" name="next" value={form?.values?.next ?? data.next} />
		<div class="hl-field">
			<label for="email">Email</label>
			<input
				id="email"
				name="email"
				type="email"
				autocomplete="username"
				required
				value={ssr(form?.values?.email ?? '')}
				use:seed={form?.values?.email ?? ''}
				aria-invalid={form?.fields?.email ? 'true' : undefined}
				aria-describedby={form?.fields?.email ? 'email-err' : undefined}
			/>
			{#if form?.fields?.email}<p id="email-err" class="hl-error">{form.fields.email}</p>{/if}
		</div>
		<div class="hl-field">
			<label for="password">Password</label>
			<input
				id="password"
				name="password"
				type="password"
				autocomplete="current-password"
				required
				aria-invalid={form?.fields?.password ? 'true' : undefined}
				aria-describedby={form?.fields?.password ? 'pw-err' : undefined}
			/>
			{#if form?.fields?.password}<p id="pw-err" class="hl-error">{form.fields.password}</p>{/if}
		</div>
		{#if form?.error && !form?.fields}
			<p class="hl-alert hl-alert--error" role="alert">{form.error}</p>
		{/if}
		<button class="hl-button" type="submit" disabled={submit.pending}>
			{submit.pending ? 'Signing in…' : 'Sign in'}
		</button>
	</form>
	<p class="hl-muted alt">New to HabitLoop? <a href="/register">Create an account</a></p>
</div>

<style>
	.narrow {
		max-width: 26rem;
		margin-inline: auto;
	}
	.alt {
		margin-top: 1rem;
	}
</style>
