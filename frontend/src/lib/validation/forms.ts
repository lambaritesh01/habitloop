/**
 * Pure form validation shared by the server actions (authoritative) and the client (convenience).
 * Limits mirror the backend OpenAPI contracts. Passwords are validated but never echoed back.
 */
export type Fields = Record<string, string>;
export type Validated<T> = { ok: true; value: T } | { ok: false; fields: Fields };

const EMAIL = /^[^\s@]+@[^\s@]+\.[^\s@]{2,}$/;
const TIME = /^([01]\d|2[0-3]):([0-5]\d)(:[0-5]\d)?$/;
const DATE = /^\d{4}-\d{2}-\d{2}$/;
// eslint-disable-next-line no-control-regex
const CONTROL = /[\u0000-\u001f\u007f]/;
const UUID = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;

export const str = (form: FormData, key: string): string => {
	const v = form.get(key);
	return typeof v === 'string' ? v : '';
};

function text(
	fields: Fields,
	key: string,
	raw: string,
	label: string,
	min: number,
	max: number
): string {
	const v = raw.trim();
	if (v.length < min) {
		fields[key] =
			min <= 1 ? `${label} is required.` : `${label} must be at least ${min} characters.`;
	} else if (v.length > max) {
		fields[key] = `${label} must be ${max} characters or fewer.`;
	} else if (CONTROL.test(v)) {
		fields[key] = `${label} contains control characters.`;
	}
	return v;
}

export function isValidTimezone(tz: string): boolean {
	if (!tz || tz.length > 64) return false;
	try {
		new Intl.DateTimeFormat('en-US', { timeZone: tz });
		return true;
	} catch {
		return false;
	}
}

export function isIsoDate(s: string): boolean {
	if (!DATE.test(s)) return false;
	const d = new Date(`${s}T00:00:00Z`);
	return !Number.isNaN(d.getTime()) && d.toISOString().startsWith(s);
}

// ---- Authentication ------------------------------------------------------------------------------
export interface LoginInput {
	email: string;
	password: string;
}
export function validateLogin(form: FormData): Validated<LoginInput> {
	const fields: Fields = {};
	const email = str(form, 'email').trim();
	const password = str(form, 'password');
	if (!email) fields.email = 'Email is required.';
	else if (email.length > 254 || !EMAIL.test(email)) fields.email = 'Enter a valid email address.';
	if (!password) fields.password = 'Password is required.';
	else if (password.length > 128) fields.password = 'Password must be 128 characters or fewer.';
	return Object.keys(fields).length
		? { ok: false, fields }
		: { ok: true, value: { email, password } };
}

export interface RegisterInput {
	mode: 'create' | 'join';
	email: string;
	password: string;
	display_name: string;
	timezone: string;
	tenant_name?: string;
	invite_token?: string;
}
export function validateRegister(form: FormData): Validated<RegisterInput> {
	const fields: Fields = {};
	const mode = str(form, 'mode') === 'join' ? 'join' : 'create';
	const email = str(form, 'email').trim();
	const password = str(form, 'password');
	const confirm = str(form, 'password_confirm');
	const display_name = text(
		fields,
		'display_name',
		str(form, 'display_name'),
		'Display name',
		2,
		30
	);
	const timezone = str(form, 'timezone').trim();
	if (!email) fields.email = 'Email is required.';
	else if (email.length > 254 || !EMAIL.test(email)) fields.email = 'Enter a valid email address.';
	if (password.length < 12) fields.password = 'Password must be at least 12 characters.';
	else if (password.length > 128) fields.password = 'Password must be 128 characters or fewer.';
	else if (password !== confirm) fields.password_confirm = 'The two passwords do not match.';
	if (!isValidTimezone(timezone)) {
		fields.timezone = 'Choose a valid IANA time zone, e.g. Europe/Berlin.';
	}
	const value: RegisterInput = { mode, email, password, display_name, timezone };
	if (mode === 'create') {
		value.tenant_name = text(
			fields,
			'tenant_name',
			str(form, 'tenant_name'),
			'Organisation name',
			2,
			80
		);
	} else {
		const token = str(form, 'invite_token').trim();
		if (token.length < 20 || token.length > 200) {
			fields.invite_token = 'Paste the full invitation token.';
		}
		value.invite_token = token;
	}
	return Object.keys(fields).length ? { ok: false, fields } : { ok: true, value };
}

