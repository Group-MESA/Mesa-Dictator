"""Business logic for catalog, player profiles, teams, and duel rewards."""

from __future__ import annotations

import secrets
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .catalog import CardCatalog, CatalogCard
from .log_buffer import AuditLogBuffer
from .repository import CardsTeamRepository
from .schemas import (
    AvatarUploadResponse,
    BattleContextResponse,
    CardCatalogItem,
    CatalogListResponse,
    CollectionResponse,
    GrantRewardResponse,
    InitializeResponse,
    OwnedCardItem,
    PassiveSkillSchema,
    PlayerProfileResponse,
    PlayerStatsSchema,
    TeamResponse,
    TeamValidationResponse,
)
from .security import AppError, AuthenticatedUser

REQUIRED_TEAM_SIZE = 5
STARTER_CARDS_COUNT = 5
_CSPRNG = secrets.SystemRandom()


@dataclass(frozen=True)
class TeamValidationOutcome:
    """Outcome of team rule validation."""

    valid: bool
    status_code: int
    code: str | None
    reason: str | None


def _card_to_catalog_schema(card: CatalogCard) -> CardCatalogItem:
    """Convert a CatalogCard domain object into its Application Programming Interface (API) response schema."""
    return CardCatalogItem(
        card_id=card.card_id,
        name=card.name,
        country=card.country,
        faction=card.faction,  # type: ignore[arg-type]
        level=card.level,
        attack=card.attack,
        defense=card.defense,
        hp=card.hp,
        charisma_pct=card.charisma_pct,
        image_file=card.image_file,
        image_url=card.image_url,
        is_boss=card.is_boss,
        obtainable=card.obtainable,
        passive_skill=PassiveSkillSchema(**card.passive_skill.to_dict())
        if card.passive_skill
        else None,
    )


def _enrich_owned_card(record: dict[str, Any], catalog: CardCatalog) -> OwnedCardItem:
    """Merge an owned card record with its catalog statistics (Attack (ATK), Defense (DEF), and Hit Points (HP))."""
    match record:
        case {
            "instance_id": str(instance_id),
            "card_id": str(card_id),
            "obtained_via": str(obtained_via),
            "obtained_at": str(obtained_at),
        }:
            card = catalog.get_card(card_id)
            if card is None:
                raise AppError(
                    status_code=500,
                    code="CATALOG_MISMATCH",
                    message=f"Owned card references unknown catalog entry: {card_id}.",
                )
            return OwnedCardItem(
                instance_id=instance_id,
                card_id=card.card_id,
                obtained_via=obtained_via,
                obtained_at=obtained_at,  # type: ignore[arg-type]
                name=card.name,
                country=card.country,
                faction=card.faction,  # type: ignore[arg-type]
                level=card.level,
                attack=card.attack,
                defense=card.defense,
                hp=card.hp,
                charisma_pct=card.charisma_pct,
                image_url=card.image_url,
                is_boss=card.is_boss,
                obtainable=card.obtainable,
                passive_skill=PassiveSkillSchema(**card.passive_skill.to_dict())
                if card.passive_skill
                else None,
            )
        case _:
            raise AppError(500, "DATA_INTEGRITY_ERROR", "Malformed owned card record.")


