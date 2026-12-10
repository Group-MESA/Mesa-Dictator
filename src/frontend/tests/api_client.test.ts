import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { ApiError, apiFetch, authApi, cardImageUrl, duelsApi, formatFriendlyError, teamApi } from '../src/lib/api/client';
import { authStore } from '../src/lib/stores/auth.svelte';

describe('API client & US-05 401 interception', () => {
	beforeEach(() => {
		window.sessionStorage.clear();
		authStore.clearSession();
		vi.restoreAllMocks();
	});

	afterEach(() => {
		vi.unstubAllGlobals();
	});

	it('builds encoded card image URL targeting the gateway', () => {
		expect(cardImageUrl('card 01')).toBe('https://localhost:8443/api/v1/cards/card%2001/image');
	});

	it('attaches Bearer token on authenticated apiFetch calls', async () => {
		authStore.setSession('my-jwt', 'tamer_01', 3600);
		const fetchMock = vi.fn().mockResolvedValue(
			new Response(JSON.stringify({ count: 0, cards: [] }), {
				status: 200,
				headers: { 'Content-Type': 'application/json' }
			})
		);
		vi.stubGlobal('fetch', fetchMock);

		const data = await apiFetch<{ count: number }>('/collection');
		expect(data.count).toBe(0);

		const [url, init] = fetchMock.mock.calls[0];
		expect(url).toBe('https://localhost:8443/api/v1/collection');
		const headers = new Headers(init.headers);
		expect(headers.get('Authorization')).toBe('Bearer my-jwt');
	});

	it('sends form-urlencoded body on authApi.login without Authorization header', async () => {
		const fetchMock = vi.fn().mockResolvedValue(
			new Response(
				JSON.stringify({ access_token: 'tok', token_type: 'bearer', expires_in: 1800 }),
				{ status: 200, headers: { 'Content-Type': 'application/json' } }
			)
		);
		vi.stubGlobal('fetch', fetchMock);

		const res = await authApi.login('tamer_01', 'SuperSecret123');
		expect(res.access_token).toBe('tok');

		const [, init] = fetchMock.mock.calls[0];
		const headers = new Headers(init.headers);
		expect(headers.get('Content-Type')).toBe('application/x-www-form-urlencoded');
		expect(headers.get('Authorization')).toBeNull();
		expect(init.body).toContain('grant_type=password');
		expect(init.body).toContain('username=tamer_01');
	});

	it('clears session on 401 Unauthorized and throws ApiError with backend code', async () => {
		authStore.setSession('expired-jwt', 'tamer_01', 3600);
		const assignSpy = vi.fn();
		Object.defineProperty(window, 'location', {
			value: { pathname: '/encounters', assign: assignSpy },
			writable: true
		});

		const fetchMock = vi.fn().mockResolvedValue(
			new Response(
				JSON.stringify({
					error: {
						code: 'TOKEN_EXPIRED',
						message: 'JWT token has expired',
						request_id: 'req-1'
					}
				}),
				{ status: 401, headers: { 'Content-Type': 'application/json' } }
			)
		);
		vi.stubGlobal('fetch', fetchMock);

		await expect(duelsApi.encounters()).rejects.toMatchObject({
			name: 'ApiError',
			status: 401,
			code: 'TOKEN_EXPIRED',
			message: 'JWT token has expired'
		} satisfies Partial<ApiError>);

		expect(authStore.isAuthenticated).toBe(false);
		expect(assignSpy).toHaveBeenCalledWith('/login');
	});

	it('forwards team validation and duel action payloads accurately', async () => {
		authStore.setSession('jwt-ok', 'tamer_01', 3600);
		const fetchMock = vi.fn().mockResolvedValue(
			new Response(JSON.stringify({ valid: true, reason: null, code: null }), {
				status: 200,
				headers: { 'Content-Type': 'application/json' }
			})
		);
		vi.stubGlobal('fetch', fetchMock);

		const result = await teamApi.validate(['id1', 'id2', 'id3', 'id4', 'id5']);
		expect(result.valid).toBe(true);
		const [url, init] = fetchMock.mock.calls[0];
		expect(url).toBe('https://localhost:8443/api/v1/team/validate');
		expect(init.method).toBe('POST');
		expect(JSON.parse(init.body)).toEqual({
			card_instance_ids: ['id1', 'id2', 'id3', 'id4', 'id5']
		});
	});

	it('maps backend error codes and network failures to natural-language messages', () => {
		const credErr = new ApiError(401, 'INVALID_CREDENTIALS', 'Bad credentials');
		expect(formatFriendlyError(credErr)).toBe('Incorrect username or password.');
		expect(formatFriendlyError(credErr)).not.toContain('INVALID_CREDENTIALS');

		const netErr = new TypeError('Failed to fetch');
		expect(formatFriendlyError(netErr)).toBe(
			'Unable to reach the game server. Please check your connection and try again.'
		);
	});
});
