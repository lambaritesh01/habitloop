import type { AnalyticsDashboard, Occurrence, RawEvent } from '$lib/api/types';

/**
 * Lightweight change-detection snapshot served by `GET /dashboard/pulse` (same-origin BFF).
 * It deliberately separates the AUTHORITATIVE state (Activity: today's occurrences) from the
 * EVENTUALLY CONSISTENT projections (Analytics dashboard version, Challenge progress) so the UI
 * can say which part is still catching up.
 */
export interface Pulse {
	/** Signature of today's occurrences straight from the Activity Service (authoritative). */
	activity: string;
	/** Analytics projection version (null when Analytics could not be reached). */
	analyticsVersion: number | null;
	/** Signature of the viewer's challenge progress as projected by Analytics. */
	challenges: string;
	/** Raw integration events that are still being processed (RECEIVED / RETRY). */
	pendingEvents: number;
	/** Count of PROCESSED events: a new processed event is a visible, real change. */
	processedEvents: number;
	/** Server time of the snapshot. Not part of the signature. */
	at: string;
}

export function activitySignature(
	occurrences: Pick<Occurrence, 'id' | 'status' | 'state_version' | 'progress_value'>[]
): string {
	return [...occurrences]
		.sort((a, b) => a.id.localeCompare(b.id))
		.map((o) => `${o.id}:${o.status}:${o.state_version}:${o.progress_value}`)
		.join('|');
}

export function challengeSignature(c: AnalyticsDashboard['challenges'] | undefined): string {
	return (c ?? [])
		.map((x) => `${x.challenge_id}:${x.status}:${x.progress}:${x.finalized ? 1 : 0}`)
		.sort()
		.join('|');
}

export function buildPulse(input: {
	occurrences: Pick<Occurrence, 'id' | 'status' | 'state_version' | 'progress_value'>[];
	analytics: AnalyticsDashboard | null;
	events: Pick<RawEvent, 'status'>[];
	now?: Date;
}): Pulse {
	return {
		activity: activitySignature(input.occurrences),
		analyticsVersion: input.analytics?.freshness.dashboard_version ?? null,
		challenges: challengeSignature(input.analytics?.challenges),
		pendingEvents: input.events.filter((e) => e.status === 'RECEIVED' || e.status === 'RETRY')
			.length,
		processedEvents: input.events.filter((e) => e.status === 'PROCESSED').length,
		at: (input.now ?? new Date()).toISOString()
	};
}

/** What changes the dashboard's visible content (the timestamp does not). */
export function pulseSignature(p: Pulse): string {
	return JSON.stringify([
		p.activity,
		p.analyticsVersion,
		p.challenges,
		p.pendingEvents,
		p.processedEvents
	]);
}
