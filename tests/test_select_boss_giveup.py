from tasks.AbyssShadows.script_task import (
    _select_boss_should_click,
    _select_boss_should_give_up,
)


def test_select_boss_give_up_requires_minimum_click_span():
    assert _select_boss_should_give_up(3, 100.0, 110.0) is False
    assert _select_boss_should_give_up(3, 100.0, 131.0) is True
    assert _select_boss_should_give_up(2, 100.0, 200.0) is False
    assert _select_boss_should_give_up(5, 100.0, 130.0) is True


def test_select_boss_click_interval_and_limit():
    # 首次点击允许
    assert _select_boss_should_click(0, None, None, 100.0) is True
    # 距上次点击不足 5 秒不允许，满 5 秒允许
    assert _select_boss_should_click(1, 100.0, 100.0, 104.9) is False
    assert _select_boss_should_click(1, 100.0, 100.0, 105.0) is True
    # 已点 6 次且跨度未满 30 秒：节流等待，不再多点
    assert _select_boss_should_click(6, 100.0, 120.0, 125.0) is False
    # 满 30 秒后点击门控放行，但放弃条件优先（循环先判放弃）
    assert _select_boss_should_click(6, 100.0, 120.0, 130.0) is True
    assert _select_boss_should_give_up(6, 100.0, 130.0) is True
