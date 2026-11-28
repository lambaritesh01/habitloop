/**
 * Native HTTP harness: drives the REAL running SvelteKit server (and, as a test oracle, the real
 * backend services) over HTTP with a cookie-aware client. No browser, no JavaScript execution:
 * every form is submitted the way a browser submits a plain HTML form with scripting disabled
 * (urlencoded POST, `Origin` header, `Accept: text/html`). This proves server-side behaviour;
 * it does NOT prove visual rendering, hydration or client-side enhancement (that needs Playwright).
 */
import crypto from 'node:crypto';

export const BASE = process.env.HL_FRONTEND_URL ?? 'http://127.0.0.1:3000';
export const ORIGIN = new URL(BASE).origin;
export const SERVICES = {
	user: 'http://127.0.0.1:8001',
	activity: 'http://127.0.0.1:8002',
	challenge: 'http://127.0.0.1:8003',
	integration: 'http://127.0.0.1:8004',
	analytics: 'http://127.0.0.1:8005',
	recommendation: 'http://127.0.0.1:8006'
} as const;

export interface Res {
	status: number;
	headers: Headers;
	text: string;
	/** Final URL after following redirects. */
	url: string;
	/** Redirect hops: [status, location]. */
	hops: [number, string][];
}

export type FormFields = Record<string, string | string[]> | [string, string][];

function toParams(fields: FormFields): URLSearchParams {
	const p = new URLSearchParams();
	if (Array.isArray(fields)) for (const [k, v] of fields) p.append(k, v);
	else
		for (const [k, v] of Object.entries(fields))
			for (const x of Array.isArray(v) ? v : [v]) p.append(k, x);
	return p;
}

/** A minimal cookie jar + redirect-following HTTP client (one per simulated browser profile). */
export class Client {
	private jar = new Map<string, string>();
	/** Every Set-Cookie header line seen (for attribute assertions). */
	readonly setCookieLog: string[] = [];

	constructor(public readonly base = BASE) {}

	cookie(name: string): string | undefined {
		return this.jar.get(name);
	}
	cookieHeader(): string {
		return [...this.jar].map(([k, v]) => `${k}=${v}`).join('; ');
	}
	dropCookie(name: string): void {
		this.jar.delete(name);
	}
	setCookie(name: string, value: string): void {
		this.jar.set(name, value);
	}

	private absorb(headers: Headers): void {
		for (const line of headers.getSetCookie()) {
			this.setCookieLog.push(line);
			const [pair, ...attrs] = line.split(';');
			const eq = pair.indexOf('=');
			const name = pair.slice(0, eq).trim();
			const value = pair.slice(eq + 1).trim();
			const expired =
				attrs.some((a) => /^\s*max-age=0\s*$/i.test(a)) ||
				attrs.some((a) => /^\s*expires=.*1970/i.test(a));
			if (expired || value === '') this.jar.delete(name);
			else this.jar.set(name, value);
		}
	}

	async request(
		method: string,
		path: string,
		opts: {
			body?: string;
			headers?: Record<string, string>;
			follow?: boolean;
			maxHops?: number;
		} = {}
	): Promise<Res> {
		const hops: [number, string][] = [];
		let url = path.startsWith('http') ? path : `${this.base}${path}`;
		let m = method;
		let body = opts.body;
		let headers: Record<string, string> = {
			accept: 'text/html,application/xhtml+xml',
			...opts.headers
		};
		for (let i = 0; i <= (opts.maxHops ?? 8); i++) {
			const cookie = this.cookieHeader();
			const res = await fetch(url, {
				method: m,
				body,
				redirect: 'manual',
				headers: { ...headers, ...(cookie ? { cookie } : {}) }
			});
			this.absorb(res.headers);
			const text = await res.text();
			const loc = res.headers.get('location');
			if (opts.follow !== false && res.status >= 300 && res.status < 400 && loc) {
				hops.push([res.status, loc]);
				url = new URL(loc, url).toString();
				m = 'GET';
				body = undefined;
				headers = { accept: headers.accept };
				continue;
			}
			return { status: res.status, headers: res.headers, text, url, hops };
		}
		throw new Error(`too many redirects from ${path}`);
	}

	get(
		path: string,
		opts: { follow?: boolean; headers?: Record<string, string> } = {}
	): Promise<Res> {
		return this.request('GET', path, opts);
	}

	/** Submit a form like a browser without JavaScript (urlencoded, same-origin `Origin`). */
	post(
		path: string,
		fields: FormFields,
		opts: { follow?: boolean; origin?: string | null; headers?: Record<string, string> } = {}
	): Promise<Res> {
		const headers: Record<string, string> = {
			'content-type': 'application/x-www-form-urlencoded',
			...(opts.origin === null ? {} : { origin: opts.origin ?? ORIGIN }),
			...opts.headers
		};
		return this.request('POST', path, {
			body: toParams(fields).toString(),
			headers,
			follow: opts.follow
		});
	}

	/** JSON GET like the bounded pollers (Accept: application/json). */
	async json<T = unknown>(path: string): Promise<{ status: number; body: T | null; res: Res }> {
		const res = await this.request('GET', path, {
			headers: { accept: 'application/json' },
			follow: false
		});
		let body: T | null;
		try {
			body = JSON.parse(res.text) as T;
		} catch {
			body = null;
		}
		return { status: res.status, body, res };
	}
}

