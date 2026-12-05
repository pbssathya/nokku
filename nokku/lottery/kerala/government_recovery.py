"""Validation of pre-acquired Government recovery evidence."""

from dataclasses import dataclass
from datetime import date, datetime
import hashlib
import json
import re


DOMAIN = "games/chance/lottery/kerala"


class RecoveryEvidenceError(ValueError):
    """An explicitly rejected recovery evidence input."""


@dataclass(frozen=True)
class RecoveryValidation:
    document_sha256: str
    prize_sha256: str
    draw_code: str
    draw_date: date
    cutoff: date
    prize_tiers: int
    listed_entries: int


def validate_recovery_report(
    report: dict,
    *,
    document_sha256: str,
    prize_sha256: str,
    draw_code: str,
    draw_date: date,
    cutoff: date,
) -> RecoveryValidation:
    """Validate evidence without admitting it into the corpus."""

    if report["request"]["domain_path"] != DOMAIN:
        raise RecoveryEvidenceError("Unexpected Government domain")

    execution = report["execution"]

    if execution["status"] != "success":
        raise RecoveryEvidenceError("Unsuccessful ingestion")

    if execution["input_mode"] != "pre_acquired_document":
        raise RecoveryEvidenceError("Unexpected ingestion mode")

    raw = report["data"]["raw"]
    actual_document_hash = hashlib.sha256(raw).hexdigest()

    if actual_document_hash != document_sha256:
        raise RecoveryEvidenceError("Original document fingerprint mismatch")

    parsed = report["data"]["parsed"]

    actual_date = datetime.strptime(
        parsed["draw_date"], "%d/%m/%Y"
    ).date()

    if actual_date != draw_date:
        raise RecoveryEvidenceError("Draw date mismatch")

    if actual_date > cutoff:
        raise RecoveryEvidenceError("Draw exceeds historical cutoff")

    if not re.search(
        rf"(?<![A-Z0-9]){re.escape(draw_code)}(?![0-9])",
        parsed["lottery_name"],
        re.IGNORECASE,
    ):
        raise RecoveryEvidenceError("Draw code mismatch")

    normalized = []

    for tier in parsed["prize_tiers"]:
        text = " ".join(str(e) for e in tier["entries"])

        pattern = r"\b(?:[A-Z]{2}\s+\d{6}|\d{4})\b"

        entries = [
            " ".join(e.split())
            for e in re.findall(pattern, text)
        ]

        if not entries:
            raise RecoveryEvidenceError("Empty normalized prize tier")

        normalized.append([int(tier["amount"]), entries])

    if not normalized:
        raise RecoveryEvidenceError("No prize tiers found")

    actual_prize_hash = hashlib.sha256(
        json.dumps(
            normalized, separators=(",", ":")
        ).encode("utf-8")
    ).hexdigest()

    if actual_prize_hash != prize_sha256:
        raise RecoveryEvidenceError("Independent prize fingerprint mismatch")

    return RecoveryValidation(
        document_sha256=actual_document_hash,
        prize_sha256=actual_prize_hash,
        draw_code=draw_code,
        draw_date=actual_date,
        cutoff=cutoff,
        prize_tiers=len(normalized),
        listed_entries=sum(len(t[1]) for t in normalized),
    )


