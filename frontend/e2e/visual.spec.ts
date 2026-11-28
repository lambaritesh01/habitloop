import { expect, test } from '@playwright/test';
import { createHabit, newPerson, register, gotoReady } from './support';

/**
 * Responsive visual evidence with SYNTHETIC data only: one account, a few key screens, full-page screenshots per
 * project (desktop and mobile), plus a horizontal-overflow assertion. STATUS: WRITTEN, NOT EXECUTED.
 * Screenshots go to e2e-screenshots/ (git-ignored) and are uploaded by CI with a short retention.
 */
const SCREENS = [
	'/dashboard',
	'/activities',
	'/challenges',
	'/integrations',
	'/analytics',
	'/recommendations'
];

test('key screens render without horizontal overflow and are captured for inspection', async ({
	page
}, info) => {
	const p = newPerson('Visual');
	await register(page, p);
	await createHabit(page, { name: 'Morning stretch', unit: 'minutes', target: '10' });
	for (const route of SCREENS) {
		await gotoReady(page, route);
		await expect(page.locator('main')).toBeVisible();
		const overflow = await page.evaluate(
			() => document.documentElement.scrollWidth - document.documentElement.clientWidth
		);
		expect(overflow, `${route} overflows horizontally on ${info.project.name}`).toBeLessThanOrEqual(
			1
		);
		await page.screenshot({
			path: `e2e-screenshots/${info.project.name}${route.replaceAll('/', '_')}.png`,
			fullPage: true
		});
	}
});
