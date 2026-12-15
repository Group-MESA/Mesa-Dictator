/**
 * Typed Hypertext Transfer Protocol (HTTP) client for the Monster Tamers Application Programming Interface (API) Gateway (`https://localhost:8443/api/v1`).
 * Automatically attaches Bearer JSON Web Tokens (JWTs), clears local session state on HTTP 401 Unauthorized, and maps API error codes.
 */
import { authStore } from '#lib/stores/auth.svelte';
import type {
	ActionType,
	AvatarUploadResponse,
	CardCatalogItem,
	CatalogListResponse,
	CollectionResponse,
	DuelHistoryDetailResponse,
	DuelHistoryListResponse,
	DuelStateSnapshot,
	EncountersListResponse,
	ErrorResponse,
	Faction,
	InitializeResponse,
	PlayerProfileResponse,
	RegisterRequest,
	RegisterResponse,
	SessionInfoResponse,
	TeamResponse,
	TeamValidationResponse,
	TokenResponse
} from '#lib/types/api';

const DEFAULT_API_BASE = 'https://localhost:8443/api/v1';

/** Return the normalized Gateway base URL (defaults to https://localhost:8443/api/v1). */
export function getApiBaseUrl(): string {
	const configured =
		typeof import.meta !== 'undefined' && import.meta.env?.PUBLIC_API_BASE_URL
			? String(import.meta.env.PUBLIC_API_BASE_URL)
			: DEFAULT_API_BASE;
	return configured.replace(/\/+$/, '');
}

/** Structured error thrown when the Gateway returns a non-2xx Hypertext Transfer Protocol (HTTP) response. */
export class ApiError extends Error {
	status: number;
	code: string;
	details?: Record<string, unknown> | null;
	requestId?: string | null;

	constructor(
		status: number,
		code: string,
		message: string,
		details?: Record<string, unknown> | null,
		requestId?: string | null
	) {
		super(message);
		this.name = 'ApiError';
		this.status = status;
		this.code = code;
		this.details = details;
		this.requestId = requestId;
	}
}

export interface ApiFetchOptions extends RequestInit {
	skipAuthRedirect?: boolean;
	auth?: boolean;
}

function redirectToLogin(): void {
	if (typeof window !== 'undefined' && window.location.pathname !== '/login') {
		window.location.assign('/login');
	}
}

/** Low-level fetch wrapper that injects authentication headers, handles HTTP 401 redirects, and parses JavaScript Object Notation (JSON) or binary blobs. */
export async function apiFetch<T>(path: string, options: ApiFetchOptions = {}): Promise<T> {
	const { skipAuthRedirect = false, auth = true, headers: customHeaders, ...init } = options;

	const headers = new Headers(customHeaders);
	if (auth && authStore.token && !headers.has('Authorization')) {
		headers.set('Authorization', `Bearer ${authStore.token}`);
	}

	const url = `${getApiBaseUrl()}${path.startsWith('/') ? path : `/${path}`}`;
	const response = await fetch(url, {
		...init,
		headers
	});

	if (response.status === 401 && !skipAuthRedirect) {
		authStore.clearSession();
		redirectToLogin();
	}

	const contentType = response.headers.get('content-type') ?? '';
	if (!response.ok) {
		let errorCode = 'HTTP_ERROR';
		let errorMessage = `Request failed with status ${response.status}`;
		let errorDetails: Record<string, unknown> | null = null;
		let requestId: string | null = null;

		if (contentType.includes('application/json')) {
			try {
				const parsed = (await response.json()) as Partial<ErrorResponse>;
				if (parsed?.error) {
					errorCode = parsed.error.code ?? errorCode;
					errorMessage = parsed.error.message ?? errorMessage;
					errorDetails = parsed.error.details ?? null;
					requestId = parsed.error.request_id ?? null;
				}
			} catch {
				// Keep fallback error message if JSON parsing fails.
			}
		}

		throw new ApiError(response.status, errorCode, errorMessage, errorDetails, requestId);
	}

	if (response.status === 204) {
		return undefined as T;
	}

	if (contentType.includes('application/json')) {
		return (await response.json()) as T;
	}

	return (await response.blob()) as unknown as T;
}