def recover_document(
    memory,
    document,
    *,
    document_sha256: str,
    prize_sha256: str,
    draw_code: str,
    draw_date: date,
    cutoff: date,
    ingest=None,
) -> dict:
    """Recover one independently validated publication.

    Sequential execution only. Canonical admission is excluded.
    """
    from dataclasses import asdict
    from collector.collect import ingest_document
    from cossse.adapters import DocumentIngestionAdapter
    from cossse.flow import Flow, Meaning, DispositionStatus
    from nokku.memory_flow import (
        preserve_meaning,
        discover_preserved_values,
    )

    if hashlib.sha256(document.content).hexdigest() != document_sha256:
        raise RecoveryEvidenceError("Original document fingerprint mismatch")

    if draw_date > cutoff:
        raise RecoveryEvidenceError("Draw exceeds historical cutoff")

    parameters = {
        "document_sha256": document_sha256,
        "prize_sha256": prize_sha256,
        "draw_code": draw_code,
        "draw_date": draw_date,
        "cutoff": cutoff,
    }

    discovery = discover_preserved_values(
        memory, requester="photosynthesis"
    )

    if discovery.status != "success":
        raise RuntimeError("Recovery Memory discovery incomplete")

    matches = []

    for value in discovery.values:
        body = value.get("body", {})

        if body.get("experience") != "government_recovery":
            raise RuntimeError("Unexpected recovery Memory content")

        validation = body.get("validation", {})

        if validation.get("document_sha256") != document_sha256:
            continue

        if body.get("admission_status") != "not_admitted":
            raise RuntimeError("Unexpected admission state")

        report = body["outcome"]
        checked = validate_recovery_report(report, **parameters)

        expected_validation = asdict(checked)
        expected_validation["draw_date"] = checked.draw_date.isoformat()
        expected_validation["cutoff"] = checked.cutoff.isoformat()

        if validation != expected_validation:
            raise RuntimeError("Conflicting preserved validation")

        if report["metadata"]["source_url"] != document.source_url:
            raise RuntimeError("Conflicting publication provenance")

        matches.append(value)

    if len(matches) > 1:
        raise RuntimeError("Duplicate recovery evidence detected")

    if matches:
        return {
            "status": "reused",
            "document_sha256": document_sha256,
            "admission_status": "not_admitted",
            "meaning_id": matches[0]["meaning_id"],
            "validation": matches[0]["body"]["validation"],
        }

    request = Meaning(body={
        "need": "ingest_document",
        "domain_path": DOMAIN,
        "document": document,
        "source": None,
        "store": False,
        "requester": "photosynthesis",
    })

    disposition = Flow().encounter(
        request,
        [DocumentIngestionAdapter(
            ingest_document if ingest is None else ingest
        )],
    )

    if (
        disposition.status != DispositionStatus.CLAIMED
        or len(disposition.feedback) != 1
    ):
        raise RuntimeError("Ingestion was not singly claimed")

    feedback = disposition.feedback[0]

    if feedback.caused_by != request.meaning_id:
        raise RuntimeError("Ingestion causal lineage mismatch")

    report = feedback.body["outcome"]

    if report["metadata"]["source_url"] != document.source_url:
        raise RecoveryEvidenceError("Publication provenance mismatch")

    checked = validate_recovery_report(report, **parameters)

    validation = asdict(checked)
    validation["draw_date"] = checked.draw_date.isoformat()
    validation["cutoff"] = checked.cutoff.isoformat()

    evidence = Meaning(
        body={
            "experience": "government_recovery",
            "admission_status": "not_admitted",
            "ingestion_meaning_id": feedback.meaning_id,
            "ingestion_request_id": request.meaning_id,
            "ingestion_feedback": feedback.body,
            "validation": validation,
            "outcome": report,
        },
        caused_by=feedback.meaning_id,
    )

    receipt = preserve_meaning(memory, evidence)

    if (
        receipt.status != "success"
        or not receipt.memory_id
        or not receipt.sha256
    ):
        raise RuntimeError("Recovery preservation not confirmed")

    return {
        "status": "preserved",
        "document_sha256": document_sha256,
        "admission_status": "not_admitted",
        "memory_id": receipt.memory_id,
        "memory_sha256": receipt.sha256,
        "meaning_id": evidence.meaning_id,
        "validation": validation,
    }


def recover_batch(memory, publications, *, ingest=None) -> dict:
    """Recover publications sequentially with truthful receipts.

    Invalid evidence is isolated. Unexpected infrastructure
    failures stop the batch. Canonical admission is excluded.
    """
    results = []
    stopped = False
    attempted = 0

    publications = list(publications)

    for index, publication in enumerate(publications):
        attempted += 1

        try:
            result = recover_document(
                memory,
                publication["document"],
                document_sha256=publication["document_sha256"],
                prize_sha256=publication["prize_sha256"],
                draw_code=publication["draw_code"],
                draw_date=publication["draw_date"],
                cutoff=publication["cutoff"],
                ingest=ingest,
            )

        except RecoveryEvidenceError as exc:
            result = {
                "status": "rejected",
                "error": str(exc),
                "admission_status": "not_admitted",
            }

        except Exception as exc:
            result = {
                "status": "failed",
                "error": str(exc),
                "error_type": type(exc).__name__,
                "admission_status": "not_admitted",
            }
            stopped = True

        results.append({
            "index": index,
            "draw_code": publication.get("draw_code"),
            **result,
        })

        if stopped:
            break

    counts = {
        status: sum(
            result["status"] == status
            for result in results
        )
        for status in (
            "preserved", "reused", "rejected", "failed"
        )
    }

    return {
        "status": (
            "failed" if stopped
            else "partial" if counts["rejected"]
            else "success"
        ),
        "submitted": len(publications),
        "attempted": attempted,
        "unattempted": len(publications) - attempted,
        "stopped": stopped,
        **counts,
        "canonical_admissions": 0,
        "results": results,
    }


