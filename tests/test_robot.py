"""CPU checks for ARX X5. Add the RoboDojo root to PYTHONPATH in its env for XPL tests."""
import base64
from importlib.util import find_spec
from types import SimpleNamespace as NS
import unittest

import numpy as np

from adapter.skydive_bridge.robot import Robot, _resample, _x5_clearance


class ResampleTests(unittest.TestCase):
    def test_x5_guard_checks_midpath_on_both_sides(self):
        for side, direction in (("left", 1), ("right", -1)):
            def margin(*points):
                return _x5_clearance(side, -.3 * direction, [0., -1., 0.], points)
            origin = np.zeros(6)
            self.assertGreater(margin(origin, [0, 0, 0, -1.57, 0, 0]), 200)
            # Folded wrist stays on its own side but elbow approaches the plane.
            self.assertLess(margin([direction * 1.57, 0, 0, 0, 0, 0]), 30)
            start = [0, 0, 3.14, 0, 0, 0]
            end = [direction * 3.14, 0, 3.14, 0, 0, 0]
            self.assertGreater(margin(start), 200)
            self.assertGreater(margin(end), 200)
            self.assertLess(margin(start, end), 0)

    def test_uneven_path_turnaround_and_lower_speed_limit(self):
        start = np.zeros(2)
        delta = np.array([0.05, 0.025])
        path = [[0, 0], [0.4, 0], [0.4, 0], [0.4, -0.2], [-0.1, 0.12]]
        result = _resample(start, path, np.array([[-1, 1]] * 2), delta)
        self.assertTrue(np.all(np.abs(np.diff(np.vstack([start, result]), axis=0)) <= delta + 1e-10))
        np.testing.assert_allclose(result[-1], path[-1])
        self.assertAlmostEqual(result[:, 0].max(), 0.4)

    def test_invalid_paths(self):
        for bad in ([], [[1]], [[1.1, 0]], [[0, np.nan]]):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                _resample(np.zeros(2), bad, np.array([[-1, 1]] * 2), np.full(2, 0.05))


