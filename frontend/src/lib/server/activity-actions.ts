import { redirect, type RequestEvent } from '@sveltejs/kit';
import { invalid, runAction } from './guard';
import { str, validateId, validateLog } from '$lib/validation/forms';

/**
 * Shared server-side handlers for the two Activity write actions used by several pages
 * (dashboard, activity detail): manual logging and the explicit "mark missed".
 *
 * Idempotency: the page renders a fresh random `key` hidden field per page load. The backend's
 * `Idempotency-Key` is derived from it plus the target ids, so a double-click, a browser resubmit
 * or a retry after a timeout replays the original result instead of recording a second log.
 */

const FORM_KEY = /^[A-Za-z0-9]{8,64}$/;
const ISO_INSTANT = /^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}(:\d{2}(\.\d+)?)?(Z|[+-]\d{2}:\d{2})$/;

/** Redirect targets are fixed, same-site paths chosen by the page, never by the request. */
export type ReturnPath = '/dashboard' | `/activities/${string}`;

export async function logAction(event: RequestEvent, returnTo: (habitId: string) => ReturnPath) {
	const form = await event.request.formData();
	const habit = validateId(form, 'habit_id', 'a habit');
	const key = str(form, 'key');
	const values = { habit_id: str(form, 'habit_id') };
	if (!habit.ok) return invalid(habit.fields, values);
	if (!FORM_KEY.test(key)) {
		return invalid({ key: 'This form expired. Reload the page and try again.' }, values);
	}
	const log = validateLog(form);
	if (!log.ok) return invalid(log.fields, { ...values, note: str(form, 'note') });

	const occurrenceRaw = str(form, 'occurrence_id').trim();
	let occurrenceId: string | null = null;
	if (occurrenceRaw) {
		const occ = validateId(form, 'occurrence_id', 'an occurrence');
		if (!occ.ok) return invalid(occ.fields, values);
		occurrenceId = occ.value;
	}
	const loggedAtRaw = str(form, 'logged_at').trim();
	if (loggedAtRaw && !ISO_INSTANT.test(loggedAtRaw)) {
		return invalid({ logged_at: 'Invalid time.' }, values);
	}
	const target = (occurrenceId ?? habit.value).replaceAll('-', '');
	const idempotencyKey = `fe-${key}-${target}`;

	return runAction(event, { ...values, note: str(form, 'note') }, async (api) => {
		const result = await api.activity.log(habit.value, idempotencyKey, {
			value: log.value.value,
			note: log.value.note,
			logged_at: loggedAtRaw || null
		});
		const flag = result.duplicate ? 'duplicate' : result.transition.toLowerCase();
		redirect(303, `${returnTo(habit.value)}?done=${flag}`);
	});
}

export async function markMissedAction(
	event: RequestEvent,
	returnTo: (habitId: string | null) => ReturnPath
) {
	const form = await event.request.formData();
	const occ = validateId(form, 'occurrence_id', 'an occurrence');
	if (!occ.ok) return invalid(occ.fields);
	const habitRaw = str(form, 'habit_id').trim();
	const habit = habitRaw ? validateId(form, 'habit_id', 'a habit') : null;
	return runAction(event, undefined, async (api) => {
		const result = await api.activity.markMissed(occ.value);
		redirect(
			303,
			`${returnTo(habit && habit.ok ? habit.value : null)}?done=${result.changed ? 'missed' : 'unchanged'}`
		);
	});
}

/** Banner text for the `?done=` flag set by the redirects above. Unknown flags show nothing. */
export const DONE_NOTICES: Record<string, { tone: 'ok' | 'info'; text: string }> = {
	completed: { tone: 'ok', text: 'Logged. That occurrence is now done.' },
	corrected: { tone: 'ok', text: 'Logged. The missed day was corrected and is now done.' },
	none: { tone: 'info', text: 'Logged. The goal for that day is not reached yet.' },
	duplicate: { tone: 'info', text: 'That log was already recorded (no duplicate was created).' },
	missed: { tone: 'info', text: 'Marked as missed.' },
	unchanged: { tone: 'info', text: 'That occurrence was already closed.' }
};
