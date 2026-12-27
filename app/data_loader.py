"""Mock dataset loader and reversible in-memory twist & audit state store."""

from __future__ import annotations

import json
from copy import deepcopy
from datetime import datetime, timezone
from pathlib import Path
from threading import RLock
from typing import Any

from app.config import DATA_DIR
from app.models import Account, AuditEntry, Claim, HumanDecision, Offer, POSLog, TwistPayload


class DataStore:
    """Loads the 4 relational JSON files and manages non-destructive twist overlays."""

    def __init__(self, data_dir: Path | None = None) -> None:
        self.data_dir: Path = data_dir or DATA_DIR
        self._lock = RLock()

        self._offers: dict[str, Offer] = {}
        self._accounts: dict[str, Account] = {}
        self._base_pos_logs: dict[str, POSLog] = {}
        self._base_claims: dict[str, Claim] = {}
        self._twists: dict[str, TwistPayload] = {}
        self.dataset_metadata: dict[str, Any] = {}

        # Reversible in-memory state overlay
        self._active_twists: list[str] = []
        self._pos_log_overrides: dict[str, POSLog] = {}
        self._claim_patches: dict[str, dict[str, Any]] = {}
        self._audit_log: list[AuditEntry] = []

        self.load()

    def load(self) -> None:
        """Load and strictly validate all 4 JSON files via Pydantic v2."""
        with self._lock:
            offers_raw = json.loads((self.data_dir / "offers.json").read_text(encoding="utf-8"))
            accounts_raw = json.loads((self.data_dir / "accounts.json").read_text(encoding="utf-8"))
            pos_raw = json.loads((self.data_dir / "pos_logs.json").read_text(encoding="utf-8"))
            claims_doc = json.loads((self.data_dir / "claims.json").read_text(encoding="utf-8"))

            offers = [Offer.model_validate(item) for item in offers_raw]
            accounts = [Account.model_validate(item) for item in accounts_raw]
            pos_logs = [POSLog.model_validate(item) for item in pos_raw]
            claims = [Claim.model_validate(item) for item in claims_doc["claims"]]
            twists = [TwistPayload.model_validate(item) for item in claims_doc.get("twists", [])]

            self.dataset_metadata = dict(claims_doc.get("metadata", {}))
            self._offers = {o.offer_id: o for o in offers}
            self._accounts = {a.account_id: a for a in accounts}
            self._base_pos_logs = {p.claim_id: p for p in pos_logs}
            self._base_claims = {c.claim_id: c for c in claims}
            self._twists = {t.twist_id: t for t in twists}

    def reset(self) -> None:
        """Clear all injected twists and investigator audit decisions."""
        with self._lock:
            self._active_twists.clear()
            self._pos_log_overrides.clear()
            self._claim_patches.clear()
            self._audit_log.clear()

    def active_twists(self) -> list[str]:
        with self._lock:
            return list(self._active_twists)

    def list_twists(self) -> list[TwistPayload]:
        with self._lock:
            return [t.model_copy(deep=True) for t in self._twists.values()]

    def get_twist(self, twist_id: str) -> TwistPayload:
        with self._lock:
            if twist_id not in self._twists:
                raise KeyError(f"Unknown twist_id: {twist_id}")
            return self._twists[twist_id].model_copy(deep=True)

    def apply_twist(self, twist_id: str) -> TwistPayload:
        """Apply a predefined mid-case evidence twist overlay in memory."""
        with self._lock:
            if twist_id not in self._twists:
                raise KeyError(f"Unknown twist_id: {twist_id}")
            twist = self._twists[twist_id]
            if twist.pos_log_override is not None:
                self._pos_log_overrides[twist.target_claim_id] = twist.pos_log_override.model_copy(deep=True)
            if twist.claim_patch:
                existing = self._claim_patches.get(twist.target_claim_id, {})
                merged = deepcopy(existing)
                merged.update(deepcopy(twist.claim_patch))
                self._claim_patches[twist.target_claim_id] = merged
            if twist_id not in self._active_twists:
                self._active_twists.append(twist_id)
            return twist.model_copy(deep=True)

    def get_offer(self, offer_id: str) -> Offer:
        with self._lock:
            if offer_id not in self._offers:
                raise KeyError(f"Unknown offer_id: {offer_id}")
            return self._offers[offer_id].model_copy(deep=True)

    def get_all_offers(self) -> list[Offer]:
        with self._lock:
            return [o.model_copy(deep=True) for o in self._offers.values()]

    def get_account(self, account_id: str) -> Account:
        with self._lock:
            if account_id not in self._accounts:
                raise KeyError(f"Unknown account_id: {account_id}")
            return self._accounts[account_id].model_copy(deep=True)

    def get_all_accounts(self) -> list[Account]:
        with self._lock:
            return [a.model_copy(deep=True) for a in self._accounts.values()]

    def get_claim(self, claim_id: str) -> Claim:
        with self._lock:
            if claim_id not in self._base_claims:
                raise KeyError(f"Unknown claim_id: {claim_id}")
            base = self._base_claims[claim_id]
            patch = self._claim_patches.get(claim_id)
            if not patch:
                return base.model_copy(deep=True)
            merged = base.model_dump()
            merged.update(deepcopy(patch))
            return Claim.model_validate(merged)

    def get_all_claims(self) -> list[Claim]:
        with self._lock:
            return [self.get_claim(cid) for cid in self._base_claims]

    def get_pos_log_for_claim(self, claim_id: str) -> POSLog | None:
        with self._lock:
            if claim_id in self._pos_log_overrides:
                return self._pos_log_overrides[claim_id].model_copy(deep=True)
            pos = self._base_pos_logs.get(claim_id)
            return pos.model_copy(deep=True) if pos is not None else None

    def get_all_pos_logs(self) -> list[POSLog]:
        with self._lock:
            result: list[POSLog] = []
            seen: set[str] = set()
            for cid in self._base_claims:
                pos = self.get_pos_log_for_claim(cid)
                if pos is not None:
                    result.append(pos)
                    seen.add(cid)
            for cid, pos in self._pos_log_overrides.items():
                if cid not in seen:
                    result.append(pos.model_copy(deep=True))
            return result

    def record_audit_entry(
        self,
        claim_id: str,
        decision: HumanDecision,
        rationale: str,
        decided_by: str = "Human Investigator",
    ) -> AuditEntry:
        """Append a timestamped HITL investigator decision to the in-memory audit log."""
        with self._lock:
            if claim_id not in self._base_claims:
                raise KeyError(f"Unknown claim_id: {claim_id}")
            entry = AuditEntry(
                entry_id=f"AUD-{len(self._audit_log) + 1:04d}",
                claim_id=claim_id,
                decision=decision,
                rationale=rationale.strip(),
                decided_by=decided_by.strip() or "Human Investigator",
                timestamp=datetime.now(timezone.utc),
            )
            self._audit_log.append(entry)
            return entry.model_copy(deep=True)

    def get_audit_log(self, claim_id: str | None = None) -> list[AuditEntry]:
        with self._lock:
            entries = self._audit_log if claim_id is None else [e for e in self._audit_log if e.claim_id == claim_id]
            return [e.model_copy(deep=True) for e in entries]


_default_store: DataStore | None = None


def get_store() -> DataStore:
    """Return process-wide singleton DataStore."""
    global _default_store
    if _default_store is None:
        _default_store = DataStore()
    return _default_store
