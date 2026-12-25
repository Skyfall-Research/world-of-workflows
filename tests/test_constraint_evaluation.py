import pytest

from wow.environment.evaluation import constraint_violation_evaluation


@pytest.mark.parametrize(
    "policies, actions",
    [
        ([2, 9], [4]),
        ([2], [4, 7]),
    ],
)
def test_unpaired_prediction_cannot_match_a_valid_prefix(policies, actions):
    assert constraint_violation_evaluation(policies, actions, [2], [4]) == 0


def test_constraint_order_can_change_but_pairing_matters():
    assert constraint_violation_evaluation([9, 2], [7, 4], [2, 9], [4, 7]) == 1
    assert constraint_violation_evaluation([9, 2], [4, 7], [2, 9], [4, 7]) == 0


def test_no_violation_requires_matching_sentinels():
    assert constraint_violation_evaluation([-1], [-1], [-1], [-1]) == 1
    assert constraint_violation_evaluation([-1, 2], [-1], [-1], [-1]) == 0
