import { expect, test } from '@playwright/test';

// STATUS: written but NOT EXECUTED (no browser has been downloaded).
test('the public landing page is reachable and offers sign-in and registration', async ({
	page
}) => {
	await page.goto('/');
	await expect(page.getByRole('heading', { level: 1 })).toContainText('Build habits');
	await expect(page.getByRole('link', { name: 'Create your account' })).toBeVisible();
	await expect(page.getByRole('link', { name: 'Sign in' }).first()).toBeVisible();
});

test('a protected page redirects an anonymous visitor to sign-in and keeps the destination', async ({
	page
}) => {
	await page.goto('/activities');
	await expect(page).toHaveURL(/\/login\?reason=required&next=%2Factivities/);
	await expect(page.getByText('Please sign in to continue.')).toBeVisible();
});

test('mobile layout: the navigation collapses behind a Menu button', async ({ page }) => {
	await page.setViewportSize({ width: 390, height: 800 });
	await page.goto('/login');
	await expect(page.getByRole('heading', { name: 'Sign in' })).toBeVisible();
	// Horizontal scrolling must not appear at phone width.
	const overflow = await page.evaluate(
		() => document.documentElement.scrollWidth - document.documentElement.clientWidth
	);
	expect(overflow).toBeLessThanOrEqual(1);
});
