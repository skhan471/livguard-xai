"""Comprehensive Phase 0 & Phase 1 pytest suite for LivGuard XAI."""

from __future__ import annotations

from datetime import datetime

import pytest

from fastapi.testclient import TestClient

from app.agent import investigate_claim
from app.benchmark import run_benchmark, run_twist_suite
from app.config import POLICY, load_settings, parse_bool_env
from app.data_loader import DataStore
from app.main import app
from app.tools import (
    analyze_entity_cluster,
    apply_twist_and_diff,
    check_receipt_collisions,
    get_claim_dossier,
    investigate_claim_deterministic,
    verify_bogo_offer_terms,
)


# ---------------------------------------------------------------------------
# Config & Compliance Tests
# ---------------------------------------------------------------------------
class TestConfigCompliance:
    def test_enterprise_flag_parses_1_and_true_case_insensitive(self) -> None:
        assert parse_bool_env("1") is True
        assert parse_bool_env("true") is True
        assert parse_bool_env("TRUE") is True
        assert parse_bool_env(" True ") is True
        assert parse_bool_env("0") is False
        assert parse_bool_env("false") is False
        assert parse_bool_env("") is False
        assert parse_bool_env(None) is False

    def test_vertex_mode_requires_flag_and_project_ignores_api_keys(self) -> None:
        s_local = load_settings({"GEMINI_API_KEY": "should-be-ignored", "GOOGLE_API_KEY": "also-ignored"})
        assert s_local.runtime_mode == "local_mock"
        assert s_local.use_enterprise_vertex_ai is False
        assert s_local.google_cloud_location == "global"
        assert s_local.port == 8080

        s_vertex_1 = load_settings(
            {
                "GOOGLE_GENAI_USE_ENTERPRISE": "1",
                "GOOGLE_CLOUD_PROJECT": "livguard-demo-proj",
                "GOOGLE_CLOUD_LOCATION": "global",
                "PORT": "9090",
            }
        )
        assert s_vertex_1.runtime_mode == "vertex_ai"
        assert s_vertex_1.port == 9090

        s_vertex_true = load_settings(
            {
                "GOOGLE_GENAI_USE_ENTERPRISE": "TrUe",
                "GOOGLE_CLOUD_PROJECT": "livguard-demo-proj",
            }
        )
        assert s_vertex_true.runtime_mode == "vertex_ai"

        # Flag without project stays safely in local_mock
        s_missing_proj = load_settings({"GOOGLE_GENAI_USE_ENTERPRISE": "1"})
        assert s_missing_proj.runtime_mode == "local_mock"


# ---------------------------------------------------------------------------
# Dataset Integrity Tests
# ---------------------------------------------------------------------------
class TestDatasetIntegrity:
    def test_counts_and_cohorts(self) -> None:
        ds = DataStore()
        claims = ds.get_all_claims()
        assert len(claims) == 30
        assert len(ds.get_all_offers()) == 6
        assert len(ds.get_all_accounts()) == 26
        assert len(ds.list_twists()) == 2

        by_cohort: dict[str, int] = {}
        for c in claims:
            by_cohort[c.cohort] = by_cohort.get(c.cohort, 0) + 1
        assert by_cohort == {
            "fraud_ring": 6,
            "honest_family": 5,
            "conflict": 4,
            "clean_baseline": 15,
        }

    def test_referential_integrity_and_fraud_ring_pos_present(self) -> None:
        ds = DataStore()
        for c in ds.get_all_claims():
            # Every account and offer referenced by a claim must exist
            acct = ds.get_account(c.account_id)
            offer = ds.get_offer(c.offer_id)
            assert c.merchant_id == offer.merchant_id
            assert acct.account_id == c.account_id
            # Parseable ISO timestamp
            datetime.fromisoformat(c.claim_timestamp)

        # Fraud ring claims MUST have POS logs present (amount mismatch, not missing)
        for i in range(1, 7):
            cid = f"CLM-{i:03d}"
            pos = ds.get_pos_log_for_claim(cid)
            assert pos is not None, f"{cid} must have POS log present"
            assert pos.settlement_status == "settled"

        # CLM-011 and CLM-013 intentionally start without POS logs
        assert ds.get_pos_log_for_claim("CLM-011") is None
        assert ds.get_pos_log_for_claim("CLM-013") is None

    def test_fraud_ring_spans_4_accounts_2_hashes_3_merchants_within_38_min(self) -> None:
        ds = DataStore()
        ring = [ds.get_claim(f"CLM-{i:03d}") for i in range(1, 7)]
        assert len({c.account_id for c in ring}) == 4
        assert len({c.receipt_hash for c in ring}) == 2
        assert len({c.merchant_id for c in ring}) == 3
        dts = sorted(datetime.fromisoformat(c.claim_timestamp) for c in ring)
        span_min = (dts[-1] - dts[0]).total_seconds() / 60.0
        assert span_min == pytest.approx(38.0)


