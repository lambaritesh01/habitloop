import AxeBuilder from '@axe-core/playwright';
import { expect, test } from '@playwright/test';
import { createHabit, newPerson, register, gotoReady } from './support';

/**
 * Automated accessibility checks (axe-core, WCAG 2.x A/AA rules) on the key screens, desktop and mobile projects.
 * Scope and limits: axe detects only a subset of accessibility problems; this is NOT a manual audit and does not
 * replace keyboard/screen-reader testing. Fails on serious or critical violations; minor/moderate ones are attached to the
 * test output as a list for inspection.
 */
const SCREENS = [
	'/',
	'/login',
	'/register',
	'/dashboard',
	'/activities',
	'/activities/new',
	'/challenges',
	'/integrations',
	'/analytics',
	'/recommendations'
];
const PUBLIC = new Set(['/', '/login', '/register']);

test('key screens have no serious or critical automated accessibility violations', async ({
	page
}, info) => {
	const report: string[] = [];
	const blocking: string[] = [];
	async function audit(route: string) {
		await gotoReady(page, route);
		await expect(page.locator('main')).toBeVisible();
		const r = await new AxeBuilder({ page })
			.withTags(['wcag2a', 'wcag2aa', 'wcag21a', 'wcag21aa', 'wcag22aa'])
			.analyze();
		for (const v of r.violations) {
			const where = v.nodes
				.slice(0, 4)
				.map(
					(n) =>
						`${n.target.join(' ')} ${(n.any[0]?.message ?? n.failureSummary ?? '').slice(0, 160)}`
				)
				.join(' | ');
			const line = `${route} [${v.impact}] ${v.id}: ${v.help} (${v.nodes.length} node(s)) ${where}`;
			report.push(line);
			if (v.impact === 'serious' || v.impact === 'critical') blocking.push(line);
		}
	}
	for (const route of SCREENS.filter((r) => PUBLIC.has(r))) await audit(route);
	const p = newPerson('A11y');
	await register(page, p);
	await createHabit(page, { name: 'Morning stretch', unit: 'minutes', target: '10' });
	for (const route of SCREENS.filter((r) => !PUBLIC.has(r))) await audit(route);
	await info.attach('axe-violations.txt', {
		body: report.join('\n') || 'none',
		contentType: 'text/plain'
	});
	expect(blocking, blocking.join('\n')).toEqual([]);
});
