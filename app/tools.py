"""Five deterministic investigation tools & additive risk attribution engine.

Every tool returns structured evidence plus verbatim quoted policy terms and
exact record IDs (`citations`) to satisfy GDG BuildSprint Category 3 standards.
"""

from __future__ import annotations

import time
from datetime import datetime
from typing import Any

from app.config import POLICY, settings
from app.data_loader import DataStore, get_store
from app.models import (
    Account,
    AttributionFactor,
    AttributionResult,
    Citation,
    Claim,
    DecisionDiff,
    EntityGraphPayload,
    GraphEdge,
    GraphNode,
    InvestigationResult,
    POSLog,
    ToolTrace,
    VerdictCategory,
    VerdictCode,
)


def _parse_iso(ts: str) -> datetime:
    """Parse ISO-8601 timestamp string."""
    return datetime.fromisoformat(ts)


def _dedupe_citations(citations: list[Citation]) -> list[Citation]:
    seen: set[tuple[str, str, str]] = set()
    unique: list[Citation] = []
    for c in citations:
        key = (c.record_id, c.source_type, c.quote)
        if key not in seen:
            seen.add(key)
            unique.append(c)
    return unique


def _make_pos_citation(pos_log: POSLog) -> Citation:
    settled_dt = _parse_iso(pos_log.settled_at)
    day_name = settled_dt.strftime("%a %Y-%m-%d")
    items_str = ", ".join(pos_log.settled_items)
    note_part = f" Note: {pos_log.merchant_note}" if pos_log.merchant_note else ""
    return Citation(
        record_id=pos_log.pos_log_id,
        source_type="pos_log",
        quote=(
            f"{pos_log.pos_log_id} ({pos_log.settlement_status}, reconciled={pos_log.settlement_reconciled}, "
            f"authoritative={pos_log.authoritative_update}): settled Rs {pos_log.settled_amount_pkr:,.0f} on "
            f"{day_name}, card *{pos_log.payment_last4}, items [{items_str}].{note_part}"
        ),
    )


def _make_claim_citation(claim: Claim) -> Citation:
    claim_dt = _parse_iso(claim.claim_timestamp)
    day_name = claim_dt.strftime("%a %Y-%m-%d")
    items_str = ", ".join(claim.items)
    return Citation(
        record_id=claim.claim_id,
        source_type="claim",
        quote=(
            f"{claim.claim_id} ({claim.account_id}): submitted Rs {claim.bill_amount_pkr:,.0f} on {day_name}, "
            f"receipt {claim.receipt_hash}, OCR={claim.ocr_quality}, card *{claim.submitted_payment_last4}, "
            f"items [{items_str}]."
        ),
    )


# ---------------------------------------------------------------------------
# Tool 1: get_claim_dossier
# ---------------------------------------------------------------------------
def get_claim_dossier(claim_id: str, store: DataStore | None = None) -> dict[str, Any]:
    """Return full claim metadata, linked account profile, OCR flag, and citations."""
    ds = store or get_store()
    claim = ds.get_claim(claim_id)
    account = ds.get_account(claim.account_id)
    offer = ds.get_offer(claim.offer_id)

    conflicts: list[str] = []
    if claim.ocr_quality in {"blurry", "unreadable"}:
        conflicts.append(
            f"OCR quality on {claim.claim_id} is '{claim.ocr_quality}'; receipt text cannot be reliably verified."
        )

    citations = [
        _make_claim_citation(claim),
        Citation(
            record_id=account.account_id,
            source_type="account",
            quote=(
                f"{account.account_id} ({account.display_name}): phone {account.phone}, device {account.device_id}, "
                f"address '{account.address}', card *{account.payment_last4}, age {account.account_age_days}d, "
                f"prior_disputes={account.prior_disputes}."
            ),
        ),
    ]

    return {
        "claim": claim.model_dump(),
        "account": account.model_dump(),
        "offer_title": offer.title,
        "merchant_name": offer.merchant_name,
        "merchant_location": offer.location,
        "ocr_flagged": claim.ocr_quality in {"blurry", "unreadable"},
        "high_value_claim": claim.bill_amount_pkr >= POLICY.high_value_threshold_pkr,
        "conflicts_detected": conflicts,
        "citations": [c.model_dump() for c in citations],
    }


