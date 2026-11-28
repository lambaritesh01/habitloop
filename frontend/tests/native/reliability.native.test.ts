import { spawnSync } from 'node:child_process';
import path from 'node:path';
import { afterAll, describe, expect, it } from 'vitest';
import { backend, eventually, has, registerNewTenant } from './harness';
import { createHabit, logVia, occurrenceOf, plusDays, today, token } from './flows';

/**
 * Reliability against the REAL running stack: an event-pipeline outage (the relay/worker/consumer loops stopped through
 * their own pid-file script), then recovery with nothing lost and nothing duplicated. Local at-least-once delivery only:
 * this says nothing about EventBridge/SQS/Lambda in AWS. (Analytics rebuild recovery is exercised in the walkthrough file
 * on the seeded history.)
 */
const REPO = path.resolve(__dirname, '../../..');

function events(action: 'stop' | 'start'): void {
	const args = ['-NoProfile', '-File', path.join(REPO, 'scripts/dev/events.ps1'), action];
	if (action === 'start') args.push('-Interval', '1');
	const r = spawnSync('powershell.exe', args, { encoding: 'utf8', timeout: 120_000 });
	if (r.status !== 0)
		throw new Error(`events ${action} failed: ${(r.stderr || r.stdout).slice(-400)}`);
}

afterAll(() => events('start')); // never leave the pipeline stopped (idempotent: already running is fine)

interface AnalyticsChallenge {
	me: { status: string; progress: number } | null;
}

describe('pipeline outage and recovery (Activity outbox -> relay -> Challenge worker / Analytics consumer)', () => {
	it('keeps authoritative state during the outage and converges after restart without loss or duplicates', async () => {
		const a = await registerNewTenant();
		const habit = await createHabit(a, { name: 'Outage habit', unit: 'times', target: '1' });
		const ch = await a.client.post(
			'/challenges/new',
			{
				name: 'Outage challenge',
				description: 'reliability',
				visibility: 'PRIVATE',
				starts_on: today(),
				ends_on: plusDays(3),
				target_value: '1'
			},
			{ follow: false }
		);
		const challenge = /\/challenges\/([0-9a-f-]{36})/.exec(ch.headers.get('location') ?? '')![1];
		await a.client.post(`/challenges/${challenge}?/join`, { habit_id: habit });
		const t = await token(a);
		const analytics = async () =>
			await backend<AnalyticsChallenge>('analytics', t, `/challenges/${challenge}/progress`);
		// Precondition: the join has been projected into Analytics (pipeline healthy) with zero progress.
		await eventually(
			async () => {
				const r = await analytics();
				return r.status === 200 && r.body.me?.progress === 0;
			},
			'join projected into Analytics',
			60_000,
			1000
		);

		events('stop'); // the pipeline is down: nothing is relayed, projected or reconciled
		try {
			const occ = await occurrenceOf(a, habit);
			await logVia(a, habit, occ.id);
			// Activity (authoritative) is immediately correct ...
			expect((await occurrenceOf(a, habit)).status).toBe('DONE');
			// ... the downstream views have not moved (observed over a window longer than the loop interval).
			await new Promise((r) => setTimeout(r, 6000));
			const progress = (
				await backend<{ status: string }>('challenge', t, `/challenges/${challenge}/progress`)
			).body;
			expect(progress.status).not.toBe('COMPLETED');
			expect((await analytics()).body.me?.progress).toBe(0);
			// The dashboard still renders from authoritative Activity state while the projection lags.
			expect(has((await a.client.get('/dashboard')).text, '1 / 1')).toBe(true);
		} finally {
			events('start');
		}

		await eventually(
			async () =>
				(await backend<{ status: string }>('challenge', t, `/challenges/${challenge}/progress`))
					.body.status === 'COMPLETED',
			'Challenge progress reconciled after the outage',
			90_000,
			1500
		);
		const caught = await eventually(
			async () => {
				const me = (await analytics()).body.me;
				return me && me.progress >= 1 ? me : false;
			},
			'Analytics projection caught up',
			90_000,
			1500
		);
		expect(caught.progress).toBe(1);
		// Exactly one log: the backlog was applied once (at-least-once delivery + idempotent consumers).
		expect((await backend<unknown[]>('activity', t, `/habits/${habit}/logs`)).body).toHaveLength(1);
	}, 400_000);
});
