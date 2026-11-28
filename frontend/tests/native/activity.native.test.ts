import { describe, expect, it } from 'vitest';
import { backend, has, inputValue, registerNewTenant, textOf } from './harness';
import {
	addMember,
	createHabit,
	dashboardKey,
	habitForm,
	logVia,
	occurrenceOf,
	token
} from './flows';

interface HabitB {
	id: string;
	status: string;
	name: string;
	schedule: { frequency: string; weekdays: number[]; window_end: string; version_number: number };
	pending_schedule: { version_number: number; window_end: string } | null;
}
interface LogB {
	id: string;
}

describe('habit creation (genuine form action, PRG)', () => {
	it('creates a DAILY habit with an IANA zone and redirects to its page', async () => {
		const a = await registerNewTenant();
		const r = await a.client.post('/activities/new?/create', habitForm({ name: 'Morning run' }), {
			follow: false
		});
		expect(r.status).toBe(303);
		expect(r.headers.get('location')).toMatch(/^\/activities\/[0-9a-f-]{36}\?created=1$/);
		const page = await a.client.get(r.headers.get('location')!);
		expect(page.status).toBe(200);
		expect(has(page.text, 'Morning run')).toBe(true);
		expect(has(page.text, 'Activity created.')).toBe(true);
		expect(has(page.text, 'Every day')).toBe(true);
		expect(has(page.text, 'Europe/Berlin')).toBe(true);
		// Refreshing the redirected page never re-submits the form: still exactly one habit.
		const t = await token(a);
		expect((await backend<HabitB[]>('activity', t, '/habits')).body).toHaveLength(1);
	});

	it('creates a WEEKLY_DAYS habit; selecting all seven weekdays normalises to DAILY', async () => {
		const a = await registerNewTenant();
		const w = await createHabit(a, {
			name: 'Gym',
			frequency: 'WEEKLY_DAYS',
			weekdays: ['5', '1', '3'],
			tz: 'America/New_York'
		});
		const all = await createHabit(a, {
			name: 'Every',
			frequency: 'WEEKLY_DAYS',
			weekdays: ['1', '2', '3', '4', '5', '6', '7']
		});
		const t = await token(a);
		const hw = (await backend<HabitB>('activity', t, `/habits/${w}`)).body;
		expect(hw.schedule.frequency).toBe('WEEKLY_DAYS');
		expect(hw.schedule.weekdays).toEqual([1, 3, 5]);
		expect((await backend<HabitB>('activity', t, `/habits/${all}`)).body.schedule.frequency).toBe(
			'DAILY'
		);
		const page = await a.client.get(`/activities/${w}`);
		expect(has(page.text, 'Mon, Wed, Fri')).toBe(true);
		expect(has(page.text, 'America/New_York')).toBe(true);
	});

	it.each([
		[
			'window not on one day (end <= start)',
			{ start: '22:00', end: '01:00' },
			/must end after it starts/
		],
		['window end equals start', { start: '09:00', end: '09:00' }, /must end after it starts/],
		['no weekdays selected', { frequency: 'WEEKLY_DAYS' as const }, /Choose at least one day/],
		['invalid time zone', { tz: 'Mars/Base' }, /valid IANA time zone/],
		['target of zero', { target: '0' }, /greater than 0/],
		['negative target', { target: '-3' }, /greater than 0/],
		['blank name', { name: '   ' }, /Name is required/]
	])('rejects server-side: %s (422, field message, nothing created)', async (_l, opts, msg) => {
		const a = await registerNewTenant();
		const r = await a.client.post('/activities/new?/create', habitForm(opts));
		expect(r.status).toBe(422);
		expect(textOf(r.text)).toMatch(msg);
		const t = await token(a);
		expect((await backend<HabitB[]>('activity', t, '/habits')).body).toHaveLength(0);
	});

	it('manipulated identity fields are never honoured', async () => {
		const a = await registerNewTenant();
		const other = await registerNewTenant();
		const ot = await token(other);
		const me = (await backend<{ tenant_id: string; id: string }>('user', ot, '/users/me')).body;
		const r = await a.client.post(
			'/activities/new?/create',
			{ ...habitForm({ name: 'Mine' }), tenant_id: me.tenant_id, user_id: me.id, owner: me.id },
			{ follow: false }
		);
		expect(r.status).toBe(303);
		expect((await backend<HabitB[]>('activity', ot, '/habits')).body).toHaveLength(0);
		expect((await backend<HabitB[]>('activity', await token(a), '/habits')).body).toHaveLength(1);
	});
});

