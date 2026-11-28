import { expect, test } from '@playwright/test';
import { newPerson, register, uniq } from './support';

const inThreeDays = () => new Date(Date.now() + 3 * 864e5).toISOString().slice(0, 10);

/**
 * Genuine SvelteKit form actions must work with JavaScript DISABLED (plain HTML form posts).
 * STATUS: WRITTEN, NOT EXECUTED (selectors for the invitation/linking journeys are unverified until a real browser run). The same server-side proof exists as cookie-aware HTTP form
 * submissions in tests/native (that is NOT a browser with JavaScript off, and is reported as such).
 */
test.use({ javaScriptEnabled: false });

test('register, create an activity, log it and link nothing without JavaScript', async ({
	page
}) => {
	const p = newPerson('NoJS');
	await register(page, p, undefined, false);

	// Creating an activity (required server action) via a plain form post + redirect.
	await page.getByLabel('Name').first().fill('Walk');
	await page.getByLabel('Unit').fill('times');
	await page.getByLabel('Daily target').fill('1');
	await page.getByLabel('Every day').check();
	await page.getByRole('button', { name: 'Create activity' }).click();
	await expect(page.getByText('Your first activity is ready.')).toBeVisible();

	// The Lit components are not defined without JavaScript: the semantic fallback shows instead.
	await page.goto('/dashboard');
	await expect(page.getByRole('article', { name: 'Walk' })).toBeVisible();
	await page.getByRole('button', { name: 'Mark done' }).click();
	await expect(page.getByTestId('stat-today')).toHaveText('1 / 1');
});

test('server-side validation errors render without JavaScript', async ({ page }) => {
	// Not signed in: the protected form redirects to the login page with a safe return path.
	await page.goto('/activities/new');
	await expect(page).toHaveURL(/\/login\?reason=required/);

	// Submitting the empty login form is validated on the server and the errors render.
	await page.getByRole('button', { name: 'Sign in' }).click();
	await expect(page.getByText('Email is required.')).toBeVisible();
});

test('integration linking is a plain form post: connect the partner, then link a habit', async ({
	page
}) => {
	const p = newPerson('NoJS2');
	await register(page, p, undefined, false);
	await page.getByLabel('Name').first().fill('Read');
	await page.getByLabel('Unit').fill('pages');
	await page.getByLabel('Daily target').fill('1');
	await page.getByLabel('Every day').check();
	await page.getByRole('button', { name: 'Create activity' }).click();
	await expect(page.getByText('Your first activity is ready.')).toBeVisible();

	await page.goto('/integrations');
	await page.getByRole('button', { name: 'Connect', exact: true }).first().click();
	// The signing secret is shown once, in the server-rendered response (no script involved).
	await expect(page.getByRole('alert').first()).toBeVisible();
	await page.getByLabel('Habit completed by device events').selectOption({ label: 'Read' });
	await page.getByRole('button', { name: 'Link habit' }).click();
	await expect(page.getByRole('button', { name: 'Change linked habit' })).toBeVisible();
});

test('challenge invitation acceptance is a plain form post (administrator invites a member)', async ({
	browser
}) => {
	// Two independent browser contexts with JavaScript disabled.
	const off = { javaScriptEnabled: false };
	const adminCtx = await browser.newContext(off);
	const memberCtx = await browser.newContext(off);
	const admin = await adminCtx.newPage();
	const member = await memberCtx.newPage();
	const a = newPerson('Admin');
	const m = newPerson('Member');
	const org = `Org ${uniq()}`;
	await register(admin, a, org, false);

	// Administrator creates a one-time tenant invitation; the member registers through it.
	await admin.goto('/profile');
	await admin.getByRole('button', { name: 'Create invitation' }).click();
	const token =
		(await admin.getByTestId('invite-secret').locator('code').nth(1).textContent())?.trim() ?? '';
	expect(token.length).toBeGreaterThanOrEqual(20);
	// Without JavaScript the radio cannot reveal the token field, so the member follows the share link, which
	// pre-selects "I have an invitation" and pre-fills the token on the server.
	await member.goto(`/register?invite=${encodeURIComponent(token)}`);
	await expect(member.getByLabel('Invitation token')).toHaveValue(token);
	await member.getByLabel('Display name').fill(m.name);
	await member.getByLabel('Email').fill(m.email);
	await member.getByLabel('Password', { exact: true }).fill(m.password);
	await member.getByLabel('Repeat password').fill(m.password);
	await member.getByLabel('Time zone').fill('Europe/Berlin');
	await member.getByRole('button', { name: 'Create account' }).click();
	await member.waitForURL(/\/onboarding/);
	await member.getByLabel('Name').first().fill('Stretch');
	await member.getByLabel('Unit').fill('minutes');
	await member.getByLabel('Daily target').fill('5');
	await member.getByLabel('Every day').check();
	await member.getByRole('button', { name: 'Create activity' }).click();
	await expect(member.getByText('Your first activity is ready.')).toBeVisible();

	// Administrator creates a private challenge and invites the member (form post).
	await admin.goto('/challenges/new');
	await admin.getByLabel('Name').first().fill('Invite-only');
	await admin.getByLabel(/Private/).check();
	await admin.getByLabel('Ends on').fill(inThreeDays());
	await admin.getByLabel('Goal (completed days)').fill('1');
	await admin.getByRole('button', { name: 'Create challenge' }).click();
	await admin.waitForURL(/\/challenges\/[0-9a-f-]{36}/);
	await admin.getByLabel('Person').selectOption({ label: m.name });
	await admin.getByRole('button', { name: 'Send invitation' }).click();
	await expect(admin.getByText(/Invitation sent/)).toBeVisible();

	// The member accepts with one of their habits.
	await member.goto('/invitations');
	await member.getByLabel('Habit that counts').selectOption({ label: 'Stretch' });
	await member.getByRole('button', { name: 'Accept and join' }).click();
	await expect(member).toHaveURL(/\/challenges\/[0-9a-f-]{36}/);
	await adminCtx.close();
	await memberCtx.close();
});