/** Translate backend error codes and network failures into player-friendly User Interface (UI) messages. */
export function formatFriendlyError(err: unknown, fallback = 'Something went wrong. Please try again.'): string {
	if (err instanceof ApiError) {
		switch (err.code) {
			case 'INVALID_CREDENTIALS':
				return 'Incorrect username or password.';
			case 'USERNAME_TAKEN':
			case 'USER_ALREADY_EXISTS':
				return 'This username is already taken. Please choose another one.';
			case 'ALREADY_INITIALIZED':
				return 'Your faction has already been chosen.';
			case 'CARD_NOT_OWNED':
				return 'You can only select cards from your own collection.';
			case 'ACTIVE_DUEL_EXISTS':
				return 'You already have an active battle in progress. Finish it before starting a new one.';
			case 'STAGE_LOCKED':
				return 'Complete the previous stage first to unlock this battle.';
			case 'DUEL_ALREADY_FINISHED':
				return 'This battle has already ended.';
			case 'RATE_LIMIT_EXCEEDED':
				return 'Too many attempts. Please wait a moment and try again.';
			case 'PAYLOAD_TOO_LARGE':
				return 'The selected image is too large. Please choose a file under 2 MB.';
			case 'INVALID_IMAGE':
				return 'Unsupported image format. Please upload a PNG or JPEG file.';
			case 'VALIDATION_ERROR':
				return 'Please check the entered information and try again.';
			default:
				if (err.status === 401) return 'Your session has expired. Please sign in again.';
				if (err.status === 403) return 'You do not have permission to perform this action.';
				if (err.status === 404) return 'The requested item could not be found.';
				if (err.status >= 500) return 'The game server is temporarily unavailable. Please try again shortly.';
				return err.message || fallback;
		}
	}
	return 'Unable to reach the game server. Please check your connection and try again.';
}

/** Build the public Gateway URL for a card's artwork image. */
export function cardImageUrl(cardId: string): string {
	return `${getApiBaseUrl()}/cards/${encodeURIComponent(cardId)}/image`;
}

export const authApi = {
	register(payload: RegisterRequest): Promise<RegisterResponse> {
		return apiFetch<RegisterResponse>('/auth/register', {
			method: 'POST',
			auth: false,
			skipAuthRedirect: true,
			headers: { 'Content-Type': 'application/json' },
			body: JSON.stringify(payload)
		});
	},
	login(username: string, password: string): Promise<TokenResponse> {
		const body = new URLSearchParams({
			grant_type: 'password',
			username,
			password
		});
		return apiFetch<TokenResponse>('/auth/token', {
			method: 'POST',
			auth: false,
			skipAuthRedirect: true,
			headers: { 'Content-Type': 'application/x-www-form-urlencoded' },
			body: body.toString()
		});
	},
	logout(): Promise<{ message: string }> {
		return apiFetch<{ message: string }>('/auth/logout', {
			method: 'POST',
			skipAuthRedirect: true
		});
	},
	session(): Promise<SessionInfoResponse> {
		return apiFetch<SessionInfoResponse>('/auth/session');
	}
};

export const playerApi = {
	initialize(faction: Faction): Promise<InitializeResponse> {
		return apiFetch<InitializeResponse>('/player/initialize', {
			method: 'POST',
			headers: { 'Content-Type': 'application/json' },
			body: JSON.stringify({ faction })
		});
	},
	profile(): Promise<PlayerProfileResponse> {
		return apiFetch<PlayerProfileResponse>('/player/profile');
	},
	uploadAvatar(file: File): Promise<AvatarUploadResponse> {
		const formData = new FormData();
		formData.append('file', file);
		return apiFetch<AvatarUploadResponse>('/player/avatar', {
			method: 'PUT',
			body: formData
		});
	},
	downloadAvatar(): Promise<Blob> {
		return apiFetch<Blob>('/player/avatar');
	}
};

