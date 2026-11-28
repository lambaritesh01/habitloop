import { fail, redirect, type RequestEvent } from '@sveltejs/kit';
import { ApiError } from '$lib/api/client';
import { describeError, type ErrorView } from '$lib/api/errors';
import { createBackend, type Backend } from './backend';
import { loadError } from './errors';
import { clearSessionCookie, safeNext, type Session } from './session';

/** Where an unauthenticated or expired session is sent, preserving a safe way back. */
export function loginUrl(
	next: string,
	reason: 'required' | 'expired' | 'signed-out' = 'required'
): string {
	const q = new URLSearchParams({ reason });
	const safe = safeNext(next, '');
	if (safe) q.set('next', safe);
	return `/login?${q.toString()}`;
}

function forwardedProto(event: RequestEvent): string | null {
	return event.request.headers.get('x-forwarded-proto');
}

/** End the session (cookie removed) and send the user to sign in again. */
export function endSession(event: RequestEvent, reason: 'expired' | 'signed-out'): never {
	clearSessionCookie(event.cookies, event.url, forwardedProto(event));
	event.locals.session = null;
	redirect(303, loginUrl(`${event.url.pathname}${event.url.search}`, reason));
}

/** The session for a protected handler. The hook already enforces this; actions re-check it. */
export function requireSession(event: RequestEvent): Session {
	const s = event.locals.session;
	if (!s) redirect(303, loginUrl(`${event.url.pathname}${event.url.search}`, 'required'));
	return s;
}

export function backendFor(event: RequestEvent): Backend {
	return createBackend({
		token: event.locals.session?.token,
		correlationId: event.locals.correlationId
	});
}

/** Run backend work for a load function. A 401 ends the session; everything else propagates. */
export async function guarded<T>(
	event: RequestEvent,
	work: (api: Backend) => Promise<T>
): Promise<T> {
	requireSession(event);
	try {
		return await work(backendFor(event));
	} catch (e) {
		if (e instanceof ApiError && e.status === 401) endSession(event, 'expired');
		// Backend failures become proper error pages (404 stays 404, outages 503); anything else
		// (redirects, HttpErrors thrown by the caller) propagates untouched.
		if (e instanceof ApiError || e instanceof TypeError) loadError(e);
		throw e;
	}
}

export type Settled<T> = { ok: true; value: T } | { ok: false; error: ErrorView };

/**
 * Resolve one panel's data without failing the whole page: a downstream outage degrades that
 * panel only. An expired session (401) is never swallowed.
 */
export async function settle<T>(event: RequestEvent, p: Promise<T>): Promise<Settled<T>> {
	try {
		return { ok: true, value: await p };
	} catch (e) {
		if (e instanceof ApiError && e.status === 401) endSession(event, 'expired');
		return { ok: false, error: describeError(e) };
	}
}

export interface ActionFailureData {
	error: string;
	code?: string;
	kind: ErrorView['kind'];
	retryable: boolean;
	/** Field-level messages (server-validated). */
	fields?: Record<string, string>;
	/** Echoed non-secret form values so the form can be re-rendered. NEVER include passwords. */
	values?: Record<string, string>;
}

/** Convert a thrown backend/validation error into a safe `fail()` for a form action. */
export function failure(
	e: unknown,
	values?: Record<string, string>,
	fields?: Record<string, string>
) {
	const v = describeError(e);
	return fail(v.status >= 400 && v.status < 600 ? v.status : 500, {
		error: v.message,
		code: v.code,
		kind: v.kind,
		retryable: v.retryable,
		fields,
		values
	} satisfies ActionFailureData);
}

/** Validation failure raised before any backend call. */
export function invalid(fields: Record<string, string>, values?: Record<string, string>) {
	return fail(422, {
		error: 'Please correct the highlighted fields.',
		kind: 'validation',
		retryable: false,
		fields,
		values
	} satisfies ActionFailureData);
}

/**
 * Run an authenticated form action. 401 ends the session; other backend errors become a safe,
 * re-renderable failure. Redirects thrown by `work` pass through untouched.
 */
export async function runAction<T>(
	event: RequestEvent,
	values: Record<string, string> | undefined,
	work: (api: Backend, session: Session) => Promise<T>
) {
	const session = requireSession(event);
	try {
		return await work(backendFor(event), session);
	} catch (e) {
		if (e instanceof ApiError && e.status === 401) endSession(event, 'expired');
		if (isRedirectLike(e)) throw e;
		return failure(e, values);
	}
}

function isRedirectLike(e: unknown): boolean {
	return typeof e === 'object' && e !== null && 'status' in e && 'location' in e;
}
