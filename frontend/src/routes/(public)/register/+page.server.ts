import { fail, redirect } from '@sveltejs/kit';
import { ApiError } from '$lib/api/client';
import { describeError } from '$lib/api/errors';
import { createBackend } from '$lib/server/backend';
import { invalid } from '$lib/server/guard';
import { safeNext, setSessionCookie } from '$lib/server/session';
import { str, validateRegister } from '$lib/validation/forms';
import type { Actions, PageServerLoad } from './$types';

export const load: PageServerLoad = ({ locals, url }) => {
	if (locals.session) redirect(303, '/dashboard');
	// Invitation links are shared as /register?invite=<token>; the token only pre-fills the form.
	const invite = url.searchParams.get('invite') ?? '';
	const safeInvite = invite.length <= 200 ? invite : '';
	return {
		invite: safeInvite,
		mode:
			safeInvite || url.searchParams.get('mode') === 'join'
				? ('join' as const)
				: ('create' as const)
	};
};

export const actions: Actions = {
	default: async ({ request, cookies, url, locals }) => {
		const form = await request.formData();
		// Echo only non-secret values. Passwords and the invitation token are never echoed back.
		const values = {
			mode: str(form, 'mode') === 'join' ? 'join' : 'create',
			email: str(form, 'email').trim().slice(0, 254),
			display_name: str(form, 'display_name').trim().slice(0, 60),
			tenant_name: str(form, 'tenant_name').trim().slice(0, 120),
			timezone: str(form, 'timezone').trim().slice(0, 64)
		};
		const parsed = validateRegister(form);
		if (!parsed.ok) return invalid(parsed.fields, values);
		const v = parsed.value;
		const api = createBackend({ correlationId: locals.correlationId });
		try {
			if (v.mode === 'create') {
				await api.user.registerNewTenant({
					email: v.email,
					password: v.password,
					display_name: v.display_name,
					timezone: v.timezone,
					tenant_name: v.tenant_name ?? ''
				});
			} else {
				await api.user.registerWithInvite({
					email: v.email,
					password: v.password,
					display_name: v.display_name,
					timezone: v.timezone,
					invite_token: v.invite_token ?? ''
				});
			}
			// Sign the new user straight in so onboarding can begin.
			const token = await api.user.login(v.email, v.password);
			setSessionCookie(
				cookies,
				url,
				request.headers.get('x-forwarded-proto'),
				token.access_token,
				token.expires_in
			);
		} catch (e) {
			if (e instanceof ApiError) {
				const code = e.code;
				if (code === 'EMAIL_ALREADY_REGISTERED') {
					return invalid({ email: 'An account with this email already exists.' }, values);
				}
				if (code === 'INVITATION_INVALID' || code === 'INVITATION_REDEEMED') {
					return invalid(
						{ invite_token: 'This invitation is not valid or has already been used.' },
						values
					);
				}
				if (code === 'INVITATION_EXPIRED') {
					return invalid(
						{ invite_token: 'This invitation has expired. Ask your administrator for a new one.' },
						values
					);
				}
			}
			const view = describeError(e);
			return fail(view.status, {
				error: view.message,
				kind: view.kind,
				retryable: view.retryable,
				values
			});
		}
		redirect(303, safeNext('/onboarding'));
	}
};
