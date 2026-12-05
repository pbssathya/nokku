"""Regression tests for durable Government evidence recovery."""

import hashlib
import json
import unittest

from copy import deepcopy
from datetime import date, datetime, timezone
from pathlib import Path
from tempfile import TemporaryDirectory

from collector.contracts.document import Document
from cossse.memory import Memory

from nokku.memory_flow import discover_preserved_values
from nokku.lottery.kerala.government_recovery import (
    DOMAIN,
    recover_document,
)


class GovernmentRecoveryMemoryTests(unittest.TestCase):

    def setUp(self):
        self.directory = TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)

        self.path = Path(self.directory.name) / "recovery.sqlite"
        self.memory = Memory(self.path)
        self.addCleanup(lambda: self.memory.close())

        self.calls = 0
        raw = b"synthetic-government-recovery-document"

        self.document = Document(
            id="test-document",
            source_url="https://example.invalid/publication",
            retrieved_at=datetime.now(timezone.utc),
            content=raw,
            run_id="test-acquisition",
            connector_id="test-connector",
            content_type="application/pdf",
        )

        normalized = [
            [10000000, ["PE 123456"]],
            [500, ["0007", "0123"]],
        ]

        self.parameters = {
            "document_sha256": hashlib.sha256(raw).hexdigest(),
            "prize_sha256": hashlib.sha256(
                json.dumps(
                    normalized, separators=(",", ":")
                ).encode("utf-8")
            ).hexdigest(),
            "draw_code": "KN-641",
            "draw_date": date(2026, 9, 17),
            "cutoff": date(2026, 11, 28),
        }

        self.report = {
            "request": {
                "domain_path": DOMAIN,
                "source": None,
            },
            "execution": {
                "status": "success",
                "input_mode": "pre_acquired_document",
            },
            "metadata": {
                "source_url": self.document.source_url,
            },
            "data": {
                "raw": raw,
                "parsed": {
                    "lottery_name":
                        "KARUNYA PLUS LOTTERY NO.KN-641st DRAW",
                    "draw_date": "17/09/2026",
                    "prize_tiers": [
                        {
                            "label": "1st Prize",
                            "amount": "10000000",
                            "entries": ["1) PE 123456"],
                        },
                        {
                            "label": "7th Prize",
                            "amount": "500",
                            "entries": ["0007 0123"],
                        },
                    ],
                },
            },
        }

    def ingest(self, domain, document, **kwargs):
        self.calls += 1
        self.assertEqual(domain, DOMAIN)
        self.assertIs(document, self.document)
        self.assertIsNone(kwargs["source"])
        self.assertFalse(kwargs["store"])
        return deepcopy(self.report)

    def recover(self, **overrides):
        return recover_document(
            self.memory,
            self.document,
            ingest=self.ingest,
            **{**self.parameters, **overrides},
        )

    def test_preservation(self):
        result = self.recover()

        self.assertEqual(result["status"], "preserved")
        self.assertEqual(
            result["admission_status"], "not_admitted"
        )
        self.assertTrue(result["memory_id"])
        self.assertTrue(result["memory_sha256"])
        self.assertEqual(self.calls, 1)
        self.assertEqual(len(self.memory.receipts()), 1)

    def test_complete_evidence_recall(self):
        self.recover()

        discovery = discover_preserved_values(self.memory)

        self.assertEqual(discovery.status, "success")
        self.assertEqual(len(discovery.values), 1)

        value = discovery.values[0]
        body = value["body"]

        self.assertEqual(body["outcome"], self.report)
        self.assertEqual(
            body["outcome"]["data"]["raw"],
            self.document.content,
        )
        self.assertEqual(
            value["caused_by"],
            body["ingestion_meaning_id"],
        )
        self.assertEqual(
            body["ingestion_feedback"]["outcome"],
            self.report,
        )

    def test_duplicate_reuse(self):
        first = self.recover()
        second = self.recover()

        self.assertEqual(second["status"], "reused")
        self.assertEqual(
            first["meaning_id"], second["meaning_id"]
        )
        self.assertEqual(self.calls, 1)
        self.assertEqual(len(self.memory.receipts()), 1)

    def test_memory_reopen(self):
        first = self.recover()

        self.memory.close()
        self.memory = Memory(self.path)

        second = self.recover()

        self.assertEqual(second["status"], "reused")
        self.assertEqual(
            first["meaning_id"], second["meaning_id"]
        )
        self.assertEqual(self.calls, 1)
        self.assertEqual(len(self.memory.receipts()), 1)

    def test_conflicting_reference(self):
        self.recover()

        with self.assertRaises(ValueError):
            self.recover(prize_sha256="0" * 64)

        self.assertEqual(self.calls, 1)
        self.assertEqual(len(self.memory.receipts()), 1)

    def test_conflicting_source_url(self):
        self.recover()

        self.document.source_url = (
            "https://example.invalid/different-publication"
        )

        with self.assertRaisesRegex(
            RuntimeError, "Conflicting publication provenance"
        ):
            self.recover()

        self.assertEqual(self.calls, 1)
        self.assertEqual(len(self.memory.receipts()), 1)

    def test_invalid_document(self):
        with self.assertRaisesRegex(
            ValueError, "Original document fingerprint mismatch"
        ):
            self.recover(document_sha256="0" * 64)

        self.assertEqual(self.calls, 0)
        self.assertEqual(len(self.memory.receipts()), 0)

    def test_cutoff_before_ingestion(self):
        with self.assertRaisesRegex(
            ValueError, "Draw exceeds historical cutoff"
        ):
            self.recover(cutoff=date(2026, 9, 16))

        self.assertEqual(self.calls, 0)
        self.assertEqual(len(self.memory.receipts()), 0)

    def test_failed_ingestion_not_preserved(self):
        self.report["execution"]["status"] = "failed"

        with self.assertRaisesRegex(
            ValueError, "Unsuccessful ingestion"
        ):
            self.recover()

        self.assertEqual(self.calls, 1)
        self.assertEqual(len(self.memory.receipts()), 0)


