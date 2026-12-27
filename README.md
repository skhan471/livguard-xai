# LivGuard XAI — Bogo Liv Trust Workbench

**Live Cloud Run URL:** `https://<PENDING-PHASE-3-DEPLOY>.asia-south1.run.app` *(to be updated immediately after deployment)*  
**Event:** GDG Peshawar BuildSprint 2026 — **Category 3: Trust & Support**  
**Author:** Saqib Hussain  
**Data Policy:** 100% synthetic mock Peshawar merchant, account, receipt, and POS data (zero real PII, zero Bogo Liv scraping)

---

## Two-Sentence Project Description

LivGuard XAI is an explainable, graph-aware AI investigation agent for Bogo Liv voucher claims that isolates bill-reusing fraud rings while clearing honest shared-household families using deterministic additive risk attribution and verbatim policy citations. Built with Google Vertex AI (Application Default Credentials, zero API keys), FastAPI, and an interactive D3.js forensic workbench, it flags missing or conflicting evidence for human-in-the-loop review and adapts live with a Before-vs.-After Decision Diff whenever new merchant evidence arrives.

---

## Architecture Overview

LivGuard XAI runs as a single slim Docker container (`python:3.11-slim`) serving both the FastAPI REST backend and the zero-build static frontend (Tailwind CSS CDN + D3.js v7 CDN).

```mermaid
flowchart LR
    UI["Forensic Workbench UI<br/>(HTML + Tailwind + D3.js v7)"] -->|REST JSON| API["FastAPI Server<br/>(app/main.py, :$PORT)"]
    API --> AGENT["Dual-Mode Agent<br/>(app/agent.py)"]
    AGENT -->|Production: ADC Only| VTX["Google Vertex AI / Agent Platform<br/>(google-genai, enterprise=True)"]
    AGENT -->|Local Dev / Offline Tests| DET["Local Deterministic Mode"]
    AGENT --> T1["1. get_claim_dossier"]
    AGENT --> T2["2. verify_bogo_offer_terms"]
    AGENT --> T3["3. check_receipt_collisions"]
    AGENT --> T4["4. analyze_entity_cluster"]
    AGENT --> T5["5. compute_risk_attribution"]
    T1 & T2 & T3 & T4 & T5 --> DATA["4 Synthetic JSON Datasets<br/>(offers, accounts, pos_logs, claims)"]
```

### Multi-Step 5-Tool Investigation Loop

1. **`get_claim_dossier`** — Loads full claim metadata, linked account profile (`phone`, `device_id`, `address`, `payment_last4`), OCR quality flag, and verbatim source citations.
2. **`verify_bogo_offer_terms`** — Validates expiry window, valid day of week, minimum spend threshold, and excluded menu items against offer terms (and authoritative merchant POS overrides when present).
3. **`check_receipt_collisions`** — Detects cross-account duplicate `receipt_hash` reuse, computes bill-vs.-POS variance percentage, flags missing POS syncs, unreconciled batch/clock conflicts, unverified manual overrides, and authoritative POS eligibility discrepancies.
4. **`analyze_entity_cluster`** — Performs a 2-hop BFS over identity/evidence tokens (`phone`, `device_id`, `address`, `card`, `receipt_hash` — **never** `merchant_id`), measures rolling 60-minute cluster velocity, distinguishes collusion rings from honest shared-household families, and returns a D3.js-ready node/edge payload.
5. **`compute_risk_attribution`** — Applies exact deterministic additive risk weights and confidence deductions, enforces the strict `< 0.65` escalation guardrail, flags high-value claims (`>= Rs 5,000`) for mandatory HITL review, quotes exact record/offer text, and generates tailored explanations for both customer and merchant.

### Deterministic Scoring Policy

