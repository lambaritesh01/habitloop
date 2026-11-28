import crypto from 'node:crypto';
import { spawnSync } from 'node:child_process';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import type { Page } from '@playwright/test';

/** Playwright helpers. STATUS: written, not executed (no browser available in Phase 4). */

export const uniq = () => `${Date.now().toString(36)}${crypto.randomBytes(3).toString('hex')}`;
export const password = () => `Pw-${crypto.randomBytes(12).toString('base64url')}`;

/**
 * Navigate and, when JavaScript is on, wait until the app has hydrated (the root layout sets html[data-hydrated]).
 * Typing into a server-rendered form before hydration lets hydration re-render the inputs and drop the typed values.
 */
export async function gotoReady(page: Page, url: string, js = true): Promise<void> {
	await page.goto(url);
	if (js) await page.locator('html[data-hydrated="true"]').waitFor({ state: 'attached' });
}

export interface Person {
	email: string;
	password: string;
	name: string;
}

export function newPerson(label = 'E2E'): Person {
	const tag = uniq();
	return {
		email: `${tag}@example.test`,
		password: password(),
		name: `${label} ${tag}`.slice(0, 30)
	};
}

/** Register a new organisation through the real registration form (JavaScript on or off). */
export async function register(
	page: Page,
	p: Person,
	org = `Org ${uniq()}`,
	js = true
): Promise<void> {
	await gotoReady(page, '/register', js);
	await page.getByLabel('Organisation name').fill(org);
	await page.getByLabel('Display name').fill(p.name);
	await page.getByLabel('Email').fill(p.email);
	await page.getByLabel('Password', { exact: true }).fill(p.password);
	await page.getByLabel('Repeat password').fill(p.password);
	await page.getByLabel('Time zone').fill('Europe/Berlin');
	await page.getByRole('button', { name: 'Create account' }).click();
	await page.waitForURL(/\/onboarding/);
}

export async function createHabit(
	page: Page,
	h: { name: string; unit?: string; target?: string },
	js = true
): Promise<void> {
	await gotoReady(page, '/activities/new', js);
	await page.getByLabel('Name').first().fill(h.name);
	await page.getByLabel('Unit').fill(h.unit ?? 'times');
	await page.getByLabel('Daily target').fill(h.target ?? '1');
	await page.getByLabel('Every day').check();
	await page.getByLabel('Window starts').fill('00:00');
	await page.getByLabel('Window ends').fill('23:59');
	await page.getByRole('button', { name: 'Create activity' }).click();
	await page.waitForURL(/\/activities\/[0-9a-f-]{36}/);
}

/**
 * Authenticated simulated-wearable event, sent to the REAL ingestion API with the documented
 * hmac-sha256-v1 signature (what scripts/dev/simulator.ps1 does).
 */
export async function sendWearableEvent(opts: {
	keyId: string;
	secret: string;
	value: number;
	unit: string;
}): Promise<number> {
	const body = JSON.stringify({
		event_id: `e2e-${crypto.randomBytes(6).toString('hex')}`,
		event_type: 'activity.recorded',
		value: opts.value,
		unit: opts.unit,
		occurred_at: new Date().toISOString()
	});
	const ts = String(Math.floor(Date.now() / 1000));
	const sig = crypto.createHmac('sha256', opts.secret).update(`v1:${ts}.${body}`).digest('hex');
	const res = await fetch(
		'http://127.0.0.1:8004/api/integration/v1/partners/habitloop-connect/events',
		{
			method: 'POST',
			headers: {
				'content-type': 'application/json',
				'x-hl-key-id': opts.keyId,
				'x-hl-timestamp': ts,
				'x-hl-signature': `v1=${sig}`
			},
			body
		}
	);
	return res.status;
}

/**
 * Run a command and fail with the TAIL of its output (never the whole log: the seeder's in-process services print one
 * JSON line per request, far more than the default 1 MiB buffer of execFileSync, which would abort a healthy run).
 */
function run(
	cmd: string,
	args: string[],
	env: NodeJS.ProcessEnv,
	timeout: number,
	expectSummary = false
): void {
	const r = spawnSync(cmd, args, {
		env,
		timeout,
		encoding: 'utf8',
		maxBuffer: 256 * 1024 * 1024
	});
	if (r.error || r.status !== 0) {
		const lines = [r.stdout ?? '', r.stderr ?? ''].join('\n').trim().split('\n');
		throw new Error(
			[
				`${path.basename(cmd)} ${args.slice(0, 3).join(' ')} failed (status ${r.status}, ${r.error ?? 'no spawn error'})`,
				...lines.slice(-25)
			].join('\n')
		);
	}
	if (expectSummary && !(r.stdout ?? '').includes('SEED_SUMMARY')) {
		throw new Error('seed_history.py finished without printing SEED_SUMMARY');
	}
}

/** Create the synthetic 28-day history that makes a genuine recommendation possible (injected clock). */
export function seedHistory(p: Person, habitName: string): void {
	const repo = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '../..');
	const env = { ...process.env, HL_DEMO_EMAIL: p.email, HL_DEMO_PASSWORD: p.password };
	if (process.platform === 'win32') {
		run(
			'powershell.exe',
			[
				'-NoProfile',
				'-File',
				path.join(repo, 'scripts/dev/seed_history.ps1'),
				'-HabitName',
				habitName
			],
			env,
			900_000
		);
		return;
	}
	// Linux / CI: run the seeder from the project environment (HL_PW_* role passwords, HL_PG_HOST and the User API
	// are taken from the environment). The CI job stops the scheduler container around this call, because the
	// real-clock scheduler would close the injected-clock days as MISSED.
	const compose = process.env.HL_COMPOSE_FILE;
	const dc = (verb: 'stop' | 'start') => {
		if (compose) run('docker', ['compose', '-f', compose, verb, 'scheduler'], process.env, 120_000);
	};
	dc('stop');
	try {
		run(
			process.env.HL_SEED_PYTHON ?? 'python',
			[path.join(repo, 'scripts/dev/seed_history.py'), '--habit-name', habitName],
			env,
			900_000,
			true
		);
	} finally {
		dc('start');
	}
}
