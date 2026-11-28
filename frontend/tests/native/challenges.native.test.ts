import { describe, expect, it } from 'vitest';
import { backend, eventually, has, registerNewTenant, textOf, uniq, type Account } from './harness';
import {
	UUID_RE,
	addMember,
	createHabit,
	logVia,
	occurrenceOf,
	plusDays,
	today,
	token,
	userId
} from './flows';

interface ChallengeB {
	id: string;
	visibility: string;
	status: string;
	my_participation_status: string | null;
}
interface ProgressB {
	status: string;
	progress: number;
}
interface CommunityB {
	id: string;
	name: string;
	is_member: boolean;
	member_count: number;
}
interface InvB {
	id: string;
	challenge_id: string;
	status: string;
}

function challengeForm(over: Record<string, string> = {}): Record<string, string> {
	return {
		name: `Challenge ${uniq()}`,
		description: 'Native test challenge',
		visibility: 'PUBLIC',
		starts_on: today(),
		ends_on: plusDays(5),
		target_value: '3',
		...over
	};
}

async function createChallenge(a: Account, over: Record<string, string> = {}): Promise<string> {
	const r = await a.client.post('/challenges/new', challengeForm(over), { follow: false });
	const id = /\/challenges\/([0-9a-f-]{36})/.exec(r.headers.get('location') ?? '')?.[1];
	if (r.status !== 303 || !id) throw new Error(`challenge creation failed ${r.status}`);
	return id;
}

describe('communities', () => {
	it('create, join and leave through form actions', async () => {
		const admin = await registerNewTenant();
		const member = await addMember(admin);
		const name = `Runners ${uniq()}`;
		const created = await admin.client.post('/challenges?/createCommunity', {
			name,
			description: 'Morning runners',
			scope: 'feed'
		});
		expect(created.url).toMatch(/\/challenges\?scope=feed$/);
		expect(has(created.text, name)).toBe(true);

		const mt = await token(member);
		const list = (await backend<CommunityB[]>('challenge', mt, '/communities')).body;
		const c = list.find((x) => x.name === name)!;
		expect(c).toBeTruthy();
		expect(c.is_member).toBe(false);

		const joined = await member.client.post('/challenges?/joinCommunity', {
			community_id: c.id,
			scope: 'feed'
		});
		expect(joined.status).toBe(200);
		const after = (await backend<CommunityB[]>('challenge', mt, '/communities')).body.find(
			(x) => x.id === c.id
		)!;
		expect(after.is_member).toBe(true);
		expect(after.member_count).toBe(2);

		const left = await member.client.post('/challenges?/leaveCommunity', {
			community_id: c.id,
			scope: 'feed'
		});
		expect(left.status).toBe(200);
		expect(
			(await backend<CommunityB[]>('challenge', mt, '/communities')).body.find(
				(x) => x.id === c.id
			)!.is_member
		).toBe(false);
	});

	it('validates community input and malformed ids on the server', async () => {
		const a = await registerNewTenant();
		const bad = await a.client.post('/challenges?/createCommunity', { name: 'x' });
		expect(bad.status).toBe(422);
		const badId = await a.client.post('/challenges?/joinCommunity', { community_id: 'nope' });
		expect(badId.status).toBe(422);
	});

	it('a community of another tenant is not joinable (404, never 500)', async () => {
		const a = await registerNewTenant();
		const b = await registerNewTenant();
		const name = `Private ${uniq()}`;
		await a.client.post('/challenges?/createCommunity', { name });
		const c = (await backend<CommunityB[]>('challenge', await token(a), '/communities')).body.find(
			(x) => x.name === name
		)!;
		const r = await b.client.post('/challenges?/joinCommunity', { community_id: c.id });
		expect([403, 404]).toContain(r.status);
	});
});

