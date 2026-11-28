import type { Challenge, ChallengePhase } from '$lib/api/types';
import { filterChallenges } from '$lib/challenges/view';

/**
 * Client-side filter state for the challenge feed (Svelte 5 runes). The server decides what the
 * viewer may see (and validates `?scope=`); this only narrows that list. Holds no secrets.
 */
export class ChallengeFilters {
	search = $state('');
	phase = $state<ChallengePhase | 'ALL'>('ALL');
	/** Server data, set by the page whenever the load result changes. */
	items = $state<Challenge[]>([]);

	visible = $derived(filterChallenges(this.items, { search: this.search, phase: this.phase }));
	active = $derived(this.search.trim() !== '' || this.phase !== 'ALL');
	summary = $derived(
		this.active
			? `${this.visible.length} of ${this.items.length} challenges match`
			: `${this.items.length} ${this.items.length === 1 ? 'challenge' : 'challenges'}`
	);

	reset(): void {
		this.search = '';
		this.phase = 'ALL';
	}
}
