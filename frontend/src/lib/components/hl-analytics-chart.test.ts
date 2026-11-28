import { describe, expect, it } from 'vitest';
import './hl-analytics-chart';
import type { HlAnalyticsChart } from './hl-analytics-chart';

async function mount(props: Record<string, unknown>, attrs: Record<string, string> = {}) {
	const el = document.createElement('hl-analytics-chart') as HlAnalyticsChart;
	for (const [k, v] of Object.entries(attrs)) el.setAttribute(k, v);
	Object.assign(el, props);
	document.body.appendChild(el);
	await el.updateComplete;
	return el;
}
const pts = [
	{ label: '2026-W01', value: 80, note: '4 of 5 done' },
	{ label: '2026-W02', value: null },
	{ label: '2026-W03', value: 0 }
];

describe('<hl-analytics-chart>', () => {
	it('is registered', () => {
		expect(customElements.get('hl-analytics-chart')).toBeDefined();
	});

	it('draws bars for values (including a real zero) and a gap for null', async () => {
		const el = await mount({ heading: 'Trend', points: pts });
		const root = el.shadowRoot!;
		expect(root.querySelectorAll('.bar-hit')).toHaveLength(2); // 80 and 0
		expect(root.querySelectorAll('.gap')).toHaveLength(1);
		const gap = root.querySelector('[aria-label^="2026-W02"]')!;
		expect(gap.getAttribute('aria-label')).toContain('no data');
		const zero = root.querySelector('[aria-label^="2026-W03"]')!;
		expect(zero.getAttribute('aria-label')).toContain('0%');
	});

	it('tolerates a JSON string for points', async () => {
		const el = await mount({ heading: 'T' }, { points: JSON.stringify(pts) });
		expect(el.shadowRoot!.querySelectorAll('.bar-hit')).toHaveLength(2);
	});

	it('shows an empty state', async () => {
		const el = await mount({ heading: 'T', points: [], emptyText: 'Nothing yet' });
		expect(el.shadowRoot!.textContent).toContain('Nothing yet');
		expect(el.shadowRoot!.querySelector('svg')).toBeNull();
	});

	it('renders a data table with "no data" rows and a text summary', async () => {
		const el = await mount({ heading: 'Trend', points: pts });
		const rows = [...el.shadowRoot!.querySelectorAll('tbody tr')].map((r) => r.textContent);
		expect(rows).toHaveLength(3);
		expect(rows[1]).toContain('no data');
		expect(el.shadowRoot!.querySelector('#summary')!.textContent).toContain(
			'2 of 3 periods have data'
		);
	});

	it('emits a composed, bubbling hl-point-select on click, Enter and Space', async () => {
		const el = await mount({ heading: 'Trend', points: pts });
		const seen: { index: number; value: number | null }[] = [];
		document.body.addEventListener('hl-point-select', (e) => seen.push((e as CustomEvent).detail));
		const bar = el.shadowRoot!.querySelector('.bar-hit')!;
		bar.dispatchEvent(new MouseEvent('click', { bubbles: true }));
		bar.dispatchEvent(new KeyboardEvent('keydown', { key: 'Enter', bubbles: true }));
		bar.dispatchEvent(new KeyboardEvent('keydown', { key: ' ', bubbles: true }));
		bar.dispatchEvent(new KeyboardEvent('keydown', { key: 'a', bubbles: true }));
		expect(seen).toHaveLength(3);
		expect(seen[0]).toMatchObject({ index: 0, value: 80 });
		await el.updateComplete;
		expect(el.shadowRoot!.textContent).toContain('Selected: 2026-W01');
	});

	it('uses a percent axis by default and a count axis for counts', async () => {
		const pct = await mount({ heading: 'P', points: [{ label: 'a', value: 50 }] });
		expect(pct.shadowRoot!.textContent).toContain('100%');
		const cnt = await mount({ heading: 'C', unit: 'count', points: [{ label: 'a', value: 8 }] });
		const txt = cnt.shadowRoot!.querySelector('svg')!.textContent!;
		expect(txt).not.toContain('%');
		expect(txt).toContain('8');
	});

	it('makes bars keyboard-focusable', async () => {
		const el = await mount({ heading: 'T', points: pts });
		expect(el.shadowRoot!.querySelector('.bar-hit')!.getAttribute('tabindex')).toBe('0');
	});
});
