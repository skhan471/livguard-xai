"""Dual-mode multi-step investigation agent for LivGuard XAI.

Modes:
- local_deterministic (default, zero cloud credentials):
    Executes all 5 deterministic tools sequentially, records full ToolTrace,
    and synthesizes a grounded executive summary + customer/merchant outcomes.
- vertex_ai (Phase 3 Cloud Run / Agent Platform):
    Uses google.genai.Client(enterprise=True, project=..., location=...) with
    Application Default Credentials ONLY (zero Gemini API keys).
    Runs a bounded multi-step function-calling loop over the 5 Python tools.
    Deterministic attribution math and guardrail routing remain authoritative
    and can never be overridden by LLM text output.
"""

from __future__ import annotations

import logging
import time
from typing import Any

from app.config import Settings, settings as default_settings
from app.data_loader import DataStore, get_store
from app.models import (
    AgentInvestigationResponse,
    AttributionResult,
    Citation,
    EntityGraphPayload,
    GraphEdge,
    GraphNode,
    ToolTrace,
    TwistResponse,
)
from app.tools import (
    analyze_entity_cluster,
    apply_twist_and_diff,
    check_receipt_collisions,
    compute_risk_attribution,
    get_claim_dossier,
    investigate_claim_deterministic,
    verify_bogo_offer_terms,
)

logger = logging.getLogger(__name__)

MAX_VERTEX_AGENT_TURNS = 8

SYSTEM_INSTRUCTION = """You are LivGuard XAI, an explainable forensic fraud-investigation agent for Bogo Liv voucher claims in Peshawar.

You must follow this strict evidence-first protocol:
1. Call `get_claim_dossier`, `verify_bogo_offer_terms`, `check_receipt_collisions`, `analyze_entity_cluster`, and `compute_risk_attribution` in order.
2. NEVER invent risk percentages, confidence numbers, or policy rules. Use ONLY the exact numbers, record IDs, and quoted offer terms returned by the deterministic tools.
3. Explicitly call out conflicting or missing evidence (missing POS sync, blurry OCR, timestamp/day conflicts, unverified manual overrides).
4. Once `compute_risk_attribution` returns the verdict, write a concise executive investigation brief (3–5 sentences) summarizing:
   - The exact verdict, risk score, confidence score, and whether human sign-off / high-value review or account freeze applies.
   - The top additive risk drivers or protective household adjustments.
   - Exact cited record IDs (e.g., offer_id, pos_log_id, receipt_hash, linked accounts).
   - Brief fairness rationale distinguishing fraud rings from honest shared-household families when relevant.
"""


def _enrich_graph_with_merchants(
    graph: EntityGraphPayload,
    store: DataStore,
) -> EntityGraphPayload:
    """Add merchant nodes & pos_link edges for visualization ONLY (never used in BFS clustering)."""
    existing_node_ids = {n.id for n in graph.nodes}
    existing_edges = {(e.source, e.target, e.edge_type) for e in graph.edges}
    new_nodes = list(graph.nodes)
    new_edges = list(graph.edges)

    cluster_set = set(graph.cluster_account_ids)
    for clm in store.get_all_claims():
        if clm.account_id not in cluster_set:
            continue
        offer = store.get_offer(clm.offer_id)
        mer_node_id = f"MER:{clm.merchant_id}"
        if mer_node_id not in existing_node_ids:
            new_nodes.append(
                GraphNode(
                    id=mer_node_id,
                    label=f"{offer.merchant_name}\n({clm.merchant_id})",
                    node_type="merchant",
                    highlight=False,
                    cluster_role="merchant",
                )
            )
            existing_node_ids.add(mer_node_id)

        rcpt_node_id = f"RCPT:{clm.receipt_hash}"
        source_id = rcpt_node_id if rcpt_node_id in existing_node_ids else clm.account_id
        ekey = (source_id, mer_node_id, "pos_link")
        if ekey not in existing_edges:
            pos = store.get_pos_log_for_claim(clm.claim_id)
            pos_label = f"POS {pos.pos_log_id}" if pos is not None else "POS missing"
            new_edges.append(
                GraphEdge(
                    source=source_id,
                    target=mer_node_id,
                    edge_type="pos_link",
                    label=pos_label,
                    suspicious=(pos is None),
                )
            )
            existing_edges.add(ekey)

    return graph.model_copy(update={"nodes": new_nodes, "edges": new_edges})


