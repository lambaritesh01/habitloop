<script lang="ts">
	import { onMount } from 'svelte';

	interface Props {
		name?: string;
		id?: string;
		value?: string;
		error?: string;
		label?: string;
		hint?: string;
	}
	let {
		name = 'timezone',
		id = 'timezone',
		value = '',
		error,
		label = 'Time zone',
		hint = 'An IANA zone such as Europe/Berlin. Your habits run on this zone’s calendar.'
	}: Props = $props();

	// What the person typed (null = not touched yet) and the browser's own zone as a suggestion.
	let typed = $state<string | null>(null);
	let detected = $state('');
	let zones = $state<string[]>([]);
	const current = $derived(typed ?? (value || detected));

	// Browser-only enhancement: suggest the viewer's own zone and offer the full list. The field is
	// a plain text input first, so it works (and validates server-side) without JavaScript.
	onMount(() => {
		try {
			detected = Intl.DateTimeFormat().resolvedOptions().timeZone ?? '';
		} catch {
			/* leave empty: the user types a zone */
		}
		try {
			zones =
				(Intl as unknown as { supportedValuesOf?: (k: string) => string[] }).supportedValuesOf?.(
					'timeZone'
				) ?? [];
		} catch {
			zones = [];
		}
	});
</script>

<div class="hl-field">
	<label for={id}>{label}</label>
	<input
		{id}
		{name}
		value={current}
		oninput={(e) => (typed = e.currentTarget.value)}
		list="{id}-list"
		autocomplete="off"
		spellcheck="false"
		required
		aria-invalid={error ? 'true' : undefined}
		aria-describedby="{id}-hint{error ? ` ${id}-err` : ''}"
	/>
	{#if zones.length}
		<datalist id="{id}-list">
			{#each zones as z (z)}<option value={z}></option>{/each}
		</datalist>
	{/if}
	<span id="{id}-hint" class="hl-hint">{hint}</span>
	{#if error}<p id="{id}-err" class="hl-error">{error}</p>{/if}
</div>
