import { describe, expect, it } from 'vitest';
import type { Challenge } from '$lib/api/types';
import { ChallengeFilters } from './challenge-filters.svelte';

const make = (over: Partial<Challenge>): Challenge => ({
	id: 'i',
	name: 'Morning run',
	description: null,
	visibility: 'PUBLIC',
	community_id: null,
	starts_on: '2026-12-01',
	ends_on: '2026-12-31',
	target_type: 'DAYS',
	target_value: 10,
	status: 'ACTIVE',
	phase: 'RUNNING',
	participant_count: 1,
	can_manage: false,
	my_participation_status: null,
	my_invitation_id: null,
	...over
});

describe('ChallengeFilters (runes)', () => {
	it('derives visible items and a summary from search and phase', () => {
		const f = new ChallengeFilters();
		f.items = [
			make({ id: '1', name: 'Morning run' }),
			make({ id: '2', name: 'Read daily', phase: 'UPCOMING', description: 'books' }),
			make({ id: '3', name: 'Cold plunge', phase: 'ENDED' })
		];
		expect(f.visible).toHaveLength(3);
		expect(f.active).toBe(false);
		expect(f.summary).toBe('3 challenges');

		f.search = 'BOOKS';
		expect(f.visible.map((c) => c.id)).toEqual(['2']);
		expect(f.active).toBe(true);
		expect(f.summary).toBe('1 of 3 challenges match');

		f.search = '';
		f.phase = 'ENDED';
		expect(f.visible.map((c) => c.id)).toEqual(['3']);
	});

	it('reset restores the unfiltered list', () => {
		const f = new ChallengeFilters();
		f.items = [make({ id: '1' })];
		f.search = 'zzz';
		f.phase = 'ENDED';
		expect(f.visible).toHaveLength(0);
		f.reset();
		expect(f.visible).toHaveLength(1);
		expect(f.summary).toBe('1 challenge');
	});
});
