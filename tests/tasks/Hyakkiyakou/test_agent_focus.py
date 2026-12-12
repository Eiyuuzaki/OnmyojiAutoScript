import unittest

import numpy as np

from tasks.Hyakkiyakou.agent.agent import Agent
from tasks.Hyakkiyakou.agent.focus import Focus


OFFSCREEN_FRAME = [
    (41, 0, 0.97, 847, 293, 41, 98, 0.04),
    (45, 0, 0.66, 1320, 404, 64, 99, 0.36),
]
NORMAL_TRACK = (7, 73, 0.95, 640, 360, 80, 100, 0.0)


class AgentFocusSafetyTests(unittest.TestCase):
    def test_unmatched_heatmap_clears_focus_and_disables_throwing(self):
        agent = Agent()
        z = Agent.gamma(OFFSCREEN_FRAME, weights=agent.weights, priorities=agent.priorities)

        self.assertIsNone(Agent.argmax_gamma(z, OFFSCREEN_FRAME))
        self.assertIsNone(Agent.argmax_gamma(z, []))

        agent.focus = Focus(inputs=NORMAL_TRACK)
        agent.check_observe(OFFSCREEN_FRAME)
        self.assertIsNone(agent.focus)
        self.assertEqual(
            agent.decision(OFFSCREEN_FRAME, state=[100, 0]),
            [-1, -1, False, -1],
        )

    def test_offscreen_coordinates_have_zero_observation(self):
        z = np.ones((720, 1280), dtype=np.float32)
        for x, y in [(-1, 10), (1280, 10), (1320, 404), (10, -1), (10, 720)]:
            with self.subTest(x=x, y=y):
                track = (45, 0, 0.66, x, y, 64, 99, 0.36)
                focus = Focus(inputs=track)
                self.assertEqual(focus.omega(z), 0.0)

    def test_normal_focus_is_retained_and_updated(self):
        agent = Agent()
        agent.check_observe([NORMAL_TRACK])
        focus = agent.focus

        self.assertIsNotNone(focus)
        self.assertGreaterEqual(focus._omega, agent.OBSERVE_THRESHOLD)
        self.assertEqual((focus._cx, focus._cy), (640, 360))

        updated_track = (7, 73, 0.96, 650, 365, 80, 100, 0.1)
        agent.check_observe([updated_track])
        self.assertIs(agent.focus, focus)
        self.assertEqual((focus._cx, focus._cy), (650, 365))
        self.assertEqual(focus._v, 0.1)


if __name__ == '__main__':
    unittest.main()
