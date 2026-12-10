import { beforeEach, describe, expect, it } from 'vitest';
import { authStore } from '../src/lib/stores/auth.svelte';

describe('authStore', () => {
	beforeEach(() => {
		window.sessionStorage.clear();
		authStore.clearSession();
	});

	it('starts unauthenticated when sessionStorage is empty', () => {
		expect(authStore.token).toBeNull();
		expect(authStore.username).toBeNull();
		expect(authStore.isAuthenticated).toBe(false);
	});

	it('persists token and username in sessionStorage on setSession', () => {
		authStore.setSession('jwt-token-123', 'ash_ketchum', 3600);

		expect(authStore.token).toBe('jwt-token-123');
		expect(authStore.username).toBe('ash_ketchum');
		expect(authStore.isAuthenticated).toBe(true);
		expect(window.sessionStorage.getItem('mesa_access_token')).toBe('jwt-token-123');
		expect(window.sessionStorage.getItem('mesa_username')).toBe('ash_ketchum');
	});

	it('hydrates from sessionStorage and clears cleanly', () => {
		window.sessionStorage.setItem('mesa_access_token', 'saved-jwt');
		window.sessionStorage.setItem('mesa_username', 'misty');
		window.sessionStorage.setItem('mesa_expires_at', '9999999999999');

		authStore.hydrate();
		expect(authStore.token).toBe('saved-jwt');
		expect(authStore.username).toBe('misty');
		expect(authStore.isAuthenticated).toBe(true);

		authStore.clearSession();
		expect(authStore.token).toBeNull();
		expect(authStore.isAuthenticated).toBe(false);
		expect(window.sessionStorage.getItem('mesa_access_token')).toBeNull();
	});
});