# ---------------------------------------------------------------------------
# Individual Deterministic Tool Tests (5 Tools + Citations)
# ---------------------------------------------------------------------------
class TestDeterministicTools:
    def test_tool1_get_claim_dossier_and_blurry_ocr(self) -> None:
        ds = DataStore()
        d12 = get_claim_dossier("CLM-012", store=ds)
        assert d12["ocr_flagged"] is True
        assert d12["conflicts_detected"]
        assert any(c["record_id"] == "CLM-012" for c in d12["citations"])
        assert any(c["record_id"] == "ACC-301" for c in d12["citations"])

    def test_tool2_verify_bogo_offer_terms_expired_and_clean(self) -> None:
        ds = DataStore()
        expired = verify_bogo_offer_terms(
            offer_id="OFF-QKG-EXP",
            claim_timestamp="2026-12-18T19:38:00+05:00",
            bill_amount=3200,
            items=["BBQ Platter Small"],
            claim_id="CLM-006",
            store=ds,
        )
        assert expired["passed"] is False
        assert any(v["code"] == "offer_expired" for v in expired["violations"])
        assert any(c["source_type"] == "offer_term" and c["record_id"] == "OFF-QKG-EXP" for c in expired["citations"])

        clean = verify_bogo_offer_terms(
            offer_id="OFF-RRT-01",
            claim_timestamp="2026-12-19T20:15:00+05:00",  # Saturday
            bill_amount=4200,
            items=["Tikka Karahi", "Seekh Kebab", "Naan Basket"],
            claim_id="CLM-019",
            store=ds,
        )
        assert clean["passed"] is True
        assert clean["violation_count"] == 0

    def test_tool3_check_receipt_collisions_ring_vs_family(self) -> None:
        ds = DataStore()
        ring = check_receipt_collisions("RCPT-HASH-RING-A1", "MER-KBC", "CLM-001", store=ds)
        assert ring["duplicate_hash_cross_account"] is True
        assert ring["amount_mismatch"] is True
        assert ring["pos_missing"] is False
        assert ring["exact_pos_match"] is False
        assert len(ring["distinct_accounts_for_hash"]) == 3

        fam = check_receipt_collisions("RCPT-HASH-FAM-007", "MER-KBC", "CLM-007", store=ds)
        assert fam["duplicate_hash_cross_account"] is False
        assert fam["exact_pos_match"] is True
        assert fam["amount_variance_pct"] == 0.0

    def test_tool4_analyze_entity_cluster_graph_separates_ring_and_family(self) -> None:
        ds = DataStore()
        ring_c = analyze_entity_cluster("ACC-101", store=ds)
        assert ring_c["cluster_classification"] == "collusion_ring"
        assert sorted(ring_c["cluster_account_ids"]) == ["ACC-101", "ACC-102", "ACC-103", "ACC-104"]
        assert ring_c["rapid_velocity_triggered"] is True
        assert ring_c["claims_in_window_60m"] == 6
        assert any(e["edge_type"] == "receipt_collision" for e in ring_c["graph"]["edges"])

        fam_c = analyze_entity_cluster("ACC-201", store=ds)
        assert fam_c["cluster_classification"] == "verified_household"
        assert sorted(fam_c["cluster_account_ids"]) == ["ACC-201", "ACC-202", "ACC-203"]
        assert fam_c["has_cross_account_receipt_collision"] is False
        assert fam_c["rapid_velocity_triggered"] is False
        assert fam_c["unique_payment_last4_count"] == 3
        assert any(e["edge_type"] == "household_link" for e in fam_c["graph"]["edges"])

    def test_every_claim_produces_citations_and_valid_ranges(self) -> None:
        ds = DataStore()
        for claim in ds.get_all_claims():
            inv = investigate_claim_deterministic(claim.claim_id, store=ds)
            assert len(inv.tool_traces) == 5
            assert [t.step_index for t in inv.tool_traces] == [1, 2, 3, 4, 5]
            assert 0.0 <= inv.attribution.risk_score <= 1.0
            assert 0.0 <= inv.attribution.confidence_score <= 1.0
            assert len(inv.attribution.citations) >= 3
            for trace in inv.tool_traces:
                assert len(trace.citations) >= 1, f"{claim.claim_id} tool {trace.tool_name} missing citations"


