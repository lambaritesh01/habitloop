import { describe, expect, it } from 'vitest';
import './hl-partner-tile';
import type { HlPartnerTile, PartnerToggleDetail } from './hl-partner-tile';

async function mount(attrs: Record<string, string>): Promise<HlPartnerTile> {
	const el = document.createElement('hl-partner-tile') as HlPartnerTile;
	for (const [k, v] of Object.entries(attrs)) el.setAttribute(k, v);
	document.body.appendChild(el);
	await el.updateComplete;
	return el;
}

describe('<hl-partner-tile>', () => {
	it('is registered and defaults to not connected', async () => {
		expect(customElements.get('hl-partner-tile')).toBeDefined();
		const el = await mount({ 'partner-name': 'HabitLoop Connect', description: 'Simulated' });
		expect(el.shadowRoot!.textContent).toContain('HabitLoop Connect');
		expect(el.shadowRoot!.textContent).toContain('Not connected');
		expect(el.shadowRoot!.querySelector('dl')).toBeNull();
	});

	it('shows connection details, habit, counts and pending events when ACTIVE', async () => {
		const el = await mount({
			'partner-name': 'P',
			status: 'ACTIVE',
			'habit-name': 'Walk',
			'event-count': '4',
			'pending-events': '2',
			'last-event-status': 'RECEIVED'
		});
		const t = el.shadowRoot!.textContent!;
		expect(t).toContain('Connected');
		expect(t).toContain('Walk');
		expect(t).toContain('2 pending');
		expect(t).toContain('Event processing');
		expect(el.getAttribute('status')).toBe('ACTIVE');
	});

	it('warns when no habit is linked and reports disconnected / failed states', async () => {
		const el = await mount({ 'partner-name': 'P', status: 'ACTIVE' });
		expect(el.shadowRoot!.textContent).toContain('None yet');
		el.status = 'REVOKED';
		el.lastEventStatus = 'DEAD';
		await el.updateComplete;
		expect(el.shadowRoot!.textContent).toContain('Disconnected');
		expect(el.shadowRoot!.textContent).toContain('Last event failed');
	});

	it('toggles details with aria-expanded and emits hl-partner-toggle', async () => {
		const el = await mount({ 'partner-name': 'P', status: 'ACTIVE' });
		const seen: PartnerToggleDetail[] = [];
		el.addEventListener('hl-partner-toggle', (e) => seen.push((e as CustomEvent).detail));
		const btn = el.shadowRoot!.querySelector<HTMLButtonElement>('button.link')!;
		expect(btn.getAttribute('aria-expanded')).toBe('false');
		btn.click();
		await el.updateComplete;
		expect(el.shadowRoot!.querySelector('button.link')!.getAttribute('aria-expanded')).toBe('true');
		expect(seen).toEqual([{ expanded: true, partner: 'P', status: 'ACTIVE' }]);
		expect(el.shadowRoot!.querySelector('slot[name="actions"]')).not.toBeNull();
	});
});
