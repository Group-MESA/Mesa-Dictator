"""Loader for the card catalog JavaScript Object Notation (JSON) file."""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .config import ConfigurationError


@dataclass(frozen=True)
class PassiveSkill:
    """Passive ability attached to Level 3 and Boss cards."""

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
    """Card entry loaded from catalog.json."""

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
        """Return the gateway-relative Uniform Resource Locator (URL) for this card's artwork."""
        return f"/api/v1/cards/{self.card_id}/image"

    def to_summary(self) -> dict[str, Any]:
        """Return a public summary dictionary for encounter previews."""
        return {
            "card_id": self.card_id,
            "name": self.name,
            "faction": self.faction,
            "level": self.level,
            "attack": self.attack,
            "defense": self.defense,
            "hp": self.hp,
            "charisma_pct": self.charisma_pct,
            "is_boss": self.is_boss,
            "image_url": self.image_url,
            "passive_skill": self.passive_skill.to_dict()
            if self.passive_skill
            else None,
        }


def _parse_passive(raw: Any) -> PassiveSkill | None:
    """Validate and parse an optional passive_skill entry from catalog.json."""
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
    """Validate and parse a single card entry from catalog.json."""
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
            and not any(
                isinstance(v, bool) for v in (level, attack, defense, hp, charisma_pct)
            )
            and level in (1, 2, 3, 4)
        ):
            is_boss = bool(rest.get("is_boss", False))
            obtainable = bool(rest.get("obtainable", not is_boss))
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
                passive_skill=_parse_passive(rest.get("passive_skill")),
            )
        case _:
            raise ConfigurationError("Malformed card entry in catalog.json.")


class CardCatalog:
    """In-memory card lookup for enemy teams and reward rolls."""

    def __init__(self, version: str, cards: list[CatalogCard]) -> None:
        """Store the catalog version and index cards by their identifier."""
        self.version = version
        self._cards: tuple[CatalogCard, ...] = tuple(cards)
        self._by_id: dict[str, CatalogCard] = {c.card_id: c for c in cards}

    @classmethod
    def from_file(cls, catalog_path: Path) -> CardCatalog:
        """Load and validate the card catalog from a JavaScript Object Notation (JSON) file."""
        try:
            raw_data = json.loads(catalog_path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as exc:
            raise ConfigurationError(
                f"Failed to read card catalog: {catalog_path}."
            ) from exc

        match raw_data:
            case {"version": str(version), "cards": list(raw_cards)} if raw_cards:
                cards: list[CatalogCard] = []
                seen: set[str] = set()
                for entry in raw_cards:
                    card = _parse_card(entry)
                    if card.card_id in seen:
                        raise ConfigurationError(
                            f"Duplicate card_id in catalog: {card.card_id}."
                        )
                    seen.add(card.card_id)
                    cards.append(card)
                return cls(version=version, cards=cards)
            case _:
                raise ConfigurationError("Invalid catalog.json structure.")

    def get_card(self, card_id: str) -> CatalogCard | None:
        """Look up a card by its catalog identifier."""
        return self._by_id.get(card_id)

    def obtainable_by_level(self, level: int) -> list[CatalogCard]:
        """Return only collectible non-boss cards of the given level."""
        return [
            card
            for card in self._cards
            if card.level == level and card.obtainable and not card.is_boss
        ]
