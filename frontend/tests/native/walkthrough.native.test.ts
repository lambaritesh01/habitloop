import { spawnSync } from 'node:child_process';
import fs from 'node:fs';
import path from 'node:path';
import { describe, expect, it } from 'vitest';
import {
	Client,
	backend,
	backendToken,
	eventually,
	has,
	registerNewTenant,
	sendSimulatedEvent,
	textOf,
	type Account
} from './harness';
import { createHabit, logVia, occurrenceOf, plusDays, today, token } from './flows';

/**
 * The submission walkthrough (docs/DEMO_SCENARIO.md) as ONE ordered, stateful scenario over real HTTP: SvelteKit server ->
 * six backend services -> PostgreSQL -> event pipeline -> Analytics projection. Every step uses the real form actions or
 * the real service APIs; history comes from the injected-clock seed (the host clock is never changed). Nothing is
 * fabricated. This is the executable proof of items 1-13 of the Phase 5 walkthrough list (the visual flip of the
 * dashboard in a browser is NOT proven here: that needs Playwright).
 */
const REPO = path.resolve(__dirname, '../../..');

let dana: Account;
let stretch: string;
let read: string;
let walk: string;
let keyId = '';
let secret = '';
let challenge = '';

function seed(acct: Account, habitName: string): string {
	const r = spawnSync(
		'powershell.exe',
		[
			'-NoProfile',
			'-File',
			path.join(REPO, 'scripts/dev/seed_history.ps1'),
			'-HabitName',
			habitName,
			'-Colleagues',
			'3'
		],
		{
			env: { ...process.env, HL_DEMO_EMAIL: acct.email, HL_DEMO_PASSWORD: acct.password },
			encoding: 'utf8',
			timeout: 240_000
		}
	);
	if (r.status !== 0)
		throw new Error(`seed failed (${r.status}): ${(r.stderr || r.stdout).slice(-500)}`);
	const line = r.stdout.split(/\r?\n/).find((l) => l.startsWith('SEED_SUMMARY '))!;
	expect(r.stdout + r.stderr).not.toContain(acct.password);
	const summary = JSON.parse(line.slice('SEED_SUMMARY '.length)) as {
		habits: { habit_id: string; name: string }[];
	};
	return summary.habits.find((h) => h.name === habitName)!.habit_id;
}

describe('walkthrough 1-2: registration, login, logout, re-login', () => {
	it('registers a new organisation through the real form and lands on onboarding', async () => {
		dana = await registerNewTenant({ name: 'Dana Demo', tenant: 'Demo Org' });
		expect(dana.client.cookie('hl_session')).toBeTruthy();
	});
	it('logs out (POST) and logs in again with the same credentials', async () => {
		expect((await dana.client.post('/logout', {})).status).toBeLessThan(400);
		expect((await dana.client.get('/dashboard', { follow: false })).status).toBe(303);
		const again = await dana.client.post('/login', { email: dana.email, password: dana.password });
		expect(again.url).toMatch(/dashboard|onboarding/);
		expect((await dana.client.get('/dashboard')).status).toBe(200);
	});
});

describe('walkthrough 3-5: activities, completion, explicit MISSED', () => {
	it('creates "Morning stretch" (OPEN until it is logged)', async () => {
		stretch = await createHabit(dana, { name: 'Morning stretch', unit: 'minutes', target: '10' });
		const occ = await occurrenceOf(dana, stretch);
		expect(occ.status).toBe('OPEN');
	});
	it('creates "Evening read" and marks it MISSED explicitly', async () => {
		read = await createHabit(dana, { name: 'Evening read', unit: 'pages', target: '1' });
		const occ = await occurrenceOf(dana, read);
		await dana.client.post('/dashboard?/missed', { occurrence_id: occ.id, habit_id: read });
		expect((await occurrenceOf(dana, read)).status).toBe('MISSED');
		const page = await dana.client.get('/dashboard');
		expect(has(page.text, 'Missed')).toBe(true);
		expect(/\bCOMPLETED\b/.test(textOf(page.text))).toBe(false);
	});
});

