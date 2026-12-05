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

        if body.get("admission_status") != "not_admitted":
            raise RuntimeError("Unexpected admission state")

        report = body["outcome"]

        # Verify preserved evidence against its own reference
        # before comparing it with the incoming publication.
        try:
            stored_parameters = {
                "document_sha256": validation["document_sha256"],
                "prize_sha256": validation["prize_sha256"],
                "draw_code": validation["draw_code"],
                "draw_date": date.fromisoformat(
                    validation["draw_date"]
                ),
                "cutoff": date.fromisoformat(
                    validation["cutoff"]
                ),
            }

            stored_checked = validate_recovery_report(
                report, **stored_parameters
            )

            stored_validation = asdict(stored_checked)
            stored_validation["draw_date"] = (
                stored_checked.draw_date.isoformat()
            )
            stored_validation["cutoff"] = (
                stored_checked.cutoff.isoformat()
            )

            if validation != stored_validation:
                raise ValueError(
                    "Preserved validation metadata mismatch"
                )

        except (KeyError, TypeError, ValueError) as exc:
            raise RuntimeError(
                "Preserved evidence integrity failure"
            ) from exc

        if validation["document_sha256"] != document_sha256:
            same_identity = (
                validation["draw_code"].strip().upper()
                == draw_code.strip().upper()
                and validation["draw_date"]
                == draw_date.isoformat()
            )

            if same_identity:
                raise RuntimeError(
                    "Conflicting publication identity: "
                    "different document fingerprints"
                )

            continue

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
        # A complete discovery guarantees corresponding
        # attempted IDs and successfully recalled values.
        discovered_ids = discovery.attempted_memory_ids

        if (
            discovery.failures
            or discovery.uncertainty
            or len(discovered_ids) != len(discovery.values)
            or len(discovered_ids)
            != discovery.discovered_receipt_count
            or len(set(discovered_ids)) != len(discovered_ids)
        ):
            raise RuntimeError(
                "Incomplete Memory identity mapping"
            )

        target_meaning_id = matches[0]["meaning_id"]

        matching_ids = [
            memory_id
            for memory_id, value in zip(
                discovered_ids, discovery.values
            )
            if value.get("meaning_id") == target_meaning_id
        ]

        if len(matching_ids) != 1:
            raise RuntimeError(
                "Ambiguous preserved Meaning identity"
            )

        memory_id = matching_ids[0]

        original_receipts = [
            receipt
            for receipt in memory.receipts()
            if receipt.memory_id == memory_id
        ]

        if len(original_receipts) != 1:
            raise RuntimeError(
                "Original Memory receipt unavailable"
            )

        original_receipt = original_receipts[0]

        if not re.fullmatch(
            r"[0-9a-f]{64}", original_receipt.sha256
        ):
            raise RuntimeError(
                "Invalid original Memory fingerprint"
            )

        return {
            "status": "reused",
            "document_sha256": document_sha256,
            "admission_status": "not_admitted",
            "memory_id": original_receipt.memory_id,
            "memory_sha256": original_receipt.sha256,
            "meaning_id": target_meaning_id,
            "validation": matches[0]["body"]["validation"],
            "independent_reference": document.metadata.get(
                "independent_reference"
            ),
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
            "independent_reference": document.metadata.get(
                "independent_reference"
            ),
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
        "independent_reference": document.metadata.get(
            "independent_reference"
        ),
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
            if "input_rejection" in publication:
                rejection = publication["input_rejection"]
                raise RecoveryEvidenceError(
                    f'{rejection["error_type"]}: '
                    f'{rejection["error"]}'
                )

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


def verify_reference_receipt(
    receipt_path,
    *,
    document_sha256,
    prize_sha256,
    receipt_sha256,
):
    """Bind recovery inputs to independent reference evidence."""

    from pathlib import Path

    path = Path(receipt_path).expanduser().resolve()
    raw = path.read_bytes()

    actual_hash = hashlib.sha256(raw).hexdigest()

    if actual_hash != receipt_sha256:
        raise RecoveryEvidenceError(
            "Independent reference receipt fingerprint mismatch"
        )

    receipt = json.loads(raw.decode("utf-8"))

    if receipt.get("schema_version") != 1:
        raise RecoveryEvidenceError(
            "Unsupported independent reference schema"
        )

    matches = [
        item
        for item in receipt["results"]
        if item.get("status") == "reference_generated"
        and item.get("document_sha256") == document_sha256
    ]

    if len(matches) != 1:
        raise RecoveryEvidenceError(
            "Independent document reference unavailable or ambiguous"
        )

    reference = matches[0]

    if reference.get("prize_sha256") != prize_sha256:
        raise RecoveryEvidenceError(
            "Independent reference prize fingerprint mismatch"
        )

    if reference.get("extraction_engine") != "pypdf":
        raise RecoveryEvidenceError(
            "Unrecognised independent extraction engine"
        )

    if not reference.get("extraction_version"):
        raise RecoveryEvidenceError(
            "Missing independent extraction version"
        )

    if reference.get("normalisation_version") != 1:
        raise RecoveryEvidenceError(
            "Unsupported reference normalisation version"
        )

    generated_at = datetime.fromisoformat(
        receipt["generated_at"]
    )

    if generated_at.utcoffset() is None:
        raise RecoveryEvidenceError(
            "Reference generation timestamp requires timezone"
        )

    return {
        "receipt_path": str(path),
        "receipt_sha256": actual_hash,
        "document_sha256": document_sha256,
        "prize_sha256": prize_sha256,
        "extraction_engine": reference["extraction_engine"],
        "extraction_version": reference["extraction_version"],
        "normalisation_version": reference["normalisation_version"],
        "generated_at": generated_at.isoformat(),
    }


def load_recovery_manifest(
    manifest_path, *, resilient=False, manifest_bytes=None
):
    """Load externally configured Government recovery inputs."""
    from pathlib import Path
    from uuid import uuid4
    from collector.contracts.document import Document

    path = Path(manifest_path).expanduser().resolve()
    if manifest_bytes is None:
        manifest_bytes = path.read_bytes()

    manifest = json.loads(manifest_bytes.decode("utf-8"))

    schema_version = manifest["schema_version"]

    if type(schema_version) is not int or schema_version not in (1, 2):
        raise ValueError("Unsupported recovery manifest version")

    cutoff = date.fromisoformat(manifest["cutoff"])
    publications = []

    if not isinstance(manifest["publications"], list):
        raise ValueError("Publications must be a list")

    for item in manifest["publications"]:
        try:
            if not isinstance(item, dict):
                raise ValueError("Publication must be an object")

            for field in (
                "path",
                "source_url",
                "retrieved_at",
                "acquisition_run_id",
                "connector_id",
                "document_sha256",
                "prize_sha256",
                "draw_code",
                "draw_date",
            ):
                if (
                    not isinstance(item.get(field), str)
                    or not item[field].strip()
                ):
                    raise ValueError(
                        f"Invalid publication field: {field}"
                    )

            if not isinstance(item.get("metadata"), dict):
                raise ValueError("Publication metadata must be an object")

            for field in ("document_sha256", "prize_sha256"):
                if not re.fullmatch(r"[0-9a-f]{64}", item[field]):
                    raise ValueError(f"Invalid fingerprint: {field}")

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

            reference_lineage = None

            if schema_version == 2:
                reference = item.get("independent_reference")

                if not isinstance(reference, dict):
                    raise RecoveryEvidenceError(
                        "Independent reference is required"
                    )

                reference_path = Path(
                    reference["receipt_path"]
                ).expanduser()

                if not reference_path.is_absolute():
                    reference_path = (
                        path.parent / reference_path
                    )

                reference_lineage = verify_reference_receipt(
                    reference_path,
                    document_sha256=item["document_sha256"],
                    prize_sha256=item["prize_sha256"],
                    receipt_sha256=reference["receipt_sha256"],
                )

            metadata = dict(item["metadata"])

            metadata["original_filename"] = pdf.name
            metadata["sha256"] = item["document_sha256"]
            metadata["draw_code"] = item["draw_code"]
            metadata["draw_serial"] = None

            # Never trust unverified reference metadata
            # supplied directly by a manifest.
            metadata.pop("independent_reference", None)

            if reference_lineage is not None:
                metadata["independent_reference"] = (
                    reference_lineage
                )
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


        except (
            FileNotFoundError,
            IsADirectoryError,
            KeyError,
            TypeError,
            ValueError,
        ) as exc:
            if not resilient:
                raise

            publications.append({
                "draw_code": (
                    item.get("draw_code")
                    if isinstance(item, dict)
                    else None
                ),
                "input_rejection": {
                    "error": str(exc),
                    "error_type": type(exc).__name__,
                },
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

    # Protect original evidence before opening writable Memory.
    manifest_bytes = manifest_path.read_bytes()

    manifest_sha256 = hashlib.sha256(
        manifest_bytes
    ).hexdigest()

    manifest_data = json.loads(
        manifest_bytes.decode("utf-8")
    )

    if not isinstance(manifest_data["publications"], list):
        parser.error("Publications must be a list")

    for item in manifest_data["publications"]:
        if not isinstance(item, dict):
            continue

        if not isinstance(item.get("path"), str):
            continue

        if not item["path"].strip() or "\\x00" in item["path"]:
            continue

        original = Path(item["path"]).expanduser()

        if not original.is_absolute():
            original = manifest_path.parent / original

        original = original.resolve()

        for destination in (memory_path, receipt_path):
            same_file = original == destination

            if original.exists() and destination.exists():
                same_file = (
                    same_file or original.samefile(destination)
                )

            if same_file:
                parser.error(
                    "Original publication path conflicts "
                    "with output destination"
                )

    publications = load_recovery_manifest(
        manifest_path,
        resilient=True,
        manifest_bytes=manifest_bytes,
    )

    memory_path.parent.mkdir(parents=True, exist_ok=True)

    memory = Memory(memory_path)

    try:
        result = recover_batch(memory, publications)
    finally:
        memory.close()

    result["manifest"] = str(manifest_path)
    result["manifest_sha256"] = manifest_sha256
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