// ---- HTML helpers ---------------------------------------------------------------------------------
/** Value of the first `<input name="NAME" value="...">`. */
export function inputValue(html: string, name: string): string | undefined {
	const re = new RegExp(`<input[^>]*name="${name}"[^>]*value="([^"]*)"`, 'i');
	const re2 = new RegExp(`<input[^>]*value="([^"]*)"[^>]*name="${name}"`, 'i');
	return re.exec(html)?.[1] ?? re2.exec(html)?.[1];
}
export function textOf(html: string): string {
	return html
		.replace(/<script[\s\S]*?<\/script>/gi, '')
		.replace(/<style[\s\S]*?<\/style>/gi, '')
		.replace(/<[^>]+>/g, ' ')
		.replace(/&amp;/g, '&')
		.replace(/&#39;/g, "'")
		.replace(/&quot;/g, '"')
		.replace(/\s+/g, ' ');
}
export const has = (html: string, needle: string | RegExp): boolean =>
	typeof needle === 'string' ? textOf(html).includes(needle) : needle.test(textOf(html));

// ---- Identities and direct backend access (test oracle) ---------------------------------------------
export const uniq = (p = 't') =>
	`${p}${Date.now().toString(36)}${crypto.randomBytes(3).toString('hex')}`;
export const PASSWORD = () => `Np-${crypto.randomBytes(12).toString('base64url')}`;

export interface Account {
	email: string;
	password: string;
	name: string;
	client: Client;
}

export async function registerNewTenant(
	opts: { name?: string; tenant?: string; tz?: string } = {}
): Promise<Account> {
	const client = new Client();
	const tag = uniq();
	const acct: Account = {
		email: `${tag}@example.test`,
		password: PASSWORD(),
		name: opts.name ?? `User ${tag}`.slice(0, 30),
		client
	};
	const res = await client.post('/register', {
		mode: 'create',
		tenant_name: opts.tenant ?? `Org ${tag}`,
		display_name: acct.name,
		email: acct.email,
		password: acct.password,
		password_confirm: acct.password,
		timezone: opts.tz ?? 'Europe/Berlin'
	});
	if (!/\/onboarding/.test(res.url) || res.status !== 200)
		throw new Error(`registration failed: ${res.status} ${res.url}`);
	return acct;
}

export async function login(acct: Account, client = new Client()): Promise<Client> {
	const res = await client.post('/login', { email: acct.email, password: acct.password });
	if (res.status !== 200 || !/dashboard|onboarding/.test(res.url))
		throw new Error(`login failed: ${res.status} ${res.url}`);
	return client;
}

/** Direct backend login (oracle only: used to read state independent of the frontend). */
export async function backendToken(email: string, password: string): Promise<string> {
	const r = await fetch(`${SERVICES.user}/api/user/v1/auth/login`, {
		method: 'POST',
		headers: { 'content-type': 'application/json' },
		body: JSON.stringify({ email, password })
	});
	if (!r.ok) throw new Error(`backend login ${r.status}`);
	return ((await r.json()) as { access_token: string }).access_token;
}

export async function backend<T = unknown>(
	service: keyof typeof SERVICES,
	token: string,
	path: string,
	init: { method?: string; body?: unknown; headers?: Record<string, string> } = {}
): Promise<{ status: number; body: T }> {
	const r = await fetch(`${SERVICES[service]}/api/${service}/v1${path}`, {
		method: init.method ?? 'GET',
		headers: {
			authorization: `Bearer ${token}`,
			'content-type': 'application/json',
			...init.headers
		},
		body: init.body === undefined ? undefined : JSON.stringify(init.body)
	});
	const text = await r.text();
	return { status: r.status, body: (text ? JSON.parse(text) : null) as T };
}

/** Wait until `fn` returns a truthy value (polling the REAL backend; no fixed sleeps that change data). */
export async function eventually<T>(
	fn: () => Promise<T | false | null | undefined>,
	label: string,
	timeoutMs = 45000,
	everyMs = 750
): Promise<T> {
	const end = Date.now() + timeoutMs;
	let last: unknown;
	while (Date.now() < end) {
		try {
			const v = await fn();
			if (v) return v;
		} catch (e) {
			last = e;
		}
		await new Promise((r) => setTimeout(r, everyMs));
	}
	throw new Error(`timed out waiting for: ${label}${last ? ` (${String(last)})` : ''}`);
}

/** Simulated wearable partner: signs a request per the documented hmac-sha256-v1 scheme (authenticated ingestion). */
export async function sendSimulatedEvent(opts: {
	keyId: string;
	secret: string;
	value: number;
	unit: string;
	eventId?: string;
	/** Fix the event time so a duplicate resend is byte-identical (idempotent). */
	occurredAt?: string;
}): Promise<{ status: number; body: unknown }> {
	const body = JSON.stringify({
		event_id: opts.eventId ?? `native-${crypto.randomBytes(6).toString('hex')}`,
		event_type: 'activity.recorded',
		value: opts.value,
		unit: opts.unit,
		occurred_at: opts.occurredAt ?? new Date().toISOString()
	});
	const ts = String(Math.floor(Date.now() / 1000));
	const sig = crypto.createHmac('sha256', opts.secret).update(`v1:${ts}.${body}`).digest('hex');
	const r = await fetch(
		`${SERVICES.integration}/api/integration/v1/partners/habitloop-connect/events`,
		{
			method: 'POST',
			headers: {
				'content-type': 'application/json',
				'x-hl-key-id': opts.keyId,
				'x-hl-timestamp': ts,
				'x-hl-signature': `v1=${sig}`
			},
			body
		}
	);
	return { status: r.status, body: await r.json().catch(() => null) };
}
