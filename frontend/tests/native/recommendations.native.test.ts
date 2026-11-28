import { spawnSync } from 'node:child_process';
import path from 'node:path';
import { beforeAll, describe, expect, it } from 'vitest';
import {
	Client,
	backend,
	backendToken,
	eventually,
	has,
	registerNewTenant,
	textOf,
	type Account
} from './harness';

/**
 * Recommendation journey through the real SvelteKit form actions.
 * History is SYNTHETIC and created by scripts/dev/seed_history.ps1 (injected clock, public Activity
 * API; the host clock is never changed). The recommendation itself is produced by the running
 * Recommendation Service from the real Analytics projection: nothing is hard-coded here.
 */
const REPO = path.resolve(__dirname, '../../..');

function seed(
	acct: Account,
	habitName: string,
	colleagues: number
): { habit_id: string; name: string }[] {
	const r = spawnSync(
		'powershell.exe',
		[
			'-NoProfile',
			'-File',
			path.join(REPO, 'scripts/dev/seed_history.ps1'),
			'-HabitName',
			habitName,
			'-Colleagues',
			String(colleagues)
		],
		{
			env: { ...process.env, HL_DEMO_EMAIL: acct.email, HL_DEMO_PASSWORD: acct.password },
			encoding: 'utf8',
			timeout: 240_000
		}
	);
	if (r.status !== 0)
		throw new Error(`seed failed (${r.status}): ${(r.stderr || r.stdout).slice(-600)}`);
	const line = r.stdout.split(/\r?\n/).find((l) => l.startsWith('SEED_SUMMARY '));
	const json = line ? line.slice('SEED_SUMMARY '.length) : '';
	let summary: { habits: { habit_id: string; name: string }[] };
	try {
		summary = JSON.parse(json);
	} catch (e) {
		throw new Error(`seed output is not JSON: ${r.stdout.slice(0, 700)}`, { cause: e });
	}
	// The output must never contain the credentials.
	expect(r.stdout + r.stderr).not.toContain(acct.password);
	return summary.habits;
}

interface Rec {
	id: string;
	habit_id: string;
	status: string;
	rule: string;
	type: string;
	explanation: string;
	confidence: number;
	proposed_schedule: { window_start: string };
	original_schedule: { window_start: string };
}

let dana: Account;
let token: string;
let walk: string; // eligible habit id
let swim: string; // second eligible habit (stale scenario)

beforeAll(async () => {
	dana = await registerNewTenant({ name: 'Dana Demo', tenant: 'Demo Org' });
	const first = seed(dana, 'Evening walk', 3);
	walk = first.find((h) => h.name === 'Evening walk')!.habit_id;
	const second = seed(dana, 'Evening swim', 3);
	swim = second.find((h) => h.name === 'Evening swim')!.habit_id;
	token = await backendToken(dana.email, dana.password);
	// Wait for the REAL event pipeline (relay -> queue -> consumer) to project the history into Analytics.
	for (const h of [walk, swim]) {
		await eventually(
			async () => {
				const r = await backend<{
					version_scoped: { observation_window: { totals: { closed: number } } };
				}>('analytics', token, `/habits/${h}/recommendation-input`);
				return r.status === 200 && r.body.version_scoped.observation_window.totals.closed >= 14;
			},
			`analytics projection for ${h}`,
			120_000,
			1500
		);
	}
}, 600_000);