def _build_local_executive_summary(
    claim_id: str,
    merchant_name: str,
    bill_amount_pkr: float,
    attribution: AttributionResult,
    graph: EntityGraphPayload,
) -> str:
    """Build a crisp, citation-grounded executive summary without calling any LLM."""
    risk_drivers = [
        f"{f.label} ({f.delta:+.2f})"
        for f in attribution.factors
        if f.target == "risk" and f.category != "baseline"
    ]
    conf_drivers = [
        f"{f.label} ({f.delta:+.2f})"
        for f in attribution.factors
        if f.target == "confidence"
    ]
    driver_parts: list[str] = []
    if risk_drivers:
        driver_parts.append(f"Key risk drivers: {', '.join(risk_drivers)}.")
    if conf_drivers:
        driver_parts.append(f"Confidence deductions: {', '.join(conf_drivers)}.")
    if not driver_parts:
        driver_parts.append("No adverse risk or confidence triggers detected beyond baseline prior.")

    cluster_note = (
        f"Entity cluster ({graph.cluster_classification.replace('_', ' ')}) spans "
        f"{len(graph.cluster_account_ids)} account(s): {', '.join(graph.cluster_account_ids)}."
    )
    hv_note = (
        f" Flagged for mandatory high-value human review (Rs {bill_amount_pkr:,.0f} >= Rs 5,000)."
        if attribution.high_value_review
        else ""
    )
    freeze_note = (
        " Recommended action includes human-authorized freeze of the linked collusion ring."
        if attribution.account_freeze_recommended
        else ""
    )
    conflict_note = (
        f" Conflicts/gaps logged: {len(attribution.conflicts)}."
        if attribution.conflicts
        else " Zero evidence conflicts detected."
    )
    return (
        f"LivGuard XAI evaluated {claim_id} ({merchant_name}, Rs {bill_amount_pkr:,.0f}) and issued "
        f"{attribution.verdict} (risk {attribution.risk_score:.2f}, confidence {attribution.confidence_score:.2f}). "
        f"{' '.join(driver_parts)} {cluster_note}{conflict_note}{hv_note}{freeze_note}"
    )


def _assemble_response(
    *,
    claim_id: str,
    cohort: str,
    merchant_id: str,
    merchant_name: str,
    bill_amount_pkr: float,
    mode: str,
    model_name: str | None,
    fallback_reason: str | None,
    active_twists: list[str],
    attribution: AttributionResult,
    traces: list[ToolTrace],
    graph: EntityGraphPayload,
    executive_summary: str,
    store: DataStore,
) -> AgentInvestigationResponse:
    risk_factors = [f for f in attribution.factors if f.target == "risk"]
    conf_deductions = [f for f in attribution.factors if f.target == "confidence"]
    enriched_graph = _enrich_graph_with_merchants(graph, store)

    return AgentInvestigationResponse(
        claim_id=claim_id,
        cohort=cohort,  # type: ignore[arg-type]
        merchant_id=merchant_id,
        merchant_name=merchant_name,
        bill_amount_pkr=bill_amount_pkr,
        mode=mode,  # type: ignore[arg-type]
        model_name=model_name,
        gemini_model=model_name,
        fallback_reason=fallback_reason,
        active_twists=active_twists,
        verdict=attribution.verdict,
        verdict_category=attribution.verdict_category,
        recommended_action=attribution.recommended_action,
        risk_score=attribution.risk_score,
        risk_score_raw=attribution.risk_score_raw,
        base_risk=attribution.base_risk,
        confidence_score=attribution.confidence_score,
        base_confidence=attribution.base_confidence,
        high_value_review=attribution.high_value_review,
        high_value_reason=attribution.high_value_reason,
        account_freeze_recommended=attribution.account_freeze_recommended,
        attributions=risk_factors,
        confidence_deductions=conf_deductions,
        conflicts=list(attribution.conflicts),
        citations=list(attribution.citations),
        graph=enriched_graph,
        trace=traces,
        executive_summary=executive_summary,
        customer_outcome=attribution.customer_explanation,
        merchant_outcome=attribution.merchant_explanation,
    )


