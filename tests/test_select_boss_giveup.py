from tasks.AbyssShadows.script_task import _select_boss_should_give_up


def test_select_boss_give_up_requires_minimum_click_span():
    assert _select_boss_should_give_up(3, 100.0, 110.0) is False
    assert _select_boss_should_give_up(3, 100.0, 131.0) is True
    assert _select_boss_should_give_up(2, 100.0, 200.0) is False
    assert _select_boss_should_give_up(5, 100.0, 130.0) is True
