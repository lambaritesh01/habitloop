/** Minimal typed JSON client used by SvelteKit SERVER code to call the six backend services. */

export const SERVICE_SLUGS = [
	'user',
	'activity',
	'challenge',
	'integration',
	'analytics',
	'recommendation'
] as const;
export type ServiceSlug = (typeof SERVICE_SLUGS)[number];

export interface HealthLive {
	status: 'ok';
	service: ServiceSlug;
	version: string;
}
export interface HealthReady {
	status: 'ready' | 'not_ready';
	service: ServiceSlug;
	checks: Record<string, 'ok' | 'unavailable'>;
}
export interface Problem {
	type: string;
	title: string;
	status: number;
	detail?: string;
	/** Stable machine-readable error code (branch on this, show `detail`). */
	code?: string;
	correlation_id?: string;
}

export class ApiError extends Error {
	constructor(
		public readonly status: number,
		public readonly problem: Problem | null,
		message: string
	) {
		super(message);
		this.name = 'ApiError';
	}

	get code(): string | undefined {
		return this.problem?.code;
	}
}

export type FetchLike = (input: string, init?: RequestInit) => Promise<Response>;

export interface ApiClientOptions {
	baseUrl: string;
	fetch?: FetchLike;
	timeoutMs?: number;
}

export interface SendOptions {
	/** Query parameters; `undefined`/`null`/empty values are dropped. */
	query?: Record<string, string | number | boolean | null | undefined>;
	/** JSON body. */
	body?: unknown;
	/** Extra request headers (e.g. Idempotency-Key, X-Correlation-ID, Authorization). */
	headers?: Record<string, string>;
	/** Overrides the client's default timeout for this request. */
	timeoutMs?: number;
}

export type Method = 'GET' | 'POST' | 'PUT' | 'PATCH' | 'DELETE';

/** Minimal JSON client. Bearer tokens are passed per call by the server-side session layer. */
export function createApiClient(options: ApiClientOptions) {
	const doFetch: FetchLike = options.fetch ?? ((input, init) => fetch(input, init));
	const base = options.baseUrl.replace(/\/+$/, '');
	const defaultTimeout = options.timeoutMs ?? 4000;

	async function request<T>(method: Method, path: string, opts: SendOptions = {}): Promise<T> {
		const controller = new AbortController();
		const timer = setTimeout(() => controller.abort(), opts.timeoutMs ?? defaultTimeout);
		let url = `${base}${path}`;
		if (opts.query) {
			const qs = new URLSearchParams();
			for (const [k, v] of Object.entries(opts.query)) {
				if (v !== undefined && v !== null && v !== '') qs.set(k, String(v));
			}
			const s = qs.toString();
			if (s) url += `?${s}`;
		}
		const headers: Record<string, string> = { accept: 'application/json', ...opts.headers };
		let body: string | undefined;
		if (opts.body !== undefined) {
			body = JSON.stringify(opts.body);
			headers['content-type'] = 'application/json';
		}
		try {
			const res = await doFetch(url, { method, signal: controller.signal, headers, body });
			const text = await res.text();
			let parsed: unknown = null;
			if (text) {
				try {
					parsed = JSON.parse(text);
				} catch {
					parsed = null;
				}
			}
			if (!res.ok) {
				const problem = isProblem(parsed) ? parsed : null;
				throw new ApiError(res.status, problem, problem?.title ?? `HTTP ${res.status}`);
			}
			return parsed as T;
		} finally {
			clearTimeout(timer);
		}
	}

	return {
		request,
		get: <T>(path: string, opts?: SendOptions) => request<T>('GET', path, opts),
		post: <T>(path: string, opts?: SendOptions) => request<T>('POST', path, opts),
		put: <T>(path: string, opts?: SendOptions) => request<T>('PUT', path, opts),
		patch: <T>(path: string, opts?: SendOptions) => request<T>('PATCH', path, opts),
		health: {
			live: (slug: ServiceSlug) => request<HealthLive>('GET', `/api/${slug}/health/live`),
			/** Readiness returns 503 with a body when a dependency is down; surface it as data. */
			async ready(slug: ServiceSlug): Promise<HealthReady> {
				try {
					return await request<HealthReady>('GET', `/api/${slug}/health/ready`);
				} catch (e) {
					if (e instanceof ApiError && e.status === 503) {
						return { status: 'not_ready', service: slug, checks: {} };
					}
					throw e;
				}
			}
		}
	};
}

export type ApiClient = ReturnType<typeof createApiClient>;

function isProblem(v: unknown): v is Problem {
	return typeof v === 'object' && v !== null && 'title' in v && 'status' in v;
}
