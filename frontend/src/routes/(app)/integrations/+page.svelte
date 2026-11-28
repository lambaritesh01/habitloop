<script lang="ts">
	import { enhance } from '$app/forms';
	import { invalidate } from '$app/navigation';
	import { page } from '$app/state';
	import { PollUnauthorizedError, Poller } from '$lib/state/poller.svelte';
	import { SubmitState } from '$lib/state/submit.svelte';
	import type { RawEvent } from '$lib/api/types';
	import {
		eventStatusClass,
		eventStatusLabel,
		latestConnection,
		simulatorCommand,
		summarizeEvents
	} from '$lib/integrations/view';
	import { formatInstant } from '$lib/format/time';
	import { formatQuantity } from '$lib/format/numbers';

	let { data, form } = $props();
	const submit = new SubmitState();

	const partners = $derived(data.partners.ok ? data.partners.value : []);
	const connections = $derived(data.connections.ok ? data.connections.value : []);
	const habits = $derived(data.habits.ok ? data.habits.value : []);
	const events = $derived(data.events.ok ? data.events.value : []);
	const summary = $derived(summarizeEvents(events));
	const habitName = (id: string | null) => habits.find((h) => h.id === id)?.name ?? '';
	const eventsFor = (connectionId: string): RawEvent[] =>
		events.filter((e) => e.connection_id === connectionId);

	// ---- one-time secret: component-local state only, never persisted -------------------------
	const secret = $derived(form && 'connected' in form && form.connected ? form : null);
	let dismissedFor = $state('');
	let copied = $state(false);
	const showSecret = $derived(secret !== null && dismissedFor !== secret.keyId);
	async function copySecret(): Promise<void> {
		if (!secret) return;
		try {
			await navigator.clipboard.writeText(secret.signingSecret);
			copied = true;
		} catch {
			copied = false;
		}
	}

	// ---- bounded refresh of event status -------------------------------------------------------
	let watchUntil = $state(0);
	let refreshing = $state(false);
	let pollError = $state<string | null>(null);
	const justActed = $derived(page.url.searchParams.has('linked') || secret !== null);

	$effect(() => {
		const active = summary.pending > 0 || justActed || watchUntil > Date.now();
		if (!active) return;
		const poller = new Poller<{ sig: string; pending: number }>({
			fetchOnce: async (signal) => {
				const res = await fetch('/integrations/events', {
					signal,
					headers: { accept: 'application/json' },
					credentials: 'same-origin'
				});
				const isJson = res.headers.get('content-type')?.includes('application/json');
				if (res.status === 401 || res.redirected || !isJson) throw new PollUnauthorizedError();
				if (!res.ok) throw new Error(`HTTP ${res.status}`);
				return (await res.json()) as { sig: string; pending: number };
			},
			signature: (v) => v.sig,
			onChange: async () => {
				await invalidate('app:integrations');
			},
			onUnauthorized: () => {
				window.location.assign('/login?reason=expired&next=/integrations');
			},
			fastIntervalMs: 2000,
			slowIntervalMs: 5000,
			fastForMs: 30000
		});
		poller.start();
		poller.kick();
		// Hard bound: stop after one minute (five while events are pending), whatever happens.
		const stopTimer = setTimeout(() => poller.stop(), summary.pending > 0 ? 300_000 : 60_000);
		const sync = setInterval(() => {
			refreshing = poller.refreshing;
			pollError = poller.error;
		}, 500);
		return () => {
			clearTimeout(stopTimer);
			clearInterval(sync);
			poller.stop();
			refreshing = false;
		};
	});

	const watchAfterAction = () => {
		watchUntil = Date.now() + 60_000;
	};
	const enhancer = submit.enhancer(() => watchAfterAction());
</script>

<svelte:head><title>Integrations · HabitLoop</title></svelte:head>

<div class="hl-page-head">
	<div>
		<h1>Integrations</h1>
		<p>Connect a wearable partner and let signed device events complete one of your habits.</p>
	</div>
</div>

