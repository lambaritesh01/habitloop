import { error } from '@sveltejs/kit';
import { ApiError } from '$lib/api/client';
import { describeError } from '$lib/api/errors';

/**
 * Turn a failed backend read in a `load` into a SvelteKit error page: 404 stays 404 (the backend
 * uses it for "not yours" as well), service outages become 503, everything else a generic 500.
 * 401 is handled earlier by `guarded()` (it ends the session and redirects to sign-in).
 */
export function loadError(e: unknown): never {
	if (e instanceof ApiError) {
		const v = describeError(e);
		if (v.kind === 'not-found') error(404, 'Not found');
		if (v.kind === 'unavailable') error(503, v.message);
		if (v.kind === 'forbidden') error(403, v.message);
		error(500, v.message);
	}
	const v = describeError(e);
	error(v.kind === 'unavailable' ? 503 : 500, v.message);
}
