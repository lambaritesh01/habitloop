import fs from 'node:fs';
import path from 'node:path';
import { describe, expect, it } from 'vitest';
import {
	SERVICES,
	backend,
	eventually,
	has,
	registerNewTenant,
	sendSimulatedEvent,
	type Account
} from './harness';
import { addMember, createHabit, occurrenceOf, token } from './flows';

interface Pulse {
	activity: string;
	processedEvents: number;
	pendingEvents: number;
	analyticsVersion: number | null;
}
interface EventsJson {
	events: { status: string; external_event_id: string }[];
	pending: number;
}
interface ConnB {
	id: string;
	status: string;
	habit_id: string | null;
}

async function connected(a?: Account) {
	const acct = a ?? (await registerNewTenant());
	const habit = await createHabit(acct, { name: 'Wearable habit', unit: 'minutes', target: '30' });
	const r = await acct.client.post('/integrations?/connect', { partner_code: 'habitloop-connect' });
	const secret = /data-testid="signing-secret"[^>]*>([^<]+)</.exec(r.text)?.[1];
	const keyId = /data-testid="key-id"[^>]*>([^<]+)</.exec(r.text)?.[1];
	if (r.status !== 200 || !secret || !keyId) throw new Error(`connect failed ${r.status}`);
	const link = await acct.client.post('/integrations?/link', {
		connection_id: keyId,
		habit_id: habit
	});
	if (!/linked=1/.test(link.url)) throw new Error(`link failed ${link.status} ${link.url}`);
	return { a: acct, habit, keyId, secret, connectResponse: r };
}

async function pulse(a: Account): Promise<Pulse> {
	const { status, body } = await a.client.json<Pulse>('/dashboard/pulse');
	expect(status).toBe(200);
	return body!;
}

describe('connect, link and the one-time signing secret', () => {
	it('lists the simulated partner and rejects an unknown partner code server-side', async () => {
		const a = await registerNewTenant();
		const page = await a.client.get('/integrations');
		expect(page.status).toBe(200);
		const partners = (
			await backend<{ display_name: string }[]>('integration', await token(a), '/partners')
		).body;
		expect(partners.length).toBeGreaterThan(0);
		expect(has(page.text, partners[0].display_name)).toBe(true);
		const bad = await a.client.post('/integrations?/connect', { partner_code: 'evil-partner' });
		expect(bad.status).toBe(422);
		// The specific partner_code field message is rendered (fixed in Phase 4 after this suite found it hidden).
		expect(has(bad.text, 'Choose a listed partner.')).toBe(true);
		const t = await token(a);
		expect((await backend<ConnB[]>('integration', t, '/connections')).body).toHaveLength(0);
	});

	it('shows the secret ONLY in the connect response and never again', async () => {
		const { a, secret, keyId, connectResponse } = await connected();
		expect(connectResponse.headers.get('cache-control')).toBe('no-store');
		expect(secret.length).toBeGreaterThan(16);
		const page = await a.client.get('/integrations');
		expect(page.text.includes(secret)).toBe(false);
		expect(page.text.includes(keyId)).toBe(true); // the connection id itself is not secret
		const ev = await a.client.json<EventsJson>('/integrations/events');
		expect(JSON.stringify(ev.body).includes(secret)).toBe(false);
		const t = await token(a);
		const conn = await backend('integration', t, `/connections/${keyId}`);
		expect(JSON.stringify(conn.body).includes(secret)).toBe(false);
		const cookieAll = a.client.cookieHeader() + a.client.setCookieLog.join(';');
		expect(cookieAll.includes(secret)).toBe(false);
	});
});

