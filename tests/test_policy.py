"""Offline unit tests for immutable InstitutionalPolicy v1 (TASK 005)."""

from __future__ import annotations

from decimal import Decimal

import pytest
from pydantic import ValidationError

from backend.app.policy import InstitutionalPolicy, get_policy


def test_T_SEC01_03_policy_v1_defaults_and_immutability() -> None:
    """Locked policy v1 exposes exact architecture §9 defaults and is frozen."""
    policy = get_policy()
    assert policy.policy_version == "v1"
    assert policy.starting_nav_paise == 10_000_000
    assert policy.max_position_weight == Decimal("0.20")
    assert policy.max_sector_weight == Decimal("0.35")
    assert policy.min_cash_weight == Decimal("0.20")
    assert policy.target_position_weight == Decimal("0.15")
    assert policy.min_eligibility_probability == Decimal("0.55")
    assert policy.fee_bps == 10
    assert policy.drawdown_latch_threshold == Decimal("0.10")
    assert policy.risk_off_max_equity_weight == Decimal("0.40")
    assert policy.stress_budget_max_loss == Decimal("0.08")
    assert policy.stress_broad_equity_shock == Decimal("-0.10")
    assert policy.stress_sector_shock == Decimal("-0.20")
    assert policy.stress_largest_holding_shock == Decimal("-0.30")
    assert policy.forecast_horizon_sessions == 20
    assert policy.min_forecast_blocks == 12
    assert policy.min_aligned_closes == 241
    assert policy.allow_agent_policy_edit is False
    assert len(policy.policy_hash) == 64

    with pytest.raises(ValidationError):
        policy.max_position_weight = Decimal("0.50")  # type: ignore[misc]


def test_T_E08_03_policy_hash_deterministic_and_sensitive() -> None:
    """Canonical SHA-256 policy_hash is deterministic and changes when policy changes."""
    p1 = InstitutionalPolicy()
    p2 = InstitutionalPolicy()
    assert p1.policy_hash == p2.policy_hash

    p3 = InstitutionalPolicy(fee_bps=15)
    assert p3.policy_hash != p1.policy_hash


def test_T_E08_04_policy_rejects_extra_fields_and_invalid_bounds() -> None:
    """InstitutionalPolicy rejects unknown fields, agent edit flags, and invalid bounds."""
    with pytest.raises(ValidationError):
        InstitutionalPolicy.model_validate({"unknown_knob": 1})

    with pytest.raises(ValidationError):
        InstitutionalPolicy(allow_agent_policy_edit=True)

    with pytest.raises(ValidationError):
        InstitutionalPolicy(target_position_weight=Decimal("0.25"))  # > max_position_weight

    with pytest.raises(ValidationError):
        InstitutionalPolicy(min_aligned_closes=240)  # != 12 * 20 + 1

    with pytest.raises(ValidationError):
        InstitutionalPolicy(stress_broad_equity_shock=Decimal("0.10"))  # must be negative
