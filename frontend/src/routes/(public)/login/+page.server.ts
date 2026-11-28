import { fail, redirect } from '@sveltejs/kit';
import { ApiError } from '$lib/api/client';
import { describeError } from '$lib/api/errors';
import { createBackend } from '$lib/server/backend';
import { safeNext, setSessionCookie } from '$lib/server/session';
import { invalid } from '$lib/server/guard';
import { str, validateLogin } from '$lib/validation/forms';
import type { Actions, PageServerLoad } from './$types';

const REASONS: Record<string, string> = {
	expired: 'Your session expired. Please sign in again to continue.',
	required: 'Please sign in to continue.',
	'signed-out': 'You have been signed out.',
	registered: 'Your account is ready. Sign in to continue.'
};

export const load: PageServerLoad = ({ locals, url }) => {
	const next = safeNext(url.searchParams.get('next'));
	// Already signed in: go where they were headed.
	if (locals.session) redirect(303, next);
	return {
		next,
		notice: REASONS[url.searchParams.get('reason') ?? ''] ?? null
	};
};

export const actions: Actions = {
	default: async ({ request, cookies, url, locals }) => {
		const form = await request.formData();
		const next = safeNext(str(form, 'next'));
		const email = str(form, 'email').trim().slice(0, 254);
		const parsed = validateLogin(form);
		if (!parsed.ok) return invalid(parsed.fields, { email, next });
		try {
			const api = createBackend({ correlationId: locals.correlationId });
			const token = await api.user.login(parsed.value.email, parsed.value.password);
			setSessionCookie(
				cookies,
				url,
				request.headers.get('x-forwarded-proto'),
				token.access_token,
				token.expires_in
			);
		} catch (e) {
			// Never reveal which part failed or any backend detail on authentication errors.
			if (e instanceof ApiError && e.status === 401) {
				return fail(401, {
					error: 'Email or password is incorrect.',
					kind: 'session' as const,
					retryable: false,
					values: { email, next }
				});
			}
			const v = describeError(e);
			return fail(v.status, {
				error: v.message,
				kind: v.kind,
				retryable: v.retryable,
				values: { email, next }
			});
		}
		// Post/Redirect/Get: a refresh after login never resubmits the credentials.
		redirect(303, next);
	}
};
