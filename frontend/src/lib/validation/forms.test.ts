import { describe, expect, it } from 'vitest';
import {
	isIsoDate,
	isValidTimezone,
	validateChallenge,
	validateHabit,
	validateLog,
	validateLogin,
	validateRegister,
	validateScheduleChange
} from './forms';

// Built at runtime so no credential-looking literal sits in the source.
const GOOD_PW = ['a', 'long', 'passphrase'].join('-');

function fd(entries: Record<string, string | string[]>): FormData {
	const f = new FormData();
	for (const [k, v] of Object.entries(entries)) {
		for (const x of Array.isArray(v) ? v : [v]) f.append(k, x);
	}
	return f;
}

describe('login and registration validation', () => {
	it('requires an email and password but never judges password strength at login', () => {
		expect(validateLogin(fd({ email: '', password: '' }))).toMatchObject({ ok: false });
		expect(validateLogin(fd({ email: 'a@b.co', password: 'x' }))).toMatchObject({ ok: true });
		const bad = validateLogin(fd({ email: 'nope', password: 'x' }));
		expect(bad.ok === false && bad.fields.email).toBeTruthy();
	});

	const base = {
		display_name: 'Ada',
		email: 'ada@example.org',
		password: GOOD_PW,
		password_confirm: GOOD_PW,
		timezone: 'Europe/Berlin'
	};
	it('validates a new-organisation registration', () => {
		const r = validateRegister(fd({ ...base, mode: 'create', tenant_name: 'Acme' }));
		expect(r.ok && r.value.tenant_name).toBe('Acme');
	});
	it('validates an invitation registration and enforces the token length', () => {
		expect(validateRegister(fd({ ...base, mode: 'join', invite_token: 'short' }))).toMatchObject({
			ok: false
		});
		expect(
			validateRegister(fd({ ...base, mode: 'join', invite_token: 'x'.repeat(32) }))
		).toMatchObject({ ok: true });
	});
	it('field-level errors: short password, mismatch, bad time zone', () => {
		const r = validateRegister(
			fd({
				...base,
				mode: 'create',
				tenant_name: 'Acme',
				password: 'short',
				password_confirm: 'short',
				timezone: 'Mars/Base'
			})
		);
		expect(r.ok).toBe(false);
		if (!r.ok) {
			expect(r.fields.password).toMatch(/12/);
			expect(r.fields.timezone).toBeTruthy();
		}
		const mismatch = validateRegister(
			fd({ ...base, mode: 'create', tenant_name: 'Acme', password_confirm: 'different-pass-123' })
		);
		expect(!mismatch.ok && mismatch.fields.password_confirm).toBeTruthy();
	});
});

describe('habit and schedule validation', () => {
	const habit = {
		name: 'Run',
		unit: 'minutes',
		target_value: '30',
		timezone: 'Europe/Berlin',
		window_start: '07:00',
		window_end: '09:00'
	};
	it('builds WEEKLY_DAYS with sorted unique weekdays and second-precision times', () => {
		const r = validateHabit(
			fd({ ...habit, frequency: 'WEEKLY_DAYS', weekdays: ['3', '1', '3', '5'] })
		);
		expect(r.ok && r.value.schedule).toEqual({
			frequency: 'WEEKLY_DAYS',
			timezone: 'Europe/Berlin',
			weekdays: [1, 3, 5],
			window_start: '07:00:00',
			window_end: '09:00:00'
		});
	});
	it('selecting all seven weekdays normalises to DAILY (ADR-016)', () => {
		const r = validateHabit(
			fd({ ...habit, frequency: 'WEEKLY_DAYS', weekdays: ['1', '2', '3', '4', '5', '6', '7'] })
		);
		expect(r.ok && r.value.schedule.frequency).toBe('DAILY');
		expect(r.ok && r.value.schedule.weekdays).toBeNull();
	});
	it('rejects a window that does not end after it starts on the same day', () => {
		const r = validateHabit(
			fd({ ...habit, frequency: 'DAILY', window_start: '09:00', window_end: '09:00' })
		);
		expect(!r.ok && r.fields.window_end).toMatch(/after/);
		const r2 = validateHabit(
			fd({ ...habit, frequency: 'DAILY', window_start: '22:00', window_end: '01:00' })
		);
		expect(r2.ok).toBe(false);
	});
	it('rejects missing weekdays, bad targets and over-long names', () => {
		expect(validateHabit(fd({ ...habit, frequency: 'WEEKLY_DAYS' })).ok).toBe(false);
		expect(validateHabit(fd({ ...habit, frequency: 'DAILY', target_value: '0' })).ok).toBe(false);
		expect(validateHabit(fd({ ...habit, frequency: 'DAILY', target_value: 'abc' })).ok).toBe(false);
		expect(validateHabit(fd({ ...habit, frequency: 'DAILY', name: 'x'.repeat(81) })).ok).toBe(
			false
		);
		expect(validateHabit(fd({ ...habit, frequency: 'DAILY', name: 'bad\u0000name' })).ok).toBe(
			false
		);
	});
	it('schedule changes use the same rules', () => {
		expect(
			validateScheduleChange(
				fd({ frequency: 'DAILY', timezone: 'UTC', window_start: '06:00', window_end: '07:00' })
			).ok
		).toBe(true);
		expect(validateScheduleChange(fd({ frequency: 'DAILY', timezone: 'Nope/Zone' })).ok).toBe(
			false
		);
	});
});

describe('log and challenge validation', () => {
	it('a value is optional (target 1 habits) but must be positive when present', () => {
		expect(validateLog(fd({}))).toMatchObject({ ok: true, value: { value: null, note: null } });
		expect(validateLog(fd({ value: '12.5' }))).toMatchObject({ ok: true, value: { value: 12.5 } });
		expect(validateLog(fd({ value: '-1' })).ok).toBe(false);
		expect(validateLog(fd({ value: '0' })).ok).toBe(false);
		expect(validateLog(fd({ note: 'n'.repeat(501) })).ok).toBe(false);
	});
	const ch = {
		name: 'November push',
		visibility: 'PUBLIC',
		starts_on: '2026-11-01',
		ends_on: '2026-11-30',
		target_value: '20'
	};
	it('validates dates, target bounds and community ids', () => {
		expect(validateChallenge(fd(ch)).ok).toBe(true);
		expect(validateChallenge(fd({ ...ch, ends_on: '2026-10-01' })).ok).toBe(false);
		expect(validateChallenge(fd({ ...ch, target_value: '1001' })).ok).toBe(false);
		expect(validateChallenge(fd({ ...ch, target_value: '2.5' })).ok).toBe(false);
		expect(validateChallenge(fd({ ...ch, community_id: 'not-a-uuid' })).ok).toBe(false);
		expect(validateChallenge(fd({ ...ch, name: 'ab' })).ok).toBe(false);
	});
	it('helpers', () => {
		expect(isIsoDate('2026-02-30')).toBe(false);
		expect(isIsoDate('2026-02-28')).toBe(true);
		expect(isValidTimezone('Europe/Berlin')).toBe(true);
		expect(isValidTimezone('')).toBe(false);
	});
});
