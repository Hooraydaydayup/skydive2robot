"""One episode, one motion at a time. The event loop owns all MOCK mutations."""
from __future__ import annotations

import asyncio
from collections import deque
import hashlib
import json
import logging
import secrets
import time
from datetime import datetime, timezone
from pathlib import Path

from bridge.protocol import ARMS, HOLDS, ID, label, parse, public_state
from mock.backend import MockWorld
from mock.render import render_views
from mock.scenarios import INSTRUCTIONS, Progress, SEQUENCE, sequence_match


HOLD_MM = 5
HOLD_DEGREES = 5
PICKUP_PROMPTS = {"step": "SKYDIVE_PROMPT_STEP.txt", "hold": "SKYDIVE_PROMPT_HOLD.txt"}


def increment(direction):
    axis, sign = direction["axis"], direction["sign"]
    if axis in ("x", "y", "z"):
        return dict(action="move_relative", axis=axis, delta_mm=HOLD_MM * sign)
    return dict(action="rotate_relative", axis=axis, delta_deg=HOLD_DEGREES * sign)


def now():
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


def save(path, data):
    temp = path.with_suffix(".tmp")
    temp.write_text(json.dumps(data, indent=2, allow_nan=False) + "\n")
    temp.replace(path)


class ControllerOutbox:
    """One consumer. Replies are ordered and reliable, video has one replaceable slot."""
    def __init__(self):
        self.control = deque()
        self.preview = None
        self.available = asyncio.Event()

    def empty(self):
        return not self.control and self.preview is None

    def put_nowait(self, packet):
        if packet is not None and packet["type"] == "preview":
            self.preview = packet
        else:
            if len(self.control) >= 16:
                raise asyncio.QueueFull
            if packet is None or packet["type"] == "observation":
                self.preview = None
            self.control.append(packet)
        self.available.set()

    def get_nowait(self):
        if self.control:
            return self.control.popleft()
        if self.preview is None:
            raise asyncio.QueueEmpty
        frame, self.preview = self.preview, None
        return frame

    async def get(self):
        while self.empty():
            self.available.clear()
            await self.available.wait()
        return self.get_nowait()