describe('challenge creation and visibility', () => {
	it('creates PUBLIC and PRIVATE challenges (PRG to the detail page)', async () => {
		const a = await registerNewTenant();
		const pub = await createChallenge(a, { name: 'Public push', visibility: 'PUBLIC' });
		const priv = await createChallenge(a, { name: 'Private push', visibility: 'PRIVATE' });
		const page = await a.client.get(`/challenges/${priv}`);
		expect(page.status).toBe(200);
		expect(has(page.text, 'Private push')).toBe(true);
		const t = await token(a);
		expect((await backend<ChallengeB>('challenge', t, `/challenges/${pub}`)).body.visibility).toBe(
			'PUBLIC'
		);
		expect((await backend<ChallengeB>('challenge', t, `/challenges/${priv}`)).body.visibility).toBe(
			'PRIVATE'
		);
	});

	it.each([
		['end before start', { starts_on: plusDays(3), ends_on: today() }, /must not be before/],
		['target zero', { target_value: '0' }, /whole number from 1 to 1000/],
		['target too large', { target_value: '1001' }, /whole number from 1 to 1000/],
		['short name', { name: 'ab' }, /at least 3 characters/],
		['bad date', { starts_on: '2026-13-40' }, /Enter a start date/]
	])('rejects %s with a field error (422)', async (_l, over, msg) => {
		const a = await registerNewTenant();
		const r = await a.client.post('/challenges/new', challengeForm(over));
		expect(r.status).toBe(422);
		expect(textOf(r.text)).toMatch(msg);
	});

	it('public challenges are discoverable from another tenant; private ones are not (404)', async () => {
		const a = await registerNewTenant();
		const b = await registerNewTenant();
		const pubName = `Open ${uniq()}`;
		const privName = `Secret ${uniq()}`;
		const pub = await createChallenge(a, { name: pubName, visibility: 'PUBLIC' });
		const priv = await createChallenge(a, { name: privName, visibility: 'PRIVATE' });
		const feed = await b.client.get('/challenges?scope=public');
		expect(has(feed.text, pubName)).toBe(true);
		expect(has(feed.text, privName)).toBe(false);
		expect((await b.client.get(`/challenges/${pub}`)).status).toBe(200);
		const hidden = await b.client.get(`/challenges/${priv}`);
		expect(hidden.status).toBe(404);
		expect(has(hidden.text, privName)).toBe(false);
		for (const scope of ['feed', 'mine']) {
			expect(has((await b.client.get(`/challenges?scope=${scope}`)).text, privName)).toBe(false);
		}
	});

	it('an unknown scope falls back safely', async () => {
		const a = await registerNewTenant();
		const r = await a.client.get('/challenges?scope=../../x');
		expect(r.status).toBe(200);
	});
});