export const cardsApi = {
	list(filters?: { level?: number; faction?: Faction }): Promise<CatalogListResponse> {
		const params = new URLSearchParams();
		if (filters?.level) params.set('level', String(filters.level));
		if (filters?.faction) params.set('faction', filters.faction);
		const query = params.toString();
		return apiFetch<CatalogListResponse>(`/cards${query ? `?${query}` : ''}`, { auth: false });
	},
	get(cardId: string): Promise<CardCatalogItem> {
		return apiFetch<CardCatalogItem>(`/cards/${encodeURIComponent(cardId)}`, { auth: false });
	},
	collection(): Promise<CollectionResponse> {
		return apiFetch<CollectionResponse>('/collection');
	}
};

export const teamApi = {
	get(): Promise<TeamResponse> {
		return apiFetch<TeamResponse>('/team');
	},
	save(cardInstanceIds: string[]): Promise<TeamResponse> {
		return apiFetch<TeamResponse>('/team', {
			method: 'PUT',
			headers: { 'Content-Type': 'application/json' },
			body: JSON.stringify({ card_instance_ids: cardInstanceIds })
		});
	},
	swap(removeInstanceId: string, addInstanceId: string): Promise<TeamResponse> {
		return apiFetch<TeamResponse>('/team/swap', {
			method: 'PATCH',
			headers: { 'Content-Type': 'application/json' },
			body: JSON.stringify({
				remove_instance_id: removeInstanceId,
				add_instance_id: addInstanceId
			})
		});
	},
	validate(cardInstanceIds: string[]): Promise<TeamValidationResponse> {
		return apiFetch<TeamValidationResponse>('/team/validate', {
			method: 'POST',
			headers: { 'Content-Type': 'application/json' },
			body: JSON.stringify({ card_instance_ids: cardInstanceIds })
		});
	}
};

export const duelsApi = {
	encounters(): Promise<EncountersListResponse> {
		return apiFetch<EncountersListResponse>('/encounters');
	},
	active(): Promise<DuelStateSnapshot> {
		return apiFetch<DuelStateSnapshot>('/duels/active');
	},
	start(
		encounterId: string,
		activeInstanceIds: string[],
		reserveInstanceIds: string[]
	): Promise<DuelStateSnapshot> {
		return apiFetch<DuelStateSnapshot>('/duels', {
			method: 'POST',
			headers: { 'Content-Type': 'application/json' },
			body: JSON.stringify({
				encounter_id: encounterId,
				active_instance_ids: activeInstanceIds,
				reserve_instance_ids: reserveInstanceIds
			})
		});
	},
	get(duelId: string): Promise<DuelStateSnapshot> {
		return apiFetch<DuelStateSnapshot>(`/duels/${encodeURIComponent(duelId)}`);
	},
	action(
		duelId: string,
		payload: {
			action: ActionType;
			attacker_instance_id?: string | null;
			target_slot?: number | null;
			out_instance_id?: string | null;
			in_instance_id?: string | null;
		}
	): Promise<DuelStateSnapshot> {
		return apiFetch<DuelStateSnapshot>(`/duels/${encodeURIComponent(duelId)}/action`, {
			method: 'POST',
			headers: { 'Content-Type': 'application/json' },
			body: JSON.stringify(payload)
		});
	},
	history(): Promise<DuelHistoryListResponse> {
		return apiFetch<DuelHistoryListResponse>('/duels/history');
	},
	historyDetail(duelId: string): Promise<DuelHistoryDetailResponse> {
		return apiFetch<DuelHistoryDetailResponse>(`/duels/history/${encodeURIComponent(duelId)}`);
	}
};