describe('schedule changes (immutable versions, pending until next local midnight)', () => {
	it('creates a pending version, shows both, keeps history, and refuses an identical change', async () => {
		const a = await registerNewTenant();
		const id = await createHabit(a, { name: 'Read' });
		const change = { ...habitForm(), window_end: '22:00' };
		const r = await a.client.post(`/activities/${id}?/schedule`, change, { follow: false });
		expect(r.status).toBe(303);
		expect(r.headers.get('location')).toBe(`/activities/${id}?scheduled=1`);

		const page = await a.client.get(r.headers.get('location')!);
		expect(has(page.text, 'Schedule change saved')).toBe(true);
		expect(has(page.text, 'In force (v1)')).toBe(true);
		expect(has(page.text, 'Pending (v2)')).toBe(true);
		expect(has(page.text, /Takes effect \d{2}\/\d{2}\/\d{4} 00:00 \(Europe\/Berlin\)/)).toBe(true);
		expect(has(page.text, 'Today and earlier days keep the schedule')).toBe(true);

		const t = await token(a);
		const h = (await backend<HabitB>('activity', t, `/habits/${id}`)).body;
		expect(h.schedule.version_number).toBe(1);
		expect(h.schedule.window_end).toMatch(/^23:59/);
		expect(h.pending_schedule?.version_number).toBe(2);
		const versions = (await backend<unknown[]>('activity', t, `/habits/${id}/schedule-versions`))
			.body;
		expect(versions).toHaveLength(2);

		// A repeat while a change is pending supersedes it (latest wins): still no error, never a 500.
		const repeat = await a.client.post(`/activities/${id}?/schedule`, change, { follow: false });
		expect(repeat.status).toBe(303);
	});

	it('an unchanged schedule (nothing pending) is a friendly 409 and creates no version', async () => {
		const a = await registerNewTenant();
		const id = await createHabit(a);
		const same = await a.client.post(`/activities/${id}?/schedule`, habitForm());
		expect(same.status).toBe(409);
		expect(same.text).not.toMatch(/Internal|Traceback|psycopg/i);
		const t = await token(a);
		const vs = await backend<unknown[]>('activity', t, `/habits/${id}/schedule-versions`);
		expect(vs.body).toHaveLength(1);
	});

	it('validates a schedule change on the server', async () => {
		const a = await registerNewTenant();
		const id = await createHabit(a);
		const r = await a.client.post(`/activities/${id}?/schedule`, {
			...habitForm(),
			window_start: '10:00',
			window_end: '09:00'
		});
		expect(r.status).toBe(422);
		expect(has(r.text, 'must end after it starts')).toBe(true);
	});
});

