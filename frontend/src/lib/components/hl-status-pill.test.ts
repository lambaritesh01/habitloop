import { describe, expect, it } from 'vitest';
import './hl-status-pill';
import type { HlStatusPill } from './hl-status-pill';

async function mount(attrs: Record<string, string>): Promise<HlStatusPill> {
	const el = document.createElement('hl-status-pill') as HlStatusPill;
	for (const [k, v] of Object.entries(attrs)) el.setAttribute(k, v);
	document.body.appendChild(el);
	await el.updateComplete;
	return el;
}

describe('<hl-status-pill>', () => {
	it('is registered as a custom element', () => {
		expect(customElements.get('hl-status-pill')).toBeDefined();
	});

	it('renders label and status text inside a role=status region', async () => {
		const el = await mount({ label: 'user', status: 'ok' });
		const pill = el.shadowRoot!.querySelector('[role="status"]')!;
		expect(pill.textContent).toContain('user: ready');
	});

	it('re-renders when the status property changes and reflects it', async () => {
		const el = await mount({ label: 'analytics', status: 'ok' });
		el.status = 'down';
		await el.updateComplete;
		expect(el.getAttribute('status')).toBe('down');
		expect(el.shadowRoot!.textContent).toContain('analytics: not ready');
	});

	it('defaults to unknown', async () => {
		const el = await mount({ label: 'x' });
		expect(el.shadowRoot!.textContent).toContain('x: unknown');
	});
});
