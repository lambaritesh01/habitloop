import { redirect, type RequestEvent } from '@sveltejs/kit';
import { invalid, runAction } from './guard';
import { str, validateHabit } from '$lib/validation/forms';

/** Echo only non-secret values so a failed form can be re-rendered. */
function echo(form: FormData): Record<string, string> {
	return {
		name: str(form, 'name'),
		unit: str(form, 'unit'),
		target_value: str(form, 'target_value'),
		description: str(form, 'description'),
		frequency: str(form, 'frequency'),
		window_start: str(form, 'window_start'),
		window_end: str(form, 'window_end'),
		timezone: str(form, 'timezone')
	};
}

/**
 * Genuine server action shared by `/activities/new` and `/onboarding`: creates a habit with its
 * first schedule version. Validation runs on the server; success is Post/Redirect/Get.
 */
export async function createHabitAction(
	event: RequestEvent,
	redirectTo: (habitId: string) => string
) {
	const form = await event.request.formData();
	const parsed = validateHabit(form);
	if (!parsed.ok) return invalid(parsed.fields, echo(form));
	const result = await runAction(event, echo(form), (api) =>
		api.activity.createHabit({
			name: parsed.value.name,
			description: parsed.value.description,
			unit: parsed.value.unit,
			target_value: parsed.value.target_value,
			schedule: parsed.value.schedule
		})
	);
	// runAction yields an ActionFailure for backend errors; a created Habit carries an id.
	if ('id' in result && typeof result.id === 'string') redirect(303, redirectTo(result.id));
	return result;
}
