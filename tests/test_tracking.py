"""Translation diagnostics use only measured poses. Tilt and deviation have different meanings."""
import math
import unittest

from bridge.live import tracking_warning


def pose(z, angle=0, x=0):
    t = math.radians(angle)/2
    return {"xyz":[x,0,z], "quat":[math.cos(t),math.sin(t),0,0]}


class TrackingTests(unittest.TestCase):
    def test_overshoot_is_reported_but_low_error_is_allowed(self):
        command = dict(action="move_relative", arm="right", axis="z", delta_mm=-20)
        warning = lambda arm: tracking_warning(command, {"right":pose(846.18)}, {"right":arm})
        self.assertIn("Right",warning(pose(795.85,8.2)))
        self.assertIn("Right",warning(pose(821.18)))
        self.assertIn("Right",warning(pose(826.18,1.6)))
        self.assertIn("Right",warning(pose(826.18,0,x=4)))
        self.assertFalse(warning(pose(827,1.4)))
        self.assertFalse(warning(pose(826.18,360)))

    def test_only_translating_side_checked(self):
        command = dict(action="dual", left=dict(action="move_relative",axis="z",delta_mm=-5),
                       right=dict(action="rotate_relative",axis="pitch",delta_deg=-90))
        before = {"left":pose(900,90),"right":pose(900,90)}
        after = {"left":pose(895,90),"right":pose(900,0)}
        self.assertFalse(tracking_warning(command,before,after))
        self.assertEqual(tracking_warning(command,before,before),"Left drift · check pose")


class HoldDriftTest(unittest.IsolatedAsyncioTestCase):
    async def test_either_arms_drift_ends_hold_before_any_next_request(self):
        import argparse
        import asyncio
        import json
        import tempfile
        from pathlib import Path
        from unittest.mock import AsyncMock, Mock
        from bridge.live import LiveSession
        from mock.scenarios import Progress
        with tempfile.TemporaryDirectory() as folder:
            args=argparse.Namespace(backend="robodojo", control_mode="hold", run_id="test",
                                    operator="script", display_fps=30, no_progress_limit=16,scenario="pickup")
            s=LiveSession(args,Path(folder))
            s.writer=Mock()
            s.writer.drain=AsyncMock()
            def observation(z):
                return dict(kind="observation",instruction="Test",images={"head":"a","left":"b","right":"c"},
                            arms={k:dict(pose(z if k=="right" or z==900 else 895),opening=1) for k in ("left","right")})
            s.set_frame(dict(observation(900), steps=0))
            s.progress=Progress(s.frame["arms"])
            s.transition("READY")
            s.receive=AsyncMock(side_effect=[dict(kind="executing"),dict(observation(889),steps=1,ended=False,
                            planned_steps=1,note="",plan_ms=10,execution_ms=100)])
            s.submit(json.dumps(dict(action="hold_pair",episode_id="test",command_id="one",observation_id=1,
                                    left=dict(axis="z",sign=-1),right=dict(axis="z",sign=-1))))
            await asyncio.wait_for(s.task,timeout=1)
            self.assertEqual(s.writer.write.call_count,1)
            self.assertEqual(s.receipts["one"]["note"],"Right drift · check pose")
            self.assertEqual((s.steps,s.status,s.hold_id),(1,"READY",None))
            self.assertEqual(json.loads((s.folder/"commands.jsonl").read_text())["outcome"],"deviation")
            await s.close()
