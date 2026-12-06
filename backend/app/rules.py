"""Pure scoring rules from F3/H2; certification is separate from numeric RI.

Calculations use Decimal constructed from text, with ROUND_HALF_UP output
rounding. Gate decisions use the unrounded average so rounding cannot turn a
failing score into a pass. Public numeric results are floats, except eta_days.
"""

from dataclasses import dataclass, fields
from decimal import Decimal, ROUND_CEILING, ROUND_HALF_UP
from typing import Optional
from datetime import datetime

# Import schemas first to avoid circular dependency
from backend.app.schemas import JourneyState, GateDecision


Number = int | float | Decimal
_CENT = Decimal("0.01")
_ZERO = Decimal(0)
_HUNDRED = Decimal(100)


def _number(value: Number, name: str) -> Decimal:
    if isinstance(value, bool) or not isinstance(value, (int, float, Decimal)):
        raise ValueError(f"{name} must be a finite number")
    result = Decimal(str(value))
    if not result.is_finite():
        raise ValueError(f"{name} must be a finite number")
    return result


def _score(value: Number, name: str) -> Decimal:
    result = _number(value, name)
    if not _ZERO <= result <= _HUNDRED:
        raise ValueError(f"{name} must be between 0 and 100")
    return result


def _rounded(value: Decimal) -> float:
    return float(value.quantize(_CENT, rounding=ROUND_HALF_UP))


@dataclass(frozen=True)
class RulesConfig:
    jd_pass: Number = 90
    int_pass: Number = 85
    a_min: Number = 30
    a_max: Number = 60
    a_factor: Number = 1
    b_min: Number = 60
    b_max: Number = 80
    b_factor: Number = 0.8
    cooloff_days: Number = 7
    max_cycles: Number = 3
    psych_weight: Number = 0.15
    jd_weight: Number = 0.45
    interview_weight: Number = 0.40
    ready_target: Number = 90
    hours_per_point: Number = 1.5
    weekly_hours: Number = 10
    completion_pct: Number = 80

    def __post_init__(self) -> None:
        values = {
            field.name: _number(getattr(self, field.name), field.name)
            for field in fields(self)
        }
        for name in ("jd_pass", "int_pass", "ready_target", "completion_pct"):
            if not 0 < values[name] <= 100:
                raise ValueError(f"{name} must be in (0, 100]")
        for track in ("a", "b"):
            if not 0 < values[f"{track}_min"] <= values[f"{track}_max"]:
                raise ValueError(f"{track} hour band must be positive and ordered")
        for name in ("a_factor", "b_factor", "cooloff_days"):
            if values[name] < 0:
                raise ValueError(f"{name} must be nonnegative")
        cycles = values["max_cycles"]
        if cycles < 1 or cycles != cycles.to_integral_value():
            raise ValueError("max_cycles must be an integer >= 1")
        weights = [values[name] for name in
                   ("psych_weight", "jd_weight", "interview_weight")]
        if any(weight <= 0 for weight in weights) or sum(weights) != 1:
            raise ValueError("weights must be positive and sum to 1")
        for name in ("hours_per_point", "weekly_hours"):
            if values[name] <= 0:
                raise ValueError(f"{name} must be positive")


def _gate(
    first: Number, second: Number, threshold: Number,
    minimum: Number, maximum: Number, factor: Number,
    pass_decision: str, fail_decision: str,
) -> dict:
    avg = (_score(first, "first score") + _score(second, "second score")) / 2
    target = _number(threshold, "threshold")
    passed = avg >= target
    result = {
        "avg": _rounded(avg),
        "decision": pass_decision if passed else fail_decision,
        "threshold": _rounded(target),
    }
    if not passed:
        low = _number(minimum, "minimum hours")
        high = _number(maximum, "maximum hours")
        hours = low + (target - avg) * _number(factor, "factor")
        result["hours"] = _rounded(min(high, max(low, hours)))
    return result