def _investigate_local_deterministic(
    claim_id: str,
    store: DataStore,
    fallback_reason: str | None = None,
) -> AgentInvestigationResponse:
    inv = investigate_claim_deterministic(claim_id, store=store)
    summary = _build_local_executive_summary(
        claim_id=inv.claim_id,
        merchant_name=inv.merchant_name,
        bill_amount_pkr=inv.bill_amount_pkr,
        attribution=inv.attribution,
        graph=inv.graph,
    )
    if fallback_reason:
        summary = f"[Fallback to local_deterministic — {fallback_reason}] {summary}"
    return _assemble_response(
        claim_id=inv.claim_id,
        cohort=inv.cohort,
        merchant_id=inv.merchant_id,
        merchant_name=inv.merchant_name,
        bill_amount_pkr=inv.bill_amount_pkr,
        mode="local_deterministic",
        model_name=None,
        fallback_reason=fallback_reason,
        active_twists=inv.active_twists,
        attribution=inv.attribution,
        traces=inv.tool_traces,
        graph=inv.graph,
        executive_summary=summary,
        store=store,
    )


def _build_vertex_tool_declarations() -> list[Any]:
    """Declare the 5 investigation tools for google-genai Vertex AI function calling."""
    from google.genai import types

    declarations = [
        types.FunctionDeclaration(
            name="get_claim_dossier",
            description="Fetch full claim metadata, account profile, OCR flag, and verbatim citations.",
            parameters=types.Schema(
                type=types.Type.OBJECT,
                properties={
                    "claim_id": types.Schema(type=types.Type.STRING, description="Claim ID such as CLM-001"),
                },
                required=["claim_id"],
            ),
        ),
        types.FunctionDeclaration(
            name="verify_bogo_offer_terms",
            description="Validate claim (and authoritative POS update if present) against offer expiry, valid days, min spend, and excluded items.",
            parameters=types.Schema(
                type=types.Type.OBJECT,
                properties={
                    "claim_id": types.Schema(type=types.Type.STRING, description="Claim ID being verified"),
                },
                required=["claim_id"],
            ),
        ),
        types.FunctionDeclaration(
            name="check_receipt_collisions",
            description="Check duplicate receipt hashes across distinct accounts and reconcile bill against merchant POS log.",
            parameters=types.Schema(
                type=types.Type.OBJECT,
                properties={
                    "claim_id": types.Schema(type=types.Type.STRING, description="Claim ID being checked"),
                },
                required=["claim_id"],
            ),
        ),
        types.FunctionDeclaration(
            name="analyze_entity_cluster",
            description="Run 2-hop entity-link graph BFS over phone/device/address/card/receipt nodes and check 60-minute velocity.",
            parameters=types.Schema(
                type=types.Type.OBJECT,
                properties={
                    "account_id": types.Schema(type=types.Type.STRING, description="Account ID such as ACC-101"),
                },
                required=["account_id"],
            ),
        ),
        types.FunctionDeclaration(
            name="compute_risk_attribution",
            description="Compute deterministic additive risk attribution, confidence score, high-value flag, and policy verdict from gathered evidence.",
            parameters=types.Schema(
                type=types.Type.OBJECT,
                properties={
                    "claim_id": types.Schema(type=types.Type.STRING, description="Claim ID to score"),
                },
                required=["claim_id"],
            ),
        ),
    ]
    return [types.Tool(function_declarations=declarations)]