class GovernmentRecoveryBatchTests(unittest.TestCase):

    setUp = GovernmentRecoveryMemoryTests.setUp
    ingest = GovernmentRecoveryMemoryTests.ingest

    def publication(self, **overrides):
        return {
            "document": self.document,
            **self.parameters,
            **overrides,
        }

    def batch(self, publications, ingest=None):
        from nokku.lottery.kerala.government_recovery import (
            recover_batch,
        )

        return recover_batch(
            self.memory,
            publications,
            ingest=self.ingest if ingest is None else ingest,
        )

    def test_empty_batch(self):
        result = self.batch([])

        self.assertEqual(result["status"], "success")
        self.assertEqual(result["submitted"], 0)
        self.assertEqual(result["attempted"], 0)
        self.assertEqual(self.calls, 0)

    def test_valid_batch(self):
        result = self.batch([self.publication()])

        self.assertEqual(result["status"], "success")
        self.assertEqual(result["preserved"], 1)
        self.assertEqual(result["canonical_admissions"], 0)
        self.assertEqual(self.calls, 1)

    def test_duplicate_batch(self):
        result = self.batch([
            self.publication(),
            self.publication(),
        ])

        self.assertEqual(result["status"], "success")
        self.assertEqual(result["preserved"], 1)
        self.assertEqual(result["reused"], 1)
        self.assertEqual(self.calls, 1)
        self.assertEqual(len(self.memory.receipts()), 1)

    def test_rejection_isolation(self):
        result = self.batch([
            self.publication(document_sha256="0" * 64),
            self.publication(),
        ])

        self.assertEqual(result["status"], "partial")
        self.assertEqual(result["rejected"], 1)
        self.assertEqual(result["preserved"], 1)
        self.assertEqual(result["attempted"], 2)
        self.assertFalse(result["stopped"])
        self.assertEqual(self.calls, 1)

    def test_cutoff_isolation(self):
        result = self.batch([
            self.publication(cutoff=date(2026, 9, 16)),
            self.publication(),
        ])

        self.assertEqual(result["status"], "partial")
        self.assertEqual(result["rejected"], 1)
        self.assertEqual(result["preserved"], 1)

    def test_infrastructure_failure_stops_batch(self):
        from unittest.mock import patch

        with patch(
            "nokku.memory_flow.discover_preserved_values",
            side_effect=RuntimeError("Memory unavailable"),
        ):
            result = self.batch([
                self.publication(),
                self.publication(),
            ])

        self.assertEqual(result["status"], "failed")
        self.assertTrue(result["stopped"])
        self.assertEqual(result["failed"], 1)
        self.assertEqual(result["attempted"], 1)
        self.assertEqual(result["unattempted"], 1)
        self.assertEqual(self.calls, 0)

    def test_unexpected_value_error_stops_batch(self):
        from unittest.mock import patch

        with patch(
            "nokku.memory_flow.discover_preserved_values",
            side_effect=ValueError("Unexpected infrastructure error"),
        ):
            result = self.batch([
                self.publication(),
                self.publication(),
            ])

        self.assertEqual(result["status"], "failed")
        self.assertEqual(result["failed"], 1)
        self.assertEqual(result["rejected"], 0)
        self.assertEqual(result["unattempted"], 1)
        self.assertTrue(result["stopped"])

    def test_preserved_provenance_conflict_stops_batch(self):
        first = self.batch([self.publication()])
        self.assertEqual(first["preserved"], 1)

        self.document.source_url = (
            "https://example.invalid/conflicting-publication"
        )

        result = self.batch([
            self.publication(),
            self.publication(),
        ])

        self.assertEqual(result["status"], "failed")
        self.assertEqual(result["failed"], 1)
        self.assertEqual(result["rejected"], 0)
        self.assertEqual(result["unattempted"], 1)
        self.assertEqual(self.calls, 1)
        self.assertEqual(len(self.memory.receipts()), 1)

    def test_receipt_accounting(self):
        result = self.batch([
            self.publication(),
            self.publication(),
            self.publication(prize_sha256="0" * 64),
        ])

        total = sum(result[key] for key in (
            "preserved", "reused", "rejected", "failed"
        ))

        self.assertEqual(total, result["attempted"])
        self.assertEqual(
            result["submitted"],
            result["attempted"] + result["unattempted"],
        )
        self.assertEqual(result["canonical_admissions"], 0)
        self.assertEqual(len(result["results"]), total)




