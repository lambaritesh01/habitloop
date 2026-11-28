import adapter from '@sveltejs/adapter-node';
import { vitePreprocess } from '@sveltejs/vite-plugin-svelte';

/**
 * adapter-node: the server runtime that executes genuine form actions and acts as the
 * same-origin backend-for-frontend. In the planned hybrid deployment the static output
 * (`build/client`, `build/prerendered`) is synced to S3 behind CloudFront while this server runs
 * separately (Lambda Function URL) - see architecture ADR-003. Only the public marketing page is
 * prerendered; every authenticated route is dynamic and served `no-store`.
 * @type {import('@sveltejs/kit').Config}
 */
const config = {
	preprocess: vitePreprocess(),
	kit: {
		adapter: adapter(),
		// SvelteKit's built-in CSRF origin check (csrf.checkOrigin) stays at its secure default.
		csp: {
			mode: 'auto',
			directives: {
				'default-src': ['self'],
				'script-src': ['self'],
				'style-src': ['self', 'unsafe-inline'],
				'img-src': ['self', 'data:'],
				'font-src': ['self'],
				'connect-src': ['self'],
				'object-src': ['none'],
				'base-uri': ['self'],
				'form-action': ['self'],
				'frame-ancestors': ['none']
			}
		}
	}
};

export default config;