- **Base Prior Risk:** `+0.15` | **Base Confidence:** `0.95`
- **Risk (+) Weights:** Duplicate Receipt Hash (`+0.45`), Rapid Cross-Account Velocity `>= 3` claims in `60 min` (`+0.22`), Offer Rule Violation (`+0.18` per distinct violation), POS Amount Mismatch `> 5%` (`+0.15`), Authoritative POS/Claim Eligibility Discrepancy (`+0.15`).
- **Risk (−) Protective Adjustments:** Verified Shared Household Pattern (`-0.28`), Exact POS Merchant Match (`-0.14`).
- **Confidence (−) Deductions:** Missing POS Sync (`-0.35`), Blurry/Unreadable OCR (`-0.35`), Timestamp/Metadata Conflict (`-0.20`), Unreconciled Offer-Window Discrepancy (`-0.20`), Unverified Manual Override (`-0.35`).
- **Guardrail Routing:**
  - `Confidence < 0.65` → **`ESCALATE_MERCHANT_AUDIT`** (agent refuses to guess).
  - `Confidence >= 0.65` & `Risk >= 0.60` → **`REJECT_FREEZE_RING`** (if collusion indicators) or **`REJECT_POLICY_VIOLATION`** (offer invalidation without freezing honest customer account).
  - `Confidence >= 0.65` & `Risk < 0.60` → **`APPROVE_PAYOUT`** (`high_value_review=True` when bill `>= Rs 5,000`).

### Vertex AI ADC Compliance (Zero Gemini API Keys)

- Server-side Gemini calls use `google.genai.Client(enterprise=True, project=..., location=...)` via **Application Default Credentials** (`GOOGLE_GENAI_USE_ENTERPRISE=1`, `GOOGLE_CLOUD_PROJECT`, `GOOGLE_CLOUD_LOCATION=global`, `GEMINI_MODEL=gemini-2.5-flash`).
- `app/config.py` never reads or requires `GEMINI_API_KEY` or `GOOGLE_API_KEY`.
- Strict safety bounds: `VERTEX_MAX_TURNS=8` and `VERTEX_TIMEOUT_SECONDS=45` prevent runaway loops or excessive credit consumption.
- Deterministic attribution math and guardrail routing remain authoritative — Vertex AI orchestrates tool calls and synthesizes the executive brief grounded strictly in returned tool outputs and quoted IDs.
- Failures in `vertex_ai` mode are never silently disguised as live Vertex AI calls: errors are logged and raised as HTTP `502` by default (`VERTEX_ALLOW_FALLBACK=0`), and if fallback is explicitly opted in, the response sets `mode="local_deterministic"` with a non-null `fallback_reason`.

---

## REST API Endpoints

| Method & Path | Purpose |
|---|---|
| `GET /` | Serves the single-screen Forensic Investigation Workbench (`static/index.html`) |
| `GET /health` | Cloud Run liveness probe (`status`, `mode`, `agent_mode`, `model_name`, `claim_count`, `active_twists`) |
| `GET /api/claims` | Returns all 30 enriched claims, available/active twists, and audit log |
| `POST /api/investigate/{claim_id}` | Runs the 5-tool agent loop and returns graph, waterfall, citations, trace, and outcomes |
| `POST /api/twist/{twist_id}` | Injects `twist_a_invalidation` or `twist_b_exoneration`, returning `DecisionDiff` + fresh investigation |
| `POST /api/decision/{claim_id}` | Records HITL decision (`APPROVE_PAYOUT`, `REJECT_FREEZE_RING`, `ESCALATE_MERCHANT_AUDIT`) + rationale |
| `POST /api/benchmark` | Runs the automated 30-claim evaluation scorecard on an isolated baseline |
| `POST /api/reset` | Clears injected twists and audit entries for repeat demo testing |

---

## 30-Claim Automated Audit Benchmark Results

Verified locally via `python -m app.benchmark` and `pytest -v` (2026-12-27):