describe('walkthrough 4 + 6: join a challenge, then complete the activity (DONE) and reach COMPLETED', () => {
	// Order matters and is part of the documented rule: days completed BEFORE joining are not counted.
	it('creates a public challenge, joins with Morning stretch, logs it (DONE, 1 / 1) and reaches COMPLETED', async () => {
		const r = await dana.client.post(
			'/challenges/new',
			{
				name: 'Stretch week',
				description: 'Walkthrough challenge',
				visibility: 'PUBLIC',
				starts_on: today(),
				ends_on: plusDays(3),
				target_value: '1'
			},
			{ follow: false }
		);
		challenge = /\/challenges\/([0-9a-f-]{36})/.exec(r.headers.get('location') ?? '')![1];
		const join = await dana.client.get(`/challenges/${challenge}`);
		// The user is told that the display name is public before joining.
		expect(has(join.text, 'will be visible')).toBe(true);
		await dana.client.post(`/challenges/${challenge}?/join`, { habit_id: stretch });
		const occ = await occurrenceOf(dana, stretch);
		await logVia(dana, stretch, occ.id, { value: '10' });
		expect((await occurrenceOf(dana, stretch)).status).toBe('DONE');
		const t = await token(dana);
		await eventually(
			async () =>
				(await backend<{ status: string }>('challenge', t, `/challenges/${challenge}/progress`))
					.body.status === 'COMPLETED',
			'participation COMPLETED',
			60_000
		);
		expect(has((await dana.client.get(`/challenges/${challenge}`)).text, 'Completed')).toBe(true);
	});
});

describe('walkthrough 7-9: partner connection, authenticated wearable event, dashboard update', () => {
	it('connects HabitLoop Connect (secret shown once) and links it to Evening read', async () => {
		const r = await dana.client.post('/integrations?/connect', {
			partner_code: 'habitloop-connect'
		});
		secret = /data-testid="signing-secret"[^>]*>([^<]+)</.exec(r.text)![1];
		keyId = /data-testid="key-id"[^>]*>([^<]+)</.exec(r.text)![1];
		const link = await dana.client.post('/integrations?/link', {
			connection_id: keyId,
			habit_id: read
		});
		expect(link.url).toMatch(/linked=1/);
		expect((await dana.client.get('/integrations')).text.includes(secret)).toBe(false);
	});
	it('a signed event is accepted, processed by the Lambda handler, and the dashboard signal and page change', async () => {
		const before = (await dana.client.json<{ activity: string }>('/dashboard/pulse')).body!;
		const sent = await sendSimulatedEvent({ keyId, secret, value: 1, unit: 'pages' });
		expect(sent.status).toBe(202);
		await eventually(
			async () => (await occurrenceOf(dana, read)).status === 'DONE',
			'Evening read DONE via the wearable (MISSED corrected by the late-log rule)',
			60_000
		);
		const after = await eventually(async () => {
			const p = (
				await dana.client.json<{ activity: string; processedEvents: number }>('/dashboard/pulse')
			).body!;
			return p.activity !== before.activity ? p : false;
		}, 'pulse changed');
		expect(after.processedEvents).toBeGreaterThanOrEqual(1);
		expect(has((await dana.client.get('/dashboard')).text, '2 / 2')).toBe(true);
	});
});

