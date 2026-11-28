import { describe, expect, it } from 'vitest';
import { backend, has, registerNewTenant, uniq } from './harness';
import { addMember, createHabit, occurrenceOf, plusDays, today, token, userId } from './flows';

/**
 * Phase 5: authorization boundaries asserted directly against the backend services AND through the BFF, including the
 * case the earlier suites did not name: a TENANT ADMINISTRATOR reaching for a member's private data. Also the public
 * leaderboard data-minimisation decision (display name = public alias; alias, progress and rank only).
 */
describe('a tenant administrator cannot read or act on a member’s private data', () => {
	it('habit, occurrences, analytics, recommendations and logging are refused across services and in the UI', async () => {
		const admin = await registerNewTenant({ name: 'Admin Ada' });
		const member = await addMember(admin, 'Member Max');
		const theirs = await createHabit(member, {
			name: 'Max private habit',
			unit: 'times',
			target: '1'
		});
		const occ = await occurrenceOf(member, theirs);
		const at = await token(admin);
		const mt = await token(member);
		expect((await backend('activity', mt, `/habits/${theirs}`)).status).toBe(200); // control: the owner can

		for (const [svc, path] of [
			['activity', `/habits/${theirs}`],
			['activity', `/habits/${theirs}/occurrences?from=${today()}&to=${today()}`],
			['activity', `/habits/${theirs}/logs`],
			['activity', `/habits/${theirs}/schedule-versions`],
			['analytics', `/habits/${theirs}/summary`],
			['analytics', `/habits/${theirs}/timing-profile`],
			['analytics', `/habits/${theirs}/recommendation-input`],
			['recommendation', `/recommendations?habit_id=${theirs}`]
		] as const) {
			const r = await backend<unknown>(svc, at, path);
			if (svc === 'recommendation') {
				// A filtered list answers 200 with NO rows (nothing of the owner's is visible); anything else is refused.
				if (r.status === 200) expect(r.body).toEqual([]);
				else expect([403, 404]).toContain(r.status);
				continue;
			}
			expect([403, 404], `${svc} ${path} -> ${r.status}`).toContain(r.status);
		}
		const list = await backend<unknown[]>(
			'recommendation',
			at,
			`/recommendations?habit_id=${theirs}`
		);
		if (list.status === 200) expect(list.body).toHaveLength(0);
		const adminOcc = await backend<{ habit_id: string }[]>('activity', at, '/occurrences/today');
		expect(adminOcc.body.map((o) => o.habit_id)).not.toContain(theirs);

		const page = await admin.client.get(`/activities/${theirs}`);
		expect(page.status).toBe(404);
		expect(has((await admin.client.get('/activities')).text, 'Max private habit')).toBe(false);
		expect(
			has((await admin.client.get(`/analytics?habit=${theirs}`)).text, 'Max private habit')
		).toBe(false);
		const log = await admin.client.post('/dashboard?/log', {
			habit_id: theirs,
			occurrence_id: occ.id,
			key: `fe-${uniq('k')}-${occ.id}`.slice(0, 40)
		});
		expect(log.status).not.toBe(500);
		expect((await occurrenceOf(member, theirs)).status).toBe('OPEN'); // nothing changed
		const gen = await admin.client.post('/recommendations?/generate', { habit_id: theirs });
		expect(gen.status).not.toBe(500);
		// Admin-only rights stay admin-only: the member cannot read the invitation / member lists.
		expect((await backend('user', mt, '/invitations')).status).toBeGreaterThanOrEqual(403);
	});
});

describe('public leaderboard: the user-controlled display name is the alias, nothing more is exposed', () => {
	it('exposes exactly rank, alias, progress and is_me; no email, tenant or user identifiers', async () => {
		const owner = await registerNewTenant({ name: 'Owner Olga' });
		const other = await registerNewTenant({ name: 'Visible Vera', tenant: 'Other Org' });
		const oh = await createHabit(owner, { name: 'Owner habit' });
		const vh = await createHabit(other, { name: 'Vera private habit name' });
		const r = await owner.client.post(
			'/challenges/new',
			{
				name: 'Public board',
				description: 'privacy',
				visibility: 'PUBLIC',
				starts_on: today(),
				ends_on: plusDays(3),
				target_value: '2'
			},
			{ follow: false }
		);
		const id = /\/challenges\/([0-9a-f-]{36})/.exec(r.headers.get('location') ?? '')![1];
		await owner.client.post(`/challenges/${id}?/join`, { habit_id: oh });
		// Joining form tells the user that the display name becomes public (UI decision, Phase 5).
		const joinPage = await other.client.get(`/challenges/${id}`);
		expect(has(joinPage.text, 'Visible Vera')).toBe(true);
		expect(
			has(joinPage.text, 'will be visible to everyone who can see this public challenge')
		).toBe(true);
		await other.client.post(`/challenges/${id}?/join`, { habit_id: vh });

		const ot = await token(owner);
		const lb = await backend<Record<string, unknown>[]>(
			'challenge',
			ot,
			`/challenges/${id}/leaderboard`
		);
		expect(lb.status).toBe(200);
		expect(lb.body.length).toBeGreaterThanOrEqual(2);
		for (const row of lb.body)
			expect(Object.keys(row).sort()).toEqual(['alias', 'is_me', 'progress', 'rank']);
		expect(lb.body.map((x) => x.alias)).toContain('Visible Vera');
		const blob = JSON.stringify(lb.body) + (await owner.client.get(`/challenges/${id}`)).text;
		for (const secret of [
			other.email,
			await userId(other),
			'Vera private habit name',
			'Other Org'
		]) {
			expect(blob.includes(secret), `leaked ${secret.slice(0, 6)}…`).toBe(false);
		}
	});
});
