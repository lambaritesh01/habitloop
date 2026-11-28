import type { Challenge, ChallengePhase, LedgerEntry } from '$lib/api/types';

export const SCOPES = ['feed', 'mine', 'public'] as const;
export type Scope = (typeof SCOPES)[number];

/** Server-side validation of the `?scope=` query parameter; unknown values fall back to `feed`. */
export function parseScope(raw: string | null | undefined): Scope {
	return (SCOPES as readonly string[]).includes(raw ?? '') ? (raw as Scope) : 'feed';
}

export const SCOPE_LABELS: Record<Scope, string> = {
	feed: 'All I can see',
	mine: 'My challenges',
	public: 'Public discovery'
};

export function phaseLabel(p: ChallengePhase): string {
	return { UPCOMING: 'Upcoming', RUNNING: 'Running', ENDED: 'Ended', CANCELLED: 'Cancelled' }[p];
}

/** COMPLETED is a challenge PARTICIPATION status (never an activity occurrence state). */
export function participationLabel(status: string | null | undefined): string {
	switch (status) {
		case 'ACTIVE':
			return 'Taking part';
		case 'COMPLETED':
			return 'Completed';
		case 'LEFT':
			return 'Left';
		default:
			return 'Not joined';
	}
}

export function ledgerReasonLabel(reason: LedgerEntry['reason']): string {
	switch (reason) {
		case 'COUNTED':
			return 'Counted towards the goal';
		case 'BEFORE_JOIN':
			return 'Before you joined';
		default:
			return 'Not completed that day';
	}
}

export interface ChallengeFilter {
	search: string;
	phase: ChallengePhase | 'ALL';
}

/** Client-side narrowing of data the server already authorised; never a security boundary. */
export function filterChallenges(list: Challenge[], f: ChallengeFilter): Challenge[] {
	const q = f.search.trim().toLowerCase();
	return list.filter((c) => {
		if (f.phase !== 'ALL' && c.phase !== f.phase) return false;
		if (!q) return true;
		return c.name.toLowerCase().includes(q) || (c.description ?? '').toLowerCase().includes(q);
	});
}

/** Can the viewer still join? Backend rules: ACTIVE challenge, not ended, no existing participation. */
export function canJoin(c: Challenge): boolean {
	if (c.status !== 'ACTIVE' || c.phase === 'ENDED' || c.phase === 'CANCELLED') return false;
	return c.my_participation_status === null;
}

export function joinBlockedReason(c: Challenge): string | null {
	if (c.status !== 'ACTIVE' || c.phase === 'CANCELLED') return 'This challenge was cancelled.';
	if (c.phase === 'ENDED') return 'This challenge has ended.';
	if (c.my_participation_status === 'LEFT') {
		return 'You left this challenge. Rejoining is not supported.';
	}
	if (c.my_participation_status) return 'You are already taking part.';
	return null;
}
