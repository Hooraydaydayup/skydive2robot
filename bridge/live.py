"""RoboDojo transport. Isolate native commands, raw scores and simulator metadata from HTTP."""
import asyncio
import hashlib
import json
import math
import time
from pathlib import Path

from .session import HOLD_MM, HOLD_DEGREES, Session, now, save
from .protocol import public_state
from mock.scenarios import Progress


def tracking_warning(cmd, before, after):
    """Only compare completed translations against the gripper's own measurements."""
    parts = {s:cmd[s] for s in ("left", "right")} if cmd["action"] == "dual" else {cmd["arm"]:cmd}
    warnings = []
    for side, part in parts.items():
        if part["action"] != "move_relative":
            continue
        b, a = before[side], after[side]
        target = list(b["xyz"])
        target["xyz".index(part["axis"])] += part["delta_mm"]
        u, v = b["quat"], a["quat"]
        cosine = abs(sum(x*y for x,y in zip(u,v))) / (math.hypot(*u) * math.hypot(*v))
        drift = math.degrees(2 * math.acos(min(1., cosine)))
        if math.dist(target, a["xyz"]) > 3 or drift > 1.5:
            warnings.append(side.title() + " drift · check pose")
    return " / ".join(warnings)


class LiveSession(Session):
    def __init__(self, args, root: Path):
        super().__init__(args, root)
        self.path = root / "runtime" / (self.episode_id + ".sock")
        self.stop_file = self.folder / "interrupt"
        self.writer = None
        self.finished = False
        self.progress = None

    async def receive(self):
        data = await self.reader.readline()
        if not data:
            raise ConnectionError("Simulator closed")
        return json.loads(data)

    async def initialize(self):
        self.reader, self.writer = await asyncio.open_unix_connection(self.path, limit=8*1024*1024)
        initial = await self.receive()
        self.set_frame(initial)
        self.progress = Progress(self.frame["arms"])
        self.step_limit = json.loads((self.folder / "sim_config.json").read_text())["step_limit"]
        metadata = {**vars(self.args), "created_utc": now(), "task": "general_pickup",
                    "robot": "arx_x5", "seed": 0, "num_envs": 1, "eval_batch": False,
                    "stream": "native_step_rgb", "preview_queue_size": 1,
                    "action_type": "joint", "step_limit": self.step_limit,
                    "operator_source": "declared_at_launch", "instruction": self.frame["instruction"],
                    "extra_proprioception": ["measured_gripper_opening"],
                    "gripper_source": "measured finger positions normalized by physical limits",
                    "rotation": "world delta * current wxyz, relative to top-down",
                    "units": {"xyz":"mm","rotation":"deg"}}
        for mock_only in ("max_steps", "step_ms"):
            metadata.pop(mock_only, None)
        if self.mode == "hold":
            metadata.update(hold_chunk_mm=HOLD_MM, hold_chunk_degrees=HOLD_DEGREES, hold_timeout_ms=500)
        if self.args.operator == "skydive":
            (self.folder / "prompt.txt").write_bytes((Path(__file__).resolve().parents[1] / "SKYDIVE_PROMPT.txt").read_bytes())
        with (self.folder / "manifest.json").open("x") as f:
            json.dump(metadata, f, indent=2)
        self.event("initialized")
        self.transition("READY")

    def snapshot(self):
        frame = super().snapshot()
        if self.args.operator == "human":
            frame["manual"] = True
        return frame

    def set_frame(self, data):
        if data["kind"] != "observation":
            raise ValueError("Expected observation")
        self.steps = data["steps"]
        self.obs_id += 1
        views = {key: data["images"][key] for key in ("head","left","right")}
        self.frame = dict(arms=public_state(data["arms"]), instruction=data["instruction"], images=views)
        self.log("observations", observation_id=self.obs_id, arms=self.frame["arms"],
                 image_b64_sha256={k:hashlib.sha256(v.encode()).hexdigest() for k,v in views.items()})

    def summary(self):
        save(self.folder / "summary.json", dict(
            backend="robodojo", episode_id=self.episode_id, operator=self.args.operator,
            scenario="general_pickup", control_mode=self.mode, status=self.status, reason=self.reason,
            preview_offered=self.previews, preview_replaced=self.replaced_previews,
            attempts=self.attempts, native_steps=self.steps, observation_id=self.obs_id,
            no_progress_streak=self.progress.streak, connections=self.connections,
            observed_duration_s=round(time.monotonic() - self.start,3),
            extra_proprioception=["measured_gripper_opening"],
            expected_official_result="_result.json"))

    def halt(self, cause):
        self.stop_file.touch()
        super().halt(cause)

    def transition(self, status, note=""):
        super().transition(status, note)
        if status in ("ENDED","ERROR") and not self.finished:
            self.finished = True
            if self.reason in ("give_up","no_progress"):
                self.writer.write(b'{"finish":true}\n')
            self.writer.close()

    async def execute(self, cmd):
        start, first, before = time.monotonic(), self.steps, self.frame["arms"]
        self.event("command", command=cmd)
        if self.interrupt.is_set():
            self.receipt(cmd, "stopped")
            if self.request == "give_up":
                self.reason = "give_up"
            self.transition("ENDED" if self.reason else "PAUSED")
            return
        self.stop_file.unlink(missing_ok=True)
        payload = {"cmd": cmd, "held": bool(self.hold_id)}
        self.writer.write(json.dumps(payload).encode() + b"\n")
        await self.writer.drain()
        data = await self.receive()
        if data["kind"] == "executing":
            self.transition("EXECUTING")
            data = await self.receive()
        # Unknown or out-of-order frames must never be interpreted as motion completion.
        preview_count = 0
        while data["kind"] == "preview":
            if self.status != "EXECUTING" or data["steps"] != self.steps + 1:
                raise ValueError("Unordered simulation preview")
            self.steps = data["steps"]
            preview_count += 1
            self.preview(data)
            data = await self.receive()
        if (data["kind"] != "observation" or data.get("preview_count", 0) != preview_count
                or data["steps"] not in (self.steps, self.steps + 1)):
            raise ValueError("Incomplete simulation stream")
        if data.get("expired") and not self.interrupt.is_set():
            self.timeout_hold(self.hold_id)
        self.transition("OBSERVATION_SYNC")
        self.set_frame(data)
        note = data["note"]
        count = self.steps - first
        partial = count < data["planned_steps"]
        stopped = self.interrupt.is_set()
        outcome = ("stopped" if stopped and partial else "partial" if partial
                   else "failed" if note else "completed")
        if outcome == "completed" and count and not data["ended"] and not stopped:
            note = tracking_warning(cmd, before, self.frame["arms"])
            if note:
                outcome = "deviation"
        if count or not stopped:
            self.attempts += 1
            self.progress.observe(self.frame["arms"])
        if data["ended"]:
            self.reason = "official_end"
        elif self.request == "give_up":
            self.reason = "give_up"
        elif self.progress.streak >= self.args.no_progress_limit:
            self.reason = "no_progress"
        self.log("commands", command=cmd, hold_id=self.hold_id, before=before, after=self.frame["arms"],
                 observation_after=self.obs_id, planned_steps=data["planned_steps"],
                 preview_count=preview_count, preview_ms=data.get("preview_ms", 0),
                 simultaneous_steps=data.get("simultaneous_steps", 0),
                 native_steps=count, step_begin=first, step_end=self.steps, outcome=outcome,
                 note=note, plan_ms=data["plan_ms"], execution_ms=data["execution_ms"],
                 total_ms=round((time.monotonic()-start)*1000,1),
                 no_progress_streak=self.progress.streak, end_reason=self.reason)
        self.finish_motion(cmd, outcome, note, stopped)