describe('seeded history is real, historical and legitimate', () => {
	it('the habit has 28 historical occurrences created through the Activity API under schedule version 1', async () => {
		const habit = await backend<{
			schedule: { version_number: number; window_start: string };
			pending_schedule: unknown;
		}>('activity', token, `/habits/${walk}`);
		expect(habit.body.schedule.version_number).toBe(1);
		expect(habit.body.schedule.window_start).toBe('07:00:00');
		expect(habit.body.pending_schedule).toBeNull();
		const today = new Date().toISOString().slice(0, 10);
		const from = new Date(Date.now() - 29 * 86400000).toISOString().slice(0, 10);
		const occ = await backend<{ status: string; local_date: string }[]>(
			'activity',
			token,
			`/habits/${walk}/occurrences?from=${from}&to=${today}`
		);
		const done = occ.body.filter((o) => o.status === 'DONE').length;
		const missed = occ.body.filter((o) => o.status === 'MISSED').length;
		expect(done).toBeGreaterThanOrEqual(20);
		expect(missed).toBeGreaterThanOrEqual(1);
	});

	it('the UI shows the history without inventing a COMPLETED occurrence state', async () => {
		const page = await dana.client.get(`/activities/${walk}`);
		expect(page.status).toBe(200);
		expect(has(page.text, 'Recent days')).toBe(true);
		expect(has(page.text, 'Missed')).toBe(true);
		expect(/\bCOMPLETED\b/.test(textOf(page.text))).toBe(false);
	});
});

describe('generate, present, accept (R1 timing) through form actions', () => {
	let rec: Rec;

	it('generates a genuine R1 timing recommendation from real history and presents the evidence', async () => {
		const res = await dana.client.post('/recommendations?/generate', { habit_id: walk });
		expect(res.status).toBe(200);
		const list = await backend<Rec[]>('recommendation', token, `/recommendations?habit_id=${walk}`);
		rec = list.body.find((r) => r.status === 'ACTIVE')!;
		expect(rec).toBeTruthy();
		expect(rec.rule).toBe('R1');
		expect(rec.type).toBe('TIMING_SHIFT');
		expect(rec.proposed_schedule.window_start).toBe('18:00:00');
		expect(rec.original_schedule.window_start).toBe('07:00:00');

		const page = await dana.client.get('/recommendations');
		const t = textOf(page.text);
		expect(t).toContain('Improve activity timing');
		expect(t).toContain(rec.explanation.slice(0, 40));
		// The ranking score is shown (if at all) as a score, never as a probability or percentage.
		expect(/ranking score/i.test(t)).toBe(true);
		expect(t).not.toContain(`${Math.round(rec.confidence * 100)}%`);
		expect(/\d+\s?%\s*(confidence|confident|likely|probab)/i.test(t)).toBe(false);
	});

	it('generating again is idempotent (the same proposal, not a duplicate)', async () => {
		await dana.client.post('/recommendations?/generate', { habit_id: walk });
		const list = await backend<Rec[]>(
			'recommendation',
			token,
			`/recommendations?habit_id=${walk}&status=ACTIVE`
		);
		expect(list.body.filter((r) => r.rule === 'R1')).toHaveLength(1);
		expect(list.body[0].id).toBe(rec.id);
	});

	it('accepts: shows the authoritative new version and its effective date only after the backend confirmed', async () => {
		const before = await backend<
			{ local_date: string; status: string; schedule_version_id: string }[]
		>(
			'activity',
			token,
			`/habits/${walk}/occurrences?from=${new Date(Date.now() - 30 * 86400000).toISOString().slice(0, 10)}&to=${new Date().toISOString().slice(0, 10)}`
		);
		const res = await dana.client.post('/recommendations?/accept', {
			recommendation_id: rec.id,
			habit_id: walk
		});
		expect(res.hops[0][0]).toBe(303);
		expect(res.hops[0][1]).toBe(`/recommendations?accepted=${rec.id}`);
		expect(res.status).toBe(200);
		expect(has(res.text, /Schedule version 2/)).toBe(true);

		const habit = await backend<{
			schedule: { version_number: number };
			pending_schedule: {
				version_number: number;
				created_by_source: string;
				window_start: string;
				effective_from_utc: string;
			};
		}>('activity', token, `/habits/${walk}`);
		expect(habit.body.schedule.version_number).toBe(1);
		expect(habit.body.pending_schedule.version_number).toBe(2);
		expect(habit.body.pending_schedule.created_by_source).toBe('RECOMMENDATION');
		expect(habit.body.pending_schedule.window_start).toBe('18:00:00');
		// Effective at the next local midnight (strictly in the future, within 24 h).
		const eff = Date.parse(habit.body.pending_schedule.effective_from_utc);
		expect(eff).toBeGreaterThan(Date.now());
		expect(eff - Date.now()).toBeLessThanOrEqual(25 * 3600 * 1000);

		// The habit page shows both versions; history is preserved.
		const page = await dana.client.get(`/activities/${walk}`);
		expect(has(page.text, 'Pending (v2)')).toBe(true);
		expect(has(page.text, 'In force (v1)')).toBe(true);
		const after = await backend<typeof before.body>(
			'activity',
			token,
			`/habits/${walk}/occurrences?from=${new Date(Date.now() - 30 * 86400000).toISOString().slice(0, 10)}&to=${new Date().toISOString().slice(0, 10)}`
		);
		const strip = (rows: typeof before.body) =>
			rows
				.filter((o) => o.status !== 'OPEN')
				.map((o) => `${o.local_date}:${o.status}:${o.schedule_version_id}`);
		expect(strip(after.body)).toEqual(strip(before.body)); // closed history untouched
	});

	it('re-submitting the same acceptance is idempotent: still exactly one new version', async () => {
		const res = await dana.client.post('/recommendations?/accept', {
			recommendation_id: rec.id,
			habit_id: walk
		});
		expect(res.status).toBe(200);
		const versions = await backend<{ version_number: number }[]>(
			'activity',
			token,
			`/habits/${walk}/schedule-versions`
		);
		expect(versions.body.map((v) => v.version_number).sort()).toEqual([1, 2]);
		const detail = await backend<{ status: string; accepted_schedule_version: number }>(
			'recommendation',
			token,
			`/recommendations/${rec.id}`
		);
		expect(detail.body.status).toBe('ACCEPTED');
		expect(detail.body.accepted_schedule_version).toBe(2);
	});

	it('an accepted suggestion cannot be dismissed afterwards (friendly conflict, no change)', async () => {
		const res = await dana.client.post('/recommendations?/dismiss', { recommendation_id: rec.id });
		expect([200, 409]).toContain(res.status);
		const detail = await backend<{ status: string }>(
			'recommendation',
			token,
			`/recommendations/${rec.id}`
		);
		expect(detail.body.status).toBe('ACCEPTED');
	});
});

