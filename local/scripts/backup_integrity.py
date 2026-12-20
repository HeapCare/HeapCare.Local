"""Small, testable SHA-256 helpers for local PostgreSQL backup verification."""

from __future__ import annotations

import hashlib
import hmac
import re
from pathlib import Path

_SHA256_PATTERN = re.compile(r"^[0-9a-fA-F]{64}$")


def sha256_file(path: Path) -> str:
    """Return the SHA-256 digest of a file without loading it all into memory."""
    digest = hashlib.sha256()
    with Path(path).open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def verify_sha256_match(expected: str, actual: str) -> None:
    """Raise ValueError unless both digests are valid and match."""
    if not isinstance(expected, str) or not _SHA256_PATTERN.fullmatch(expected):
        raise ValueError("Expected SHA-256 digest must contain exactly 64 hexadecimal characters.")
    if not isinstance(actual, str) or not _SHA256_PATTERN.fullmatch(actual):
        raise ValueError("Actual SHA-256 digest must contain exactly 64 hexadecimal characters.")
    if not hmac.compare_digest(expected.lower(), actual.lower()):
        raise ValueError("SHA-256 checksum mismatch; refusing to restore a changed backup archive.")
