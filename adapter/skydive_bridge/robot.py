"""Single-environment ARX X5 adapter. Call exclusively on the simulator thread."""
import base64
import copy
import math

import numpy as np


_VIEWS = {"head": "cam_head", "left": "cam_left_wrist", "right": "cam_right_wrist"}
_SIDES = ("left", "right")

# X5A.urdf joint origin (mm), fixed roll, joint axis index, and the child's
# rounded-out local mesh bounds (mm). Link 6 includes the camera, its mount
# and the entire swept volume of the two 44 mm prismatic fingers.
_X5_CHAIN = (
    ((0, 0, 60.5), 0., 2, (-23, -40, -1), (38, 40, 58)),
    ((20, 0, 40), 0., 1, (-293, -31, -29), (29, 37, 29)),
    ((-264, 0, 0), 3.1416, 1, (-18, -39, -85), (274, 39, 18)),
    ((245, 0, -56), 0., 1, (-18, -32, -87), (99, 32, 18)),
    ((67.75, .5, -86.5), 0., 2, (-31, -31, 1), (32, 31, 116)),
    ((28.95, 0, 86.5), -3.1416, 0, (-1, -90, -35), (160, 90, 90)),
)


def _x5_clearance(side, base_x, base_x_row, path):
    """Minimum signed distance (mm) to X=0 for a sampled dual path.

    Only world X is needed, so propagate the first row of the world rotation.
    This is a conservative split-workspace guard, not a collision solver.
    """
    path = _array(path)
    if path.ndim != 2 or path.shape[1] != len(_X5_CHAIN) or not len(path):
        raise ValueError("Expected an X5 joint path")
    # Include measured start, each native command and intermediate samples.
    delta = np.diff(path, axis=0)
    count = np.maximum(1, np.ceil(np.max(np.abs(delta), axis=1) / .005).astype(int))
    idx = np.repeat(np.arange(len(delta)), count)
    t = (np.arange(len(idx)) - np.repeat(np.cumsum(count) - count, count)) / count[idx]
    q = np.vstack((path[idx] + t[:, None] * delta[idx], path[-1]))
    sign = -1 if side == "left" else 1
    row = np.tile(sign * _array(base_x_row), (len(q), 1))
    x = np.full(len(q), sign * float(base_x) * 1000.)
    minimum = x[0] - 31.  # fixed pedestal

    def rotate(axis, angle):
        a, b = (axis + 1) % 3, (axis + 2) % 3
        c, s = np.cos(angle), np.sin(angle)
        row[:, a], row[:, b] = row[:, a] * c + row[:, b] * s, row[:, b] * c - row[:, a] * s

    for i, (offset, roll, axis, low, high) in enumerate(_X5_CHAIN):
        x += (row * offset).sum(axis=1)
        if roll:
            rotate(0, roll)
        rotate(axis, q[:, i])
        projected_min = x + np.minimum(row * low, row * high).sum(axis=1)
        minimum = min(minimum, projected_min.min())
    return minimum


def _xpl():
    from XPolicyLab.policy.GPT_6_Astra_Direct_EEF import pose
    from XPolicyLab.utils.process_data import encode_image_bit, get_robot_action_dim_info
    return pose, encode_image_bit, get_robot_action_dim_info("arx_x5")


def _array(data):
    if hasattr(data, "detach"):
        data = data.detach().cpu().numpy()
    result = np.asarray(data, dtype=np.float64)
    if not np.isfinite(result).all():
        raise ValueError("Non-finite robot data")
    return result


def _resample(current, path, limits, max_delta):
    """Resample in joint space with a speed bound even on uneven cuRobo paths."""
    path = _array(path)
    if path.ndim != 2 or not len(path) or path.shape[1:] != current.shape:
        raise ValueError("Invalid planner path")
    if np.any(path < limits[:, 0] - 1e-6) or np.any(path > limits[:, 1] + 1e-6):
        raise ValueError("Joint limit exceeded")
    path = np.vstack((current, path))
    cost = np.max(np.abs(np.diff(path, axis=0)) / max_delta, axis=1)
    distance = np.r_[0., np.cumsum(cost)]
    count = max(1, math.ceil(float(distance[-1])))
    points = np.linspace(0., distance[-1], count + 1)[1:]
    return np.column_stack([np.interp(points, distance, col) for col in path.T])


