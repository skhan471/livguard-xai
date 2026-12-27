"""Runtime configuration and deterministic policy constants for LivGuard XAI.

Compliance invariant:
- Never read or require GEMINI_API_KEY or GOOGLE_API_KEY.
- Vertex AI / Agent Platform calls (Phase 3) use Application Default Credentials
  with GOOGLE_GENAI_USE_ENTERPRISE set to "1" or "true" (case-insensitive).
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

BASE_DIR: Path = Path(__file__).resolve().parent.parent
DATA_DIR: Path = BASE_DIR / "data"


def parse_bool_env(value: str | None, default: bool = False) -> bool:
    """Parse boolean environment flags strictly accepting '1' or 'true' (case-insensitive)."""
    if value is None:
        return default
    return value.strip().lower() in {"1", "true"}


@dataclass(frozen=True)
class PolicyWeights:
    """Deterministic additive risk attribution & confidence policy constants."""

    # Baselines
    base_risk: float = 0.15
    base_confidence: float = 0.95

    # Risk (+) weights
    weight_duplicate_receipt_hash: float = 0.45
    weight_rapid_velocity: float = 0.22
    weight_offer_rule_violation: float = 0.18
    weight_pos_amount_mismatch: float = 0.15
    weight_pos_eligibility_discrepancy: float = 0.15

    # Risk (-) protective adjustments
    weight_verified_household: float = -0.28
    weight_exact_pos_match: float = -0.14

    # Confidence (-) deductions
    penalty_missing_pos: float = -0.35
    penalty_blurry_ocr: float = -0.35
    penalty_timestamp_conflict: float = -0.20
    penalty_unreconciled_offer_window: float = -0.20
    penalty_unverified_manual_override: float = -0.35

    # Routing & rule thresholds
    confidence_escalation_threshold: float = 0.65  # strict < 0.65 -> ESCALATE
    risk_rejection_threshold: float = 0.60  # >= 0.60 (with conf >= 0.65) -> REJECT
    pos_variance_tolerance_pct: float = 5.0
    rapid_velocity_window_minutes: int = 60
    rapid_velocity_min_claims: int = 3
    high_value_threshold_pkr: float = 5000.0


@dataclass(frozen=True)
class Settings:
    """Application settings loaded from environment variables (zero API keys)."""

    data_dir: Path
    port: int
    use_enterprise_vertex_ai: bool
    google_cloud_project: str | None
    google_cloud_location: str
    gemini_model: str
    vertex_max_turns: int
    vertex_timeout_seconds: float
    vertex_allow_fallback: bool
    policy: PolicyWeights

    @property
    def runtime_mode(self) -> str:
        """Return active runtime mode: 'vertex_ai' when ADC env is complete, else 'local_mock'."""
        if self.use_enterprise_vertex_ai and self.google_cloud_project:
            return "vertex_ai"
        return "local_mock"

    @property
    def agent_mode(self) -> str:
        """Return active agent orchestration mode: 'vertex_ai' or 'local_deterministic'."""
        if self.use_enterprise_vertex_ai and self.google_cloud_project:
            return "vertex_ai"
        return "local_deterministic"


def load_settings(env: dict[str, str] | None = None) -> Settings:
    """Build Settings from the provided mapping or process environment.

    Intentionally ignores GEMINI_API_KEY and GOOGLE_API_KEY.
    """
    source = os.environ if env is None else env
    use_enterprise = parse_bool_env(source.get("GOOGLE_GENAI_USE_ENTERPRISE"), default=False)
    project_raw = source.get("GOOGLE_CLOUD_PROJECT")
    project = project_raw.strip() if project_raw and project_raw.strip() else None
    location_raw = source.get("GOOGLE_CLOUD_LOCATION")
    location = location_raw.strip() if location_raw and location_raw.strip() else "global"
    model_raw = source.get("GEMINI_MODEL")
    model = model_raw.strip() if model_raw and model_raw.strip() else "gemini-2.5-flash"
    port_raw = source.get("PORT", "8080")
    try:
        port = int(port_raw)
    except ValueError:
        port = 8080

    max_turns_raw = source.get("VERTEX_MAX_TURNS", "8")
    try:
        vertex_max_turns = max(1, min(12, int(max_turns_raw)))
    except ValueError:
        vertex_max_turns = 8

    timeout_raw = source.get("VERTEX_TIMEOUT_SECONDS", "45")
    try:
        vertex_timeout_seconds = max(5.0, min(120.0, float(timeout_raw)))
    except ValueError:
        vertex_timeout_seconds = 45.0

    vertex_allow_fallback = parse_bool_env(source.get("VERTEX_ALLOW_FALLBACK"), default=False)

    return Settings(
        data_dir=DATA_DIR,
        port=port,
        use_enterprise_vertex_ai=use_enterprise,
        google_cloud_project=project,
        google_cloud_location=location,
        gemini_model=model,
        vertex_max_turns=vertex_max_turns,
        vertex_timeout_seconds=vertex_timeout_seconds,
        vertex_allow_fallback=vertex_allow_fallback,
        policy=PolicyWeights(),
    )


POLICY = PolicyWeights()
settings = load_settings()
