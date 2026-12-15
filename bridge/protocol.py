"""Wire format. Only project explicitly public data into browser messages."""
from __future__ import annotations

import json
import re

MM = (1, 5, 10, 20, 50, 100)
DEGREES = (1, 5, 15, 30, 90)
ID = re.compile(r"[A-Za-z0-9_-]{1,80}")
ARMS = ("left", "right")
DIRECT = ("move_relative", "rotate_relative", "gripper")
HOLDS = ("hold_start", "hold_pair")
BASE = {"episode_id", "command_id", "observation_id", "action"}
EXTRA = {
    "move_relative": {"arm", "axis", "delta_mm"},
    "rotate_relative": {"arm", "axis", "delta_deg"},
    "gripper": {"arm", "value"},
    "hold_start": {"arm", "axis", "sign"},
    "dual": set(ARMS), "hold_pair": set(ARMS),
    "hold_release": {"hold_id"}, "hold_ping": {"hold_id"},
    "stop": set(), "give_up": set(), "resume": set(),
}


def _unique(pairs):
    if len(pairs) != len(dict(pairs)):
        raise ValueError("duplicate key")
    return dict(pairs)


def parse(raw):
    try:
        cmd = json.loads(raw, object_pairs_hook=_unique)
    except (ValueError, RecursionError):
        raise ValueError("Invalid JSON") from None
    if type(cmd) is not dict:
        raise ValueError("Expected a command")
    for key in ("episode_id", "command_id"):
        if type(cmd.get(key)) is not str or not ID.fullmatch(cmd[key]):
            raise ValueError("Invalid ID")
    obs = cmd.get("observation_id")
    if type(obs) is not int or obs < 1:
        raise ValueError("Invalid observation")
    action = cmd.get("action")
    if type(action) is not str or action not in EXTRA or set(cmd) != BASE | EXTRA[action]:
        raise ValueError("Invalid command fields")
    if "arm" in cmd and cmd["arm"] not in ("left", "right"):
        raise ValueError("Select one arm")
    if action in ("hold_release", "hold_ping"):
        if type(cmd["hold_id"]) is not str or not ID.fullmatch(cmd["hold_id"]):
            raise ValueError("Invalid hold ID")
    if action in ("dual", "hold_pair"):
        for side in ARMS:
            part = cmd[side]
            if type(part) is not dict:
                raise ValueError("Invalid paired action")
            if action == "dual":
                kind = part.get("action")
                if kind not in DIRECT or set(part) != (EXTRA[kind] - {"arm"}) | {"action"}:
                    raise ValueError("Invalid arm command")
            else:
                kind = "hold_start"
                if set(part) != {"axis", "sign"}:
                    raise ValueError("Invalid direction fields")
            _validate_motion(kind, part)
    else:
        _validate_motion(action, cmd)
    return cmd


def _validate_motion(action, cmd):
    if action == "hold_start" and (cmd["axis"] not in ("x","y","z","pitch","roll","yaw")
                                   or type(cmd["sign"]) is not int or abs(cmd["sign"]) != 1):
        raise ValueError("Invalid direction")
    if action == "gripper" and cmd["value"] not in ("open", "close"):
        raise ValueError("Invalid gripper action")
    if action in ("move_relative", "rotate_relative"):
        move = action == "move_relative"
        if cmd["axis"] not in (("x", "y", "z") if move else ("pitch", "roll", "yaw")):
            raise ValueError("Invalid axis")
        delta = cmd["delta_mm" if move else "delta_deg"]
        if type(delta) is not int or abs(delta) not in (MM if move else DEGREES):
            raise ValueError("Invalid step")


def public_state(arms):
    return {
        side: {
            "xyz": [round(float(n), 3) for n in arms[side]["xyz"]],
            "quat": [round(float(n), 7) for n in arms[side]["quat"]],
            "opening": round(float(arms[side]["opening"]), 5),
        }
        for side in ("left", "right")
    }


def label(cmd):
    if cmd["action"] == "dual":
        return " + ".join(label(dict(cmd[side], arm=side)) for side in ARMS)
    arm = cmd["arm"].title()
    if cmd["action"] == "gripper":
        return f'{arm} · {cmd["value"].title()}'
    if cmd["action"] == "move_relative":
        return f'{arm} · {cmd["axis"].upper()} {cmd["delta_mm"]:+} mm'
    return f'{arm} · {cmd["axis"].title()} {cmd["delta_deg"]:+}°'