class Robot:
    def __init__(self, env):
        if env.num_envs != 1:
            raise ValueError("Expected a single environment")
        self.env = env
        self.manager = env.robot_manager
        self.pose, self.encode, dims = _xpl()
        self.reference = np.asarray(self.pose.TOP_DOWN_QUAT_WXYZ)
        self.robots, self.hold, self.limits, self.max_delta, self.fingers = {}, {}, {}, {}, {}
        hz = float(env.obs_manager.collect_freq)
        if not math.isfinite(hz) or hz <= 0:
            raise ValueError("Invalid control frequency")
        for i, side in enumerate(_SIDES):
            robot = self.manager.get_robot_by_arm_name(side + "_arm")
            self.robots[side] = robot
            if robot.robot_name not in self.manager.planner:
                self.manager._setup_planner(robot)
            asset = self.manager.robot_key[self.manager.robot_list.index(robot)]
            data = asset.data
            joints = robot.arm_joint_indices
            self.limits[side] = _array(data.soft_joint_pos_limits[0, joints])
            speed = _array(data.joint_vel_limits[0, joints])
            self.max_delta[side] = np.minimum(0.05, speed / hz)
            if np.any(speed <= 0) or len(joints) != dims["arm_dim"][i] or dims["ee_dim"][i] != 1:
                raise ValueError("Unexpected robot configuration")
            self.fingers[side] = _array(data.joint_pos_limits[0, robot.gripper_joint_indices])
            if np.any(self.fingers[side][:, 1] <= self.fingers[side][:, 0]):
                raise ValueError("Invalid finger range")
            # At official reset both X5 jaws are commanded fully open. Measured
            # values can lag or remain blocked while holding an object.
            self.hold[side + "_arm_joint_state"] = self._joints(robot)
            self.hold[side + "_ee_joint_state"] = np.ones(dims["ee_dim"][i])

    def _joints(self, robot):
        return _array(self.manager.get_joint(robot, env_idx_list=[0])[0]).copy()

    def _opening(self, side):
        robot = self.robots[side]
        actual = _array(self.manager.get_end_effector_real_val(robot, env_idx_list=[0])[0])
        lo, hi = self.fingers[side].T
        fraction = np.mean(np.clip((actual - lo) / (hi - lo), 0., 1.))
        return float(fraction if robot.gripper_move["sign"] == 1 else 1 - fraction)

    def _centre(self, flange):
        p = self.pose
        q = p.quat_normalize(flange[3:7])
        return flange[:3] + p.GRASP_POINT_OFFSET_M * p.tool_axis(q), q

    def capture(self, obs=None):
        if obs is None:
            obs = self.env.get_obs()
        instruction = obs["instruction"]
        if not isinstance(instruction, str) or not instruction.strip():
            raise ValueError("Missing task instruction")
        arms = {}
        for side in _SIDES:
            xyz, q = self._centre(_array(obs["state"][side + "_ee_pose"]))
            relative = self.pose.quat_multiply(q, self.pose.quat_conjugate(self.reference))
            arms[side] = dict(xyz=(1000 * xyz).tolist(), quat=relative.tolist(),
                              opening=self._opening(side))
        images = {}
        for view, camera in _VIEWS.items():
            rgb = np.asarray(obs["vision"][camera]["color"])
            if rgb.ndim != 3 or rgb.shape[2] != 3 or rgb.dtype != np.uint8:
                raise ValueError("Invalid RGB frame")
            images[view] = base64.b64encode(self.encode(rgb, quality=90)).decode("ascii")
        return dict(instruction=instruction, arms=arms, images=images)

    def _goal(self, robot, cmd):
        p = self.pose
        flange = self.manager.get_real_endpose(robot, env_idx_list=[0])[0]
        centre, q = self._centre(_array(flange))
        axis = cmd.get("axis")
        if cmd["action"] == "move_relative":
            mm = cmd.get("delta_mm")
            if axis not in ("x", "y", "z") or type(mm) is not int or abs(mm) not in (1, 5, 10, 20, 50, 100):
                raise ValueError("Invalid translation")
            centre["xyz".index(axis)] += mm / 1000
        else:
            deg = cmd.get("delta_deg")
            axes = ("pitch", "roll", "yaw")
            if axis not in axes or type(deg) is not int or abs(deg) not in (1, 5, 15, 30, 90):
                raise ValueError("Invalid rotation")
            half = math.radians(deg) / 2
            dq = np.array([math.cos(half), 0., 0., 0.])
            dq[1 + axes.index(axis)] = math.sin(half)
            q = p.quat_normalize(p.quat_multiply(dq, q))
        return np.r_[centre - p.GRASP_POINT_OFFSET_M * p.tool_axis(q), q]

    def _plan_dual(self, cmd):
        plans = {}
        for side in _SIDES:
            part = cmd.get(side)
            if (not isinstance(part, dict) or "arm" in part or
                    part.get("action") not in ("move_relative", "rotate_relative", "gripper")):
                raise ValueError("Invalid dual command")
            plans[side] = self.plan({**part, "arm": side})
        count = max(map(len, plans.values()))
        if not count:
            return []
        # Both plans were computed against the same unadvanced simulation.
        # Pad only the shorter side, holding its last requested targets.
        combined = []
        for index in range(count):
            native = {}
            for side, plan in plans.items():
                waypoint = plan[min(index, len(plan) - 1)] if plan else self.hold
                for suffix in ("_arm_joint_state", "_ee_joint_state"):
                    key = side + suffix
                    native[key] = waypoint[key].copy()
            combined.append(self.env.validate_action_dict(native))
        for side, robot in self.robots.items():
            base = _array(robot.entity_origin_pose)
            if robot.robot_name != "x5" or base.shape != (7,):
                raise ValueError("Dual motion requires X5 base poses")
            trajectory = [self._joints(robot), *(a[side + "_arm_joint_state"] for a in combined)]
            clearance = _x5_clearance(side, base[0], self.pose.quat_to_matrix(base[3:])[0], trajectory)
            if not np.isfinite(clearance) or clearance < 30.:
                raise ValueError("Keep arms apart")
        return combined

    def plan(self, cmd):
        if cmd.get("action") == "dual":
            return self._plan_dual(cmd)
        side = cmd.get("arm")
        if side not in _SIDES:
            raise ValueError("Select one arm")
        robot = self.robots[side]
        action = cmd.get("action")
        if action == "gripper":
            if cmd.get("value") not in ("open", "close"):
                raise ValueError("Invalid gripper command")
            key = side + "_ee_joint_state"
            goal = float(cmd["value"] == "open")
            if self.hold[key][0] == goal:
                return []
            travel = max(abs(self.hold[key][0] - goal), abs(self._opening(side) - goal))
            path = np.full((max(1, math.ceil(6 * travel)), 1), goal)
        elif action in ("move_relative", "rotate_relative"):
            key = side + "_arm_joint_state"
            current = self._joints(robot)
            planned = self.manager.planner[robot.robot_name].plan_path(
                current, self._goal(robot, cmd), real_robot_pose=copy.deepcopy(robot.entity_origin_pose))
            if planned.get("status") != "Success" or planned.get("position") is None:
                raise ValueError("Pose unreachable")
            limits, max_delta = self.limits[side], self.max_delta[side]
            path = _resample(current, planned["position"], limits, max_delta)
            # When reversing a movement, the last setpoint can still be ahead
            # of the measured joints. Bound that transition across clicks too.
            previous = self.hold[key]
            if np.any(np.abs(path[0] - previous) > max_delta + 1e-10):
                path = np.vstack((_resample(previous, current[None, :], limits, max_delta), path))
        else:
            raise ValueError("Unknown action")
        commands = []
        for point in path:
            native = {name: value.copy() for name, value in self.hold.items()}
            native[key] = point.copy()
            commands.append(self.env.validate_action_dict(native))
        return commands

    def commit(self, native_action):
        """Latch only the target that take_action actually consumed."""
        self.hold = {key: _array(value).copy() for key, value in native_action.items()}