{#if form?.fields?.partner_code}
	<p class="hl-alert hl-alert--error" role="alert">{form.fields.partner_code}</p>
{:else if form?.error}
	<p class="hl-alert hl-alert--error" role="alert">{form.error}</p>
{/if}
{#if page.url.searchParams.has('linked')}
	<p class="hl-alert hl-alert--ok" role="status">
		Habit linked. Device events for this connection now complete that habit.
	</p>
{/if}

{#if showSecret && secret}
	<section class="hl-card secret" aria-labelledby="secret-h" role="alert">
		<h2 id="secret-h">Your signing secret (shown once)</h2>
		<p>
			Store it now. HabitLoop cannot show it again; if you lose it, disconnect and connect again. It
			is not saved in your browser.
		</p>
		<dl class="facts">
			<dt>Key id (connection id)</dt>
			<dd class="hl-mono" data-testid="key-id">{secret.keyId}</dd>
			<dt>Signing secret</dt>
			<dd class="hl-mono" data-testid="signing-secret">{secret.signingSecret}</dd>
		</dl>
		<div class="hl-row">
			<button
				class="hl-button hl-button--ghost hl-button--small"
				type="button"
				onclick={copySecret}
			>
				Copy secret
			</button>
			<button
				class="hl-button hl-button--small"
				type="button"
				onclick={() => (dismissedFor = secret.keyId)}
			>
				I have stored it
			</button>
			<span class="hl-small" role="status">{copied ? 'Copied to clipboard.' : ''}</span>
		</div>
	</section>
{/if}

{#if !data.partners.ok}
	<p class="hl-alert hl-alert--error" role="alert">
		Partners could not be loaded. {data.partners.error.message}
	</p>
{:else if partners.length === 0}
	<p class="hl-empty">No partners are available.</p>
{/if}

<div class="hl-grid hl-grid--wide">
	{#each partners as p (p.code)}
		{@const conn = latestConnection(connections, p.code)}
		{@const status = conn ? conn.status : 'NONE'}
		{@const evs = conn ? eventsFor(conn.id) : []}
		{@const evSum = summarizeEvents(evs)}
		<hl-partner-tile
			partner-name={p.display_name}
			description={p.description}
			{status}
			habit-name={conn ? habitName(conn.habit_id) : ''}
			connected-at={conn ? formatInstant(conn.created_at) : ''}
			last-event-status={evSum.lastStatus}
			event-count={evSum.total}
			pending-events={evSum.pending}
		>
			<!-- Semantic fallback (no JavaScript / before the element is defined). -->
			<h3>{p.display_name}</h3>
			<p>{p.description}</p>
			<p>
				Status: {status === 'ACTIVE'
					? 'Connected'
					: status === 'REVOKED'
						? 'Disconnected'
						: 'Not connected'}
			</p>
			{#if conn && conn.status === 'ACTIVE'}
				<dl>
					<dt>Habit</dt>
					<dd>{conn.habit_id ? habitName(conn.habit_id) || 'Linked' : 'None yet'}</dd>
					<dt>Events</dt>
					<dd>{evSum.total} ({evSum.pending} pending)</dd>
				</dl>
			{/if}

			<div slot="actions" class="actions">
				{#if !conn || conn.status !== 'ACTIVE'}
					<form method="POST" action="?/connect" use:enhance={enhancer}>
						<input type="hidden" name="partner_code" value={p.code} />
						<button class="hl-button" type="submit" disabled={submit.pending}>
							{submit.pending ? 'Connecting…' : conn ? 'Connect again' : 'Connect'}
						</button>
					</form>
				{:else}
					<form method="POST" action="?/link" use:enhance={enhancer} novalidate>
						<input type="hidden" name="connection_id" value={conn.id} />
						<div class="hl-field">
							<label for="habit-{conn.id}">Habit completed by device events</label>
							<select id="habit-{conn.id}" name="habit_id" required>
								<option value="">Choose a habit…</option>
								{#each habits as h (h.id)}
									<option value={h.id} selected={h.id === conn.habit_id}>{h.name}</option>
								{/each}
							</select>
							{#if form?.fields?.habit_id}<p class="hl-error">{form.fields.habit_id}</p>{/if}
							{#if habits.length === 0}
								<span class="hl-hint"><a href="/activities">Create a habit</a> first.</span>
							{/if}
						</div>
						<button class="hl-button hl-button--small" type="submit" disabled={submit.pending}>
							{conn.habit_id ? 'Change linked habit' : 'Link habit'}
						</button>
					</form>
					<form method="POST" action="?/disconnect" use:enhance={enhancer}>
						<input type="hidden" name="connection_id" value={conn.id} />
						<button
							class="hl-button hl-button--danger hl-button--small"
							type="submit"
							disabled={submit.pending}
						>
							Disconnect
						</button>
					</form>
				{/if}
			</div>
			<div slot="details">
				<p class="hl-small">
					A simulated wearable sends HMAC-signed events to the Integration Service. An accepted
					event is processed asynchronously and completes the linked habit's occurrence for the day.
				</p>
			</div>
		</hl-partner-tile>
	{/each}
</div>

{#each connections.filter((c) => c.status === 'ACTIVE') as conn (conn.id)}
	<section class="hl-card sim" aria-labelledby="sim-h-{conn.id}">
		<h2 id="sim-h-{conn.id}">Run the simulator</h2>
		<p>
			No wearable account is needed. The simulator is a command-line tool that sends a real signed
			event to the Integration Service's ingestion API (port 8004). There is no button in this app
			that writes device events: events can only arrive through that authenticated endpoint.
		</p>
		<ol>
			<li>
				Set the key id and the secret you were shown at connect time (never paste the secret into
				this site):
				<pre class="hl-mono">$env:HL_SIM_KEY_ID = '{conn.id}'
$env:HL_SIM_SECRET = '&lt;the signing secret shown once&gt;'</pre>
			</li>
			<li>
				Send an event that meets the target:
				<pre class="hl-mono">{simulatorCommand(
						conn.habit_unit ?? 'times',
						conn.habit_target ?? 1
					)}</pre>
				{#if conn.habit_id}
					<span class="hl-small hl-muted">
						Linked habit target: {formatQuantity(conn.habit_target)}
						{conn.habit_unit ?? ''}.
					</span>
				{:else}
					<span class="hl-small hl-muted">
						Link a habit first, otherwise the event completes nothing.
					</span>
				{/if}
			</li>
			<li>Watch the status below change from received to processed, then check your dashboard.</li>
		</ol>
	</section>
{/each}

<section class="hl-stack events" aria-labelledby="ev-h">
	<div class="hl-row hl-row--between">
		<h2 id="ev-h">Device event processing</h2>
		<span class="hl-small hl-muted" role="status" aria-live="polite">
			{#if refreshing}Checking for updates…{:else if summary.pending > 0}{summary.pending} event(s) processing{:else}Up
				to date{/if}
			{#if pollError}· {pollError}{/if}
		</span>
	</div>
	{#if !data.events.ok}
		<p class="hl-alert hl-alert--error" role="alert">{data.events.error.message}</p>
	{:else if events.length === 0}
		<p class="hl-empty">No events yet. Run the simulator above to send one.</p>
	{:else}
		<div class="hl-card hl-table-wrap">
			<table class="hl-table">
				<thead>
					<tr>
						<th>Event</th><th>Status</th><th>Outcome</th><th>Attempts</th><th>Received</th><th>
							Processed
						</th>
					</tr>
				</thead>
				<tbody>
					{#each events as e (e.id)}
						<tr>
							<td class="hl-mono">{e.external_event_id}</td>
							<td>
								<span class="hl-badge hl-badge--{eventStatusClass(e.status)}">
									{eventStatusLabel(e.status)}
								</span>
							</td>
							<td>{e.outcome_code ?? '–'}{e.activity_status ? ` (${e.activity_status})` : ''}</td>
							<td>{e.attempts}</td>
							<td>{formatInstant(e.ingested_at)}</td>
							<td>{formatInstant(e.processed_at)}</td>
						</tr>
					{/each}
				</tbody>
			</table>
		</div>
	{/if}
</section>

<style>
	.secret {
		border-color: var(--hl-warn);
		margin-bottom: 1rem;
	}
	.facts {
		display: grid;
		grid-template-columns: auto 1fr;
		gap: 0.3rem 1rem;
	}
	.facts dd {
		margin: 0;
	}
	.sim,
	.events {
		margin-top: 1.5rem;
	}
	pre {
		background: var(--hl-surface-2);
		padding: 0.6rem;
		border-radius: var(--hl-radius-sm);
		overflow-x: auto;
		margin: 0.4rem 0;
	}
	.actions {
		display: grid;
		gap: 0.5rem;
	}
</style>
