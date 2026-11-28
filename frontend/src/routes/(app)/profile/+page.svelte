<script lang="ts">
	import { enhance } from '$app/forms';
	import { formatInstant } from '$lib/format/time';
	import { SubmitState } from '$lib/state/submit.svelte';

	let { data, form } = $props();
	const submit = new SubmitState();
	// The one-time invitation token lives only in this component's state; dismiss clears it.
	let dismissed = $state(false);
	const invite = $derived(form && 'invited' in form && form.invited && !dismissed ? form : null);
	$effect(() => {
		if (form && 'invited' in form) dismissed = false;
	});
</script>

<svelte:head><title>Profile · HabitLoop</title></svelte:head>

<div class="hl-page-head">
	<div>
		<h1>Profile</h1>
		<p>Your account and organisation.</p>
	</div>
</div>

<div class="hl-grid hl-grid--wide">
	<section class="hl-card" aria-labelledby="me-h">
		<h2 id="me-h">You</h2>
		<dl class="kv">
			<dt>Name</dt>
			<dd>{data.user.displayName}</dd>
			<dt>Email</dt>
			<dd>{data.user.email || '–'}</dd>
			<dt>Role</dt>
			<dd>{data.user.role === 'TENANT_ADMIN' ? 'Administrator' : 'Member'}</dd>
			<dt>Time zone</dt>
			<dd>{data.user.timezone}</dd>
		</dl>
	</section>
	<section class="hl-card" aria-labelledby="org-h">
		<h2 id="org-h">Organisation</h2>
		{#if data.tenant}
			<dl class="kv">
				<dt>Name</dt>
				<dd>{data.tenant.name}</dd>
				<dt>Members</dt>
				<dd>{data.tenant.member_count}</dd>
				<dt>Created</dt>
				<dd>{formatInstant(data.tenant.created_at)}</dd>
			</dl>
		{:else}
			<p class="hl-muted">Organisation details are unavailable right now.</p>
		{/if}
		<p class="hl-small hl-muted">
			Cohort insights and tenant-wide analytics only ever use aggregated data from your own
			organisation.
		</p>
	</section>
</div>

{#if data.isAdmin}
	<section class="hl-stack section" aria-labelledby="inv-h">
		<h2 id="inv-h">Invite people</h2>
		<div class="hl-card">
			<p>
				An invitation is single-use and valid for 7 days. Share it with the person yourself — it is
				not sent by email.
			</p>
			<form method="POST" action="?/invite" use:enhance={submit.enhancer()}>
				<button class="hl-button" type="submit" disabled={submit.pending}>
					{submit.pending ? 'Creating…' : 'Create invitation'}
				</button>
			</form>
			{#if form?.error && !('invited' in form)}
				<p class="hl-alert hl-alert--error" role="alert">{form.error}</p>
			{/if}
			{#if invite}
				<div class="hl-alert hl-alert--ok" role="status" data-testid="invite-secret">
					<p><strong>Copy this invitation now.</strong> It is shown only once.</p>
					<p>Share link: <code class="hl-mono">{invite.sharePath}</code></p>
					<p>Token: <code class="hl-mono">{invite.token}</code></p>
					<p class="hl-small">Expires {formatInstant(invite.expiresAt)}</p>
					<button
						class="hl-button hl-button--small"
						type="button"
						onclick={() => (dismissed = true)}
					>
						I have copied it
					</button>
				</div>
			{/if}
		</div>

		<h3>Invitations</h3>
		{#if data.invitesError}
			<p class="hl-alert hl-alert--warn">Invitations are unavailable ({data.invitesError}).</p>
		{:else if data.invites.length === 0}
			<div class="hl-empty">No invitations yet.</div>
		{:else}
			<div class="hl-card hl-table-wrap">
				<table class="hl-table">
					<thead>
						<tr>
							<th scope="col">Created</th><th scope="col">Expires</th><th scope="col">Status</th>
						</tr>
					</thead>
					<tbody>
						{#each data.invites as i (i.id)}
							<tr>
								<td>{formatInstant(i.created_at)}</td>
								<td>{formatInstant(i.expires_at)}</td>
								<td>
									<span
										class="hl-badge {i.status === 'PENDING'
											? 'hl-badge--info'
											: i.status === 'REDEEMED'
												? 'hl-badge--ok'
												: ''}"
									>
										{i.status.toLowerCase()}
									</span>
								</td>
							</tr>
						{/each}
					</tbody>
				</table>
			</div>
		{/if}

		<h3>Members</h3>
		{#if data.membersError}
			<p class="hl-alert hl-alert--warn">Members are unavailable ({data.membersError}).</p>
		{:else}
			<div class="hl-card hl-table-wrap">
				<table class="hl-table">
					<thead>
						<tr>
							<th scope="col">Name</th><th scope="col">Email</th><th scope="col">Role</th><th
								scope="col"
							>
								Status
							</th>
						</tr>
					</thead>
					<tbody>
						{#each data.members as m (m.id)}
							<tr>
								<td>{m.display_name}</td>
								<td>{m.email}</td>
								<td>{m.role === 'TENANT_ADMIN' ? 'Administrator' : 'Member'}</td>
								<td>{m.status.toLowerCase()}</td>
							</tr>
						{/each}
					</tbody>
				</table>
				<p class="hl-small hl-muted">
					Administrators see who belongs to the organisation. They cannot see members’ private
					habits or activity.
				</p>
			</div>
		{/if}
	</section>
{/if}

<section class="hl-stack section" aria-labelledby="sys-h">
	<h2 id="sys-h">Diagnostics</h2>
	<p><a href="/status">Backend service status</a></p>
	<form method="POST" action="/logout">
		<button class="hl-button hl-button--ghost" type="submit">Sign out</button>
	</form>
</section>

<style>
	.section {
		margin-top: 1.75rem;
	}
	.kv {
		display: grid;
		grid-template-columns: auto 1fr;
		gap: 0.3rem 1rem;
		margin: 0;
	}
	.kv dt {
		color: var(--hl-muted);
	}
	.kv dd {
		margin: 0;
	}
</style>
