import { expect, test } from '@playwright/test';
import { newPerson, uniq } from './support';

/**
 * Regression: text typed into the server-rendered registration form BEFORE hydration finishes must survive hydration.
 * The script bundles are held back by the test, the fields are filled while the page is still plain HTML, then the
 * bundles are released and the form must still hold every typed value and register successfully.
 */
test('text typed before hydration finishes survives hydration and registration succeeds', async ({
	page
}) => {
	let release: () => void = () => {};
	const gate = new Promise<void>((resolve) => (release = resolve));
	await page.route('**/_app/immutable/**/*.js', async (route) => {
		await gate;
		await route.continue();
	});

	const p = newPerson('Early');
	const org = `Early Org ${uniq()}`;
	await page.goto('/register', { waitUntil: 'domcontentloaded' });
	// Not hydrated yet: the marker must be absent while we type.
	await expect(page.locator('html[data-hydrated="true"]')).toHaveCount(0);
	await page.getByLabel('Organisation name').fill(org);
	await page.getByLabel('Display name').fill(p.name);
	await page.getByLabel('Email').fill(p.email);
	await page.getByLabel('Password', { exact: true }).fill(p.password);
	await page.getByLabel('Repeat password').fill(p.password);
	await page.getByLabel('Time zone').fill('Europe/Berlin');

	release();
	await page.locator('html[data-hydrated="true"]').waitFor({ state: 'attached' });

	await expect(page.getByLabel('Organisation name')).toHaveValue(org);
	await expect(page.getByLabel('Display name')).toHaveValue(p.name);
	await expect(page.getByLabel('Email')).toHaveValue(p.email);
	await expect(page.getByLabel('Time zone')).toHaveValue('Europe/Berlin');

	await page.getByRole('button', { name: 'Create account' }).click();
	await page.waitForURL(/\/onboarding/);
});

test('without JavaScript the registration form still renders and validates on the server', async ({
	browser
}) => {
	const ctx = await browser.newContext({ javaScriptEnabled: false });
	const page = await ctx.newPage();
	await page.goto('/register');
	await page.getByRole('button', { name: 'Create account' }).click();
	await expect(page.getByText('Email is required.')).toBeVisible();
	await ctx.close();
	// after a failed submission the server echoes what was typed
	const ctx2 = await browser.newContext({ javaScriptEnabled: false });
	const p2 = await ctx2.newPage();
	await p2.goto('/register');
	await p2.getByLabel('Email').fill('echo@example.test');
	await p2.getByRole('button', { name: 'Create account' }).click();
	await expect(p2.getByLabel('Email')).toHaveValue('echo@example.test');
	await ctx2.close();
});