def evaluate_team_rules(
    *,
    owned_instance_ids: set[str],
    candidate_ids: list[str],
) -> TeamValidationOutcome:
    """Check team ownership, uniqueness, and 5-card size."""
    missing = [cid for cid in candidate_ids if cid not in owned_instance_ids]
    has_duplicates = len(set(candidate_ids)) != len(candidate_ids)
    size = len(candidate_ids)

    evaluation = {
        "missing_count": len(missing),
        "has_duplicates": has_duplicates,
        "size": size,
    }

    match evaluation:
        case {"missing_count": count} if count > 0:
            return TeamValidationOutcome(
                valid=False,
                status_code=403,
                code="CARD_NOT_OWNED",
                reason="One or more selected cards are not owned by the authenticated player.",
            )
        case {"has_duplicates": True}:
            return TeamValidationOutcome(
                valid=False,
                status_code=422,
                code="DUPLICATE_CARD_IN_TEAM",
                reason="A team must contain 5 distinct card instances (duplicates are not allowed).",
            )
        case {"size": current_size} if current_size != REQUIRED_TEAM_SIZE:
            return TeamValidationOutcome(
                valid=False,
                status_code=422,
                code="INVALID_TEAM_SIZE",
                reason=f"A valid team must contain exactly {REQUIRED_TEAM_SIZE} cards (received {current_size}).",
            )
        case _:
            return TeamValidationOutcome(
                valid=True,
                status_code=200,
                code=None,
                reason=None,
            )


