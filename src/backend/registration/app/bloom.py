"""Deterministic MSB-first Bloom Filter compatible with Redis SETBIT."""

from __future__ import annotations

import base64
import binascii
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
import hashlib

from app.config import (
    DEFAULT_BF_BIT_SIZE,
    DEFAULT_BF_HASH_COUNT,
    DEFAULT_BF_SALT,
)


def _validate_parameters(bit_size: int, hash_count: int, salt: str) -> None:
    """Validate Bloom filter dimensions and hashing salt."""
    if isinstance(bit_size, bool) or bit_size <= 0 or bit_size % 8 != 0:
        raise ValueError("bit_size must be a positive multiple of 8.")
    if isinstance(hash_count, bool) or hash_count <= 0:
        raise ValueError("hash_count must be a positive integer.")
    if not isinstance(salt, str) or not salt.strip():
        raise ValueError("salt must be a non-empty string.")


def compute_bit_positions(
    item: str,
    *,
    bit_size: int = DEFAULT_BF_BIT_SIZE,
    hash_count: int = DEFAULT_BF_HASH_COUNT,
    salt: str = DEFAULT_BF_SALT,
) -> tuple[int, ...]:
    """Compute deterministic bit offsets in [0, bit_size) for an item."""
    _validate_parameters(bit_size, hash_count, salt)
    positions: list[int] = []
    for idx in range(hash_count):
        digest = hashlib.sha256(f"{salt}:{idx}:{item}".encode("utf-8")).digest()
        positions.append(int.from_bytes(digest[:8], "big") % bit_size)
    return tuple(positions)


@dataclass(frozen=True, slots=True)
class BloomFilterSnapshot:
    """Serializable Bloom Filter snapshot matching GET /internal/bloom-filter."""

    version: int
    bit_size: int
    hash_count: int
    salt: str
    bitset_b64: str

    def to_dict(self) -> dict[str, int | str]:
        """Serialize snapshot fields to a JSON-compatible dict."""
        return {
            "version": self.version,
            "bit_size": self.bit_size,
            "hash_count": self.hash_count,
            "salt": self.salt,
            "bitset_b64": self.bitset_b64,
        }

    @classmethod
    def from_dict(cls, payload: Mapping[str, object]) -> BloomFilterSnapshot:
        """Validate and construct a snapshot from a parsed JSON mapping."""
        match payload:
            case {
                "version": int(version),
                "bit_size": int(bit_size),
                "hash_count": int(hash_count),
                "salt": str(salt),
                "bitset_b64": str(bitset_b64),
            } if (
                not isinstance(version, bool)
                and not isinstance(bit_size, bool)
                and not isinstance(hash_count, bool)
                and version >= 0
            ):
                _validate_parameters(bit_size, hash_count, salt)
                return cls(
                    version=version,
                    bit_size=bit_size,
                    hash_count=hash_count,
                    salt=salt,
                    bitset_b64=bitset_b64,
                )
            case _:
                raise ValueError("Invalid BloomFilterSnapshot payload.")


class BloomFilter:
    """In-memory MSB-first Bloom Filter matching Redis SETBIT bit numbering."""

    def __init__(
        self,
        *,
        bit_size: int = DEFAULT_BF_BIT_SIZE,
        hash_count: int = DEFAULT_BF_HASH_COUNT,
        salt: str = DEFAULT_BF_SALT,
        version: int = 1,
        bitset: bytes | bytearray | None = None,
    ) -> None:
        _validate_parameters(bit_size, hash_count, salt)
        if isinstance(version, bool) or version < 0:
            raise ValueError("version must be a non-negative integer.")

        expected_bytes = bit_size // 8
        match bitset:
            case None:
                bits = bytearray(expected_bytes)
            case bytes() | bytearray() as raw_bits:
                if len(raw_bits) != expected_bytes:
                    raise ValueError(
                        f"bitset must be exactly {expected_bytes} bytes for bit_size={bit_size}."
                    )
                bits = bytearray(raw_bits)
            case _:
                raise ValueError("bitset must be bytes, bytearray, or None.")

        self._bit_size = bit_size
        self._hash_count = hash_count
        self._salt = salt
        self._version = version
        self._bits = bits

    @property
    def version(self) -> int:
        return self._version

    @property
    def bit_size(self) -> int:
        return self._bit_size

    @property
    def hash_count(self) -> int:
        return self._hash_count

    @property
    def salt(self) -> str:
        return self._salt

    @property
    def bitset_b64(self) -> str:
        """Return the base64-encoded MSB-first bitset."""
        return base64.b64encode(bytes(self._bits)).decode("ascii")

    @staticmethod
    def _bit_coords(bit_pos: int) -> tuple[int, int]:
        """Map bit index to (byte_index, MSB-first bit_mask) like Redis SETBIT."""
        return bit_pos // 8, 1 << (7 - (bit_pos % 8))

    def to_bytes(self) -> bytes:
        """Return an immutable copy of the underlying bitset bytes."""
        return bytes(self._bits)

    def add(self, item: str, *, bump_version: bool = False) -> tuple[int, ...]:
        """Insert an item into the filter and optionally increment its version."""
        positions = compute_bit_positions(
            item,
            bit_size=self._bit_size,
            hash_count=self._hash_count,
            salt=self._salt,
        )
        for pos in positions:
            byte_idx, mask = self._bit_coords(pos)
            self._bits[byte_idx] |= mask
        if bump_version:
            self._version += 1
        return positions

    def add_many(self, items: Iterable[str]) -> None:
        """Insert multiple items without bumping version."""
        for item in items:
            self.add(item, bump_version=False)

    def might_contain(self, item: str) -> bool:
        """Return False if definitely absent, True if possibly present."""
        positions = compute_bit_positions(
            item,
            bit_size=self._bit_size,
            hash_count=self._hash_count,
            salt=self._salt,
        )
        for pos in positions:
            byte_idx, mask = self._bit_coords(pos)
            if (self._bits[byte_idx] & mask) == 0:
                return False
        return True

    def to_snapshot(self) -> BloomFilterSnapshot:
        """Export an immutable BloomFilterSnapshot."""
        return BloomFilterSnapshot(
            version=self._version,
            bit_size=self._bit_size,
            hash_count=self._hash_count,
            salt=self._salt,
            bitset_b64=self.bitset_b64,
        )

    @classmethod
    def from_snapshot(cls, snapshot: BloomFilterSnapshot) -> BloomFilter:
        """Reconstruct a BloomFilter from a BloomFilterSnapshot."""
        try:
            raw_bits = base64.b64decode(
                snapshot.bitset_b64.encode("ascii"), validate=True
            )
        except (binascii.Error, UnicodeEncodeError, ValueError) as exc:
            raise ValueError("Invalid base64 encoding in snapshot bitset_b64.") from exc

        return cls(
            bit_size=snapshot.bit_size,
            hash_count=snapshot.hash_count,
            salt=snapshot.salt,
            version=snapshot.version,
            bitset=raw_bits,
        )