# ---------------------------------------------------------------------------
# Exact Math Checks for Conflict Cases & High-Value Flag
# ---------------------------------------------------------------------------
class TestApprovedMathFixesAndFlags:
    def test_clm_012_blurry_ocr_escalates_at_060(self) -> None:
        inv = investigate_claim_deterministic("CLM-012", store=DataStore())
        assert inv.attribution.confidence_score == pytest.approx(0.60)
        assert inv.attribution.verdict_category == "ESCALATE"

    def test_clm_013_missing_pos_escalates_at_060(self) -> None:
        inv = investigate_claim_deterministic("CLM-013", store=DataStore())
        assert inv.attribution.confidence_score == pytest.approx(0.60)
        assert inv.attribution.verdict_category == "ESCALATE"

    def test_clm_014_unreconciled_timestamp_conflict_escalates_at_055(self) -> None:
        inv = investigate_claim_deterministic("CLM-014", store=DataStore())
        assert inv.attribution.confidence_score == pytest.approx(0.55)
        assert inv.attribution.verdict_category == "ESCALATE"

    def test_clm_015_rs450_gap_manual_override_escalates_at_060(self) -> None:
        inv = investigate_claim_deterministic("CLM-015", store=DataStore())
        assert inv.attribution.risk_score == pytest.approx(0.30)
        assert inv.attribution.confidence_score == pytest.approx(0.60)
        assert inv.attribution.verdict_category == "ESCALATE"

    def test_clm_011_pre_twist_escalates_at_060(self) -> None:
        inv = investigate_claim_deterministic("CLM-011", store=DataStore())
        assert inv.attribution.confidence_score == pytest.approx(0.60)
        assert inv.attribution.verdict_category == "ESCALATE"
        assert inv.graph.cluster_classification == "pending_household"

    def test_high_value_legitimate_dinners_approve_with_flag(self) -> None:
        ds = DataStore()
        for cid in ("CLM-022", "CLM-028"):
            inv = investigate_claim_deterministic(cid, store=ds)
            assert inv.bill_amount_pkr >= POLICY.high_value_threshold_pkr
            assert inv.attribution.verdict_category == "APPROVE"
            assert inv.attribution.high_value_review is True
            assert inv.attribution.high_value_reason is not None
            assert "HIGH-VALUE REVIEW" in inv.attribution.recommended_action