# ---------------------------------------------------------------------------
# Tool 2: verify_bogo_offer_terms
# ---------------------------------------------------------------------------
def verify_bogo_offer_terms(
    offer_id: str,
    claim_timestamp: str,
    bill_amount: float,
    items: list[str],
    pos_settled_at: str | None = None,
    pos_settled_items: list[str] | None = None,
    pos_authoritative: bool = False,
    pos_reconciled: bool = True,
    claim_id: str | None = None,
    pos_log_id: str | None = None,
    store: DataStore | None = None,
) -> dict[str, Any]:
    """Validate claim (or authoritative POS record) against Bogo Liv offer terms."""
    ds = store or get_store()
    offer = ds.get_offer(offer_id)

    claim_dt = _parse_iso(claim_timestamp)
    check_dt = _parse_iso(pos_settled_at) if (pos_authoritative and pos_settled_at) else claim_dt
    check_items = pos_settled_items if (pos_authoritative and pos_settled_items is not None) else items
    evaluation_source = pos_log_id or "authoritative_pos" if (pos_authoritative and pos_settled_at) else (claim_id or "submitted_claim")

    check_date_str = check_dt.strftime("%Y-%m-%d")
    check_day_abbr = check_dt.strftime("%a")

    violations: list[dict[str, str]] = []
    conflicts: list[str] = []
    citations: list[Citation] = [
        Citation(
            record_id=offer.offer_id,
            source_type="offer_term",
            quote=offer.policy_clause,
        )
    ]

    # 1. Expiry / active window check
    is_expired = check_date_str > offer.valid_until
    is_not_yet_active = check_date_str < offer.valid_from
    if is_expired:
        detail = (
            f"Offer {offer.offer_id} expired on {offer.valid_until}, prior to transaction date {check_date_str} "
            f"(source: {evaluation_source})."
        )
        violations.append({"code": "offer_expired", "detail": detail})
        conflicts.append(detail)
    elif is_not_yet_active:
        detail = (
            f"Offer {offer.offer_id} starts on {offer.valid_from}, after transaction date {check_date_str} "
            f"(source: {evaluation_source})."
        )
        violations.append({"code": "offer_not_yet_active", "detail": detail})
        conflicts.append(detail)

    # 2. Valid day-of-week check
    valid_day_ok = check_day_abbr in offer.valid_days
    if not valid_day_ok:
        detail = (
            f"Transaction day '{check_day_abbr}' ({check_date_str}, source: {evaluation_source}) is outside "
            f"valid days {offer.valid_days} in {offer.offer_id}."
        )
        violations.append({"code": "excluded_day", "detail": detail})
        conflicts.append(detail)

    # 3. Minimum spend check
    min_spend_ok = bill_amount >= offer.min_spend_pkr
    if not min_spend_ok:
        detail = (
            f"Bill Rs {bill_amount:,.0f} is below minimum spend Rs {offer.min_spend_pkr:,.0f} required by {offer.offer_id}."
        )
        violations.append({"code": "below_min_spend", "detail": detail})
        conflicts.append(detail)

    # 4. Excluded items check (case-insensitive substring/exact match)
    excluded_lower = {ex.lower(): ex for ex in offer.excluded_items}
    matched_excluded: list[str] = []
    for item in check_items:
        item_norm = item.strip().lower()
        for ex_norm, ex_orig in excluded_lower.items():
            if ex_norm in item_norm and ex_orig not in matched_excluded:
                matched_excluded.append(ex_orig)

    if matched_excluded:
        detail = (
            f"Excluded item(s) {matched_excluded} found on {evaluation_source}, violating {offer.offer_id} exclusions "
            f"{offer.excluded_items}."
        )
        violations.append({"code": "excluded_item", "detail": detail})
        conflicts.append(detail)

    # Note unreconciled POS day discrepancy without counting as confirmed violation
    unreconciled_day_dispute = False
    if pos_settled_at and not pos_authoritative and not pos_reconciled:
        pos_dt = _parse_iso(pos_settled_at)
        pos_day_abbr = pos_dt.strftime("%a")
        if pos_dt.strftime("%Y-%m-%d") != claim_dt.strftime("%Y-%m-%d"):
            unreconciled_day_dispute = True
            conflicts.append(
                f"Unreconciled offer-window conflict: claim timestamp is {claim_dt.strftime('%a %Y-%m-%d')} "
                f"(valid={claim_dt.strftime('%a') in offer.valid_days}) while unreconciled POS batch shows "
                f"{pos_day_abbr} {pos_dt.strftime('%Y-%m-%d')} (valid={pos_day_abbr in offer.valid_days})."
            )

    return {
        "offer_id": offer.offer_id,
        "policy_clause": offer.policy_clause,
        "evaluation_source": evaluation_source,
        "evaluated_date": check_date_str,
        "evaluated_day": check_day_abbr,
        "checks": {
            "date_in_window": not is_expired and not is_not_yet_active,
            "valid_day": valid_day_ok,
            "min_spend_met": min_spend_ok,
            "no_excluded_items": len(matched_excluded) == 0,
        },
        "matched_excluded_items": matched_excluded,
        "violations": violations,
        "violation_count": len(violations),
        "unreconciled_day_dispute": unreconciled_day_dispute,
        "passed": len(violations) == 0 and not unreconciled_day_dispute,
        "conflicts_detected": conflicts,
        "citations": [c.model_dump() for c in citations],
    }