describe('joining, leaderboard privacy, completion', () => {
	it('joins with an owned active habit; a foreign habit is refused', async () => {
		const a = await registerNewTenant();
		const b = await registerNewTenant();
		const ch = await createChallenge(a);
		const mine = await createHabit(a, { name: 'Mine' });
		const theirs = await createHabit(b, { name: 'Theirs' });

		const refused = await a.client.post(`/challenges/${ch}?/join`, { habit_id: theirs });
		expect([403, 404, 409, 422]).toContain(refused.status);
		expect(refused.status).not.toBe(500);
		const at = await token(a);
		expect((await backend<ProgressB>('challenge', at, `/challenges/${ch}/progress`)).status).toBe(
			404
		);

		const ok = await a.client.post(`/challenges/${ch}?/join`, { habit_id: mine });
		expect(ok.status).toBe(200);
		expect(ok.url).toMatch(new RegExp(`/challenges/${ch}$`));
		const p = (await backend<ProgressB>('challenge', at, `/challenges/${ch}/progress`)).body;
		expect(p.status).toBe('ACTIVE');
		expect(has(ok.text, 'cannot rejoin')).toBe(true);
	});

	it('leaderboard shows aliases, rank and progress only: nothing identifying about other participants', async () => {
		const a = await registerNewTenant({ name: 'Alice Alpha' });
		const b = await registerNewTenant({ name: 'Zed Zebra' });
		const ch = await createChallenge(a, { name: 'Board test' });
		await a.client.post(`/challenges/${ch}?/join`, { habit_id: await createHabit(a) });
		const bHabit = await createHabit(b, { name: 'Zed habit' });
		await b.client.post(`/challenges/${ch}?/join`, { habit_id: bHabit });

		const bt = await token(b);
		const bMe = (await backend<{ id: string; tenant_id: string }>('user', bt, '/users/me')).body;
		const page = await a.client.get(`/challenges/${ch}`);
		expect(page.status).toBe(200);
		expect(has(page.text, 'Leaderboard')).toBe(true);
		const html = page.text;
		for (const secret of [b.email, bMe.id, bMe.tenant_id, bHabit, 'Zed habit']) {
			expect(html.includes(secret), `leaked ${secret}`).toBe(false);
		}
		const bt2 = (
			await backend<ProgressB & { participation_id: string }>(
				'challenge',
				bt,
				`/challenges/${ch}/progress`
			)
		).body;
		expect(html.includes(bt2.participation_id)).toBe(false);
		// Every UUID on the page is the challenge itself or the viewer's own artefacts: never B's.
		const ids = new Set((html.match(UUID_RE) ?? []).map((x) => x.toLowerCase()));
		for (const x of [bMe.id, bMe.tenant_id, bHabit]) expect(ids.has(x)).toBe(false);
		const board = (
			await backend<{ alias: string; is_me: boolean }[]>(
				'challenge',
				await token(a),
				`/challenges/${ch}/leaderboard`
			)
		).body;
		expect(board).toHaveLength(2);
		expect(board.filter((e) => e.is_me)).toHaveLength(1);
		const other = board.find((e) => !e.is_me)!;
		// Observed design: the public alias IS the participant's display name (snapshotted at join); nothing else is exposed.
		expect(other.alias).toBe('Zed Zebra');
	});

	it('reaching the target shows COMPLETED participation (not an occurrence state)', async () => {
		const a = await registerNewTenant();
		const habit = await createHabit(a, { name: 'One and done' });
		const ch = await createChallenge(a, {
			name: 'One day',
			target_value: '1',
			ends_on: plusDays(3)
		});
		await a.client.post(`/challenges/${ch}?/join`, { habit_id: habit });
		const occ = await occurrenceOf(a, habit);
		await logVia(a, habit, occ.id);

		const t = await token(a);
		const done = await eventually(
			async () => {
				const p = (await backend<ProgressB>('challenge', t, `/challenges/${ch}/progress`)).body;
				return p.status === 'COMPLETED' ? p : false;
			},
			'participation COMPLETED in the Challenge Service',
			60000
		);
		expect(done.progress).toBeGreaterThanOrEqual(1);
		const page = await eventually(async () => {
			const r = await a.client.get(`/challenges/${ch}`);
			return has(r.text, 'Completed') ? r : false;
		}, 'challenge page shows Completed');
		expect(has(page.text, '1 of 1')).toBe(true);
		// The occurrence itself is DONE, never COMPLETED.
		expect((await occurrenceOf(a, habit)).status).toBe('DONE');
		expect(textOf((await a.client.get('/dashboard')).text)).not.toMatch(/COMPLETED/);
	});

	it('leaving is final: no join form is offered afterwards and a rejoin attempt is refused', async () => {
		const a = await registerNewTenant();
		const habit = await createHabit(a);
		const ch = await createChallenge(a);
		await a.client.post(`/challenges/${ch}?/join`, { habit_id: habit });
		const noConfirm = await a.client.post(`/challenges/${ch}?/leave`, {});
		expect(noConfirm.status).toBe(422);
		const left = await a.client.post(`/challenges/${ch}?/leave`, { confirm: 'yes' });
		expect(left.status).toBe(200);
		const t = await token(a);
		expect(
			(await backend<ProgressB>('challenge', t, `/challenges/${ch}/progress`)).body.status
		).toBe('LEFT');
		expect(left.text.includes('?/join')).toBe(false);
		const again = await a.client.post(`/challenges/${ch}?/join`, { habit_id: habit });
		expect([403, 409, 422]).toContain(again.status);
		expect(
			(await backend<ProgressB>('challenge', t, `/challenges/${ch}/progress`)).body.status
		).toBe('LEFT');
	});

	it('only the owner can cancel', async () => {
		const owner = await registerNewTenant();
		const member = await addMember(owner);
		const other = await registerNewTenant();
		const ch = await createChallenge(owner, { name: 'To cancel' });
		for (const who of [member, other]) {
			const r = await who.client.post(`/challenges/${ch}?/cancel`, { confirm: 'yes' });
			expect([403, 404, 409]).toContain(r.status);
		}
		const ot = await token(owner);
		expect((await backend<ChallengeB>('challenge', ot, `/challenges/${ch}`)).body.status).toBe(
			'ACTIVE'
		);
		const ok = await owner.client.post(`/challenges/${ch}?/cancel`, { confirm: 'yes' });
		expect(ok.status).toBe(200);
		expect((await backend<ChallengeB>('challenge', ot, `/challenges/${ch}`)).body.status).toBe(
			'CANCELLED'
		);
	});
});