def jd_gate(a1: Number, a2: Number, cfg: RulesConfig = RulesConfig()) -> dict:
    """Return INTERVIEW on success, otherwise LEARNING_A and clamped hours."""
    return _gate(a1, a2, cfg.jd_pass, cfg.a_min, cfg.a_max, cfg.a_factor,
                 "INTERVIEW", "LEARNING_A")


def interview_gate(i1: Number, i2: Number, cfg: RulesConfig = RulesConfig()) -> dict:
    """Return ROLE_FIT on success, otherwise LEARNING_B and clamped hours."""
    return _gate(i1, i2, cfg.int_pass, cfg.b_min, cfg.b_max, cfg.b_factor,
                 "ROLE_FIT", "LEARNING_B")


def readiness(
    psychometric: float | None,
    jd: float | None,
    interview: float | None,
    cfg: RulesConfig = RulesConfig(),
    role_fit: bool = False,
) -> dict:
    """Renormalize available weights; estimate days at a seven-day cadence.

    Any missing component makes the index provisional. Explicit Role Fit alone
    determines Job Ready certification, without erasing an arithmetic RI gap.
    ETA rounds up to whole days, rather than rounding down learning time.
    """
    if not isinstance(role_fit, bool):
        raise ValueError("role_fit must be a bool")
    weighted = _ZERO
    available_weight = _ZERO
    components = (
        ("psychometric", psychometric, cfg.psych_weight),
        ("jd", jd, cfg.jd_weight),
        ("interview", interview, cfg.interview_weight),
    )
    for name, score, weight in components:
        if score is not None:
            decimal_weight = _number(weight, name + " weight")
            weighted += _score(score, name) * decimal_weight
            available_weight += decimal_weight
    ri = (weighted / available_weight if available_weight else _ZERO).quantize(
        _CENT, rounding=ROUND_HALF_UP
    )
    if role_fit:
        band = "Job Ready"
    elif ri >= 75:
        band = "Almost Ready"
    elif ri >= 55:
        band = "Developing"
    else:
        band = "Foundation"
    gap = max(_ZERO, _number(cfg.ready_target, "ready_target") - ri)
    hours = gap * _number(cfg.hours_per_point, "hours_per_point")
    days = hours * 7 / _number(cfg.weekly_hours, "weekly_hours")
    return {
          "ri": _rounded(ri),
          "band": band,
          "provisional": any(score is None for _, score, _ in components),
          "gap_points": _rounded(gap),
          "gap_hours": _rounded(hours),
          "eta_days": int(days.to_integral_value(rounding=ROUND_CEILING)),
      }


# --- State Machine & Cycle Rules ---

VALID_TRANSITIONS = {
    JourneyState.REGISTERED: [JourneyState.PSYCHOMETRIC_DONE],
    JourneyState.PSYCHOMETRIC_DONE: [JourneyState.ROLE_SELECTED],
    JourneyState.ROLE_SELECTED: [JourneyState.JD_ASSESSMENT],
    JourneyState.JD_ASSESSMENT: [JourneyState.INTERVIEW_READY, JourneyState.LEARNING_A],
    JourneyState.LEARNING_A: [JourneyState.JD_ASSESSMENT],
    JourneyState.INTERVIEW_READY: [JourneyState.AI_INTERVIEW],
    JourneyState.AI_INTERVIEW: [JourneyState.ROLE_FIT, JourneyState.LEARNING_B],
    JourneyState.LEARNING_B: [JourneyState.AI_INTERVIEW],
    JourneyState.ROLE_FIT: [JourneyState.JOB_MATCHING],
    JourneyState.JOB_MATCHING: [],
    JourneyState.MENTOR_FLAG: [JourneyState.JD_ASSESSMENT, JourneyState.AI_INTERVIEW],
}


@dataclass(frozen=True)
class CycleState:
    """Track cycle count and last attempt for a stage."""
    stage: str
    cycle: int = 0
    last_attempt_at: Optional[datetime] = None
    failed_cycles: int = 0


