#!/usr/bin/env python3
"""Read-only validator for Mavenu's master portfolio registry.

This checks structural consistency. It does not authenticate source claims,
confirm GitHub project maturity, launch any app, or send outreach.
"""
from __future__ import annotations

import json
import sys
from collections import Counter
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
MANIFEST = ROOT / "docs" / "portfolio" / "manifest.json"


def expected_ids() -> list[str]:
    ids = [f"M{i:02d}" for i in range(1, 11)]
    for prefix, n in (("AP-P", 5), ("AP-N", 3), ("AP-Q", 10), ("AP-S", 5)):
        ids += [f"{prefix}{i:02d}" for i in range(1, n + 1)]
    ids += [f"FS-A{i:02d}" for i in range(1, 6)]
    ids += [f"INT-A{i:02d}" for i in range(1, 6)]
    ids += [f"FS-B{i:02d}" for i in range(1, 6)]
    ids += [f"INT-B{i:02d}" for i in range(1, 6)]
    return ids


def main() -> int:
    errors: list[str] = []
    try:
        data = json.loads(MANIFEST.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        print(f"FAIL: cannot read valid manifest: {exc}", file=sys.stderr)
        return 1

    records = data.get("catalog", [])
    if not isinstance(records, list):
        print("FAIL: catalog must be an array", file=sys.stderr)
        return 1
    ids = [r.get("id") for r in records if isinstance(r, dict)]
    desired = expected_ids()
    if ids != desired:
        errors.append("catalog IDs or order do not match the permanent 53-ID specification")
    if len(ids) != len(set(ids)):
        errors.append("duplicate stable IDs")
    if len(records) != 53:
        errors.append(f"catalog has {len(records)} records, expected 53")

    required = {"id", "name", "family", "source_status"}
    for i, record in enumerate(records, 1):
        if not isinstance(record, dict):
            errors.append(f"record {i} is not an object")
            continue
        if not required.issubset(record):
            errors.append(f"record {i} missing fields: {sorted(required - set(record))}")
        if any(not str(record.get(key, "")).strip() for key in required):
            errors.append(f"record {i} has an empty required field")

    family_counts = Counter(r.get("family") for r in records if isinstance(r, dict))
    required_families = {
        "platform_family": 10,
        "automation_project": 23,
        "full_stack_project": 10,
        "intelligence_project": 10,
    }
    if dict(family_counts) != required_families:
        errors.append(f"catalog family counts do not match required values: {dict(family_counts)}")

    declared = data.get("counts", {})
    expected_counts = {
        "platform_families": 10,
        "automation_projects": 23,
        "full_stack_projects": 10,
        "intelligence_projects": 10,
        "total_catalog_slots": 53,
        "crm_builds": 38,
        "sales_campaigns": 38,
        "social_asset_slots": 228,
    }
    if declared != expected_counts:
        errors.append("declared portfolio counts are inconsistent")

    cohort = data.get("initial_cohort_product_ids", [])
    if cohort != desired[:38]:
        errors.append("the initial 38 CRM/campaign parent IDs are mismapped")
    channels = data.get("social_channels", [])
    if channels != ["Facebook", "LinkedIn", "Instagram", "X", "TikTok", "Threads"]:
        errors.append("six-channel publishing matrix has changed")
    if len(cohort) * len(channels) != 228:
        errors.append("social matrix must have 228 possible entries")

    streams = data.get("workstreams", [])
    if len(streams) != 10 or any(
        not isinstance(s, str) or not s.startswith(f"W{i:02d} ")
        for i, s in enumerate(streams, 1)
    ):
        errors.append("all ten ordered workstreams W01–W10 must be present")

    disciplines = set(data.get("disciplines", []))
    if not {"GEOINT", "SIGINT", "MASINT", "applied electromagnetics",
            "radar and RF sensing", "statistical signal processing"}.issubset(disciplines):
        errors.append("intelligence, electromagnetics or signal-processing scope missing")

    verified_count = sum("GitHub README inspected" in r.get("source_status", "")
                         for r in records if isinstance(r, dict))
    if verified_count != 24:
        errors.append(f"expected 24 repository-backed names; recorded {verified_count}")

    if data.get("control_id") != "MAV-PORTFOLIO-001":
        errors.append("portfolio control ID has changed")
    if data.get("workflow_id") != "MAV-WORKFLOW-001":
        errors.append("workflow control ID has changed")

    if errors:
        for error in errors:
            print(f"FAIL: {error}", file=sys.stderr)
        return 1
    print("PASS: 53 immutable IDs; 10/23/10/10 family split; 38 CRM + 38 campaigns;")
    print("      228 optional channel assets; W01–W10; GEOINT/SIGINT/MASINT/EM/DSP scopes.")
    print("NOTE: Structural validation only; not product maturity, commercialization or deployment.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