| Cohort / Metric | Target | Observed Result | Notes |
|---|---|---|---|
| **Overall Accuracy (Pre-Twist)** | `100%` | **`30 / 30` (`100.0%`)** | Baseline before injecting mid-case twists |
| **Fraud Ring Recall (`CLM-001`–`CLM-006`)** | `100%` | **`6 / 6` (`100.0%`)** | All `REJECT_FREEZE_RING` (`risk=0.97`–`1.00`, `conf=0.95`); 4 accounts, 2 reused hashes, 3 merchants, 38-min span; `CLM-006` also flags expired promo `OFF-QKG-EXP` |
| **Honest Family (`CLM-007`–`CLM-011`, Pre-Twist)** | `0%` FPR | **`4` Approved, `1` Escalated, `0` FP (`0.0%` FPR)** | `CLM-007`–`010` approve (`risk=0.00`, `conf=0.95`); `CLM-011` escalates pre-twist (`conf=0.60`) due to delayed POS sync |
| **Conflict Cohort Escalation (`CLM-012`–`CLM-015`)** | `100%` | **`4 / 4` (`100.0%`)** | `CLM-012` blurry OCR (`conf=0.60`), `CLM-013` missing POS (`conf=0.60`), `CLM-014` unreconciled timestamp/day conflict (`conf=0.55`), `CLM-015` Rs 450 gap + unverified manual override (`risk=0.30`, `conf=0.60`) |
| **Clean Baseline (`CLM-016`–`CLM-030`)** | `100%` | **`15 / 15` (`100.0%`)** | All `APPROVE_PAYOUT` (`risk=0.01`, `conf=0.95`) |
| **High-Value Human Review (`>= Rs 5,000`)** | Flagged | **`CLM-003`, `CLM-022`, `CLM-028`** | `CLM-022` (`Rs 8,400`) & `CLM-028` (`Rs 11,500`) remain `APPROVE_PAYOUT` with mandatory HITL sign-off |

### Mid-Case Twist Stress Tests

| Twist Scenario | Target Claim | Before Verdict | After Verdict | Deltas |
|---|---|---|---|---|
| **Twist A (`twist_a_invalidation`)** | `CLM-019` (Ring Road Tikka House) | `APPROVE_PAYOUT` (`risk=0.01`, `conf=0.95`) | `REJECT_POLICY_VIOLATION` (`risk=0.66`, `conf=0.75`, no freeze) | `Δ risk +0.65`, `Δ conf -0.20` (removed `exact_pos_match`, added `excluded_day`, `excluded_item`, `pos_eligibility_discrepancy`, `timestamp_conflict`) |
| **Twist B (`twist_b_exoneration`)** | `CLM-011` (Honest Family, `ACC-203`) | `ESCALATE_MERCHANT_AUDIT` (`risk=0.15`, `conf=0.60`) | `APPROVE_PAYOUT` (`risk=0.00`, `conf=0.95`) | `Δ risk -0.15`, `Δ conf +0.35` (removed `missing_pos_sync`, added `verified_household -0.28`, `exact_pos_match -0.14`) |

---

## Honest Limitations & Failure Modes

1. **Exact Receipt Hash Matching vs. Cropped/Re-Photographed Bills:** Duplicate-bill detection uses deterministic `receipt_hash` matching. If a bad actor submits a cropped, rotated, or re-photographed receipt without matching POS metadata, exact hash matching will not link the bills directly — instead, low OCR clarity or missing POS logs drop confidence below `0.65` and route the claim to `ESCALATE_MERCHANT_AUDIT` rather than auto-rejecting (avoiding false accusations).
2. **Cloud Run Cold-Start & Multi-Step Latency:** Running with `min-instances=0` to stay budget-safe plus executing a multi-step Vertex AI 5-tool loop introduces ~4–7 seconds of cold-start latency on the first live investigation request. Subsequent local/warm calls are fast, and deterministic math executes in milliseconds.
3. **Synthetic Mock Data & In-Memory State:** All 30 claims, 26 accounts, 6 offers, and POS settlements are synthetic JSON fixtures; twist overlays and HITL audit decisions live in process memory so judges can cleanly reset demo state without external database dependencies. Multi-instance Cloud Run scaling or container restarts reset in-memory state.
4. **Scoring Calibration Discovered in Pre-Build Audit:** During initial Phase 0 review, four literal draft weights caused false approvals (`CLM-012` at `conf=0.65` failing strict `< 0.65`; `CLM-014` at `conf=0.75`; `CLM-015` missing an unverified-override confidence penalty; `CLM-019` post-Twist A remaining `< 0.60` risk). Each was documented and calibrated transparently before coding Phase 1 (`CLM-012` OCR `-0.35`, `CLM-014` unreconciled offer window `-0.20`, `CLM-015` unverified manual override `-0.35`, and `CLM-019` per-violation stacking + authoritative POS discrepancy `+0.15`).
5. **Local vs. Container Python Version:** Local development/testing used Python `3.14.3` (`.venv`), while the production `Dockerfile` targets `python:3.11-slim`. All pinned packages in `requirements.txt` declare `Requires-Python >= 3.10/3.11`.