# ---------------------------------------------------------------------------
# Tool 3: check_receipt_collisions
# ---------------------------------------------------------------------------
def check_receipt_collisions(
    receipt_hash: str,
    merchant_id: str,
    claim_id: str,
    store: DataStore | None = None,
) -> dict[str, Any]:
    """Check cross-account receipt hash collisions and reconcile against POS settlement."""
    ds = store or get_store()
    claim = ds.get_claim(claim_id)
    offer = ds.get_offer(claim.offer_id)
    all_claims = ds.get_all_claims()

    matching_claims = [c for c in all_claims if c.receipt_hash == receipt_hash]
    distinct_accounts = sorted({c.account_id for c in matching_claims})
    duplicate_hash_cross_account = len(distinct_accounts) >= 2
    other_matching_claim_ids = [c.claim_id for c in matching_claims if c.claim_id != claim_id]

    pos_log = ds.get_pos_log_for_claim(claim_id)
    pos_missing = pos_log is None or pos_log.settlement_status == "pending"

    conflicts: list[str] = []
    citations: list[Citation] = []

    if duplicate_hash_cross_account:
        conflicts.append(
            f"Duplicate receipt hash {receipt_hash} reused across {len(distinct_accounts)} distinct accounts "
            f"{distinct_accounts} (claims: {[c.claim_id for c in matching_claims]})."
        )
        for mc in matching_claims:
            citations.append(_make_claim_citation(mc))

    amount_variance_pkr: float | None = None
    amount_variance_pct: float | None = None
    amount_mismatch = False
    timestamp_conflict = False
    unreconciled_offer_window = False
    manual_override_unverified = False
    authoritative_pos_eligibility_discrepancy = False
    exact_pos_match = False

    if pos_missing:
        conflicts.append(
            f"Merchant POS settlement log is absent or pending for {claim_id} ({merchant_id}); payout cannot be auto-verified."
        )
        citations.append(
            Citation(
                record_id=f"POS-MISSING-{claim_id}",
                source_type="pos_log",
                quote=f"No settled merchant POS record found for {claim_id} at {merchant_id} (status: absent/pending).",
            )
        )
    else:
        assert pos_log is not None
        citations.append(_make_pos_citation(pos_log))

        amount_variance_pkr = round(abs(claim.bill_amount_pkr - pos_log.settled_amount_pkr), 2)
        if pos_log.settled_amount_pkr > 0:
            amount_variance_pct = round(
                (amount_variance_pkr / pos_log.settled_amount_pkr) * 100.0, 2
            )
        else:
            amount_variance_pct = 100.0

        if amount_variance_pct > POLICY.pos_variance_tolerance_pct:
            amount_mismatch = True
            conflicts.append(
                f"POS amount mismatch on {pos_log.pos_log_id}: submitted Rs {claim.bill_amount_pkr:,.0f} vs "
                f"POS Rs {pos_log.settled_amount_pkr:,.0f} ({amount_variance_pct:.1f}% variance > "
                f"{POLICY.pos_variance_tolerance_pct:.0f}% tolerance)."
            )

        claim_dt = _parse_iso(claim.claim_timestamp)
        pos_dt = _parse_iso(pos_log.settled_at)
        if claim_dt.strftime("%Y-%m-%d") != pos_dt.strftime("%Y-%m-%d"):
            timestamp_conflict = True
            conflicts.append(
                f"Timestamp conflict: {claim_id} claims {claim_dt.strftime('%a %Y-%m-%d')} while {pos_log.pos_log_id} "
                f"settled {pos_dt.strftime('%a %Y-%m-%d')}."
            )

        if timestamp_conflict and not pos_log.settlement_reconciled:
            unreconciled_offer_window = True
            conflicts.append(
                f"Unreconciled offer-window discrepancy on {pos_log.pos_log_id}: settlement_reconciled=False; "
                f"merchant clock/batch date conflicts with {offer.offer_id} valid days {offer.valid_days}."
            )

        if pos_log.manual_override_unverified:
            manual_override_unverified = True
            conflicts.append(
                f"Unverified manual override flagged on {pos_log.pos_log_id} with Rs {amount_variance_pkr:,.0f} gap; "
                "manager sign-off is missing."
            )

        # Detect authoritative POS updates that contradict submitted claim eligibility (Twist A)
        if pos_log.authoritative_update:
            excluded_lower = {ex.lower() for ex in offer.excluded_items}
            pos_has_new_excluded = any(
                any(ex in it.lower() for ex in excluded_lower) for it in pos_log.settled_items
            ) and not any(
                any(ex in it.lower() for ex in excluded_lower) for it in claim.items
            )
            pos_day_ineligible = pos_dt.strftime("%a") not in offer.valid_days
            if timestamp_conflict and (pos_day_ineligible or pos_has_new_excluded):
                authoritative_pos_eligibility_discrepancy = True
                conflicts.append(
                    f"Confirmed POS/claim eligibility discrepancy: authoritative {pos_log.pos_log_id} contradicts "
                    f"submitted {claim_id} (ineligible day={pos_day_ineligible}, newly revealed excluded item={pos_has_new_excluded})."
                )

        if (
            pos_log.settlement_status == "settled"
            and pos_log.settlement_reconciled
            and not amount_mismatch
            and not timestamp_conflict
            and not manual_override_unverified
            and not authoritative_pos_eligibility_discrepancy
            and claim.ocr_quality == "clear"
        ):
            exact_pos_match = True

    return {
        "claim_id": claim_id,
        "receipt_hash": receipt_hash,
        "merchant_id": merchant_id,
        "duplicate_hash_cross_account": duplicate_hash_cross_account,
        "matching_claim_ids": [c.claim_id for c in matching_claims],
        "other_matching_claim_ids": other_matching_claim_ids,
        "distinct_accounts_for_hash": distinct_accounts,
        "pos_missing": pos_missing,
        "pos_log": pos_log.model_dump() if pos_log is not None else None,
        "amount_variance_pkr": amount_variance_pkr,
        "amount_variance_pct": amount_variance_pct,
        "amount_mismatch": amount_mismatch,
        "timestamp_conflict": timestamp_conflict,
        "unreconciled_offer_window": unreconciled_offer_window,
        "manual_override_unverified": manual_override_unverified,
        "authoritative_pos_eligibility_discrepancy": authoritative_pos_eligibility_discrepancy,
        "exact_pos_match": exact_pos_match,
        "conflicts_detected": conflicts,
        "citations": [c.model_dump() for c in _dedupe_citations(citations)],
    }


# ---------------------------------------------------------------------------
# Tool 4: analyze_entity_cluster
# ---------------------------------------------------------------------------
def _max_claims_in_window(claims: list[Claim], window_minutes: int) -> tuple[int, float | None]:
    """Return (max claims within any rolling window_minutes, span_minutes of busiest window)."""
    if not claims:
        return 0, None
    sorted_dts = sorted(_parse_iso(c.claim_timestamp) for c in claims)
    best_count = 1
    best_span: float | None = 0.0
    left = 0
    for right in range(len(sorted_dts)):
        while (sorted_dts[right] - sorted_dts[left]).total_seconds() / 60.0 > window_minutes:
            left += 1
        count = right - left + 1
        span = round((sorted_dts[right] - sorted_dts[left]).total_seconds() / 60.0, 1)
        if count > best_count or (count == best_count and (best_span is None or span < best_span)):
            best_count = count
            best_span = span
    return best_count, best_span