def _investigate_vertex_ai(
    claim_id: str,
    store: DataStore,
    cfg: Settings,
) -> AgentInvestigationResponse:
    """Execute real multi-step Vertex AI ADC tool-calling loop via google-genai (zero API keys)."""
    from google import genai
    from google.genai import types

    if not cfg.use_enterprise_vertex_ai or not cfg.google_cloud_project:
        raise RuntimeError(
            "Vertex AI mode requires GOOGLE_GENAI_USE_ENTERPRISE=1 and GOOGLE_CLOUD_PROJECT set (ADC only)."
        )

    per_call_timeout_ms = int(min(cfg.vertex_timeout_seconds, 30.0) * 1000)
    client = genai.Client(
        enterprise=True,
        project=cfg.google_cloud_project,
        location=cfg.google_cloud_location,
        http_options=types.HttpOptions(timeout=per_call_timeout_ms),
    )
    tools = _build_vertex_tool_declarations()
    gen_config = types.GenerateContentConfig(
        system_instruction=SYSTEM_INSTRUCTION,
        tools=tools,
        temperature=0.1,
    )

    state: dict[str, Any] = {}
    traces: list[ToolTrace] = []
    claim_obj = store.get_claim(claim_id)
    offer_obj = store.get_offer(claim_obj.offer_id)

    def _run_tool(name: str, args: dict[str, Any]) -> dict[str, Any]:
        t0 = time.perf_counter()
        if name == "get_claim_dossier":
            target_id = str(args.get("claim_id") or claim_id)
            out = get_claim_dossier(target_id, store=store)
            state["dossier"] = out
            summary = (
                f"Loaded {target_id} ({out['merchant_name']}, Rs {out['claim']['bill_amount_pkr']:,.0f}, "
                f"OCR={out['claim']['ocr_quality']})."
            )
            display_args = {"claim_id": target_id}
            trace_out = out
        elif name == "verify_bogo_offer_terms":
            target_id = str(args.get("claim_id") or claim_id)
            clm = store.get_claim(target_id)
            pos = store.get_pos_log_for_claim(target_id)
            out = verify_bogo_offer_terms(
                offer_id=clm.offer_id,
                claim_timestamp=clm.claim_timestamp,
                bill_amount=clm.bill_amount_pkr,
                items=clm.items,
                pos_settled_at=pos.settled_at if pos else None,
                pos_settled_items=pos.settled_items if pos else None,
                pos_authoritative=pos.authoritative_update if pos else False,
                pos_reconciled=pos.settlement_reconciled if pos else True,
                claim_id=target_id,
                pos_log_id=pos.pos_log_id if pos else None,
                store=store,
            )
            state["offer_check"] = out
            summary = f"Checked {clm.offer_id}: {out['violation_count']} violation(s), passed={out['passed']}."
            display_args = {"claim_id": target_id, "offer_id": clm.offer_id}
            trace_out = out
        elif name == "check_receipt_collisions":
            target_id = str(args.get("claim_id") or claim_id)
            clm = store.get_claim(target_id)
            out = check_receipt_collisions(
                receipt_hash=clm.receipt_hash,
                merchant_id=clm.merchant_id,
                claim_id=target_id,
                store=store,
            )
            state["collisions"] = out
            summary = (
                f"dup_hash={out['duplicate_hash_cross_account']}, pos_missing={out['pos_missing']}, "
                f"variance={out['amount_variance_pct']}%, exact_match={out['exact_pos_match']}."
            )
            display_args = {"claim_id": target_id, "receipt_hash": clm.receipt_hash}
            trace_out = out
        elif name == "analyze_entity_cluster":
            target_acct = str(args.get("account_id") or claim_obj.account_id)
            out = analyze_entity_cluster(account_id=target_acct, store=store)
            state["cluster"] = out
            summary = (
                f"Cluster {out['cluster_account_ids']} classified as {out['cluster_classification']} "
                f"(claims_in_60m={out['claims_in_window_60m']})."
            )
            display_args = {"account_id": target_acct}
            trace_out = {k: v for k, v in out.items() if k != "graph"}
        elif name == "compute_risk_attribution":
            # Ensure prerequisite deterministic evidence exists before computing score
            if "dossier" not in state:
                _run_tool("get_claim_dossier", {"claim_id": claim_id})
            if "offer_check" not in state:
                _run_tool("verify_bogo_offer_terms", {"claim_id": claim_id})
            if "collisions" not in state:
                _run_tool("check_receipt_collisions", {"claim_id": claim_id})
            if "cluster" not in state:
                _run_tool("analyze_entity_cluster", {"account_id": claim_obj.account_id})
            out = compute_risk_attribution(
                {
                    "dossier": state["dossier"],
                    "offer_check": state["offer_check"],
                    "collisions": state["collisions"],
                    "cluster": state["cluster"],
                }
            )
            state["attribution"] = out
            summary = (
                f"Verdict {out['verdict']} (risk={out['risk_score']:.2f}, "
                f"confidence={out['confidence_score']:.2f}, high_value={out['high_value_review']})."
            )
            display_args = {"claim_id": claim_id}
            trace_out = out
        else:
            return {"error": f"Unknown tool: {name}"}

        elapsed = round((time.perf_counter() - t0) * 1000, 3)
        traces.append(
            ToolTrace(
                step_index=len(traces) + 1,
                tool_name=name,
                arguments=display_args,
                summary=summary,
                output=trace_out,
                conflicts_detected=list(out.get("conflicts_detected", out.get("conflicts", []))),
                citations=[Citation.model_validate(c) for c in out.get("citations", [])],
                latency_ms=elapsed,
            )
        )
        # Keep model payload compact for graph output
        return trace_out

    contents: list[Any] = [
        types.Content(
            role="user",
            parts=[
                types.Part.from_text(
                    text=(
                        f"Investigate Bogo Liv reward claim {claim_id} (account {claim_obj.account_id}, "
                        f"merchant {offer_obj.merchant_name}, bill Rs {claim_obj.bill_amount_pkr:,.0f}). "
                        f"Active twists in environment: {store.active_twists() or ['none']}. "
                        "Call all five tools in sequence, then write your grounded executive investigation brief."
                    )
                )
            ],
        )
    ]

    max_turns = min(cfg.vertex_max_turns, MAX_VERTEX_AGENT_TURNS)
    deadline = time.monotonic() + cfg.vertex_timeout_seconds
    final_text: str | None = None
    for turn_idx in range(max_turns):
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError(
                f"Vertex AI investigation for {claim_id} exceeded {cfg.vertex_timeout_seconds:.1f}s timeout budget "
                f"after {turn_idx} turn(s)."
            )
        response = client.models.generate_content(
            model=cfg.gemini_model,
            contents=contents,
            config=gen_config,
        )
        candidates = getattr(response, "candidates", None) or []
        if not candidates or not candidates[0].content:
            break
        model_content = candidates[0].content
        contents.append(model_content)

        function_calls = getattr(response, "function_calls", None) or []
        if not function_calls:
            final_text = (getattr(response, "text", None) or "").strip() or None
            break

        fn_response_parts: list[Any] = []
        for fc in function_calls:
            fc_name = str(fc.name)
            fc_args = dict(fc.args or {})
            fc_id = getattr(fc, "id", None)
            tool_result = _run_tool(fc_name, fc_args)
            fn_response_parts.append(
                types.Part.from_function_response(
                    name=fc_name,
                    response={"result": tool_result},
                    id=fc_id,
                )
            )
        contents.append(types.Content(role="user", parts=fn_response_parts))
    else:
        logger.warning(
            "Vertex AI hit max_turns=%d cap for %s; proceeding with deterministic completeness guard.",
            max_turns,
            claim_id,
        )

    # Deterministic completeness guardrail: never skip scoring or routing
    for req_tool, req_args in (
        ("get_claim_dossier", {"claim_id": claim_id}),
        ("verify_bogo_offer_terms", {"claim_id": claim_id}),
        ("check_receipt_collisions", {"claim_id": claim_id}),
        ("analyze_entity_cluster", {"account_id": claim_obj.account_id}),
        ("compute_risk_attribution", {"claim_id": claim_id}),
    ):
        state_key = {
            "get_claim_dossier": "dossier",
            "verify_bogo_offer_terms": "offer_check",
            "check_receipt_collisions": "collisions",
            "analyze_entity_cluster": "cluster",
            "compute_risk_attribution": "attribution",
        }[req_tool]
        if state_key not in state:
            logger.warning("Vertex AI skipped %s for %s; executing deterministically.", req_tool, claim_id)
            _run_tool(req_tool, req_args)

    attribution = AttributionResult.model_validate(state["attribution"])
    graph = EntityGraphPayload.model_validate(state["cluster"]["graph"])
    exec_summary = final_text or _build_local_executive_summary(
        claim_id=claim_id,
        merchant_name=offer_obj.merchant_name,
        bill_amount_pkr=claim_obj.bill_amount_pkr,
        attribution=attribution,
        graph=graph,
    )

    return _assemble_response(
        claim_id=claim_id,
        cohort=claim_obj.cohort,
        merchant_id=claim_obj.merchant_id,
        merchant_name=offer_obj.merchant_name,
        bill_amount_pkr=claim_obj.bill_amount_pkr,
        mode="vertex_ai",
        model_name=cfg.gemini_model,
        fallback_reason=None,
        active_twists=store.active_twists(),
        attribution=attribution,
        traces=traces,
        graph=graph,
        executive_summary=exec_summary,
        store=store,
    )