# ---------------------------------------------------------------------------
# 30-Claim Benchmark & Twist A / Twist B Verification
# ---------------------------------------------------------------------------
class TestBenchmarkAndTwists:
    def test_30_claim_benchmark_invariants(self) -> None:
        summary = run_benchmark()
        assert summary.total_claims == 30
        assert summary.passed_claims == 30
        assert summary.overall_accuracy_pct == 100.0
        assert summary.fraud_ring_total == 6
        assert summary.fraud_ring_rejected == 6
        assert summary.fraud_ring_recall_pct == 100.0
        assert summary.honest_family_total == 5
        assert summary.honest_family_approved == 4
        assert summary.honest_family_escalated == 1
        assert summary.honest_family_false_positives == 0
        assert summary.honest_family_fpr_pct == 0.0
        assert summary.conflict_total == 4
        assert summary.conflict_escalated == 4
        assert summary.escalation_accuracy_pct == 100.0
        assert summary.clean_baseline_total == 15
        assert summary.clean_baseline_approved == 15
        assert "CLM-022" in summary.high_value_flagged_claim_ids
        assert "CLM-028" in summary.high_value_flagged_claim_ids

    def test_twist_a_flips_clm_019_approve_to_reject_at_066_risk(self) -> None:
        ds = DataStore()
        diff = apply_twist_and_diff("twist_a_invalidation", store=ds)
        assert diff.claim_id == "CLM-019"
        assert diff.verdict_changed is True
        assert diff.before.verdict == "APPROVE_PAYOUT"
        assert diff.before.risk_score == pytest.approx(0.01)
        assert diff.before.confidence_score == pytest.approx(0.95)
        assert diff.after.verdict_category == "REJECT"
        assert diff.after.verdict == "REJECT_POLICY_VIOLATION"
        assert diff.after.account_freeze_recommended is False
        assert diff.after.risk_score == pytest.approx(0.66)
        assert diff.after.confidence_score == pytest.approx(0.75)
        assert "Family Platter" in diff.customer_explanation
        assert "OFF-RRT-01" in diff.merchant_explanation
        assert "POS-019" in diff.merchant_explanation

    def test_twist_b_flips_clm_011_escalate_to_approve_at_095_conf(self) -> None:
        ds = DataStore()
        diff = apply_twist_and_diff("twist_b_exoneration", store=ds)
        assert diff.claim_id == "CLM-011"
        assert diff.verdict_changed is True
        assert diff.before.verdict == "ESCALATE_MERCHANT_AUDIT"
        assert diff.before.confidence_score == pytest.approx(0.60)
        assert diff.after.verdict == "APPROVE_PAYOUT"
        assert diff.after.confidence_score == pytest.approx(0.95)
        assert diff.after.risk_score == pytest.approx(0.00)
        assert any(f.key == "verified_household" and f.delta == -0.28 for f in diff.after.factors)
        assert "POS-011" in diff.customer_explanation
        assert "POS-011" in diff.merchant_explanation

    def test_reset_restores_clean_state_and_audit_log(self) -> None:
        ds = DataStore()
        entry = ds.record_audit_entry("CLM-001", "REJECT_FREEZE", "Confirmed duplicate hash ring.")
        assert entry.entry_id == "AUD-0001"
        ds.apply_twist("twist_a_invalidation")
        assert ds.active_twists() == ["twist_a_invalidation"]
        assert len(ds.get_audit_log()) == 1

        ds.reset()
        assert ds.active_twists() == []
        assert ds.get_audit_log() == []
        inv_after_reset = investigate_claim_deterministic("CLM-019", store=ds)
        assert inv_after_reset.attribution.verdict == "APPROVE_PAYOUT"

    def test_run_twist_suite_helper(self) -> None:
        suite = run_twist_suite()
        assert suite["twist_a_invalidation"].verdict_changed is True
        assert suite["twist_b_exoneration"].verdict_changed is True