describe('stale proposals (HTTP 409)', () => {
	it('a manual schedule edit makes the proposal stale; acceptance is refused, nothing changes, the user is told', async () => {
		const gen = await dana.client.post('/recommendations?/generate', { habit_id: swim });
		expect(gen.status).toBe(200);
		const list = await backend<Rec[]>(
			'recommendation',
			token,
			`/recommendations?habit_id=${swim}&status=ACTIVE`
		);
		const proposal = list.body[0];
		expect(proposal).toBeTruthy();

		// The user edits the schedule manually through the real form action.
		const edit = await dana.client.post(`/activities/${swim}?/schedule`, {
			frequency: 'DAILY',
			window_start: '06:00',
			window_end: '21:00',
			timezone: 'Europe/Berlin'
		});
		expect(edit.status).toBe(200);
		expect(has(edit.text, 'Schedule change saved')).toBe(true);

		const res = await dana.client.post('/recommendations?/accept', {
			recommendation_id: proposal.id,
			habit_id: swim
		});
		expect(res.status).toBe(409);
		expect(has(res.text, 'stale')).toBe(true);
		const habit = await backend<{
			pending_schedule: { window_start: string; created_by_source: string };
		}>('activity', token, `/habits/${swim}`);
		expect(habit.body.pending_schedule.window_start).toBe('06:00:00'); // the manual edit is kept
		expect(habit.body.pending_schedule.created_by_source).toBe('USER');
	});
});

