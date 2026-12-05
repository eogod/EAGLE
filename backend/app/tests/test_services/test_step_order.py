"""canonical chain order: phase first, then operator position, then id"""

from types import SimpleNamespace

from app.services.step_order import sort_steps, step_order_key


def _step(step_id: int, phase: str, position: int | None = None):
    return SimpleNamespace(id=step_id, phase=phase, position=position)


def test_phase_rank_wins_over_id():
    late = _step(1, "Delivery")
    early = _step(9, "Reconnaissance")

    assert [step.id for step in sort_steps([late, early])] == [9, 1]


def test_explicit_positions_lead_and_null_positions_append():
    second = _step(30, "Reconnaissance", position=1)
    first = _step(10, "Reconnaissance", position=0)
    fresh = _step(20, "Reconnaissance")

    assert [step.id for step in sort_steps([fresh, second, first])] == [10, 30, 20]


def test_same_position_falls_back_to_id_and_unknown_phase_is_last():
    later = _step(8, "Reconnaissance", position=0)
    earlier = _step(2, "Reconnaissance", position=0)
    custom = _step(1, "Custom Phase", position=0)

    ordered = sort_steps([custom, later, earlier])

    assert [step.id for step in ordered] == [2, 8, 1]
    assert step_order_key(custom)[0] > step_order_key(later)[0]
