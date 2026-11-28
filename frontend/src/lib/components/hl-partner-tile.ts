import { LitElement, css, html, nothing } from 'lit';
import { baseStyles, define, num } from './lit-base';

export type PartnerConnectionState = 'ACTIVE' | 'REVOKED' | 'NONE';

export interface PartnerToggleDetail {
	expanded: boolean;
	partner: string;
	status: PartnerConnectionState;
}

/**
 * `<hl-partner-tile>` - a wearable/partner integration and the viewer's connection to it.
 *
 * Properties (attributes in brackets):
 *  - `partnerName` [partner-name], `description`
 *  - `status`      ACTIVE (connected) | REVOKED (disconnected) | NONE (never connected)
 *  - `habitName`   [habit-name]  the habit events complete, or "" when none is associated yet
 *  - `connectedAt` [connected-at] ISO instant the connection was created (display text)
 *  - `lastEventStatus` [last-event-status]  RECEIVED | PROCESSED | REJECTED | RETRY | DEAD | ""
 *  - `eventCount`  [event-count]  number of recent events known for this connection
 *  - `pendingEvents` [pending-events]  events still being processed (RECEIVED / RETRY)
 *
 * Slots: `actions` (real server-handled connect / associate / disconnect forms), `details`.
 * Events: `hl-partner-toggle` (CustomEvent<PartnerToggleDetail>, bubbles + composed).
 */
export class HlPartnerTile extends LitElement {
	static properties = {
		partnerName: { type: String, attribute: 'partner-name' },
		description: { type: String },
		status: { type: String, reflect: true },
		habitName: { type: String, attribute: 'habit-name' },
		connectedAt: { type: String, attribute: 'connected-at' },
		lastEventStatus: { type: String, attribute: 'last-event-status' },
		eventCount: { attribute: 'event-count' },
		pendingEvents: { attribute: 'pending-events' },
		expanded: { state: true }
	};

	declare partnerName: string;
	declare description: string;
	declare status: PartnerConnectionState;
	declare habitName: string;
	declare connectedAt: string;
	declare lastEventStatus: string;
	declare eventCount: number | string;
	declare pendingEvents: number | string;
	declare expanded: boolean;

	constructor() {
		super();
		this.partnerName = '';
		this.description = '';
		this.status = 'NONE';
		this.habitName = '';
		this.connectedAt = '';
		this.lastEventStatus = '';
		this.eventCount = 0;
		this.pendingEvents = 0;
		this.expanded = false;
	}

	static styles = [
		baseStyles,
		css`
			.logo {
				width: 2.4rem;
				height: 2.4rem;
				border-radius: 10px;
				display: grid;
				place-items: center;
				background: var(--hl-brand-soft, #d9f0ec);
				color: var(--hl-brand-strong, #0b5a54);
				font-size: 1.2rem;
			}
			.state-line {
				display: flex;
				gap: 0.5rem;
				align-items: center;
				flex-wrap: wrap;
			}
		`
	];

	private statusView(): { label: string; cls: string; icon: string } {
		switch (this.status) {
			case 'ACTIVE':
				return { label: 'Connected', cls: 'ok', icon: '●' };
			case 'REVOKED':
				return { label: 'Disconnected', cls: 'danger', icon: '○' };
			default:
				return { label: 'Not connected', cls: '', icon: '○' };
		}
	}

	private eventView(): { label: string; cls: string } | null {
		switch (this.lastEventStatus) {
			case 'PROCESSED':
				return { label: 'Last event processed', cls: 'ok' };
			case 'RECEIVED':
			case 'RETRY':
				return { label: 'Event processing…', cls: 'info' };
			case 'REJECTED':
				return { label: 'Last event rejected', cls: 'warn' };
			case 'DEAD':
				return { label: 'Last event failed', cls: 'danger' };
			default:
				return null;
		}
	}

	private toggle(): void {
		this.expanded = !this.expanded;
		this.dispatchEvent(
			new CustomEvent<PartnerToggleDetail>('hl-partner-toggle', {
				detail: { expanded: this.expanded, partner: this.partnerName, status: this.status },
				bubbles: true,
				composed: true
			})
		);
	}

	render() {
		const s = this.statusView();
		const ev = this.eventView();
		const pending = num(this.pendingEvents) ?? 0;
		const count = num(this.eventCount) ?? 0;
		return html`
			<article class="card" aria-labelledby="title">
				<div class="row">
					<span class="logo" aria-hidden="true">⌚</span>
					<div>
						<h3 id="title">${this.partnerName}</h3>
						<div class="muted">${this.description}</div>
					</div>
				</div>
				<div class="state-line">
					<span class="chip ${s.cls}"><span aria-hidden="true">${s.icon}</span> ${s.label}</span>
					${ev ? html`<span class="chip ${ev.cls}" role="status">${ev.label}</span>` : nothing}
					${
						pending > 0
							? html`<span class="chip info" role="status">${pending} pending</span>`
							: nothing
					}
				</div>
				${
					this.status === 'ACTIVE'
						? html`<dl>
								<dt>Habit</dt>
								<dd>
									${
										this.habitName
											? this.habitName
											: html`<em>None yet - events are accepted but complete nothing</em>`
									}
								</dd>
								<dt>Events</dt>
								<dd>${count}</dd>
								${
									this.connectedAt
										? html`<dt>Connected</dt>
												<dd>${this.connectedAt}</dd>`
										: nothing
								}
							</dl>`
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
					${this.expanded ? 'Hide details' : 'How it works'}
				</button>
				<div id="details" ?hidden=${!this.expanded}><slot name="details"></slot></div>
			</article>
		`;
	}
}

define('hl-partner-tile', HlPartnerTile);
