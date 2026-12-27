"""Pydantic v2 data, evidence, graph, attribution, and audit schemas."""

from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, Field

CohortType = Literal["fraud_ring", "honest_family", "conflict", "clean_baseline"]
OCRQuality = Literal["clear", "blurry", "unreadable"]
VerdictCategory = Literal["APPROVE", "REJECT", "ESCALATE"]
VerdictCode = Literal[
    "APPROVE_PAYOUT",
    "REJECT_FREEZE_RING",
    "REJECT_POLICY_VIOLATION",
    "ESCALATE_MERCHANT_AUDIT",
]
HumanDecision = Literal[
    "APPROVE_PAYOUT",
    "REJECT_FREEZE_RING",
    "ESCALATE_MERCHANT_AUDIT",
    "APPROVE",
    "REJECT_FREEZE",
    "ESCALATE",
]

_DECISION_ALIASES: dict[str, str] = {
    "APPROVE": "APPROVE_PAYOUT",
    "REJECT_FREEZE": "REJECT_FREEZE_RING",
    "ESCALATE": "ESCALATE_MERCHANT_AUDIT",
}


def normalize_human_decision(decision: str) -> HumanDecision:
    """Map shorthand aliases to canonical HITL decision identifiers."""
    return _DECISION_ALIASES.get(decision, decision)  # type: ignore[return-value]


class Offer(BaseModel):
    offer_id: str
    merchant_id: str
    merchant_name: str
    location: str
    title: str
    discount_summary: str
    valid_from: str  # YYYY-MM-DD
    valid_until: str  # YYYY-MM-DD
    valid_days: list[str]  # ["Mon", "Tue", ...]
    min_spend_pkr: float
    excluded_items: list[str]
    policy_clause: str


class Account(BaseModel):
    account_id: str
    display_name: str
    cohort_hint: CohortType
    phone: str
    device_id: str
    address: str
    payment_last4: str
    account_age_days: int
    prior_disputes: int = 0


class POSLog(BaseModel):
    pos_log_id: str
    claim_id: str
    merchant_id: str
    settled_at: str  # ISO 8601 timestamp with offset
    settled_amount_pkr: float
    settled_items: list[str]
    payment_last4: str
    settlement_status: Literal["settled", "pending", "voided"] = "settled"
    settlement_reconciled: bool = True
    authoritative_update: bool = False
    manual_override_unverified: bool = False
    merchant_note: str = ""


class Claim(BaseModel):
    claim_id: str
    cohort: CohortType
    account_id: str
    offer_id: str
    merchant_id: str
    claim_timestamp: str  # ISO 8601 timestamp with offset
    bill_amount_pkr: float
    items: list[str]
    receipt_hash: str
    ocr_quality: OCRQuality
    submitted_payment_last4: str
    customer_note: str = ""


class TwistPayload(BaseModel):
    twist_id: str
    label: str
    target_claim_id: str
    description: str
    pos_log_override: POSLog | None = None
    claim_patch: dict[str, Any] = Field(default_factory=dict)


class Citation(BaseModel):
    """Verbatim quoted policy rule or source record backing a finding or verdict."""

    record_id: str
    source_type: Literal["claim", "account", "offer_term", "pos_log", "cluster_analysis", "policy_rule"]
    quote: str


class ToolTrace(BaseModel):
    step_index: int
    tool_name: str
    arguments: dict[str, Any]
    summary: str
    output: dict[str, Any]
    conflicts_detected: list[str] = Field(default_factory=list)
    citations: list[Citation] = Field(default_factory=list)
    latency_ms: float = 0.0


class AttributionFactor(BaseModel):
    key: str
    label: str
    category: Literal["baseline", "risk_increase", "risk_decrease", "confidence_penalty"]
    delta: float
    target: Literal["risk", "confidence"]
    condition_triggered: str
    citations: list[Citation] = Field(default_factory=list)


class AttributionResult(BaseModel):
    claim_id: str
    base_risk: float
    risk_score_raw: float
    risk_score: float = Field(ge=0.0, le=1.0)
    base_confidence: float
    confidence_score: float = Field(ge=0.0, le=1.0)
    verdict_category: VerdictCategory
    verdict: VerdictCode
    recommended_action: str
    account_freeze_recommended: bool = False
    high_value_review: bool = False
    high_value_reason: str | None = None
    factors: list[AttributionFactor]
    conflicts: list[str]
    citations: list[Citation]
    customer_explanation: str
    merchant_explanation: str


class GraphNode(BaseModel):
    id: str
    label: str
    node_type: Literal["account", "phone", "device", "address", "receipt", "merchant", "card"]
    highlight: bool = False
    cluster_role: str | None = None