describe('invitations', () => {
	async function invited() {
		const admin = await registerNewTenant({ name: 'Admin Anna' });
		const member = await addMember(admin, 'Member Max');
		const stranger = await registerNewTenant();
		const name = `Invite-only ${uniq()}`;
		const ch = await createChallenge(admin, { name, visibility: 'PRIVATE' });
		const memberId = await userId(member);
		const inv = await admin.client.post(`/challenges/${ch}?/invite`, { invitee_user_id: memberId });
		return { admin, member, stranger, name, ch, inv };
	}

	it('invitee sees a pending invitation, accepts with an own habit and is redirected to the challenge', async () => {
		const { member, name, ch, inv } = await invited();
		expect(inv.status).toBe(200);
		const page = await member.client.get('/invitations');
		expect(has(page.text, name)).toBe(true);
		const dash = await member.client.get('/dashboard');
		expect(has(dash.text, /1\s*pending invitations/)).toBe(true);

		const mt = await token(member);
		const list = (await backend<InvB[]>('challenge', mt, '/invitations')).body;
		const inviteId = list.find((i) => i.challenge_id === ch)!.id;
		const habit = await createHabit(member, { name: 'Member habit' });
		const acc = await member.client.post('/invitations?/accept', {
			invitation_id: inviteId,
			habit_id: habit
		});
		expect(acc.hops[0][0]).toBe(303);
		expect(acc.url).toMatch(new RegExp(`/challenges/${ch}$`));
		expect(acc.status).toBe(200);
		expect(
			(await backend<ProgressB>('challenge', mt, `/challenges/${ch}/progress`)).body.status
		).toBe('ACTIVE');

		// Accepting again is a friendly conflict, not an error page.
		const dup = await member.client.post('/invitations?/accept', {
			invitation_id: inviteId,
			habit_id: habit
		});
		expect([404, 409, 410]).toContain(dup.status);
		expect(dup.text).not.toMatch(/Traceback|psycopg/i);
	});

	it('an invitation addressed to someone else cannot be accepted or declined by a third user', async () => {
		const { member, stranger, ch } = await invited();
		const mt = await token(member);
		const inviteId = (await backend<InvB[]>('challenge', mt, '/invitations')).body.find(
			(i) => i.challenge_id === ch
		)!.id;
		const sHabit = await createHabit(stranger);
		for (const path of ['/invitations?/accept', '/invitations?/decline']) {
			const r = await stranger.client.post(path, { invitation_id: inviteId, habit_id: sHabit });
			expect([403, 404, 409]).toContain(r.status);
		}
		const after = (await backend<InvB[]>('challenge', mt, '/invitations')).body.find(
			(i) => i.id === inviteId
		)!;
		expect(after.status).toBe('PENDING');
		expect(
			(await backend<ProgressB>('challenge', await token(stranger), `/challenges/${ch}/progress`))
				.status
		).toBe(404);
	});

	it('declining works, and malformed ids are validation errors', async () => {
		const { member, ch } = await invited();
		const mt = await token(member);
		const inviteId = (await backend<InvB[]>('challenge', mt, '/invitations')).body.find(
			(i) => i.challenge_id === ch
		)!.id;
		expect(
			(await member.client.post('/invitations?/accept', { invitation_id: 'x', habit_id: 'y' }))
				.status
		).toBe(422);
		const r = await member.client.post('/invitations?/decline', { invitation_id: inviteId });
		expect(r.status).toBe(200);
		const left = (await backend<InvB[]>('challenge', mt, '/invitations')).body.find(
			(i) => i.id === inviteId
		);
		// Decided invitations may drop out of the list; they are never PENDING any more.
		expect(left?.status ?? 'DECLINED').toBe('DECLINED');
	});

	it('a non-owner cannot invite people to the challenge', async () => {
		const { member, stranger, ch } = await invited();
		const sid = await userId(stranger);
		for (const who of [member, stranger]) {
			const r = await who.client.post(`/challenges/${ch}?/invite`, { invitee_user_id: sid });
			expect([403, 404, 409]).toContain(r.status);
		}
	});
});
