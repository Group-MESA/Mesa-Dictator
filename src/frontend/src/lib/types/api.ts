/**
 * TypeScript domain and Application Programming Interface (API) Data Transfer Object (DTO) interfaces
 * matching the Gateway OpenAPI 3.1 contract (Finite State Machine states, cards, teams, and duels).
 */
export type Faction = 'DX' | 'SX';
export type FsmState = 'Setup' | 'PlayerTurn' | 'WaitReplacement' | 'GameOver';
export type ActionType = 'ATTACK' | 'SWAP_CARD' | 'CHOOSE_CARD' | 'ESCAPE';
export type DuelOutcome = 'win' | 'loss' | 'escaped';
export type Difficulty = 'easy' | 'medium' | 'hard' | 'boss';

export interface ErrorDetail {
	code: string;
	message: string;
	details?: Record<string, unknown> | null;
	request_id?: string | null;
}

export interface ErrorResponse {
	error: ErrorDetail;
}

export interface RegisterRequest {
	username: string;
	password: string;
	email?: string | null;
}

export interface RegisterResponse {
	user_id: string;
	username: string;
	created_at: string;
}

export interface TokenResponse {
	access_token: string;
	token_type: 'bearer';
	expires_in: number;
}

export interface SessionInfoResponse {
	user_id: string;
	username: string;
	jti: string;
	expires_at: string;
}

export interface PassiveSkill {
	code: string;
	name: string;
	effect_type: string;
	value: number;
	description: string;
}

export interface CardCatalogItem {
	card_id: string;
	name: string;
	country: string;
	faction: Faction;
	level: number;
	attack: number;
	defense: number;
	hp: number;
	charisma_pct: number;
	image_file: string;
	image_url: string;
	is_boss: boolean;
	obtainable: boolean;
	passive_skill: PassiveSkill | null;
}

export interface CatalogListResponse {
	version: string;
	count: number;
	cards: CardCatalogItem[];
}

export interface OwnedCardItem {
	instance_id: string;
	card_id: string;
	obtained_via: string;
	obtained_at: string;
	name: string;
	country: string;
	faction: Faction;
	level: number;
	attack: number;
	defense: number;
	hp: number;
	charisma_pct: number;
	image_url: string;
	is_boss: boolean;
	obtainable: boolean;
	passive_skill: PassiveSkill | null;
}

export interface PlayerStats {
	total_encounters: number;
	wins: number;
	losses: number;
	escapes: number;
}

export interface InitializeResponse {
	user_id: string;
	username: string | null;
	faction: Faction;
	initialized_at: string;
	starter_cards: OwnedCardItem[];
}

export interface PlayerProfileResponse {
	user_id: string;
	username: string | null;
	initialized: boolean;
	faction: Faction | null;
	has_avatar: boolean;
	avatar_url: string | null;
	stats: PlayerStats;
	collection_count: number;
	team_size: number;
	team_valid: boolean;
	card_history: OwnedCardItem[];
	created_at: string | null;
	updated_at: string | null;
}

export interface AvatarUploadResponse {
	avatar_url: string;
	content_type: 'image/png' | 'image/jpeg';
	size_bytes: number;
	updated_at: string;
}

export interface CollectionResponse {
	count: number;
	cards: OwnedCardItem[];
}

export interface TeamResponse {
	valid: boolean;
	reason: string | null;
	size: number;
	card_instance_ids: string[];
	cards: OwnedCardItem[];
	updated_at: string | null;
}

export interface TeamValidationResponse {
	valid: boolean;
	reason: string | null;
	code: string | null;
}

export interface EnemyCardPreview {
	card_id: string;
	name: string;
	faction: Faction;
	level: number;
	attack: number;
	defense: number;
	hp: number;
	charisma_pct: number;
	is_boss: boolean;
	image_url: string;
	passive_skill: PassiveSkill | Record<string, unknown> | null;
}

export interface EncounterSummary {
	encounter_id: string;
	stage_number: number;
	name: string;
	difficulty: Difficulty;
	is_boss: boolean;
	unlocked: boolean;
	completed: boolean;
	repeatable: boolean;
	escape_probability: number;
	reward_drop_rates: Record<string, number>;
	enemy_team: EnemyCardPreview[];
}

export interface EncountersListResponse {
	highest_unlocked_stage: number;
	encounters: EncounterSummary[];
}

export interface CardBattleState {
	slot: number;
	instance_id: string;
	card_id: string;
	name: string;
	faction: Faction;
	level: number;
	hp: number;
	max_hp: number;
	alive: boolean;
	base_attack: number;
	base_defense: number;
	effective_attack: number;
	effective_defense: number;
	charisma_pct: number;
	image_url: string;
	passive_skill: PassiveSkill | Record<string, unknown> | null;
}

export interface DuelStateSnapshot {
	duel_id: string;
	encounter_id: string;
	stage_number: number;
	is_boss: boolean;
	fsm_state: FsmState;
	turn: number;
	pending_replacements: number;
	available_actions: ActionType[];
	player_faction_bonus_active: boolean;
	enemy_faction_bonus_active: boolean;
	player_active: CardBattleState[];
	player_reserve: CardBattleState[];
	enemy_active: CardBattleState[];
	enemy_reserve: CardBattleState[];
	combat_log: Record<string, unknown>[];
	outcome: DuelOutcome | null;
	reward_card: Record<string, unknown> | null;
	unlocked_stage: number | null;
	updated_at: string;
}

export interface DuelHistoryItem {
	duel_id: string;
	encounter_id: string;
	stage_number: number;
	encounter_name: string;
	difficulty: Difficulty;
	is_boss: boolean;
	outcome: DuelOutcome;
	turns: number;
	total_damage_dealt: number;
	total_damage_taken: number;
	reward_card: Record<string, unknown> | null;
	unlocked_stage: number | null;
	started_at: string;
	finished_at: string;
}

export interface DuelHistoryListResponse {
	count: number;
	history: DuelHistoryItem[];
}

export interface DuelHistoryDetailResponse extends DuelHistoryItem {
	player_active: CardBattleState[];
	player_reserve: CardBattleState[];
	enemy_active: CardBattleState[];
	enemy_reserve: CardBattleState[];
	combat_log: Record<string, unknown>[];
}
