"""Independent Government PDF reference regression tests."""

import hashlib
import importlib.util
import json
import unittest

from contextlib import redirect_stdout, redirect_stderr
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch


PYPDF_AVAILABLE = importlib.util.find_spec("pypdf") is not None


@unittest.skipUnless(
    PYPDF_AVAILABLE,
    "Independent validation environment required",
)
class GovernmentPDFReferenceTests(unittest.TestCase):

    def setUp(self):
        from tools import validate_kerala_government_pdf

        self.validator = validate_kerala_government_pdf

        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)

        self.root = Path(directory.name)
        self.pdf = self.root / "sample.pdf"
        self.output = self.root / "reference.json"

        self.raw = b"synthetic-document-fixture"
        self.pdf.write_bytes(self.raw)

        self.text = (
            "1st Prize Rs :10000000/- 1) PE 123456 (TEST)\n"
            "4th Prize Rs :5000/- 0007 0123\n"
            "The prize winners are advised"
        )

    def generate(self, text=None):
        with patch.object(self.validator, "PdfReader") as reader:
            page = reader.return_value.pages
            from unittest.mock import Mock

            fixture = Mock()
            fixture.extract_text.return_value = (
                self.text if text is None else text
            )

            reader.return_value.pages = [fixture]

            return self.validator.generate_reference(self.pdf)

    def test_document_fingerprint(self):
        result = self.generate()

        self.assertEqual(
            result["document_sha256"],
            hashlib.sha256(self.raw).hexdigest(),
        )

    def test_ordered_prize_fingerprint(self):
        result = self.generate()

        normalized = [
            [10000000, ["PE 123456"]],
            [5000, ["0007", "0123"]],
        ]

        expected = hashlib.sha256(
            json.dumps(
                normalized, separators=(",", ":")
            ).encode("utf-8")
        ).hexdigest()

        self.assertEqual(result["prize_sha256"], expected)
        self.assertEqual(result["listed_entries"], 3)

    def test_missing_boundary_rejected(self):
        with self.assertRaisesRegex(
            ValueError, "Government prize boundary"
        ):
            self.generate("1st Prize Rs :5000/- 0123")

    def test_missing_headings_rejected(self):
        with self.assertRaisesRegex(
            ValueError, "No recognised prize headings"
        ):
            self.generate("The prize winners are advised")

    def test_empty_tier_rejected(self):
        with self.assertRaisesRegex(
            ValueError, "Empty prize tier"
        ):
            self.generate(
                "1st Prize Rs :5000/-\n"
                "The prize winners are advised"
            )

    def test_individual_failure_isolation(self):
        result = self.generate()

        with patch.object(
            self.validator,
            "generate_reference",
            side_effect=[
                result,
                FileNotFoundError("Missing document"),
                result,
            ],
        ):
            with redirect_stdout(StringIO()):
                code = self.validator.main([
                    str(self.pdf),
                    "missing.pdf",
                    str(self.pdf),
                    "--output", str(self.output),
                ])

        receipt = json.loads(self.output.read_text())

        self.assertEqual(code, 1)
        self.assertEqual(receipt["submitted"], 3)
        self.assertEqual(receipt["references_generated"], 2)
        self.assertEqual(receipt["failed"], 1)

    def test_output_overwrite_protection(self):
        self.output.write_text("original evidence")

        with redirect_stderr(StringIO()):
            with self.assertRaises(SystemExit):
                self.validator.main([
                    str(self.pdf),
                    "--output", str(self.output),
                ])

        self.assertEqual(
            self.output.read_text(), "original evidence"
        )


if __name__ == "__main__":
    unittest.main()
