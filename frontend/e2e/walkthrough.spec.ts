import { expect, test } from '@playwright/test';
import {
	createHabit,
	newPerson,
	register,
	seedHistory,
	sendWearableEvent,
	gotoReady
} from './support';

/**
 * The mandatory submission walkthrough (docs/DEMO_SCENARIO.md), as one browser test.
 * STATUS: WRITTEN, NOT EXECUTED. No browser was available in Phase 4, so nothing here has ever
 * driven a real browser; the same server-side behaviour is proven by tests/native (HTTP level).
 * Requires the full stack (stack.ps1 up) and PowerShell for the history seeder.
 */
/** Next calendar day in the habit's zone, formatted like the app (dd/mm/yyyy). */
function tomorrowInBerlin(): string {
	const today = new Intl.DateTimeFormat('en-CA', { timeZone: 'Europe/Berlin' }).format(new Date());
	const [y, m, d] = today.split('-').map(Number);
	const next = new Date(Date.UTC(y, m - 1, d + 1));
	const pad = (n: number) => String(n).padStart(2, '0');
	return `${pad(next.getUTCDate())}/${pad(next.getUTCMonth() + 1)}/${next.getUTCFullYear()}`;
}

const logs: string[] = [];
test.beforeEach(({ page }) => {
	logs.length = 0;
	page.on('console', (m) => logs.push(`${m.type()}: ${m.text().slice(0, 300)}`));
	page.on('pageerror', (e) => logs.push(`pageerror: ${String(e).slice(0, 300)}`));
});
test.afterEach(async ({ page }, info) => {
	if (info.status === info.expectedStatus) return;
	const stats = await page
		.getByTestId('stat-today')
		.allInnerTexts()
		.catch(() => []);
	await info.attach('failure-diagnostics.txt', {
		body: [
			`url=${page.url()}`,
			`stat-today elements=${JSON.stringify(stats)}`,
			'console/pageerrors:',
			...logs.slice(-40)
		].join('\n'),
		contentType: 'text/plain'
	});
});

