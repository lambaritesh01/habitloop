import { expect, test } from '@playwright/test';
import { createHabit, newPerson, register, seedHistory, sendWearableEvent } from './support';

/**
 * The mandatory submission walkthrough (docs/DEMO_SCENARIO.md), as one browser test.
 * STATUS: WRITTEN, NOT EXECUTED. No browser was available in Phase 4, so nothing here has ever
 * driven a real browser; the same server-side behaviour is proven by tests/native (HTTP level).
 * Requires the full stack (stack.ps1 up) and PowerShell for the history seeder.
 */
test('registration -> dashboard -> activities -> challenge -> wearable -> analytics -> recommendation', async ({
	page
}) => {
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

	// 2 Dashboard: today's occurrence is OPEN
	await page.goto('/dashboard');
	await expect(page.getByTestId('stat-today')).toHaveText('0 / 1');
	const summary = page.locator('hl-activity-summary').first();
	await expect(summary).toBeVisible();
	await expect(summary).toContainText('Open');

	// 4 Manual completion (value required: target 10) -> DONE, dashboard refreshes
	await summary.getByRole('textbox', { name: /Amount in minutes/ }).fill('10');
	await summary.getByRole('button', { name: 'Log progress' }).click();
	await expect(page.getByTestId('stat-today')).toHaveText('1 / 1');
	await expect(page.locator('hl-activity-summary').first()).toContainText('Done');

	// 5 Explicit missed on a second habit
	await createHabit(page, { name: 'Evening read', unit: 'pages', target: '1' });
	await page.goto('/dashboard');
	const read = page.locator('hl-activity-summary', { hasText: 'Evening read' });
	await read.getByRole('button', { name: 'Mark missed' }).click();
	await expect(read).toContainText('Missed');

	// 6/7 Challenge: target 1 day, joined with the completed habit -> participation COMPLETED
	await page.goto('/challenges/new');
	const today = new Date().toISOString().slice(0, 10);
	await page.getByLabel('Name').fill('Stretch week');
	await page.getByLabel('Starts on').fill(today);
	await page.getByLabel('Ends on').fill(today);
	await page.getByLabel('Goal (completed days)').fill('1');
	await page.getByRole('button', { name: /Create challenge/i }).click();
	await page.waitForURL(/\/challenges\/[0-9a-f-]{36}/);
	await page.getByLabel(/habit/i).selectOption({ label: 'Morning stretch' });
	await page.getByRole('button', { name: /Join/i }).click();
	await expect(page.getByText(/Completed/)).toBeVisible({ timeout: 60_000 }); // pipeline: relay + worker

	// 8 Partner connection: the secret is shown once
	await page.goto('/integrations');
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
	await page.getByRole('button', { name: /Link/i }).click();

	// 9/10 Authenticated simulated wearable event -> the open dashboard updates WITHOUT a reload
	await page.goto('/dashboard');
	const before = await page.getByTestId('stat-today').innerText();
	expect(await sendWearableEvent({ keyId, secret, value: 1, unit: 'pages' })).toBe(202);
	await expect(page.locator('hl-activity-summary', { hasText: 'Evening read' })).toContainText(
		/Done|Missed/,
		{ timeout: 60_000 }
	);
	await expect(page.getByTestId('refresh-status')).toContainText(/Up to date|Updated/, {
		timeout: 60_000
	});
	expect(await page.getByTestId('stat-today').innerText()).not.toBe(before);

	// 11 Analytics: eight-week trend as a Lit chart, null weeks are gaps not zeros
	await page.goto('/analytics');
	await expect(page.locator('hl-analytics-chart').first()).toBeVisible();

	// 12-15 Genuine recommendation (seeded legitimate history) and its acceptance
	seedHistory(dana, 'Evening walk');
	await page.goto('/recommendations');
	await page
		.getByRole('button', { name: /Check for suggestions|Generate/i })
		.first()
		.click();
	await expect(page.getByText('Improve activity timing')).toBeVisible({ timeout: 90_000 });
	await expect(page.getByText(/ranking score/i)).toBeVisible();
	await page
		.getByRole('button', { name: /Accept and update schedule/ })
		.first()
		.click();
	await expect(page.getByText(/Schedule version 2/)).toBeVisible();
	await expect(page.getByText(/taking effect on/)).toBeVisible();
});