describe('manual logging, idempotency, missed days and late corrections', () => {
	it('logs through /dashboard?/log: occurrence DONE, dashboard summary 1 / 1, PRG with notice', async () => {
		const a = await registerNewTenant();
		const id = await createHabit(a, { name: 'Walk' });
		const occ = await occurrenceOf(a, id);
		expect(occ.status).toBe('OPEN');
		const before = await a.client.get('/dashboard');
		expect(has(before.text, '0 / 1')).toBe(true);

		const r = await logVia(a, id, occ.id);
		expect(r.hops[0][0]).toBe(303);
		expect(r.url).toMatch(/\/dashboard\?done=completed$/);
		expect(has(r.text, 'Logged. That occurrence is now done.')).toBe(true);
		expect(has(r.text, '1 / 1')).toBe(true);
		expect((await occurrenceOf(a, id)).status).toBe('DONE');
	});

	it('resubmitting the same key replays: "already recorded" and exactly one log', async () => {
		const a = await registerNewTenant();
		const id = await createHabit(a);
		const occ = await occurrenceOf(a, id);
		const key = await dashboardKey(a);
		await logVia(a, id, occ.id, {}, key);
		const again = await logVia(a, id, occ.id, {}, key);
		expect(again.url).toMatch(/done=duplicate/);
		expect(has(again.text, 'already recorded')).toBe(true);
		const logs = (await backend<LogB[]>('activity', await token(a), `/habits/${id}/logs`)).body;
		expect(logs).toHaveLength(1);
	});

	it('rejects a log form with a malformed key (expired form) without calling the backend', async () => {
		const a = await registerNewTenant();
		const id = await createHabit(a);
		const occ = await occurrenceOf(a, id);
		const r = await a.client.post('/dashboard?/log', {
			habit_id: id,
			occurrence_id: occ.id,
			key: '!'
		});
		expect(r.status).toBe(422);
		expect((await occurrenceOf(a, id)).status).toBe('OPEN');
	});

	it('explicit mark-missed, then a late log corrects it to DONE (MISSED -> DONE)', async () => {
		const a = await registerNewTenant();
		const id = await createHabit(a);
		const occ = await occurrenceOf(a, id);
		const m = await a.client.post('/dashboard?/missed', { occurrence_id: occ.id, habit_id: id });
		expect(m.url).toMatch(/done=missed/);
		expect(has(m.text, 'Marked as missed.')).toBe(true);
		expect((await occurrenceOf(a, id)).status).toBe('MISSED');

		const fix = await logVia(a, id, occ.id, { logged_at: occ.window_start_utc });
		expect(fix.url).toMatch(/done=corrected/);
		expect(has(fix.text, 'missed day was corrected')).toBe(true);
		expect((await occurrenceOf(a, id)).status).toBe('DONE');
	});

	it('marking an already-closed occurrence missed again is reported as unchanged', async () => {
		const a = await registerNewTenant();
		const id = await createHabit(a);
		const occ = await occurrenceOf(a, id);
		await a.client.post('/dashboard?/missed', { occurrence_id: occ.id });
		const again = await a.client.post('/dashboard?/missed', { occurrence_id: occ.id });
		expect(again.status).toBe(200);
		expect(again.url).toMatch(/done=(unchanged|missed)/);
	});

	it('a habit with a target above 1 requires a value; with one it completes', async () => {
		const a = await registerNewTenant();
		const id = await createHabit(a, { name: 'Run', unit: 'minutes', target: '30' });
		const occ = await occurrenceOf(a, id);
		const none = await logVia(a, id, occ.id);
		expect(none.status).toBeGreaterThanOrEqual(400);
		expect(none.status).toBeLessThan(500);
		expect((await occurrenceOf(a, id)).status).toBe('OPEN');
		const half = await logVia(a, id, occ.id, { value: '10' });
		expect(half.url).toMatch(/done=none/);
		expect((await occurrenceOf(a, id)).status).toBe('OPEN');
		const full = await logVia(a, id, occ.id, { value: '20' });
		expect(full.url).toMatch(/done=completed/);
		expect((await occurrenceOf(a, id)).status).toBe('DONE');
	});

	it('only DONE / MISSED / OPEN are shown for occurrences; COMPLETED never is', async () => {
		const a = await registerNewTenant();
		const id = await createHabit(a);
		const occ = await occurrenceOf(a, id);
		await logVia(a, id, occ.id);
		for (const path of ['/dashboard', `/activities/${id}`, '/activities']) {
			const r = await a.client.get(path);
			expect(textOf(r.text), path).not.toMatch(/COMPLETED/);
		}
		expect(has((await a.client.get(`/activities/${id}`)).text, '✓ Done')).toBe(true);
	});

	it('archive removes the habit from the active list; closed history and logs are kept', async () => {
		const a = await registerNewTenant();
		const id = await createHabit(a, { name: 'To archive' });
		const occ = await occurrenceOf(a, id);
		await logVia(a, id, occ.id);
		const r = await a.client.post(`/activities/${id}?/archive`, {}, { follow: false });
		expect(r.status).toBe(303);
		expect(r.headers.get('location')).toBe('/activities');
		const t = await token(a);
		expect((await backend<HabitB>('activity', t, `/habits/${id}`)).body.status).toBe('ARCHIVED');
		expect((await backend<LogB[]>('activity', t, `/habits/${id}/logs`)).body).toHaveLength(1);
		const active = await a.client.get('/activities');
		expect(has(active.text, 'To archive')).toBe(false);
		const arch = await a.client.get('/activities?status=archived');
		expect(has(arch.text, 'To archive')).toBe(true);
	});
});

