import type { Connection, RawEvent, RawEventStatus } from '$lib/api/types';

export function eventStatusLabel(s: RawEventStatus): string {
	switch (s) {
		case 'RECEIVED':
			return 'Received, waiting to be processed';
		case 'RETRY':
			return 'Retrying';
		case 'PROCESSED':
			return 'Processed';
		case 'REJECTED':
			return 'Rejected';
		default:
			return 'Failed (dead-lettered)';
	}
}

export function eventStatusClass(s: RawEventStatus): string {
	return { PROCESSED: 'ok', RECEIVED: 'info', RETRY: 'info', REJECTED: 'warn', DEAD: 'danger' }[s];
}

export interface EventSummary {
	total: number;
	pending: number;
	processed: number;
	rejected: number;
	dead: number;
	lastStatus: RawEventStatus | '';
}

/** Events arrive newest first. */
export function summarizeEvents(events: Pick<RawEvent, 'status'>[]): EventSummary {
	const count = (...s: RawEventStatus[]) => events.filter((e) => s.includes(e.status)).length;
	return {
		total: events.length,
		pending: count('RECEIVED', 'RETRY'),
		processed: count('PROCESSED'),
		rejected: count('REJECTED'),
		dead: count('DEAD'),
		lastStatus: events[0]?.status ?? ''
	};
}

/** Change signature for the poller: any status/attempt change is a visible change. */
export function eventsSignature(events: Pick<RawEvent, 'id' | 'status' | 'attempts'>[]): string {
	return events.map((e) => `${e.id}:${e.status}:${e.attempts}`).join('|');
}

/** Result of the `connect` action. The secret exists ONLY in this one action response. */
export interface ConnectResult {
	connected: true;
	connectionId: string;
	keyId: string;
	signingSecret: string;
}

export function shapeConnectResult(c: {
	id: string;
	key_id: string;
	signing_secret: string;
}): ConnectResult {
	return { connected: true, connectionId: c.id, keyId: c.key_id, signingSecret: c.signing_secret };
}

/** The real simulator invocation. Secret is never part of the command text. */
export function simulatorCommand(unit: string, target: string | number): string {
	const u = unit.replace(/[^A-Za-z0-9_-]/g, '') || 'times';
	const t = Number(target);
	return `scripts\\dev\\simulator.ps1 valid -Target ${Number.isFinite(t) ? t : 1} -Unit ${u}`;
}

export function activeConnection(
	connections: Connection[],
	partnerCode: string
): Connection | null {
	return connections.find((c) => c.partner_code === partnerCode && c.status === 'ACTIVE') ?? null;
}

export function latestConnection(
	connections: Connection[],
	partnerCode: string
): Connection | null {
	const mine = connections
		.filter((c) => c.partner_code === partnerCode)
		.sort((a, b) => b.created_at.localeCompare(a.created_at));
	return mine.find((c) => c.status === 'ACTIVE') ?? mine[0] ?? null;
}
