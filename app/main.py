"""FastAPI server and REST API for LivGuard XAI Forensic Investigation Workbench."""

from __future__ import annotations

import logging
import os
from pathlib import Path
from typing import Any

import uvicorn
from fastapi import FastAPI, HTTPException
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from app.agent import execute_twist, investigate_claim
from app.benchmark import run_benchmark
from app.config import BASE_DIR, POLICY, settings
from app.data_loader import get_store
from app.models import (
    AgentInvestigationResponse,
    AuditEntry,
    BenchmarkSummary,
    ClaimSummaryItem,
    DecisionRequest,
    TwistResponse,
    normalize_human_decision,
)
from app.tools import investigate_claim_deterministic

logger = logging.getLogger(__name__)
STATIC_DIR: Path = BASE_DIR / "static"

app = FastAPI(
    title="LivGuard XAI — Bogo Liv Trust Workbench",
    description=(
        "Explainable, graph-aware multi-step claim fraud investigation agent "
        "for GDG Peshawar BuildSprint 2026 (Category 3: Trust & Support). "
        "100% synthetic mock data; Vertex AI ADC ready with zero API keys."
    ),
    version="0.2.0",
)

if STATIC_DIR.exists():
    app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")


@app.get("/", include_in_schema=False)
def serve_index() -> FileResponse:
    """Serve the single-screen Forensic Investigation Workbench."""
    index_path = STATIC_DIR / "index.html"
    if not index_path.exists():
        raise HTTPException(status_code=404, detail="Workbench UI not found.")
    return FileResponse(str(index_path))


@app.get("/health")
def health_check() -> dict[str, Any]:
    """Cloud Run liveness probe reporting active mode and loaded claim count."""
    store = get_store()
    active_model = settings.gemini_model if settings.agent_mode == "vertex_ai" else None
    return {
        "status": "ok",
        "service": "livguard-xai",
        "mode": settings.runtime_mode,
        "agent_mode": settings.agent_mode,
        "model_name": active_model,
        "gemini_model": active_model,
        "claim_count": len(store.get_all_claims()),
        "active_twists": store.active_twists(),
    }


@app.get("/api/claims")
def list_claims() -> dict[str, Any]:
    """Return all 30 claims enriched with cohort tags, twist flags, scores, and audit status."""
    store = get_store()
    twists = store.list_twists()
    active_twists = store.active_twists()
    audit_log = store.get_audit_log()

    twists_by_claim: dict[str, list[str]] = {}
    for t in twists:
        twists_by_claim.setdefault(t.target_claim_id, []).append(t.twist_id)

    latest_decision_by_claim: dict[str, AuditEntry] = {}
    for entry in audit_log:
        latest_decision_by_claim[entry.claim_id] = entry

    items: list[ClaimSummaryItem] = []
    for clm in store.get_all_claims():
        offer = store.get_offer(clm.offer_id)
        inv = investigate_claim_deterministic(clm.claim_id, store=store)
        avail = twists_by_claim.get(clm.claim_id, [])
        active_here = [tid for tid in avail if tid in active_twists]

        items.append(
            ClaimSummaryItem(
                claim_id=clm.claim_id,
                cohort=clm.cohort,
                account_id=clm.account_id,
                offer_id=clm.offer_id,
                merchant_id=clm.merchant_id,
                merchant_name=offer.merchant_name,
                merchant_location=offer.location,
                claim_timestamp=clm.claim_timestamp,
                bill_amount_pkr=clm.bill_amount_pkr,
                items=clm.items,
                receipt_hash=clm.receipt_hash,
                ocr_quality=clm.ocr_quality,
                high_value_review=clm.bill_amount_pkr >= POLICY.high_value_threshold_pkr,
                has_pos_log=store.get_pos_log_for_claim(clm.claim_id) is not None,
                active_twists_on_claim=active_here,
                twist_ids_available=avail,
                current_verdict=inv.attribution.verdict,
                current_category=inv.attribution.verdict_category,
                risk_score=inv.attribution.risk_score,
                confidence_score=inv.attribution.confidence_score,
                latest_decision=latest_decision_by_claim.get(clm.claim_id),
            )
        )

    return {
        "mode": settings.runtime_mode,
        "agent_mode": settings.agent_mode,
        "active_twists": active_twists,
        "twists": [t.model_dump() for t in twists],
        "claims": [item.model_dump() for item in items],
        "audit_log": [e.model_dump() for e in reversed(audit_log)],
    }


@app.post("/api/investigate/{claim_id}", response_model=AgentInvestigationResponse)
def investigate_endpoint(claim_id: str) -> AgentInvestigationResponse:
    """Execute the multi-step investigation agent loop on a single claim."""
    store = get_store()
    try:
        store.get_claim(claim_id)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=f"Claim not found: {claim_id}") from exc
    try:
        return investigate_claim(claim_id, store=store)
    except (RuntimeError, TimeoutError) as exc:
        logger.error("Agent execution failed for %s: %s", claim_id, exc)
        raise HTTPException(status_code=502, detail=str(exc)) from exc


@app.post("/api/twist/{twist_id}", response_model=TwistResponse)
def apply_twist_endpoint(twist_id: str) -> TwistResponse:
    """Inject Twist A or Twist B, re-investigate target claim, and return DecisionDiff."""
    store = get_store()
    try:
        store.get_twist(twist_id)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=f"Unknown twist_id: {twist_id}") from exc
    try:
        return execute_twist(twist_id, store=store)
    except (RuntimeError, TimeoutError) as exc:
        logger.error("Twist execution failed for %s: %s", twist_id, exc)
        raise HTTPException(status_code=502, detail=str(exc)) from exc


@app.post("/api/decision/{claim_id}", response_model=AuditEntry)
def record_decision_endpoint(claim_id: str, payload: DecisionRequest) -> AuditEntry:
    """Record a Human-in-the-Loop investigator decision into the timestamped audit log."""
    store = get_store()
    canonical = normalize_human_decision(payload.decision)
    rationale = payload.rationale.strip() or f"Authorized {canonical} via HITL Decision Gate."
    try:
        return store.record_audit_entry(
            claim_id=claim_id,
            decision=canonical,
            rationale=rationale,
            decided_by=payload.decided_by,
        )
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=f"Claim not found: {claim_id}") from exc


@app.post("/api/benchmark", response_model=BenchmarkSummary)
def run_benchmark_endpoint() -> BenchmarkSummary:
    """Run deterministic 30-claim evaluation scorecard on a clean isolated baseline."""
    return run_benchmark()


@app.post("/api/reset")
def reset_state_endpoint() -> dict[str, Any]:
    """Clear all injected twists and investigator audit entries for repeat demo testing."""
    store = get_store()
    store.reset()
    return {
        "status": "reset",
        "active_twists": store.active_twists(),
        "audit_log_count": len(store.get_audit_log()),
    }


if __name__ == "__main__":
    port = int(os.environ.get("PORT", settings.port))
    uvicorn.run("app.main:app", host="0.0.0.0", port=port, reload=False)
