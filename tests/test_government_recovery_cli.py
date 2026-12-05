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

    def test_memory_cannot_target_original_pdf(self):
        args = self.arguments()
        args[3] = str(self.pdf)

        original = self.pdf.read_bytes()

        with redirect_stderr(StringIO()):
            with self.assertRaises(SystemExit):
                main(args)

        self.assertEqual(self.pdf.read_bytes(), original)
        self.assertFalse(self.receipt.exists())

    def test_memory_cannot_target_pdf_hardlink(self):
        import os

        alias = self.root / "publication-alias.sqlite"
        os.link(self.pdf, alias)

        args = self.arguments()
        args[3] = str(alias)

        original = self.pdf.read_bytes()

        with redirect_stderr(StringIO()):
            with self.assertRaises(SystemExit):
                main(args)

        self.assertEqual(self.pdf.read_bytes(), original)
        self.assertEqual(alias.read_bytes(), original)
        self.assertFalse(self.receipt.exists())

    def test_resilient_missing_document(self):
        from copy import deepcopy

        missing = deepcopy(self.config["publications"][0])
        missing["path"] = "missing.pdf"

        self.config["publications"].insert(0, missing)
        self.write_manifest()

        publications = load_recovery_manifest(
            self.manifest, resilient=True
        )

        self.assertEqual(len(publications), 2)
        self.assertIn("input_rejection", publications[0])
        self.assertEqual(
            publications[0]["input_rejection"]["error_type"],
            "FileNotFoundError",
        )
        self.assertIn("document", publications[1])

    def test_resilient_malformed_metadata(self):
        from copy import deepcopy

        invalid = deepcopy(self.config["publications"][0])
        invalid["metadata"] = "invalid metadata"

        self.config["publications"].insert(0, invalid)
        self.write_manifest()

        publications = load_recovery_manifest(
            self.manifest, resilient=True
        )

        self.assertIn("input_rejection", publications[0])
        self.assertIn("document", publications[1])

    def test_resilient_invalid_fingerprint(self):
        self.config["publications"][0]["prize_sha256"] = "invalid"
        self.write_manifest()

        publications = load_recovery_manifest(
            self.manifest, resilient=True
        )

        self.assertIn("input_rejection", publications[0])

    def test_resilient_non_object_publication(self):
        self.config["publications"].insert(0, None)
        self.write_manifest()

        publications = load_recovery_manifest(
            self.manifest, resilient=True
        )

        self.assertIn("input_rejection", publications[0])
        self.assertIn("document", publications[1])

    def test_invalid_manifest_structure_stops(self):
        self.config["publications"] = {}
        self.write_manifest()

        with self.assertRaises(ValueError):
            load_recovery_manifest(
                self.manifest, resilient=True
            )

        self.assertFalse(self.memory.exists())
        self.assertFalse(self.receipt.exists())

    def test_cli_rejection_isolation_and_accounting(self):
        from copy import deepcopy

        missing = deepcopy(self.config["publications"][0])
        missing["path"] = "missing.pdf"

        self.config["publications"] = [
            None,
            missing,
            self.config["publications"][0],
        ]
        self.write_manifest()

        recovered = {
            "status": "preserved",
            "admission_status": "not_admitted",
        }

        with patch(
            "nokku.lottery.kerala."
            "government_recovery.recover_document",
            return_value=recovered,
        ) as recover:
            with redirect_stdout(StringIO()):
                code = main(self.arguments())

        receipt = json.loads(self.receipt.read_text())

        self.assertEqual(code, 1)
        self.assertEqual(receipt["status"], "partial")
        self.assertEqual(receipt["submitted"], 3)
        self.assertEqual(receipt["attempted"], 3)
        self.assertEqual(receipt["rejected"], 2)
        self.assertEqual(receipt["preserved"], 1)
        self.assertEqual(receipt["failed"], 0)
        self.assertEqual(receipt["unattempted"], 0)
        self.assertEqual(receipt["canonical_admissions"], 0)
        self.assertFalse(receipt["stopped"])
        self.assertEqual(recover.call_count, 1)

    def test_receipt_manifest_fingerprint(self):
        expected = hashlib.sha256(
            self.manifest.read_bytes()
        ).hexdigest()

        with patch(
            "nokku.lottery.kerala."
            "government_recovery.recover_batch",
            return_value={
                "status": "success",
                "canonical_admissions": 0,
                "results": [],
            },
        ):
            with redirect_stdout(StringIO()):
                code = main(self.arguments())

        receipt = json.loads(self.receipt.read_text())

        self.assertEqual(code, 0)
        self.assertEqual(
            receipt["manifest_sha256"], expected
        )

    def test_manifest_snapshot_is_used(self):
        snapshot = self.manifest.read_bytes()

        self.config["publications"] = []
        self.write_manifest()

        publications = load_recovery_manifest(
            self.manifest,
            manifest_bytes=snapshot,
        )

        self.assertEqual(len(publications), 1)
        self.assertEqual(
            publications[0]["draw_code"], "KN-641"
        )

    def configure_independent_reference(self):
        item = self.config["publications"][0]

        receipt = {
            "schema_version": 1,
            "generated_at": "2026-12-05T19:17:30+00:00",
            "results": [
                {
                    "status": "reference_generated",
                    "document_sha256": item["document_sha256"],
                    "prize_sha256": item["prize_sha256"],
                    "extraction_engine": "pypdf",
                    "extraction_version": "7.2.0",
                    "normalisation_version": 1,
                }
            ],
        }

        path = self.root / "independent-reference.json"

        path.write_text(json.dumps(receipt))

        self.config["schema_version"] = 2

        item["independent_reference"] = {
            "receipt_path": path.name,
            "receipt_sha256": hashlib.sha256(
                path.read_bytes()
            ).hexdigest(),
        }

        self.write_manifest()

        return path

    def test_version_two_reference_binding(self):
        path = self.configure_independent_reference()

        publications = load_recovery_manifest(self.manifest)

        lineage = publications[0][
            "document"
        ].metadata["independent_reference"]

        self.assertEqual(lineage["extraction_engine"], "pypdf")
        self.assertEqual(lineage["extraction_version"], "7.2.0")
        self.assertEqual(
            lineage["receipt_sha256"],
            hashlib.sha256(path.read_bytes()).hexdigest(),
        )

    def test_version_two_missing_reference_rejected(self):
        self.config["schema_version"] = 2
        self.write_manifest()

        publications = load_recovery_manifest(
            self.manifest, resilient=True
        )

        self.assertIn("input_rejection", publications[0])

    def test_modified_reference_receipt_rejected(self):
        path = self.configure_independent_reference()

        path.write_text(path.read_text() + " ")

        publications = load_recovery_manifest(
            self.manifest, resilient=True
        )

        self.assertIn("input_rejection", publications[0])

    def test_wrong_reference_prize_rejected(self):
        self.configure_independent_reference()

        self.config["publications"][0]["prize_sha256"] = (
            "b" * 64
        )

        self.write_manifest()

        publications = load_recovery_manifest(
            self.manifest, resilient=True
        )

        self.assertIn("input_rejection", publications[0])

    def test_legacy_unverified_reference_not_propagated(self):
        self.config["publications"][0]["metadata"][
            "independent_reference"
        ] = {"extraction_engine": "unverified"}

        self.write_manifest()

        publications = load_recovery_manifest(self.manifest)

        self.assertNotIn(
            "independent_reference",
            publications[0]["document"].metadata,
        )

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
