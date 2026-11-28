import fs from 'node:fs';
import path from 'node:path';
import { BASE, SERVICES } from './harness';

/**
 * The native suites create real tenants and, by design, leave them behind. They must therefore run against the disposable
 * database (stack.ps1 up -Native), never the demonstration database. stack.ps1 records the database it runs against.
 */
function assertDisposableStack(): void {
	if (process.env.HL_NATIVE_ALLOW_DEMO_DB === '1') return;
	const f = path.join(process.env.LOCALAPPDATA ?? '', 'NAGP-AWS', 'habitloop', 'run', 'stack.db');
	const db = fs.existsSync(f) ? fs.readFileSync(f, 'utf8').trim() : '';
	if (!/^habitloop_(native|test)(_[a-z0-9]{1,16})?$/.test(db)) {
		throw new Error(
			`Native HTTP tests refuse to run: the stack's database is '${db || 'unknown'}', not a disposable one. Start it with: .\\scripts\\dev\\stack.ps1 up -Native`
		);
	}
}

/** Fail loudly (never skip silently) when the stack is not running: unexecuted must be reported as unexecuted. */
export default async function setup(): Promise<void> {
	assertDisposableStack();
	const probes: [string, string][] = [
		['frontend', `${BASE}/login`],
		...Object.entries(SERVICES).map(
			([name, base]) => [name, `${base}/api/${name}/health/ready`] as [string, string]
		)
	];
	const down: string[] = [];
	for (const [name, url] of probes) {
		try {
			const r = await fetch(url, { signal: AbortSignal.timeout(5000) });
			if (!r.ok) down.push(`${name} (${r.status})`);
		} catch {
			down.push(`${name} (unreachable)`);
		}
	}
	if (down.length) {
		throw new Error(
			`Native HTTP tests need the running stack. Not ready: ${down.join(', ')}. Run: .\\scripts\\dev\\frontend.ps1 build; .\\scripts\\dev\\stack.ps1 up`
		);
	}
}