describe('authorization', () => {
	it('another tenant cannot accept or dismiss someone else’s recommendation, and no state changes', async () => {
		const gen = await dana.client.post('/recommendations?/generate', { habit_id: walk });
		expect(gen.status).toBe(200);
		const eve = await registerNewTenant({ name: 'Eve Other' });
		const list = await backend<Rec[]>('recommendation', token, '/recommendations?limit=50');
		const target = list.body[0];
		const acc = await eve.client.post('/recommendations?/accept', {
			recommendation_id: target.id,
			habit_id: target.habit_id
		});
		expect(acc.status).not.toBe(500);
		expect(has(acc.text, 'Schedule version')).toBe(false);
		const dis = await eve.client.post('/recommendations?/dismiss', {
			recommendation_id: target.id
		});
		expect(dis.status).not.toBe(500);
		const after = await backend<{ status: string }>(
			'recommendation',
			token,
			`/recommendations/${target.id}`
		);
		expect(after.body.status).toBe(target.status);
		// Eve cannot even generate for Dana's habit.
		const gen2 = await eve.client.post('/recommendations?/generate', { habit_id: walk });
		expect([404, 200]).toContain(gen2.status);
		expect(has(gen2.text, 'Improve activity timing')).toBe(false);
		// A forged identity field changes nothing.
		const forged = await eve.client.post('/recommendations?/accept', {
			recommendation_id: target.id,
			tenant_id: 'x',
			user_id: 'y'
		});
		expect(forged.status).not.toBe(500);
	});

	it('a malformed or unknown recommendation id is handled, never a 500', async () => {
		for (const id of ['not-a-uuid', '00000000-0000-4000-8000-000000000000']) {
			const r = await dana.client.post('/recommendations?/accept', { recommendation_id: id });
			expect(r.status).not.toBe(500);
			expect(r.status).toBeGreaterThanOrEqual(400);
		}
	});
});

describe('analytics screens use real backend data', () => {
	it('shows the habit trend, streaks and the tenant cohort (>= 3 contributors) without names', async () => {
		const cohort = await eventually(
			async () => {
				const c = await backend<{
					insufficient_cohort: boolean;
					this_week: { active_members: number };
				}>('analytics', token, '/cohort');
				return c.status === 200 && !c.body.insufficient_cohort ? c.body : false;
			},
			'cohort projection (>= 3 contributors)',
			90_000,
			1500
		);
		expect(cohort.this_week.active_members).toBeGreaterThanOrEqual(3);

		const page = await dana.client.get(`/analytics?habit=${walk}`);
		expect(page.status).toBe(200);
		const t = textOf(page.text);
		expect(t).toContain('Evening walk');
		expect(/Synthetic \d/.test(t)).toBe(false); // no participant names/aliases in cohort insights
		const emails = new Set(page.text.match(/[\w.+-]+@example\.test/g) ?? []);
		expect([...emails]).toEqual([dana.email]); // only the viewer's own address, never another person's
	});

	it('a tenant below the privacy threshold sees an explanation and no cohort values', async () => {
		const solo = await registerNewTenant({ name: 'Solo Sam' });
		const page = await solo.client.get('/analytics');
		expect(page.status).toBe(200);
		const t = textOf(page.text);
		expect(/at least 3|minimum/i.test(t)).toBe(true);
		const tk = await backendToken(solo.email, solo.password);
		const c = await backend<{
			insufficient_cohort: boolean;
			this_week: { average_completion_rate: number | null };
		}>('analytics', tk, '/cohort');
		expect(c.body.insufficient_cohort).toBe(true);
		expect(c.body.this_week.average_completion_rate ?? null).toBeNull();
	});
});

describe('wrap-up', () => {
	it('uses a fresh client without the demo cookie for unauthenticated checks', async () => {
		const r = await new Client().get('/recommendations', { follow: false });
		expect(r.status).toBe(303);
	});
});
