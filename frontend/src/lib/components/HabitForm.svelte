<script lang="ts">
	import { seed, ssr } from '$lib/hydration';
	import { enhance } from '$app/forms';
	import ScheduleFields from './ScheduleFields.svelte';
	import { SubmitState } from '$lib/state/submit.svelte';

	interface FormData {
		error?: string;
		fields?: Record<string, string>;
		values?: Record<string, string>;
	}
	interface Props {
		action: string;
		form?: FormData | null;
		timezone: string;
		submitLabel?: string;
		pendingLabel?: string;
		idPrefix?: string;
	}
	let {
		action,
		form = null,
		timezone,
		submitLabel = 'Create activity',
		pendingLabel = 'Creating…',
		idPrefix = 'h'
	}: Props = $props();
	const submit = new SubmitState();
	const f = $derived(form?.fields ?? {});
</script>

<form method="POST" {action} use:enhance={submit.enhancer()} novalidate>
	<div class="hl-form-grid">
		<div class="hl-field">
			<label for="{idPrefix}-name">Name</label>
			<input
				id="{idPrefix}-name"
				name="name"
				maxlength="80"
				required
				value={ssr(form?.values?.name ?? '')}
				use:seed={form?.values?.name ?? ''}
				placeholder="e.g. Morning run"
				aria-invalid={f.name ? 'true' : undefined}
			/>
			{#if f.name}<p class="hl-error">{f.name}</p>{/if}
		</div>
		<div class="hl-field">
			<label for="{idPrefix}-unit">Unit</label>
			<input
				id="{idPrefix}-unit"
				name="unit"
				maxlength="20"
				value={ssr(form?.values?.unit ?? 'times')}
				use:seed={form?.values?.unit ?? 'times'}
				aria-invalid={f.unit ? 'true' : undefined}
			/>
			<span class="hl-hint">minutes, pages, glasses, times…</span>
			{#if f.unit}<p class="hl-error">{f.unit}</p>{/if}
		</div>
		<div class="hl-field">
			<label for="{idPrefix}-target">Daily target</label>
			<input
				id="{idPrefix}-target"
				name="target_value"
				inputmode="decimal"
				value={ssr(form?.values?.target_value ?? '1')}
				use:seed={form?.values?.target_value ?? '1'}
				aria-invalid={f.target_value ? 'true' : undefined}
			/>
			<span class="hl-hint">Fixed after creation. 1 means a simple done / not done.</span>
			{#if f.target_value}<p class="hl-error">{f.target_value}</p>{/if}
		</div>
	</div>
	<div class="hl-field">
		<label for="{idPrefix}-desc">Description (optional)</label>
		<textarea
			id="{idPrefix}-desc"
			name="description"
			maxlength="500"
			aria-invalid={f.description ? 'true' : undefined}>{form?.values?.description ?? ''}</textarea
		>
		{#if f.description}<p class="hl-error">{f.description}</p>{/if}
	</div>
	<ScheduleFields
		idPrefix="{idPrefix}-s"
		value={{ timezone }}
		errors={f}
		echo={form?.values ?? null}
	/>
	{#if form?.error && !form?.fields}
		<p class="hl-alert hl-alert--error" role="alert">{form.error}</p>
	{/if}
	<button class="hl-button" type="submit" disabled={submit.pending}>
		{submit.pending ? pendingLabel : submitLabel}
	</button>
</form>
