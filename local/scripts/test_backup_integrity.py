from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from backup_integrity import sha256_file, verify_sha256_match


class BackupIntegrityTests(unittest.TestCase):
    def test_sha256_file_hashes_large_file_incrementally(self) -> None:
        import hashlib

        payload = (b"heapcare-backup-integrity-" * 100_000)
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "backup.dump"
            path.write_bytes(payload)
            self.assertEqual(sha256_file(path), hashlib.sha256(payload).hexdigest())

    def test_matching_sha256_is_accepted_case_insensitively(self) -> None:
        digest = "a" * 64
        verify_sha256_match(digest, digest.upper())

    def test_changed_archive_is_rejected(self) -> None:
        with self.assertRaisesRegex(ValueError, "checksum mismatch"):
            verify_sha256_match("a" * 64, "b" * 64)

    def test_malformed_digest_is_rejected(self) -> None:
        with self.assertRaisesRegex(ValueError, "64 hexadecimal"):
            verify_sha256_match("not-a-digest", "a" * 64)


if __name__ == "__main__":
    unittest.main()
