"""one order for the editor, exports and chain execution"""

from app.core.config import phases
from app.models import AttackStep

_PHASE_RANK = {name: index for index, name in enumerate(phases)}


def phase_rank(phase: str) -> int:
    """unknown phases run after the unified kill chain ones"""
    return _PHASE_RANK.get(phase, len(phases))


def step_order_key(step: AttackStep) -> tuple[int, bool, int, int]:
    # explicit positions keep the dragged order, new rows carry NULL and
    # append after them, ties still fall back to insertion id
    return (phase_rank(step.phase), step.position is None, step.position or 0, step.id)


def sort_steps(steps: list[AttackStep]) -> list[AttackStep]:
    return sorted(steps, key=step_order_key)
