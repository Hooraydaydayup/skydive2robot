"""Only end observations and control replies should queue behind a slow network."""
import argparse
import asyncio
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import AsyncMock, Mock

from bridge.live import LiveSession
from bridge.session import ControllerOutbox
from mock.scenarios import Progress


class StreamTest(unittest.IsolatedAsyncioTestCase):
    async def test_newest_frame_only_and_control_precedence(self):
        box = ControllerOutbox()
        for i in range(100):
            box.put_nowait({"type":"preview", "index":i})
        box.put_nowait({"type":"receipt"})
        self.assertEqual((await box.get())["type"],"receipt")
        self.assertEqual((await box.get())["index"],99)
        self.assertTrue(box.empty())
        task = asyncio.create_task(box.get())
        await asyncio.sleep(0)
        box.put_nowait({"type":"preview"})
        box.put_nowait({"type":"observation"})
        self.assertEqual((await task)["type"],"observation")
        self.assertTrue(box.empty())

    async def test_motion_stream_preserves_final_observation(self):
        cfg = argparse.Namespace(backend="robodojo",control_mode="step",run_id="stream",
                                 operator="script",display_fps=30,no_progress_limit=16,scenario="pickup")
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        session = LiveSession(cfg,root)
        session.writer = Mock(drain=AsyncMock())

        def frame(n,kind):
            arm=dict(xyz=[n,0,0],quat=[1,0,0,0],opening=1,private=0)
            return dict(kind=kind,steps=n,arms=dict(left=arm,right=arm),instruction="Demo",
                        images={k:k+str(n) for k in ("head","left","right","depth")})
        session.set_frame(frame(0,"observation"))
        session.progress = Progress(session.frame["arms"])
        session.transition("READY")
        queue = session.connect()
        self.assertEqual((await queue.get())["observation_id"],1)
        packets = asyncio.Queue()
        session.receive = packets.get
        session.submit(json.dumps(dict(action="move_relative",arm="right",axis="x",delta_mm=5,
                                      episode_id="stream",observation_id=1,command_id="go")))
        await packets.put(dict(kind="executing"))
        self.assertEqual((await queue.get())["outcome"],"accepted")
        self.assertEqual((await queue.get())["status"],"PLANNING")
        self.assertEqual((await queue.get())["status"],"EXECUTING")
        for n in range(1,5):
            await packets.put(frame(n,"preview"))
            msg = await asyncio.wait_for(queue.get(),1)
            self.assertEqual(set(msg),{"type","episode_id","status","arms","images","display_fps"})
            self.assertEqual(msg["type"],"preview")
            self.assertEqual(msg["images"],{k:k+str(n) for k in ("head","left","right")})
            self.assertNotIn("private",msg["arms"]["left"])
            self.assertEqual(msg["arms"]["right"]["xyz"][0],n)
            self.assertEqual((session.status,session.obs_id,session.attempts),("EXECUTING",1,0))
        await packets.put(dict(frame(5,"observation"),preview_count=4,planned_steps=5,
                               ended=False,note="",execution_ms=200,plan_ms=1))
        await asyncio.wait_for(session.task,1)
        self.assertEqual((await queue.get())["status"],"OBSERVATION_SYNC")
        self.assertEqual((await queue.get())["outcome"],"completed")
        final = await queue.get()
        self.assertEqual((final["type"],final["status"],final["observation_id"]),("observation","READY",2))
        self.assertEqual((session.steps,session.attempts),(5,1))
        self.assertTrue(queue.empty())
        self.assertEqual(len((session.folder/"observations.jsonl").read_text().splitlines()),2)
        await session.close()
