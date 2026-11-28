import { afterEach, describe, expect, it } from 'vitest';
import './hl-activity-summary';
import type { HlActivitySummary } from './hl-activity-summary';

async function mount(
	attrs: Record<string, string> = {},
	children = ''
): Promise<HlActivitySummary> {
	const el = document.createElement('hl-activity-summary') as HlActivitySummary;
	for (const [k, v] of Object.entries(attrs)) el.setAttribute(k, v);
	el.innerHTML = children;
	document.body.append(el);
	await el.updateComplete;
	return el;
}
const text = (el: HlActivitySummary) =>
	el.shadowRoot?.textContent?.replace(/\s+/g, ' ').trim() ?? '';

afterEach(() => {
	document.body.innerHTML = '';
});

describe('<hl-activity-summary>', () => {
	it('is registered once and renders the habit, status and progress', async () => {
		expect(customElements.get('hl-activity-summary')).toBeTruthy();
		const el = await mount({
			name: 'Morning run',
			status: 'OPEN',
			progress: '10',
			target: '30',
			unit: 'minutes',
			'window-start': '07:00',
			'window-end': '09:00',
			'local-date': '2026-11-28'
		});
		const t = text(el);
		expect(t).toContain('Morning run');
		expect(t).toContain('Open');
		expect(t).toContain('10 of 30 minutes');
		expect(t).toContain('Window 07:00–09:00');
		const bar = el.shadowRoot?.querySelector('[role="progressbar"]');
		expect(bar?.getAttribute('aria-valuenow')).toBe('10');
		expect(bar?.getAttribute('aria-valuemax')).toBe('30');
		expect(bar?.getAttribute('aria-valuetext')).toBe('10 of 30 minutes');
	});

	it('shows DONE and MISSED as occurrence states (never COMPLETED) with text, not colour alone', async () => {
		const done = await mount({ name: 'A', status: 'DONE', progress: '1', target: '1' });
		expect(text(done)).toContain('Done');
		expect(text(done)).not.toContain('Completed');
		document.body.innerHTML = '';
		const missed = await mount({ name: 'B', status: 'MISSED', progress: '0', target: '1' });
		expect(text(missed)).toContain('Missed');
	});

	it('offers the late-correction hint only for MISSED days that are correctable', async () => {
		const yes = await mount({ name: 'B', status: 'MISSED', correctable: 'true' });
		expect(text(yes)).toContain('still correct this day');
		document.body.innerHTML = '';
		const no = await mount({ name: 'B', status: 'MISSED', correctable: 'false' });
		expect(text(no)).not.toContain('still correct this day');
		document.body.innerHTML = '';
		const open = await mount({ name: 'B', status: 'OPEN', correctable: 'true' });
		expect(text(open)).not.toContain('still correct this day');
	});

	it('accepts numeric properties as well as string attributes, and clamps the bar', async () => {
		const el = await mount({ name: 'A', status: 'OPEN' });
		el.progress = 50;
		el.target = 10;
		await el.updateComplete;
		const span = el.shadowRoot?.querySelector('.bar > span') as HTMLElement;
		expect(span.style.width).toBe('100%');
	});

	it('shows a streak only when positive', async () => {
		expect(text(await mount({ name: 'A', streak: '4' }))).toContain('4-day streak');
		document.body.innerHTML = '';
		expect(text(await mount({ name: 'A', streak: '' }))).not.toContain('streak');
	});

	it('exposes the real, server-handled form through a named slot', async () => {
		const el = await mount(
			{ name: 'A' },
			'<form slot="actions" method="POST"><button>Mark done</button></form>'
		);
		const slot = el.shadowRoot?.querySelector('slot[name="actions"]') as HTMLSlotElement;
		const assigned = slot.assignedElements();
		expect(assigned).toHaveLength(1);
		expect(assigned[0].tagName).toBe('FORM');
	});

	it('toggles the details region and dispatches a composed, bubbling hl-activity-toggle event', async () => {
		const el = await mount({ name: 'Read', status: 'OPEN' });
		const events: CustomEvent[] = [];
		document.addEventListener('hl-activity-toggle', (e) => events.push(e as CustomEvent));
		const btn = el.shadowRoot?.querySelector('button.link') as HTMLButtonElement;
		expect(btn.getAttribute('aria-expanded')).toBe('false');
		btn.click();
		await el.updateComplete;
		expect(btn.getAttribute('aria-expanded')).toBe('true');
		expect(el.shadowRoot?.querySelector('#details')?.hasAttribute('hidden')).toBe(false);
		expect(events).toHaveLength(1);
		expect(events[0].detail).toEqual({ expanded: true, name: 'Read', status: 'OPEN' });
		expect(events[0].bubbles && events[0].composed).toBe(true);
		btn.click();
		await el.updateComplete;
		expect(events[1].detail.expanded).toBe(false);
	});
});