def analyze_entity_cluster(account_id: str, store: DataStore | None = None) -> dict[str, Any]:
    """Perform 2-hop entity-link BFS across identity/receipt nodes (never merchant_id)."""
    ds = store or get_store()
    all_accounts: dict[str, Account] = {a.account_id: a for a in ds.get_all_accounts()}
    if account_id not in all_accounts:
        raise KeyError(f"Unknown account_id: {account_id}")
    all_claims = ds.get_all_claims()

    # Build bipartite adjacency: account <-> identity/evidence token
    acct_to_tokens: dict[str, set[str]] = {aid: set() for aid in all_accounts}
    token_to_accts: dict[str, set[str]] = {}
    token_meta: dict[str, tuple[str, str]] = {}  # token_id -> (node_type, label)

    def _link(aid: str, token_id: str, node_type: str, label: str) -> None:
        acct_to_tokens[aid].add(token_id)
        token_to_accts.setdefault(token_id, set()).add(aid)
        token_meta[token_id] = (node_type, label)

    for acct in all_accounts.values():
        _link(acct.account_id, f"PHONE:{acct.phone}", "phone", acct.phone)
        _link(acct.account_id, f"DEV:{acct.device_id}", "device", acct.device_id)
        _link(acct.account_id, f"ADDR:{acct.address}", "address", acct.address)
        _link(acct.account_id, f"CARD:*{acct.payment_last4}", "card", f"Card *{acct.payment_last4}")

    for clm in all_claims:
        _link(clm.account_id, f"RCPT:{clm.receipt_hash}", "receipt", clm.receipt_hash)

    # 2-hop account BFS (account -> token -> neighbor account, repeated up to 2 account hops)
    visited_accounts: set[str] = {account_id}
    frontier: set[str] = {account_id}
    for _ in range(2):
        next_frontier: set[str] = set()
        for aid in frontier:
            for tok in acct_to_tokens.get(aid, set()):
                for nb in token_to_accts.get(tok, set()):
                    if nb not in visited_accounts:
                        visited_accounts.add(nb)
                        next_frontier.add(nb)
        frontier = next_frontier
        if not frontier:
            break

    cluster_account_ids = sorted(visited_accounts)
    cluster_accounts = [all_accounts[aid] for aid in cluster_account_ids]
    cluster_claims = [c for c in all_claims if c.account_id in visited_accounts]

    # Receipt collision check within cluster
    receipt_to_accounts: dict[str, set[str]] = {}
    for clm in cluster_claims:
        receipt_to_accounts.setdefault(clm.receipt_hash, set()).add(clm.account_id)
    shared_receipts = sorted(rh for rh, accts in receipt_to_accounts.items() if len(accts) >= 2)
    has_cross_account_receipt_collision = len(shared_receipts) > 0

    # Shared attributes across cluster
    phone_counts: dict[str, int] = {}
    addr_counts: dict[str, int] = {}
    dev_counts: dict[str, int] = {}
    card_counts: dict[str, int] = {}
    for acct in cluster_accounts:
        phone_counts[acct.phone] = phone_counts.get(acct.phone, 0) + 1
        addr_counts[acct.address] = addr_counts.get(acct.address, 0) + 1
        dev_counts[acct.device_id] = dev_counts.get(acct.device_id, 0) + 1
        card_counts[acct.payment_last4] = card_counts.get(acct.payment_last4, 0) + 1

    shares_phone = any(cnt >= 2 for cnt in phone_counts.values())
    shares_address = any(cnt >= 2 for cnt in addr_counts.values())
    shares_device = any(cnt >= 2 for cnt in dev_counts.values())
    shares_card = any(cnt >= 2 for cnt in card_counts.values())
    unique_card_count = len(card_counts)

    # Rapid velocity check (rolling 60-minute window)
    claims_in_window, window_span = _max_claims_in_window(
        cluster_claims, POLICY.rapid_velocity_window_minutes
    )
    rapid_velocity_triggered = (
        len(cluster_account_ids) >= 2 and claims_in_window >= POLICY.rapid_velocity_min_claims
    )

    # Household candidate check (POS verification checked per claim inside Tool 5)
    household_pattern_candidate = (
        len(cluster_account_ids) >= 2
        and (shares_phone or shares_address)
        and not has_cross_account_receipt_collision
        and not rapid_velocity_triggered
        and not shares_device
        and not shares_card
        and unique_card_count == len(cluster_account_ids)
    )

    # Check if all cluster claims currently have POS settled (for display classification)
    any_missing_pos_for_focal = any(
        ds.get_pos_log_for_claim(c.claim_id) is None
        or ds.get_pos_log_for_claim(c.claim_id).settlement_status == "pending"  # type: ignore[union-attr]
        for c in cluster_claims
        if c.account_id == account_id
    )

    if has_cross_account_receipt_collision or rapid_velocity_triggered:
        classification = "collusion_ring"
    elif household_pattern_candidate and not any_missing_pos_for_focal:
        classification = "verified_household"
    elif household_pattern_candidate and any_missing_pos_for_focal:
        classification = "pending_household"
    else:
        classification = "isolated"

    # Build D3.js-ready force graph nodes & edges
    nodes_map: dict[str, GraphNode] = {}
    edges: list[GraphEdge] = []
    seen_edges: set[tuple[str, str, str]] = set()

    for acct in cluster_accounts:
        nodes_map[acct.account_id] = GraphNode(
            id=acct.account_id,
            label=f"{acct.account_id}\n({acct.display_name.split('(')[0].strip()})",
            node_type="account",
            highlight=(acct.account_id == account_id),
            cluster_role=classification,
        )

    for aid in cluster_account_ids:
        for tok in sorted(acct_to_tokens.get(aid, set())):
            node_type, label = token_meta[tok]
            owners = sorted(token_to_accts.get(tok, set()) & visited_accounts)
            is_shared = len(owners) >= 2
            is_collision = node_type == "receipt" and is_shared
            is_suspicious = is_collision or (
                classification == "collusion_ring" and is_shared and node_type in {"phone", "device", "address", "card"}
            )
            if tok not in nodes_map:
                nodes_map[tok] = GraphNode(
                    id=tok,
                    label=label,
                    node_type=node_type,  # type: ignore[arg-type]
                    highlight=is_collision,
                    cluster_role="collision" if is_collision else ("shared" if is_shared else "unique"),
                )
            if is_collision:
                edge_type = "receipt_collision"
                edge_label = "reused receipt"
            elif classification in {"verified_household", "pending_household"} and is_shared:
                edge_type = "household_link"
                edge_label = f"shared {node_type}"
            elif is_shared:
                edge_type = "shared_identity"
                edge_label = f"shared {node_type}"
            else:
                edge_type = "owns"
                edge_label = node_type
            ekey = (aid, tok, edge_type)
            if ekey not in seen_edges:
                seen_edges.add(ekey)
                edges.append(
                    GraphEdge(
                        source=aid,
                        target=tok,
                        edge_type=edge_type,  # type: ignore[arg-type]
                        label=edge_label,
                        suspicious=is_suspicious,
                    )
                )

    graph = EntityGraphPayload(
        focal_account_id=account_id,
        cluster_account_ids=cluster_account_ids,
        cluster_classification=classification,  # type: ignore[arg-type]
        claims_in_window_60m=claims_in_window,
        window_span_minutes=window_span,
        has_cross_account_receipt_collision=has_cross_account_receipt_collision,
        unique_payment_last4_count=unique_card_count,
        nodes=list(nodes_map.values()),
        edges=edges,
    )

    conflicts: list[str] = []
    if has_cross_account_receipt_collision:
        conflicts.append(
            f"Cluster {cluster_account_ids} shares receipt hash(es) {shared_receipts} across multiple accounts."
        )
    if rapid_velocity_triggered:
        conflicts.append(
            f"Rapid cross-account velocity: {claims_in_window} claims submitted within {window_span:.0f} min "
            f"(threshold >= {POLICY.rapid_velocity_min_claims} in {POLICY.rapid_velocity_window_minutes} min)."
        )

    citations = [
        Citation(
            record_id=f"CLUSTER-{account_id}",
            source_type="cluster_analysis",
            quote=(
                f"2-hop cluster {cluster_account_ids}: classification={classification}, "
                f"claims_in_60m={claims_in_window} (span={window_span}m), shared_receipts={shared_receipts}, "
                f"unique_cards={unique_card_count}/{len(cluster_account_ids)}, shared_phone={shares_phone}, "
                f"shared_address={shares_address}, shared_device={shares_device}, shared_card={shares_card}."
            ),
        )
    ]

    return {
        "focal_account_id": account_id,
        "cluster_account_ids": cluster_account_ids,
        "cluster_size": len(cluster_account_ids),
        "cluster_classification": classification,
        "claims_in_window_60m": claims_in_window,
        "window_span_minutes": window_span,
        "rapid_velocity_triggered": rapid_velocity_triggered,
        "has_cross_account_receipt_collision": has_cross_account_receipt_collision,
        "shared_receipt_hashes": shared_receipts,
        "shares_phone": shares_phone,
        "shares_address": shares_address,
        "shares_device": shares_device,
        "shares_card": shares_card,
        "unique_payment_last4_count": unique_card_count,
        "household_pattern_candidate": household_pattern_candidate,
        "graph": graph.model_dump(),
        "conflicts_detected": conflicts,
        "citations": [c.model_dump() for c in citations],
    }


