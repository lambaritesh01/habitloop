import { describe, expect, it } from 'vitest';
import type { Challenge } from '$lib/api/types';
import {
	canJoin,
	joinBlockedReason,
	ledgerReasonLabel,
	parseScope,
	participationLabel,
	phaseLabel
} from './view';

const c = (over: Partial<Challenge> = {}): Challenge => ({
	id: 'i',
	name: 'n',
	description: null,
	visibility: 'PUBLIC',
	community_id: null,
	starts_on: '2026-12-01',
	ends_on: '2026-12-31',
	target_type: 'DAYS',
	target_value: 5,
	status: 'ACTIVE',
	phase: 'RUNNING',
	participant_count: 0,
	can_manage: false,
	my_participation_status: null,
	my_invitation_id: null,
	...over
});

describe('challenge view model', () => {
	it('validates the scope query and defaults to feed', () => {
		expect(parseScope('mine')).toBe('mine');
		expect(parseScope('public')).toBe('public');
		expect(parseScope('../../etc')).toBe('feed');
		expect(parseScope(null)).toBe('feed');
	});

	it('labels phases and participation (COMPLETED is a participation status)', () => {
		expect(phaseLabel('UPCOMING')).toBe('Upcoming');
		expect(participationLabel('COMPLETED')).toBe('Completed');
		expect(participationLabel('LEFT')).toBe('Left');
		expect(participationLabel(null)).toBe('Not joined');
	});

	it('explains ledger reasons', () => {
		expect(ledgerReasonLabel('BEFORE_JOIN')).toMatch(/before you joined/i);
		expect(ledgerReasonLabel('COUNTED')).toMatch(/counted/i);
	});

	it('allows joining only active, not-ended, never-joined challenges', () => {
		expect(canJoin(c())).toBe(true);
		expect(canJoin(c({ phase: 'ENDED' }))).toBe(false);
		expect(canJoin(c({ status: 'CANCELLED', phase: 'CANCELLED' }))).toBe(false);
		expect(canJoin(c({ my_participation_status: 'LEFT' }))).toBe(false);
		expect(joinBlockedReason(c({ my_participation_status: 'LEFT' }))).toMatch(/rejoin/i);
		expect(joinBlockedReason(c())).toBeNull();
	});
});