class GovernmentRecoveryIntegrityTests(unittest.TestCase):

    def test_conflicting_publication_identity(self):
        from dataclasses import replace
        import hashlib

        fixture = GovernmentRecoveryMemoryTests()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)

        fixture.recover()

        from nokku.lottery.kerala.government_recovery import (
            recover_document,
        )

        from nokku.memory_flow import discover_preserved_values

        discovery = discover_preserved_values(
            fixture.memory, requester="photosynthesis"
        )

        validation = discovery.values[0]["body"]["validation"]

        document = replace(
            fixture.document,
            content=b"different-publication-bytes",
        )

        with self.assertRaisesRegex(
            RuntimeError, "Conflicting publication identity"
        ):
            recover_document(
                fixture.memory,
                document,
                document_sha256=hashlib.sha256(
                    document.content
                ).hexdigest(),
                prize_sha256=validation["prize_sha256"],
                draw_code=validation["draw_code"],
                draw_date=date.fromisoformat(
                    validation["draw_date"]
                ),
                cutoff=date.fromisoformat(
                    validation["cutoff"]
                ),
                ingest=fixture.ingest,
            )

        self.assertEqual(len(fixture.memory.receipts()), 1)


    def test_corrupted_preserved_evidence_stops_recovery(self):
        from copy import deepcopy
        from dataclasses import replace
        from unittest.mock import patch
        from nokku.memory_flow import discover_preserved_values

        fixture = GovernmentRecoveryMemoryTests()
        fixture.setUp()
        self.addCleanup(fixture.doCleanups)

        fixture.recover()

        discovery = discover_preserved_values(
            fixture.memory, requester="photosynthesis"
        )

        values = deepcopy(discovery.values)

        values[0]["body"]["validation"]["prize_sha256"] = (
            "0" * 64
        )

        corrupted = replace(discovery, values=values)

        with patch(
            "nokku.memory_flow.discover_preserved_values",
            return_value=corrupted,
        ):
            with self.assertRaisesRegex(
                RuntimeError, "Preserved evidence integrity failure"
            ):
                fixture.recover()

        self.assertEqual(len(fixture.memory.receipts()), 1)


class GovernmentRecoveryReceiptLineageTests(unittest.TestCase):

    def setUp(self):
        self.fixture = GovernmentRecoveryMemoryTests()
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)

    def test_reuse_retains_original_memory_receipt(self):
        original = self.fixture.recover()
        reused = self.fixture.recover()

        self.assertEqual(original["status"], "preserved")
        self.assertEqual(reused["status"], "reused")

        for field in (
            "memory_id",
            "memory_sha256",
            "meaning_id",
        ):
            self.assertEqual(
                reused[field], original[field]
            )

        self.assertEqual(
            len(self.fixture.memory.receipts()), 1
        )

    def test_incomplete_identity_mapping_stops_reuse(self):
        from dataclasses import replace
        from unittest.mock import patch
        from nokku.memory_flow import discover_preserved_values

        self.fixture.recover()

        discovery = discover_preserved_values(
            self.fixture.memory,
            requester="photosynthesis",
        )

        incomplete = replace(
            discovery,
            attempted_memory_ids=(),
        )

        with patch(
            "nokku.memory_flow.discover_preserved_values",
            return_value=incomplete,
        ):
            with self.assertRaisesRegex(
                RuntimeError,
                "Incomplete Memory identity mapping",
            ):
                self.fixture.recover()

    def test_missing_original_receipt_stops_reuse(self):
        from unittest.mock import patch
        from nokku.memory_flow import discover_preserved_values

        self.fixture.recover()

        discovery = discover_preserved_values(
            self.fixture.memory,
            requester="photosynthesis",
        )

        with patch(
            "nokku.memory_flow.discover_preserved_values",
            return_value=discovery,
        ):
            with patch.object(
                type(self.fixture.memory),
                "receipts",
                return_value=(),
            ):
                with self.assertRaisesRegex(
                    RuntimeError,
                    "Original Memory receipt unavailable",
                ):
                    self.fixture.recover()


if __name__ == "__main__":
    unittest.main()
