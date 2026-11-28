<svelte:head>
	<title>HabitLoop</title>
	<meta
		name="description"
		content="HabitLoop: build habits, join challenges, connect your devices and get explainable schedule suggestions."
	/>
</svelte:head>

<!--
	Public, prerendered page: contains no personalised or authenticated data. Everything behind
	"Sign in" is served dynamically with Cache-Control: no-store.
-->
<section class="hero">
	<h1>Build habits. Join challenges. Close the loop.</h1>
	<p class="lead">
		Track daily and weekly habits in your own time zone, take on public or private challenges with
		your community, and connect a wearable. HabitLoop learns from your real history and suggests
		better times and frequencies — with the evidence behind every suggestion.
	</p>
	<p class="hl-row">
		<a class="hl-button" href="/register">Create your account</a>
		<a class="hl-button hl-button--ghost" href="/login">Sign in</a>
	</p>
</section>

<section aria-labelledby="features-h" class="hl-stack">
	<h2 id="features-h">What you can do</h2>
	<div class="hl-grid">
		<article class="hl-card">
			<h3>Track habits</h3>
			<p>
				Daily or chosen weekdays, a same-day time window and an IANA time zone. Schedule changes
				take effect at the next local midnight and never rewrite your history.
			</p>
		</article>
		<article class="hl-card">
			<h3>Join challenges</h3>
			<p>
				Compete on a public leaderboard using an alias, or keep it private with invitations. Only
				rank and progress are ever shown to others.
			</p>
		</article>
		<article class="hl-card">
			<h3>Connect a wearable</h3>
			<p>
				Link the simulated HabitLoop Connect partner to one of your habits and watch signed device
				events complete it.
			</p>
		</article>
		<article class="hl-card">
			<h3>Understand your consistency</h3>
			<p>
				Completion rates, weighted consistency, streaks and eight-week trends, plus tenant cohort
				insights that appear only when at least three people contribute.
			</p>
		</article>
		<article class="hl-card">
			<h3>Get explainable suggestions</h3>
			<p>
				Timing and frequency recommendations come with the real completion counts behind them. You
				decide whether to accept.
			</p>
		</article>
	</div>
</section>

<style>
	.hero {
		padding-block: 1.5rem 2.5rem;
	}
	.lead {
		max-width: 46rem;
		color: var(--hl-muted);
		font-size: 1.1rem;
	}
</style>
