<script lang="ts">
	import { seed, ssr } from '$lib/hydration';
	import TimezoneField from './TimezoneField.svelte';
	import { WEEKDAYS_LONG } from '$lib/format/time';

	interface Schedule {
		frequency: 'DAILY' | 'WEEKLY_DAYS';
		weekdays: number[];
		window_start: string;
		window_end: string;
		timezone: string;
	}
	interface Props {
		value?: Partial<Schedule>;
		errors?: Record<string, string>;
		idPrefix?: string;
		/** Values echoed back by a failed submission take precedence over `value`. */
		echo?: Record<string, string> | null;
		/** Selected weekdays echoed back after a failed submission. */
		echoWeekdays?: number[] | null;
	}
	let {
		value = {},
		errors = {},
		idPrefix = 's',
		echo = null,
		echoWeekdays = null
	}: Props = $props();

	const initialDays = $derived(
		echoWeekdays ??
			(value.frequency === 'DAILY' ? [1, 2, 3, 4, 5, 6, 7] : (value.weekdays ?? [1, 2, 3, 4, 5]))
	);
	let chosenFrequency = $state<'DAILY' | 'WEEKLY_DAYS' | null>(null);
	const frequency = $derived(
		chosenFrequency ??
			(echo?.frequency as 'DAILY' | 'WEEKLY_DAYS' | undefined) ??
			value.frequency ??
			'DAILY'
	);
	const clock = (t: string | undefined, fallback: string) => (t ?? fallback).slice(0, 5);
</script>

<fieldset class="hl-fieldset">
	<legend>Schedule</legend>
	<div class="hl-checks" role="radiogroup" aria-label="How often">
		<label>
			<input
				type="radio"
				name="frequency"
				value="DAILY"
				checked={frequency === 'DAILY'}
				onchange={() => (chosenFrequency = 'DAILY')}
			/>
			Every day
		</label>
		<label>
			<input
				type="radio"
				name="frequency"
				value="WEEKLY_DAYS"
				checked={frequency === 'WEEKLY_DAYS'}
				onchange={() => (chosenFrequency = 'WEEKLY_DAYS')}
			/>
			Only on selected days
		</label>
	</div>

	<fieldset class="hl-fieldset days" class:dim={frequency === 'DAILY'}>
		<legend>Days (used when “Only on selected days” is chosen)</legend>
		<div class="hl-checks">
			{#each WEEKDAYS_LONG as day, i (day)}
				<label>
					<input
						type="checkbox"
						name="weekdays"
						value={i + 1}
						checked={initialDays.includes(i + 1)}
					/>
					{day.slice(0, 3)}
				</label>
			{/each}
		</div>
		{#if errors.weekdays}<p class="hl-error">{errors.weekdays}</p>{/if}
		<p class="hl-hint hl-small">Selecting all seven days is the same as every day.</p>
	</fieldset>

	<div class="hl-form-grid">
		<div class="hl-field">
			<label for="{idPrefix}-ws">Window starts</label>
			<input
				id="{idPrefix}-ws"
				name="window_start"
				type="time"
				value={ssr(echo?.window_start ?? clock(value.window_start, '00:00'))}
				use:seed={echo?.window_start ?? clock(value.window_start, '00:00')}
				aria-invalid={errors.window_start ? 'true' : undefined}
			/>
			{#if errors.window_start}<p class="hl-error">{errors.window_start}</p>{/if}
		</div>
		<div class="hl-field">
			<label for="{idPrefix}-we">Window ends</label>
			<input
				id="{idPrefix}-we"
				name="window_end"
				type="time"
				value={ssr(echo?.window_end ?? clock(value.window_end, '23:59'))}
				use:seed={echo?.window_end ?? clock(value.window_end, '23:59')}
				aria-invalid={errors.window_end ? 'true' : undefined}
			/>
			<span class="hl-hint">Same day, after the start time.</span>
			{#if errors.window_end}<p class="hl-error">{errors.window_end}</p>{/if}
		</div>
	</div>
	<TimezoneField
		id="{idPrefix}-tz"
		value={echo?.timezone ?? value.timezone ?? ''}
		error={errors.timezone}
		hint="The habit’s calendar days follow this zone."
	/>
</fieldset>

<style>
	.days {
		margin-top: 0.5rem;
	}
	/* De-emphasised (not applicable while "Every day" is chosen) without opacity, which fails WCAG contrast. */
	.days.dim :is(legend, label, .hl-hint) {
		color: var(--hl-muted);
	}
</style>