test('registration -> dashboard -> activities -> challenge -> wearable -> analytics -> recommendation', async ({
	page
}) => {
	test.setTimeout(1_200_000);
	const dana = newPerson('Dana');

	// 1 Registration and login
	await register(page, dana, 'Demo Org');
	await expect(page.getByRole('heading', { name: /Welcome, Dana/ })).toBeVisible();

	// 3 Activity creation (onboarding form, genuine server action)
	await page.getByLabel('Name').first().fill('Morning stretch');
	await page.getByLabel('Unit').fill('minutes');
	await page.getByLabel('Daily target').fill('10');
	await page.getByLabel('Every day').check();
	await page.getByLabel('Window starts').fill('00:00');
	await page.getByLabel('Window ends').fill('23:59');
	await page.getByRole('button', { name: 'Create activity' }).click();
	await expect(page.getByText('Your first activity is ready.')).toBeVisible();

	// 6/7 Challenge FIRST (days completed before joining do not count): target 1 day, joined with the habit
	await gotoReady(page, '/challenges/new');
	const today = new Date().toISOString().slice(0, 10);
	await page.getByLabel('Name', { exact: true }).fill('Stretch week');
	await page.getByLabel('Starts on').fill(today);
	await page.getByLabel('Ends on').fill(today);
	await page.getByLabel('Goal (completed days)').fill('1');
	await page.getByRole('button', { name: /Create challenge/i }).click();
	await page.waitForURL(/\/challenges\/[0-9a-f-]{36}/);
	const challengeUrl = page.url();
	await page.getByLabel(/habit/i).selectOption({ label: 'Morning stretch' });
	await page.getByRole('button', { name: /Join/i }).click();
	await expect(page.getByRole('button', { name: /Join/i })).toHaveCount(0); // joined: the form is gone

	// 2 Dashboard: today's occurrence is OPEN
	await gotoReady(page, '/dashboard');
	await expect(page.getByTestId('stat-today')).toHaveText('0 / 1');
	const summary = page.locator('hl-activity-summary').first();
	await expect(summary).toBeVisible();
	await expect(summary).toContainText('Open');

	// 4 Manual completion (value required: target 10) -> DONE, dashboard refreshes
	await summary.getByRole('textbox', { name: /Amount in minutes/ }).fill('10');
	await summary.getByRole('button', { name: 'Log progress' }).click();
	await expect(page.getByTestId('stat-today')).toHaveText('1 / 1');
	await expect(page.locator('hl-activity-summary').first()).toContainText('Done');

	// 7 Participation COMPLETED (pipeline: relay + worker project the done day)
	// (the challenge page does not poll: reload until the projected status shows the Completed badge)
	await gotoReady(page, challengeUrl);
	await expect(async () => {
		await page.reload();
		await expect(page.getByText('Completed ✓')).toBeVisible({ timeout: 4_000 });
	}).toPass({ timeout: 120_000, intervals: [3_000] });

	// 5 Explicit missed on a second habit
	await createHabit(page, { name: 'Evening read', unit: 'pages', target: '1' });
	await gotoReady(page, '/dashboard');
	const read = page.locator('hl-activity-summary', { hasText: 'Evening read' });
	await read.getByRole('button', { name: 'Mark missed' }).click();
	await expect(read).toContainText('Missed');

	// 8 Partner connection: the secret is shown once
	await gotoReady(page, '/integrations');
	await page
		.getByRole('button', { name: /Connect/i })
		.first()
		.click();
	const secret = (await page.getByTestId('signing-secret').innerText()).trim();
	const keyId = (await page.getByTestId('key-id').innerText()).trim();
	expect(secret.length).toBeGreaterThan(20);
	await page.getByRole('button', { name: /I have stored it/i }).click();
	await page.reload();
	await expect(page.getByText(secret)).toHaveCount(0); // never shown again
	await page.getByLabel(/Habit completed by device events/).selectOption({ label: 'Evening read' });
	await page.getByRole('button', { name: 'Link habit' }).click();
	await expect(page.getByRole('button', { name: 'Change linked habit' })).toBeVisible();

	// 9/10 Authenticated simulated wearable event -> the open dashboard updates WITHOUT a reload
	await gotoReady(page, '/dashboard');
	const before = await page.getByTestId('stat-today').innerText();
	expect(await sendWearableEvent({ keyId, secret, value: 1, unit: 'pages' })).toBe(202);
	// The day was explicitly MISSED; a device event within the 24 h late window turns it DONE, with no reload.
	await expect(page.locator('hl-activity-summary', { hasText: 'Evening read' })).toContainText(
		'Done',
		{ timeout: 90_000 }
	);
	await expect(page.getByTestId('refresh-status')).toContainText(/Up to date|Updated/, {
		timeout: 60_000
	});
	expect(await page.getByTestId('stat-today').innerText()).not.toBe(before);

	// 11 Analytics: eight-week trend as a Lit chart, null weeks are gaps not zeros
	await gotoReady(page, '/analytics');
	await expect(page.locator('hl-analytics-chart').first()).toBeVisible();

	// 12-15 Genuine recommendation (seeded legitimate history) and its acceptance
	seedHistory(dana, 'Evening walk');
	await gotoReady(page, '/recommendations');
	// The seeded events reach Analytics through the pipeline: check again until the R1 suggestion appears.
	const walk = page.locator('article', {
		has: page.getByRole('heading', { name: 'Evening walk' })
	});
	await expect(async () => {
		await walk.getByRole('button', { name: 'Check for suggestions' }).click();
		await expect(page.getByText('Improve activity timing').first()).toBeVisible({
			timeout: 10_000
		});
	}).toPass({ timeout: 180_000, intervals: [5_000] });
	await expect(page.getByText(/ranking score/i).first()).toBeVisible();
	await page.getByRole('button', { name: 'Accept and update schedule' }).first().click();

	// The page re-reads the authoritative recommendation: new schedule version 2, effective at the next local midnight
	// of the habit's zone (Europe/Berlin), shown as the date of that day.
	const done = page.getByRole('status').filter({ hasText: 'Schedule updated' });
	await expect(done).toContainText(/schedule version\s+2/i);
	await expect(done).toContainText('taking effect on');
	await expect(done).toContainText(tomorrowInBerlin());

	// Idempotent read-back: reloading re-reads the same accepted state; no second version appears.
	await page.reload();
	await expect(done).toContainText(/schedule version\s+2/i);

	// The Activity Service holds the immutable versions: v1 stays in force, v2 is pending and came from a suggestion.
	await page.getByRole('link', { name: /View the habit's schedule versions/ }).click();
	await expect(page.getByRole('row', { name: /^v2.*Suggestion.*Pending/ })).toBeVisible();
	await expect(page.getByRole('row', { name: /^v1.*In\s+force/ })).toBeVisible();
	await expect(page.getByRole('row', { name: /^v3/ })).toHaveCount(0);

	// No uncaught page error (for example a runaway Svelte effect) at any point of the journey.
	expect(logs.filter((l) => l.startsWith('pageerror'))).toEqual([]);
});
