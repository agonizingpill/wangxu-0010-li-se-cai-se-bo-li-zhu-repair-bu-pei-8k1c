"""Reservation-time estimate of the seated color-difference upper bound.

The matching run already stores the grouped, whole-panel holdout validation
evidence.  Each cross-validation fold holds out entire simulation boards and
records the mean ΔE₇₆ of those held-out boards.  The conservative board
allowance is the worst such held-out-board mean error; the seated bound is the
candidate's predicted post-set ΔE₇₆ plus that allowance.

The resulting number is snapshotted on the reservation order and the witness
lane is decided exclusively from that snapshot ("预留单当时的上界"), never from
calibration samples or evidence added after the reservation.
"""
from typing import Any

#: Final acceptance line for a measured seated color difference (README 计算口径).
HANDOVER_COLOR_DELTA = 7.0

BOARD_ERROR_METHOD = "candidate_delta_e76_plus_worst_heldout_board_fold_mean"
BOARD_ERROR_SOURCE = "grouped_three_fold_whole_panel_holdout"


def worst_board_holdout_error(reference: dict[str, Any] | None) -> tuple[float | None, list[float]]:
    """Return (worst held-out-board fold mean ΔE, all fold means).

    ``None`` means the board error cannot be derived from the frozen evidence
    (e.g. a match row written without grouped validation records).
    """
    folds = (reference or {}).get("validation") or []
    means: list[float] = []
    for fold in folds:
        if isinstance(fold, dict) and fold.get("mean_delta_e76") is not None:
            means.append(round(float(fold["mean_delta_e76"]), 4))
    if not means:
        return None, []
    return round(max(means), 4), means


def candidate_delta(evidence: dict[str, Any], bead_code: str) -> float | None:
    for candidate in (evidence or {}).get("candidates") or []:
        if candidate.get("bead_code") == bead_code and candidate.get("delta_e76") is not None:
            return round(float(candidate["delta_e76"]), 4)
    return None


def estimate_seat_upper_bound(evidence: dict[str, Any], bead_code: str,
                               line: float = HANDOVER_COLOR_DELTA) -> dict[str, Any]:
    """Build the snapshot payload stored on ``bead_locks``.

    Never raises: missing or malformed evidence yields ``upper_bound_delta_e``
    ``None`` with a reason, which the lane rule treats as "算不出" and routes
    to the two-person blind test.
    """
    try:
        predicted = candidate_delta(evidence, bead_code)
        if predicted is None:
            return {
                "upper_bound_delta_e": None,
                "line_delta_e76": line,
                "method": BOARD_ERROR_METHOD,
                "reason": "candidate_missing_from_match_evidence",
            }
        reference = evidence.get("reference") or {}
        board_error, fold_means = worst_board_holdout_error(reference)
        if board_error is None:
            return {
                "upper_bound_delta_e": None,
                "line_delta_e76": line,
                "method": BOARD_ERROR_METHOD,
                "candidate_delta_e76": predicted,
                "reason": "whole_board_holdout_error_unavailable",
            }
        upper = round(predicted + board_error, 4)
        return {
            "upper_bound_delta_e": upper,
            "line_delta_e76": line,
            "method": BOARD_ERROR_METHOD,
            "board_error_source": BOARD_ERROR_SOURCE,
            "candidate_delta_e76": predicted,
            "board_error_delta_e76": board_error,
            "board_fold_mean_delta_e76": fold_means,
            "reference_mean_delta_e76": reference.get("mean_delta_e76"),
            "within_line": upper <= line,
        }
    except (TypeError, ValueError, KeyError):
        return {
            "upper_bound_delta_e": None,
            "line_delta_e76": line,
            "method": BOARD_ERROR_METHOD,
            "reason": "upper_bound_evidence_unreadable",
        }


def bound_from_snapshot(lock: dict[str, Any]) -> float | None:
    value = lock.get("color_upper_bound")
    if value is None:
        return None
    return round(float(value), 4)


def lane_for_lock(lock: dict[str, Any]) -> str:
    """``witness`` when the snapshot bound is computable and within the line,
    ``blind`` when it crosses the line or could not be computed."""
    bound = bound_from_snapshot(lock)
    line = float(lock.get("upper_bound_line") or HANDOVER_COLOR_DELTA)
    if bound is None or bound > line:
        return "blind"
    return "witness"


def blind_required(lock: dict[str, Any]) -> bool:
    return lane_for_lock(lock) == "blind"