# ---------------------------------------------------------------------------
# Tool 5: compute_risk_attribution
# ---------------------------------------------------------------------------
def compute_risk_attribution(evidence_bundle: dict[str, Any]) -> dict[str, Any]:
    """Compute exact additive risk attribution, confidence score, and policy verdict."""
    dossier: dict[str, Any] = evidence_bundle["dossier"]
    offer_check: dict[str, Any] = evidence_bundle["offer_check"]
    collisions: dict[str, Any] = evidence_bundle["collisions"]
    cluster: dict[str, Any] = evidence_bundle["cluster"]

    claim_dict: dict[str, Any] = dossier["claim"]
    claim_id: str = claim_dict["claim_id"]
    bill_amount: float = float(claim_dict["bill_amount_pkr"])
    ocr_quality: str = claim_dict["ocr_quality"]
    offer_id: str = offer_check["offer_id"]
    offer_clause: str = offer_check["policy_clause"]
    pos_log_dict: dict[str, Any] | None = collisions.get("pos_log")
    pos_id: str = pos_log_dict["pos_log_id"] if pos_log_dict else f"POS-MISSING-{claim_id}"

    claim_citations = [Citation.model_validate(c) for c in dossier.get("citations", [])]
    offer_citations = [Citation.model_validate(c) for c in offer_check.get("citations", [])]
    collision_citations = [Citation.model_validate(c) for c in collisions.get("citations", [])]
    cluster_citations = [Citation.model_validate(c) for c in cluster.get("citations", [])]

    all_citations: list[Citation] = []
    all_citations.extend(claim_citations)
    all_citations.extend(offer_citations)
    all_citations.extend(collision_citations)
    all_citations.extend(cluster_citations)

    all_conflicts: list[str] = []
    for block in (dossier, offer_check, collisions, cluster):
        for msg in block.get("conflicts_detected", []):
            if msg not in all_conflicts:
                all_conflicts.append(msg)

    factors: list[AttributionFactor] = []

    # Baseline Risk
    risk_raw = POLICY.base_risk
    factors.append(
        AttributionFactor(
            key="base_prior",
            label="Base Prior Risk",
            category="baseline",
            delta=POLICY.base_risk,
            target="risk",
            condition_triggered="Applied uniformly to every claim before evidence evaluation.",
            citations=[
                Citation(
                    record_id="POLICY-BASE-01",
                    source_type="policy_rule",
                    quote=f"Baseline prior risk = +{POLICY.base_risk:.2f}; baseline confidence = {POLICY.base_confidence:.2f}.",
                )
            ],
        )
    )

    # Risk (+) Duplicate Receipt Hash (Cross-Account)
    if collisions.get("duplicate_hash_cross_account"):
        risk_raw += POLICY.weight_duplicate_receipt_hash
        factors.append(
            AttributionFactor(
                key="duplicate_receipt_hash",
                label="Duplicate Receipt Hash (Cross-Account)",
                category="risk_increase",
                delta=POLICY.weight_duplicate_receipt_hash,
                target="risk",
                condition_triggered=(
                    f"Receipt hash {collisions['receipt_hash']} appears on accounts "
                    f"{collisions['distinct_accounts_for_hash']}."
                ),
                citations=collision_citations,
            )
        )

    # Risk (+) Rapid Cross-Account Velocity
    if cluster.get("rapid_velocity_triggered"):
        risk_raw += POLICY.weight_rapid_velocity
        factors.append(
            AttributionFactor(
                key="rapid_velocity",
                label="Rapid Cross-Account Velocity",
                category="risk_increase",
                delta=POLICY.weight_rapid_velocity,
                target="risk",
                condition_triggered=(
                    f"Cluster submitted {cluster['claims_in_window_60m']} claims within "
                    f"{cluster['window_span_minutes']:.0f} min (threshold >= {POLICY.rapid_velocity_min_claims} in "
                    f"{POLICY.rapid_velocity_window_minutes} min)."
                ),
                citations=cluster_citations,
            )
        )

    # Risk (+) Bogo Liv Offer Rule Violations (+0.18 per distinct violation)
    for viol in offer_check.get("violations", []):
        risk_raw += POLICY.weight_offer_rule_violation
        factors.append(
            AttributionFactor(
                key=f"offer_violation_{viol['code']}",
                label=f"Offer Rule Violation ({viol['code'].replace('_', ' ').title()})",
                category="risk_increase",
                delta=POLICY.weight_offer_rule_violation,
                target="risk",
                condition_triggered=viol["detail"],
                citations=offer_citations,
            )
        )

    # Risk (+) POS Settlement Amount Mismatch (> 5%)
    if collisions.get("amount_mismatch"):
        risk_raw += POLICY.weight_pos_amount_mismatch
        factors.append(
            AttributionFactor(
                key="pos_amount_mismatch",
                label="POS Settlement Amount Mismatch",
                category="risk_increase",
                delta=POLICY.weight_pos_amount_mismatch,
                target="risk",
                condition_triggered=(
                    f"Submitted bill differs from {pos_id} by {collisions['amount_variance_pct']:.1f}% "
                    f"(Rs {collisions['amount_variance_pkr']:,.0f}, tolerance <= {POLICY.pos_variance_tolerance_pct:.0f}%)."
                ),
                citations=collision_citations,
            )
        )

    # Risk (+) Confirmed Authoritative POS / Claim Eligibility Discrepancy (Twist A)
    if collisions.get("authoritative_pos_eligibility_discrepancy"):
        risk_raw += POLICY.weight_pos_eligibility_discrepancy
        factors.append(
            AttributionFactor(
                key="pos_eligibility_discrepancy",
                label="Confirmed POS/Claim Eligibility Discrepancy",
                category="risk_increase",
                delta=POLICY.weight_pos_eligibility_discrepancy,
                target="risk",
                condition_triggered=(
                    f"Authoritative {pos_id} settlement contradicts submitted claim date/items on {claim_id}."
                ),
                citations=collision_citations + offer_citations,
            )
        )

    # Risk (-) Verified Shared Household Pattern (only once focal claim POS is verified!)
    pos_missing = bool(collisions.get("pos_missing"))
    household_verified = (
        bool(cluster.get("household_pattern_candidate"))
        and not pos_missing
        and bool(collisions.get("exact_pos_match"))
    )
    if household_verified:
        risk_raw += POLICY.weight_verified_household
        factors.append(
            AttributionFactor(
                key="verified_household",
                label="Verified Shared Household Pattern",
                category="risk_decrease",
                delta=POLICY.weight_verified_household,
                target="risk",
                condition_triggered=(
                    f"Shared phone/address across {cluster['cluster_account_ids']} with zero receipt collisions, "
                    f"{cluster['unique_payment_last4_count']} unique payment cards, multi-day spacing, and verified {pos_id}."
                ),
                citations=cluster_citations + collision_citations,
            )
        )

    # Risk (-) Exact POS Merchant Match
    if collisions.get("exact_pos_match"):
        risk_raw += POLICY.weight_exact_pos_match
        factors.append(
            AttributionFactor(
                key="exact_pos_match",
                label="Exact POS Merchant Match",
                category="risk_decrease",
                delta=POLICY.weight_exact_pos_match,
                target="risk",
                condition_triggered=(
                    f"{pos_id} matches claim date, readable OCR, and amount variance "
                    f"{collisions['amount_variance_pct']:.1f}% <= {POLICY.pos_variance_tolerance_pct:.0f}%."
                ),
                citations=collision_citations,
            )
        )

    # Confidence deductions (from 0.95)
    conf_raw = POLICY.base_confidence

    if pos_missing:
        conf_raw += POLICY.penalty_missing_pos
        factors.append(
            AttributionFactor(
                key="missing_pos_sync",
                label="Missing POS Sync Deduction",
                category="confidence_penalty",
                delta=POLICY.penalty_missing_pos,
                target="confidence",
                condition_triggered=f"Merchant POS settlement record is absent/pending for {claim_id}.",
                citations=collision_citations,
            )
        )

    if ocr_quality in {"blurry", "unreadable"}:
        conf_raw += POLICY.penalty_blurry_ocr
        factors.append(
            AttributionFactor(
                key="blurry_ocr",
                label="Blurry / Unreadable OCR Deduction",
                category="confidence_penalty",
                delta=POLICY.penalty_blurry_ocr,
                target="confidence",
                condition_triggered=f"Bill image OCR quality is '{ocr_quality}' on {claim_id}.",
                citations=claim_citations,
            )
        )

    if collisions.get("timestamp_conflict"):
        conf_raw += POLICY.penalty_timestamp_conflict
        factors.append(
            AttributionFactor(
                key="timestamp_conflict",
                label="Timestamp / Metadata Conflict",
                category="confidence_penalty",
                delta=POLICY.penalty_timestamp_conflict,
                target="confidence",
                condition_triggered=f"Submitted claim timestamp conflicts with {pos_id} settlement date.",
                citations=collision_citations,
            )
        )

    if collisions.get("unreconciled_offer_window"):
        conf_raw += POLICY.penalty_unreconciled_offer_window
        factors.append(
            AttributionFactor(
                key="unreconciled_offer_window",
                label="Unreconciled Offer-Window Discrepancy",
                category="confidence_penalty",
                delta=POLICY.penalty_unreconciled_offer_window,
                target="confidence",
                condition_triggered=(
                    f"{pos_id} is unreconciled (clock/batch dispute) and conflicts with {offer_id} valid days."
                ),
                citations=collision_citations + offer_citations,
            )
        )

    if collisions.get("manual_override_unverified"):
        conf_raw += POLICY.penalty_unverified_manual_override
        factors.append(
            AttributionFactor(
                key="unverified_manual_override",
                label="Unverified Manual Override Deduction",
                category="confidence_penalty",
                delta=POLICY.penalty_unverified_manual_override,
                target="confidence",
                condition_triggered=(
                    f"{pos_id} has an unverified manual cashier override with unexplained "
                    f"Rs {collisions['amount_variance_pkr']:,.0f} gap."
                ),
                citations=collision_citations,
            )
        )

    risk_score_raw = round(risk_raw, 4)
    risk_score = round(min(1.0, max(0.0, risk_raw)), 4)
    confidence_score = round(min(1.0, max(0.0, conf_raw)), 4)

    # High-value review advisory flag (keeps APPROVE intact while mandating HITL sign-off)
    high_value_review = bill_amount >= POLICY.high_value_threshold_pkr
    high_value_reason = (
        f"High-value claim (Rs {bill_amount:,.0f} >= Rs {POLICY.high_value_threshold_pkr:,.0f} threshold): "
        "mandatory human investigator sign-off required before payout."
        if high_value_review
        else None
    )

    # Deterministic Guardrail Routing Policy
    is_collusion_ring = bool(
        collisions.get("duplicate_hash_cross_account") or cluster.get("rapid_velocity_triggered")
    )
    account_freeze_recommended = False

    if confidence_score < POLICY.confidence_escalation_threshold:
        verdict_category: VerdictCategory = "ESCALATE"
        verdict: VerdictCode = "ESCALATE_MERCHANT_AUDIT"
        recommended_action = "Hold payout and escalate to Merchant Audit for missing/conflicting evidence."
        customer_explanation = (
            f"Claim {claim_id} is temporarily held for manual review (confidence {confidence_score:.2f} < "
            f"{POLICY.confidence_escalation_threshold:.2f}). Evidence gaps: {'; '.join(all_conflicts) or 'verification pending'}."
        )
        merchant_explanation = (
            f"Please audit {claim_id} ({pos_id}): resolve missing POS sync, OCR clarity, clock skew, or manual override "
            f"note before Bogo Liv releases Rs {bill_amount:,.0f} eligibility."
        )
    elif risk_score >= POLICY.risk_rejection_threshold:
        verdict_category = "REJECT"
        if is_collusion_ring:
            verdict = "REJECT_FREEZE_RING"
            account_freeze_recommended = True
            recommended_action = "Reject payout and request human approval to freeze linked collusion ring accounts."
            customer_explanation = (
                f"Claim {claim_id} is rejected (risk {risk_score:.2f}, confidence {confidence_score:.2f}) due to "
                f"duplicate receipt reuse and/or coordinated velocity across accounts {cluster['cluster_account_ids']}. "
                f"Reference: {collisions['receipt_hash']}, {pos_id}."
            )
            merchant_explanation = (
                f"Fraud-ring alert for {claim_id} ({pos_id}): receipt hash {collisions['receipt_hash']} was submitted "
                f"across {collisions['distinct_accounts_for_hash']}. Reward payout blocked pending investigator freeze confirmation."
            )
        else:
            verdict = "REJECT_POLICY_VIOLATION"
            account_freeze_recommended = False
            violation_summary = "; ".join(v["detail"] for v in offer_check.get("violations", []))
            recommended_action = (
                "Reject payout due to confirmed offer-term invalidation (do not freeze customer account)."
            )
            customer_explanation = (
                f"Claim {claim_id} is rejected (risk {risk_score:.2f}, confidence {confidence_score:.2f}) because "
                f"authoritative merchant record {pos_id} confirms the transaction did not satisfy offer terms: "
                f"{violation_summary} Policy: \"{offer_clause}\" No fraud freeze is applied to your account."
            )
            merchant_explanation = (
                f"Updated settlement {pos_id} confirmed {claim_id} fell outside \"{offer_clause}\" "
                f"({violation_summary}). Bogo Liv payout is declined and reconciled against {pos_id}."
            )
    else:
        verdict_category = "APPROVE"
        verdict = "APPROVE_PAYOUT"
        if household_verified:
            recommended_action = (
                "Recommend payout approval (shared household cleared via unique cards, unique receipts & verified POS)."
            )
            customer_explanation = (
                f"Claim {claim_id} is recommended for approval (risk {risk_score:.2f}, confidence {confidence_score:.2f}). "
                f"Although your account shares a household phone/address within {cluster['cluster_account_ids']}, "
                f"{pos_id} verifies unique card payment, unique receipt {collisions['receipt_hash']}, and normal spacing."
            )
            merchant_explanation = (
                f"Verified honest-household redemption {claim_id} matched {pos_id} under \"{offer_clause}\". "
                "Cleared for payout upon human investigator confirmation."
            )
        else:
            recommended_action = "Recommend payout approval (awaiting HITL confirmation)."
            customer_explanation = (
                f"Claim {claim_id} meets all terms of \"{offer_clause}\" and matches {pos_id} "
                f"(risk {risk_score:.2f}, confidence {confidence_score:.2f}). Recommended for approval."
            )
            merchant_explanation = (
                f"Claim {claim_id} reconciled cleanly against {pos_id} under {offer_id}. "
                "No conflicts detected; ready for payout sign-off."
            )

    if high_value_review:
        recommended_action = f"{recommended_action} [HIGH-VALUE REVIEW >= Rs {POLICY.high_value_threshold_pkr:,.0f}]"
        all_citations.append(
            Citation(
                record_id="POLICY-HV-01",
                source_type="policy_rule",
                quote=(
                    f"High-value claims >= Rs {POLICY.high_value_threshold_pkr:,.0f} require explicit "
                    "human investigator sign-off prior to settlement."
                ),
            )
        )

    result = AttributionResult(
        claim_id=claim_id,
        base_risk=POLICY.base_risk,
        risk_score_raw=risk_score_raw,
        risk_score=risk_score,
        base_confidence=POLICY.base_confidence,
        confidence_score=confidence_score,
        verdict_category=verdict_category,
        verdict=verdict,
        recommended_action=recommended_action,
        account_freeze_recommended=account_freeze_recommended,
        high_value_review=high_value_review,
        high_value_reason=high_value_reason,
        factors=factors,
        conflicts=all_conflicts,
        citations=_dedupe_citations(all_citations),
        customer_explanation=customer_explanation,
        merchant_explanation=merchant_explanation,
    )
    return result.model_dump()