// ---- Habits and schedules ------------------------------------------------------------------------
export interface ScheduleInput {
	frequency: 'DAILY' | 'WEEKLY_DAYS';
	timezone: string;
	weekdays: number[] | null;
	window_start: string;
	window_end: string;
}

const toSeconds = (t: string) => (t.length === 5 ? `${t}:00` : t);

/** Shared by habit creation, schedule edits and onboarding. Seven weekdays collapse to DAILY. */
export function validateSchedule(form: FormData, fields: Fields): ScheduleInput | null {
	const timezone = str(form, 'timezone').trim();
	const start = str(form, 'window_start').trim() || '00:00';
	const end = str(form, 'window_end').trim() || '23:59';
	const picked = [...new Set(form.getAll('weekdays').map((v) => Number(v)))].filter(
		(n) => Number.isInteger(n) && n >= 1 && n <= 7
	);
	let frequency: 'DAILY' | 'WEEKLY_DAYS' =
		str(form, 'frequency') === 'DAILY' ? 'DAILY' : 'WEEKLY_DAYS';
	if (!isValidTimezone(timezone)) {
		fields.timezone = 'Choose a valid IANA time zone, e.g. Europe/Berlin.';
	}
	if (!TIME.test(start)) fields.window_start = 'Use a time such as 07:00.';
	if (!TIME.test(end)) fields.window_end = 'Use a time such as 09:00.';
	if (TIME.test(start) && TIME.test(end) && toSeconds(start) >= toSeconds(end)) {
		fields.window_end = 'The window must end after it starts, on the same day.';
	}
	if (frequency === 'WEEKLY_DAYS') {
		if (picked.length === 0) fields.weekdays = 'Choose at least one day.';
		else if (picked.length === 7) frequency = 'DAILY';
	}
	if (fields.timezone || fields.window_start || fields.window_end || fields.weekdays) return null;
	return {
		frequency,
		timezone,
		weekdays: frequency === 'DAILY' ? null : picked.sort((a, b) => a - b),
		window_start: toSeconds(start),
		window_end: toSeconds(end)
	};
}

export interface HabitInput {
	name: string;
	description: string | null;
	unit: string;
	target_value: number;
	schedule: ScheduleInput;
}
export function validateHabit(form: FormData): Validated<HabitInput> {
	const fields: Fields = {};
	const name = text(fields, 'name', str(form, 'name'), 'Name', 1, 80);
	const descRaw = str(form, 'description').trim();
	if (descRaw.length > 500) fields.description = 'Description must be 500 characters or fewer.';
	const unit = text(fields, 'unit', str(form, 'unit') || 'times', 'Unit', 1, 20);
	const targetRaw = str(form, 'target_value').trim() || '1';
	const target = Number(targetRaw);
	if (!Number.isFinite(target) || target <= 0 || target > 1_000_000) {
		fields.target_value = 'Target must be a number greater than 0 (up to 1,000,000).';
	}
	const schedule = validateSchedule(form, fields);
	if (Object.keys(fields).length || !schedule) return { ok: false, fields };
	return {
		ok: true,
		value: { name, description: descRaw || null, unit, target_value: target, schedule }
	};
}

