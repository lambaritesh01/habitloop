import { expect, test } from '@playwright/test';
import { createHabit, newPerson, register, gotoReady } from './support';

/**
 * Browser-only properties that HTTP-level tests cannot prove: Lit registration and hydration,
 * accessibility semantics, cookie/script isolation and CSP. STATUS: WRITTEN, NOT EXECUTED.
 */
test('the four Lit components register, upgrade and are accessible', async ({ page }) => {
	const consoleErrors: string[] = [];
	page.on('console', (m) => {
		if (m.type() === 'error') consoleErrors.push(m.text());
	});
	await register(page, newPerson('Lit'));
	await createHabit(page, { name: 'Lit habit', unit: 'minutes', target: '5' });
	await gotoReady(page, '/dashboard');

	for (const tag of ['hl-activity-summary', 'hl-analytics-chart']) {
		await expect.poll(() => page.evaluate((t) => Boolean(customElements.get(t)), tag)).toBe(true);
	}
	const summary = page.locator('hl-activity-summary').first();
	// Shadow DOM content is rendered and exposes a labelled progress bar.
	await expect(summary.getByRole('progressbar')).toHaveAttribute('aria-valuemax', '5');
	// Keyboard: the Details toggle is a real button with aria-expanded and fires hl-activity-toggle.
	const toggle = summary.getByRole('button', { name: 'Details' });
	await toggle.focus();
	await page.keyboard.press('Enter');
	await expect(toggle).toHaveAttribute('aria-expanded', 'true');

	// No hydration mismatch or Lit/Svelte errors in the console.
	expect(consoleErrors.filter((e) => /hydrat|lit|custom element/i.test(e))).toEqual([]);

	await gotoReady(page, '/challenges');
	await expect
		.poll(() => page.evaluate(() => Boolean(customElements.get('hl-challenge-card'))))
		.toBe(true);
	await gotoReady(page, '/integrations');
	await expect
		.poll(() => page.evaluate(() => Boolean(customElements.get('hl-partner-tile'))))
		.toBe(true);
	await expect(page.locator('hl-partner-tile').first()).toContainText('Not connected');
});

test('the access token is invisible to page JavaScript and never stored in the browser', async ({
	page,
	context
}) => {
	await register(page, newPerson('Sec'));
	await gotoReady(page, '/dashboard');
	const cookies = await context.cookies();
	const session = cookies.find((c) => c.name === 'hl_session');
	expect(session?.httpOnly).toBe(true);
	expect(session?.sameSite).toBe('Lax');
	expect(await page.evaluate(() => document.cookie)).not.toContain('hl_session');
	const stored = await page.evaluate(() =>
		JSON.stringify({ l: { ...localStorage }, s: { ...sessionStorage } })
	);
	expect(stored).not.toContain(session?.value ?? 'x');
	expect(stored).not.toMatch(/eyJ[A-Za-z0-9_-]{10,}/); // no JWT-looking value anywhere
	// SvelteKit page data embedded in the document must not carry the token either.
	const html = await page.content();
	expect(html).not.toContain(session?.value ?? 'x');
});

test('the Content-Security-Policy is enforced without violations on the main screens', async ({
	page
}) => {
	const violations: string[] = [];
	page.on('console', (m) => {
		if (/content security policy/i.test(m.text())) violations.push(m.text());
	});
	await register(page, newPerson('Csp'));
	for (const path of [
		'/dashboard',
		'/activities',
		'/challenges',
		'/integrations',
		'/analytics',
		'/recommendations',
		'/profile'
	]) {
		await gotoReady(page, path);
	}
	expect(violations).toEqual([]);
});

test('signing out clears the session and protected pages are no longer reachable', async ({
	page
}) => {
	await register(page, newPerson('Out'));
	await page.getByRole('button', { name: 'Sign out' }).first().click();
	await expect(page).toHaveURL(/\/login\?reason=signed-out/);
	await gotoReady(page, '/dashboard');
	await expect(page).toHaveURL(/\/login/);
	await page.goBack();
	// The no-store response must stop the back button from showing a cached private page.
	await expect(page).not.toHaveURL(/\/dashboard$/);
});

test('an expired session is explained and the user can return to where they were', async ({
	page,
	context
}) => {
	await register(page, newPerson('Exp'));
	await context.clearCookies();
	await gotoReady(page, '/activities');
	await expect(page).toHaveURL(/\/login\?reason=required&next=%2Factivities/);
});
