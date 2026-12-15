"""Synthetic click exercise and a geometric pickup. Neither produces benchmark scores."""
from math import copysign

SEQUENCE = (
    {"arm": "left", "action": "move_relative", "axis": "x", "delta_mm": 20},
    {"arm": "right", "action": "rotate_relative", "axis": "yaw", "delta_deg": 15},
    {"arm": "left", "action": "gripper", "value": "close"},
    {"arm": "right", "action": "move_relative", "axis": "z", "delta_mm": -10},
)
INSTRUCTIONS = {
    "sequence": "In order: Left X +20 mm, Right Yaw +15°, Left Close, Right Z −10 mm.",
    "pickup": "Pick up the amber cube and lift it more than 10 cm.",
    "failure": "Test an unreachable motion in the mock workspace.",
    "timeout": "Test recovery from a simulated planner timeout.",
}


def sequence_match(cmd, index):
    return SEQUENCE[index].items() <= cmd.items()


class Progress:
    """Detect repeated poses and failed attempts using only proprioception.

    A motion to a previously unseen state resets the counter. No clock runs
    during human/model deliberation. Control events and network retries do not count.
    """
    def __init__(self, state):
        self.seen = {self.key(state)}
        self.streak = 0

    @staticmethod
    def key(state):
        def arm_key(arm):
            q = arm["quat"]
            sign = copysign(1, next((v for v in q if abs(v) > 1e-6), 1))
            return (*map(round, arm["xyz"]), *(round(i * sign, 4) for i in q),
                    round(arm["opening"], 2))
        return tuple(arm_key(state[name]) for name in ("left", "right"))

    def observe(self, state):
        key = self.key(state)
        self.streak = self.streak + 1 if key in self.seen else 0
        self.seen.add(key)
        return self.streak
