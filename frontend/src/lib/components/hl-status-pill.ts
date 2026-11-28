import { LitElement, css, html } from 'lit';

/**
 * <hl-status-pill label="user" status="ok"> - reusable Lit web component.
 * status: ok | down | unknown. Announces changes politely to assistive technology.
 */
export class HlStatusPill extends LitElement {
	static properties = {
		label: { type: String },
		status: { type: String, reflect: true }
	};

	declare label: string;
	declare status: 'ok' | 'down' | 'unknown';

	constructor() {
		super();
		this.label = '';
		this.status = 'unknown';
	}

	static styles = css`
		:host {
			display: inline-block;
		}
		.pill {
			display: inline-flex;
			align-items: center;
			gap: 0.45rem;
			padding: 0.2rem 0.7rem;
			border-radius: 999px;
			border: 1px solid var(--hl-border, #d3e2df);
			background: var(--hl-surface, #fff);
			color: var(--hl-text, #12302d);
			font: 0.9rem/1.4 var(--hl-font, system-ui, sans-serif);
		}
		.dot {
			width: 0.6rem;
			height: 0.6rem;
			border-radius: 50%;
			background: var(--hl-muted, #4a6561);
		}
		:host([status='ok']) .dot {
			background: var(--hl-ok, #067647);
		}
		:host([status='down']) .dot {
			background: var(--hl-danger, #b42318);
		}
	`;

	render() {
		const text = { ok: 'ready', down: 'not ready', unknown: 'unknown' }[this.status] ?? 'unknown';
		return html`<span class="pill" role="status" part="pill"
			><span class="dot" aria-hidden="true"></span>${this.label}: ${text}</span
		>`;
	}
}

if (typeof customElements !== 'undefined' && !customElements.get('hl-status-pill')) {
	customElements.define('hl-status-pill', HlStatusPill);
}
