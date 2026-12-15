"""Unit tests for CardCatalog, team validation match/case rules, and AuditLogBuffer."""

from __future__ import annotations

import uuid
from pathlib import Path

from src.backend.cards_team.app.catalog import CardCatalog
from src.backend.cards_team.app.log_buffer import AuditLogBuffer
from src.backend.cards_team.app.service import evaluate_team_rules

REPO_ROOT = Path(__file__).resolve().parents[5]


def test_official_catalog_loads_20_collectible_plus_boss_gabibbo() -> None:
    catalog = CardCatalog.from_file(
        REPO_ROOT / "cards" / "catalog.json",
        REPO_ROOT / "cards" / "img",
    )

    assert catalog.total_cards == 21
    assert catalog.collectible_count == 20

    lv1 = catalog.list_cards(level=1, only_obtainable=True)
    lv2 = catalog.list_cards(level=2, only_obtainable=True)
    lv3 = catalog.list_cards(level=3, only_obtainable=True)
    assert len(lv1) == 10
    assert len(lv2) == 6
    assert len(lv3) == 4

    boss = catalog.get_card("gabibbo")
    assert boss is not None
    assert boss.level == 4
    assert boss.is_boss is True
    assert boss.obtainable is False
    assert boss not in catalog.list_cards(only_obtainable=True)

    # Every catalog card must resolve to a real JPEG image inside cards/img.
    for card in catalog.list_cards():
        img_path = catalog.resolve_image_path(card.card_id)
        assert img_path is not None
        assert img_path.is_file()

    assert catalog.resolve_image_path("../catalog.json") is None
    assert catalog.resolve_image_path("unknown_card") is None


def test_evaluate_team_rules_match_case_branches() -> None:
    owned = [str(uuid.uuid4()) for _ in range(6)]
    owned_set = set(owned)
    foreign_id = str(uuid.uuid4())

    # Valid 5-card team.
    ok = evaluate_team_rules(owned_instance_ids=owned_set, candidate_ids=owned[:5])
    assert ok.valid is True
    assert ok.status_code == 200
    assert ok.code is None

    # Card not owned -> 403 CARD_NOT_OWNED.
    unowned = evaluate_team_rules(
        owned_instance_ids=owned_set,
        candidate_ids=[*owned[:4], foreign_id],
    )
    assert unowned.valid is False
    assert unowned.status_code == 403
    assert unowned.code == "CARD_NOT_OWNED"

    # Duplicate owned card -> 422 DUPLICATE_CARD_IN_TEAM.
    dup = evaluate_team_rules(
        owned_instance_ids=owned_set,
        candidate_ids=[owned[0], owned[0], owned[1], owned[2], owned[3]],
    )
    assert dup.valid is False
    assert dup.status_code == 422
    assert dup.code == "DUPLICATE_CARD_IN_TEAM"

    # Too few cards -> 422 INVALID_TEAM_SIZE.
    too_small = evaluate_team_rules(
        owned_instance_ids=owned_set, candidate_ids=owned[:4]
    )
    assert too_small.valid is False
    assert too_small.status_code == 422
    assert too_small.code == "INVALID_TEAM_SIZE"

    # Too many cards -> 422 INVALID_TEAM_SIZE.
    too_large = evaluate_team_rules(
        owned_instance_ids=owned_set, candidate_ids=owned[:6]
    )
    assert too_large.valid is False
    assert too_large.status_code == 422
    assert too_large.code == "INVALID_TEAM_SIZE"


def test_audit_log_buffer_cursors_and_ring_eviction() -> None:
    buf = AuditLogBuffer(max_events=3)
    cursor_0, events_0 = buf.read_since(since_id=0, limit=10)
    assert cursor_0 == 0
    assert events_0 == []

    for idx in range(1, 5):
        buf.record(event_type=f"EVENT_{idx}", user_id="u1", metadata={"i": idx})

    # Ring buffer keeps only the 3 newest events (ids 2, 3, 4).
    cursor_1, batch_1 = buf.read_since(since_id=0, limit=2)
    assert [e["event_id"] for e in batch_1] == [2, 3]
    assert cursor_1 == 3

    cursor_2, batch_2 = buf.read_since(since_id=cursor_1, limit=10)
    assert [e["event_id"] for e in batch_2] == [4]
    assert cursor_2 == 4

    cursor_3, batch_3 = buf.read_since(since_id=cursor_2, limit=10)
    assert batch_3 == []
    assert cursor_3 == 4
