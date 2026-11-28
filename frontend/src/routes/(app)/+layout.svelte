<script lang="ts">
	import { enhance } from '$app/forms';
	import { page } from '$app/state';
	import { onMount } from 'svelte';
	import { ui } from '$lib/state/ui.svelte';

	let { data, children } = $props();

	// Register the Lit custom elements in the browser only (SSR renders semantic fallbacks).
	onMount(() => {
		void import('$lib/components/register');
	});

	const links = [
		{ href: '/dashboard', label: 'Dashboard', icon: '◧' },
		{ href: '/activities', label: 'Activities', icon: '✓' },
		{ href: '/challenges', label: 'Challenges', icon: '⚑' },
		{ href: '/integrations', label: 'Integrations', icon: '⌚' },
		{ href: '/analytics', label: 'Analytics', icon: '▤' },
		{ href: '/recommendations', label: 'Recommendations', icon: '✦' },
		{ href: '/profile', label: 'Profile', icon: '☺' }
	];
	const isCurrent = (href: string) =>
		page.url.pathname === href || page.url.pathname.startsWith(`${href}/`);

	// Close the mobile menu after navigating (rune effect on the current path).
	$effect(() => {
		void page.url.pathname;
		ui.menuOpen = false;
	});
</script>

<div class="shell">
	<header class="bar">
		<a class="brand" href="/dashboard"><span aria-hidden="true">◎</span> HabitLoop</a>
		<button
			class="hl-button hl-button--ghost hl-button--small menu"
			aria-expanded={ui.menuOpen}
			aria-controls="app-nav"
			onclick={() => ui.toggleMenu()}
		>
			Menu
		</button>
		<span class="who hl-small hl-muted">
			{data.user.displayName}{data.tenantName ? ` · ${data.tenantName}` : ''}
		</span>
	</header>

	<nav id="app-nav" class="side" class:open={ui.menuOpen} aria-label="Primary">
		<ul>
			{#each links as l (l.href)}
				<li>
					<a href={l.href} aria-current={isCurrent(l.href) ? 'page' : undefined}>
						<span aria-hidden="true" class="ico">{l.icon}</span>
						{l.label}
						{#if l.href === '/challenges' && data.pendingInvitations > 0}
							<span class="hl-badge hl-badge--warn" title="Pending invitations">
								{data.pendingInvitations}<span class="hl-visually-hidden">
									pending invitations
								</span>
							</span>
						{/if}
					</a>
				</li>
			{/each}
		</ul>
		<div class="foot">
			<button class="hl-button hl-button--ghost hl-button--small" onclick={() => ui.cycleTheme()}>
				{ui.themeLabel}
			</button>
			<form method="POST" action="/logout" use:enhance>
				<button class="hl-button hl-button--ghost hl-button--small" type="submit">Sign out</button>
			</form>
		</div>
	</nav>

	<main id="main" class="content">
		{@render children()}
	</main>
</div>

<style>
	.shell {
		display: grid;
		grid-template-columns: 15rem minmax(0, 1fr);
		grid-template-areas:
			'bar bar'
			'side content';
		min-height: 100vh;
	}
	.bar {
		grid-area: bar;
		display: flex;
		align-items: center;
		gap: 1rem;
		padding: 0.7rem 1.25rem;
		background: var(--hl-surface);
		border-bottom: 1px solid var(--hl-border);
	}
	.brand {
		font-weight: 800;
		font-size: 1.2rem;
		text-decoration: none;
		color: var(--hl-brand);
	}
	.who {
		margin-inline-start: auto;
	}
	.menu {
		display: none;
	}
	.side {
		grid-area: side;
		padding: 1rem 0.75rem;
		border-inline-end: 1px solid var(--hl-border);
		background: var(--hl-surface);
		display: flex;
		flex-direction: column;
		gap: 1rem;
	}
	.side ul {
		list-style: none;
		margin: 0;
		padding: 0;
		display: grid;
		gap: 0.15rem;
	}
	.side a {
		display: flex;
		align-items: center;
		gap: 0.6rem;
		padding: 0.55rem 0.75rem;
		border-radius: var(--hl-radius-sm);
		text-decoration: none;
		color: var(--hl-text);
	}
	.side a:hover {
		background: var(--hl-surface-2);
	}
	.side a[aria-current='page'] {
		background: var(--hl-brand-soft);
		color: var(--hl-brand-strong);
		font-weight: 700;
	}
	.ico {
		width: 1.2rem;
		text-align: center;
	}
	.foot {
		margin-top: auto;
		display: flex;
		gap: 0.5rem;
		flex-wrap: wrap;
	}
	.content {
		grid-area: content;
		padding: 1.5rem clamp(1rem, 3vw, 2.25rem) 3rem;
		min-width: 0;
		max-width: 76rem;
	}
	@media (max-width: 860px) {
		.shell {
			grid-template-columns: minmax(0, 1fr);
			grid-template-areas:
				'bar'
				'side'
				'content';
		}
		.menu {
			display: inline-flex;
			margin-inline-start: auto;
		}
		.who {
			display: none;
		}
		.side {
			display: none;
			border-inline-end: 0;
			border-bottom: 1px solid var(--hl-border);
		}
		.side.open {
			display: flex;
		}
	}
</style>
