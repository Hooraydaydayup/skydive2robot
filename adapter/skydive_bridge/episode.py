"""Synchronous policy loop: one bounded request, only the simulator thread touches Isaac."""
import hashlib
import json
import os
from pathlib import Path
import select
import time
import traceback

from .robot import Robot
from bridge.protocol import parse


def interact(env, channel):
    try:
        _loop(env, channel)
    except Exception as exc:
        traceback.print_exc()
        # Do not let an adapter/infrastructure failure become a task score.
        raise ConnectionError("Simulation bridge unavailable") from exc


def _loop(env, channel):
    def send(**data):
        channel.sendall(json.dumps(data, allow_nan=False, separators=(",", ":")).encode() + b"\n")

    out = Path(os.environ["SKY_OUT"])
    stopped = out / "interrupt"
    robot = Robot(env)
    layout_id = int(env.env_seeds[0])
    layout = Path(env.seed_manager.seed_info[layout_id]["scene_layout"])
    info = dict(layout_id=layout_id, layout=layout.name,
                layout_sha256=hashlib.sha256(layout.read_bytes()).hexdigest(),
                step_limit=int(env.step_lim), dt=float(env.dt),
                control_hz=int(env.obs_manager.collect_freq))
    (out / "sim_config.json").write_text(json.dumps(info, indent=2))
    obs = robot.capture()
    send(kind="observation", **obs, steps=int(env.take_action_cnt[0]))
    with channel.makefile("rb") as stream:
        while not env.end_flag[0]:
            line = stream.readline(2048)
            if not line:
                raise ConnectionError("Control bridge lost")
            if line == b'{"finish":true}\n':
                return
            packet = json.loads(line)
            cmd = parse(json.dumps(packet["cmd"]))
            held = packet["held"]
            expired = False
            if cmd["episode_id"] != os.environ["ROBODOJO_RUN_ID"]:
                raise ValueError("Wrong episode")
            start = time.monotonic()
            before = int(env.take_action_cnt[0])
            note = ""
            try:
                targets = robot.plan(cmd)
            except ValueError as exc:
                print("[Skydive] Planning rejected:", exc, flush=True)
                note = "Keep arms apart" if str(exc) == "Keep arms apart" else "Planning failed"
                targets = []
            planned = time.monotonic()
            if targets:
                send(kind="executing")
            raw = None
            simultaneous_steps = 0
            preview_count = 0
            preview_time = 0.
            for index, native in enumerate(targets, start=1):
                if stopped.exists() or env.end_flag[0]:
                    break
                if held and time.monotonic() >= json.loads((out / "hold_until.json").read_text()):
                    expired = True
                    break
                if select.select([channel], [], [], 0)[0]:
                    raise ConnectionError("Unexpected channel close or overlapping action")
                prev = int(env.take_action_cnt[0])
                env.take_action(native)
                if int(env.take_action_cnt[0]) != prev + 1:
                    raise RuntimeError("Unexpected action counter")
                # Count calls that change both arm targets without retaining any joint trace.
                if cmd["action"] == "dual" and all(
                    any((abs(native[key] - robot.hold[key]) > 1e-7).any()
                        for key in (side + "_arm_joint_state", side + "_ee_joint_state"))
                    for side in ("left", "right")
                ):
                    simultaneous_steps += 1
                robot.commit(native)
                # One frame per native command. RoboDojo streams its own terminal frame.
                raw = None if env.end_flag[0] else env.get_obs()
                if raw is not None and index < len(targets):
                    preview_start = time.monotonic()
                    obs = robot.capture(raw)
                    raw = None
                    send(kind="preview", steps=prev + 1, **obs)
                    preview_count += 1
                    preview_time += time.monotonic() - preview_start
            finish = time.monotonic()
            steps = int(env.take_action_cnt[0])
            # Stop or hold expiry may leave the last preview as the final pose.
            # Reuse its encoded images and avoid a second observation/recording.
            if steps - before > preview_count:
                obs = robot.capture(raw)
            send(kind="observation", **obs, steps=steps, ended=bool(env.end_flag[0]),
                 preview_count=preview_count, preview_ms=round(1000 * preview_time, 1),
                 simultaneous_steps=simultaneous_steps, expired=expired, planned_steps=len(targets), note=note, plan_ms=round(1000*(planned-start), 1),
                 execution_ms=round(1000*(finish-planned), 1))
            print(f"[Skydive] {cmd['command_id']} {before}->{steps}", flush=True)