def state_transition(
    from_state: JourneyState,
    to_state: JourneyState,
    gate_decision: Optional[GateDecision] = None,
) -> bool:
    """Validate if a state transition is allowed per the state machine.

    Args:
        from_state: Current state
        to_state: Target state
        gate_decision: Gate decision that triggered the transition (optional)

    Returns:
        True if transition is valid

    Raises:
        ValueError: If transition is not allowed
    """
    allowed = VALID_TRANSITIONS.get(from_state, [])
    if to_state not in allowed:
        raise ValueError(
            f"Invalid transition from {from_state.value} to {to_state.value}. "
            f"Allowed: {[s.value for s in allowed]}"
        )

    # Additional gate-specific validation
    if from_state == JourneyState.JD_ASSESSMENT:
        if gate_decision == GateDecision.INTERVIEW and to_state != JourneyState.INTERVIEW_READY:
            raise ValueError("JD gate PASS must transition to INTERVIEW_READY")
        if gate_decision == GateDecision.LEARNING_A and to_state != JourneyState.LEARNING_A:
            raise ValueError("JD gate FAIL must transition to LEARNING_A")

    if from_state == JourneyState.AI_INTERVIEW:
        if gate_decision == GateDecision.ROLE_FIT and to_state != JourneyState.ROLE_FIT:
            raise ValueError("Interview gate PASS must transition to ROLE_FIT")
        if gate_decision == GateDecision.LEARNING_B and to_state != JourneyState.LEARNING_B:
            raise ValueError("Interview gate FAIL must transition to LEARNING_B")

    return True


def next_cycle_allowed(
    current_state: JourneyState,
    cycle: int,
    max_cycles: int = 3,
    cooloff_days: int = 7,
    last_attempt_at: Optional[datetime] = None,
    learning_completed: bool = False,
) -> tuple[bool, str]:
    """Check if candidate can retry the current stage.

    Args:
        current_state: Current journey state (LEARNING_A or LEARNING_B or JD_ASSESSMENT or AI_INTERVIEW)
        cycle: Current cycle number (1-based)
        max_cycles: Maximum allowed cycles (default 3)
        cooloff_days: Minimum days between attempts (default 7)
        last_attempt_at: Timestamp of last attempt
        learning_completed: Whether learning was completed for this cycle

    Returns:
        Tuple of (allowed: bool, reason: str)
    """
    if cycle >= max_cycles:
        return False, f"Maximum cycles ({max_cycles}) reached for this stage"

    # For learning states, learning must be completed before retry
    if current_state in (JourneyState.LEARNING_A, JourneyState.LEARNING_B):
        if not learning_completed:
            return False, "Learning must be completed before retry"

    # Check cool-off period
    if last_attempt_at:
        from datetime import datetime, timedelta
        earliest = last_attempt_at + timedelta(days=cooloff_days)
        if datetime.utcnow() < earliest:
            days_left = (earliest - datetime.utcnow()).days + 1
            return False, f"Cool-off period not met. {days_left} more days required"

    return True, "Retry allowed"


def learning_completion_eligible(
    completed_hours: float,
    target_hours: float,
    quiz_passed: bool = True,
    completion_pct: float = 80.0,
) -> tuple[bool, str]:
    """Check if learning completion meets the threshold for retry eligibility.

    Args:
        completed_hours: Hours actually completed
        target_hours: Target hours assigned
        quiz_passed: Whether mini-quiz was passed
        completion_pct: Required completion percentage (default 80%)

    Returns:
        Tuple of (eligible: bool, reason: str)
    """
    if target_hours <= 0:
        return False, "Invalid target hours"

    pct = (completed_hours / target_hours) * 100
    if pct < completion_pct:
        return False, f"Learning completion {pct:.1f}% below required {completion_pct}%"

    if not quiz_passed:
        return False, "Mini-quiz not passed"

    return True, "Learning completion eligible for retry"


# Import at bottom to avoid circular dependency
from backend.app.schemas import JourneyState, GateDecision
from datetime import datetime
from typing import Optional
