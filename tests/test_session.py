"""MOCK session behaviour, with no socket, browser, GPU or image encoding."""

import argparse
import asyncio
import json
import math
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from bridge.session import Session
from mock.scenarios import SEQUENCE


def move(mm, arm="right", axis="z"):
    return dict(action="move_relative", arm=arm, axis=axis, delta_mm=mm)


def hold(command_id, arm="right", axis="x", sign=-1):
    return dict(action="hold_start", command_id=command_id, arm=arm, axis=axis, sign=sign)


async def inline_render(func, *args):
    # Yield once like a renderer, without requiring a thread pool or socketpair.
    await asyncio.sleep(0)
    return func(*args)


class SessionTests(unittest.IsolatedAsyncioTestCase):
    async def start(self, **overrides):
        cfg = dict(run_id="t", operator="script", scenario="pickup", backend="mock",
                   port=8000, step_ms=2, no_progress_limit=16, display_fps=30, max_steps=200)
        cfg.update(overrides)
        root = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(patch("bridge.session.render_views",
                                return_value={"head": "a", "left": "b", "right": "c"}))
        self.enterContext(patch("bridge.session.asyncio.to_thread", inline_render))
        self.serial = 0
        self.s = Session(argparse.Namespace(**cfg), root=Path(root))
        await self.s.initialize()
        self.addAsyncCleanup(self.s.close)
        self.assertEqual((self.s.status, self.s.steps, self.s.obs_id), ("READY", 0, 1))
        return self.s

    def raw(self, **fields):
        self.serial += 1
        cmd = dict(episode_id=self.s.episode_id, observation_id=self.s.obs_id,
                   command_id=f"cmd-{self.serial}")
        return json.dumps(cmd | fields)

    async def finish(self):
        if self.s.task is not None:
            await asyncio.wait_for(self.s.task, timeout=5)

    async def send(self, **fields):
        self.s.submit(self.raw(**fields))
        await self.finish()

    async def wait_steps(self, count):
        async with asyncio.timeout(5):
            while self.s.steps < count:
                self.assertFalse(self.s.task.done(), "Motion ended prematurely")
                await asyncio.sleep(0)

    async def start_and_interrupt(self, disconnect=False):
        s = self.s
        raw = self.raw(**move(-100))
        s.submit(raw)
        await self.wait_steps(3)
        self.assertEqual(s.status, "EXECUTING")
        if disconnect:
            s.disconnect()
        else:
            s.submit(self.raw(action="stop"))
        await self.finish()
        self.assertEqual(s.status, "PAUSED")
        self.assertLess(s.steps, 20)
        self.assertEqual(s.world.arms["right"]["xyz"][2], 130 - 5 * s.steps)
        return raw

    async def test_reject_invalid_stale_cross_episode_and_duplicate(self):
        s = await self.start()
        for raw in (
            "{", self.raw(**move(True)), self.raw(**move(3)),
            self.raw(**move(5), episode_id="other"), self.raw(**move(5), score=1),
            self.raw(**move(5, "both")), self.raw(**move(float("nan"))),
        ):
            s.submit(raw)
            await self.finish()
            self.assertEqual((s.status, s.steps, s.obs_id), ("READY", 0, 1))
        first = self.raw(**move(10), command_id="once")
        s.submit(first)
        s.submit(first)
        s.submit(self.raw(**move(20)))
        await self.finish()
        self.assertGreater(s.obs_id, 1)
        self.assertEqual(s.steps, 2)
        await self.send(**move(10), observation_id=1)
        await self.send(**move(10), command_id="once")
        self.assertEqual((s.status, s.steps, s.world.arms["right"]["xyz"][2]), ("READY", 2, 140))

    async def test_repeated_open_no_progress_and_reset(self):
        s = await self.start(no_progress_limit=3)
        repeated = dict(arm="right", action="gripper", value="open")
        for _ in range(2):
            await self.send(**repeated)
        await self.send(**move(5))
        for _ in range(2):
            await self.send(**repeated)
        self.assertEqual(s.status, "READY")
        await self.send(**repeated)
        self.assertEqual((s.status, s.reason, s.steps), ("ENDED", "no_progress", 1))

    async def test_budget_ends_partway_through_accepted_path(self):
        s = await self.start(max_steps=7)
        await self.send(**move(-100))
        self.assertEqual((s.status, s.reason, s.steps), ("ENDED", "step_limit", 7))
        self.assertEqual(s.world.arms["right"]["xyz"], [145, 0, 95])
        await self.send(**move(-10))
        self.assertEqual(s.steps, 7)

    async def test_step_mode_rejects_hold_start(self):
        s = await self.start(control_mode="step")
        self.assertEqual(s.snapshot()["control_mode"], "step")
        await self.send(**hold("wrong"))
        self.assertEqual(s.receipts["wrong"]["outcome"], "rejected")
        self.assertEqual((s.status, s.hold_id, s.steps), ("READY", None, 0))

    async def test_hold_mode_rejects_step_actions_and_malformed_controls(self):
        s = await self.start(control_mode="hold")
        queue = s.connect()
        self.assertEqual(queue.get_nowait()["control_mode"], "hold")
        for fields in (
            move(10), dict(action="rotate_relative", arm="left", axis="yaw", delta_deg=5),
            hold("both", arm="both"), hold("axis", axis="up"), hold("bool", sign=True),
            hold("zero", sign=0), hold("oversize", sign=2), hold("float", sign=1.0),
            hold("step") | dict(delta_mm=10), dict(action="hold_ping", hold_id=""),
            dict(action="hold_release"), dict(action="hold_release", hold_id=42),
        ):
            with self.subTest(fields=fields):
                s.submit(self.raw(**fields))
                reply = queue.get_nowait()
                self.assertEqual(reply.get("outcome", reply["type"]), "rejected")
                self.assertEqual((s.status, s.task, s.hold_id, s.steps), ("READY", None, None, 0))

    async def test_hold_release_before_first_step_does_not_start_motion(self):
        s = await self.start(control_mode="hold")
        await self.send(action="hold_release", hold_id="unknown")
        self.assertEqual((s.status, s.steps), ("READY", 0))
        start = self.raw(**hold("tap"))
        s.submit(start)
        # Both messages arrive in the same event loop turn, before planning.
        s.submit(self.raw(action="hold_release", hold_id="tap"))
        await self.finish()
        s.submit(start)
        await self.finish()
        self.assertEqual((s.status, s.steps, s.attempts), ("READY", 0, 0))
        self.assertIsNone(s.hold_id)
        self.assertIsNone(s.watchdog)

    async def test_only_active_hold_can_renew_or_release(self):
        s = await self.start(control_mode="hold")
        s.submit(self.raw(**hold("old")))
        await self.wait_steps(3)
        await self.send(action="hold_release", hold_id="old", observation_id=1)
        self.assertEqual(s.status, "READY")
        stopped = s.steps
        s.submit(self.raw(**hold("current", arm="left", sign=1)))
        await self.wait_steps(stopped + 2)
        deadline = s.hold_deadline
        s.submit(self.raw(**hold("competing")))
        self.assertEqual(s.receipts["competing"]["outcome"], "rejected")
        for action in ("hold_ping", "hold_release"):
            s.submit(self.raw(action=action, hold_id="old"))
            s.submit(self.raw(action=action, hold_id="current", episode_id="other"))
        self.assertEqual((s.hold_id, s.hold_deadline), ("current", deadline))
        self.assertFalse(s.interrupt.is_set())
        await self.wait_steps(stopped + 4)
        last = s.steps
        await self.send(action="hold_release", hold_id="current")
        self.assertEqual((s.status, s.steps, s.hold_id), ("READY", last, None))
        self.assertEqual(s.world.arms["right"]["xyz"][0], 145 - 5 * stopped)
        self.assertEqual(s.world.arms["left"]["xyz"][0], -145 + 5 * (last - stopped))

    async def test_hold_heartbeat_extends_500ms_lease_then_expires(self):
        s = await self.start(control_mode="hold", step_ms=30)
        clock = asyncio.get_running_loop().time
        s.submit(self.raw(**hold("press", axis="yaw")))
        first_deadline = s.hold_deadline
        await self.wait_steps(3)
        before = clock()
        s.submit(self.raw(action="hold_ping", hold_id="press", observation_id=1))
        self.assertGreater(s.hold_deadline, first_deadline)
        self.assertGreaterEqual(s.hold_deadline, before + .5)
        self.assertLessEqual(s.hold_deadline, clock() + .5)
        await self.finish()
        self.assertGreaterEqual(clock(), s.hold_deadline - .005)
        self.assertEqual((s.status, s.request), ("PAUSED", "hold_timeout"))
        self.assertIsNone(s.watchdog)
        stopped = s.steps
        await self.send(action="hold_ping", hold_id="press")
        await self.send(action="hold_release", hold_id="press")
        self.assertEqual((s.status, s.steps), ("PAUSED", stopped))

    async def test_hold_stop_switch_arm_resume_without_replay(self):
        s = await self.start(control_mode="hold")
        first = self.raw(**hold("press", axis="z"))
        s.submit(first)
        await self.wait_steps(3)
        stopped = s.steps
        await self.send(action="stop", observation_id=1)
        self.assertEqual((s.status, s.steps, s.hold_id), ("PAUSED", stopped, None))
        await self.send(**hold("blocked", arm="left"))
        self.assertEqual(s.receipts["blocked"]["outcome"], "rejected")
        await self.send(action="resume")
        s.submit(first)
        await self.finish()
        self.assertEqual((s.status, s.steps), ("READY", stopped))
        s.submit(self.raw(**hold("other", arm="left", sign=1)))
        await self.wait_steps(stopped + 3)
        await self.send(action="hold_release", hold_id="other")
        self.assertEqual(s.world.arms["right"]["xyz"], [145, 0, 130 - 5 * stopped])
        self.assertGreater(s.world.arms["left"]["xyz"][0], -145)

    async def test_hold_ends_at_actual_step_limit_inside_chunk(self):
        s = await self.start(control_mode="hold", max_steps=7)
        await self.send(**hold("long", axis="yaw"))
        self.assertEqual((s.status, s.reason, s.steps), ("ENDED", "step_limit", 7))
        self.assertEqual(s.world.arms["right"]["xyz"], [145, 0, 130])
        self.assertAlmostEqual(s.world.arms["right"]["quat"][3], math.sin(math.radians(-17.5)/2))
        rows = [json.loads(line) for line in (s.folder / "commands.jsonl").read_text().splitlines()]
        self.assertEqual([row["hold_id"] for row in rows], ["long"] * 4)
        self.assertEqual([row["mock_steps"] for row in rows], [2, 2, 2, 1])
        self.assertEqual(rows[-1]["outcome"], "partial")
        self.assertIsNone(s.watchdog)
        await self.send(action="hold_release", hold_id="long")
        self.assertEqual((s.status, s.steps), ("ENDED", 7))

    async def test_stop_switch_arm_and_resume_without_replay(self):
        s = await self.start()
        await self.start_and_interrupt()
        stopped = s.steps
        await self.send(**move(5, "left", "x"))
        self.assertEqual((s.status, s.steps), ("PAUSED", stopped))
        await self.send(action="resume")
        self.assertEqual((s.status, s.steps), ("READY", stopped))
        await self.send(**move(5, "left", "x"))
        self.assertEqual(s.steps, stopped + 1)
        self.assertEqual(s.world.arms["left"]["xyz"], [-140, 0, 130])
        self.assertEqual(s.world.arms["right"]["xyz"], [145, 0, 130 - 5 * stopped])

    async def test_disconnect_requires_resync(self):
        s = await self.start()
        self.assertIsNotNone(s.connect())
        self.assertIsNone(s.connect())
        old = await self.start_and_interrupt(disconnect=True)
        stopped = s.steps
        cached = s.connect().get_nowait()
        self.assertEqual((cached["status"], cached["observation_id"]), ("PAUSED", s.obs_id))
        self.assertEqual(cached["arms"]["right"]["xyz"][2], 130 - 5 * stopped)
        await self.send(action="resume")
        self.assertEqual(s.status, "READY")
        self.assertGreater(s.obs_id, 1)
        s.submit(old)
        await self.finish()
        self.assertEqual(s.steps, stopped)
        await self.send(**move(5))
        self.assertEqual(s.world.arms["right"]["xyz"][2], 135 - 5 * stopped)

    async def test_pickup_success_only_after_crossing_threshold(self):
        s = await self.start()
        await self.send(**move(-100))
        await self.send(**move(-10))
        await self.send(action="gripper", arm="right", value="close")
        await self.send(**move(100))
        self.assertEqual(s.status, "READY")
        self.assertFalse(s.world.success())
        await self.send(**move(10))
        self.assertEqual((s.status, s.reason, s.steps), ("ENDED", "mock_pickup", 49))
        self.assertTrue(s.world.success())

    async def test_sequence_completes_in_order(self):
        s = await self.start(scenario="sequence")
        for cmd in SEQUENCE:
            self.assertEqual(s.status, "READY")
            await self.send(**cmd)
        self.assertEqual((s.status, s.reason, s.steps), ("ENDED", "sequence_pass", 17))
        self.assertFalse(s.world.success())

    async def test_sync_disconnect_preserves_completed_attempt(self):
        s = await self.start(scenario="sequence")
        original = s.capture

        async def disconnect_in_capture():
            s.disconnect()
            await original()

        with patch.object(s, "capture", disconnect_in_capture):
            await self.send(**SEQUENCE[0])
        self.assertEqual((s.status, s.matches, s.steps), ("PAUSED", [True], 4))
        await self.send(action="resume")
        for cmd in SEQUENCE[1:]:
            await self.send(**cmd)
        self.assertEqual(s.reason, "sequence_pass")

    async def test_sequence_partial_motion_cannot_pass(self):
        s = await self.start(scenario="sequence")
        await self.start_and_interrupt()
        self.assertEqual(s.matches, [False])
        await self.send(action="resume")
        for cmd in SEQUENCE[1:]:
            await self.send(**cmd)
        self.assertEqual(s.reason, "sequence_mismatch")

    async def test_stop_before_planning_finish_then_give_up(self):
        s = await self.start()
        s.submit(self.raw(**move(-50)))
        self.assertEqual(s.status, "PLANNING")
        await self.send(action="stop")
        self.assertEqual((s.status, s.steps), ("PAUSED", 0))
        await self.send(action="give_up")
        self.assertEqual((s.reason, s.steps), ("give_up", 0))

    async def test_alternating_old_states_are_no_progress(self):
        s = await self.start(no_progress_limit=4)
        for delta in (5, -5, 5, -5):
            await self.send(**move(delta))
            self.assertEqual(s.status, "READY")
        await self.send(**move(5))
        self.assertEqual((s.reason, s.steps), ("no_progress", 5))

    async def test_dual_plan_shared_time_and_latched_shorter_path(self):
        s = await self.start()
        await self.send(action="dual", left=dict(action="move_relative",axis="x",delta_mm=-20),
                        right=dict(action="move_relative",axis="y",delta_mm=10))
        self.assertEqual(s.steps, 4)
        self.assertEqual(s.world.arms["left"]["xyz"], [-165,0,130])
        self.assertEqual(s.world.arms["right"]["xyz"], [145,10,130])
        await self.send(action="dual", left=dict(action="gripper",value="close"),
                        right=dict(action="rotate_relative",axis="yaw",delta_deg=15))
        self.assertEqual(s.steps, 10)
        self.assertEqual(s.world.arms["left"]["opening"], 0)
        self.assertGreater(s.world.arms["right"]["quat"][3], .1)

    async def test_bad_second_arm_is_atomic(self):
        s = await self.start()
        good = dict(action="move_relative", axis="x", delta_mm=-10)
        for bad in (dict(good,arm="left"), dict(good,delta_mm=True), dict(action="stop"),
                    dict(action="dual",left=good,right=good), dict(good,score=1), None):
            await self.send(action="dual", left=good, right=bad)
            self.assertEqual((s.steps,s.attempts), (0,0))
        await self.send(action="dual",left=good,right=dict(good,delta_mm=-100))
        self.assertEqual((s.steps,s.attempts,s.status), (0,1,"READY"))
        self.assertEqual(s.history[-1]["outcome"], "failed")
        self.assertEqual(s.world.arms["left"]["xyz"], [-145,0,130])
        await self.send(action="hold_pair", left=dict(axis="y",sign=1),right=dict(axis="x",sign=1))
        self.assertEqual((s.steps,s.attempts), (0,1))

    async def test_dual_hold_release_and_stop_both_without_replay(self):
        s = await self.start(control_mode="hold")
        pair = dict(action="hold_pair",left=dict(axis="x",sign=-1),right=dict(axis="y",sign=1))
        for bad in (dict(axis="z",sign=False),dict(axis="y",sign=0),dict(axis="z",sign=-1,value="open")):
            await self.send(**{**pair,"left":bad})
        self.assertEqual(s.steps,0)
        s.submit(self.raw(**pair,command_id="dual-first"))
        await self.wait_steps(3)
        await self.send(action="hold_release",hold_id="dual-first",observation_id=1)
        self.assertEqual(s.status, "READY")
        self.assertEqual(s.world.arms["right"]["xyz"][1], s.steps*5)
        self.assertEqual(s.world.arms["left"]["xyz"][0], -145-s.steps*5)
        s.submit(self.raw(**pair,command_id="dual-next"))
        await self.wait_steps(s.steps+3)
        await self.send(action="stop",observation_id=1)
        self.assertEqual(s.status, "PAUSED")
        stopped = s.steps
        await self.send(action="resume")
        await self.send(action="hold_ping",hold_id="dual-next")
        await self.send(action="hold_release",hold_id="dual-first")
        self.assertEqual((s.steps,s.status), (stopped,"READY"))
        self.assertEqual(s.world.arms["right"]["xyz"][1], stopped*5)
        self.assertEqual(s.world.arms["left"]["xyz"][0], -145-stopped*5)
