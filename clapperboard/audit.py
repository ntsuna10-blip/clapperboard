"""Read-only receipt hash verifier for Clapperboard (`clapperboard-receipt/1`).

Re-checks output file SHA-256 hashes, job file `job_sha256`, and
`inputs.frames.digest` (including contiguous frame sequences)
without modifying any files.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

if __package__:
    from clapperboard.integrity import check_entries, digest, sha256
else:
    from integrity import check_entries, digest, sha256

ROOT = Path(__file__).resolve().parent.parent
RECEIPT_SCHEMA = "clapperboard-receipt/1"
AUDIT_SCHEMA = "clapperboard-audit/1"


def _safe_name(value: Any) -> bool:
    return (
        isinstance(value, str)
        and bool(value)
        and "/" not in value
        and "\\" not in value
        and value not in (".", "..")
    )


def _is_nonempty_str(value: Any) -> bool:
    return isinstance(value, str) and bool(value.strip())


def _dedup_paths(paths: list[Path]) -> list[Path]:
    seen: set[str] = set()
    out: list[Path] = []
    for p in paths:
        key = str(p.resolve(strict=False)).lower()
        if key not in seen:
            seen.add(key)
            out.append(p)
    return out


def _job_candidates(rec: dict[str, Any], receipt_path: Path) -> list[Path]:
    """Derive deterministic job file candidates from receipt fields alone."""
    cands: list[Path] = []
    job_id = rec.get("job_id")
    inputs = rec.get("inputs")
    frames = inputs.get("frames") if isinstance(inputs, dict) else None
    approval = rec.get("approval")

    if isinstance(job_id, str) and job_id.endswith("-pilot-reel"):
        if isinstance(frames, dict):
            files = frames.get("files")
            if isinstance(files, list) and files and isinstance(files[0], str):
                f0 = Path(files[0])
                if f0.parent.name == "pilot":
                    cands.append(f0.parent.parent / "pilot-reel.job.json")
        base = job_id[: -len("-pilot-reel")]
        if _safe_name(base):
            cands.append(receipt_path.parent.parent / base / "pilot-reel.job.json")

    if isinstance(job_id, str) and job_id.endswith("-delivery"):
        if isinstance(frames, dict):
            fdir = frames.get("dir")
            if isinstance(fdir, str) and fdir:
                fd = Path(fdir)
                if fd.name == "frames":
                    cands.append(fd.parent / "delivery.job.json")
        if isinstance(approval, dict):
            rf = approval.get("review_file")
            if isinstance(rf, str) and rf:
                rp = Path(rf)
                if rp.parent.name == "review":
                    cands.append(rp.parent.parent / "delivery.job.json")
        base = job_id[: -len("-delivery")]
        if _safe_name(base):
            cands.append(receipt_path.parent.parent / base / "delivery.job.json")

    if _safe_name(job_id):
        cands.append(ROOT / "jobs" / f"{job_id}.json")

    return _dedup_paths(cands)


def _check_job(rec: dict[str, Any], receipt_path: Path) -> tuple[dict[str, Any], list[str]]:
    reasons: list[str] = []
    expected = rec.get("job_sha256")
    if not _is_nonempty_str(expected):
        reason = "receipt lacks job_sha256"
        reasons.append(reason)
        return (
            {
                "expected_sha256": expected,
                "path": None,
                "exists": False,
                "actual_sha256": None,
                "match": None,
                "status": "job_unverifiable",
                "reason": reason,
            },
            reasons,
        )

    explicit = rec.get("job_path")
    if _is_nonempty_str(explicit):
        p = Path(explicit)
        if not p.is_absolute():
            p = (receipt_path.parent / p).resolve(strict=False)
        if not p.is_file():
            reason = f"recorded job file missing: {p}"
            reasons.append(reason)
            return (
                {
                    "expected_sha256": expected,
                    "path": str(p),
                    "exists": False,
                    "actual_sha256": None,
                    "match": False,
                    "status": "missing",
                    "reason": reason,
                },
                reasons,
            )
        try:
            actual = sha256(p)
        except OSError as e:
            reason = f"recorded job file unreadable: {p} ({e})"
            reasons.append(reason)
            return (
                {
                    "expected_sha256": expected,
                    "path": str(p),
                    "exists": True,
                    "actual_sha256": None,
                    "match": False,
                    "status": "job_unverifiable",
                    "reason": reason,
                },
                reasons,
            )
        matched = actual.lower() == expected.lower()
        if not matched:
            reasons.append(f"job file sha256 mismatch: {p}")
        return (
            {
                "expected_sha256": expected,
                "path": str(p),
                "exists": True,
                "actual_sha256": actual,
                "match": matched,
                "status": "verified" if matched else "tampered",
            },
            reasons,
        )

    candidates = _job_candidates(rec, receipt_path)
    existing = [c for c in candidates if c.is_file()]
    if not existing:
        reason = "job path not recorded in receipt and no standard job file found"
        reasons.append(reason)
        return (
            {
                "expected_sha256": expected,
                "path": None,
                "exists": False,
                "actual_sha256": None,
                "match": None,
                "status": "job_unverifiable",
                "reason": reason,
            },
            reasons,
        )

    first_mismatch: tuple[Path, str] | None = None
    last_error: str | None = None
    for cand in existing:
        try:
            actual = sha256(cand)
        except OSError as e:
            last_error = f"job file unreadable: {cand} ({e})"
            continue
        if actual.lower() == expected.lower():
            return (
                {
                    "expected_sha256": expected,
                    "path": str(cand),
                    "exists": True,
                    "actual_sha256": actual,
                    "match": True,
                    "status": "verified",
                },
                reasons,
            )
        if first_mismatch is None:
            first_mismatch = (cand, actual)

    if first_mismatch is not None:
        cand, actual = first_mismatch
        reasons.append(f"job file sha256 mismatch: {cand}")
        return (
            {
                "expected_sha256": expected,
                "path": str(cand),
                "exists": True,
                "actual_sha256": actual,
                "match": False,
                "status": "tampered",
            },
            reasons,
        )

    reason = last_error or "job file unreadable"
    reasons.append(reason)
    return (
        {
            "expected_sha256": expected,
            "path": str(existing[0]),
            "exists": True,
            "actual_sha256": None,
            "match": False,
            "status": "job_unverifiable",
            "reason": reason,
        },
        reasons,
    )


def _check_outputs(
    rec: dict[str, Any], receipt_path: Path
) -> tuple[dict[str, dict[str, Any]], list[str], bool]:
    reasons: list[str] = []
    raw_outputs = rec.get("outputs")
    if not isinstance(raw_outputs, dict) or not raw_outputs:
        reasons.append("receipt has no outputs to verify")
        return {}, reasons, False

    checked: dict[str, dict[str, Any]] = {}
    names = sorted(raw_outputs)
    rows = check_entries(receipt_path.parent, [raw_outputs[name] for name in names], delivery=True)
    for name, row in zip(names, rows):
        state = row["state"]
        status = {"COMPLETED": "verified", "CORRUPT": "tampered", "MISSING": "missing",
                  "FAILED": "unverifiable"}[state]
        checked[name] = {"path": row["path"], "expected_sha256": row["expected_sha256"],
                         "actual_sha256": row["actual_sha256"], "status": status,
                         "exists": None if state == "FAILED" else state != "MISSING",
                         "match": None if state == "FAILED" else state == "COMPLETED"}
        if row["reason"]:
            checked[name]["reason"] = row["reason"]
            reasons.append(row["reason"])
    return checked, reasons, True


def _check_frames_digest(rec: dict[str, Any]) -> tuple[dict[str, Any], list[str]]:
    reasons: list[str] = []
    inputs = rec.get("inputs")
    frames = inputs.get("frames") if isinstance(inputs, dict) else None
    if not isinstance(frames, dict):
        return (
            {
                "present": False,
                "expected_digest": None,
                "actual_digest": None,
                "match": None,
                "status": "not_applicable",
            },
            reasons,
        )

    expected = frames.get("digest")
    info = {"present": True, "expected_digest": expected, "actual_digest": None,
            "match": None, "status": "unverifiable"}
    try:
        if not _is_nonempty_str(expected):
            raise ValueError("inputs.frames.digest is missing")
        if "files" in frames:
            items = [(str(path), Path(path)) for path in frames["files"]]
        else:
            root = Path(frames["dir"])
            items = [(n, root / frames["pattern"].format(n))
                     for n in range(frames["start"], frames["end"])]
        if not items:
            raise ValueError("invalid frame sequence")
        actual = digest([{"frame": ident, "sha256": sha256(path)} for ident, path in items])
    except (OSError, ValueError, TypeError, KeyError, AttributeError, IndexError) as exc:
        info["reason"] = f"cannot verify input frames: {exc}"
        if isinstance(exc, FileNotFoundError):
            info["status"] = "missing"
        return info, [info["reason"]]
    matched = actual.lower() == expected.lower()
    info.update(actual_digest=actual, match=matched, files_count=len(items),
                status="verified" if matched else "tampered")
    return info, [] if matched else ["inputs.frames.digest mismatch against input files"]


def audit_receipt(receipt_path: Path) -> dict[str, Any]:
    rp = receipt_path.resolve(strict=False)
    if not rp.is_file():
        return {
            "job_id": None,
            "receipt_path": str(rp),
            "schema": None,
            "verdict": "missing",
            "outputs": {},
            "job": {
                "expected_sha256": None,
                "path": None,
                "exists": False,
                "actual_sha256": None,
                "match": None,
                "status": "job_unverifiable",
                "reason": "receipt file missing",
            },
            "frames_digest": {
                "present": False,
                "expected_digest": None,
                "actual_digest": None,
                "match": None,
                "status": "not_applicable",
            },
            "reasons": [f"receipt file not found: {rp}"],
        }

    try:
        rec = json.loads(rp.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as e:
        return {
            "job_id": None,
            "receipt_path": str(rp),
            "schema": None,
            "verdict": "unverifiable",
            "outputs": {},
            "job": {
                "expected_sha256": None,
                "path": None,
                "exists": False,
                "actual_sha256": None,
                "match": None,
                "status": "job_unverifiable",
                "reason": "receipt unreadable or invalid JSON",
            },
            "frames_digest": {
                "present": False,
                "expected_digest": None,
                "actual_digest": None,
                "match": None,
                "status": "not_applicable",
            },
            "reasons": [f"unreadable or invalid receipt JSON: {e}"],
        }

    if not isinstance(rec, dict):
        return {
            "job_id": None,
            "receipt_path": str(rp),
            "schema": None,
            "verdict": "unverifiable",
            "outputs": {},
            "job": {
                "expected_sha256": None,
                "path": None,
                "exists": False,
                "actual_sha256": None,
                "match": None,
                "status": "job_unverifiable",
                "reason": "receipt root is not a JSON object",
            },
            "frames_digest": {
                "present": False,
                "expected_digest": None,
                "actual_digest": None,
                "match": None,
                "status": "not_applicable",
            },
            "reasons": ["receipt root is not a JSON object"],
        }

    reasons: list[str] = []
    schema = rec.get("schema")
    schema_ok = schema == RECEIPT_SCHEMA
    if not schema_ok:
        reasons.append(f"unsupported receipt schema: {schema!r}")

    outputs, out_reasons, has_outputs = _check_outputs(rec, rp)
    job_info, job_reasons = _check_job(rec, rp)
    frames_info, frames_reasons = _check_frames_digest(rec)
    reasons.extend(out_reasons)
    reasons.extend(job_reasons)
    reasons.extend(frames_reasons)

    statuses: list[str] = [entry["status"] for entry in outputs.values()]
    if not has_outputs:
        statuses.append("unverifiable")
    if not schema_ok:
        statuses.append("unverifiable")
    statuses.append(job_info["status"])
    statuses.append(frames_info["status"])

    if "tampered" in statuses:
        verdict = "tampered"
    elif "missing" in statuses:
        verdict = "missing"
    elif "unverifiable" in statuses or "job_unverifiable" in statuses:
        verdict = "unverifiable"
    elif (
        schema_ok
        and has_outputs
        and all(e["status"] == "verified" for e in outputs.values())
        and job_info["status"] == "verified"
        and frames_info["status"] in ("verified", "not_applicable")
    ):
        verdict = "verified"
    else:
        verdict = "unverifiable"

    return {
        "job_id": rec.get("job_id"),
        "receipt_path": str(rp),
        "schema": schema,
        "verdict": verdict,
        "outputs": outputs,
        "job": job_info,
        "frames_digest": frames_info,
        "reasons": reasons,
    }


def resolve_targets(run_arg: Path | None) -> list[Path]:
    if run_arg is not None:
        p = run_arg
        if p.is_file() or p.suffix.lower() == ".json":
            return [p]
        return [p / "receipt.json"]
    runs_dir = ROOT / "runs"
    if not runs_dir.is_dir():
        return []
    return sorted(runs_dir.glob("*/receipt.json"), key=lambda x: str(x).lower())


def build_report(receipt_paths: list[Path]) -> dict[str, Any]:
    reports = [audit_receipt(p) for p in receipt_paths]
    counts = {
        "total": len(reports),
        "verified": 0,
        "tampered": 0,
        "missing": 0,
        "unverifiable": 0,
    }
    for r in reports:
        counts[r["verdict"]] += 1
    line = (
        f"AUDIT: total={counts['total']} verified={counts['verified']} "
        f"tampered={counts['tampered']} missing={counts['missing']} "
        f"unverifiable={counts['unverifiable']}"
    )
    return {
        "schema": AUDIT_SCHEMA,
        "summary": {**counts, "line": line},
        "receipts": reports,
    }


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(
        prog="clapperboard audit",
        description="Read-only receipt hash verifier for Clapperboard receipts",
    )
    ap.add_argument(
        "--run",
        type=Path,
        default=None,
        help="Audit a single run directory or receipt.json path (default: scan runs/*/receipt.json)",
    )
    ap.add_argument(
        "--json",
        action="store_true",
        dest="as_json",
        help="Print machine-readable JSON report to stdout",
    )
    args = ap.parse_args(argv)
    report = build_report(resolve_targets(args.run))
    if args.as_json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        for r in report["receipts"]:
            label = r["job_id"] or "<unknown>"
            print(f"[{r['verdict']}] {label}  {r['receipt_path']}")
            for reason in r["reasons"]:
                print(f"  - {reason}")
        print(report["summary"]["line"])
    summary = report["summary"]
    return 0 if summary["total"] and summary["verified"] == summary["total"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