describe('walkthrough 10-13: analytics, genuine recommendation, acceptance, schedule version', () => {
	it('seeds legitimate history, waits for the real pipeline, and /analytics shows real numbers + the cohort', async () => {
		const t0 = Date.now();
		walk = seed(dana, 'Evening walk');
		console.log(`[timing] seed_history took ${Math.round((Date.now() - t0) / 1000)} s`);
		const t = await backendToken(dana.email, dana.password);
		await eventually(
			async () => {
				const r = await backend<{
					version_scoped: { observation_window: { totals: { closed: number } } };
				}>('analytics', t, `/habits/${walk}/recommendation-input`);
				return r.status === 200 && r.body.version_scoped.observation_window.totals.closed >= 14;
			},
			'analytics projection of the seeded history',
			120_000,
			1500
		);
		await eventually(
			async () =>
				!(await backend<{ insufficient_cohort: boolean }>('analytics', t, '/cohort')).body
					.insufficient_cohort,
			'cohort available (3 contributors)',
			90_000,
			1500
		);
		const page = await dana.client.get(`/analytics?habit=${walk}`);
		expect(page.status).toBe(200);
		expect(textOf(page.text)).toContain('Evening walk');
		console.log(`[timing] seed + projection took ${Math.round((Date.now() - t0) / 1000)} s`);
	}, 600_000);
	it('an operator rebuild of the user from the authoritative snapshot reproduces the live projection', async () => {
		const t = await token(dana);
		const me = (await backend<{ id: string; tenant_id: string }>('user', t, '/users/me')).body;
		const flat = (
			v: unknown,
			prefix = '',
			out: Record<string, unknown> = {}
		): Record<string, unknown> => {
			if (v && typeof v === 'object') {
				for (const [k, x] of Object.entries(v as Record<string, unknown>))
					flat(x, `${prefix}.${k}`, out);
			} else out[prefix] = v;
			return out;
		};
		const diff = (x: unknown, y: unknown): string[] => {
			const fx = flat(x);
			const fy = flat(y);
			return [...new Set([...Object.keys(fx), ...Object.keys(fy)])]
				.filter((k) => JSON.stringify(fx[k]) !== JSON.stringify(fy[k]))
				.map((k) => `${k}: ${JSON.stringify(fx[k])} -> ${JSON.stringify(fy[k])}`);
		};
		const live = (await backend('analytics', t, `/habits/${walk}/summary`)).body;
		const r = spawnSync(
			'powershell.exe',
			[
				'-NoProfile',
				'-File',
				path.join(REPO, 'scripts/dev/analytics.ps1'),
				'rebuild',
				'-Tenant',
				me.tenant_id,
				'-User',
				me.id
			],
			{ encoding: 'utf8', timeout: 180_000 }
		);
		expect(r.status, (r.stderr || r.stdout).slice(-400)).toBe(0);
		const rebuilt = (await backend('analytics', t, `/habits/${walk}/summary`)).body;
		const changed = diff(live, rebuilt);
		console.log(
			`[rebuild] fields that differ after rebuild: ${changed.length ? changed.join(' | ') : 'none'}`
		);
		// Business figures must be reproduced exactly; only the freshness bookkeeping (revision counters, timestamps) may move.
		expect(changed.filter((c) => !c.startsWith('.freshness.'))).toEqual([]);
	}, 240_000);
	it('generates, explains and accepts an R1 recommendation: version 2 at the next local midnight', async () => {
		const t = await token(dana);
		await dana.client.post('/recommendations?/generate', { habit_id: walk });
		const rec = (
			await backend<{ id: string; rule: string; status: string; explanation: string }[]>(
				'recommendation',
				t,
				`/recommendations?habit_id=${walk}&status=ACTIVE`
			)
		).body.find((r) => r.rule === 'R1')!;
		expect(rec).toBeTruthy();
		expect(has((await dana.client.get('/recommendations')).text, 'Improve activity timing')).toBe(
			true
		);
		const acc = await dana.client.post('/recommendations?/accept', {
			recommendation_id: rec.id,
			habit_id: walk
		});
		expect(has(acc.text, /Schedule version 2/)).toBe(true);
		const habit = (
			await backend<{
				pending_schedule: {
					version_number: number;
					effective_from_utc: string;
					created_by_source: string;
				};
			}>('activity', t, `/habits/${walk}`)
		).body;
		expect(habit.pending_schedule.version_number).toBe(2);
		expect(habit.pending_schedule.created_by_source).toBe('RECOMMENDATION');
		const eff = Date.parse(habit.pending_schedule.effective_from_utc);
		expect(eff).toBeGreaterThan(Date.now());
		expect(eff - Date.now()).toBeLessThanOrEqual(25 * 3600 * 1000);
		const detail = await dana.client.get(`/activities/${walk}`);
		expect(has(detail.text, 'In force (v1)') && has(detail.text, 'Pending (v2)')).toBe(true);
	});
	it('keeps the demonstration repeatable: a second client without the cookie is refused', async () => {
		const anon = new Client();
		expect((await anon.get('/recommendations', { follow: false })).status).toBe(303);
	});
	it('no service, pipeline or frontend log contains the demo user password, session token, or the partner signing secret', () => {
		const dir = path.join(process.env.LOCALAPPDATA ?? '', 'NAGP-AWS', 'habitloop', 'logs');
		const needles: [string, string][] = [
			['password', dana.password],
			['session token', dana.client.cookie('hl_session') ?? ''],
			['signing secret', secret]
		];
		let scanned = 0;
		for (const f of fs
			.readdirSync(dir)
			.filter((n) => /^(svc|events|scheduler|frontend).*.log$/.test(n))) {
			const text = fs.readFileSync(path.join(dir, f), 'utf8');
			scanned += 1;
			for (const [label, v] of needles) {
				expect(v.length).toBeGreaterThan(16);
				expect(text.includes(v), `${f} contains the ${label}`).toBe(false);
			}
		}
		expect(scanned).toBeGreaterThanOrEqual(10);
	});
});
