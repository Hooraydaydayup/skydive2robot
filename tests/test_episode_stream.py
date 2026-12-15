"""In-memory checks for the simulator's native-step preview stream."""
import io
import json
import os
from pathlib import Path
import tempfile
from types import SimpleNamespace as NS
import unittest
from unittest.mock import patch

from adapter.skydive_bridge import episode


class EpisodeStreamTests(unittest.TestCase):
    def run_episode(self, length=4, *, stop=None, terminal=None, expire=None):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp)
            layout = out / "fixture.json"
            layout.write_text("{}")
            deadline = out / "hold_until.json"
            deadline.write_text("1e20")
            actions, commits, captures, reads, packets = [], [], [], [], []
            cmd = dict(action="move_relative", arm="right", axis="x", delta_mm=10,
                       episode_id="test", observation_id=1, command_id="go")
            wire = json.dumps(dict(cmd=cmd, held=expire is not None)).encode() + b'\n{"finish":true}\n'

            def take_action(native):
                actions.append(native)
                env.take_action_cnt[0] += 1
                env.end_flag[0] = len(actions) == terminal

            def get_obs():
                reads.append(env.take_action_cnt[0])
                return {"frame": reads[-1]}

            def capture(raw=None):
                step = (get_obs() if raw is None else raw)["frame"]
                captures.append(step)
                self.assertEqual(step, len(commits))
                return dict(instruction="Test", arms={"right": {"xyz": [step, 0, 0]}},
                            images={side: f"{side}-{step}" for side in ("head", "left", "right")})

            def sendall(packet):
                self.assertTrue(packet.endswith(b"\n"))
                data = json.loads(packet)
                packets.append(data)
                if data["kind"] == "preview":
                    self.assertEqual(data["steps"], len(actions))
                    if data["steps"] == stop:
                        (out / "interrupt").touch()
                    if data["steps"] == expire:
                        deadline.write_text("0")

            env = NS(env_seeds=[0], seed_manager=NS(seed_info=[{"scene_layout": layout}]),
                     step_lim=200, dt=.004, obs_manager=NS(collect_freq=25), end_flag=[False],
                     take_action_cnt=[0], take_action=take_action, get_obs=get_obs)
            robot = NS(capture=capture, plan=lambda _: list(range(length)), commit=commits.append)
            channel = NS(sendall=sendall, makefile=lambda _: io.BytesIO(wire))
            with patch.dict(os.environ, SKY_OUT=tmp, ROBODOJO_RUN_ID="test"), \
                    patch.object(episode, "Robot", return_value=robot), \
                    patch.object(episode.select, "select", return_value=([], [], [])):
                episode.interact(env, channel)

        executed = min(x for x in (length, stop, terminal, expire) if x is not None)
        self.assertEqual(actions, list(range(executed)))
        self.assertEqual(commits, actions)
        self.assertEqual(reads, list(range(executed + 1)))
        self.assertEqual(captures, reads)
        final = packets[-1]
        self.assertEqual(final["kind"], "observation")
        self.assertEqual(final["steps"], executed)
        self.assertEqual(final["planned_steps"], length)
        self.assertEqual(final["ended"], terminal == executed)
        self.assertEqual(final["expired"], expire == executed and executed < length)
        self.assertGreaterEqual(final["preview_ms"], 0)
        self.assertLessEqual(final["preview_ms"], final["execution_ms"])
        for data in packets:
            if data["kind"] != "executing":
                self.assertEqual(data["arms"]["right"]["xyz"][0], data["steps"])
                for camera in ("head", "left", "right"):
                    self.assertEqual(data["images"][camera], f"{camera}-{data['steps']}")
        return packets

    def test_native_order_and_final_frame(self):
        frames = self.run_episode()
        self.assertEqual([f["kind"] for f in frames],
                         ["observation", "executing", "preview", "preview", "preview", "observation"])
        self.assertEqual([f["steps"] for f in frames if "steps" in f], [0, 1, 2, 3, 4])
        self.assertEqual(frames[-1]["preview_count"], 3)

    def test_stop_and_expiry_reuse_last_preview(self):
        for condition in ({"stop": 2}, {"expire": 2}):
            with self.subTest(**condition):
                frames = self.run_episode(**condition)
                self.assertEqual([f["steps"] for f in frames if "steps" in f], [0, 1, 2, 2])
                self.assertEqual(frames[-1]["preview_count"], 2)
                self.assertEqual(frames[-1]["images"], frames[-2]["images"])

    def test_terminal_step_has_no_preview(self):
        frames = self.run_episode(terminal=2)
        self.assertEqual([f["kind"] for f in frames], ["observation", "executing", "preview", "observation"])
        self.assertEqual(frames[-1]["preview_count"], 1)

    def test_noop_and_single_step_do_not_stream(self):
        for length in (0, 1):
            with self.subTest(length=length):
                frames = self.run_episode(length)
                self.assertFalse(any(f["kind"] == "preview" for f in frames))
                self.assertEqual((frames[-1]["preview_count"], frames[-1]["preview_ms"]), (0, 0))
