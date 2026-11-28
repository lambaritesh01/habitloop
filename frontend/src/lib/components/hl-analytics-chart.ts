import { LitElement, css, html, nothing, svg } from 'lit';
import { baseStyles, define, num, parseJson } from './lit-base';

export interface ChartPoint {
	/** Axis label, e.g. "2026-W47". */
	label: string;
	/** Display value (percent 0..100, or a count). `null` = no data: drawn as a GAP, never as zero. */
	value: number | null;
	/** Optional extra text for the accessible table, e.g. "3 of 4 days". */
	note?: string;
}

export interface PointSelectDetail {
	index: number;
	label: string;
	value: number | null;
}

/**
 * `<hl-analytics-chart>` - accessible bar chart with explicit gaps for missing observations.
 *
 * Properties (attributes in brackets):
 *  - `heading`  chart title
 *  - `points`   ChartPoint[] (array property, or JSON string attribute)
 *  - `unit`     `percent` (default; values 0..100) | `count`
 *  - `max`      upper axis bound; defaults to 100 for percent, or the largest value for counts
 *  - `summary`  optional text alternative; a sensible one is generated from the data otherwise
 *  - `emptyText` [empty-text] shown when there are no points
 *
 * Accessibility: the figure carries a text summary, each bar is keyboard-focusable with its own
 * label, and a collapsible data table repeats every value (null rows read "no data").
 * Events: `hl-point-select` (CustomEvent<PointSelectDetail>, bubbles + composed) on click / Enter / Space.
 */
export class HlAnalyticsChart extends LitElement {
	static properties = {
		heading: { type: String },
		points: {},
		unit: { type: String },
		max: {},
		summary: { type: String },
		emptyText: { type: String, attribute: 'empty-text' },
		selected: { state: true }
	};

	declare heading: string;
	declare points: ChartPoint[] | string;
	declare unit: 'percent' | 'count';
	declare max: number | string | null;
	declare summary: string;
	declare emptyText: string;
	declare selected: number;

	constructor() {
		super();
		this.heading = '';
		this.points = [];
		this.unit = 'percent';
		this.max = null;
		this.summary = '';
		this.emptyText = 'No data to show yet.';
		this.selected = -1;
	}

	static styles = [
		baseStyles,
		css`
			figure {
				margin: 0;
				display: grid;
				gap: 0.5rem;
			}
			figcaption {
				font-weight: 700;
			}
			svg {
				width: 100%;
				height: auto;
				max-height: 16rem;
				overflow: visible;
			}
			.bar-rect {
				fill: var(--hl-brand, #0f766e);
			}
			.bar-hit:focus-visible .bar-rect,
			.bar-hit:hover .bar-rect {
				fill: var(--hl-brand-strong, #0b5a54);
			}
			.bar-hit {
				cursor: pointer;
				outline: none;
			}
			.bar-hit:focus-visible .focus-ring {
				stroke: var(--hl-accent, #f59e0b);
				stroke-width: 3;
			}
			.focus-ring {
				fill: none;
				stroke: transparent;
			}
			.gap {
				fill: none;
				stroke: var(--hl-muted, #4a6561);
				stroke-dasharray: 3 3;
			}
			.axis {
				stroke: var(--hl-border, #d3e2df);
			}
			text {
				fill: var(--hl-muted, #4a6561);
				font-size: 10px;
				font-family: inherit;
			}
			.val {
				fill: var(--hl-text, #12302d);
				font-weight: 600;
			}
			details {
				font-size: 0.9rem;
			}
			summary {
				cursor: pointer;
				color: var(--hl-brand, #0f766e);
			}
			table {
				border-collapse: collapse;
				width: 100%;
				margin-top: 0.4rem;
			}
			th,
			td {
				text-align: left;
				padding: 0.25rem 0.5rem;
				border-bottom: 1px solid var(--hl-border, #d3e2df);
			}
		`
	];

	private get data(): ChartPoint[] {
		const raw = parseJson<ChartPoint[]>(this.points, []);
		return Array.isArray(raw)
			? raw.map((p) => ({ label: String(p.label), value: num(p.value), note: p.note }))
			: [];
	}

	private fmt(v: number | null): string {
		if (v === null) return 'no data';
		return this.unit === 'percent' ? `${Math.round(v)}%` : String(v);
	}

	private get axisMax(): number {
		const given = num(this.max);
		if (given !== null && given > 0) return given;
		if (this.unit === 'percent') return 100;
		const m = Math.max(1, ...this.data.map((p) => p.value ?? 0));
		return m;
	}

