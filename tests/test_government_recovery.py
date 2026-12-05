"""Regression tests for Government recovery validation."""

import hashlib
import json
import unittest
from datetime import date

from nokku.lottery.kerala.government_recovery import (
    DOMAIN,
    validate_recovery_report,
)


class GovernmentRecoveryTests(unittest.TestCase):

    def setUp(self):
        raw = b"synthetic-government-validation-fixture"

        normalized = [
            [10000000, ["PE 123456"]],
            [5000, ["PA 123456", "PB 123456"]],
            [500, ["0007", "0123", "9876"]],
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
                            "label": "Cons Prize",
                            "amount": "5000",
                            "entries": ["PA 123456 PB 123456"],
                        },
                        {
                            "label": "7th Prize",
                            "amount": "500",
                            "entries": ["0007 0123 9876"],
                        },
                    ],
                },
            },
        }

    def validate(self, **overrides):
        return validate_recovery_report(
            self.report,
            **{**self.parameters, **overrides},
        )

    def test_valid_evidence(self):
        result = self.validate()
        self.assertEqual(result.prize_tiers, 3)
        self.assertEqual(result.listed_entries, 6)
        self.assertEqual(
            result.prize_sha256,
            self.parameters["prize_sha256"],
        )

    def test_wrong_document_hash(self):
        with self.assertRaisesRegex(
            ValueError, "Original document fingerprint mismatch"
        ):
            self.validate(document_sha256="0" * 64)

    def test_wrong_prize_hash(self):
        with self.assertRaisesRegex(
            ValueError, "Independent prize fingerprint mismatch"
        ):
            self.validate(prize_sha256="0" * 64)

    def test_wrong_draw_code(self):
        with self.assertRaisesRegex(ValueError, "Draw code mismatch"):
            self.validate(draw_code="KN-642")

    def test_wrong_draw_date(self):
        with self.assertRaisesRegex(ValueError, "Draw date mismatch"):
            self.validate(draw_date=date(2026, 9, 18))

    def test_cutoff(self):
        with self.assertRaisesRegex(
            ValueError, "Draw exceeds historical cutoff"
        ):
            self.validate(cutoff=date(2026, 9, 16))

    def test_failed_ingestion(self):
        self.report["execution"]["status"] = "failed"
        with self.assertRaisesRegex(
            ValueError, "Unsuccessful ingestion"
        ):
            self.validate()

    def test_wrong_domain(self):
        self.report["request"]["domain_path"] = "unrelated/domain"
        with self.assertRaisesRegex(
            ValueError, "Unexpected Government domain"
        ):
            self.validate()

    def test_wrong_ingestion_mode(self):
        self.report["execution"]["input_mode"] = "connector_retrieval"
        with self.assertRaisesRegex(
            ValueError, "Unexpected ingestion mode"
        ):
            self.validate()

    def test_altered_ordering(self):
        self.report["data"]["parsed"]["prize_tiers"][2]["entries"] = [
            "0123 0007 9876"
        ]
        with self.assertRaisesRegex(
            ValueError, "Independent prize fingerprint mismatch"
        ):
            self.validate()

    def test_lost_leading_zeros(self):
        self.report["data"]["parsed"]["prize_tiers"][2]["entries"] = [
            "7 0123 9876"
        ]
        with self.assertRaisesRegex(
            ValueError, "Independent prize fingerprint mismatch"
        ):
            self.validate()


class GovernmentPrizeFormatTests(unittest.TestCase):

    setUp = GovernmentRecoveryTests.setUp
    validate = GovernmentRecoveryTests.validate

    def check_format(self, label, text, expected):
        self.report["data"]["parsed"]["prize_tiers"] = [
            {
                "label": label,
                "amount": "5000",
                "entries": [text],
            }
        ]

        normalized = [[5000, expected]]

        fingerprint = hashlib.sha256(
            json.dumps(
                normalized, separators=(",", ":")
            ).encode("utf-8")
        ).hexdigest()

        result = self.validate(prize_sha256=fingerprint)
        self.assertEqual(result.listed_entries, len(expected))

    def test_bumper_fourth_prize(self):
        self.check_format(
            "4th Prize",
            "1) JA 312845 (GURUVAYOOR)",
            ["JA 312845"],
        )

    def test_bumper_fifth_prize(self):
        self.check_format(
            "5th Prize",
            "1) JA 730208 (CHITTUR)",
            ["JA 730208"],
        )

    def test_weekly_fourth_prize(self):
        self.check_format(
            "4th Prize",
            "0463 0696",
            ["0463", "0696"],
        )

    def test_weekly_fifth_prize(self):
        self.check_format(
            "5th Prize",
            "0000 0081",
            ["0000", "0081"],
        )

    def test_multiple_full_tickets(self):
        self.check_format(
            "Cons Prize",
            "JA 234427 JB 234427",
            ["JA 234427", "JB 234427"],
        )




if __name__ == "__main__":
    unittest.main()
