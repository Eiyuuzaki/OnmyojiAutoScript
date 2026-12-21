import pytest

from tasks.Component.Buy.buy import Buy


@pytest.mark.parametrize(
    'current, number, expected',
    [
        (1, 3, 'add'),
        (3, 1, 'sub'),
        (3, 3, 'done'),
        (0, 1, 'retry'),
        (-1, 1, 'retry'),
        (2, 1, 'sub'),
        (100, 99, 'sub'),
    ],
)
def test_quantity_action(current, number, expected):
    assert Buy._quantity_action(current, number) == expected

@pytest.mark.parametrize(
    'current, stable_value, verify_count, number, expected',
    [
        (4, 3, 0, 3, 'sub'),
        (3, 3, 0, 3, 'done'),
        (2, 2, 0, 3, 'wait'),
        (2, 2, 1, 3, 'break'),
        (1, 2, 0, 3, 'resume'),
        (3, 2, 0, 4, 'resume'),
    ],
)
def test_settle_decision(current, stable_value, verify_count, number, expected):
    assert Buy._settle_decision(current, stable_value, verify_count, number) == expected