class Session:
    def __init__(self, args, root: Path):
        self.args = args
        self.mode = getattr(args, "control_mode", "step")
        self.episode_id = args.run_id
        if not ID.fullmatch(args.run_id):
            raise ValueError("Invalid run ID")
        self.folder = root / "results" / args.run_id
        self.folder.mkdir(parents=True, exist_ok=True)
        self.status, self.reason, self.task = "INITIALIZING", None, None
        self.world = MockWorld() if args.backend == "mock" else None
        self.start = time.monotonic()
        self.steps = self.obs_id = self.attempts = 0
        self.progress = Progress(public_state(self.world.arms)) if self.world else None
        self.matches = []
        self.history = []
        self.receipts = {}
        self.outbox = None
        self.interrupt = asyncio.Event()
        self.request = None
        self.frame = {}
        self.connections = 0
        self.previews = self.replaced_previews = 0
        self.hold_id = self.watchdog = None
        self.hold_deadline = 0.
        self.hold_origin = None

    def write_manifest(self, metadata):
        metadata["control_mode"] = self.mode
        if self.mode == "hold":
            metadata.update(hold_chunk_mm=HOLD_MM, hold_chunk_degrees=HOLD_DEGREES, hold_timeout_ms=500)
        if self.args.operator == "skydive" and (self.args.backend == "robodojo" or self.args.scenario == "pickup"):
            source = Path(__file__).resolve().parents[1] / PICKUP_PROMPTS[self.mode]
            prompt = source.read_bytes()
            metadata.update(prompt_source=source.name, prompt_sha256=hashlib.sha256(prompt).hexdigest())
            with (self.folder / "prompt.txt").open("xb") as file:
                file.write(prompt)
        with (self.folder / "manifest.json").open("x") as file:
            json.dump(metadata, file, indent=2)

    async def initialize(self):
        metadata = {**vars(self.args), "created_utc": now(), "simulation": "MOCK",
                    "extra_proprioception": ["measured_gripper_opening"],
                    "gripper_source": "synthetic_measured_opening_fraction",
                    "rotation": "world delta * current wxyz, top-down identity",
                    "units": {"xyz": "mm", "rotation": "deg"},
                    "instruction": INSTRUCTIONS[self.args.scenario],
                    "operator_source": "declared_at_launch"}
        self.write_manifest(metadata)
        self.event("initialized")
        await self.capture()
        self.transition("READY")

    def log(self, name, **data):
        with (self.folder / f"{name}.jsonl").open("a") as file:
            file.write(json.dumps({"utc": now(), **data}, allow_nan=False) + "\n")

    def event(self, kind, **data):
        self.log("events", event=kind, observation_id=self.obs_id, step=self.steps, **data)

    def summary(self):
        data = dict(backend="mock", episode_id=self.episode_id, operator=self.args.operator,
                    scenario=self.args.scenario, control_mode=self.mode, status=self.status, reason=self.reason,
                    preview_offered=self.previews, preview_replaced=self.replaced_previews,
                    attempts=self.attempts, mock_steps=self.steps, observation_id=self.obs_id,
                    no_progress_streak=self.progress.streak, connections=self.connections,
                    observed_duration_s=round(time.monotonic() - self.start, 3),
                    extra_proprioception=["measured_gripper_opening"], official_score=None)
        if self.args.scenario == "sequence":
            data.update(sequence_matches=self.matches, sequence_length=len(SEQUENCE))
        save(self.folder / "summary.json", data)

    def emit(self, packet):
        if self.outbox is not None:
            try:
                self.outbox.put_nowait(packet)
            except asyncio.QueueFull:
                # Never block Stop behind a non-reading client.
                queue = self.outbox
                self.disconnect()
                while not queue.empty():
                    queue.get_nowait()
                queue.put_nowait(None)

    def preview(self, frame):
        # Intermediate frames cannot become a command basis or disclose simulator counters.
        if self.outbox is None or self.interrupt.is_set() or self.status != "EXECUTING":
            return
        self.previews += 1
        if self.outbox.preview is not None:
            self.replaced_previews += 1
        self.emit(dict(type="preview", episode_id=self.episode_id, status="EXECUTING",
                       display_fps=self.args.display_fps, arms=public_state(frame["arms"]),
                       images={k: frame["images"][k] for k in ("head", "left", "right")}))

    def snapshot(self):
        return dict(type="observation", episode_id=self.episode_id, observation_id=self.obs_id,
                    status=self.status, backend=self.args.backend, control_mode=self.mode, instruction=self.frame.get("instruction", INSTRUCTIONS.get(self.args.scenario, "")),
                    history=self.history[-4:], display_fps=self.args.display_fps, arms=self.frame["arms"], images=self.frame["images"])

    async def render_mock(self):
        arms = public_state(self.world.arms)
        views = await asyncio.to_thread(render_views, arms, self.world.cube.copy())
        return {"arms": arms, "images": {key: views[key] for key in ("head", "left", "right")}}

    async def capture(self):
        self.frame = await self.render_mock()
        self.obs_id += 1
        self.log("observations", observation_id=self.obs_id, arms=self.frame["arms"],
                 image_b64_sha256={k: hashlib.sha256(v.encode()).hexdigest() for k, v in self.frame["images"].items()})

    def transition(self, status, note=""):
        if self.hold_id and status in ("EXECUTING", "OBSERVATION_SYNC") and self.status == "EXECUTING":
            return
        self.status = status
        self.event("status", status=status, note=note)
        self.summary()
        if status in ("READY", "PAUSED", "ENDED", "ERROR"):
            self.emit({**self.snapshot(), "note": note})
        else:
            self.emit(dict(type="status", status=status))

    def connect(self):
        if self.outbox is not None:
            return None
        self.outbox = ControllerOutbox()
        self.connections += 1
        self.event("connected")
        self.summary()
        self.emit(self.snapshot())
        return self.outbox

    def disconnect(self):
        self.outbox = None
        self.event("disconnected")
        if self.status not in ("ENDED", "ERROR", "PAUSED"):
            self.halt("disconnect")

    def halt(self, cause):
        if self.request != "give_up":
            self.request = cause
        self.interrupt.set()
        if self.outbox is not None:
            self.outbox.preview = None
        if self.task is None or self.task.done():
            if self.request == "give_up":
                self.reason = "give_up"
            self.transition("ENDED" if self.reason else "PAUSED")

    def receipt(self, cmd, outcome, note=""):
        packet = dict(type="receipt", command_id=cmd["command_id"], outcome=outcome, note=note)
        self.receipts[cmd["command_id"]] = packet
        self.emit(packet)

    def submit(self, raw):
        try:
            cmd = parse(raw)
        except ValueError as exc:
            self.emit(dict(type="rejected", note=str(exc)))
            self.event("rejected", cause=str(exc))
            return
        cid = cmd["command_id"]
        if cmd["episode_id"] != self.episode_id:
            self.emit(dict(type="rejected", note="Wrong episode"))
            return
        action = cmd["action"]
        if action in ("hold_release", "hold_ping"):
            # A gesture outlives many observations. Packets for a previous
            # pointer and in-flight keepalives after a release are harmless.
            if cmd["hold_id"] != self.hold_id or self.interrupt.is_set():
                return
            if action == "hold_release":
                self.event("hold_release", hold_id=self.hold_id)
                self.halt("hold_release")
            elif time.monotonic() >= self.hold_deadline:
                self.timeout_hold(self.hold_id)
            else:
                self.renew_hold()
            return
        if cid in self.receipts:
            self.emit({**self.receipts[cid], "duplicate": True})
            self.event("duplicate", command_id=cid)
            return
        if (action in HOLDS and self.mode != "hold" or
                action in ("move_relative", "rotate_relative", "dual") and self.mode != "step"):
            return self.receipt(cmd, "rejected", "Wrong control mode")
        if self.status in ("ENDED", "ERROR"):
            return self.receipt(cmd, "rejected", "Episode closed")
        if cmd["observation_id"] != self.obs_id and action != "stop":
            return self.receipt(cmd, "rejected", "Stale observation")
        if action in ("stop", "give_up"):
            self.event(action, command_id=cid)
            self.receipt(cmd, "accepted")
            self.halt(action)
            return
        if action == "resume" and self.status == "PAUSED":
            self.interrupt.clear()
            self.request = None
            self.event("resume", command_id=cid)
            self.receipt(cmd, "accepted")
            self.transition("READY")
            return
        if action == "resume" or self.status != "READY":
            return self.receipt(cmd, "rejected", "Command unavailable")
        self.receipt(cmd, "accepted")
        if action in HOLDS:
            self.hold_id = cid
            self.hold_note = ""
            self.hold_origin = self.frame["arms"]
            self.event("hold_start", hold_id=cid, command=cmd)
            self.renew_hold()
        self.transition("PLANNING")
        self.task = asyncio.create_task(self.run_motion(cmd))

    async def delay(self, seconds):
        try:
            await asyncio.wait_for(self.interrupt.wait(), timeout=seconds)
        except asyncio.TimeoutError:
            pass

    async def run_motion(self, cmd):
        try:
            if cmd["action"] in HOLDS:
                await self.run_hold(cmd)
            else:
                await self.execute(cmd)
        except Exception:
            logging.exception("Command execution failed")
            self.reason = "infrastructure_error"
            self.receipt(cmd, "error", "Execution error")
            self.transition("ERROR", "Execution error")

    def renew_hold(self):
        # The deadline also reaches the simulator. It stops between native steps
        # even if the web server freezes while the pointer is down.
        self.hold_deadline = time.monotonic() + .5
        if self.args.backend == "robodojo":
            save(self.folder / "hold_until.json", self.hold_deadline)
        if self.watchdog:
            self.watchdog.cancel()
        self.watchdog = asyncio.get_running_loop().call_later(.5, self.timeout_hold, self.hold_id)

    def timeout_hold(self, hold_id):
        if self.hold_id == hold_id and not self.interrupt.is_set():
            self.event("hold_timeout", hold_id=hold_id)
            self.halt("hold_timeout")

    def close_hold(self):
        if self.watchdog:
            self.watchdog.cancel()
            self.watchdog = None
        self.hold_id = None

    async def run_hold(self, cmd):
        """Replan small increments only while this specific pointer remains down."""
        if cmd["action"] == "hold_pair":
            directions = {side: cmd[side] for side in ARMS}
            base = dict(action="dual", **{side: increment(cmd[side]) for side in ARMS})
        else:
            directions = {cmd["arm"]: cmd}
            base = dict(arm=cmd["arm"], **increment(cmd))
        base["episode_id"] = self.episode_id
        n = 0
        try:
            while not self.interrupt.is_set():
                if time.monotonic() >= self.hold_deadline:
                    self.timeout_hold(self.hold_id)
                    break
                n += 1
                chunk = dict(base, command_id=secrets.token_hex(16), observation_id=self.obs_id)
                await self.execute(chunk)
                if self.reason or self.hold_note:
                    break
                if not self.interrupt.is_set():
                    self.status = "EXECUTING"
                    self.preview(self.frame)
                    await asyncio.sleep(0)
            released = self.request == "hold_release"
            if released:
                self.request = None
                self.interrupt.clear()
            outcome = ("failed" if self.hold_note else "stopped" if self.interrupt.is_set()
                       else "completed")
            text = " + ".join(self.hold_label(side, direction) for side, direction in directions.items())
            self.history.append(dict(label=text, outcome=outcome))
            self.event("hold_end", hold_id=self.hold_id, chunks=n, outcome=outcome)
            self.receipt(cmd, outcome, self.hold_note)
            if self.request == "give_up" and not self.reason:
                self.reason = "give_up"
            self.close_hold()
            self.transition("ENDED" if self.reason else
                            "PAUSED" if self.interrupt.is_set() else "READY", self.hold_note)
        except Exception:
            self.close_hold()
            raise

    def hold_label(self, side, direction):
        axis = direction["axis"]
        if axis in ("x", "y", "z"):
            i = "xyz".index(axis)
            change = self.frame["arms"][side]["xyz"][i] - self.hold_origin[side]["xyz"][i]
            detail = f"{axis.upper()} {change:+.1f} mm"
        else:
            detail = axis.title() + (" CCW" if direction["sign"] > 0 else " CW")
        return f"{side.title()} · Hold {detail}"

    def finish_motion(self, cmd, outcome, note, stopped):
        if self.hold_id is not None:
            self.hold_note = note
            return
        self.history.append(dict(label=label(cmd), outcome=outcome))
        self.receipt(cmd, outcome, note)
        self.transition("ENDED" if self.reason else ("PAUSED" if stopped else "READY"), note)

    async def execute(self, cmd):
        start, first = time.monotonic(), self.steps
        before = public_state(self.world.arms)
        self.event("command", command=cmd)
        scenario = self.args.scenario
        note, targets = "", []
        await self.delay(1.2 if scenario == "timeout" else (.005 if self.hold_id else .08))
        if not self.interrupt.is_set():
            try:
                if scenario == "failure":
                    raise ValueError("Planning failed")
                if scenario == "timeout":
                    raise ValueError("Planner timeout")
                targets = self.world.plan(cmd)
            except ValueError as exc:
                note = str(exc)
        planned = time.monotonic()
        if targets:
            self.transition("EXECUTING")
        for index, target in enumerate(targets, start=1):
            await self.delay(self.args.step_ms / 1000)
            if self.interrupt.is_set():
                break
            self.world.step(target)
            self.steps += 1
            if scenario == "pickup" and self.world.success():
                self.reason = "mock_pickup"
                break
            # No forecast-based rejection. Only stop at the actual boundary.
            if self.steps >= self.args.max_steps:
                self.reason = "step_limit"
                break
            if self.outbox is not None and index < len(targets):
                self.preview(await self.render_mock())
        executed = time.monotonic()
        # A disconnect while rendering pauses the next move, without losing the completed one.
        count = self.steps - first
        interrupted = self.interrupt.is_set() and count < len(targets)
        partial = count < len(targets)
        result = ("stopped" if interrupted or (not count and self.interrupt.is_set()) else
                  "partial" if partial else "failed" if note else "completed")
        if not self.interrupt.is_set() or count:
            self.attempts += 1
            if scenario == "sequence":
                self.matches.append(result == "completed" and bool(targets)
                                    and sequence_match(cmd, len(self.matches)))
                if len(self.matches) == len(SEQUENCE) and not self.reason:
                    self.reason = "sequence_pass" if all(self.matches) else "sequence_mismatch"
            if self.progress.observe(public_state(self.world.arms)) >= self.args.no_progress_limit and not self.reason:
                self.reason = "no_progress"
        self.transition("OBSERVATION_SYNC")
        await self.capture()
        stopped = self.interrupt.is_set()
        if self.request == "give_up" and not self.reason:
            self.reason = "give_up"
        elapsed = time.monotonic() - start
        self.log("commands", command=cmd, hold_id=self.hold_id, before=before, after=self.frame["arms"],
                 observation_after=self.obs_id, planned_steps=len(targets), mock_steps=self.steps-first,
                 outcome=result, note=note, plan_ms=round((planned-start)*1000, 1),
                 execution_ms=round((executed-planned)*1000, 1), total_ms=round(elapsed*1000, 1),
                 no_progress_streak=self.progress.streak, end_reason=self.reason)
        self.finish_motion(cmd, result, note, stopped)

    async def close(self):
        self.outbox = None
        if self.task and not self.task.done():
            self.halt("shutdown")
            await self.task
        if self.status not in ("ENDED", "ERROR"):
            self.reason = "server_stopped"
            self.transition("ENDED")
        self.event("server_closed")