@unittest.skipUnless(find_spec("XPolicyLab"), "requires XPolicyLab on PYTHONPATH")
class RobotTests(unittest.TestCase):
    def setUp(self):
        self.flange = np.array([.1, .2, .9501, .5, -.5, .5, .5])
        self.current = {"left": np.zeros(6), "right": np.ones(6)}
        arms = [NS(side=side, robot_name="x5", entity_origin_pose=[i, 0, 0, 1, 0, 0, 0],
                   arm_joint_indices=list(range(6)), gripper_joint_indices=[6, 7],
                   gripper_move={"sign": 1}) for i, side in enumerate(self.current)]
        asset = NS(data=NS(soft_joint_pos_limits=np.array([[[-2., 2.]] * 8]),
                           joint_vel_limits=np.full((1, 8), 5.),
                           joint_pos_limits=np.array([[[0., .044]] * 8])))
        self.manager = NS(robot_list=arms, robot_key=[asset, asset], planner={"x5": self},
                          get_robot_by_arm_name=lambda name: arms[int(name.startswith("right"))],
                          get_joint=lambda robot, **kw: [self.current[robot.side]],
                          get_real_endpose=lambda robot, **kw: [self.flange],
                          get_end_effector_real_val=lambda robot, **kw: [[.011, .033]])
        self.num_envs = 1
        self.robot_manager = self.manager
        self.obs_manager = NS(collect_freq=25)
        self.robot = Robot(self)

    def get_obs(self):
        return dict(instruction="Pick up the item.", extra_info={"detailed_instruction": "hidden"},
                    state={f"{s}_ee_pose": self.flange for s in self.current},
                    vision={k: dict(color=np.full((16, 16, 3), [255, 0, 0], dtype=np.uint8),
                                    depth="hidden") for k in ("cam_head", "cam_left_wrist", "cam_right_wrist")})

    def validate_action_dict(self, native):
        expected = {f"{s}_{k}_joint_state": n for s in self.current for k, n in (("arm", 6), ("ee", 1))}
        self.assertEqual({k: len(v) for k, v in native.items()}, expected)
        return native

    def plan_path(self, current, target, real_robot_pose):
        self.last_plan = current, target, real_robot_pose
        return dict(status="Success", position=[current, current + 0.24])

    def test_rgb_and_proprioception_only(self):
        obs = self.robot.capture()
        self.assertEqual(set(obs), {"instruction", "arms", "images"})
        arm = obs["arms"]["left"]
        self.assertEqual(set(arm), {"xyz", "quat", "opening"})
        self.assertAlmostEqual(arm["opening"], .5)
        np.testing.assert_allclose(arm["xyz"], [100, 200, 800])
        np.testing.assert_allclose(arm["quat"], [1, 0, 0, 0])
        self.assertEqual(tuple(obs["images"]), ("head", "left", "right"))
        self.assertIn(b"XPL-RGB1", base64.b64decode(obs["images"]["head"]))

    def test_world_rotation_and_current_robot_origin(self):
        self.robot.plan(dict(arm="right", action="rotate_relative", axis="pitch", delta_deg=90))
        current, target, base = self.last_plan
        np.testing.assert_allclose(current, self.current["right"])
        self.assertEqual(base[0], 1)
        np.testing.assert_allclose(target[:3], [.1, .2 - .1501, .8])
        np.testing.assert_allclose(self.robot._centre(target)[0], [.1, .2, .8])

    def test_partial_commit_and_blocked_finger_hold(self):
        close = self.robot.plan(dict(arm="left", action="gripper", value="close"))
        self.assertEqual(len(close), 6)
        self.assertEqual(self.robot.hold["left_ee_joint_state"][0], 1.)
        self.robot.commit(close[0])
        self.robot.capture()
        path = self.robot.plan(dict(arm="right", action="move_relative", axis="x", delta_mm=5))
        np.testing.assert_allclose(self.last_plan[1][:3], [.105, .2, .9501])
        self.assertTrue(all(a["left_ee_joint_state"][0] == 0 for a in path))
        self.robot.commit(path[0])
        self.current["right"] = np.full(6, 1.02)
        switched = self.robot.plan(dict(arm="left", action="move_relative", axis="y", delta_mm=5))
        np.testing.assert_array_equal(switched[0]["right_arm_joint_state"], path[0]["right_arm_joint_state"])

    def test_planning_failure_keeps_targets(self):
        self.manager.planner["x5"] = NS(plan_path=lambda *a, **kw: {"status": "Fail"})
        with self.assertRaisesRegex(ValueError, "unreachable"):
            self.robot.plan(dict(arm="left", action="move_relative", axis="z", delta_mm=10))
        np.testing.assert_array_equal(self.robot.hold["left_arm_joint_state"], np.zeros(6))

    def test_reverse_after_stop_respects_previous_target(self):
        cmd = dict(arm="right", action="move_relative", axis="x", delta_mm=5)
        first = self.robot.plan(cmd)[0]
        self.robot.commit(first)
        self.current["right"] = np.full(6, 1.01)
        self.manager.planner["x5"] = NS(plan_path=lambda q, *a, **kw: dict(
            status="Success", position=[q, q - .24]))
        path = self.robot.plan({**cmd, "delta_mm": -5})
        targets = np.stack([step["right_arm_joint_state"] for step in [first, *path]])
        self.assertLessEqual(np.abs(np.diff(targets, axis=0)).max(), .05 + 1e-10)
        np.testing.assert_allclose(targets[-1], self.current["right"] - .24)

    def use_x5_mounts(self):
        for arm, x in zip(self.manager.robot_list, (-.3, .3)):
            arm.entity_origin_pose = [x, -.45, .765, .707, 0, 0, .707]
            self.current[arm.side] = np.zeros(6)
        self.robot = Robot(self)

    def test_dual_aligns_shorter_plan_and_commits_only_completed_step(self):
        self.use_x5_mounts()
        cmd = dict(action="dual", left=dict(action="move_relative", axis="x", delta_mm=-10),
                   right=dict(action="gripper", value="close"))
        path = self.robot.plan(cmd)
        self.assertEqual(len(path), 6)
        self.assertEqual(self.robot.hold["right_ee_joint_state"][0], 1.)
        self.assertTrue(all(a["right_ee_joint_state"][0] == 0 for a in path))
        np.testing.assert_allclose(path[-1]["left_arm_joint_state"], .24)
        np.testing.assert_array_equal(path[-1]["left_arm_joint_state"], path[-2]["left_arm_joint_state"])
        self.robot.commit(path[0])
        self.assertEqual(self.robot.hold["right_ee_joint_state"][0], 0.)
        np.testing.assert_allclose(self.robot.hold["left_arm_joint_state"], .048)

    def test_dual_repeated_grip_is_held_while_other_arm_moves(self):
        self.use_x5_mounts()
        opened = dict(action="gripper", value="open")
        self.assertEqual(self.robot.plan(dict(action="dual", left=opened, right=opened)), [])
        path = self.robot.plan(dict(action="dual", left=opened,
                                    right=dict(action="rotate_relative", axis="roll", delta_deg=5)))
        self.assertEqual(len(path), 5)
        self.assertTrue(all(a["left_ee_joint_state"][0] == 1 for a in path))
        np.testing.assert_allclose(path[-1]["right_arm_joint_state"], .24)
        np.testing.assert_allclose(path[-1]["left_arm_joint_state"], 0.)

    def test_dual_independent_moves_and_atomic_failure(self):
        self.use_x5_mounts()
        cmd = dict(action="dual", left=dict(action="move_relative", axis="x", delta_mm=-10),
                   right=dict(action="move_relative", axis="z", delta_mm=5))
        goals = []

        def separate(q, goal, real_robot_pose):
            goals.append(goal)
            return {"status": "Success", "position": [q, q + real_robot_pose[0] / 2]}

        self.manager.planner["x5"] = NS(plan_path=separate)
        path = self.robot.plan(cmd)
        np.testing.assert_allclose(goals[0][:3], [.09, .2, .9501])
        np.testing.assert_allclose(goals[1][:3], [.1, .2, .9551])
        np.testing.assert_allclose(path[-1]["left_arm_joint_state"], -.15)
        np.testing.assert_allclose(path[-1]["right_arm_joint_state"], .15)

        def fail_right(q, goal, real_robot_pose):
            if real_robot_pose[0] > 0:
                return {"status": "Fail"}
            return separate(q, goal, real_robot_pose)

        self.manager.planner["x5"] = NS(plan_path=fail_right)
        with self.assertRaisesRegex(ValueError, "unreachable"):
            self.robot.plan(cmd)
        np.testing.assert_allclose(self.robot.hold["left_arm_joint_state"], 0.)
        np.testing.assert_allclose(self.robot.hold["right_arm_joint_state"], 0.)

    def test_clearance_rejects_dual_only_without_committing(self):
        self.use_x5_mounts()
        self.manager.planner["x5"] = NS(plan_path=lambda q, *a, **kw: dict(
            status="Success", position=[q, [1.57, 0, 0, 0, 0, 0]]))
        left = dict(action="move_relative", axis="x", delta_mm=10)
        with self.assertRaisesRegex(ValueError, "Keep arms apart"):
            self.robot.plan(dict(action="dual", left=left, right=dict(action="gripper", value="close")))
        self.assertEqual(self.robot.hold["right_ee_joint_state"][0], 1.)
        np.testing.assert_allclose(self.robot.hold["left_arm_joint_state"], 0.)
        self.assertTrue(self.robot.plan(dict(arm="left", **left)))