class GraphEdge(BaseModel):
    source: str
    target: str
    edge_type: Literal["shared_identity", "receipt_collision", "household_link", "pos_link", "owns"]
    label: str
    suspicious: bool = False


class EntityGraphPayload(BaseModel):
    focal_account_id: str
    cluster_account_ids: list[str]
    cluster_classification: Literal["collusion_ring", "verified_household", "pending_household", "isolated"]
    claims_in_window_60m: int
    window_span_minutes: float | None = None
    has_cross_account_receipt_collision: bool
    unique_payment_last4_count: int
    nodes: list[GraphNode]
    edges: list[GraphEdge]


class InvestigationResult(BaseModel):
    claim_id: str
    cohort: CohortType
    merchant_id: str
    merchant_name: str
    bill_amount_pkr: float
    mode: Literal["vertex_ai", "local_mock"]
    active_twists: list[str] = Field(default_factory=list)
    attribution: AttributionResult
    tool_traces: list[ToolTrace]
    graph: EntityGraphPayload


class DecisionDiff(BaseModel):
    twist_id: str
    twist_label: str
    claim_id: str
    description: str
    before: AttributionResult
    after: AttributionResult
    verdict_changed: bool
    risk_delta: float
    confidence_delta: float
    changed_factors: list[str]
    customer_explanation: str
    merchant_explanation: str
    citations: list[Citation]


class AuditEntry(BaseModel):
    entry_id: str
    claim_id: str
    decision: HumanDecision
    rationale: str
    decided_by: str = "Human Investigator"
    timestamp: datetime


class AgentInvestigationResponse(BaseModel):
    """Complete Phase 2/3 response payload returned by app/agent.py and /api/investigate."""

    claim_id: str
    cohort: CohortType
    merchant_id: str
    merchant_name: str
    bill_amount_pkr: float
    mode: Literal["local_deterministic", "vertex_ai"]
    model_name: str | None = None
    gemini_model: str | None = None
    fallback_reason: str | None = None
    active_twists: list[str] = Field(default_factory=list)
    verdict: VerdictCode
    verdict_category: VerdictCategory
    recommended_action: str
    risk_score: float = Field(ge=0.0, le=1.0)
    risk_score_raw: float
    base_risk: float
    confidence_score: float = Field(ge=0.0, le=1.0)
    base_confidence: float
    high_value_review: bool = False
    high_value_reason: str | None = None
    account_freeze_recommended: bool = False
    attributions: list[AttributionFactor]
    confidence_deductions: list[AttributionFactor]
    conflicts: list[str] = Field(default_factory=list)
    citations: list[Citation] = Field(default_factory=list)
    graph: EntityGraphPayload
    trace: list[ToolTrace]
    executive_summary: str
    customer_outcome: str
    merchant_outcome: str


class ClaimSummaryItem(BaseModel):
    """Queue item returned by GET /api/claims."""

    claim_id: str
    cohort: CohortType
    account_id: str
    offer_id: str
    merchant_id: str
    merchant_name: str
    merchant_location: str
    claim_timestamp: str
    bill_amount_pkr: float
    items: list[str]
    receipt_hash: str
    ocr_quality: OCRQuality
    high_value_review: bool
    has_pos_log: bool
    active_twists_on_claim: list[str] = Field(default_factory=list)
    twist_ids_available: list[str] = Field(default_factory=list)
    current_verdict: VerdictCode
    current_category: VerdictCategory
    risk_score: float
    confidence_score: float
    latest_decision: AuditEntry | None = None


class DecisionRequest(BaseModel):
    """Request body for POST /api/decision/{claim_id}."""

    decision: HumanDecision
    rationale: str = ""
    decided_by: str = "Human Investigator"


class TwistResponse(BaseModel):
    """Response body for POST /api/twist/{twist_id}."""

    diff: DecisionDiff
    investigation: AgentInvestigationResponse
    active_twists: list[str]


class BenchmarkClaimResult(BaseModel):
    claim_id: str
    cohort: CohortType
    expected_category: VerdictCategory
    actual_category: VerdictCategory
    actual_verdict: VerdictCode
    risk_score: float
    confidence_score: float
    high_value_review: bool
    passed: bool
    notes: str = ""


class BenchmarkSummary(BaseModel):
    total_claims: int
    passed_claims: int
    overall_accuracy_pct: float
    fraud_ring_total: int
    fraud_ring_rejected: int
    fraud_ring_recall_pct: float
    honest_family_total: int
    honest_family_approved: int
    honest_family_escalated: int
    honest_family_false_positives: int
    honest_family_fpr_pct: float
    conflict_total: int
    conflict_escalated: int
    escalation_accuracy_pct: float
    clean_baseline_total: int
    clean_baseline_approved: int
    high_value_flagged_claim_ids: list[str]
    results: list[BenchmarkClaimResult]
