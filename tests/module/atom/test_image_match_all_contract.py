"""Offline contract tests for PR #1 S-10 match_all greedy NMS."""

import numpy as np

from module.atom.image import RuleImage


def make_rule(template):
    height, width = template.shape[:2]
    rule = RuleImage((10, 10, width, height), (10, 10, 60, 60),
                     'Template matching', 0.99, 'synthetic.png')
    rule._image = template
    return rule


def test_s10_match_all_greedy_nms_caps_and_suppresses_overlaps():
    rng = np.random.default_rng(1862)
    template = rng.integers(0, 256, (9, 9, 3), dtype=np.uint8)

    # 单峰：命中坐标应换算成全局坐标，且显式 roi 不写回 rule.roi_back
    rule = make_rule(template)
    frame = np.zeros((80, 80, 3), dtype=np.uint8)
    frame[30:39, 20:29] = template
    original_roi_back = rule.roi_back
    matches = rule.match_all(frame, threshold=0.99, roi=(10, 10, 60, 60))
    assert len(matches) == 1
    score, x, y, w, h = matches[0]
    assert score > 0.99
    assert (x, y, w, h) == (20, 30, 9, 9)
    assert rule.roi_back == original_roi_back

    # 多峰：随机帧上阈值 0 命中大量位置，贪心 NMS 保留 <=64 且互不落在半径内
    max_frame = rng.integers(0, 256, (80, 80, 3), dtype=np.uint8)
    matches = rule.match_all(max_frame, threshold=0.0)
    assert len(matches) == 64
    assert [m[0] for m in matches] == sorted((m[0] for m in matches), reverse=True)

    positions = [(m[1], m[2]) for m in matches]
    assert len(set(positions)) == len(positions)
    radius_x = (template.shape[1] - 1) // 2
    radius_y = (template.shape[0] - 1) // 2
    for i, (x1, y1) in enumerate(positions):
        for x2, y2 in positions[i + 1:]:
            assert not (abs(x1 - x2) <= radius_x and abs(y1 - y2) <= radius_y), (
                (x1, y1), (x2, y2))
        # 全局坐标必须落在 effective roi 起点 (8, 8) 之后
        assert x1 >= 8 and y1 >= 8
