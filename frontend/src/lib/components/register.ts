/**
 * Registers every HabitLoop Lit custom element. Import this module in the BROWSER only (the
 * application shell does so from `onMount`); each component file also guards `customElements`
 * itself, so importing during SSR is harmless. Until registration, pages show the semantic
 * light-DOM fallback each component is rendered with (also what no-JavaScript visitors see).
 */
import './hl-status-pill';
import './hl-activity-summary';
import './hl-challenge-card';
import './hl-partner-tile';
import './hl-analytics-chart';
