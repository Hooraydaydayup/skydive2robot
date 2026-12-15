"""Deterministic local MOCK. Coordinates denote grasp centres in millimetres."""

import math

from .motion import WORLD_AXES, rotate_world


_BOUNDS = {"x": (-320, 320), "y": (-180, 180), "z": (20, 350)}
_CUBE_REST_Z = 20
_CONTACT_OPENING = 0.4


def _delta(value, maximum):
    if type(value) is not int or not 0 < abs(value) <= maximum:
        raise ValueError("Invalid step size")
    return value


class MockWorld:
    def __init__(self):
        self.arms = {
            name: {"xyz": [x, 0, 130], "quat": [1, 0, 0, 0], "opening": 1.0}
            for name, x in (("left", -145), ("right", 145))
        }
        self.cube = [145, 0, _CUBE_REST_Z]
        self.held_by: str | None = None

    def plan(self, cmd: dict) -> list[dict]:
        """Return absolute single-step targets. Unused targets may be discarded."""
        if cmd.get("action") == "dual":
            # Plan against the same snapshot. Neither side moves on rejection.
            paths = {}
            for side, sign in (("left", -1), ("right", 1)):
                part = cmd[side]
                if part.get("action") not in ("move_relative", "rotate_relative", "gripper"):
                    raise ValueError("Invalid arm command")
                path = self.plan(dict(part, arm=side))
                x = self.arms[side]["xyz"][0]
                if sign*x < 50 or any(sign*t["xyz"][0] < 50 for t in path if "xyz" in t):
                    raise ValueError("Keep arms apart")
                paths[side] = path
            return [{"simultaneous": [p[i] for p in paths.values() if i < len(p)]}
                    for i in range(max(map(len, paths.values())))]
        arm = cmd.get("arm")
        if arm not in ("left", "right"):
            raise ValueError("Select one arm")
        state = self.arms[arm]
        action, axis = cmd.get("action"), cmd.get("axis")
        if action == "move_relative":
            if not isinstance(axis, str) or axis not in _BOUNDS:
                raise ValueError("Invalid translation axis")
            index = "xyz".index(axis)
            delta = _delta(cmd.get("delta_mm"), 100)
            start = state["xyz"]
            low, high = _BOUNDS[axis]
            if not low <= start[index] + delta <= high:
                raise ValueError("Outside workspace")
            count = math.ceil(abs(delta) / 5)
            targets = []
            for i in range(1, count + 1):
                xyz = start.copy()
                xyz[index] += delta * i / count
                targets.append({"arm": arm, "xyz": xyz})
            return targets

        if action == "rotate_relative":
            if not isinstance(axis, str) or axis not in WORLD_AXES:
                raise ValueError("Invalid rotation axis")
            delta = _delta(cmd.get("delta_deg"), 90)
            count = math.ceil(abs(delta) / 3)
            return [
                {"arm": arm, "quat": rotate_world(state["quat"], axis, delta * i / count)}
                for i in range(1, count + 1)
            ]

        if action == "gripper":
            value = cmd.get("value")
            if value not in ("open", "close"):
                raise ValueError("Invalid gripper action")
            start = state["opening"]
            goal = 1.0 if value == "open" else 0.0
            if goal == start or (goal == 0 and self.held_by == arm):
                return []
            count = math.ceil(abs(goal - start) * 6 - 1e-9)
            return [
                {"arm": arm, "opening": start + (goal - start) * i / count}
                for i in range(1, count + 1)
            ]

        raise ValueError("Unknown action")

    def step(self, target: dict) -> None:
        if "simultaneous" in target:
            for part in target["simultaneous"]:
                self.step(part)
            return
        arm = target["arm"]
        state = self.arms[arm]
        if "xyz" in target:
            if self.held_by == arm:
                # Keep the actual contact offset. A slightly off-centre grip
                # must not teleport the cube to the centre of the jaws.
                self.cube = [
                    p + (new - old)
                    for p, new, old in zip(self.cube, target["xyz"], state["xyz"])
                ]
                self.cube[2] = max(_CUBE_REST_Z, self.cube[2])
            state["xyz"] = target["xyz"].copy()
        elif "quat" in target:
            state["quat"] = target["quat"].copy()
        else:
            opening = target["opening"]
            if self.held_by == arm and opening > _CONTACT_OPENING:
                self.held_by = None
                self.cube[2] = _CUBE_REST_Z
            elif self.held_by is None and opening <= _CONTACT_OPENING < state["opening"]:
                x, y, z = state["xyz"]
                cx, cy, cz = self.cube
                if math.hypot(x - cx, y - cy) <= 8 and abs(z - cz) <= 8:
                    self.held_by = arm
            state["opening"] = _CONTACT_OPENING if self.held_by == arm else opening

    def success(self) -> bool:
        return self.held_by is not None and self.cube[2] - _CUBE_REST_Z > 100
