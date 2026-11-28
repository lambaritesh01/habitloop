import fs from 'node:fs';
import { sveltekit } from '@sveltejs/kit/vite';
import { searchForWorkspaceRoot } from 'vite';
import { defineConfig } from 'vitest/config';

// node_modules is a junction to a directory outside the repository (kept out of any cloud-synced folder);
// Vite must be allowed to serve files from its real location.
const realNodeModules = fs.existsSync('node_modules') ? fs.realpathSync('node_modules') : undefined;

export default defineConfig({
	plugins: [sveltekit()],
	server: {
		fs: {
			allow: [searchForWorkspaceRoot(process.cwd()), ...(realNodeModules ? [realNodeModules] : [])]
		}
	},
	test: {
		environment: 'jsdom',
		include: ['src/**/*.test.ts'],
		globals: false
	},
	resolve: process.env.VITEST ? { conditions: ['browser'] } : undefined
});
