"""Geometry and cancellation checks for the deterministic MOCK only."""

import copy
import math
import unittest

from mock.backend import MockWorld
from mock.motion import flange_to_grasp, grasp_to_flange, rotate_vector, rotate_world


def move(axis, delta, arm="right"):
    return dict(action="move_relative", arm=arm, axis=axis, delta_mm=delta)


def rotate(axis, delta, arm="right"):
    return dict(action="rotate_relative", arm=arm, axis=axis, delta_deg=delta)


def grip(value, arm="right"):
    return dict(action="gripper", arm=arm, value=value)


class MotionTests(unittest.TestCase):
    def setUp(self):
        self.world = MockWorld()
        self.right = self.world.arms["right"]
        self.left = self.world.arms["left"]

    def run_cmd(self, cmd):
        targets = self.world.plan(cmd)
        for target in targets:
            self.world.step(target)
        return len(targets)

    def assertNear(self, actual, expected):
        self.assertEqual(len(actual), len(expected))
        for a, b in zip(actual, expected):
            self.assertAlmostEqual(a, b, places=10)

    def test_world_axes_and_offset_roundtrip(self):
        centre = [145, -50, 20]
        identity = [1, 0, 0, 0]
        self.assertNear(grasp_to_flange(centre, identity), [145, -50, 170.1])
        for axis, tool in (("pitch", [0, 1, 0]), ("roll", [-1, 0, 0]), ("yaw", [0, 0, -1])):
            q = rotate_world(identity, axis, 90)
            self.assertNear(rotate_vector(q, [0, 0, -1]), tool)
        q = identity
        for axis, degrees in (("yaw", -35), ("pitch", 90), ("roll", 90), ("pitch", -12)):
            q = rotate_world(q, axis, degrees)
            self.assertNear(flange_to_grasp(grasp_to_flange(centre, q), q), centre)

    def test_rotation_composes_about_world_axes_at_fixed_centre(self):
        self.assertEqual(self.run_cmd(rotate("pitch", 90)), 30)
        self.run_cmd(rotate("roll", 90))
        self.assertNear(self.right["quat"], [0.5, 0.5, 0.5, -0.5])
        self.assertEqual(self.right["xyz"], [145, 0, 130])
        self.run_cmd(move("y", -20))
        self.assertEqual(self.right["xyz"], [145, -20, 130])
        self.assertEqual(self.right["opening"], 1)
        self.assertEqual(self.left["quat"], [1, 0, 0, 0])

    def test_stop_then_switch_arm_and_replan(self):
        before = copy.deepcopy(vars(self.world))
        targets = self.world.plan(move("z", -100))
        self.assertEqual(vars(self.world), before)
        self.assertEqual(len(targets), 20)
        for target in targets[:3]:
            self.world.step(target)
        self.run_cmd(move("x", 5, "left"))
        self.assertEqual(self.left["xyz"], [-140, 0, 130])
        self.assertEqual(self.right["xyz"], [145, 0, 115])
        self.run_cmd(move("z", 10))
        self.assertEqual(self.right["xyz"], [145, 0, 125])
        self.world.step(self.world.plan(rotate("yaw", 30))[0])
        self.run_cmd(rotate("yaw", -3))
        self.assertNear(self.right["quat"], [1, 0, 0, 0])
        self.world.step(self.world.plan(grip("close"))[0])
        self.assertAlmostEqual(self.right["opening"], 5 / 6)
        self.assertEqual(self.run_cmd(grip("open")), 1)
        self.assertEqual(self.right["opening"], 1)

    def test_pickup_strict_height_and_release(self):
        self.run_cmd(move("z", -100))
        self.run_cmd(move("z", -10))
        self.assertEqual(self.run_cmd(grip("close")), 6)
        self.assertEqual(self.world.held_by, "right")
        self.assertEqual(self.right["opening"], 0.4)
        self.run_cmd(move("z", 100))
        self.assertFalse(self.world.success())
        self.run_cmd(move("z", 10))
        self.assertTrue(self.world.success())
        self.assertEqual(self.world.cube, [145, 0, 130])
        self.run_cmd(grip("close", "left"))
        self.assertTrue(self.world.success())
        self.world.step(self.world.plan(grip("open"))[0])
        self.assertIsNone(self.world.held_by)
        self.assertEqual(self.world.cube, [145, 0, 20])
        self.assertFalse(self.world.success())

    def test_contact_window_and_no_snap(self):
        self.run_cmd(move("z", -100))
        self.run_cmd(grip("close"))
        self.assertIsNone(self.world.held_by)
        self.run_cmd(grip("open"))
        self.run_cmd(move("z", -10))
        self.run_cmd(move("x", -10))
        self.run_cmd(grip("close"))
        self.assertIsNone(self.world.held_by)
        self.run_cmd(grip("open"))
        self.run_cmd(move("x", 5))
        self.run_cmd(grip("close"))
        self.assertEqual(self.world.cube, [145, 0, 20])
        self.run_cmd(move("y", 20))
        self.assertEqual(self.world.cube, [145, 20, 20])
        self.assertEqual(self.right["xyz"], [140, 20, 20])

    def test_validation_is_atomic(self):
        self.run_cmd(move("z", -100))
        self.run_cmd(move("z", -10))
        before = copy.deepcopy(vars(self.world))
        for cmd in (
            move("z", -1), move("x", 101), move("x", 0), move("x", True),
            move("x", math.nan), move("x", 1, "both"), move("xyz", 1),
            rotate("yaw", math.inf), rotate("roll", 91), rotate("x", 5),
            grip("oops"), {"arm": "right", "action": "reset"},
        ):
            with self.subTest(cmd=cmd), self.assertRaises(ValueError):
                self.world.plan(cmd)
        self.assertEqual(vars(self.world), before)
