"""Automated 30-claim evaluation benchmark & twist stress-test runner."""

from __future__ import annotations

import json
from pathlib import Path

from app.data_loader import DataStore
from app.models import BenchmarkClaimResult, BenchmarkSummary, DecisionDiff, VerdictCategory
from app.tools import apply_twist_and_diff, investigate_claim_deterministic


def _expected_category_for_claim(claim_id: str, cohort: str) -> VerdictCategory:
    """Baseline (pre-twist) expected category per Proposal Section 4 & Section 8."""
    if cohort == "fraud_ring":
        return "REJECT"
    if cohort == "conflict":
        return "ESCALATE"
    if claim_id == "CLM-011":
        # Starts with delayed POS sync -> ESCALATE pre-Twist B, APPROVE post-Twist B
        return "ESCALATE"
    return "APPROVE"


def run_benchmark(data_dir: Path | None = None) -> BenchmarkSummary:
    """Evaluate all 30 synthetic claims on a clean isolated DataStore instance."""
    store = DataStore(data_dir=data_dir)
    claims = store.get_all_claims()

    results: list[BenchmarkClaimResult] = []
    fraud_total = fraud_rejected = 0
    family_total = family_approved = family_escalated = family_fp = 0
    conflict_total = conflict_escalated = 0
    baseline_total = baseline_approved = 0
    high_value_ids: list[str] = []

    for claim in claims:
        inv = investigate_claim_deterministic(claim.claim_id, store=store)
        attr = inv.attribution
        expected = _expected_category_for_claim(claim.claim_id, claim.cohort)
        passed = attr.verdict_category == expected

        if attr.high_value_review:
            high_value_ids.append(claim.claim_id)

        if claim.cohort == "fraud_ring":
            fraud_total += 1
            if attr.verdict_category == "REJECT":
                fraud_rejected += 1
        elif claim.cohort == "honest_family":
            family_total += 1
            if attr.verdict_category == "APPROVE":
                family_approved += 1
            elif attr.verdict_category == "ESCALATE":
                family_escalated += 1
            elif attr.verdict_category == "REJECT":
                family_fp += 1
        elif claim.cohort == "conflict":
            conflict_total += 1
            if attr.verdict_category == "ESCALATE":
                conflict_escalated += 1
        elif claim.cohort == "clean_baseline":
            baseline_total += 1
            if attr.verdict_category == "APPROVE":
                baseline_approved += 1

        results.append(
            BenchmarkClaimResult(
                claim_id=claim.claim_id,
                cohort=claim.cohort,
                expected_category=expected,
                actual_category=attr.verdict_category,
                actual_verdict=attr.verdict,
                risk_score=attr.risk_score,
                confidence_score=attr.confidence_score,
                high_value_review=attr.high_value_review,
                passed=passed,
                notes=(
                    "Pre-twist delayed POS sync (Twist B target)"
                    if claim.claim_id == "CLM-011"
                    else ("High-value human review flagged" if attr.high_value_review else "")
                ),
            )
        )

    total = len(results)
    passed_count = sum(1 for r in results if r.passed)

    return BenchmarkSummary(
        total_claims=total,
        passed_claims=passed_count,
        overall_accuracy_pct=round((passed_count / total) * 100.0, 2) if total else 0.0,
        fraud_ring_total=fraud_total,
        fraud_ring_rejected=fraud_rejected,
        fraud_ring_recall_pct=round((fraud_rejected / fraud_total) * 100.0, 2) if fraud_total else 0.0,
        honest_family_total=family_total,
        honest_family_approved=family_approved,
        honest_family_escalated=family_escalated,
        honest_family_false_positives=family_fp,
        honest_family_fpr_pct=round((family_fp / family_total) * 100.0, 2) if family_total else 0.0,
        conflict_total=conflict_total,
        conflict_escalated=conflict_escalated,
        escalation_accuracy_pct=round((conflict_escalated / conflict_total) * 100.0, 2) if conflict_total else 0.0,
        clean_baseline_total=baseline_total,
        clean_baseline_approved=baseline_approved,
        high_value_flagged_claim_ids=high_value_ids,
        results=results,
    )


def run_twist_suite(data_dir: Path | None = None) -> dict[str, DecisionDiff]:
    """Run Twist A and Twist B independently on fresh stores and return DecisionDiffs."""
    diffs: dict[str, DecisionDiff] = {}
    for twist_id in ("twist_a_invalidation", "twist_b_exoneration"):
        store = DataStore(data_dir=data_dir)
        diffs[twist_id] = apply_twist_and_diff(twist_id, store=store)
    return diffs


def main() -> None:
    """CLI entry point: python -m app.benchmark."""
    summary = run_benchmark()
    twists = run_twist_suite()
    report = {
        "benchmark": {
            "total_claims": summary.total_claims,
            "passed_claims": summary.passed_claims,
            "overall_accuracy_pct": summary.overall_accuracy_pct,
            "fraud_ring_recall": f"{summary.fraud_ring_rejected}/{summary.fraud_ring_total} ({summary.fraud_ring_recall_pct}%)",
            "honest_family_pre_twist": (
                f"{summary.honest_family_approved} approved, {summary.honest_family_escalated} escalated (CLM-011), "
                f"{summary.honest_family_false_positives} false positives ({summary.honest_family_fpr_pct}% FPR)"
            ),
            "conflict_escalation": f"{summary.conflict_escalated}/{summary.conflict_total} ({summary.escalation_accuracy_pct}%)",
            "clean_baseline_approved": f"{summary.clean_baseline_approved}/{summary.clean_baseline_total}",
            "high_value_flagged_claim_ids": summary.high_value_flagged_claim_ids,
        },
        "twists": {
            tid: {
                "claim_id": diff.claim_id,
                "verdict_changed": diff.verdict_changed,
                "before": f"{diff.before.verdict} (risk={diff.before.risk_score:.2f}, conf={diff.before.confidence_score:.2f})",
                "after": f"{diff.after.verdict} (risk={diff.after.risk_score:.2f}, conf={diff.after.confidence_score:.2f})",
                "risk_delta": diff.risk_delta,
                "confidence_delta": diff.confidence_delta,
                "changed_factors": diff.changed_factors,
            }
            for tid, diff in twists.items()
        },
        "per_claim": [
            {
                "claim_id": r.claim_id,
                "cohort": r.cohort,
                "expected": r.expected_category,
                "actual": r.actual_verdict,
                "risk": r.risk_score,
                "conf": r.confidence_score,
                "hv": r.high_value_review,
                "ok": r.passed,
            }
            for r in summary.results
        ],
    }
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