def load_recovery_manifest(manifest_path):
    """Load externally configured Government recovery inputs."""
    from pathlib import Path
    from uuid import uuid4
    from collector.contracts.document import Document

    path = Path(manifest_path).expanduser().resolve()
    manifest = json.loads(path.read_text(encoding="utf-8"))

    if manifest["schema_version"] != 1:
        raise ValueError("Unsupported recovery manifest version")

    cutoff = date.fromisoformat(manifest["cutoff"])
    publications = []

    for item in manifest["publications"]:
        pdf = Path(item["path"]).expanduser()

        if not pdf.is_absolute():
            pdf = path.parent / pdf

        retrieved_at = datetime.fromisoformat(
            item["retrieved_at"]
        )

        if retrieved_at.utcoffset() is None:
            raise ValueError(
                "Acquisition timestamp requires timezone"
            )

        draw_date = date.fromisoformat(item["draw_date"])
        raw = pdf.read_bytes()

        metadata = dict(item["metadata"])

        metadata["original_filename"] = pdf.name
        metadata["sha256"] = item["document_sha256"]
        metadata["draw_code"] = item["draw_code"]
        metadata["draw_serial"] = None
        metadata["document_id_basis"] = (
            "assigned during manifest recovery"
        )

        document = Document(
            id=f"doc_{uuid4().hex}",
            source_url=item["source_url"],
            retrieved_at=retrieved_at,
            content=raw,
            run_id=item["acquisition_run_id"],
            connector_id=item["connector_id"],
            content_type="application/pdf",
            metadata=metadata,
        )

        publications.append({
            "document": document,
            "document_sha256": item["document_sha256"],
            "prize_sha256": item["prize_sha256"],
            "draw_code": item["draw_code"],
            "draw_date": draw_date,
            "cutoff": cutoff,
        })

    return publications


def main(argv=None):
    """Execute manifest-driven recovery with an external receipt."""
    import argparse
    import os
    import tempfile
    from pathlib import Path
    from cossse.memory import Memory

    parser = argparse.ArgumentParser(
        description="Recover pre-acquired Government publications"
    )

    parser.add_argument("--manifest", required=True)
    parser.add_argument("--memory", required=True)
    parser.add_argument("--receipt", required=True)

    args = parser.parse_args(argv)

    manifest_path = Path(args.manifest).expanduser().resolve()
    memory_path = Path(args.memory).expanduser().resolve()
    receipt_path = Path(args.receipt).expanduser().resolve()

    if len({manifest_path, memory_path, receipt_path}) != 3:
        parser.error("Manifest, Memory and receipt must be distinct")

    if receipt_path.exists():
        parser.error("Receipt destination already exists")

    if not receipt_path.parent.is_dir():
        parser.error("Receipt directory does not exist")

    publications = load_recovery_manifest(manifest_path)

    memory_path.parent.mkdir(parents=True, exist_ok=True)

    memory = Memory(memory_path)

    try:
        result = recover_batch(memory, publications)
    finally:
        memory.close()

    result["manifest"] = str(manifest_path)
    result["memory"] = str(memory_path)

    temporary_path = None

    try:
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            dir=receipt_path.parent,
            delete=False,
        ) as temporary:
            temporary_path = Path(temporary.name)

            json.dump(result, temporary, indent=2)
            temporary.flush()
            os.fsync(temporary.fileno())

        os.link(temporary_path, receipt_path)
    finally:
        if temporary_path is not None:
            temporary_path.unlink(missing_ok=True)

    print(json.dumps(result, indent=2))

    return {
        "success": 0,
        "partial": 1,
        "failed": 2,
    }[result["status"]]


if __name__ == "__main__":
    raise SystemExit(main())
