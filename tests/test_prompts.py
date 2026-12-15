"""Mode-specific Skydive instructions are copied before the first action."""
from argparse import Namespace
import hashlib
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import AsyncMock, Mock, patch

from bridge.live import LiveSession
from bridge.session import Session


ROOT = Path(__file__).resolve().parents[1]


class PromptTests(unittest.IsolatedAsyncioTestCase):
    async def start(self, backend, mode, operator="skydive", scenario="pickup"):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        cfg = Namespace(backend=backend, control_mode=mode, operator=operator,
                        scenario=scenario, run_id="isolated", display_fps=30)
        if backend == "robodojo":
            session = LiveSession(cfg, root)
            (session.folder / "sim_config.json").write_text('{"step_limit": 200}')
            arm = dict(xyz=[0, 0, 0], quat=[1, 0, 0, 0], opening=1)
            session.receive = AsyncMock(return_value=dict(
                kind="observation", instruction="Pickup", steps=0,
                arms=dict(left=arm, right=arm), images=dict(head="a", left="b", right="c")))
            with patch("bridge.live.asyncio.open_unix_connection", return_value=(Mock(), Mock())):
                await session.initialize()
        else:
            session = Session(cfg, root)
            with patch.object(session, "render_mock", return_value=dict(arms={}, images={})):
                await session.initialize()
        self.addAsyncCleanup(session.close)
        self.assertEqual(session.status, "READY")
        return session, json.loads((session.folder / "manifest.json").read_text())

    async def test_pickup_prompts_are_mode_specific_for_both_backends(self):
        for backend in ("robodojo", "mock"):
            for mode in ("step", "hold"):
                with self.subTest(backend=backend, mode=mode):
                    session, manifest = await self.start(backend, mode)
                    name = f"SKYDIVE_PROMPT_{mode.upper()}.txt"
                    prompt = (session.folder / "prompt.txt").read_bytes()
                    self.assertEqual(prompt, (ROOT / name).read_bytes())
                    self.assertEqual(manifest["control_mode"], mode)
                    self.assertEqual(manifest["prompt_source"], name)
                    self.assertEqual(manifest["prompt_sha256"], hashlib.sha256(prompt).hexdigest())
                    text = prompt.decode()
                    self.assertIn("Close", text)
                    self.assertIn("READY", text)
                    if mode == "step":
                        self.assertIn("单击移动", text)
                        self.assertIn("Pair actions", text)
                        self.assertNotIn("Hold", text)
                    else:
                        self.assertIn("长按移动", text)
                        self.assertIn("Hold together", text)
                        self.assertNotIn("Execute", text)
                        self.assertNotIn("Repeat", text)

    async def test_skip_non_skydive_and_unrelated_mock_tasks(self):
        for backend, operator, scenario in (("robodojo", "human", "pickup"),
                                            ("mock", "script", "pickup"),
                                            ("mock", "skydive", "sequence")):
            with self.subTest(backend=backend, operator=operator, scenario=scenario):
                session, manifest = await self.start(backend, "step", operator, scenario)
                self.assertNotIn("prompt_source", manifest)
                self.assertFalse((session.folder / "prompt.txt").exists())

    async def test_existing_prompt_is_preserved(self):
        session, _ = await self.start("mock", "step")
        session.mode = "hold"
        with self.assertRaises(FileExistsError):
            session.write_manifest({})
        self.assertEqual((session.folder / "prompt.txt").read_bytes(),
                         (ROOT / "SKYDIVE_PROMPT_STEP.txt").read_bytes())
