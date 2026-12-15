"""Unit tests for the deterministic MSB-first Registration Bloom Filter."""

from __future__ import annotations

import base64

import pytest

from src.backend.registration.app.bloom import (
    BloomFilter,
    BloomFilterSnapshot,
    compute_bit_positions,
)


def test_compute_bit_positions_deterministic_and_salt_sensitive() -> None:
    p1 = compute_bit_positions("simone_01", bit_size=8192, hash_count=5, salt="salt-a")
    p2 = compute_bit_positions("simone_01", bit_size=8192, hash_count=5, salt="salt-a")
    p3 = compute_bit_positions("simone_01", bit_size=8192, hash_count=5, salt="salt-b")

    assert p1 == p2
    assert len(p1) == 5
    assert all(0 <= pos < 8192 for pos in p1)
    assert p1 != p3


def test_bloom_filter_zero_false_negatives_and_low_false_positives() -> None:
    bf = BloomFilter(bit_size=8192, hash_count=5, salt="mesa-test-v1", version=1)
    inserted = [f"player_{idx}" for idx in range(1000)]
    bf.add_many(inserted)

    for username in inserted:
        assert bf.might_contain(username) is True

    small_bf = BloomFilter(bit_size=8192, hash_count=5, salt="mesa-test-v1")
    small_bf.add_many([f"known_{i}" for i in range(200)])
    false_positives = sum(
        1 for i in range(500) if small_bf.might_contain(f"unknown_{i}")
    )
    assert false_positives / 500 < 0.05


def test_msb_first_bit_ordering_matches_redis_setbit() -> None:
    raw = bytearray(2)
    bf = BloomFilter(bit_size=16, hash_count=1, salt="s", bitset=raw)
    assert bf.to_bytes() == b"\x00\x00"

    byte_idx_0, mask_0 = BloomFilter._bit_coords(0)
    byte_idx_7, mask_7 = BloomFilter._bit_coords(7)
    byte_idx_8, mask_8 = BloomFilter._bit_coords(8)

    assert (byte_idx_0, mask_0) == (0, 0x80)
    assert (byte_idx_7, mask_7) == (0, 0x01)
    assert (byte_idx_8, mask_8) == (1, 0x80)


def test_bloom_version_bump_and_snapshot_roundtrip() -> None:
    bf = BloomFilter(bit_size=1024, hash_count=4, salt="roundtrip", version=1)
    bf.add("alpha", bump_version=False)
    assert bf.version == 1

    bf.add("beta", bump_version=True)
    assert bf.version == 2

    snap = bf.to_snapshot()
    payload = snap.to_dict()
    parsed = BloomFilterSnapshot.from_dict(payload)
    rehydrated = BloomFilter.from_snapshot(parsed)

    assert rehydrated.version == 2
    assert rehydrated.bit_size == 1024
    assert rehydrated.hash_count == 4
    assert rehydrated.salt == "roundtrip"
    assert rehydrated.to_bytes() == bf.to_bytes()
    assert rehydrated.might_contain("alpha") is True
    assert rehydrated.might_contain("beta") is True


@pytest.mark.parametrize(
    "kwargs",
    [
        {"bit_size": 0},
        {"bit_size": 100},
        {"bit_size": True},
        {"hash_count": 0},
        {"hash_count": False},
        {"salt": "   "},
        {"version": -1},
        {"version": True},
        {"bit_size": 64, "bitset": b"\x00\x01"},
    ],
)
def test_bloom_filter_rejects_invalid_parameters(kwargs: dict[str, object]) -> None:
    with pytest.raises(ValueError):
        BloomFilter(**kwargs)  # type: ignore[arg-type]


def test_snapshot_validation_rejects_malformed_inputs() -> None:
    with pytest.raises(ValueError):
        BloomFilterSnapshot.from_dict({"version": 1})

    with pytest.raises(ValueError):
        BloomFilterSnapshot.from_dict(
            {
                "version": True,
                "bit_size": 8192,
                "hash_count": 5,
                "salt": "s",
                "bitset_b64": "AA==",
            }
        )

    bad_b64 = BloomFilterSnapshot(
        version=1, bit_size=64, hash_count=3, salt="s", bitset_b64="not*valid*b64!"
    )
    with pytest.raises(ValueError, match="Invalid base64"):
        BloomFilter.from_snapshot(bad_b64)

    wrong_len = BloomFilterSnapshot(
        version=1,
        bit_size=64,
        hash_count=3,
        salt="s",
        bitset_b64=base64.b64encode(b"\x00\x00").decode("ascii"),
    )
    with pytest.raises(ValueError, match="exactly 8 bytes"):
        BloomFilter.from_snapshot(wrong_len)
