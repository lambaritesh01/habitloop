import { defineConfig, devices } from '@playwright/test';

/**
 * STATUS: specifications written, NOT EXECUTED anywhere yet. No browser has been downloaded on the development
 * machine (not authorised); the first execution is planned for the manually triggered GitHub Actions workflow
 * (.github/workflows/compose-e2e.yml), which installs Chromium on the hosted runner only.
 *
 * Local run (after approval): the complete stack must already be running (Docker Compose or the native stack):
 *   npx playwright install chromium ; npm run test:e2e
 * The specs register their own users, so they are repeatable. `workers: 1` because the walkthrough relies on
 * background pipeline processes shared by the whole stack.
 *
 * Projects: `desktop` runs every spec; `mobile` (390x844 touch viewport) runs only the responsive/visual and
 * landing specs, because the long walkthrough is viewport-independent.
 * CI evidence policy (CI=true): no traces and no video (they would contain the one-time signing secret and session
 * cookies); screenshots only on failure plus the explicit synthetic-data screenshots of e2e/visual.spec.ts.
 */
const ci = !!process.env.CI;

export default defineConfig({
	testDir: 'e2e',
	workers: 1,
	retries: 0,
	timeout: 90_000, // the long walkthrough raises its own limit
	expect: { timeout: 20_000 },
	reporter: ci ? [['list'], ['junit', { outputFile: 'test-results/junit.xml' }]] : 'list',
	outputDir: 'test-results',
	// No webServer block on purpose: the stack (database, services, pipeline) must already be running.
	use: {
		baseURL: process.env.HL_FRONTEND_URL ?? 'http://127.0.0.1:3000',
		trace: ci ? 'off' : 'retain-on-failure',
		screenshot: 'only-on-failure',
		video: 'off'
	},
	projects: [
		{ name: 'desktop', use: { ...devices['Desktop Chrome'] } },
		{
			name: 'mobile',
			use: { ...devices['Pixel 7'] },
			testMatch: /(visual|home)\.spec\.ts/
		}
	]
});
