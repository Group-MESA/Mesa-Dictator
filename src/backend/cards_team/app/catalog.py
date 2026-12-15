"""Card catalog loader and lookup helpers."""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .config import ConfigurationError


@dataclass(frozen=True)
class PassiveSkill:
    """Passive skill definition for Level 3 and Boss cards."""

    code: str
    name: str
    effect_type: str
    value: int
    description: str

    def to_dict(self) -> dict[str, Any]:
        """Serialize the passive skill to a plain dictionary."""
        return {
            "code": self.code,
            "name": self.name,
            "effect_type": self.effect_type,
            "value": self.value,
            "description": self.description,
        }


@dataclass(frozen=True)
class CatalogCard:
    """Card definition loaded from catalog.json."""

    card_id: str
    name: str
    country: str
    faction: str
    level: int
    attack: int
    defense: int
    hp: int
    charisma_pct: int
    image_file: str
    is_boss: bool = False
    obtainable: bool = True
    passive_skill: PassiveSkill | None = None

    @property
    def image_url(self) -> str:
        """Return the public Application Programming Interface (API) path for this card's artwork."""
        return f"/api/v1/cards/{self.card_id}/image"

    def to_dict(self) -> dict[str, Any]:
        """Serialize the catalog card to a plain dictionary."""
        return {
            "card_id": self.card_id,
            "name": self.name,
            "country": self.country,
            "faction": self.faction,
            "level": self.level,
            "attack": self.attack,
            "defense": self.defense,
            "hp": self.hp,
            "charisma_pct": self.charisma_pct,
            "image_file": self.image_file,
            "image_url": self.image_url,
            "is_boss": self.is_boss,
            "obtainable": self.obtainable,
            "passive_skill": self.passive_skill.to_dict()
            if self.passive_skill
            else None,
        }


def _parse_passive(raw: Any) -> PassiveSkill | None:
    """Parse and validate an optional passive_skill entry from catalog data."""
    match raw:
        case None:
            return None
        case {
            "code": str(code),
            "name": str(name),
            "effect_type": str(effect_type),
            "value": int(value),
            "description": str(description),
        } if not isinstance(value, bool):
            return PassiveSkill(
                code=code,
                name=name,
                effect_type=effect_type,
                value=value,
                description=description,
            )
        case _:
            raise ConfigurationError("Malformed passive_skill entry in catalog.json.")


def _parse_card(raw: Any) -> CatalogCard:
    """Parse and validate one card entry from catalog.json."""
    match raw:
        case {
            "card_id": str(card_id),
            "name": str(name),
            "country": str(country),
            "faction": "DX" | "SX" as faction,
            "level": int(level),
            "attack": int(attack),
            "defense": int(defense),
            "hp": int(hp),
            "charisma_pct": int(charisma_pct),
            "image_file": str(image_file),
            **rest,
        } if (
            card_id.strip()
            and image_file.strip()
            and not any(
                isinstance(v, bool) for v in (level, attack, defense, hp, charisma_pct)
            )
            and level in (1, 2, 3, 4)
        ):
            is_boss = bool(rest.get("is_boss", False))
            obtainable = bool(rest.get("obtainable", not is_boss))
            passive_skill = _parse_passive(rest.get("passive_skill"))
            return CatalogCard(
                card_id=card_id.strip(),
                name=name.strip(),
                country=country.strip(),
                faction=faction,
                level=level,
                attack=attack,
                defense=defense,
                hp=hp,
                charisma_pct=charisma_pct,
                image_file=image_file.strip(),
                is_boss=is_boss,
                obtainable=obtainable,
                passive_skill=passive_skill,
            )
        case _:
            raise ConfigurationError("Malformed card entry in catalog.json.")


class CardCatalog:
    """In-memory card catalog and image path lookup."""

    def __init__(
        self, version: str, cards: list[CatalogCard], images_dir: Path
    ) -> None:
        """Store the catalog version, card index, and resolved artwork directory."""
        self.version = version
        self._cards: tuple[CatalogCard, ...] = tuple(cards)
        self._by_id: dict[str, CatalogCard] = {card.card_id: card for card in cards}
        self._images_dir = images_dir.resolve()

    @classmethod
    def from_file(cls, catalog_path: Path, images_dir: Path) -> CardCatalog:
        """Load and validate catalog.json from disk."""
        try:
            raw_data = json.loads(catalog_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise ConfigurationError(
                f"Failed to read card catalog: {catalog_path}."
            ) from exc

        match raw_data:
            case {"version": str(version), "cards": list(raw_cards)} if raw_cards:
                cards: list[CatalogCard] = []
                seen_ids: set[str] = set()
                for item in raw_cards:
                    card = _parse_card(item)
                    if card.card_id in seen_ids:
                        raise ConfigurationError(
                            f"Duplicate card_id in catalog: {card.card_id}."
                        )
                    seen_ids.add(card.card_id)
                    cards.append(card)
                return cls(version=version, cards=cards, images_dir=images_dir)
            case _:
                raise ConfigurationError("Invalid catalog.json top-level structure.")

    @property
    def total_cards(self) -> int:
        """Return the total number of cards in the catalog, including bosses."""
        return len(self._cards)

    @property
    def collectible_count(self) -> int:
        """Return the count of obtainable non-boss cards."""
        return sum(1 for card in self._cards if card.obtainable and not card.is_boss)

    def get_card(self, card_id: str) -> CatalogCard | None:
        """Look up a catalog card by its identifier."""
        return self._by_id.get(card_id)

    def list_cards(
        self,
        *,
        level: int | None = None,
        faction: str | None = None,
        only_obtainable: bool = False,
    ) -> list[CatalogCard]:
        """Filter catalog cards by level, faction, and obtainability."""
        result: list[CatalogCard] = []
        for card in self._cards:
            if only_obtainable and (not card.obtainable or card.is_boss):
                continue
            if level is not None and card.level != level:
                continue
            if faction is not None and card.faction != faction:
                continue
            result.append(card)
        return result

    def resolve_image_path(self, card_id: str) -> Path | None:
        """Resolve a card's Joint Photographic Experts Group (JPEG) image path while blocking path traversal."""
        card = self.get_card(card_id)
        if card is None:
            return None
        candidate = (self._images_dir / card.image_file).resolve()
        if not candidate.is_relative_to(self._images_dir) or not candidate.is_file():
            return None
        return candidate
