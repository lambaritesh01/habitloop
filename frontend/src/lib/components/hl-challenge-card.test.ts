import { describe, expect, it } from 'vitest';
import './hl-challenge-card';
import type { ChallengeOpenDetail, HlChallengeCard } from './hl-challenge-card';

async function mount(attrs: Record<string, string>, slotted = ''): Promise<HlChallengeCard> {
	const el = document.createElement('hl-challenge-card') as HlChallengeCard;
	for (const [k, v] of Object.entries(attrs)) el.setAttribute(k, v);
	el.innerHTML = slotted;
	document.body.appendChild(el);
	await el.updateComplete;
	return el;
}

const base = {
	'challenge-id': 'c1',
	name: 'Morning run',
	href: '/challenges/c1',
	visibility: 'PUBLIC',
	phase: 'RUNNING',
	'starts-on': '2026-12-01',
	'ends-on': '2026-12-31',
	target: '10',
	participants: '3'
};

describe('<hl-challenge-card>', () => {
	it('is registered and renders title link, phase and goal', async () => {
		expect(customElements.get('hl-challenge-card')).toBeDefined();
		const el = await mount(base);
		const root = el.shadowRoot!;
		expect(root.querySelector('h3 a')!.getAttribute('href')).toBe('/challenges/c1');
		expect(root.textContent).toContain('Running');
		const text = root.textContent!.replace(/\s+/g, ' ');
		expect(text).toContain('goal 10 completed days');
		expect(text).toContain('3 participants');
	});

	it('tolerates string numbers and shows participation progress with aria values', async () => {
		const el = await mount({ ...base, 'my-status': 'ACTIVE', progress: '4' });
		const bar = el.shadowRoot!.querySelector('[role="progressbar"]')!;
		expect(bar.getAttribute('aria-valuenow')).toBe('4');
		expect(bar.getAttribute('aria-valuemax')).toBe('10');
		expect(el.shadowRoot!.textContent).toContain('You are taking part');
	});

	it('shows COMPLETED as a participation status and a private chip', async () => {
		const el = await mount({
			...base,
			visibility: 'PRIVATE',
			'my-status': 'COMPLETED',
			progress: '10'
		});
		expect(el.shadowRoot!.textContent).toContain('Completed');
		expect(el.shadowRoot!.textContent).toContain('Private');
	});

	it('flags a pending invitation only when not yet joined', async () => {
		const el = await mount({ ...base, invited: 'true' });
		expect(el.shadowRoot!.textContent).toContain('pending invitation');
		el.setAttribute('my-status', 'ACTIVE');
		await el.updateComplete;
		expect(el.shadowRoot!.textContent).not.toContain('pending invitation');
	});

	it('dispatches a composed, bubbling hl-challenge-open event from the title link', async () => {
		const el = await mount(base);
		let received: CustomEvent<ChallengeOpenDetail> | null = null;
		document.body.addEventListener('hl-challenge-open', (e) => {
			received = e as CustomEvent<ChallengeOpenDetail>;
		});
		el.shadowRoot!.querySelector<HTMLAnchorElement>('h3 a')!.dispatchEvent(
			new MouseEvent('click', { bubbles: true, cancelable: true })
		);
		expect(received).not.toBeNull();
		expect(received!.detail).toEqual({ id: 'c1', name: 'Morning run', href: '/challenges/c1' });
		expect(received!.bubbles && received!.composed).toBe(true);
	});

	it('exposes an actions slot for real forms', async () => {
		const el = await mount(base, '<span slot="actions">go</span>');
		expect(el.shadowRoot!.querySelector('slot[name="actions"]')).not.toBeNull();
	});
});
