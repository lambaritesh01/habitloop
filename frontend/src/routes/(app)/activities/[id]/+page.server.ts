import { error, redirect } from '@sveltejs/kit';
import { DONE_NOTICES, logAction, markMissedAction } from '$lib/server/activity-actions';
import { guarded, invalid, runAction, settle } from '$lib/server/guard';
import { soft } from '$lib/server/pulse';
import { isCorrectable } from '$lib/dashboard/view';
import { todayIn } from '$lib/format/time';
import { isUuid } from '$lib/server/backend';
import { str, validateHabitPatch, validateScheduleChange } from '$lib/validation/forms';
import type { Actions, PageServerLoad } from './$types';

function addDays(iso: string, n: number): string {
	const d = new Date(`${iso}T00:00:00Z`);
	d.setUTCDate(d.getUTCDate() + n);
	return d.toISOString().slice(0, 10);
}

export const load: PageServerLoad = async (event) => {
	const id = event.params.id;
	if (!isUuid(id)) error(404, 'Not found');
	const { user } = await event.parent();
	const now = Date.now();
	return guarded(event, async (api) => {
		const habit = await api.activity.habit(id);
		const tz = habit.schedule?.timezone ?? habit.pending_schedule?.timezone ?? user.timezone;
		const today = todayIn(tz);
		const [versions, occurrences, logs, summary] = await Promise.all([
			settle(event, api.activity.scheduleVersions(id)),
			soft(api.activity.occurrences(id, addDays(today, -13), today)),
			soft(api.activity.logs(id, 10)),
			settle(event, api.analytics.habitSummary(id))
		]);
		const rows = [...(occurrences ?? [])].sort((a, b) => b.local_date.localeCompare(a.local_date));
		const done = event.url.searchParams.get('done') ?? '';
		return {
			habit,
			today,
			timezone: tz,
			versions: versions.ok
				? [...versions.value].sort((a, b) => b.version_number - a.version_number)
				: [],
			versionsError: versions.ok ? null : versions.error.message,
			occurrences: rows.map((o) => ({ ...o, correctable: isCorrectable(o, now) })),
			logs: logs ?? [],
			summary: summary.ok
				? {
						streak: summary.value.streak.current,
						longest: summary.value.streak.longest,
						rate: summary.value.completion_rate ?? null,
						consistency: summary.value.consistency_score ?? null
					}
				: null,
			formKey: crypto.randomUUID().replaceAll('-', ''),
			notice:
				DONE_NOTICES[done] ??
				(event.url.searchParams.get('updated')
					? { tone: 'ok' as const, text: 'Details saved.' }
					: null) ??
				(event.url.searchParams.get('created')
					? { tone: 'ok' as const, text: 'Activity created.' }
					: null) ??
				(event.url.searchParams.get('scheduled')
					? {
							tone: 'ok' as const,
							text: 'Schedule change saved. It takes effect at the next local midnight; today and past days are unchanged.'
						}
					: null)
		};
	});
};

function backTo(id: string) {
	return () => `/activities/${id}` as const;
}

export const actions: Actions = {
	log: (event) => logAction(event, backTo(event.params.id)),
	missed: (event) => markMissedAction(event, backTo(event.params.id)),

	update: async (event) => {
		const id = event.params.id;
		if (!isUuid(id)) error(404, 'Not found');
		const form = await event.request.formData();
		const values = {
			name: str(form, 'name'),
			description: str(form, 'description'),
			unit: str(form, 'unit')
		};
		const parsed = validateHabitPatch(form);
		if (!parsed.ok) return invalid(parsed.fields, values);
		const r = await runAction(event, values, (api) => api.activity.patchHabit(id, parsed.value));
		if ('id' in r && typeof r.id === 'string') redirect(303, `/activities/${id}?updated=1`);
		return r;
	},

	// Genuine server action: schedule change = a NEW immutable version effective at next local midnight.
	schedule: async (event) => {
		const id = event.params.id;
		if (!isUuid(id)) error(404, 'Not found');
		const form = await event.request.formData();
		const values = {
			frequency: str(form, 'frequency'),
			window_start: str(form, 'window_start'),
			window_end: str(form, 'window_end'),
			timezone: str(form, 'timezone')
		};
		const parsed = validateScheduleChange(form);
		if (!parsed.ok) return invalid(parsed.fields, values);
		const r = await runAction(event, values, (api) =>
			api.activity.changeSchedule(id, parsed.value)
		);
		if ('id' in r && typeof r.id === 'string') redirect(303, `/activities/${id}?scheduled=1`);
		return r;
	},

	archive: async (event) => {
		const id = event.params.id;
		if (!isUuid(id)) error(404, 'Not found');
		const r = await runAction(event, undefined, (api) => api.activity.archiveHabit(id));
		if ('id' in r && typeof r.id === 'string') redirect(303, '/activities');
		return r;
	}
};
