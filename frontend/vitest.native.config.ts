import { defineConfig } from 'vitest/config';

/**
 * Native HTTP integration suite: runs against the REAL running stack (scripts/dev/stack.ps1 up),
 * not against mocks. Separate from the unit suite (`npm test`) because it needs PostgreSQL, the six
 * services, the event pipeline and the built SvelteKit server to be running.
 *   .\scripts\dev\frontend.ps1 native
 */
export default defineConfig({
	test: {
		environment: 'node',
		include: ['tests/native/**/*.native.test.ts'],
		globalSetup: ['tests/native/global-setup.ts'],
		testTimeout: 120_000,
		hookTimeout: 120_000,
		fileParallelism: false,
		sequence: { concurrent: false }
	}
});
