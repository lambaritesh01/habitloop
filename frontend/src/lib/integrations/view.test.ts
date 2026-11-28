import { describe, expect, it } from 'vitest';
import type { Connection } from '$lib/api/types';
import {
	activeConnection,
	eventStatusLabel,
	eventsSignature,
	latestConnection,
	shapeConnectResult,
	simulatorCommand,
	summarizeEvents
} from './view';

const conn = (over: Partial<Connection>): Connection => ({
	id: 'c1',
	partner_code: 'habitloop-connect',
	status: 'ACTIVE',
	habit_id: null,
	habit_target: null,
	habit_unit: null,
	mapped_at: null,
	created_at: '2026-11-01T00:00:00Z',
	revoked_at: null,
	...over
});

describe('integration view model', () => {
	it('summarises events (newest first)', () => {
		const s = summarizeEvents([
			{ status: 'RECEIVED' },
			{ status: 'PROCESSED' },
			{ status: 'RETRY' },
			{ status: 'REJECTED' },
			{ status: 'DEAD' }
		]);
		expect(s).toEqual({
			total: 5,
			pending: 2,
			processed: 1,
			rejected: 1,
			dead: 1,
			lastStatus: 'RECEIVED'
		});
		expect(summarizeEvents([]).lastStatus).toBe('');
	});

	it('changes the signature when status or attempts change', () => {
		const a = eventsSignature([{ id: '1', status: 'RECEIVED', attempts: 0 }]);
		const b = eventsSignature([{ id: '1', status: 'PROCESSED', attempts: 1 }]);
		expect(a).not.toBe(b);
	});

	it('shapes the one-time secret result without extra fields', () => {
		const r = shapeConnectResult({ id: 'x', key_id: 'x', signing_secret: 's3cret' });
		expect(r).toEqual({
			connected: true,
			connectionId: 'x',
			keyId: 'x',
			signingSecret: 's3cret'
		});
	});

	it('builds the simulator command without any secret and sanitises the unit', () => {
		expect(simulatorCommand('minutes', '30.0000')).toBe(
			'scripts\\dev\\simulator.ps1 valid -Target 30 -Unit minutes'
		);
		expect(simulatorCommand('a b;rm', 1)).toBe(
			'scripts\\dev\\simulator.ps1 valid -Target 1 -Unit abrm'
		);
	});

	it('labels statuses and picks the relevant connection', () => {
		expect(eventStatusLabel('DEAD')).toMatch(/failed/i);
		const list = [
			conn({ id: 'old', status: 'REVOKED' }),
			conn({ id: 'new', created_at: '2026-11-02T00:00:00Z' })
		];
		expect(activeConnection(list, 'habitloop-connect')?.id).toBe('new');
		expect(latestConnection([conn({ id: 'r', status: 'REVOKED' })], 'habitloop-connect')?.id).toBe(
			'r'
		);
		expect(latestConnection(list, 'other')).toBeNull();
	});
});