# ---------------------------------------------------------------------------
# Deterministic 5-tool Investigation Runner & Twist Diff Helper
# ---------------------------------------------------------------------------
def investigate_claim_deterministic(
    claim_id: str, store: DataStore | None = None
) -> InvestigationResult:
    """Execute all 5 deterministic tools sequentially and collect full auditable trace."""
    ds = store or get_store()
    traces: list[ToolTrace] = []

    # Step 1: get_claim_dossier
    t0 = time.perf_counter()
    dossier = get_claim_dossier(claim_id, store=ds)
    traces.append(
        ToolTrace(
            step_index=1,
            tool_name="get_claim_dossier",
            arguments={"claim_id": claim_id},
            summary=(
                f"Loaded {claim_id} ({dossier['merchant_name']}, Rs {dossier['claim']['bill_amount_pkr']:,.0f}, "
                f"OCR={dossier['claim']['ocr_quality']})."
            ),
            output=dossier,
            conflicts_detected=list(dossier["conflicts_detected"]),
            citations=[Citation.model_validate(c) for c in dossier["citations"]],
            latency_ms=round((time.perf_counter() - t0) * 1000, 3),
        )
    )

    claim_data = dossier["claim"]
    # Step 2: check_receipt_collisions (needed to inspect authoritative POS overrides before offer check)
    # Note: Proposal orders verify_bogo_offer_terms before check_receipt_collisions in trace table;
    # we keep step order 1->2->3->4->5 while reading raw POS state cleanly for authoritative checks.
    pos_preview = ds.get_pos_log_for_claim(claim_id)
    offer_args = {
        "offer_id": claim_data["offer_id"],
        "claim_timestamp": claim_data["claim_timestamp"],
        "bill_amount": claim_data["bill_amount_pkr"],
        "items": claim_data["items"],
        "pos_settled_at": pos_preview.settled_at if pos_preview else None,
        "pos_settled_items": pos_preview.settled_items if pos_preview else None,
        "pos_authoritative": pos_preview.authoritative_update if pos_preview else False,
        "pos_reconciled": pos_preview.settlement_reconciled if pos_preview else True,
        "claim_id": claim_id,
        "pos_log_id": pos_preview.pos_log_id if pos_preview else None,
    }

    t0 = time.perf_counter()
    offer_check = verify_bogo_offer_terms(**offer_args, store=ds)
    traces.append(
        ToolTrace(
            step_index=2,
            tool_name="verify_bogo_offer_terms",
            arguments={k: v for k, v in offer_args.items() if k in {"offer_id", "claim_timestamp", "bill_amount", "items", "pos_authoritative"}},
            summary=(
                f"Checked {claim_data['offer_id']} (source={offer_check['evaluation_source']}): "
                f"{offer_check['violation_count']} violation(s), passed={offer_check['passed']}."
            ),
            output=offer_check,
            conflicts_detected=list(offer_check["conflicts_detected"]),
            citations=[Citation.model_validate(c) for c in offer_check["citations"]],
            latency_ms=round((time.perf_counter() - t0) * 1000, 3),
        )
    )

    # Step 3: check_receipt_collisions
    t0 = time.perf_counter()
    collisions = check_receipt_collisions(
        receipt_hash=claim_data["receipt_hash"],
        merchant_id=claim_data["merchant_id"],
        claim_id=claim_id,
        store=ds,
    )
    traces.append(
        ToolTrace(
            step_index=3,
            tool_name="check_receipt_collisions",
            arguments={
                "receipt_hash": claim_data["receipt_hash"],
                "merchant_id": claim_data["merchant_id"],
                "claim_id": claim_id,
            },
            summary=(
                f"dup_hash={collisions['duplicate_hash_cross_account']}, "
                f"pos_missing={collisions['pos_missing']}, "
                f"variance={collisions['amount_variance_pct']}%, "
                f"exact_match={collisions['exact_pos_match']}."
            ),
            output=collisions,
            conflicts_detected=list(collisions["conflicts_detected"]),
            citations=[Citation.model_validate(c) for c in collisions["citations"]],
            latency_ms=round((time.perf_counter() - t0) * 1000, 3),
        )
    )

    # Step 4: analyze_entity_cluster
    t0 = time.perf_counter()
    cluster = analyze_entity_cluster(account_id=claim_data["account_id"], store=ds)
    traces.append(
        ToolTrace(
            step_index=4,
            tool_name="analyze_entity_cluster",
            arguments={"account_id": claim_data["account_id"]},
            summary=(
                f"Cluster {cluster['cluster_account_ids']} classified as {cluster['cluster_classification']} "
                f"(claims_in_60m={cluster['claims_in_window_60m']}, unique_cards={cluster['unique_payment_last4_count']})."
            ),
            output={k: v for k, v in cluster.items() if k != "graph"},
            conflicts_detected=list(cluster["conflicts_detected"]),
            citations=[Citation.model_validate(c) for c in cluster["citations"]],
            latency_ms=round((time.perf_counter() - t0) * 1000, 3),
        )
    )

    # Step 5: compute_risk_attribution
    bundle = {
        "dossier": dossier,
        "offer_check": offer_check,
        "collisions": collisions,
        "cluster": cluster,
    }
    t0 = time.perf_counter()
    attr_dict = compute_risk_attribution(bundle)
    attribution = AttributionResult.model_validate(attr_dict)
    traces.append(
        ToolTrace(
            step_index=5,
            tool_name="compute_risk_attribution",
            arguments={"claim_id": claim_id, "factor_sources": ["dossier", "offer_check", "collisions", "cluster"]},
            summary=(
                f"Verdict {attribution.verdict} (risk={attribution.risk_score:.2f}, "
                f"confidence={attribution.confidence_score:.2f}, high_value={attribution.high_value_review})."
            ),
            output=attr_dict,
            conflicts_detected=list(attribution.conflicts),
            citations=list(attribution.citations),
            latency_ms=round((time.perf_counter() - t0) * 1000, 3),
        )
    )

    graph = EntityGraphPayload.model_validate(cluster["graph"])

    return InvestigationResult(
        claim_id=claim_id,
        cohort=claim_data["cohort"],
        merchant_id=claim_data["merchant_id"],
        merchant_name=dossier["merchant_name"],
        bill_amount_pkr=float(claim_data["bill_amount_pkr"]),
        mode="local_mock" if settings.runtime_mode == "local_mock" else "vertex_ai",
        active_twists=ds.active_twists(),
        attribution=attribution,
        tool_traces=traces,
        graph=graph,
    )