export function validateHabitPatch(
	form: FormData
): Validated<{ name: string; description: string | null; unit: string }> {
	const fields: Fields = {};
	const name = text(fields, 'name', str(form, 'name'), 'Name', 1, 80);
	const descRaw = str(form, 'description').trim();
	if (descRaw.length > 500) fields.description = 'Description must be 500 characters or fewer.';
	const unit = text(fields, 'unit', str(form, 'unit'), 'Unit', 1, 20);
	return Object.keys(fields).length
		? { ok: false, fields }
		: { ok: true, value: { name, description: descRaw || null, unit } };
}

export function validateScheduleChange(form: FormData): Validated<ScheduleInput> {
	const fields: Fields = {};
	const schedule = validateSchedule(form, fields);
	return schedule && !Object.keys(fields).length
		? { ok: true, value: schedule }
		: { ok: false, fields };
}

export interface LogInput {
	value: number | null;
	note: string | null;
}
export function validateLog(form: FormData): Validated<LogInput> {
	const fields: Fields = {};
	const raw = str(form, 'value').trim();
	let value: number | null = null;
	if (raw !== '') {
		value = Number(raw);
		if (!Number.isFinite(value) || value <= 0 || value > 1_000_000) {
			fields.value = 'Enter a number greater than 0.';
		}
	}
	const note = str(form, 'note').trim();
	if (note.length > 500) fields.note = 'Note must be 500 characters or fewer.';
	return Object.keys(fields).length
		? { ok: false, fields }
		: { ok: true, value: { value, note: note || null } };
}

// ---- Communities and challenges -----------------------------------------------------------------
export function validateCommunity(
	form: FormData
): Validated<{ name: string; description: string | null }> {
	const fields: Fields = {};
	const name = text(fields, 'name', str(form, 'name'), 'Name', 2, 80);
	const description = str(form, 'description').trim();
	if (description.length > 500) fields.description = 'Description must be 500 characters or fewer.';
	return Object.keys(fields).length
		? { ok: false, fields }
		: { ok: true, value: { name, description: description || null } };
}

export interface ChallengeInput {
	name: string;
	description: string | null;
	visibility: 'PUBLIC' | 'PRIVATE';
	community_id: string | null;
	starts_on: string;
	ends_on: string;
	target_value: number;
}
export function validateChallenge(form: FormData): Validated<ChallengeInput> {
	const fields: Fields = {};
	const name = text(fields, 'name', str(form, 'name'), 'Name', 3, 80);
	const description = str(form, 'description').trim();
	if (description.length > 1000) {
		fields.description = 'Description must be 1000 characters or fewer.';
	}
	const visibility = str(form, 'visibility') === 'PRIVATE' ? 'PRIVATE' : 'PUBLIC';
	const community = str(form, 'community_id').trim();
	if (community && !UUID.test(community)) fields.community_id = 'Choose a community from the list.';
	const starts_on = str(form, 'starts_on').trim();
	const ends_on = str(form, 'ends_on').trim();
	if (!isIsoDate(starts_on)) fields.starts_on = 'Enter a start date.';
	if (!isIsoDate(ends_on)) fields.ends_on = 'Enter an end date.';
	if (!fields.starts_on && !fields.ends_on && ends_on < starts_on) {
		fields.ends_on = 'The end date must not be before the start date.';
	}
	const target = Number(str(form, 'target_value').trim());
	if (!Number.isInteger(target) || target < 1 || target > 1000) {
		fields.target_value = 'Target must be a whole number from 1 to 1000 completed days.';
	}
	if (Object.keys(fields).length) return { ok: false, fields };
	return {
		ok: true,
		value: {
			name,
			description: description || null,
			visibility,
			community_id: community || null,
			starts_on,
			ends_on,
			target_value: target
		}
	};
}

export function validateId(form: FormData, key: string, label: string): Validated<string> {
	const v = str(form, key).trim();
	return UUID.test(v)
		? { ok: true, value: v.toLowerCase() }
		: { ok: false, fields: { [key]: `Choose ${label}.` } };
}

export function validateReason(form: FormData): string | undefined {
	const v = str(form, 'reason').trim();
	return v ? v.slice(0, 200) : undefined;
}
