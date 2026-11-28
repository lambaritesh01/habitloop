/** Shared multi-step flows for the native suites (all through the real frontend forms unless noted). */
import {
	Client,
	PASSWORD,
	backend,
	backendToken,
	inputValue,
	registerNewTenant,
	uniq,
	type Account
} from './harness';

export const UUID_RE = /[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}/gi;

export interface HabitOpts {
	name?: string;
	unit?: string;
	target?: string;
	frequency?: 'DAILY' | 'WEEKLY_DAYS';
	weekdays?: string[];
	tz?: string;
	start?: string;
	end?: string;
}

export function habitForm(o: HabitOpts = {}): Record<string, string | string[]> {
	return {
		name: o.name ?? 'Native habit',
		unit: o.unit ?? 'times',
		target_value: o.target ?? '1',
		frequency: o.frequency ?? 'DAILY',
		...(o.weekdays ? { weekdays: o.weekdays } : {}),
		timezone: o.tz ?? 'Europe/Berlin',
		window_start: o.start ?? '00:00',
		window_end: o.end ?? '23:59'
	};
}

/** Create a habit through the real form action; returns its id (from the PRG redirect). */
export async function createHabit(a: Account, o: HabitOpts = {}): Promise<string> {
	const r = await a.client.post('/activities/new?/create', habitForm(o), { follow: false });
	const loc = r.headers.get('location') ?? '';
	const id = /\/activities\/([0-9a-f-]{36})/.exec(loc)?.[1];
	if (r.status !== 303 || !id) throw new Error(`habit creation failed: ${r.status} ${loc}`);
	return id;
}

export async function token(a: Account): Promise<string> {
	return backendToken(a.email, a.password);
}

export interface Occ {
	id: string;
	habit_id: string;
	status: string;
	local_date: string;
	window_start_utc: string;
}

export async function todayOccurrences(a: Account): Promise<Occ[]> {
	const t = await token(a);
	return (await backend<Occ[]>('activity', t, '/occurrences/today')).body;
}

export async function occurrenceOf(a: Account, habitId: string): Promise<Occ> {
	const o = (await todayOccurrences(a)).find((x) => x.habit_id === habitId);
	if (!o) throw new Error('no occurrence today for habit');
	return o;
}

/** Fresh idempotency key as rendered into the dashboard forms. */
export async function dashboardKey(a: Account): Promise<string> {
	const r = await a.client.get('/dashboard');
	const key = inputValue(r.text, 'key');
	if (!key) throw new Error('no key field on the dashboard (no open occurrence?)');
	return key;
}

export async function logVia(
	a: Account,
	habitId: string,
	occId: string,
	extra: Record<string, string> = {},
	key?: string
) {
	const k = key ?? (await dashboardKey(a));
	return a.client.post('/dashboard?/log', {
		habit_id: habitId,
		occurrence_id: occId,
		key: k,
		...extra
	});
}

/** A second person in the SAME tenant (admin invites through /profile, member registers with the token). */
export async function addMember(admin: Account, name = 'Member Max'): Promise<Account> {
	const created = await admin.client.post('/profile?/invite', {});
	const tok = /Token:\s*<code[^>]*>([^<]+)<\/code>/.exec(created.text)?.[1];
	if (!tok) throw new Error('no invitation token rendered');
	const client = new Client();
	const tag = uniq();
	const pw = PASSWORD();
	const res = await client.post('/register', {
		mode: 'join',
		invite_token: tok,
		display_name: name,
		email: `${tag}@example.test`,
		password: pw,
		password_confirm: pw,
		timezone: 'Europe/Berlin'
	});
	if (!/onboarding/.test(res.url)) throw new Error(`member registration failed ${res.status}`);
	return { email: `${tag}@example.test`, password: pw, name, client };
}

export async function userId(a: Account): Promise<string> {
	const t = await token(a);
	return (await backend<{ id: string }>('user', t, '/users/me')).body.id;
}

export { registerNewTenant };

export function today(): string {
	return new Date().toISOString().slice(0, 10);
}
export function plusDays(n: number): string {
	return new Date(Date.now() + n * 86400000).toISOString().slice(0, 10);
}
