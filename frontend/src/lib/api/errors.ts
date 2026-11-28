import { ApiError } from './client';

/** What the UI should do with a failed backend call. */
export type ErrorKind =
	| 'session' // 401: token missing/expired -> sign in again
	| 'validation' // 400/422: show the message next to the form
	| 'not-found' // 404: "not yours" and "does not exist" are indistinguishable by design
	| 'forbidden' // 403
	| 'conflict' // 409: state changed under the user
	| 'gone' // 410
	| 'unavailable' // 503/network/timeout: retry the same request
	| 'unexpected';

export interface ErrorView {
	kind: ErrorKind;
	status: number;
	code?: string;
	/** Safe, user-presentable text. Never contains tokens or internal details. */
	message: string;
	retryable: boolean;
}

const SAFE_DETAIL_KINDS: ErrorKind[] = ['validation', 'conflict', 'gone', 'forbidden'];

const GENERIC: Record<ErrorKind, string> = {
	session: 'Your session has ended. Please sign in again.',
	validation: 'Please check the highlighted fields and try again.',
	'not-found': 'We could not find that item.',
	forbidden: 'You do not have permission to do that.',
	conflict: 'This changed in the meantime. Reload and try again.',
	gone: 'That item is no longer available.',
	unavailable: 'A HabitLoop service is temporarily unavailable. Please try again in a moment.',
	unexpected: 'Something went wrong. Please try again.'
};

export function kindOfStatus(status: number): ErrorKind {
	if (status === 401) return 'session';
	if (status === 400 || status === 422) return 'validation';
	if (status === 404) return 'not-found';
	if (status === 403) return 'forbidden';
	if (status === 409) return 'conflict';
	if (status === 410) return 'gone';
	if (status === 502 || status === 503 || status === 504) return 'unavailable';
	return 'unexpected';
}

/** Map any thrown value to a safe, user-presentable description. */
export function describeError(e: unknown): ErrorView {
	if (e instanceof ApiError) {
		const kind = kindOfStatus(e.status);
		const detail = e.problem?.detail;
		// Authentication problems never echo backend detail (no hints about accounts or tokens).
		const message =
			SAFE_DETAIL_KINDS.includes(kind) && typeof detail === 'string' && detail.length > 0
				? detail.slice(0, 300)
				: GENERIC[kind];
		return {
			kind,
			status: e.status,
			code: e.code,
			message,
			retryable: kind === 'unavailable'
		};
	}
	// fetch() failures and aborts (connection refused, timeout) are transient from the user's view.
	if (e instanceof TypeError || (e instanceof DOMException && e.name === 'AbortError')) {
		return { kind: 'unavailable', status: 503, message: GENERIC.unavailable, retryable: true };
	}
	return { kind: 'unexpected', status: 500, message: GENERIC.unexpected, retryable: false };
}
