export const WEEKDAYS = ['Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat', 'Sun'] as const;
export const WEEKDAYS_LONG = [
	'Monday',
	'Tuesday',
	'Wednesday',
	'Thursday',
	'Friday',
	'Saturday',
	'Sunday'
] as const;

/** "07:00:00" -> "07:00". */
export const clock = (t: string): string => t.slice(0, 5);

export function weekdaysLabel(frequency: 'DAILY' | 'WEEKLY_DAYS', weekdays: number[]): string {
	if (frequency === 'DAILY' || weekdays.length === 7) return 'Every day';
	return [...weekdays]
		.sort((a, b) => a - b)
		.map((d) => WEEKDAYS[d - 1] ?? '?')
		.join(', ');
}

export function scheduleLabel(s: {
	frequency: 'DAILY' | 'WEEKLY_DAYS';
	weekdays: number[];
	window_start: string;
	window_end: string;
	timezone: string;
}): string {
	return `${weekdaysLabel(s.frequency, s.weekdays)} · ${clock(s.window_start)}–${clock(s.window_end)} (${s.timezone})`;
}

/** Calendar date shown in a fixed, locale-independent, SSR-stable format ("Mon 30/11/2026"). */
export function formatDate(iso: string): string {
	const m = /^(\d{4})-(\d{2})-(\d{2})/.exec(iso);
	if (!m) return iso;
	const d = new Date(Date.UTC(Number(m[1]), Number(m[2]) - 1, Number(m[3])));
	return `${WEEKDAYS[(d.getUTCDay() + 6) % 7]} ${m[3]}/${m[2]}/${m[1]}`;
}

/** UTC instant in a fixed format. Fixed (not locale/zone dependent) so SSR and hydration agree. */
export function formatInstant(iso: string | null | undefined): string {
	if (!iso) return '–';
	const d = new Date(iso);
	if (Number.isNaN(d.getTime())) return iso;
	return `${d.toISOString().slice(0, 16).replace('T', ' ')} UTC`;
}

/** An instant rendered in an IANA zone, in a fixed format ("29/12/2026 23:00 (Europe/Berlin)"). */
export function formatInstantIn(iso: string, timeZone: string): string {
	const d = new Date(iso);
	if (Number.isNaN(d.getTime())) return iso;
	try {
		const parts = new Intl.DateTimeFormat('en-GB', {
			timeZone,
			year: 'numeric',
			month: '2-digit',
			day: '2-digit',
			hour: '2-digit',
			minute: '2-digit',
			hourCycle: 'h23'
		}).formatToParts(d);
		const p = Object.fromEntries(parts.map((x) => [x.type, x.value]));
		return `${p.day}/${p.month}/${p.year} ${p.hour}:${p.minute} (${timeZone})`;
	} catch {
		return formatInstant(iso);
	}
}

/** ISO date of "today" in a zone. */
export function todayIn(timeZone: string, now = new Date()): string {
	try {
		return new Intl.DateTimeFormat('en-CA', {
			timeZone,
			year: 'numeric',
			month: '2-digit',
			day: '2-digit'
		}).format(now);
	} catch {
		return now.toISOString().slice(0, 10);
	}
}