# ---------------------------------------------------------------------------
# Phase 2: Dual-Mode Agent & FastAPI Integration Tests (All 7 Endpoints + UI)
# ---------------------------------------------------------------------------
class TestAgentAndFastAPI:
    def test_agent_local_deterministic_response_schema_and_merchant_nodes(self) -> None:
        res = investigate_claim("CLM-001", store=DataStore())
        assert res.claim_id == "CLM-001"
        assert res.mode == "local_deterministic"
        assert res.gemini_model is None
        assert res.verdict == "REJECT_FREEZE_RING"
        assert res.risk_score == pytest.approx(0.97)
        assert res.confidence_score == pytest.approx(0.95)
        assert res.account_freeze_recommended is True
        assert len(res.trace) == 5
        assert len(res.attributions) >= 3
        assert res.confidence_deductions == []
        assert len(res.citations) >= 3
        assert res.executive_summary
        assert res.customer_outcome
        assert res.merchant_outcome
        # Graph includes merchant nodes for visualization without breaking 4-account ring BFS
        node_types = {n.node_type for n in res.graph.nodes}
        assert {"account", "phone", "device", "address", "card", "receipt", "merchant"}.issubset(node_types)
        assert sorted(res.graph.cluster_account_ids) == ["ACC-101", "ACC-102", "ACC-103", "ACC-104"]

    def test_vertex_mode_config_reports_vertex_ai_agent_mode(self) -> None:
        s = load_settings(
            {
                "GOOGLE_GENAI_USE_ENTERPRISE": "1",
                "GOOGLE_CLOUD_PROJECT": "test-project-id",
                "GOOGLE_CLOUD_LOCATION": "global",
                "GEMINI_MODEL": "gemini-2.5-flash",
            }
        )
        assert s.agent_mode == "vertex_ai"
        assert s.gemini_model == "gemini-2.5-flash"

    def test_fastapi_root_and_all_7_endpoints(self) -> None:
        client = TestClient(app)

        # Ensure clean baseline before and after test
        reset_init = client.post("/api/reset")
        assert reset_init.status_code == 200
        assert reset_init.json()["status"] == "reset"

        try:
            # 1. Root HTML serves workbench
            root = client.get("/")
            assert root.status_code == 200
            assert "LivGuard XAI" in root.text
            assert "/static/app.js" in root.text
            assert "/static/graph.js" in root.text

            # 2. Static assets served
            assert client.get("/static/app.js").status_code == 200
            assert client.get("/static/graph.js").status_code == 200

            # 3. GET /health
            health = client.get("/health")
            assert health.status_code == 200
            hdata = health.json()
            assert hdata["status"] == "ok"
            assert hdata["mode"] == "local_mock"
            assert hdata["agent_mode"] == "local_deterministic"
            assert hdata["claim_count"] == 30

            # 4. GET /api/claims
            claims_resp = client.get("/api/claims")
            assert claims_resp.status_code == 200
            cdata = claims_resp.json()
            assert len(cdata["claims"]) == 30
            assert cdata["active_twists"] == []

            # 5. POST /api/investigate/{claim_id}
            inv_ring = client.post("/api/investigate/CLM-001")
            assert inv_ring.status_code == 200
            assert inv_ring.json()["verdict"] == "REJECT_FREEZE_RING"
            assert inv_ring.json()["account_freeze_recommended"] is True

            inv_fam = client.post("/api/investigate/CLM-007")
            assert inv_fam.status_code == 200
            assert inv_fam.json()["verdict"] == "APPROVE_PAYOUT"
            assert inv_fam.json()["risk_score"] == pytest.approx(0.0)
            assert inv_fam.json()["graph"]["cluster_classification"] == "verified_household"

            inv_gap = client.post("/api/investigate/CLM-013")
            assert inv_gap.status_code == 200
            assert inv_gap.json()["verdict"] == "ESCALATE_MERCHANT_AUDIT"
            assert inv_gap.json()["confidence_score"] == pytest.approx(0.60)
            assert len(inv_gap.json()["confidence_deductions"]) == 1

            # 404 check on missing claim
            assert client.post("/api/investigate/CLM-999").status_code == 404

            # 6. POST /api/twist/twist_a_invalidation & twist_b_exoneration
            ta = client.post("/api/twist/twist_a_invalidation")
            assert ta.status_code == 200
            ta_data = ta.json()
            assert ta_data["diff"]["verdict_changed"] is True
            assert ta_data["diff"]["before"]["verdict"] == "APPROVE_PAYOUT"
            assert ta_data["diff"]["after"]["verdict"] == "REJECT_POLICY_VIOLATION"
            assert ta_data["investigation"]["risk_score"] == pytest.approx(0.66)
            assert ta_data["investigation"]["confidence_score"] == pytest.approx(0.75)

            tb = client.post("/api/twist/twist_b_exoneration")
            assert tb.status_code == 200
            tb_data = tb.json()
            assert tb_data["diff"]["verdict_changed"] is True
            assert tb_data["diff"]["before"]["verdict"] == "ESCALATE_MERCHANT_AUDIT"
            assert tb_data["diff"]["after"]["verdict"] == "APPROVE_PAYOUT"
            assert tb_data["investigation"]["confidence_score"] == pytest.approx(0.95)
            assert tb_data["investigation"]["risk_score"] == pytest.approx(0.0)
            assert set(tb_data["active_twists"]) == {"twist_a_invalidation", "twist_b_exoneration"}

            assert client.post("/api/twist/unknown_twist").status_code == 404

            # 7. POST /api/decision/{claim_id}
            dec = client.post(
                "/api/decision/CLM-001",
                json={"decision": "REJECT_FREEZE_RING", "rationale": "Confirmed duplicate receipt ring."},
            )
            assert dec.status_code == 200
            dec_data = dec.json()
            assert dec_data["entry_id"] == "AUD-0001"
            assert dec_data["decision"] == "REJECT_FREEZE_RING"

            bad_dec = client.post("/api/decision/CLM-001", json={"decision": "INVALID_ACTION"})
            assert bad_dec.status_code == 422

            # Verify audit log persists in GET /api/claims
            after_claims = client.get("/api/claims").json()
            assert len(after_claims["audit_log"]) == 1
            clm001 = next(c for c in after_claims["claims"] if c["claim_id"] == "CLM-001")
            assert clm001["latest_decision"]["decision"] == "REJECT_FREEZE_RING"

            # 8. POST /api/benchmark
            bm = client.post("/api/benchmark")
            assert bm.status_code == 200
            bm_data = bm.json()
            assert bm_data["total_claims"] == 30
            assert bm_data["passed_claims"] == 30
            assert bm_data["fraud_ring_recall_pct"] == 100.0
            assert bm_data["honest_family_fpr_pct"] == 0.0
            assert bm_data["escalation_accuracy_pct"] == 100.0

            # 9. POST /api/reset restores clean state
            rst = client.post("/api/reset")
            assert rst.status_code == 200
            assert rst.json()["active_twists"] == []
            assert rst.json()["audit_log_count"] == 0

            inv_restored = client.post("/api/investigate/CLM-019").json()
            assert inv_restored["verdict"] == "APPROVE_PAYOUT"
        finally:
            client.post("/api/reset")


