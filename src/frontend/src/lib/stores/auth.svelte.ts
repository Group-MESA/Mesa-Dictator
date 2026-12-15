/**
 * Reactive Svelte 5 authentication store backed by browser `sessionStorage`.
 * Holds the active RSA Signature with SHA-256 (RS256) Bearer JSON Web Token (JWT), username, and expiration timestamp for the current browser tab.
 */
const TOKEN_KEY = 'mesa_access_token';
const USERNAME_KEY = 'mesa_username';
const EXPIRES_KEY = 'mesa_expires_at';

function canUseStorage(): boolean {
	return typeof window !== 'undefined' && typeof window.sessionStorage !== 'undefined';
}

class AuthStore {
	token = $state<string | null>(null);
	username = $state<string | null>(null);
	expiresAt = $state<number | null>(null);

	isAuthenticated = $derived(Boolean(this.token));

	constructor() {
		this.hydrate();
	}

	/** Restore saved session fields from sessionStorage on page load. */
	hydrate(): void {
		if (!canUseStorage()) return;
		const savedToken = window.sessionStorage.getItem(TOKEN_KEY);
		const savedUser = window.sessionStorage.getItem(USERNAME_KEY);
		const savedExpires = window.sessionStorage.getItem(EXPIRES_KEY);
		this.token = savedToken;
		this.username = savedUser;
		this.expiresAt = savedExpires ? Number(savedExpires) : null;
	}

	/** Save a newly issued JSON Web Token (JWT) and compute its client-side expiration timestamp. */
	setSession(token: string, username: string, expiresInSeconds: number): void {
		const expiresAt = Date.now() + expiresInSeconds * 1000;
		this.token = token;
		this.username = username;
		this.expiresAt = expiresAt;
		if (canUseStorage()) {
			window.sessionStorage.setItem(TOKEN_KEY, token);
			window.sessionStorage.setItem(USERNAME_KEY, username);
			window.sessionStorage.setItem(EXPIRES_KEY, String(expiresAt));
		}
	}

	/** Remove all session state from memory and sessionStorage (on logout or HTTP 401 Unauthorized). */
	clearSession(): void {
		this.token = null;
		this.username = null;
		this.expiresAt = null;
		if (canUseStorage()) {
			window.sessionStorage.removeItem(TOKEN_KEY);
			window.sessionStorage.removeItem(USERNAME_KEY);
			window.sessionStorage.removeItem(EXPIRES_KEY);
		}
	}
}

export const authStore = new AuthStore();