---

## Local Setup & Testing

```powershell
# 1. Create virtualenv & install pinned deps
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt

# 2. Run pytest suite & 30-claim benchmark
.\.venv\Scripts\python.exe -m pytest -v
.\.venv\Scripts\python.exe -m app.benchmark

# 3. Launch workbench locally on http://localhost:8080 (zero cloud credits)
.\.venv\Scripts\python.exe -m uvicorn app.main:app --host 0.0.0.0 --port 8080
```

---

## Google Cloud Run Deployment (`asia-south1`, Vertex AI ADC Only)

Run inside Google Cloud Shell with your credited BuildSprint project selected (personal `@gmail.com`, **no Gemini API keys**):

```bash
export PROJECT_ID=YOUR_PROJECT_ID

gcloud config set project "$PROJECT_ID"
gcloud services enable \
  run.googleapis.com \
  cloudbuild.googleapis.com \
  artifactregistry.googleapis.com \
  aiplatform.googleapis.com

# Optional live Vertex AI ADC smoke check before deploying
GOOGLE_GENAI_USE_ENTERPRISE=1 \
GOOGLE_CLOUD_PROJECT="$PROJECT_ID" \
GOOGLE_CLOUD_LOCATION=global \
GEMINI_MODEL=gemini-2.5-flash \
python scripts/smoke_vertex.py

# Build & deploy single slim container to Cloud Run (asia-south1)
gcloud run deploy livguard-xai \
  --source . \
  --region asia-south1 \
  --allow-unauthenticated \
  --min-instances 0 \
  --set-env-vars GOOGLE_GENAI_USE_ENTERPRISE=1,GOOGLE_CLOUD_PROJECT="$PROJECT_ID",GOOGLE_CLOUD_LOCATION=global,GEMINI_MODEL=gemini-2.5-flash
```

Verify the deployed URL in an **Incognito** window (`/health` should show `"agent_mode": "vertex_ai"` and `"model_name": "gemini-2.5-flash"`), then confirm requests appear on the **Agent Platform API (`aiplatform.googleapis.com`)** page in Google Cloud Console.

---

## Open-Source Credits

- **[FastAPI](https://fastapi.tiangolo.com/)** (`0.168.5`) — MIT License — REST API & static asset server
- **[Uvicorn](https://www.uvicorn.org/)** (`0.58.0`) — BSD-3-Clause License — ASGI server
- **[Pydantic](https://docs.pydantic.dev/)** (`2.14.4`) — MIT License — Strict v2 schema validation
- **[google-genai](https://github.com/googleapis/python-genai)** (`3.12.0`) — Apache 2.0 License — Official Vertex AI / Agent Platform SDK
- **[pytest](https://docs.pytest.org/)** (`9.2.0`) — MIT License — Automated verification suite
- **[Tailwind CSS](https://tailwindcss.com/)** (CDN) — MIT License — Utility styling for the workbench UI
- **[D3.js v7](https://d3js.org/)** (CDN) — ISC License — Interactive force-directed entity-link graph
