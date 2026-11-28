<script lang="ts">
	import HabitForm from '$lib/components/HabitForm.svelte';

	let { data, form } = $props();
</script>

<svelte:head><title>New activity · HabitLoop</title></svelte:head>

<div class="hl-page-head">
	<div>
		<h1>New activity</h1>
		<p>Define what you want to do and when. You can change the schedule later.</p>
	</div>
	<a class="hl-button hl-button--ghost" href="/activities">Cancel</a>
</div>

<div class="hl-card form">
	<HabitForm action="?/create" {form} timezone={data.timezone} />
</div>

<style>
	.form {
		max-width: 44rem;
	}
</style>
