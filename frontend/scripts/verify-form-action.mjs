// Starts the BUILT SvelteKit server (adapter-node) and verifies, WITHOUT any backend service, that the
// genuine form actions and the session guard run server-side: plain HTTP form POSTs (no JavaScript
// involved), server-side validation, SvelteKit's CSRF origin check, authentication redirects and
// non-cacheable dynamic responses. Run after `npm run build`. Exit code != 0 on any failed assertion.
// The full end-to-end suites against the real backend are in tests/native (frontend.ps1 native).
import { spawn } from 'node:child_process';
import { existsSync } from 'node:fs';
import net from 'node:net';

if (!existsSync('build/index.js')) {
	console.error('build/index.js not found - run `npm run build` first.');
	process.exit(2);
}

const port = await new Promise((resolve) => {
	const s = net.createServer().listen(0, '127.0.0.1', () => {
		const { port } = s.address();
		s.close(() => resolve(port));
	});
});
const origin = `http://127.0.0.1:${port}`;
const server = spawn(process.execPath, ['build'], {
	// Backend ports are deliberately unreachable: these checks must not need any service.
	env: {
		...process.env,
		HOST: '127.0.0.1',
		PORT: String(port),
		ORIGIN: origin,
		HL_SERVICE_URL_USER: 'http://127.0.0.1:9'
	},
	stdio: ['ignore', 'pipe', 'pipe']
});

const PROBE = ['never', 'echoed', 'probe'].join('-'); // runtime-built, not a literal credential
let failures = 0;
const check = (name, ok, detail = '') => {
	console.log(`${ok ? 'PASS' : 'FAIL'}  ${name}${ok ? '' : ` -> ${detail}`}`);
	if (!ok) failures++;
};

async function waitUp() {
	for (let i = 0; i < 60; i++) {
		try {
			const r = await fetch(`${origin}/login`);
			if (r.status === 200) return;
		} catch {
			/* not up yet */
		}
		await new Promise((r) => setTimeout(r, 250));
	}
	throw new Error('server did not start');
}

const post = (path, body, headers = {}) =>
	fetch(`${origin}${path}`, {
		method: 'POST',
		redirect: 'manual',
		headers: {
			'content-type': 'application/x-www-form-urlencoded',
			// What a browser sends for a plain (no-JavaScript) form submission. Without it SvelteKit
			// content-negotiates a JSON action response for Node's default `Accept: */*`.
			accept: 'text/html,application/xhtml+xml',
			origin,
			...headers
		},
		body: new URLSearchParams(body).toString()
	});

try {
	await waitUp();

	let r = await fetch(`${origin}/login`);
	let html = await r.text();
	check(
		'GET /login renders a real <form method="POST">',
		r.status === 200 && /<form[^>]*method="POST"/i.test(html)
	);
	check('the dynamic page is not cacheable', r.headers.get('cache-control') === 'no-store');

	r = await post('/login', { email: '', password: '' });
	html = await r.text();
	check(
		'login with empty fields is rejected by the server action (422)',
		r.status === 422,
		String(r.status)
	);
	check('validation errors are rendered by the server', html.includes('Email is required.'));

	r = await post('/register', { mode: 'create', email: 'bad', password: 'short' });
	html = await r.text();
	check(
		'register validation runs on the server (422, field errors)',
		r.status === 422 && html.includes('at least 12 characters'),
		String(r.status)
	);

	r = await post('/login', { email: 'a@b.co', password: 'x' }, { origin: 'http://evil.example' });
	check(
		'cross-origin POST blocked by the CSRF origin check (403)',
		r.status === 403,
		String(r.status)
	);

	r = await post('/login', { email: 'a@b.co', password: PROBE });
	html = await r.text();
	check(
		'backend unreachable: friendly error, no 500, password never echoed',
		r.status !== 500 && !html.includes(PROBE),
		String(r.status)
	);

	r = await fetch(`${origin}/dashboard`, { redirect: 'manual' });
	check(
		'protected route without a session redirects to sign-in',
		r.status === 303 && (r.headers.get('location') ?? '').startsWith('/login?reason=required'),
		`${r.status} ${r.headers.get('location')}`
	);

	r = await post('/activities/new?/create', { name: 'x' });
	check(
		'protected form action without a session is redirected, not executed',
		r.status === 303 && (r.headers.get('location') ?? '').startsWith('/login'),
		`${r.status} ${r.headers.get('location')}`
	);

	r = await fetch(`${origin}/login`, { redirect: 'manual' });
	await r.text();
	check(
		'dynamic routes carry the security headers set by the server hook',
		r.headers.get('x-content-type-options') === 'nosniff' &&
			r.headers.get('x-frame-options') === 'DENY' &&
			(r.headers.get('content-security-policy') ?? '').includes("default-src 'self'")
	);

	// The public landing page is prerendered: a static file that bypasses hooks.server.ts. In the
	// hybrid AWS design it comes from S3, so its security headers must be added by a CloudFront
	// response-headers policy (cloud-phase task). It must contain nothing personalised.
	r = await fetch(`${origin}/`);
	html = await r.text();
	check(
		'landing page is served from the prerendered static output (no personalised data)',
		r.status === 200 && html.includes('HabitLoop') && r.headers.get('set-cookie') === null
	);
} catch (e) {
	check('script executed without errors', false, String(e));
} finally {
	server.kill();
}
console.log(failures === 0 ? '\nAll form-action checks passed.' : `\n${failures} check(s) FAILED.`);
process.exit(failures === 0 ? 0 : 1);
