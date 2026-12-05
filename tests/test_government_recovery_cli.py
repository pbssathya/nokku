"""Regression tests for the Government recovery CLI."""

import hashlib
import json
import unittest

from contextlib import redirect_stdout, redirect_stderr
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from nokku.lottery.kerala.government_recovery import (
    load_recovery_manifest,
    main,
)


class GovernmentRecoveryCLITests(unittest.TestCase):

    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)

        self.root = Path(directory.name)
        self.pdf = self.root / "publication.pdf"
        self.manifest = self.root / "manifest.json"
        self.memory = self.root / "recovery.sqlite"
        self.receipt = self.root / "receipt.json"

        self.raw = b"synthetic-government-document"
        self.pdf.write_bytes(self.raw)

        self.config = {
            "schema_version": 1,
            "cutoff": "2026-11-28",
            "publications": [
                {
                    "path": "publication.pdf",
                    "source_url":
                        "https://example.invalid/publication",
                    "retrieved_at":
                        "2026-12-04T23:50:20+05:30",
                    "acquisition_run_id": "test-acquisition",
                    "connector_id": "test-connector",
                    "document_sha256":
                        hashlib.sha256(self.raw).hexdigest(),
                    "prize_sha256": "a" * 64,
                    "draw_code": "KN-641",
                    "draw_date": "2026-09-17",
                    "metadata": {
                        "publication_time_verified": False,
                    },
                }
            ],
        }

        self.write_manifest()

    def write_manifest(self):
        self.manifest.write_text(
            json.dumps(self.config),
            encoding="utf-8",
        )

    def arguments(self):
        return [
            "--manifest", str(self.manifest),
            "--memory", str(self.memory),
            "--receipt", str(self.receipt),
        ]

    def test_manifest_loading(self):
        publications = load_recovery_manifest(self.manifest)

        self.assertEqual(len(publications), 1)

        publication = publications[0]
        document = publication["document"]

        self.assertEqual(document.content, self.raw)
        self.assertEqual(publication["draw_code"], "KN-641")
        self.assertEqual(
            publication["cutoff"].isoformat(),
            "2026-11-28",
        )
        self.assertIsNone(document.metadata["draw_serial"])

    def test_unsupported_manifest_version(self):
        self.config["schema_version"] = 999
        self.write_manifest()

        with self.assertRaisesRegex(
            ValueError, "Unsupported recovery manifest version"
        ):
            load_recovery_manifest(self.manifest)

    def test_timezone_required(self):
        self.config["publications"][0]["retrieved_at"] = (
            "2026-12-04T23:50:20"
        )
        self.write_manifest()

        with self.assertRaisesRegex(
            ValueError, "Acquisition timestamp requires timezone"
        ):
            load_recovery_manifest(self.manifest)

    def test_missing_document(self):
        self.pdf.unlink()

        with self.assertRaises(FileNotFoundError):
            load_recovery_manifest(self.manifest)

        self.assertFalse(self.memory.exists())
        self.assertFalse(self.receipt.exists())

    def test_existing_receipt_protected(self):
        self.receipt.write_text("original receipt")

        with redirect_stderr(StringIO()):
            with self.assertRaises(SystemExit):
                main(self.arguments())

        self.assertEqual(
            self.receipt.read_text(), "original receipt"
        )
        self.assertFalse(self.memory.exists())

    def test_overlapping_paths_rejected(self):
        args = self.arguments()
        args[-1] = str(self.manifest)

        original = self.manifest.read_bytes()

        with redirect_stderr(StringIO()):
            with self.assertRaises(SystemExit):
                main(args)

        self.assertEqual(
            self.manifest.read_bytes(), original
        )
        self.assertFalse(self.memory.exists())

    def test_persistent_receipt_and_exit_codes(self):
        for status, expected_code in (
            ("success", 0),
            ("partial", 1),
            ("failed", 2),
        ):
            with self.subTest(status=status):
                self.receipt.unlink(missing_ok=True)

                result = {
                    "status": status,
                    "canonical_admissions": 0,
                    "results": [],
                }

                with patch(
                    "nokku.lottery.kerala."
                    "government_recovery.recover_batch",
                    return_value=result,
                ):
                    with redirect_stdout(StringIO()):
                        code = main(self.arguments())

                self.assertEqual(code, expected_code)

                receipt = json.loads(
                    self.receipt.read_text()
                )

                self.assertEqual(receipt["status"], status)
                self.assertEqual(
                    receipt["canonical_admissions"], 0
                )
                self.assertEqual(
                    receipt["manifest"],
                    str(self.manifest.resolve()),
                )


if __name__ == "__main__":
    unittest.main()
