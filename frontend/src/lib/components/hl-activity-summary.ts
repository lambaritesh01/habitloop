import { LitElement, css, html, nothing } from 'lit';
import { baseStyles, bool, define, num } from './lit-base';

export type OccurrenceState = 'OPEN' | 'DONE' | 'MISSED';

export interface ActivityToggleDetail {
	expanded: boolean;
	name: string;
	status: OccurrenceState;
}

/**
 * `<hl-activity-summary>` - one habit occurrence for a day.
 *
 * Properties (attributes in brackets):
 *  - `name`        habit name
 *  - `status`      OPEN | DONE | MISSED (an OCCURRENCE state; challenge participation uses COMPLETED)
 *  - `progress`    quantity recorded so far, `target` the habit target, `unit` its unit
 *  - `windowStart` [window-start] / `windowEnd` [window-end]  local "HH:MM" window
 *  - `localDate`   [local-date]  the occurrence's local calendar date
 *  - `correctable` a MISSED day that a late log (within 24 h) can still reopen
 *  - `streak`      current streak in days, when known (omit when unknown)
 *
 * Slots: `actions` (the real server-handled log / mark-missed forms), `details` (extra content
 * revealed by the Details toggle).
 * Events: `hl-activity-toggle` (CustomEvent<ActivityToggleDetail>, bubbles + composed) when the
 * Details region opens or closes.
 */
export class HlActivitySummary extends LitElement {
	static properties = {
		name: { type: String },
		status: { type: String, reflect: true },
		progress: {},
		target: {},
		unit: { type: String },
		windowStart: { type: String, attribute: 'window-start' },
		windowEnd: { type: String, attribute: 'window-end' },
		localDate: { type: String, attribute: 'local-date' },
		correctable: {},
		streak: {},
		expanded: { state: true }
	};

	declare name: string;
	declare status: OccurrenceState;
	declare progress: number | string | null;
	declare target: number | string | null;
	declare unit: string;
	declare windowStart: string;
	declare windowEnd: string;
	declare localDate: string;
	declare correctable: boolean | string;
	declare streak: number | string | null;
	declare expanded: boolean;

	constructor() {
		super();
		this.name = '';
		this.status = 'OPEN';
		this.progress = 0;
		this.target = 1;
		this.unit = '';
		this.windowStart = '';
		this.windowEnd = '';
		this.localDate = '';
		this.correctable = false;
		this.streak = null;
		this.expanded = false;
	}

	static styles = [
		baseStyles,
		css`
			.status {
				font-weight: 700;
			}
			.window {
				font-variant-numeric: tabular-nums;
			}
			.details {
				border-top: 1px dashed var(--hl-border, #d3e2df);
				padding-top: 0.6rem;
				display: grid;
				gap: 0.5rem;
			}
		`
	];

	private get pct(): number {
		const p = num(this.progress) ?? 0;
		const t = num(this.target) ?? 0;
		return t > 0 ? Math.max(0, Math.min(100, Math.round((p / t) * 100))) : 0;
	}

	private get statusView(): { label: string; icon: string; cls: string } {
		switch (this.status) {
			case 'DONE':
				return { label: 'Done', icon: '✓', cls: 'ok' };
			case 'MISSED':
				return { label: 'Missed', icon: '✕', cls: 'danger' };
			default:
				return { label: 'Open', icon: '○', cls: 'info' };
		}
	}

	private toggle(): void {
		this.expanded = !this.expanded;
		this.dispatchEvent(
			new CustomEvent<ActivityToggleDetail>('hl-activity-toggle', {
				detail: { expanded: this.expanded, name: this.name, status: this.status },
				bubbles: true,
				composed: true
			})
		);
	}

	render() {
		const v = this.statusView;
		const p = num(this.progress) ?? 0;
		const t = num(this.target) ?? 0;
		const streak = num(this.streak);
		const id = 'title';
		return html`
			<article class="card" aria-labelledby=${id}>
				<div class="row between">
					<h3 id=${id}>${this.name}</h3>
					<span class="chip ${v.cls} status"
						><span aria-hidden="true">${v.icon}</span> ${v.label}</span
					>
				</div>
				<div class="muted window">
					${
						this.windowStart && this.windowEnd
							? html`Window ${this.windowStart}–${this.windowEnd}`
							: nothing
					}${this.localDate ? html` · ${this.localDate}` : nothing}
					${streak !== null && streak > 0 ? html` · <span>${streak}-day streak</span>` : nothing}
				</div>
				<div
					class="bar ${this.status === 'DONE' ? 'done' : ''}"
					role="progressbar"
					aria-label="Progress for ${this.name}"
					aria-valuemin="0"
					aria-valuemax=${t}
					aria-valuenow=${Math.min(p, t)}
					aria-valuetext="${p} of ${t} ${this.unit}"
				>
					<span style="width:${this.pct}%"></span>
				</div>
				<div class="muted">${p} of ${t} ${this.unit}</div>
				${
					this.status === 'MISSED' && bool(this.correctable)
						? html`<div class="chip warn" role="note">
								Logged late? You can still correct this day.
							</div>`
						: nothing
				}
				<slot name="actions"></slot>
				<button
					class="link"
					type="button"
					aria-expanded=${this.expanded ? 'true' : 'false'}
					aria-controls="details"
					@click=${() => this.toggle()}
				>
					${this.expanded ? 'Hide details' : 'Details'}
				</button>
				<div id="details" class="details" ?hidden=${!this.expanded}>
					<slot name="details"></slot>
				</div>
			</article>
		`;
	}
}

define('hl-activity-summary', HlActivitySummary);
