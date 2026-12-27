"""Live Vertex AI ADC smoke check for Cloud Shell / Cloud Run preflight verification.

Usage (inside Google Cloud Shell with credited project selected):
    export GOOGLE_GENAI_USE_ENTERPRISE=1
    export GOOGLE_CLOUD_PROJECT=YOUR_PROJECT_ID
    export GOOGLE_CLOUD_LOCATION=global
    export GEMINI_MODEL=gemini-2.5-flash
    python scripts/smoke_vertex.py

Exits non-zero if any Gemini API key env var is set, Vertex AI ADC env is missing,
a call errors, or the agent falls back to local_deterministic.
"""

from __future__ import annotations

import os
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.agent import investigate_claim  # noqa: E402
from app.config import load_settings  # noqa: E402
from app.data_loader import DataStore  # noqa: E402


def run_smoke_check(claim_id: str = "CLM-001") -> int:
    # 1. Enforce zero Gemini API keys
    forbidden_keys = [k for k in ("GEMINI_API_KEY", "GOOGLE_API_KEY") if os.environ.get(k)]
    if forbidden_keys:
        print(
            f"[FAIL] Forbidden API key env var(s) detected: {', '.join(forbidden_keys)}. "
            "Unset them and use Vertex AI Application Default Credentials only.",
            file=sys.stderr,
        )
        return 1

    # 2. Load & validate Vertex AI ADC environment
    cfg = load_settings(dict(os.environ))
    print(
        "[INFO] Config check: "
        f"GOOGLE_GENAI_USE_ENTERPRISE={cfg.use_enterprise_vertex_ai}, "
        f"GOOGLE_CLOUD_PROJECT={cfg.google_cloud_project!r}, "
        f"GOOGLE_CLOUD_LOCATION={cfg.google_cloud_location!r}, "
        f"GEMINI_MODEL={cfg.gemini_model!r}"
    )

    if cfg.agent_mode != "vertex_ai":
        print(
            "[FAIL] Agent mode resolved to 'local_deterministic'. "
            "Set GOOGLE_GENAI_USE_ENTERPRISE=1 and GOOGLE_CLOUD_PROJECT=<PROJECT_ID>.",
            file=sys.stderr,
        )
        return 1

    # 3. Execute one real multi-step investigation strictly in vertex_ai mode
    t0 = time.perf_counter()
    try:
        result = investigate_claim(
            claim_id,
            store=DataStore(),
            active_settings=cfg,
            allow_fallback=False,
        )
    except Exception as exc:
        elapsed_ms = (time.perf_counter() - t0) * 1000
        print(f"[FAIL] Vertex AI smoke test errored after {elapsed_ms:.1f} ms: {exc}", file=sys.stderr)
        return 1

    elapsed_s = time.perf_counter() - t0
    print(f"[PASS] Elapsed time      : {elapsed_s:.2f}s ({elapsed_s * 1000:.0f} ms)")
    print(f"[INFO] Active mode       : {result.mode}")
    print(f"[INFO] Model name        : {result.model_name}")
    print(f"[INFO] Fallback reason   : {result.fallback_reason}")
    print(f"[INFO] Tool trace count  : {len(result.trace)} -> {[t.tool_name for t in result.trace]}")
    print(f"[INFO] Risk / Confidence : {result.risk_score:.2f} / {result.confidence_score:.2f}")
    print(f"[INFO] Final verdict     : {result.verdict}")
    print(f"[INFO] Executive summary : {result.executive_summary}")

    if result.mode != "vertex_ai":
        print(f"[FAIL] Expected mode='vertex_ai', got mode='{result.mode}'.", file=sys.stderr)
        return 1
    if result.fallback_reason is not None:
        print(f"[FAIL] Unexpected fallback_reason: {result.fallback_reason}", file=sys.stderr)
        return 1
    if len(result.trace) < 5:
        print(f"[FAIL] Expected 5 tool trace steps, got {len(result.trace)}.", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(run_smoke_check())