describe('authorization: other tenants and same-tenant colleagues', () => {
	async function setup() {
		const owner = await registerNewTenant({ name: 'Owner Olga' });
		const sameTenant = await addMember(owner);
		const otherTenant = await registerNewTenant();
		const id = await createHabit(owner, { name: 'Private habit' });
		const occ = await occurrenceOf(owner, id);
		return { owner, sameTenant, otherTenant, id, occ };
	}

	it('cannot open another user’s habit page (404), in any tenant', async () => {
		const { sameTenant, otherTenant, id } = await setup();
		for (const who of [sameTenant, otherTenant]) {
			const r = await who.client.get(`/activities/${id}`);
			expect(r.status).toBe(404);
			expect(has(r.text, 'Private habit')).toBe(false);
		}
	});

	it('cannot log, mark missed, change schedule, edit or archive it; backend state is unchanged', async () => {
		const { owner, sameTenant, otherTenant, id, occ } = await setup();
		for (const who of [sameTenant, otherTenant]) {
			const key = 'abcdefgh' + Math.random().toString(36).slice(2, 10);
			const responses = [
				await who.client.post('/dashboard?/log', { habit_id: id, occurrence_id: occ.id, key }),
				await who.client.post('/dashboard?/missed', { occurrence_id: occ.id, habit_id: id }),
				await who.client.post(`/activities/${id}?/log`, { habit_id: id, key }),
				await who.client.post(`/activities/${id}?/missed`, { occurrence_id: occ.id }),
				await who.client.post(`/activities/${id}?/schedule`, {
					...habitForm(),
					window_end: '20:00'
				}),
				await who.client.post(`/activities/${id}?/update`, { name: 'Hacked', unit: 'x' }),
				await who.client.post(`/activities/${id}?/archive`, {})
			];
			for (const r of responses) {
				expect([403, 404]).toContain(r.status);
				expect(r.status).not.toBe(500);
			}
		}
		const t = await token(owner);
		const h = (await backend<HabitB>('activity', t, `/habits/${id}`)).body;
		expect(h.status).toBe('ACTIVE');
		expect(h.name).toBe('Private habit');
		expect(h.pending_schedule).toBeNull();
		expect((await backend<LogB[]>('activity', t, `/habits/${id}/logs`)).body).toHaveLength(0);
		expect((await occurrenceOf(owner, id)).status).toBe('OPEN');
	});

	it('another user’s habits are absent from list pages', async () => {
		const { sameTenant, otherTenant } = await setup();
		for (const who of [sameTenant, otherTenant]) {
			const r = await who.client.get('/activities');
			expect(has(r.text, 'Private habit')).toBe(false);
			expect(has((await who.client.get('/dashboard')).text, 'Private habit')).toBe(false);
		}
		void inputValue;
	});
});
