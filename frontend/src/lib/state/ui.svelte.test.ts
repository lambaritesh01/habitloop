import { describe, expect, it } from 'vitest';
import { UiState } from './ui.svelte';

describe('UiState (Svelte 5 runes)', () => {
	it('cycles the theme and keeps the derived label in sync', () => {
		const ui = new UiState();
		expect(ui.theme).toBe('system');
		expect(ui.themeLabel).toBe('Theme: system');
		ui.cycleTheme();
		expect(ui.theme).toBe('light');
		expect(ui.themeLabel).toBe('Theme: light');
		ui.cycleTheme();
		ui.cycleTheme();
		expect(ui.theme).toBe('system');
	});

	it('toggles the mobile menu', () => {
		const ui = new UiState();
		expect(ui.menuOpen).toBe(false);
		ui.toggleMenu();
		expect(ui.menuOpen).toBe(true);
	});
});
