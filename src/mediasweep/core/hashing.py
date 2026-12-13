"""File hashing.

- quick_hash: xxh3-64 over the size plus the first, middle and last 64 KiB.
  Cheap filter: files with different quick hashes cannot be identical.
- full_hash: BLAKE3 over the whole file. Used to confirm duplicates and to
  verify copies. Collisions are not a practical concern.
"""

from __future__ import annotations

from collections.abc import Callable

import xxhash
from blake3 import blake3

SAMPLE = 64 * 1024
CHUNK = 1024 * 1024


def quick_hash(path: str, size: int) -> str:
    h = xxhash.xxh3_64()
    h.update(size.to_bytes(8, "little"))
    with open(path, "rb") as fh:
        if size <= 3 * SAMPLE:
            h.update(fh.read())
        else:
            h.update(fh.read(SAMPLE))
            fh.seek(size // 2 - SAMPLE // 2)
            h.update(fh.read(SAMPLE))
            fh.seek(size - SAMPLE)
            h.update(fh.read(SAMPLE))
    return h.hexdigest()


def full_hash(path: str, checkpoint: Callable[[], None] | None = None,
              on_bytes: Callable[[int], None] | None = None) -> str:
    h = blake3()
    with open(path, "rb") as fh:
        while True:
            if checkpoint:
                checkpoint()
            buf = fh.read(CHUNK)
            if not buf:
                break
            h.update(buf)
            if on_bytes:
                on_bytes(len(buf))
    return h.hexdigest()
