/** Rune-based UI state example (Svelte 5 `$state` / `$derived` in a class). */
export type Theme = 'system' | 'light' | 'dark';

const ORDER: Theme[] = ['system', 'light', 'dark'];

export class UiState {
	theme = $state<Theme>('system');
	menuOpen = $state(false);
	themeLabel = $derived(`Theme: ${this.theme}`);

	cycleTheme(): void {
		this.theme = ORDER[(ORDER.indexOf(this.theme) + 1) % ORDER.length];
	}

	toggleMenu(): void {
		this.menuOpen = !this.menuOpen;
	}
}

export const ui = new UiState();