class CardsTeamService:
    """Handles catalog queries, profiles, avatars, teams, and rewards."""

    def __init__(
        self,
        *,
        catalog: CardCatalog,
        repo: CardsTeamRepository,
        log_buffer: AuditLogBuffer,
    ) -> None:
        """Initialize the service with the card catalog, database repository, and audit log buffer."""
        self._catalog = catalog
        self._repo = repo
        self._log_buffer = log_buffer

    # Catalog

    def list_catalog(
        self,
        *,
        level: int | None = None,
        faction: str | None = None,
    ) -> CatalogListResponse:
        """Return catalog cards filtered by optional level and faction."""
        cards = self._catalog.list_cards(level=level, faction=faction)
        items = [_card_to_catalog_schema(card) for card in cards]
        return CatalogListResponse(
            version=self._catalog.version,
            count=len(items),
            cards=items,
        )

    def get_catalog_card(self, card_id: str) -> CardCatalogItem:
        """Return metadata for a single catalog card or raise 404."""
        card = self._catalog.get_card(card_id)
        if card is None:
            raise AppError(
                status_code=404,
                code="CARD_NOT_FOUND",
                message=f"Card '{card_id}' does not exist in the catalog.",
            )
        return _card_to_catalog_schema(card)

    def get_card_image_path(self, card_id: str) -> Path:
        """Resolve a catalog card's Joint Photographic Experts Group (JPEG) artwork path or raise 404."""
        image_path = self._catalog.resolve_image_path(card_id)
        if image_path is None:
            raise AppError(
                status_code=404,
                code="CARD_IMAGE_NOT_FOUND",
                message=f"Image for card '{card_id}' was not found.",
            )
        return image_path

    # Profile & avatars

    async def initialize_player(
        self,
        *,
        user: AuthenticatedUser,
        payload: dict[str, Any],
        request_id: str | None = None,
    ) -> InitializeResponse:
        """Validate faction, draw 5 random Level 1 starter cards using a Cryptographically Secure Pseudo-Random Number Generator (CSPRNG), and initialize the player."""
        match payload:
            case {"faction": "DX" | "SX" as faction}:
                pass
            case _:
                raise AppError(
                    422, "INVALID_FACTION", "Faction must be either 'DX' or 'SX'."
                )

        lv1_pool = self._catalog.list_cards(level=1, only_obtainable=True)
        if len(lv1_pool) < STARTER_CARDS_COUNT:
            raise AppError(
                status_code=500,
                code="INSUFFICIENT_STARTER_POOL",
                message="Card catalog does not contain enough Lv.1 obtainable starter cards.",
            )

        chosen = _CSPRNG.sample(lv1_pool, STARTER_CARDS_COUNT)
        starter_card_ids = [card.card_id for card in chosen]

        player_doc, starter_records = await self._repo.initialize_player_atomic(
            user_id=user.user_id,
            username=user.username,
            faction=faction,
            starter_card_ids=starter_card_ids,
        )
        enriched_starters = [
            _enrich_owned_card(rec, self._catalog) for rec in starter_records
        ]

        self._log_buffer.record(
            event_type="PLAYER_INITIALIZED",
            user_id=user.user_id,
            request_id=request_id,
            message=f"Initialized player with faction {faction} and {STARTER_CARDS_COUNT} starter cards.",
            metadata={"faction": faction, "starter_card_ids": starter_card_ids},
        )

        return InitializeResponse(
            user_id=user.user_id,
            username=player_doc.get("username"),
            faction=faction,  # type: ignore[arg-type]
            initialized_at=player_doc["initialized_at"],
            starter_cards=enriched_starters,
        )

    async def get_profile(self, *, user: AuthenticatedUser) -> PlayerProfileResponse:
        """Aggregate player profile, encounter statistics, avatar status, team validity, and card history."""
        player_doc = await self._repo.get_player(user.user_id)
        owned_records = await self._repo.list_owned_cards(user.user_id)
        team_doc = await self._repo.get_team(user.user_id)

        enriched_cards = [
            _enrich_owned_card(rec, self._catalog) for rec in owned_records
        ]
        owned_ids = {card.instance_id for card in enriched_cards}
        team_ids = list(team_doc.get("card_instance_ids", [])) if team_doc else []
        team_outcome = evaluate_team_rules(
            owned_instance_ids=owned_ids, candidate_ids=team_ids
        )

        if player_doc is None:
            return PlayerProfileResponse(
                user_id=user.user_id,
                username=user.username,
                initialized=False,
                faction=None,
                has_avatar=False,
                avatar_url=None,
                stats=PlayerStatsSchema(),
                collection_count=0,
                team_size=0,
                team_valid=False,
                card_history=[],
                created_at=None,
                updated_at=None,
            )

        avatar_path = self._repo.resolve_avatar_path(player_doc.get("avatar_filename"))
        has_avatar = avatar_path is not None
        raw_stats = player_doc.get("stats") or {}

        return PlayerProfileResponse(
            user_id=user.user_id,
            username=player_doc.get("username") or user.username,
            initialized=bool(player_doc.get("initialized", False)),
            faction=player_doc.get("faction"),
            has_avatar=has_avatar,
            avatar_url="/api/v1/player/avatar" if has_avatar else None,
            stats=PlayerStatsSchema(
                total_encounters=int(raw_stats.get("total_encounters", 0)),
                wins=int(raw_stats.get("wins", 0)),
                losses=int(raw_stats.get("losses", 0)),
                escapes=int(raw_stats.get("escapes", 0)),
            ),
            collection_count=len(enriched_cards),
            team_size=len(team_ids),
            team_valid=team_outcome.valid,
            card_history=enriched_cards,
            created_at=player_doc.get("created_at"),
            updated_at=player_doc.get("updated_at"),
        )

    async def update_avatar(
        self,
        *,
        user: AuthenticatedUser,
        data: bytes,
        content_type: str,
        extension: str,
        request_id: str | None = None,
    ) -> AvatarUploadResponse:
        """Persist a verified avatar image and record an audit event."""
        saved = await self._repo.save_avatar(
            user_id=user.user_id,
            username=user.username,
            data=data,
            content_type=content_type,
            extension=extension,
        )
        self._log_buffer.record(
            event_type="AVATAR_UPDATED",
            user_id=user.user_id,
            request_id=request_id,
            message="Player avatar uploaded and verified.",
            metadata={"content_type": content_type, "size_bytes": saved["size_bytes"]},
        )
        return AvatarUploadResponse(
            avatar_url="/api/v1/player/avatar",
            content_type=content_type,  # type: ignore[arg-type]
            size_bytes=saved["size_bytes"],
            updated_at=saved["updated_at"],
        )

    async def get_avatar(self, *, user: AuthenticatedUser) -> tuple[Path, str]:
        """Return the player's avatar file path and media type, or raise 404."""
        player_doc = await self._repo.get_player(user.user_id)
        if player_doc is None:
            raise AppError(404, "AVATAR_NOT_FOUND", "Player avatar is not set.")

        avatar_path = self._repo.resolve_avatar_path(player_doc.get("avatar_filename"))
        content_type = player_doc.get("avatar_content_type")
        if avatar_path is None or content_type not in ("image/png", "image/jpeg"):
            raise AppError(404, "AVATAR_NOT_FOUND", "Player avatar is not set.")
        return avatar_path, content_type

    # Collection & teams

    async def get_collection(self, *, user: AuthenticatedUser) -> CollectionResponse:
        """Return all owned card instances enriched with catalog statistics."""
        owned_records = await self._repo.list_owned_cards(user.user_id)
        enriched = [_enrich_owned_card(rec, self._catalog) for rec in owned_records]
        return CollectionResponse(count=len(enriched), cards=enriched)

    async def get_team(self, *, user: AuthenticatedUser) -> TeamResponse:
        """Return the player's saved team along with its current validation status."""
        owned_records = await self._repo.list_owned_cards(user.user_id)
        owned_map = {
            rec["instance_id"]: _enrich_owned_card(rec, self._catalog)
            for rec in owned_records
        }
        team_doc = await self._repo.get_team(user.user_id)

        if team_doc is None:
            return TeamResponse(
                valid=False,
                reason=f"No team saved yet. Select {REQUIRED_TEAM_SIZE} owned cards.",
                size=0,
                card_instance_ids=[],
                cards=[],
                updated_at=None,
            )

        team_ids = [str(cid) for cid in team_doc.get("card_instance_ids", [])]
        outcome = evaluate_team_rules(
            owned_instance_ids=set(owned_map), candidate_ids=team_ids
        )
        cards = [owned_map[cid] for cid in team_ids if cid in owned_map]
        return TeamResponse(
            valid=outcome.valid,
            reason=outcome.reason,
            size=len(cards),
            card_instance_ids=team_ids,
            cards=cards,
            updated_at=team_doc.get("updated_at"),
        )

    async def validate_team(
        self,
        *,
        user: AuthenticatedUser,
        candidate_ids: list[str],
    ) -> TeamValidationResponse:
        """Validate candidate card instance identifiers without persisting changes."""
        owned_records = await self._repo.list_owned_cards(user.user_id)
        owned_ids = {rec["instance_id"] for rec in owned_records}
        outcome = evaluate_team_rules(
            owned_instance_ids=owned_ids, candidate_ids=candidate_ids
        )
        return TeamValidationResponse(
            valid=outcome.valid,
            reason=outcome.reason,
            code=outcome.code,
        )

    async def set_team(
        self,
        *,
        user: AuthenticatedUser,
        candidate_ids: list[str],
        request_id: str | None = None,
    ) -> TeamResponse:
        """Validate and save a 5-card team for an initialized player."""
        player_doc = await self._repo.get_player(user.user_id)
        if player_doc is None or not player_doc.get("initialized"):
            raise AppError(
                status_code=422,
                code="PLAYER_NOT_INITIALIZED",
                message="Initialize your player profile before configuring a team.",
            )

        owned_records = await self._repo.list_owned_cards(user.user_id)
        owned_map = {
            rec["instance_id"]: _enrich_owned_card(rec, self._catalog)
            for rec in owned_records
        }
        outcome = evaluate_team_rules(
            owned_instance_ids=set(owned_map), candidate_ids=candidate_ids
        )

        if not outcome.valid:
            self._log_buffer.record(
                event_type="TEAM_REJECTED",
                level="WARNING",
                user_id=user.user_id,
                request_id=request_id,
                message=outcome.reason,
                metadata={"code": outcome.code, "requested_size": len(candidate_ids)},
            )
            raise AppError(
                status_code=outcome.status_code,
                code=outcome.code or "INVALID_TEAM",
                message=outcome.reason or "Team validation failed.",
                details={
                    "required_size": REQUIRED_TEAM_SIZE,
                    "received_size": len(candidate_ids),
                },
            )

        saved = await self._repo.save_team(
            user_id=user.user_id, card_instance_ids=candidate_ids
        )
        cards = [owned_map[cid] for cid in candidate_ids]

        self._log_buffer.record(
            event_type="TEAM_UPDATED",
            user_id=user.user_id,
            request_id=request_id,
            message="Saved validated 5-card team.",
            metadata={"card_ids": [card.card_id for card in cards]},
        )

        return TeamResponse(
            valid=True,
            reason=None,
            size=len(cards),
            card_instance_ids=list(candidate_ids),
            cards=cards,
            updated_at=saved["updated_at"],
        )

    async def swap_team_card(
        self,
        *,
        user: AuthenticatedUser,
        payload: dict[str, Any],
        request_id: str | None = None,
    ) -> TeamResponse:
        """Swap one card in the saved team with another owned card."""
        match payload:
            case {"remove_instance_id": str(remove_id), "add_instance_id": str(add_id)}:
                pass
            case _:
                raise AppError(422, "INVALID_SWAP", "Malformed swap payload.")

        team_doc = await self._repo.get_team(user.user_id)
        if team_doc is None:
            raise AppError(
                status_code=422,
                code="TEAM_NOT_CONFIGURED",
                message="Create a 5-card team before swapping cards.",
            )

        current_ids = [str(cid) for cid in team_doc.get("card_instance_ids", [])]
        owned_records = await self._repo.list_owned_cards(user.user_id)
        owned_map = {
            rec["instance_id"]: _enrich_owned_card(rec, self._catalog)
            for rec in owned_records
        }

        swap_state = {
            "add_owned": add_id in owned_map,
            "remove_in_team": remove_id in current_ids,
            "add_already_in_team": add_id in current_ids,
            "same_card": remove_id == add_id,
        }

        match swap_state:
            case {"add_owned": False}:
                raise AppError(
                    status_code=403,
                    code="CARD_NOT_OWNED",
                    message="Replacement card is not owned by the authenticated player.",
                )
            case {"same_card": True}:
                raise AppError(
                    status_code=422,
                    code="INVALID_SWAP",
                    message="Cannot swap a card with itself.",
                )
            case {"remove_in_team": False}:
                raise AppError(
                    status_code=422,
                    code="CARD_NOT_IN_TEAM",
                    message="The card to remove is not currently in your team.",
                )
            case {"add_already_in_team": True}:
                raise AppError(
                    status_code=422,
                    code="CARD_ALREADY_IN_TEAM",
                    message="The replacement card is already in your team.",
                )
            case _:
                pass

        slot_index = current_ids.index(remove_id)
        updated_ids = list(current_ids)
        updated_ids[slot_index] = add_id

        outcome = evaluate_team_rules(
            owned_instance_ids=set(owned_map), candidate_ids=updated_ids
        )
        if not outcome.valid:
            raise AppError(
                status_code=outcome.status_code,
                code=outcome.code or "INVALID_TEAM",
                message=outcome.reason or "Resulting team is invalid.",
            )

        saved = await self._repo.save_team(
            user_id=user.user_id, card_instance_ids=updated_ids
        )
        cards = [owned_map[cid] for cid in updated_ids]

        self._log_buffer.record(
            event_type="TEAM_UPDATED",
            user_id=user.user_id,
            request_id=request_id,
            message="Swapped one card in player team.",
            metadata={"removed_instance_id": remove_id, "added_instance_id": add_id},
        )

        return TeamResponse(
            valid=True,
            reason=None,
            size=len(cards),
            card_instance_ids=updated_ids,
            cards=cards,
            updated_at=saved["updated_at"],
        )

    # Internal endpoints for duels

    async def get_battle_context(self, *, user_id: str) -> BattleContextResponse:
        """Return validated faction and 5-card team snapshot for the duels service."""
        player_doc = await self._repo.get_player(user_id)
        if (
            player_doc is None
            or not player_doc.get("initialized")
            or player_doc.get("faction") not in ("DX", "SX")
        ):
            raise AppError(
                status_code=422,
                code="PLAYER_NOT_INITIALIZED",
                message="Player must complete onboarding before starting a duel.",
            )

        team_doc = await self._repo.get_team(user_id)
        if team_doc is None:
            raise AppError(
                status_code=422,
                code="TEAM_NOT_CONFIGURED",
                message="Player must configure a valid 5-card team before starting a duel.",
            )

        owned_records = await self._repo.list_owned_cards(user_id)
        owned_map = {
            rec["instance_id"]: _enrich_owned_card(rec, self._catalog)
            for rec in owned_records
        }
        team_ids = [str(cid) for cid in team_doc.get("card_instance_ids", [])]
        outcome = evaluate_team_rules(
            owned_instance_ids=set(owned_map), candidate_ids=team_ids
        )

        if not outcome.valid:
            raise AppError(
                status_code=422,
                code=outcome.code or "INVALID_TEAM",
                message=outcome.reason or "Player team is not valid for battle.",
            )

        return BattleContextResponse(
            user_id=user_id,
            username=player_doc.get("username"),
            faction=player_doc["faction"],
            team_valid=True,
            team=[owned_map[cid] for cid in team_ids],
        )

    async def apply_reward(
        self,
        *,
        user_id: str,
        payload: dict[str, Any],
        request_id: str | None = None,
    ) -> GrantRewardResponse:
        """Validate a duel outcome, apply statistics and optional reward idempotently, and log new grants."""
        match payload:
            case {"duel_id": str(duel_id), "outcome": "win", "reward_card_id": None}:
                outcome = "win"
                reward_card_id: str | None = None
            case {
                "duel_id": str(duel_id),
                "outcome": "win",
                "reward_card_id": str(card_id),
            }:
                card = self._catalog.get_card(card_id)
                if card is None or not card.obtainable or card.is_boss:
                    raise AppError(
                        status_code=422,
                        code="INVALID_REWARD_CARD",
                        message=f"Card '{card_id}' cannot be granted as a duel reward.",
                    )
                outcome = "win"
                reward_card_id = card.card_id
            case {
                "duel_id": str(duel_id),
                "outcome": "loss" | "escaped" as non_win,
                "reward_card_id": None,
            }:
                outcome = non_win
                reward_card_id = None
            case {
                "duel_id": str(),
                "outcome": "loss" | "escaped",
                "reward_card_id": str(),
            }:
                raise AppError(
                    status_code=422,
                    code="REWARD_NOT_ALLOWED_FOR_OUTCOME",
                    message="Reward cards can only be granted when duel outcome is 'win'.",
                )
            case _:
                raise AppError(
                    422, "INVALID_REWARD_PAYLOAD", "Malformed reward payload."
                )

        (
            already_processed,
            stats_dict,
            reward_card_doc,
        ) = await self._repo.apply_reward_atomic(
            user_id=user_id,
            duel_id=duel_id,
            outcome=outcome,
            reward_card_id=reward_card_id,
        )
        enriched_reward = (
            _enrich_owned_card(reward_card_doc, self._catalog)
            if reward_card_doc is not None
            else None
        )

        if not already_processed:
            self._log_buffer.record(
                event_type="REWARD_GRANTED",
                user_id=user_id,
                request_id=request_id,
                message=f"Recorded duel outcome '{outcome}' for duel {duel_id}.",
                metadata={
                    "duel_id": duel_id,
                    "outcome": outcome,
                    "reward_card_id": reward_card_id,
                },
            )

        return GrantRewardResponse(
            duel_id=duel_id,
            outcome=outcome,  # type: ignore[arg-type]
            already_processed=already_processed,
            stats=PlayerStatsSchema(**stats_dict),
            reward_card=enriched_reward,
        )