def apply_twist_and_diff(twist_id: str, store: DataStore | None = None) -> DecisionDiff:
    """Capture Before attribution, inject twist evidence overlay, re-investigate, and diff."""
    ds = store or get_store()
    twist = ds.get_twist(twist_id)
    before = investigate_claim_deterministic(twist.target_claim_id, store=ds).attribution
    ds.apply_twist(twist_id)
    after = investigate_claim_deterministic(twist.target_claim_id, store=ds).attribution

    before_map = {f.key: f.delta for f in before.factors}
    after_map = {f.key: f.delta for f in after.factors}
    all_keys = list(dict.fromkeys(list(before_map.keys()) + list(after_map.keys())))
    changed_factors: list[str] = []
    for k in all_keys:
        b_val = before_map.get(k)
        a_val = after_map.get(k)
        if b_val != a_val:
            b_str = "absent" if b_val is None else f"{b_val:+.2f}"
            a_str = "removed" if a_val is None else f"{a_val:+.2f}"
            changed_factors.append(f"{k}: {b_str} -> {a_str}")

    return DecisionDiff(
        twist_id=twist.twist_id,
        twist_label=twist.label,
        claim_id=twist.target_claim_id,
        description=twist.description,
        before=before,
        after=after,
        verdict_changed=(before.verdict_category != after.verdict_category),
        risk_delta=round(after.risk_score - before.risk_score, 4),
        confidence_delta=round(after.confidence_score - before.confidence_score, 4),
        changed_factors=changed_factors,
        customer_explanation=after.customer_explanation,
        merchant_explanation=after.merchant_explanation,
        citations=_dedupe_citations(after.citations),
    )