def investigate_claim(
    claim_id: str,
    store: DataStore | None = None,
    active_settings: Settings | None = None,
    allow_fallback: bool | None = None,
) -> AgentInvestigationResponse:
    """Investigate a single claim in the active agent mode (local_deterministic or vertex_ai).

    Never silently fakes vertex_ai mode on failure: when allow_fallback is False
    (default), Vertex AI errors are logged and re-raised. When allow_fallback is
    True, mode explicitly switches to 'local_deterministic' with fallback_reason set.
    """
    ds = store or get_store()
    cfg = active_settings or default_settings
    should_fallback = cfg.vertex_allow_fallback if allow_fallback is None else allow_fallback

    if cfg.agent_mode == "vertex_ai":
        try:
            return _investigate_vertex_ai(claim_id, store=ds, cfg=cfg)
        except Exception as exc:
            reason = f"vertex_ai_error: {type(exc).__name__}: {exc}"
            logger.exception("Vertex AI investigation failed for %s (%s)", claim_id, reason)
            if should_fallback:
                return _investigate_local_deterministic(claim_id, store=ds, fallback_reason=reason)
            raise RuntimeError(reason) from exc

    return _investigate_local_deterministic(claim_id, store=ds)


def execute_twist(
    twist_id: str,
    store: DataStore | None = None,
    active_settings: Settings | None = None,
    allow_fallback: bool | None = None,
) -> TwistResponse:
    """Inject a twist, compute deterministic Before vs. After DecisionDiff, and run agent on target."""
    ds = store or get_store()
    diff = apply_twist_and_diff(twist_id, store=ds)
    investigation = investigate_claim(
        diff.claim_id,
        store=ds,
        active_settings=active_settings,
        allow_fallback=allow_fallback,
    )
    return TwistResponse(
        diff=diff,
        investigation=investigation,
        active_twists=ds.active_twists(),
    )
