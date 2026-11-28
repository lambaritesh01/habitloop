<script lang="ts">
	import { enhance } from '$app/forms';
	import type { Occurrence } from '$lib/api/types';
	import { formatQuantity } from '$lib/format/numbers';
	import { clock, formatDate, formatInstant } from '$lib/format/time';
	import { SubmitState } from '$lib/state/submit.svelte';
	import { listen } from '$lib/components/lit-events';

	interface Props {
		occurrence: Occurrence;
		habitName: string;
		unit: string;
		timezone?: string;
		windowStart?: string;
		windowEnd?: string;
		streak?: number | null;
		/** Per-page-load random idempotency token rendered into the log form. */
		formKey: string;
		/** True when a late log can still reopen this MISSED day (decided by the server). */
		correctable?: boolean;
		/** Path prefix of the page whose actions handle `?/log` and `?/missed`. */
		actionBase?: string;
		/** Called after a form result has been applied (used to start a fast refresh). */
		onsubmitted?: () => void;
	}
	let {
		occurrence,
		habitName,
		unit,
		timezone = '',
		windowStart = '',
		windowEnd = '',
		streak = null,
		formKey,
		correctable = false,
		actionBase = '',
		onsubmitted
	}: Props = $props();

	const logState = new SubmitState();
	const missState = new SubmitState();
	const target = $derived(Number(occurrence.target_value));
	const needsValue = $derived(target > 1);
	let expanded = $state(false);
</script>

<hl-activity-summary
	name={habitName}
	status={occurrence.status}
	progress={occurrence.progress_value}
	target={occurrence.target_value}
	{unit}
	window-start={windowStart}
	window-end={windowEnd}
	local-date={occurrence.local_date}
	correctable={correctable ? 'true' : 'false'}
	streak={streak ?? ''}
	use:listen={{ 'hl-activity-toggle': (e) => (expanded = (e as CustomEvent).detail.expanded) }}
>
	<!-- Semantic fallback: what no-JavaScript visitors (and SSR) see until the component upgrades. -->
	<article class="hl-card fallback" aria-label={habitName}>
		<h3>{habitName}</h3>
		<p>
			<span
				class="hl-badge {occurrence.status === 'DONE'
					? 'hl-badge--ok'
					: occurrence.status === 'MISSED'
						? 'hl-badge--danger'
						: 'hl-badge--info'}"
			>
				{occurrence.status === 'DONE'
					? '✓ Done'
					: occurrence.status === 'MISSED'
						? '✕ Missed'
						: '○ Open'}
			</span>
			{formatDate(occurrence.local_date)}
			{#if windowStart && windowEnd}· window {clock(windowStart)}–{clock(windowEnd)}{/if}
		</p>
		<p>
			Progress: {formatQuantity(occurrence.progress_value)} of {formatQuantity(
				occurrence.target_value
			)}
			{unit}
			{#if streak}· {streak}-day streak{/if}
		</p>
	</article>

	{#if occurrence.status === 'OPEN' || correctable}
		<div slot="actions" class="actions">
			<form
				method="POST"
				action="{actionBase}?/log"
				use:enhance={logState.enhancer(() => onsubmitted?.())}
			>
				<input type="hidden" name="habit_id" value={occurrence.habit_id} />
				<input type="hidden" name="key" value={formKey} />
				<input type="hidden" name="occurrence_id" value={occurrence.id} />
				{#if occurrence.status === 'MISSED'}
					<!-- A late log reopens a missed day within 24 h; the event time stays inside that day. -->
					<input type="hidden" name="logged_at" value={occurrence.window_start_utc} />
				{/if}
				<div class="hl-row">
					{#if needsValue}
						<label class="hl-visually-hidden" for="v-{occurrence.id}">Amount in {unit}</label>
						<input
							id="v-{occurrence.id}"
							class="amount"
							name="value"
							inputmode="decimal"
							placeholder={`${formatQuantity(occurrence.target_value)} ${unit}`}
							required
						/>
					{/if}
					<button class="hl-button hl-button--small" type="submit" disabled={logState.pending}>
						{logState.pending
							? 'Saving…'
							: occurrence.status === 'MISSED'
								? 'Log late'
								: needsValue
									? 'Log progress'
									: 'Mark done'}
					</button>
				</div>
			</form>
			{#if occurrence.status === 'OPEN'}
				<form
					method="POST"
					action="{actionBase}?/missed"
					use:enhance={missState.enhancer(() => onsubmitted?.())}
				>
					<input type="hidden" name="occurrence_id" value={occurrence.id} />
					<input type="hidden" name="habit_id" value={occurrence.habit_id} />
					<button
						class="hl-button hl-button--ghost hl-button--small"
						type="submit"
						disabled={missState.pending}
					>
						{missState.pending ? 'Saving…' : 'Mark missed'}
					</button>
				</form>
			{/if}
		</div>
	{/if}

	<div slot="details">
		<dl class="hl-small">
			<dt>Day</dt>
			<dd>{formatDate(occurrence.local_date)}{timezone ? ` (${timezone})` : ''}</dd>
			<dt>Window</dt>
			<dd>
				{formatInstant(occurrence.window_start_utc)} → {formatInstant(occurrence.window_end_utc)}
			</dd>
			<dt>Closes</dt>
			<dd>{formatInstant(occurrence.closes_at)}</dd>
			<dt>Late log until</dt>
			<dd>{formatInstant(occurrence.late_deadline)}</dd>
			{#if occurrence.completed_at}<dt>Completed</dt>
				<dd>{formatInstant(occurrence.completed_at)}</dd>{/if}
		</dl>
		<p class="hl-small hl-muted" hidden={!expanded}>
			A missed day can be corrected by a log made within 24 hours after the day ends.
		</p>
	</div>
</hl-activity-summary>

<style>
	.actions {
		display: flex;
		gap: 0.5rem;
		flex-wrap: wrap;
		align-items: center;
	}
	.actions form {
		margin: 0;
	}
	.amount {
		width: 7.5rem;
		font: inherit;
		padding: 0.35rem 0.5rem;
		border-radius: var(--hl-radius-sm);
		border: 1px solid var(--hl-border);
		background: var(--hl-surface);
		color: var(--hl-text);
	}
	.fallback h3 {
		margin-bottom: 0.25rem;
	}
	dl {
		display: grid;
		grid-template-columns: auto 1fr;
		gap: 0.15rem 0.7rem;
		margin: 0;
	}
	dd {
		margin: 0;
	}
	dt {
		color: var(--hl-muted);
	}
</style>
