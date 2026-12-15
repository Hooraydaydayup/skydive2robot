"""MOCK geometry in millimetres, with wxyz quaternions relative to top down."""

import math


WORLD_AXES = {"pitch": 0, "roll": 1, "yaw": 2}
TOOL_LENGTH_MM = 150.1


def _unit(quat):
    norm = math.hypot(*quat)
    if len(quat) != 4 or not math.isfinite(norm) or norm < 1e-12:
        raise ValueError("Invalid orientation")
    return [v / norm for v in quat]


def _multiply(a, b):
    w, x, y, z = a
    p, i, j, k = b
    return [
        w * p - x * i - y * j - z * k,
        w * i + x * p + y * k - z * j,
        w * j - x * k + y * p + z * i,
        w * k + x * j - y * i + z * p,
    ]


def rotate_world(quat, axis, delta_deg):
    """Apply a signed rotation about a fixed world axis by left multiplication."""
    half = math.radians(delta_deg) / 2
    delta = [math.cos(half), 0.0, 0.0, 0.0]
    delta[1 + WORLD_AXES[axis]] = math.sin(half)
    return _unit(_multiply(delta, quat))


def rotate_vector(quat, xyz):
    w, x, y, z = q = _unit(quat)
    return _multiply(_multiply(q, [0.0, *xyz]), [w, -x, -y, -z])[1:]


def grasp_to_flange(xyz, quat):
    # In the MOCK identity orientation the tool points along world -Z.
    offset = rotate_vector(quat, [0.0, 0.0, TOOL_LENGTH_MM])
    return [p + d for p, d in zip(xyz, offset)]


def flange_to_grasp(xyz, quat):
    offset = rotate_vector(quat, [0.0, 0.0, -TOOL_LENGTH_MM])
    return [p + d for p, d in zip(xyz, offset)]
