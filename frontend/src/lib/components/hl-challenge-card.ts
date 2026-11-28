import { LitElement, css, html, nothing } from 'lit';
import { baseStyles, bool, define, num } from './lit-base';

export interface ChallengeOpenDetail {
	id: string;
	name: string;
	href: string;
}

/**
 * `<hl-challenge-card>` - a challenge in the feed or the dashboard.
 *
 * Properties (attributes in brackets):
 *  - `challengeId` [challenge-id], `name`, `description`, `href` (detail page link)
 *  - `visibility`  PUBLIC | PRIVATE
 *  - `phase`       UPCOMING | RUNNING | ENDED | CANCELLED (indicative, from the Challenge Service)
 *  - `startsOn` [starts-on], `endsOn` [ends-on]   ISO dates
 *  - `target`      completed days needed; `participants` participant count
 *  - `myStatus`    [my-status] ACTIVE | COMPLETED | LEFT, or "" when the viewer has not joined.
 *                  COMPLETED is a challenge PARTICIPATION status, never an occurrence state.
 *  - `progress`    the viewer's counted days (only meaningful when `myStatus` is set)
 *  - `invited`     the viewer holds a pending invitation
 *
 * Slots: `actions` (real server-handled forms / links).
 * Events: `hl-challenge-open` (CustomEvent<ChallengeOpenDetail>, bubbles + composed) when the title is
 * activated; the link keeps working as a normal navigation (the event is informational).
 */
export class HlChallengeCard extends LitElement {
	static properties = {
		challengeId: { type: String, attribute: 'challenge-id' },
		name: { type: String },
		description: { type: String },
		href: { type: String },
		visibility: { type: String, reflect: true },
		phase: { type: String, reflect: true },
		startsOn: { type: String, attribute: 'starts-on' },
		endsOn: { type: String, attribute: 'ends-on' },
		target: {},
		participants: {},
		myStatus: { type: String, attribute: 'my-status' },
		progress: {},
		invited: {}
	};

	declare challengeId: string;
	declare name: string;
	declare description: string;
	declare href: string;
	declare visibility: 'PUBLIC' | 'PRIVATE';
	declare phase: 'UPCOMING' | 'RUNNING' | 'ENDED' | 'CANCELLED';
	declare startsOn: string;
	declare endsOn: string;
	declare target: number | string;
	declare participants: number | string;
	declare myStatus: '' | 'ACTIVE' | 'COMPLETED' | 'LEFT';
	declare progress: number | string | null;
	declare invited: boolean | string;

	constructor() {
		super();
		this.challengeId = '';
		this.name = '';
		this.description = '';
		this.href = '';
		this.visibility = 'PUBLIC';
		this.phase = 'UPCOMING';
		this.startsOn = '';
		this.endsOn = '';
		this.target = 0;
		this.participants = 0;
		this.myStatus = '';
		this.progress = null;
		this.invited = false;
	}

	static styles = [
		baseStyles,
		css`
			.desc {
				margin: 0;
				font-size: 0.92rem;
			}
			.dates {
				font-variant-numeric: tabular-nums;
			}
		`
	];

	private phaseView(): { label: string; cls: string } {
		switch (this.phase) {
			case 'RUNNING':
				return { label: 'Running', cls: 'ok' };
			case 'UPCOMING':
				return { label: 'Upcoming', cls: 'info' };
			case 'ENDED':
				return { label: 'Ended', cls: '' };
			default:
				return { label: 'Cancelled', cls: 'danger' };
		}
	}

	private statusView(): { label: string; cls: string } | null {
		switch (this.myStatus) {
			case 'ACTIVE':
				return { label: 'You are taking part', cls: 'brand' };
			case 'COMPLETED':
				return { label: 'Completed ✓', cls: 'ok' };
			case 'LEFT':
				return { label: 'You left', cls: '' };
			default:
				return null;
		}
	}

	private open(): void {
		this.dispatchEvent(
			new CustomEvent<ChallengeOpenDetail>('hl-challenge-open', {
				detail: { id: this.challengeId, name: this.name, href: this.href },
				bubbles: true,
				composed: true
			})
		);
	}

	render() {
		const ph = this.phaseView();
		const mine = this.statusView();
		const target = num(this.target) ?? 0;
		const progress = num(this.progress);
		const pct =
			progress !== null && target > 0 ? Math.min(100, Math.round((progress / target) * 100)) : 0;
		const participants = num(this.participants) ?? 0;
		return html`
			<article class="card" aria-labelledby="title">
				<div class="row between">
					<h3 id="title">
						${
							this.href
								? html`<a href=${this.href} @click=${() => this.open()}>${this.name}</a>`
								: this.name
						}
					</h3>
					<span class="row">
						<span class="chip ${this.visibility === 'PRIVATE' ? 'warn' : ''}"
							>${this.visibility === 'PRIVATE' ? '🔒 Private' : 'Public'}</span
						>
						<span class="chip ${ph.cls}">${ph.label}</span>
					</span>
				</div>
				${this.description ? html`<p class="desc muted">${this.description}</p>` : nothing}
				<div class="muted dates">
					${this.startsOn} → ${this.endsOn} · goal ${target} completed
					${target === 1 ? 'day' : 'days'} · ${participants}
					${participants === 1 ? 'participant' : 'participants'}
				</div>
				${mine ? html`<span class="chip ${mine.cls}">${mine.label}</span>` : nothing}
				${
					bool(this.invited) && !mine
						? html`<span class="chip warn">You have a pending invitation</span>`
						: nothing
				}
				${
					mine && progress !== null
						? html`<div
									class="bar ${this.myStatus === 'COMPLETED' ? 'done' : ''}"
									role="progressbar"
									aria-label="Your progress in ${this.name}"
									aria-valuemin="0"
									aria-valuemax=${target}
									aria-valuenow=${Math.min(progress, target)}
									aria-valuetext="${progress} of ${target} days"
								>
									<span style="width:${pct}%"></span>
								</div>
								<div class="muted">${progress} of ${target} days counted</div>`
						: nothing
				}
				<slot name="actions"></slot>
			</article>
		`;
	}
}

define('hl-challenge-card', HlChallengeCard);
