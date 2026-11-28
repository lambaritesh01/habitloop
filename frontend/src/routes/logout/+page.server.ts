import { redirect } from '@sveltejs/kit';
import { clearSessionCookie } from '$lib/server/session';
import type { Actions, PageServerLoad } from './$types';

// Signing out is a state change, so it is a POST (CSRF origin-checked) and never a GET link.
export const load: PageServerLoad = () => {
	redirect(303, '/login');
};

export const actions: Actions = {
	default: ({ cookies, url, request, locals }) => {
		clearSessionCookie(cookies, url, request.headers.get('x-forwarded-proto'));
		locals.session = null;
		redirect(303, '/login?reason=signed-out');
	}
};
