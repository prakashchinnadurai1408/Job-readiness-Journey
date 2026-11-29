"""Pure scoring rules from F3/H2; certification is separate from numeric RI.

Calculations use Decimal constructed from text, with ROUND_HALF_UP output
rounding. Gate decisions use the unrounded average so rounding cannot turn a
failing score into a pass. Public numeric results are floats, except eta_days.
"""

from dataclasses import dataclass, fields
from decimal import Decimal, ROUND_CEILING, ROUND_HALF_UP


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