# ---------------------------------------------------------------------------
# Phase 3: Production Hardening, Fallback Transparency & Smoke Preflight Tests
# ---------------------------------------------------------------------------
class TestPhase3Hardening:
    def test_health_and_response_expose_model_name_and_fallback_reason(self) -> None:
        client = TestClient(app)
        health = client.get("/health").json()
        assert "model_name" in health
        assert health["model_name"] is None

        inv = client.post("/api/investigate/CLM-001").json()
        assert inv["model_name"] is None
        assert inv["fallback_reason"] is None

    def test_vertex_config_safety_caps_and_strict_default(self) -> None:
        s = load_settings(
            {
                "GOOGLE_GENAI_USE_ENTERPRISE": "1",
                "GOOGLE_CLOUD_PROJECT": "proj-123",
                "VERTEX_MAX_TURNS": "99",  # clamped to <= 12
                "VERTEX_TIMEOUT_SECONDS": "30",
            }
        )
        assert s.vertex_max_turns == 12
        assert s.vertex_timeout_seconds == 30.0
        assert s.vertex_allow_fallback is False

    def test_vertex_failure_never_silently_fakes_vertex_mode(self, monkeypatch: pytest.MonkeyPatch) -> None:
        import app.agent as agent_mod

        def _boom(*args, **kwargs):
            raise ConnectionError("Simulated ADC failure")

        monkeypatch.setattr(agent_mod, "_investigate_vertex_ai", _boom)
        vertex_cfg = load_settings(
            {
                "GOOGLE_GENAI_USE_ENTERPRISE": "1",
                "GOOGLE_CLOUD_PROJECT": "fake-proj",
                "GOOGLE_CLOUD_LOCATION": "global",
            }
        )

        # Strict mode (default) surfaces error
        with pytest.raises(RuntimeError, match="Simulated ADC failure"):
            investigate_claim("CLM-001", store=DataStore(), active_settings=vertex_cfg, allow_fallback=False)

        # Explicit fallback reports local_deterministic + fallback_reason transparently
        res = investigate_claim("CLM-001", store=DataStore(), active_settings=vertex_cfg, allow_fallback=True)
        assert res.mode == "local_deterministic"
        assert res.model_name is None
        assert res.fallback_reason is not None
        assert "Simulated ADC failure" in res.fallback_reason
        assert "Fallback to local_deterministic" in res.executive_summary

    def test_smoke_vertex_rejects_api_keys_and_missing_env(self, monkeypatch: pytest.MonkeyPatch) -> None:
        from scripts.smoke_vertex import run_smoke_check

        monkeypatch.setenv("GEMINI_API_KEY", "forbidden-test-key")
        monkeypatch.delenv("GOOGLE_API_KEY", raising=False)
        assert run_smoke_check() == 1

        monkeypatch.delenv("GEMINI_API_KEY", raising=False)
        monkeypatch.setenv("GOOGLE_API_KEY", "forbidden-test-key-2")
        assert run_smoke_check() == 1

        monkeypatch.delenv("GOOGLE_API_KEY", raising=False)
        monkeypatch.delenv("GOOGLE_GENAI_USE_ENTERPRISE", raising=False)
        monkeypatch.delenv("GOOGLE_CLOUD_PROJECT", raising=False)
        assert run_smoke_check() == 1
