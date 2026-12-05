"""Independent Government PDF evidence validation."""

import argparse
import hashlib
import json
import re

from io import BytesIO
from pathlib import Path
from datetime import datetime, timezone

import pypdf
from pypdf import PdfReader


HEADING = re.compile(
    r"^\s*((?:Cons(?:olation)?|\d+(?:st|nd|rd|th))"
    r"\s+Prize)\s*-?\s*Rs\.?\s*:?\s*"
    r"([\d,]+)\s*/\s*-?",
    re.IGNORECASE | re.MULTILINE,
)

TICKET = re.compile(
    r"\b(?:[A-Z]{2}\s+\d{6}|\d{4})\b"
)


def generate_reference(pdf):
    """Generate independent prize evidence from original PDF bytes."""

    pdf = Path(pdf).expanduser().resolve()
    raw = pdf.read_bytes()
    reader = PdfReader(BytesIO(raw))

    lines = []

    for page in reader.pages:
        text = page.extract_text() or ""

        for line in text.splitlines():
            line = line.strip()

            if re.search(
                r"\d{2}/\d{2}/\d{4}\s+\d{2}:\d{2}:\d{2}",
                line,
            ):
                continue

            if "Modernization & IT Software Division" in line:
                continue

            if re.match(r"^Page\s+\d+", line):
                continue

            lines.append(line)

    text = "\n".join(lines)

    boundary = re.search(
        r"(?:The\s+)?prize winners are advised",
        text,
        re.IGNORECASE,
    )

    if boundary is None:
        raise ValueError("Government prize boundary not recognised")

    text = text[:boundary.start()]

    headings = list(HEADING.finditer(text))

    if not headings:
        raise ValueError("No recognised prize headings")

    normalized = []
    tiers = []

    for i, match in enumerate(headings):
        end = (
            headings[i + 1].start()
            if i + 1 < len(headings)
            else len(text)
        )

        entries = [
            " ".join(value.split())
            for value in TICKET.findall(
                text[match.end():end]
            )
        ]

        if not entries:
            raise ValueError(
                f"Empty prize tier: {match.group(1)}"
            )

        amount = int(match.group(2).replace(",", ""))

        normalized.append([amount, entries])

        tiers.append({
            "label": " ".join(match.group(1).split()),
            "amount": amount,
            "listed_entries": len(entries),
        })

    fingerprint = hashlib.sha256(
        json.dumps(
            normalized, separators=(",", ":")
        ).encode("utf-8")
    ).hexdigest()

    return {
        "status": "reference_generated",
        "path": str(pdf),
        "document_sha256": hashlib.sha256(raw).hexdigest(),
        "prize_sha256": fingerprint,
        "pages": len(reader.pages),
        "size_bytes": len(raw),
        "prize_tiers": len(tiers),
        "listed_entries": sum(
            tier["listed_entries"] for tier in tiers
        ),
        "tiers": tiers,
        "extraction_engine": "pypdf",
        "extraction_version": pypdf.__version__,
        "normalisation_version": 1,
    }


def main(argv=None):
    parser = argparse.ArgumentParser(
        description="Generate independent PDF prize references"
    )

    parser.add_argument("pdfs", nargs="+")
    parser.add_argument("--output", required=True)

    args = parser.parse_args(argv)

    output = Path(args.output).expanduser().resolve()

    if output.exists():
        parser.error("Output already exists")

    if not output.parent.is_dir():
        parser.error("Output directory does not exist")

    results = []

    for pdf in args.pdfs:
        try:
            result = generate_reference(pdf)
        except Exception as exc:
            result = {
                "status": "failed",
                "path": str(Path(pdf).expanduser()),
                "error_type": type(exc).__name__,
                "error": str(exc),
            }

        results.append(result)

    succeeded = sum(
        item["status"] == "reference_generated"
        for item in results
    )

    receipt = {
        "schema_version": 1,
        "generated_at": datetime.now(
            timezone.utc
        ).isoformat(),
        "submitted": len(results),
        "references_generated": succeeded,
        "failed": len(results) - succeeded,
        "results": results,
    }

    with output.open("x", encoding="utf-8") as f:
        json.dump(receipt, f, indent=2)

    print(json.dumps(receipt, indent=2))

    return 0 if succeeded == len(results) else 1


if __name__ == "__main__":
    raise SystemExit(main())