describe('authenticated simulator events and the dynamic dashboard', () => {
	it('an authenticated simulated wearable event completes the habit and changes the dashboard pulse', async () => {
		const { a, habit, keyId, secret } = await connected();
		const before = await pulse(a);
		const t = await token(a);
		expect((await occurrenceOf(a, habit)).status).toBe('OPEN');

		const sent = await sendSimulatedEvent({ keyId, secret, value: 30, unit: 'minutes' });
		expect(sent.status).toBe(202);

		const processed = await eventually(async () => {
			const { body } = await a.client.json<EventsJson>('/integrations/events');
			return body?.events.some((e) => e.status === 'PROCESSED') ? body : false;
		}, 'raw event PROCESSED');
		expect(processed.events).toHaveLength(1);

		await eventually(
			async () => (await occurrenceOf(a, habit)).status === 'DONE',
			'occurrence DONE (Activity)'
		);
		expect((await backend<unknown[]>('activity', t, `/habits/${habit}/logs`)).body).toHaveLength(1);

		const after = await eventually(async () => {
			const p = await pulse(a);
			return p.activity !== before.activity && p.processedEvents > before.processedEvents
				? p
				: false;
		}, 'dashboard pulse reflects the event');
		expect(after.pendingEvents).toBe(0);

		const dash = await a.client.get('/dashboard');
		expect(has(dash.text, '1 / 1')).toBe(true);
		expect(has(dash.text, '✓ Done')).toBe(true);
		// Source is the wearable, not a manual log.
		const detail = await a.client.get(`/activities/${habit}`);
		expect(has(detail.text, 'Wearable')).toBe(true);
	});

	it('a duplicate event id is accepted once (200 duplicate) and records one log', async () => {
		const { a, habit, keyId, secret } = await connected();
		const eventId = `dup-${Date.now()}`;
		const occurredAt = new Date().toISOString();
		const first = await sendSimulatedEvent({
			keyId,
			secret,
			value: 30,
			unit: 'minutes',
			eventId,
			occurredAt
		});
		expect(first.status).toBe(202);
		const second = await sendSimulatedEvent({
			keyId,
			secret,
			value: 30,
			unit: 'minutes',
			eventId,
			occurredAt
		});
		expect(second.status).toBe(200);
		expect((second.body as { duplicate: boolean }).duplicate).toBe(true);
		await eventually(async () => (await occurrenceOf(a, habit)).status === 'DONE', 'DONE');
		const logs = (await backend<unknown[]>('activity', await token(a), `/habits/${habit}/logs`))
			.body;
		expect(logs).toHaveLength(1);
	});

	it('wrong-secret, unsigned and unknown-key events are rejected (401) and create no state', async () => {
		const { a, habit, keyId } = await connected();
		const bad = await sendSimulatedEvent({
			keyId,
			secret: ['not', 'the', 'secret'].join('-'),
			value: 30,
			unit: 'minutes'
		});
		expect(bad.status).toBe(401);
		const unsigned = await fetch(
			`${SERVICES.integration}/api/integration/v1/partners/habitloop-connect/events`,
			{ method: 'POST', headers: { 'content-type': 'application/json' }, body: '{}' }
		);
		expect([400, 401]).toContain(unsigned.status);
		const unknown = await sendSimulatedEvent({
			keyId: '00000000-0000-4000-8000-000000000000',
			secret: 'x',
			value: 1,
			unit: 'minutes'
		});
		expect(unknown.status).toBe(401);
		const ev = await a.client.json<EventsJson>('/integrations/events');
		expect(ev.body?.events).toHaveLength(0);
		expect((await occurrenceOf(a, habit)).status).toBe('OPEN');
	});

	it('disconnect revokes the connection: later events are rejected', async () => {
		const { a, keyId, secret } = await connected();
		const r = await a.client.post('/integrations?/disconnect', { connection_id: keyId });
		expect(r.status).toBe(200);
		const t = await token(a);
		expect((await backend<ConnB>('integration', t, `/connections/${keyId}`)).body.status).toBe(
			'REVOKED'
		);
		const sent = await sendSimulatedEvent({ keyId, secret, value: 30, unit: 'minutes' });
		expect([401, 403, 409]).toContain(sent.status);
	});

	it('insufficient quantity shows processing outcome but does not complete the habit', async () => {
		const { a, habit, keyId, secret } = await connected();
		expect((await sendSimulatedEvent({ keyId, secret, value: 5, unit: 'minutes' })).status).toBe(
			202
		);
		await eventually(async () => {
			const { body } = await a.client.json<EventsJson>('/integrations/events');
			return body?.events.some((e) => e.status === 'PROCESSED') ? true : false;
		}, 'processed');
		expect((await occurrenceOf(a, habit)).status).toBe('OPEN');
	});
});

describe('connection ownership', () => {
	it('other tenants and same-tenant colleagues cannot see, disconnect or remap my connection', async () => {
		const { a, keyId, habit } = await connected();
		const colleague = await addMember(a);
		const stranger = await registerNewTenant();
		const at = await token(a);
		for (const who of [colleague, stranger]) {
			const page = await who.client.get('/integrations');
			expect(page.text.includes(keyId)).toBe(false);
			const theirs = await createHabit(who, { name: 'Their habit', unit: 'minutes', target: '30' });
			const dis = await who.client.post('/integrations?/disconnect', { connection_id: keyId });
			expect([403, 404]).toContain(dis.status);
			const link = await who.client.post('/integrations?/link', {
				connection_id: keyId,
				habit_id: theirs
			});
			expect([403, 404]).toContain(link.status);
			// Their own habit cannot be mapped to MY connection, nor can mine be mapped by them.
			const steal = await who.client.post('/integrations?/link', {
				connection_id: keyId,
				habit_id: habit
			});
			expect([403, 404]).toContain(steal.status);
		}
		const conn = (await backend<ConnB>('integration', at, `/connections/${keyId}`)).body;
		expect(conn.status).toBe('ACTIVE');
		expect(conn.habit_id).toBe(habit);
	});

	it('cannot map my connection to another user’s habit', async () => {
		const { a, keyId } = await connected();
		const other = await registerNewTenant();
		const foreign = await createHabit(other, { name: 'Foreign', unit: 'minutes', target: '30' });
		const r = await a.client.post('/integrations?/link', {
			connection_id: keyId,
			habit_id: foreign
		});
		expect([403, 404, 409]).toContain(r.status);
		expect(r.status).not.toBe(500);
		const conn = (await backend<ConnB>('integration', await token(a), `/connections/${keyId}`))
			.body;
		expect(conn.habit_id).not.toBe(foreign);
	});
});

describe('secrets in frontend server logs', () => {
	it('neither the signing secret, the session token nor the password appears in the frontend logs', async () => {
		const { a, keyId, secret } = await connected();
		await sendSimulatedEvent({ keyId, secret, value: 30, unit: 'minutes' });
		await a.client.get('/integrations');
		const sessionToken = a.client.cookie('hl_session')!;
		const dir = path.join(process.env.LOCALAPPDATA ?? '', 'NAGP-AWS', 'habitloop', 'logs');
		let scanned = 0;
		for (const f of ['frontend.out.log', 'frontend.err.log']) {
			const p = path.join(dir, f);
			if (!fs.existsSync(p)) continue;
			const text = fs.readFileSync(p, 'utf8');
			scanned += 1;
			for (const [label, v] of [
				['signing secret', secret],
				['session token', sessionToken],
				['session token payload', sessionToken.split('.')[1]],
				['password', a.password]
			] as const) {
				expect(text.includes(v), `${f} contains the ${label}`).toBe(false);
			}
		}
		expect(scanned).toBeGreaterThan(0);
	});
});