	private get textSummary(): string {
		if (this.summary) return this.summary;
		const d = this.data;
		const known = d.filter((p) => p.value !== null);
		if (d.length === 0) return this.emptyText;
		if (known.length === 0) return `${this.heading}: no data in any of the ${d.length} periods.`;
		const last = known[known.length - 1];
		const gaps = d.length - known.length;
		return `${this.heading}: ${known.length} of ${d.length} periods have data${
			gaps ? ` (${gaps} with no observations, shown as gaps)` : ''
		}. Latest: ${last.label} at ${this.fmt(last.value)}.`;
	}

	private select(i: number): void {
		const p = this.data[i];
		this.selected = i;
		this.dispatchEvent(
			new CustomEvent<PointSelectDetail>('hl-point-select', {
				detail: { index: i, label: p.label, value: p.value },
				bubbles: true,
				composed: true
			})
		);
	}

	private onKey(e: KeyboardEvent, i: number): void {
		if (e.key === 'Enter' || e.key === ' ') {
			e.preventDefault();
			this.select(i);
		}
	}

	render() {
		const d = this.data;
		if (d.length === 0) {
			return html`<div class="card"><p class="muted">${this.emptyText}</p></div>`;
		}
		const W = 320;
		const H = 150;
		const padL = 28;
		const padB = 22;
		const padT = 14;
		const plotH = H - padB - padT;
		const slot = (W - padL) / d.length;
		const bw = Math.min(28, slot * 0.62);
		const max = this.axisMax;
		const y = (v: number) => padT + plotH - (Math.min(v, max) / max) * plotH;
		const ticks = this.unit === 'percent' ? [0, 50, 100] : [0, Math.round(max / 2), max];
		return html`
			<div class="card">
				<figure>
					<figcaption>${this.heading}</figcaption>
					<svg
						viewBox="0 0 ${W} ${H}"
						role="group"
						aria-label=${this.heading}
						aria-describedby="summary"
					>
						${ticks.map(
							(t) => svg`
								<line class="axis" x1=${padL} x2=${W} y1=${y(t)} y2=${y(t)}></line>
								<text x=${padL - 4} y=${y(t) + 3} text-anchor="end">${t}${
									this.unit === 'percent' ? '%' : ''
								}</text>`
						)}
						${d.map((p, i) => {
							const cx = padL + slot * i + slot / 2;
							const x = cx - bw / 2;
							const label = `${p.label}: ${this.fmt(p.value)}${p.note ? `, ${p.note}` : ''}`;
							if (p.value === null) {
								return svg`<g role="img" aria-label=${label} tabindex="-1">
									<rect class="gap" x=${x} y=${padT + plotH - 14} width=${bw} height="14" rx="2"></rect>
									<text x=${cx} y=${padT + plotH - 4} text-anchor="middle" aria-hidden="true">–</text>
									<text x=${cx} y=${H - 6} text-anchor="middle" aria-hidden="true">${p.label.slice(-3)}</text>
								</g>`;
							}
							const top = y(p.value);
							const h = Math.max(1, padT + plotH - top);
							return svg`<g
								class="bar-hit"
								role="button"
								tabindex="0"
								aria-label=${label}
								aria-pressed=${this.selected === i ? 'true' : 'false'}
								@click=${() => this.select(i)}
								@keydown=${(e: KeyboardEvent) => this.onKey(e, i)}
							>
								<rect class="bar-rect" x=${x} y=${top} width=${bw} height=${h} rx="3"></rect>
								<rect class="focus-ring" x=${x - 2} y=${top - 2} width=${bw + 4} height=${h + 4} rx="4"></rect>
							</g>
							<!-- The printed value and axis label are decorative duplicates of the bar's accessible name; they sit
							     outside the button so the control has no visible text that could disagree with its name. -->
							<text x=${cx} y=${H - 6} text-anchor="middle" aria-hidden="true">${p.label.slice(-3)}</text>
							<text class="val" x=${cx} y=${top - 3} text-anchor="middle" aria-hidden="true">${Math.round(p.value)}</text>`;
						})}
					</svg>
					<p id="summary" class="muted">${this.textSummary}</p>
					${
						this.selected >= 0
							? html`<p class="muted" role="status">
									Selected: ${d[this.selected].label} - ${this.fmt(d[this.selected].value)}
								</p>`
							: nothing
					}
					<details>
						<summary>View data as a table</summary>
						<table>
							<thead>
								<tr>
									<th scope="col">Period</th>
									<th scope="col">${this.unit === 'percent' ? 'Rate' : 'Count'}</th>
									<th scope="col">Note</th>
								</tr>
							</thead>
							<tbody>
								${d.map(
									(p) =>
										html`<tr>
											<th scope="row">${p.label}</th>
											<td>${this.fmt(p.value)}</td>
											<td>${p.note ?? ''}</td>
										</tr>`
								)}
							</tbody>
						</table>
					</details>
				</figure>
			</div>
		`;
	}
}

define('hl-analytics-chart', HlAnalyticsChart);
